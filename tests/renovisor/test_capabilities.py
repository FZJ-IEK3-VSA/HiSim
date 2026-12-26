"""T-NIY and T-CAP: the list is honest in both directions, and the document says what runs do.

**T-NIY** is the fail-loud rule of §1.6 in test form. Over the whole probe set: every
``not_implemented_yet`` report line carries a note (which can only come from an entry, because
the only way to write such a line is to ask the list for one), and every entry of
``not_implemented_yet.yaml`` is reached by at least one probe. An entry nothing reaches is
either an omission somebody has since implemented -- delete it -- or a sentence about a request
nobody can send, which is a promise no run can keep.

**T-CAP** is the tally: the document's measure-level counts, computed from the probes rather
than declared, compared against the frontend side's §4.2 table adjusted for decision D-D. D-D
moves five measures the spec counted as implemented onto the list, because the recorded twins
had no night-setback group, no air conditioner and no energy management system without a
battery.
"""

import re
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Set

import pytest

from hisim.renovisor.capabilities import (
    Aggregation,
    CapabilitySchema,
    ConditionLevel,
    Conditions,
    FieldShape,
    MaterialRows,
    NoteAggregation,
    Observation,
    Probe,
    ProbeKind,
    ProbeResult,
    ProbeRunner,
    ProbeSet,
    Refusals,
    ResultsSection,
    SchemaLeaves,
)
from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.costs import CostSchema
from hisim.renovisor.inventory import InventoryPaths
from hisim.renovisor.kpis import KpiSchema
from hisim.renovisor.request import (
    AccessLevel,
    Bound,
    Bounds,
    CatalogueTable,
    ContractVersion,
    InventorySchema,
    Material,
    MaterialTable,
    ProblemCode,
    Request,
    RequestError,
    SchemaProblems,
    ValueType,
)
from hisim.renovisor.vocabulary import HeatGenerator, ReportStatus
from hisim.renovisor.whitelist import TranslatorError, Whitelist

#: The tally of §4.2 as decision D-D leaves it. The frontend side's spec counted 16 / 9 / 7;
#: `air_conditioners`, `temperature_control_system` and
#: `optimize_behaviour_for_self_consumption_of_pv` move to the list because the twins have no
#: group for them, which is three measures off `supported` and one off `approximated`. Contract
#: PR #10 (2026-09-22) then gave `cavity_wall_insulation`, `basement_internal_insulation` and
#: `top_floor_ceiling_insulation` a `material` option: the translator stopped picking their
#: material itself, and the three move from `approximated` to `supported` (15 / 7 became 18 / 4).
#: hisim-7hq9 and hisim-l56w (2026-09-26) then reported `hot_water_system.supply` and
#: `solar_thermal_system.supplies` honestly: every twin makes the hot water on its generator and
#: feeds the collector into the hot-water storage alone, so no value of either option selects
#: anything and both measures move from `supported` to `approximated` (18 / 4 became 16 / 6).
#: Contract 12da9bb (route E, 2026-12-04) renamed seven measures, outside_shading to window_shading
#: among them, and added eighteen more, every one of them on the list (10 became 28). Two
#: measures gained an `everyone` option HiSim does not read -- cavity_wall_insulation its
#: `fill_extent_in_percent`, temperature_setpoints its `cooling_setpoint_in_celsius` -- so a request
#: stating it gets an approximated measure, and both move from `supported` to `approximated`
#: (16 / 6 became 14 / 8). The two basement wall measures keep their layer on the floor, since neither
#: the catalogue (`envelope_element: none`) nor HiSim's building has a basement-wall element, and
#: say so: both move from `supported` to `approximated` (14 / 8 became 12 / 10). Route E step 4e
#: (2026-12-05) reads a planned cavity fill's extent, and cavity_wall_insulation moves back to
#: `supported` (12 / 10 became 13 / 9). Step 4g models two of route E's new insulation measures:
#: internal_thermal_plaster_insulation is `supported`, a layer like the dry lining's, and
#: room_in_roof_insulation `approximated`, one layer on the whole roof (13 / 9 / 28 became 14 / 10 / 26);
#: external_foundation_insulation stays on the list. Contract 7df3b02 (2026-12-10) replaced
#: electric_vehicle by vehicles, every car of the household, which is on the list as its
#: predecessor was (14 / 10 / 26 unchanged). Contract a2dc2f4 (2026-12-14) made `solar_thermal_system.supplies`
#: an `advanced` option, and only `basic` options decide a measure's status (owner decision of 2026-12-14), so the
#: `dhw_only` the twins wire whatever the request says no longer approximates the collector, which moves from
#: `approximated` to `supported` (14 / 10 / 26 became 15 / 9 / 26). The five assessments with Irish cost rows
#: (batch 2026-12-21_ie_assessments) left the list and are `supported` (15 / 9 / 26 became 20 / 9 / 21).
#: The heating controls and the radiator reflector panels got Irish cost rows and are `approximated`,
#: since their savings are not simulated (20 / 9 / 21 became 20 / 11 / 19).
#: The white appliances got Irish cost rows and are `approximated`,
#: since their savings are not simulated (20 / 11 / 19 became 20 / 12 / 18).
#: The cars, priced as their home charger, got Irish cost rows and are `approximated`,
#: since their savings are not simulated (20 / 12 / 18 became 20 / 13 / 17).
#: Air tightness measures and foundation insulation got researched Irish cost rows and are `approximated`,
#: since their savings are not simulated (20 / 13 / 17 became 20 / 15 / 15).
#: The facade finishes and the roof coverings got Irish cost rows and are `approximated`,
#: since their effect is not simulated (20 / 15 / 15 became 20 / 17 / 13).
#: The window shading and the removable window covers got Irish cost rows and are `approximated`,
#: since their effect is not simulated (20 / 17 / 13 became 20 / 19 / 11).
#: The ventilation systems and the sealing of air leaks by the household got Irish cost rows and are `approximated`,
#: since their effect is not simulated (20 / 19 / 11 became 20 / 21 / 9).
#: The dehumidifiers and the air conditioners got Irish cost rows and are `approximated`,
#: since their effect is not simulated (20 / 21 / 9 became 20 / 23 / 7).
#: The air conditioners are simulated since, and stay `approximated`: an evaporative cooler is only priced, and a unit with
#: several indoor units is simulated as one.
#: Hydraulic balancing, LED lighting and the small wind and hydro generators got Irish cost rows and are `approximated`,
#: since their effect is not simulated (20 / 23 / 7 became 20 / 26 / 4).
#: The removal of a chimney got Irish cost rows and is `approximated`,
#: since its effect is not simulated (20 / 26 / 4 became 20 / 27 / 3).
#: The consumer unit and the survey of wooden beam ends got Irish cost rows and are `supported`,
#: since they change no energy use (20 / 27 / 3 became 22 / 27 / 1).
EXPECTED_TALLY: Dict[str, int] = {"supported": 22, "approximated": 27, "not_implemented_yet": 1}

#: The measures the list carries at measure level, which is what the tally above counts.
EXPECTED_NOT_IMPLEMENTED = {
    "optimize_behaviour_for_self_consumption_of_pv",
    # Contract 12da9bb's measures HiSim has no model for, economics-only (EconomicsOnly.SPECS) and listed until priced.
}


@pytest.mark.base
class TestTheProbeSet:
    """The set is data, and it covers the two ends of the sparseness rule."""

    def test_the_anchor_is_the_vendored_mockup_with_an_empty_package(self) -> None:
        """One example, pointed at by both sides of the contract."""
        anchor = ProbeSet.anchor()

        assert anchor["package"]["measures"] == []
        assert anchor["home_inventory"]["already_performed_measures"]["heating_system"]["type_of_system"] == "conventional_gas_heating"

    def test_a_null_a_schema_enum_declares_is_probed_as_an_explicit_null(self) -> None:
        """``null`` in an enum is a declared value, so it is probed (as :attr:`Probe.NULL`) after the strings beside it."""
        leaf = {"type": ["string", "null"], "enum": ["heating_dominated", "cooling_dominated", "mixed", None]}

        assert ProbeSet.schema_points("home_inventory.location.climate_type", leaf) == (
            ("heating_dominated", "cooling_dominated", "mixed", Probe.NULL), FieldShape.ENUMERATED,
        )
        assert ProbeSet.varied_fields()["home_inventory.location.climate_type"][-1] == Probe.NULL

    def test_the_probe_material_is_the_mockups_external_insulation_row(self) -> None:
        """No material is typed twice: the mockup's row is what every measure probe carries where its measure takes it."""
        mockup = ContractFiles.request_mockup()
        row = next(measure for measure in mockup["package"]["measures"] if measure["id"] == "external_insulation")
        expected = row["options"][CatalogueTable.MATERIAL]

        assert ProbeSet.material() == expected == "eps_rigid_board"
        for measure_id in CatalogueTable.ids():
            options = ProbeSet.package(measure_id).get("options", {})
            if CatalogueTable.MATERIAL in options:
                assert options[CatalogueTable.MATERIAL] == ProbeSet.material_for(measure_id)
                assert options[CatalogueTable.MATERIAL] in MaterialTable.ids_for(measure_id), measure_id

    def test_a_mockup_without_that_row_is_refused_by_name(self) -> None:
        """The probe set has no fallback material; losing the mockup's row is a loud failure."""
        mockup = ContractFiles.request_mockup()
        mockup["package"]["measures"] = [measure for measure in mockup["package"]["measures"] if measure["id"] != "external_insulation"]

        with pytest.raises(ValueError, match="calculation-request.mockup-1.yaml carries no 'external_insulation'"):
            ProbeSet.material(mockup)

    def test_a_measure_the_mockups_row_does_not_name_takes_its_first_row(self) -> None:
        """A cavity takes no EPS board: its probes send the first row naming the measure that states a conductivity."""
        assert ProbeSet.material_for("external_insulation") == ProbeSet.material()
        assert ProbeSet.material_for("cavity_wall_insulation") == MaterialRows.first("cavity_wall_insulation")
        assert MaterialRows.first("cavity_wall_insulation") == MaterialTable.ids_for("cavity_wall_insulation")[0]
        assert MaterialRows.first("no_such_measure") is None

    def test_the_alternative_row_names_the_measure_with_another_conductivity(self) -> None:
        """The first row in file order whose conductivity differs from the base's, so a material probe moves the U-value."""
        alternative = MaterialRows.alternative("external_insulation", ProbeSet.material())

        assert alternative is not None and alternative in MaterialTable.ids_for("external_insulation")
        assert Material.of(alternative).thermal_conductivity_w_mk != Material.of(ProbeSet.material()).thermal_conductivity_w_mk
        assert MaterialRows.alternative("no_such_measure", ProbeSet.material()) is None

    def test_every_material_probe_sends_a_second_real_row_for_its_measure(self) -> None:
        """hisim-8mjc: the row is one the measure's reverse lookup names, with another conductivity where the file has one.

        A measure materials.yaml names a single row for is probed with that row where its measure probe
        leaves the material out, and not at all where the measure requires its material: the thermal
        plaster since step 4g, whose measure probe already sends its one row.
        """
        probed = {
            str(probe.subject).split(".", maxsplit=1)[0]: probe.value
            for probe in ProbeSet.build()
            if probe.kind is ProbeKind.OPTION and str(probe.subject).endswith(f".{CatalogueTable.MATERIAL}")
        }
        with_material = [
            measure_id for measure_id in CatalogueTable.ids() if CatalogueTable.material_option(measure_id)
        ]
        single_and_required = {
            measure_id
            for measure_id in with_material
            if MaterialRows.alternative(measure_id, ProbeSet.material_for(measure_id)) is None
            and CatalogueTable.MATERIAL in CatalogueTable.required(measure_id)
        }

        assert single_and_required == {"internal_thermal_plaster_insulation"}
        assert sorted(probed) == sorted(set(with_material) - single_and_required)
        for measure_id, material in probed.items():
            assert material in MaterialTable.ids_for(measure_id), measure_id
            base = ProbeSet.material_for(measure_id)
            if MaterialRows.alternative(measure_id, base) is None:
                assert material == base, measure_id
                continue
            assert Material.of(material).thermal_conductivity_w_mk != Material.of(base).thermal_conductivity_w_mk, measure_id

    def test_the_bare_baseline_carries_no_optional_block_at_all(self) -> None:
        """The request the defect of c02bc801 was never exercised by: every occurrence but the generator unstated (null).

        The five keys every inventory states since contract 7df3b02 are ``{}``: the building has them, nothing more.
        """
        bare = next(probe for probe in ProbeSet.build() if probe.kind is ProbeKind.BARE)
        inventory = bare.document(ProbeSet.anchor())["home_inventory"]
        stated = inventory["already_performed_measures"]
        required = SchemaLeaves.required_occurrence_keys()

        assert required == ("windows", "external_doors", "facade_surface", "roof_covering", "temperature_setpoints")
        assert stated["heating_system"] == ProbeSet.anchor()["home_inventory"]["already_performed_measures"]["heating_system"]
        assert all(stated[key] == {} for key in required)
        assert all(value is None for key, value in stated.items() if key != "heating_system" and key not in required)
        envelope = inventory["building_config"]["envelope_details"]
        assert "shape" not in envelope["roof"]
        assert not any("u_value_in_watt_per_m2_per_kelvin" in envelope[block] for block in ("roof", "facade", "floor"))

    def test_every_catalogue_measure_and_option_value_is_probed(self) -> None:
        """A value added to the catalogue tomorrow is probed tomorrow, with no probe written."""
        names = {probe.name for probe in ProbeSet.build()}

        for measure_id in CatalogueTable.ids():
            assert f"measure:{measure_id}" in names
            for option in CatalogueTable.options_of(measure_id):
                if option.value_type is ValueType.MATERIAL:
                    continue  # a material is probed with one second row of materials.yaml, not with a value list
                for value in option.values or ():
                    assert f"option:{measure_id}.{option.name}={value}" in names

    def test_the_set_is_bigger_than_the_catalogue_and_smaller_than_a_test_suite(self) -> None:
        """About a thousand probes is what a pure translator buys: the whole set runs in under two minutes."""
        assert 200 < len(ProbeSet.build()) < 1300

    def test_every_settable_leaf_of_the_inventory_and_the_wrapper_is_varied(self) -> None:
        """hisim-qzyv: a field added to the inventory, an occurrence key or option is probed without anybody writing a probe."""
        varied = ProbeSet.varied_fields()

        for path, _leaf in SchemaLeaves.settable():
            assert ProbeSet.concrete(path) in varied, path

    def test_every_occurrence_key_and_its_options_are_settable_leaves(self) -> None:
        """Every ``already_performed_measures`` key is a leaf of its own, and so is each option a building's occurrence takes."""
        settable = {path for path, _leaf in SchemaLeaves.settable()}

        for key in SchemaLeaves.occurrence_keys():
            assert f"home_inventory.already_performed_measures.{key}" in settable, key
            for option in CatalogueTable.options_of(key):
                assert f"home_inventory.already_performed_measures.{key}.{option.name}" in settable, (key, option.name)

    def test_every_probe_passes_the_two_schemas_and_the_contract_triple(self) -> None:
        """A probe a schema refuses would report a malformed request rather than a capability.

        The cross-statement rules and the semantic checks may refuse a probe -- ``ES`` has no TABULA
        typology -- which is what such a probe is there to show; the wrapper schema, the contract triple
        and the inventory's schema may not, and neither may the prelude a field probe is measured from.
        """
        anchor = ProbeSet.anchor()
        requests = {probe.name: probe.document(anchor) for probe in ProbeSet.build()}
        requests.update({f"prelude:{path}": ProbeSet.prelude(path).document(anchor) for path in ProbeSet.varied_fields()})

        for name, request in requests.items():
            problems = (
                SchemaProblems.of(request) + ContractVersion.problems(request["contract"]) + InventorySchema.problems(request["home_inventory"])
            )
            assert not problems, (name, [problem.to_json() for problem in problems])

    def test_a_hand_chosen_value_list_wins_over_the_schema(self) -> None:
        """The country is a free string in the contract; the probe set varies it over the three HiSim has weather for."""
        plan = ProbeSet.field_plan()

        for path, values in ProbeSet.FIELD_VALUES.items():
            assert plan[path] == (tuple(values), FieldShape.ENUMERATED), path
        assert plan["home_inventory.location.country_code"] == (("IE", "NL", "ES"), FieldShape.ENUMERATED)

    def test_a_point_inside_an_exclusive_bound_is_derived_from_the_range(self) -> None:
        """An inclusive bound is probed at itself, an exclusive one just inside it; an open end is a choice of the table."""
        assert ProbeSet.bound_points("u", Bound(0, 10, low_exclusive=True), integer=False) == (0.01, 10)
        assert ProbeSet.bound_points("n", Bound(0, 5, low_exclusive=True), integer=True) == (1, 5)
        assert ProbeSet.bound_points("y", Bound(1900, 2100), integer=True) == (1900, 2100)
        assert ProbeSet.bound_points("vehicles.cars.battery_capacity_in_kwh", None, integer=False) == ProbeSet.OPEN_END_POINTS["vehicles.cars.battery_capacity_in_kwh"]
        with pytest.raises(KeyError, match="OPEN_END_POINTS"):
            ProbeSet.bound_points("open", Bound(0, None), integer=False)
        with pytest.raises(KeyError, match="OPEN_END_POINTS"):
            ProbeSet.bound_points("unbounded", None, integer=False)

    def test_an_option_is_probed_at_its_own_bound_on_the_building_and_in_the_plan(self) -> None:
        """An existing insulation layer is probed at 1 mm and the table's open end, a planned one at 10 and 500 mm."""
        assert ProbeSet.option_points("external_insulation", "thickness_in_mm", stage_zero=False) == (10, 500)
        assert ProbeSet.option_points("external_insulation", "thickness_in_mm", stage_zero=True) == (1, 300)
        assert ProbeSet.option_points("photovoltaic_system", "faces.azimuth_in_degree", stage_zero=False) == (0, 359.64), "a step inside 360"

    def test_a_face_record_names_the_anchors_face_and_a_required_one_is_sent_by_the_measure_probe(self) -> None:
        """Contract a2dc2f4: a face record names a face the roof lists; a plan's required ``faces`` is probed by ``measure:`` alone."""
        faces = CatalogueTable.option("photovoltaic_system", "faces")
        collector = CatalogueTable.option("solar_thermal_system", "faces")
        assert faces is not None and collector is not None

        assert ProbeSet.anchor_face() == {"azimuth_in_degree": 180, "tilt_in_degree": 30}
        record = ProbeSet.record("photovoltaic_system", faces)
        assert {name: record[name] for name in ("azimuth_in_degree", "tilt_in_degree")} == ProbeSet.anchor_face()
        assert ProbeSet.option_values("photovoltaic_system", faces, stage_zero=False) == ()
        assert ProbeSet.option_values("photovoltaic_system", faces, stage_zero=True) == ([record],)
        assert ProbeSet.option_values("solar_thermal_system", collector, stage_zero=False) == ([ProbeSet.record("solar_thermal_system", collector)],)
        assert ProbeSet.package("photovoltaic_system") == {"id": "photovoltaic_system", "options": {"faces": [record]}}

    def test_a_new_schema_leaf_is_probed_or_named(self) -> None:
        """A boolean a schema adds is probed at both values, an occurrence key at its two statements; a string nobody chose values for stops the build."""
        assert ProbeSet.points("applicant.owns_a_dog", {"type": "boolean"}) == ((True, False), FieldShape.ENUMERATED)
        assert ProbeSet.points("home_inventory.x.kind", {"type": ["string", "null"], "enum": ["a", "b", None]}) == (
            ("a", "b", Probe.NULL), FieldShape.ENUMERATED
        )
        assert ProbeSet.points("home_inventory.already_performed_measures.battery_system", {"x-occurrence": "battery_system"}) == (
            ("none", Probe.NULL), FieldShape.ENUMERATED
        )
        with pytest.raises(KeyError, match="applicant.nickname"):
            ProbeSet.points("applicant.nickname", {"type": "string"})

    def test_a_cost_probe_keeps_the_cheap_end_at_or_below_the_expensive_one(self) -> None:
        """``measure.cost.band_invalid`` is the semantic check a band probe must not trip by accident, in either pair."""
        anchor = ProbeSet.anchor()
        cost_probes = [probe for probe in ProbeSet.build() if str(probe.subject).startswith("package.measures[")]

        assert len(cost_probes) == 9, "two points of each of the four prices and one source"
        for probe in cost_probes:
            (entry,) = probe.document(anchor)["package"]["measures"]
            name = str(probe.subject).rsplit(".", 1)[1]
            assert entry["id"] == ProbeSet.COST_MEASURES[name]
            unit = "kwp" if "min_in_euro_per_kwp" in entry["cost"] else "m2"
            assert entry["cost"][f"min_in_euro_per_{unit}"] <= entry["cost"][f"max_in_euro_per_{unit}"], probe.name


class TestTheListIsHonestInBothDirections:
    """T-NIY, which runs on every pull request."""

    @pytest.mark.base
    def test_every_entry_names_its_bead_or_why_it_has_none(self) -> None:
        """hisim-bc02: an omission is written down with an owner or with a reason, never bare."""
        entries = Whitelist.load().entries()

        assert entries
        for entry in entries:
            assert bool(entry.tracked) != bool(entry.deliberate), entry.key()
            assert all(Whitelist.BEAD_ID.match(bead) for bead in entry.tracked), entry.key()

    @pytest.mark.base
    @pytest.mark.parametrize(
        "fate",
        [
            "",
            "  tracked: hisim-component-physics-4g9.6\n  deliberate: Never.\n",
            "  tracked: roadmap/simulation_issues.md item 8\n",
            "  tracked: [hisim-component-physics-4g9.6, challenges.md D-D]\n",
        ],
        ids=["neither", "both", "a document", "a list with a document"],
    )
    def test_an_entry_without_a_bead_or_a_reason_is_refused(self, tmp_path: Path, fate: str) -> None:
        """The loader, not a reviewer, is what refuses an entry that says nothing of its fate."""
        listed = tmp_path / "not_implemented_yet.yaml"
        listed.write_text("- path: home_inventory.already_performed_measures.heating_system.condition\n  note: No condition read.\n" + fate, encoding="utf-8")

        with pytest.raises(TranslatorError, match="heating_system.condition"):
            Whitelist.load(listed)

    @pytest.mark.base
    def test_a_list_of_beads_is_read_as_one_entry_tracked_by_each(self, tmp_path: Path) -> None:
        """One entry may cover several features, each with its own bead."""
        listed = tmp_path / "not_implemented_yet.yaml"
        listed.write_text(
            "- path: home_inventory.already_performed_measures.heating_system.condition\n  note: No condition read.\n"
            "  tracked: [hisim-6clg, hisim-renovisor-translator-epc.4]\n",
            encoding="utf-8",
        )

        assert Whitelist.load(listed).entries()[0].tracked == ("hisim-6clg", "hisim-renovisor-translator-epc.4")


class TestTheDocument:
    """T-CAP: the shape, the tally and the notes."""

    @pytest.mark.base
    def test_a_pair_with_the_entrys_status_but_its_own_note_is_a_condition(self) -> None:
        """The note is what the document publishes, so a combination listed for another reason says so."""
        terms = [{"path": "home_inventory.already_performed_measures.heating_system.type_of_system", "in": ["air_source_heat_pump"]}]
        entry: Dict[str, Any] = {"status": "not_implemented_yet", "note": "Boilers have no field."}

        Conditions.add(entry, ConditionLevel.OPTION, (ReportStatus.NOT_IMPLEMENTED_YET, "Boilers have no field."), lambda: terms)
        Conditions.add(entry, ConditionLevel.OPTION, (ReportStatus.NOT_IMPLEMENTED_YET, None), lambda: terms)
        assert "conditions" not in entry
        Conditions.add(entry, ConditionLevel.OPTION, (ReportStatus.NOT_IMPLEMENTED_YET, "Rated elsewhere."), lambda: terms)
        assert entry["conditions"] == [{"when": terms, "status": "not_implemented_yet", "note": "Rated elsewhere."}]

    @pytest.mark.base
    def test_a_pair_with_one_of_the_entrys_joined_notes_is_no_condition(self) -> None:
        """An entry whose probes tie with two sentences carries both, so a pair observing either is the entry's own."""
        terms = [{"path": "home_inventory.already_performed_measures.heating_system.type_of_system", "in": ["air_source_heat_pump"]}]
        entry: Dict[str, Any] = {"status": "used", "note": NoteAggregation.SEPARATOR.join(["The row's value.", "The declared value."])}

        Conditions.add(entry, ConditionLevel.OPTION, (ReportStatus.USED, "The declared value."), lambda: terms)
        assert "conditions" not in entry

    @pytest.mark.base
    def test_a_term_is_matched_as_the_request_states_it(self) -> None:
        """A leaf the request does not state never matches; a value compares as JSON, so 1 is not true."""
        request = {"home_inventory": {"already_performed_measures": {"heating_system": {"type_of_system": "air_source_heat_pump", "electric_backup_heater": True}}}}
        on_heat_pump = [{"path": "home_inventory.already_performed_measures.heating_system.type_of_system", "in": ["air_source_heat_pump", "hybrid_heat_pump"]}]

        assert Conditions.holds(on_heat_pump, request)
        assert not Conditions.holds([{"path": "home_inventory.already_performed_measures.hot_water_system.type_of_system", "in": ["district_heating"]}], request)
        assert not Conditions.holds(
            [{"path": "home_inventory.already_performed_measures.heating_system.electric_backup_heater", "in": [1]}], request
        )
        assert Conditions.read(request, "home_inventory.already_performed_measures.heating_system.type_of_system") == (True, "air_source_heat_pump")
        assert Conditions.read(request, "home_inventory.location.country_code") == (False, None)

    @pytest.mark.base
    def test_a_package_term_is_read_from_the_requests_package(self) -> None:
        """``package.measures[id=<id>].options.<name>`` is read from the package entry with that id."""
        request = {"package": {"measures": [{"id": "hot_water_system", "options": {"type_of_system": "outdoor_air_heat_pump_water_heater"}}]}}
        option = [{"path": "package.measures[id=hot_water_system].options.type_of_system", "in": ["outdoor_air_heat_pump_water_heater"]}]

        assert Conditions.holds(option, request)

    @pytest.mark.base
    def test_a_term_the_schema_cannot_spell_stops_the_build(self) -> None:
        """A removal or an applicant answer is no term; a condition that needed one would announce too much."""
        with pytest.raises(ValueError, match="cannot state"):
            Conditions.terms({"home_inventory.building_config.envelope_details.facade.u_value_in_watt_per_m2_per_kelvin": None,
                              "package.measures[id=external_insulation].options.thickness_in_mm": 100},
                             "package.measures[id=external_insulation", "pair:x")
        with pytest.raises(ValueError, match="no other change"):
            Conditions.terms({"home_inventory.already_performed_measures.heat_distribution_system.design_flow_temperature_in_celsius": 40},
                             "home_inventory.already_performed_measures.heat_distribution_system.design_flow_temperature_in_celsius", "pair:x")

    @pytest.mark.base
    def test_a_pairs_changes_are_its_inventory_leaves_and_its_package_options(self) -> None:
        """An occurrence is flattened into its options, an option of a package entry is one leaf, an explicit null is ``None``."""
        probe = Probe(
            name="pair:x",
            kind=ProbeKind.PAIR,
            inventory={"already_performed_measures.solar_thermal_system": {"supplies": "dhw_only"}, "already_performed_measures.battery_system": Probe.NULL},
            measures=[{"id": "external_insulation", "options": {"material": "eps_rigid_board"}, "cost": {"min_in_euro_per_m2": 1}}],
        )

        assert Conditions.changes(probe) == {
            "home_inventory.already_performed_measures.solar_thermal_system.supplies": "dhw_only",
            "home_inventory.already_performed_measures.battery_system": None,
            "package.measures[id=external_insulation].options.material": "eps_rigid_board",
            "package.measures[id=external_insulation].cost": {"min_in_euro_per_m2": 1},
        }


class TestTheRunner:
    """Every probe goes through validate, apply and translate, and nothing else."""

    @pytest.mark.base
    def test_a_refused_probe_is_a_result_rather_than_an_exception(self) -> None:
        """``ES`` has no TABULA typology; that is a refusal the document records, not a crash."""
        probe = Probe(
            name="field:location.country_code=ES", kind=ProbeKind.FIELD, inventory={"location.country_code": "ES"},
            subject="home_inventory.location.country_code",
        )

        results = ProbeRunner().run([probe])

        assert results[0].refused == ("location.country.unsupported",)


class TestANoteFollowsTheStatusItExplains:
    """The step 8 addendum A: an entry is explained by the probe that set its status.

    The defect this pins: the collector's ``supplies`` was published as
    ``not_implemented_yet`` -- because one probe asked for ``dhw_and_space_heating`` -- while
    carrying the sentence of ``dhw_only``, the value that works. A reader of the document was
    told an item was missing and handed the explanation of the item that is not.
    """

    @staticmethod
    def _result(name: str, path: str, status: ReportStatus, note: str) -> ProbeResult:
        """Return one probe result carrying one field line, for the aggregation to reduce."""
        return ProbeResult(
            probe=Probe(name=name, kind=ProbeKind.BLOCK), fields={path: (status, note)}
        )

    @pytest.mark.base
    def test_a_two_probe_field_carries_the_note_of_the_probe_that_set_the_status(self) -> None:
        """Two probes, two statuses, two sentences: the published one follows the status."""
        path = "home_inventory.example.field"
        entries = Aggregation.fields(
            (
                self._result("first", path, ReportStatus.USED, "the value that works"),
                self._result("second", path, ReportStatus.NOT_IMPLEMENTED_YET, "no model for it"),
            )
        )

        assert entries[0]["status"] == ReportStatus.NOT_IMPLEMENTED_YET.value
        assert entries[0]["note"] == "no model for it"

    @pytest.mark.base
    def test_probes_that_tie_at_the_worst_status_carry_all_their_sentences(self) -> None:
        """Each is true of a different request, so picking one of them would hide the other."""
        path = "home_inventory.example.field"
        entries = Aggregation.fields(
            (
                self._result("first", path, ReportStatus.USED, "the value that works"),
                self._result("second", path, ReportStatus.NOT_IMPLEMENTED_YET, "no heat pump"),
                self._result("third", path, ReportStatus.NOT_IMPLEMENTED_YET, "no immersion"),
            )
        )

        assert entries[0]["note"] == f"no heat pump{NoteAggregation.SEPARATOR}no immersion"

    @pytest.mark.base
    def test_two_probes_that_tie_with_the_same_sentence_carry_it_once(self) -> None:
        """A sentence repeated by every probe of a kind is still one sentence."""
        observations = (
            Observation(ReportStatus.NOT_IMPLEMENTED_YET, "one sentence"),
            Observation(ReportStatus.NOT_IMPLEMENTED_YET, "one sentence"),
        )

        assert NoteAggregation.note_of(observations, ReportStatus.NOT_IMPLEMENTED_YET) == "one sentence"

    @pytest.mark.base
    def test_a_status_with_no_sentence_behind_it_carries_none(self) -> None:
        """A note belonging to another status is not borrowed to fill the gap."""
        observations = (
            Observation(ReportStatus.USED, "a used sentence"),
            Observation(ReportStatus.APPROXIMATED, None),
        )

        assert NoteAggregation.note_of(observations, ReportStatus.APPROXIMATED) is None


class TestTheResultsSection:
    """The step 8 addendum B: what the caller gets back, beside what the translator accepts."""

    @pytest.mark.base
    def test_it_is_generated_from_the_payload_tables_and_not_from_a_second_list(self) -> None:
        """The section is the two schema tables serialized, entry for entry."""
        section = ResultsSection.build()

        assert section["kpis"] == [row.to_json() for row in KpiSchema.rows()]
        assert section["costs"] == [row.to_json() for row in CostSchema.rows()]


def _bound_of(path: str) -> Dict[str, Any]:
    """Return the bound one request path publishes, in the document's keywords: HiSim's table, else the schema leaf's.

    An occurrence option is bounded by its measure item as the building's (``Bounds.of_item`` with
    ``stage_zero``), any other inventory leaf by its path. Where the table has no entry, the bound
    keywords of the leaf as :meth:`SchemaLeaves.settable` enumerates it stand -- the walker that
    lists the fields, not the one :meth:`Aggregation.field_bound` reads; a leaf neither bounds gives ``{}``.
    """
    item = InventoryPaths.measure_item(path)
    bound = Bounds.of_item(item, stage_zero=True) if item is not None else Bounds.of_path(path)
    if bound is not None:
        return bound.published()
    leaf = dict(SchemaLeaves.settable()).get(path, {})
    return {keyword: leaf[keyword] for keyword in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum") if keyword in leaf}


class TestNumericOptions:
    """A numeric option publishes the inclusive ends of HiSim's bound for a planned measure, never a probe point."""

    @pytest.mark.base
    def test_every_free_numeric_option_has_two_probe_points(self) -> None:
        """A numeric option the catalogue adds without a bound or points fails here by name, not in a probe."""
        for measure_id in CatalogueTable.ids():
            for option in CatalogueTable.options_of(measure_id):
                if option.values is None and option.value_type in (ValueType.INTEGER, ValueType.NUMBER):
                    low, high = ProbeSet.option_points(measure_id, option.name, stage_zero=False)
                    assert low < high, (measure_id, option.name)

    @pytest.mark.base
    def test_a_bounded_option_is_probed_inside_its_bound(self) -> None:
        """Both points lie within the bound the request validation enforces, so no option probe is refused for its number."""
        for measure_id in CatalogueTable.ids():
            for option in CatalogueTable.options_of(measure_id):
                if option.values is not None or option.value_type not in (ValueType.INTEGER, ValueType.NUMBER):
                    continue
                bound = Bounds.of_item(f"{measure_id}.{option.name}", stage_zero=False)
                if bound is None:
                    continue
                for point in ProbeSet.option_points(measure_id, option.name, stage_zero=False):
                    assert bound.holds(point), (measure_id, option.name, point)


class TestNumericFields:
    """A numeric field publishes HiSim's own bounds table, else the schemas' bounds, never its probe points (PR #807)."""

    @pytest.mark.base
    @pytest.mark.parametrize(
        "path, published",
        [
            ("applicant.household_size", {"minimum": 1}),
            ("applicant.taxable_household_income_in_euro", {"minimum": 0}),
            ("package.measures[id=external_insulation].cost.min_in_euro_per_m2", {"minimum": 0}),
            ("package.measures[id=photovoltaic_system].cost.max_in_euro_per_kwp", {"minimum": 0}),
            ("home_inventory.building_config.envelope_details.facade.cavity_width_in_mm", {"minimum": 0}),
            ("home_inventory.building_config.envelope_details.roof.faces[].azimuth_in_degree", {"minimum": 0, "exclusiveMaximum": 360}),
            ("home_inventory.building_config.envelope_details.roof.faces[].tilt_in_degree", {"minimum": 0, "maximum": 90}),
            ("home_inventory.building_config.envelope_details.roof.faces[].area_in_m2", {"minimum": 0}),
            ("home_inventory.building_config.envelope_details.roof.faces[].shading_losses_in_percent", {"minimum": 0, "maximum": 100}),
        ],
    )
    def test_a_field_hisims_table_leaves_open_publishes_the_schemas_bound(self, path: str, published: Dict[str, Any]) -> None:
        """Steps 1 and 2 enforce these schema bounds, so the document publishes them where ``Bounds`` has no entry."""
        assert Bounds.of_path(path) is None
        assert Aggregation.field_bound(path) == published

    @pytest.mark.base
    def test_a_path_no_schema_describes_is_an_error(self) -> None:
        """A caller naming a leaf no request can carry fails by name rather than publishing nothing."""
        with pytest.raises(KeyError, match="no leaf"):
            SchemaLeaves.declared_bounds("home_inventory.building_config.general.no_such_leaf")

    @pytest.mark.base
    def test_every_probe_point_lies_inside_the_bounds_table(self) -> None:
        """A probe the bound refuses would report a refusal rather than a capability."""
        for path, (points, shape) in ProbeSet.field_plan().items():
            if shape is not FieldShape.NUMERIC or path.startswith(Aggregation.PACKAGE_PREFIX):
                continue
            item = InventoryPaths.measure_item(path)
            bound = Bounds.of_item(item, stage_zero=True) if item is not None else Bounds.of_path(path)
            for point in points:
                assert bound is None or bound.holds(point), (path, point)

    @pytest.mark.base
    def test_the_walker_reads_through_references_and_nullable_alternatives(self) -> None:
        """A leaf behind ``$ref`` and a nullable ``oneOf`` is found with its keywords merged; a non-local reference is refused."""
        block: Dict[str, Any] = {
            "properties": {
                "closed": {"oneOf": [{"type": "null"}, {"type": "number"}]},
                "open": {"type": ["string", "null"], "enum": ["a", None]},
            }
        }
        schema: Dict[str, Any] = {
            "properties": {"house": {"$ref": "#/$defs/house"}},
            "$defs": {
                "house": {"properties": {"block": {"oneOf": [{"type": "null"}, {"$ref": "#/$defs/block"}]}}},
                "block": block,
            },
        }

        leaves = dict(SchemaLeaves.walk(schema, schema, "root"))

        assert set(leaves) == {"root.house.block.closed", "root.house.block.open"}
        assert SchemaLeaves.types(leaves["root.house.block.closed"]) == {"number"}
        assert SchemaLeaves.types(leaves["root.house.block.open"]) == {"string", "null"}
        assert SchemaLeaves.types({}) == set()
        assert SchemaLeaves.resolve("#/$defs/block", schema) is block
        with pytest.raises(ValueError, match="only local references"):
            SchemaLeaves.resolve("other.json#/x", schema)

    @pytest.mark.base
    def test_an_occurrence_key_takes_none_only_where_its_stage_zero_is_possible(self) -> None:
        """``windows`` cannot be ``none`` (a building has windows); ``battery_system`` can."""
        assert SchemaLeaves.takes_none("battery_system")
        assert not SchemaLeaves.takes_none("windows")

    @pytest.mark.base
    def test_a_path_is_either_enumerated_or_numeric(self) -> None:
        """The hand-chosen value lists are enumerations, the open-end points numbers, so neither shadows the other."""
        shapes = ProbeSet.field_shapes()
        for path in ProbeSet.FIELD_VALUES:
            assert shapes[path] is FieldShape.ENUMERATED, path
        for path in ProbeSet.OPEN_END_POINTS:
            if path in shapes:
                assert shapes[path] is FieldShape.NUMERIC, path


class TestTheVersionSixDocument:
    """What measure-capabilities 0.6.0 adds (beads hisim-capability-refused-values-d3a8, hisim-capability-option-scope-27c4)."""

    @pytest.mark.base
    def test_a_fields_values_keep_the_order_its_probes_vary_them_in(self) -> None:
        """A refused value is listed where the schema declares it, not after the accepted ones; an unplanned value goes last."""
        values = [{"value": "AB"}, {"value": "MFH"}, {"value": "SFH"}, {"value": "XX"}]

        assert [item["value"] for item in Aggregation.in_plan_order(values, ["SFH", "TH", "MFH", "AB"])] == ["SFH", "MFH", "AB", "XX"]


def _missing_options(measure_id: str, options: Dict[str, Any]) -> Set[str]:
    """Return the options the validation names ``measure.option.missing`` for a package of one measure stating *options*."""
    request = ProbeSet.anchor()
    request["package"] = {"measures": [{"id": measure_id, "options": options}]}
    try:
        Request.parse(request)
    except RequestError as error:
        prefix = "package.measures[0].options."
        return {
            problem.path[len(prefix):]
            for problem in error.problems
            if problem.code is ProblemCode.MEASURE_OPTION_MISSING and problem.path.startswith(prefix) and "." not in problem.path[len(prefix):]
        }
    return set()


def _validated(probe: Probe) -> ProbeResult:
    """Return a probe's result from the request validation alone: refused with its problems, or accepted with no lines."""
    try:
        Request.parse(probe.document(ProbeSet.anchor()))
    except RequestError as error:
        return ProbeResult.of_problems(probe, error.problems)
    return ProbeResult(probe=probe)


def _bare_field_probe(path: str, value: Any) -> ProbeResult:
    """Return the validated probe of one inventory value on the anchor, without the value's prelude."""
    return _validated(ProbeSet._field_probe(Probe(name="no prelude", kind=ProbeKind.FIELD), path, value))  # pylint: disable=protected-access


@pytest.mark.base
class TestTheSchemaHiSimChecksAgainst:
    """The vendored capability schema with HiSim's changes (CapabilitySchema, bead hisim-renovisor-translator-epc.31)."""

    def test_every_problem_code_matches_the_pattern_an_unsupported_entry_is_held_to(self) -> None:
        """A code the pattern refused would fail the whole build the first time a probe is refused with it."""
        pattern = re.compile(CapabilitySchema.loaded()["components"]["schemas"]["ProblemCode"]["pattern"])

        assert [code.value for code in ProblemCode if not pattern.match(code.value)] == []
        assert pattern.match("heating.scop.w55_above_w35")

    def test_a_term_may_name_a_sibling_option_beside_the_other_changes(self) -> None:
        """The sibling-option sentence is appended to two descriptions, beside the term pattern and the code pattern."""
        schemas = CapabilitySchema.loaded()["components"]["schemas"]
        vendored = ContractFiles.capabilities_schema()["components"]["schemas"]

        for loaded, original in ((schemas["ConditionTerm"], vendored["ConditionTerm"]),
                                 (schemas["ImplementedOption"]["properties"]["conditions"], vendored["ImplementedOption"]["properties"]["conditions"])):
            assert loaded["description"].endswith(CapabilitySchema.SIBLING_OPTION_TERM)
            assert loaded["description"].startswith(str(original.get("description", "")).rstrip())
        assert schemas["ConditionTerm"]["properties"]["path"]["pattern"] == CapabilitySchema.TERM_PATTERN
        assert schemas["ProblemCode"]["pattern"] == CapabilitySchema.PROBLEM_CODE_PATTERN

    def test_an_options_access_level_is_one_of_the_contracts_three_in_the_shared_schema(self) -> None:
        """measure-capabilities 0.7.0 enumerates contract a2dc2f4's levels itself, so HiSim patches neither the enum nor the status rule."""
        schemas = CapabilitySchema.loaded()["components"]["schemas"]
        vendored = ContractFiles.capabilities_schema()["components"]["schemas"]

        assert ContractFiles.capabilities_schema()["info"]["version"] == "0.7.0"
        assert vendored["ImplementedOption"]["properties"]["access_level"]["enum"] == [level.value for level in AccessLevel]
        assert schemas["ImplementedOption"]["properties"]["access_level"] == vendored["ImplementedOption"]["properties"]["access_level"]
        assert schemas["ImplementedMeasure"]["properties"]["status"] == vendored["ImplementedMeasure"]["properties"]["status"]
        assert "required_one_of" not in schemas["ImplementedMeasure"]["properties"]


@pytest.mark.base
class TestAFieldNoAcceptedProbeReached:
    """Refusals.field lists the heat generator's key by its occurrence object; any other refusal the document misses stops the build."""

    #: The refusals of the heat generator's two probes.
    GENERATOR_REFUSALS: ClassVar[Dict[Any, Any]] = {
        "none": ("inventory.state.unsupported", "HiSim has no model for a house without a heat generator"),
        None: ("required.missing", "the heat generator has to be stated"),
    }

    def test_an_occurrence_key_is_used_with_its_refused_values(self) -> None:
        """Its options have entries of their own, so the key says it takes an occurrence object only."""
        entry = Refusals.field("home_inventory.already_performed_measures.heating_system", self.GENERATOR_REFUSALS)

        assert entry is not None
        assert (entry["status"], entry["note"]) == ("used", Refusals.OCCURRENCE_ONLY_NOTE)
        assert [(value["value"], value["status"], value["problem_code"]) for value in entry["values"]] == [
            ("none", "unsupported", "inventory.state.unsupported"), (None, "unsupported", "required.missing"),
        ]

    @pytest.mark.parametrize(
        "path",
        ["home_inventory.location.country_code", "home_inventory.already_performed_measures.heating_system.type_of_system"],
    )
    def test_any_other_field_is_left_out(self, path: str) -> None:
        """A field all of whose probes are refused has no probe saying what the document can promise: no entry."""
        assert Refusals.field(path, {"XX": ("location.country.unsupported", "no typology")}) is None

    def test_a_field_whose_every_probe_is_refused_stops_the_build(self) -> None:
        """ES alone: the aggregation leaves the country out, and the build check names the probe."""
        spain = _bare_field_probe("home_inventory.location.country_code", "ES")
        body = {"fields": Aggregation.fields([spain]), "measures": []}

        assert not body["fields"]
        with pytest.raises(ValueError, match="field:location.country_code=ES is refused"):
            Refusals.assert_announced([spain], body)

    def test_a_refused_value_of_a_field_other_probes_carry_is_listed_beside_its_status(self) -> None:
        """The anchor reports the country used; ES, its only value probe, is refused: the field lists ES ``unsupported``."""
        path = "home_inventory.location.country_code"
        anchor = ProbeResult(probe=Probe(name="anchor", kind=ProbeKind.ANCHOR), fields={path: (ReportStatus.USED, None)})
        spain = _bare_field_probe(path, "ES")

        [entry] = [entry for entry in Aggregation.fields([anchor, spain]) if entry["path"] == path]

        assert entry["status"] == "used"
        assert [(value["value"], value["status"]) for value in entry["values"]] == [("ES", "unsupported")]
        Refusals.assert_announced([anchor, spain], {"fields": [entry], "measures": []})

    def test_a_refused_probe_point_of_a_numeric_field_stops_the_build(self) -> None:
        """A numeric field's probe points lie inside what the validation accepts, or its bounds would be wrong."""
        path = "home_inventory.building_config.general.construction_year"
        probe = Probe(name="field:construction_year=1", kind=ProbeKind.FIELD, subject=path, value=1)
        result = ProbeResult(probe=probe, refused=("range.exceeded",), refusals=((path, "range.exceeded", "too early"),))

        body = {"fields": Aggregation.fields([result]), "measures": []}

        assert not body["fields"]
        with pytest.raises(ValueError, match="field:construction_year=1 is refused"):
            Refusals.assert_announced([result], body)


class TestAnUnsupportedValueIsRefusedInEveryRequest:
    """``unsupported`` is a value the validation refuses whatever else a request states (owner decision 2026-12-05)."""

    #: The two values refused beside the anchor only, each with the change beside which it is accepted.
    CONDITIONAL: ClassVar[Dict[str, Any]] = {
        "MFH on a Dutch house": (
            "home_inventory.building_config.general.tabula_building_type", "MFH", "home_inventory.location.country_code", "NL",
        ),
        "no emitters beside direct electric heating": (
            "home_inventory.already_performed_measures.heat_distribution_system", InventorySchema.NOT_PERFORMED,
            "home_inventory.already_performed_measures.heating_system.type_of_system", "electric_heating",
        ),
    }

    @pytest.mark.base
    @pytest.mark.parametrize("case", sorted(CONDITIONAL))
    def test_a_value_refused_beside_the_anchor_only_stops_the_build(self, case: str) -> None:
        """Probed without its prelude, the value is refused on the anchor and accepted beside the other change: no unsupported value."""
        path, value, other, other_value = self.CONDITIONAL[case]
        refused = _bare_field_probe(path, value)
        context = _validated(ProbeSet._field_probe(ProbeSet.prelude(other, other_value), other, other_value))  # pylint: disable=protected-access

        assert Refusals.own(refused) is not None and not context.refused
        with pytest.raises(ValueError, match=f"accepted beside {re.escape(context.probe.name)}"):
            Refusals.assert_unconditional([refused, context])

    @pytest.mark.base
    @pytest.mark.parametrize("case", sorted(CONDITIONAL))
    def test_its_probe_states_the_change_it_is_accepted_beside(self, case: str) -> None:
        """The value's field probe carries its prelude, so the validation accepts it and the document lists its translated status."""
        path, value, _, _ = self.CONDITIONAL[case]
        [probe] = [probe for probe in ProbeSet.build() if probe.kind is ProbeKind.FIELD and probe.subject == path and probe.value == value]

        assert not _validated(probe).refused

    @pytest.mark.base
    def test_a_house_whose_row_has_an_unclear_roof_is_refused_at_its_type(self, row_with_unclear_roof: str) -> None:
        """The probe of the house type carries the refusal and its reason, so the document can list it instead of failing on a crash."""
        refused = _bare_field_probe("home_inventory.building_config.general.tabula_building_type", "SFH")

        problem = Refusals.own(refused)
        assert problem is not None
        assert problem[0] == ProblemCode.TABULA_UNRESOLVABLE.value
        assert row_with_unclear_roof in problem[1]

    @pytest.mark.base
    def test_a_value_refused_beside_every_other_change_passes(self) -> None:
        """``ES`` stays refused beside another typology, so it remains ``unsupported``."""
        refused = _bare_field_probe("home_inventory.location.country_code", "ES")
        context = _bare_field_probe("home_inventory.building_config.general.tabula_building_type", "TH")

        Refusals.assert_unconditional([refused, context])


@pytest.mark.base
class TestARefusedPair:
    """A refused pair's problems become ``unsupported`` conditions on the leaves they name, or the build stops."""

    #: A pair that plans a generator on a house of a stated construction year.
    PAIR: Probe = Probe(
        name="pair:planned_generator_in_a_year",
        kind=ProbeKind.PAIR,
        inventory={"building_config.general.construction_year": 1990},
        measures=[{"id": "heating_system", "options": {"type_of_system": "micro_chp"}}],
    )

    @staticmethod
    def _measure() -> Dict[str, Any]:
        """Return a measure entry whose generator option lists two values, both used."""
        return {
            "measure_id": "heating_system",
            "status": "supported",
            "options": [{"name": "type_of_system", "status": "used", "values": [
                {"value": "air_source_heat_pump", "status": "used", "substitution": False},
                {"value": "micro_chp", "status": "used", "substitution": False},
            ]}],
        }

    def test_a_package_position_is_read_as_the_entrys_id(self) -> None:
        """problems.json spells the package by position, a term by id."""
        assert Conditions.by_id("package.measures[0].options.type_of_system", self.PAIR) == (
            "package.measures[id=heating_system].options.type_of_system"
        )
        assert Conditions.by_id("home_inventory.location.country_code", self.PAIR) == "home_inventory.location.country_code"

    def test_a_refused_option_value_carries_the_condition(self) -> None:
        """The refusal at ``package.measures[0]`` lands on the planned value's entry, its terms the inventory change."""
        measure = self._measure()
        result = ProbeResult(
            probe=self.PAIR, refused=("heating.type_of_system.unsupported",),
            refusals=(("package.measures[0].options.type_of_system", "heating.type_of_system.unsupported", "no micro CHP"),),
        )

        Conditions.attach([measure], [], [result])

        [value] = [item for item in measure["options"][0]["values"] if item["value"] == "micro_chp"]
        assert value["conditions"] == [{
            "when": [{"path": "home_inventory.building_config.general.construction_year", "in": [1990]}],
            "status": "unsupported", "problem_code": "heating.type_of_system.unsupported", "note": "no micro CHP",
        }]

    def test_a_refusal_announced_nowhere_stops_the_build_and_not_the_aggregation(self) -> None:
        """A problem at a leaf the pair did not change would leave the refused combination unannounced: the build check says so."""
        result = ProbeResult(
            probe=self.PAIR, refused=("required.missing",),
            refusals=(("home_inventory.building_config.general.tabula_building_type", "required.missing", "missing"),),
        )
        measure = self._measure()

        Conditions.attach([measure], [], [result])
        assert not Conditions.landings(result, {"heating_system": measure}, {})
        with pytest.raises(ValueError, match="pair:planned_generator_in_a_year is refused"):
            Conditions.assert_landed([result], {"measures": [measure], "fields": []})

    def test_a_landing_problem_names_its_leaf_and_entry(self) -> None:
        """The refusal at ``package.measures[0]`` lands on the planned option's entry, read by the entry's id."""
        result = ProbeResult(
            probe=self.PAIR, refused=("heating.type_of_system.unsupported",),
            refusals=(("package.measures[0].options.type_of_system", "heating.type_of_system.unsupported", "no micro CHP"),),
        )
        measure = self._measure()

        landed = Conditions.landings(result, {"heating_system": measure}, {})
        assert [landing[:3] for landing in landed] == [
            ("package.measures[id=heating_system].options.type_of_system", "heating.type_of_system.unsupported", "no micro CHP"),
        ]
        assert landed[0][3] is measure["options"][0]
        Conditions.assert_landed([result], {"measures": [measure], "fields": []})

    def test_a_subset_holding_a_real_refused_pair_aggregates(self) -> None:
        """The path verifier's subsets pass through the aggregation: a SCOP beside a gas boiler alone, its field without an entry."""
        name = "pair:already_performed_measures.heating_system.scop_en14825_w35=2.5,type_of_system=conventional_gas_heating"
        [pair] = [probe for probe in ProbeSet.build() if probe.name == name]
        result = _validated(pair)

        assert result.refused == ("heating.scop.not_a_heat_pump",)
        Aggregation.entries([result])


@pytest.mark.base
class TestAPairsSetupIsNoTerm:
    """A pair's prelude, set only so that its change is legal, is no term of the conditions it gives."""

    #: A pair stating a W35 rating beside a storage heater, whose hot water it states first.
    PAIR: Probe = Probe(
        name="pair:scop_beside_a_storage_heater",
        kind=ProbeKind.PAIR,
        inventory={
            "already_performed_measures.hot_water_system": {"type_of_system": "electric_storage_water_heater"},
            "already_performed_measures.heating_system.type_of_system": "electric_storage_heater",
            "already_performed_measures.heating_system.scop_en14825_w35": 3.0,
        },
        setup=("already_performed_measures.hot_water_system",),
    )

    def test_the_changes_leave_the_setup_out(self) -> None:
        """Only the generator and the rating are changes; the hot water block is not flattened into one."""
        assert Conditions.changes(self.PAIR) == {
            "home_inventory.already_performed_measures.heating_system.type_of_system": "electric_storage_heater",
            "home_inventory.already_performed_measures.heating_system.scop_en14825_w35": 3.0,
        }

    def test_a_scop_pair_beside_a_storage_heater_states_its_hot_water_as_setup(self) -> None:
        """The value's own prelude (ProbeSet.VALUE_PRELUDE) is the pair's setup, the generator a term."""
        [pair] = [
            probe for probe in ProbeSet.prelude_pairs()
            if probe.name.endswith("scop_en14825_w35=2.5,type_of_system=electric_storage_heater")
        ]

        assert pair.setup == ("already_performed_measures.hot_water_system",)
        assert pair.inventory["already_performed_measures.hot_water_system"] == {"type_of_system": "electric_storage_water_heater"}
        assert Conditions.terms(Conditions.changes(pair), "home_inventory.already_performed_measures.heating_system.scop_en14825_w35", pair.name) == [
            {"path": "home_inventory.already_performed_measures.heating_system.type_of_system", "in": ["electric_storage_heater"]},
        ]


@pytest.mark.base
class TestTheRatingPairs:
    """Each rating option of heating_system is probed beside every generator whose line differs, one generator per pair."""

    @pytest.mark.parametrize(
        "option, value, probed, expected",
        [
            ("power_in_watt", 30000, HeatGenerator.CONVENTIONAL_GAS_HEATING,
             ["air_source_heat_pump", "ground_source_heat_pump", "hybrid_heat_pump", "electric_heating", "electric_storage_heater", "district_heating"]),
            ("storage_volume_in_liter", 300, HeatGenerator.AIR_SOURCE_HEAT_PUMP, ["electric_heating", "electric_storage_heater", "district_heating"]),
        ],
    )
    def test_every_generator_whose_line_differs_in_status_is_returned(self, option: str, value: Any, probed: HeatGenerator, expected: List[str]) -> None:
        """A boiler's power_in_watt is approximated, a heat pump's listed, the substation's used; a buffer is listed beside three generators."""
        assert sorted(ProbeSet.rating_generators(ProbeSet.generator_values(), option, value, probed)) == sorted(expected)

    def test_a_generator_with_the_probed_status_but_its_own_note_is_returned(self) -> None:
        """A SCOP on a ground-source or hybrid unit is approximated with its own sentence; false beside a boiler is used with the twin's."""
        generators = ProbeSet.generator_values()
        heat_pumps = {member.value for member in HeatGenerator.heat_pumps()}

        scop = ProbeSet.rating_generators(generators, "scop_en14825_w35", 4.0, HeatGenerator.AIR_SOURCE_HEAT_PUMP)
        backup = ProbeSet.rating_generators(generators, "electric_backup_heater", False, HeatGenerator.AIR_SOURCE_HEAT_PUMP)
        assert scop == [name for name in generators if name != "air_source_heat_pump"]
        assert backup == [name for name in generators if name not in heat_pumps]

    def test_a_pair_names_one_generator_and_states_a_storage_heaters_hot_water_as_setup(self) -> None:
        """A building's pair states the generator's prelude as setup; a plan's pair states the generator in its package entry."""
        pairs = {probe.name: probe for probe in ProbeSet.rating_pairs()}
        building = pairs["pair:power_in_watt=2000,type_of_system=electric_storage_heater"]
        plan = pairs["pair:heating_system.scop_en14825_w55=2.0,type_of_system=pellet_heating"]

        assert building.setup == ("already_performed_measures.hot_water_system",)
        assert Conditions.terms(Conditions.changes(building), "home_inventory.already_performed_measures.heating_system.power_in_watt", building.name) == [
            {"path": "home_inventory.already_performed_measures.heating_system.type_of_system", "in": ["electric_storage_heater"]},
        ]
        assert plan.measures is not None and dict(plan.measures[0]["options"]) == {"type_of_system": "pellet_heating", "scop_en14825_w55": 2.0}
        assert not [name for name in pairs if name.startswith(("pair:scop_en14825", "pair:power_w"))], "prelude_pairs covers those fields"
