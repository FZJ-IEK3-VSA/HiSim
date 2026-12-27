"""Entry points that drive each worked-example group through the engine (cost-spec-v2 §3.5).

One `_<group>_values` function per workbook group — financing, discounting, tariffs, subsidies,
modernization_levy, end_to_end — each mapping an example's inputs onto the engine surface under
test and returning the computed values by label; the dispatch table in `test_worked_examples.py`
maps group name to function one to one. Moved out of `test_worked_examples.py` (PR-3
review, 500-line rule): these are the library the parametrized driver dispatches into, not
tests themselves. The rule for writing one is unchanged — a runner exercises the *engine's own*
entry points and never re-implements the arithmetic the workbook cross-checks.
"""

import re
from typing import Any, ClassVar, Dict, List, Tuple

from hisim.contracts.cost_facts import ComponentCostFacts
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
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.database import CostDatabase
from hisim.economics.evaluator import EconomicEvaluator, EvaluationInputs, SubjectCostFacts
from hisim.economics.facts import BillingDeterminants, ExistingAsset, ExistingAssetRegister
from hisim.economics.financing import FinancingPlan, LoanType, loan_flows
from hisim.economics.parameters import EconomicParameters
from hisim.economics.perspectives import InstallationContext, Perspective, SubsidyMode
from hisim.economics.subsidies import (
    Condition,
    EligibleCostSpec,
    MeasureForSubsidy,
    PayoutKind,
    SubsidyBuildingContext,
    SubsidyCatalog,
    SubsidyContext,
    SubsidyScheme,
    parse_benefit,
    solve_cumulation,
)
from hisim.economics.tariffs import apply_tariff
from hisim.economics.timeline import CashFlowEntry, CashFlowTimeline, CostCategory
from hisim.loadtypes import ComponentType, Units

#: no device entries and no escalation defaults, so no shipped price can leak into an example.
SYNTHETIC_COUNTRY = "XX"
#: The price basis year every example is evaluated at.
EXAMPLE_YEAR = 2024


class SyntheticCarbonData:
    """The carbon figures the synthetic `XX` cost database ships, for the CO2-price example.

    The CO2 price component of a bill is priced off the *database* — the price entry's emission
    factor and its `co2_price_exposure` share, times the country's CO2 price trajectory — not off
    the tariff contract a workbook brings. Those three numbers therefore cannot be workbook inputs,
    so they live here, are written into the fixture database by
    `tests/test_worked_examples.py::fixture_synthetic_database`, and are *copied* into the
    `co2_price_from_trajectory` workbook as declared inputs. A change here that the workbook does
    not follow fails that example instead of silently re-baselining it — the same arrangement the
    modernization-levy example uses for the statutory percentages of `allocation_DE_2024.json`.

    The trajectory is deliberately three widely spaced points, so the step interpolation of
    `Co2PricePath.price` (the last point at or before a year applies) is visible in the example's
    per-year figures rather than hidden inside a smooth curve.
    """

    #: Emission factor of the synthetic electricity entry, in kg CO2 per kWh.
    EMISSION_FACTOR_IN_KG_PER_KWH = 0.4

    #: Share of the emissions the CO2 price applies to; 1.0 = the working price contains no carbon
    #: cost yet, so the whole volume is exposed (§3.5's rule against double counting).
    CO2_PRICE_EXPOSURE = 1.0

    #: Name of the trajectory in the fixture's `co2_price_paths.json`.
    PRICE_PATH_NAME = "worked_example"

    #: Calendar year -> EUR per ton CO2, read with step interpolation.
    PRICE_PATH_POINTS: ClassVar = {"2024": 50.0, "2027": 80.0, "2030": 110.0}


class FractionBounds:
    """Accepted range for the fraction-typed inputs of a worked example (§3.2).

    Rates and shares are read from workbooks as bare floats, which makes one authoring mistake
    invisible: writing `interest_rate: 3` for "3 %" passes the whole engine-vs-Excel chain, because
    both sides consume the same mis-scaled number and therefore agree on a physically wrong answer.
    The workbook cannot catch it either — a cross-check compares two derivations of the same input,
    not the input against reality. So the runners bound it here instead.

    The range is the closed unit interval: every fraction-typed input of the library today is a
    non-negative share or rate below 1, and both ends must be inclusive (a zero-interest financing
    example and a zero maintenance rate both exist). It deliberately does *not* cover the price
    escalation rates, which may legitimately be negative.
    """

    MINIMUM = 0.0
    MAXIMUM = 1.0


def _fraction(inputs: Dict[str, Any], label: str, default: float) -> float:
    """Reads one fraction-typed input and bounds it to :class:`FractionBounds`.

    The single reader for every rate and share a workbook declares, so the range check cannot be
    forgotten at one of the call sites. A value outside the range names the input, the value and
    the accepted range, because the reader of the message is whoever wrote the workbook row.

    Args:
        inputs: The example's declared inputs.
        label: The input label to read.
        default: Value to use when the example does not declare the label.

    Returns:
        The declared value as a float, or `default` when the label is absent.

    Raises:
        ValueError: If the declared value is outside the closed unit interval.
    """
    if label not in inputs:
        return default
    value = float(inputs[label])
    if not FractionBounds.MINIMUM <= value <= FractionBounds.MAXIMUM:
        raise ValueError(
            f"worked example declares {label} = {value!r}, which is outside the accepted range "
            f"[{FractionBounds.MINIMUM}, {FractionBounds.MAXIMUM}] for a fraction; a rate or share "
            "is a fraction, not a percentage, so 3 % is 0.03."
        )
    return value


def _financing_values(inputs: Dict[str, Any]) -> Dict[str, float]:
    """Runs `loan_flows` and exposes the loan schedule under the worked-example labels (§4.4).

    Flattens the year-by-year schedule into the `*_year_<n>_in_euro` labels the workbooks use, so
    an example can assert intermediates — year-1 interest, remaining debt at year 5 — and not only
    the annuity. Two conveniences worth knowing: a workbook may state either the principal
    directly or a net investment plus a financed share (the evaluator finances a share of the
    year-0 net investment; the loan itself only ever sees the resulting principal), and
    `annuity_via_pmt_in_euro` is the same engine number under a second label, so a workbook cell
    computed with Excel's `PMT` is compared against the engine rather than against itself.

    `loan_type` is read from the workbook when it is declared and defaults to `ANNUITY` when it is
    not; a value that is not a `LoanType` member aborts the example with the list of the ones that
    are, instead of raising a bare `ValueError` from the enum constructor.
    """
    declared_loan_type = str(inputs.get("loan_type", LoanType.ANNUITY.value))
    try:
        loan_type = LoanType(declared_loan_type)
    except ValueError as error:
        raise ValueError(
            f"worked example declares loan_type {declared_loan_type!r}, which is not a LoanType; "
            f"expected one of {[member.value for member in LoanType]}."
        ) from error
    plan = FinancingPlan(
        financed_share=_fraction(inputs, "financed_share", 1.0),
        nominal_interest_rate=_fraction(inputs, "interest_rate", 0.0),
        term_in_years=int(inputs["duration_in_years"]),
        type=loan_type,
    )
    if "principal_in_euro" in inputs:
        principal = float(inputs["principal_in_euro"])
    else:
        # The evaluator finances a share of the year-0 net investment (§4.4); the loan itself
        # only ever sees the resulting principal.
        principal = float(inputs["net_investment_in_euro"]) * plan.financed_share
    disbursement, schedule = loan_flows(plan, UncertainValue.exact(principal))

    values: Dict[str, float] = {
        "principal_in_euro": principal,
        "disbursement_in_euro": disbursement.best_estimate,
    }
    remaining = principal
    total_interest = 0.0
    total_repayment = 0.0
    for year, interest, repayment in schedule:
        values[f"interest_year_{year}_in_euro"] = interest.best_estimate
        values[f"principal_repayment_year_{year}_in_euro"] = repayment.best_estimate
        remaining -= repayment.best_estimate
        values[f"remaining_debt_year_{year}_in_euro"] = remaining
        total_interest += interest.best_estimate
        total_repayment += repayment.best_estimate
    annuity = schedule[0][1].best_estimate + schedule[0][2].best_estimate
    values["annuity_in_euro"] = annuity
    values["annuity_via_pmt_in_euro"] = annuity
    values["total_interest_in_euro"] = total_interest
    values["total_repayment_in_euro"] = total_repayment
    values["total_payments_in_euro"] = total_interest + total_repayment
    return values


def _discounting_values(inputs: Dict[str, Any]) -> Dict[str, float]:
    """Discounts a hand-written cash-flow series with the engine's own timeline and factors.

    Reads `cash_flow_year_<n>_in_euro` labels out of the workbook's input table, feeds them into a
    real `CashFlowTimeline` and reports the per-year discount factors, the per-year discounted
    amounts, the NPV, the annuity factor and the EAC. Everything is routed through
    `EconomicParameters.discount_factor` and `CashFlowTimeline.npv` — the canonical helpers of
    W4.3 — so the comparison is against Excel's `NPV`/`PMT`, not against a formula retyped here.
    Like `_financing_values` it publishes the annuity factor twice, under a plain and a
    `_via_pmt` label, so a workbook may derive it either way.
    """
    rate = _fraction(inputs, "interest_rate", 0.0)
    horizon = int(inputs["observation_period_in_years"])
    parameters = EconomicParameters(observation_period_in_years=horizon, interest_rate=rate)
    # The workbook gives net figures per year, of either sign, all booked under one neutral
    # category — so this synthetic timeline opts out of the §3.9 sign convention (W3.7).
    timeline = CashFlowTimeline(validate=False)
    for label, value in inputs.items():
        match = re.match(r"^cash_flow_year_(\d+)_in_euro$", label)
        if match is None:
            continue
        timeline.add(
            CashFlowEntry(
                year=int(match.group(1)),
                amount_in_euro=UncertainValue.exact(float(value)),
                # The series is given as net figures per year, so one neutral category carries
                # them all; discounting is category-blind (§3.6).
                category=CostCategory.INVESTMENT,
                subject="worked example",
            )
        )
    annuity_factor = parameters.annuity_factor()
    net_present_value = timeline.npv(rate).best_estimate
    values = {
        "annuity_factor": annuity_factor,
        "annuity_factor_via_pmt": annuity_factor,
        "npv_in_euro": net_present_value,
        "eac_in_euro": net_present_value * annuity_factor,
    }
    for year in range(horizon + 1):
        values[f"discount_factor_year_{year}"] = parameters.discount_factor(year)
        year_only = timeline.filtered(lambda entry, wanted=year: entry.year == wanted)
        values[f"discounted_cash_flow_year_{year}_in_euro"] = year_only.npv(rate).best_estimate
    return values


def _controllability_kind(inputs: Dict[str, Any]) -> ControllabilityKind:
    """Reads the `controllability_kind` input as a `ControllabilityKind` member (§8.2).

    The kind selects which of the discount's two amount fields the billing engine reads, so a
    misspelled workbook value used to make the discount silently worth nothing. Reading it through
    the enum turns that into an aborted example naming the accepted values, the same way
    `loan_type` is read in `_financing_values`.
    """
    declared = str(inputs.get("controllability_kind", ControllabilityKind.NONE.value))
    try:
        return ControllabilityKind(declared)
    except ValueError as error:
        raise ValueError(
            f"worked example declares controllability_kind {declared!r}, which is not a "
            f"ControllabilityKind; expected one of {[member.value for member in ControllabilityKind]}."
        ) from error


def _time_of_use_bands(inputs: Dict[str, Any]) -> Tuple[List[TimeOfUseBand], Dict[str, float]]:
    """Parses the two time-of-use band families and checks that they describe the same bands.

    A workbook declares a band twice — `band_<name>_price_in_euro_per_kwh` on the contract side and
    `band_<name>_energy_in_kwh` on the meter side — and nothing but the shared `<name>` ties the two
    together. So the names are compared here: a price without energy, or energy without a price, is
    an authoring mistake that would otherwise bill the missing side at the fallback band and still
    look plausible.

    Bands are built in the **workbook's declared row order**, not sorted, because the first band of
    a contract is its fallback (`tariffs.time_of_use_band_for`). Sorting them alphabetically — what
    this used to do — picked a fallback the workbook author never chose. The generated YAML
    preserves row order, so `inputs.items()` is that order.

    Returns:
        `(bands, energy_per_band)` — the contract's bands in declared order, and the meter's kWh
        per band name.

    Raises:
        ValueError: If the price-band names and the energy-band names are not the same set.
    """
    prices: Dict[str, float] = {}
    energies: Dict[str, float] = {}
    for label, value in inputs.items():
        price_match = re.match(r"^band_([a-z0-9]+)_price_in_euro_per_kwh$", label)
        if price_match is not None:
            prices[price_match.group(1)] = float(value)
            continue
        energy_match = re.match(r"^band_([a-z0-9]+)_energy_in_kwh$", label)
        if energy_match is not None:
            energies[energy_match.group(1)] = float(value)
    if set(prices) != set(energies):
        raise ValueError(
            "worked example declares time-of-use bands inconsistently: priced bands "
            f"{sorted(prices)} but metered bands {sorted(energies)}. Every band needs both a "
            "band_<name>_price_in_euro_per_kwh and a band_<name>_energy_in_kwh row, under the "
            "same <name>."
        )
    bands = [
        TimeOfUseBand(name=name, price_in_euro_per_kwh=UncertainValue.exact(price))
        for name, price in prices.items()
    ]
    return bands, energies


def _tariff_contract(inputs: Dict[str, Any], bands: List[TimeOfUseBand]) -> TariffContract:
    """Builds the contract an example describes through its flat input labels (§8.2).

    Workbooks are two-column tables, so a nested contract has to be expressed as flat labels:
    `supply_kind`, `working_price_in_euro_per_kwh`, the time-of-use bands (parsed by
    :func:`_time_of_use_bands` and passed in, so the contract and the meter cannot disagree about
    which bands exist), plus the capacity-charge, feed-in and controllability keys. Every key is
    optional and defaults to the neutral value (0.0 / NONE), which is what lets one example
    describe a bare flat tariff and the next a fully loaded contract without a schema per case.
    """
    supply = TariffSupply(
        kind=SupplyKind(str(inputs.get("supply_kind", "FLAT"))),
        working_price_in_euro_per_kwh=UncertainValue.exact(float(inputs.get("working_price_in_euro_per_kwh", 0.0))),
        bands=bands,
        spot_series="worked_example" if inputs.get("supply_kind") == "DYNAMIC" else None,
        markup_in_euro_per_kwh=UncertainValue.exact(float(inputs.get("markup_in_euro_per_kwh", 0.0))),
        grid_fee_in_euro_per_kwh=UncertainValue.exact(float(inputs.get("grid_fee_in_euro_per_kwh", 0.0))),
        taxes_and_levies_in_euro_per_kwh=UncertainValue.exact(
            float(inputs.get("taxes_and_levies_in_euro_per_kwh", 0.0))
        ),
    )
    return TariffContract(
        id="WORKED_EXAMPLE",
        carrier=EnergyCarrier.ELECTRICITY,
        country=SYNTHETIC_COUNTRY,
        region=None,
        valid_from_year=EXAMPLE_YEAR,
        supply=supply,
        standing_charge_in_euro_per_year=UncertainValue.exact(
            float(inputs.get("standing_charge_in_euro_per_year", 0.0))
        ),
        capacity_charge=CapacityCharge(
            kind=CapacityChargeKind(str(inputs.get("capacity_charge_kind", "NONE"))),
            price_in_euro_per_kw=UncertainValue.exact(float(inputs.get("capacity_price_in_euro_per_kw", 0.0))),
        ),
        feed_in=FeedIn(
            kind=FeedInKind(str(inputs.get("feed_in_kind", "NONE"))),
            rate_in_euro_per_kwh=UncertainValue.exact(float(inputs.get("feed_in_rate_in_euro_per_kwh", 0.0))),
        ),
        controllability_discount=ControllabilityDiscount(
            kind=_controllability_kind(inputs),
            annual_amount_in_euro=UncertainValue.exact(float(inputs.get("controllability_amount_in_euro", 0.0))),
            grid_fee_reduction_share=_fraction(inputs, "grid_fee_reduction_share", 0.0),
        ),
        source_ids=("inline:worked example",),
    )


def _tariff_values(inputs: Dict[str, Any]) -> Dict[str, float]:
    """Bills one year with `apply_tariff` and exposes the bill under the example labels (§8.4).

    Assembles the `BillingDeterminants` from the example's quantities — total kWh, per-band kWh,
    sold kWh, the integrated cost of a dynamic year, the billing-period peak — and publishes the
    resulting bill per cost category plus the §8.5 decomposition, published under the labels the
    workbooks use: `mean_working_price_in_euro_per_kwh` (the engine's `mean_energy_price...`, named
    for what it is — a working price that excludes the standing charge) and
    `bill_at_mean_price_in_euro` (the engine's `volume_effect_in_euro`: what the same volume would
    have cost at the year's average price). Categories absent from a bill are reported as 0.0
    rather than omitted, so a workbook can assert "no capacity charge" as a value instead of by
    silence.
    `apply_tariff` is a pure *year-1* billing engine; escalation and the multi-year projection
    belong to the evaluator and are covered by the end-to-end group instead.
    """
    bands, per_band = _time_of_use_bands(inputs)
    contract = _tariff_contract(inputs, bands)
    determinants = BillingDeterminants(
        carrier=EnergyCarrier.ELECTRICITY,
        energy_bought_in_kwh=float(inputs.get("energy_bought_in_kwh", 0.0)),
        energy_sold_in_kwh=float(inputs.get("energy_sold_in_kwh", 0.0)),
        energy_bought_per_band_in_kwh=per_band,
        cost_integrated_in_euro=(
            float(inputs["cost_integrated_in_euro"]) if "cost_integrated_in_euro" in inputs else None
        ),
        annual_peak_in_kw=float(inputs.get("annual_peak_in_kw", 0.0)),
        mean_spot_price_in_euro_per_kwh=(
            float(inputs["mean_spot_price_in_euro_per_kwh"]) if "mean_spot_price_in_euro_per_kwh" in inputs else None
        ),
    )
    bill = apply_tariff(determinants, contract)
    zero = UncertainValue.exact(0.0)
    return {
        "energy_working_in_euro": bill.by_category.get(CostCategory.ENERGY_WORKING, zero).best_estimate,
        "energy_standing_in_euro": bill.by_category.get(CostCategory.ENERGY_STANDING, zero).best_estimate,
        "energy_capacity_charge_in_euro": bill.by_category.get(CostCategory.ENERGY_CAPACITY_CHARGE, zero).best_estimate,
        "feed_in_revenue_in_euro": bill.by_category.get(CostCategory.FEED_IN_REVENUE, zero).best_estimate,
        "total_bill_in_euro": bill.total().best_estimate,
        "mean_working_price_in_euro_per_kwh": bill.mean_energy_price_in_euro_per_kwh,
        "bill_at_mean_price_in_euro": bill.volume_effect_in_euro,
        "flexibility_value_in_euro": bill.flexibility_value_in_euro,
        "marginal_price_components_in_euro_per_kwh": contract.marginal_purchase_price_components().best_estimate,
    }


def _subsidy_scheme(letter: str, inputs: Dict[str, Any]) -> SubsidyScheme:
    """Builds one synthetic scheme from the `scheme_<letter>_*` input labels (§5.2).

    Schemes are addressed by a single letter (`scheme_a_rate`, `scheme_b_payout_kind`, …) so a
    workbook can describe a cumulation problem of two or three schemes in a flat table; the
    eligibility condition is always the empty `all` tree, i.e. satisfied by every context, because
    these examples test the *arithmetic* of stacking and capping, not eligibility. The two
    eligible-cost caps are read positionally as (first dwelling unit, each further unit).
    """
    prefix = f"scheme_{letter}_"
    scheme_id = f"SCHEME_{letter.upper()}"
    # The benefit payload is built through the catalog parser (W2.2), so a worked example
    # exercises exactly the typing the shipped catalogs go through.
    raw_benefit: Dict[str, Any] = {"kind": str(inputs[f"{prefix}benefit_kind"])}
    if f"{prefix}rate" in inputs:
        raw_benefit["rate"] = float(inputs[f"{prefix}rate"])
    if f"{prefix}amount_in_euro" in inputs:
        raw_benefit["amount"] = float(inputs[f"{prefix}amount_in_euro"])
    if f"{prefix}years" in inputs:
        raw_benefit["years"] = int(inputs[f"{prefix}years"])
    benefit_kind, benefit = parse_benefit(raw_benefit, scheme_id)
    caps = []
    if f"{prefix}cap_first_unit_in_euro" in inputs:
        caps.append(float(inputs[f"{prefix}cap_first_unit_in_euro"]))
    if f"{prefix}cap_further_unit_in_euro" in inputs:
        caps.append(float(inputs[f"{prefix}cap_further_unit_in_euro"]))
    return SubsidyScheme(
        id=scheme_id,
        country=SYNTHETIC_COUNTRY,
        region=None,
        valid_from="1900-01-01",
        valid_to=None,
        legal_basis="synthetic worked-example scheme (cost-spec-v2 §3)",
        url="https://example.invalid/worked-example",
        asset_classes=[ComponentType.HEAT_PUMP],
        measure_kinds=["INSTALL", "REPLACE"],
        eligibility=Condition(kind="all"),  # no children: satisfied by every context
        benefit_kind=benefit_kind,
        benefit=benefit,
        eligible_cost=EligibleCostSpec(cap_per_dwelling_unit_in_euro=caps),
        cumulation_group=(str(inputs["cumulation_group"]) if "cumulation_group" in inputs else None),
        combined_rate_cap=(_fraction(inputs, "combined_rate_cap", 0.0) if "combined_rate_cap" in inputs else None),
        excludes=([str(inputs[f"{prefix}excludes"])] if f"{prefix}excludes" in inputs else []),
        payout_kind=PayoutKind(str(inputs[f"{prefix}payout_kind"])),
    )


def _subsidy_values(inputs: Dict[str, Any]) -> Dict[str, float]:
    """Solves the cumulation problem of a tiny in-memory catalog (§5.4).

    Discovers how many schemes the example declares from its `scheme_<letter>_` labels, builds a
    catalog out of them and runs the real solver, then publishes the per-scheme award, the upfront
    total, any tax-credit instalments, the support NPV and the effective support share. The
    catalog is in-memory and the country synthetic, so the shipped BEG/§35c definitions cannot
    influence a result; the cap that *is* asserted comes from the example's own numbers.

    Every published figure comes out of the engine, `support_npv_in_euro` included: it is
    `SubsidyDecision.discounted_support_in_euro`, the solver's *own* objective value for the
    combination it chose, so an example asserting it pins the discounting convention that choice
    was made under rather than a re-addition of the awards performed here.
    `effective_support_share` is that discounted support over the measure cost — not the upfront
    total over it, which reported 0 % support for a scheme paid entirely as instalments.

    **Two signs, one quantity.** The solver reports awards as positive *magnitudes* — its own
    vocabulary, and the one `UncertainValue.scale` requires, since it refuses negative factors —
    so every `scheme_*_award_in_euro`, `total_upfront_award_in_euro` and `support_npv_in_euro`
    here is positive. `support_ledger_npv_in_euro` is the same support as it reaches the timeline:
    negative cost, the sign `award.upfront_amount.as_revenue()` gives it at the single site that
    mirrors it (`calculators/subsidy_application.py`, §3.9). Publishing both is what lets the
    `subsidies/` workbooks state which convention each row is in instead of implying one.
    """
    letters = sorted({match.group(1) for match in (re.match(r"^scheme_([a-z])_", key) for key in inputs) if match})
    schemes = [_subsidy_scheme(letter, inputs) for letter in letters]
    catalog = SubsidyCatalog(
        schemes=schemes,
        questions={},
        snapshot_date=None,
        overall_cap_share=None,
        base_path="",
        country=SYNTHETIC_COUNTRY,
    )
    measure_cost = float(inputs["measure_cost_in_euro"])
    if measure_cost <= 0.0:
        # Every benefit in this group is a share of, or a cap against, this cost, so a
        # non-positive one has no meaning; it used to be absorbed by a 0.0 support share.
        raise ValueError(
            f"worked example declares measure_cost_in_euro = {measure_cost!r}; a subsidised "
            "measure must cost more than zero, since every benefit in this group is a share of "
            "or a cap against that cost."
        )
    facts = ComponentCostFacts(
        asset_class=ComponentType.HEAT_PUMP,
        size=float(inputs.get("measure_size_in_kw", 10.0)),
        size_unit=Units.KILOWATT,
    )
    measure = MeasureForSubsidy(
        subject="measure",
        facts=facts,
        measure_kind="INSTALL",
        cost_by_category={CostCategory.INVESTMENT: UncertainValue.exact(measure_cost)},
    )
    dwelling_units = int(inputs.get("dwelling_units", 1))
    context = SubsidyContext(building=SubsidyBuildingContext(dwelling_units=dwelling_units))
    parameters = EconomicParameters(interest_rate=_fraction(inputs, "interest_rate", 0.0))
    decision = solve_cumulation(catalog, measure, context, EXAMPLE_YEAR, parameters.discount_factor)

    awards = {award.scheme_id: award for award in decision.applied}
    values: Dict[str, float] = {}
    for letter in letters:
        award = awards.get(f"SCHEME_{letter.upper()}")
        values[f"scheme_{letter}_award_in_euro"] = award.upfront_amount.best_estimate if award is not None else 0.0
    total_upfront = sum(award.upfront_amount.best_estimate for award in decision.applied)
    schedule_total = 0.0
    for award in decision.applied:
        for offset, amount in enumerate(award.schedule_amounts, start=1):
            values[f"tax_credit_year_{offset}_in_euro"] = amount.best_estimate
            schedule_total += amount.best_estimate
    support_npv = decision.discounted_support_in_euro
    values["total_upfront_award_in_euro"] = total_upfront
    values["tax_credit_total_in_euro"] = schedule_total
    values["support_npv_in_euro"] = support_npv
    values["support_ledger_npv_in_euro"] = -support_npv
    values["effective_support_share"] = support_npv / measure_cost
    cap = schemes[0].eligible_cost.cap_for_units(dwelling_units)
    if cap is not None:
        values["eligible_cap_in_euro"] = cap
    return values


def _levy_scheme(scheme_id: str, asset_class: ComponentType, rate: float) -> SubsidyScheme:
    """A synthetic upfront grant of `rate` on one asset class, for the levy package example.

    The §559 Abs. 2 subsidy deduction is half of what the levy example is about, so the package
    needs support that is *attributable to one measure* — which is exactly what a per-asset-class
    scheme produces. Eligibility is the empty `all` tree (satisfied by every context), because the
    example asserts the levy arithmetic, not who qualifies.
    """
    benefit_kind, benefit = parse_benefit({"kind": "SHARE_OF_ELIGIBLE_COST", "rate": rate}, scheme_id)
    return SubsidyScheme(
        id=scheme_id,
        country="DE",
        region=None,
        valid_from="1900-01-01",
        valid_to=None,
        legal_basis="synthetic worked-example scheme (cost-spec-v2 §3)",
        url="https://example.invalid/worked-example",
        asset_classes=[asset_class],
        measure_kinds=["INSTALL", "REPLACE"],
        eligibility=Condition(kind="all"),
        benefit_kind=benefit_kind,
        benefit=benefit,
        eligible_cost=EligibleCostSpec(),
        cumulation_group=None,
        combined_rate_cap=None,
        excludes=[],
        payout_kind=PayoutKind.UPFRONT_GRANT,
    )


def _modernization_levy_values(inputs: Dict[str, Any], database: CostDatabase) -> Dict[str, float]:
    """Evaluates a mixed retrofit package under the landlord/tenant split (§6.4, D27).

    The entry point of the `modernization_levy` group, and the only one that reaches the allocation
    layer: two subjects (a heat pump and a wall insulation, sized in kW and m²), each with its own
    upfront grant, are evaluated for a rented German building with a declared living area and cold
    rent. Published are the engine's booked levy — the tenant leg of the minted transfer pair — its
    present value and both payers' NPVs, plus the paragraph split, which the timeline deliberately
    does not carry separately (see `actors.DE2024Ruleset.modernization_levy_entries`) and which is
    therefore read from the ruleset's `compute_modernization_levy` on the *engine's own* levy
    basis, obtained from the public `build_timeline`.

    Both caps and both **uncapped** legs come off that same outcome object rather than being
    re-derived here (`ModernizationLevyOutcome`). The uncapped legs are what make the statutory
    percentages testable at all: in this package each capped leg lands exactly on its cap, so the
    capped figures are the same number whatever the rate is.

    **Why this runner uses `country="DE"`** while every other end-to-end example prices against
    the synthetic `XX` country (D17): §559e is German law, and the ruleset is selected by country.
    No shipped *price* can leak in even so — every device figure is overridden and the package has
    no energy bill at all — but the statutory percentages do come from the shipped
    `allocation_DE_2024.json`. The workbook therefore declares them as inputs and derives its
    expected values from those copies, which makes a change to the shipped legal parameters fail
    this example loudly instead of silently re-baselining it.
    """
    from hisim.economics.actors import AllocationContext, DE2024Ruleset, get_ruleset
    from hisim.economics.perspectives import ActorScope
    from hisim.economics.provenance import ProvenanceLedger
    from hisim.economics.timeline import Actor

    horizon = int(inputs["horizon_in_years"])
    parameters = EconomicParameters(
        observation_period_in_years=horizon,
        interest_rate=_fraction(inputs, "interest_rate", 0.0),
        general_price_escalation_rate=0.0,
        investment_price_escalation_rate=0.0,
        energy_price_escalation_rates=dict.fromkeys(EnergyCarrier, 0.0),
        co2_price_scenario="none",
        country="DE",
        price_basis_year=EXAMPLE_YEAR,
    )
    subjects = [
        ("HeatPump", ComponentType.HEAT_PUMP, Units.KILOWATT, float(inputs["heating_investment_in_euro"])),
        (
            "Envelope.WallInsulation",
            ComponentType.WALL_EXTERNAL_INSULATION,
            Units.SQUARE_METER,
            float(inputs["envelope_investment_in_euro"]),
        ),
    ]
    cost_facts = [
        SubjectCostFacts(
            subject,
            ComponentCostFacts(
                asset_class=asset_class,
                size=10.0,
                size_unit=size_unit,
                investment_cost_override_in_euro=UncertainValue.exact(investment),
                installation_cost_override_in_euro=UncertainValue.exact(0.0),
                lifetime_override_in_years=float(horizon),
                maintenance_rate_override=UncertainValue.exact(0.0),
                fixed_operation_cost_override_in_euro_per_year=UncertainValue.exact(0.0),
                embodied_co2_override_in_kg=0.0,
                override_source="worked example (cost-spec-v2 §3)",
            ),
        )
        for subject, asset_class, size_unit, investment in subjects
    ]
    catalog = SubsidyCatalog(
        schemes=[
            _levy_scheme("SCHEME_HEATING", ComponentType.HEAT_PUMP, float(inputs["heating_subsidy_rate"])),
            _levy_scheme(
                "SCHEME_ENVELOPE", ComponentType.WALL_EXTERNAL_INSULATION, float(inputs["envelope_subsidy_rate"])
            ),
        ],
        questions={},
        snapshot_date=None,
        overall_cap_share=None,
        base_path="",
        country="DE",
    )
    evaluation_inputs = EvaluationInputs(
        simulation_year=EXAMPLE_YEAR,
        simulated_period_fraction=1.0,
        cost_facts=cost_facts,
        billing=[],
        tariff_contracts={},
        subsidy_context=SubsidyContext(building=SubsidyBuildingContext(dwelling_units=1)),
        living_area_in_m2=float(inputs["living_area_in_m2"]),
        current_cold_rent_in_euro_per_m2_month=float(inputs["current_cold_rent_in_euro_per_m2_month"]),
    )
    perspective = Perspective(
        id="worked_example_landlord",
        installation_context=InstallationContext.GREENFIELD,
        actor_scope=ActorScope.LANDLORD,
        subsidy_mode=SubsidyMode.full(),
    )
    evaluator = EconomicEvaluator(database, parameters, subsidy_catalog=catalog)
    result = evaluator.evaluate(evaluation_inputs, perspective)

    values: Dict[str, float] = {
        "landlord_npv_in_euro": result.npv_by_payer[Actor.LANDLORD].best_estimate,
        "tenant_npv_in_euro": result.npv_by_payer[Actor.TENANT].best_estimate,
        "present_value_factor_sum": sum(parameters.discount_factor(year) for year in range(1, horizon + 1)),
    }
    for subject, _asset_class, _unit, _investment in subjects:
        # `subsidy_deduction_*`: the magnitude §559 Abs. 2 deducts from the levy basis. The
        # timeline carries these as negative cost (`as_revenue`, §3.9); the sign is flipped back
        # here because the workbook states the deduction, not the ledger entry.
        values[f"subsidy_deduction_{subject.rsplit('.', maxsplit=1)[-1].lower()}_in_euro"] = -sum(
            entry.amount_in_euro.best_estimate
            for entry in result.timeline.entries
            if entry.category == CostCategory.SUBSIDY and entry.subject == subject
        )
    levy_entries = [
        entry
        for entry in result.timeline.entries
        if entry.category == CostCategory.MODERNIZATION_LEVY and entry.payer == Actor.TENANT
    ]
    values["annual_levy_total_in_euro"] = levy_entries[0].amount_in_euro.best_estimate if levy_entries else 0.0
    values["levy_npv_in_euro"] = sum(
        entry.amount_in_euro.best_estimate * parameters.discount_factor(entry.year) for entry in levy_entries
    )
    # The paragraph split, off the engine's own levy basis (the timeline books only the sum).
    build = evaluator.build_timeline(evaluation_inputs, perspective, ProvenanceLedger())
    ruleset = get_ruleset(True, parameters.country)
    # The §559e example is German by construction. `get_ruleset` is typed to the protocol,
    # which promises only `allocate`; the levy pools, bases and caps below are the German
    # ruleset's own, so the concrete type is asserted rather than assumed.
    assert isinstance(ruleset, DE2024Ruleset), "the §559e example needs the German ruleset"
    context = AllocationContext(
        horizon_years=horizon,
        living_area_in_m2=float(inputs["living_area_in_m2"]),
        current_cold_rent_in_euro_per_m2_month=float(inputs["current_cold_rent_in_euro_per_m2_month"]),
        modernization_cost_in_euro=build.basis.modernization_cost,
        subsidies_received_in_euro=build.basis.subsidies,
        avoided_maintenance_in_euro=build.basis.avoided_maintenance,
        levy_subjects=build.basis.by_subject,
    )
    outcome = ruleset.compute_modernization_levy(context)
    values["annual_levy_heating_in_euro"] = outcome.heating_levy_in_euro.best_estimate
    values["annual_levy_general_in_euro"] = outcome.general_levy_in_euro.best_estimate
    # The uncapped legs, because both capped ones sit *at* their cap in this example: a change to
    # a statutory rate in allocation_DE_2024.json does not move them, so asserting only the capped
    # figures would leave the rate unpinned. These are the engine's own pre-cap basis x rate.
    values["uncapped_levy_heating_in_euro"] = outcome.uncapped_heating_levy_in_euro.best_estimate
    values["uncapped_levy_general_in_euro"] = outcome.uncapped_general_levy_in_euro.best_estimate
    heating_basis, general_basis = ruleset.levy_pools(context)
    values["heating_levy_basis_in_euro"] = ruleset.levy_basis(*heating_basis).best_estimate
    values["general_levy_basis_in_euro"] = ruleset.levy_basis(*general_basis).best_estimate
    # The caps as the engine resolved them (the general one already tiered by the cold rent), not
    # re-derived from the rate and the area here: the cap formula is the engine's to own, so a
    # change to it must fail this example rather than be reproduced by it.
    assert outcome.heating_cap_in_euro_per_year is not None, "the example declares a living area"
    assert outcome.total_cap_in_euro_per_year is not None, "the example declares a living area"
    values["heating_cap_in_euro_per_year"] = outcome.heating_cap_in_euro_per_year
    values["general_cap_in_euro_per_year"] = outcome.total_cap_in_euro_per_year
    return values


def _end_to_end_values(inputs: Dict[str, Any], database: CostDatabase) -> Dict[str, float]:
    """Evaluates a full variant through `EconomicEvaluator.evaluate` (§3.6, §3.7).

    The seam-1 entry point: one device and (optionally) one electricity carrier are turned into a
    complete `EvaluationInputs`, evaluated through the public evaluator API, and published as NPV
    per category, nominal amount per category and year, the annual cost series, the EAC and the
    monthly year-1 figure. Every device figure is overridden and the tariff contract is built
    here, so the synthetic `XX` database contributes nothing (D17) — a shipped price cannot leak
    into a hand-checkable number.

    Both the per-category NPVs and the per-year nominal amounts are pre-seeded with 0.0 for every
    category and year before the timeline is folded in. That is deliberate: it lets a workbook
    assert that a category is *absent* (no replacement inside the horizon, no residual value) as
    an explicit zero, instead of the collector reporting "no such label" and the example silently
    covering less than it claims.

    Two inputs exist for the CO2-price example and default to the library-wide behavior otherwise:
    `co2_price_scenario` (default `"none"`, i.e. carbon pricing off, which is why no other example
    produces an ENERGY_CO2_PRICE entry even though the fixture database now carries an emission
    factor) and `price_basis_year` (default `EXAMPLE_YEAR`), the economic "today" the CO2
    trajectory is anchored on. Declaring the basis year makes the calendar year of each projection
    year visible in the workbook, which is where the trajectory's step interpolation happens.
    """
    horizon = int(inputs["horizon_in_years"])
    basis_year = int(inputs.get("price_basis_year", EXAMPLE_YEAR))
    parameters = EconomicParameters(
        observation_period_in_years=horizon,
        interest_rate=_fraction(inputs, "interest_rate", 0.0),
        general_price_escalation_rate=float(inputs.get("general_price_escalation_rate", 0.0)),
        investment_price_escalation_rate=float(inputs.get("investment_price_escalation_rate", 0.0)),
        energy_price_escalation_rates={
            carrier: float(inputs.get("energy_price_escalation_rate", 0.0)) for carrier in EnergyCarrier
        },
        feed_in_escalation_rate=float(inputs.get("feed_in_escalation_rate", 0.0)),
        co2_price_scenario=str(inputs.get("co2_price_scenario", "none")),
        country=SYNTHETIC_COUNTRY,
        price_basis_year=basis_year,
    )
    facts = ComponentCostFacts(
        asset_class=ComponentType.HEAT_PUMP,
        size=10.0,
        size_unit=Units.KILOWATT,
        investment_cost_override_in_euro=UncertainValue.exact(float(inputs["investment_in_euro"])),
        installation_cost_override_in_euro=UncertainValue.exact(0.0),
        lifetime_override_in_years=float(inputs["lifetime_in_years"]),
        maintenance_rate_override=UncertainValue.exact(_fraction(inputs, "maintenance_rate", 0.0)),
        fixed_operation_cost_override_in_euro_per_year=UncertainValue.exact(0.0),
        embodied_co2_override_in_kg=0.0,
        override_source="worked example (cost-spec-v2 §3)",
    )
    billing = []
    contracts = {}
    if "energy_bought_in_kwh" in inputs or "energy_sold_in_kwh" in inputs:
        billing.append(
            BillingDeterminants(
                carrier=EnergyCarrier.ELECTRICITY,
                energy_bought_in_kwh=float(inputs.get("energy_bought_in_kwh", 0.0)),
                energy_sold_in_kwh=float(inputs.get("energy_sold_in_kwh", 0.0)),
            )
        )
        contracts[EnergyCarrier.ELECTRICITY] = TariffContract(
            id="WORKED_EXAMPLE_FLAT",
            carrier=EnergyCarrier.ELECTRICITY,
            country=SYNTHETIC_COUNTRY,
            region=None,
            valid_from_year=basis_year,
            supply=TariffSupply(
                kind=SupplyKind.FLAT,
                working_price_in_euro_per_kwh=UncertainValue.exact(
                    float(inputs.get("electricity_price_in_euro_per_kwh", 0.0))
                ),
            ),
            standing_charge_in_euro_per_year=UncertainValue.exact(
                float(inputs.get("standing_charge_in_euro_per_year", 0.0))
            ),
            feed_in=FeedIn(
                kind=FeedInKind.FIXED_TARIFF if inputs.get("feed_in_rate_in_euro_per_kwh") else FeedInKind.NONE,
                rate_in_euro_per_kwh=UncertainValue.exact(float(inputs.get("feed_in_rate_in_euro_per_kwh", 0.0))),
                duration_in_years=20,
            ),
            source_ids=("inline:worked example",),
        )
    evaluation_inputs = EvaluationInputs(
        simulation_year=basis_year,
        simulated_period_fraction=1.0,
        cost_facts=[SubjectCostFacts("device", facts)],
        billing=billing,
        tariff_contracts=contracts,
    )
    perspective = Perspective(
        id="worked_example",
        installation_context=InstallationContext.GREENFIELD,
        subsidy_mode=SubsidyMode.none(),
    )
    result = EconomicEvaluator(database, parameters).evaluate(evaluation_inputs, perspective)

    values: Dict[str, float] = {
        "total_npv_in_euro": result.total_npv_in_euro.best_estimate,
        "eac_in_euro": result.equivalent_annual_cost_in_euro.best_estimate,
        "annuity_factor": parameters.annuity_factor(),
        "present_value_factor_sum": sum(parameters.discount_factor(year) for year in range(1, horizon + 1)),
    }
    if result.monthly_cost_year1_in_euro is not None:
        values["monthly_cost_year_1_in_euro"] = result.monthly_cost_year1_in_euro.best_estimate
    for category in CostCategory:
        values[f"npv_{category.value.lower()}_in_euro"] = 0.0
        for year in range(horizon + 1):
            values[f"nominal_{category.value.lower()}_year_{year}_in_euro"] = 0.0
    for category, band in result.npv_by_category.items():
        values[f"npv_{category.value.lower()}_in_euro"] = band.best_estimate
    for year, band in enumerate(result.annual_cost_series_nominal_in_euro):
        values[f"annual_cost_year_{year}_in_euro"] = band.best_estimate
    for entry in result.timeline.entries:
        key = f"nominal_{entry.category.value.lower()}_year_{entry.year}_in_euro"
        values[key] = values.get(key, 0.0) + entry.amount_in_euro.best_estimate
    return values


class StagedRoles:
    """The three cost subjects a staged worked example can describe, and what each is for.

    A workbook is a flat table of scalars, so the plan it describes has a fixed vocabulary rather
    than an arbitrary list of stages: one device the building starts with and up to two measures
    added later, each with its own year, price, lifetime and energy bill. That is enough for every
    plan shape the E-spec's §2 asks for — one stage, a kept-and-then-removed generator, and three
    stages with a loan and a late grant — and it keeps the input labels readable as English.

    The asset class of each role is a workbook input rather than a constant here, because which
    device a role stands for is part of what the example says: the one-stage example's baseline
    device *is* the heat pump, and the three-stage example's is the gas boiler it replaces.
    """

    #: The subject the building starts with, present in stage 0 and kept until a stage drops it.
    BASELINE = "baseline_device"

    #: What the first staged measure installs.
    STAGE_ONE = "stage_one_device"

    #: What the second staged measure installs.
    STAGE_TWO = "stage_two_device"

    #: The prefix each role's workbook inputs carry.
    PREFIX: ClassVar = {BASELINE: "baseline_", STAGE_ONE: "stage_one_", STAGE_TWO: "stage_two_"}

    #: Id of the synthetic grant the three-stage example declares.
    SCHEME_ID = "WORKED_EXAMPLE_GRANT"


def _staged_facts(inputs: Dict[str, Any], role: str) -> ComponentCostFacts:
    """The fully overridden cost facts of one role, so no shipped price reaches an example.

    Every monetary figure is an override and the asset class is the workbook's own word, which is
    what keeps a staged example a statement about the *splice* rather than about the cost database
    it happens to run against.

    Args:
        inputs: The example's declared inputs.
        role: One of :class:`StagedRoles`' three subjects.

    Returns:
        The facts.
    """
    prefix = StagedRoles.PREFIX[role]
    asset_class = ComponentType(str(inputs[f"{prefix}asset_class"]))
    return ComponentCostFacts(
        asset_class=asset_class,
        size=float(inputs.get(f"{prefix}size", 10.0)),
        size_unit=Units.SQUARE_METER if asset_class in _ENVELOPE_CLASSES else Units.KILOWATT,
        investment_cost_override_in_euro=UncertainValue.exact(float(inputs[f"{prefix}investment_in_euro"])),
        installation_cost_override_in_euro=UncertainValue.exact(0.0),
        lifetime_override_in_years=float(inputs[f"{prefix}lifetime_in_years"]),
        maintenance_rate_override=UncertainValue.exact(_fraction(inputs, "maintenance_rate", 0.0)),
        fixed_operation_cost_override_in_euro_per_year=UncertainValue.exact(0.0),
        embodied_co2_override_in_kg=0.0,
        override_source="worked example (cost-spec-v2 §3)",
    )


#: Asset classes a staged example sizes in square metres rather than kilowatts. Only the envelope
#: roles of the library's own examples are listed; anything else is a device and is sized in kW.
_ENVELOPE_CLASSES = (
    ComponentType.WALL_EXTERNAL_INSULATION,
    ComponentType.WALL_INTERNAL_INSULATION,
    ComponentType.WARM_ROOF_INSULATION,
)


def _staged_tariff(inputs: Dict[str, Any]) -> TariffContract:
    """The flat electricity contract every stage of a staged example is billed under.

    Built here rather than read from the database for the same reason the other end-to-end
    examples build theirs: the synthetic country's price entry is zero, so the price a worked
    example asserts against is the one its own table declares and no shipped tariff can reach it.
    One contract serves every stage, which is what makes the plan's energy saving a statement
    about the kilowatt-hours the stages differ in and about nothing else.
    """
    return TariffContract(
        id="WORKED_EXAMPLE_STAGED_FLAT",
        carrier=EnergyCarrier.ELECTRICITY,
        country=SYNTHETIC_COUNTRY,
        region=None,
        valid_from_year=EXAMPLE_YEAR,
        supply=TariffSupply(
            kind=SupplyKind.FLAT,
            working_price_in_euro_per_kwh=UncertainValue.exact(
                float(inputs.get("electricity_price_in_euro_per_kwh", 0.0))
            ),
        ),
        standing_charge_in_euro_per_year=UncertainValue.exact(
            float(inputs.get("standing_charge_in_euro_per_year", 0.0))
        ),
        feed_in=FeedIn(kind=FeedInKind.NONE, rate_in_euro_per_kwh=UncertainValue.exact(0.0), duration_in_years=20),
        source_ids=("inline:worked example",),
    )


def _staged_state(
    inputs: Dict[str, Any], roles: List[str], energy_in_kwh: float, register: Any
) -> EvaluationInputs:
    """One state of the house: the roles it holds, its meter, and the register it was simulated with.

    Args:
        inputs: The example's declared inputs.
        roles: The subjects present in this state, in the order the plan installed them.
        energy_in_kwh: What the state's meter bought over a full simulated year.
        register: The existing-asset register, or None for a greenfield state.

    Returns:
        The evaluation inputs of that state.
    """
    return EvaluationInputs(
        simulation_year=EXAMPLE_YEAR,
        simulated_period_fraction=1.0,
        cost_facts=[SubjectCostFacts(role, _staged_facts(inputs, role)) for role in roles],
        billing=[
            BillingDeterminants(carrier=EnergyCarrier.ELECTRICITY, energy_bought_in_kwh=energy_in_kwh)
        ],
        tariff_contracts={EnergyCarrier.ELECTRICITY: _staged_tariff(inputs)},
        existing_assets=register,
        subsidy_context=SubsidyContext(building=SubsidyBuildingContext(dwelling_units=1)),
    )


def _staged_catalog(inputs: Dict[str, Any]) -> Any:
    """The synthetic one-scheme catalogue a staged example may declare, or None.

    The scheme is an upfront grant of `subsidy_share_of_investment` on one asset class, and that
    asset class is the point: a grant scoped to what a *later* stage installs is awarded in that
    stage and nowhere else, which is how "a subsidy that is only available once stage 2 happens"
    is expressed in the engine's own eligibility language. The catalogue is built in memory here
    rather than read from `hisim/subsidy_catalog/`, so no shipped Irish or German scheme can
    influence a worked example.

    Args:
        inputs: The example's declared inputs.

    Returns:
        A :class:`~hisim.economics.subsidies.SubsidyCatalog`, or None when the example declares no
        `subsidy_share_of_investment`.
    """
    if "subsidy_share_of_investment" not in inputs:
        return None
    benefit_kind, benefit = parse_benefit(
        {"kind": "SHARE_OF_ELIGIBLE_COST", "rate": _fraction(inputs, "subsidy_share_of_investment", 0.0)},
        StagedRoles.SCHEME_ID,
    )
    scheme = SubsidyScheme(
        id=StagedRoles.SCHEME_ID,
        country=SYNTHETIC_COUNTRY,
        region=None,
        valid_from="1900-01-01",
        valid_to=None,
        legal_basis="synthetic worked-example scheme (cost-spec-v2 §3)",
        url="https://example.invalid/worked-example",
        asset_classes=[ComponentType(str(inputs["subsidy_asset_class"]))],
        measure_kinds=["INSTALL", "REPLACE"],
        eligibility=Condition(kind="all"),  # no children: satisfied by every context
        benefit_kind=benefit_kind,
        benefit=benefit,
        eligible_cost=EligibleCostSpec(),
        cumulation_group=None,
        combined_rate_cap=None,
        excludes=[],
        payout_kind=PayoutKind.UPFRONT_GRANT,
    )
    return SubsidyCatalog(
        schemes=[scheme],
        questions={},
        snapshot_date=None,
        overall_cap_share=None,
        base_path="",
        country=SYNTHETIC_COUNTRY,
    )


def _staged_plan(inputs: Dict[str, Any]) -> List[Any]:
    """The stages the workbook describes, in order, each with the state it puts the house in.

    Stage 0 is the building as it stands. A `stage_one_` block adds a second stage, a `stage_two_`
    block a third; each says which year it starts in, what it installs and whether it keeps what
    the stage before it had. "Does not keep" is how the boiler of E-spec §2(b) leaves the plan: it
    is in the register while it is kept, ages for the years the plan leaves it there, and is
    removed by the stage that drops it.

    Args:
        inputs: The example's declared inputs.

    Returns:
        The stages, ready for :meth:`~hisim.economics.staged.StagedEvaluator.evaluate`.
    """
    from hisim.economics.staged import Stage

    register = None
    if bool(inputs.get("register_the_baseline_device", False)):
        baseline = _staged_facts(inputs, StagedRoles.BASELINE)
        replaced = [ComponentType(str(inputs["baseline_replaced_by_asset_class"]))] if (
            "baseline_replaced_by_asset_class" in inputs
        ) else []
        register = ExistingAssetRegister(
            assets=[
                ExistingAsset(
                    asset_class=baseline.asset_class,
                    size=baseline.size,
                    size_unit=baseline.size_unit,
                    installation_year=EXAMPLE_YEAR - int(inputs.get("baseline_age_in_years", 0)),
                    is_functional=True,
                    replaced_by_asset_classes=replaced,
                    # The workbook's own `baseline_investment_in_euro`, as the like-for-like price
                    # of the device being replaced. The synthetic database carries no device
                    # prices at all, and the engine needs that price to write off the old unit's
                    # remaining book value and to size the anyway-cost credit; without it the run
                    # is refused rather than priced on a guess (issue #25c). The service life it
                    # then assumes for the old unit is
                    # `ContextResolutionConstants.FALLBACK_SERVICE_LIFE_IN_YEARS`, because an
                    # override states a price and not a lifetime.
                    # The workbooks state no removal cost; without a device row it must be stated, and 0 is it.
                    replacement_cost_override_in_euro=baseline.investment_cost_override_in_euro, removal_cost_in_euro=UncertainValue.exact(0.0),
                )
            ]
        )
    stages = [
        Stage(
            inputs=_staged_state(
                inputs, [StagedRoles.BASELINE], float(inputs["baseline_energy_bought_in_kwh"]), register
            ),
            from_year=0,
            label="baseline",
        )
    ]
    roles = [StagedRoles.BASELINE]
    for role, label in ((StagedRoles.STAGE_ONE, "stage 1"), (StagedRoles.STAGE_TWO, "stage 2")):
        prefix = StagedRoles.PREFIX[role]
        if f"{prefix}investment_in_euro" not in inputs:
            continue
        if not bool(inputs.get(f"{prefix}keeps_the_previous_devices", True)):
            roles = []
        roles = roles + [role]
        stages.append(
            Stage(
                inputs=_staged_state(
                    inputs, roles, float(inputs[f"{prefix}energy_bought_in_kwh"]), register
                ),
                from_year=int(inputs[f"{prefix}from_year"]),
                label=label,
                measures=(role,),
            )
        )
    return stages


def _staged_values(inputs: Dict[str, Any], database: CostDatabase) -> Dict[str, float]:
    """Prices one staged plan through `StagedEvaluator.evaluate` (E-spec §1, §2).

    The entry point of the `staged` group. It turns the workbook's flat table into the plan of
    :func:`_staged_plan`, prices it under one perspective built from the same table, and publishes
    the plan's and the reference's headline figures, the per-category NPVs, the nominal amount of
    every category in every year, and the comparison between the two.

    Two figures deserve their own sentence. `single_variant_npv_in_euro` is the same state priced
    by the *plain* `EconomicEvaluator`, published for every plan of one stage: E-spec §2(a) asks
    that a one-stage plan equal an ordinary evaluation, and an example asserting the two are the
    same number pins that as arithmetic rather than as a property test. And every per-category and
    per-year figure is pre-seeded with 0.0 before the timeline is folded in, so a workbook can
    assert that a category is *absent* in a year -- no investment before the stage that buys it --
    as an explicit zero instead of the collector reporting "no such label".

    Unlike the other end-to-end runners this one may build a subsidy catalogue, because the third
    example of E-spec §2 is about a grant that only a later stage can claim; it is synthetic and
    in-memory (:func:`_staged_catalog`), so no shipped scheme reaches a worked example.
    """
    from hisim.economics.staged import StagedEvaluator

    horizon = int(inputs["horizon_in_years"])
    parameters = EconomicParameters(
        observation_period_in_years=horizon,
        interest_rate=_fraction(inputs, "interest_rate", 0.0),
        general_price_escalation_rate=float(inputs.get("general_price_escalation_rate", 0.0)),
        investment_price_escalation_rate=float(inputs.get("investment_price_escalation_rate", 0.0)),
        energy_price_escalation_rates={
            carrier: float(inputs.get("energy_price_escalation_rate", 0.0)) for carrier in EnergyCarrier
        },
        feed_in_escalation_rate=0.0,
        co2_price_scenario="none",
        country=SYNTHETIC_COUNTRY,
        price_basis_year=EXAMPLE_YEAR,
    )
    catalog = _staged_catalog(inputs)
    financing = None
    if "loan_interest_rate" in inputs:
        financing = FinancingPlan(
            financed_share=_fraction(inputs, "loan_financed_share", 1.0),
            nominal_interest_rate=_fraction(inputs, "loan_interest_rate", 0.0),
            term_in_years=int(inputs["loan_term_in_years"]),
        )
    perspective = Perspective(
        id="worked_example",
        installation_context=(
            InstallationContext.BROWNFIELD if bool(inputs.get("register_the_baseline_device", False)) else InstallationContext.GREENFIELD
        ),
        subsidy_mode=SubsidyMode.full() if catalog is not None else SubsidyMode.none(),
        financing=financing,
    )
    stages = _staged_plan(inputs)
    result = StagedEvaluator(database).evaluate(stages, parameters, perspective, catalog)

    values: Dict[str, float] = {
        "plan_npv_in_euro": result.plan.total_npv_in_euro.best_estimate,
        "plan_eac_in_euro": result.plan.equivalent_annual_cost_in_euro.best_estimate,
        "reference_npv_in_euro": result.reference.total_npv_in_euro.best_estimate,
        "reference_eac_in_euro": result.reference.equivalent_annual_cost_in_euro.best_estimate,
        "npv_delta_in_euro": result.comparison.npv_delta_in_euro.best_estimate,
        "eac_delta_in_euro": result.comparison.equivalent_annual_cost_delta_in_euro.best_estimate,
        "annuity_factor": parameters.annuity_factor(),
    }
    assert result.comparison.discounted_payback_years is not None
    payback = result.comparison.discounted_payback_years.best_estimate
    if payback is not None:
        values["discounted_payback_year"] = float(payback)
    if len(stages) == 1:
        plain = EconomicEvaluator(database, parameters, catalog).evaluate(stages[0].inputs, perspective)
        values["single_variant_npv_in_euro"] = plain.total_npv_in_euro.best_estimate
        values["single_variant_eac_in_euro"] = plain.equivalent_annual_cost_in_euro.best_estimate
    for category in CostCategory:
        values[f"plan_npv_{category.value.lower()}_in_euro"] = 0.0
        for year in range(horizon + 1):
            values[f"plan_nominal_{category.value.lower()}_year_{year}_in_euro"] = 0.0
    for category, band in result.plan.npv_by_category.items():
        values[f"plan_npv_{category.value.lower()}_in_euro"] = band.best_estimate
    for entry in result.plan.timeline.entries:
        key = f"plan_nominal_{entry.category.value.lower()}_year_{entry.year}_in_euro"
        values[key] = values.get(key, 0.0) + entry.amount_in_euro.best_estimate
    for year, band in enumerate(result.plan.annual_cost_series_nominal_in_euro):
        values[f"plan_annual_cost_year_{year}_in_euro"] = band.best_estimate
    return values
