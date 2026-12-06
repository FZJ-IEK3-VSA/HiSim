"""The emitters of a RenoVisor house on the design day: kept or new, the heat pump's rating and flag (a).

Bead hisim-renovisor-base-emitters-dwm9, spec ``roadmap/emitters_and_room_temperature_spec.md`` D2, D3, D5, D6,
§4.5 and §4.6, and the owner decisions of 2026-11-30: a package without the emitter measure keeps the emitters of
the house before any measure, rated at its heating load; with the measure the new ones are sized at 1.1 times the
package's load; the heat pump is rated at the design-day supply those emitters need; and the result flags a
generator whose maximal supply is below it.

The static functions of :mod:`hisim.renovisor.emitters` are tested directly; the translator is tested on the
mockup's Irish house of 1975 and on the two capability probes of the emitter pair; flag (a) is tested on the
realized configuration of the translated twins, which is what the run's realized record states.
"""

import copy
import dataclasses
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Mapping, Optional

import pytest

from hisim.components.heat_distribution_system import HeatDistributionSystemType
from hisim.components.heating_curve import EmitterDesign
from hisim.energy_system.path_resolver import PathResolver
from hisim.energy_system.record import ConfigBlockWriter
from hisim.renovisor.capabilities import ProbeSet
from hisim.renovisor.constants import DesignTemperatures
from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.economics import RealizedTwin
from hisim.renovisor.emitters import (
    DesignDay,
    DesignDaySupply,
    EmitterRating,
    GeneratorReach,
    HouseDesignCondition,
    RealizedDesignDay,
    StatedDesignFlow,
)
from hisim.renovisor.apply import apply
from hisim.renovisor.request import Request
from hisim.renovisor.translate import BaseFiles, Targets, TranslatedSystem, Translator
from hisim.renovisor.vocabulary import ReportStatus
from hisim.renovisor.whitelist import Whitelist

BASE_FILES = Path(__file__).resolve().parents[2] / "energy_systems"

#: The heat-pump twin's generator, the one ``flow_temperature_in_celsius`` is written onto.
HEAT_PUMP = "MoreAdvancedHeatPumpHPLib"

#: The package entries the tests combine, the capability probe set's smallest ones.
HEAT_PUMP_MEASURE = {"id": "heating_system", "options": {"type_of_system": "air_source_heat_pump"}}
NEW_RADIATORS = {"id": "heat_distribution_system", "options": {"type_of_system": "conventional_radiator"}}

#: The building's design flow temperature, the request leaf the translator rates the emitters it has at.
DESIGN_FLOW = "home_inventory.already_performed_measures.heat_distribution_system.design_flow_temperature_in_celsius"


def translate(document: Mapping[str, Any]) -> TranslatedSystem:
    """Validate, apply and translate one request document."""
    whitelist = Whitelist.load()
    request = Request.parse(copy.deepcopy(dict(document)))
    applied = apply(request, request.measures, whitelist)
    return Translator(BASE_FILES, whitelist).translate(request, applied)


def mockup(measures: List[Dict[str, Any]], country: str = "IE") -> Dict[str, Any]:
    """Return the vendored mockup with the given package and country."""
    document = copy.deepcopy(ContractFiles.request_mockup())
    document["package"]["measures"] = measures
    document["home_inventory"]["location"]["country_code"] = country
    return document


def insulation() -> Dict[str, Any]:
    """Return the external-insulation package the capability probes send."""
    return ProbeSet.package("external_insulation")


def selected_entry(system: TranslatedSystem, component: str) -> Any:
    """Return one component entry of the translated model's selected world."""
    model = system.model
    if component in model.components:
        return model.components[component]
    for group in model.groups.values():
        if group.enabled and component in group.components:
            return group.components[component]
    for variant in model.variants.values():
        option = variant.options[variant.selected]
        if component in option.components:
            return option.components[component]
    raise KeyError(component)


def realized(system: TranslatedSystem) -> Dict[str, Any]:
    """Return every realized configuration of a translated twin, by component name, without a run."""
    return {name: config for name, _, config in RealizedTwin.of(system.model).components}


def realized_record(system: TranslatedSystem) -> Any:
    """Return the translated twin as its realized record states it: plain config blocks, class paths."""
    writer = ConfigBlockWriter(PathResolver.default())
    twin = RealizedTwin.of(system.model)
    classes = {name: entry.class_path for name, entry in _all_entries(system).items()}
    return SimpleNamespace(
        components={
            name: SimpleNamespace(config=writer.block(name, config), class_path=classes[name])
            for name, _, config in twin.components
        }
    )


def _all_entries(system: TranslatedSystem) -> Dict[str, Any]:
    """Return every entry of the selected world, by name."""
    model = system.model
    entries = dict(model.components)
    for group in model.groups.values():
        if group.enabled:
            entries.update(group.components)
    for variant in model.variants.values():
        entries.update(variant.options[variant.selected].components)
    return entries


def stated_flow(document: Dict[str, Any], flow_in_celsius: Optional[float]) -> Dict[str, Any]:
    """Return *document* with the building's emitters stating a design flow temperature (``None`` states null)."""
    document["home_inventory"]["already_performed_measures"]["heat_distribution_system"]["design_flow_temperature_in_celsius"] = flow_in_celsius
    return document


def without_name(system: TranslatedSystem) -> str:
    """Return the translated energy-system text without its ``name:`` line, which hashes the request."""
    return "\n".join(text for text in system.yaml_text.splitlines() if not text.startswith("name: "))


def line(system: TranslatedSystem, path: str) -> Any:
    """Return the mapping report's line for one path."""
    found = system.report.line(path)
    assert found is not None, path
    return found


@pytest.mark.base
class TestHouseDesignCondition:
    """The heating load the translator rates emitters with is the building's own sizing fact."""

    def test_a_milder_design_temperature_gives_a_smaller_load(self) -> None:
        """Ireland's -3 °C against Aachen's -7 °C: the house loses less heat on its design day."""
        config = {"building_code": "IE.N.SFH.05.Gen.ReEx.001.001", "absolute_conditioned_floor_area_in_m2": 140.0,
                  "number_of_apartments": 1, "set_heating_temperature_in_celsius": 21.0}

        at_minus_three = HouseDesignCondition.of(config, -3.0)
        at_minus_seven = HouseDesignCondition.of(config, -7.0)

        assert 0.0 < at_minus_three.heating_load_in_watt < at_minus_seven.heating_load_in_watt
        assert at_minus_three.room_set_temperature_in_celsius == 21.0

    def test_it_is_the_load_the_run_sizes_with(self) -> None:
        """The translator's number equals the realized heating curve's, for the house before and after a package."""
        for measures in ([], [HEAT_PUMP_MEASURE, insulation()]):
            system = translate(mockup(measures))
            curve = realized(system)["HeatingCurveController"]

            condition = HouseDesignCondition.of(
                _building_config(system), DesignTemperatures.BY_COUNTRY["IE"]
            )
            assert condition.heating_load_in_watt == pytest.approx(curve.building_heating_load_in_watt)
            assert condition.room_set_temperature_in_celsius == curve.set_heating_temperature_for_building_in_celsius


def _building_config(system: TranslatedSystem) -> Dict[str, Any]:
    """Return the translated Building's config merged with its constructor arguments."""
    entry = selected_entry(system, Targets.BUILDING)
    merged = dict(entry.config)
    merged.update(entry.constructor.arguments)
    return merged


@pytest.mark.base
class TestEmitterRating:
    """D2 and D3 amended: kept emitters at the base case's load, new ones at 1.1 times the package's."""

    def test_kept_emitters_are_rated_at_the_base_cases_load(self) -> None:
        """No margin: the radiators were sized for the house before any measure."""
        assert EmitterRating.in_watt(
            package_heating_load_in_watt=6030.0, base_case_heating_load_in_watt=16270.0, emitters_replaced=False
        ) == 16270.0

    def test_new_emitters_are_rated_at_the_margin_times_the_packages_load(self) -> None:
        """The sized field's own rule, EMITTER_SIZING_MARGIN * heating_load_in_watt."""
        assert EmitterRating.in_watt(
            package_heating_load_in_watt=6030.0, base_case_heating_load_in_watt=16270.0, emitters_replaced=True
        ) == pytest.approx(EmitterDesign.EMITTER_SIZING_MARGIN * 6030.0)

    def test_a_stated_design_flow_restates_either_rating_at_the_types_design_point(self) -> None:
        """Kept radiators at a stated 55 °C in a 21 °C house: the base case's load times (49 / 34) ** 1.3."""
        design_flow = StatedDesignFlow(
            design_flow_temperature_in_celsius=55.0,
            room_set_temperature_in_celsius=21.0,
            emitter_type=HeatDistributionSystemType.RADIATOR,
        )

        kept = EmitterRating.in_watt(
            package_heating_load_in_watt=6030.0, base_case_heating_load_in_watt=16270.0, emitters_replaced=False,
            design_flow=design_flow,
        )
        new = EmitterRating.in_watt(
            package_heating_load_in_watt=6030.0, base_case_heating_load_in_watt=16270.0, emitters_replaced=True,
            design_flow=design_flow,
        )

        assert kept == pytest.approx(16270.0 * (49.0 / 34.0) ** 1.3)
        assert new == pytest.approx(EmitterDesign.EMITTER_SIZING_MARGIN * 6030.0 * (49.0 / 34.0) ** 1.3)


@pytest.mark.base
class TestStatedDesignFlow:
    """A stated design flow temperature takes the place of the type's design supply in the rating and the curve."""

    @staticmethod
    def stated(flow_in_celsius: float, emitter_type: HeatDistributionSystemType, room_in_celsius: float = 21.0) -> StatedDesignFlow:
        """Return a stated design flow temperature for one emitter type."""
        return StatedDesignFlow(
            design_flow_temperature_in_celsius=flow_in_celsius,
            room_set_temperature_in_celsius=room_in_celsius,
            emitter_type=emitter_type,
        )

    def test_the_docstrings_example(self) -> None:
        """Radiators rated at 9,600 W at a stated 55 °C in a 21 °C house are rated at 15,438 W at 70/55 °C."""
        rating = self.stated(55.0, HeatDistributionSystemType.RADIATOR).rating_at_type_design_point_in_watt(9600.0)

        assert rating == pytest.approx(15438.4, abs=0.1)

    @pytest.mark.parametrize("emitter_type", list(HeatDistributionSystemType))
    def test_the_types_own_design_supply_leaves_the_rating_as_it_is(self, emitter_type: HeatDistributionSystemType) -> None:
        """Stating the design supply the type already has changes nothing."""
        supply = EmitterDesign.for_type(emitter_type).maximal_supply_temperature_in_celsius

        assert self.stated(supply, emitter_type).rating_at_type_design_point_in_watt(9600.0) == 9600.0

    @pytest.mark.parametrize(
        "emitter_type, flow_in_celsius, load_over_rating",
        [
            (HeatDistributionSystemType.RADIATOR, 55.0, 1.0),
            (HeatDistributionSystemType.RADIATOR, 80.0, 1.0 / 1.1),
            (HeatDistributionSystemType.FLOORHEATING, 40.0, 0.5),
            (HeatDistributionSystemType.LOW_TEMPERATURE_RADIATOR, 45.0, 1.0 / 1.1),
        ],
    )
    def test_the_curve_drawn_from_the_type_runs_as_one_drawn_from_the_stated_supply(
        self, emitter_type: HeatDistributionSystemType, flow_in_celsius: float, load_over_rating: float
    ) -> None:
        """T_dd of the restated rating at the type's design point is T_room + (L / Q * 1.1) ** (1 / n) * (T_s - T_room)."""
        load_in_watt = 8000.0
        rating_at_stated_supply_in_watt = load_in_watt / load_over_rating
        design = EmitterDesign.for_type(emitter_type)
        restated = self.stated(flow_in_celsius, emitter_type).rating_at_type_design_point_in_watt(rating_at_stated_supply_in_watt)

        supply = DesignDay(
            building_heating_load_in_watt=load_in_watt,
            emitter_design_load_in_watt=restated,
            room_set_temperature_in_celsius=21.0,
            emitter_type=emitter_type,
            emitters_kept=True,
        ).supply_temperature_in_celsius()

        expected = 21.0 + (load_over_rating * EmitterDesign.EMITTER_SIZING_MARGIN) ** (1.0 / design.exponent) * (flow_in_celsius - 21.0)
        assert supply == pytest.approx(expected)

    def test_new_emitters_sized_at_the_margin_reach_the_stated_supply_exactly(self) -> None:
        """D3 amended with a stated 45 °C for surface heating: the curve sets 45 °C on the design day."""
        rating = self.stated(45.0, HeatDistributionSystemType.FLOORHEATING).rating_at_type_design_point_in_watt(1.1 * 8000.0)

        supply = DesignDay(
            building_heating_load_in_watt=8000.0,
            emitter_design_load_in_watt=rating,
            room_set_temperature_in_celsius=21.0,
            emitter_type=HeatDistributionSystemType.FLOORHEATING,
            emitters_kept=False,
        ).supply_temperature_in_celsius()

        assert supply == pytest.approx(45.0)

    @pytest.mark.parametrize("flow_in_celsius", [21.0, 15.0])
    def test_a_supply_not_above_the_room_is_refused(self, flow_in_celsius: float) -> None:
        """The request's bounds keep it above every setpoint; the function still refuses it by name."""
        with pytest.raises(ValueError, match="above the room temperature"):
            self.stated(flow_in_celsius, HeatDistributionSystemType.RADIATOR).rating_at_type_design_point_in_watt(9600.0)

    def test_a_room_above_the_types_design_supply_is_refused(self) -> None:
        """Floor heating's 35 °C below a 36 °C room would turn the restating ratio negative."""
        with pytest.raises(ValueError, match="above the room temperature"):
            self.stated(40.0, HeatDistributionSystemType.FLOORHEATING, room_in_celsius=36.0).rating_at_type_design_point_in_watt(9600.0)

    def test_the_note_fills_in_the_supply_and_the_types_design_point(self) -> None:
        """The kept note with the stated 55 °C and the radiator's 70/55 °C."""
        note = self.stated(55.0, HeatDistributionSystemType.RADIATOR).note(EmitterRating.KEPT_STATED_NOTE, load=9600.0, rating=15438.0)

        assert "9600 W, at their stated 55 °C design supply" in note
        assert "15438 W at the 70/55 °C design point" in note


@pytest.mark.base
class TestDesignDay:
    """T_dd, the supply the heating curve sets on the design day for the emitters a house has (§4.3)."""

    def test_the_owners_example_of_kept_radiators(self) -> None:
        """70/55 °C radiators of 16,270 W in a 20 °C house of 6,030 W need 45.1 °C (§4.3's table)."""
        design_day = DesignDay(
            building_heating_load_in_watt=6030.0,
            emitter_design_load_in_watt=16270.0,
            room_set_temperature_in_celsius=20.0,
            emitter_type=HeatDistributionSystemType.RADIATOR,
            emitters_kept=True,
        )

        assert design_day.supply_temperature_in_celsius() == pytest.approx(45.1, abs=0.05)

    @pytest.mark.parametrize(
        "emitter_type, supply",
        [
            (HeatDistributionSystemType.FLOORHEATING, 35.0),
            (HeatDistributionSystemType.LOW_TEMPERATURE_RADIATOR, 55.0),
            (HeatDistributionSystemType.RADIATOR, 70.0),
        ],
    )
    def test_new_emitters_reach_exactly_their_design_supply(self, emitter_type: HeatDistributionSystemType, supply: float) -> None:
        """Sized at 1.1 L, the margin on the size and on the curve cancel (D3, D5 amended)."""
        design_day = DesignDay(
            building_heating_load_in_watt=8000.0,
            emitter_design_load_in_watt=EmitterDesign.EMITTER_SIZING_MARGIN * 8000.0,
            room_set_temperature_in_celsius=20.0,
            emitter_type=emitter_type,
            emitters_kept=False,
        )

        assert design_day.supply_temperature_in_celsius() == pytest.approx(supply)

    @pytest.mark.parametrize("supply, rating", [(35.0, 52.0), (52.0, 52.0), (60.27, 60.27), (73.73, 73.73)])
    def test_a_heat_pump_is_rated_at_the_design_day_supply_but_not_below_52_degrees(
        self, supply: float, rating: float
    ) -> None:
        """max(T_dd, 52 °C): never smaller than the twins' machine until fpqz.5 (owner decision 2026-12-01)."""
        assert DesignDay.HEAT_PUMP_MINIMAL_RATING_FLOW_TEMPERATURE_IN_CELSIUS == 52.0
        assert DesignDay.heat_pump_rating_flow_temperature_in_celsius(supply) == rating

    def test_the_note_names_the_emitters_and_the_house(self) -> None:
        """The report's sentence carries the numbers it was computed from."""
        design_day = DesignDay(6030.0, 16270.0, 20.0, HeatDistributionSystemType.RADIATOR, True)

        assert "RADIATOR" in design_day.note()
        assert "16270 W" in design_day.note()
        assert "6030 W" in design_day.note()
        assert "52.0 °C" in design_day.note()


@pytest.mark.base
class TestRealizedDesignDay:
    """The same T_dd, read from a realized heating curve, whose emitter type the record writes by name."""

    def test_a_member_and_its_name_give_the_same_supply(self) -> None:
        """70/55 °C radiators rated at exactly the house's load need 73.8 °C (§4.3)."""
        curve = {
            "building_heating_load_in_watt": 9600.0,
            "emitter_design_load_in_watt": 9600.0,
            "set_heating_temperature_for_building_in_celsius": 20.0,
            "heat_distribution_system_type": HeatDistributionSystemType.RADIATOR,
        }
        by_name = dict(curve, heat_distribution_system_type="RADIATOR")

        assert RealizedDesignDay.supply_temperature_in_celsius(curve) == pytest.approx(73.8, abs=0.05)
        assert RealizedDesignDay.supply_temperature_in_celsius(by_name) == RealizedDesignDay.supply_temperature_in_celsius(curve)


@pytest.mark.base
class TestGeneratorReach:
    """The hottest supply a generator delivers on the design day (owner decision 2026-11-30)."""

    @pytest.mark.parametrize("design_temperature, maximal", [(-7.0, 56.72), (-3.0, 63.76), (0.0, 69.04)])
    def test_the_generic_air_water_line(self, design_temperature: float, maximal: float) -> None:
        """69.04 + 1.759 T_ref, hplib's COP-1 line of the Generic group 1 (RESULTS.md of hp-reachable-supply)."""
        reach = GeneratorReach.heat_pump_maximal_supply_temperature_in_celsius(
            model="Generic",
            group_id=1,
            heating_reference_temperature_in_celsius=design_temperature,
            flow_temperature_in_celsius=35.0,
            thermal_power_in_watt=9000.0,
        )

        assert reach == pytest.approx(maximal, abs=0.01)

    def test_the_line_does_not_depend_on_the_size_or_the_rating_point(self) -> None:
        """6 kW at W35 and 16 kW at W52 reach the same outlet."""
        small = GeneratorReach.heat_pump_maximal_supply_temperature_in_celsius(
            model="Generic", group_id=1, heating_reference_temperature_in_celsius=-3.0,
            flow_temperature_in_celsius=35.0, thermal_power_in_watt=6000.0,
        )
        large = GeneratorReach.heat_pump_maximal_supply_temperature_in_celsius(
            model="Generic", group_id=1, heating_reference_temperature_in_celsius=-3.0,
            flow_temperature_in_celsius=52.0, thermal_power_in_watt=16000.0,
        )

        assert small == pytest.approx(large)

    def test_a_machine_hplib_cannot_rate_below_minus_seven_fails_loudly(self) -> None:
        """The Dutch -10 °C: hplib refuses the generic air/water machine, as the run's heat pump does (4g9.127)."""
        with pytest.raises(ValueError, match="COP too low"):
            GeneratorReach.heat_pump_maximal_supply_temperature_in_celsius(
                model="Generic", group_id=1, heating_reference_temperature_in_celsius=-10.0,
                flow_temperature_in_celsius=35.0, thermal_power_in_watt=9000.0,
            )

    def test_each_generator_class(self) -> None:
        """A heat pump's line, a boiler's configured maximum, and nothing for a substation."""
        heat_pump = {"model": "Generic", "group_id": 1, "heating_reference_temperature_in_celsius": -7.0,
                     "flow_temperature_in_celsius": 52.0, "set_thermal_output_power_in_watt": 9000.0}

        assert GeneratorReach.maximal_supply_temperature_in_celsius(HEAT_PUMP, heat_pump) == pytest.approx(56.72, abs=0.01)
        assert GeneratorReach.maximal_supply_temperature_in_celsius(
            "GenericBoiler", {"maximal_flow_temperature_in_celsius": 80.0}
        ) == 80.0
        assert GeneratorReach.maximal_supply_temperature_in_celsius("DistrictHeating", {}) is None


@pytest.mark.base
class TestDesignDaySupply:
    """Flag (a): T_dd against the generator's reach, from the realized record."""

    @pytest.mark.parametrize(
        "maximal, flag", [(63.76, True), (80.0, False), (None, None)]
    )
    def test_cannot_reach(self, maximal: Optional[float], flag: Optional[bool]) -> None:
        """Above the reach is flagged; a generator with no stated maximum has no flag."""
        supply = DesignDaySupply(
            required_supply_temperature_in_celsius=73.7,
            maximal_supply_temperature_in_celsius=maximal,
            generator="Generator",
            source="",
        )

        assert supply.cannot_reach() is flag

    def test_a_heat_pump_on_the_unrenovated_houses_radiators_is_flagged(self) -> None:
        """Bead dwm9's done-when: 70/55 °C radiators of the base case at their own load need 73.7 °C at -3 °C."""
        system = translate(mockup([HEAT_PUMP_MEASURE]))

        supply = DesignDaySupply.of_realized(realized_record(system), BaseFiles.generator_component(system.base_file_name))

        assert supply is not None
        assert supply.required_supply_temperature_in_celsius == pytest.approx(73.73, abs=0.01)
        assert supply.maximal_supply_temperature_in_celsius == pytest.approx(63.76, abs=0.01)
        assert supply.cannot_reach() is True
        assert "-3 °C outside" in supply.source

    def test_a_heat_pump_on_the_kept_radiators_of_an_insulated_house_is_not_flagged(self) -> None:
        """The insulated house needs about 61 °C from its oversized old radiators, below the line's 63.8 °C at -3 °C."""
        system = translate(mockup([HEAT_PUMP_MEASURE, insulation()]))

        supply = DesignDaySupply.of_realized(realized_record(system), HEAT_PUMP)

        assert supply is not None
        assert supply.required_supply_temperature_in_celsius < 63.76 < 70.0
        assert supply.cannot_reach() is False

    def test_a_heat_pump_on_new_70_55_radiators_is_flagged(self) -> None:
        """New 70/55 °C radiators need exactly 70 °C (§4.5 amended), above the heat pump's line."""
        system = translate(mockup([HEAT_PUMP_MEASURE, insulation(), NEW_RADIATORS]))

        supply = DesignDaySupply.of_realized(realized_record(system), HEAT_PUMP)

        assert supply is not None
        assert supply.required_supply_temperature_in_celsius == pytest.approx(70.0)
        assert supply.cannot_reach() is True

    def test_a_gas_boiler_reaches_the_kept_radiators(self) -> None:
        """The unrenovated house's own gas boiler and radiators: 73.7 °C against the boiler's 80 °C."""
        system = translate(mockup([]))

        supply = DesignDaySupply.of_realized(realized_record(system), BaseFiles.generator_component(system.base_file_name))

        assert supply is not None
        assert supply.maximal_supply_temperature_in_celsius == 80.0
        assert supply.cannot_reach() is False

    def test_a_house_without_a_water_circuit_has_no_flag(self) -> None:
        """Direct electric heating: no heat distribution controller, no T_dd."""
        system = translate(mockup([{"id": "heating_system", "options": {"type_of_system": "electric_heating"}}]))

        assert DesignDaySupply.of_realized(
            realized_record(system), BaseFiles.generator_component(system.base_file_name)
        ) is None

    def test_a_generator_the_record_does_not_carry_is_an_error(self) -> None:
        """The twin always carries its generator, so a missing one is not quietly unflagged."""
        system = translate(mockup([]))

        with pytest.raises(KeyError):
            DesignDaySupply.of_realized(realized_record(system), "NoSuchGenerator")


@pytest.mark.base
class TestTheTranslatorRatesTheEmitters:
    """D2, D3 and §4.6 on the mockup's Irish house of 1975 and on the capability probes of the emitter pair."""

    def test_a_package_without_the_emitter_measure_keeps_the_base_cases_emitters(self) -> None:
        """The probe pair's first half: written Q_n is the unrenovated house's load, though the package insulates."""
        base_case = translate(mockup([]))
        system = translate(mockup([HEAT_PUMP_MEASURE, insulation()]))
        base_case_load = realized(base_case)["HeatingCurveController"].building_heating_load_in_watt
        package = realized(system)

        written = selected_entry(system, Targets.HEAT_DISTRIBUTION_CONTROLLER).config[EmitterRating.FIELD]
        assert written == pytest.approx(base_case_load)
        assert package["HeatDistributionController"].emitter_design_load_in_watt == pytest.approx(base_case_load)
        assert package["HeatingCurveController"].building_heating_load_in_watt < base_case_load
        rating = line(system, EmitterRating.REPORT_PATH)
        assert rating.status is ReportStatus.DEFAULTED
        assert "keeps the emitters" in rating.note

    def test_a_package_with_the_emitter_measure_sizes_new_emitters_to_its_own_load(self) -> None:
        """The probe pair's second half: the field stays AUTO and resolves to 1.1 times the package's load."""
        system = translate(mockup([HEAT_PUMP_MEASURE, insulation(), NEW_RADIATORS]))
        package = realized(system)
        load = package["HeatingCurveController"].building_heating_load_in_watt

        assert EmitterRating.FIELD not in selected_entry(system, Targets.HEAT_DISTRIBUTION_CONTROLLER).config
        assert package["HeatDistributionController"].emitter_design_load_in_watt == pytest.approx(1.1 * load)
        rating = line(system, EmitterRating.REPORT_PATH)
        assert rating.value == pytest.approx(1.1 * load)
        assert "1.1 x the package's heating load" in rating.note

    def test_the_request_without_measures_is_its_own_base_case(self) -> None:
        """The baseline keeps its own emitters at its own load."""
        system = translate(mockup([]))
        curve = realized(system)["HeatingCurveController"]

        assert curve.emitter_design_load_in_watt == pytest.approx(curve.building_heating_load_in_watt)

    @pytest.mark.parametrize(
        "measures",
        [
            [HEAT_PUMP_MEASURE],
            [HEAT_PUMP_MEASURE, {"id": "external_insulation"}],
            [HEAT_PUMP_MEASURE, {"id": "external_insulation"}, NEW_RADIATORS],
            [HEAT_PUMP_MEASURE, {"id": "heat_distribution_system", "options": {"type_of_system": "surface_heating"}}],
        ],
        ids=["unrenovated", "kept emitters", "new emitters", "new floor heating"],
    )
    def test_the_heat_pump_is_rated_at_the_design_day_supply_the_run_sets_but_not_below_52_degrees(
        self, measures: List[Dict[str, Any]]
    ) -> None:
        """The written flow temperature is max(the realized curve's own T_dd, 52 °C), and the report says so."""
        packages = [insulation() if entry == {"id": "external_insulation"} else entry for entry in measures]
        system = translate(mockup(packages))
        configs = realized(system)
        supply = RealizedDesignDay.supply_temperature_in_celsius(dataclasses.asdict(configs["HeatingCurveController"]))

        assert configs[HEAT_PUMP].flow_temperature_in_celsius == pytest.approx(max(supply, 52.0))
        design_day = line(system, DesignDay.REPORT_PATH)
        assert design_day.value == pytest.approx(supply)
        assert design_day.target == Targets.describe(HEAT_PUMP, Targets.FLOW_TEMPERATURE)
        assert f"{max(supply, 52.0):.1f} °C" in design_day.note

    def test_the_capability_probes_of_the_pair_translate_kept_and_new(self) -> None:
        """The two probes the capability document runs: the rating written once, left to the rule once."""
        probes = {probe.name: probe for probe in ProbeSet.build()}
        anchor = ProbeSet.anchor()
        kept = translate(probes["pair:heat_pump_and_external_insulation_keeping_the_emitters"].document(anchor))
        new = translate(probes["pair:heat_pump_and_external_insulation_with_new_emitters"].document(anchor))

        assert EmitterRating.FIELD in selected_entry(kept, Targets.HEAT_DISTRIBUTION_CONTROLLER).config
        assert EmitterRating.FIELD not in selected_entry(new, Targets.HEAT_DISTRIBUTION_CONTROLLER).config

    def test_the_buildings_design_flow_rates_the_emitters_it_has(self) -> None:
        """A stated 55 °C on the unrenovated house's radiators: rated at its load at 55 °C, its curve reaching 55 °C plus the margin."""
        system = translate(stated_flow(mockup([]), 55))
        curve = realized(system)["HeatingCurveController"]
        room = curve.set_heating_temperature_for_building_in_celsius
        load = curve.building_heating_load_in_watt

        assert curve.emitter_design_load_in_watt == pytest.approx(load * ((70.0 - room) / (55.0 - room)) ** 1.3)
        supply = RealizedDesignDay.supply_temperature_in_celsius(dataclasses.asdict(curve))
        assert supply == pytest.approx(room + EmitterDesign.EMITTER_SIZING_MARGIN ** (1 / 1.3) * (55.0 - room))
        stated = line(system, DESIGN_FLOW)
        assert (stated.status, stated.value, stated.target) == (
            ReportStatus.USED, 55, Targets.describe(Targets.HEAT_DISTRIBUTION_CONTROLLER, EmitterRating.FIELD)
        )
        assert "outside" not in stated.note
        assert "at their stated 55 °C design supply" in line(system, EmitterRating.REPORT_PATH).note

    def test_the_types_own_design_supply_translates_as_no_statement(self) -> None:
        """Conventional radiators stated at their 70 °C: the energy system is byte for byte the one without the option.

        Only the document name differs, which is the request's hash.
        """
        assert without_name(translate(stated_flow(mockup([]), 70))) == without_name(translate(mockup([])))

    def test_a_package_keeping_the_emitters_keeps_their_design_flow(self) -> None:
        """A heat pump and insulation keep the base case's radiators at 55 °C: rated at the base case's load, a lower T_dd."""
        base_case = realized(translate(stated_flow(mockup([]), 55)))["HeatingCurveController"]
        system = translate(stated_flow(mockup([HEAT_PUMP_MEASURE, insulation()]), 55))
        configs = realized(system)
        curve = configs["HeatingCurveController"]

        assert curve.emitter_design_load_in_watt == pytest.approx(base_case.emitter_design_load_in_watt)
        supply = RealizedDesignDay.supply_temperature_in_celsius(dataclasses.asdict(curve))
        assert supply < 55.0
        assert configs[HEAT_PUMP].flow_temperature_in_celsius == pytest.approx(max(supply, 52.0))
        assert line(system, DESIGN_FLOW).status is ReportStatus.USED

    def test_a_planned_design_flow_sizes_the_new_emitters_to_reach_it(self) -> None:
        """New radiators at a planned 50 °C: written, 1.1 times the package's load at 50 °C, and the curve sets exactly 50 °C."""
        new_radiators = {"id": "heat_distribution_system", "options": {"type_of_system": "conventional_radiator", "design_flow_temperature_in_celsius": 50}}
        system = translate(mockup([HEAT_PUMP_MEASURE, insulation(), new_radiators]))
        curve = realized(system)["HeatingCurveController"]
        room = curve.set_heating_temperature_for_building_in_celsius

        written = selected_entry(system, Targets.HEAT_DISTRIBUTION_CONTROLLER).config[EmitterRating.FIELD]
        assert written == pytest.approx(1.1 * curve.building_heating_load_in_watt * ((70.0 - room) / (50.0 - room)) ** 1.3)
        assert RealizedDesignDay.supply_temperature_in_celsius(dataclasses.asdict(curve)) == pytest.approx(50.0)
        assert line(system, DesignDay.REPORT_PATH).value == pytest.approx(50.0)
        assert "at their stated 50 °C design supply" in line(system, EmitterRating.REPORT_PATH).note

    def test_the_buildings_design_flow_goes_with_the_emitters_a_plan_replaces(self) -> None:
        """New radiators without a planned value: sized at their type's design point, the building's value approximated."""
        system = translate(stated_flow(mockup([HEAT_PUMP_MEASURE, insulation(), NEW_RADIATORS]), 55))

        assert EmitterRating.FIELD not in selected_entry(system, Targets.HEAT_DISTRIBUTION_CONTROLLER).config
        stated = line(system, DESIGN_FLOW)
        assert (stated.status, stated.value) == (ReportStatus.APPROXIMATED, 55)
        assert "their type's design supply" in stated.note

    def test_a_stated_null_is_defaulted(self) -> None:
        """Null states nothing: the kept radiators are sized at their type's 70 °C, and the file is the one without the option."""
        system = translate(stated_flow(mockup([]), None))

        stated = line(system, DESIGN_FLOW)
        assert (stated.status, stated.value) == (ReportStatus.DEFAULTED, 70.0)
        assert stated.note == "not stated (null); the emitters are kept and sized at the 70 °C design supply of the RADIATOR type written"
        assert without_name(system) == without_name(translate(mockup([])))

    def test_a_stated_null_beside_a_substituted_emitter_names_the_written_types_supply(self) -> None:
        """A low-temperature radiator is written as surface heating: the null is defaulted to its 35 °C."""
        document = stated_flow(mockup([]), None)
        document["home_inventory"]["already_performed_measures"]["heat_distribution_system"]["type_of_system"] = "low_temperature_radiator"
        stated = line(translate(document), DESIGN_FLOW)

        assert (stated.status, stated.value) == (ReportStatus.DEFAULTED, 35.0)
        assert "35 °C design supply of the FLOORHEATING type written" in stated.note

    def test_a_stated_null_beside_new_emitters_names_their_supply(self) -> None:
        """New radiators without a planned value are sized at their type's 70 °C; with one, at the plan's value."""
        unstated = line(translate(stated_flow(mockup([HEAT_PUMP_MEASURE, NEW_RADIATORS]), None)), DESIGN_FLOW)
        at_fifty = {"id": "heat_distribution_system", "options": {"type_of_system": "conventional_radiator", "design_flow_temperature_in_celsius": 50}}
        planned = line(translate(stated_flow(mockup([HEAT_PUMP_MEASURE, at_fifty]), None)), DESIGN_FLOW)

        assert (unstated.status, unstated.value) == (ReportStatus.DEFAULTED, 70.0)
        assert "installs new emitters, sized at the 70 °C design supply of the RADIATOR type written" in unstated.note
        assert (planned.status, planned.value) == (ReportStatus.DEFAULTED, 50)
        assert planned.note == "not stated (null); the package's heat_distribution_system measure installs new emitters at its stated 50 °C"

    def test_a_design_flow_outside_its_types_range_is_used_and_named(self) -> None:
        """Conventional radiators at 45 °C: below the 55-75 °C usual for them, used as stated."""
        stated = line(translate(stated_flow(mockup([]), 45)), DESIGN_FLOW)

        assert stated.status is ReportStatus.USED
        assert "45 °C lies outside the 55-75 °C usual for conventional_radiator emitters" in stated.note

    def test_direct_electric_heating_lists_the_design_flow(self) -> None:
        """No water circuit, no emitters for the value to rate: the list's conditional entry."""
        document = stated_flow(mockup([]), 55)
        document["home_inventory"]["already_performed_measures"]["heating_system"] = {"type_of_system": "electric_heating"}
        system = translate(document)

        stated = line(system, DESIGN_FLOW)
        assert stated.status is ReportStatus.NOT_IMPLEMENTED_YET
        assert "no water circuit" in stated.note

    def test_direct_electric_heating_has_no_emitter_rating(self) -> None:
        """No water circuit, no rating and no design-day supply."""
        system = translate(mockup([{"id": "heating_system", "options": {"type_of_system": "electric_heating"}}]))

        assert system.report.line(EmitterRating.REPORT_PATH) is None
        assert system.report.line(DesignDay.REPORT_PATH) is None

    def test_a_gas_boiler_gets_the_rating_but_no_flow_temperature(self) -> None:
        """A boiler follows the curve; only the heat pump is rated at a flow temperature."""
        system = translate(mockup([]))

        assert system.report.line(EmitterRating.REPORT_PATH) is not None
        assert system.report.line(DesignDay.REPORT_PATH) is None

    def test_a_dutch_heat_pump_translates_at_minus_ten_and_is_left_to_fail_at_its_build(self) -> None:
        """Decision 3 of 2026-11-30: the translation does not hide the -10 °C hplib cannot rate (4g9.127)."""
        system = translate(mockup([HEAT_PUMP_MEASURE], country="NL"))

        assert realized(system)[HEAT_PUMP].heating_reference_temperature_in_celsius == -10.0
