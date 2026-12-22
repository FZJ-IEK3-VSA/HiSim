"""The year-0 price level: one timeline moved from the money of the price basis year into the money of its year 0.

A staged plan may start in another calendar year than the price basis year the database is read at. `YearZeroPriceLevel`
scales every entry by the rate that entry escalates with in later years, so the plan's year 0 is in its own year's
money. `evaluator.build_timeline` fills it while it builds the timeline and applies it once, after the energy bills.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import ClassVar, Dict, FrozenSet, Mapping, Sequence, Set, Tuple

from hisim.economics.calculators.context_resolution import DeviceCosting
from hisim.economics.calculators.escalation import (
    RecordedRate,
    carrier_escalation_rate,
    escalation_factor,
    resolve_feed_in_escalation_rate,
)
from hisim.economics.carriers import revenue_subject
from hisim.economics.database import CostDatabase
from hisim.economics.parameters import EconomicParameters
from hisim.economics.provenance import ProvenanceLedger
from hisim.economics.subsidies import BenefitKind
from hisim.economics.tariffs import TariffContract
from hisim.economics.timeline import CashFlowEntry, CashFlowTimeline, CostCategory
from hisim.economics.uncertainty import UncertainValue


@dataclass
class YearZeroPriceLevel:
    """Moves one timeline from the price basis year's money into the money of its year 0.

    Prices are read at the price basis year. When a staged plan's year 0 (`plan_start_year`) is another calendar year,
    every amount is multiplied by `(1 + r)**years`, with `years = year 0 - price basis year` and `r` the rate that
    amount escalates with in later years:

    - year-0 purchase, its replacements, its residual value and a coupled-cost anyway credit: the subject's investment
      rate;
    - a like-for-like anyway credit: the replaced asset's investment rate;
    - maintenance, fixed operation and the standing charge: the general rate; the capacity charge: the grid-fee rate;
      the working price: the carrier rate on the volume and the spread rate on the flexibility correction; feed-in
      revenue: the feed-in rate once its fixed-price period is over (a market-linked rate has none and moves with
      the electricity rate);
    - the CO2 price: the price path is read `years` later; the CO2 damage cost: unchanged.

    Not shifted: a stated purchase price (a reader's quote) and the residual value and credit computed from it. A
    shifted year-0 purchase cites the record of its investment rate, and a shifted CO2 price the record of the path
    point it is read at; every other shifted entry already cites the rate it is shifted with.
    Subsidies are not shifted here; the solver already gets the cost in year-0 money (`purchase`), so a share-of-cost
    grant follows it and a fixed amount is clamped to the year-0 cost. `years` may be negative (de-escalation); `years
    == 0` changes nothing. The loan is computed afterwards on the shifted net investment.

    Attributes:
        years: The shift, `year 0 - price basis year`; 0 leaves every amount as it is.
        parameters: The general, grid-fee, spread and feed-in rates.
        database: For the carrier rates, resolved by the energy calculator's own chain.
        price_basis_year: Where the CO2 price path is read for year 1.
        ledger: The evaluation's provenance ledger, for the CO2 path points the shift reads.
        subject_rates: Subject -> its investment escalation rate with its ledger record.
        credit_factors: Subject -> the factor its anyway credit (and the credit's basis) is shifted by.
        stated: Subjects whose year-0 purchase is a stated price, never shifted.
        stated_residuals: Subjects whose residual value is written down from that stated price.
        carriers: Carrier subject -> (carrier rate, spread rate, flexibility value in euro).
        feed_in: Revenue subject -> (feed-in escalation rate, fixed-price period in years; 0 for a market-linked rate).
    """

    #: Benefit kinds that pay a fixed nominal amount (in total, per unit of size, or per kWh): a
    #: grant of EUR 6,500 is EUR 6,500 in whichever year it is paid. The other kinds are a share
    #: of a cost and follow it. Nothing branches on the list: the rule follows from valuing every
    #: subsidy on the cost in the money of the year it is booked.
    FIXED_AMOUNT_BENEFITS: ClassVar[FrozenSet[BenefitKind]] = frozenset(
        {BenefitKind.LUMP_SUM, BenefitKind.PER_UNIT, BenefitKind.TIERED_PER_UNIT, BenefitKind.OPERATIONAL}
    )

    years: int
    parameters: EconomicParameters
    database: CostDatabase
    price_basis_year: int
    ledger: ProvenanceLedger
    subject_rates: Dict[str, RecordedRate] = field(default_factory=dict)
    credit_factors: Dict[str, float] = field(default_factory=dict)
    stated: Set[str] = field(default_factory=set)
    stated_residuals: Set[str] = field(default_factory=set)
    carriers: Dict[str, Tuple[float, float, float]] = field(default_factory=dict)
    feed_in: Dict[str, Tuple[float, int]] = field(default_factory=dict)

    @property
    def shifts(self) -> bool:
        """Whether any amount moves at all; False keeps the timeline bit-identical."""
        return self.years != 0

    def factor(self, rate: float) -> float:
        """``(1 + rate)**years``: one rate's price level of year 0 relative to the price basis year."""
        return escalation_factor(rate, self.years)

    def purchase(self, subject: str) -> float:
        """The factor of one subject's year-0 purchase and of what is a share of it."""
        if subject in self.stated:
            return 1.0
        return self.factor(self.subject_rates[subject].rate)

    def purchase_level_ids(self, subject: str, booked_later: bool) -> Tuple[int, ...]:
        """Return the record of the escalation rate a purchase's price level was computed with, or none.

        Example: a heat pump bought in year 4 of a plan has its grant valued on the price of year 4, so the grant rests on
        the rate; bought in year 0 of a plan at the price basis year it does not, and neither does a stated price.

        Args:
            subject: The purchased subject.
            booked_later: Whether the caller books the purchase at the price level of a later stage's year.

        Returns:
            The rate's id, or an empty tuple when nothing escalates the purchase.
        """
        shifted = self.shifts and subject not in self.stated
        return (self.subject_rates[subject].provenance_id,) if shifted or booked_later else ()

    def add_subject(self, costing: DeviceCosting, asset_rate: RecordedRate, replaced: bool) -> None:
        """Record one costed subject: its rate and whether its purchase is a stated price.

        Args:
            costing: The subject's resolved costing.
            asset_rate: Its investment escalation rate with its ledger record.
            replaced: Whether its investment schedule re-buys it inside the horizon.
        """
        self.subject_rates[costing.subject] = asset_rate
        if costing.purchase_override is not None and costing.is_new_investment:
            self.stated.add(costing.subject)
            if not replaced:
                self.stated_residuals.add(costing.subject)

    def add_credit(self, subject: str, like_for_like: bool, replaced_rate: float) -> float:
        """Record the factor of one subject's anyway credit and return it.

        Args:
            subject: The measure's subject.
            like_for_like: Whether the credit is the replaced asset's own escalated price rather
                than the coupled-cost share of the measure.
            replaced_rate: The replaced asset's investment rate, used on the like-for-like branch.

        Returns:
            The factor.
        """
        factor = self.factor(replaced_rate) if like_for_like else self.purchase(subject)
        self.credit_factors[subject] = factor
        return factor

    def add_energy(
        self, contracts: Sequence[TariffContract], flexibility_by_carrier: Mapping[str, float]
    ) -> None:
        """Record every billed carrier's rates the way the energy calculator resolved them.

        Args:
            contracts: The contract each carrier was billed under, in billing order.
            flexibility_by_carrier: The raw flexibility value per carrier (clamped at 0 here, as the
                calculator clamps it).
        """
        params = self.parameters
        for contract in contracts:
            carrier = contract.carrier
            rate = carrier_escalation_rate(carrier, params, self.database)
            spread = params.spread_escalation_rate if params.spread_escalation_rate is not None else rate
            flexibility = max(0.0, flexibility_by_carrier.get(carrier.value, 0.0))
            self.carriers[carrier.value] = (rate, spread, flexibility)
            self.feed_in[revenue_subject(carrier)] = (
                resolve_feed_in_escalation_rate(contract, params, self.database).rate,
                contract.feed_in.fixed_period_in_years,
            )

    def timeline(self, timeline: CashFlowTimeline) -> CashFlowTimeline:
        """The timeline with every entry in year-0 money; the same object when nothing shifts."""
        if not self.shifts:
            return timeline
        shifted = CashFlowTimeline(validate=timeline.validate)
        shifted.extend(self.entry(entry) for entry in timeline.entries)
        return shifted

    def entry(self, entry: CashFlowEntry) -> CashFlowEntry:
        """Return one entry in year-0 money, scaled by the rate its category escalates with (see the class).

        Raises:
            ValueError: For a category the shift does not handle (loan, levy, replacement reserve); those are built
                after the shift, so meeting one here is a defect.
        """
        category, subject, params = entry.category, entry.subject, self.parameters
        if category in (CostCategory.INVESTMENT, CostCategory.PLANNING, CostCategory.REMOVAL):
            factor = self.purchase(subject)
            if subject not in self.stated:
                entry = replace(entry, provenance_ids=entry.provenance_ids + (self.subject_rates[subject].provenance_id,))
        elif category is CostCategory.REPLACEMENT:
            factor = self.factor(self.subject_rates[subject].rate)
        elif category is CostCategory.RESIDUAL_VALUE:
            factor = 1.0 if subject in self.stated_residuals else self.factor(self.subject_rates[subject].rate)
        elif category is CostCategory.ANYWAY_COST_CREDIT:
            factor = self.credit_factors[subject]
        elif category is CostCategory.SUBSIDY:
            # Valued on the year-0 cost already (``build_subsidy_flows(cost_factor=...)``).
            factor = 1.0
        elif category in (CostCategory.MAINTENANCE, CostCategory.FIXED_OPERATION, CostCategory.ENERGY_STANDING):
            factor = self.factor(params.general_price_escalation_rate)
        elif category is CostCategory.ENERGY_CAPACITY_CHARGE:
            grid = params.grid_fee_escalation_rate
            factor = self.factor(grid if grid is not None else params.general_price_escalation_rate)
        elif category is CostCategory.ENERGY_WORKING:
            return self._working(entry)
        elif category is CostCategory.FEED_IN_REVENUE:
            rate, duration = self.feed_in[subject]
            factor = 1.0 if entry.year <= duration else self.factor(rate)
        elif category is CostCategory.ENERGY_CO2_PRICE:
            return self._shift_co2_price(entry)
        elif category is CostCategory.CO2_DAMAGE:
            factor = 1.0
        else:
            raise ValueError(f"{category.value} is not shifted to year-0 money: it is built after the shift")
        return replace(entry, amount_in_euro=entry.amount_in_euro.scale(factor))

    def _working(self, entry: CashFlowEntry) -> CashFlowEntry:
        """Shift the working-price entry: the volume part at the carrier rate, the correction at the spread rate.

        The calculator books `V (1+c)**(t-1) - F (1+s)**(t-1)`; shifted by `d` years, that is `(1+c)**d` times the
        entry plus `F (1+s)**(t-1) ((1+c)**d - (1+s)**d)`.
        """
        rate, spread, flexibility = self.carriers[entry.subject]
        amount = entry.amount_in_euro.scale(self.factor(rate))
        if flexibility:
            correction = flexibility * escalation_factor(spread, entry.year - 1)
            amount = amount + UncertainValue.exact(correction * (self.factor(rate) - self.factor(spread)))
        return replace(entry, amount_in_euro=amount)

    def _shift_co2_price(self, entry: CashFlowEntry) -> CashFlowEntry:
        """Shift an ENERGY_CO2_PRICE entry and replace any prior CO2-path point id with the shifted year's point.

        When a negative shift lands before the path's first recorded point, the shifted carbon price is 0 EUR/t and
        carries no CO2-path point citation.
        """
        path = self.database.get_co2_price_path(self.parameters.country, self.parameters.co2_price_scenario)
        if path is None:
            return entry
        read = path.price(self.price_basis_year + entry.year - 1)
        if not read:
            return entry
        prefix = f"{CostDatabase.CO2_FILE_STEM}."
        kept = tuple(
            record_id
            for record_id in entry.provenance_ids
            if not (0 <= record_id < len(self.ledger) and self.ledger.get(record_id).parameter.startswith(prefix))
        )
        shifted_year = self.price_basis_year + self.years + entry.year - 1
        if path.point_at(shifted_year) is None:
            return replace(entry, amount_in_euro=entry.amount_in_euro.scale(0.0), provenance_ids=kept)
        factor = path.price(shifted_year) / read
        point_id = self.database.provenance_for_co2_price(path, shifted_year, self.ledger)
        return replace(entry, amount_in_euro=entry.amount_in_euro.scale(factor), provenance_ids=kept + (point_id,))
