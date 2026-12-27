"""The entries computed from other entries cite the records they are computed from: loans, levy, reserve, CO2 damage.

Before these citations existed, a loan flow, a modernization levy, a replacement reserve and a CO2 damage entry
carried no provenance ids at all: the loan terms, the levy rule, the emission factors and the damage cost behind them
were nowhere in `cost_provenance.json`, and an explained value built from them ended at the entry. The subsidy
catalogue's sources were looked up beside the cost database's with the cost database silently winning a clash. The
tests check each record, the entries that cite it, and that the two source registries resolve together.
"""

import json
import os
import shutil
from dataclasses import replace

import pytest

from hisim.contracts.evidence_vocabulary import EvidenceAuthor, EvidenceClass
from hisim.contracts.provenance import ParameterOrigin, ParameterProvenance, StatedProvenance
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.actors import AllocationContext, DE2024Ruleset, ModernizationLevyParameters, ModernizationLevySubjectBasis, OwnerOccupierRuleset
from hisim.economics.calculators.co2 import build_co2_damage_entries
from hisim.economics.calculators.energy import CarrierEmissions
from hisim.economics.calculators.financing_application import LoanTerm, LoanTermRecords, Year0NetInvestment, build_financing_flows, resolve_loan_plan
from hisim.economics.calculators.reserve import build_replacement_reserve_entries
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.database import CostDatabase, CostDataError
from hisim.economics.engine_defaults import EngineDefaults, EngineParameter
from hisim.economics.evaluator import EconomicEvaluator
from hisim.economics.facts import BillingDeterminants
from hisim.economics.financing import FinancingPlan, LoanType
from hisim.economics.parameters import EconomicParameters
from hisim.economics.perspectives import Accounting, ActorScope, InstallationContext, Perspective, SubsidyMode
from hisim.economics.provenance import ProvenanceLedger
from hisim.economics.result_records import LifecycleCo2Result
from hisim.economics.results import LifecycleCostResult
from hisim.economics.sources import Authorship, SourceEntry, SourceRegistry
from hisim.economics.staged import Stage, StagedEvaluator
from hisim.economics.subsidies import PayoutKind, SubsidyAward, SubsidyCatalog, SubsidyDecision
from hisim.economics.timeline import CashFlowEntry, CostCategory
from hisim.economics.validation import validate_all
from tests.test_economics_report_goldens import PARAMETERS, make_inputs
from tests.test_economics_subsidy_solver import TestTheRepaymentGrantFollowsTheLoanPrincipal, make_catalog

pytestmark = pytest.mark.base


@pytest.fixture(name="database", scope="module")
def fixture_database() -> CostDatabase:
    """The shipped cost database."""
    return CostDatabase()


@pytest.fixture(name="catalog", scope="module")
def fixture_catalog() -> SubsidyCatalog:
    """The shipped German subsidy catalogue."""
    return SubsidyCatalog.load("DE")


def _loan_decisions(scheme_id: str, **award_fields) -> list:
    """One applied LOAN_TERMS award of the given scheme, wrapped as the decision list the loan is resolved against."""
    return [SubsidyDecision(measure_subject="HeatPump", applied=[SubsidyAward(scheme_id=scheme_id, payout_kind=PayoutKind.LOAN_TERMS, **award_fields)])]


def _records(result: LifecycleCostResult, entry: CashFlowEntry) -> list:
    """The ledger records an entry of a result cites."""
    assert result.ledger is not None
    return [result.ledger.get(record_id) for record_id in entry.provenance_ids]


def _parameters_cited(result: LifecycleCostResult, category: CostCategory) -> set:
    """The parameter paths every entry of a category cites, checked to be the same for every such entry."""
    entries = [entry for entry in result.timeline.entries if entry.category is category]
    assert entries, f"the result books no {category.value}"
    cited = [frozenset(record.parameter for record in _records(result, entry)) for entry in entries]
    return set().union(*cited)


def _entry(year: int, category: CostCategory, amount: float, ids: tuple) -> CashFlowEntry:
    """An entry of the heat pump subject with an exact amount and the given record ids."""
    return CashFlowEntry(year=year, amount_in_euro=UncertainValue.exact(amount), category=category, subject="HeatPump", provenance_ids=ids)


class TestUnionOfIds:
    """`ProvenanceLedger.union_of_ids`: the ids of several groups, each once, ascending."""

    def test_groups_are_merged_sorted_and_without_repeats(self):
        """The example of the docstring."""
        assert ProvenanceLedger.union_of_ids([(4, 2), (2, 7), ()]) == (2, 4, 7)

    def test_no_groups_and_empty_groups_give_no_ids(self):
        """Nothing to cite is an empty tuple, not an error."""
        assert not ProvenanceLedger.union_of_ids([])
        assert not ProvenanceLedger.union_of_ids([(), ()])


class TestYear0NetInvestment:
    """The principal's basis keeps the records of the entries it nets."""

    def test_only_year_zero_principal_categories_are_selected_in_order(self):
        """A year-0 maintenance and a year-3 replacement are not paid from the loan."""
        investment = _entry(0, CostCategory.INVESTMENT, 16000.0, (3, 4))
        subsidy = _entry(0, CostCategory.SUBSIDY, -4000.0, (9,))
        entries = [investment, _entry(0, CostCategory.MAINTENANCE, 100.0, (5,)), subsidy, _entry(3, CostCategory.REPLACEMENT, 900.0, (6,))]
        assert Year0NetInvestment.principal_entries(entries) == [investment, subsidy]

    def test_the_net_is_the_sum_with_the_union_of_the_records(self):
        """The docstring's example: 16,000 less 4,000, citing both entries' records."""
        net = Year0NetInvestment.of([_entry(0, CostCategory.INVESTMENT, 16000.0, (4, 3)), _entry(0, CostCategory.SUBSIDY, -4000.0, (9, 3))])
        assert net.amount == UncertainValue.exact(12000.0)
        assert net.provenance_ids == (3, 4, 9)

    def test_no_entries_net_to_an_exact_zero_without_records(self):
        """Nothing financed and nothing cited."""
        net = Year0NetInvestment.of([])
        assert net.amount == UncertainValue.exact(0.0) and not net.provenance_ids and not net.is_financeable


class TestLoanTermRecords:
    """Each loan term is a record: the scheme's benefit value when the award states it, else the plan's."""

    #: The shipped KfW 358 soft loan, a LOAN_TERMS scheme of the German catalogue.
    KFW_LOAN_ID = "DE_KFW_358_LOAN_2024"

    def test_no_award_applies_without_a_scheme_or_a_matching_award(self):
        """A plan naming no scheme ignores loan awards; an award of another scheme or another kind is not it."""
        assert LoanTermRecords.applying_award(FinancingPlan(), _loan_decisions(self.KFW_LOAN_ID)) is None
        plan = FinancingPlan(subsidized_by_scheme_id=self.KFW_LOAN_ID)
        assert LoanTermRecords.applying_award(plan, _loan_decisions("OTHER")) is None
        grant = SubsidyDecision(measure_subject="HeatPump", applied=[SubsidyAward(scheme_id=self.KFW_LOAN_ID, payout_kind=PayoutKind.UPFRONT_GRANT)])
        assert LoanTermRecords.applying_award(plan, [grant]) is None

    def test_the_last_matching_award_applies(self):
        """Two measures awarded the same loan: the later decision's terms win, as the plan resolution has it."""
        plan = FinancingPlan(subsidized_by_scheme_id=self.KFW_LOAN_ID)
        decisions = _loan_decisions(self.KFW_LOAN_ID, loan_interest_rate=0.02) + _loan_decisions(self.KFW_LOAN_ID, loan_interest_rate=0.01)
        award = LoanTermRecords.applying_award(plan, decisions)
        assert award is not None and award.loan_interest_rate == 0.01

    def test_resolve_loan_plan_preserves_non_overridden_stated_origins(self):
        """A soft-loan award keeps stated_origins on untouched terms in a fresh copy and drops overridden ones."""
        share_origin = StatedProvenance(ParameterOrigin.REQUEST, source_text="user plan")
        rate_origin = StatedProvenance(ParameterOrigin.REQUEST, source_text="user rate")
        plan = FinancingPlan(
            financed_share=0.7,
            nominal_interest_rate=0.045,
            subsidized_by_scheme_id=self.KFW_LOAN_ID,
            stated_origins={"financed_share": share_origin, "nominal_interest_rate": rate_origin},
        )
        resolved = resolve_loan_plan(plan, _loan_decisions(self.KFW_LOAN_ID, loan_interest_rate=0.01))
        assert resolved.nominal_interest_rate == 0.01
        assert resolved.stated_origins == {"financed_share": share_origin}
        assert resolved.stated_origins is not plan.stated_origins
        assert "nominal_interest_rate" in plan.stated_origins

    def test_an_award_states_its_three_terms_a_zero_included(self):
        """A stated 0.0 % is a rate to record; the financed share and the shape are never the scheme's."""
        award = SubsidyAward(scheme_id=self.KFW_LOAN_ID, payout_kind=PayoutKind.LOAN_TERMS, loan_interest_rate=0.0, loan_term_in_years=20)
        assert LoanTermRecords.award_value(award, LoanTerm.INTEREST_RATE) == 0.0
        assert LoanTermRecords.award_value(award, LoanTerm.TERM) == 20
        assert LoanTermRecords.award_value(award, LoanTerm.REPAYMENT_GRANT_SHARE) is None
        assert LoanTermRecords.award_value(award, LoanTerm.FINANCED_SHARE) is None
        assert LoanTermRecords.award_value(award, LoanTerm.LOAN_TYPE) is None

    def test_a_term_is_recorded_as_a_float_and_the_shape_by_its_name(self):
        """A record holds a number or a string."""
        assert LoanTermRecords.value_of(FinancingPlan(), LoanTerm.TERM) == 20.0
        assert LoanTermRecords.value_of(FinancingPlan(type=LoanType.INTEREST_ONLY_WITH_BULLET), LoanTerm.LOAN_TYPE) == "INTEREST_ONLY_WITH_BULLET"

    def test_a_default_term_is_an_engine_default_citing_the_default_table(self):
        """The plan of ``"financing": {}`` rests on the engine's judgement, rated like the other defaults."""
        assert LoanTermRecords.plan_record(FinancingPlan(), LoanTerm.INTEREST_RATE) == ParameterProvenance(
            parameter="financing.nominal_interest_rate",
            value=0.04,
            origin=ParameterOrigin.ENGINE_DEFAULT,
            source_ids=("src_expert_engine_defaults",),
            unit="1/a",
            evidence_class=EvidenceClass.JUDGEMENT,
            author=EvidenceAuthor.HUMAN,
        )

    def test_a_set_term_is_a_configuration_naming_the_default_it_replaces(self):
        """A caller's 12 years would otherwise pass for the engine's judgement; a shape is named, not formatted."""
        record = LoanTermRecords.plan_record(FinancingPlan(term_in_years=12), LoanTerm.TERM)
        assert (record.origin, record.value, record.unit) == (ParameterOrigin.CONFIG_OVERRIDE, 12.0, "a")
        assert (record.source_ids, record.source_text) == ((), LoanTermRecords.CONFIGURED_SOURCE_TEXT)
        assert record.detail == "replaces the engine default 20"
        bullet = LoanTermRecords.plan_record(FinancingPlan(type=LoanType.INTEREST_ONLY_WITH_BULLET), LoanTerm.LOAN_TYPE)
        assert bullet.detail == "replaces the engine default ANNUITY" and bullet.unit is None

    def test_without_an_award_every_term_is_the_plans(self):
        """Five records, all of the plan, the share as set and the rest as defaults."""
        ledger = ProvenanceLedger()
        loan = LoanTermRecords.record(FinancingPlan(financed_share=0.6), [], ledger, None)
        records = {term: ledger.get(loan.provenance_ids[term]) for term in LoanTerm}
        assert records[LoanTerm.FINANCED_SHARE].origin is ParameterOrigin.CONFIG_OVERRIDE
        assert {records[term].origin for term in LoanTerm if term is not LoanTerm.FINANCED_SHARE} == {ParameterOrigin.ENGINE_DEFAULT}
        assert loan.plan == FinancingPlan(financed_share=0.6)

    def test_the_terms_an_award_states_cite_the_scheme(self, catalog):
        """The KfW 358 scheme's rate, term and grant share are the benefit values, with its sources and rating."""
        ledger = ProvenanceLedger()
        plan = FinancingPlan(financed_share=0.6, subsidized_by_scheme_id=self.KFW_LOAN_ID)
        decisions = _loan_decisions(self.KFW_LOAN_ID, loan_interest_rate=0.02, loan_term_in_years=20, loan_repayment_grant_share=0.0)
        loan = LoanTermRecords.record(plan, decisions, ledger, catalog)
        rate = ledger.get(loan.provenance_ids[LoanTerm.INTEREST_RATE])
        assert rate == ParameterProvenance(
            parameter=f"subsidy.{self.KFW_LOAN_ID}.benefit.interest_rate",
            value=0.02,
            origin=ParameterOrigin.DATABASE_ENTRY,
            data_file=f"subsidy_catalog/DE.json#{self.KFW_LOAN_ID}",
            source_ids=("src_kfw_358",),
            detail=rate.detail,
            unit="1/a",
            evidence_class=EvidenceClass.JUDGEMENT,
            author=EvidenceAuthor.HUMAN,
        )
        assert ledger.get(loan.provenance_ids[LoanTerm.TERM]).parameter == f"subsidy.{self.KFW_LOAN_ID}.benefit.term"
        assert ledger.get(loan.provenance_ids[LoanTerm.REPAYMENT_GRANT_SHARE]).value == 0.0
        assert ledger.get(loan.provenance_ids[LoanTerm.FINANCED_SHARE]).parameter == "financing.financed_share"
        assert loan.plan.nominal_interest_rate == 0.02 and loan.plan.term_in_years == 20
        assert LoanTermRecords.record(plan, decisions, ledger, catalog).provenance_ids == loan.provenance_ids

    def test_an_award_whose_scheme_is_not_in_the_catalog_fails(self, catalog):
        """The scheme's terms would enter the loan with nothing to cite."""
        plan = FinancingPlan(subsidized_by_scheme_id="XX_UNKNOWN_LOAN")
        with pytest.raises(ValueError, match="XX_UNKNOWN_LOAN"):
            LoanTermRecords.record(plan, _loan_decisions("XX_UNKNOWN_LOAN", loan_interest_rate=0.01), ProvenanceLedger(), catalog)
        with pytest.raises(ValueError, match="XX_UNKNOWN_LOAN"):
            LoanTermRecords.record(plan, _loan_decisions("XX_UNKNOWN_LOAN", loan_interest_rate=0.01), ProvenanceLedger(), None)


class TestLoanFlowsCiteTheirTerms:
    """Each loan flow cites the principal's records and the terms its amount depends on."""

    @staticmethod
    def _flows():
        """A 60 % loan with a 25 % repayment grant on a 16,000 EUR investment citing records 0 and 1."""
        ledger = ProvenanceLedger()
        loan = LoanTermRecords.record(FinancingPlan(financed_share=0.6, repayment_grant_share=0.25), [], ledger, None)
        investment = ledger.record(ParameterProvenance(parameter="test.investment", value=16000.0, origin=ParameterOrigin.IN_MEMORY_DEFINITION, unit="EUR"))
        net = Year0NetInvestment(UncertainValue.exact(16000.0), (investment,))
        return loan, investment, build_financing_flows(loan, net, 30)

    def test_the_disbursement_cites_the_investment_and_the_share(self):
        """The principal is the financed share of the net investment, nothing else."""
        loan, investment, flows = self._flows()
        disbursement = next(flow for flow in flows if flow.category is CostCategory.LOAN_DISBURSEMENT)
        assert disbursement.provenance_ids == tuple(sorted((investment, loan.provenance_ids[LoanTerm.FINANCED_SHARE])))

    def test_the_repayment_grant_also_cites_the_grant_share(self):
        """The grant is the grant share of the principal."""
        loan, investment, flows = self._flows()
        grant = next(flow for flow in flows if flow.category is CostCategory.SUBSIDY)
        expected = (investment, loan.provenance_ids[LoanTerm.FINANCED_SHARE], loan.provenance_ids[LoanTerm.REPAYMENT_GRANT_SHARE])
        assert grant.provenance_ids == tuple(sorted(expected))

    def test_interest_and_principal_also_cite_rate_term_and_shape(self):
        """The schedule is computed from the principal, the rate, the term and the repayment shape."""
        loan, investment, flows = self._flows()
        expected = tuple(sorted([investment] + [loan.provenance_ids[term] for term in LoanTerm if term is not LoanTerm.REPAYMENT_GRANT_SHARE]))
        schedule = [flow for flow in flows if flow.category in (CostCategory.LOAN_INTEREST, CostCategory.LOAN_PRINCIPAL)]
        assert schedule and {flow.provenance_ids for flow in schedule} == {expected}

    def test_an_evaluated_soft_loan_cites_the_scheme_and_the_investment(self, database):
        """End to end: every loan flow names the scheme's rate and the heat pump's price record."""
        catalog = make_catalog([TestTheRepaymentGrantFollowsTheLoanPrincipal._loan_scheme(0.2)])  # pylint: disable=protected-access
        view = Perspective(id="loan", installation_context=InstallationContext.BROWNFIELD, subsidy_mode=SubsidyMode.full(),
                           financing=FinancingPlan(financed_share=0.7, subsidized_by_scheme_id=TestTheRepaymentGrantFollowsTheLoanPrincipal.SOFT_LOAN_ID))
        result = EconomicEvaluator(database, PARAMETERS, catalog).evaluate(make_inputs(), view)
        for category in (CostCategory.LOAN_DISBURSEMENT, CostCategory.LOAN_INTEREST, CostCategory.LOAN_PRINCIPAL):
            cited = _parameters_cited(result, category)
            assert "financing.financed_share" in cited and "HeatPump.investment_cost_override_in_euro" in cited
        scheme = f"subsidy.{TestTheRepaymentGrantFollowsTheLoanPrincipal.SOFT_LOAN_ID}.benefit"
        assert f"{scheme}.interest_rate" in _parameters_cited(result, CostCategory.LOAN_INTEREST)
        grant = [entry for entry in result.timeline.entries if entry.category is CostCategory.SUBSIDY and entry.subject == "financing"]
        assert grant and f"{scheme}.repayment_grant_rate" in {record.parameter for record in _records(result, grant[0])}

    def test_a_staged_loan_cites_the_records_the_stage_recorded(self, database):
        """The splice takes the loan out anew and cites the same terms, interned, and the booked entries."""
        view = Perspective(id="loan", installation_context=InstallationContext.BROWNFIELD, subsidy_mode=SubsidyMode.full(),
                           financing=FinancingPlan(financed_share=0.5, nominal_interest_rate=0.05))
        stages = [Stage(inputs=make_inputs(), from_year=0, label="reference"), Stage(inputs=make_inputs(), from_year=3, label="package")]
        result = StagedEvaluator(database).evaluate(stages, PARAMETERS, view, SubsidyCatalog.load("DE"), plan_start_year=2027)
        loan = [entry for entry in result.plan.timeline.entries if entry.category is CostCategory.LOAN_INTEREST]
        assert loan and result.ledger is not None
        for entry in loan:
            cited = {result.ledger.get(record_id).parameter for record_id in entry.provenance_ids}
            assert {"financing.financed_share", "financing.nominal_interest_rate", "HeatPump.investment_cost_override_in_euro"} <= cited
        assert len([record for record in result.ledger.records if record.parameter == "financing.nominal_interest_rate"]) == 1


class TestSourceRegistriesResolveTogether:
    """`SourceRegistry.resolve_together`: one lookup over both registries, refusing an id with two meanings."""

    @staticmethod
    def _source(source_id: str, citation: str) -> SourceEntry:
        """A registry entry with the given citation."""
        return SourceEntry(source_id=source_id, citation=citation, url=None, publication_year=2024, retrieved="2026-01-01",
                           kind="STATUTE", authorship=Authorship(author=EvidenceAuthor.HUMAN, checked=None), notes="test")

    def test_disjoint_registries_merge_subsidy_entries_first(self):
        """The docstring's example, order included."""
        law, loan = self._source("src_bgb_559", "BGB"), self._source("src_kfw_358", "KfW")
        merged = SourceRegistry.resolve_together({"src_bgb_559": law}, {"src_kfw_358": loan})
        assert list(merged.items()) == [("src_kfw_358", loan), ("src_bgb_559", law)]

    def test_an_id_in_both_with_equal_content_is_one_source(self):
        """Two copies of one entry name one source."""
        law = self._source("src_bgb_559", "BGB")
        assert SourceRegistry.resolve_together({"src_bgb_559": law}, {"src_bgb_559": replace(law)}) == {"src_bgb_559": law}

    def test_an_id_in_both_with_different_content_fails(self):
        """The citation shown would depend on which registry was asked first."""
        with pytest.raises(CostDataError, match="src_bgb_559"):
            SourceRegistry.resolve_together({"src_bgb_559": self._source("src_bgb_559", "BGB")}, {"src_bgb_559": self._source("src_bgb_559", "other")})

    def test_a_result_resolves_the_sources_of_both_registries(self, database, catalog):
        """A device price's source and a subsidy scheme's source are both found."""
        result = EconomicEvaluator(database, PARAMETERS, catalog).evaluate(make_inputs(), Perspective(id="net", installation_context=InstallationContext.BROWNFIELD))
        assert result.source_resolver is not None
        assert {"src_expert_engine_defaults", "src_kfw_358"} <= set(result.source_resolver)

    def test_validate_reports_an_id_both_shipped_registries_hold_differently(self, tmp_path):
        """A subsidy registry redefining a cost-database id fails `python -m hisim.economics validate`."""
        subsidy_directory = tmp_path / "subsidy_catalog"
        shutil.copytree(SubsidyCatalog.DEFAULT_PATH, subsidy_directory)
        registry = json.loads((subsidy_directory / "sources.json").read_text(encoding="utf-8"))
        clash = dict(registry["sources"][0], id="src_expert_engine_defaults")
        registry["sources"].append(clash)
        (subsidy_directory / "sources.json").write_text(json.dumps(registry), encoding="utf-8")
        report = validate_all(subsidy_base_path=os.fspath(subsidy_directory))
        assert any("src_expert_engine_defaults" in error for error in report.errors)
        assert validate_all().ok


class TestModernizationLevyCitesItsRuleAndBasis:
    """The levy cites one record per parameter of its rule and the records of its basis."""

    def test_the_parameters_are_recorded_as_numbers_and_strings(self):
        """A permanent duration is a word, the §559e list its sorted names, every number a float with its unit."""
        values = ModernizationLevyParameters(heating_measure_component_types=frozenset({"HEAT_PUMP", "DISTRICT_HEATING"})).recorded_values()
        assert values[0] == ("levy_rate_per_year", 0.08, "1/a")
        assert ("duration_in_years", "permanent", None) in values
        assert ("heating_measure_component_types", "DISTRICT_HEATING,HEAT_PUMP", None) in values
        assert ("duration_in_years", 10.0, "a") in ModernizationLevyParameters(duration_in_years=10).recorded_values()
        assert [name for name, _value, _unit in values] == list(ModernizationLevyParameters.UNITS)

    def test_the_shipped_rule_cites_the_allocation_files_block(self):
        """Each record is a database value of the file's modernization_levy block, with its sources and rating."""
        records = DE2024Ruleset.load().levy_rule_records()
        assert len(records) == len(ModernizationLevyParameters.UNITS)
        assert records[0] == ParameterProvenance(
            parameter="allocation_DE_2024.modernization_levy.levy_rate_per_year",
            value=0.08,
            origin=ParameterOrigin.DATABASE_ENTRY,
            data_file="allocation_DE_2024.json#modernization_levy",
            source_ids=("src_bgb_559", "src_co2kostaufg", "src_betrkv"),
            unit="1/a",
            evidence_class=EvidenceClass.JUDGEMENT,
            author=EvidenceAuthor.HUMAN,
        )

    def test_a_rule_built_in_python_is_an_in_memory_definition_and_no_levy_records_nothing(self):
        """No file stands behind a test ruleset; the non-German fallback and an owner-occupier have no levy rule."""
        assert {record.origin for record in DE2024Ruleset().levy_rule_records()} == {ParameterOrigin.IN_MEMORY_DEFINITION}
        assert not DE2024Ruleset(apply_modernization_levy=False).levy_rule_records()
        assert not OwnerOccupierRuleset().levy_rule_records()

    def test_the_basis_is_the_year_zero_purchase_every_subsidy_and_the_credit(self):
        """The docstring's example: maintenance and later investments are not part of it."""
        entries = [
            _entry(0, CostCategory.INVESTMENT, 16000.0, (3, 4)),
            _entry(0, CostCategory.PLANNING, 500.0, (3,)),
            _entry(2, CostCategory.SUBSIDY, -900.0, (9,)),
            _entry(5, CostCategory.MAINTENANCE, 100.0, (6,)),
            _entry(4, CostCategory.REPLACEMENT, 800.0, (7,)),
        ]
        assert ModernizationLevySubjectBasis.basis_provenance_ids(entries, [11]) == (3, 4, 9, 11)
        assert not ModernizationLevySubjectBasis.basis_provenance_ids([], [])

    def test_both_legs_of_the_levy_cite_the_context_records(self):
        """The tenant's payment and the landlord's receipt are one amount from one computation."""
        context = AllocationContext(horizon_years=3, modernization_cost_in_euro=UncertainValue.exact(20000.0), levy_provenance_ids=(2, 5))
        entries = DE2024Ruleset().modernization_levy_entries(context)
        assert len(entries) == 6 and {entry.provenance_ids for entry in entries} == {(2, 5)}

    def test_an_evaluated_levy_cites_the_rule_the_purchase_the_subsidies_and_the_credit(self, database, catalog):
        """End to end on the landlord view of the report fixture."""
        view = Perspective(id="landlord", installation_context=InstallationContext.BROWNFIELD, actor_scope=ActorScope.LANDLORD, subsidy_mode=SubsidyMode.full())
        result = EconomicEvaluator(database, PARAMETERS, catalog).evaluate(make_inputs(), view)
        cited = _parameters_cited(result, CostCategory.MODERNIZATION_LEVY)
        assert "allocation_DE_2024.modernization_levy.levy_rate_per_year" in cited
        assert "allocation_DE_2024.modernization_levy.heating_cap_in_euro_per_m2_per_month" in cited
        assert "HeatPump.investment_cost_override_in_euro" in cited
        assert any(parameter.startswith("subsidy.") for parameter in cited)
        assert any(parameter.startswith("devices_DE.GAS_HEATER") for parameter in cited)


class TestReplacementReserveCitesItsFlowsAndTheDiscounting:
    """The reserve levels the replacements with the interest rate over the horizon, and cites all three."""

    def test_the_entries_cite_the_flows_and_the_interest_rate_and_horizon(self):
        """The records of the discounting parameters are added to the flows' records."""
        ledger = ProvenanceLedger()
        parameters = EconomicParameters(observation_period_in_years=3)
        entries = build_replacement_reserve_entries([(2, UncertainValue.exact(1000.0))], parameters, 3, [7, 1], ledger)
        discounting = [EngineDefaults.record(ledger, parameters, parameter) for parameter in EngineDefaults.DISCOUNTING_PARAMETERS]
        assert len(entries) == 3
        assert {entry.provenance_ids for entry in entries} == {tuple(sorted({7, 1, *discounting}))}

    def test_an_evaluated_reserve_cites_the_replaced_price_life_and_rate(self, database):
        """End to end on the operating view of the report fixture, where only the heat pump is replaced in the horizon."""
        result = EconomicEvaluator(database, PARAMETERS).evaluate(make_inputs(), Perspective(id="operating", installation_context=InstallationContext.OPERATING_ONLY))
        cited = _parameters_cited(result, CostCategory.REPLACEMENT_RESERVE)
        assert {
            "parameters.interest_rate",
            "parameters.observation_period_in_years",
            "parameters.investment_price_escalation_rate",
            "HeatPump.investment_cost_override_in_euro",
            "HeatPump.lifetime_override_in_years",
        } <= cited

    def test_a_staged_reserve_omits_dropped_stage_0_replacements(self, database):
        """A stage-0 replacement falling after stage 1 starts is dropped from the reserve and must not be cited."""
        view = Perspective(id="operating", installation_context=InstallationContext.OPERATING_ONLY)
        stages = [Stage(inputs=make_inputs(), from_year=0, label="reference"), Stage(inputs=make_inputs(investment=20000.0), from_year=3, label="package")]
        result = StagedEvaluator(database).evaluate(stages, PARAMETERS, view, None, plan_start_year=2027)
        reserve = [entry for entry in result.plan.timeline.entries if entry.category is CostCategory.REPLACEMENT_RESERVE]
        assert reserve and len({entry.provenance_ids for entry in reserve}) == 1 and result.ledger is not None
        records = [result.ledger.get(record_id) for record_id in reserve[0].provenance_ids]
        prices = {record.value for record in records if record.parameter == "HeatPump.investment_cost_override_in_euro"}
        assert {price.best_estimate for price in prices if isinstance(price, UncertainValue)} == {20000.0}
        assert {"parameters.interest_rate", "parameters.observation_period_in_years"} <= {record.parameter for record in records}

    def test_a_staged_reserve_cites_every_surviving_stages_replacements(self, database):
        """When stage 0 has a replacement before stage 1 starts and stage 1 has one after, both surviving flows are cited."""
        view = Perspective(id="operating", installation_context=InstallationContext.OPERATING_ONLY)
        early = make_inputs(investment=16000.0)
        early.cost_facts[0] = replace(early.cost_facts[0], facts=replace(early.cost_facts[0].facts, lifetime_override_in_years=2.0))
        stages = [Stage(inputs=early, from_year=0, label="reference"), Stage(inputs=make_inputs(investment=20000.0), from_year=3, label="package")]
        result = StagedEvaluator(database).evaluate(stages, PARAMETERS, view, None, plan_start_year=2027)
        reserve = [entry for entry in result.plan.timeline.entries if entry.category is CostCategory.REPLACEMENT_RESERVE]
        assert reserve and len({entry.provenance_ids for entry in reserve}) == 1 and result.ledger is not None
        records = [result.ledger.get(record_id) for record_id in reserve[0].provenance_ids]
        prices = {record.value for record in records if record.parameter == "HeatPump.investment_cost_override_in_euro"}
        assert {price.best_estimate for price in prices if isinstance(price, UncertainValue)} == {16000.0, 20000.0}


class TestCo2DamageCitesTheDamageCostAndTheEmissions:
    """The damage is the damage cost times every carrier's emission factor times its purchase."""

    def test_the_entries_cite_the_damage_cost_and_every_carriers_records(self):
        """Every year's mass sums the carriers, so every entry cites all of them."""
        ledger = ProvenanceLedger()
        parameters = EconomicParameters(observation_period_in_years=2)
        co2 = LifecycleCo2Result(operational_co2_by_year_in_kg=[0.0, 100.0, 100.0])
        carriers = [CarrierEmissions("ELECTRICITY", 60.0, 0.3, (4, 1)), CarrierEmissions("NATURAL_GAS", 40.0, 0.2, (5, 1))]
        entries = build_co2_damage_entries(co2, carriers, parameters, 2, ledger)
        damage = EngineDefaults.record(ledger, parameters, EngineParameter.CO2_DAMAGE_COST)
        assert [entry.amount_in_euro for entry in entries] == [UncertainValue.exact(25.0)] * 2
        assert {entry.provenance_ids for entry in entries} == {tuple(sorted({damage, 1, 4, 5}))}

    def test_an_evaluated_damage_cites_each_carriers_emission_factor_and_purchase(self, database):
        """End to end with a gas bill under macroeconomic accounting."""
        inputs = make_inputs()
        inputs.billing.append(BillingDeterminants(carrier=EnergyCarrier.NATURAL_GAS, energy_bought_in_kwh=12000.0))
        view = Perspective(id="macro", installation_context=InstallationContext.BROWNFIELD, accounting=Accounting.MACROECONOMIC)
        result = EconomicEvaluator(database, PARAMETERS).evaluate(inputs, view)
        assert _parameters_cited(result, CostCategory.CO2_DAMAGE) == {
            "parameters.co2_damage_cost_in_euro_per_ton",
            "energy_prices_DE.ELECTRICITY@2026.emission_factor_in_kg_per_kwh",
            "energy_prices_DE.NATURAL_GAS@2026.emission_factor_in_kg_per_kwh",
            "simulation.ELECTRICITY.energy_bought",
            "simulation.NATURAL_GAS.energy_bought",
        }
