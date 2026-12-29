"""Pure tariff contract schema, enums, protocols, and price-selection helpers.

One :class:`TariffContract` states the prices of one energy carrier, for both the simulation-side
price provider (:mod:`hisim.components.tariff_provider`) and the post-processing billing engine
(:mod:`hisim.economics.tariffs`). Keeping the data schema, pure price-selection
rules, and narrow resolution protocol in :mod:`hisim.contracts` allows components, the
energy-system builder, and the economics engine to exchange tariff contracts without importing
one another. Catalog file readers (``cost_database/tariffs/*.json``,
``cost_database/spot_series/*.csv``) and the billing engine stay in :mod:`hisim.economics.tariffs`.
"""

from __future__ import annotations

import enum
import math
from dataclasses import dataclass, field
from typing import Any, ClassVar, Dict, List, Optional, Protocol, Sequence, Tuple, runtime_checkable

from hisim.contracts.carriers import EnergyCarrier
from hisim.contracts.cost_errors import CostDataError
from hisim.contracts.evidence_vocabulary import BandBasis, EvidenceAuthor, EvidenceClass, HumanCheck
from hisim.contracts.provenance import Derivation
from hisim.contracts.uncertainty import UncertainValue

#: Reserved contract id resolved in memory to the deterministic synthetic dynamic tariff (spec Q16).
SYNTHETIC_TEST_CONTRACT_ID: str = "SYNTHETIC_TEST"


class SupplyKind(str, enum.Enum):
    """How the energy part of the price varies over time.

    FLAT needs annual kWh only, TIME_OF_USE needs kWh per time-of-use band, and DYNAMIC needs the integral of load
    times the spot price series at native resolution. The kind selects the price rule
    (:func:`energy_price_in_euro_per_kwh`) and which billing determinants the meter must produce.
    """

    FLAT = "FLAT"
    TIME_OF_USE = "TIME_OF_USE"
    DYNAMIC = "DYNAMIC"


class CapacityChargeKind(str, enum.Enum):
    """Which power peaks a capacity (demand) charge bills.

    The single annual maximum, one peak per month, or only peaks inside declared high-load windows. A peak is always
    the mean power over the billing interval, never an instantaneous value.
    """

    NONE = "NONE"
    ANNUAL_PEAK = "ANNUAL_PEAK"
    MONTHLY_PEAK = "MONTHLY_PEAK"
    PEAK_WINDOW = "PEAK_WINDOW"


class ControllabilityKind(str, enum.Enum):
    """How a grid operator pays for the right to curtail a dimmable device, as under §14a EnWG.

    Not at all, as a fixed annual credit against the standing charge, or as a percentage off the grid fee. The kind
    selects which amount field of :class:`ControllabilityDiscount` is read.
    """

    NONE = "NONE"
    FIXED_ANNUAL = "FIXED_ANNUAL"  # flat annual credit, booked against the standing charge
    GRID_FEE_SHARE = "GRID_FEE_SHARE"  # fraction taken off the grid-fee component


class FeedInKind(str, enum.Enum):
    """How exported electricity is paid for, and so how the engine projects the payment over the horizon.

    - FIXED_TARIFF: a statutory rate fixed for a contract duration, such as the German EEG tariff. The engine holds
      the year-1 revenue nominally constant for `FeedIn.duration_in_years` and escalates it afterwards at
      `EconomicParameters.feed_in_escalation_rate`.
    - MARKET_LINKED: a rate the supplier sets and may change at any time, but which must reflect the market value of
      the exported electricity, such as Ireland's Clean Export Guarantee (CRU decision CRU202454). Nothing holds it
      fixed, so the engine escalates it with the electricity price from year 2 on, at the escalation rate of the
      contract's carrier.
    - SPOT_REFERENCED: direct marketing, a share of the spot proceeds plus a markup.

    A price entry may declare FIXED_TARIFF or MARKET_LINKED for its country's feed-in row
    (`EnergyPriceEntry.feed_in_kind`); a tariff contract may declare any kind.
    """

    NONE = "NONE"
    FIXED_TARIFF = "FIXED_TARIFF"  # EEG, nominally constant for its duration
    SPOT_REFERENCED = "SPOT_REFERENCED"  # direct marketing
    MARKET_LINKED = "MARKET_LINKED"  # supplier-set, follows the electricity market (IE Clean Export Guarantee)

    @property
    def pays_rate_per_kwh(self) -> bool:
        """Return whether every kWh sold earns the contract's flat rate.

        True for FIXED_TARIFF and MARKET_LINKED, the two kinds a price entry can declare; they differ only in how the
        rate evolves over the horizon. SPOT_REFERENCED pays from the spot price, NONE pays nothing.
        """
        return self in (FeedInKind.FIXED_TARIFF, FeedInKind.MARKET_LINKED)


class PeakDeterminants(Protocol):
    """Measured billing peaks read by :meth:`CapacityCharge.billed_peak_in_kw`."""

    @property
    def annual_peak_in_kw(self) -> float:
        """Return the highest billing-interval mean power of the year, in kW."""

    @property
    def peak_per_billing_period_in_kw(self) -> Sequence[float]:
        """Return the per-period peak powers as billing-interval means, in kW."""


class ContractAuthorship(Protocol):
    """Authorship metadata attached to a tariff contract's evidence statement."""

    @property
    def author(self) -> EvidenceAuthor:
        """Return who authored the contract row."""

    @property
    def checked(self) -> Optional[HumanCheck]:
        """Return the human-check record when ``author`` is ``AI_CHECKED_BY_HUMAN``."""


class ContractEvidence(Protocol):
    """Row-level evidence statement attached to a tariff contract loaded from the catalog."""

    @property
    def source_ids(self) -> Tuple[str, ...]:
        """Return the source registry ids cited by the contract."""

    @property
    def evidence_class(self) -> EvidenceClass:
        """Return the evidence class rating the contract's numbers."""

    @property
    def authorship(self) -> ContractAuthorship:
        """Return the authorship metadata of the contract row."""

    @property
    def band_basis(self) -> Optional[BandBasis]:
        """Return the basis for any uncertainty band in the contract, or None."""

    @property
    def derivation(self) -> Optional[Derivation]:
        """Return any stated derivation carried from the catalog file."""

    def to_json(self) -> Dict[str, Any]:
        """Serialize the evidence statement to its catalog-row keys."""


@dataclass(frozen=True)
class TimeOfUseBand:
    """One time-of-use band: a named set of weekday/hour masks with its own working price.

    The name must match the band names the meter reports energy under; ``apply_tariff`` refuses energy filed under
    a name the contract does not define. Masks may overlap and the first declared match wins
    (:func:`time_of_use_band_for`), so a catch-all band declared last expresses "everything else".
    """

    DAYS_OF_A_WEEK: ClassVar[int] = 7
    HOURS_OF_A_DAY: ClassVar[int] = 24

    name: str  # must match the key the meter reports energy under
    price_in_euro_per_kwh: UncertainValue  # energy-only; the additive components are added on top
    weekdays: List[int] = field(default_factory=lambda: list(range(7)))  # 0 = Monday
    hours: List[int] = field(default_factory=lambda: list(range(24)))  # hour of the day on the run's clock (standard time)

    def __post_init__(self) -> None:
        """Refuse a mask that is empty or names a day or an hour that does not exist, such as hour 24.

        Raises:
            CostDataError: If `weekdays` is empty or leaves 0..6, or `hours` is empty or leaves 0..23.
        """
        for mask, values, size in (("weekdays", self.weekdays, self.DAYS_OF_A_WEEK), ("hours", self.hours, self.HOURS_OF_A_DAY)):
            if not values or not set(values) <= set(range(size)):
                raise CostDataError(f"Time-of-use band {self.name!r}: {mask} {list(values)} must be some of 0 to {size - 1}.")


@dataclass(frozen=True)
class TariffSupply:
    """Supply side of a contract: what one purchased kWh costs.

    The time-varying energy part (flat price, bands, or spot series times a factor) is kept apart from three per-kWh
    components that do not vary with time: supplier markup, grid fee, and taxes and levies. The split lets a §14a
    discount reduce the grid fee alone and lets the flexibility decomposition use the energy part only. The
    macroeconomic view strips taxes via the price entry's ``tax_and_levy_share``, not via these fields.

    The price source must fit the kind: TIME_OF_USE needs bands and is the only kind that has them, and DYNAMIC needs a
    spot series. The bands have different names, because the meter reports the energy by name, and together they price
    every hour of the week.
    """

    kind: SupplyKind
    # FLAT only, energy-only like the band and spot prices: markup, grid fee and taxes are added on top.
    working_price_in_euro_per_kwh: UncertainValue = field(default_factory=lambda: UncertainValue.exact(0.0))
    bands: List[TimeOfUseBand] = field(default_factory=list)  # TIME_OF_USE only
    spot_series: Optional[str] = None  # reference to a price series in the database
    spot_factor: float = 1.0  # DYNAMIC: multiplier on the spot price (1.0 = pass-through)
    markup_in_euro_per_kwh: UncertainValue = field(default_factory=lambda: UncertainValue.exact(0.0))
    grid_fee_in_euro_per_kwh: UncertainValue = field(default_factory=lambda: UncertainValue.exact(0.0))
    taxes_and_levies_in_euro_per_kwh: UncertainValue = field(default_factory=lambda: UncertainValue.exact(0.0))
    vat_rate: float = 0.0

    def __post_init__(self) -> None:
        """Coerce a plain string kind to `SupplyKind` and check that the price source of that kind is stated.

        Raises:
            CostDataError: If a TIME_OF_USE supply has no bands, two of one name or none for some hour of the week,
                another kind has some, or a DYNAMIC supply names no spot series.
            ValueError: If the kind names no `SupplyKind` member.
        """
        object.__setattr__(self, "kind", SupplyKind(self.kind))
        object.__setattr__(self, "bands", list(self.bands))  # the caller's list may change later
        if (self.kind == SupplyKind.TIME_OF_USE) != bool(self.bands):
            raise CostDataError(f"A {self.kind.value} supply with {len(self.bands)} bands: TIME_OF_USE needs at least one, no other kind has any.")
        if self.kind == SupplyKind.DYNAMIC and not self.spot_series:
            raise CostDataError("A DYNAMIC supply needs a spot_series to take its prices from.")
        if self.bands:
            self._check_bands()

    def _check_bands(self) -> None:
        """Refuse two bands of one name, whose energy would be billed twice, and an hour of the week without a band.

        Example: a contract with a band for 8 to 18 o'clock only has no price for Monday 0 o'clock.

        Raises:
            CostDataError: If a name occurs twice or an hour has no band.
        """
        names = [band.name for band in self.bands]
        if len(set(names)) < len(names):
            raise CostDataError(f"The time-of-use bands {names} need different names.")
        priced = {(weekday, hour) for band in self.bands for weekday in band.weekdays for hour in band.hours}
        for weekday in range(TimeOfUseBand.DAYS_OF_A_WEEK):
            for hour in range(TimeOfUseBand.HOURS_OF_A_DAY):
                if (weekday, hour) not in priced:
                    raise CostDataError(
                        f"No time-of-use band of {names} prices weekday {weekday} (0 = Monday), hour {hour}; declare a band for all other hours last."
                    )


@dataclass(frozen=True)
class CapacityCharge:
    """Capacity charge terms: a price per kW applied to the measured peaks.

    Peaks are mean power over the billing interval, never instantaneous; a 15-minute mean is very different from a
    one-minute spike. The interval must be a whole multiple of the simulation timestep, checked before the run by
    :func:`validate_billing_interval`.
    """

    kind: CapacityChargeKind = CapacityChargeKind.NONE
    price_in_euro_per_kw: UncertainValue = field(default_factory=lambda: UncertainValue.exact(0.0))
    billing_interval_in_minutes: int = 15  # peaks are means over this interval
    window_hours: List[int] = field(default_factory=list)  # PEAK_WINDOW only
    window_weekdays: List[int] = field(default_factory=list)  # PEAK_WINDOW only

    def __post_init__(self) -> None:
        """Coerce a plain string kind to `CapacityChargeKind` and refuse a billing interval that is not positive.

        Raises:
            CostDataError: If the billing interval is zero or negative.
            ValueError: If the kind names no `CapacityChargeKind` member.
        """
        object.__setattr__(self, "kind", CapacityChargeKind(self.kind))
        if not self.billing_interval_in_minutes > 0:
            raise CostDataError(f"A capacity charge needs a positive billing interval, not {self.billing_interval_in_minutes} min.")

    def billed_peak_in_kw(self, determinants: PeakDeterminants) -> float:
        """Return the peak power the charge is priced on: the annual peak, or the sum of the billing periods' peaks.

        Example: ``ANNUAL_PEAK`` with an annual peak of 9.5 kW bills 9.5 kW; ``MONTHLY_PEAK`` with the twelve monthly
        peaks 5.0 to 7.0 kW bills their sum. The meter supplies the period peaks of ``MONTHLY_PEAK`` and ``PEAK_WINDOW``
        already restricted to their windows; every peak is a mean over the billing interval.

        Args:
            determinants: The carrier's billing determinants; peaks are never annualized.

        Returns:
            The billed peak in kW; 0.0 for a contract without a capacity charge.
        """
        if self.kind == CapacityChargeKind.NONE:
            return 0.0
        if self.kind == CapacityChargeKind.ANNUAL_PEAK:
            return determinants.annual_peak_in_kw
        return sum(determinants.peak_per_billing_period_in_kw)


@dataclass(frozen=True)
class FeedIn:
    """Feed-in remuneration terms: what each sold kWh earns, for how long, and on what basis.

    Under ``FIXED_TARIFF`` and ``MARKET_LINKED`` every kWh sold earns `rate_in_euro_per_kwh`; the two differ in how
    `hisim/economics/calculators/energy.py` projects the rate (see `FeedInKind`). Under ``SPOT_REFERENCED`` the payment
    is `spot_factor` times the natively integrated spot revenue plus `markup_in_euro_per_kwh` per kWh sold. The factor
    is the share of the spot proceeds the direct marketer passes on (1.0 = all) and applies to the spot term only.
    """

    kind: FeedInKind = FeedInKind.NONE
    rate_in_euro_per_kwh: UncertainValue = field(default_factory=lambda: UncertainValue.exact(0.0))
    duration_in_years: int = 20  # nominal-fixed period for FIXED_TARIFF (EEG convention); unused by MARKET_LINKED
    spot_factor: float = 1.0  # SPOT_REFERENCED: share of the spot proceeds paid out (1.0 = all)
    markup_in_euro_per_kwh: UncertainValue = field(default_factory=lambda: UncertainValue.exact(0.0))

    def __post_init__(self) -> None:
        """Coerce a plain string kind such as ``"MARKET_LINKED"`` to `FeedInKind`.

        Raises:
            ValueError: If the kind names no `FeedInKind` member.
        """
        object.__setattr__(self, "kind", FeedInKind(self.kind))

    @property
    def fixed_period_in_years(self) -> int:
        """Return the number of years the year-1 revenue is held nominally constant before it escalates.

        Example: an EEG tariff with `duration_in_years` 20 is held for 20 years; a MARKET_LINKED rate, which nothing
        fixes, for none, so it escalates from year 2 on. The energy calculator and the year-0 price shift both read
        this, so the two cannot disagree about when a feed-in payment starts to move.
        """
        if self.kind is FeedInKind.MARKET_LINKED:
            return 0
        return self.duration_in_years


@dataclass(frozen=True)
class ControllabilityDiscount:
    """Grid-fee discount for dimmable devices under §14a EnWG, money side only.

    Operators of heat pumps or wallboxes get a fixed annual credit or a percentage off the grid fee in exchange for
    accepting curtailment. The curtailment itself is not simulated, so a run that claims the discount overstates its
    benefit.
    """

    kind: ControllabilityKind = ControllabilityKind.NONE
    annual_amount_in_euro: UncertainValue = field(default_factory=lambda: UncertainValue.exact(0.0))
    grid_fee_reduction_share: float = 0.0  # GRID_FEE_SHARE: fraction taken off the grid fee

    def __post_init__(self) -> None:
        """Coerce a plain string kind such as ``"GRID_FEE_SHARE"`` to `ControllabilityKind` and check the share.

        Raises:
            CostDataError: If the share is outside 0..1; a negative one would raise the grid fee.
            ValueError: If the kind names no `ControllabilityKind` member.
        """
        object.__setattr__(self, "kind", ControllabilityKind(self.kind))
        if not 0.0 <= self.grid_fee_reduction_share <= 1.0:
            raise CostDataError(f"The share taken off the grid fee must lie between 0 and 1, not at {self.grid_fee_reduction_share}.")


@dataclass(frozen=True)
class TariffContract:
    """One tariff contract for one energy carrier, referenced by id.

    Holds the supply price structure, standing charge, capacity charge, feed-in terms and any controllability discount;
    both the simulation and the billing engine read this type. Contracts come from
    ``cost_database/tariffs/<id>.json`` (the file name is the id), from in-memory construction in tests and examples,
    or, for a carrier without a contract, from ``default_contract`` in ``hisim/economics/calculators/energy.py``, which
    builds a flat contract from the price entries and sets ``is_default_contract``. `evidence` is the evidence statement
    a catalog file states beside its `source_ids` (``RowEvidence`` in ``hisim/economics/sources.py``), which the ledger
    records the contract's terms with; a contract built in memory has none.
    """

    #: Infix reserved for the ids of contracts synthesized from the price entries. A catalog
    #: file must not use it, or its contract would be mistaken for a synthesized one.
    DEFAULT_ID_INFIX: ClassVar[str] = "_DEFAULT_"

    id: str  # equals the file name for catalog contracts
    carrier: EnergyCarrier
    country: str
    region: Optional[str]  # NUTS code or None for nationwide
    valid_from_year: int
    supply: TariffSupply
    standing_charge_in_euro_per_year: UncertainValue  # Grundpreis, independent of consumption
    capacity_charge: CapacityCharge = field(default_factory=CapacityCharge)
    feed_in: FeedIn = field(default_factory=FeedIn)
    controllability_discount: ControllabilityDiscount = field(default_factory=ControllabilityDiscount)
    source_ids: Tuple[str, ...] = ()
    is_default_contract: bool = False  # generated from the §3.5 price entries
    evidence: Optional[ContractEvidence] = None

    def __post_init__(self) -> None:
        """Store the carrier as its enum member, and refuse evidence for other sources and a capacity charge no bill can apply.

        A capacity charge is billed on the peaks of the metered power, which the bill has for electricity alone; under a
        gas contract it would be billed on a peak of 0 kW, that is not at all.

        Raises:
            CostDataError: If `evidence` names other source ids than `source_ids`, or a contract for another carrier than
                electricity has a capacity charge.
            ValueError: If the carrier names no `EnergyCarrier` member.
        """
        object.__setattr__(self, "carrier", EnergyCarrier(self.carrier))
        if self.capacity_charge.kind != CapacityChargeKind.NONE and self.carrier != EnergyCarrier.ELECTRICITY:
            raise CostDataError(f"Tariff {self.id}: only electricity is billed by its peak power, not {self.carrier.value}, so it can have no capacity charge.")
        if self.evidence is not None and tuple(self.evidence.source_ids) != tuple(self.source_ids):
            raise CostDataError(f"Tariff {self.id}: its evidence rates the sources {self.evidence.source_ids}, but it cites {self.source_ids}.")

    @classmethod
    def default_contract_id(cls, country: str, carrier: EnergyCarrier, year: int) -> str:
        """Return the id of a contract synthesized from the price entries.

        ``contract_from_price_entry`` in ``hisim/economics/calculators/energy.py`` mints it and ``contracts_from_json``
        in ``hisim/economics/serialization.py`` recognizes it in an archived file, so the format lives in one place.

        Args:
            country: Country code the price entries were read for.
            carrier: The carrier the contract bills.
            year: The price entry's year.

        Returns:
            The synthesized contract's id.
        """
        return f"{country}{cls.DEFAULT_ID_INFIX}{carrier.value}_{year}"

    @classmethod
    def is_default_contract_id(cls, contract_id: str) -> bool:
        """Return whether the id has the shape :meth:`default_contract_id` mints.

        A synthesized contract has no catalog file, so a reader holding only its id needs this to recognize it. The
        whole shape is checked (country, reserved infix, a real carrier value, a numeric year), so a catalog id that
        merely contains the infix is not mistaken for one.

        Args:
            contract_id: The id to classify.

        Returns:
            True if the id has the synthesized-default shape.
        """
        country, _, tail = contract_id.partition(cls.DEFAULT_ID_INFIX)
        carrier_value, _, year = tail.rpartition("_")
        return bool(country) and year.isdigit() and carrier_value in {member.value for member in EnergyCarrier}

    def marginal_purchase_price_components(self) -> UncertainValue:
        """Return the per-kWh components charged regardless of time: markup + grid fee + taxes, in EUR/kWh.

        A ``GRID_FEE_SHARE`` controllability discount is already applied to the grid-fee part. Keeping these apart lets
        an uncertain component shift a whole bill by ``E × Δcomponent`` without re-integrating the spot series. Both
        the price provider and ``apply_tariff`` add it to the time-varying energy price.
        """
        grid_fee = self.supply.grid_fee_in_euro_per_kwh
        if self.controllability_discount.kind == ControllabilityKind.GRID_FEE_SHARE:
            grid_fee = grid_fee.scale(1.0 - self.controllability_discount.grid_fee_reduction_share)
        return self.supply.markup_in_euro_per_kwh + grid_fee + self.supply.taxes_and_levies_in_euro_per_kwh


@dataclass(frozen=True)
class ResolvedTariff:
    """A tariff contract together with the hourly spot prices a DYNAMIC supply needs.

    Produced by a :class:`TariffResolver` (or constructed directly in Python setups) and handed into
    ``TariffProvider`` as plain contract data, so the component never touches ``cost_database/`` or
    imports ``hisim.economics``.

    The prices are one value per hour of a calendar year, the first for 1 January 00:00 in standard time: 8760 values,
    or 8784 for a leap year. Another number of values is another resolution or a part of a year, and a value beyond
    ``PRICE_LIMIT_IN_EURO_PER_KWH`` another unit; both are refused, because the run would be priced wrongly without a
    sign of it.

    A run in a leap year may use 8760 values too. They are laid onto its days one after the other, as every profile of
    365 days is (:mod:`hisim.window_offset`), so that the prices stay beside the same day of the weather and the
    household: 29 February reads the 60th day, and a run that reaches 31 December is refused.
    """

    #: Hours of a common and of a leap year, the two lengths an hourly series of one year can have.
    HOURS_OF_A_YEAR: ClassVar[Tuple[int, int]] = (8760, 8784)

    #: Largest amount a spot price may have, in EUR/kWh. Day-ahead markets are quoted in EUR/MWh (80 EUR/MWh is
    #: 0.08 EUR/kWh) and clear below a few EUR/kWh, so a year above the limit was not converted.
    PRICE_LIMIT_IN_EURO_PER_KWH: ClassVar[float] = 10.0

    contract: TariffContract
    hourly_spot_prices_in_euro_per_kwh: Optional[Tuple[float, ...]] = None

    def __post_init__(self) -> None:
        """Check that the spot prices fit the contract's supply kind and are one year of hourly EUR/kWh, and keep a tuple of them.

        Raises:
            CostDataError: If a DYNAMIC contract comes without prices, another kind with some, or the prices have
                another length or unit.
        """
        prices = self.hourly_spot_prices_in_euro_per_kwh
        if (self.contract.supply.kind == SupplyKind.DYNAMIC) != (prices is not None):
            raise CostDataError(f"Tariff {self.contract.id}: DYNAMIC supply, and no other, comes with hourly spot prices.")
        if prices is None:
            return
        prices = tuple(prices)  # a list could change after the check
        object.__setattr__(self, "hourly_spot_prices_in_euro_per_kwh", prices)
        if len(prices) not in self.HOURS_OF_A_YEAR:
            raise CostDataError(
                f"Tariff {self.contract.id}: {len(prices)} spot prices, but one year of hourly prices has "
                f"{' or '.join(str(hours) for hours in self.HOURS_OF_A_YEAR)}."
            )
        limit = self.PRICE_LIMIT_IN_EURO_PER_KWH
        if not all(-limit <= price <= limit for price in prices):
            raise CostDataError(f"Tariff {self.contract.id}: a spot price is no number within {limit} EUR/kWh; are the prices in EUR/MWh?")


@runtime_checkable
class TariffContractConfig(Protocol):
    """Configuration surface declaring a tariff contract id resolved before component construction."""

    tariff_contract_id: str


class TariffResolver(Protocol):
    """Resolves a tariff contract id into a :class:`ResolvedTariff` (contract and any hourly spot prices).

    Implemented in :mod:`hisim.economics.tariffs` (reading ``cost_database/tariffs/`` and
    ``cost_database/spot_series/``) and injected by the driver/CLI/RenoVisor layer into
    :class:`~hisim.energy_system.executor.EnergySystemExecutor` and
    :class:`~hisim.energy_system.wiring.ComponentBuilder`, so neither ``hisim.energy_system`` nor
    ``hisim.components.tariff_provider`` imports ``hisim.economics``.
    """

    def resolve(self, contract_id: str) -> ResolvedTariff:
        """Return the resolved contract and, for DYNAMIC supply, its hourly spot prices."""


def synthetic_reference_spot_series(mean_price: float = 0.08, amplitude: float = 0.04) -> List[float]:
    """Return a synthetic hourly spot price profile for tests: a daily sine with morning and evening structure.

    It backs the shipped ``DE_DYNAMIC_SYNTHETIC_2024`` contract, the price provider's ``SYNTHETIC_TEST`` contract
    and the dynamic-tariff tests. It is a deterministic fixture, not data, and must not
    back a published result.

    Args:
        mean_price: Mean level of the profile in EUR/kWh.
        amplitude: Half-swing of the daily shape in EUR/kWh; a seasonal term of 20 % of it is added, and prices are
            floored at zero (so a large amplitude raises the mean).

    Returns:
        8760 hourly prices in EUR/kWh, starting at hour 0 of January 1.
    """
    prices = []
    for hour in range(8760):
        hour_of_day = hour % 24
        daily = math.sin((hour_of_day - 4) / 24.0 * 2.0 * math.pi)
        seasonal = 0.2 * math.cos(hour / 8760.0 * 2.0 * math.pi)
        prices.append(max(0.0, mean_price + amplitude * (daily + seasonal)))
    return prices


def synthetic_test_tariff_contract() -> TariffContract:
    """Return the deterministic in-memory ``SYNTHETIC_TEST`` dynamic electricity tariff contract (spec Q16).

    Built in memory rather than shipped as a catalog file because real day-ahead series cannot be
    shipped for licensing reasons; :func:`synthetic_test_resolved_tariff` hands its prices over with
    it. Its ``inline:`` source id is the documented convention for in-memory contracts without a
    ``sources.json`` registry behind them.

    The numbers are illustrative, a plausible German household composition (spot markup, grid fee, taxes and levies,
    VAT, standing charge), and stated without a range: a fixture must not introduce uncertainty of its own.
    """
    return TariffContract(
        id=SYNTHETIC_TEST_CONTRACT_ID,
        carrier=EnergyCarrier.ELECTRICITY,
        country="DE",
        region=None,
        valid_from_year=0,
        supply=TariffSupply(
            kind=SupplyKind.DYNAMIC,
            spot_series="__synthetic__",  # names no file; the prices come with the contract
            markup_in_euro_per_kwh=UncertainValue.exact(0.017),
            grid_fee_in_euro_per_kwh=UncertainValue.exact(0.094),
            taxes_and_levies_in_euro_per_kwh=UncertainValue.exact(0.051),
            vat_rate=0.19,
        ),
        standing_charge_in_euro_per_year=UncertainValue.exact(140.0),
        source_ids=("inline:synthetic reference profile for tests (spec Q16)",),
    )


def synthetic_test_resolved_tariff() -> ResolvedTariff:
    """Return the ``SYNTHETIC_TEST`` contract with its closed-form spot prices, the one resolution of that id.

    The price provider uses it when no resolver is at hand, and ``DatabaseTariffResolver`` for the reserved id.
    """
    return ResolvedTariff(synthetic_test_tariff_contract(), tuple(synthetic_reference_spot_series()))


def validate_billing_interval(seconds_per_timestep: int, contract: TariffContract) -> None:
    """Check that `seconds_per_timestep` divides the contract's billing interval.

    A pre-run check called by the simulation-side price provider; a mismatch fails before the run starts.

    Raises:
        CostDataError: If the contract carries a capacity charge whose billing interval is not an
            integer multiple of ``seconds_per_timestep``.
    """
    if contract.capacity_charge.kind == CapacityChargeKind.NONE:
        return
    interval_seconds = contract.capacity_charge.billing_interval_in_minutes * 60
    if interval_seconds % seconds_per_timestep != 0:
        raise CostDataError(
            f"Tariff {contract.id}: seconds_per_timestep={seconds_per_timestep} does not divide the "
            f"billing interval of {contract.capacity_charge.billing_interval_in_minutes} min (§8.4)."
        )


def time_of_use_band_for(
    supply: TariffSupply, weekday: Optional[int] = None, hour: Optional[int] = None
) -> TimeOfUseBand:
    """Return the time-of-use band that prices one moment.

    The first declared match wins, and every hour of the week has one (:class:`TariffSupply`). When the moment is
    unknown, the first band applies: ``apply_tariff`` bills energy at it that the meter assigned to no band.
    """
    if weekday is not None and hour is not None:
        for band in supply.bands:
            if weekday in band.weekdays and hour in band.hours:
                return band
    return supply.bands[0]


def energy_price_in_euro_per_kwh(
    contract: TariffContract,
    weekday: Optional[int] = None,
    hour: Optional[int] = None,
    spot_price_in_euro_per_kwh: Optional[float] = None,
) -> UncertainValue:
    """Return the energy-only price of one kWh at one moment, before the additive components.

    FLAT reads the working price, TIME_OF_USE the band covering the moment, DYNAMIC the given spot price times the
    contract's `spot_factor`. Only this part varies with time, which is what the flexibility decomposition needs.

    Args:
        contract: The contract to price from.
        weekday: 0 = Monday; with `hour` it selects the time-of-use band. Both may be None, and then the first band
            applies.
        hour: Clock hour of the day, 0..23.
        spot_price_in_euro_per_kwh: The spot price of this moment, required for DYNAMIC supply.

    Returns:
        EUR/kWh as a band. DYNAMIC returns an exact value: the spot series is simulation input and stays exact,
            so a dynamic contract's uncertainty is all in its additive components.

    Raises:
        CostDataError: If a DYNAMIC contract is priced without a spot price.
    """
    supply = contract.supply
    if supply.kind == SupplyKind.FLAT:
        return supply.working_price_in_euro_per_kwh
    if supply.kind == SupplyKind.TIME_OF_USE:
        return time_of_use_band_for(supply, weekday, hour).price_in_euro_per_kwh
    if spot_price_in_euro_per_kwh is None:
        raise CostDataError(
            f"Tariff {contract.id}: a DYNAMIC contract needs the spot price of the moment to "
            "price a kWh (§8.4)."
        )
    return UncertainValue.exact(spot_price_in_euro_per_kwh * supply.spot_factor)


def marginal_purchase_price_in_euro_per_kwh(
    contract: TariffContract,
    weekday: Optional[int] = None,
    hour: Optional[int] = None,
    spot_price_in_euro_per_kwh: Optional[float] = None,
) -> UncertainValue:
    """Return what one more kWh costs at one moment: energy price plus the additive components.

    The price provider publishes this per timestep. ``apply_tariff`` bills FLAT energy with it, and TIME_OF_USE and
    DYNAMIC energy, which reach it already summed per band or integrated over the spot prices, with the same parts:
    the bands' prices, :func:`time_of_use_band_for` and :meth:`TariffContract.marginal_purchase_price_components`.
    """
    return energy_price_in_euro_per_kwh(
        contract, weekday, hour, spot_price_in_euro_per_kwh
    ) + contract.marginal_purchase_price_components()
