"""T-APPLY: every row of §4.2 writes exactly the stated fields, and the original is untouched.

The measure layer's whole claim is that applying a measure is a plain overwrite into a copy of
the house. These tests hold it to that: for each measure a deep diff between the house before
and the house after is compared against the fields the contract's table names, so a measure that
quietly writes a sixth field fails, and so does one that stops writing a fifth.

Two behaviours need their own tests beyond the table: layers stack in list order, and a heat pump
water heater (``hot_water_system.type_of_system``) depends on the generator the *package* installs
rather than on the one it replaced.
"""

import copy
import dataclasses
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Mapping, Optional, Set, Tuple

import pytest
import yaml

from hisim.renovisor.apply import GeneratorRatings, InventoryHouse, MeasureRegistry, SelectsNothing, apply
from hisim.renovisor.capabilities import ProbeSet
from hisim.renovisor.constants import BatteryLaw, LayerDefaults, OpeningUValues
from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.request import CatalogueTable, House, Measure, Request
from hisim.renovisor.vocabulary import HeatGenerator, ReportStatus, ThermalElement
from hisim.renovisor.whitelist import TranslatorError, Unmapped, Whitelist


def whitelist() -> Whitelist:
    """Return a freshly parsed committed whitelist."""
    return Whitelist.load()


def anchor_house() -> Dict[str, Any]:
    """Return the house model of the vendored mockup, built from its inventory, with no package applied."""
    return copy.deepcopy(dict(Request.parse(ContractFiles.request_mockup()).house_document))


def request_of(house: Mapping[str, Any]) -> Request:
    """Return the vendored mockup validated, with *house* as its house model in place of the inventory's.

    A house model is what ``apply`` reads (``Request.house_document``, typed as ``Request.house``),
    so a test of a measure function states the house it starts from directly, including states the
    inventory reaches only through a stage-0 occurrence.
    """
    stated = copy.deepcopy(dict(house))
    return dataclasses.replace(Request.parse(ContractFiles.request_mockup()), house=House.from_dict(stated), house_document=stated)


def anchor() -> Request:
    """Return the vendored mockup as a validated request, whose house is :func:`anchor_house`."""
    return Request.parse(ContractFiles.request_mockup())


def measures_of(*entries: Mapping[str, Any]) -> Tuple[Measure, ...]:
    """Return typed measures from plain request entries."""
    return tuple(Measure.from_dict(entry) for entry in entries)


def leaves(document: Any, prefix: str = "") -> Dict[str, Any]:
    """Return every leaf of a nested structure, by dotted path."""
    found: Dict[str, Any] = {}
    if isinstance(document, dict):
        for key, value in document.items():
            found.update(leaves(value, f"{prefix}.{key}" if prefix else str(key)))
    elif isinstance(document, list):
        for index, item in enumerate(document):
            found.update(leaves(item, f"{prefix}[{index}]"))
    else:
        found[prefix] = document
    return found


def difference(before: Mapping[str, Any], after: Mapping[str, Any]) -> Set[str]:
    """Return every path whose value changed, appeared or disappeared."""
    first, second = leaves(before), leaves(after)
    return {
        path
        for path in set(first) | set(second)
        if first.get(path, "__absent__") != second.get(path, "__absent__")
    }


#: measure id -> the house paths it is allowed to touch. Paths under ``added_insulation`` are
#: collapsed to the block, because a layer's own fields are the layer's business.
TOUCHED: Dict[str, Set[str]] = {
    "external_insulation": {"building.facade"},
    "internal_dry_lining_insulation": {"building.facade"},
    "internal_thermal_plaster_insulation": {"building.facade"},
    "cavity_wall_insulation": {"building.facade"},
    "basement_ceiling_insulation": {"building.floor"},
    "basement_internal_insulation": {"building.floor"},
    "basement_external_insulation": {"building.floor"},
    "solid_ground_floor_insulation": {"building.floor"},
    "suspended_ground_floor_insulation": {"building.floor"},
    "warm_roof_insulation": {"building.roof"},
    "rafter_insulation": {"building.roof"},
    "room_in_roof_insulation": {"building.roof"},
    "rolled_out_attic_insulation": {"building.roof"},
    "top_floor_ceiling_insulation": {"building.roof"},
    "windows": {
        "building.window.glazing_panes",
        "building.window.frame_material",
        "building.window.low_emissivity_coating",
        "building.window.u_value_in_watt_per_m2_per_kelvin",
    },
    "external_doors": {
        "building.door.glazing_panes",
        "building.door.frame_material",
        "building.door.u_value_in_watt_per_m2_per_kelvin",
    },
    "window_shading": {"building.window.outside_shading"},
    "window_thermal_covers": {"building.window.thermocover"},
    "ventilation_system": {"ventilation.type_of_system"},
    "shallow_air_tightness_measures": {"ventilation.air_tightness"},
    "diy_sealing_of_air_leaks": {"ventilation.air_tightness"},
    "hot_water_tank_and_pipe_insulation": {"hot_water.tank_and_pipe_insulated"},
    "heating_system": {"heating.type_of_system", "heating.installation_year"},
    "heat_distribution_system": {"heat_distribution.type_of_system"},
    "air_conditioners": set(),
    "hot_water_system": {"hot_water.supply"},
    "temperature_control_system": {"temperature_control.type_of_system"},
    "white_appliances": {"appliances.white_appliances"},
    "photovoltaic_system": {
        "pv_system.size_in_percent_of_roof_area",
        "pv_system.power_in_watt",
        "pv_system.azimuth",
        "pv_system.tilt",
    },
    "battery_system": {
        "battery.custom_battery_capacity_generic_in_kilowatt_hour",
        "battery.power_in_watt",
        "battery.days_to_cover",
        "battery.state_of_health_in_percent",
    },
    "solar_thermal_system": {
        "solar_thermal_system.supplies",
        "solar_thermal_system.area_m2",
        "solar_thermal_system.azimuth",
        "solar_thermal_system.tilt",
    },
    "temperature_setpoints": {"building.set_heating_temperature_in_celsius"},
    "optimize_behaviour_for_self_consumption_of_pv": {"occupancy.pv_self_consumption_optimised"},
    # The measures HiSim has no model for, the household's cars among them, write nothing (MeasureRegistry.not_modelled).
    **{measure_id: set() for measure_id in MeasureRegistry.NOT_MODELLED},
}


#: The measures not_implemented_yet.yaml lists at measure level on the anchor house, which the list
#: is checked against below: a package carrying only one of them acts on nothing. An independent
#: literal, never read from apply's status, so wrongly listing another measure fails this test.
MEASURE_LEVEL_LISTED_ON_THE_ANCHOR: Set[str] = {
    "window_shading",
    "ventilation_system",
    "shallow_air_tightness_measures",
    "white_appliances",
    "vehicles",
    "diy_sealing_of_air_leaks",
    "window_thermal_covers",
    "air_conditioners",
    "temperature_control_system",
    "optimize_behaviour_for_self_consumption_of_pv",
    "external_foundation_insulation",
    "facade_surface",
    "roof_covering",
    "chimney_removal",
    "dehumidifier",
    "hydraulic_balancing",
    "radiator_reflector_panels",
    "low_energy_lighting",
    "consumer_unit",
    "other_electricity_generation",
    "hygrothermal_assessment",
    "ventilation_concept",
    "wooden_beam_end_survey",
    "airtightness_test",
    "overheating_risk_assessment",
    "electrical_grid_capacity_check",
}


#: measure id -> the options it needs beyond its smallest package to write anything: a shading type
#: is no required option, and only one outside the glass has a house field (contract 12da9bb); a plan
#: that leaves the heating setpoint unset keeps it.
WRITES_ONLY_WITH: Dict[str, Dict[str, Any]] = {
    "window_shading": {"type_of_system": "outside_manual_exterior"},
    "temperature_setpoints": {"heating_setpoint_in_celsius": 19.5},
}


def collapse(paths: Set[str]) -> Set[str]:
    """Collapse every path inside an element block to that block, for the diff comparison."""
    collapsed: Set[str] = set()
    for path in paths:
        for block in ("building.facade", "building.floor", "building.roof"):
            if path.startswith(block):
                collapsed.add(block)
                break
        else:
            collapsed.add(path)
    return collapsed


@pytest.mark.base
class TestEveryRowOfTheTable:
    """Each measure writes exactly the fields §4.2 says, on a deep diff of the whole house."""

    @pytest.mark.parametrize("measure_id", sorted(CatalogueTable.ids()))
    def test_a_measure_touches_no_field_the_table_does_not_name(self, measure_id: str) -> None:
        """A deep diff of the house before and after names nothing the table does not.

        The comparison is one-sided on purpose. A measure whose probe writes the value the
        anchor already carries -- ``window_replacement`` with two panes onto a two-pane window --
        changes nothing at that path, and that is right: applying a measure is an overwrite, and
        overwriting a value with itself is not a change. What must never happen is the other
        direction, a field the table does not name being written, which is what this asserts.
        """
        before = anchor_house()
        entry = ProbeSet.package(measure_id)

        applied = apply(request_of(before), measures_of(entry), whitelist())

        assert collapse(difference(before, applied.house)) <= TOUCHED[measure_id]

    def test_the_measure_level_list_is_what_the_whitelist_carries_on_the_anchor(self) -> None:
        """The literal set the no-write allowance below uses is the list's own measure-level entries."""
        house = anchor_house()
        listed = {
            measure_id
            for measure_id in CatalogueTable.ids()
            if whitelist().match(Unmapped.measure(measure_id), house) is not None
        }

        assert listed == MEASURE_LEVEL_LISTED_ON_THE_ANCHOR

    @pytest.mark.parametrize("measure_id", sorted(CatalogueTable.ids()))
    def test_a_measure_writes_something_unless_it_writes_what_was_already_there(
        self, measure_id: str
    ) -> None:
        """Every measure leaves a mark on the house, or the value it wrote was already set.

        A measure the table gives no field -- air conditioning since contract 12da9bb, and every
        measure HiSim has no model for -- writes nothing at all, and neither does a measure the
        whitelist matches at measure level: it acts on nothing. Only the literal set derived from
        the list may take that no-change branch, so wrongly listing an implemented measure fails.
        """
        before = anchor_house()
        entry = ProbeSet.package(measure_id)
        entry["options"].update(WRITES_ONLY_WITH.get(measure_id, {}))

        applied = apply(request_of(before), measures_of(entry), whitelist())

        changed = collapse(difference(before, applied.house))
        if measure_id in MEASURE_LEVEL_LISTED_ON_THE_ANCHOR:
            assert applied.measures[0].status is ReportStatus.NOT_IMPLEMENTED_YET, measure_id
            assert not changed, f"{measure_id} is not implemented yet and wrote {sorted(changed)}"
            return
        assert applied.measures[0].status is not ReportStatus.NOT_IMPLEMENTED_YET, (
            f"{measure_id} is classified not_implemented_yet but is not in the anchor's literal list"
        )
        if not TOUCHED[measure_id]:
            assert not changed, f"{measure_id} has no house field and wrote {sorted(changed)}"
            return
        already = {path for path in TOUCHED[measure_id] if path in leaves(before)}
        assert changed or already, f"{measure_id} wrote nothing anywhere"
        assert changed <= TOUCHED[measure_id], f"{measure_id} wrote {sorted(changed - TOUCHED[measure_id])}"

    @pytest.mark.parametrize("measure_id", sorted(CatalogueTable.ids()))
    def test_the_original_house_is_never_mutated(self, measure_id: str) -> None:
        """``apply`` works on a deep copy; the probe set depends on it and so does the caller."""
        request = anchor()
        untouched = copy.deepcopy(request.house_document)

        apply(request, measures_of(ProbeSet.package(measure_id)), whitelist())

        assert request.house_document == untouched

    @pytest.mark.parametrize("measure_id", sorted(CatalogueTable.ids()))
    def test_every_measure_produces_exactly_one_report_entry(self, measure_id: str) -> None:
        """One line per measure, with one option line per option the request carried."""
        applied = apply(anchor(), measures_of(ProbeSet.package(measure_id)), whitelist())

        assert len(applied.measures) == 1
        line = applied.measures[0]
        assert line.id == measure_id
        carried = set(ProbeSet.package(measure_id).get("options", {}))
        assert carried <= {option.name for option in line.options}


@pytest.mark.base
class TestInsulationLayers:
    """Layers stack in list order, defaults are reported, and the arithmetic is the composer's."""

    def test_a_layer_on_an_element_without_a_u_value_starts_from_the_archetype(self) -> None:
        """§4.3: ``U_existing`` is the TABULA row's when the request leaves the U-value out.

        The mockup's house is IE.N.SFH.05; usual_refurb selects variant 002, whose facade is 0.32
        W/(m2K) in the processed TABULA table.
        """
        house = anchor_house()
        del house["building"]["facade"]["u_value_in_watt_per_m2_per_kelvin"]
        house["building"]["retrofit_status"] = "usual_refurb"
        entry = ProbeSet.package("external_insulation")

        applied = apply(request_of(house), measures_of(entry), whitelist())

        assert applied.code.code == "IE.N.SFH.05.Gen.ReEx.001.002"
        layer = applied.layers[0]
        expected = 1 / (1 / 0.32 + layer.thickness_in_mm / 1000 / layer.material.thermal_conductivity_w_mk)
        assert applied.house["building"]["facade"]["u_value_in_watt_per_m2_per_kelvin"] == pytest.approx(expected)
        assert "not in the request: TABULA IE.N.SFH.05.Gen.ReEx.001.002" in str(
            applied.element_note(ThermalElement.FACADE)
        )

    def test_two_measures_on_one_element_stack(self) -> None:
        """External insulation then cavity fill is one wall with two layers, not two answers."""
        applied = apply(
            anchor(),
            measures_of(
                ProbeSet.package("external_insulation"),
                ProbeSet.package("cavity_wall_insulation"),
            ),
            whitelist(),
        )

        alone = apply(anchor(), measures_of(ProbeSet.package("external_insulation")), whitelist())

        facade = applied.house["building"]["facade"]
        assert len(facade["added_insulation"]) == 2
        assert facade["u_value_in_watt_per_m2_per_kelvin"] < alone.house["building"]["facade"]["u_value_in_watt_per_m2_per_kelvin"]
        assert len(applied.layers) == 2

    def test_the_list_order_is_the_order_the_layers_were_added(self) -> None:
        """The second layer is applied to the result of the first, so order is part of the answer."""
        applied = apply(
            anchor(),
            measures_of(
                ProbeSet.package("cavity_wall_insulation"),
                ProbeSet.package("external_insulation"),
            ),
            whitelist(),
        )

        placements = [layer["placement"] for layer in applied.house["building"]["facade"]["added_insulation"]]
        assert placements == ["external_wall_cavity", "external_wall_external"]

    def test_an_absent_thickness_is_defaulted_and_the_default_is_reported(self) -> None:
        """Every default is a report line with the value, never a silent number."""
        applied = apply(anchor(), measures_of(ProbeSet.package("warm_roof_insulation")), whitelist())

        line = next(
            option for option in applied.measures[0].options if option.name == "thickness_in_mm"
        )
        assert line.status is ReportStatus.DEFAULTED
        assert str(LayerDefaults.thickness_of("warm_roof_insulation")) in (line.note or "")
        assert (line.note or "").startswith("absent from the request")
        assert applied.layers[0].thickness_in_mm == LayerDefaults.thickness_of("warm_roof_insulation")

    @pytest.mark.parametrize(
        "measure_id, measure_status",
        [
            ("basement_internal_insulation", ReportStatus.APPROXIMATED),
            ("top_floor_ceiling_insulation", ReportStatus.USED),
        ],
    )
    def test_the_two_measures_that_gained_a_thickness_option_read_it(self, measure_id: str, measure_status: ReportStatus) -> None:
        """Since contract 882a8c1 these two offer ``thickness_in_mm`` too (hisim-1h7f), and it is read.

        A stated thickness is ``used`` and makes the layer; an absent one is the ordinary
        ``defaulted`` line every other insulation measure reports. Either way the measure keeps the
        status it has without the option, because the option is an ``experts`` one: ``used``, or
        ``approximated`` for the basement walls, whose layer goes on the floor.
        """
        assert CatalogueTable.option(measure_id, "thickness_in_mm") is not None
        stated = apply(
            anchor(),
            measures_of({"id": measure_id, "options": {"material": ProbeSet.material(), "thickness_in_mm": 140}}),
            whitelist(),
        )
        line = next(option for option in stated.measures[0].options if option.name == "thickness_in_mm")
        assert line.status is ReportStatus.USED
        assert stated.layers[0].thickness_in_mm == 140
        assert not stated.layers[0].thickness_defaulted
        assert stated.measures[0].status is measure_status

        absent = apply(anchor(), measures_of(ProbeSet.package(measure_id)), whitelist())
        default = LayerDefaults.thickness_of(measure_id)
        line = next(option for option in absent.measures[0].options if option.name == "thickness_in_mm")
        assert line.status is ReportStatus.DEFAULTED
        assert line.note == f"absent from the request; the translator's default for {measure_id} is {default} mm"
        assert absent.layers[0].thickness_in_mm == default
        assert absent.layers[0].thickness_defaulted
        assert absent.measures[0].status is measure_status

    def test_a_planned_cavity_fill_without_an_extent_fills_the_cavity_and_says_so(self) -> None:
        """Contract 7df3b02: a plan that leaves the extent unset fills the cavity; the extent's line is defaulted and names the width."""
        applied = apply(anchor(), measures_of({"id": "cavity_wall_insulation", "options": {"material": ProbeSet.material()}}), whitelist())

        default = LayerDefaults.thickness_of("cavity_wall_insulation")
        assert (applied.layers[0].thickness_in_mm, applied.layers[0].thickness_defaulted) == (default, True)
        options = {option.name: option for option in applied.measures[0].options}
        assert "thickness_in_mm" not in options, "a cavity fill has no thickness option since contract 7df3b02"
        assert options["fill_extent_in_percent"].status is ReportStatus.USED, "the catalogue reads an unset extent as a full cavity"
        assert f"the plan fills the cavity (the catalogue's note): the translator's default cavity width for cavity_wall_insulation, {default} mm" in (
            options["fill_extent_in_percent"].note or ""
        )
        assert applied.measures[0].status is ReportStatus.USED

    def test_a_planned_cavity_fills_extent_scales_the_default_width(self) -> None:
        """The default width stands for the cavity: filled to 40 % it is a 40 mm layer, and the measure is used."""
        applied = apply(
            anchor(),
            measures_of({"id": "cavity_wall_insulation", "options": {"material": ProbeSet.material(), "fill_extent_in_percent": 40}}),
            whitelist(),
        )

        default = LayerDefaults.thickness_of("cavity_wall_insulation")
        assert applied.layers[0].thickness_in_mm == round(default * 0.4)
        assert applied.layers[0].thickness_defaulted
        options = {option.name: option for option in applied.measures[0].options}
        assert options["fill_extent_in_percent"].status is ReportStatus.USED
        assert f"{default} mm x 40 / 100 = 40 mm" in (options["fill_extent_in_percent"].note or "")
        assert applied.measures[0].status is ReportStatus.USED

    def test_a_full_cavity_fill_extent_writes_what_a_plan_without_one_writes(self) -> None:
        """Unset, the plan fills the cavity (the catalogue's note), so 100 % is the same layer and the same U-value."""
        full = apply(
            anchor(),
            measures_of({"id": "cavity_wall_insulation", "options": {"material": ProbeSet.material(), "fill_extent_in_percent": 100}}),
            whitelist(),
        )
        unset = apply(anchor(), measures_of({"id": "cavity_wall_insulation", "options": {"material": ProbeSet.material()}}), whitelist())

        assert full.layers == unset.layers
        assert full.house == unset.house

    @pytest.mark.parametrize("extent, thickness_in_mm", [(100, 100), (40, 40), (33.5, 34), (0.4, 1)])
    def test_a_planned_cavity_fill_is_at_least_one_millimetre_thick(self, extent: float, thickness_in_mm: int) -> None:
        """The default 100 mm cavity times the extent, to the millimetre and at least 1 mm, the catalogue's "at least 1"."""
        applied = apply(
            anchor(),
            measures_of({"id": "cavity_wall_insulation", "options": {"material": ProbeSet.material(), "fill_extent_in_percent": extent}}),
            whitelist(),
        )

        assert applied.layers[0].thickness_in_mm == thickness_in_mm
        line = next(option for option in applied.measures[0].options if option.name == "fill_extent_in_percent")
        assert f"= {thickness_in_mm} mm, at least 1 mm" in (line.note or "")

    @pytest.mark.parametrize("width_in_mm, extent, thickness_in_mm", [(150, 50, 75), (60, 50, 30), (60, None, 60)])
    def test_a_planned_cavity_fill_fills_the_facades_stated_width(self, width_in_mm: int, extent: Optional[float], thickness_in_mm: int) -> None:
        """The catalogue's note: the fill is cavity_width_in_mm times its extent, the whole width without one."""
        house = anchor_house()
        house["building"]["facade"]["cavity_width_in_mm"] = width_in_mm
        options: Dict[str, Any] = {"material": ProbeSet.material()}
        if extent is not None:
            options["fill_extent_in_percent"] = extent

        applied = apply(request_of(house), measures_of({"id": "cavity_wall_insulation", "options": options}), whitelist())

        assert (applied.layers[0].thickness_in_mm, applied.layers[0].thickness_defaulted) == (thickness_in_mm, True)
        line = next(option for option in applied.measures[0].options if option.name == "fill_extent_in_percent")
        assert line.status is ReportStatus.USED
        assert f"the facade's stated cavity_width_in_mm, {width_in_mm} mm" in (line.note or "")

    @pytest.mark.parametrize(
        "measure_id",
        ["cavity_wall_insulation", "basement_internal_insulation", "top_floor_ceiling_insulation"],
    )
    def test_the_three_formerly_option_less_measures_use_the_requests_material(self, measure_id: str) -> None:
        """Contract PR #10 gave them a ``material`` option; the translator no longer picks one.

        Until then none of the three had a ``material`` option (``cavity_wall_insulation`` had
        only ``thickness_in_mm``), and the translator used a fixed material and reported the
        measure ``approximated``. The layer now carries the request's own material, the option is
        ``used``, and the material is no approximation. The measure is ``used`` too, except the
        basement wall measure, which is ``approximated`` for its element alone.
        """
        applied = apply(anchor(), measures_of({"id": measure_id, "options": {"material": "stone_wool"}}), whitelist())

        assert applied.layers[0].material.asp_id == "stone_wool"
        assert applied.layers[0].material.thermal_conductivity_w_mk == 0.0425, "the midpoint of the row's 0.035-0.050"
        line = next(option for option in applied.measures[0].options if option.name == "material")
        assert line.status is ReportStatus.USED
        assert "translator uses" not in (applied.measures[0].note or "")
        if MeasureRegistry.INSULATION[measure_id].stand_in_note is None:
            assert applied.measures[0].status is ReportStatus.USED
        else:
            assert applied.measures[0].note == MeasureRegistry.BASEMENT_WALL_NOTE

    @pytest.mark.parametrize("measure_id", ["basement_internal_insulation", "basement_external_insulation"])
    def test_a_basement_wall_measure_is_a_floor_layer_reported_approximated(self, measure_id: str) -> None:
        """The catalogue gives the basement walls no envelope block, and HiSim's building no element.

        Example: ``basement_external_insulation`` lowers the floor's U-value as before, and its line
        is ``approximated`` with the note that names the floor as the stand-in.
        """
        applied = apply(anchor(), measures_of(ProbeSet.package(measure_id)), whitelist())

        assert applied.layers[0].element is ThermalElement.FLOOR
        assert applied.measures[0].status is ReportStatus.APPROXIMATED
        assert applied.measures[0].note == MeasureRegistry.BASEMENT_WALL_NOTE
        assert applied.measures[0].targets == ["Building.config.floor_u_value_in_watt_per_m2_per_kelvin"]

    def test_a_material_that_names_no_row_is_a_translator_error(self) -> None:
        """The request checks refuse it first (``material.unknown``), so reaching the translator with one is exit 3."""
        measure = Measure(id="external_insulation", options={CatalogueTable.MATERIAL: "EPS"})

        with pytest.raises(TranslatorError) as raised:
            apply(anchor(), (measure,), whitelist())
        assert "without a material row (got 'EPS')" in raised.value.message

    def test_the_element_note_carries_the_arithmetic_with_its_numbers(self) -> None:
        """A reader has to be able to redo the division, which is what the note is for."""
        applied = apply(
            anchor(),
            measures_of({"id": "external_insulation", "options": {
                "material": ProbeSet.material(), "thickness_in_mm": 120}}),
            whitelist(),
        )

        note = applied.element_note(applied.layers[0].element)
        assert note is not None
        assert "1/(1/1.78 + 0.12/0.0355)" in note


@pytest.mark.base
class TestTheNewInsulationMeasuresOfRouteE:
    """The thermal plaster and the room in the roof add a layer; the foundation edge stays listed (step 4g)."""

    def test_a_thermal_plaster_is_a_layer_inside_the_facade_at_the_proposed_default(self) -> None:
        """No thickness stated: 30 mm of the plaster's row in series on the mockup's 1.78 W/(m2K) facade.

        The default is the value calculation-request.md §7.7 proposes, and its line says that the
        owner has still to review it.
        """
        applied = apply(anchor(), measures_of(ProbeSet.package("internal_thermal_plaster_insulation")), whitelist())

        layer = applied.layers[0]
        assert (layer.element, layer.placement, layer.thickness_in_mm) == (ThermalElement.FACADE, "external_wall_internal", 30)
        expected = 1 / (1 / 1.78 + 0.030 / layer.material.thermal_conductivity_w_mk)
        assert applied.house["building"]["facade"]["u_value_in_watt_per_m2_per_kelvin"] == pytest.approx(expected)
        line = next(option for option in applied.measures[0].options if option.name == "thickness_in_mm")
        assert line.status is ReportStatus.DEFAULTED
        assert "is 30 mm (default proposed by calculation-request.md §7.7, TO BE REVIEWED by the owner)" in (line.note or "")
        assert applied.measures[0].status is ReportStatus.USED

    def test_a_stated_thickness_is_used_and_names_no_default(self) -> None:
        """A plan stating its thickness reads it, like every other insulation measure."""
        entry = {"id": "internal_thermal_plaster_insulation", "options": {
            "material": "lime_cork_clay_based_insulating_plaster", "thickness_in_mm": 50}}

        applied = apply(anchor(), measures_of(entry), whitelist())

        assert applied.layers[0].thickness_in_mm == 50
        line = next(option for option in applied.measures[0].options if option.name == "thickness_in_mm")
        assert (line.status, line.note) == (ReportStatus.USED, None)

    def test_a_room_in_the_roof_is_one_approximated_layer_on_the_roof(self) -> None:
        """150 mm on the whole roof element; the measure says what that leaves out and how it is priced."""
        applied = apply(anchor(), measures_of(ProbeSet.package("room_in_roof_insulation")), whitelist())

        layer = applied.layers[0]
        assert (layer.element, layer.placement, layer.thickness_in_mm) == (ThermalElement.ROOF, "roof_between_rafter", 150)
        expected = 1 / (1 / 0.4 + 0.150 / layer.material.thermal_conductivity_w_mk)
        assert applied.house["building"]["roof"]["u_value_in_watt_per_m2_per_kelvin"] == pytest.approx(expected)
        thickness = next(option for option in applied.measures[0].options if option.name == "thickness_in_mm")
        assert thickness.status is ReportStatus.DEFAULTED
        assert "is 150 mm (default proposed by calculation-request.md §7.7, TO BE REVIEWED by the owner)" in (thickness.note or "")
        line = applied.measures[0]
        assert line.status is ReportStatus.APPROXIMATED
        assert line.note == MeasureRegistry.INSULATION["room_in_roof_insulation"].stand_in_note
        assert (line.note or "").startswith("modelled as one layer on the whole roof element")
        assert "gable and knee walls" in (line.note or "") and "RoofInsulationBetweenJoists" in (line.note or "")

    @pytest.mark.parametrize("measure_id", ["internal_thermal_plaster_insulation", "room_in_roof_insulation"])
    def test_the_buildings_own_layer_writes_nothing(self, measure_id: str) -> None:
        """As for every existing layer (hisim-route-e-existing-layers-8b5d): the element keeps its value."""
        inventory = copy.deepcopy(ContractFiles.request_mockup()["home_inventory"])
        stated = copy.deepcopy(inventory)
        stated["already_performed_measures"][measure_id] = {"material": ProbeSet.material_for(measure_id), "thickness_in_mm": 40}

        assert InventoryHouse.of(stated) == InventoryHouse.of(inventory)

    def test_a_foundation_edge_writes_nothing_and_is_listed(self) -> None:
        """EN ISO 13370 gives edge insulation as a perimeter correction the request has no inputs for."""
        entry = {"id": "external_foundation_insulation", "options": {"material": "cellular_glass_boards"}}

        applied = apply(anchor(), measures_of(entry), whitelist())

        assert not applied.layers
        assert applied.house == anchor_house()
        assert applied.measures[0].status is ReportStatus.NOT_IMPLEMENTED_YET
        assert "EN ISO 13370" in (applied.measures[0].note or "")


@pytest.mark.base
class TestOpenings:
    """Windows and doors take their U-value from the expert option or from the table."""

    def test_a_replaced_window_without_an_expert_value_uses_the_table(self) -> None:
        """Two panes without a coating is 1.4 W/(m2K) in the translator's own table."""
        applied = apply(
            anchor(),
            measures_of(
                {
                    "id": "windows",
                    "options": {"glazing_panes": 3, "frame_material": "wood", "low_emissivity_coating": True},
                }
            ),
            whitelist(),
        )

        window = applied.house["building"]["window"]
        assert window["u_value_in_watt_per_m2_per_kelvin"] == OpeningUValues.window(3, True)
        assert applied.measures[0].status is ReportStatus.APPROXIMATED

    def test_an_expert_u_value_wins_over_the_table(self) -> None:
        """The only way to get a ``used`` line out of a replacement is to state the number."""
        applied = apply(
            anchor(),
            measures_of(
                {
                    "id": "windows",
                    "options": {
                        "glazing_panes": 3,
                        "frame_material": "wood",
                        "low_emissivity_coating": True,
                        "u_value_in_watt_per_m2_per_kelvin": 0.62,
                    },
                }
            ),
            whitelist(),
        )

        assert applied.house["building"]["window"]["u_value_in_watt_per_m2_per_kelvin"] == 0.62
        line = next(
            option
            for option in applied.measures[0].options
            if option.name == "u_value_in_watt_per_m2_per_kelvin"
        )
        assert line.status is ReportStatus.USED

    def test_a_replaced_door_takes_its_value_from_the_pane_count(self) -> None:
        """A solid door and a glazed one are different doors, which the table knows."""
        applied = apply(
            anchor(),
            measures_of({"id": "external_doors", "options": {"glazing_panes": 0, "frame_material": "wood"}}),
            whitelist(),
        )

        assert applied.house["building"]["door"]["u_value_in_watt_per_m2_per_kelvin"] == OpeningUValues.door(0)

    @pytest.mark.parametrize(
        "measure_id, options, element, u_value_in_watt_per_m2_per_kelvin",
        [
            ("windows", {"glazing_panes": 2, "low_emissivity_coating": False}, "window", 1.4),
            ("windows", {"glazing_panes": 2, "low_emissivity_coating": True}, "window", 1.1),
            ("windows", {"glazing_panes": 3, "low_emissivity_coating": False}, "window", 0.8),
            ("windows", {"glazing_panes": 3, "low_emissivity_coating": True}, "window", 0.7),
            ("external_doors", {"glazing_panes": 0}, "door", 1.4),
            ("external_doors", {"glazing_panes": 2}, "door", 1.8),
            ("external_doors", {"glazing_panes": 3}, "door", 1.2),
        ],
    )
    def test_the_rows_without_single_glazing_are_those_of_section_4_2(
        self, measure_id: str, options: Dict[str, Any], element: str, u_value_in_watt_per_m2_per_kelvin: float
    ) -> None:
        """Adding the single-glazed rows changed none of the others (calculation-request.md §4.2, §7.7)."""
        stated = {**options, "frame_material": "wood"}

        applied = apply(anchor(), measures_of({"id": measure_id, "options": stated}), whitelist())

        assert applied.house["building"][element]["u_value_in_watt_per_m2_per_kelvin"] == u_value_in_watt_per_m2_per_kelvin

    @pytest.mark.parametrize("measure_id, element", [("windows", "window"), ("external_doors", "door")])
    def test_single_glazing_without_an_expert_value_takes_the_single_glazed_row(self, measure_id: str, element: str) -> None:
        """Contract 12da9bb added one pane; DEAP Table 2.28 gives 4.8 W/(m2K) for a single-glazed window or door."""
        options: Dict[str, Any] = {"glazing_panes": 1, "frame_material": "wood"}
        if measure_id == "windows":
            options["low_emissivity_coating"] = False

        applied = apply(anchor(), measures_of({"id": measure_id, "options": options}), whitelist())

        assert applied.house["building"][element]["u_value_in_watt_per_m2_per_kelvin"] == 4.8
        panes = next(option for option in applied.measures[0].options if option.name == "glazing_panes")
        assert panes.status is ReportStatus.USED
        assert applied.measures[0].status is ReportStatus.APPROXIMATED

    def test_single_glazing_with_a_coating_takes_the_uncoated_row_as_a_stand_in_and_says_so(self) -> None:
        """The table's source has no coated single pane; the uncoated 4.8 W/(m2K) stands in, approximated, a bound only for wood or PVC-U."""
        applied = apply(
            anchor(),
            measures_of({"id": "windows", "options": {"glazing_panes": 1, "frame_material": "wood", "low_emissivity_coating": True}}),
            whitelist(),
        )

        assert applied.house["building"]["window"]["u_value_in_watt_per_m2_per_kelvin"] == 4.8
        options = {option.name: option for option in applied.measures[0].options}
        assert options["glazing_panes"].status is ReportStatus.USED
        assert options["low_emissivity_coating"].status is ReportStatus.APPROXIMATED
        assert "gives no coated single pane, and a coating only lowers the U-value, so for a wood or PVC-U frame 4.8 W/(m2K) is an upper bound" in (
            options["low_emissivity_coating"].note or ""
        )
        assert applied.measures[0].status is ReportStatus.APPROXIMATED

    @pytest.mark.parametrize("coating", [False, True])
    def test_single_glazing_with_an_expert_value_takes_the_value(self, coating: bool) -> None:
        """The stated U-value carries the whole window, whatever the pane count; 5.7 differs from the table's 4.8."""
        applied = apply(
            anchor(),
            measures_of({"id": "windows", "options": {
                "glazing_panes": 1, "frame_material": "wood", "low_emissivity_coating": coating,
                "u_value_in_watt_per_m2_per_kelvin": 5.7}}),
            whitelist(),
        )

        assert applied.house["building"]["window"]["u_value_in_watt_per_m2_per_kelvin"] == 5.7
        coating_line = next(option for option in applied.measures[0].options if option.name == "low_emissivity_coating")
        assert coating_line.status is ReportStatus.USED


@pytest.mark.base
class TestReplacementsAndRemovals:
    """The measures whose effect is "this is now a different device", and the one that removes."""

    def test_a_new_generator_removes_what_described_the_old_one(self) -> None:
        """Flow temperature, installation year and rated SCOPs all go with it."""
        house = anchor_house()
        house["heating"].update(
            {
                "flow_temperature_in_celsius": 70,
                "heatpump_scop_en14825_w35": 4.6,
                "heatpump_scop_en14825_w55": 3.4,
            }
        )

        applied = apply(
            request_of(house),
            measures_of({"id": "heating_system", "options": {"type_of_system": "air_source_heat_pump"}}),
            whitelist(),
        )

        assert applied.house["heating"] == {"type_of_system": "air_source_heat_pump"}
        assert "removed" in (applied.measures[0].note or "")

    def test_a_new_pv_system_replaces_the_old_one_whole(self) -> None:
        """The records are the whole installation after the measure: nothing of the old system is kept.

        A plan's record naming no face orients nothing, so the old orientation goes too and the
        translator's default faces the new system south; the ``faces`` line says so, ``defaulted``.
        """
        house = anchor_house()
        house["pv_system"] = {"power_in_watt": 3000, "azimuth": 200, "tilt": 25}

        applied = apply(
            request_of(house),
            measures_of({"id": "photovoltaic_system", "options": {"faces": [{"power_in_watt": 5000}]}}),
            whitelist(),
        )

        assert applied.house["pv_system"] == {"power_in_watt": 5000.0}
        [line] = applied.measures[0].options
        assert (line.name, line.status, line.note) == ("faces", ReportStatus.DEFAULTED, MeasureRegistry.UNKNOWN_FACE_NOTE)
        assert applied.measures[0].status is ReportStatus.APPROXIMATED, "faces is a basic option, and its orientation was defaulted"

    def test_a_storage_heater_is_written_as_its_stand_in_and_says_so(self) -> None:
        """Contract 12da9bb: the house block has no electric_storage_heater, so direct electric heating stands in."""
        applied = apply(
            anchor(),
            measures_of({"id": "heating_system", "options": {"type_of_system": "electric_storage_heater"}}),
            whitelist(),
        )

        assert applied.house["heating"]["type_of_system"] == "electric_heating"
        line = next(option for option in applied.measures[0].options if option.name == "type_of_system")
        assert line.status is ReportStatus.NOT_IMPLEMENTED_YET
        assert "modelled as direct electric heating" in (line.note or "")

    def test_warm_air_heating_renews_the_emitters_the_house_has(self) -> None:
        """No warm-air emitter: the house keeps its type and gets new emitters of it, as the cost engine buys."""
        applied = apply(
            anchor(),
            measures_of({"id": "heat_distribution_system", "options": {"type_of_system": "warm_air_heating"}}),
            whitelist(),
        )

        assert applied.house["heat_distribution"]["type_of_system"] == anchor_house()["heat_distribution"]["type_of_system"]
        assert "heat_distribution.type_of_system" in applied.written_paths
        line = next(option for option in applied.measures[0].options if option.name == "type_of_system")
        assert line.status is ReportStatus.NOT_IMPLEMENTED_YET
        assert "modelled as new emitters" in (line.note or "")

    def test_a_new_battery_replaces_the_old_one_entirely(self) -> None:
        """The measure states the new battery; nothing of the old one survives."""
        house = anchor_house()
        house["battery"] = {"custom_battery_capacity_generic_in_kilowatt_hour": 5, "installation_year": 2015}

        applied = apply(
            request_of(house),
            measures_of({"id": "battery_system", "options": {"capacity_in_kwh": 10, "power_in_watt": 4000}}),
            whitelist(),
        )

        assert applied.house["battery"] == {
            "custom_battery_capacity_generic_in_kilowatt_hour": 10.0,
            "power_in_watt": 4000.0,
        }
        options = {option.name: option.status for option in applied.measures[0].options}
        assert options == {"capacity_in_kwh": ReportStatus.USED, "power_in_watt": ReportStatus.USED}
        assert applied.measures[0].status is ReportStatus.USED

    def test_an_absent_battery_power_is_the_catalogue_s_half_c_rule(self) -> None:
        """The catalogue: power from the capacity at 0.5 C when unset; reported defaulted with the rule."""
        applied = apply(
            anchor(),
            measures_of({"id": "battery_system", "options": {"capacity_in_kwh": 8}}),
            whitelist(),
        )

        assert applied.house["battery"] == {"custom_battery_capacity_generic_in_kilowatt_hour": 8.0}
        line = next(option for option in applied.measures[0].options if option.name == "power_in_watt")
        assert line.status is ReportStatus.DEFAULTED
        assert "0.5 C" in (line.note or "") and "500 W per kWh" in (line.note or "")
        assert applied.measures[0].status is ReportStatus.USED

    def test_an_absent_battery_capacity_is_read_back_from_a_stated_power(self) -> None:
        """The same 0.5 C rule, the other way round: 3000 W is a 6 kWh battery."""
        applied = apply(
            anchor(),
            measures_of({"id": "battery_system", "options": {"power_in_watt": 3000}}),
            whitelist(),
        )

        assert applied.house["battery"] == {
            "custom_battery_capacity_generic_in_kilowatt_hour": 6.0,
            "power_in_watt": 3000.0,
        }
        line = next(option for option in applied.measures[0].options if option.name == "capacity_in_kwh")
        assert line.status is ReportStatus.DEFAULTED

    def test_a_battery_measures_state_of_health_goes_beside_the_rated_capacity(self) -> None:
        """The house model keeps the rated capacity, which the cost engine prices; the translator applies the share."""
        applied = apply(
            anchor(),
            measures_of({"id": "battery_system", "options": {"capacity_in_kwh": 10, "state_of_health_in_percent": 80}}),
            whitelist(),
        )

        assert applied.house["battery"] == {"custom_battery_capacity_generic_in_kilowatt_hour": 10.0, "state_of_health_in_percent": 80.0}
        line = next(option for option in applied.measures[0].options if option.name == "state_of_health_in_percent")
        assert (line.status, line.note) == (ReportStatus.USED, MeasureRegistry.HEALTH_NOTE)
        assert applied.measures[0].status is ReportStatus.USED

    def test_a_planned_collector_writes_its_share_of_the_face_and_the_faces_orientation(self) -> None:
        """10 % of the mockup's 76 m² south face is 7.6 m² facing 180° at 30°, each a target of the measure; the power is listed."""
        applied = apply(
            anchor(),
            measures_of({"id": "solar_thermal_system", "options": {
                "supplies": "dhw_only", "faces": [{"azimuth_in_degree": 180, "tilt_in_degree": 30, "used_area_in_percent": 10, "power_in_watt": 5000}]}}),
            whitelist(),
        )

        assert applied.house["solar_thermal_system"] == {"supplies": "dhw_only", "area_m2": 7.6, "azimuth": 180, "tilt": 30}
        statuses = {option.name: option.status for option in applied.measures[0].options}
        assert statuses["faces"] is ReportStatus.USED
        assert statuses["faces.power_in_watt"] is ReportStatus.NOT_IMPLEMENTED_YET
        assert applied.measures[0].status is ReportStatus.USED, "supplies is advanced since contract a2dc2f4 and decides nothing"
        assert {"SolarThermalSystem.config.area_m2", "SolarThermalSystem.config.azimuth", "SolarThermalSystem.config.tilt"} <= set(
            applied.measures[0].targets
        )

    def test_a_planned_collector_keeps_the_buildings_collector_unless_it_states_records(self) -> None:
        """A plan without ``faces`` keeps the building's area and orientation; one with records replaces them whole."""
        house = anchor_house()
        house["solar_thermal_system"] = {"supplies": "dhw_only", "area_m2": 4, "azimuth": 200, "tilt": 40}

        kept = apply(request_of(house), measures_of({"id": "solar_thermal_system", "options": {"supplies": "dhw_only"}}), whitelist())
        replaced = apply(
            request_of(house),
            measures_of({"id": "solar_thermal_system", "options": {"faces": [{"power_in_watt": 3000}]}}),
            whitelist(),
        )

        assert kept.house["solar_thermal_system"] == {"supplies": "dhw_only", "area_m2": 4, "azimuth": 200, "tilt": 40}
        assert replaced.house["solar_thermal_system"] == {"supplies": "dhw_only"}, "a power-only record gives no area and no face"
        line = next(option for option in replaced.measures[0].options if option.name == "faces")
        assert line.status is ReportStatus.DEFAULTED
        assert line.note == f"{MeasureRegistry.COLLECTOR_AREA_UNKNOWN_NOTE}; {MeasureRegistry.COLLECTOR_UNKNOWN_FACE_NOTE}"

    def test_a_battery_measure_stating_neither_number_is_sized_like_the_frontend_sizes_one(self) -> None:
        """One day of the simulated household's electricity, and the measure says it approximated."""
        applied = apply(anchor(), measures_of({"id": "battery_system", "options": {}}), whitelist())

        assert applied.house["battery"] == {"days_to_cover": BatteryLaw.DAYS_TO_COVER_WHEN_UNSIZED}
        assert applied.measures[0].status is ReportStatus.APPROXIMATED
        statuses = {option.name: option.status for option in applied.measures[0].options}
        assert statuses == {"capacity_in_kwh": ReportStatus.DEFAULTED, "power_in_watt": ReportStatus.DEFAULTED}


@pytest.mark.base
class TestTheWhitelistIsAskedOfTheRenovatedHouse:
    """``when`` is evaluated after the package, not before it."""

    def test_a_dhw_heat_pump_is_the_space_heating_one_when_the_package_installs_a_heat_pump(self) -> None:
        """The generator the request had is a gas boiler; the package makes it a heat pump.

        The heat pump then makes the hot water too, which stands in for a separate one
        (hisim-7hq9): the value is approximated with a substitution sentence, not used.
        """
        applied = apply(
            anchor(),
            measures_of(
                {"id": "heating_system", "options": {"type_of_system": "air_source_heat_pump"}},
                {"id": "hot_water_system", "options": {"type_of_system": "exhaust_air_heat_pump_water_heater"}},
            ),
            whitelist(),
        )

        assert applied.house["hot_water"]["supply"] == "separate_heat_pump"
        supply = next(
            option for option in applied.measures[1].options if option.name == "type_of_system"
        )
        assert supply.status is ReportStatus.APPROXIMATED
        assert supply.note == SelectsNothing.HOT_WATER_SEPARATE_HEAT_PUMP
        assert "modelled as" in supply.note
        assert applied.measures[1].status is ReportStatus.APPROXIMATED

    def test_the_same_measure_is_not_implemented_on_a_boiler_house(self) -> None:
        """No separate domestic-hot-water heat pump component exists for a boiler."""
        applied = apply(
            anchor(),
            measures_of({"id": "hot_water_system", "options": {"type_of_system": "outdoor_air_heat_pump_water_heater"}}),
            whitelist(),
        )

        supply = next(option for option in applied.measures[0].options if option.name == "type_of_system")
        assert supply.status is ReportStatus.NOT_IMPLEMENTED_YET
        assert supply.note == "No separate domestic-hot-water heat pump component."

    def test_a_listed_solar_thermal_system_records_no_targets(self) -> None:
        """An oil boiler has no recorded collector wiring, so the measure is listed and acts on nothing."""
        house = anchor_house()
        house["heating"]["type_of_system"] = "conventional_oil_heating"
        before = copy.deepcopy(house)
        applied = apply(
            request_of(house),
            measures_of({"id": "solar_thermal_system", "options": {"supplies": "dhw_only"}}),
            whitelist(),
        )

        line = applied.measures[0]
        assert line.status is ReportStatus.NOT_IMPLEMENTED_YET
        assert line.note == "No recorded solar-thermal wiring for this generator; the collector is left out."
        assert line.targets == []
        assert line.options
        assert all(option.status is ReportStatus.NOT_IMPLEMENTED_YET for option in line.options)
        assert all(option.note == line.note for option in line.options)
        assert applied.house == before
        assert not applied.layers
        assert not applied.written_paths
        assert not applied.removed_paths
        assert not applied.occurrences

    def test_a_listed_measure_resets_every_option_line_it_defaulted(self) -> None:
        """An unset option defaulted before the measure-level entry must not stay defaulted beside it."""
        house = anchor_house()
        house["heating"]["type_of_system"] = "conventional_oil_heating"
        applied = apply(
            request_of(house),
            measures_of({"id": "solar_thermal_system", "options": {}}),
            whitelist(),
        )

        line = applied.measures[0]
        assert line.status is ReportStatus.NOT_IMPLEMENTED_YET
        assert [option.name for option in line.options] == ["supplies"]
        assert line.options[0].status is ReportStatus.NOT_IMPLEMENTED_YET
        assert line.options[0].note == line.note

    def test_a_listed_measure_discards_its_house_writes_beside_an_acted_on_measure(self) -> None:
        """The loop keeps a listed measure's writes out of a mixed package while keeping the acted-on change."""
        house = anchor_house()
        house["solar_thermal_system"] = {"supplies": "dhw_only", "area_m2": 4.0, "azimuth": 180, "tilt": 30}
        before = copy.deepcopy(house)
        expected = copy.deepcopy(house)
        expected["heating"] = {"type_of_system": "condensing_oil_heating"}
        applied = apply(
            request_of(house),
            measures_of(
                {"id": "heating_system", "options": {"type_of_system": "condensing_oil_heating"}},
                {"id": "solar_thermal_system", "options": {"supplies": "dhw_only"}},
            ),
            whitelist(),
        )

        assert applied.house == expected
        assert difference(before, applied.house) == {"heating.type_of_system", "heating.installation_year"}
        assert not any(path.startswith("solar_thermal_system") for path in applied.written_paths)
        assert not any(layer.measure_id == "solar_thermal_system" for layer in applied.layers)
        assert [measure.id for measure in applied.occurrences] == ["heating_system"]
        listed = applied.measures[1]
        assert listed.status is ReportStatus.NOT_IMPLEMENTED_YET
        assert listed.targets == []
        assert all(option.status is ReportStatus.NOT_IMPLEMENTED_YET for option in listed.options)

    def test_a_listed_measure_discards_its_house_writes_and_occurrence(self) -> None:
        """No measure the whitelist matches at measure level leaves a block or counts as planned."""
        house = anchor_house()
        house.pop("temperature_control", None)
        before = copy.deepcopy(house)
        applied = apply(
            request_of(house),
            measures_of({"id": "temperature_control_system", "options": {"type_of_system": "smart_heating_control_system"}}),
            whitelist(),
        )

        line = applied.measures[0]
        assert line.status is ReportStatus.NOT_IMPLEMENTED_YET
        assert line.targets == []
        assert applied.house == before
        assert not applied.occurrences

    def test_the_supply_every_twin_simulates_selects_nothing(self) -> None:
        """A cylinder the generator heats is what every twin does anyway, so it is no ``used``."""
        applied = apply(
            anchor(),
            measures_of({"id": "hot_water_system", "options": {"type_of_system": "from_space_heating_cylinder"}}),
            whitelist(),
        )

        assert applied.house["hot_water"]["supply"] == "together_with_heating_system"
        supply = next(option for option in applied.measures[0].options if option.name == "type_of_system")
        assert supply.status is ReportStatus.APPROXIMATED
        assert supply.note == SelectsNothing.HOT_WATER_TOGETHER
        assert "modelled as" not in supply.note

    def test_a_combi_boiler_is_modelled_as_a_cylinder(self) -> None:
        """The twin heats a store; a combi heats the tap water as it flows, so it is a stand-in."""
        applied = apply(
            anchor(),
            measures_of({"id": "hot_water_system", "options": {"type_of_system": "from_space_heating_combi"}}),
            whitelist(),
        )

        assert applied.house["hot_water"]["supply"] == "together_with_heating_system"
        supply = next(option for option in applied.measures[0].options if option.name == "type_of_system")
        assert (supply.status, supply.note) == (ReportStatus.APPROXIMATED, SelectsNothing.HOT_WATER_COMBI)

    @pytest.mark.parametrize("system", sorted(
        set(CatalogueTable.option("hot_water_system", "type_of_system").values or ())  # type: ignore[union-attr]
        - set(MeasureRegistry.HOT_WATER_SUPPLY_BY_TYPE)
    ))
    def test_a_hot_water_system_with_no_supply_value_writes_nothing_and_is_listed(self, system: str) -> None:
        """Gas and oil storage, the instantaneous heaters and district heating have no supply value.

        The house loses the supply its own system stated, which the planned one replaces, and keeps the rest of its
        hot-water block.
        """
        applied = apply(
            anchor(),
            measures_of({"id": "hot_water_system", "options": {"type_of_system": system}}),
            whitelist(),
        )

        assert applied.house["hot_water"] == {key: value for key, value in anchor_house()["hot_water"].items() if key != "supply"}
        line = next(option for option in applied.measures[0].options if option.name == "type_of_system")
        assert line.status is ReportStatus.NOT_IMPLEMENTED_YET
        assert line.note
        assert applied.measures[0].targets == []

    def test_a_hot_water_system_with_no_supply_value_removes_the_old_supply(self) -> None:
        """The old supply described the system the plan removes, so it does not stay in the house.

        Example: an air-source heat-pump house with a ``separate_heat_pump`` that installs a
        ``gas_storage_water_heater`` loses ``hot_water.supply``, and the measure says so.
        """
        house = anchor_house()
        house["heating"]["type_of_system"] = "air_source_heat_pump"
        house["hot_water"] = {"supply": "separate_heat_pump"}

        applied = apply(
            request_of(house),
            measures_of({"id": "hot_water_system", "options": {"type_of_system": "gas_storage_water_heater"}}),
            whitelist(),
        )

        assert applied.house["hot_water"] == {}
        assert applied.removed_paths == ("hot_water.supply",)
        assert applied.measures[0].note == (
            "removed the house's hot_water.supply: it described the hot-water system this measure replaces"
        )
        assert applied.measures[0].targets == []

    @pytest.mark.parametrize(
        "supplies, status, note",
        [
            ("dhw_only", ReportStatus.APPROXIMATED, SelectsNothing.SOLAR_THERMAL_DHW_ONLY),
            (
                "dhw_and_space_heating",
                ReportStatus.NOT_IMPLEMENTED_YET,
                "The collector is wired to the hot-water storage only; modelled as dhw_only.",
            ),
        ],
    )
    def test_the_collectors_supplies_select_nothing(self, supplies: str, status: ReportStatus, note: str) -> None:
        """Both solar-thermal twins feed the hot-water storage alone (hisim-l56w)."""
        applied = apply(
            anchor(),
            measures_of({"id": "solar_thermal_system", "options": {"supplies": supplies}}),
            whitelist(),
        )

        line = next(option for option in applied.measures[0].options if option.name == "supplies")
        assert (line.status, line.note) == (status, note)
        assert applied.measures[0].status is ReportStatus.USED, "supplies is an advanced option since contract a2dc2f4"

    def test_a_collector_without_supplies_is_read_as_dhw_only(self) -> None:
        """The catalogue's default: "Unset, it is read as dhw_only"; the line is ``defaulted``."""
        applied = apply(anchor(), measures_of({"id": "solar_thermal_system", "options": {}}), whitelist())

        assert applied.house["solar_thermal_system"]["supplies"] == "dhw_only"
        line = next(option for option in applied.measures[0].options if option.name == "supplies")
        assert line.status is ReportStatus.DEFAULTED
        assert line.note == MeasureRegistry.SOLAR_THERMAL_DEFAULT_NOTE.format(default="dhw_only")
        assert applied.measures[0].targets == ["groups.solar_thermal.enabled"]

    def test_a_plan_without_a_heating_setpoint_keeps_the_houses(self) -> None:
        """The catalogue: "A plan that leaves it unset keeps the heating setpoint in place".

        Nothing is written and no target is named; the line is ``defaulted`` with the setpoint the
        house keeps, and the cooling setpoint the plan states is listed as before.
        """
        before = anchor_house()

        applied = apply(
            request_of(before),
            measures_of({"id": "temperature_setpoints", "options": {"cooling_setpoint_in_celsius": 25}}),
            whitelist(),
        )

        assert applied.house == before
        assert applied.measures[0].targets == []
        lines = {option.name: option for option in applied.measures[0].options}
        heating = lines["heating_setpoint_in_celsius"]
        assert heating.status is ReportStatus.DEFAULTED
        assert heating.note == MeasureRegistry.SETPOINT_KEPT_NOTE.format(
            kept=before["building"]["set_heating_temperature_in_celsius"]
        )
        assert lines["cooling_setpoint_in_celsius"].status is ReportStatus.NOT_IMPLEMENTED_YET

    def test_an_installation_year_is_recorded_and_carries_its_note(self) -> None:
        """Most measures have it and no HiSim parameter takes it."""
        applied = apply(
            anchor(),
            measures_of(
                {"id": "battery_system", "options": {"capacity_in_kwh": 8, "installation_year": 2020}}
            ),
            whitelist(),
        )

        line = next(
            option for option in applied.measures[0].options if option.name == "installation_year"
        )
        assert line.status is ReportStatus.NOT_IMPLEMENTED_YET
        assert line.note == "No HiSim parameter for the age of a new battery."

    def test_an_unlisted_unmapped_item_fails_the_build(self) -> None:
        """Rule 6: the translator's own build fails, and the user's request never does."""
        empty = Whitelist([])

        with pytest.raises(TranslatorError):
            apply(anchor(), measures_of(ProbeSet.package("window_shading")), empty)


@pytest.mark.base
class TestTheRegistryAndTheCatalogueAgree:
    """A measure the catalogue adds and nobody implements is a failing test, not a dropped field."""

    def test_the_registry_names_exactly_the_catalogues_measures(self) -> None:
        """The assertion runs on every ``apply``; this is it on its own."""
        MeasureRegistry.assert_complete()

    def test_the_mockups_own_package_applies(self) -> None:
        """The worked example both sides point at, end to end through the measure layer."""
        request = Request.parse(copy.deepcopy(ContractFiles.request_mockup()))

        applied = apply(request, request.measures, whitelist())

        assert [line.id for line in applied.measures] == [
            measure.id for measure in request.measures
        ]
        assert applied.house["heating"]["type_of_system"] == "air_source_heat_pump"


def stage_zero_house(**occurrences: Any) -> Dict[str, Any]:
    """Return the house model the mockup's inventory builds with the given ``already_performed_measures`` keys replaced."""
    inventory = copy.deepcopy(ContractFiles.request_mockup()["home_inventory"])
    inventory["already_performed_measures"].update(occurrences)
    return InventoryHouse.of(inventory)


@pytest.mark.base
class TestTheInventoryBuildsTheHouse:
    """Stage 0: every ``already_performed_measures`` occurrence is written by the measure function a plan of that id runs."""

    #: The v1 mockup, the house block the v2 mockup restates as an inventory.
    V1_MOCKUP: ClassVar[Path] = Path(__file__).resolve().parent / "v1_mockup" / "calculation-request.mockup-1.yaml"

    def test_the_mockups_inventory_is_v1s_house_block(self) -> None:
        """Heating with its year, emitters, residents, the envelope and the set point are v1's values, at v1's house paths."""
        v1 = yaml.safe_load(self.V1_MOCKUP.read_text(encoding="utf-8"))["house"]
        house = InventoryHouse.of(ContractFiles.request_mockup()["home_inventory"])

        assert house["heating"] == v1["heating"]
        assert house["heat_distribution"] == v1["heat_distribution"]
        assert house["occupancy"] == v1["occupancy"]
        for key in ("construction_year", "absolute_conditioned_floor_area_in_m2", "set_heating_temperature_in_celsius", "facade", "floor"):
            assert house["building"][key] == v1["building"][key], key
        roof = dict(house["building"]["roof"])
        assert roof.pop("faces") == [{"azimuth_in_degree": 180, "tilt_in_degree": 30, "area_in_m2": 76.0}], "contract a2dc2f4's roof faces"
        assert roof == v1["building"]["roof"]
        assert house["building"]["window"] == v1["building"]["window"]
        assert house["building"]["door"] == v1["building"]["door"]
        assert house["building"]["tabula_building_type"] == "SFH"
        assert house["hot_water"] == {"supply": "together_with_heating_system"}, "v1's default supply, which the cylinder states"
        assert "pv_system" not in house and "battery" not in house, "none states no device"

    def test_the_buildings_generator_keeps_its_year_and_its_ratings(self) -> None:
        """The building's own heat pump: its installation year dates it and its SCOPs calibrate the COP law."""
        house = stage_zero_house(
            heating_system={"type_of_system": "air_source_heat_pump", "installation_year": 2015, "scop_en14825_w35": 4.6, "scop_en14825_w55": 3.4}
        )

        assert house["heating"] == {
            "type_of_system": "air_source_heat_pump",
            "installation_year": 2015,
            "heatpump_scop_en14825_w35": 4.6,
            "heatpump_scop_en14825_w55": 3.4,
        }

    def test_a_planned_generator_drops_its_year_and_keeps_the_ratings_it_states(self) -> None:
        """A plan's year describes nothing HiSim reads yet, so the new generator is current; its SCOP calibrates the COP law."""
        applied = apply(
            anchor(),
            measures_of(
                {
                    "id": "heating_system",
                    "options": {"type_of_system": "air_source_heat_pump", "installation_year": 2027, "scop_en14825_w35": 4.6},
                }
            ),
            whitelist(),
        )

        assert applied.house["heating"] == {"type_of_system": "air_source_heat_pump", "heatpump_scop_en14825_w35": 4.6}
        options = {option.name: option for option in applied.measures[0].options}
        assert options["scop_en14825_w35"].status is ReportStatus.USED
        assert options["installation_year"].status is ReportStatus.NOT_IMPLEMENTED_YET

    def test_the_buildings_collector_keeps_its_area_orientation_and_year(self) -> None:
        """The building's own collector: its records' area and face reach SolarThermalSystem, the oldest year the economics."""
        records = [
            {"azimuth_in_degree": 180, "tilt_in_degree": 30, "used_area_in_percent": 5, "installation_year": 2010},
            {"power_in_watt": 2000, "installation_year": 2014},
        ]
        house = stage_zero_house(solar_thermal_system={"supplies": "dhw_only", "faces": records})

        assert house["solar_thermal_system"] == {"supplies": "dhw_only", "area_m2": 3.8, "azimuth": 180, "tilt": 30, "installation_year": 2010}

    def test_a_collector_records_area_is_its_share_of_the_face_it_names(self) -> None:
        """``record_area_in_m2``: share × the face's area; no face, no share or no stated face area gives none."""
        faces = [{"azimuth_in_degree": 180, "tilt_in_degree": 30, "area_in_m2": 30}, {"azimuth_in_degree": 90, "tilt_in_degree": 30}]
        south = {"azimuth_in_degree": 180, "tilt_in_degree": 30}

        assert MeasureRegistry.record_area_in_m2({**south, "used_area_in_percent": 20}, faces) == pytest.approx(6.0)
        assert MeasureRegistry.record_area_in_m2(south, faces) is None
        assert MeasureRegistry.record_area_in_m2({"used_area_in_percent": 20}, faces) is None
        assert MeasureRegistry.record_area_in_m2({"azimuth_in_degree": 90, "tilt_in_degree": 30, "used_area_in_percent": 20}, faces) is None

    def test_several_collector_records_are_summed_and_oriented_as_the_largest_area(self) -> None:
        """``collector_faces``: the areas add up, the biggest named face orients, a record without an area adds none and says so."""
        faces = [{"azimuth_in_degree": 180, "tilt_in_degree": 30, "area_in_m2": 30}, {"azimuth_in_degree": 90, "tilt_in_degree": 45, "area_in_m2": 40}]
        records = [
            {"azimuth_in_degree": 180, "tilt_in_degree": 30, "used_area_in_percent": 10},
            {"azimuth_in_degree": 90, "tilt_in_degree": 45, "used_area_in_percent": 20},
            {"power_in_watt": 2000},
        ]

        written, status, note = MeasureRegistry.collector_faces(records, faces)
        assert written == {"area_m2": 11.0, "azimuth": 90, "tilt": 45}
        assert status is ReportStatus.APPROXIMATED
        assert note == "; ".join(
            [
                MeasureRegistry.COLLECTOR_AREA_PARTIAL_NOTE.format(records="no face named"),
                MeasureRegistry.COLLECTOR_SUMMED_NOTE.format(
                    count=3, faces="azimuth 180°, tilt 30°; azimuth 90°, tilt 45°; no face named"
                ),
            ]
        )
        assert MeasureRegistry.collector_faces(records[:1], faces) == ({"area_m2": 3.0, "azimuth": 180, "tilt": 30}, ReportStatus.USED, None)

    def test_the_facades_cavity_width_reaches_the_house_model(self) -> None:
        """A planned cavity fill reads it there (MeasureRegistry._cavity_fill_of)."""
        inventory = copy.deepcopy(ContractFiles.request_mockup()["home_inventory"])
        inventory["building_config"]["envelope_details"]["facade"]["cavity_width_in_mm"] = 60

        assert InventoryHouse.of(inventory)["building"]["facade"]["cavity_width_in_mm"] == 60

    def test_the_buildings_battery_keeps_its_state_of_health(self) -> None:
        """The building's battery: the rated capacity and, beside it, the share of it still usable."""
        house = stage_zero_house(battery_system={"capacity_in_kwh": 8, "state_of_health_in_percent": 75})

        assert house["battery"] == {"custom_battery_capacity_generic_in_kilowatt_hour": 8.0, "state_of_health_in_percent": 75.0}

    def test_the_buildings_window_without_a_u_value_keeps_the_tabula_row(self) -> None:
        """An existing window stating only its panes writes no table U-value: the Building keeps its archetype's."""
        house = stage_zero_house(windows={"glazing_panes": 2})

        assert house["building"]["window"] == {"glazing_panes": 2}

    def test_a_planned_window_without_a_u_value_writes_the_tables(self) -> None:
        """The same panes in a plan are a new window, whose U-value the translator's table gives."""
        applied = apply(
            anchor(),
            measures_of({"id": "windows", "options": {"glazing_panes": 2, "frame_material": "wood", "low_emissivity_coating": False}}),
            whitelist(),
        )

        assert applied.house["building"]["window"]["u_value_in_watt_per_m2_per_kelvin"] == OpeningUValues.window(2, False)

    def test_the_buildings_design_flow_temperature_is_the_generators_flow_temperature(self) -> None:
        """v1's ``heating.flow_temperature_in_celsius``, now stated on the emitters the building has."""
        house = stage_zero_house(heat_distribution_system={"type_of_system": "conventional_radiator", "design_flow_temperature_in_celsius": 70})

        assert house["heating"]["flow_temperature_in_celsius"] == 70

    def test_one_face_record_is_the_pv_system(self) -> None:
        """Its power, azimuth and tilt are v1's flat ``power_in_watt``, ``azimuth`` and ``tilt``."""
        house = stage_zero_house(photovoltaic_system={"faces": [{"power_in_watt": 4000, "azimuth_in_degree": 180, "tilt_in_degree": 30}]})

        assert house["pv_system"] == {"power_in_watt": 4000.0, "azimuth": 180, "tilt": 30}

    def test_several_face_records_are_summed_and_oriented_as_the_largest(self) -> None:
        """Two faces are one system of their summed power with the orientation of the bigger one, and the option names the faces."""
        records = [
            {"power_in_watt": 1000, "azimuth_in_degree": 260, "tilt_in_degree": 20, "installation_year": 2018},
            {"power_in_watt": 3000, "azimuth_in_degree": 170, "tilt_in_degree": 35, "installation_year": 2012},
        ]
        house = stage_zero_house(photovoltaic_system={"faces": records})
        applied = apply(anchor(), measures_of({"id": "photovoltaic_system", "options": {"faces": records}}), whitelist())

        assert house["pv_system"] == {"power_in_watt": 4000.0, "azimuth": 170, "tilt": 35, "installation_year": 2012}
        line = next(option for option in applied.measures[0].options if option.name == "faces")
        assert line.status is ReportStatus.APPROXIMATED
        assert line.note == MeasureRegistry.FACES_SUMMED_NOTE.format(
            count=2, faces="azimuth 260°, tilt 20°, azimuth 170°, tilt 35°", power="4000 W"
        )

    def test_a_record_naming_no_face_joins_the_sum_and_orients_nothing(self) -> None:
        """Even the largest record orients nothing when it names no face; the largest record that names one does (owner, 2026-12-14)."""
        records = [{"power_in_watt": 5000}, {"power_in_watt": 2000, "azimuth_in_degree": 90, "tilt_in_degree": 30}]

        assert stage_zero_house(photovoltaic_system={"faces": records})["pv_system"] == {"power_in_watt": 7000.0, "azimuth": 90, "tilt": 30}
        assert stage_zero_house(photovoltaic_system={"faces": records[:1]})["pv_system"] == {"power_in_watt": 5000.0}
        assert MeasureRegistry.orienting_record(records) == 1
        assert MeasureRegistry.orienting_record(records[:1]) is None

    def test_a_record_is_named_by_its_face_in_a_note(self) -> None:
        """``describe_face`` spells a face as a note names it, and a record without one as having none."""
        assert MeasureRegistry.describe_face({"azimuth_in_degree": 180.0, "tilt_in_degree": 30}) == "azimuth 180°, tilt 30°"
        assert MeasureRegistry.describe_face({"power_in_watt": 2400}) == "no face named"

    def test_the_oldest_face_record_dates_the_buildings_installation_and_a_plans_does_not(self) -> None:
        """The building's records carry their years into the house model; a plan's system is new whatever the records say."""
        records = [{"power_in_watt": 2000, "installation_year": 2019}, {"power_in_watt": 2000, "installation_year": 2009}]
        applied = apply(anchor(), measures_of({"id": "photovoltaic_system", "options": {"faces": records}}), whitelist())

        assert stage_zero_house(photovoltaic_system={"faces": records})["pv_system"]["installation_year"] == 2009
        assert "installation_year" not in applied.house["pv_system"]

    def test_the_largest_record_index_breaks_a_size_tie_on_azimuth_tilt_and_year(self) -> None:
        """The most power (or the given size) wins; on a tie the smaller azimuth, tilt and year, a value not stated coming last."""
        east = {"power_in_watt": 4000, "azimuth_in_degree": 90, "tilt_in_degree": 20}
        west = {"power_in_watt": 4000, "azimuth_in_degree": 270, "tilt_in_degree": 40}

        assert MeasureRegistry.largest_record_index([east, west]) == 0
        assert MeasureRegistry.largest_record_index([west, east]) == 1
        assert MeasureRegistry.largest_record_index([east, {**west, "power_in_watt": 5000}]) == 1
        assert MeasureRegistry.largest_record_index([{**east, "tilt_in_degree": 30}, east]) == 1
        assert MeasureRegistry.largest_record_index([{**east, "installation_year": 2015}, {**east, "installation_year": 2010}]) == 1
        assert MeasureRegistry.largest_record_index([{"power_in_watt": 4000}, east]) == 1
        assert MeasureRegistry.largest_record_index(["not a record", {"tilt_in_degree": 30}]) == 1
        assert MeasureRegistry.largest_record_index([east, west], size=lambda record: float(record["tilt_in_degree"])) == 1
        with pytest.raises(ValueError):
            MeasureRegistry.largest_record_index([])

    def test_face_records_of_equal_power_give_one_house_model_in_either_order(self) -> None:
        """``faces`` is unordered: the building's and a plan's records listed both ways give the same PV system."""
        east = {"power_in_watt": 4000, "azimuth_in_degree": 90, "tilt_in_degree": 20}
        west = {"power_in_watt": 4000, "azimuth_in_degree": 270, "tilt_in_degree": 40}

        buildings = [stage_zero_house(photovoltaic_system={"faces": records})["pv_system"] for records in ([east, west], [west, east])]
        plans = [
            apply(anchor(), measures_of({"id": "photovoltaic_system", "options": {"faces": records}}), whitelist()).house["pv_system"]
            for records in ([east, west], [west, east])
        ]

        assert buildings[0] == buildings[1] == {"power_in_watt": 8000.0, "azimuth": 90, "tilt": 20}
        assert plans[0] == plans[1] == {"power_in_watt": 8000.0, "azimuth": 90, "tilt": 20}

    def test_the_largest_record_is_the_one_stating_the_most_power(self) -> None:
        """A record without a power is never the largest of records that state one."""
        assert MeasureRegistry.power_of({"power_in_watt": 2500}) == 2500.0
        assert MeasureRegistry.power_of({"tilt_in_degree": 30}) == 0.0
        assert MeasureRegistry.power_of({"power_in_watt": True}) == 0.0

    def test_none_and_null_write_nothing(self) -> None:
        """A building without a battery and one nobody described have the same house model: no battery block."""
        assert "battery" not in stage_zero_house(battery_system="none")
        assert "battery" not in stage_zero_house(battery_system=None)
        assert stage_zero_house(battery_system={"capacity_in_kwh": 8})["battery"] == {"custom_battery_capacity_generic_in_kilowatt_hour": 8.0}

    def test_every_occurrence_is_applied_flagged_stage_zero(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """The measure functions see a building's occurrence as stage 0, so they read it as what the house has."""
        seen: List[Tuple[str, bool]] = []
        original = MeasureRegistry.function_for

        def recording(measure_id: str) -> Any:
            function = original(measure_id)

            def wrapped(context: Any) -> None:
                seen.append((context.measure.id, context.measure.stage_zero))
                function(context)

            return wrapped

        monkeypatch.setattr(MeasureRegistry, "function_for", recording)
        InventoryHouse.of(ContractFiles.request_mockup()["home_inventory"])

        stated = [key for key, value in ContractFiles.request_mockup()["home_inventory"]["already_performed_measures"].items() if isinstance(value, dict)]
        assert seen == [(key, True) for key in stated]


@pytest.mark.base
class TestTheMaterialOptionLine:
    """A material is its materials.yaml row; the option's line says whose conductivity the layer uses."""

    def test_the_rows_conductivity_is_used_and_the_line_says_so(self) -> None:
        """``eps_rigid_board``: the layer conducts 0.0355 W/(m·K), and the line names the row as the source."""
        applied = apply(anchor(), measures_of({"id": "external_insulation", "options": {"material": "eps_rigid_board"}}), whitelist())

        assert applied.layers[0].material.thermal_conductivity_w_mk == pytest.approx(0.0355)
        line = next(option for option in applied.measures[0].options if option.name == "material")
        assert (line.status, line.note) == (ReportStatus.USED, MeasureRegistry.MATERIAL_NOTE)

    def test_a_declared_conductivity_overrides_the_row_and_the_line_says_so(self) -> None:
        """The catalogue: a declared conductivity replaces the material's typical one in the U-value arithmetic."""
        applied = apply(
            anchor(),
            measures_of(
                {
                    "id": "external_insulation",
                    "options": {"material": "eps_rigid_board", "thickness_in_mm": 120, "declared_thermal_conductivity_in_w_per_m_k": 0.031},
                }
            ),
            whitelist(),
        )

        assert applied.layers[0].material.thermal_conductivity_w_mk == 0.031
        assert applied.layers[0].material.conductivity_declared
        line = next(option for option in applied.measures[0].options if option.name == "material")
        assert (line.status, line.note) == (ReportStatus.USED, MeasureRegistry.DECLARED_MATERIAL_NOTE)
        assert applied.house["building"]["facade"]["u_value_in_watt_per_m2_per_kelvin"] == pytest.approx(1 / (1 / 1.78 + 0.12 / 0.031))


@pytest.mark.base
class TestTheGeneratorRatings:
    """Which generator takes which rating option of heating_system, and with what status."""

    @pytest.mark.parametrize(
        "option, generator, value, status",
        [
            ("power_in_watt", HeatGenerator.CONDENSING_GAS_HEATING, 9000, ReportStatus.APPROXIMATED),
            ("power_in_watt", HeatGenerator.DISTRICT_HEATING, 9000, ReportStatus.USED),
            ("power_in_watt", HeatGenerator.AIR_SOURCE_HEAT_PUMP, 9000, None),
            ("power_w35_in_watt", HeatGenerator.AIR_SOURCE_HEAT_PUMP, 9000, ReportStatus.APPROXIMATED),
            ("power_w55_in_watt", HeatGenerator.PELLET_HEATING, 9000, None),
            ("scop_en14825_w35", HeatGenerator.AIR_SOURCE_HEAT_PUMP, 4.6, ReportStatus.USED),
            ("scop_en14825_w55", HeatGenerator.GROUND_SOURCE_HEAT_PUMP, 3.4, ReportStatus.APPROXIMATED),
            ("storage_volume_in_liter", HeatGenerator.HYDROGEN_HEATING, 300, ReportStatus.USED),
            ("storage_volume_in_liter", HeatGenerator.ELECTRIC_HEATING, 300, None),
            ("electric_backup_heater", HeatGenerator.HYBRID_HEAT_PUMP, False, ReportStatus.USED),
            ("electric_backup_heater", HeatGenerator.CONDENSING_OIL_HEATING, False, ReportStatus.USED),
            ("electric_backup_heater", HeatGenerator.CONDENSING_OIL_HEATING, True, None),
        ],
    )
    def test_the_line_follows_the_generators_kind(
        self, option: str, generator: HeatGenerator, value: Any, status: Any
    ) -> None:
        """None is a value the list carries; a boiler's output and a heat pump's are approximations."""
        line = GeneratorRatings.line(option, generator, value)

        assert (line.status if line is not None else None) is status

    def test_every_option_has_a_house_field_and_a_line_rule(self) -> None:
        """The seven options are the catalogue's experts options of the generator besides its year and condition."""
        catalogue = {spec.name for spec in CatalogueTable.options_of("heating_system")}

        assert set(GeneratorRatings.HOUSE_FIELDS) == catalogue - {"type_of_system", "installation_year", "condition"}
        for option in GeneratorRatings.HOUSE_FIELDS:
            GeneratorRatings.line(option, HeatGenerator.AIR_SOURCE_HEAT_PUMP, 1)

    def test_an_option_that_is_no_rating_is_refused_by_name(self) -> None:
        """A caller asking about another option is a fault, not a silent None."""
        with pytest.raises(KeyError, match="condition"):
            GeneratorRatings.line("condition", HeatGenerator.AIR_SOURCE_HEAT_PUMP, "good")

    @pytest.mark.parametrize(
        "stated, flow, written",
        [
            ({"power_w35_in_watt": 9000.0, "power_w55_in_watt": 8000.0}, 52.0, "power_w55_in_watt"),
            ({"power_w35_in_watt": 9000.0, "power_w55_in_watt": 8000.0}, 40.0, "power_w35_in_watt"),
            ({"power_w35_in_watt": 9000.0}, 70.0, "power_w35_in_watt"),
        ],
    )
    def test_the_output_nearest_the_rating_flow_temperature_is_written(
        self, stated: Dict[str, float], flow: float, written: str
    ) -> None:
        """Of two ratings the nearer application wins; one rating is written whatever the flow temperature."""
        assert GeneratorRatings.written_output(stated, flow) == written

    def test_no_stated_output_is_refused(self) -> None:
        """Choosing among nothing is a caller's fault."""
        with pytest.raises(ValueError, match="at least one"):
            GeneratorRatings.written_output({}, 52.0)

    def test_the_air_machine_note_is_none_for_the_air_source_heat_pump(self) -> None:
        """Only a ground-source or hybrid unit's rating lands on a machine of another kind."""
        assert GeneratorRatings.air_machine_note(HeatGenerator.AIR_SOURCE_HEAT_PUMP) is None
        assert "hisim-ztt7" in str(GeneratorRatings.air_machine_note(HeatGenerator.GROUND_SOURCE_HEAT_PUMP))

    def test_the_buildings_generator_writes_every_rating_into_the_house(self) -> None:
        """The stage-0 occurrence keeps its ratings, which the translator reports and writes."""
        house = stage_zero_house(
            heating_system={
                "type_of_system": "air_source_heat_pump", "power_w55_in_watt": 8000, "storage_volume_in_liter": 200,
                "electric_backup_heater": False,
            }
        )

        assert house["heating"] == {
            "type_of_system": "air_source_heat_pump", "power_w55_in_watt": 8000, "buffer_storage_volume_in_liter": 200,
            "electric_backup_heater": False,
        }

    def test_a_planned_generator_replaces_the_old_ratings_with_its_own(self) -> None:
        """The old boiler's output goes; the planned heat pump's output and buffer are written, a power_in_watt deferred."""
        house = anchor_house()
        house["heating"].update({"power_in_watt": 24000, "buffer_storage_volume_in_liter": 150})

        applied = apply(
            request_of(house),
            measures_of(
                {
                    "id": "heating_system",
                    "options": {"type_of_system": "air_source_heat_pump", "power_w55_in_watt": 9000, "storage_volume_in_liter": 300},
                }
            ),
            whitelist(),
        )

        assert applied.house["heating"] == {
            "type_of_system": "air_source_heat_pump", "power_w55_in_watt": 9000, "buffer_storage_volume_in_liter": 300,
        }
        options = {option.name: option.status for option in applied.measures[0].options}
        assert options == {
            "type_of_system": ReportStatus.USED, "power_w55_in_watt": ReportStatus.APPROXIMATED, "storage_volume_in_liter": ReportStatus.USED,
        }

    def test_a_planned_rating_the_new_generator_does_not_take_is_not_written(self) -> None:
        """A planned heat pump's power_in_watt is deferred to the list and leaves the house's field unset, so nothing reads it."""
        applied = apply(
            anchor(),
            measures_of({"id": "heating_system", "options": {"type_of_system": "air_source_heat_pump", "power_in_watt": 9000}}),
            whitelist(),
        )

        assert applied.house["heating"] == {"type_of_system": "air_source_heat_pump"}
        assert "heating.power_in_watt" not in applied.written_paths
        line = next(option for option in applied.measures[0].options if option.name == "power_in_watt")
        assert line.status is ReportStatus.NOT_IMPLEMENTED_YET

    @pytest.mark.parametrize(
        "stated, status, note",
        [(False, ReportStatus.USED, GeneratorRatings.NO_BACKUP_HEATER_NOTE), (True, ReportStatus.NOT_IMPLEMENTED_YET, "No electric backup heater beside")],
    )
    def test_a_planned_boilers_backup_heater_is_used_when_false_and_listed_when_true(self, stated: bool, status: ReportStatus, note: str) -> None:
        """The list's entry excepts false, which is what the boiler's twin simulates, so a plan's line is the building's: used, true listed."""
        applied = apply(
            anchor(),
            measures_of({"id": "heating_system", "options": {"type_of_system": "condensing_gas_heating", "electric_backup_heater": stated}}),
            whitelist(),
        )

        line = next(option for option in applied.measures[0].options if option.name == "electric_backup_heater")
        assert line.status is status
        assert line.note is not None and line.note.startswith(note)

    @pytest.mark.parametrize("stated, target", [(True, None), (False, GeneratorRatings.BACKUP_ROD_TARGET)])
    def test_a_heat_pumps_backup_heater_names_a_target_only_when_it_writes_one(self, stated: bool, target: Any) -> None:
        """A true value is the rod the twin carries, so nothing is written; false writes the rod's power as 0 W."""
        line = GeneratorRatings.line("electric_backup_heater", HeatGenerator.AIR_SOURCE_HEAT_PUMP, stated)

        assert line is not None and (line.status, line.target) == (ReportStatus.USED, target)
