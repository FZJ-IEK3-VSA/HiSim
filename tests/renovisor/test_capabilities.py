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
have no night-setback group, no air conditioner and no energy management system without a
battery.
"""

from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import copy
import dataclasses
import json
import re
import pytest

from hisim.renovisor.apply import MeasureRegistry
from hisim.renovisor.capabilities import (
    Aggregation,
    CapabilityDocument,
    CapabilitySchema,
    ConditionLevel,
    Conditions,
    FieldShape,
    MaterialRows,
    MeasureStatus,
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
    unlisted_lines,
    value_key,
)
from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.costs import CostField, CostSchema
from hisim.renovisor.kpis import KpiField, KpiSchema
from hisim.renovisor.map import TranslationMap
from hisim.renovisor.inventory import InventoryPaths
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
    SemanticChecks,
    ValueType,
)
from hisim.renovisor.vocabulary import HeatGenerator, Provenance, ReportStatus
from hisim.renovisor.verify.runner import ArtefactCache, VerificationRunner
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
#: `approximated` to `supported` (14 / 10 / 26 became 15 / 9 / 26).
EXPECTED_TALLY: Dict[str, int] = {"supported": 15, "approximated": 9, "not_implemented_yet": 26}

#: The measures the list carries at measure level, which is what the tally above counts.
EXPECTED_NOT_IMPLEMENTED = {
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
    # Contract 12da9bb's measures HiSim has no model for (MeasureRegistry.not_modelled).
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


@pytest.fixture(scope="module", name="document")
def fixture_document(capability_document: CapabilityDocument) -> CapabilityDocument:
    """The session's capability document (``conftest.py``); every test reads the same probe run."""
    return capability_document


#: The fixed two-probe subset of the determinism and equivalence tests: two ordinary inventory probes,
#: built directly so the test does not depend on the full probe set's construction.
FIXED_PROBES: Tuple[Probe, ...] = (
    Probe(
        name="field:building_config.general.construction_year=1990",
        kind=ProbeKind.FIELD,
        inventory={"building_config.general.construction_year": 1990},
        subject="home_inventory.building_config.general.construction_year",
        value=1990,
    ),
    Probe(
        name="field:building_config.general.tabula_building_type=TH",
        kind=ProbeKind.FIELD,
        inventory={"building_config.general.tabula_building_type": "TH"},
        subject="home_inventory.building_config.general.tabula_building_type",
        value="TH",
    ),
)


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

    @pytest.mark.renovisor_probes
    def test_every_not_implemented_line_carries_a_note(self, document: CapabilityDocument) -> None:
        """Only the list may produce that status, so a line without a note cannot exist."""
        assert not unlisted_lines(document.results)

    @pytest.mark.renovisor_probes
    def test_every_entry_of_the_list_is_reached_by_a_probe(self, document: CapabilityDocument) -> None:
        """An entry nothing reaches is a promise no run can keep; delete it or reach it."""
        assert document.unhit_entries() == (), (
            "these entries of not_implemented_yet.yaml are unreachable: "
            + ", ".join(document.unhit_entries())
        )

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

    @pytest.mark.renovisor_probes
    def test_no_probe_ends_in_a_translator_error(self, document: CapabilityDocument) -> None:
        """A probe that raised would have failed the build already; this says what that proves."""
        assert len(document.results) == document.body["translator"]["probes"]

    @pytest.mark.renovisor_probes
    def test_an_excepted_value_is_not_noted(self, document: CapabilityDocument) -> None:
        """A statement the list does not carry must not carry its sentence.

        A building without a ventilation system is what the TABULA air-change rate describes and selects
        nothing, so ``none`` is approximated with its own sentence and no substitution (hisim-7hq9),
        while a mechanical extract system is on the list.
        """
        fields = {entry["path"]: entry for entry in document.body["fields"]}
        statement = fields["home_inventory.already_performed_measures.ventilation_system"]
        natural = next(value for value in statement["values"] if value["value"] == "none")

        assert natural["status"] == ReportStatus.APPROXIMATED.value
        assert natural["substitution"] is False
        assert "selects nothing" in natural["note"]
        assert "not configurable" not in str(natural.get("note", ""))
        ventilation = fields["home_inventory.already_performed_measures.ventilation_system.type_of_system"]
        mechanical = next(
            value for value in ventilation["values"] if value["value"] == "mechanical_extract"
        )
        assert mechanical["status"] == ReportStatus.NOT_IMPLEMENTED_YET.value
        assert "not configurable" in mechanical["note"]


class TestTheDocument:
    """T-CAP: the shape, the tally and the notes."""

    @pytest.mark.renovisor_probes
    def test_it_validates_against_the_vendored_openapi_schema(self, document: CapabilityDocument) -> None:
        """The document is what ``GET /measures`` returns, so it has to be that shape."""
        document.validate()

    @pytest.mark.renovisor_probes
    def test_every_catalogue_measure_appears_exactly_once(self, document: CapabilityDocument) -> None:
        """A consumer that finds one missing treats the whole answer as invalid."""
        ids = [entry["measure_id"] for entry in document.body["measures"]]

        assert ids == list(CatalogueTable.ids())
        assert len(ids) == len(set(ids)) == 50

    @pytest.mark.renovisor_probes
    def test_every_option_of_every_measure_appears_exactly_once(self, document: CapabilityDocument) -> None:
        """Option names and, for an enum, every one of its values: the refused ones listed, not offered (0.6.0)."""
        refused = {(*SemanticChecks.HEATING_MEASURE, value) for value in SemanticChecks.UNSUPPORTED_GENERATORS}
        for entry in document.body["measures"]:
            measure_id = str(entry["measure_id"])
            options = CatalogueTable.options_of(measure_id)
            assert [option["name"] for option in entry["options"]] == [option.name for option in options]
            for option, spec in zip(entry["options"], options):
                if spec.values is not None:
                    offered = [value for value in spec.values if (measure_id, spec.name, value) not in refused]
                    assert option["accepted_values"] == offered
                    assert [value["value"] for value in option["values"]] == list(spec.values)

    @pytest.mark.renovisor_probes
    def test_a_refused_option_value_is_not_offered(self, document: CapabilityDocument) -> None:
        """A micro CHP plan is refused by name: not offered, listed ``unsupported`` with its code and sentence (0.6.0)."""
        [result] = [
            result for result in document.results if result.probe.name == "option:heating_system.type_of_system=micro_chp"
        ]
        heating = next(entry for entry in document.body["measures"] if entry["measure_id"] == "heating_system")
        generator = next(option for option in heating["options"] if option["name"] == "type_of_system")

        assert result.refused == ("heating.type_of_system.unsupported",)
        assert "micro_chp" not in generator["accepted_values"]
        [listed] = [value for value in generator["values"] if value["value"] == "micro_chp"]
        assert listed["status"] == "unsupported" and listed["problem_code"] == "heating.type_of_system.unsupported"
        assert listed["substitution"] is False and "micro CHP" in listed["note"]

    @pytest.mark.renovisor_probes
    def test_an_option_of_records_is_probed_and_announced_like_any_other(self, document: CapabilityDocument) -> None:
        """Since schema version 2 a list of records is an option value: the PV faces are used, the rating points listed with the block."""
        measures = {entry["measure_id"]: entry for entry in document.body["measures"]}
        faces = next(option for option in measures["photovoltaic_system"]["options"] if option["name"] == "faces")

        assert faces == {"name": "faces", "status": ReportStatus.USED.value, "access_level": "basic", "required": True}
        for name in ("cooling_rating_points", "heating_rating_points"):
            option = next(option for option in measures["air_conditioners"]["options"] if option["name"] == name)
            assert option == {
                "name": name, "status": ReportStatus.NOT_IMPLEMENTED_YET.value, "access_level": "advanced", "required": False,
                "note": "No air-conditioner group in the recorded base files yet.",
            }, name

    @pytest.mark.renovisor_probes
    def test_a_material_option_entry_has_exactly_its_name_status_and_note(
        self, document: CapabilityDocument
    ) -> None:
        """A material is an asp_id of materials.yaml, so its entry lists no values and no bounds.

        Pinned for every insulation measure: a frontend reads the material list from
        ``materials.yaml``, and an ``accepted_values`` or a ``minimum`` appearing here would be a
        second, disagreeing source for it. The note says the row's conductivity is used, and where a
        probe declared a conductivity, that the declared one replaces it.
        """
        entries = {str(entry["measure_id"]): entry for entry in document.body["measures"]}
        for measure_id in MeasureRegistry.INSULATION:
            spec = CatalogueTable.material_option(measure_id)
            assert spec is not None, measure_id
            option = next(option for option in entries[measure_id]["options"] if option["name"] == spec.name)
            assert set(option) == {"name", "status", "access_level", "required", "note"}, measure_id
            assert (option["name"], option["status"]) == (CatalogueTable.MATERIAL, ReportStatus.USED.value), measure_id
            assert MeasureRegistry.MATERIAL_NOTE in option["note"], measure_id

    @pytest.mark.renovisor_probes
    def test_the_measure_tally_is_the_contracts_table_as_decision_dd_leaves_it(
        self, document: CapabilityDocument
    ) -> None:
        """Computed from the probes, never declared; this is what it comes to."""
        assert document.tally() == EXPECTED_TALLY

    @pytest.mark.renovisor_probes
    def test_the_measures_on_the_list_are_the_ones_the_list_names(
        self, document: CapabilityDocument
    ) -> None:
        """The tally is a count; this is the count's content."""
        listed = {
            str(entry["measure_id"])
            for entry in document.body["measures"]
            if entry["status"] == MeasureStatus.NOT_IMPLEMENTED_YET.value
        }

        assert listed == EXPECTED_NOT_IMPLEMENTED

    @pytest.mark.renovisor_probes
    def test_a_substitution_is_told_apart_from_a_gap(self, document: CapabilityDocument) -> None:
        """The review's D-E: the frontend hides one class and may offer the other with its note."""
        measures = {entry["measure_id"]: entry for entry in document.body["measures"]}

        assert measures["window_shading"]["substitution"] is False
        room = measures["room_in_roof_insulation"]
        assert (room["status"], room["substitution"]) == ("approximated", True), "one layer on the whole roof stands in for it"
        heating = measures["heating_system"]
        hybrid = next(
            value
            for option in heating["options"]
            if option["name"] == "type_of_system"
            for value in option["values"]
            if value["value"] == "hybrid_heat_pump"
        )
        assert "modelled as" in hybrid["note"]
        assert Aggregation.is_substitution(hybrid["note"])
        assert hybrid["substitution"] is True

    @pytest.mark.renovisor_probes
    def test_every_value_entry_announces_whether_it_is_a_substitution(
        self, document: CapabilityDocument
    ) -> None:
        """hisim-renovisor-translator-epc.10: the per-value flag the frontend's F8 wording keys on.

        Every ``values`` entry of every option and every inventory field carries the flag, and
        it is true exactly when the entry's own note says "modelled as" or "stands in for".
        """
        for entry in document.body["measures"]:
            for option in entry["options"]:
                for value in option.get("values", ()):
                    assert isinstance(value["substitution"], bool)
                    assert value["substitution"] is Aggregation.is_substitution(value.get("note"))
        for entry in document.body["fields"]:
            for value in entry.get("values", ()):
                assert isinstance(value["substitution"], bool)
                assert value["substitution"] is Aggregation.is_substitution(value.get("note"))

    @pytest.mark.renovisor_probes
    def test_the_heat_pump_values_carry_their_own_flags(self, document: CapabilityDocument) -> None:
        """The concrete values F8 reads: stand-ins say so, implemented values do not."""
        heating = next(
            entry for entry in document.body["measures"] if entry["measure_id"] == "heating_system"
        )
        statuses = {
            value["value"]: value
            for option in heating["options"]
            if option["name"] == "type_of_system"
            for value in option["values"]
        }

        assert statuses["air_source_heat_pump"]["substitution"] is False
        assert statuses["hybrid_heat_pump"]["substitution"] is True
        assert statuses["ground_source_heat_pump"]["substitution"] is True
        assert statuses["conventional_lpg_heating"]["substitution"] is True
        assert statuses["condensing_lpg_heating"]["substitution"] is True

    @pytest.mark.renovisor_probes
    def test_hvo_is_reported_as_lpg_is(self, document: CapabilityDocument) -> None:
        """HVO runs the oil twin as heating oil: a listed stand-in on the measure and on the house (hisim-renovisor-translator-epc.19)."""
        heating = next(
            entry for entry in document.body["measures"] if entry["measure_id"] == "heating_system"
        )
        option = next(option for option in heating["options"] if option["name"] == "type_of_system")
        values = {value["value"]: value for value in option["values"]}
        fields = {entry["path"]: entry for entry in document.body["fields"]}
        house = {value["value"]: value for value in fields["home_inventory.already_performed_measures.heating_system.type_of_system"]["values"]}

        for table in (values, house):
            for fuel in ("hvo_heating", "conventional_lpg_heating"):
                assert table[fuel]["status"] == ReportStatus.NOT_IMPLEMENTED_YET.value, fuel
                assert table[fuel]["substitution"] is True, fuel
        assert values["hvo_heating"]["note"] == "No HVO fuel in HiSim; modelled as heating oil."
        assert "HVO" in house["hvo_heating"]["note"]

    @pytest.mark.renovisor_probes
    def test_electric_heating_is_announced_as_a_direct_acting_heater(self, document: CapabilityDocument) -> None:
        """The house's electric heating is approximated, and the note names the tariff it is priced at (renovisorissues #100)."""
        fields = {entry["path"]: entry for entry in document.body["fields"]}
        house = {value["value"]: value for value in fields["home_inventory.already_performed_measures.heating_system.type_of_system"]["values"]}

        assert house["electric_heating"] == {
            "value": "electric_heating",
            "status": ReportStatus.APPROXIMATED.value,
            "substitution": False,
            "note": "direct-acting electric heating at the all-day rate; night-storage heaters are not modelled",
        }

    @pytest.mark.renovisor_probes
    def test_hydrogen_heating_states_that_green_hydrogen_is_assumed(self, document: CapabilityDocument) -> None:
        """The house's hydrogen boiler stays used, and the note says its fuel is counted as green (renovisorissues #91)."""
        fields = {entry["path"]: entry for entry in document.body["fields"]}
        house = {value["value"]: value for value in fields["home_inventory.already_performed_measures.heating_system.type_of_system"]["values"]}

        assert house["hydrogen_heating"] == {
            "value": "hydrogen_heating",
            "status": ReportStatus.USED.value,
            "substitution": False,
            "note": "green hydrogen assumed: 0 kg CO2 per kWh",
        }

    @pytest.mark.renovisor_probes
    def test_a_value_that_is_not_implemented_does_not_change_its_measures_status(
        self, document: CapabilityDocument
    ) -> None:
        """§4.2: values carry their own status and never change the measure's."""
        heating = next(
            entry for entry in document.body["measures"] if entry["measure_id"] == "heating_system"
        )

        assert heating["status"] == MeasureStatus.SUPPORTED.value
        statuses = {
            value["value"]: value["status"]
            for option in heating["options"]
            if option["name"] == "type_of_system"
            for value in option["values"]
        }
        assert statuses["air_source_heat_pump"] == ReportStatus.USED.value
        assert statuses["hybrid_heat_pump"] == ReportStatus.NOT_IMPLEMENTED_YET.value

    @pytest.mark.renovisor_probes
    def test_the_document_names_the_build_it_came_from(self, document: CapabilityDocument) -> None:
        """Immutable per engine version, so it has to say which version it is of."""
        translator = document.body["translator"]

        assert document.body["engine"] == "hisim"
        assert translator["request_schema_version"] == 2
        assert translator["catalogue_revision"].startswith("renovisor-api-contract@")
        assert translator["probes"] > 0

    @pytest.mark.renovisor_probes
    def test_the_inventory_fields_are_aggregated_the_same_way(self, document: CapabilityDocument) -> None:
        """``fields`` is the same report, taken over the inventory instead of over the package."""
        fields = {entry["path"]: entry for entry in document.body["fields"]}

        assert fields["home_inventory.occupancy_config.residents_count"]["status"] == (
            ReportStatus.NOT_IMPLEMENTED_YET.value
        )
        # Stated, the U-value is used; left out, the TABULA variant's stands, which the bare probe
        # shows, and the field announces the worse of the two.
        assert fields["home_inventory.building_config.envelope_details.facade.u_value_in_watt_per_m2_per_kelvin"]["status"] == (
            ReportStatus.DEFAULTED.value
        )
        assert fields["home_inventory.building_config.envelope_details.roof.area_in_m2"]["status"] == ReportStatus.DEFAULTED.value

    @pytest.mark.renovisor_probes
    def test_the_retrofit_status_announces_every_variant_and_defaults_to_unrenovated(
        self, document: CapabilityDocument
    ) -> None:
        """Each status selects its variant; absent, it is unrenovated (§5.3).

        ``usual_refurb`` is announced ``approximated`` everywhere, by owner decision (2026-09-26):
        the newest Irish and Dutch bands lack variant 002 and fall back to 001, and the
        document's conditions cannot state a year range, so it announces the worse case and its
        note names the bands, only those of a country a request can name (the table's Belgian bands
        lack 002 too). The field keeps its own status, as every enumerated field does.
        """
        entry = {item["path"]: item for item in document.body["fields"]}["home_inventory.building_config.general.retrofit_status"]

        assert entry["status"] == ReportStatus.DEFAULTED.value
        assert "variant 001" in entry["note"]
        values = {value["value"]: value for value in entry["values"]}
        assert list(values) == ["unrenovated", "usual_refurb", "advanced_refurb"]
        assert {value: item["status"] for value, item in values.items()} == {
            "unrenovated": ReportStatus.USED.value,
            "usual_refurb": ReportStatus.APPROXIMATED.value,
            "advanced_refurb": ReportStatus.USED.value,
        }
        note = values["usual_refurb"]["note"]
        assert "no variant 002 (usual_refurb)" in note
        for stem in ("IE.N.AB.10", "IE.N.SFH.10", "NL.N.TH.06"):
            assert stem in note
        assert "BE.N.SFH.05" not in note

    @pytest.mark.renovisor_probes
    def test_the_pairs_are_published_as_conditions(self, document: CapabilityDocument) -> None:
        """measure-capabilities 0.5.0: what a pair reports differently is a condition on the leaf it states, in v2 paths."""
        fields = {entry["path"]: entry for entry in document.body["fields"]}
        measures = {entry["measure_id"]: entry for entry in document.body["measures"]}
        heat_pump = [{"path": "home_inventory.already_performed_measures.heating_system.type_of_system", "in": ["air_source_heat_pump"]}]
        oil = [{"path": "home_inventory.already_performed_measures.heating_system.type_of_system", "in": ["conventional_oil_heating"]}]
        electric = [{"path": "home_inventory.already_performed_measures.heating_system.type_of_system", "in": ["electric_heating"]}]

        # The design flow temperature is listed for every generator, each for its own reason (owner decisions
        # 2026-12-05 and 2026-12-08): a boiler has no flow-temperature field (tracked), a heat pump is rated at
        # max(T_dd, 52 °C), district heating follows the heating curve and direct electric heating has no water
        # circuit (deliberate). The pair's status is the field's, but its note is its own, so it is a condition --
        # one per generator, so no heat pump, district heating or electric heating is announced with the boilers'
        # sentence.
        flow = fields["home_inventory.already_performed_measures.heat_distribution_system.design_flow_temperature_in_celsius"]
        assert flow["status"] == "not_implemented_yet"
        assert "boilers" in flow["note"]
        assert [(item["when"], item["status"]) for item in flow["conditions"]] == [
            ([{"path": "home_inventory.already_performed_measures.heating_system.type_of_system", "in": [generator]}], "not_implemented_yet")
            for generator in (
                "air_source_heat_pump", "ground_source_heat_pump", "hybrid_heat_pump", "district_heating",
                "electric_heating",
            )
        ]
        assert all("max(T_dd, 52 °C)" in item["note"] for item in flow["conditions"][:3])
        assert "heating curve" in flow["conditions"][3]["note"]
        assert "no water circuit" in flow["conditions"][4]["note"]
        assert not any("boilers" in item["note"] for item in flow["conditions"])
        solar = measures["solar_thermal_system"]
        assert [(item["when"], item["status"]) for item in solar["conditions"]] == [(oil, "not_implemented_yet")]
        supplies = next(option for option in solar["options"] if option["name"] == "supplies")
        dhw_only = next(value for value in supplies["values"] if value["value"] == "dhw_only")
        assert [(item["when"], item["status"]) for item in dhw_only["conditions"]] == [(oil, "not_implemented_yet")]
        assert "conditions" not in supplies
        # A hot-water heat pump beside a heat pump is the space-heating one, on the building and in a plan.
        hot_water = {item["value"]: item for item in fields["home_inventory.already_performed_measures.hot_water_system.type_of_system"]["values"]}
        assert [(item["when"], item["status"]) for item in hot_water["outdoor_air_heat_pump_water_heater"]["conditions"]] == [
            (heat_pump, "approximated")
        ]
        # hisim-vdbp: direct electric heating has no water circuit, so the emitter it still states is not used.
        emitters = {item["value"]: item for item in fields["home_inventory.already_performed_measures.heat_distribution_system.type_of_system"]["values"]}
        for emitter in ("surface_heating", "conventional_radiator"):
            assert emitters[emitter]["conditions"] == [{
                "when": electric, "status": "not_implemented_yet",
                "note": "The emitter is not used because direct electric heating has no water circuit.",
            }]
        assert "conditions" not in emitters["low_temperature_radiator"]
        # The building's emitters stated as {} beside direct electric heating or a storage heater are not used either.
        storage_heater = [{"path": "home_inventory.already_performed_measures.heating_system.type_of_system", "in": ["electric_storage_heater"]}]
        occurrence = fields["home_inventory.already_performed_measures.heat_distribution_system"]
        assert occurrence["conditions"] == [
            {
                "when": electric, "status": "not_implemented_yet",
                "note": "The emitters are not used because direct electric heating has no water circuit.",
            },
            {
                "when": storage_heater, "status": "not_implemented_yet",
                "note": "The emitters are not used because direct electric heating has no water circuit.",
            },
        ]
        # A plan installing emitters beside a planned generator without a water circuit is refused
        # (owner decision D15 of 2026-12-14): the measure keeps its status, each emitter value is unsupported.
        assert "conditions" not in measures["heat_distribution_system"]

    @pytest.mark.renovisor_probes
    def test_emitters_without_a_water_circuit_are_announced_beside_each_planned_generator(self, document: CapabilityDocument) -> None:
        """Owner decision D15 of 2026-12-14: every emitter value is unsupported beside a planned electric heater, and nowhere else.

        Routes 1, 2 and 4 of bead hisim-renovisor-translator-epc.32 are announced: the package installs
        ``electric_heating`` or ``electric_storage_heater`` beside any emitter value. Route 3, the emitter measure alone
        in a house that already heats so, is refused but not announced: no term states the package's lack of a
        ``heating_system`` measure, and a condition on the building's generator would refuse the heat pump that
        brings the first water circuit (``Conditions``, bead hisim-capability-relational-rules-9ba5).
        """
        code = ProblemCode.HEAT_DISTRIBUTION_NO_WATER_CIRCUIT.value
        announced: Set[Tuple[str, str, str]] = set()
        for entry in [*document.body["fields"], *document.body["measures"]]:
            nested = [(entry, None), *((value, None) for value in entry.get("values", []))]
            for option in entry.get("options", []):
                nested.extend([(option, None), *((value, option["name"]) for value in option.get("values", []))])
            for item, option_name in nested:
                for condition in item.get("conditions", []):
                    if condition.get("problem_code") != code:
                        continue
                    assert condition["status"] == "unsupported"
                    [term] = condition["when"]
                    [generator] = term["in"]
                    announced.add((f"{entry.get('measure_id', entry.get('path'))}.{option_name}", item.get("value"), f"{term['path']}={generator}"))
                    assert f"installs {item.get('value')} emitters" in condition["note"]

        emitter_values = CatalogueTable.option(*SemanticChecks.EMITTER_MEASURE)
        assert emitter_values is not None and emitter_values.values is not None
        assert announced == {
            ("heat_distribution_system.type_of_system", emitter, f"package.measures[id=heating_system].options.type_of_system={generator}")
            for emitter in emitter_values.values
            for generator in ("electric_heating", "electric_storage_heater")
        }

    @pytest.mark.renovisor_probes
    def test_the_worst_case_pair_is_no_condition(self, document: CapabilityDocument) -> None:
        """usual_refurb stays approximated everywhere; its pair gives no condition anywhere (owner decision)."""
        fields = {entry["path"]: entry for entry in document.body["fields"]}
        retrofit = fields["home_inventory.building_config.general.retrofit_status"]

        assert "conditions" not in retrofit and "conditions" not in fields["home_inventory.building_config.general.construction_year"]
        assert all("conditions" not in value for value in retrofit["values"])
        assert "retrofit_status" not in json.dumps(
            [entry.get("conditions", []) for entry in document.body["fields"]]
        )

    @pytest.mark.renovisor_probes
    def test_every_condition_is_one_a_pair_request_holds(self, document: CapabilityDocument) -> None:
        """Each condition's terms hold for a pair probe's request: a condition is what a probe tried."""
        anchor = ProbeSet.anchor()
        requests = {probe.name: probe.document(anchor) for probe in ProbeSet.build()}
        found = []
        for entry in [*document.body["fields"], *document.body["measures"]]:
            nested = [entry, *entry.get("values", [])]
            for option in entry.get("options", []):
                nested.extend([option, *option.get("values", [])])
            for item in nested:
                for condition in item.get("conditions", []):
                    holding = [
                        name for name, request in requests.items() if Conditions.holds(condition["when"], request)
                    ]
                    assert any(name.startswith("pair:") for name in holding), condition
                    found.append(condition)
        # The collector on oil (the measure and its value), the hot-water heat pump beside a heat pump
        # (the field's value and the option's value) and the two wet emitters beside electric heating,
        # plus the flow temperature on each of the three heat pumps, on district heating and on direct
        # electric heating, each listed for another reason than on a boiler (owner decisions 2026-12-05
        # and 2026-12-08); v1's seasonal-efficiency conditions went with the field (missing from the contract); per SCOP
        # key, the unsupported condition beside each of the fifteen generators that are no heat pump
        # (measure-capabilities 0.6.0) and the approximated one beside the ground-source and the hybrid
        # heat pump (ProbeSet.prelude_pairs). A refusal that depends on two values is not announced
        # (owner decision 2026-12-09, bead hisim-capability-relational-rules-9ba5). The generator
        # ratings, one condition per generator (owner decision 2026-12-09, ProbeSet.rating_pairs): on the
        # building, per W35 and W55 output not_implemented_yet beside the fourteen accepted generators that
        # are no heat pump and approximated beside the other two heat pumps (prelude_pairs); power_in_watt
        # beside the three heat pumps and the three generators it is used on; the buffer beside the three
        # without one; the backup heater, true and false, beside the three heat pumps. In a plan, the same
        # for power_in_watt and the buffer; per output and per SCOP the fourteen and the other two heat pumps,
        # a SCOP refused beside the fourteen; the backup heater, true and false, beside the fourteen.
        building = 2 * (14 + 2) + 6 + 3 + 2 * 3
        plan = 6 + 2 * (14 + 2) + 2 * (14 + 2) + 3 + 2 * 14
        # And the single-glazing pair's condition on windows.low_emissivity_coating (the uncoated row),
        # the building's emitters stated as {} beside direct electric heating or a storage heater,
        # every emitter value of the plan unsupported beside each planned generator without a water circuit
        # (owner decision D15 of 2026-12-14): four values beside electric_heating and electric_storage_heater,
        # and the building's collector supplies (dhw_only and dhw_and_space_heating) approximated beside a
        # planned collector that states either supplies value (hisim-planned-collector-beside-stated-supplies-c566).
        assert len(found) == 11 + 2 * (15 + 2) + building + plan + 1 + 2 + 4 * 2 + 2 * 2 == 208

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

    @pytest.mark.renovisor_probes
    def test_a_rating_is_announced_per_generator_on_the_building_and_in_a_plan(self, document: CapabilityDocument) -> None:
        """Every rating condition names one generator, the building's or the plan's type_of_system, with that generator's own note."""
        fields = {entry["path"]: entry for entry in document.body["fields"]}
        heating = next(entry for entry in document.body["measures"] if entry["measure_id"] == "heating_system")
        options = {option["name"]: option for option in heating["options"]}
        building = "home_inventory.already_performed_measures.heating_system"
        plan = "package.measures[id=heating_system].options"
        heat_pumps = ["air_source_heat_pump", "ground_source_heat_pump", "hybrid_heat_pump"]
        used = ["electric_heating", "electric_storage_heater", "district_heating"]

        def conditions(entry: Dict[str, Any]) -> List[Tuple[Any, ...]]:
            return [(tuple((term["path"], tuple(term["in"])) for term in item["when"]), item["status"]) for item in entry.get("conditions", [])]

        for entry, type_path in ((fields[f"{building}.power_in_watt"], f"{building}.type_of_system"), (options["power_in_watt"], f"{plan}.type_of_system")):
            assert entry["status"] == "approximated", type_path
            assert conditions(entry) == [(((type_path, (name,)),), "not_implemented_yet") for name in heat_pumps] + [
                (((type_path, (name,)),), "used") for name in used
            ], type_path
        assert conditions(options["storage_volume_in_liter"]) == [
            (((f"{plan}.type_of_system", (name,)),), "not_implemented_yet") for name in ["electric_heating", "electric_storage_heater", "district_heating"]
        ]
        # A plan's SCOP beside a generator that is no heat pump is refused, each condition with its own generator's sentence.
        refused = [item for item in options["scop_en14825_w35"]["conditions"] if item["status"] == "unsupported"]
        assert len(refused) == 14 and {item["problem_code"] for item in refused} == {"heating.scop.not_a_heat_pump"}
        for item in refused:
            [term] = item["when"]
            assert term["path"] == f"{plan}.type_of_system" and f"the generator is '{term['in'][0]}'" in item["note"]
        # true beside no heat pump is listed and false is used with the twin's sentence, so each condition names its value too.
        backup = conditions(options["electric_backup_heater"])
        assert {(terms[0], status) for terms, status in backup} == {
            ((f"{plan}.electric_backup_heater", (True,)), "not_implemented_yet"),
            ((f"{plan}.electric_backup_heater", (False,)), "used"),
        }
        assert len(backup) == 2 * 14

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

    @pytest.mark.base
    def test_a_fixed_probe_subset_serialises_identically_without_a_clock(self, tmp_path: Path) -> None:
        """The backend hashes the file for a strong, immutable ETag; a clock in it would break that (H18).

        Two independent runs of a fixed two-probe subset assemble and write the same JSON and render
        the same HTML, with no ``generated_at`` in either. This subset check is the accepted
        replacement for the session-wide second build (owner amendment 2026-12-19, Option C); no
        nightly double build exists because ``test_map.py`` pins full-set byte-identity against the
        committed translation map on every PR.
        """
        def build(tag: str) -> Tuple[Path, CapabilityDocument, str]:
            runner = ProbeRunner()
            document = CapabilityDocument.assemble(runner.run(FIXED_PROBES), runner.whitelist)
            path = tmp_path / f"{tag}.json"
            assert document.write(path) == 0
            return path, document, TranslationMap.render(document=document)

        first_path, first_document, first_page = build("first")
        second_path, second_document, second_page = build("second")

        assert second_document is not first_document
        assert first_path.read_bytes() == second_path.read_bytes()
        assert first_page.encode("utf-8") == second_page.encode("utf-8")
        assert "generated_at" not in first_document.body["translator"]
        assert "generated_at" not in first_page
        assert first_path.read_text(encoding="utf-8").endswith("\n")

    @pytest.mark.base
    def test_the_shared_verification_pass_assembles_the_standalone_document_byte_for_byte(
        self, tmp_path: Path
    ) -> None:
        """The capability document from the shared path-verification cache equals ``CapabilityDocument.build()``."""
        runner = VerificationRunner(cache=ArtefactCache())
        report = runner.run(FIXED_PROBES, completeness=False)
        assert not report.failures()
        shared = CapabilityDocument.from_results(runner.results, runner.whitelist)
        standalone = CapabilityDocument.build(probes=FIXED_PROBES)
        shared_path = tmp_path / "shared.json"
        standalone_path = tmp_path / "standalone.json"

        assert shared.write(shared_path) == 0
        assert standalone.write(standalone_path) == 0
        assert shared_path.read_bytes() == standalone_path.read_bytes()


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

    @pytest.mark.renovisor_probes
    def test_the_micro_chp_probes_are_refused_by_name(self, document: CapabilityDocument) -> None:
        """The value is probed on the building and in a plan, refused, and listed ``unsupported`` in both (0.6.0)."""
        refused = {
            result.probe.name: result.refused
            for result in document.results
            if result.probe.name in ("field:already_performed_measures.heating_system.type_of_system=micro_chp", "option:heating_system.type_of_system=micro_chp")
        }
        fields = {entry["path"]: entry for entry in document.body["fields"]}

        assert set(refused.values()) == {("heating.type_of_system.unsupported",)} and len(refused) == 2
        [listed] = [
            value for value in fields["home_inventory.already_performed_measures.heating_system.type_of_system"]["values"]
            if value["value"] == "micro_chp"
        ]
        assert (listed["status"], listed["problem_code"]) == ("unsupported", "heating.type_of_system.unsupported")

    @pytest.mark.renovisor_probes
    def test_every_value_a_building_can_state_is_offered(self, document: CapabilityDocument) -> None:
        """A value only micro CHP refuses on its own; a storage heater and an exhaust-air water heater are states a house has."""
        fields = {entry["path"]: entry for entry in document.body["fields"]}
        generators = [value["value"] for value in fields["home_inventory.already_performed_measures.heating_system.type_of_system"]["values"]]
        hot_water = [value["value"] for value in fields["home_inventory.already_performed_measures.hot_water_system.type_of_system"]["values"]]

        assert "electric_storage_heater" in generators
        assert "exhaust_air_heat_pump_water_heater" in hot_water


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

    @pytest.mark.renovisor_probes
    def test_the_document_explains_the_field_that_the_defect_was_found_on(
        self, document: CapabilityDocument
    ) -> None:
        """The real entry, over the real probe set: the collector's two supply values."""
        fields = {entry["path"]: entry for entry in document.body["fields"]}
        supplies = fields["home_inventory.already_performed_measures.solar_thermal_system.supplies"]

        assert supplies["status"] == ReportStatus.NOT_IMPLEMENTED_YET.value
        assert "modelled as dhw_only" in supplies["note"]
        assert supplies["substitution"] is True

    @pytest.mark.renovisor_probes
    def test_the_two_unimplemented_hot_water_supplies_are_both_named(
        self, document: CapabilityDocument
    ) -> None:
        """Probes tie at the worst status with different sentences, so every one is carried."""
        fields = {entry["path"]: entry for entry in document.body["fields"]}
        supply = fields["home_inventory.already_performed_measures.hot_water_system.type_of_system"]

        assert NoteAggregation.SEPARATOR in supply["note"]
        assert "domestic-hot-water heat pump" in supply["note"]
        assert "immersion-heater" in supply["note"]

    @pytest.mark.renovisor_probes
    def test_a_used_option_carries_no_sentence_from_one_of_its_values(
        self, document: CapabilityDocument
    ) -> None:
        """The values keep their own notes; the option says nothing it cannot account for."""
        heating = next(
            entry for entry in document.body["measures"] if entry["measure_id"] == "heating_system"
        )
        option = next(row for row in heating["options"] if row["name"] == "type_of_system")

        assert option["status"] == ReportStatus.USED.value
        assert "note" not in option
        hybrid = next(value for value in option["values"] if value["value"] == "hybrid_heat_pump")
        assert "modelled as air_source_heat_pump" in hybrid["note"]


class TestTheResultsSection:
    """The step 8 addendum B: what the caller gets back, beside what the translator accepts."""

    @pytest.mark.renovisor_probes
    def test_every_payload_field_has_an_entry(self, document: CapabilityDocument) -> None:
        """Generated from the tables the payload is built from, so it cannot miss one."""
        results = document.body["results"]
        kpis = {entry["field"] for entry in results["kpis"]}
        costs = {entry["field"] for entry in results["costs"]}

        assert kpis == {f"kpis.{field.value}" for field in KpiField}
        assert {f"costs.{field.value}" for field in CostField} <= costs

    @pytest.mark.base
    def test_it_is_generated_from_the_payload_tables_and_not_from_a_second_list(self) -> None:
        """The section is the two schema tables serialized, entry for entry."""
        section = ResultsSection.build()

        assert section["kpis"] == [row.to_json() for row in KpiSchema.rows()]
        assert section["costs"] == [row.to_json() for row in CostSchema.rows()]

    @pytest.mark.renovisor_probes
    def test_a_published_field_names_its_source_and_its_provenance(
        self, document: CapabilityDocument
    ) -> None:
        """A frontend has to be able to tell a simulated figure from a constant in advance."""
        entries = {entry["field"]: entry for entry in document.body["results"]["kpis"]}
        demand = entries["kpis.energy_demand_in_kilowatt_hour_per_year"]

        assert demand["provenance"] == Provenance.SIMULATED.value
        assert "Purchased energy consumption" in demand["source"]
        assert any("PARTIAL when the period" in condition for condition in demand["conditions"])

    @pytest.mark.renovisor_probes
    def test_every_cost_field_is_absent_with_the_reason_the_payload_writes(
        self, document: CapabilityDocument
    ) -> None:
        """Since step 10 the money is in ``economics_result.json``, and the document says so.

        Decision R8 forbids the plausible zero, so a field ``result.json`` does not carry has to
        announce its absence. Every cost field is now such a field: the staged evaluator prices
        the whole plan, and the reason names the document, the key inside it and the command that
        writes it -- except the property-value figure, which moved nowhere because no model
        produces it (A13).
        """
        entries = {entry["field"]: entry for entry in document.body["results"]["costs"]}

        for field in CostField:
            entry = entries[f"costs.{field.value}"]
            assert entry["provenance"] == "absent"
            assert entry["reason"]
            assert entry["when"]
        assert "economics_result.json" in entries["costs.grant_in_euro"]["reason"]
        assert "A13" in entries["costs.property_value_increase_in_percent"]["reason"]

    @pytest.mark.renovisor_probes
    def test_a_field_that_is_published_but_can_be_absent_says_both(
        self, document: CapabilityDocument
    ) -> None:
        """Embodied carbon is the one such field: simulated, or absent with its own sentence."""
        entries = {entry["field"]: entry for entry in document.body["results"]["kpis"]}
        embodied = entries["kpis.embodied_co2_in_kg"]

        assert embodied["provenance"] == Provenance.SIMULATED.value
        assert "no insulation layer" in embodied["reason"]
        assert "element area" in embodied["when"]

    @pytest.mark.renovisor_probes
    def test_the_section_is_what_the_shared_schema_declares(self, document: CapabilityDocument) -> None:
        """``results`` is validated with the rest of the document against the shared schema."""
        document.validate()


@pytest.mark.renovisor_probes
class TestTheSchemaIsStrict:
    """The shared schema admits exactly what the document carries (decision of 2026-09-23).

    A key the translator starts to emit fails validation until the spec declares it, so the spec
    cannot fall behind the served document again.
    """

    @pytest.mark.parametrize(
        "where",
        ["top", "translator", "measure", "option", "value", "field", "result"],
    )
    def test_an_undeclared_key_anywhere_is_refused(self, document: CapabilityDocument, where: str) -> None:
        """One invented key at each level of the document fails validation."""
        from jsonschema import ValidationError

        body = copy.deepcopy(document.body)
        valued_options = [
            option for measure in body["measures"] for option in measure["options"] if option.get("values")
        ]
        assert valued_options, "no option of the document carries values"
        valued = valued_options[0]
        targets = {
            "top": body,
            "translator": body["translator"],
            "measure": body["measures"][0],
            "option": valued,
            "value": valued["values"][0],
            "field": body["fields"][0],
            "result": body["results"]["kpis"][0],
        }
        targets[where]["invented"] = 1
        with pytest.raises(ValidationError):
            CapabilityDocument(body=body, results=document.results, whitelist=document.whitelist).validate()

    @pytest.mark.parametrize("key", ["fields", "results", "translator"])
    def test_a_missing_section_is_refused(self, document: CapabilityDocument, key: str) -> None:
        """What the document always carries is required, so a consumer can rely on it."""
        from jsonschema import ValidationError

        body = copy.deepcopy(document.body)
        del body[key]
        with pytest.raises(ValidationError):
            CapabilityDocument(body=body, results=document.results, whitelist=document.whitelist).validate()


def _published(document: CapabilityDocument) -> List[str]:
    """Return the varied request paths some probe of the document's run translated, cost lines aside.

    Those are the paths the document has to carry an entry for: a leaf all of whose probes the
    request's checks refused never reached a mapping report.
    """
    translated = {
        str(result.probe.subject) for result in document.results
        if result.probe.kind is ProbeKind.FIELD and not result.refused
    }
    return [
        path for path in ProbeSet.varied_fields()
        if path in translated and not path.startswith(Aggregation.PACKAGE_PREFIX)
    ]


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


def _refused_values(document: CapabilityDocument) -> Dict[str, List[Any]]:
    """Return, per field, the values whose field probe the request validation refused."""
    refused: Dict[str, List[Any]] = {}
    for result in document.results:
        if result.probe.kind is ProbeKind.FIELD and result.refused:
            refused.setdefault(str(result.probe.subject), []).append(value_key(result.probe.value))
    return refused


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

    @pytest.mark.renovisor_probes
    def test_an_option_publishes_the_inclusive_ends_of_its_bound(self, document: CapabilityDocument) -> None:
        """T-CAP: an option's minimum and maximum are its bound's inclusive ends; an exclusive or open end publishes nothing."""
        for entry in document.body["measures"]:
            measure_id = str(entry["measure_id"])
            for option in entry["options"]:
                spec = CatalogueTable.option(measure_id, option["name"])
                assert spec is not None
                bound = Bounds.of_item(f"{measure_id}.{spec.name}", stage_zero=False)
                numeric = spec.values is None and spec.value_type in (ValueType.INTEGER, ValueType.NUMBER)
                expected = {
                    key: value for key, value in (bound.published() if bound is not None and numeric else {}).items()
                    if key in ("minimum", "maximum")
                }
                assert {key: option[key] for key in ("minimum", "maximum") if key in option} == expected, (measure_id, spec.name)

    @pytest.mark.renovisor_probes
    def test_a_private_probe_point_never_reaches_the_document(self, document: CapabilityDocument) -> None:
        """An option the table leaves open at an end is probed at points of HiSim's choosing, which publish nothing."""
        measures = {entry["measure_id"]: entry for entry in document.body["measures"]}

        def option(qualified: str) -> Dict[str, Any]:
            measure_id, name = qualified.split(".")
            return dict(next(entry for entry in measures[measure_id]["options"] if entry["name"] == name))

        for qualified in ("temperature_setpoints.cooling_setpoint_in_celsius", "window_shading.area_in_m2"):
            assert not {"minimum", "maximum"} & set(option(qualified)), qualified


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

    @pytest.mark.renovisor_probes
    def test_a_numeric_field_publishes_exactly_the_bounds_table(self, document: CapabilityDocument) -> None:
        """T-CAP: each bound keyword of the table's entry, under its own name; nothing invented, no ``values``."""
        fields = {entry["path"]: entry for entry in document.body["fields"]}
        shapes = ProbeSet.field_shapes()  # about 3 s a call: read once, not per path
        numeric = [path for path in _published(document) if shapes.get(path) is FieldShape.NUMERIC and path in fields]
        assert numeric
        for path in numeric:
            entry = fields[path]
            assert "values" not in entry, path
            published = {key: entry[key] for key in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum") if key in entry}
            assert published == _bound_of(path) == Aggregation.field_bound(path), path

    @pytest.mark.renovisor_probes
    def test_the_exclusive_bounds_of_the_table_are_published(self, document: CapabilityDocument) -> None:
        """A U-value is above 0; the measured generator, buffer and battery boxes publish their finite ends.

        The pins cover every D35 bound changed here: both SCOPs, generator and heat-pump powers, the buffer
        volume, and the battery capacity, power and state-of-health boxes.
        """
        fields = {entry["path"]: entry for entry in document.body["fields"]}
        stage_zero = "home_inventory.already_performed_measures"

        assert fields["home_inventory.building_config.envelope_details.roof.u_value_in_watt_per_m2_per_kelvin"]["exclusiveMinimum"] == 0
        bounds = {
            "heating_system.scop_en14825_w35": (2.5, 10),
            "heating_system.scop_en14825_w55": (2.0, 10),
            "heating_system.power_in_watt": (2000, 40000),
            "heating_system.power_w35_in_watt": (1, 40000),
            "heating_system.power_w55_in_watt": (1, 40000),
            "heating_system.storage_volume_in_liter": (50, 1000),
            "battery_system.power_in_watt": (100, 100000),
            "battery_system.capacity_in_kwh": (0.2, 200),
            "battery_system.state_of_health_in_percent": (4, 100),
        }
        assert bounds
        for name, expected in bounds.items():
            entry = fields[f"{stage_zero}.{name}"]
            assert (entry["minimum"], entry["maximum"]) == expected, name

    @pytest.mark.renovisor_probes
    def test_only_a_probed_numeric_field_carries_bounds(self, document: CapabilityDocument) -> None:
        """A bound on any other entry would be one nobody derived from the table."""
        numeric = {path for path, shape in ProbeSet.field_shapes().items() if shape is FieldShape.NUMERIC}
        for entry in document.body["fields"]:
            if set(entry) & {"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"}:
                assert entry["path"] in numeric, entry["path"]

    @pytest.mark.renovisor_probes
    def test_an_enumerated_field_lists_every_value_but_the_refused_ones(self, document: CapabilityDocument) -> None:
        """Every value of an enumerated field is listed in the plan's order, a value the validation refused as ``unsupported`` (0.6.0)."""
        fields = {entry["path"]: entry for entry in document.body["fields"]}
        refused = _refused_values(document)
        for path, (values, shape) in ProbeSet.field_plan().items():
            if shape is not FieldShape.ENUMERATED or path not in fields or "values" not in fields[path]:
                continue
            assert [value_key(value["value"]) for value in fields[path]["values"]] == [value_key(value) for value in values], path
            unsupported = [value_key(value["value"]) for value in fields[path]["values"] if value["status"] == "unsupported"]
            assert sorted(map(str, unsupported)) == sorted(map(str, refused.get(path, []))), path
            assert "minimum" not in fields[path] and "maximum" not in fields[path], path

    @pytest.mark.renovisor_probes
    def test_every_enum_declared_inventory_field_is_probed_per_value(self, document: CapabilityDocument) -> None:
        """An inventory enum the document lists without ``values`` would hide which values run."""
        enums = {ProbeSet.concrete(path): leaf for path, leaf in SchemaLeaves.settable() if "enum" in leaf}
        shapes = ProbeSet.field_shapes()
        for entry in document.body["fields"]:
            leaf = enums.get(entry["path"])
            if leaf is not None:
                assert shapes.get(entry["path"]) is FieldShape.ENUMERATED, entry["path"]
                accepted = [value["value"] for value in entry["values"]]
                assert accepted == [value for value in leaf["enum"] if value in accepted], entry["path"]

    @pytest.mark.renovisor_probes
    def test_a_country_without_a_typology_is_listed_unsupported(
        self, document: CapabilityDocument
    ) -> None:
        """``ES`` is refused (``location.country.unsupported``): listed with that code beside the two that run (0.6.0)."""
        fields = {entry["path"]: entry for entry in document.body["fields"]}
        values = {value["value"]: value for value in fields["home_inventory.location.country_code"]["values"]}

        assert list(values) == ["IE", "NL", "ES"]
        assert (values["ES"]["status"], values["ES"]["problem_code"]) == ("unsupported", "location.country.unsupported")

    @pytest.mark.renovisor_probes
    def test_a_free_text_field_publishes_neither_values_nor_bounds(self, document: CapabilityDocument) -> None:
        """The postcode is a string: its probe counts towards the field's status and nothing else."""
        entry = {entry["path"]: entry for entry in document.body["fields"]}["home_inventory.location.eircode_or_postcode"]

        assert entry["status"] == ReportStatus.NOT_IMPLEMENTED_YET.value
        assert not set(entry) & {"values", "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"}

    @pytest.mark.renovisor_probes
    def test_every_varied_leaf_some_probe_translated_is_in_the_document(self, document: CapabilityDocument) -> None:
        """Only a leaf whose every probe was refused is absent; a list is published per record; a cost line never shows.

        A leaf the report accounts for by its occurrence's own line (an unsized battery's) has no entry of its
        own; that gap is pinned by :meth:`test_a_stated_battery_health_has_an_entry_of_its_own`.
        """
        fields = {entry["path"] for entry in document.body["fields"]}

        def covered(path: str) -> bool:
            if any(field == path or field.startswith(f"{path}[") for field in fields):
                return True
            parent = path.rsplit(".", 1)[0]
            return parent.startswith("home_inventory.already_performed_measures.") and parent in fields

        assert [path for path in _published(document) if not covered(path)] == []
        assert not {path for path in fields if path.startswith(Aggregation.PACKAGE_PREFIX)}

    @pytest.mark.renovisor_probes
    def test_a_stated_battery_health_has_an_entry_of_its_own(self, document: CapabilityDocument) -> None:
        """A stated leaf is accounted for by a line about itself, not by its occurrence's line about another value."""
        fields = {entry["path"] for entry in document.body["fields"]}

        assert "home_inventory.already_performed_measures.battery_system.state_of_health_in_percent" in fields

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

    @pytest.mark.renovisor_probes
    def test_the_conditioned_floor_area_publishes_the_range_hisim_simulates(
        self, document: CapabilityDocument
    ) -> None:
        """The table's 20-1000 m² (renovisorissues #75), both ends inclusive and nothing else."""
        fields = {entry["path"]: entry for entry in document.body["fields"]}
        conditioned = fields[InventoryPaths.CONDITIONED_FLOOR_AREA]

        assert Bounds.of_path(InventoryPaths.CONDITIONED_FLOOR_AREA) == Bound(20, 1000, origin="renovisorissues #75")
        assert (conditioned["minimum"], conditioned["maximum"]) == (20, 1000)
        assert "exclusiveMinimum" not in conditioned and "exclusiveMaximum" not in conditioned


class TestTheVersionSixDocument:
    """What measure-capabilities 0.6.0 adds (beads hisim-capability-refused-values-d3a8, hisim-capability-option-scope-27c4)."""

    @pytest.mark.renovisor_probes
    def test_every_option_says_its_access_level_and_whether_a_request_must_state_it(self, document: CapabilityDocument) -> None:
        """``access_level`` is the catalogue's; ``required`` is what the validation refuses a measure without.

        Read from the validation, not from the expression the document is built with: a package
        stating exactly what the document asks for is accepted, and one that leaves out a
        ``required`` option is refused for it.
        """
        for entry in document.body["measures"]:
            measure_id = str(entry["measure_id"])
            specs = {spec.name: spec for spec in CatalogueTable.options_of(measure_id)}
            for option in entry["options"]:
                assert option["access_level"] == specs[option["name"]].access_level.value
            required = [str(option["name"]) for option in entry["options"] if option["required"]]
            complete = {name: ProbeSet.first_value(measure_id, specs[name]) for name in required}
            assert not _missing_options(measure_id, complete), measure_id
            for name in required:
                assert name in _missing_options(measure_id, {key: value for key, value in complete.items() if key != name}), (measure_id, name)

    @pytest.mark.renovisor_probes
    def test_a_required_option_hisim_does_not_act_on_says_so_in_its_note(self, document: CapabilityDocument) -> None:
        """0.6.0: a ``required`` and ``not_implemented_yet`` option's note says it is required; a window's frame material is one."""
        flagged = [
            (entry["measure_id"], option["name"])
            for entry in document.body["measures"]
            for option in entry["options"]
            if option["required"] and option["status"] == "not_implemented_yet"
        ]
        options = {(entry["measure_id"], option["name"]): option for entry in document.body["measures"] for option in entry["options"]}

        assert ("windows", "frame_material") in flagged and ("external_doors", "frame_material") in flagged
        assert all(options[key]["note"].endswith(Aggregation.REQUIRED_ANYWAY) for key in flagged)
        assert not any(
            option.get("note", "").endswith(Aggregation.REQUIRED_ANYWAY) for key, option in options.items() if key not in flagged
        )

    @pytest.mark.renovisor_probes
    def test_a_planned_pv_system_states_its_faces_and_no_measure_has_an_either_or_group(self, document: CapabilityDocument) -> None:
        """Contract a2dc2f4 took the roof share away, so the face records are ``required``; ``required_one_of`` is gone (owner, 2026-12-14)."""
        [entry] = [entry for entry in document.body["measures"] if entry["measure_id"] == "photovoltaic_system"]
        options = {option["name"]: option for option in entry["options"]}

        assert set(options) == {"faces"} and options["faces"]["required"]
        assert all("required_one_of" not in other for other in document.body["measures"])

    @pytest.mark.renovisor_probes
    def test_every_refused_value_is_listed_with_its_problem_code(self, document: CapabilityDocument) -> None:
        """The country ES, the building's unsupported states and generators each carry the code the validation refuses them with."""
        fields = {entry["path"]: entry for entry in document.body["fields"]}
        expected = {
            ("home_inventory.location.country_code", "ES"): "location.country.unsupported",
            ("home_inventory.already_performed_measures.heating_system.type_of_system", "micro_chp"): "heating.type_of_system.unsupported",
            ("home_inventory.already_performed_measures.heat_distribution_system.type_of_system", "warm_air_heating"): (
                "heat_distribution.type_of_system.unsupported"
            ),
            ("home_inventory.already_performed_measures.heating_system", "none"): "inventory.state.unsupported",
            ("home_inventory.already_performed_measures.hot_water_system", "none"): "inventory.state.unsupported",
        }
        for (path, value), code in expected.items():
            [listed] = [item for item in fields[path]["values"] if item["value"] == value]
            assert (listed["status"], listed["problem_code"], listed["substitution"]) == ("unsupported", code, False)

    @pytest.mark.renovisor_probes
    @pytest.mark.parametrize("key", ["scop_en14825_w35", "scop_en14825_w55"])
    def test_a_rated_scop_is_announced_unsupported_beside_every_generator_that_is_no_heat_pump(
        self, document: CapabilityDocument, key: str
    ) -> None:
        """Both SCOP keys carry ``heating.scop.not_a_heat_pump`` beside each of the fifteen generators the validation refuses them on."""
        generator = "home_inventory.already_performed_measures.heating_system.type_of_system"
        fields = {entry["path"]: entry for entry in document.body["fields"]}
        refused_beside = {
            term["in"][0]
            for condition in fields[f"home_inventory.already_performed_measures.heating_system.{key}"]["conditions"]
            if (condition["status"], condition.get("problem_code")) == ("unsupported", "heating.scop.not_a_heat_pump")
            for term in condition["when"]
            if term["path"] == generator
        }
        heat_pumps = {member.value for member in HeatGenerator.heat_pumps()}

        assert refused_beside == set(ProbeSet.field_plan()[generator][0]) - heat_pumps
        assert len(refused_beside) == 15

    @pytest.mark.renovisor_probes
    def test_a_refusal_that_depends_on_two_values_is_announced_nowhere(self, document: CapabilityDocument) -> None:
        """A W55 SCOP or output above W35 and a set point at the emitters' return are problems only: nothing announces them.

        No entry, condition or bound carries their codes, on the building's generator or a planned one.
        A term states one value, so the document cannot say "below the other leaf's value" (owner
        decision 2026-12-09, bead hisim-capability-relational-rules-9ba5).
        """
        relational = {
            ProblemCode.HEATING_SCOP_W55_ABOVE_W35.value,
            ProblemCode.HEATING_POWER_W55_ABOVE_W35.value,
            ProblemCode.HEATING_SET_POINT_NOT_BELOW_EMITTER_RETURN.value,
        }
        codes: Set[Any] = set()
        bounded: List[Dict[str, Any]] = []
        for entry in [*document.body["fields"], *document.body["measures"]]:
            nested = [entry, *entry.get("values", [])]
            for option in entry.get("options", []):
                nested.extend([option, *option.get("values", [])])
            for item in nested:
                for announcement in [item, *item.get("conditions", [])]:
                    codes.add(announcement.get("problem_code"))
                bounded.extend(condition for condition in item.get("conditions", []) if "minimum" in condition or "maximum" in condition)

        assert not codes & relational
        assert not bounded

    @pytest.mark.renovisor_probes
    def test_every_value_a_schema_enum_declares_is_listed_null_included(self, document: CapabilityDocument) -> None:
        """0.6.0: a declared value missing from ``values`` makes the document invalid, so ``climate_type`` lists null as well."""
        fields = {entry["path"]: entry for entry in document.body["fields"]}
        missing: List[Any] = []
        nullable: List[str] = []
        for generic, leaf in SchemaLeaves.settable():
            if "enum" not in leaf or "x-occurrence" in leaf or "x-option" in leaf:
                continue
            path = ProbeSet.concrete(generic)
            listed = {value_key(item["value"]) for item in fields[path].get("values", [])}
            missing.extend((path, value) for value in leaf["enum"] if value_key(value) not in listed)
            if None in leaf["enum"]:
                nullable.append(path.rsplit(".", 1)[1])

        assert not missing
        assert {"climate_type", "attic", "basement", "shape", "wall_type", "travel_route_set"} <= set(nullable)
        assert len(nullable) == 9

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
    GENERATOR_REFUSALS: Dict[Any, Any] = {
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
    CONDITIONAL: Dict[str, Any] = {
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
    def test_a_value_refused_beside_every_other_change_passes(self) -> None:
        """``ES`` stays refused beside another typology, so it remains ``unsupported``."""
        refused = _bare_field_probe("home_inventory.location.country_code", "ES")
        context = _bare_field_probe("home_inventory.building_config.general.tabula_building_type", "TH")

        Refusals.assert_unconditional([refused, context])

    @pytest.mark.renovisor_probes
    @pytest.mark.parametrize("case", sorted(CONDITIONAL))
    def test_the_document_lists_it_as_an_accepted_value(self, document: CapabilityDocument, case: str) -> None:
        """MFH and a house without emitters carry the status their probe was translated with, never ``unsupported``."""
        path, value, _, _ = self.CONDITIONAL[case]
        fields = {entry["path"]: entry for entry in document.body["fields"]}
        [listed] = [item for item in fields[path]["values"] if item["value"] == value]

        assert listed["status"] != "unsupported" and "problem_code" not in listed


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
        assert not [name for name in pairs if name.startswith("pair:scop_en14825") or name.startswith("pair:power_w")], "prelude_pairs covers those fields"


@pytest.mark.renovisor_probes
class TestEveryConditionHolds:
    """Each announced condition is what a request stating its terms gets, and needs every term it names.

    For each condition the request is the probe the document measured the entry with -- the field's
    or option's value probe, the measure's probe -- with the condition's terms written on top, and
    nothing else but what makes a term's value legal at all, the setup a pair states for it
    (:attr:`Probe.setup`: ``electric_storage_heater`` is stated with its own hot water, which no term
    names). An option whose condition names the option's own value (a boolean, which has no value
    entries) is measured with its probe of another value, so that the term is written over it; a
    condition on an occurrence key, whose listed values are none and null, with the occurrence ``{}``. The
    pipeline is the probe set's (validation, apply, translate). A condition holds when that request
    is refused with its ``problem_code`` at the entry's leaf (``unsupported``), or translated with
    the entry's line in its status and note. With any one term left out, the condition must no
    longer hold: a term that changes nothing, such as a key the probe set only states to make the
    other change legal, would narrow the announcement to requests that state it.
    """

    @staticmethod
    def _cases(document: CapabilityDocument) -> List[Any]:
        """Return ``(probe, level, leaf, condition)`` per announced condition, the probe the entry was measured with."""
        probes = list(ProbeSet.build())

        def field_probe(subject: str, value: Any = None, other_than: Optional[List[Any]] = None) -> Probe:
            return next(
                probe for probe in probes
                if probe.kind in (ProbeKind.FIELD, ProbeKind.OPTION) and probe.subject == subject
                and (value is None or value_key(probe.value) == value_key(value))
                and (other_than is None or value_key(probe.value) != value_key(other_than[0]))
            )

        cases: List[Any] = []
        occurrence_prefix = f"{InventoryPaths.MEASURES}."
        for entry in document.body["fields"]:
            path = str(entry["path"])
            is_occurrence = path.startswith(occurrence_prefix) and "." not in path[len(occurrence_prefix):]
            for condition in entry.get("conditions", []):
                probe = field_probe(path)
                if is_occurrence and entry.get("values"):
                    # A condition on an occurrence key holds for {} (which has no value entry of its own; the
                    # probe set states an occurrence key only as none and null, both listed), on the anchor
                    # (none's probe states electric heating first, which would be a term).
                    key = path[len(ProbeSet.INVENTORY_PREFIX):]
                    probe = dataclasses.replace(probe, name=f"field:{key}={{}}", inventory={key: {}}, setup=())
                cases.append((probe, ConditionLevel.OPTION, (path, None), condition))
            for item in entry.get("values", []):
                for condition in item.get("conditions", []):
                    cases.append((field_probe(path, item["value"]), ConditionLevel.VALUE, (path, None), condition))
        for entry in document.body["measures"]:
            measure_id = str(entry["measure_id"])
            measure = next(probe for probe in probes if probe.name == f"measure:{measure_id}")
            for condition in entry.get("conditions", []):
                cases.append((measure, ConditionLevel.MEASURE, (measure_id, None), condition))
            for option in entry["options"]:
                subject = f"{measure_id}.{option['name']}"
                own = f"{Conditions.MEASURE_PREFIX}{measure_id}].options.{option['name']}"
                for condition in option.get("conditions", []):
                    stated = next((term["in"] for term in condition["when"] if term["path"] == own), None)
                    cases.append((field_probe(subject, other_than=stated), ConditionLevel.OPTION, (measure_id, option["name"]), condition))
                for item in option.get("values", []):
                    for condition in item.get("conditions", []):
                        cases.append((field_probe(subject, item["value"]), ConditionLevel.VALUE, (measure_id, option["name"]), condition))
        return cases

    @staticmethod
    def _with_terms(probe: Probe, terms: List[Dict[str, Any]]) -> Probe:
        """Return *probe* with each term's value written on top: an inventory leaf by its path, a package option in its entry.

        An inventory term's value comes with its setup, what :meth:`ProbeSet.prelude` states first for
        it and neither the probe nor another term states, as a pair carries it (:attr:`Probe.setup`).
        """
        inventory = dict(probe.inventory)
        measures = [copy.deepcopy(dict(entry)) for entry in probe.measures or []]
        leaves = {str(term["path"])[len(ProbeSet.INVENTORY_PREFIX):] for term in terms}
        for term in terms:
            if str(term["path"]).startswith(ProbeSet.INVENTORY_PREFIX):
                setup = ProbeSet.prelude(str(term["path"]), term["in"][0]).inventory
                inventory.update({key: value for key, value in setup.items() if key not in probe.inventory and key not in leaves})
        for term in terms:
            path, value = str(term["path"]), term["in"][0]
            if path.startswith(Conditions.MEASURE_PREFIX):
                measure_id, _, rest = path[len(Conditions.MEASURE_PREFIX):].partition("]")
                entry = next((entry for entry in measures if entry["id"] == measure_id), None)
                if entry is None:
                    entry = ProbeSet.package(measure_id)
                    measures.append(entry)
                entry["options"][rest[len(".options."):]] = value
            else:
                inventory[path[len(ProbeSet.INVENTORY_PREFIX):]] = value
        return dataclasses.replace(probe, name=f"{probe.name}+terms", inventory=inventory, measures=measures or probe.measures)

    @staticmethod
    def _holds(result: ProbeResult, level: ConditionLevel, leaf: Any, condition: Dict[str, Any]) -> bool:
        """Return whether one request's outcome is what *condition* announces for the entry at *leaf*."""
        owner, option = leaf
        if condition["status"] == Refusals.UNSUPPORTED:
            path = f".options.{option}" if option is not None else owner
            return any(
                code == condition["problem_code"] and (problem_path.endswith(path) if option is not None else problem_path == path)
                for problem_path, code, _ in result.refusals
            )
        if result.refused:
            return False
        if level is ConditionLevel.MEASURE:
            status, note = result.measures[owner][:2]
        elif option is not None:
            status, note = result.measures[owner][2][option]
        else:
            status, note = result.fields[owner]
        word = level.word(status)
        return bool(word == condition["status"] and (note or f"{word} when the request also states {Conditions.describe(condition['when'])}") == condition["note"])

    def test_every_condition_holds_for_its_terms_and_needs_each_of_them(self, document: CapabilityDocument) -> None:
        """All 208 conditions hold on the probe they qualify plus their terms, and none holds with a term left out."""
        runner = ProbeRunner()
        measured = {result.probe.name: result for result in document.results}
        failures = []
        cases = self._cases(document)
        for probe, level, leaf, condition in cases:
            terms = list(condition["when"])
            [stated] = runner.run([self._with_terms(probe, terms)])
            if not self._holds(stated, level, leaf, condition):
                failures.append(("does not hold", probe.name, condition))
            for index, term in enumerate(terms):
                rest = terms[:index] + terms[index + 1:]
                # Recorded probes must be looked up in measured (so a missing/renamed probe raises KeyError);
                # only the synthetic {} occurrence probe has no recorded entry and runs fresh.
                if not rest and not probe.name.endswith("={}"):
                    [without] = [measured[probe.name]]
                else:
                    [without] = runner.run([self._with_terms(probe, rest)])
                if self._holds(without, level, leaf, condition):
                    failures.append((f"holds without {term}", probe.name, condition))

        assert len(cases) == 208
        assert not failures
