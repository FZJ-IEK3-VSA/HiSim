"""A value HiSim did not source carries its origin and the source its caller states, and no `inline:` source id.

Part 3e of step 3 of the cost provenance spec (roadmap/cost_provenance_spec.md §4.5, D13). An override, a register
statement, a fact of the economic context, a financing term or a scenario overlay used to cite a pseudo source id
``inline:<text>``; it now states its origin and its source text (`ParameterProvenance.source_text`) with no evidence
class. The builder of the evaluation inputs states the origin of a subject's size and count and of the building facts
(`StatedProvenance`), and the terms of an explicit tariff contract are records citing the contract's sources. A ledger
archived with ``inline:`` ids still loads.
"""

import json
import os
from dataclasses import replace

import pytest

from hisim.economics.actors import TenancyFact
from hisim.economics.bridge import EconomicContext, _merge_context
from hisim.economics.calculators.contract_terms import ContractTerm, ContractTermRecords
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.database import CostDatabase
from hisim.economics.evaluator import EconomicEvaluator, EvaluationInputs, SubjectCostFacts
from hisim.contracts.evidence_vocabulary import BandBasis, EvidenceAuthor, EvidenceClass, HumanCheck
from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.economics.perspectives import ActorScope, InstallationContext, Perspective, SubsidyMode
from hisim.contracts.provenance import ParameterOrigin, ParameterProvenance, StatedProvenance
from hisim.economics.provenance import ProvenanceLedger, ProvenanceReport, ProvenanceReportEntry
from hisim.economics.serialization import facts_from_json, facts_to_json, inputs_from_json, inputs_to_json
from hisim.economics.sources import Authorship, EvidenceStatement
from hisim.contracts.tariffs import (
    CapacityCharge,
    CapacityChargeKind,
    ControllabilityDiscount,
    ControllabilityKind,
    FeedIn,
    FeedInKind,
    SupplyKind,
    TariffContract,
    TariffSupply,
    TimeOfUseBand,
)
from hisim.economics.tariffs import (
    contract_from_json,
    contract_to_json,
    load_tariff_contract,
)
from hisim.economics.timeline import CostCategory
from hisim.contracts.uncertainty import UncertainValue
from hisim.loadtypes import ComponentType, Units
from tests.test_economics_report_goldens import PARAMETERS, make_inputs

pytestmark = pytest.mark.base


class Views:
    """The perspectives the end-to-end tests evaluate."""

    GREENFIELD = Perspective(id="greenfield", installation_context=InstallationContext.GREENFIELD, subsidy_mode=SubsidyMode.full())
    LANDLORD = Perspective(
        id="landlord", installation_context=InstallationContext.BROWNFIELD, actor_scope=ActorScope.LANDLORD, subsidy_mode=SubsidyMode.full()
    )


@pytest.fixture(name="database", scope="module")
def fixture_database() -> CostDatabase:
    """The shipped cost database."""
    return CostDatabase()


def _heat_pump(**fields) -> ComponentCostFacts:
    """A 10 kW heat pump priced from the German row, with the given fields."""
    return ComponentCostFacts(asset_class=ComponentType.HEAT_PUMP, size=10.0, size_unit=Units.KILOWATT, **fields)


def _flat_contract(**fields) -> TariffContract:
    """An in-memory flat electricity contract at 0.30 EUR/kWh and 100 EUR/a, citing an inline source."""
    contract = TariffContract(
        id="TEST_FLAT",
        carrier=EnergyCarrier.ELECTRICITY,
        country="DE",
        region=None,
        valid_from_year=2026,
        supply=TariffSupply(kind=SupplyKind.FLAT, working_price_in_euro_per_kwh=UncertainValue.exact(0.30)),
        standing_charge_in_euro_per_year=UncertainValue.exact(100.0),
        source_ids=("inline:a test offer",),
    )
    return replace(contract, **fields)


def _records(result, category: CostCategory, subject: str):
    """The records the entries of one category and subject cite."""
    assert result.ledger is not None
    entries = [entry for entry in result.timeline.entries if entry.category is category and entry.subject == subject]
    assert entries, f"the result books no {category.value} for {subject}"
    return [result.ledger.get(record_id) for entry in entries for record_id in entry.provenance_ids]


class TestParameterOrigin:
    """`ParameterOrigin.takes_source_text`: which origins state their source in words."""

    @pytest.mark.parametrize("origin", list(ParameterOrigin))
    def test_only_the_values_hisim_did_not_source_state_one(self, origin):
        """A database value or an engine default cites the registry; the exempt origins explain themselves in detail."""
        expected = origin in (ParameterOrigin.CONFIG_OVERRIDE, ParameterOrigin.REQUEST, ParameterOrigin.SCENARIO_OVERLAY)
        assert origin.takes_source_text is expected


class TestTheLedgerChecks:
    """`ProvenanceLedger.record` with a source text."""

    def test_a_stated_source_is_a_source(self):
        """An override with only a source text enters the ledger, with no evidence class."""
        record = ParameterProvenance(parameter="HP.size", value=9.0, origin=ParameterOrigin.REQUEST, source_text="the request", unit="kW")
        assert ProvenanceLedger().record(record) == 0

    def test_an_override_with_neither_ids_nor_text_is_refused(self):
        """An unsourced or blank-sourced override would enter a calculation."""
        for source_text in (None, "", "   "):
            with pytest.raises(ValueError, match="no stated source"):
                ProvenanceLedger().record(ParameterProvenance(parameter="HP.size", value=9.0, origin=ParameterOrigin.CONFIG_OVERRIDE, source_text=source_text))

    def test_a_database_value_cannot_state_its_source_in_words(self):
        """A data-file value cites the registry; a text beside it would claim a source nobody can resolve."""
        record = ParameterProvenance(
            parameter="devices_DE.HP@2026.x", value=1.0, origin=ParameterOrigin.DATABASE_ENTRY, source_ids=("src_a",),
            evidence_class=EvidenceClass.JUDGEMENT, author=EvidenceAuthor.HUMAN, source_text="a sentence",
        )
        with pytest.raises(ValueError, match="states its source in words"):
            ProvenanceLedger().record(record)

    def test_the_archived_inline_spelling_is_refused_in_a_new_record(self):
        """A new record citing ``inline:`` would bring the pseudo source id back."""
        record = ParameterProvenance(parameter="HP.size", value=9.0, origin=ParameterOrigin.CONFIG_OVERRIDE, source_ids=("inline:offer",))
        with pytest.raises(ValueError, match="inline"):
            ProvenanceLedger().record(record)

    def test_the_record_writes_its_source_text_and_reads_it_back(self):
        """The source text is the twelfth key of a record in cost_provenance.json, before the request pointer."""
        record = ParameterProvenance(parameter="HP.size", value=9.0, origin=ParameterOrigin.REQUEST, source_text="the request", unit="kW")
        written = record.to_json()
        assert list(written)[11:13] == ["source_text", "request_pointer"] and written["source_text"] == "the request"
        assert ParameterProvenance.from_json(json.loads(json.dumps(written))) == record

    def test_the_explain_text_shows_the_stated_source(self):
        """A record with no source id names its origin and its source text instead of nothing."""
        record = ParameterProvenance(parameter="HP.size", value=9.0, origin=ParameterOrigin.REQUEST, source_text="the request")
        entry = ProvenanceReportEntry(year=0, category="INVESTMENT", subject="HP", amount=UncertainValue.exact(1.0), parameters=[record])
        assert "[REQUEST: the request]" in ProvenanceReport(value_path="x/total", value=None, entries=[entry]).render_text()


class TestAnArchivedLedgerWithInlineIds:
    """A `cost_provenance.json` written before 3e cites ``inline:<text>`` ids; it loads as written."""

    @pytest.fixture(name="ledger")
    def fixture_ledger(self) -> ProvenanceLedger:
        """The landlord ledger excerpt of the report fixture, as the base of 3e wrote it."""
        path = os.path.join(os.path.dirname(__file__), "economics", "cost_provenance_with_inline_sources.json")
        with open(path, encoding="utf-8") as file:
            return ProvenanceLedger.from_json(json.load(file)["landlord"])

    def test_every_record_loads_with_its_ids(self, ledger):
        """Ids keep pointing at the same records; the inline ids stay and no source text is invented."""
        assert len(ledger) == 5
        override = ledger.get(1)
        assert (override.parameter, override.origin) == ("HeatPump.investment_cost_override_in_euro", ParameterOrigin.CONFIG_OVERRIDE)
        assert (override.source_ids, override.source_text) == (("inline:golden fixture",), None)
        assert ledger.get(4).source_ids == ("inline:stated in the economic context (living_area_in_m2)",)

    def test_it_is_written_back_with_the_new_keys_only(self, ledger):
        """Writing the loaded ledger adds `source_text` and `request_pointer` null and changes nothing else."""
        path = os.path.join(os.path.dirname(__file__), "economics", "cost_provenance_with_inline_sources.json")
        with open(path, encoding="utf-8") as file:
            stored = json.load(file)["landlord"]["records"]
        new_keys = {"source_text": None, "request_pointer": None, "request_stage": None, "price_scope": None, "checked": None}
        assert ledger.to_json()["records"] == [{**record, **new_keys} for record in stored]


class TestStatedProvenance:
    """`StatedProvenance`: the origin a builder of the inputs states for a value."""

    def test_a_request_value_records_its_origin_and_source_text(self):
        """No class and no author: HiSim did not source the value (D13)."""
        record = StatedProvenance(ParameterOrigin.REQUEST, source_text="materials.yaml", detail="package.measures[x].cost").record("x.size", 12.0, "m2")
        assert (record.origin, record.source_text, record.detail, record.unit) == (ParameterOrigin.REQUEST, "materials.yaml", "package.measures[x].cost", "m2")
        assert (record.source_ids, record.evidence_class, record.author) == ((), None, None)

    def test_the_default_detail_fills_in_only_where_the_statement_has_none(self):
        """An override's `override_source` stays its detail unless the builder says more."""
        statement = StatedProvenance(ParameterOrigin.CONFIG_OVERRIDE, source_text="offer")
        assert statement.record("x.y", 1.0, None, default_detail="the offer of 2026").detail == "the offer of 2026"
        assert replace(statement, detail="own").record("x.y", 1.0, None, default_detail="the offer").detail == "own"

    def test_a_simulation_output_names_the_output_and_no_source(self):
        """A simulated size is exempt from sources and explains itself."""
        record = StatedProvenance(ParameterOrigin.SIMULATION_OUTPUT, detail="the size of the simulated component HP").record("HP.size", 9.0, "kW")
        assert ProvenanceLedger().record(record) == 0 and record.source_text is None

    @pytest.mark.parametrize(
        "origin, source_text, detail",
        [
            (ParameterOrigin.REQUEST, None, None),
            (ParameterOrigin.CONFIG_OVERRIDE, "", None),
            (ParameterOrigin.CONFIG_OVERRIDE, "   ", None),
            (ParameterOrigin.SIMULATION_OUTPUT, "a text", "an output"),
            (ParameterOrigin.SIMULATION_OUTPUT, None, None),
            (ParameterOrigin.SIMULATION_OUTPUT, None, "   "),
            (ParameterOrigin.DATABASE_ENTRY, "a text", None),
            (ParameterOrigin.ENGINE_DEFAULT, "a text", None),
            (ParameterOrigin.IN_MEMORY_DEFINITION, None, "a test"),
        ],
    )
    def test_a_statement_the_caller_cannot_make_is_refused(self, origin, source_text, detail):
        """A stated origin needs its source text, a simulation output its detail, and a rated origin is not the caller's."""
        with pytest.raises(ValueError):
            StatedProvenance(origin, source_text=source_text, detail=detail)

    def test_it_round_trips_through_json(self):
        """`economic_inputs.json` carries it, so a re-priced archive records the same origins."""
        statement = StatedProvenance(ParameterOrigin.REQUEST, source_text="the request", detail="its area")
        assert StatedProvenance.from_json(json.loads(json.dumps(statement.to_json()))) == statement


class TestOverrideRecords:
    """`ParameterProvenance.of_override` and `ComponentCostFacts.override_record`."""

    def test_a_stated_origin_replaces_the_setups(self):
        """A band the request carries is a REQUEST citing the band's source; the override source stays the detail."""
        statement = StatedProvenance(ParameterOrigin.REQUEST, source_text="materials team, IE 2025")
        record = ParameterProvenance.of_override("wall", "investment_cost_override_in_euro", 1000.0, "the request's cost block", "EUR", statement)
        assert (record.origin, record.source_text, record.detail) == (ParameterOrigin.REQUEST, "materials team, IE 2025", "the request's cost block")

    def test_the_facts_look_up_the_statement_of_the_field(self):
        """Only the field the builder states changes origin; the facts' other overrides stay the setup's."""
        statement = StatedProvenance(ParameterOrigin.REQUEST, source_text="a band")
        facts = _heat_pump(
            investment_cost_override_in_euro=5000.0, lifetime_override_in_years=18.0, override_source="offer",
            stated_provenance={"investment_cost_override_in_euro": statement},
        )
        investment = facts.override_record("HP", "investment_cost_override_in_euro", UncertainValue.exact(5000.0))
        life = facts.override_record("HP", "lifetime_override_in_years", 18.0)
        assert (investment.origin, investment.source_text) == (ParameterOrigin.REQUEST, "a band")
        assert (life.origin, life.source_text) == (ParameterOrigin.CONFIG_OVERRIDE, "offer")


class TestSizeRecords:
    """`ComponentCostFacts.size_records` and the entries that cite them."""

    def test_without_a_statement_the_facts_state_the_size(self):
        """Facts a setup writes are the setup's statement."""
        size, count = _heat_pump(count=2).size_records("HP")
        assert (size.parameter, size.value, size.unit, size.origin) == ("HP.size", 10.0, "kW", ParameterOrigin.CONFIG_OVERRIDE)
        assert size.source_text == ComponentCostFacts.SIZE_STATED_IN_FACTS
        assert (count.parameter, count.value, count.unit, count.origin) == ("HP.count", 2.0, "1", ParameterOrigin.CONFIG_OVERRIDE)

    @pytest.mark.parametrize("size, unit, count, recorded", [
        (140.0, Units.SQUARE_METER, 1, ["X.size"]),  # one facade priced per m2: "1 unit" says nothing
        (5.0, Units.SQUARE_METER, 3, ["X.size", "X.count"]),  # three balconies of 5 m2 each
        (9.0, Units.KILOWATT, 1, ["X.size"]),
        (1.0, Units.ANY, 1, ["X.size", "X.count"]),  # priced per piece
    ])
    def test_the_count_is_recorded_where_it_says_something(self, size, unit, count, recorded):
        """One unit of something priced per m2 or kW is its size alone; several units, or pieces, need their number."""
        facts = ComponentCostFacts(asset_class=ComponentType.HEAT_PUMP, size=size, size_unit=unit, count=count)
        records = facts.size_records("X")
        assert [record.parameter for record in records] == recorded

    def test_the_size_statement_covers_the_count(self):
        """Whoever states how large a subject is states how many there are."""
        statement = StatedProvenance(ParameterOrigin.SIMULATION_OUTPUT, detail="the size of the simulated component HP")
        size, count = _heat_pump(count=2, stated_provenance={"size": statement}).size_records("HP")
        assert (size.origin, count.origin, count.value) == (ParameterOrigin.SIMULATION_OUTPUT, ParameterOrigin.SIMULATION_OUTPUT, 2.0)
        assert size.detail == count.detail == "the size of the simulated component HP"

    @pytest.mark.parametrize("stated", [{"colour": StatedProvenance(ParameterOrigin.REQUEST, source_text="x")}, {"size": "the request"}])
    def test_a_statement_of_an_unknown_field_or_shape_is_refused(self, stated):
        """A typo would leave the field recorded as the setup's statement without notice."""
        with pytest.raises(ValueError, match="stated_provenance"):
            _heat_pump(stated_provenance=stated)

    def test_the_statements_survive_the_inputs_file(self):
        """`economic_inputs.json` carries the statements of the facts."""
        facts = _heat_pump(stated_provenance={"size": StatedProvenance(ParameterOrigin.REQUEST, source_text="the request")})
        assert facts_from_json(json.loads(json.dumps(facts_to_json(facts)))) == facts

    @pytest.mark.parametrize("count, size_ids", [(1, ["HP.size"]), (3, ["HP.size", "HP.count"])])
    def test_a_priced_subject_cites_its_size_and_count(self, database, count, size_ids):
        """The investment is the row's price per kW times the size times the count, so it cites them; a single unit has no count."""
        inputs = EvaluationInputs(simulation_year=2026, simulated_period_fraction=1.0, cost_facts=[SubjectCostFacts("HP", _heat_pump(count=count))])
        result = EconomicEvaluator(database, PARAMETERS).evaluate(inputs, Views.GREENFIELD)
        cited = {record.parameter for record in _records(result, CostCategory.INVESTMENT, "HP")}
        assert {"devices_DE.HEAT_PUMP@2026.specific_investment", *size_ids} <= cited and ("HP.count" in cited) is (count > 1)
        assert result.ledger is not None and result.lifecycle_co2_result is not None
        embodied = [result.ledger.get(record_id).parameter for record_id in result.lifecycle_co2_result.embodied_provenance_ids_by_subject["HP"]]
        assert embodied == [
            "devices_DE.HEAT_PUMP@2026.embodied_co2", *size_ids,
            "devices_DE.HEAT_PUMP@2026.service_life_in_years", "parameters.observation_period_in_years",
        ]

    def test_an_overridden_investment_still_cites_its_size_and_count(self, database):
        """A priced envelope measure multiplies its request band by its area and their number, so the investment cites both."""
        facts = _heat_pump(count=2, investment_cost_override_in_euro=UncertainValue.exact(12000.0), override_source="offer")
        inputs = EvaluationInputs(simulation_year=2026, simulated_period_fraction=1.0, cost_facts=[SubjectCostFacts("HP", facts)])
        result = EconomicEvaluator(database, PARAMETERS).evaluate(inputs, Views.GREENFIELD)
        cited = {record.parameter for record in _records(result, CostCategory.INVESTMENT, "HP")}
        assert {"HP.investment_cost_override_in_euro", "HP.size", "HP.count"} <= cited

    def test_a_purchased_size_is_the_contexts_statement(self):
        """A size the economic context declares replaces the simulated one, with the context's origin or the setup's."""
        simulated = StatedProvenance(ParameterOrigin.SIMULATION_OUTPUT, detail="the size of the simulated component Battery")
        battery = ComponentCostFacts(asset_class=ComponentType.BATTERY, size=8.0, size_unit=Units.KWH, stated_provenance={"size": simulated})
        rated = {"purchased_sizes_by_subject": StatedProvenance(ParameterOrigin.REQUEST, source_text="rated")}
        for origins, expected in (({}, ParameterOrigin.CONFIG_OVERRIDE), (rated, ParameterOrigin.REQUEST)):
            inputs = EvaluationInputs(simulation_year=2026, simulated_period_fraction=1.0, cost_facts=[SubjectCostFacts("Battery", battery)])
            _merge_context(inputs, EconomicContext(purchased_sizes_by_subject={"Battery": 10.0}, stated_origins=origins))
            (size,) = inputs.cost_facts[0].facts.size_records("Battery")
            assert (size.value, size.origin) == (10.0, expected)


class TestTheBuildingFacts:
    """The living area, cold rent and emission intensity with the origin the builder of the inputs states."""

    def test_a_fact_without_an_origin_is_the_setups(self):
        """The record the setups wrote before, now with its source in words."""
        record = TenancyFact.LIVING_AREA.record(70.0)
        assert (record.origin, record.source_text, record.unit) == (ParameterOrigin.CONFIG_OVERRIDE, "stated in the economic context (living_area_in_m2)", "m2")

    def test_a_stated_origin_is_recorded(self):
        """The RenoVisor translator states the floor area as the request's."""
        record = TenancyFact.LIVING_AREA.record(70.0, StatedProvenance(ParameterOrigin.REQUEST, source_text="the request"))
        assert (record.parameter, record.value, record.origin, record.source_text) == ("economic_context.living_area_in_m2", 70.0, ParameterOrigin.REQUEST, "the request")

    def test_the_context_hands_the_origin_to_the_levy_record(self, database):
        """A living area the context states as REQUEST is a REQUEST record cited by the levy."""
        inputs = make_inputs()
        stated = {"living_area_in_m2": StatedProvenance(ParameterOrigin.REQUEST, source_text="the request")}
        _merge_context(inputs, EconomicContext(living_area_in_m2=150.0, stated_origins=stated))
        assert inputs_from_json(json.loads(json.dumps(inputs_to_json(inputs)))).stated_origins == inputs.stated_origins
        result = EconomicEvaluator(database, PARAMETERS).evaluate(inputs, Views.LANDLORD)
        assert result.ledger is not None
        levy = [record for record in result.ledger.records if record.parameter == "economic_context.living_area_in_m2"]
        assert [(record.origin, record.source_text) for record in levy] == [(ParameterOrigin.REQUEST, "the request")]

    def test_the_context_refuses_an_origin_for_a_field_it_does_not_have(self):
        """A misspelt field would leave the fact recorded as the setup's."""
        with pytest.raises(ValueError, match="stated_origins"):
            EconomicContext(stated_origins={"living_area": StatedProvenance(ParameterOrigin.REQUEST, source_text="x")})


class TestContractTerms:
    """`ContractTermRecords`: the terms of an explicit tariff contract, by the bill category they price."""

    def test_a_flat_contract_prices_its_working_and_standing_terms(self):
        """No capacity charge and no feed-in: those categories have no terms."""
        terms = ContractTermRecords.terms_by_category(_flat_contract())
        assert [term.path for term in terms[CostCategory.ENERGY_WORKING]] == [
            "supply.working_price_in_euro_per_kwh", "supply.formula.markup_in_euro_per_kwh", "supply.grid_fee_in_euro_per_kwh", "supply.taxes_and_levies_in_euro_per_kwh",
        ]
        assert terms[CostCategory.ENERGY_STANDING] == [ContractTerm("standing_charge_in_euro_per_year", UncertainValue.exact(100.0), "EUR/a")]
        assert terms[CostCategory.ENERGY_CAPACITY_CHARGE] == [] and terms[CostCategory.FEED_IN_REVENUE] == []

    def test_every_other_term_the_bill_reads_is_listed(self):
        """Bands, a dynamic series, both discounts, a capacity charge and a spot-referenced feed-in."""
        band = TimeOfUseBand(name="peak", price_in_euro_per_kwh=UncertainValue.exact(0.4))
        tou = _flat_contract(
            supply=TariffSupply(kind=SupplyKind.TIME_OF_USE, bands=[band]),
            capacity_charge=CapacityCharge(kind=CapacityChargeKind.ANNUAL_PEAK, price_in_euro_per_kw=UncertainValue.exact(50.0)),
            controllability_discount=ControllabilityDiscount(kind=ControllabilityKind.GRID_FEE_SHARE, grid_fee_reduction_share=0.6),
            feed_in=FeedIn(kind=FeedInKind.SPOT_REFERENCED),
        )
        terms = ContractTermRecords.terms_by_category(tou)
        paths = {category: [term.path for term in found] for category, found in terms.items()}
        assert paths[CostCategory.ENERGY_WORKING][0] == "supply.bands.peak.price_in_euro_per_kwh"
        assert paths[CostCategory.ENERGY_WORKING][-1] == "controllability_discount.grid_fee_reduction_share"
        assert paths[CostCategory.ENERGY_CAPACITY_CHARGE] == ["capacity_charge.price_in_euro_per_kw"]
        assert paths[CostCategory.FEED_IN_REVENUE] == ["feed_in.spot_factor", "feed_in.markup_in_euro_per_kwh"]
        fixed_feed_in = ContractTermRecords.terms_by_category(
            _flat_contract(feed_in=FeedIn(kind=FeedInKind.FIXED_TARIFF, rate_in_euro_per_kwh=UncertainValue.exact(0.08), duration_in_years=20))
        )
        assert [term.path for term in fixed_feed_in[CostCategory.FEED_IN_REVENUE]] == ["feed_in.rate_in_euro_per_kwh", "feed_in.duration_in_years"]
        market_feed_in = ContractTermRecords.terms_by_category(
            _flat_contract(feed_in=FeedIn(kind=FeedInKind.MARKET_LINKED, rate_in_euro_per_kwh=UncertainValue.exact(0.18)))
        )
        assert [term.path for term in market_feed_in[CostCategory.FEED_IN_REVENUE]] == ["feed_in.rate_in_euro_per_kwh"]
        dynamic = _flat_contract(
            supply=TariffSupply(kind=SupplyKind.DYNAMIC, spot_series="s"),
            controllability_discount=ControllabilityDiscount(kind=ControllabilityKind.FIXED_ANNUAL, annual_amount_in_euro=UncertainValue.exact(60.0)),
        )
        terms = ContractTermRecords.terms_by_category(dynamic)
        assert [term.path for term in terms[CostCategory.ENERGY_WORKING]][:2] == ["supply.spot_series", "supply.formula.spot_factor"]
        assert [term.path for term in terms[CostCategory.ENERGY_STANDING]] == ["standing_charge_in_euro_per_year", "controllability_discount.annual_amount_in_euro"]

    def test_a_catalog_contract_records_its_terms_with_its_files_statement(self):
        """The shipped contract carries its evidence statement, so its terms are rated data-file values."""
        contract = load_tariff_contract("DE_DYNAMIC_SYNTHETIC_2024")
        record = ContractTermRecords.record(contract, ContractTerm("standing_charge_in_euro_per_year", UncertainValue.exact(140.0), "EUR/a"))
        assert (record.parameter, record.origin, record.data_file) == (
            "tariffs.DE_DYNAMIC_SYNTHETIC_2024.standing_charge_in_euro_per_year", ParameterOrigin.DATABASE_ENTRY, "tariffs/DE_DYNAMIC_SYNTHETIC_2024.json",
        )
        assert (record.source_ids, record.evidence_class, record.author) == (("src_tariff_synthetic_fixture_2024",), EvidenceClass.JUDGEMENT, EvidenceAuthor.HUMAN)
        assert ProvenanceLedger().record(record) == 0

    def test_an_in_memory_contract_names_its_citation(self):
        """No registry entry stands behind it, so its terms are in-memory definitions naming the citation."""
        record = ContractTermRecords.record(_flat_contract(source_ids=("inline:a test offer", "src_x")), ContractTerm("standing_charge_in_euro_per_year", 100.0, "EUR/a"))
        assert (record.origin, record.source_ids) == (ParameterOrigin.IN_MEMORY_DEFINITION, ("src_x",))
        assert record.detail == "a term of the tariff contract TEST_FLAT, defined in memory: a test offer"

    def test_record_all_records_every_term_once(self):
        """Ids by category; a category without terms has none."""
        ledger = ProvenanceLedger()
        ids = ContractTermRecords.record_all(_flat_contract(), ledger)
        assert (len(ids[CostCategory.ENERGY_WORKING]), len(ids[CostCategory.ENERGY_STANDING]), ids[CostCategory.FEED_IN_REVENUE]) == (4, 1, ())
        assert len(ledger) == 5

    def test_the_bill_under_an_explicit_contract_cites_its_terms_not_the_price_row(self, database):
        """The database's working price bills nothing under an explicit contract, so it is neither cited nor recorded."""
        inputs = make_inputs()
        contract = _flat_contract(
            feed_in=FeedIn(kind=FeedInKind.FIXED_TARIFF, rate_in_euro_per_kwh=UncertainValue.exact(0.08), duration_in_years=20)
        )
        inputs.tariff_contracts = {EnergyCarrier.ELECTRICITY: contract}
        result = EconomicEvaluator(database, PARAMETERS).evaluate(inputs, Views.GREENFIELD)
        working = {record.parameter for record in _records(result, CostCategory.ENERGY_WORKING, "ELECTRICITY")}
        assert "tariffs.TEST_FLAT.supply.working_price_in_euro_per_kwh" in working
        standing = {record.parameter for record in _records(result, CostCategory.ENERGY_STANDING, "ELECTRICITY")}
        assert "tariffs.TEST_FLAT.standing_charge_in_euro_per_year" in standing
        feed_in = {record.parameter for record in _records(result, CostCategory.FEED_IN_REVENUE, "ELECTRICITY_FEED_IN")}
        assert {
            "tariffs.TEST_FLAT.feed_in.rate_in_euro_per_kwh",
            "tariffs.TEST_FLAT.feed_in.duration_in_years",
            "simulation.ELECTRICITY.energy_sold",
        } <= feed_in
        assert "tariffs.TEST_FLAT.supply.working_price_in_euro_per_kwh" not in feed_in
        assert "simulation.ELECTRICITY.energy_bought" not in feed_in
        assert result.ledger is not None and not any(record.parameter.endswith("ELECTRICITY@2026.working_price_in_euro_per_kwh") for record in result.ledger.records)


class TestTheContractsEvidenceStatement:
    """A catalog contract carries its evidence statement through `economic_inputs.json`."""

    def test_the_statement_is_written_and_read_back(self):
        """A re-priced archive records the contract's terms as the run did."""
        contract = load_tariff_contract("DE_DYNAMIC_SYNTHETIC_2024")
        written = contract_to_json(contract)
        assert (written["evidence_class"], written["author"]) == ("judgement", "human") and "band_basis" not in written
        assert contract_from_json(json.loads(json.dumps(written))) == contract

    def test_a_contract_without_one_writes_none(self):
        """An in-memory contract states no class, so none is invented for it."""
        written = contract_to_json(_flat_contract())
        assert "evidence_class" not in written and contract_from_json(written).evidence is None

    def test_the_statement_round_trips_with_a_check_a_band_basis_and_a_derivation(self):
        """`EvidenceStatement.to_json` is the inverse of its reader."""
        raw = {
            "source_ids": ["src_a"], "evidence_class": "derived", "author": "ai_checked_by_human",
            "checked": {"by": "A. Person", "on": "2027-01-15", "what": "the excerpt"}, "band_basis": "judgement", "derivation": {"expression": "a"},
        }
        statement = EvidenceStatement.from_json(raw, "test")
        assert statement.to_json() == raw
        assert statement.band_basis is BandBasis.JUDGEMENT

    def test_an_author_without_a_check_writes_none(self):
        """`Authorship.to_json` and `HumanCheck.to_json` write what the reader reads."""
        assert Authorship(author=EvidenceAuthor.AI, checked=None).to_json() == {"author": "ai"}
        check = HumanCheck.from_json({"by": "B", "on": "2027-02-01", "what": "w"}, "test")
        assert check.to_json() == {"by": "B", "on": "2027-02-01", "what": "w"}
