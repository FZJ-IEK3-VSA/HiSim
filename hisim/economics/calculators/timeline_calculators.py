"""The calculators that build one perspective's cash-flow timeline, and the order they run in.

Each calculator covers one cost mechanism (the purchase, the maintenance, the energy bills, the loan, ...). It reads the
`TimelineEvaluationContext`, returns its cash-flow entries and adds what else it finds out, such as CO2 masses and
subsidy decisions, to the `TimelineBuildRecord`. `TimelinePipeline` holds the order, says why it matters, and runs them.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial
from types import MappingProxyType
from typing import ClassVar, Dict, Iterable, List, Mapping, Optional, Protocol, Sequence, Tuple

from hisim.contracts.provenance import ParameterOrigin, ParameterProvenance
from hisim.contracts.tariffs import TariffContract
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.actors import ModernizationLevyBasis, ModernizationLevySubjectBasis
from hisim.economics.calculators.co2 import accumulate_embodied_co2, accumulate_operational_emissions, build_co2_damage_entries, finalize_total_co2
from hisim.economics.calculators.context_resolution import CostingInput, DeviceCosting, resolve_device, resolve_replaced_asset
from hisim.economics.calculators.energy import EnergyFlowResult, build_energy_flows
from hisim.economics.calculators.escalation import EscalationRecords, RecordedRate, escalation_factor, resolve_investment_escalation_rate
from hisim.economics.calculators.financing_application import LoanTermRecords, build_financing_flows, compute_year0_net_investment
from hisim.economics.calculators.investment import InvestmentSchedule, build_investment_schedule
from hisim.economics.calculators.maintenance import build_maintenance_entries
from hisim.economics.calculators.reserve import build_replacement_reserve_entries
from hisim.economics.calculators.subsidy_application import SubsidizedPurchase, SubsidyRun, build_subsidy_flows, solve_subsidies
from hisim.economics.calculators.year_zero_price_level import YearZeroPriceLevel
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.database import CostDatabase
from hisim.economics.engine_defaults import EngineDefaults, EngineParameter
from hisim.economics.facts import BillingDeterminants, ExistingAssetRegister, QuotedPurchase, StageStart, SubjectCostFacts
from hisim.economics.parameters import EconomicParameters
from hisim.economics.perspectives import Perspective
from hisim.economics.provenance import ProvenanceLedger
from hisim.economics.result_records import EmbodiedCo2Basis, LifecycleCo2Result
from hisim.economics.results import AnywayBasisKinds, AnywayCredit
from hisim.economics.subsidies import SubsidyDecision
from hisim.economics.timeline import CashFlowEntry, CashFlowTimeline, CostCategory


@dataclass(frozen=True)
class TimelineEvaluationContext:
    """What every timeline calculator of one evaluation reads: subjects, bills, prices, parameters and plan facts.

    Nothing in it changes while the calculators run; what they collect is on the `TimelineBuildRecord`. So one context
    can be evaluated again and gives the same timeline.
    """

    database: CostDatabase
    parameters: EconomicParameters
    perspective: Perspective
    price_basis_year: int
    #: The calendar year of the timeline's year 0. Register assets are aged at it, and the timeline is in its money.
    ageing_reference_year: int
    cost_facts: Sequence[SubjectCostFacts]
    existing_assets: Optional[ExistingAssetRegister]
    billing: Sequence[BillingDeterminants]
    tariff_contracts: Mapping[EnergyCarrier, TariffContract]
    simulated_period_fraction: float
    quoted_purchases: Sequence[QuotedPurchase]
    stage_start: StageStart
    #: Whether the anyway credit is an entry of the timeline. A staged plan pays every renewal in its reference and books
    #: none; the credit then only lowers the basis of the modernization levy.
    book_anyway_credit: bool
    #: What the subsidies of all purchases share; None when no subsidy is booked.
    subsidy_run: Optional[SubsidyRun]

    @property
    def horizon(self) -> int:
        """Observation period in years."""
        return self.parameters.observation_period_in_years


@dataclass(frozen=True)
class TimelineBuildResult:
    """One perspective's cash-flow timeline and everything else its calculators found out.

    `TimelineBuildRecord.finish` makes it after the last calculator. Its timeline takes no further entry.
    """

    timeline: CashFlowTimeline
    decisions: Tuple[SubsidyDecision, ...]
    co2_result: LifecycleCo2Result
    sunk_cost: UncertainValue
    basis: ModernizationLevyBasis
    #: The ledger ids of the sunk cost, per subject whose replaced asset it writes off.
    sunk_cost_provenance_ids_by_subject: Mapping[str, Tuple[int, ...]]
    #: Per-carrier flexibility value before the projection clamps it, for the plausibility panel.
    raw_flexibility_value_by_carrier: Mapping[str, float]
    #: One record per subject whose anyway credit was booked, carrying its share, basis and kind.
    anyway_credits: Mapping[str, AnywayCredit]
    #: The tariff contracts the energy calculator actually billed under, for the assumptions
    #: record the report's assumptions section publishes.
    tariffs_applied: Tuple[TariffContract, ...]
    #: Every scheduled replacement as ``(subject, year, nominal escalated amount)``, in the order
    #: the subjects were processed. The same flows the OPERATING_ONLY reserve is levelized from,
    #: carried *per subject* because the staged evaluator re-dates them to the year the stage that
    #: bought the subject starts in and has to know whose flow each one is. Collected under every
    #: perspective, including the ones that carry the REPLACEMENT entries themselves.
    replacement_flows: Tuple[Tuple[str, int, UncertainValue], ...]
    #: Per-subject provenance ids backing `replacement_flows`, carried onto `LifecycleCostResult`.
    replacement_flow_provenance_ids: Mapping[str, Tuple[int, ...]]


class TimelineBuildRecord:
    """What the calculators of one evaluation collect: the entries, the inputs they read and every other figure.

    `TimelinePipeline.run` starts one, books every calculator's entries in it and finishes it. The calculators add
    their other figures through the `record_...` methods, one for each total, and read what earlier calculators left.
    The ledger, the escalation rates and the price level belong to it because they learn while the calculators run:
    which input was read, and at which rate each subject and carrier is moved into the money of year 0.
    """

    def __init__(self, context: TimelineEvaluationContext, ledger: ProvenanceLedger) -> None:
        """Start without an entry and with every sum at zero.

        Args:
            context: The evaluation; its parameters, database and years give the rates and the price level.
            ledger: The evaluation's provenance ledger; every input a calculator reads is recorded in it.
        """
        self.ledger = ledger
        self.rates = EscalationRecords(ledger, context.parameters, context.database)
        self.level = YearZeroPriceLevel(
            years=context.ageing_reference_year - context.price_basis_year,
            parameters=context.parameters,
            database=context.database,
            price_basis_year=context.price_basis_year,
            ledger=ledger,
        )
        self.timeline = CashFlowTimeline()
        self.decisions: List[SubsidyDecision] = []
        #: The ledger ids behind the terms of a subsidized loan, by scheme; the loan cites them.
        self.loan_term_input_ids: Dict[str, Tuple[int, ...]] = {}
        #: The bills; empty until the energy calculator has run.
        self.energy = EnergyFlowResult()
        self.replacement_flows: List[Tuple[str, int, UncertainValue]] = []
        self.replacement_flow_provenance_ids: Dict[str, Tuple[int, ...]] = {}
        #: The CO2 masses; `finish` adds up their total.
        self.co2_result = LifecycleCo2Result(operational_co2_by_year_in_kg=[0.0] * (context.horizon + 1))
        self._sunk_cost = UncertainValue.ZERO
        self._sunk_cost_provenance_ids: Dict[str, Tuple[int, ...]] = {}
        self._anyway_credits: Dict[str, AnywayCredit] = {}
        #: What each subject adds to the basis of the modernization levy, in the order recorded.
        self._levy_contributions: List[ModernizationLevySubjectBasis] = []

    def book(self, entries: Iterable[CashFlowEntry]) -> None:
        """Append one calculator's entries to the timeline, in the order given."""
        self.timeline.extend(entries)

    def record_subject(self, costing: DeviceCosting, asset_rate: RecordedRate, replaced: bool) -> None:
        """Make a costed subject known to the price level and to the levy basis.

        Args:
            costing: The subject's costing.
            asset_rate: The rate its price escalates with.
            replaced: Whether it is bought again inside the horizon.
        """
        self.level.add_subject(costing, asset_rate, replaced=replaced)
        self._levy_contributions.append(
            ModernizationLevySubjectBasis(subject=costing.subject, asset_class_name=costing.facts.asset_class.name)
        )

    def record_modernization_cost(self, subject: str, amount_in_euro: UncertainValue) -> None:
        """Add a nominal euro band to the modernization cost of `subject`."""
        self._levy_contributions.append(ModernizationLevySubjectBasis(subject=subject, modernization_cost_in_euro=amount_in_euro))

    def record_avoided_maintenance(self, subject: str, amount_in_euro: UncertainValue, provenance_ids: Tuple[int, ...]) -> None:
        """Add an anyway credit, as a positive nominal euro band, to what the levy basis deducts for `subject`."""
        self._levy_contributions.append(
            ModernizationLevySubjectBasis(
                subject=subject, avoided_maintenance_in_euro=amount_in_euro, avoided_maintenance_provenance_ids=provenance_ids
            )
        )

    def record_anyway_credit(self, subject: str, credit: AnywayCredit) -> None:
        """Keep the share and the basis behind the credit booked for `subject`."""
        self._anyway_credits[subject] = credit

    def record_sunk_cost(self, subject: str, amount_in_euro: UncertainValue, provenance_ids: Tuple[int, ...]) -> None:
        """Add what is written off of the asset that `subject` replaces."""
        self._sunk_cost = self._sunk_cost + amount_in_euro
        self._sunk_cost_provenance_ids[subject] = ProvenanceLedger.union_of_ids(
            (self._sunk_cost_provenance_ids.get(subject, ()), provenance_ids)
        )

    def record_embodied_co2(self, costing: DeviceCosting, masses_in_kg: Sequence[float], parameters: EconomicParameters) -> None:
        """Add the embodied CO2 of a subject that is installed at least once, and what the mass is computed from.

        Args:
            costing: The subject's costing.
            masses_in_kg: One mass per installation, in the order they happen.
            parameters: Give the observation period, which decides how many installations count.
        """
        subject = costing.subject
        accumulate_embodied_co2(self.co2_result, subject, masses_in_kg)
        embodied_co2_ids = costing.input_ids.get(CostingInput.EMBODIED_CO2, ())
        if embodied_co2_ids:
            # The mass counts every installation inside the horizon, so it rests on what dates them too.
            horizon_id = EngineDefaults.record(self.ledger, parameters, EngineParameter.OBSERVATION_PERIOD)
            self.co2_result.embodied_provenance_ids_by_subject[subject] = [
                *embodied_co2_ids,
                *costing.ids_of(*DeviceCosting.DATING_INPUTS),
                horizon_id,
            ]
        size = costing.facts.size * costing.facts.count
        if size:
            # The factor and size behind the mass, so the CO2 report can state `factor x size = kg`. The factor is the
            # quotient of the installation's mass and its size; a size of zero has none, so no basis record is written
            # and the report prints the bare mass.
            self.co2_result.embodied_basis_by_subject[subject] = EmbodiedCo2Basis(
                factor_in_kg_per_unit=costing.embodied_co2_kg / size,
                size=size,
                size_unit=costing.facts.size_unit.value,
                per_installation_in_kg=costing.embodied_co2_kg,
                installations=len(masses_in_kg),
            )

    def record_replacements(
        self, subject: str, flows: Iterable[Tuple[int, UncertainValue]], provenance_ids: Tuple[int, ...]
    ) -> None:
        """Add the replacements of `subject`: year and nominal amount in year-0 money, and the records behind them."""
        self.replacement_flows.extend((subject, year, amount) for year, amount in flows)
        if provenance_ids:
            self.replacement_flow_provenance_ids[subject] = ProvenanceLedger.union_of_ids(
                (self.replacement_flow_provenance_ids.get(subject, ()), provenance_ids)
            )

    def record_subsidies(self, decision: SubsidyDecision, loan_term_input_ids: Mapping[str, Tuple[int, ...]]) -> None:
        """Add the decision of one purchase and the records behind the terms of the loan it was granted, by scheme."""
        self.decisions.append(decision)
        for scheme_id, ids in loan_term_input_ids.items():
            self.loan_term_input_ids[scheme_id] = ProvenanceLedger.union_of_ids((self.loan_term_input_ids.get(scheme_id, ()), ids))

    def record_energy(self, energy: EnergyFlowResult, horizon: int) -> None:
        """Keep the bills and add the CO2 of the energy bought in the years 1..`horizon`."""
        self.energy = energy
        accumulate_operational_emissions(energy, self.co2_result, horizon)

    def move_to_year_zero_money(self) -> None:
        """Move every entry booked so far from the money of the price basis year into that of year 0.

        Changes nothing when both are the same calendar year.
        """
        self.level.add_energy(self.energy.tariffs_applied, self.energy.raw_flexibility_value_by_carrier)
        self.timeline = self.level.timeline(self.timeline)

    def finish(self) -> TimelineBuildResult:
        """Add up the CO2 total and the levy basis and return the result.

        Call it after the last calculator: the repayment grant of a loan is a SUBSIDY entry and lowers the levy basis.
        """
        finalize_total_co2(self.co2_result)
        return TimelineBuildResult(
            timeline=self.timeline.fixed(),
            decisions=tuple(self.decisions),
            co2_result=self.co2_result,
            sunk_cost=self._sunk_cost,
            basis=ModernizationLevyBasis.of_contributions(self._levy_contributions, self.timeline.entries),
            sunk_cost_provenance_ids_by_subject=MappingProxyType(self._sunk_cost_provenance_ids),
            raw_flexibility_value_by_carrier=MappingProxyType(self.energy.raw_flexibility_value_by_carrier),
            anyway_credits=MappingProxyType(self._anyway_credits),
            tariffs_applied=tuple(self.energy.tariffs_applied),
            replacement_flows=tuple(self.replacement_flows),
            replacement_flow_provenance_ids=MappingProxyType(self.replacement_flow_provenance_ids),
        )


@dataclass(frozen=True)
class SubjectCostingContext:
    """One costed subject as every per-subject calculator reads it.

    `gross_investment` is that of the costing, in euro at prices of the price basis year. `schedule` holds the purchase,
    the replacements and the residual value; two calculators book it, because the anyway credit goes between the
    purchase and the rest. `subsidy_decision` is None for a unit the house keeps and when no subsidy is booked.
    """

    costing: DeviceCosting
    gross_investment: UncertainValue
    asset_rate: RecordedRate
    schedule: InvestmentSchedule
    subsidy_decision: Optional[SubsidyDecision]


def cost_subject(context: TimelineEvaluationContext, subject_facts: SubjectCostFacts, ledger: ProvenanceLedger) -> DeviceCosting:
    """Price one subject under the evaluation's prices and dates.

    The subsidies are decided on this costing before the timeline is built, and the timeline is built on it, so both
    see the same amounts. The two record it in different ledgers.

    Args:
        context: The evaluation's context.
        subject_facts: The subject's name and cost facts.
        ledger: The ledger the costing and its inputs are recorded in.

    Returns:
        The costed subject.
    """
    return resolve_device(
        subject=subject_facts.subject,
        facts=subject_facts.facts,
        context=context.perspective.installation_context,
        existing_assets=context.existing_assets,
        ledger=ledger,
        database=context.database,
        parameters=context.parameters,
        price_basis_year=context.price_basis_year,
        ageing_reference_year=context.ageing_reference_year,
    )


def resolve_subject(
    subject_facts: SubjectCostFacts,
    subsidy_decision: Optional[SubsidyDecision],
    context: TimelineEvaluationContext,
    build: TimelineBuildRecord,
) -> SubjectCostingContext:
    """Price one subject and schedule its investment, before the per-subject calculators run on it.

    Also records the subject on `build`: later shifts of its amounts read its rate, and the levy records stand in the
    order of the cost facts.

    Args:
        subject_facts: The subject's name and cost facts.
        subsidy_decision: What was decided for its purchase, or None.
        context: The evaluation's context.
        build: The build record.

    Returns:
        The costed subject with its investment schedule.
    """
    costing = cost_subject(context, subject_facts, build.ledger)
    asset_rate = build.rates.investment(costing.facts.asset_class)
    gross_investment = costing.gross_investment
    schedule = build_investment_schedule(
        costing, gross_investment, asset_rate, context.horizon, context.perspective.includes_investments
    )
    build.record_subject(costing, asset_rate, replaced=bool(schedule.reserve_flows))
    return SubjectCostingContext(
        costing=costing,
        gross_investment=gross_investment,
        asset_rate=asset_rate,
        schedule=schedule,
        subsidy_decision=subsidy_decision,
    )


class SubjectTimelineCalculator(Protocol):
    """Strategy for one cost mechanism of a single subject, such as its maintenance or its subsidies.

    A calculator keeps no state of its own. It returns its cash-flow entries, which `TimelinePipeline` books in the order
    given, and adds everything else it finds out to the build record through its `record_...` methods.
    """

    def calculate(
        self,
        subject_ctx: SubjectCostingContext,
        context: TimelineEvaluationContext,
        build: TimelineBuildRecord,
    ) -> Sequence[CashFlowEntry]:
        """Return this calculator's entries for one subject and record side outputs on `build`."""


class SystemTimelineCalculator(Protocol):
    """Strategy for one cost mechanism of the whole house, such as the energy bills or the loan.

    Runs once, after every subject is costed; otherwise the same contract as `SubjectTimelineCalculator`.
    """

    def calculate(
        self,
        context: TimelineEvaluationContext,
        build: TimelineBuildRecord,
    ) -> Sequence[CashFlowEntry]:
        """Return this calculator's whole-system entries and record side outputs on `build`."""


class InvestmentYearZeroCalculator:
    """Strategy for one subject's purchase in year 0 and for what its investment schedule means besides cash flows.

    Records the modernization cost, the embodied CO2 of every installation and the dated replacement amounts on the
    build record. The entries of the replacements themselves come from `InvestmentRenewalCalculator`.
    """

    def calculate(
        self,
        subject_ctx: SubjectCostingContext,
        context: TimelineEvaluationContext,
        build: TimelineBuildRecord,
    ) -> Sequence[CashFlowEntry]:
        """Record the schedule's cost, CO2 and replacement amounts and return the subject's year-0 entries."""
        costing = subject_ctx.costing
        subject = costing.subject
        schedule = subject_ctx.schedule
        # The cost a rent increase rests on is that of the year the plan buys in. A price level that moves nothing is 1.0.
        for addend in schedule.modernization_cost_addends:
            in_year_zero_money = addend.scale(build.level.purchase(subject))
            build.record_modernization_cost(subject, in_year_zero_money.scale(context.stage_start.price_level(subject)))

        if schedule.embodied_co2_addends:
            build.record_embodied_co2(costing, schedule.embodied_co2_addends, context.parameters)

        replacement_level = build.level.factor(subject_ctx.asset_rate.rate)
        build.record_replacements(
            subject,
            [(year, amount.scale(replacement_level)) for year, amount in schedule.reserve_flows],
            schedule.reserve_provenance_ids,
        )
        return schedule.year_zero_entries


class ReplacedAssetCalculator:
    """Strategy for a replaced existing asset's sunk cost and anyway-cost credit.

    The anyway credit is the avoided cost of a replacement that was due anyway. Records the written-off sunk cost and the
    avoided maintenance the modernization levy deducts. Where the context books the credit, it also records the share and
    the basis behind it and returns the credit's entry; a staged plan books none.
    """

    def calculate(
        self,
        subject_ctx: SubjectCostingContext,
        context: TimelineEvaluationContext,
        build: TimelineBuildRecord,
    ) -> Sequence[CashFlowEntry]:
        """Record the sunk cost and the anyway credit of a replaced asset and return the credit's entry if it is booked."""
        costing = subject_ctx.costing
        if not context.perspective.includes_investments or not costing.is_new_investment or costing.replaced_asset is None:
            return ()
        subject = costing.subject
        replaced_outcome = resolve_replaced_asset(
            costing=costing,
            # The coupled-cost credit is a share of what this measure costs; a stated purchase price (a reader's
            # quote) is that cost. The like-for-like credit reads the replaced asset's own price and is not touched by it.
            gross=costing.purchased_gross,
            database=context.database,
            parameters=context.parameters,
            price_basis_year=context.price_basis_year,
            ledger=build.ledger,
            ageing_reference_year=context.ageing_reference_year,
        )
        build.record_sunk_cost(subject, replaced_outcome.sunk_cost, replaced_outcome.sunk_cost_provenance_ids)
        credit_entry = replaced_outcome.credit_entry
        if credit_entry is None:
            return ()

        replaced_rate = resolve_investment_escalation_rate(
            costing.replaced_asset.asset_class, context.parameters, context.database
        ).rate
        like_for_like = replaced_outcome.credit_basis_kind == AnywayBasisKinds.LIKE_FOR_LIKE
        credit_factor = build.level.add_credit(subject, like_for_like=like_for_like, replaced_rate=replaced_rate)
        # An avoided replacement escalates at the old asset's rate up to the stage's year; a share of the measure's cost
        # is booked at the measure's price level. Both are 1.0 for a stage of year 0.
        stage_start = context.stage_start
        stage_level = escalation_factor(replaced_rate, stage_start.from_year) if like_for_like else stage_start.price_level(subject)
        # The avoided maintenance share is a deduction of the law, not a flow of the plan, so it is recorded either way.
        build.record_avoided_maintenance(
            subject, replaced_outcome.credit_amount.scale(credit_factor).scale(stage_level), credit_entry.provenance_ids
        )
        if not context.book_anyway_credit:
            return ()
        build.record_anyway_credit(
            subject,
            AnywayCredit(
                share=replaced_outcome.anyway_share,
                # The cost the share was applied to and what that cost is: the like-for-like and the coupled-cost
                # branch credit different quantities.
                basis_in_euro=replaced_outcome.credit_basis_in_euro * credit_factor,
                basis_kind=replaced_outcome.credit_basis_kind,
            ),
        )
        return (credit_entry,)


class InvestmentRenewalCalculator:
    """Strategy for one subject's replacements inside the horizon and its residual value at the end.

    A calculator of its own because the anyway credit goes between the year-0 purchase and these entries.
    """

    def calculate(
        self,
        subject_ctx: SubjectCostingContext,
        context: TimelineEvaluationContext,
        build: TimelineBuildRecord,
    ) -> Sequence[CashFlowEntry]:
        """Return the replacement entries by year, then the residual value if there is one."""
        del context, build
        schedule = subject_ctx.schedule
        if schedule.residual_entry is None:
            return schedule.replacement_entries
        return (*schedule.replacement_entries, schedule.residual_entry)


class MaintenanceCalculator:
    """Strategy for one subject's annual maintenance and fixed operation entries over years 1..T."""

    def calculate(
        self,
        subject_ctx: SubjectCostingContext,
        context: TimelineEvaluationContext,
        build: TimelineBuildRecord,
    ) -> Sequence[CashFlowEntry]:
        """Return the subject's maintenance and fixed operation entries, year by year."""
        return build_maintenance_entries(
            subject_ctx.costing, subject_ctx.gross_investment, build.rates.general(), context.horizon
        )


class SubsidyCalculator:
    """Strategy for the subsidies one new purchase gets; a kept existing asset gets none.

    Records the solver's decision, and the inputs behind a subsidized loan's terms, on the build record, where
    `FinancingCalculator` reads both.
    """

    def calculate(
        self,
        subject_ctx: SubjectCostingContext,
        context: TimelineEvaluationContext,
        build: TimelineBuildRecord,
    ) -> Sequence[CashFlowEntry]:
        """Record what was decided for the subject's purchase and return the subsidy entries."""
        run, decision = context.subsidy_run, subject_ctx.subsidy_decision
        if run is None or decision is None:
            return ()
        purchase = SubsidizedPurchase.at_price_level(subject_ctx.costing, build.level, context.stage_start)
        subsidies = build_subsidy_flows(purchase, decision, run, build.ledger)
        build.record_subsidies(subsidies.decision, subsidies.loan_term_input_ids)
        return subsidies.entries


class QuotedPurchaseCalculator:
    """Strategy for purchases stated as one amount, with no cost facts behind them, such as the quote for an energy audit.

    A quote is already in the money of year 0, so the subject is marked as stated and the move into that money leaves its
    entry alone.
    """

    def calculate(
        self,
        context: TimelineEvaluationContext,
        build: TimelineBuildRecord,
    ) -> Sequence[CashFlowEntry]:
        """Book year-0 investment entries for quoted purchases and update the modernization-levy basis."""
        if not context.perspective.includes_investments:
            return ()
        entries: List[CashFlowEntry] = []
        for purchase in context.quoted_purchases:
            build.level.stated.add(purchase.subject)
            provenance = build.ledger.record(
                ParameterProvenance(
                    parameter=f"{purchase.subject}.quoted_purchase_in_euro",
                    value=purchase.amount_in_euro,
                    origin=ParameterOrigin.CONFIG_OVERRIDE,
                    unit="EUR",
                    detail=purchase.source,
                    source_text=purchase.source,
                )
            )
            entries.append(
                CashFlowEntry(
                    year=0,
                    amount_in_euro=purchase.amount_in_euro,
                    category=CostCategory.INVESTMENT,
                    subject=purchase.subject,
                    provenance_ids=(provenance,),
                )
            )
            build.record_modernization_cost(purchase.subject, purchase.amount_in_euro)
        return entries


class EnergyCalculator:
    """Strategy for the energy bills and feed-in revenues of every carrier over the horizon.

    Records the bills on the build record: the tariffs, the flexibility value and the emissions of each carrier, which the
    move into year-0 money and the CO2 damage read there.
    """

    def calculate(
        self,
        context: TimelineEvaluationContext,
        build: TimelineBuildRecord,
    ) -> Sequence[CashFlowEntry]:
        """Build energy cash flows per carrier and record the bills on `build`."""
        energy_result = build_energy_flows(
            billing=context.billing,
            tariff_contracts=context.tariff_contracts,
            simulated_period_fraction=context.simulated_period_fraction,
            ledger=build.ledger,
            database=context.database,
            parameters=context.parameters,
            price_basis_year=context.price_basis_year,
            horizon=context.horizon,
            macro=context.perspective.is_macroeconomic,
        )
        build.record_energy(energy_result, context.horizon)
        return energy_result.entries


class ReplacementReserveCalculator:
    """Strategy for the replacement reserve, which stands for the investments in the operating view.

    Spreads the replacement amounts of all subjects into equal yearly payments over years 1..T, like a sinking fund.
    """

    def calculate(
        self,
        context: TimelineEvaluationContext,
        build: TimelineBuildRecord,
    ) -> Sequence[CashFlowEntry]:
        """Return the yearly reserve entries; none outside the operating view or without a replacement."""
        if context.perspective.includes_investments or not build.replacement_flows:
            return ()
        reserve_flows = [(year, amount) for _, year, amount in build.replacement_flows]
        reserve_provenance_ids = ProvenanceLedger.union_of_ids(build.replacement_flow_provenance_ids.values())
        return build_replacement_reserve_entries(
            reserve_flows,
            context.parameters,
            context.horizon,
            reserve_provenance_ids,
            build.ledger,
        )


class Co2DamageCalculator:
    """Strategy for the damage cost of the CO2 the house emits in operation, over years 1..T.

    Prices the emissions `EnergyCalculator` recorded at `parameters.co2_damage_cost_in_euro_per_ton`.
    """

    def calculate(
        self,
        context: TimelineEvaluationContext,
        build: TimelineBuildRecord,
    ) -> Sequence[CashFlowEntry]:
        """Return the yearly CO2 damage entries; none outside macroeconomic accounting."""
        if not context.perspective.is_macroeconomic:
            return ()
        return build_co2_damage_entries(
            build.co2_result,
            build.energy.emissions,
            context.parameters,
            context.horizon,
            build.ledger,
        )


class FinancingCalculator:
    """Strategy for the loan: disbursement, repayment grant, interest and principal.

    Its principal is a share of the year-0 investments less the upfront grants on the timeline, and a subsidized loan
    takes its terms from the decisions `SubsidyCalculator` recorded.
    """

    def calculate(
        self,
        context: TimelineEvaluationContext,
        build: TimelineBuildRecord,
    ) -> Sequence[CashFlowEntry]:
        """Record the loan's terms and return its entries; none without a loan or without investments."""
        if context.perspective.financing is None or not context.perspective.includes_investments:
            return ()
        loan = LoanTermRecords.record(
            context.perspective.financing,
            build.decisions,
            build.ledger,
            context.subsidy_run.catalog if context.subsidy_run is not None else None,
            build.loan_term_input_ids,
        )
        return build_financing_flows(loan, compute_year0_net_investment(build.timeline), context.horizon)


class TimelinePipeline:
    """The timeline calculators in the order they run.

    First the subsidies of all purchases are decided together, because the dwelling gets some grants only once. Then each
    subject is priced (`resolve_subject`) and goes through `SUBJECT_CALCULATORS`, in the order of the cost facts. The
    calculators of the whole house follow: `PRICE_BASIS_CALCULATORS`, the move of everything booked so far into the
    money of year 0, and `YEAR_ZERO_CALCULATORS`.

    The order is part of the result. Sums over the timeline add up in entry order, so another order changes the last
    digits of a net present value; and a calculator reads what earlier ones left on the build record:

    - The anyway credit stands between a subject's year-0 purchase and its replacements and residual value.
    - The energy bills are the last entries in the money of the price basis year, so the move comes right after them.
    - The reserve and the loan are computed from amounts in year-0 money. The reserve needs the replacements of every
      subject. The loan comes last: it finances the investments, quoted purchases included, less the upfront grants.
    - The CO2 damage needs the emissions of the energy bills. Its price per ton is the same in every year's money, so for
      its amount it would not matter on which side of the move it stands.
    - The levy basis is read off the finished timeline (`TimelineBuildRecord.finish`), so the loan's repayment grant
      counts as support.
    """

    #: Run for one subject after the other.
    SUBJECT_CALCULATORS: ClassVar[Tuple[SubjectTimelineCalculator, ...]] = (
        InvestmentYearZeroCalculator(),
        ReplacedAssetCalculator(),
        InvestmentRenewalCalculator(),
        MaintenanceCalculator(),
        SubsidyCalculator(),
    )

    #: Run once each after the last subject, before the move into year-0 money.
    PRICE_BASIS_CALCULATORS: ClassVar[Tuple[SystemTimelineCalculator, ...]] = (
        QuotedPurchaseCalculator(),
        EnergyCalculator(),
    )

    #: Run once each after that move.
    YEAR_ZERO_CALCULATORS: ClassVar[Tuple[SystemTimelineCalculator, ...]] = (
        ReplacementReserveCalculator(),
        Co2DamageCalculator(),
        FinancingCalculator(),
    )

    @classmethod
    def run(cls, context: TimelineEvaluationContext, ledger: ProvenanceLedger) -> TimelineBuildResult:
        """Run every calculator and return the finished timeline with its side figures.

        Args:
            context: What the calculators read, the subjects to cost included.
            ledger: The evaluation's provenance ledger; every input that is read is recorded in it.

        Returns:
            The timeline with its side figures, CO2 total and levy basis added up.
        """
        build = TimelineBuildRecord(context, ledger)
        decisions: Mapping[int, SubsidyDecision] = {}
        if context.subsidy_run is not None:
            decisions = solve_subsidies(
                context.cost_facts, partial(cost_subject, context), build.level, context.stage_start, context.subsidy_run
            )
        for position, subject_facts in enumerate(context.cost_facts):
            subject_ctx = resolve_subject(subject_facts, decisions.get(position), context, build)
            for subject_calculator in cls.SUBJECT_CALCULATORS:
                build.book(subject_calculator.calculate(subject_ctx, context, build))
        for calculator in cls.PRICE_BASIS_CALCULATORS:
            build.book(calculator.calculate(context, build))
        build.move_to_year_zero_money()
        for calculator in cls.YEAR_ZERO_CALCULATORS:
            build.book(calculator.calculate(context, build))
        return build.finish()
