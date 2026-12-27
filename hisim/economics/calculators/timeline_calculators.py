"""Ordered timeline calculators and build record for one perspective's cash-flow timeline.

`TimelinePipeline.run` orchestrates two ordered sequences of strategy calculators that write
cash-flow entries onto a timeline and side outputs onto a single mutable `TimelineBuildResult`:

1. Per subject (`TimelinePipeline.SUBJECT_CALCULATORS`), in `inputs.cost_facts` order:
   `InvestmentYearZeroCalculator`, `ReplacedAssetCalculator`, `InvestmentRenewalCalculator`,
   `MaintenanceCalculator`, `SubsidyCalculator`.
2. Whole system (`TimelinePipeline.SYSTEM_CALCULATORS`):
   `QuotedPurchaseCalculator`, `EnergyCalculator`, `YearZeroPriceLevelShift`,
   `ReplacementReserveCalculator`, `Co2DamageCalculator`, `FinancingCalculator`.

Entry order is preserved strictly because `CashFlowTimeline.npv` accumulates floats in
insertion order and provenance ledger IDs follow first-write order.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, ClassVar, Dict, List, Mapping, Optional, Protocol, Sequence, Tuple

from hisim.contracts.provenance import ParameterOrigin, ParameterProvenance
from hisim.contracts.tariffs import TariffContract
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.actors import ModernizationLevySubjectBasis
from hisim.economics.calculators.categories import nominal_support_from_entries
from hisim.economics.calculators.co2 import (
    accumulate_embodied_co2,
    accumulate_operational_emissions,
    build_co2_damage_entries,
    finalize_total_co2,
)
from hisim.economics.calculators.context_resolution import (
    CostingInput,
    DeviceCosting,
    resolve_device,
    resolve_replaced_asset,
)
from hisim.economics.calculators.energy import CarrierEmissions, build_energy_flows
from hisim.economics.calculators.escalation import (
    EscalationRecords,
    RecordedRate,
    resolve_investment_escalation_rate,
)
from hisim.economics.calculators.financing_application import (
    LoanTermRecords,
    build_financing_flows,
    compute_year0_net_investment,
)
from hisim.economics.calculators.investment import InvestmentSchedule, build_investment_schedule
from hisim.economics.calculators.maintenance import build_maintenance_entries
from hisim.economics.calculators.reserve import build_replacement_reserve_entries
from hisim.economics.calculators.subsidy_application import build_subsidy_flows
from hisim.economics.calculators.year_zero_price_level import YearZeroPriceLevel
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.database import CostDatabase
from hisim.economics.engine_defaults import EngineDefaults, EngineParameter
from hisim.economics.facts import BillingDeterminants, ExistingAssetRegister, QuotedPurchase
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
    """Mutable build record holding one perspective's cash-flow timeline and all non-cash side outputs.

    The timeline calculators append entries to `timeline` and write their side outputs (subsidy `decisions`,
    `co2_result`, `sunk_cost`, modernization-levy `basis`, `anyway_credits`, `tariffs_applied`, `replacement_flows`,
    and inter-calculator state) into this single record. Calling `finalize()` after the last calculator closes CO2
    totals and completes `basis` from the finished timeline.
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
        """Return a fresh build record initialized for an evaluation of `horizon` years.

        Args:
            horizon: Observation period in years; sizes the operational CO2 per-year array (0..horizon).

        Returns:
            An empty `TimelineBuildResult` with zeroed euro bands and an empty timeline.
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
        """Return the per-subject modernization-levy accumulator for `subject`, creating it if absent."""
        record = self.levy_subjects.get(subject)
        if record is None:
            record = ModernizationLevySubjectBasis(subject=subject)
            self.levy_subjects[subject] = record
        return record

    def record_modernization_cost(self, subject: str, addend: UncertainValue) -> None:
        """Add one nominal euro band to both the aggregate and per-subject modernization cost."""
        self.basis.modernization_cost = self.basis.modernization_cost + addend
        levy_subject = self.get_or_create_levy_subject(subject)
        levy_subject.modernization_cost_in_euro = levy_subject.modernization_cost_in_euro + addend

    def finalize(self) -> None:
        """Close CO2 totals and derive the modernization-levy basis from the finished timeline.

        Must run after every calculator, including financing, so that any repayment grant emitted as a
        SUBSIDY entry is included in the modernization-levy support deduction.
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
    """Shared evaluation context passed to every timeline calculator.

    Bundles the cost database, economic parameters, perspective, provenance ledger, escalation rate
    cache, year-0 price-level shifter, billing inputs, subsidy context, pre-solved once-per-dwelling
    decisions, and staged-plan overrides so every calculator takes one immutable context object.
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
    dwelling_decisions: Mapping[int, SubsidyDecision]
    quoted_purchases: Sequence[QuotedPurchase]
    booked_price_levels: Mapping[str, float]
    replacement_year: int
    book_anyway_credit: bool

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
    def financed_share(self) -> float:
        """Share of year-0 net investment financed by a loan (1.0 without a financing plan)."""
        return self.perspective.financing.financed_share if self.perspective.financing is not None else 1.0


@dataclass
class SubjectCostingContext:
    """One resolved subject handed to every per-subject timeline calculator.

    Carries the resolved device costing, its recorded investment escalation rate, its index in
    `inputs.cost_facts`, the caller's booked price level, and the `InvestmentSchedule` produced by
    `InvestmentYearZeroCalculator` so `InvestmentRenewalCalculator` can emit replacements and
    residual value after the anyway credit.
    """

    subject_index: int
    costing: DeviceCosting
    asset_rate: RecordedRate
    booked_price_level: float
    is_booked_later: bool
    schedule: Optional[InvestmentSchedule] = None


def resolve_subject(
    subject_index: int,
    subject_facts: "SubjectCostFacts",
    context: TimelineEvaluationContext,
    build: TimelineBuildResult,
) -> SubjectCostingContext:
    """Resolve one subject's costing, record its investment rate and register its levy subject.

    Runs once per subject before the per-subject calculators so every calculator reads the same
    resolved `DeviceCosting` and `RecordedRate`, and the subject's asset class is recorded on the
    modernization-levy accumulator in costing order.

    Args:
        subject_index: Zero-based index of the subject in `inputs.cost_facts`.
        subject_facts: Subject name and component cost facts.
        context: Shared evaluation context.
        build: Mutable build record updated with the subject's levy asset class.

    Returns:
        The resolved `SubjectCostingContext`.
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
    levy_subject = build.get_or_create_levy_subject(costing.subject)
    levy_subject.asset_class_name = costing.facts.asset_class.name
    return SubjectCostingContext(
        subject_index=subject_index,
        costing=costing,
        asset_rate=asset_rate,
        booked_price_level=context.booked_price_levels.get(costing.subject, 1.0),
        is_booked_later=costing.subject in context.booked_price_levels,
    )


class SubjectTimelineCalculator(Protocol):
    """Strategy protocol for one per-subject calculator in timeline construction.

    Each calculator takes one resolved subject, the shared evaluation context and the mutable build
    record, records its side outputs on `build`, and returns the cash-flow entries to append to the
    timeline in order.
    """

    def calculate(
        self,
        subject_ctx: SubjectCostingContext,
        context: TimelineEvaluationContext,
        build: TimelineBuildResult,
    ) -> Sequence[CashFlowEntry]:
        """Return this calculator's entries for one subject and record side outputs on `build`."""


class SystemTimelineCalculator(Protocol):
    """Strategy protocol for one whole-system calculator in timeline construction.

    Runs after the per-subject loop, receives the shared evaluation context and the mutable build
    record, records its side outputs on `build`, and returns the cash-flow entries to append to the
    timeline in order.
    """

    def calculate(
        self,
        context: TimelineEvaluationContext,
        build: TimelineBuildResult,
    ) -> Sequence[CashFlowEntry]:
        """Return this calculator's whole-system entries and record side outputs on `build`."""


class InvestmentYearZeroCalculator:
    """Strategy for one subject's investment schedule, year-0 entries, embodied CO2 and reserve flows.

    Computes the full `InvestmentSchedule` once, registers the subject with `YearZeroPriceLevel`,
    records modernization cost, embodied CO2 and dated replacement flows onto `build`, stores the
    schedule on `subject_ctx` for `InvestmentRenewalCalculator`, and returns only the year-0
    entries so `ReplacedAssetCalculator` can place the anyway credit between them and the renewals.
    """

    def calculate(
        self,
        subject_ctx: SubjectCostingContext,
        context: TimelineEvaluationContext,
        build: TimelineBuildResult,
    ) -> Sequence[CashFlowEntry]:
        """Build the subject's investment schedule, record side outputs and return year-0 entries."""
        costing = subject_ctx.costing
        subject = costing.subject
        asset_rate = subject_ctx.asset_rate
        schedule = build_investment_schedule(
            costing,
            costing.gross_investment,
            asset_rate,
            context.horizon,
            context.include_investment,
        )
        subject_ctx.schedule = schedule
        context.level.add_subject(costing, asset_rate, replaced=bool(schedule.reserve_flows))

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
            # Factor and size behind the embodied mass so the CO2 report can state `factor x size = kg`.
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

    Runs immediately after `InvestmentYearZeroCalculator` so the anyway credit sits on the timeline
    between the year-0 purchase entries and the replacement and residual entries. Records sunk cost,
    anyway-credit metadata and the modernization-levy avoided-maintenance deduction onto `build`.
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
            # The coupled-cost credit is a share of what this measure costs; a stated purchase price
            # is that cost. The like-for-like credit reads the replaced asset's own price instead.
            gross=costing.purchased_gross,
            database=context.database,
            parameters=context.parameters,
            price_basis_year=context.price_basis_year,
            ledger=context.ledger,
            ageing_reference_year=context.ageing_reference_year,
            replacement_year=context.replacement_year,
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
        credit_factor = context.level.add_credit(
            subject,
            like_for_like=replaced_outcome.credit_basis_kind == AnywayBasisKinds.LIKE_FOR_LIKE,
            replaced_rate=replaced_rate,
        )
        if context.level.shifts:
            replaced_outcome = replace(
                replaced_outcome,
                credit_amount=replaced_outcome.credit_amount.scale(credit_factor),
                credit_basis_in_euro=replaced_outcome.credit_basis_in_euro * credit_factor,
            )
        if context.book_anyway_credit:
            build.anyway_credits[subject] = AnywayCredit(
                share=replaced_outcome.anyway_share,
                basis_in_euro=replaced_outcome.credit_basis_in_euro,
                basis_kind=replaced_outcome.credit_basis_kind,
            )
        # The levy basis keeps the avoided-maintenance deduction whether or not the evaluation books
        # the anyway credit on the timeline.
        levy_credit = replaced_outcome.credit_amount
        if subject_ctx.booked_price_level != 1.0:
            levy_credit = levy_credit.scale(subject_ctx.booked_price_level)
        build.basis.avoided_maintenance = build.basis.avoided_maintenance + levy_credit
        levy_subject.avoided_maintenance_in_euro = levy_subject.avoided_maintenance_in_euro + levy_credit
        if context.book_anyway_credit:
            return (credit_entry,)
        return ()


class InvestmentRenewalCalculator:
    """Strategy emitting a subject's replacement and residual-value entries after the anyway credit.

    Reads the `InvestmentSchedule` stored on `subject_ctx` by `InvestmentYearZeroCalculator` so
    replacements and residual value appear in their canonical position after any anyway credit.
    """

    def calculate(
        self,
        subject_ctx: SubjectCostingContext,
        context: TimelineEvaluationContext,
        build: TimelineBuildResult,
    ) -> Sequence[CashFlowEntry]:
        """Return replacement entries followed by the optional residual-value entry for one subject.

        Raises:
            RuntimeError: If `InvestmentYearZeroCalculator` has not populated `subject_ctx.schedule`.
        """
        _ = (context, build)
        schedule = subject_ctx.schedule
        if schedule is None:
            raise RuntimeError(
                f"InvestmentRenewalCalculator requires InvestmentYearZeroCalculator to run first for subject {subject_ctx.costing.subject!r}."
            )
        entries = list(schedule.replacement_entries)
        if schedule.residual_entry is not None:
            entries.append(schedule.residual_entry)
        return entries


class MaintenanceCalculator:
    """Strategy for one subject's annual maintenance and fixed operation entries over years 1..T."""

    def calculate(
        self,
        subject_ctx: SubjectCostingContext,
        context: TimelineEvaluationContext,
        build: TimelineBuildResult,
    ) -> Sequence[CashFlowEntry]:
        """Return maintenance and fixed-operation entries for one subject."""
        _ = build
        return build_maintenance_entries(
            subject_ctx.costing,
            subject_ctx.costing.gross_investment,
            context.rates.general(),
            context.horizon,
        )


class SubsidyCalculator:
    """Strategy for one subject's subsidy awards and SUBSIDY timeline entries.

    Suppressed under macroeconomic accounting (subsidies are transfers, not resource costs), under
    OPERATING_ONLY, for kept existing assets, and when the perspective disables subsidies. Records
    the solver decision and loan-term input provenance ids onto `build` for `FinancingCalculator`.
    """

    def calculate(
        self,
        subject_ctx: SubjectCostingContext,
        context: TimelineEvaluationContext,
        build: TimelineBuildResult,
    ) -> Sequence[CashFlowEntry]:
        """Evaluate and book subsidies for one subject, recording decisions and loan-term input ids."""
        costing = subject_ctx.costing
        if not (
            context.include_investment
            and costing.is_new_investment
            and not context.is_macroeconomic
            and context.perspective.subsidy_mode.kind != SubsidyModeKind.NONE
        ):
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
    """Strategy for whole-sum quoted purchases that have no component cost facts behind them.

    Books one year-0 INVESTMENT entry per quoted purchase, marks the subject as stated on
    `YearZeroPriceLevel` so it is not price-shifted, and adds its amount to the modernization-levy
    basis before financing runs.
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
    """Strategy for carrier energy bills, feed-in revenue and operational CO2 emissions.

    Projects every billed carrier over the horizon, accumulates operational emissions onto
    `build.co2_result`, and records tariffs applied, flexibility diagnostics and per-carrier
    emission records on `build`.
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
    """Strategy that shifts all entries booked so far from price-basis-year money into year-0 money.

    Runs right after `EnergyCalculator` and before `ReplacementReserveCalculator`,
    `Co2DamageCalculator` and `FinancingCalculator`, whose flows are constructed directly in
    year-0 money from already-shifted figures.
    """

    def calculate(
        self,
        context: TimelineEvaluationContext,
        build: TimelineBuildResult,
    ) -> Sequence[CashFlowEntry]:
        """Register billed carrier rates on the price shifter and shift `build.timeline` in place."""
        context.level.add_energy(build.tariffs_applied, build.raw_flexibility_value_by_carrier)
        build.timeline = context.level.timeline(build.timeline)
        return ()


class ReplacementReserveCalculator:
    """Strategy for the OPERATING_ONLY sinking-fund replacement reserve.

    Levelizes all subjects' escalated replacement flows (collected on `build.replacement_flows`)
    into equal annual REPLACEMENT_RESERVE entries over years 1..T.
    """

    def calculate(
        self,
        context: TimelineEvaluationContext,
        build: TimelineBuildResult,
    ) -> Sequence[CashFlowEntry]:
        """Return annual replacement-reserve entries under OPERATING_ONLY when replacements exist."""
        if context.installation_context != InstallationContext.OPERATING_ONLY or not build.replacement_flows:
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
    """Strategy for macroeconomic CO2 shadow-price damage entries over years 1..T.

    Active only under macroeconomic accounting; prices the operational emissions recorded by
    `EnergyCalculator` at `parameters.co2_damage_cost_in_euro_per_ton`.
    """

    def calculate(
        self,
        context: TimelineEvaluationContext,
        build: TimelineBuildResult,
    ) -> Sequence[CashFlowEntry]:
        """Return macroeconomic CO2 damage entries when macroeconomic accounting is active."""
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
    """Strategy for loan disbursement, repayment grant, interest and principal entries.

    Runs last so the loan principal nets every year-0 investment and upfront subsidy entry already
    on `build.timeline` (in year-0 money) and applies any LOAN_TERMS subsidy award in
    `build.decisions`.
    """

    def calculate(
        self,
        context: TimelineEvaluationContext,
        build: TimelineBuildResult,
    ) -> Sequence[CashFlowEntry]:
        """Record loan terms and return financing cash flows when the perspective uses a loan."""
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
    """Ordered calculator pipeline constructing one perspective's `TimelineBuildResult`.

    Runs every per-subject calculator in `SUBJECT_CALCULATORS` for each subject in `cost_facts`
    order, then every whole-system calculator in `SYSTEM_CALCULATORS`, then finalizes CO2 totals
    and the modernization-levy basis on the build record.
    """

    #: Per-subject calculators in canonical entry-order sequence.
    SUBJECT_CALCULATORS: ClassVar[Tuple[SubjectTimelineCalculator, ...]] = (
        InvestmentYearZeroCalculator(),
        ReplacedAssetCalculator(),
        InvestmentRenewalCalculator(),
        MaintenanceCalculator(),
        SubsidyCalculator(),
    )

    #: Whole-system calculators in canonical entry-order sequence.
    SYSTEM_CALCULATORS: ClassVar[Tuple[SystemTimelineCalculator, ...]] = (
        QuotedPurchaseCalculator(),
        EnergyCalculator(),
        YearZeroPriceLevelShift(),
        ReplacementReserveCalculator(),
        Co2DamageCalculator(),
        FinancingCalculator(),
    )

    @classmethod
    def run(
        cls,
        cost_facts: Sequence["SubjectCostFacts"],
        context: TimelineEvaluationContext,
        subject_calculators: Sequence[SubjectTimelineCalculator] = SUBJECT_CALCULATORS,
        system_calculators: Sequence[SystemTimelineCalculator] = SYSTEM_CALCULATORS,
    ) -> TimelineBuildResult:
        """Execute the ordered subject and system calculators and return the finalized build record.

        Args:
            cost_facts: Costed subjects in evaluation order.
            context: Shared evaluation context.
            subject_calculators: Ordered per-subject calculators; defaults to `SUBJECT_CALCULATORS`.
            system_calculators: Ordered whole-system calculators; defaults to `SYSTEM_CALCULATORS`.

        Returns:
            The finalized `TimelineBuildResult` containing the timeline and all side outputs.
        """
        build = TimelineBuildResult.empty(context.horizon)
        for subject_index, subject_facts in enumerate(cost_facts):
            subject_ctx = resolve_subject(subject_index, subject_facts, context, build)
            for subject_calculator in subject_calculators:
                build.timeline.extend(subject_calculator.calculate(subject_ctx, context, build))
        for system_calculator in system_calculators:
            build.timeline.extend(system_calculator.calculate(context, build))
        build.finalize()
        return build
