"""`input_values`, `input_sources` and `value_inputs` of `economics_result.json` (renovisorissues #145).

Every figure of the document lists the ledger records it was computed from, so a reader can open it and see its
inputs. The checks here are the ones the frontend cannot make: every id is a record of `cost_provenance.json`, every
input and source is cited, every band has a list, an empty list stands only beside a zero, and the lists of a split
add up to the list of its total. The plan is the synthetic one of `tests/economics/synthetic_stages.py`, financed by a
soft loan and granted support, so loans and subsidy rows have lists too.
"""

from dataclasses import replace
from datetime import date
from typing import Any, ClassVar, Dict, List

import jsonschema
import pytest

from hisim.contracts.evidence_vocabulary import EvidenceAuthor, HumanCheck
from hisim.contracts.provenance import ParameterOrigin, ParameterProvenance
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.financing import FinancingPlan
from hisim.economics.parameters import EconomicParameters
from hisim.economics.perspectives import InstallationContext, Perspective, SubsidyMode
from hisim.economics.provenance import ProvenanceLedger, ResolvedSource
from hisim.economics.staged import StagedEvaluator
from hisim.economics.staged_document import StagedDocument
from hisim.economics.staged_inputs import PlanAttribution, StagedInputs
from hisim.economics.timeline import CashFlowEntry, CostCategory
from tests.economics.synthetic_stages import SyntheticPlan, baseline_stage, envelope_stage, grant_and_soft_loan_catalog, heat_pump_stage, write_database

pytestmark = pytest.mark.base


class Plan:
    """The synthetic plan: baseline, envelope in year 0, heat pump in year 4, granted and financed."""

    MEASURE_IDS: ClassVar = {SyntheticPlan.ENVELOPE_SUBJECT: "external_insulation", SyntheticPlan.HEAT_PUMP_SUBJECT: "heating_system"}
    PERSPECTIVE = Perspective(
        id="brownfield_net_soft_loan",
        installation_context=InstallationContext.BROWNFIELD,
        subsidy_mode=SubsidyMode.full(),
        financing=FinancingPlan(term_in_years=20, subsidized_by_scheme_id=SyntheticPlan.SOFT_LOAN_SCHEME),
    )
    PARAMETERS = EconomicParameters(
        observation_period_in_years=SyntheticPlan.HORIZON,
        interest_rate=SyntheticPlan.INTEREST_RATE,
        country=SyntheticPlan.COUNTRY,
        price_basis_year=SyntheticPlan.YEAR,
        co2_price_scenario="none",
        apply_subsidies=True,
    )


@pytest.fixture(name="result", scope="module")
def fixture_result(tmp_path_factory):
    """The evaluated plan."""
    database = write_database(str(tmp_path_factory.mktemp("inputs_cost_database")))
    stages = [baseline_stage(), envelope_stage(0), heat_pump_stage(4)]
    catalog = grant_and_soft_loan_catalog(0.3, repayment_grant_rate=0.2)
    return StagedEvaluator(database).evaluate(stages, Plan.PARAMETERS, Plan.PERSPECTIVE, catalog)


@pytest.fixture(name="document", scope="module")
def fixture_document(result, tmp_path_factory) -> Dict[str, Any]:
    """The document as written, so the schema has checked it."""
    path = tmp_path_factory.mktemp("inputs_document") / StagedDocument.FILE_NAME
    written: Dict[str, Any] = StagedDocument(result, Plan.PARAMETERS, Plan.PERSPECTIVE, measure_ids=Plan.MEASURE_IDS).write(path)
    return written


def _entry(year: int, category: CostCategory, *ids: int, subject: str = "HeatPump") -> CashFlowEntry:
    """A cash flow citing the given records."""
    return CashFlowEntry(year=year, amount_in_euro=UncertainValue.exact(1.0), category=category, subject=subject, provenance_ids=ids)


def _pointed(stage: Any) -> ParameterProvenance:
    """A request value with a pointer and the given stage."""
    return ParameterProvenance(
        parameter="WallInsulation.investment_cost_override_in_euro", value=9000.0, origin=ParameterOrigin.REQUEST, unit="EUR",
        source_text="the request", request_pointer="/package/measures/0/options/cost", request_stage=stage,
    )


class TestTheSections:
    """The document carries the three keys last, and they hold together."""

    def test_the_keys_come_last_and_the_version_is_15(self, document):
        """Only keys are added; the version says so."""
        assert list(document)[-3:] == list(StagedInputs.KEYS) and document["schema_version"] == 15

    def test_every_id_is_a_record_of_the_ledger(self, document, result):
        """An input's id is its record's index in `cost_provenance.json`, with the same parameter and value."""
        records = result.ledger.to_json()["records"]
        for entry in document["input_values"]:
            assert (records[entry["id"]]["parameter"], records[entry["id"]]["value"]) == (entry["parameter"], entry["value"])

    def test_every_input_and_every_source_is_cited(self, document):
        """The inputs are exactly the ids the lists cite, the sources exactly those the inputs cite."""
        cited = {record_id for ids in document["value_inputs"].values() for record_id in ids}
        assert cited == {entry["id"] for entry in document["input_values"]}
        assert [entry["id"] for entry in document["input_values"]] == sorted(cited)
        assert {source["id"] for source in document["input_sources"]} == {
            source_id for entry in document["input_values"] for source_id in entry["source_ids"]
        }
        assert all(ids == sorted(set(ids)) for ids in document["value_inputs"].values())

    def test_every_input_is_named(self, document):
        """No label is the parameter itself."""
        assert all(entry["label"] and entry["label"] != entry["parameter"] for entry in document["input_values"])

    def test_every_band_has_a_list_and_an_empty_one_stands_beside_a_zero(self, document):
        """An empty list says nothing was booked, so its figure is zero."""
        for key in ("reference", "plan", "comparison"):
            for pointer in StagedInputs.band_pointers(document[key], f"/{key}"):
                listing = StagedInputs.listing_pointer(document["value_inputs"], pointer)
                assert listing is not None, pointer
                if not document["value_inputs"][listing]:
                    band = StagedInputs.resolved(document, pointer)
                    assert all(value in (None, 0.0) for value in band.values()), pointer

    def test_the_rows_of_a_split_add_up_to_the_list_of_its_total(self, document):
        """Every input of a subject's net present value is one of the total's, and the total has no other."""
        lists = document["value_inputs"]
        for name in ("reference", "plan"):
            rows = {record_id for index in range(len(document[name]["by_subject"])) for record_id in lists[f"/{name}/by_subject/{index}/npv_in_euro"]}
            assert rows == set(lists[f"/{name}/totals/npv_in_euro"])

    def test_the_loans_and_the_grants_have_lists(self, document):
        """The financed plan's loan and its awarded grant cite records."""
        assert document["plan"]["financing"] is not None
        assert all(document["value_inputs"][f"/plan/financing/loans/{index}"] for index in range(len(document["plan"]["financing"]["loans"])))
        awarded = [index for index, row in enumerate(document["plan"]["subsidies"]) if row["status"] == "awarded"]
        assert awarded and all(document["value_inputs"][f"/plan/subsidies/{index}"] for index in awarded)

    def test_the_levelized_cost_of_heat_lists_its_heat_costs_and_its_heat(self, document, result):
        """Its records are those of the heating devices and of the electricity, never those only the facade cites.

        A payer who bears no heat costs is stated 0 euro per kWh; that figure still lists the heat and the interest rate.
        """
        pointer = "/plan/totals/levelized_cost_of_heat_in_euro_per_kwh"
        plan = result.plan
        cited = {
            subject: {record_id for entry in plan.scoped_timeline().entries if entry.subject == subject for record_id in entry.provenance_ids}
            for subject in (SyntheticPlan.BOILER_SUBJECT, SyntheticPlan.HEAT_PUMP_SUBJECT, SyntheticPlan.ENVELOPE_SUBJECT, "ELECTRICITY")
        }
        listed = set(document["value_inputs"][pointer])
        heat = set(plan.delivered_heat_provenance_ids)
        assert heat and cited["ELECTRICITY"]
        assert cited[SyntheticPlan.BOILER_SUBJECT] | cited[SyntheticPlan.HEAT_PUMP_SUBJECT] | cited["ELECTRICITY"] | heat <= listed
        only_the_facade = cited[SyntheticPlan.ENVELOPE_SUBJECT] - cited[SyntheticPlan.BOILER_SUBJECT] - cited[SyntheticPlan.HEAT_PUMP_SUBJECT] - cited["ELECTRICITY"]
        assert only_the_facade and not only_the_facade & listed

        unmarked = replace(plan.timeline, entries=[replace(entry, heat_cost_share=0.0) for entry in plan.timeline.entries])
        without_costs = StagedInputs(replace(result, plan=replace(plan, timeline=unmarked)), Plan.MEASURE_IDS).sections(document)["value_inputs"][pointer]
        assert heat < set(without_costs) < listed

    def test_a_null_figure_has_no_pointer(self, document, result):
        """A figure withheld over an unknown price lists no inputs."""
        withheld = {**document, "plan": {**document["plan"], "totals": {**document["plan"]["totals"], "npv_in_euro": None}}}
        sections = StagedInputs(result, Plan.MEASURE_IDS).sections(withheld)
        assert "/plan/totals/npv_in_euro" not in sections["value_inputs"]
        assert "/plan/totals/equivalent_annual_cost_in_euro" in sections["value_inputs"]

    def test_an_unknown_difference_is_refused(self, document, result):
        """A comparison key without a rule fails the document rather than going unlisted."""
        with pytest.raises(ValueError, match="has no rule"):
            StagedInputs(result, Plan.MEASURE_IDS).sections({**document, "comparison": {**document["comparison"], "new_delta": None}})

    def test_a_plan_without_a_ledger_is_refused(self, result):
        """A result assembled by hand cannot list inputs."""
        without = replace(result, plan=replace(result.plan, ledger=None))
        with pytest.raises(ValueError, match="no provenance ledger"):
            StagedInputs(without, {})


class TestTheSchema:
    """The schema refuses a document that drops a section or breaks the pointer rule."""

    @pytest.mark.parametrize("key", StagedInputs.KEYS)
    def test_each_section_is_required(self, document, key):
        """A version-14 document without one of the three keys is refused."""
        with pytest.raises(jsonschema.ValidationError):
            StagedDocument.validate({name: value for name, value in document.items() if name != key})

    def test_a_pointer_without_its_stage_is_refused(self, document):
        """`request_stage` is null exactly when `request_pointer` is."""
        entry = {**StagedInputs.input_entry(0, _pointed(1), "Wall insulation, stated price"), "request_stage": None}
        with pytest.raises(jsonschema.ValidationError):
            StagedDocument.validate({**document, "input_values": [entry]})

    def test_a_pointer_beside_another_origin_is_refused(self, document):
        """Only a request value points into the request."""
        entry = StagedInputs.input_entry(0, _pointed(1), "Wall insulation, stated price")
        with pytest.raises(jsonschema.ValidationError):
            StagedDocument.validate({**document, "input_values": [{**entry, "origin": "CONFIG_OVERRIDE"}]})


class TestTheEntries:
    """One input and one source, in the agreed key order."""

    def test_an_input_copies_its_record_with_id_and_label(self):
        """Seventeen keys; `data_file` is left out."""
        entry = StagedInputs.input_entry(7, _pointed(1), "Wall insulation, stated price")
        assert list(entry) == ["id", "parameter", "label", *StagedInputs.RECORD_KEYS]
        assert (entry["id"], entry["request_pointer"], entry["request_stage"], entry["checked"]) == (7, "/package/measures/0/options/cost", 1, None)

    def test_a_pointer_without_a_stage_fails(self):
        """In a staged plan every pointer names the stage whose request it points into."""
        with pytest.raises(ValueError, match="names no stage"):
            StagedInputs.assert_pointer_names_stage(7, _pointed(None))

    def test_a_pointer_with_its_stage_and_a_value_without_a_pointer_pass(self):
        """Stage 0 is a stage, and a value no request states needs none."""
        StagedInputs.assert_pointer_names_stage(7, _pointed(0))
        StagedInputs.assert_pointer_names_stage(7, replace(_pointed(None), request_pointer=None))

    def test_a_document_checks_the_stage_of_its_inputs(self, result):
        """A plan whose ledger lost the stage of a pointed input is refused; without the check the document would not say which request to open."""
        ledger = ProvenanceLedger()
        cited = {record_id for entry in result.plan.timeline.entries for record_id in entry.provenance_ids}
        for index, record in enumerate(result.ledger.records):
            ledger.record(_pointed(None) if index == min(cited) else record)
        without = replace(result, plan=replace(result.plan, ledger=ledger))
        document = StagedDocument(result, Plan.PARAMETERS, Plan.PERSPECTIVE, measure_ids=Plan.MEASURE_IDS).to_json()
        with pytest.raises(ValueError, match="names no stage"):
            StagedInputs(without, Plan.MEASURE_IDS).sections(document)

    def test_a_check_is_written_as_signed(self):
        """The `checked` block of an AI value a person checked."""
        record = ParameterProvenance(
            parameter="devices_XX.HEAT_PUMP@2026.service_life_in_years", value=20.0, origin=ParameterOrigin.DATABASE_ENTRY, unit="a",
            source_ids=("src",), author=EvidenceAuthor.AI_CHECKED_BY_HUMAN,
            checked=HumanCheck(checked_by="A. Person", checked_on=date(2027, 1, 15), what_was_checked="the table"),
        )
        assert StagedInputs.input_entry(1, record, "Heat pump, service life")["checked"] == {"by": "A. Person", "on": "2027-01-15", "what": "the table"}

    def test_a_source_is_written_with_its_author_and_no_excerpts(self):
        """`excerpts` is empty and `field_data` null until HiSim records either."""
        source = ResolvedSource(
            source_id="src", citation="A survey", url=None, publication_year=2025, retrieved="2026-01-01", kind="MARKET_SURVEY", author=EvidenceAuthor.HUMAN
        )
        written = StagedInputs.source_entry(source)
        assert (written["id"], written["author"], written["excerpts"], written["field_data"]) == ("src", "human", [], None)

    def test_a_source_without_its_author_fails(self):
        """Every registry entry names who entered it."""
        source = ResolvedSource(source_id="src", citation="A survey", url=None, publication_year=2025, retrieved="2026-01-01", kind="MARKET_SURVEY")
        with pytest.raises(ValueError, match="names no author"):
            StagedInputs.source_entry(source)


class TestThePointers:
    """The pointer helpers, RFC 6901."""

    def test_ids_of_unites_the_entries_ids_and_more(self):
        """Ascending and unique."""
        entries = [_entry(0, CostCategory.INVESTMENT, 3, 1), _entry(1, CostCategory.MAINTENANCE, 1, 7)]
        assert StagedInputs.ids_of(entries, (2,), ()) == [1, 2, 3, 7]
        assert StagedInputs.ids_of(()) == []

    @pytest.mark.parametrize("token, escaped", [("Investment & financing", "Investment & financing"), ("a/b", "a~1b"), ("a~b", "a~0b"), ("~/", "~0~1")])
    def test_a_token_is_escaped(self, token, escaped):
        """The "~" is escaped first, then the "/"; resolving undoes it."""
        assert StagedInputs.escaped(token) == escaped
        assert StagedInputs.resolved({token: 1}, f"/{escaped}") == 1

    def test_a_pointer_resolves_into_objects_and_arrays(self):
        """An index into an array, a key into an object; a missing step or a null gives None."""
        document = {"plan": {"annual": [{"year": 0, "total": None}]}}
        assert StagedInputs.resolved(document, "/plan/annual/0/year") == 0
        assert StagedInputs.resolved(document, "/plan/annual/0/total") is None
        assert StagedInputs.resolved(document, "/plan/annual/1") is None
        assert StagedInputs.resolved(document, "/plan/annual/x") is None
        assert StagedInputs.resolved(document, "/plan/missing") is None

    def test_the_bands_are_found(self):
        """An object of exactly min, best and max is a band; another object is walked."""
        band = {"min": 1.0, "best": 2.0, "max": 3.0}
        assert StagedInputs.band_pointers({"a": band, "b": [band, {"c": band, "d": 1}], "e/f": band}) == ["/a", "/b/0", "/b/1/c", "/e~1f"]

    def test_the_longest_prefix_at_a_slash_lists_a_figure(self):
        """A row covers its figures; a longer number is no prefix."""
        lists: Dict[str, List[int]] = {"/plan/annual/3": [1], "/plan/annual/3/total": [2]}
        assert StagedInputs.listing_pointer(lists, "/plan/annual/3/by_group/Energy") == "/plan/annual/3"
        assert StagedInputs.listing_pointer(lists, "/plan/annual/3/total") == "/plan/annual/3/total"
        assert StagedInputs.listing_pointer(lists, "/plan/annual/30") is None

    def test_a_band_without_a_list_fails(self):
        """The writer refuses to publish a figure without its inputs."""
        band = {"min": 0.0, "best": 0.0, "max": 0.0}
        document = {"reference": {"a": band}, "plan": {"b": band}, "comparison": {}}
        with pytest.raises(ValueError, match="1 figures"):
            StagedInputs.assert_every_band_listed(document, {"/reference/a": []})
        StagedInputs.assert_every_band_listed(document, {"/reference": [], "/plan/b": [1]})


class TestPlanAttribution:
    """Which loan an instalment repays, and which stage made a decision."""

    def test_an_instalment_of_the_plan_repays_its_stages_loan(self, result):
        """On the plan the splice's record of the entry's stage decides: the stage's start year."""
        plan_entries = list(result.plan.timeline.entries)
        position = next(index for index, entry in enumerate(plan_entries) if entry.category == CostCategory.LOAN_PRINCIPAL)
        stage = result.stage_of_timeline_entry(position)
        assert PlanAttribution.borrowing_year(result, position, plan_entries[position].year, [0, 4], True) == result.stages[stage].from_year

    def test_without_the_stage_record_the_last_earlier_loan_is_repaid(self, result):
        """The reference, or an entry the splice did not record: the last disbursement at or before the payment."""
        assert PlanAttribution.borrowing_year(result, 10_000, 6, [0, 4], True) == 4
        assert PlanAttribution.borrowing_year(result, 0, 3, [0, 4], False) == 0
        assert PlanAttribution.borrowing_year(result, 0, 3, [5], False) == 0

    def test_the_plans_decisions_carry_their_stage(self, result):
        """The plan's decisions are read stage by stage; the reference's carry no stage."""
        staged = PlanAttribution.decisions(result, result.plan, True)
        assert staged
        stages = [stage for stage, _decision in staged]
        assert all(stage is not None for stage in stages) and stages == sorted(int(stage or 0) for stage in stages)
        assert set(stages) <= set(range(len(result.stages)))
        assert all(stage is None for stage, _decision in PlanAttribution.decisions(result, result.reference, False))
