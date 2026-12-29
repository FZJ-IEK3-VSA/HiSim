"""Turn subsidy awards into SUBSIDY cash flows on the timeline.

Eligibility, amounts and cumulation live in the subsidy package. This module builds the `MeasureForSubsidy` the solver
needs, passes it the perspective's subsidy-mode filter so the solver only optimizes over admitted schemes, and
lays each award out by payout kind: ``UPFRONT_GRANT`` at year 0, ``TAX_CREDIT_SCHEDULE`` once per scheduled year
within the horizon, ``OPERATIONAL`` per kWh sold for the award's duration. The evaluator calls it only with a catalog.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.calculators.context_resolution import CostingInput, DeviceCosting, installation_verdict
from hisim.economics.calculators.escalation import EscalationRecords
from hisim.economics.calculators.financing_application import LoanTerm, LoanTermRecords
from hisim.economics.calculators.subsidy_inputs import SubsidyInputRecords
from hisim.economics.calculators.year_zero_price_level import YearZeroPriceLevel
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.facts import ExistingAssetRegister, StageStart
from hisim.economics.financing import FinancingPlan
from hisim.economics.parameters import EconomicParameters
from hisim.economics.perspectives import InstallationContext, SubsidyMode
from hisim.economics.provenance import ProvenanceLedger
from hisim.economics.subsidies import (
    EarlierGrants,
    LoanTermsBenefit,
    MeasureForSubsidy,
    OperationalBenefit,
    PayoutKind,
    StagePurchases,
    SubsidyAward,
    SubsidyCatalog,
    SubsidyContext,
    SubsidyDecision,
    SubsidyScheme,
    solve_dwelling_cumulation,
)
from hisim.economics.timeline import CashFlowEntry, CostCategory
from hisim.loadtypes import ComponentType, Units

if TYPE_CHECKING:
    from hisim.economics.evaluator import SubjectCostFacts


@dataclass
class SubsidyApplicationResult:
    """The SUBSIDY cash flows of one measure and the solver's cumulation record.

    It carries no support total, because the financing repayment grant is emitted later; callers derive the total from
    the finished timeline with :func:`nominal_support_from_entries`.
    """

    #: The solver's record.
    decision: SubsidyDecision
    entries: List[CashFlowEntry] = field(default_factory=list)
    #: Eligibility/input record ids per LOAN_TERMS scheme_id, wired into `build_financing_flows`.
    loan_term_input_ids: Dict[str, Tuple[int, ...]] = field(default_factory=dict)


@dataclass(frozen=True)
class SubsidizedPurchase:
    """One new purchase as its subsidies are computed on it: the costing and the price level it is paid at.

    Attributes:
        costing: The measure's resolved costing: cost blocks, facts for the eligibility conditions, VAT rate and whether
            an asset is being replaced.
        cost_factor: The price level the plan books the purchase at, relative to the price basis year; 1.0 for a stated
            price. The solver sees the cost in that money.
        cost_level_ids: The ledger id of the escalation rate `cost_factor` was computed with, cited by every amount that
            depends on the cost; empty when the purchase is not escalated.
    """

    costing: DeviceCosting
    cost_factor: float
    cost_level_ids: Tuple[int, ...]

    @classmethod
    def at_price_level(cls, costing: DeviceCosting, level: YearZeroPriceLevel, stage_start: StageStart) -> "SubsidizedPurchase":
        """Return the purchase at the price level of year 0 (`level`, which knows its rate) and of the stage that buys it."""
        subject = costing.subject
        return cls(
            costing=costing,
            cost_factor=(level.purchase(subject) if level.shifts else 1.0) * stage_start.price_level(subject),
            cost_level_ids=level.purchase_level_ids(subject, subject in stage_start.booked_price_levels),
        )


@dataclass(frozen=True)
class SubsidyRun:
    """What the subsidies of every purchase of one evaluation share.

    Attributes:
        catalog: The country catalog.
        context: The applicant, building and package answers the conditions read.
        mode: The perspective's mode; its `admits` predicate filters schemes before the solver optimizes.
        energy_sold_in_kwh_per_year: Carrier -> the energy the installation sells a year, for OPERATIONAL payouts; a purchase is
            paid on its share of it (``ComponentCostFacts.share_of_energy_sold``).
        simulated_period_fraction: Simulated share of a year, with which that energy was annualized.
        ledger: Provenance ledger the applied schemes and their inputs are recorded in.
        parameters: Supply the horizon that truncates schedules and the discount factor the solver compares payouts with.
        price_basis_year: The economic "today" scheme validity is tested against, not the weather year of the simulation.
        stage_purchases: What the evaluation buys of each asset class, for a scheme all of it shares.
        financing: The perspective's financing plan, whose financed share a soft loan's maximum cites; None for cash.
        earlier_grants: What earlier stages of a plan received or left open.
    """

    catalog: SubsidyCatalog
    context: SubsidyContext
    mode: SubsidyMode
    energy_sold_in_kwh_per_year: Mapping[EnergyCarrier, float]
    simulated_period_fraction: float
    ledger: ProvenanceLedger
    parameters: EconomicParameters
    price_basis_year: int
    stage_purchases: StagePurchases
    financing: Optional[FinancingPlan]
    earlier_grants: EarlierGrants

    @property
    def financed_share(self) -> float:
        """Share of the net investment the loan pays, on which a repayment grant is valued; 1.0 for a cash purchase."""
        return self.financing.financed_share if self.financing is not None else 1.0


def nominal_support_from_entries(entries: Iterable[CashFlowEntry]) -> UncertainValue:
    """Return the nominal support carried by the SUBSIDY entries of a timeline, as a positive band.

    The unit is nominal euros received, undiscounted and summed across years: what §559 BGB deducts, so the
    modernization-levy basis uses this figure. SUBSIDY entries are negative and revenue-mirrored (their optimistic slot
    is the band maximum); the result is mirrored back, so `minimum` reads "least support". Deriving it from the entries
    makes it complete whichever calculator emitted them.
    """
    signed = UncertainValue.sum(
        entry.amount_in_euro for entry in entries if entry.category == CostCategory.SUBSIDY
    )
    return signed.as_revenue()


def award_provenance_ids(
    scheme_record_id: int, award: SubsidyAward, scheme: SubsidyScheme, costing: DeviceCosting, input_ids: Tuple[int, ...] = (),
    cost_level_ids: Tuple[int, ...] = (),
) -> Tuple[int, ...]:
    """Return the ledger ids the SUBSIDY entries of one award cite: the scheme, its inputs, and the cost it is a share of.

    The inputs are the answers and facts its eligibility and its caps read and, for a per-kWh award, the energy it is
    paid on (`SubsidyInputRecords`). An award computed on an eligible cost (`SubsidyAward.eligible_basis_in_euro` is
    set) also cites the records of the year-0 blocks the scheme counts (`DeviceCosting.purchase_ids_by_category`:
    investment, planning, removal) and nothing else of the measure; a scheme that funds the cost net of VAT also cites
    the VAT rate it strips. Example: a 30 % share of the net investment of a heat pump cites the scheme, the applicant's
    answers its conditions read, the heat pump row's price and installation fields, its size and count and its
    `vat_rate`, but not its maintenance rate or service life; a lump sum without conditions cites the scheme only.

    Args:
        scheme_record_id: The id of the scheme's own record (`SubsidyCatalog.provenance_for_scheme`).
        award: The solver's award.
        scheme: The awarding scheme, for its eligible-cost rules.
        costing: The measure's costing, holding the records of its purchase, its removal and its VAT rate.
        input_ids: The ids of the award's inputs besides the scheme and the costing.
        cost_level_ids: The ids behind the price level the cost is valued at (`SubsidizedPurchase`), cited with the cost.

    Returns:
        The distinct ids, ascending.
    """
    if award.eligible_basis_in_euro is None:
        return ProvenanceLedger.union_of_ids([(scheme_record_id,), input_ids])
    purchase_ids = costing.purchase_ids_by_category()
    groups = [(scheme_record_id,), input_ids, cost_level_ids]
    groups += [purchase_ids[category] for category in scheme.eligible_cost.categories if category in purchase_ids]
    if scheme.eligible_cost.basis == "NET":
        groups.append(costing.ids_of(CostingInput.VAT_RATE))
    return ProvenanceLedger.union_of_ids(groups)


def maximum_provenance_ids(
    scheme_record_id: int, scheme: SubsidyScheme, costing: DeviceCosting, input_ids: Tuple[int, ...] = (), cost_level_ids: Tuple[int, ...] = ()
) -> Tuple[int, ...]:
    """Return the ledger ids the maximum of one scheme for one measure cites: the scheme, its inputs, and the cost it is bounded by.

    `solver.scheme_maximum` values the scheme alone, whatever its verdict. A soft loan's maximum is its repayment grant
    on the whole year-0 purchase, so it cites every purchase block (investment, planning, removal); a per-kWh payment
    is bounded by energy, not cost, and cites no block; every other kind is computed on or clamped to the eligible
    cost, so it cites the blocks its scheme counts (`DeviceCosting.purchase_ids_by_category`) and, for a scheme that
    funds the cost net of VAT, the VAT rate. Example: the maximum of a 30 % share scheme the measure is not eligible for
    cites the scheme, the answers its conditions and caps read, the heat pump row's price and installation fields with
    its size and count, and its planning and removal records.

    Args:
        scheme_record_id: The id of the scheme's own record (`SubsidyCatalog.provenance_for_scheme`).
        scheme: The scheme.
        costing: The measure's costing, holding the records of its purchase and its VAT rate.
        input_ids: The ids of the maximum's other inputs: the answers, the energy a per-kWh payment is paid on, a soft
            loan's financed share.
        cost_level_ids: The ids behind the price level the cost is valued at (`SubsidizedPurchase`), cited with the cost.

    Returns:
        The distinct ids, ascending.
    """
    purchase_ids = costing.purchase_ids_by_category()
    groups = [(scheme_record_id,), input_ids]
    if isinstance(scheme.benefit, LoanTermsBenefit):
        groups += [*purchase_ids.values(), cost_level_ids]
    elif not isinstance(scheme.benefit, OperationalBenefit):
        groups.append(cost_level_ids)
        groups += [purchase_ids[category] for category in scheme.eligible_cost.categories if category in purchase_ids]
        if scheme.eligible_cost.categories and scheme.eligible_cost.basis == "NET":
            groups.append(costing.ids_of(CostingInput.VAT_RATE))
    return ProvenanceLedger.union_of_ids(groups)


def _record_maxima(purchase: SubsidizedPurchase, decision: SubsidyDecision, run: SubsidyRun) -> None:
    """Record the inputs of every scheme maximum of one decision that states an amount and attach their ids.

    The scheme is recorded by its benefit kind, the answers and facts it reads as an award's are (`SubsidyInputRecords`),
    a per-kWh payment's energy sold and the subject's share of it, and a soft loan's financed share when the
    perspective finances; `maximum_provenance_ids` adds the cost blocks. A maximum without an amount keeps no ids.

    Args:
        purchase: The purchase the maxima are for.
        decision: The solver's decision; its `maximum_by_scheme` is replaced in place.
        run: What the purchases of the evaluation share.
    """
    costing = purchase.costing
    for scheme_id, maximum in list(decision.maximum_by_scheme.items()):
        scheme = run.catalog.scheme_by_id(scheme_id)
        if maximum.amount_in_euro is None or scheme is None:
            continue
        input_ids = SubsidyInputRecords.record_answers(run.ledger, scheme, run.context, costing.subject, costing.facts)
        benefit = scheme.benefit
        if isinstance(benefit, OperationalBenefit):
            input_ids += SubsidyInputRecords.record_energy_sold(
                run.ledger,
                benefit.carrier,
                run.energy_sold_in_kwh_per_year.get(benefit.carrier),
                run.simulated_period_fraction,
                costing.subject,
                costing.facts.share_of_energy_sold,
            )
        if isinstance(benefit, LoanTermsBenefit) and run.financing is not None:
            input_ids += (run.ledger.record(LoanTermRecords.plan_record(run.financing, LoanTerm.FINANCED_SHARE)),)
        scheme_record_id = run.catalog.provenance_for_scheme(scheme, run.ledger, scheme.benefit_kind.value)
        decision.maximum_by_scheme[scheme_id] = replace(
            maximum, provenance_ids=maximum_provenance_ids(scheme_record_id, scheme, costing, input_ids, purchase.cost_level_ids)
        )


def stage_purchases_of(
    cost_facts: Iterable["SubjectCostFacts"], context: InstallationContext, existing_assets: Optional[ExistingAssetRegister]
) -> StagePurchases:
    """Return what is bought of each asset class; a unit the house keeps is not in it.

    Args:
        cost_facts: Every subject of the evaluation.
        context: Whether the house is new or already has equipment.
        existing_assets: What the house has.
    """
    bought: Dict[Tuple[ComponentType, Units], float] = {}
    paid: Dict[Tuple[ComponentType, Units], float] = {}
    for item in cost_facts:
        facts = item.facts
        if facts.is_not_installed():
            continue
        if not installation_verdict(facts.asset_class, context, existing_assets, item.subject, facts.own_register_entry).is_new_investment:
            continue
        key = (facts.asset_class, facts.size_unit)
        bought[key] = bought.get(key, 0.0) + facts.size * facts.count
        if not StagePurchases.costs_nothing(facts):
            paid[key] = paid.get(key, 0.0) + facts.size * facts.count
    return StagePurchases(bought, paid)


def _measure_for_subsidy(purchase: SubsidizedPurchase, run: SubsidyRun) -> MeasureForSubsidy:
    """Return one purchase as the cumulation solver reads it."""
    costing = purchase.costing
    # A stated purchase price (a reader's quote, renovisorissues #53) is the whole job, so a
    # scheme's eligible cost sees it, split over the categories as the purchase itself is.
    investment, planning, removal = costing.purchase_blocks()
    cost_by_category = {
        CostCategory.INVESTMENT: investment,
        CostCategory.PLANNING: planning,
        CostCategory.REMOVAL: removal,
    }
    if purchase.cost_factor != 1.0:
        cost_by_category = {category: cost.scale(purchase.cost_factor) for category, cost in cost_by_category.items()}
    measure = MeasureForSubsidy(
        subject=costing.subject,
        facts=costing.facts,
        measure_kind="REPLACE" if costing.replaced_asset is not None else "INSTALL",
        cost_by_category=cost_by_category,
        vat_rate=costing.vat_rate,
    )
    # A piece of a subject a staged plan split is paid on its size share of what the installation
    # sells; the share is 1.0 for every other subject.
    for carrier, energy_in_kwh in run.energy_sold_in_kwh_per_year.items():
        measure.annual_energy_sold_in_kwh[carrier] = energy_in_kwh * costing.facts.share_of_energy_sold
    return measure


def solve_subsidies(
    cost_facts: Sequence["SubjectCostFacts"],
    resolve: Callable[["SubjectCostFacts", ProvenanceLedger], DeviceCosting],
    level: YearZeroPriceLevel,
    stage_start: StageStart,
    run: SubsidyRun,
) -> Dict[int, SubsidyDecision]:
    """Decide the subsidies of every purchase of one evaluation together, before any of them is booked.

    A grant the dwelling gets only once needs all purchases at hand, while each subject records its costing and books its
    entries in its own turn. So the purchases are costed here on a ledger of their own, which is then dropped, by the
    same `resolve` and price levels the booking uses.

    Args:
        cost_facts: Every subject of the evaluation; a unit the house keeps gets no decision.
        resolve: Costs one subject and records it in the given ledger.
        level: The shift into year-0 money of the evaluation; not changed.
        stage_start: The price levels a staged plan books the purchases at.
        run: What the purchases share; its ledger is not written to.

    Returns:
        Position of each purchase in `cost_facts` -> its decision.
    """
    ledger = ProvenanceLedger()
    rates = EscalationRecords(ledger, run.parameters, level.database)
    own_level = YearZeroPriceLevel(
        years=level.years, parameters=level.parameters, database=level.database, price_basis_year=level.price_basis_year, ledger=ledger
    )
    measures: Dict[int, MeasureForSubsidy] = {}
    for index, subject_facts in enumerate(cost_facts):
        costing = resolve(subject_facts, ledger)
        if costing.is_new_investment:
            own_level.add_subject(costing, rates.investment(costing.facts.asset_class), replaced=False)
            measures[index] = _measure_for_subsidy(SubsidizedPurchase.at_price_level(costing, own_level, stage_start), run)
    decisions = solve_dwelling_cumulation(
        run.catalog,
        list(measures.values()),
        run.context,
        run.price_basis_year,
        run.parameters.discount_factor,
        admits=run.mode.admits,
        financed_share=run.financed_share,
        stage_purchases=run.stage_purchases,
        earlier_grants=run.earlier_grants,
    )
    return dict(zip(measures, decisions, strict=True))


def build_subsidy_flows(purchase: SubsidizedPurchase, decision: SubsidyDecision, run: SubsidyRun) -> SubsidyApplicationResult:
    """Book the subsidies decided for one purchase: record what they rest on and lay each award out by its payout kind.

    Args:
        purchase: The purchase, costed on the ledger of `run`.
        decision: Its decision from :func:`solve_subsidies`.
        run: What the purchases of the evaluation share.

    Returns:
        The decision, and its negative, revenue-mirrored SUBSIDY entries in nominal euros of their year.

    Raises:
        ValueError: If the decision is that of another subject.
    """
    costing = purchase.costing
    if decision.measure_subject != costing.subject:
        raise ValueError(f"The subsidy decision of {decision.measure_subject!r} cannot be booked for {costing.subject!r}.")
    params = run.parameters
    ledger = run.ledger
    result = SubsidyApplicationResult(decision)
    _record_maxima(purchase, decision, run)
    for award in decision.applied:
        # The scheme's own provenance, minted by the catalog that loaded and resolved it.
        scheme = run.catalog.scheme_by_id(award.scheme_id)
        assert scheme is not None, f"award for unknown scheme {award.scheme_id}"
        input_ids = SubsidyInputRecords.record_answers(ledger, scheme, run.context, costing.subject, costing.facts)
        if award.payout_kind == PayoutKind.LOAN_TERMS:
            result.loan_term_input_ids[award.scheme_id] = ProvenanceLedger.union_of_ids(
                [result.loan_term_input_ids.get(award.scheme_id, ()), input_ids]
            )
            continue
        if award.payout_kind == PayoutKind.OPERATIONAL and award.operational_carrier is not None:
            input_ids += SubsidyInputRecords.record_energy_sold(
                ledger,
                award.operational_carrier,
                run.energy_sold_in_kwh_per_year.get(award.operational_carrier),
                run.simulated_period_fraction,
                costing.subject,
                costing.facts.share_of_energy_sold,
            )
        provenance_ids = award_provenance_ids(
            # The award's upfront amount in euro; an award paid otherwise is recorded by its payout kind, a category.
            run.catalog.provenance_for_scheme(scheme, ledger, award.upfront_amount, unit="EUR")
            if award.upfront_amount.maximum
            else run.catalog.provenance_for_scheme(scheme, ledger, str(award.payout_kind.value)),
            award,
            scheme,
            costing,
            input_ids,
            purchase.cost_level_ids,
        )
        if award.payout_kind == PayoutKind.UPFRONT_GRANT and award.upfront_amount.maximum > 0:
            result.entries.append(
                CashFlowEntry(
                    year=0,
                    amount_in_euro=award.upfront_amount.as_revenue(),
                    category=CostCategory.SUBSIDY,
                    subject=costing.subject,
                    subsidy_scheme_id=award.scheme_id,
                    provenance_ids=provenance_ids,
                )
            )
        elif award.payout_kind == PayoutKind.TAX_CREDIT_SCHEDULE:
            for offset, amount in enumerate(award.schedule_amounts, start=1):
                if offset > params.observation_period_in_years:
                    break
                result.entries.append(
                    CashFlowEntry(
                        year=offset,
                        amount_in_euro=amount.as_revenue(),
                        category=CostCategory.SUBSIDY,
                        subject=costing.subject,
                        subsidy_scheme_id=award.scheme_id,
                        provenance_ids=provenance_ids,
                    )
                )
        elif award.payout_kind == PayoutKind.OPERATIONAL and award.operational_carrier is not None:
            energy = run.energy_sold_in_kwh_per_year.get(award.operational_carrier, 0.0) * costing.facts.share_of_energy_sold
            for year in range(1, min(award.operational_duration_years, params.observation_period_in_years) + 1):
                result.entries.append(
                    CashFlowEntry(
                        year=year,
                        amount_in_euro=UncertainValue.exact(award.operational_rate_per_kwh * energy).as_revenue(),
                        category=CostCategory.SUBSIDY,
                        subject=costing.subject,
                        subsidy_scheme_id=award.scheme_id,
                        provenance_ids=provenance_ids,
                    )
                )
    return result
