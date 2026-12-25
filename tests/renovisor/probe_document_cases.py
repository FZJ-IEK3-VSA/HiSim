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

from typing import Any, Dict, List, Set, Tuple

import copy
import json
import pytest

from hisim.renovisor.apply import MeasureRegistry
from hisim.renovisor.capabilities import (
    Aggregation,
    CapabilityDocument,
    Conditions,
    MeasureStatus,
    NoteAggregation,
    Probe,
    ProbeKind,
    ProbeResult,
    ProbeSet,
    unlisted_lines,
)
from hisim.renovisor.costs import CostField
from hisim.renovisor.economics_only import EconomicsOnly
from hisim.renovisor.kpis import KpiField
from hisim.renovisor.request import (
    CatalogueTable,
    ProblemCode,
    SemanticChecks,
)
from hisim.renovisor.vocabulary import Provenance, ReportStatus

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


class TestTheListIsHonestInBothDirectionsProbes:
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

    @pytest.mark.renovisor_probes
    def test_no_probe_ends_in_a_translator_error(self, document: CapabilityDocument) -> None:
        """A probe that raised would have failed the build already; this says what that proves."""
        assert len(document.results) == document.body["translator"]["probes"]

    @pytest.mark.renovisor_probes
    def test_an_excepted_value_is_not_noted(self, document: CapabilityDocument) -> None:
        """A statement the list does not carry must not carry its sentence.

        Hot water from the space-heating cylinder is what every twin simulates and selects nothing, so it is
        approximated with its own sentence and no substitution, while an electric storage water heater is on the list.
        """
        fields = {entry["path"]: entry for entry in document.body["fields"]}
        statement = fields["home_inventory.already_performed_measures.hot_water_system.type_of_system"]
        natural = next(value for value in statement["values"] if value["value"] == "from_space_heating_cylinder")
        listed = next(value for value in statement["values"] if value["value"] == "electric_storage_water_heater")

        assert natural["status"] == ReportStatus.APPROXIMATED.value
        assert natural["substitution"] is False
        assert "selects nothing" in natural["note"]
        assert listed["status"] == ReportStatus.NOT_IMPLEMENTED_YET.value
        assert listed["note"] not in natural["note"]


class TestTheDocumentProbes:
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
        """Since schema version 2 a list of records is an option value: the PV faces and the cooling points are used, the heating points listed."""
        measures = {entry["measure_id"]: entry for entry in document.body["measures"]}
        faces = next(option for option in measures["photovoltaic_system"]["options"] if option["name"] == "faces")

        assert faces == {"name": "faces", "status": ReportStatus.USED.value, "access_level": "basic", "required": True}
        for name, status, note in (
            ("cooling_rating_points", ReportStatus.USED, EconomicsOnly.PRICED_BY_NOTE),
            ("heating_rating_points", ReportStatus.NOT_IMPLEMENTED_YET, "Not simulated; the price is per kW of cooling."),
        ):
            option = next(option for option in measures["air_conditioners"]["options"] if option["name"] == name)
            assert option == {"name": name, "status": status.value, "access_level": "advanced", "required": False, "note": note}, name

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
        # T_dd, district heating follows the heating curve and direct electric heating has no water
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
                "electric_heating", "electric_storage_heater",
            )
        ]
        assert all("rated at T_dd" in item["note"] for item in flow["conditions"][:3])
        assert "heating curve" in flow["conditions"][3]["note"]
        assert all("no water circuit" in item["note"] for item in flow["conditions"][4:])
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
        # Direct electric heating and a storage heater have no water circuit, so the emitter such a house still states is not used.
        storage_heater = [{"path": "home_inventory.already_performed_measures.heating_system.type_of_system", "in": ["electric_storage_heater"]}]
        emitters = {item["value"]: item for item in fields["home_inventory.already_performed_measures.heat_distribution_system.type_of_system"]["values"]}
        for emitter in ("surface_heating", "low_temperature_radiator", "conventional_radiator"):
            assert emitters[emitter]["conditions"] == [
                {"when": when, "status": "not_implemented_yet", "note": "The emitter is not used because direct electric heating has no water circuit."}
                for when in (electric, storage_heater)
            ]
        # The building's emitters stated as {} are not used either.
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
        # (the field's value and the option's value) and the three wet emitters beside electric heating,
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
        assert len(found) == 16 + 2 * (15 + 2) + building + plan + 1 + 2 + 4 * 2 + 2 * 2 == 213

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


class TestTheRunnerProbes:
    """Every probe goes through validate, apply and translate, and nothing else."""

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


class TestANoteFollowsTheStatusItExplainsProbes:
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


class TestTheResultsSectionProbes:
    """The step 8 addendum B: what the caller gets back, beside what the translator accepts."""

    @pytest.mark.renovisor_probes
    def test_every_payload_field_has_an_entry(self, document: CapabilityDocument) -> None:
        """Generated from the tables the payload is built from, so it cannot miss one."""
        results = document.body["results"]
        kpis = {entry["field"] for entry in results["kpis"]}
        costs = {entry["field"] for entry in results["costs"]}

        assert kpis == {f"kpis.{field.value}" for field in KpiField}
        assert {f"costs.{field.value}" for field in CostField} <= costs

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
