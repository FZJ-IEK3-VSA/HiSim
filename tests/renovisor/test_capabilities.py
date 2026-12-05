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
from typing import Any, ClassVar, Dict, Iterator, List, Mapping, Optional

import copy
import json
import pytest
from jsonschema import Draft202012Validator

from hisim.renovisor.apply import MeasureRegistry
from hisim.renovisor.capabilities import (
    Aggregation,
    CapabilityDocument,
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
    RequestSchemaBounds,
    ResultsSection,
    SchemaLeaves,
    unlisted_lines,
)
from hisim.renovisor.contract import ContractFiles
from hisim.renovisor.costs import CostField, CostSchema
from hisim.renovisor.kpis import KpiField, KpiSchema
from hisim.renovisor.request import CatalogueTable, SemanticChecks, ValueType
from hisim.renovisor.vocabulary import Provenance, ReportStatus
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
#: say so: both move from `supported` to `approximated` (14 / 8 became 12 / 10).
EXPECTED_TALLY: Dict[str, int] = {"supported": 12, "approximated": 10, "not_implemented_yet": 28}

#: The measures the list carries at measure level, which is what the tally above counts.
EXPECTED_NOT_IMPLEMENTED = {
    "window_shading",
    "ventilation_system",
    "shallow_air_tightness_measures",
    "white_appliances",
    "electric_vehicle",
    "diy_sealing_of_air_leaks",
    "window_thermal_covers",
    "air_conditioners",
    "temperature_control_system",
    "optimize_behaviour_for_self_consumption_of_pv",
    # Contract 12da9bb's measures HiSim has no model for (MeasureRegistry.not_modelled).
    "internal_thermal_plaster_insulation",
    "external_foundation_insulation",
    "room_in_roof_insulation",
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


@pytest.mark.base
class TestTheProbeSet:
    """The set is data, and it covers the two ends of the sparseness rule."""

    def test_the_anchor_is_the_vendored_mockup_with_an_empty_package(self) -> None:
        """One example, pointed at by both sides of the contract."""
        anchor = ProbeSet.anchor()

        assert anchor["measures"] == []
        assert anchor["house"]["heating"]["type_of_system"] == "conventional_gas_heating"

    def test_the_probe_material_is_the_mockups_external_insulation_row(self) -> None:
        """No material is typed twice: a re-vendored mockup row is the row every measure probe carries."""
        mockup = ContractFiles.request_mockup()
        row = next(measure for measure in mockup["measures"] if measure["id"] == "external_insulation")
        expected = row["options"][CatalogueTable.MATERIAL]

        assert ProbeSet.material() == expected
        for measure_id in CatalogueTable.ids():
            options = ProbeSet.package(measure_id).get("options", {})
            if CatalogueTable.MATERIAL in options:
                assert options[CatalogueTable.MATERIAL] == expected

    def test_a_mockup_without_that_row_is_refused_by_name(self) -> None:
        """The probe set has no fallback material; losing the mockup's row is a loud failure."""
        mockup = ContractFiles.request_mockup()
        mockup["measures"] = [measure for measure in mockup["measures"] if measure["id"] != "external_insulation"]

        with pytest.raises(ValueError, match="calculation-request.mockup-1.yaml carries no 'external_insulation'"):
            ProbeSet.material(mockup)

    def test_the_probe_material_is_the_rule_applied_to_its_materials_yaml_row(self) -> None:
        """calculation-request.md §4.3 applied to eps_rigid_board gives the mockup's object, key order included."""
        derived = MaterialRows.material_object(MaterialRows.row(ProbeSet.material()["asp_id"]))

        assert derived == ProbeSet.material()
        assert list(derived or {}) == list(ProbeSet.material())

    def test_every_material_probe_sends_a_second_real_row_for_its_measure(self) -> None:
        """hisim-8mjc: the row is one the measure's reverse lookup names, with another conductivity."""
        base = ProbeSet.material()
        probed = {
            str(probe.subject).split(".", maxsplit=1)[0]: probe.value
            for probe in ProbeSet.build()
            if probe.kind is ProbeKind.OPTION and str(probe.subject).endswith(f".{CatalogueTable.MATERIAL}")
        }
        with_material = [
            measure_id for measure_id in CatalogueTable.ids() if CatalogueTable.material_option(measure_id)
        ]

        assert sorted(probed) == sorted(with_material)
        for measure_id, material in probed.items():
            row = MaterialRows.row(material["asp_id"])
            assert measure_id in row["measures"]
            assert material == MaterialRows.material_object(row)
            assert material["thermal_conductivity_w_mk"] != base["thermal_conductivity_w_mk"]

    def test_a_range_is_its_midpoint_and_an_open_range_is_omitted(self) -> None:
        """Scalars verbatim, ``{min, max}`` as the midpoint, ``max: .inf`` left out (§4.3)."""
        row = {
            "asp_id": "probe_row",
            "thermal_conductivity_w_mk": 0.04,
            "density_kg_m3": {"min": 10, "max": 30},
            "lifespan_years": {"min": 50, "max": float("inf")},
            "measures": ["external_insulation"],
        }

        assert MaterialRows.material_object(row) == {
            "asp_id": "probe_row", "thermal_conductivity_w_mk": 0.04, "density_kg_m3": 20.0,
        }

    def test_a_row_without_a_conductivity_has_no_object_and_a_text_value_is_refused(self) -> None:
        """The schema requires the conductivity; anything but a number or a range fails by name."""
        assert MaterialRows.material_object({"asp_id": "no_lambda", "heat_capacity_j_kgk": 1000}) is None
        with pytest.raises(ValueError, match="text_row.thermal_conductivity_w_mk"):
            MaterialRows.material_object({"asp_id": "text_row", "thermal_conductivity_w_mk": "0.04"})

    def test_the_bare_baseline_carries_no_optional_block_at_all(self) -> None:
        """The request the defect of c02bc801 was never exercised by, now probed every time."""
        bare = next(probe for probe in ProbeSet.build() if probe.kind is ProbeKind.BARE)
        house = bare.document(ProbeSet.anchor())["house"]

        for block in ProbeSet.BLOCKS:
            assert block not in house
        assert "shape" not in house["building"]["roof"]

    def test_every_catalogue_measure_and_option_value_is_probed(self) -> None:
        """A value added to the catalogue tomorrow is probed tomorrow, with no probe written."""
        names = {probe.name for probe in ProbeSet.build()}

        for measure_id in CatalogueTable.ids():
            assert f"measure:{measure_id}" in names
            for option in CatalogueTable.options_of(measure_id):
                if option.value_type is ValueType.MATERIAL:
                    continue  # a material travels as an object, so its probe is named after it
                for value in option.values or ():
                    assert f"option:{measure_id}.{option.name}={value}" in names

    def test_the_request_schema_admits_no_list_as_an_option_value(self) -> None:
        """While it does not, no probe sends an array option; once it does, they have to be probed.

        ``ProbeSet.ARRAY_NOTE``, ``SemanticChecks.ARRAY_REFUSAL`` and the skip in
        ``verify.probes.Completeness`` exist only because of this, and go when this fails.
        """
        validator = Draft202012Validator(ContractFiles.request_schema())
        document = ProbeSet.anchor()
        document["measures"] = [
            {"id": "photovoltaic_system", "options": {"size_in_percent_of_roof_area": 50, "arrays": [{"power_in_watt": 4000}]}}
        ]

        assert list(validator.iter_errors(document)), "the request schema admits arrays now: probe them"
        assert any(
            option.value_type is ValueType.ARRAY
            for measure_id in CatalogueTable.ids()
            for option in CatalogueTable.options_of(measure_id)
        )

    def test_the_set_is_bigger_than_the_catalogue_and_smaller_than_a_test_suite(self) -> None:
        """Several hundred probes is what a pure translator buys: the whole set runs in under a minute."""
        assert 200 < len(ProbeSet.build()) < 900

    def test_every_settable_leaf_of_the_request_schema_is_varied(self) -> None:
        """hisim-qzyv: a field added to the schema is probed without anybody writing a probe."""
        varied = ProbeSet.varied_fields()

        for path, leaf in SchemaLeaves.settable():
            if "const" in leaf or path in ProbeSet.NOT_VARIED:
                continue
            assert ProbeSet.concrete(path) in varied, path

    def test_every_probe_passes_the_request_schema(self) -> None:
        """A probe the schema refuses would report a malformed request rather than a capability.

        The semantic checks may refuse a probe -- ``ES`` has no TABULA typology, and a request may
        not carry ``added_insulation`` -- which is what such a probe is there to show; the schema may
        not, and neither may the prelude a field probe is measured from.
        """
        validator = Draft202012Validator(ContractFiles.request_schema())
        anchor = ProbeSet.anchor()
        requests = [probe.document(anchor) for probe in ProbeSet.build()]
        requests.extend(ProbeSet.prelude(path).document(anchor) for path in ProbeSet.varied_fields())

        for request in requests:
            assert not [error.message for error in validator.iter_errors(request)]

    def test_the_inventory_tables_come_first_and_keep_their_values(self) -> None:
        """The hand-chosen points win over the schema's, and the generated leaves follow them."""
        plan = ProbeSet.field_plan()
        tables = [
            *((f"{ProbeSet.HOUSE_PREFIX}{path}", values, FieldShape.ENUMERATED)
              for path, values in ProbeSet.FIELD_VALUES.items()),
            *((f"{ProbeSet.HOUSE_PREFIX}{path}", points, FieldShape.NUMERIC)
              for path, points in ProbeSet.FIELD_PROBE_POINTS.items()),
        ]

        assert list(plan)[: len(tables)] == [path for path, _, _ in tables]
        for path, values, shape in tables:
            assert plan[path] == (tuple(values), shape), path

    def test_a_point_inside_an_exclusive_bound_is_derived_from_the_range(self) -> None:
        """An inclusive bound is probed at itself, an exclusive one just inside it; an open end is a choice."""
        assert ProbeSet.derived_points("u", {"type": "number", "exclusiveMinimum": 0, "maximum": 10}) == (0.01, 10)
        assert ProbeSet.derived_points("n", {"type": "integer", "exclusiveMinimum": 0, "maximum": 5}) == (1, 5)
        assert ProbeSet.derived_points("y", {"type": "integer", "minimum": 1900, "maximum": 2100}) == (1900, 2100)
        with pytest.raises(KeyError, match="OPEN_END_POINTS"):
            ProbeSet.derived_points("open", {"type": "number", "minimum": 0})

    def test_a_new_schema_leaf_is_probed_or_named(self) -> None:
        """A boolean the schema adds is probed at both values; a string nobody chose values for stops the build."""
        schema = copy.deepcopy(ContractFiles.request_schema())
        schema["$defs"]["applicant"]["properties"]["owns_a_dog"] = {"type": "boolean"}

        assert ProbeSet.field_plan(schema)["applicant.owns_a_dog"] == ((True, False), FieldShape.ENUMERATED)

        schema["$defs"]["applicant"]["properties"]["nickname"] = {"type": "string"}
        with pytest.raises(KeyError, match="applicant.nickname"):
            ProbeSet.field_plan(schema)

    def test_a_cost_probe_keeps_the_cheap_end_at_or_below_the_expensive_one(self) -> None:
        """``measure.cost.band_invalid`` is the semantic check a band probe must not trip by accident."""
        anchor = ProbeSet.anchor()
        cost_probes = [probe for probe in ProbeSet.build() if str(probe.subject).startswith("measures[")]

        assert len(cost_probes) == 5
        for probe in cost_probes:
            (entry,) = probe.document(anchor)["measures"]
            assert entry["id"] == ProbeSet.COST_MEASURE
            assert entry["cost"]["min_in_euro_per_m2"] <= entry["cost"]["max_in_euro_per_m2"], probe.name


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
        listed.write_text("- path: house.heating.cooking_range\n  note: No range cooker.\n" + fate, encoding="utf-8")

        with pytest.raises(TranslatorError, match="cooking_range"):
            Whitelist.load(listed)

    @pytest.mark.base
    def test_a_list_of_beads_is_read_as_one_entry_tracked_by_each(self, tmp_path: Path) -> None:
        """One entry may cover several features, each with its own bead."""
        listed = tmp_path / "not_implemented_yet.yaml"
        listed.write_text(
            "- path: house.heating.cooking_range\n  note: No range cooker.\n  tracked: [hisim-6clg, hisim-renovisor-translator-epc.4]\n",
            encoding="utf-8",
        )

        assert Whitelist.load(listed).entries()[0].tracked == ("hisim-6clg", "hisim-renovisor-translator-epc.4")

    @pytest.mark.renovisor_probes
    def test_no_probe_ends_in_a_translator_error(self, document: CapabilityDocument) -> None:
        """A probe that raised would have failed the build already; this says what that proves."""
        assert len(document.results) == document.body["translator"]["probes"]

    @pytest.mark.renovisor_probes
    def test_an_excepted_value_is_not_noted(self, document: CapabilityDocument) -> None:
        """A value in ``except`` is not on the list, so it must not carry the entry's sentence.

        ``natural`` is what the TABULA air-change rate describes and selects nothing, so it is
        approximated with its own sentence and no substitution (hisim-7hq9).
        """
        fields = {entry["path"]: entry for entry in document.body["fields"]}
        ventilation = fields["house.ventilation.type_of_system"]
        natural = next(value for value in ventilation["values"] if value["value"] == "natural")

        assert natural["status"] == ReportStatus.APPROXIMATED.value
        assert natural["substitution"] is False
        assert "selects nothing" in natural["note"]
        assert "not configurable" not in str(natural.get("note", ""))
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
        """Option names and, for an enum, every one of its values but the ones the request refuses."""
        refused = {(*SemanticChecks.HEATING_MEASURE, value) for value in SemanticChecks.UNSUPPORTED_MEASURE_GENERATORS}
        for entry in document.body["measures"]:
            measure_id = str(entry["measure_id"])
            options = CatalogueTable.options_of(measure_id)
            assert [option["name"] for option in entry["options"]] == [option.name for option in options]
            for option, spec in zip(entry["options"], options):
                if spec.values is not None:
                    offered = [value for value in spec.values if (measure_id, spec.name, value) not in refused]
                    assert option["accepted_values"] == offered
                    assert [value["value"] for value in option["values"]] == offered

    @pytest.mark.renovisor_probes
    def test_a_refused_option_value_is_not_offered(self, document: CapabilityDocument) -> None:
        """A micro CHP plan is refused by name, so the document leaves the value out (§8 step 4)."""
        [result] = [
            result for result in document.results if result.probe.name == "option:heating_system.type_of_system=micro_chp"
        ]
        heating = next(entry for entry in document.body["measures"] if entry["measure_id"] == "heating_system")
        generator = next(option for option in heating["options"] if option["name"] == "type_of_system")

        assert result.refused == ("heating.type_of_system.unsupported",)
        assert "micro_chp" not in generator["accepted_values"]
        assert "micro_chp" not in [value["value"] for value in generator["values"]]

    @pytest.mark.renovisor_probes
    def test_an_option_of_records_is_announced_as_not_accepted_yet(self, document: CapabilityDocument) -> None:
        """No probe can send a list (the request schema admits none), so the document says so instead."""
        measures = {entry["measure_id"]: entry for entry in document.body["measures"]}
        for measure_id, name in (
            ("photovoltaic_system", "arrays"),
            ("air_conditioners", "cooling_rating_points"),
            ("air_conditioners", "heating_rating_points"),
        ):
            option = next(option for option in measures[measure_id]["options"] if option["name"] == name)
            assert option == {
                "name": name, "status": ReportStatus.NOT_IMPLEMENTED_YET.value, "note": ProbeSet.ARRAY_NOTE,
            }, (measure_id, name)

    @pytest.mark.renovisor_probes
    def test_a_material_option_entry_has_exactly_its_name_status_and_note(
        self, document: CapabilityDocument
    ) -> None:
        """A material travels as an object, so its entry lists no values and no bounds.

        Pinned for every insulation measure: a frontend reads the material list from
        ``materials.yaml``, and an ``accepted_values`` or a ``minimum`` appearing here would be a
        second, disagreeing source for it.
        """
        entries = {str(entry["measure_id"]): entry for entry in document.body["measures"]}
        for measure_id in MeasureRegistry.INSULATION:
            spec = CatalogueTable.material_option(measure_id)
            assert spec is not None, measure_id
            option = next(option for option in entries[measure_id]["options"] if option["name"] == spec.name)
            assert option == {
                "name": CatalogueTable.MATERIAL,
                "status": ReportStatus.USED.value,
                "note": MeasureRegistry.MATERIAL_NOTE,
            }, measure_id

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
        house = {value["value"]: value for value in fields["house.heating.type_of_system"]["values"]}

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
        house = {value["value"]: value for value in fields["house.heating.type_of_system"]["values"]}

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
        house = {value["value"]: value for value in fields["house.heating.type_of_system"]["values"]}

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
        assert translator["request_schema_version"] == 1
        assert translator["catalogue_revision"].startswith("renovisor-api-contract@")
        assert translator["probes"] > 0

    @pytest.mark.renovisor_probes
    def test_the_inventory_fields_are_aggregated_the_same_way(self, document: CapabilityDocument) -> None:
        """``fields`` is the same report, taken over the house instead of over the package."""
        fields = {entry["path"]: entry for entry in document.body["fields"]}

        assert fields["house.occupancy.number_of_residents"]["status"] == (
            ReportStatus.NOT_IMPLEMENTED_YET.value
        )
        # Stated, the U-value is used; left out, the TABULA variant's stands (§3.4), which the bare
        # probe shows, and the field announces the worse of the two.
        assert fields["house.building.facade.u_value_in_watt_per_m2_per_kelvin"]["status"] == (
            ReportStatus.DEFAULTED.value
        )
        assert fields["house.building.roof.area_in_m2"]["status"] == ReportStatus.DEFAULTED.value

    @pytest.mark.renovisor_probes
    def test_the_retrofit_status_announces_every_variant_and_defaults_to_unrenovated(
        self, document: CapabilityDocument
    ) -> None:
        """Each status selects its variant; absent, it is unrenovated (§5.3).

        ``usual_refurb`` is announced ``approximated`` everywhere, by owner decision (2026-09-26):
        the newest Irish, Dutch and Belgian bands lack variant 002 and fall back to 001, and the
        document's conditions cannot state a year range, so it announces the worse case and its
        note names the bands. The field keeps its own status, as every enumerated field does.
        """
        entry = {item["path"]: item for item in document.body["fields"]}["house.building.retrofit_status"]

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
        for stem in ("BE.N.SFH.05", "IE.N.AB.10", "IE.N.SFH.10", "NL.N.TH.06"):
            assert stem in note

    @pytest.mark.renovisor_probes
    def test_the_pairs_are_published_as_conditions(self, document: CapabilityDocument) -> None:
        """measure-capabilities 0.5.0: what a pair reports differently is a condition on the leaf it states."""
        fields = {entry["path"]: entry for entry in document.body["fields"]}
        measures = {entry["measure_id"]: entry for entry in document.body["measures"]}
        heat_pump = [{"path": "house.heating.type_of_system", "in": ["air_source_heat_pump"]}]
        oil = [{"path": "house.heating.type_of_system", "in": ["conventional_oil_heating"]}]

        efficiency = fields["house.heating.seasonal_efficiency_in_percent"]
        assert efficiency["status"] == ReportStatus.APPROXIMATED.value
        hplib = "The heat pump follows its hplib model curve."
        # renovisorissues #72: every generator without an efficiency parameter lists it, and says so.
        assert [(item["when"], item["status"]) for item in efficiency["conditions"]] == [
            ([{"path": "house.heating.type_of_system", "in": [generator]}], "not_implemented_yet")
            for generator in (
                "air_source_heat_pump", "ground_source_heat_pump", "hybrid_heat_pump", "district_heating",
                "electric_heating",
            )
        ]
        assert efficiency["conditions"][0] == {"when": heat_pump, "status": "not_implemented_yet", "note": hplib}
        assert [item["note"] for item in efficiency["conditions"][:3]] == [hplib] * 3
        assert "no efficiency parameter" in efficiency["conditions"][3]["note"]
        assert "100 %" in efficiency["conditions"][4]["note"]
        # The flow temperature is listed for every generator, each for its own reason (owner decisions 2026-12-05
        # and 2026-12-08): a boiler has no flow-temperature field (tracked), a heat pump is rated at max(T_dd, 52 °C),
        # district heating follows the heating curve and direct electric heating has no water circuit (deliberate).
        # The pair's status is the field's, but its note is its own, so it is a condition -- one per generator, so no
        # heat pump, district heating or electric heating is announced with the boilers' sentence.
        flow = fields["house.heating.flow_temperature_in_celsius"]
        assert flow["status"] == "not_implemented_yet"
        assert "boilers" in flow["note"]
        assert [(item["when"], item["status"]) for item in flow["conditions"]] == [
            ([{"path": "house.heating.type_of_system", "in": [generator]}], "not_implemented_yet")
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
        # hisim-vdbp: direct electric heating has no water circuit, so the emitter it still sends is not used.
        electric = [{"path": "house.heating.type_of_system", "in": ["electric_heating"]}]
        emitters = {item["value"]: item for item in fields["house.heat_distribution.type_of_system"]["values"]}
        for emitter in ("surface_heating", "conventional_radiator"):
            assert emitters[emitter]["conditions"] == [{
                "when": electric, "status": "not_implemented_yet",
                "note": "The emitter is not used because direct electric heating has no water circuit.",
            }]
        assert "conditions" not in emitters["low_temperature_radiator"]

    @pytest.mark.renovisor_probes
    def test_the_worst_case_pair_is_no_condition(self, document: CapabilityDocument) -> None:
        """usual_refurb stays approximated everywhere; its pair gives no condition anywhere (owner decision)."""
        fields = {entry["path"]: entry for entry in document.body["fields"]}
        retrofit = fields["house.building.retrofit_status"]

        assert "conditions" not in retrofit and "conditions" not in fields["house.building.construction_year"]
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
        # Eight, plus the four generators besides the air-source heat pump whose seasonal efficiency
        # is listed (renovisorissues #72), plus the flow temperature on each of the three heat pumps,
        # on district heating and on direct electric heating, each listed for another reason than on a
        # boiler (owner decisions 2026-12-05 and 2026-12-08).
        assert len(found) == 17

    @pytest.mark.base
    def test_a_pair_with_the_entrys_status_but_its_own_note_is_a_condition(self) -> None:
        """The note is what the document publishes, so a combination listed for another reason says so."""
        terms = [{"path": "house.heating.type_of_system", "in": ["air_source_heat_pump"]}]
        entry: Dict[str, Any] = {"status": "not_implemented_yet", "note": "Boilers have no field."}

        Conditions.add(entry, ConditionLevel.OPTION, (ReportStatus.NOT_IMPLEMENTED_YET, "Boilers have no field."), lambda: terms)
        Conditions.add(entry, ConditionLevel.OPTION, (ReportStatus.NOT_IMPLEMENTED_YET, None), lambda: terms)
        assert "conditions" not in entry
        Conditions.add(entry, ConditionLevel.OPTION, (ReportStatus.NOT_IMPLEMENTED_YET, "Rated elsewhere."), lambda: terms)
        assert entry["conditions"] == [{"when": terms, "status": "not_implemented_yet", "note": "Rated elsewhere."}]

    @pytest.mark.base
    def test_a_term_is_matched_as_the_request_states_it(self) -> None:
        """A leaf the request does not state never matches; a value compares as JSON, so 1 is not true."""
        request = {"house": {"heating": {"type_of_system": "air_source_heat_pump"}},
                   "measures": [{"id": "hot_water_system", "options": {"type_of_system": "outdoor_air_heat_pump_water_heater"}}]}
        on_heat_pump = [{"path": "house.heating.type_of_system", "in": ["air_source_heat_pump", "hybrid_heat_pump"]}]
        option = [{"path": "measures[id=hot_water_system].options.type_of_system", "in": ["outdoor_air_heat_pump_water_heater"]}]

        assert Conditions.holds(on_heat_pump, request)
        assert Conditions.holds(on_heat_pump + option, request)
        assert not Conditions.holds([{"path": "house.hot_water.supply", "in": ["separate_heat_pump"]}], request)
        assert not Conditions.holds([{"path": "house.heating.cooking_range", "in": [1]}],
                                    {"house": {"heating": {"cooking_range": True}}})

    @pytest.mark.base
    def test_a_term_the_schema_cannot_spell_stops_the_build(self) -> None:
        """A removal or an applicant answer is no term; a condition that needed one would announce too much."""
        with pytest.raises(ValueError, match="cannot state"):
            Conditions.terms({"house.building.facade.u_value_in_watt_per_m2_per_kelvin": None,
                              "measures[id=external_insulation].options.thickness_in_mm": 100},
                             "measures[id=external_insulation", "pair:x")
        with pytest.raises(ValueError, match="no other change"):
            Conditions.terms({"house.heating.flow_temperature_in_celsius": 40},
                             "house.heating.flow_temperature_in_celsius", "pair:x")

    @pytest.mark.renovisor_probes
    def test_two_builds_of_one_state_are_byte_identical(
        self, document: CapabilityDocument, independent_capability_document: CapabilityDocument, tmp_path: Path
    ) -> None:
        """The backend hashes the file for a strong, immutable ETag; a clock in it would break that (H18)."""
        second = independent_capability_document
        assert second is not document
        first_path = tmp_path / "first.json"
        second_path = tmp_path / "second.json"

        assert document.write(first_path) == 0
        assert second.write(second_path) == 0
        assert first_path.read_bytes() == second_path.read_bytes()
        assert "generated_at" not in document.body["translator"]
        assert first_path.read_text(encoding="utf-8").endswith("\n")


class TestTheRunner:
    """Every probe goes through validate, apply and translate, and nothing else."""

    @pytest.mark.renovisor_probes
    def test_a_probe_of_added_insulation_is_refused_by_the_semantic_check_alone(
        self, document: CapabilityDocument
    ) -> None:
        """Owner decision of 2026-09-26: the schema admits the layer, only ``apply`` may write one."""
        layers = [
            result for result in document.results if ".added_insulation." in str(result.probe.subject)
        ]

        assert len(layers) == 3 * 26
        for result in layers:
            assert result.refused == ("added_insulation.not_allowed",), result.probe.name

    @pytest.mark.base
    def test_a_refused_probe_is_a_result_rather_than_an_exception(self) -> None:
        """``ES`` has no TABULA typology; that is a refusal the document records, not a crash."""
        probe = Probe(name="field:location.country=ES", kind=ProbeKind.FIELD)
        probe = Probe(
            name=probe.name, kind=ProbeKind.FIELD, location={"country": "ES"}, subject="location.country"
        )

        results = ProbeRunner().run([probe])

        assert results[0].refused == ("location.country.unsupported",)

    @pytest.mark.renovisor_probes
    def test_the_solid_fuel_probe_is_refused_by_name(self, document: CapabilityDocument) -> None:
        """The value is probed, refused, and so left out of the field's values (renovisorissues #76)."""
        [result] = [
            result
            for result in document.results
            if result.probe.name == "field:heating.type_of_system=solid_fuel_heating"
        ]

        assert result.refused == ("heating.type_of_system.unsupported",)


class TestANoteFollowsTheStatusItExplains:
    """The step 8 addendum A: an entry is explained by the probe that set its status.

    The defect this pins: ``house.solar_thermal_system.supplies`` was published as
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
        path = "house.example.field"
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
        path = "house.example.field"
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
        supplies = fields["house.solar_thermal_system.supplies"]

        assert supplies["status"] == ReportStatus.NOT_IMPLEMENTED_YET.value
        assert "modelled as dhw_only" in supplies["note"]
        assert supplies["substitution"] is True

    @pytest.mark.renovisor_probes
    def test_the_two_unimplemented_hot_water_supplies_are_both_named(
        self, document: CapabilityDocument
    ) -> None:
        """Two probes tie at the worst status with different sentences, so both are carried."""
        fields = {entry["path"]: entry for entry in document.body["fields"]}
        supply = fields["house.hot_water.supply"]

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


#: The keywords the request schema bounds or enumerates a leaf with.
BOUND_KEYWORDS = ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "enum")


def _shape(path: str) -> Optional[FieldShape]:
    """Return what the probe set varies one request path as, or ``None`` when it does not vary it."""
    return ProbeSet.field_shapes().get(path)


def _published(document: CapabilityDocument) -> List[str]:
    """Return the varied request paths some probe of the document's run translated, cost lines aside.

    Those are the paths the document has to carry an entry for: a leaf all of whose probes the
    request's checks refused (``added_insulation``) never reached a mapping report.
    """
    translated = {
        str(result.probe.subject) for result in document.results
        if result.probe.kind is ProbeKind.FIELD and not result.refused
    }
    return [
        path for path in ProbeSet.varied_fields()
        if path in translated and not path.startswith(Aggregation.PACKAGE_PREFIX)
    ]


def _request_schema_leaf(path: str) -> Optional[Dict[str, Any]]:
    """Return what the request schema declares about one dotted path, over refs and alternatives.

    Deliberately a second, smaller walk than the translator's own
    :class:`hisim.renovisor.capabilities.RequestSchemaBounds`, so the test does not grade the
    production walker with itself. Every reference in the vendored schema is ``#/$defs/<name>``.
    ``None`` when the schema has no such path: the document also lists fields the translator
    derives (``house.heating.installation_year``) that a request cannot carry.
    """
    schema = ContractFiles.request_schema()
    if path.startswith("measures["):
        # A cost leaf, ``measures[id=<id>].cost.<name>``: the same leaf of every package entry.
        path = f"measures.{path.split('].', 1)[1]}"

    def expand(node: Mapping[str, Any]) -> Iterator[Mapping[str, Any]]:
        yield node
        if "$ref" in node:
            prefix, name = str(node["$ref"]).rsplit("/", 1)
            assert prefix == "#/$defs", node["$ref"]
            yield from expand(schema["$defs"][name])
        for keyword in ("oneOf", "anyOf", "allOf"):
            for alternative in node.get(keyword, []):
                yield from expand(alternative)
        if isinstance(node.get("items"), Mapping):
            yield from expand(node["items"])

    node: Mapping[str, Any] = schema
    for part in path.split("."):
        child = next(
            (candidate["properties"][part] for candidate in expand(node) if part in candidate.get("properties", {})),
            None,
        )
        if child is None:
            return None
        node = child
    return {key: value for candidate in expand(node) for key, value in candidate.items() if key in BOUND_KEYWORDS}


class TestNumericOptions:
    """A numeric option publishes bounds only where the request schema bounds its field inclusively."""

    #: ``measure_id.option`` -> the request field the option writes, for the options whose field the
    #: request schema declares (the array's own figures moved into ``arrays`` with contract 12da9bb).
    OPTION_FIELDS: ClassVar[Dict[str, str]] = {
        "battery_system.capacity_in_kwh": "house.battery.custom_battery_capacity_generic_in_kilowatt_hour",
        "battery_system.power_in_watt": "house.battery.power_in_watt",
    }

    @pytest.mark.base
    def test_every_free_numeric_option_has_two_probe_points(self) -> None:
        """A numeric option the catalogue adds without points fails here by name, not in a probe."""
        for measure_id in CatalogueTable.ids():
            for option in CatalogueTable.options_of(measure_id):
                if option.values is None and option.value_type in (ValueType.INTEGER, ValueType.NUMBER):
                    (low, high), _published = ProbeSet.option_points(measure_id, option.name)
                    assert low < high, (measure_id, option.name)

    @pytest.mark.base
    def test_an_option_with_a_schema_field_is_probed_inside_it_and_publishes_only_inclusive_bounds(self) -> None:
        """Published bounds are the schema's own; an exclusive or missing bound makes them private points."""
        for qualified, path in self.OPTION_FIELDS.items():
            measure_id, name = qualified.split(".")
            (low, high), published = ProbeSet.option_points(measure_id, name)
            declared = _request_schema_leaf(path)
            assert declared is not None, path
            for point in (low, high):
                assert point >= declared.get("minimum", point), (qualified, point)
                assert point <= declared.get("maximum", point), (qualified, point)
                assert point > declared.get("exclusiveMinimum", point - 1), (qualified, point)
            inclusive = "minimum" in declared and "maximum" in declared
            assert published == inclusive, qualified
            if published:
                assert (low, high) == (declared["minimum"], declared["maximum"]), qualified

    @pytest.mark.renovisor_probes
    def test_a_private_probe_point_never_reaches_the_document(self, document: CapabilityDocument) -> None:
        """The battery's two numbers and the array's power and shading publish no minimum or maximum."""
        measures = {entry["measure_id"]: entry for entry in document.body["measures"]}
        for qualified in ProbeSet.OPTION_PROBE_POINTS:
            measure_id, name = qualified.split(".")
            option = next(entry for entry in measures[measure_id]["options"] if entry["name"] == name)
            assert "minimum" not in option and "maximum" not in option, qualified


class TestNumericFields:
    """A numeric field publishes the request schema's bounds, never its probe points (PR #807)."""

    @pytest.mark.renovisor_probes
    def test_a_numeric_field_publishes_exactly_the_schemas_bounds(self, document: CapabilityDocument) -> None:
        """Each of the four bound keywords the schema declares, under its own name; nothing invented, no ``values``."""
        fields = {entry["path"]: entry for entry in document.body["fields"]}
        numeric = [path for path in _published(document) if _shape(path) is FieldShape.NUMERIC]
        assert {f"{ProbeSet.HOUSE_PREFIX}{path}" for path in ProbeSet.FIELD_PROBE_POINTS} <= set(numeric)
        for path in numeric:
            entry, declared = fields[path], _request_schema_leaf(path)
            assert declared is not None, path
            assert "values" not in entry, path
            assert "enum" not in declared, path
            if path in RequestSchemaBounds.SEMANTIC_RANGES:
                continue
            for key in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"):
                if key in declared:
                    assert entry[key] == declared[key], (path, key)
                else:
                    assert key not in entry, (path, key)

    @pytest.mark.renovisor_probes
    def test_the_exclusive_bounds_of_the_request_schema_are_published(self, document: CapabilityDocument) -> None:
        """hisim-9h7t: roof U-value, SCOP, collector area and the two device powers are > 0 or > 1."""
        fields = {entry["path"]: entry for entry in document.body["fields"]}

        assert fields["house.building.roof.u_value_in_watt_per_m2_per_kelvin"]["exclusiveMinimum"] == 0
        assert fields["house.heating.heatpump_scop_en14825_w35"]["exclusiveMinimum"] == 1
        assert fields["house.solar_thermal_system.area_m2"]["exclusiveMinimum"] == 0
        assert fields["house.pv_system.power_in_watt"]["exclusiveMinimum"] == 0
        assert fields["house.pv_system.power_in_watt"]["maximum"] == 100000
        assert fields["house.battery.power_in_watt"]["exclusiveMinimum"] == 0
        assert "minimum" not in fields["house.battery.power_in_watt"]

    @pytest.mark.renovisor_probes
    def test_only_a_probed_numeric_field_carries_bounds(self, document: CapabilityDocument) -> None:
        """A bound on any other entry would be one nobody derived from the schema."""
        numeric = {path for path, shape in ProbeSet.field_shapes().items() if shape is FieldShape.NUMERIC}
        for entry in document.body["fields"]:
            if set(entry) & {"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"}:
                assert entry["path"] in numeric, entry["path"]

    @pytest.mark.renovisor_probes
    def test_an_enum_declared_field_publishes_the_schemas_enum(self, document: CapabilityDocument) -> None:
        """The three ``electric_vehicles`` fields are enums, not ranges, and read as such."""
        fields = {entry["path"]: entry for entry in document.body["fields"]}
        for path in ProbeSet.FIELD_VALUES:
            full = f"{ProbeSet.HOUSE_PREFIX}{path}"
            declared = _request_schema_leaf(full)
            assert declared is not None, path
            if "enum" not in declared:
                continue  # a boolean, which lists (True, False) without the schema enumerating them
            refused = {generator.value for generator in SemanticChecks.UNSUPPORTED_GENERATORS}
            expected = [value for value in declared["enum"] if path != "heating.type_of_system" or value not in refused]
            assert [value["value"] for value in fields[full]["values"]] == expected, path
            assert "minimum" not in fields[full] and "maximum" not in fields[full], path

    @pytest.mark.renovisor_probes
    def test_every_enum_declared_inventory_field_is_probed_per_value(self, document: CapabilityDocument) -> None:
        """An inventory enum the document lists without ``values`` would hide which values run."""
        for entry in document.body["fields"]:
            path = entry["path"]
            declared = _request_schema_leaf(path)
            if declared is not None and "enum" in declared:
                assert _shape(path) is FieldShape.ENUMERATED, path
                accepted = [value["value"] for value in entry["values"]]
                assert accepted == [value for value in declared["enum"] if value in accepted], path

    @pytest.mark.renovisor_probes
    def test_a_country_without_a_typology_is_left_out_of_the_countrys_values(
        self, document: CapabilityDocument
    ) -> None:
        """``ES`` is refused (``location.country.unsupported``), so the document lists the two that run."""
        fields = {entry["path"]: entry for entry in document.body["fields"]}

        assert [value["value"] for value in fields["location.country"]["values"]] == ["IE", "NL"]

    @pytest.mark.renovisor_probes
    def test_a_free_text_field_publishes_neither_values_nor_bounds(self, document: CapabilityDocument) -> None:
        """The TABULA override is a string: its probe counts towards the field's status and nothing else."""
        entry = {entry["path"]: entry for entry in document.body["fields"]}["house.building.tabula_building_code"]

        assert entry["status"] == ReportStatus.USED.value
        assert not set(entry) & {"values", "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"}

    @pytest.mark.renovisor_probes
    def test_every_varied_leaf_some_probe_translated_is_in_the_document(self, document: CapabilityDocument) -> None:
        """Only a leaf whose every probe was refused (``added_insulation``) is absent; a cost line never shows."""
        fields = {entry["path"] for entry in document.body["fields"]}

        assert set(_published(document)) <= fields
        assert not {path for path in fields if path.startswith(Aggregation.PACKAGE_PREFIX)}

    @pytest.mark.base
    def test_every_probe_point_lies_inside_the_schema(self) -> None:
        """A probe the schema refuses would report a refusal rather than a capability."""
        numeric = [path for path, shape in ProbeSet.field_shapes().items() if shape is FieldShape.NUMERIC]
        for path in numeric:
            points = ProbeSet.varied_fields()[path]
            declared = _request_schema_leaf(path)
            assert declared is not None, path
            for point in points:
                assert point >= declared.get("minimum", point), (path, point)
                assert point <= declared.get("maximum", point), (path, point)
                assert point > declared.get("exclusiveMinimum", point - 1), (path, point)
                assert point < declared.get("exclusiveMaximum", point + 1), (path, point)

    @pytest.mark.base
    def test_the_walker_reads_through_references_and_nullable_alternatives(self) -> None:
        """A bound behind ``$ref`` and a nullable ``oneOf`` is found; an exclusive one keeps its own keyword."""
        schema = {
            "properties": {"house": {"$ref": "#/$defs/house"}},
            "$defs": {
                "house": {"properties": {"block": {"oneOf": [{"type": "null"}, {"$ref": "#/$defs/block"}]}}},
                "block": {
                    "properties": {
                        "closed": {"oneOf": [{"type": "null"}, {"type": "number", "minimum": 2, "maximum": 9}]},
                        "open": {"type": "number", "exclusiveMinimum": 0},
                    }
                },
            },
        }

        assert RequestSchemaBounds.of("house.block.closed", schema) == {"minimum": 2, "maximum": 9}
        assert RequestSchemaBounds.of("house.block.open", schema) == {"exclusiveMinimum": 0}
        with pytest.raises(KeyError):
            RequestSchemaBounds.of("house.block.missing", schema)

    @pytest.mark.base
    def test_a_path_is_either_enumerated_or_numeric(self) -> None:
        """The two tables are disjoint, so neither silently shadows the other in the probe set."""
        assert not set(ProbeSet.FIELD_VALUES) & set(ProbeSet.FIELD_PROBE_POINTS)
        shapes = ProbeSet.field_shapes()
        for path in ProbeSet.FIELD_VALUES:
            assert shapes[f"{ProbeSet.HOUSE_PREFIX}{path}"] is FieldShape.ENUMERATED, path
        for path in ProbeSet.FIELD_PROBE_POINTS:
            assert shapes[f"{ProbeSet.HOUSE_PREFIX}{path}"] is FieldShape.NUMERIC, path

    @pytest.mark.renovisor_probes
    def test_the_conditioned_floor_area_publishes_the_range_hisim_simulates(
        self, document: CapabilityDocument
    ) -> None:
        """The semantic check's 20-1000 m² replaces the schema's open ``> 0`` (renovisorissues #75).

        The living area is only checked against the conditioned area, so it publishes the schema's
        own ``exclusiveMinimum: 0`` and nothing else.
        """
        fields = {entry["path"]: entry for entry in document.body["fields"]}
        low, high = SemanticChecks.FLOOR_AREA_RANGE

        assert (low, high) == (20, 1000)
        conditioned = fields[f"house.building.{SemanticChecks.FLOOR_AREA_KEY}"]
        assert (conditioned["minimum"], conditioned["maximum"]) == (low, high)
        assert "exclusiveMinimum" not in conditioned and "exclusiveMaximum" not in conditioned
        living = fields[f"house.building.{SemanticChecks.LIVING_AREA_KEY}"]
        assert living["exclusiveMinimum"] == 0
        assert "minimum" not in living and "maximum" not in living and "exclusiveMaximum" not in living

    @pytest.mark.base
    @pytest.mark.parametrize("path", sorted(RequestSchemaBounds.SEMANTIC_RANGES))
    def test_every_semantic_range_lies_within_the_schemas_bounds(self, path: str) -> None:
        """A published range replaces the schema's, so it must not reach past it.

        Were the schema to tighten a bound below a semantic range, the document would publish a
        value the schema refuses; this fails the build instead. An exclusive end must lie strictly
        inside, an inclusive one may meet it.
        """
        low, high = RequestSchemaBounds.SEMANTIC_RANGES[path]
        declared = RequestSchemaBounds.of(path)

        assert low <= high, path
        if "minimum" in declared:
            assert low >= declared["minimum"], path
        if "exclusiveMinimum" in declared:
            assert low > declared["exclusiveMinimum"], path
        if "maximum" in declared:
            assert high <= declared["maximum"], path
        if "exclusiveMaximum" in declared:
            assert high < declared["exclusiveMaximum"], path

    @pytest.mark.renovisor_probes
    def test_an_enumerated_field_keeps_one_entry_per_value(self, document: CapabilityDocument) -> None:
        """Enumerations, booleans and the glazing-pane counts still list their values.

        A value the request validation refuses is left out, as a refused country is: the frontend
        reads its absence as "not offered". Today that is solid fuel (renovisorissues #76).
        """
        fields = {entry["path"]: entry for entry in document.body["fields"]}
        refused = {("heating.type_of_system", generator.value) for generator in SemanticChecks.UNSUPPORTED_GENERATORS}
        for path, values in ProbeSet.FIELD_VALUES.items():
            entry = fields[f"{ProbeSet.HOUSE_PREFIX}{path}"]
            expected = [value for value in values if (path, value) not in refused]
            assert [value["value"] for value in entry["values"]] == expected, path
            assert "minimum" not in entry, path
