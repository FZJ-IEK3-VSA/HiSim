"""The staged evaluator: one renovation plan spread over several years, priced once.

A staged plan is a sequence of stages, each a simulated state of the house that the plan puts in place in a given year:
each stage's purchases are made in the year it starts, and the house is run in that stage from the year after until the
year the next stage starts. Year 0 of the plan is the calendar year the plan starts in. The plan's cash flows are a splice of
per-stage evaluations: every stage is evaluated alone over the full horizon by `EconomicEvaluator`, then each year
takes its operating flows from the stage active in it and each stage's investment flows are moved to the year the stage
starts. A one-stage plan therefore equals a plain evaluation entry for entry. Equipment an earlier stage bought (kept
equipment) enters the next stages' registers as existing assets, so replacements, residual values and removal costs
fall in the right years through the engine's brownfield logic; stages are therefore evaluated in
order. Staged plans use the full-cost method: no stage books an anyway credit for what it replaces.

Example::

    stages = [Stage(baseline_inputs, 0, "baseline"),
              Stage(envelope_inputs, 0, "stage 1", ("external_insulation",)),
              Stage(heat_pump_inputs, 3, "stage 2", ("heating_system",))]
    result = StagedEvaluator(database).evaluate(stages, parameters, perspective, catalog)
    result.plan.total_npv_in_euro.best_estimate
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, field, replace
from typing import Any, ClassVar, Dict, FrozenSet, List, Mapping, Optional, Sequence, Set, Tuple

from hisim import log
from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.contracts.provenance import ParameterOrigin
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.calculators.aggregation import aggregate_timeline
from hisim.economics.calculators.context_resolution import installation_verdict
from hisim.economics.calculators.energy import StatedPrices, priced_contract, year_one_co2_price_per_kwh
from hisim.economics.calculators.escalation import resolve_carrier_escalation_rate
from hisim.economics.calculators.financing_application import FinancingConstants, LoanTermRecords, Year0NetInvestment, build_financing_flows
from hisim.economics.calculators.heat_cost import HeatCostBasis
from hisim.economics.calculators.investment import InvestmentDating
from hisim.economics.calculators.reserve import replacement_reserve_amount
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.database import CostDatabase
from hisim.economics.engine_defaults import EngineDefaults
from hisim.economics.evaluator import EconomicEvaluator, EvaluationInputs, SubjectCostFacts, effective_price_basis_year
from hisim.economics.facts import ExistingAsset, InstallationYearOrigin, QuotedPurchase
from hisim.economics.financing import FinancingPlan
from hisim.economics.parameters import EconomicParameters
from hisim.economics.perspectives import ActorScope, Perspective, SubsidyMode
from hisim.economics.provenance import ProvenanceLedger
from hisim.economics.results import (
    AnywayCredit, LifecycleCostResult, ModernizationLevySummary, ReferenceAreas, ResolvedRate, TariffAssumption, VariantComparison, compare,
)
from hisim.economics.service_life import LifeOrigin, ServiceLifeLookup
from hisim.economics.staged_charges import StageCharges
from hisim.economics.staged_kept_layers import KeptLayers
from hisim.economics.staged_levy import StagedLevy, StagePurchases
from hisim.economics.staged_operational import OperationalRebasing
from hisim.economics.staged_parameters import EchoedPrice, EchoOrigin, EnergyEcho, ParameterKeys, ParameterProblem, ParameterProblemCodes, PlanYearBounds
from hisim.economics.staged_register import StagedRegister
from hisim.economics.staged_shared_purchases import SharedPurchases
from hisim.economics.staged_side_figures import PlanSideFigures
from hisim.economics.staged_years import StageYears
from hisim.economics.subsidies import SubsidyCatalog, claimed_once_per_dwelling
from hisim.economics.timeline import CashFlowEntry, CashFlowTimeline, CategorySpecs, CostCategory, StagedSpliceSource
from hisim.loadtypes import ComponentType


class StagedEvaluationError(Exception):
    """A plan that cannot be priced as stated: refused with a reason rather than defaulted around.

    Raised for statements about the plan, not the engine: a first stage not starting in year 0, decreasing stage years,
    a stage starting past the horizon, stages simulated for different years or periods, an unknown perspective id, a
    country without price data, or neither a price basis year nor a start year. The staged CLI turns it into exit code
    2 with a `problems.json`; engine errors (an unresolvable subject, a missing data file) give exit code 3 instead. A
    refused `--parameters` file reports every offending key at once through `problems`; without them the file has one
    row worded from the message.

    Args:
        message: The refusal, in one sentence.
        problems: The `problems.json` rows, each with `path`, `code`, `message` and optionally `accepted`; empty for a
            refusal about the plan as a whole.
    """

    def __init__(self, message: str, problems: Sequence[Mapping[str, Any]] = ()) -> None:
        """Store the message and, for a parameter refusal, the per-key problem rows."""
        super().__init__(message)
        self.problems: Tuple[Mapping[str, Any], ...] = tuple(problems)


class StagedEngineError(RuntimeError):
    """The engine contradicted itself while pricing a plan; never the caller's fault.

    Raised when the stages of one plan, priced under one parameter set against one database, resolve a carrier's
    escalation rate or tariff differently. The CLI turns it into exit code 3.
    """


class StagedCategories:
    """Which cost categories the splice takes from where; the only place the module names a `CostCategory`.

    The splice decides for every entry of every stage's own evaluation whether it belongs to the plan and in which
    year:

    - `STAGE_START`: flows a stage causes when it starts. Taken from the stage's year-0 entries, only for subjects the
      stage pays for (`StagedEvaluator._charged_subjects`), moved to the stage's start year and escalated to it at the
      investment escalation rate. A reader's quote is taken as stated, and a subsidy as its stage valued it (on the
      cost the plan books in the stage's year), times the share the stage pays.
    - `LOAN_SCHEDULE`: the stage's loan, taken out anew on what the stage books in its year and dated from its start;
      flows past the horizon are dropped (`StagedEvaluator._stage_loan`).
    - `OWN_PURCHASE_AGEING`: REPLACEMENT entries of a subject the stage pays for, shifted by the stage's start year and
      escalated like the purchase they follow. Replacements of an inherited subject are not shifted; the stage's
      register already dates them. Both are taken from the last stage installed in their year, so a part a stage
      replaces is not renewed in that very year.
    - SUBSIDY entries after the stage's own year 0 (tax-credit instalments, per-kWh operational payments) are dated
      from the stage's start (own year `y` is plan year `from_year + y`) and dropped past the horizon. A tax credit is
      scaled only by the stage's share and kept whichever stage is active, since it is owed for money spent. An
      operational payment is kept until the year the earning installation leaves the house, that year included
      (`StageCharges.leaves_house_in`), and rebased to a piece's share of the energy where the active stage carries the subject in pieces
      (`staged_operational.OperationalRebasing`).
    - The modernisation levy (a landlord's rent increase) is taken from no stage's evaluation: each stage's purchases
      raise the rent from the year after its start on, whatever stage is active later (`staged_levy.StagedLevy`).
    - Everything else (energy, maintenance, fixed operation, feed-in, CO2 price, replacement reserve) is taken from the
      stage active in the entry's year, which is the stage before in the year a stage starts (`StageYears`).

    Every stage's evaluation is already in the money of the plan's year 0 (`YearZeroPriceLevel`), so the splice only
    escalates from year 0 to the stage's year. A later stage's subsidies and modernisation-levy basis are valued at the
    price level the plan books its purchase at (`StageCharges.booked_price_levels`). `RESIDUAL_VALUE` is in no set:
    no stage's residual is taken, and the splice computes every residual itself (`StagedEvaluator._residual_entries`).
    """

    #: Booked in the year the stage starts, escalated to it, for the subjects the stage pays for.
    STAGE_START: FrozenSet[CostCategory] = frozenset(
        cat for cat, spec in CategorySpecs.BY_CATEGORY.items() if spec.staged_splice_source is StagedSpliceSource.STAGE_START
    )

    #: The stage's own debt service, which the splice replaces by the loan on the booked figures.
    LOAN_SCHEDULE: FrozenSet[CostCategory] = frozenset(
        cat for cat, spec in CategorySpecs.BY_CATEGORY.items() if spec.staged_splice_source is StagedSpliceSource.LOAN_SCHEDULE
    )

    #: Shifted by the stage's start year and escalated to it, but only for the subjects the stage
    #: pays for: the wear-out of its own purchases.
    OWN_PURCHASE_AGEING: FrozenSet[CostCategory] = frozenset(
        cat for cat, spec in CategorySpecs.BY_CATEGORY.items() if spec.staged_splice_source is StagedSpliceSource.OWN_PURCHASE_AGEING
    )

    #: The entries a residual value is written down from: the installations the plan charged.
    #: A purchase is split over an INVESTMENT and a PLANNING entry, and their sum in the purchase
    #: year is the gross investment the engine's own write-down uses.
    RESIDUAL_BASIS: FrozenSet[CostCategory] = frozenset(
        cat for cat, spec in CategorySpecs.BY_CATEGORY.items() if spec.residual_basis
    )


@dataclass(frozen=True)
class _SplicedTimeline:
    """The plan's timeline together with the stage each of its entries came from.

    The stage map can only be built while splicing; the document needs it to attribute a debt-service payment to the
    loan being repaid rather than to the stage active in the payment year.

    Attributes:
        timeline: The spliced, sign-validated timeline.
        stage_by_entry: One stage index per entry of `timeline`, in timeline order.
        modernization_levy: All rent increases of the plan together, or None without one.
    """

    timeline: CashFlowTimeline
    stage_by_entry: Tuple[int, ...]
    modernization_levy: Optional[ModernizationLevySummary] = None


@dataclass(frozen=True)
class _SpliceTerms:
    """What the splice needs per plan beyond the stages' own evaluations.

    Attributes:
        quoted_by_stage: Per stage, the subjects whose year-0 purchase is a reader's quote, booked unescalated; empty
            without quotes.
        financing: The perspective's financing plan, or None for cash; each stage's loan is taken out on what the stage
            books (`StagedEvaluator._stage_loan`).
        actor_scope: Whose costs the perspective states; only a rented house has rent increases.
    """

    quoted_by_stage: Tuple[FrozenSet[str], ...] = ()
    financing: Optional[FinancingPlan] = None
    actor_scope: ActorScope = ActorScope.SYSTEM


@dataclass(frozen=True)
class SubjectLife:
    """The lifetime and age one evaluation priced a cost subject with.

    It lets a reader follow a replacement year in the document. The life is read by the engine's chain
    (`ServiceLifeLookup.of_subject`); the year is the register entry a kept subject is aged from, or the start of the
    stage that bought it.

    Attributes:
        service_life_years: The service life in years.
        service_life_origin: Where it came from.
        installation_year: The calendar year the subject counts as installed: a kept asset's register year, or plan
            year 0 (`StagedEvaluator.plan_year_zero`) plus `from_year` of the buying stage.
        installation_year_origin: Where that year came from; None for a register entry that does not say.
    """

    service_life_years: float
    service_life_origin: LifeOrigin
    installation_year: int
    installation_year_origin: Optional[InstallationYearOrigin]


class InvestmentOrigin(str, enum.Enum):
    """Where a subject's year-0 investment came from, as `economics_result.json` states it.

    `READER_QUOTE`: the reader's quote, for the measure's main subject. `INCLUDED_IN_READER_QUOTE`: a further subject
    of that measure, bought at zero since the quote covers the whole job. `REQUEST`: an
    `investment_cost_override_in_euro` from the calculation's inputs (e.g. an envelope measure's cost block).
    `COST_DATABASE`: the database entry for the asset class, or an envelope measure's row of the envelope cost overlay.
    """

    READER_QUOTE = "reader_quote"
    INCLUDED_IN_READER_QUOTE = "included_in_reader_quote"
    REQUEST = "request"
    COST_DATABASE = "cost_database"


@dataclass(frozen=True)
class InvestmentOverride:
    """The reader's quote for one measure of one stage, resolved to the subjects it prices.

    A quote is an installed total in euro for one measure. It replaces the year-0 investment, planning and removal of
    the measure's main subject in that stage; the measure's other subjects there are bought at zero and keep their
    lifetimes and later database-priced replacements. The caller decides which subject is the main one (the staged
    command, by the `staged_record.MainSubjectRule` in the stages' economics stage records).

    Args:
        stage: The index of the stage the quote is for.
        measure_id: The catalogue measure it quotes.
        amount_in_euro: The quote, positive and exact, booked nominal in the stage's year as stated (never escalated).
        source: Where the quote comes from, as the reader stated it.
        main_subject: The cost subject the quote prices; one without cost facts in the stage (a measure HiSim holds no
            price for) is bought as a `QuotedPurchase`.
        other_subjects: The measure's further subjects in that stage, bought at zero.
    """

    stage: int
    measure_id: str
    amount_in_euro: float
    source: str
    main_subject: str
    other_subjects: Tuple[str, ...] = ()

    #: How the provenance ledger and a quoted subject's facts cite the main subject's price.
    MAIN_SOURCE: ClassVar[str] = "reader's quote for {measure_id} (stage {stage}): {source}"

    #: How they cite a further subject's zero.
    INCLUDED_SOURCE: ClassVar[str] = "included in the reader's quote for {measure_id} (stage {stage}): {source}"

    def cited(self, main: bool) -> str:
        """Return the source sentence for the main subject's price or for a further subject's zero."""
        template = self.MAIN_SOURCE if main else self.INCLUDED_SOURCE
        return template.format(measure_id=self.measure_id, stage=self.stage, source=self.source)

    def covers(self, subject: str) -> Optional[bool]:
        """Return True if the quote prices `subject` as main subject, False as a further one, else None."""
        if subject == self.main_subject:
            return True
        if subject in self.other_subjects:
            return False
        return None


class IncrementSubjects:
    """Names the subject a later stage's enlargement of a kept subject is bought as (an increment).

    A stage that enlarges something the house keeps (a 5 kWp array grown to 8 kWp) buys the 3 kWp increment as a
    purchase of its own, with its own life and replacements, while the original unit keeps ageing. The engine prices
    one subject per name, so the increment gets its own name, formed only here.
    """

    #: What separates the enlarged subject from the stage in :attr:`NAME`.
    SEPARATOR: ClassVar[str] = "#increment_stage"

    #: The increment's subject: the enlarged subject and the stage that bought the increment.
    NAME: ClassVar[str] = "{subject}" + SEPARATOR + "{stage}"

    @classmethod
    def name(cls, subject: str, stage: int) -> str:
        """Return the subject name of the increment stage `stage` adds to `subject`."""
        return cls.NAME.format(subject=subject, stage=stage)

    @classmethod
    def base_of(cls, subject: str) -> Optional[str]:
        """Return the subject an increment enlarges, or None for a subject that is not an increment."""
        base, separator, stage = subject.rpartition(cls.SEPARATOR)
        return base if separator and base and stage.isdigit() else None


@dataclass(frozen=True)
class Stage:
    """One stage of a plan: a simulated state of the house, the year the plan puts it in place, and its name.

    `stages[0]` is the reference, the house as it is today held over the whole horizon, and starts in year 0.

    Args:
        inputs: The stage's simulated state, as `serialization.read_inputs` reads it from a finished job's directory.
        from_year: The year, relative to the start of the horizon, the stage is paid for and installed in; 0 for the
            first stage and never decreasing. Its energy use and running costs count from the year after. A stage sharing
            its predecessor's year supersedes it immediately.
        label: What the frontend calls this stage ("baseline", "stage 1"); copied to the document unchanged.
        measures: Catalogue measure ids added in this stage; provenance only, the money follows the simulated state.
        job_id: The backend's id of the job that produced `inputs`, or None.
    """

    inputs: EvaluationInputs
    from_year: int
    label: str
    measures: Tuple[str, ...] = ()
    job_id: Optional[str] = None


@dataclass
class StagedResult:
    """One priced plan: its reference, its staged self, and the difference between them.

    Every figure of the result document is a filter or pivot of the two `LifecycleCostResult` objects here. `per_stage`
    is kept so per-subject figures can be read off the stage that paid for the subject.

    Attributes:
        reference: `stages[0]` evaluated alone over the whole horizon, the "do nothing" case.
        plan: The staged plan: one timeline spliced from `per_stage`, aggregated as an ordinary evaluation.
        comparison: `results.compare(reference, plan, "reference", "plan")`; deltas are plan minus reference per slot,
            so a negative NPV delta means the plan is cheaper.
        stages: The stages as priced: as given, except an enlarged subject is carried as its original unit plus one
            `IncrementSubjects` subject per enlargement.
        per_stage: Each stage evaluated alone over the full horizon, in stage order, with the merged register of the
            stages before it; all share one provenance ledger (`ledger`).
        charged_subjects_by_stage: Per stage, subject -> the share of its year-0 figure the stage pays (1.0 for a new
            subject or an increment); carried-over subjects are absent.
        active_stage_by_year: The stage the house is run in for each horizon year 0..T: the last stage whose `from_year`
            lies before the year, and for year 0 the last stage of year 0 (`StageYears.active`).
        installed_stage_by_year: The last stage paid for by each horizon year (`StageYears.installed`).
        stage_by_entry: The stage each entry of `plan.timeline` came from, in timeline order, so a debt-service payment
            can be attributed to the stage that borrowed.
        subsidy_catalog_id: The catalogue the plan was priced under (`StagedEvaluator.catalog_id`), or None for a plan
            priced without one (subsidy mode NONE).
        energy_echo: The per-carrier escalation rates and year-1 prices used, with origins; None for a result assembled
            by hand.
        plan_start_year: The calendar year of plan year 0 as the caller stated it, or None; the document dates its
            years from this alone.
        price_basis_year: The price basis year actually used, as `StagedEvaluator.evaluate` resolved it; None only for
            a result assembled by hand.
        price_basis_year_origin: `EchoOrigin.PLAN_START_YEAR` when the start year supplied the price basis year; None
            otherwise.
        lives_by_stage: Per stage, the `SubjectLife` of every cost subject; empty for a result assembled by hand.
        investment_overrides: The resolved reader's quotes, in the order given; empty without any.
        stage_start_share_by_stage: Per stage, the share of each subject's year-0 figures the stage pays, used for its
            awards and subsidy maxima (`subsidy_scale`); empty for a result assembled by hand.
        subsidy_scheme_names: Scheme id -> name in a label (`SubsidyScheme.short_label`) of every scheme of the catalogue the plan was priced under
            that states one, so a published input of a scheme can be named; empty without a catalogue.
    """

    reference: LifecycleCostResult
    plan: LifecycleCostResult
    comparison: VariantComparison
    stages: Tuple[Stage, ...]
    per_stage: Tuple[LifecycleCostResult, ...]
    charged_subjects_by_stage: Tuple[Dict[str, float], ...] = field(default_factory=tuple)
    active_stage_by_year: Tuple[int, ...] = field(default_factory=tuple)
    installed_stage_by_year: Tuple[int, ...] = field(default_factory=tuple)
    stage_by_entry: Tuple[int, ...] = field(default_factory=tuple)
    subsidy_catalog_id: Optional[str] = None
    energy_echo: Optional[EnergyEcho] = None
    plan_start_year: Optional[int] = None
    price_basis_year: Optional[int] = None
    price_basis_year_origin: Optional[EchoOrigin] = None
    lives_by_stage: Tuple[Dict[str, SubjectLife], ...] = field(default_factory=tuple)
    investment_overrides: Tuple[InvestmentOverride, ...] = field(default_factory=tuple)
    stage_start_share_by_stage: Tuple[Dict[str, float], ...] = field(default_factory=tuple)
    subsidy_scheme_names: Dict[str, str] = field(default_factory=dict)

    @property
    def ledger(self) -> Optional[ProvenanceLedger]:
        """Return the plan's one provenance ledger, which `cost_provenance.json` publishes.

        Every stage was evaluated into it, so it resolves ids on the reference, each stage and the plan alike. None
        only for a result assembled by hand without one.
        """
        return self.plan.ledger

    def stage_of_year(self, year: int) -> int:
        """Return the index of the stage the house is run in during one horizon year.

        Args:
            year: A year index relative to the start of the horizon.

        Returns:
            The last stage whose `from_year` lies before `year`, and for year 0 the last stage of year 0; 0 for a year
                outside the horizon.
        """
        if 0 <= year < len(self.active_stage_by_year):
            return self.active_stage_by_year[year]
        return 0

    def stage_of_timeline_entry(self, position: int) -> Optional[int]:
        """Return the index of the stage the plan's `position`-th timeline entry came from.

        Args:
            position: The entry's index in `plan.timeline.entries`.

        Returns:
            The stage index, or None for a result built without the stage map (e.g. assembled by hand in a test).
        """
        if 0 <= position < len(self.stage_by_entry):
            return self.stage_by_entry[position]
        return None

    def stage_starts_within_horizon(self, index: int) -> bool:
        """Return whether stage `index` starts within the observation period (`from_year <= T`).

        For a synthetic result assembled in a test with an empty `stages` tuple, returns True for
        non-negative indices; otherwise returns False for negative or out-of-range indices.
        """
        return index >= 0 and (not self.stages or (index < len(self.stages) and self.stages[index].from_year <= self.plan.parameters.observation_period_in_years))

    def stage_of_subject(self, subject: str) -> Optional[int]:
        """Return the index of the last stage within the horizon that paid for one cost subject, or None when none did.

        The document stamps this on every `by_subject` row; a baseline subject never re-bought (a boiler kept
        throughout) belongs to no stage, and a stage starting after the horizon pays for nothing.

        Args:
            subject: The timeline subject name.

        Returns:
            The index of the last stage within the horizon that charged the subject, or None.
        """
        found: Optional[int] = None
        for index, charged in enumerate(self.charged_subjects_by_stage):
            if self.stage_starts_within_horizon(index) and subject in charged:
                found = index
        return found

    def subsidy_scale(self, stage: Optional[int], subject: str) -> float:
        """Return the factor one stage's year-0 awards for one subject, and their maxima, are booked with.

        It is only the share the stage pays: the stage's evaluation already valued its subsidies on the cost as booked
        in the stage's year, so no price level is applied on top.

        Args:
            stage: The stage, or None on the reference.
            subject: The measure's cost subject.

        Returns:
            The factor; 1.0 on the reference and for a result without the factors.
        """
        if stage is None or stage >= len(self.stage_start_share_by_stage):
            return 1.0
        return self.stage_start_share_by_stage[stage].get(subject, 1.0)

    def purchase_stage(self, subject: str, staged: bool) -> Optional[int]:
        """Return the stage whose purchase of a subject a document row describes.

        On the plan, the last stage that charged the subject (`stage_of_subject`), else the last stage that has it; on
        the reference, stage 0.

        Args:
            subject: The cost subject.
            staged: Whether the plan rather than the reference is asked about.

        Returns:
            The stage index, or None when no stage has cost facts for the subject and none charged it.
        """
        if not staged:
            return 0 if self.stages else None
        charged = self.stage_of_subject(subject)
        if charged is not None:
            return charged
        for index in range(len(self.stages) - 1, -1, -1):
            if self.stage_starts_within_horizon(index) and any(facts.subject == subject for facts in self.stages[index].inputs.cost_facts):
                return index
        return None

    def quote_of(self, subject: str, staged: bool) -> Optional[Tuple[InvestmentOverride, bool]]:
        """Return the reader's quote that priced a subject's purchase, and whether it is the main subject.

        Args:
            subject: The cost subject.
            staged: Whether the plan rather than the reference is asked about.

        Returns:
            `(quote, True for the main subject / False for a further one)`, or None when the described purchase
                (`purchase_stage`) was not quoted.
        """
        stage = self.purchase_stage(subject, staged)
        for override in self.investment_overrides:
            covered = override.covers(subject)
            if override.stage == stage and covered is not None:
                return override, covered
        return None

    def investment_origin(self, subject: str, staged: bool) -> Tuple[Optional[InvestmentOrigin], Optional[str]]:
        """Return where a subject's year-0 investment came from, and the source sentence that states it.

        Args:
            subject: The cost subject.
            staged: Whether the plan rather than the reference is asked about.

        Returns:
            `(origin, source)`: the quote and its source, a request override and its `override_source`, or the cost
                database with no source, also for an override the caller read from a rated row of a HiSim data file;
                `(None, None)` for a subject without cost facts and without a quote (a carrier, a measure-only row).
        """
        quote = self.quote_of(subject, staged)
        if quote is not None:
            override, main = quote
            return (
                InvestmentOrigin.READER_QUOTE if main else InvestmentOrigin.INCLUDED_IN_READER_QUOTE,
                override.source,
            )
        stage = self.purchase_stage(subject, staged)
        if stage is None:
            return None, None
        facts = next((entry.facts for entry in self.stages[stage].inputs.cost_facts if entry.subject == subject), None)
        if facts is None:
            return None, None
        stated = facts.stated_provenance.get("investment_cost_override_in_euro")
        if facts.investment_cost_override_in_euro is not None and (stated is None or stated.origin is not ParameterOrigin.DATABASE_ENTRY):
            return InvestmentOrigin.REQUEST, facts.override_source
        return InvestmentOrigin.COST_DATABASE, None

    def life_of(self, subject: str, staged: bool) -> Optional[SubjectLife]:
        """Return the lifetime and age one subject was priced with, on the reference or on the plan.

        The reference is stage 0's evaluation; on the plan the subject is read off the stage that last charged it, else
        the last stage that has it.

        Args:
            subject: The cost subject.
            staged: Whether the plan rather than the reference is asked about.

        Returns:
            The `SubjectLife`, or None for a subject no stage prices as a device (a carrier, a synthetic subject) or a
                result without lives.
        """
        if not self.lives_by_stage:
            return None
        if not staged:
            return self.lives_by_stage[0].get(subject)
        stage = self.stage_of_subject(subject)
        if stage is not None and subject in self.lives_by_stage[stage]:
            return self.lives_by_stage[stage][subject]
        for index in range(len(self.lives_by_stage) - 1, -1, -1):
            if self.stage_starts_within_horizon(index) and subject in self.lives_by_stage[index]:
                return self.lives_by_stage[index][subject]
        return None


class StagedEvaluator:
    """Prices a staged renovation plan by splicing per-stage evaluations.

    One instance binds a `CostDatabase`; assumptions, perspective and subsidy catalogue are arguments of `evaluate`, so
    stored stages can be re-priced under other assumptions without re-reading data files. No simulation runs inside the
    calculation. The class holds no state between calls and mutates none of its arguments: a stage's `EvaluationInputs`
    is copied before its register is replaced.

    Example::

        evaluator = StagedEvaluator(CostDatabase(None))
        result = evaluator.evaluate(stages, EconomicParameters(country="IE"), perspective, None)
    """

    #: Message of the refusal raised when the first stage does not start the plan.
    FIRST_STAGE_MESSAGE = (
        "the first stage of a plan is its reference and must start in year 0, but "
        "stages[0].from_year is {from_year}."
    )

    #: Message of the refusal raised when the stage years run backwards.
    ORDER_MESSAGE = (
        "stage years must not run backwards: stages[{index}] ({label!r}) starts in year "
        "{from_year}, before stages[{previous_index}] in year {previous_year}. Two stages may "
        "share a year — the later one supersedes the earlier one immediately, which is the "
        "ordinary baseline-versus-package plan — but a plan cannot go back in time."
    )

    #: Message of the refusal raised when a stage starts beyond the horizon.
    HORIZON_MESSAGE = (
        "stages[{index}] ({label!r}) starts in year {from_year}, past the last year that could "
        "follow the {horizon}-year horizon. A stage at year {never} is the degenerate 'never "
        "within the horizon' plan and is accepted; anything later prices nothing at all."
    )

    #: Message of the refusal raised when two stages were simulated under different conditions.
    MISMATCH_MESSAGE = (
        "stages[{index}] ({label!r}) has {name} {value!r} but stages[0] has {reference!r}; the "
        "stages of one plan must describe the same building-year and the same simulated period, "
        "or their flows cannot be put on one timeline."
    )

    #: Message of the refusal raised when the country has no price data.
    COUNTRY_MESSAGE = (
        "no energy price data for country {country!r} in the configured cost database, so the "
        "plan cannot be priced. Add hisim/cost_database/energy_prices_{country}.json or price the "
        "plan for a country that has one."
    )

    #: Message of the refusal raised when nothing states the calendar year of plan year 0.
    YEAR_ZERO_MESSAGE = (
        "neither the stages nor the parameters state a price_basis_year and the plan states no "
        "plan_start_year, so nothing says which calendar year the plan's year 0 is; the stages' "
        "simulation year is the year of their weather and dates nothing. Name price_basis_year "
        "or plan_start_year."
    )

    def __init__(self, cost_database: CostDatabase) -> None:
        """Bind the evaluator to one cost database.

        Args:
            cost_database: The device, price and escalation data every stage is priced against; never modified.
        """
        self.database = cost_database

    def evaluate(
        self,
        stages: Sequence[Stage],
        parameters: EconomicParameters,
        perspective: Perspective,
        catalog: Optional[SubsidyCatalog] = None,
        plan_start_year: Optional[int] = None,
        investment_overrides: Sequence[InvestmentOverride] = (),
    ) -> StagedResult:
        """Price one plan: evaluate every stage, splice the timelines, and compare against stage 0.

        The steps are: validate the plan; evaluate each stage over the full horizon with the register of the stages
        before it, all recording into one shared provenance ledger; splice operating flows by active year and
        investment flows by stage start year; aggregate the spliced timeline as an ordinary evaluation does; and
        compare the result with `stages[0]`.

        Args:
            stages: The plan in ascending `from_year` order; at least one stage.
            parameters: The assumptions every stage is priced under (one set for the whole plan).
            perspective: The accounting frame every stage is evaluated under.
            catalog: The subsidy catalogue in force, or None, in which case every scheme stays undetermined and the
                plan is priced with subsidy mode NONE (`priced_under`).
            plan_start_year: The calendar year the plan starts in, or None. It dates the document's calendar years,
                sets plan year 0 (`plan_year_zero`), and supplies the price basis year when `parameters` states none
                (`effective_price_basis_year`).
            investment_overrides: The reader's quotes, each resolved to the subjects it prices. A quoted stage is
                evaluated with its main subject's year-0 purchase at the quote and the measure's other subjects at zero
                (`purchase_cost_override_in_euro`); the stage pays the whole quote, unescalated, in its year.
                Everything after that purchase is priced as without it.

        Returns:
            The `StagedResult`, carrying the catalogue id (`catalog_id`).

        Raises:
            ValueError: If `plan_start_year` lies outside `PlanYearBounds`.
            StagedEvaluationError: `parameters.price_basis_year.missing` when neither a `price_basis_year` nor a
                `plan_start_year` is stated (`YEAR_ZERO_MESSAGE`), or any other plan this module refuses (see the
                class).
            hisim.economics.evaluator.UnresolvableSubjectsError: When a stage declares a cost subject nothing can
                price; an engine error, not wrapped.
        """
        if plan_start_year is not None and not (
            PlanYearBounds.MINIMUM <= plan_start_year <= PlanYearBounds.MAXIMUM
        ):
            raise ValueError(
                f"plan_start_year {plan_start_year!r} lies outside {PlanYearBounds.MINIMUM}.."
                f"{PlanYearBounds.MAXIMUM}: a plan's start year is a calendar year."
            )
        ordered = tuple(stages)
        overrides = tuple(investment_overrides)
        parameters, perspective = self.priced_under(parameters, perspective, catalog)
        self._validate(ordered, parameters)
        basis_year_origin: Optional[EchoOrigin] = None
        self._validate_overrides(ordered, overrides)
        # An enlargement of a kept subject is bought as its own subject; from here on
        # every stage carries it so, and a quote for the enlarged subject prices the increment.
        ordered = self.split_increments(ordered)
        overrides = self._quotes_on_increments(ordered, overrides)
        if parameters.price_basis_year is None and plan_start_year is not None:
            # Resolved once, here, so every stage's evaluation reads the same basis year and the
            # engine's own fallback to the simulation year never runs inside this plan. The one
            # place both entry points resolve it: `staged --parameters` leaves it unset for this.
            parameters = replace(
                parameters,
                price_basis_year=effective_price_basis_year(
                    parameters, self.database, ordered[0].inputs.simulation_year, plan_start_year
                ),
            )
            basis_year_origin = EchoOrigin.PLAN_START_YEAR
            log.warning(
                f"No price basis year stated by the stages or the parameters; the plan is priced at "
                f"{parameters.price_basis_year}, taken from plan_start_year {plan_start_year}."
            )
        if parameters.price_basis_year is None:
            # Nothing states year 0, and the engine's fallback would take the weather year.
            path = f"{ParameterKeys.ROOT_PATH}.{ParameterKeys.PRICE_BASIS_YEAR}"
            problem = ParameterProblem(
                path=path, code=ParameterProblemCodes.MISSING.format(path=path), message=self.YEAR_ZERO_MESSAGE
            )
            raise StagedEvaluationError(self.YEAR_ZERO_MESSAGE, [problem.to_json()])
        price_basis_year = parameters.price_basis_year
        year_zero = self.plan_year_zero(plan_start_year, price_basis_year)
        # Full-cost method: the reference pays every
        # end-of-life renewal, so no stage books an anyway credit for what it replaces.
        evaluator = EconomicEvaluator(
            self.database, parameters, catalog, plan_year_zero=year_zero, book_anyway_credit=False
        )
        self._validate_stated_prices(ordered, parameters, price_basis_year)
        years = StageYears.of_plan([stage.from_year for stage in ordered], parameters.observation_period_in_years)

        # One ledger for the whole plan: the spliced timeline carries entries of every stage, and
        # an id is only an index into the ledger it was recorded in. With one ledger per stage,
        # stage 1's ids pointed at stage 0's records once spliced. Interning makes the sharing
        # free — a price every stage reads is one record — and `cost_provenance.json` then
        # resolves every id of the reference, of every stage and of the plan.
        ledger = ProvenanceLedger()
        per_stage: List[LifecycleCostResult] = []
        charged_by_stage: List[Dict[str, float]] = []
        lives_by_stage: List[Dict[str, SubjectLife]] = []
        quoted_by_stage = SharedPurchases.quoted_by_stage(overrides, len(ordered))
        bought = [[IncrementSubjects.base_of(name) or name for name in self._charged_subjects(ordered, index)] for index in range(len(ordered))]
        ordered = SharedPurchases.by_year(ordered, bought, [{IncrementSubjects.base_of(name) or name for name in quoted} for quoted in quoted_by_stage])
        claimed_grants: Dict[str, str] = {}
        installed_stages = frozenset(years.installed)
        for index, stage in enumerate(ordered):
            quotes = [override for override in overrides if override.stage == index]
            charged = self._charged_subjects(ordered, index)
            for override in quotes:
                # The quote is the stage's whole job, so the stage pays all of it; where the stage
                # enlarges a subject, the quote already names the increment (`_quotes_on_increments`).
                charged[override.main_subject] = 1.0
            inputs = self._staged_inputs(ordered, index, charged_by_stage, year_zero)
            inputs, purchases = self._quoted_inputs(inputs, quotes)
            charges = self._stage_charges(ordered, index, charged, evaluator, parameters, quoted_by_stage[index])
            booked = charges.booked_price_levels(inputs.cost_facts, stage.from_year)
            # A value read from the request points into this stage's request (`ParameterProvenance.request_stage`).
            with ledger.recording_stage(index):
                stage_result = evaluator.evaluate(
                    inputs, perspective, ledger, purchases, booked, stage.from_year, claimed_grants if index in installed_stages else None
                )
                per_stage.append(stage_result)
                lives_by_stage.append(
                    self._subject_lives(inputs, stage.from_year, index, charged, perspective, parameters, price_basis_year, year_zero, ledger)
                )
            if index in installed_stages and catalog is not None:
                claimed_grants.update(claimed_once_per_dwelling(stage_result.subsidy_decisions, catalog, index))
            charged_by_stage.append(charged)

        spliced = self._splice(
            ordered, tuple(per_stage), tuple(charged_by_stage), evaluator, parameters, years,
            _SpliceTerms(quoted_by_stage=quoted_by_stage, financing=perspective.financing, actor_scope=perspective.actor_scope),
        )
        plan = self._aggregate(
            ordered, tuple(per_stage), tuple(charged_by_stage), spliced, perspective, parameters, years, ledger
        )
        reference = per_stage[0]
        return StagedResult(
            reference=reference,
            plan=plan,
            comparison=compare(reference, plan, "reference", "plan"),
            stages=ordered,
            per_stage=tuple(per_stage),
            charged_subjects_by_stage=tuple(charged_by_stage),
            active_stage_by_year=years.active,
            installed_stage_by_year=years.installed,
            stage_by_entry=spliced.stage_by_entry,
            subsidy_catalog_id=self.catalog_id(catalog, parameters.country),
            energy_echo=self._energy_echo(ordered, tuple(per_stage), parameters, price_basis_year, ledger),
            plan_start_year=plan_start_year,
            price_basis_year=price_basis_year,
            price_basis_year_origin=basis_year_origin,
            lives_by_stage=tuple(lives_by_stage),
            investment_overrides=overrides,
            stage_start_share_by_stage=tuple(
                self._stage_start_shares(ordered, index, charged_by_stage[index], evaluator, parameters)
                for index in range(len(ordered))
            ),
            subsidy_scheme_names={scheme.id: scheme.short_label for scheme in catalog.schemes if scheme.display_name} if catalog else {},
        )

    @staticmethod
    def plan_year_zero(plan_start_year: Optional[int], price_basis_year: int) -> int:
        """Return the calendar year of the plan's year 0.

        It is `plan_start_year` when the plan states one, else the price basis year. Every register asset is aged at
        it, and a subject a stage buys counts as installed in `plan_year_zero + from_year` (also the published
        `installation_year`). Prices are read at the price basis year and escalated from it to this year
        (`YearZeroPriceLevel`), so year 0 is in its own calendar year's money. The stages' simulation (weather) year
        dates nothing, which is why `evaluate` refuses a plan that states neither year.

        Args:
            plan_start_year: The calendar year the plan starts in, or None.
            price_basis_year: The price basis year the plan is priced at, as resolved.

        Returns:
            The calendar year of plan year 0.
        """
        return plan_start_year if plan_start_year is not None else price_basis_year

    #: How a catalogue is named in the document: the country it applies to and the date the
    #: catalogue was taken from the programmes' own pages, which is the pair that identifies one
    #: version of one country's support landscape. The bare country would not: Ireland's schemes
    #: change every few months and a stored document has to say which of them it priced.
    CATALOG_ID_FORMAT = "{country}@{snapshot}"

    #: What stands in the date's place when the catalogue states no snapshot date.
    UNDATED_CATALOG = "undated"

    @classmethod
    def catalog_id(cls, catalog: Optional[SubsidyCatalog], country: str) -> Optional[str]:
        """Return how a priced plan names the subsidy catalogue it was priced under.

        Args:
            catalog: The catalogue in force, or None when the plan ran with none (every subsidy row is then
                undetermined).
            country: The country the plan was priced for.

        Returns:
            An id like `"IE@2026-09-19"`, or None without a catalogue.
        """
        if catalog is None:
            return None
        return cls.CATALOG_ID_FORMAT.format(
            country=country, snapshot=catalog.snapshot_date or cls.UNDATED_CATALOG
        )

    @classmethod
    def priced_under(
        cls,
        parameters: EconomicParameters,
        perspective: Perspective,
        catalog: Optional[SubsidyCatalog],
    ) -> Tuple[EconomicParameters, Perspective]:
        """Return the assumptions and perspective a plan is actually priced under, given its catalogue.

        Without a catalogue the plan is priced with subsidy mode NONE whatever the perspective asked, and
        `apply_subsidies` (only the document's echo of the mode) is turned off so the `parameters` block says what ran.
        No figure changes, since the engine books nothing without a catalogue. With a catalogue the arguments are
        returned unchanged. `evaluate` calls this, and so does `StagedDocument`; a second call changes nothing.

        Args:
            parameters: The assumptions the caller resolved.
            perspective: The perspective the caller resolved.
            catalog: The subsidy catalogue in force, or None.

        Returns:
            `(parameters, perspective)`: unchanged with a catalogue; otherwise with `SubsidyMode.none()` and
                `apply_subsidies` off.
        """
        if catalog is not None:
            return parameters, perspective
        return (
            replace(parameters, apply_subsidies=False),
            replace(perspective, subsidy_mode=SubsidyMode.none()),
        )

    # ------------------------------------------------------------------ validation

    def _validate(self, stages: Tuple[Stage, ...], parameters: EconomicParameters) -> None:
        """Refuse a plan that cannot be put on one timeline, naming what is wrong.

        Checked in order: a plan exists, it starts at year 0, years do not decrease, every stage starts inside the
        horizon, the stages were simulated under comparable conditions, and the database has price data for the
        country. Equal years are accepted: a stage sharing its predecessor's year supersedes it at once, which is the
        ordinary "package versus doing nothing" plan.

        Args:
            stages: The plan as given.
            parameters: The assumptions, for the horizon and the country.

        Raises:
            StagedEvaluationError: Naming the first condition that fails.
        """
        if not stages:
            raise StagedEvaluationError("a staged evaluation needs at least one stage; none were given.")
        if stages[0].from_year != 0:
            raise StagedEvaluationError(self.FIRST_STAGE_MESSAGE.format(from_year=stages[0].from_year))
        horizon = parameters.observation_period_in_years
        for index in range(1, len(stages)):
            stage, previous = stages[index], stages[index - 1]
            if stage.from_year < previous.from_year:
                raise StagedEvaluationError(
                    self.ORDER_MESSAGE.format(
                        index=index,
                        label=stage.label,
                        from_year=stage.from_year,
                        previous_index=index - 1,
                        previous_year=previous.from_year,
                    )
                )
        for index, stage in enumerate(stages):
            # `horizon + 1` is the first year outside the horizon and is accepted on purpose: a
            # stage there never becomes active, so the plan equals the baseline alone. Anything
            # beyond it prices nothing and says nothing.
            if stage.from_year > horizon + 1:
                raise StagedEvaluationError(
                    self.HORIZON_MESSAGE.format(
                        index=index,
                        label=stage.label,
                        from_year=stage.from_year,
                        horizon=horizon,
                        never=horizon + 1,
                    )
                )
        self._validate_comparable(stages)
        if not any(self.database.has_energy_price(carrier, parameters.country) for carrier in EnergyCarrier):
            raise StagedEvaluationError(self.COUNTRY_MESSAGE.format(country=parameters.country))

    def _validate_comparable(self, stages: Tuple[Stage, ...]) -> None:
        """Refuse stages whose simulations describe different years, different periods or another layer of insulation that is kept.

        `simulation_year` (the calendar year and price basis fallback), `weather_year` (the effective weather year)
        and `simulated_period_fraction` (the divisor that turns a simulated period into a year) must agree across a
        plan, and so must an insulation layer that two stages share (`KeptLayers`); everything else may differ between
        stages.

        Args:
            stages: The plan as given.

        Raises:
            StagedEvaluationError: Naming the stage, the field or the insulation, and the two values.
        """
        changed_layer = KeptLayers.problem(stages)
        if changed_layer is not None:
            raise StagedEvaluationError(changed_layer)
        first = stages[0].inputs
        for index, stage in enumerate(stages[1:], start=1):
            for name, value, reference in (
                ("simulation_year", stage.inputs.simulation_year, first.simulation_year),
                ("weather_year", stage.inputs.weather_year, first.weather_year),
                ("simulated_period_fraction", stage.inputs.simulated_period_fraction, first.simulated_period_fraction),
            ):
                if value != reference:
                    raise StagedEvaluationError(
                        self.MISMATCH_MESSAGE.format(index=index, label=stage.label, name=name, value=value, reference=reference)
                    )

    # ------------------------------------------------------------------ stated energy prices

    #: Message of the refusal raised when a stated energy price cannot be priced as stated.
    STATED_PRICES_MESSAGE = (
        "the energy prices this plan states cannot be priced as stated: {count} problem(s), each "
        "named in the problems document."
    )

    #: The label prefix of a per-carrier rate in `EconomicAssumptions.escalation_rates`.
    ENERGY_RATE_PREFIX = "energy:"

    def _validate_stated_prices(
        self, stages: Tuple[Stage, ...], parameters: EconomicParameters, price_basis_year: int
    ) -> None:
        """Refuse stated energy prices that need the stages and the database to check.

        Refused are: a price for a carrier some stage bills under an explicit contract (its price signal may have
        shaped that stage's simulation); a carrier the country has no price entry for (its emission factor, carbon
        exposure and tax share come from one); and an all-in working price below the year-1 carbon price booked on top
        of it, which would leave a negative working price. All faults are reported at once, in the parameter block's
        codes.

        Args:
            stages: The plan as given.
            parameters: The assumptions, holding the stated prices.
            price_basis_year: The year the year-1 carbon price is read at.

        Raises:
            StagedEvaluationError: Carrying one row per offending carrier or field.
        """
        if not parameters.energy_prices:
            return
        root = f"{ParameterKeys.ROOT_PATH}.{ParameterKeys.ENERGY_PRICES}"
        problems: Dict[str, ParameterProblem] = {}

        def refuse(path: str, code: str, message: str) -> None:
            problems.setdefault(path, ParameterProblem(path=path, code=code.format(path=path), message=message))

        for index, stage in enumerate(stages):
            for carrier, contract in stage.inputs.tariff_contracts.items():
                if contract.is_default_contract:
                    continue
                own, feed_in = StatedPrices.stated_for(carrier, parameters)
                for stated, named in ((own, carrier), (feed_in, EnergyCarrier.ELECTRICITY_FEED_IN)):
                    if stated is not None:
                        refuse(
                            f"{root}.{named.value}",
                            ParameterProblemCodes.MISMATCH,
                            f"stages[{index}] ({stage.label!r}) bills {carrier.value} under the explicit "
                            f"contract {contract.id!r}, whose price signal may have driven its "
                            "simulation; its terms cannot be replaced by a stated price.",
                        )
        for carrier, stated in parameters.energy_prices.items():
            if carrier == EnergyCarrier.ELECTRICITY_FEED_IN:
                continue  # a rate on the electricity contract, needing no price entry of its own
            if not self.database.has_energy_price(carrier, parameters.country):
                refuse(
                    f"{root}.{carrier.value}",
                    ParameterProblemCodes.INVALID,
                    f"the cost database has no {carrier.value} price entry for {parameters.country}; a "
                    "stated price replaces the entry's prices, but its emission factor, carbon "
                    "exposure and tax share still come from it.",
                )
                continue
            working = stated.working_price_in_euro_per_kwh
            if working is None:
                continue
            entry = self.database.get_energy_price(carrier, price_basis_year, parameters.country)
            co2_per_kwh = year_one_co2_price_per_kwh(entry, parameters, self.database, price_basis_year)
            if working.minimum < co2_per_kwh - StatedPrices.TOLERANCE_IN_EURO_PER_KWH:
                refuse(
                    f"{root}.{carrier.value}.{ParameterKeys.PRICE_WORKING}",
                    ParameterProblemCodes.INVALID,
                    f"the stated all-in working price ({working.minimum:.6g} EUR/kWh at its lowest) is "
                    f"below the year-1 carbon price of {co2_per_kwh:.6g} EUR/kWh the engine books on "
                    f"top of the {carrier.value} working price ({entry.co2_price_exposure:g} exposure x "
                    f"{entry.emission_factor_in_kg_per_kwh:.6g} kg/kWh x the "
                    f"{parameters.co2_price_scenario!r} CO2 price of {price_basis_year}).",
                )
        if problems:
            rows = [problem.to_json() for problem in problems.values()]
            raise StagedEvaluationError(self.STATED_PRICES_MESSAGE.format(count=len(rows)), rows)

    def _energy_echo(
        self,
        stages: Tuple[Stage, ...],
        per_stage: Tuple[LifecycleCostResult, ...],
        parameters: EconomicParameters,
        price_basis_year: int,
        ledger: ProvenanceLedger,
    ) -> EnergyEcho:
        """Return the per-carrier rates and year-1 prices the plan was priced with, and their origins.

        Rates of billed carriers are the union of the stages' resolved assumptions, which must agree. A carrier the
        plan named but no stage bills is resolved through the same fallback chain. Prices are each carrier's contract
        (`priced_contract`), checked against the stages' billed tariffs, with the working price all-in (the database
        price plus the year-1 carbon price, or the stated price). The feed-in rate is echoed as `ELECTRICITY_FEED_IN`
        when the electricity contract pays one. A carrier billed under an explicit contract has no flat price and is
        left out of the prices.

        Args:
            stages: The plan as given.
            per_stage: Each stage's own evaluation.
            parameters: The assumptions the plan was priced under.
            price_basis_year: The price basis year.
            ledger: The plan's ledger, in which each database value the echo reads is recorded.

        Returns:
            The echo, keyed by carrier in carrier order.

        Raises:
            StagedEngineError: If two stages resolved one carrier's rate or tariff differently, or the rebuilt contract
                differs from the billed one.
        """
        billed_rates: Dict[EnergyCarrier, ResolvedRate] = {}
        billed_tariffs: Dict[EnergyCarrier, TariffAssumption] = {}
        for index, result in enumerate(per_stage):
            if result.assumptions is None:
                continue
            for label, rate in result.assumptions.escalation_rates.items():
                if label.startswith(self.ENERGY_RATE_PREFIX):
                    carrier = EnergyCarrier(label[len(self.ENERGY_RATE_PREFIX):])
                    self._agreed(billed_rates, carrier, rate, index, "escalation rate")
            for value, tariff in result.assumptions.tariffs.items():
                self._agreed(billed_tariffs, EnergyCarrier(value), tariff, index, "tariff")
        feed_in = EnergyCarrier.ELECTRICITY_FEED_IN
        named = set(parameters.energy_price_escalation_rates) | set(parameters.energy_prices)
        rates: Dict[EnergyCarrier, Tuple[float, EchoOrigin]] = {}
        for carrier in sorted((set(billed_rates) | named) - {feed_in}, key=lambda member: member.value):
            resolved = billed_rates.get(carrier) or resolve_carrier_escalation_rate(
                carrier, parameters, self.database
            )
            rates[carrier] = (resolved.rate, EchoOrigin.of_rate(resolved.origin))
        explicit = {
            carrier
            for stage in stages
            for carrier, contract in stage.inputs.tariff_contracts.items()
            if not contract.is_default_contract
        }
        prices: Dict[EnergyCarrier, EchoedPrice] = {}
        for carrier in ((set(billed_tariffs) - explicit) | set(parameters.energy_prices)) - {feed_in}:
            prices[carrier] = self._echoed_price(carrier, billed_tariffs.get(carrier), parameters, price_basis_year, ledger)
        stated_feed_in = parameters.energy_prices.get(feed_in)
        if stated_feed_in is not None:
            prices[feed_in] = EchoedPrice(
                working_price_in_euro_per_kwh=stated_feed_in.working_price_in_euro_per_kwh,
                working_price_origin=EchoOrigin.STATED,
            )
        elif EnergyCarrier.ELECTRICITY in prices:
            contract = priced_contract(EnergyCarrier.ELECTRICITY, price_basis_year, self.database, parameters, ledger)
            if contract.feed_in.kind.pays_rate_per_kwh:
                prices[feed_in] = EchoedPrice(
                    working_price_in_euro_per_kwh=contract.feed_in.rate_in_euro_per_kwh,
                    working_price_origin=EchoOrigin.DATABASE,
                )
        return EnergyEcho(rates=rates, prices=dict(sorted(prices.items(), key=lambda item: item[0].value)))

    def _echoed_price(
        self,
        carrier: EnergyCarrier,
        billed: Optional[TariffAssumption],
        parameters: EconomicParameters,
        price_basis_year: int,
        ledger: ProvenanceLedger,
    ) -> EchoedPrice:
        """Return one carrier's year-1 price terms as the plan was priced with them, the working price all-in.

        Args:
            carrier: A carrier other than the feed-in one.
            billed: The tariff the stages billed it under, or None when no stage bills it.
            parameters: The assumptions.
            price_basis_year: The price basis year.
            ledger: The plan's ledger, in which each database value read is recorded.

        Returns:
            The echoed terms.

        Raises:
            StagedEngineError: If the rebuilt contract differs from the billed one.
        """
        contract = priced_contract(carrier, price_basis_year, self.database, parameters, ledger)
        if billed is not None and TariffAssumption.from_contract(contract) != billed:
            raise StagedEngineError(
                f"the stages billed {carrier.value} under {billed.contract_id!r}, but the plan's "
                f"parameters price it under {contract.id!r} with different terms."
            )
        stated = parameters.energy_prices.get(carrier)
        stated_working = stated.working_price_in_euro_per_kwh if stated is not None else None
        stated_standing = stated.standing_charge_in_euro_per_year if stated is not None else None
        if stated_working is not None:
            working = stated_working
        else:
            entry = self.database.get_energy_price(carrier, price_basis_year, parameters.country)
            co2_per_kwh = year_one_co2_price_per_kwh(entry, parameters, self.database, price_basis_year, ledger)
            working = contract.supply.working_price_in_euro_per_kwh
            if co2_per_kwh:
                working = working + UncertainValue.exact(co2_per_kwh)
        return EchoedPrice(
            working_price_in_euro_per_kwh=working,
            working_price_origin=EchoOrigin.STATED if stated_working is not None else EchoOrigin.DATABASE,
            standing_charge_in_euro_per_year=contract.standing_charge_in_euro_per_year,
            standing_charge_origin=EchoOrigin.STATED if stated_standing is not None else EchoOrigin.DATABASE,
        )

    @staticmethod
    def _agreed(found: Dict[EnergyCarrier, Any], carrier: EnergyCarrier, value: Any, index: int, what: str) -> None:
        """Record one stage's resolution of one carrier, refusing a second stage that disagrees.

        Args:
            found: Carrier -> the resolution recorded so far; written in place.
            carrier: The carrier.
            value: This stage's resolution.
            index: This stage's index, for the message.
            what: What was resolved, for the message.

        Raises:
            StagedEngineError: If an earlier stage resolved the carrier differently.
        """
        earlier = found.setdefault(carrier, value)
        if earlier != value:
            raise StagedEngineError(
                f"stages[{index}] resolved the {what} of {carrier.value} as {value!r}, an earlier stage "
                f"as {earlier!r}; one plan is priced under one set of assumptions."
            )

    #: Code of the refusal of a quote the evaluator cannot place: a stage the plan does not have,
    #: or two quotes for one measure of one stage. The staged command refuses both earlier, naming
    #: the key (``hisim.economics.staged_parameters``); this is the engine's own guard.
    OVERRIDE_PROBLEM_CODE = "parameters.investment_overrides.invalid"

    @classmethod
    def _validate_overrides(cls, stages: Tuple[Stage, ...], overrides: Tuple[InvestmentOverride, ...]) -> None:
        """Refuse a quote for a stage the plan does not have, or a second quote for one measure.

        Args:
            stages: The plan.
            overrides: The resolved quotes.

        Raises:
            StagedEvaluationError: Naming the first such quote.
        """
        seen: Set[Tuple[int, str]] = set()
        for position, override in enumerate(overrides):
            problem = None
            if not 0 <= override.stage < len(stages):
                problem = f"stage {override.stage} is not a stage of this plan of {len(stages)}."
            elif (override.stage, override.measure_id) in seen:
                problem = f"a second quote for {override.measure_id!r} in stage {override.stage}."
            elif override.amount_in_euro <= 0:
                problem = f"the quote {override.amount_in_euro!r} is not a positive amount."
            if problem is not None:
                path = f"{ParameterKeys.ROOT_PATH}.{ParameterKeys.INVESTMENT_OVERRIDES}[{position}]"
                raise StagedEvaluationError(
                    problem, [{"path": path, "code": cls.OVERRIDE_PROBLEM_CODE, "message": problem}]
                )
            seen.add((override.stage, override.measure_id))

    @staticmethod
    def _quoted_inputs(
        inputs: EvaluationInputs, quotes: Sequence[InvestmentOverride]
    ) -> Tuple[EvaluationInputs, List[QuotedPurchase]]:
        """Return one stage's inputs with the reader's quotes on its subjects' facts.

        The main subject's facts get the quote as `purchase_cost_override_in_euro`, each further subject's a zero, and
        `override_source` names the quote (after any existing source). A main subject without cost facts (a measure
        HiSim holds no price for) is bought as a `QuotedPurchase` instead.

        Args:
            inputs: The stage's inputs, with its register already merged in.
            quotes: The quotes for this stage.

        Returns:
            A copy of the inputs carrying the quotes, and the stage's quoted purchases; the inputs unchanged when the
                stage has no quote.
        """
        if not quotes:
            return inputs, []
        stated: Dict[str, Tuple[UncertainValue, str]] = {}
        purchases: List[QuotedPurchase] = []
        priced = {subject_facts.subject for subject_facts in inputs.cost_facts}
        for quote in quotes:
            amount = UncertainValue.exact(quote.amount_in_euro)
            if quote.main_subject in priced:
                stated[quote.main_subject] = (amount, quote.cited(main=True))
            else:
                purchases.append(QuotedPurchase(quote.main_subject, amount, quote.cited(main=True)))
            for other in quote.other_subjects:
                if other in priced:
                    stated[other] = (UncertainValue.exact(0.0), quote.cited(main=False))
        cost_facts = []
        for subject_facts in inputs.cost_facts:
            if subject_facts.subject not in stated:
                cost_facts.append(subject_facts)
                continue
            amount, source = stated[subject_facts.subject]
            facts = subject_facts.facts
            cited = f"{facts.override_source}; year-0 purchase: {source}" if facts.override_source else source
            cost_facts.append(
                replace(
                    subject_facts,
                    facts=replace(facts, purchase_cost_override_in_euro=amount, override_source=cited),
                )
            )
        return replace(inputs, cost_facts=cost_facts), purchases

    def _stage_start_shares(
        self,
        stages: Tuple[Stage, ...],
        index: int,
        charged: Dict[str, float],
        evaluator: EconomicEvaluator,
        parameters: EconomicParameters,
    ) -> Dict[str, float]:
        """Return the share of each of one stage's year-0 figures the stage pays, per subject.

        This is the factor the splice books the stage's subsidies with (`StageCharges.booked_factor`), and so the
        factor a subsidy row's maximum is moved into the plan by.

        Args:
            stages: The plan.
            index: The stage.
            charged: What the stage pays for.
            evaluator: For the escalation rates in the charges bundle.
            parameters: For the general investment escalation rate.

        Returns:
            Subject -> the share paid, for every subject the stage has cost facts for or charges.
        """
        charges = self._stage_charges(stages, index, charged, evaluator, parameters)
        subjects = {facts.subject for facts in stages[index].inputs.cost_facts} | set(charged)
        return {subject: charges.share_of(subject) for subject in sorted(subjects)}

    @classmethod
    def charged_subjects(cls, stages: Sequence[Stage], index: int) -> Dict[str, float]:
        """Return which subjects stage `index` pays for, and at what share (public form of `_charged_subjects`).

        For a caller that must know before pricing whether a stage buys anything for a measure, e.g. the staged command
        refusing a quote for a measure a stage only carries over. Asked of the unsplit stages: a subject the stage
        enlarges is listed under its own name, since the stage buys its increment.

        Args:
            stages: The plan, as given.
            index: The stage.

        Returns:
            Subject -> the share of its year-0 flows the stage pays.
        """
        charged = cls._charged_subjects(cls.split_increments(tuple(stages)), index)
        return {IncrementSubjects.base_of(subject) or subject: share for subject, share in charged.items()}

    @classmethod
    def split_increments(cls, stages: Sequence[Stage]) -> Tuple[Stage, ...]:
        """Return the plan with every enlargement of a kept subject carried as a subject of its own.

        An increment is the extra quantity (size times count) a later stage adds to a subject it keeps, e.g. a larger PV
        array or a second home charger under the same asset class, not newly replaced and not grown from zero. That
        stage keeps what it had and buys one `IncrementSubjects` subject per enlargement for the quantity added. Later
        stages holding the subject at that quantity carry the same pieces, so each ages on its own schedule; a stage
        that drops, replaces or shrinks the subject carries it whole again. A subject shrunk and grown again is split
        again.

        Pricing of the pieces:

        - The unit being enlarged, and every earlier increment, keeps the facts it was bought with (so its
          replacements, residual value and embodied CO2 stay those of its own purchase); a
          `purchase_cost_override_in_euro` it carried is dropped.
        - The new increment takes the enlarging stage's facts at its own size: a database-priced subject by the
          database law for that size (device cost `specific x size` or `specific x size^exponent`, plus fixed
          installation and planning cost). An `investment_cost_override_in_euro` or embodied-CO2 override is taken per
          unit of the stage's whole quantity times the increment's. `installation_cost_override_in_euro` and
          `purchase_cost_override_in_euro` go to the increment whole.

        Every piece states its share of the energy sold (`share_of_energy_sold`, its quantity over the whole), on which
        per-kWh subsidies are paid, and every increment sets `own_register_entry`.

        Args:
            stages: The plan, as given.

        Returns:
            The plan with split cost facts; a stage with nothing split is returned as it was.
        """
        split: List[Stage] = []
        held: Dict[str, List[SubjectCostFacts]] = {}
        for index, stage in enumerate(stages):
            previous = {facts.subject: facts.facts for facts in stages[index - 1].inputs.cost_facts} if index else {}
            replaced = cls._newly_replaced_subjects(tuple(stages), index) if index else frozenset()
            pieces: Dict[str, List[SubjectCostFacts]] = {}
            cost_facts: List[SubjectCostFacts] = []
            for subject_facts in stage.inputs.cost_facts:
                subject, facts = subject_facts.subject, subject_facts.facts
                before = previous.get(subject)
                if before is None or subject not in held or subject in replaced or cls._held_whole(before, facts):
                    pieces[subject] = [subject_facts]
                elif facts.size * facts.count > before.size * before.count:
                    increment = IncrementSubjects.name(subject, index)
                    pieces[subject] = held[subject] + [cls._increment_facts(subject_facts, increment, before)]
                elif len(held[subject]) > 1:
                    pieces[subject] = held[subject]
                else:
                    pieces[subject] = [subject_facts]
                cost_facts.extend(cls._piece_facts(subject_facts, pieces[subject]))
            # What the next stage carries is not bought there: it keeps no stated year-0 purchase.
            held = {
                subject: [
                    SubjectCostFacts(piece.subject, replace(piece.facts, purchase_cost_override_in_euro=None))
                    for piece in carried
                ]
                for subject, carried in pieces.items()
            }
            if len(cost_facts) == len(stage.inputs.cost_facts):
                split.append(stage)
            else:
                split.append(replace(stage, inputs=replace(stage.inputs, cost_facts=cost_facts)))
        return tuple(split)

    @staticmethod
    def _held_whole(before: ComponentCostFacts, facts: ComponentCostFacts) -> bool:
        """Return whether a subject the stage before also had is one unit again rather than grown pieces.

        True when it is of another class, grown from size zero, or shrunk: its quantity, size times count, is smaller.
        """
        return (
            before.asset_class != facts.asset_class
            or before.size <= 0.0
            or facts.size * facts.count < before.size * before.count
        )

    @staticmethod
    def _increment_facts(subject_facts: SubjectCostFacts, name: str, before: ComponentCostFacts) -> SubjectCostFacts:
        """Return the increment one stage buys of a subject it enlarges, priced as `split_increments` describes.

        The increment is the quantity added, size times count, in as many units as the count grew by, or in the stage's
        count when no unit was added. Example: a second 11 kW charger is one unit of 11 kW; one of 11 kW grown to two of
        22 kW is one unit of 33 kW; an array grown from 5 to 8 kWp is one unit of 3 kWp.

        Args:
            subject_facts: The enlarging stage's facts for the whole subject.
            name: The increment's subject name (`IncrementSubjects`).
            before: The subject's facts in the stage before.

        Returns:
            The stage's facts at the increment's size and count, with the investment override (per unit) and the
                embodied-CO2 override (of the whole subject) scaled to the quantity added, and `own_register_entry` set.
        """
        facts = subject_facts.facts
        quantity = facts.size * facts.count - before.size * before.count
        count = facts.count - before.count if facts.count > before.count else facts.count
        size = quantity / count
        investment = facts.investment_cost_override_in_euro
        embodied = facts.embodied_co2_override_in_kg
        return SubjectCostFacts(
            name,
            replace(
                facts,
                size=size,
                count=count,
                investment_cost_override_in_euro=investment.scale(size / facts.size) if investment is not None else None,
                embodied_co2_override_in_kg=embodied * (quantity / (facts.size * facts.count)) if embodied is not None else None,
                own_register_entry=True,
            ),
        )

    @staticmethod
    def _piece_facts(subject_facts: SubjectCostFacts, pieces: List[SubjectCostFacts]) -> List[SubjectCostFacts]:
        """Return one stage's facts for a subject as the pieces it is carried in (`split_increments`).

        Args:
            subject_facts: The stage's facts for the whole subject.
            pieces: The pieces' facts in order (the original unit first), each at its own size and count; their
                quantities sum to the subject's. The last is the stage's own increment when it enlarges the subject.

        Returns:
            The facts unchanged for a one-piece subject, else one record per piece stating its share of the energy
                sold.
        """
        if len(pieces) == 1:
            return [subject_facts]
        whole = subject_facts.facts.size * subject_facts.facts.count
        return [
            SubjectCostFacts(piece.subject, replace(piece.facts, share_of_energy_sold=piece.facts.size * piece.facts.count / whole))
            for piece in pieces
        ]

    @staticmethod
    def _quotes_on_increments(
        stages: Tuple[Stage, ...], overrides: Tuple[InvestmentOverride, ...]
    ) -> Tuple[InvestmentOverride, ...]:
        """Return the quotes with every subject a stage enlarges re-pointed to that stage's increment.

        A quote is the stage's whole job for the measure, and what the stage buys of an enlarged subject is the
        increment; the earlier unit is not re-priced.

        Args:
            stages: The plan, split (`split_increments`).
            overrides: The validated quotes.

        Returns:
            The quotes, re-pointed where a subject is enlarged in the quote's stage.
        """
        resolved: List[InvestmentOverride] = []
        for override in overrides:
            subjects = {facts.subject for facts in stages[override.stage].inputs.cost_facts}

            def bought(subject: str, stage: int = override.stage, held: Set[str] = subjects) -> str:
                increment = IncrementSubjects.name(subject, stage)
                return increment if increment in held else subject

            resolved.append(
                replace(
                    override,
                    main_subject=bought(override.main_subject),
                    other_subjects=tuple(bought(subject) for subject in override.other_subjects),
                )
            )
        return tuple(resolved)

    # ------------------------------------------------------------------ per-stage inputs

    @classmethod
    def _charged_subjects(cls, stages: Tuple[Stage, ...], index: int) -> Dict[str, float]:
        """Return which subjects stage `index` pays for, and at what share of its own year-0 figure.

        A subject is charged when it is present in this stage and absent from the stage before under the same asset
        class. A subject carried over unchanged is absent from the mapping (not present with zero). This is asked of
        the split plan (`split_increments`), where an enlarged subject is carried over at its old size and its
        increment is new and charged whole.

        Anything the stage's inventory newly declares replaced (`_newly_replaced_subjects`) is bought whole, however
        large the old one was: a heating measure replacing a 430-litre buffer with a 970-litre one buys a 970-litre
        vessel. The stage's own evaluation already prices it so, with the old unit's removal and written-off book value.
        Without this rule a same-class replacement of equal or smaller size would be free.

        Args:
            stages: The plan as given.
            index: The stage to answer for.

        Returns:
            Subject -> the share of its year-0 investment-class flows the stage pays (1.0 for every subject it buys).
        """
        current = {facts.subject: facts.facts for facts in stages[index].inputs.cost_facts}
        if index == 0:
            return dict.fromkeys(current, 1.0)
        previous = {facts.subject: facts.facts for facts in stages[index - 1].inputs.cost_facts}
        replaced = cls._newly_replaced_subjects(stages, index)
        charged: Dict[str, float] = {}
        for subject, facts in current.items():
            before = previous.get(subject)
            if before is None or before.asset_class != facts.asset_class or subject in replaced:
                charged[subject] = 1.0
                continue
            if before.size <= 0.0:
                # A size of exactly 0 means "declared but not installed"
                # (:class:`~hisim.economics.facts.ComponentCostFacts`), so a subject that grows
                # out of it is not an enlargement of something that was there — it is the whole
                # device, bought now, and the stage pays for all of it.
                charged[subject] = 1.0
        return charged

    @classmethod
    def _newly_replaced_classes(cls, stages: Tuple[Stage, ...], index: int) -> FrozenSet[ComponentType]:
        """Return the asset classes stage `index`'s inventory replaces that the stage before did not.

        Each inventory entry names the classes that replace it (`ExistingAsset.replaced_by_asset_classes`); an entry the
        inventory binds to one part (`ExistingAsset.subject`) speaks for that part only and is left out. A plan's
        stages each carry every measure before them, so only the difference to the previous stage is this stage's own.

        Args:
            stages: The plan as given.
            index: The stage, at least 1.

        Returns:
            The asset classes this stage replaces for the first time.
        """

        def declared(stage: Stage) -> Set[ComponentType]:
            return {
                asset_class
                for asset in cls._inventory(stage.inputs) if asset.subject is None
                for asset_class in asset.replaced_by_asset_classes
            }

        return frozenset(declared(stages[index]) - declared(stages[index - 1]))

    @classmethod
    def _newly_replaced_subjects(cls, stages: Tuple[Stage, ...], index: int) -> FrozenSet[str]:
        """Return the subjects of stage `index` that are bought anew because its inventory newly declares them replaced.

        The inventory describes the house before the plan, so only a subject the house has had in every stage since the
        reference can be one of its assets. Example: the plan adds an energy management system in year 2 beside the
        house's battery controller, of the same class. When a stage replaces the controller in year 5, the controller is
        bought anew and the system is not. A part answered by its own entry only (`ComponentCostFacts.own_register_entry`)
        is no asset another entry's replacement stands for.

        Args:
            stages: The plan as given.
            index: The stage, at least 1.

        Returns:
            The subjects of a newly replaced class (`_newly_replaced_classes`) that every earlier stage has too.
        """
        classes = cls._newly_replaced_classes(stages, index)
        house = set.intersection(*({facts.subject for facts in stage.inputs.cost_facts} for stage in stages[:index]))
        return frozenset(
            facts.subject
            for facts in stages[index].inputs.cost_facts
            if facts.facts.asset_class in classes and facts.subject in house and not facts.facts.own_register_entry
        )

    @classmethod
    def _carried_over_subjects(
        cls, stages: Tuple[Stage, ...], index: int, charged: Dict[str, float]
    ) -> Set[str]:
        """Return the subjects stage `index` inherits from its predecessor without paying for them again.

        The complement of `_charged_subjects` among the stage's cost subjects; the splice uses it to decide what not to
        book. Other subjects in a stage's year-0 entries (the synthetic `financing` subject, an entry filed under an
        asset the stage tears out) are taken as the stage's own.

        Args:
            stages: The plan as given.
            index: The stage to answer for.
            charged: What `_charged_subjects` said this stage pays for, passed in so the two cannot disagree.

        Returns:
            The subject names carried over unchanged; empty for stage 0.
        """
        if index == 0:
            return set()
        previous = {facts.subject for facts in stages[index - 1].inputs.cost_facts}
        return {
            facts.subject
            for facts in stages[index].inputs.cost_facts
            if facts.subject in previous and facts.subject not in charged
        }

    def _staged_inputs(
        self,
        stages: Tuple[Stage, ...],
        index: int,
        charged_by_stage: List[Dict[str, float]],
        plan_year_zero: int,
    ) -> EvaluationInputs:
        """Return stage `index`'s inputs with the register of every earlier stage's purchases merged in.

        This is all of the ageing across stages. The register (the list of existing assets the engine treats as already
        installed) holds what an earlier stage bought and what is left of the house inventory, each entry bound to the
        part of this stage it belongs to (`StagedRegister`); a part without an entry is bought. The engine's brownfield
        logic then schedules replacements, residual values and removal costs. Stage 0 is returned unchanged and adds
        nothing to later registers.

        Args:
            stages: The plan as given.
            index: The stage to build inputs for.
            charged_by_stage: What every earlier stage charged, in stage order (exactly `index` entries).
            plan_year_zero: The calendar year of plan year 0 (`plan_year_zero`), at which the engine ages the register;
                never the stages' simulation (weather) year.

        Returns:
            A copy of the stage's inputs with the merged register; the caller's record is not modified.
        """
        stage = stages[index]
        if index == 0:
            return stage.inputs
        until_now = stages[: index + 1]
        register = StagedRegister.of_stage(
            [item.inputs for item in until_now],
            [item.from_year for item in until_now],
            [*charged_by_stage, self._charged_subjects(stages, index)],
            self._newly_replaced_classes(stages, index),
            plan_year_zero,
        )
        return replace(stage.inputs, existing_assets=register)

    @staticmethod
    def _inventory(inputs: EvaluationInputs) -> List[ExistingAsset]:
        """Return the house inventory a stage was simulated with, as a fresh list (empty for a greenfield stage)."""
        register = inputs.existing_assets
        return list(register.assets) if register is not None else []

    # ------------------------------------------------------------------ the splice

    def _splice(
        self,
        stages: Tuple[Stage, ...],
        per_stage: Tuple[LifecycleCostResult, ...],
        charged_by_stage: Tuple[Dict[str, float], ...],
        evaluator: EconomicEvaluator,
        parameters: EconomicParameters,
        years: StageYears,
        terms: _SpliceTerms = _SpliceTerms(),
    ) -> "_SplicedTimeline":
        """Build the plan's one timeline from the per-stage timelines (the splice).

        Entries are appended stage by stage, each stage in its own evaluation's order, so a one-stage plan reproduces
        its original timeline entry for entry. A second pass handles what cannot be decided entry by entry: residual
        values are written down from the plan's own last installation of each subject and put back where the stage's
        own residual stood, the rent increases of all stages are booked after the last stage's entries, and the operating
        view's replacement reserve is re-levelized from the re-dated replacement schedule.

        Args:
            stages: The plan as given.
            per_stage: Each stage's own evaluation, in stage order.
            charged_by_stage: What each stage pays for, from `_charged_subjects`.
            evaluator: The bound engine, for per-asset-class investment escalation rates and the price basis year of
                the service lives.
            parameters: The assumptions, for the horizon and the general escalation rate.
            years: Which stage is installed and which is active in each horizon year.
            terms: The quotes and the financing plan; the defaults are a cash plan without quotes.

        Returns:
            The spliced timeline, sign-validated like any engine timeline, with the stage each entry came from.
        """
        horizon = parameters.observation_period_in_years
        installed_indices = set(years.installed)
        ledger = per_stage[0].ledger
        assert ledger is not None, "every stage records into the plan's ledger"
        spliced: List[Optional[CashFlowEntry]] = []
        owners: List[int] = []
        residual_slots: Dict[str, int] = {}
        reserve_flows: List[Tuple[int, UncertainValue]] = []
        reserve_flow_ids: List[Tuple[int, ...]] = []
        purchases: List[StagePurchases] = []
        leaving = [self._leaving_years(stages, index, charged_by_stage) for index in range(len(stages))]
        for index, stage in enumerate(stages):
            quoted = terms.quoted_by_stage[index] if index < len(terms.quoted_by_stage) else frozenset()
            operational = OperationalRebasing.awards(per_stage[index])
            rebased = OperationalRebasing.rebasing([item.inputs for item in stages], index, operational, years.active, ledger)
            charges = replace(
                self._stage_charges(stages, index, charged_by_stage[index], evaluator, parameters, quoted),
                operational=operational,
                operational_rebased=rebased,
                leaves_house_in=leaving[index],
                rate_ids=StageCharges.escalation_rate_ids(stage.inputs.cost_facts, evaluator, ledger),
            )
            stage_flows, stage_ids = self._staged_reserve_flows(per_stage[index], index, stage.from_year, charges, years.installed)
            reserve_flows.extend(stage_flows)
            reserve_flow_ids.append(stage_ids)
            loan = self._stage_loan(per_stage[index], stage.from_year, charges, terms.financing, evaluator.subsidy_catalog, horizon)
            purchases.append(StagePurchases(stage.from_year, per_stage[index], charges, tuple(loan)))
            for entry in per_stage[index].timeline.entries:
                if entry.category is CostCategory.MODERNIZATION_LEVY:
                    continue
                if entry.category is CostCategory.RESIDUAL_VALUE:
                    if index in installed_indices:
                        residual_slots[entry.subject] = len(spliced)
                        spliced.append(None)
                        owners.append(index)
                    continue
                if self._is_loan_flow(entry):
                    # The stage's own loan is replaced by the loan on what the stage books, placed
                    # where the stage's own loan stood (so a plan of one stage keeps its order).
                    spliced.extend(loan)
                    owners.extend([index] * len(loan))
                    loan = []
                    continue
                moved = self._spliced_entry(
                    entry, index, stage.from_year, charges, years, horizon
                )
                if moved is not None:
                    spliced.append(moved)
                    owners.append(index)
            spliced.extend(loan)
            owners.extend([index] * len(loan))
        levy = StagedLevy.of_plan(purchases, terms.actor_scope, parameters, ledger)
        spliced.extend(levy.entries)
        owners.extend(levy.owners)
        placed = [(owner, entry) for owner, entry in zip(owners, spliced, strict=True) if entry is not None]
        residuals = self._residual_entries(placed, stages, leaving, evaluator, parameters, ledger)
        reserve = replacement_reserve_amount(reserve_flows, parameters)
        ledger = per_stage[0].ledger
        discounting = (
            [EngineDefaults.record(ledger, parameters, param) for param in EngineDefaults.DISCOUNTING_PARAMETERS]
            if ledger is not None
            else []
        )
        reserve_ids = ProvenanceLedger.union_of_ids((*reserve_flow_ids, discounting))
        return replace(self._assemble(spliced, owners, residual_slots, residuals, reserve, reserve_ids), modernization_levy=levy.summary)

    @staticmethod
    def _assemble(
        spliced: List[Optional[CashFlowEntry]],
        owners: List[int],
        residual_slots: Dict[str, int],
        residuals: Dict[str, Tuple[int, CashFlowEntry]],
        reserve: UncertainValue,
        reserve_ids: Tuple[int, ...],
    ) -> "_SplicedTimeline":
        """Put the computed residuals into their slots and return one validated timeline.

        A slot is the position a stage's own `RESIDUAL_VALUE` entry stood at; the plan's residual for that subject
        takes it, keeping a one-stage plan in its original order. A residual no stage reserved a slot for is appended,
        in subject order for reproducible output; a slot whose subject earns nothing is dropped.

        Args:
            spliced: The first pass's entries, with None marking a residual slot.
            owners: The stage each position came from, parallel to `spliced`.
            residual_slots: Subject -> the position of its slot; only the last stage that reserved one counts.
            residuals: Subject -> `(stage, entry)` for every residual the plan earns.
            reserve: The plan's re-levelized annual replacement-reserve payment, written into the stages'
                `REPLACEMENT_RESERVE` entries.
            reserve_ids: Provenance ids of the surviving replacements that feed `reserve` plus the discounting
                parameters.

        Returns:
            The assembled timeline and its stage map.
        """
        timeline = CashFlowTimeline()
        stage_by_entry: List[int] = []
        used: Set[str] = set()
        for position, entry in enumerate(spliced):
            if entry is None:
                subject = next(
                    (name for name, slot in residual_slots.items() if slot == position), None
                )
                if subject is None or subject in used or subject not in residuals:
                    continue
                timeline.add(residuals[subject][1])
                stage_by_entry.append(owners[position])
                used.add(subject)
                continue
            final_entry = replace(entry, amount_in_euro=reserve, provenance_ids=reserve_ids) if entry.category is CostCategory.REPLACEMENT_RESERVE else entry
            timeline.add(final_entry)
            stage_by_entry.append(owners[position])
        for subject in sorted(residuals):
            if subject in used:
                continue
            stage, entry = residuals[subject]
            timeline.add(entry)
            stage_by_entry.append(stage)
        return _SplicedTimeline(timeline=timeline, stage_by_entry=tuple(stage_by_entry))

    def _stage_charges(
        self,
        stages: Tuple[Stage, ...],
        index: int,
        charged: Dict[str, float],
        evaluator: EconomicEvaluator,
        parameters: EconomicParameters,
        quoted: FrozenSet[str] = frozenset(),
    ) -> StageCharges:
        """Return what one stage pays for and at which price level, as the splice needs it.

        Args:
            stages: The plan as given.
            index: The stage.
            charged: What `_charged_subjects` said about this stage.
            evaluator: The bound engine, for per-asset-class escalation rates.
            parameters: The assumptions, for the general investment escalation rate.
            quoted: The stage's subjects whose year-0 purchase is a reader's quote.

        Returns:
            The bundle `_spliced_entry` consults.
        """
        return StageCharges(
            charged=charged,
            carried_over=self._carried_over_subjects(stages, index, charged),
            rates=StageCharges.escalation_rates(stages[index].inputs.cost_facts, evaluator),
            default_rate=parameters.investment_price_escalation_rate,
            quoted=quoted,
        )

    @classmethod
    def _staged_reserve_flows(
        cls, result: LifecycleCostResult, index: int, from_year: int, charges: StageCharges, installed_by_year: Tuple[int, ...],
    ) -> Tuple[List[Tuple[int, UncertainValue]], Tuple[int, ...]]:
        """Return one stage's surviving replacement flows and their provenance ids, re-dated as REPLACEMENT entries are.

        The operating view charges no capital and levelizes replacements into a reserve (a sinking fund),
        so the reserve must follow the plan's replacement years. The flows come from
        `LifecycleCostResult.replacement_flows`, which exist under every perspective.

        Args:
            result: The stage's own evaluation.
            index: The stage's index.
            from_year: The stage's start year.
            charges: What the stage pays for and at which escalation rate.
            installed_by_year: The last stage installed in each horizon year.

        Returns:
            `((plan year, nominal amount) list, union of provenance ids of surviving replacements)`.
        """
        flows: List[Tuple[int, UncertainValue]] = []
        ids: List[Tuple[int, ...]] = []
        for subject, moved, amount in PlanSideFigures.surviving_replacements(result, index, from_year, charges.charged, installed_by_year):
            factor = charges.escalation_factor(subject, from_year) if charges.share_of(subject) > 0.0 else 1.0
            flows.append((moved, amount.scale(factor)))
            ids.append(result.replacement_flow_provenance_ids.get(subject, ()))
        return flows, ProvenanceLedger.union_of_ids(ids)

    def _residual_entries(
        self,
        placed: List[Tuple[int, CashFlowEntry]],
        stages: Tuple[Stage, ...],
        leaving: Sequence[Mapping[str, int]],
        evaluator: EconomicEvaluator,
        parameters: EconomicParameters,
        ledger: ProvenanceLedger,
    ) -> Dict[str, Tuple[int, CashFlowEntry]]:
        """Return the residual value of every part in the house at the horizon, written down from its last purchase.

        A single stage cannot compute this: it prices its purchase as if made in year 0, and a stage that inherits
        equipment writes it down not at all. On the spliced timeline each subject's last
        `INVESTMENT`/`PLANNING`/`REPLACEMENT` entries are the installation the plan charged, already escalated to its
        year. The residual entry copies them (subject, payer), moved to the horizon, recategorized and mirrored into a
        revenue; it cites the records of every entry it sums and the service life it is written down over.

        A part that a stage up to the horizon removed or replaced (`_leaving_years`) is no longer in the house and earns
        nothing. Example: insulation of 4,800 euro with a life of 40 years, bought in year 0, is worth 3,360 euro in
        year 12, but nothing if a stage of year 5 has no insulation. A one-off purchase (`ComponentCostFacts.one_off`)
        leaves nothing to credit either.

        Args:
            placed: The first pass's entries with each one's stage, in timeline order.
            stages: The plan as given, for the cost facts the service lives come from.
            leaving: Per stage, the year each of its parts leaves the house (`_leaving_years`).
            evaluator: The bound engine, for the price basis year of the database lookup.
            parameters: The assumptions, for the horizon and the country.
            ledger: The plan's provenance ledger, in which the service lives are recorded.

        Returns:
            Subject -> `(stage, entry)`; a subject that earns nothing at the horizon is absent.

        Raises:
            hisim.economics.database.CostDataError: If a subject states no service life and the cost database has none
                either (an engine failure, not a bad plan).
        """
        horizon = parameters.observation_period_in_years
        # Each subject's installations by `(year, stage)`; the greatest is the one in use, also where two stages of one
        # year buy the subject.
        installations: Dict[str, Dict[Tuple[int, int], List[CashFlowEntry]]] = {}
        for owner, entry in placed:
            if entry.category in StagedCategories.RESIDUAL_BASIS:
                installations.setdefault(entry.subject, {}).setdefault((entry.year, owner), []).append(entry)
        price_basis_year = evaluator.price_basis_year(stages[0].inputs)
        residuals: Dict[str, Tuple[int, CashFlowEntry]] = {}
        for subject in sorted(installations):
            (year, owner), basis = max(installations[subject].items(), key=lambda item: item[0])
            facts = next((part.facts for part in stages[owner].inputs.cost_facts if part.subject == subject), None)
            if facts is None or facts.one_off or leaving[owner].get(subject, horizon + 1) <= horizon:
                continue
            life = ServiceLifeLookup.of_subject(self.database, subject, facts, price_basis_year, parameters.country, ledger)
            fraction = InvestmentDating.residual_fraction(year, float(life.years), horizon)
            if fraction <= 0.0:
                continue
            residuals[subject] = (
                owner,
                replace(
                    basis[0],
                    year=horizon,
                    amount_in_euro=UncertainValue.sum(entry.amount_in_euro for entry in basis).scale(fraction).as_revenue(),
                    category=CostCategory.RESIDUAL_VALUE,
                    subsidy_scheme_id=None,
                    provenance_ids=ProvenanceLedger.union_of_ids([*(entry.provenance_ids for entry in basis), life.provenance_ids]),
                ),
            )
        return residuals

    def _subject_lives(
        self,
        inputs: EvaluationInputs,
        from_year: int,
        index: int,
        charged: Mapping[str, float],
        perspective: Perspective,
        parameters: EconomicParameters,
        price_basis_year: int,
        plan_year_zero: int,
        ledger: ProvenanceLedger,
    ) -> Dict[str, SubjectLife]:
        """Return the lifetime and installation year of every cost subject one stage is evaluated with.

        The life is `ServiceLifeLookup.of_subject`'s, recorded in the plan's ledger. The installation year is the stage's start for a subject the stage buys
        (charges, outside the reference); otherwise it is what `installation_verdict` says: a kept asset's register
        year, or the stage's start for a subject the register does not hold.

        Args:
            inputs: The stage's inputs, with the register already merged in.
            from_year: The stage's start year, relative to the horizon.
            index: The stage's index.
            charged: What the stage pays for (`_charged_subjects`).
            perspective: For the installation context of the verdict.
            parameters: For the country the database is read for.
            price_basis_year: The plan's price basis year, for the service life.
            plan_year_zero: The calendar year of plan year 0; a subject this stage buys is installed in `plan_year_zero
                + from_year`.
            ledger: The plan's provenance ledger, in which the service lives are recorded.

        Returns:
            Subject -> its `SubjectLife`.
        """
        start = plan_year_zero + from_year
        lives: Dict[str, SubjectLife] = {}
        for subject_facts in inputs.cost_facts:
            facts = subject_facts.facts
            year: int = start
            year_origin: Optional[InstallationYearOrigin] = InstallationYearOrigin.STAGE
            if index == 0 or subject_facts.subject not in charged:
                kept = installation_verdict(
                    facts.asset_class,
                    perspective.installation_context,
                    inputs.existing_assets,
                    subject_facts.subject,
                    facts.own_register_entry,
                ).kept_asset
                if kept is not None:
                    year, year_origin = kept.installation_year, kept.installation_year_origin
            life = ServiceLifeLookup.of_subject(self.database, subject_facts.subject, facts, price_basis_year, parameters.country, ledger)
            lives[subject_facts.subject] = SubjectLife(
                service_life_years=float(life.years),
                service_life_origin=life.origin,
                installation_year=year,
                installation_year_origin=year_origin,
            )
        return lives

    def _spliced_entry(
        self,
        entry: CashFlowEntry,
        index: int,
        from_year: int,
        charges: StageCharges,
        years: StageYears,
        horizon: int,
    ) -> Optional[CashFlowEntry]:
        """Return one source entry's place in the plan, or None when it has none.

        This applies `StagedCategories` to one entry:

        - a stage-start entry is kept only for subjects the stage pays for, moved to and escalated to the stage's year
          (`StageCharges.booked_factor`);
        - the stage's own loan flows never reach here; the splice takes the loan out anew (`_stage_loan`);
        - a replacement of a subject the stage buys is shifted and escalated with its purchase and kept only until
          another stage is installed (`_replacement_entry`);
        - a later subsidy payment (a tax-credit instalment, an operational payment) is dated from the stage's start
          (`_later_subsidy_entry`);
        - a replacement of an inherited subject is kept only when this stage is the last one installed in its year;
        - everything else is kept only when the house is run in this stage in its year.

        Args:
            entry: One entry of the stage's own evaluation.
            index: The stage's index.
            from_year: The stage's start year.
            charges: What the stage pays for and at which escalation rate.
            years: Which stage is installed and which is active in each horizon year.
            horizon: The last year index of the horizon.

        Returns:
            The entry as it appears on the plan's timeline, or None.
        """
        if entry.category in StagedCategories.STAGE_START and entry.year == 0:
            return self._stage_start_entry(entry, from_year, charges, horizon)
        if entry.category is CostCategory.SUBSIDY:
            return self._later_subsidy_entry(entry, from_year, charges, horizon)
        ageing = entry.category in StagedCategories.OWN_PURCHASE_AGEING
        if ageing and charges.share_of(entry.subject) > 0.0:
            return self._replacement_entry(entry, index, from_year, charges, years.installed, horizon)
        if 0 <= entry.year <= horizon and (years.installed if ageing else years.active)[entry.year] == index:
            return entry
        return None

    @staticmethod
    def _stage_start_entry(
        entry: CashFlowEntry, from_year: int, charges: StageCharges, horizon: int
    ) -> Optional[CashFlowEntry]:
        """Return one of a stage's year-0 flows, moved to the stage's year and escalated to it.

        Args:
            entry: The stage's own year-0 entry.
            from_year: The stage's start year.
            charges: What the stage pays for and at which escalation rate.
            horizon: The last year index of the horizon.

        Returns:
            The entry in the stage's year, scaled by the stage's share and by that year's price level (not for a quoted
                purchase or a subsidy, which are valued in the stage's year already); None for a subject the stage
                inherits or a stage that never starts inside the horizon.
        """
        if charges.share_of(entry.subject) <= 0.0 or from_year > horizon:
            return None
        factor = charges.booked_factor(entry, from_year)
        # A subsidy cites the rate already where its amount depends on the cost (`build_subsidy_flows`).
        escalated = entry.category is not CostCategory.SUBSIDY and charges.escalates(entry.subject, from_year)
        ids = charges.ids_with_rate(entry) if escalated else entry.provenance_ids
        return replace(entry, year=from_year, amount_in_euro=entry.amount_in_euro.scale(factor), provenance_ids=ids)

    @staticmethod
    def _later_subsidy_entry(
        entry: CashFlowEntry, from_year: int, charges: StageCharges, horizon: int
    ) -> Optional[CashFlowEntry]:
        """Return a subsidy payment the stage's award makes after its own year 0, in its plan year.

        Own year `y` is plan year `from_year + y`; a payment past the horizon is dropped. A tax-credit instalment was
        valued at the stage's price level already, so only the stage's share applies, and it is kept whichever stage is
        active. An operational payment (a nominal rate per kWh, never escalated) is kept until the year the earning
        installation leaves the house, in which it still runs (`StageCharges.leaves_house_in`), and paid on the piece's share of the energy when the active
        stage splits its subject (`StageCharges.operational_rebased`).

        Args:
            entry: The stage's own SUBSIDY entry of a year after 0.
            from_year: The stage's start year.
            charges: What the stage pays for and which of its awards are operational.
            horizon: The last year index of the horizon.

        Returns:
            The entry in its plan year, or None.
        """
        year = entry.year + from_year
        if year > horizon:
            return None
        key = (entry.subject, entry.subsidy_scheme_id or "")
        if key in charges.operational:
            if year > charges.leaves_house_in.get(entry.subject, horizon):
                return None
            payment = charges.operational_rebased.get(key, {}).get(year)
            if payment is not None:
                ids = ProvenanceLedger.union_of_ids([entry.provenance_ids, payment.provenance_ids])
                return replace(entry, year=year, amount_in_euro=entry.amount_in_euro.scale(payment.factor), provenance_ids=ids)
            return replace(entry, year=year)
        share = charges.share_of(entry.subject)
        if share <= 0.0:
            return None
        return replace(entry, year=year, amount_in_euro=entry.amount_in_euro.scale(share))

    @staticmethod
    def _leaving_years(
        stages: Tuple[Stage, ...], index: int, charged_by_stage: Tuple[Dict[str, float], ...]
    ) -> Dict[str, int]:
        """Return, for each of a stage's subjects, the plan year its installation leaves the house, if it does.

        That is the start year of the first later stage that drops the subject, declares it not installed (size 0) or
        buys it whole again (charges it at 1.0). A later stage that keeps or only enlarges it leaves the installation in
        place. An installation that has left earns no per-kWh payment and no residual value.

        Args:
            stages: The plan.
            index: The stage whose purchases are asked about.
            charged_by_stage: What every stage charges.

        Returns:
            Subject -> plan year, for subjects a later stage removes or replaces, also in a year past the horizon.
        """
        leaving: Dict[str, int] = {}
        for facts in stages[index].inputs.cost_facts:
            for later in range(index + 1, len(stages)):
                present = any(other.subject == facts.subject and not other.facts.is_not_installed() for other in stages[later].inputs.cost_facts)
                if not present or charged_by_stage[later].get(facts.subject, 0.0) >= 1.0:
                    leaving[facts.subject] = stages[later].from_year
                    break
        return leaving

    @staticmethod
    def _is_loan_flow(entry: CashFlowEntry) -> bool:
        """Return whether an entry is a flow of the stage's own loan, which the splice takes out anew.

        These are the disbursement, the debt service and a soft loan's repayment grant (the SUBSIDY entry under the
        synthetic financing subject).
        """
        return (
            entry.category is CostCategory.LOAN_DISBURSEMENT
            or entry.category in StagedCategories.LOAN_SCHEDULE
            or entry.subject == FinancingConstants.FINANCING_SUBJECT
        )

    @classmethod
    def _stage_loan(
        cls,
        result: LifecycleCostResult,
        from_year: int,
        charges: StageCharges,
        financing: Optional[FinancingPlan],
        catalog: Optional[SubsidyCatalog],
        horizon: int,
    ) -> List[CashFlowEntry]:
        """Return the stage's loan, taken out on what the stage books in its year and dated from that year.

        The principal is the financed share of the stage's year-0 net investment as the plan books it
        (`_stage_start_entry`): quotes as stated, database prices escalated to the stage's year, grants as valued
        there, and only the stage's share of each subject. The terms are the stage's own, recorded in the plan's ledger
        (`LoanTermRecords.record`, the same records the stage's own evaluation made), and the schedule comes from
        `build_financing_flows`, so a soft loan's repayment grant is a share of this principal and every flow cites the
        terms and the booked entries; a slot where grants exceed the booked cost finances nothing. A payment in year T
        is kept.

        Args:
            result: The stage's own evaluation; its ledger is the plan's one ledger.
            from_year: The stage's start year.
            charges: What the stage pays for and at which price level.
            financing: The perspective's financing plan, or None for a cash purchase.
            catalog: The subsidy catalog the stage was evaluated with, whose soft-loan scheme the terms may cite.
            horizon: The last year index of the horizon.

        Returns:
            The loan's entries in their plan years, in the engine's order; empty for cash, a stage that never starts
                inside the horizon, or nothing to finance.
        """
        if financing is None or from_year > horizon:
            return []
        assert result.ledger is not None, "a stage's evaluation records into the plan's ledger"
        booked = [
            cls._stage_start_entry(entry, from_year, charges, horizon)
            for entry in Year0NetInvestment.principal_entries(result.timeline.entries)
            if not cls._is_loan_flow(entry)
        ]
        flows = build_financing_flows(
            LoanTermRecords.record(financing, result.subsidy_decisions, result.ledger, catalog),
            Year0NetInvestment.of([entry for entry in booked if entry is not None]),
            horizon - from_year,
        )
        return [replace(flow, year=flow.year + from_year) for flow in flows]

    @staticmethod
    def _replacement_entry(
        entry: CashFlowEntry,
        index: int,
        from_year: int,
        charges: StageCharges,
        installed_by_year: Tuple[int, ...],
        horizon: int,
    ) -> Optional[CashFlowEntry]:
        """Return the re-purchase of something the stage bought, moved by the stage's start year.

        It is dropped once another stage is installed, from that stage's start year on: the later stage schedules the
        remaining replacements from its own register, so a part that stays is renewed once, and a part it replaces is not
        renewed in the same year. A replacement landing exactly on the horizon is
        dropped, as the engine does: a unit due at T is not bought.

        Args:
            entry: The stage's own REPLACEMENT entry.
            index: The stage's index.
            from_year: The stage's start year.
            charges: For the subject's escalation rate.
            installed_by_year: The last stage installed in each horizon year.
            horizon: The last year index of the horizon.

        Returns:
            The re-purchase in its plan year, or None.
        """
        year = entry.year + from_year
        if year >= horizon or installed_by_year[year] != index:
            return None
        factor = charges.escalation_factor(entry.subject, from_year)
        return replace(entry, year=year, amount_in_euro=entry.amount_in_euro.scale(factor))

    # ------------------------------------------------------------------ aggregation

    def _aggregate(
        self,
        stages: Tuple[Stage, ...],
        per_stage: Tuple[LifecycleCostResult, ...],
        charged_by_stage: Tuple[Dict[str, float], ...],
        spliced: _SplicedTimeline,
        perspective: Perspective,
        parameters: EconomicParameters,
        years: StageYears,
        ledger: ProvenanceLedger,
    ) -> LifecycleCostResult:
        """Turn the spliced timeline into a result, as an ordinary evaluation does.

        The KPIs come from `aggregate_timeline`, the same function `EconomicEvaluator.evaluate` calls, so every figure
        is a filter of the spliced timeline. CO2 masses, the sunk cost, the heat and their ids (`PlanSideFigures`) and
        subsidy decisions (concatenated) cannot come from a timeline; physical context (areas, period, energy volumes) is taken from the stage active where it
        is read.

        Args:
            stages: The plan as given.
            per_stage: Each stage's own evaluation.
            charged_by_stage: What each stage pays for, for the installations whose embodied CO2 counts.
            spliced: The spliced timeline and the plan's rent increases.
            perspective: The accounting frame, for the id and actor scope.
            parameters: The assumptions.
            years: Which stage is installed and which is active in each horizon year.
            ledger: The provenance ledger every stage recorded into, which every timeline id points into.

        Returns:
            The plan's `LifecycleCostResult`.
        """
        timeline, active = spliced.timeline, years.active
        horizon = parameters.observation_period_in_years
        # Year 1 is where the document's energy table and the monthly figure are read, so the
        # physical context comes from the state the house is in then.
        year_one = per_stage[active[1]] if horizon >= 1 else per_stage[0]
        last = per_stage[active[horizon]]
        in_period = [(stage, result) for stage, result in zip(stages, per_stage, strict=True) if stage.from_year <= horizon]
        facts_by_subject = {item.subject: item.facts for stage, _ in in_period for item in stage.inputs.cost_facts}
        co2 = PlanSideFigures.splice_co2(per_stage, [stage.from_year for stage in stages], charged_by_stage, years)
        equivalent_heat = PlanSideFigures.equivalent_annual_heat([stage.inputs.annual_heat_demand() for stage in stages], active, parameters)
        heat_basis = HeatCostBasis.for_staged_plan(
            equivalent_heat, [stage.inputs.port_energies for stage in stages], active, years.installed,
            [index for index, stage in enumerate(stages) if stage.from_year <= horizon],
            {name: base for name in facts_by_subject if (base := IncrementSubjects.base_of(name)) is not None},
        )
        aggregation = aggregate_timeline(timeline, perspective.actor_scope, facts_by_subject, co2, parameters, heat_basis)
        anyway_credits: Dict[str, AnywayCredit] = {key: value for _, result in in_period for key, value in result.anyway_credits.items()}
        return LifecycleCostResult(
            perspective_id=perspective.id, parameters=per_stage[0].parameters,
            total_npv_in_euro=aggregation.total_npv_in_euro, equivalent_annual_cost_in_euro=aggregation.equivalent_annual_cost_in_euro,
            monthly_equivalent_cost_in_euro=aggregation.monthly_equivalent_cost_in_euro, npv_by_category=aggregation.npv_by_category,
            npv_by_component=aggregation.npv_by_component, npv_by_payer=aggregation.npv_by_payer,
            component_breakdowns=aggregation.component_breakdowns, annual_cost_series_nominal_in_euro=aggregation.annual_cost_series_nominal_in_euro,
            monthly_cost_year1_in_euro=aggregation.monthly_cost_year1_in_euro, heat_cost_npv_in_euro=aggregation.heat_cost_npv_in_euro,
            levelized_cost_of_heat_in_euro_per_kwh=aggregation.levelized_cost_of_heat_in_euro_per_kwh,
            heat_cost_subjects=aggregation.heat_cost_subjects, heat_subjects=aggregation.heat_subjects,
            timeline=timeline,
            lifecycle_co2_result=co2,
            subsidy_decisions=[decision for _, result in in_period for decision in result.subsidy_decisions],
            # Each stage starting within the observation period writes off what *it* tears out,
            # and an asset an earlier stage removed is no longer in the later stages' registers
            # (see `_staged_inputs`), so summing counts every written-off book value exactly once.
            sunk_cost_written_off_in_euro=UncertainValue.sum(result.sunk_cost_written_off_in_euro for _, result in in_period),
            sunk_cost_provenance_ids_by_subject=PlanSideFigures.sunk_cost_ids([result for _, result in in_period]),
            delivered_heat_provenance_ids=PlanSideFigures.delivered_heat_ids(per_stage, active, horizon) if equivalent_heat else [],
            ledger=ledger,
            source_resolver=per_stage[0].source_resolver,
            scope_payer=aggregation.scope_payer,
            annual_energy_quantities_by_carrier=dict(year_one.annual_energy_quantities_by_carrier),
            reference_areas=ReferenceAreas(
                heated_floor_area_in_m2=last.reference_areas.heated_floor_area_in_m2,
                living_area_in_m2=last.reference_areas.living_area_in_m2,
            ),
            simulated_period_fraction=per_stage[0].simulated_period_fraction,
            simulation_year=per_stage[0].simulation_year,
            annual_port_energies=year_one.annual_port_energies,
            anyway_credits=anyway_credits,
            modernization_levy=spliced.modernization_levy,
            # The plan's heat demand is the one its heat-cost figure divided by — the equivalent
            # annual heat of the whole horizon, not the last stage's — so the published assumption
            # and the heat-cost derivation that reads it state the division the KPI made.
            assumptions=(
                replace(last.assumptions, annual_heat_demand_in_kwh=equivalent_heat)
                if last.assumptions is not None
                else None
            ),
        )
