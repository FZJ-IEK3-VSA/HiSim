"""The calculators that build one perspective's cash-flow timeline, and the order they run in.

Each calculator covers one cost mechanism (the purchase, the maintenance, the energy bills, the loan, ...): it returns
its cash-flow entries and writes what else it finds out, such as CO2 masses and subsidy decisions, to the shared
`TimelineBuildResult`. `TimelinePipeline` holds the order, says why it matters, and runs them.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, ClassVar, Dict, List, Mapping, Optional, Protocol, Sequence, Tuple

from hisim.contracts.provenance import ParameterOrigin, ParameterProvenance
from hisim.contracts.tariffs import TariffContract
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.actors import ModernizationLevySubjectBasis
from hisim.economics.calculators.categories import nominal_support_from_entries
from hisim.economics.calculators.co2 import accumulate_embodied_co2, accumulate_operational_emissions, build_co2_damage_entries, finalize_total_co2
from hisim.economics.calculators.context_resolution import CostingInput, DeviceCosting, resolve_device, resolve_replaced_asset
from hisim.economics.calculators.energy import CarrierEmissions, build_energy_flows
from hisim.economics.calculators.escalation import EscalationRecords, RecordedRate, escalation_factor, resolve_investment_escalation_rate
from hisim.economics.calculators.financing_application import LoanTermRecords, build_financing_flows, compute_year0_net_investment
from hisim.economics.calculators.investment import InvestmentSchedule, build_investment_schedule
from hisim.economics.calculators.maintenance import build_maintenance_entries
from hisim.economics.calculators.reserve import build_replacement_reserve_entries
from hisim.economics.calculators.subsidy_application import build_subsidy_flows
from hisim.economics.calculators.year_zero_price_level import YearZeroPriceLevel
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.database import CostDatabase
from hisim.economics.engine_defaults import EngineDefaults, EngineParameter
from hisim.economics.facts import BillingDeterminants, ExistingAssetRegister, QuotedPurchase, StageStart
from hisim.economics.parameters import EconomicParameters
from hisim.economics.perspectives import Accounting, InstallationContext, Perspective, SubsidyModeKind
from hisim.economics.provenance import ProvenanceLedger
from hisim.economics.result_records import EmbodiedCo2Basis, LifecycleCo2Result
from hisim.economics.results import AnywayBasisKinds, AnywayCredit
from hisim.economics.subsidies import StagePurchases, SubsidyCatalog, SubsidyContext, SubsidyDecision
from hisim.economics.timeline import CashFlowEntry, CashFlowTimeline, CostCategory

if TYPE_CHECKING:
    from hisim.economics.evaluator import SubjectCostFacts


@dataclass
class ModernizationLevyBasis:
    """The parts the modernization levy is computed from, as nominal, undiscounted euro bands.

    The modernization levy is the share of a landlord's modernization cost that may be passed on to the tenant as a
    rent increase (§559 BGB). `subsidies` is the sum of every SUBSIDY entry on the finished timeline, since §559
    deducts the support actually received. `by_subject` attributes the same money to the measure that produced it,
    because §559e levies heating measures at a different rate and cap than envelope measures; support belonging to no
    single measure (the financing repayment grant) has a record with asset class None, so `by_subject` always adds up
    to the aggregates, which `AllocationContext` checks. `provenance_ids` are the records the three parts are computed
    from (`ModernizationLevySubjectBasis.basis_provenance_ids`).
    """

    modernization_cost: UncertainValue
    subsidies: UncertainValue
    avoided_maintenance: UncertainValue
    provenance_ids: Tuple[int, ...]
    by_subject: List[ModernizationLevySubjectBasis] = field(default_factory=list)


def _levy_basis_by_subject(
    timeline: CashFlowTimeline,
    subjects: Dict[str, ModernizationLevySubjectBasis],
) -> List[ModernizationLevySubjectBasis]:
    """Complete the per-measure levy basis with the support read off the finished timeline.

    Modernization cost and the anyway credit are already on each measure's record; support received is read from the
    finished timeline's SUBSIDY entries, grouped by subject, so it includes the financing repayment grant. Support
    whose subject is not a costed measure gets its own record with asset class None, so the records add up to the
    aggregate exactly.

    Args:
        timeline: The finished, pre-allocation timeline; read only.
        subjects: Per-measure accumulator records in costing order, keyed by subject.

    Returns:
        One record per costed subject in costing order, then one per unattributed support subject in timeline order.
    """
    signed_subsidies: Dict[str, UncertainValue] = {}
    for entry in timeline.entries:
        if entry.category != CostCategory.SUBSIDY:
            continue
        running = signed_subsidies.get(entry.subject, UncertainValue.exact(0.0))
        signed_subsidies[entry.subject] = running + entry.amount_in_euro
    zero = UncertainValue.exact(0.0)
    records = [
        ModernizationLevySubjectBasis(
            subject=record.subject,
            asset_class_name=record.asset_class_name,
            modernization_cost_in_euro=record.modernization_cost_in_euro,
            subsidies_received_in_euro=signed_subsidies.pop(subject, zero).as_revenue(),
            avoided_maintenance_in_euro=record.avoided_maintenance_in_euro,
            avoided_maintenance_provenance_ids=record.avoided_maintenance_provenance_ids,
        )
        for subject, record in subjects.items()
    ]
    records.extend(
        ModernizationLevySubjectBasis(subject=subject, subsidies_received_in_euro=signed.as_revenue())
        for subject, signed in signed_subsidies.items()
    )
    return records


@dataclass
class TimelineBuildResult:
    """One perspective's cash-flow timeline and everything else its calculators find out.

    Filled step by step while `TimelinePipeline` runs, and complete only after `finalize`: until then the CO2 total is
    open and `basis` holds the running sums of the modernization cost and the avoided maintenance, but no support. The
    last three fields only pass figures from one calculator to a later one.
    """

    timeline: CashFlowTimeline
    decisions: List[SubsidyDecision]
    co2_result: LifecycleCo2Result
    sunk_cost: UncertainValue
    basis: ModernizationLevyBasis
    #: The ledger ids of the sunk cost, per subject whose replaced asset it writes off.
    sunk_cost_provenance_ids_by_subject: Dict[str, List[int]] = field(default_factory=dict)
    #: Per-carrier flexibility value before the projection clamps it, for the plausibility panel.
    raw_flexibility_value_by_carrier: Dict[str, float] = field(default_factory=dict)
    #: One record per subject whose anyway credit was booked, carrying its share, basis and kind.
    anyway_credits: Dict[str, AnywayCredit] = field(default_factory=dict)
    #: The tariff contracts the energy calculator actually billed under, for the assumptions
    #: record the report's assumptions section publishes.
    tariffs_applied: List[TariffContract] = field(default_factory=list)
    #: Every scheduled replacement as ``(subject, year, nominal escalated amount)``, in the order
    #: the subjects were processed. The same flows the OPERATING_ONLY reserve is levelized from,
    #: carried *per subject* because the staged evaluator re-dates them to the year the stage that
    #: bought the subject starts in and has to know whose flow each one is. Collected under every
    #: perspective, including the ones that carry the REPLACEMENT entries themselves.
    replacement_flows: List[Tuple[str, int, UncertainValue]] = field(default_factory=list)
    #: Per-subject provenance ids backing `replacement_flows`, carried onto `LifecycleCostResult`.
    replacement_flow_provenance_ids: Dict[str, Tuple[int, ...]] = field(default_factory=dict)
    #: Per-measure levy accumulator records in costing order, finalized into `basis.by_subject`.
    levy_subjects: Dict[str, ModernizationLevySubjectBasis] = field(default_factory=dict, repr=False)
    #: Eligibility/input ledger ids per LOAN_TERMS subsidy scheme, passed from subsidies to financing.
    loan_term_input_ids: Dict[str, Tuple[int, ...]] = field(default_factory=dict, repr=False)
    #: Per-carrier operational emissions produced by the energy calculator, consumed by CO2 damage.
    carrier_emissions: List[CarrierEmissions] = field(default_factory=list, repr=False)

    @classmethod
    def empty(cls, horizon: int) -> "TimelineBuildResult":
        """Return the record before the first calculator: no entry, every sum zero.

        Args:
            horizon: Observation period in years; the operational CO2 gets one figure for each of the years 0..horizon.
        """
        zero = UncertainValue.exact(0.0)
        return cls(
            timeline=CashFlowTimeline(),
            decisions=[],
            co2_result=LifecycleCo2Result(operational_co2_by_year_in_kg=[0.0] * (horizon + 1)),
            sunk_cost=zero,
            basis=ModernizationLevyBasis(
                modernization_cost=zero,
                subsidies=zero,
                avoided_maintenance=zero,
                provenance_ids=(),
            ),
        )

    def get_or_create_levy_subject(self, subject: str) -> ModernizationLevySubjectBasis:
        """Return the levy record of `subject`, adding an empty one if there is none yet."""
        record = self.levy_subjects.get(subject)
        if record is None:
            record = ModernizationLevySubjectBasis(subject=subject)
            self.levy_subjects[subject] = record
        return record

    def record_modernization_cost(self, subject: str, addend: UncertainValue) -> None:
        """Add a nominal euro band to the modernization cost of `subject` and to the total."""
        self.basis.modernization_cost = self.basis.modernization_cost + addend
        levy_subject = self.get_or_create_levy_subject(subject)
        levy_subject.modernization_cost_in_euro = levy_subject.modernization_cost_in_euro + addend

    def finalize(self) -> None:
        """Add up the CO2 total and complete the levy basis with the support read off the finished timeline.

        Runs after the last calculator: a loan's repayment grant is a SUBSIDY entry of `FinancingCalculator` and counts
        as support, in nominal euros received.
        """
        finalize_total_co2(self.co2_result)
        avoided_ids = [
            record_id
            for subject in self.levy_subjects.values()
            for record_id in subject.avoided_maintenance_provenance_ids
        ]
        self.basis = ModernizationLevyBasis(
            modernization_cost=self.basis.modernization_cost,
            subsidies=nominal_support_from_entries(self.timeline.entries),
            avoided_maintenance=self.basis.avoided_maintenance,
            provenance_ids=ModernizationLevySubjectBasis.basis_provenance_ids(self.timeline.entries, avoided_ids),
            by_subject=_levy_basis_by_subject(self.timeline, self.levy_subjects),
        )


@dataclass(frozen=True)
class TimelineEvaluationContext:
    """What every timeline calculator of one evaluation reads: prices, parameters, perspective, bills and plan facts.

    No field is ever exchanged, but three of the objects collect data while the calculators run: `ledger` and `rates`
    record the inputs that are read, and `level` learns each subject's and each carrier's rate, which it needs to move
    the entries into the money of year 0.
    """

    database: CostDatabase
    parameters: EconomicParameters
    subsidy_catalog: Optional[SubsidyCatalog]
    perspective: Perspective
    ledger: ProvenanceLedger
    rates: EscalationRecords
    level: YearZeroPriceLevel
    price_basis_year: int
    ageing_reference_year: int
    existing_assets: Optional[ExistingAssetRegister]
    billing: List[BillingDeterminants]
    tariff_contracts: Dict[EnergyCarrier, TariffContract]
    simulated_period_fraction: float
    subsidy_context: SubsidyContext
    stage_purchases: StagePurchases
    quoted_purchases: Sequence[QuotedPurchase]
    stage_start: StageStart
    book_anyway_credit: bool
    #: Index of a subject in the cost facts -> its subsidy decision, for the grants a dwelling gets only once. They are
    #: decided over all subjects together before the first calculator runs; empty when no subsidy is booked.
    dwelling_decisions: Mapping[int, SubsidyDecision] = field(default_factory=dict)

    @property
    def horizon(self) -> int:
        """Observation period in years."""
        return self.parameters.observation_period_in_years

    @property
    def installation_context(self) -> InstallationContext:
        """Installation context of the evaluated perspective."""
        return self.perspective.installation_context

    @property
    def include_investment(self) -> bool:
        """Whether investment, replacement, residual and subsidy flows are included."""
        return self.installation_context != InstallationContext.OPERATING_ONLY

    @property
    def is_macroeconomic(self) -> bool:
        """Whether macroeconomic accounting applies (suppresses subsidies, adds CO2 damage)."""
        return self.perspective.accounting == Accounting.MACROECONOMIC

    @property
    def books_subsidies(self) -> bool:
        """Whether a new purchase can get a subsidy: not without investments, in macroeconomic accounting or in mode NONE.

        A subsidy is a transfer and no cost to society, so macroeconomic accounting leaves it out.
        """
        return self.include_investment and not self.is_macroeconomic and self.perspective.subsidy_mode.kind != SubsidyModeKind.NONE

    @property
    def financed_share(self) -> float:
        """Share of the year-0 net investment a loan pays, on which the solver values a repayment grant (1.0 without a plan)."""
        return self.perspective.financing.financed_share if self.perspective.financing is not None else 1.0


@dataclass(frozen=True)
class SubjectCostingContext:
    """One costed subject as every per-subject calculator reads it.

    `subject_index` is its position in the cost facts. `booked_price_level` is the price level, relative to year 0, at
    which a staged plan books the purchase (1.0 in year 0), and `is_booked_later` says whether the plan states one.
    `schedule` holds the purchase, the replacements and the residual value; two calculators book it, because the anyway
    credit goes between the purchase and the rest.
    """

    subject_index: int
    costing: DeviceCosting
    asset_rate: RecordedRate
    schedule: InvestmentSchedule
    booked_price_level: float
    is_booked_later: bool


def resolve_subject(
    subject_index: int,
    subject_facts: "SubjectCostFacts",
    context: TimelineEvaluationContext,
    build: TimelineBuildResult,
) -> SubjectCostingContext:
    """Price one subject and schedule its investment, before the per-subject calculators run on it.

    Also enters the subject's rate in `context.level`, which every later shift of its amounts reads, and its asset class
    in the levy basis of `build`, so that the levy records stand in the order of the cost facts.

    Args:
        subject_index: Position of the subject in the cost facts, from 0.
        subject_facts: The subject's name and cost facts.
        context: The evaluation's context; its `ledger`, `rates` and `level` record the subject.
        build: The build record; gets the subject's levy record.

    Returns:
        The costed subject with its investment schedule.
    """
    costing = resolve_device(
        subject=subject_facts.subject,
        facts=subject_facts.facts,
        context=context.installation_context,
        existing_assets=context.existing_assets,
        ledger=context.ledger,
        database=context.database,
        parameters=context.parameters,
        price_basis_year=context.price_basis_year,
        ageing_reference_year=context.ageing_reference_year,
    )
    asset_rate = context.rates.investment(costing.facts.asset_class)
    schedule = build_investment_schedule(costing, costing.gross_investment, asset_rate, context.horizon, context.include_investment)
    context.level.add_subject(costing, asset_rate, replaced=bool(schedule.reserve_flows))
    levy_subject = build.get_or_create_levy_subject(costing.subject)
    levy_subject.asset_class_name = costing.facts.asset_class.name
    return SubjectCostingContext(
        subject_index=subject_index,
        costing=costing,
        asset_rate=asset_rate,
        schedule=schedule,
        booked_price_level=context.stage_start.price_level(costing.subject),
        is_booked_later=costing.subject in context.stage_start.booked_price_levels,
    )


class SubjectTimelineCalculator(Protocol):
    """Strategy for one cost mechanism of a single subject, such as its maintenance or its subsidies.

    A calculator keeps no state of its own: it returns its cash-flow entries, which `TimelinePipeline` appends in the
    order given, and writes everything else it finds out to the build record.
    """

    def calculate(
        self,
        subject_ctx: SubjectCostingContext,
        context: TimelineEvaluationContext,
        build: TimelineBuildResult,
    ) -> Sequence[CashFlowEntry]:
        """Return this calculator's entries for one subject and record side outputs on `build`."""


class SystemTimelineCalculator(Protocol):
    """Strategy for one cost mechanism of the whole house, such as the energy bills or the loan.

    Runs once, after every subject is costed; otherwise the same contract as `SubjectTimelineCalculator`.
    """

    def calculate(
        self,
        context: TimelineEvaluationContext,
        build: TimelineBuildResult,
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
        build: TimelineBuildResult,
    ) -> Sequence[CashFlowEntry]:
        """Record the schedule's cost, CO2 and replacement amounts and return the subject's year-0 entries."""
        costing = subject_ctx.costing
        subject = costing.subject
        asset_rate = subject_ctx.asset_rate
        schedule = subject_ctx.schedule
        for raw_addend in schedule.modernization_cost_addends:
            addend = raw_addend
            if context.level.shifts:
                addend = addend.scale(context.level.purchase(subject))
            if subject_ctx.booked_price_level != 1.0:
                addend = addend.scale(subject_ctx.booked_price_level)
            build.record_modernization_cost(subject, addend)

        accumulate_embodied_co2(build.co2_result, subject, schedule.embodied_co2_addends)
        embodied_co2_ids = costing.input_ids.get(CostingInput.EMBODIED_CO2, ())
        if schedule.embodied_co2_addends and embodied_co2_ids:
            # The mass counts every installation inside the horizon, so it rests on what dates them too.
            horizon_id = EngineDefaults.record(context.ledger, context.parameters, EngineParameter.OBSERVATION_PERIOD)
            build.co2_result.embodied_provenance_ids_by_subject[subject] = [
                *embodied_co2_ids,
                *costing.ids_of(*DeviceCosting.DATING_INPUTS),
                horizon_id,
            ]
        size = costing.facts.size * costing.facts.count
        if schedule.embodied_co2_addends and size:
            # The factor and size behind the mass, so the CO2 report can state `factor x size = kg`. The factor is the
            # quotient of the installation's mass and its size; a size of zero has none, so no basis record is written
            # and the report prints the bare mass.
            build.co2_result.embodied_basis_by_subject[subject] = EmbodiedCo2Basis(
                factor_in_kg_per_unit=costing.embodied_co2_kg / size,
                size=size,
                size_unit=costing.facts.size_unit.value,
                per_installation_in_kg=costing.embodied_co2_kg,
                installations=len(schedule.embodied_co2_addends),
            )

        reserve_flows = schedule.reserve_flows
        if context.level.shifts:
            reserve_flows = [(year, amount.scale(context.level.factor(asset_rate.rate))) for year, amount in reserve_flows]
        build.replacement_flows.extend((subject, repl_year, amount) for repl_year, amount in reserve_flows)
        if schedule.reserve_provenance_ids:
            build.replacement_flow_provenance_ids[subject] = ProvenanceLedger.union_of_ids(
                (build.replacement_flow_provenance_ids.get(subject, ()), schedule.reserve_provenance_ids)
            )
        return schedule.year_zero_entries


class ReplacedAssetCalculator:
    """Strategy for a replaced existing asset's sunk cost and anyway-cost credit.

    The anyway credit is the avoided cost of a replacement that was due anyway. Records the written-off sunk cost, the
    share and basis behind the credit, and the avoided maintenance the modernization levy deducts on the build record.
    """

    def calculate(
        self,
        subject_ctx: SubjectCostingContext,
        context: TimelineEvaluationContext,
        build: TimelineBuildResult,
    ) -> Sequence[CashFlowEntry]:
        """Resolve sunk cost and anyway credit for a replaced asset and return any booked credit entry."""
        costing = subject_ctx.costing
        if not (context.include_investment and costing.is_new_investment and costing.replaced_asset is not None):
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
            ledger=context.ledger,
            ageing_reference_year=context.ageing_reference_year,
        )
        build.sunk_cost = build.sunk_cost + replaced_outcome.sunk_cost
        build.sunk_cost_provenance_ids_by_subject[subject] = list(
            ProvenanceLedger.union_of_ids(
                [build.sunk_cost_provenance_ids_by_subject.get(subject, ()), replaced_outcome.sunk_cost_provenance_ids]
            )
        )
        credit_entry = replaced_outcome.credit_entry
        if credit_entry is None:
            return ()

        levy_subject = build.get_or_create_levy_subject(subject)
        levy_subject.avoided_maintenance_provenance_ids += credit_entry.provenance_ids
        replaced_rate = resolve_investment_escalation_rate(
            costing.replaced_asset.asset_class, context.parameters, context.database
        ).rate
        like_for_like = replaced_outcome.credit_basis_kind == AnywayBasisKinds.LIKE_FOR_LIKE
        credit_factor = context.level.add_credit(subject, like_for_like=like_for_like, replaced_rate=replaced_rate)
        if context.level.shifts:
            replaced_outcome = replace(
                replaced_outcome,
                credit_amount=replaced_outcome.credit_amount.scale(credit_factor),
                credit_basis_in_euro=replaced_outcome.credit_basis_in_euro * credit_factor,
            )
        if context.book_anyway_credit:
            build.anyway_credits[subject] = AnywayCredit(
                share=replaced_outcome.anyway_share,
                # The cost the share was applied to and what that cost is: the like-for-like and the coupled-cost
                # branch credit different quantities.
                basis_in_euro=replaced_outcome.credit_basis_in_euro,
                basis_kind=replaced_outcome.credit_basis_kind,
            )
        # The levy basis keeps the credit whether or not the evaluation books it: the avoided maintenance share is a
        # deduction of the law, not a flow of the plan.
        # An avoided replacement escalates at the old asset's rate up to the stage's year; a share of the measure's cost
        # is booked at the measure's price level.
        credit_level = escalation_factor(replaced_rate, context.stage_start.from_year) if like_for_like else subject_ctx.booked_price_level
        levy_credit = replaced_outcome.credit_amount.scale(credit_level)
        build.basis.avoided_maintenance = build.basis.avoided_maintenance + levy_credit
        levy_subject.avoided_maintenance_in_euro = levy_subject.avoided_maintenance_in_euro + levy_credit
        if context.book_anyway_credit:
            return (credit_entry,)
        return ()


class InvestmentRenewalCalculator:
    """Strategy for one subject's replacements inside the horizon and its residual value at the end.

    A calculator of its own because the anyway credit goes between the year-0 purchase and these entries.
    """

    def calculate(
        self,
        subject_ctx: SubjectCostingContext,
        context: TimelineEvaluationContext,
        build: TimelineBuildResult,
    ) -> Sequence[CashFlowEntry]:
        """Return the replacement entries by year, then the residual value if there is one."""
        del context, build
        schedule = subject_ctx.schedule
        residual = [] if schedule.residual_entry is None else [schedule.residual_entry]
        return [*schedule.replacement_entries, *residual]


class MaintenanceCalculator:
    """Strategy for one subject's annual maintenance and fixed operation entries over years 1..T."""

    def calculate(
        self,
        subject_ctx: SubjectCostingContext,
        context: TimelineEvaluationContext,
        build: TimelineBuildResult,
    ) -> Sequence[CashFlowEntry]:
        """Return the subject's maintenance and fixed operation entries, year by year."""
        del build
        return build_maintenance_entries(
            subject_ctx.costing,
            subject_ctx.costing.gross_investment,
            context.rates.general(),
            context.horizon,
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
        build: TimelineBuildResult,
    ) -> Sequence[CashFlowEntry]:
        """Evaluate and book subsidies for one subject, recording decisions and loan-term input ids."""
        costing = subject_ctx.costing
        if not (context.books_subsidies and costing.is_new_investment):
            return ()
        subject = costing.subject
        subsidy_result = build_subsidy_flows(
            costing=costing,
            subsidy_catalog=context.subsidy_catalog,
            subsidy_context=context.subsidy_context,
            subsidy_mode=context.perspective.subsidy_mode,
            billing=context.billing,
            simulated_period_fraction=context.simulated_period_fraction,
            ledger=context.ledger,
            parameters=context.parameters,
            price_basis_year=context.price_basis_year,
            cost_factor=(context.level.purchase(subject) if context.level.shifts else 1.0)
            * subject_ctx.booked_price_level,
            cost_level_ids=context.level.purchase_level_ids(subject, subject_ctx.is_booked_later),
            financed_share=context.financed_share,
            financing=context.perspective.financing,
            stage_purchases=context.stage_purchases,
            precomputed_decision=context.dwelling_decisions.get(subject_ctx.subject_index),
        )
        if subsidy_result.decision is not None:
            build.decisions.append(subsidy_result.decision)
        for scheme_id, ids in subsidy_result.loan_term_input_ids.items():
            build.loan_term_input_ids[scheme_id] = ProvenanceLedger.union_of_ids(
                [build.loan_term_input_ids.get(scheme_id, ()), ids]
            )
        return subsidy_result.entries


class QuotedPurchaseCalculator:
    """Strategy for purchases stated as one amount, with no cost facts behind them, such as the quote for an energy audit.

    A quote is already in the money of year 0, so the subject is marked as stated and `YearZeroPriceLevelShift` leaves
    its entry alone.
    """

    def calculate(
        self,
        context: TimelineEvaluationContext,
        build: TimelineBuildResult,
    ) -> Sequence[CashFlowEntry]:
        """Book year-0 investment entries for quoted purchases and update the modernization-levy basis."""
        if not context.include_investment:
            return ()
        entries: List[CashFlowEntry] = []
        for purchase in context.quoted_purchases:
            context.level.stated.add(purchase.subject)
            provenance = context.ledger.record(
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

    Records the operational CO2, the tariffs billed under, the flexibility value per carrier and the emissions per
    carrier on the build record; the price-level shift and the CO2 damage read them there.
    """

    def calculate(
        self,
        context: TimelineEvaluationContext,
        build: TimelineBuildResult,
    ) -> Sequence[CashFlowEntry]:
        """Build energy cash flows per carrier and accumulate operational emissions onto `build`."""
        energy_result = build_energy_flows(
            billing=context.billing,
            tariff_contracts=context.tariff_contracts,
            simulated_period_fraction=context.simulated_period_fraction,
            ledger=context.ledger,
            database=context.database,
            parameters=context.parameters,
            price_basis_year=context.price_basis_year,
            horizon=context.horizon,
            macro=context.is_macroeconomic,
        )
        accumulate_operational_emissions(energy_result, build.co2_result, context.horizon)
        build.raw_flexibility_value_by_carrier = energy_result.raw_flexibility_value_by_carrier
        build.tariffs_applied = list(energy_result.tariffs_applied)
        build.carrier_emissions = list(energy_result.emissions)
        return energy_result.entries


class YearZeroPriceLevelShift:
    """Strategy that moves every entry booked so far from the money of the price basis year into that of year 0.

    The one calculator that adds no entry: it puts a shifted timeline in the place of the old one. The reserve, the CO2
    damage and the loan come after it, because they are computed from figures already in year-0 money.
    """

    def calculate(
        self,
        context: TimelineEvaluationContext,
        build: TimelineBuildResult,
    ) -> Sequence[CashFlowEntry]:
        """Enter the billed carriers' rates in `context.level`, replace `build.timeline` by the shifted one and return no entry."""
        context.level.add_energy(build.tariffs_applied, build.raw_flexibility_value_by_carrier)
        build.timeline = context.level.timeline(build.timeline)
        return ()


class ReplacementReserveCalculator:
    """Strategy for the replacement reserve, which stands for the investments in the operating view.

    Spreads the replacement amounts of all subjects into equal yearly payments over years 1..T, like a sinking fund.
    """

    def calculate(
        self,
        context: TimelineEvaluationContext,
        build: TimelineBuildResult,
    ) -> Sequence[CashFlowEntry]:
        """Return the yearly reserve entries; none outside the operating view or without a replacement."""
        if context.include_investment or not build.replacement_flows:
            return ()
        reserve_flows = [(year, amount) for _, year, amount in build.replacement_flows]
        reserve_provenance_ids = ProvenanceLedger.union_of_ids(build.replacement_flow_provenance_ids.values())
        return build_replacement_reserve_entries(
            reserve_flows,
            context.parameters,
            context.horizon,
            reserve_provenance_ids,
            context.ledger,
        )


class Co2DamageCalculator:
    """Strategy for the damage cost of the CO2 the house emits in operation, over years 1..T.

    Prices the emissions `EnergyCalculator` recorded at `parameters.co2_damage_cost_in_euro_per_ton`.
    """

    def calculate(
        self,
        context: TimelineEvaluationContext,
        build: TimelineBuildResult,
    ) -> Sequence[CashFlowEntry]:
        """Return the yearly CO2 damage entries; none outside macroeconomic accounting."""
        if not context.is_macroeconomic:
            return ()
        return build_co2_damage_entries(
            build.co2_result,
            build.carrier_emissions,
            context.parameters,
            context.horizon,
            context.ledger,
        )


class FinancingCalculator:
    """Strategy for the loan: disbursement, repayment grant, interest and principal.

    Its principal is a share of the year-0 investments less the upfront grants on the timeline, and a subsidized loan
    takes its terms from the decisions `SubsidyCalculator` recorded.
    """

    def calculate(
        self,
        context: TimelineEvaluationContext,
        build: TimelineBuildResult,
    ) -> Sequence[CashFlowEntry]:
        """Record the loan's terms and return its entries; none without a loan or without investments."""
        if context.perspective.financing is None or not context.include_investment:
            return ()
        loan = LoanTermRecords.record(
            context.perspective.financing,
            build.decisions,
            context.ledger,
            context.subsidy_catalog,
            build.loan_term_input_ids,
        )
        return build_financing_flows(loan, compute_year0_net_investment(build.timeline), context.horizon)


class TimelinePipeline:
    """The timeline calculators in the order they run: each subject through all of its own, then those of the house.

    The order is part of the result. Sums over the timeline add up in entry order, so another order changes the last
    digits of a net present value; and a calculator reads what earlier ones left on the build record:

    - The anyway credit stands between a subject's year-0 purchase and its replacements and residual value.
    - The price-level shift comes after the last entry in price-basis-year money, the energy bills, and before the
      reserve, the CO2 damage and the loan, which are computed in year-0 money.
    - The reserve needs the replacements of every subject, and the CO2 damage the emissions of the energy bills.
    - The loan comes last: it finances the investments, quoted purchases included, less the upfront grants.
    - The levy basis is read off the finished timeline (`TimelineBuildResult.finalize`), so the loan's repayment grant
      counts as support.
    """

    #: Run for one subject after the other, in the order of the cost facts.
    SUBJECT_CALCULATORS: ClassVar[Tuple[SubjectTimelineCalculator, ...]] = (
        InvestmentYearZeroCalculator(),
        ReplacedAssetCalculator(),
        InvestmentRenewalCalculator(),
        MaintenanceCalculator(),
        SubsidyCalculator(),
    )

    #: Run once each, after the last subject.
    SYSTEM_CALCULATORS: ClassVar[Tuple[SystemTimelineCalculator, ...]] = (
        QuotedPurchaseCalculator(),
        EnergyCalculator(),
        YearZeroPriceLevelShift(),
        ReplacementReserveCalculator(),
        Co2DamageCalculator(),
        FinancingCalculator(),
    )

    @classmethod
    def run(cls, cost_facts: Sequence["SubjectCostFacts"], context: TimelineEvaluationContext) -> TimelineBuildResult:
        """Run every calculator and return the finished build record.

        Args:
            cost_facts: The subjects to cost, in the order they appear on the timeline.
            context: What the calculators read.

        Returns:
            The timeline with its side outputs, CO2 totals and levy basis closed.
        """
        build = TimelineBuildResult.empty(context.horizon)
        for subject_index, subject_facts in enumerate(cost_facts):
            subject_ctx = resolve_subject(subject_index, subject_facts, context, build)
            for subject_calculator in cls.SUBJECT_CALCULATORS:
                build.timeline.extend(subject_calculator.calculate(subject_ctx, context, build))
        for system_calculator in cls.SYSTEM_CALCULATORS:
            # Called before `build.timeline` is read, because the price-level shift puts another timeline in its place.
            entries = system_calculator.calculate(context, build)
            build.timeline.extend(entries)
        build.finalize()
        return build
