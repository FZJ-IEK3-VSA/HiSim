"""Turn subsidy awards into SUBSIDY cash flows on the timeline.

Eligibility, amounts and cumulation live in the subsidy package. This module builds the `MeasureForSubsidy` the solver
needs, passes it the perspective's subsidy-mode filter so the solver only optimizes over admitted schemes, and
lays each award out by payout kind: ``UPFRONT_GRANT`` at year 0, ``TAX_CREDIT_SCHEDULE`` once per scheduled year
within the horizon, ``OPERATIONAL`` per kWh sold for the award's duration. Without a catalog nothing is booked.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Dict, Iterable, List, Optional, Tuple

from hisim.loadtypes import ComponentType, Units

from hisim.economics.calculators.annualization import annualize
from hisim.economics.calculators.context_resolution import CostingInput, DeviceCosting, installation_verdict
from hisim.economics.calculators.financing_application import LoanTerm, LoanTermRecords
from hisim.economics.calculators.subsidy_inputs import SubsidyInputRecords
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.facts import BillingDeterminants, ExistingAssetRegister
from hisim.economics.financing import FinancingPlan
from hisim.economics.parameters import EconomicParameters
from hisim.economics.perspectives import InstallationContext, SubsidyMode
from hisim.economics.provenance import ProvenanceLedger
from hisim.economics.subsidies import (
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
    solve_cumulation,
)
from hisim.economics.timeline import CashFlowEntry, CostCategory
from hisim.economics.uncertainty import UncertainValue

if TYPE_CHECKING:
    from hisim.economics.evaluator import SubjectCostFacts


@dataclass
class SubsidyApplicationResult:
    """The SUBSIDY cash flows of one measure and the solver's cumulation record.

    It carries no support total, because the financing repayment grant is emitted later; callers derive the total from
    the finished timeline with :func:`nominal_support_from_entries`.
    """

    entries: List[CashFlowEntry] = field(default_factory=list)
    #: The solver's record, present only when a catalog was used.
    decision: Optional[SubsidyDecision] = None
    #: Eligibility/input record ids per LOAN_TERMS scheme_id, wired into `build_financing_flows`.
    loan_term_input_ids: Dict[str, Tuple[int, ...]] = field(default_factory=dict)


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
        cost_level_ids: The ids behind the price level the cost is valued at (`build_subsidy_flows`), cited with the cost.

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
        cost_level_ids: The ids behind the price level the cost is valued at (`build_subsidy_flows`), cited with the cost.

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


def _record_maxima(
    decision: SubsidyDecision,
    subsidy_catalog: SubsidyCatalog,
    costing: DeviceCosting,
    subsidy_context: SubsidyContext,
    ledger: ProvenanceLedger,
    energy_sold: Tuple[Dict[EnergyCarrier, float], float],
    financing: Optional[FinancingPlan],
    cost_level_ids: Tuple[int, ...],
) -> None:
    """Record the inputs of every scheme maximum of one decision that states an amount and attach their ids.

    The scheme is recorded by its benefit kind, the answers and facts it reads as an award's are (`SubsidyInputRecords`),
    a per-kWh payment's energy sold and the subject's share of it, and a soft loan's financed share when the
    perspective finances; `maximum_provenance_ids` adds the cost blocks. A maximum without an amount keeps no ids.

    Args:
        decision: The solver's decision; its `maximum_by_scheme` is replaced in place.
        subsidy_catalog: The catalog the schemes come from.
        costing: The measure's costing.
        subsidy_context: The answers the schemes were assessed against.
        ledger: The evaluation's ledger.
        energy_sold: The installation's annualized energy sold per carrier, in kWh/a, and the simulated period fraction.
        financing: The perspective's financing plan, or None for a cash perspective.
        cost_level_ids: The ids behind the price level the cost is valued at.
    """
    for scheme_id, maximum in list(decision.maximum_by_scheme.items()):
        scheme = subsidy_catalog.scheme_by_id(scheme_id)
        if maximum.amount_in_euro is None or scheme is None:
            continue
        input_ids = SubsidyInputRecords.record_answers(ledger, scheme, subsidy_context, costing.subject, costing.facts)
        benefit = scheme.benefit
        if isinstance(benefit, OperationalBenefit):
            input_ids += SubsidyInputRecords.record_energy_sold(
                ledger, benefit.carrier, energy_sold[0].get(benefit.carrier), energy_sold[1], costing.subject, costing.facts.share_of_energy_sold
            )
        if isinstance(benefit, LoanTermsBenefit) and financing is not None:
            input_ids += (ledger.record(LoanTermRecords.plan_record(financing, LoanTerm.FINANCED_SHARE)),)
        scheme_record_id = subsidy_catalog.provenance_for_scheme(scheme, ledger, scheme.benefit_kind.value)
        decision.maximum_by_scheme[scheme_id] = replace(
            maximum, provenance_ids=maximum_provenance_ids(scheme_record_id, scheme, costing, input_ids, cost_level_ids)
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


def build_subsidy_flows(
    costing: DeviceCosting,
    subsidy_catalog: Optional[SubsidyCatalog],
    subsidy_context: SubsidyContext,
    subsidy_mode: SubsidyMode,
    billing: List[BillingDeterminants],
    simulated_period_fraction: float,
    ledger: ProvenanceLedger,
    parameters: EconomicParameters,
    price_basis_year: int,
    cost_factor: float = 1.0,
    cost_level_ids: Tuple[int, ...] = (),
    financed_share: float = 1.0,
    financing: Optional[FinancingPlan] = None,
    stage_purchases: Optional[StagePurchases] = None,
) -> SubsidyApplicationResult:
    """Return the SUBSIDY flows of one measure.

    It builds the measure record the solver needs (costs by category, INSTALL or REPLACE, VAT rate, annualized energy
    sold), runs the cumulation solver over the schemes the perspective admits and lays each award out by payout kind.
    The costs are gross, before any other support, so eligible-cost caps bind on the figure the legal texts mean.
    Scheme validity is tested against `price_basis_year`, the economic "today", not the simulated weather year. The
    perspective's financed share is handed to the solver, so a soft loan's repayment grant is valued on the measure's
    financed net investment (matching what financing books for a single-measure financed perspective using that loan
    scheme), rather than on the gross measure cost.

    Args:
        costing: The measure's resolved costing: cost blocks, facts for the eligibility conditions, VAT
            rate and whether an asset is being replaced.
        subsidy_catalog: The country catalog, or None, in which case nothing is booked.
        subsidy_context: The applicant and building answers the conditions read.
        subsidy_mode: The perspective's mode (NONE, FULL, ONLY, EXCLUDE); its `admits` predicate filters schemes before
            the solver optimizes.
        billing: All carriers' billing determinants; only `energy_sold_in_kwh` is read, for OPERATIONAL payouts, scaled
            by the subject's ``share_of_energy_sold``.
        simulated_period_fraction: Simulated share of a year, which annualizes the sold energy.
        ledger: Provenance ledger; each applied scheme's record is interned into it.
        parameters: Economic parameters; supply the horizon that truncates schedules and the discount factor the solver
            uses to compare payout timings.
        price_basis_year: The economic "today" scheme validity is tested against.
        cost_factor: Price level of year 0 relative to the price basis year for this purchase
            (`YearZeroPriceLevel.purchase`); 1.0 for a stated price. The solver sees the cost in year-0
            money.
        cost_level_ids: The ledger id of the escalation rate `cost_factor` was computed with, cited by every amount
            that depends on the cost; empty when the purchase is not escalated.
        financed_share: Share of the year-0 net investment the perspective's loan finances, in [0, 1]; 1.0 when the
            perspective buys for cash, so the solver values a repayment grant on the whole net measure cost.
        financing: The perspective's financing plan, whose financed share a soft loan's maximum cites; None for cash.
        stage_purchases: What the evaluation buys of each asset class, for a scheme all of it shares.

    Returns:
        The result: negative, revenue-mirrored SUBSIDY entries in nominal euros of their year, and the solver's
            decision
        (applied, rejected, undetermined). Both are empty without a catalog.
    """
    params = parameters
    result = SubsidyApplicationResult()
    if subsidy_catalog is None:
        return result
    # A stated purchase price (a reader's quote, renovisorissues #53) is the whole job, so a
    # scheme's eligible cost sees it, split over the categories as the purchase itself is.
    investment, planning, removal = costing.purchase_blocks()
    cost_by_category = {
        CostCategory.INVESTMENT: investment,
        CostCategory.PLANNING: planning,
        CostCategory.REMOVAL: removal,
    }
    if cost_factor != 1.0:
        cost_by_category = {category: cost.scale(cost_factor) for category, cost in cost_by_category.items()}
    measure = MeasureForSubsidy(
        subject=costing.subject,
        facts=costing.facts,
        measure_kind="REPLACE" if costing.replaced_asset is not None else "INSTALL",
        cost_by_category=cost_by_category,
        vat_rate=costing.vat_rate,
    )
    energy_sold: Dict[EnergyCarrier, float] = measure.annual_energy_sold_in_kwh
    installation_energy_sold: Dict[EnergyCarrier, float] = {}
    for determinants in billing:
        if determinants.energy_sold_in_kwh:
            # This site guards a zero divisor, the energy calculator does not (see
            # calculators/annualization.py). A piece of a subject a staged plan split is paid on its
            # size share of what the installation sells (`ComponentCostFacts.share_of_energy_sold`);
            # 1.0 for every other subject.
            installation_energy_sold[determinants.carrier] = annualize(
                determinants.energy_sold_in_kwh, simulated_period_fraction, guard_zero=True
            )
            energy_sold[determinants.carrier] = installation_energy_sold[determinants.carrier] * costing.facts.share_of_energy_sold
    # Scheme validity follows the price basis year — the economic "today" — not the
    # (possibly historical) weather year of the simulation.
    decision = solve_cumulation(
        subsidy_catalog,
        measure,
        subsidy_context,
        price_basis_year,
        params.discount_factor,
        admits=subsidy_mode.admits,
        financed_share=financed_share,
        stage_purchases=stage_purchases,
    )
    result.decision = decision
    _record_maxima(decision, subsidy_catalog, costing, subsidy_context, ledger, (installation_energy_sold, simulated_period_fraction), financing, cost_level_ids)
    for award in decision.applied:
        # The scheme's own provenance, minted by the catalog that loaded and resolved it.
        scheme = subsidy_catalog.scheme_by_id(award.scheme_id)
        assert scheme is not None, f"award for unknown scheme {award.scheme_id}"
        input_ids = SubsidyInputRecords.record_answers(ledger, scheme, subsidy_context, costing.subject, costing.facts)
        if award.payout_kind == PayoutKind.LOAN_TERMS:
            result.loan_term_input_ids[award.scheme_id] = ProvenanceLedger.union_of_ids(
                [result.loan_term_input_ids.get(award.scheme_id, ()), input_ids]
            )
            continue
        if award.payout_kind == PayoutKind.OPERATIONAL and award.operational_carrier is not None:
            input_ids += SubsidyInputRecords.record_energy_sold(
                ledger,
                award.operational_carrier,
                installation_energy_sold.get(award.operational_carrier),
                simulated_period_fraction,
                costing.subject,
                costing.facts.share_of_energy_sold,
            )
        provenance_ids = award_provenance_ids(
            # The award's upfront amount in euro; an award paid otherwise is recorded by its payout kind, a category.
            subsidy_catalog.provenance_for_scheme(scheme, ledger, award.upfront_amount, unit="EUR")
            if award.upfront_amount.maximum
            else subsidy_catalog.provenance_for_scheme(scheme, ledger, str(award.payout_kind.value)),
            award,
            scheme,
            costing,
            input_ids,
            cost_level_ids,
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
            energy = measure.annual_energy_sold_in_kwh.get(award.operational_carrier, 0.0)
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
