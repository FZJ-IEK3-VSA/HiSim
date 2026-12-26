"""Investment schedule of one subject: year-0 capex, replacements, residual value.

Follows VDI 2067-1 / DIN EN 15459-1: re-purchase at every service life within the horizon, and a straight-line residual
value for the part of the last unit's life past the horizon. Year 0 charges device and installation as INVESTMENT
(PLANNING and REMOVAL split off) only for a new investment; a kept existing asset costs nothing today, and a stated
purchase price replaces the database blocks in their proportions. Replacements are collected for the reserve and
embodied CO2 even under OPERATING_ONLY, where their entries are dropped. The residual value is credited at year
T only for an installation the timeline charged. Amounts are nominal euro bands of their year; nothing is discounted
here. Running totals are returned as ordered addend lists, because the float sum order is observable.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from hisim.economics.calculators.context_resolution import DeviceCosting
from hisim.economics.calculators.escalation import RecordedRate, escalate
from hisim.economics.provenance import ProvenanceLedger
from hisim.economics.timeline import CashFlowEntry, CashFlowTimeline, CostCategory
from hisim.economics.uncertainty import UncertainValue


class InvestmentDating:
    """The two dating rules: when a subject is re-bought, and how much of its last unit is left at the horizon.

    Example::

        InvestmentDating.replacement_years(10, 10.0, 25)   # [10, 20]
        InvestmentDating.residual_fraction(20, 10.0, 25)   # 0.5

    Both :func:`build_investment_schedule` and the staged evaluator (which re-dates purchases to the year their stage
    starts) use these, so the two paths cannot replace a device in different years. Neither reads or escalates a price.
    """

    @staticmethod
    def replacement_years(first_replacement_year: int, service_life_years: float, horizon: int) -> List[int]:
        """Return the years one subject is re-purchased in, ascending.

        Replacements fall at the first replacement year and then every rounded service life, strictly before the
        horizon: one due exactly at year T is not bought. Years below 1 are skipped.

        Args:
            first_replacement_year: Relative year of the first re-purchase: the rounded service life for a new unit,
                `service_life - age` for a kept one.
            service_life_years: The service life; rounded to whole years and floored at one year.
            horizon: Observation period T in years.

        Returns:
            The replacement years, ascending; empty when nothing is due inside the horizon.
        """
        years: List[int] = []
        step = max(1, int(round(service_life_years)))
        year = first_replacement_year
        while year < horizon:
            if year >= 1:
                years.append(year)
            year += step
        return years

    @staticmethod
    def residual_fraction(last_install_year: int, service_life_years: float, horizon: int) -> float:
        """Return the share of the last installed unit's life that extends past the horizon.

        Straight-line write-down: a unit installed in `last_install_year` with life L has `last_install + L - horizon`
        years left at T, and that share of L is credited back.

        Args:
            last_install_year: Relative year of the last installation the timeline charged.
            service_life_years: The service life in years.
            horizon: Observation period T in years.

        Returns:
            A fraction in ``(0, 1]``, or ``0.0`` when nothing is left at the horizon or the service life is not
                positive.
        """
        if service_life_years <= 0:
            return 0.0
        remaining_at_horizon = last_install_year + service_life_years - horizon
        if remaining_at_horizon <= 0:
            return 0.0
        return remaining_at_horizon / service_life_years


@dataclass
class InvestmentSchedule:
    """One subject's dated capital expenditure and its contributions to the running totals.

    The orchestrator decides when each part reaches the timeline, because the anyway credit (the avoided cost of a
    replacement that was due anyway) goes between the year-0 entries and the rest. Entries are cost-positive except the
    negative `residual_entry`. `reserve_flows` are nominal, escalated replacement amounts with their year, collected
    even when `replacement_entries` is empty (OPERATING_ONLY).
    """

    #: Year-0 INVESTMENT / PLANNING / REMOVAL entries, in emit order.
    year_zero_entries: List[CashFlowEntry] = field(default_factory=list)
    #: REPLACEMENT entries, ascending by year (empty when investment is excluded).
    replacement_entries: List[CashFlowEntry] = field(default_factory=list)
    #: The RESIDUAL_VALUE entry at the horizon, when there is one.
    residual_entry: Optional[CashFlowEntry] = None
    #: (year, escalated amount) of every replacement, for the operating view's sinking fund.
    reserve_flows: List[Tuple[int, UncertainValue]] = field(default_factory=list)
    #: The records the `reserve_flows` are computed from (the subject's and its asset rate's); empty without flows.
    reserve_provenance_ids: Tuple[int, ...] = ()
    #: Contributions to the modernization-levy basis, to be folded left (see module docstring).
    modernization_cost_addends: List[UncertainValue] = field(default_factory=list)
    #: Embodied CO2 masses to be added in this order (installation first, then replacements).
    embodied_co2_addends: List[float] = field(default_factory=list)

    def add_to(self, timeline: CashFlowTimeline) -> None:
        """Append the replacement and residual entries to the timeline.

        The year-0 entries are added earlier by `evaluator.build_timeline`, before the anyway credit, because the
        timeline keeps insertion order and every NPV and export sums in that order.
        """
        timeline.extend(self.replacement_entries)
        if self.residual_entry is not None:
            timeline.add(self.residual_entry)


def build_investment_schedule(
    costing: DeviceCosting,
    gross: UncertainValue,
    asset_rate: RecordedRate,
    horizon: int,
    include_investment: bool,
) -> InvestmentSchedule:
    """Build one subject's investment schedule.

    Replacements fall every rounded service life strictly before the horizon, each the gross investment escalated to
    its year: a 20-year horizon with an 18-year life buys again at year 18. For a kept existing asset the first
    replacement comes at `service_life - age`. The residual value writes the last installed unit down straight-line and
    credits the remainder at year T as revenue, but only if this schedule charged an installation (a year-0 purchase or
    an in-horizon replacement); a kept asset that outlasts the horizon gets no residual. Each entry cites the records
    of the inputs its amount uses (`DeviceCosting.ids_of`): a year-0 entry those of its block (the investment entry
    also those of a zero planning cost, which gets no entry of its own), a replacement those of the gross investment it
    re-buys, the residual those of what it writes down (the last replacement, or the year-0 purchase as it was paid), and
    both the service life (and a kept asset's age) that dates them and the asset rate that escalates them; the year-0
    entries are not escalated. A one-off purchase
    (`ComponentCostFacts.one_off`, an assessment say) gets its year-0 entries only: no replacement and no residual.

    Args:
        costing: The subject's resolved costing: cost blocks, service life, installation context and
            provenance ids.
        gross: `costing.gross_investment` (device, installation and planning), a euro band at price-basis-year prices.
        asset_rate: Nominal annual investment escalation rate of the asset class as a fraction, with its ledger
            record; may be negative.
        horizon: Observation period T in years; replacements fall at years < T, the residual at T.
        include_investment: False under OPERATING_ONLY; suppresses the year-0, replacement and residual entries,
            but `reserve_flows` and the embodied CO2 masses are still collected.

    Returns:
        An `InvestmentSchedule`; lists are empty rather than None when nothing is due.
    """
    schedule = InvestmentSchedule()
    subject = costing.subject
    # Each entry cites the records of the inputs its amount is computed from (cost provenance spec D19).
    year_zero_ids = costing.purchase_ids_by_category()

    # --- year-0 investment (§3.6 rule 1)
    if include_investment and costing.is_new_investment and costing.purchase_override is not None:
        # A stated purchase price (a reader's quote) is the whole job: the
        # same three year-0 categories, carrying the quote in the database's proportions
        # (`DeviceCosting.purchase_blocks`), and that quote in the levy basis.
        investment, planning, removal = costing.purchase_blocks()
        # The quote is split in the proportions of all three blocks, the removal of the replaced asset included.
        for amount, category, always in (
            (investment, CostCategory.INVESTMENT, True),
            (planning, CostCategory.PLANNING, False),
            (removal, CostCategory.REMOVAL, False),
        ):
            if always or amount.maximum > 0:
                schedule.year_zero_entries.append(
                    CashFlowEntry(
                        year=0,
                        amount_in_euro=amount,
                        category=category,
                        subject=subject,
                        provenance_ids=year_zero_ids[category],
                    )
                )
        schedule.modernization_cost_addends.extend([costing.purchased_gross, removal])
        schedule.embodied_co2_addends.append(costing.embodied_co2_kg)
    elif include_investment and costing.is_new_investment:
        # A zero planning or removal cost gets no entry of its own, so the investment entry, then the whole purchase
        # that the residual value writes down and a loan finances, cites its record: a stated 0 is a value (spec D8 / A6).
        investment, planning, removal = costing.purchase_blocks()
        omitted: List[CostCategory] = []
        if planning.maximum <= 0:
            omitted.append(CostCategory.PLANNING)
        if costing.replaced_asset is not None and removal.maximum <= 0:
            omitted.append(CostCategory.REMOVAL)
        schedule.year_zero_entries.append(
            CashFlowEntry(
                year=0,
                amount_in_euro=investment,
                category=CostCategory.INVESTMENT,
                subject=subject,
                provenance_ids=ProvenanceLedger.union_of_ids(year_zero_ids[category] for category in (CostCategory.INVESTMENT, *omitted)),
            )
        )
        if planning.maximum > 0:
            schedule.year_zero_entries.append(
                CashFlowEntry(
                    year=0,
                    amount_in_euro=planning,
                    category=CostCategory.PLANNING,
                    subject=subject,
                    provenance_ids=year_zero_ids[CostCategory.PLANNING],
                )
            )
        if removal.maximum > 0:
            schedule.year_zero_entries.append(
                CashFlowEntry(
                    year=0,
                    amount_in_euro=removal,
                    category=CostCategory.REMOVAL,
                    subject=subject,
                    provenance_ids=year_zero_ids[CostCategory.REMOVAL],  # the replaced asset's record, not this purchase's
                )
            )
        schedule.modernization_cost_addends.extend([costing.purchased_gross, removal])
        schedule.embodied_co2_addends.append(costing.embodied_co2_kg)

    # --- replacements (§3.6 rule 2)
    first_replacement_year = costing.first_replacement_year if not costing.is_new_investment else int(
        round(costing.service_life_years)
    )
    # A one-off purchase (`ComponentCostFacts.one_off`) is never bought again, whatever life its row states.
    replacement_years = [] if costing.facts.one_off else InvestmentDating.replacement_years(
        first_replacement_year, costing.service_life_years, horizon
    )
    # A replacement re-buys the gross investment, escalated; the service life (and a kept asset's age) date it.
    dating_ids = costing.ids_of(*DeviceCosting.DATING_INPUTS) + (asset_rate.provenance_id,)
    replacement_ids = ProvenanceLedger.union_of_ids([costing.gross_investment_ids, dating_ids])
    if replacement_years:
        schedule.reserve_provenance_ids = replacement_ids
    for repl_year in replacement_years:
        amount = escalate(gross, asset_rate.rate, repl_year)
        schedule.reserve_flows.append((repl_year, amount))
        if include_investment:
            schedule.replacement_entries.append(
                CashFlowEntry(
                    year=repl_year,
                    amount_in_euro=amount,
                    category=CostCategory.REPLACEMENT,
                    subject=subject,
                    provenance_ids=replacement_ids,
                )
            )
        schedule.embodied_co2_addends.append(costing.embodied_co2_kg)

    # --- residual value at year T (§3.6 rule 3). Only an installation this timeline actually
    # charged may be written down: EN 15459 credits a residual value for investments made within
    # the calculation period, so a kept asset whose install predates year 0 and whose replacement
    # falls beyond the horizon earns nothing here.
    # A one-off purchase is consumed when it is made, so nothing of it is left to credit at the horizon.
    charged_an_installation = (costing.is_new_investment or bool(replacement_years)) and not costing.facts.one_off
    if include_investment and charged_an_installation:
        # Either the last in-horizon replacement or, when there is none, the year-0 purchase —
        # the gate above leaves no third case, so the install year is never negative.
        last_install_year = replacement_years[-1] if replacement_years else 0
        fraction = InvestmentDating.residual_fraction(
            last_install_year, costing.service_life_years, horizon
        )
        if fraction > 0:
            # The last installation is the year-0 purchase when nothing was replaced since; a stated purchase price, or
            # the share paid beside another subject's purchase, is what that purchase cost.
            first_purchase = costing.is_new_investment and not replacement_years
            purchased = costing.purchased_gross if first_purchase else gross
            escalated_price = escalate(purchased, asset_rate.rate, last_install_year)
            residual = escalated_price.scale(fraction)
            schedule.residual_entry = CashFlowEntry(
                year=horizon,
                amount_in_euro=residual.as_revenue(),
                category=CostCategory.RESIDUAL_VALUE,
                subject=subject,
                provenance_ids=ProvenanceLedger.union_of_ids(
                    [costing.purchased_gross_ids if first_purchase else costing.gross_investment_ids, dating_ids]
                ),
            )
    return schedule
