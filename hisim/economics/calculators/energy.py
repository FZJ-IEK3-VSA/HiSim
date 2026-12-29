"""Energy bills per carrier, billed for year 1 and projected over the horizon.

Per carrier the simulated billing determinants (kWh bought and sold, peaks) are annualized, billed once under the
tariff contract, and each bill component is escalated with its own rate:

- ENERGY_WORKING: the carrier rate; a controllable tariff's flexibility value escalates with the spread rate instead.
- ENERGY_STANDING: the general price escalation rate.
- ENERGY_CAPACITY_CHARGE: the grid-fee rate (the general rate when unset).
- FEED_IN_REVENUE: an EEG-style fixed tariff stays nominal for its guaranteed duration, then escalates at the
  feed-in rate; a market-linked rate (Ireland's Clean Export Guarantee) escalates with the electricity price from
  year 2 on (`resolve_feed_in_escalation_rate`).
- ENERGY_CO2_PRICE: not escalated; read off the CO2 price path per year.

Every entry cites the ledger record of each rate it escalates with. A CO2 price entry cites the path point it was
priced at and the price row's emission factor and CO2 price exposure; a working price a plan stated all-in cites the
same three for the year-1 carbon price taken off it; a macroeconomic working price cites the tax and levy share it
is stripped of. It also returns the operational CO2 mass per carrier, which `calculators/co2.py` folds into
the CO2 result, and handles plan-stated energy prices.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import ClassVar, Dict, List, Mapping, Optional, Sequence, Tuple

from hisim.contracts.provenance import ParameterOrigin, ParameterProvenance
from hisim.contracts.tariffs import FeedIn, FeedInKind, SupplyKind, TariffContract, TariffSupply
from hisim.contracts.uncertainty import UncertainValue
from hisim.economics.calculators.annualization import SimulatedEnergyRecords, annualize_billing_determinants, check_simulated_period_fraction
from hisim.economics.calculators.contract_terms import ContractTermRecords
from hisim.economics.calculators.escalation import EscalationRecords, escalate, escalation_factor
from hisim.economics.carriers import EnergyCarrier, revenue_subject
from hisim.economics.database import CostDatabase, EnergyPriceEntry
from hisim.economics.facts import BillingDeterminants
from hisim.economics.parameters import EconomicParameters, StatedEnergyPrice
from hisim.economics.provenance import ProvenanceLedger
from hisim.economics.tariffs import apply_tariff
from hisim.economics.timeline import CashFlowEntry, CostCategory, SubjectKind


@dataclass
class CarrierEmissions:
    """Operational CO2 of one carrier in kg per year: emission factor times annualized energy bought.

    `carrier_value` is `EnergyCarrier.value`, the subject string of the carrier's cash-flow entries.
    """

    carrier_value: str
    annual_emissions_in_kg: float
    #: The factor the mass above was computed with, in kg per kWh bought, so the CO2 section can
    #: show the multiplication. The price entry's `emission_factor_in_kg_per_kwh`, constant over
    #: the horizon (a per-year trend would make this a path).
    emission_factor_in_kg_per_kwh: float = 0.0
    #: The records of the two operands of the mass: the price entry's emission factor and the annualized purchase.
    provenance_ids: Tuple[int, ...] = ()


@dataclass
class EnergyFlowResult:
    """The cash flows, the CO2 mass and the diagnostics the energy calculator produces.

    `entries` are money for the timeline; `emissions` are kilograms for the separate CO2 accounting and are never
    summed with money. `raw_flexibility_value_by_carrier` holds each carrier's flexibility value before the
    projection clamps it at zero; a negative value means the load was timed worse than a flat profile, which
    `plausibility.py` warns about. `tariffs_applied` lists the contract each carrier was billed under.
    """

    entries: List[CashFlowEntry] = field(default_factory=list)
    emissions: List[CarrierEmissions] = field(default_factory=list)
    #: Carrier value -> unclamped `TariffBill.flexibility_value_in_euro` of the year-1 bill.
    raw_flexibility_value_by_carrier: Dict[str, float] = field(default_factory=dict)
    #: The contract each carrier was billed under, in carrier order: the explicit one where the run
    #: supplied it, else the generated flat contract. The assumptions table publishes its prices.
    tariffs_applied: List[TariffContract] = field(default_factory=list)


class StatedPriceError(ValueError):
    """A plan-stated energy price the engine cannot bill as stated.

    Raised when an all-in working price is below the year-1 carbon price the engine books on top, or when a price is
    stated for a carrier the run bills under an explicit contract. The staged evaluator checks both first and reports
    `problems.json` rows; this is the guard for other callers.
    """


class StatedPrices:
    """Names for a plan-stated price and the default-contract row fields it replaces.

    Covers the contract id, provenance record, fixed feed-in duration, and the default contract fields replaced by a
    stated price. The staged evaluator, the document echo and the tests read these same strings.
    """

    #: The fields of a carrier's price row its default contract copies (`default_contract`).
    CONTRACT_FIELDS: ClassVar[Tuple[str, ...]] = (StatedEnergyPrice.WORKING_PRICE_KEY, StatedEnergyPrice.STANDING_CHARGE_KEY)
    #: The fields of the country's ELECTRICITY_FEED_IN row the default electricity contract pays its feed-in by.
    FEED_IN_FIELDS: ClassVar[Tuple[str, ...]] = (StatedEnergyPrice.WORKING_PRICE_KEY, "feed_in_kind")

    #: Infix of the id of a contract whose terms a plan stated; distinct from
    #: `TariffContract.DEFAULT_ID_INFIX`, so a stated contract is never taken for a generated one.
    STATED_ID_INFIX: ClassVar[str] = "_STATED_"

    #: What a stated price's provenance record says it is, and where it came from.
    DETAIL: ClassVar[str] = "stated in the economics plan (parameters.energy_prices)"

    #: The source text of a stated price whose builder states no origin for it: whoever built the economic parameters
    #: stated it, in place of the database's price (CONFIG_OVERRIDE, cost provenance spec D20).
    UNSTATED_ORIGIN_SOURCE_TEXT: ClassVar[str] = "stated in the economic parameters (parameters.energy_prices)"

    #: The source id the contract of a carrier with stated terms adds to its `source_ids`: a contract built in memory
    #: cites a source without a registry entry as `inline:<citation>` (`tariffs.py`). Its ledger records state
    #: `DETAIL` as their source text instead.
    CONTRACT_SOURCE_ID: ClassVar[str] = f"inline:{DETAIL}"

    #: The dotted parameter path a stated field is recorded under in the provenance ledger.
    PARAMETER_PATH: ClassVar[str] = "parameters.energy_prices.{carrier}.{field}"

    #: The field of `EconomicParameters` that holds the stated prices, the key of its stated origin.
    PARAMETERS_FIELD: ClassVar[str] = "energy_prices"

    #: The unit of each stated field as the ledger records it.
    UNITS: ClassVar[Mapping[str, str]] = MappingProxyType({
        StatedEnergyPrice.WORKING_PRICE_KEY: "EUR/kWh",
        StatedEnergyPrice.STANDING_CHARGE_KEY: "EUR/a",
    })

    #: How long a FIXED_TARIFF feed-in rate is held nominally fixed, stated or from the database (the
    #: EEG convention). A MARKET_LINKED rate is never held fixed (`FeedIn.fixed_period_in_years`).
    FEED_IN_DURATION_IN_YEARS: ClassVar[int] = 20

    #: Tolerance of the "not below the year-1 carbon price" check, in EUR/kWh: a price echoed by a
    #: document and fed back in is the database's plus the carbon price, which may differ from it
    #: in the last bit.
    TOLERANCE_IN_EURO_PER_KWH: ClassVar[float] = 1e-12

    @classmethod
    def contract_id(cls, country: str, carrier: EnergyCarrier, year: int) -> str:
        """Return the id of the contract a carrier with stated terms is billed under.

        Args:
            country: The country the plan is priced for.
            carrier: The carrier the contract bills.
            year: The year of the price entry supplying the unstated terms.

        Returns:
            `"<country>_STATED_<carrier>_<year>"`.
        """
        return f"{country}{cls.STATED_ID_INFIX}{carrier.value}_{year}"

    @classmethod
    def parameter(cls, carrier: EnergyCarrier, field_name: str) -> str:
        """Return the provenance parameter path of one stated field of one carrier."""
        return cls.PARAMETER_PATH.format(carrier=carrier.value, field=field_name)

    @classmethod
    def stated_for(
        cls, carrier: EnergyCarrier, parameters: EconomicParameters
    ) -> Tuple[Optional[StatedEnergyPrice], Optional[StatedEnergyPrice]]:
        """Return the terms a plan states for one carrier's contract: its own and, for electricity, feed-in.

        Args:
            carrier: The carrier whose contract is being built.
            parameters: The run's parameters.

        Returns:
            `(the carrier's stated terms or None, the stated feed-in terms or None)`; the second is only set for
                ELECTRICITY, whose contract carries the feed-in rate. Terms that state nothing are None.
        """

        def stated(terms: Optional[StatedEnergyPrice]) -> Optional[StatedEnergyPrice]:
            if terms is None or terms == StatedEnergyPrice():
                return None
            return terms

        own = stated(parameters.energy_prices.get(carrier))
        feed_in = (
            stated(parameters.energy_prices.get(EnergyCarrier.ELECTRICITY_FEED_IN))
            if carrier == EnergyCarrier.ELECTRICITY
            else None
        )
        return own, feed_in


def contract_from_price_entry(
    entry: EnergyPriceEntry,
    country: str,
    *,
    skip_working: bool = False,
    skip_standing: bool = False,
) -> TariffContract:
    """Build the default flat contract from an energy price entry.

    A carrier without an explicit contract is billed flat at the database price, or at the plan's stated terms when
    `with_stated_terms` puts them in place on the contract built here. Fields marked `skip_working` / `skip_standing`
    are replaced immediately by stated terms and are left unread on `entry`. This lives in the engine rather than
    in `tariffs.py`, which holds only contract data, parsing and billing.
    """
    source_fields = tuple(
        field_name
        for field_name, skip in (
            ("working_price_in_euro_per_kwh", skip_working),
            ("standing_charge_in_euro_per_year", skip_standing),
        )
        if not skip
    )
    return TariffContract(
        id=TariffContract.default_contract_id(country, entry.carrier, entry.year),
        carrier=entry.carrier,
        country=country,
        region=None,
        valid_from_year=entry.year,
        supply=TariffSupply(
            kind=SupplyKind.FLAT,
            working_price_in_euro_per_kwh=(
                UncertainValue.exact(0.0) if skip_working else entry.working_price_in_euro_per_kwh
            ),
        ),
        standing_charge_in_euro_per_year=(
            UncertainValue.exact(0.0) if skip_standing else entry.standing_charge_in_euro_per_year
        ),
        source_ids=entry.cited_source_ids(source_fields) if source_fields else (),
        is_default_contract=True,
    )


def default_contract(
    carrier: EnergyCarrier,
    year: int,
    database: CostDatabase,
    country: str,
    ledger: Optional[ProvenanceLedger] = None,
    *,
    skip_working: bool = False,
    skip_standing: bool = False,
    skip_feed_in_rate: bool = False,
) -> TariffContract:
    """Build the default flat contract of a carrier from the price entries, feed-in included.

    The electricity contract carries the country's `ELECTRICITY_FEED_IN` row as its feed-in terms: the row's rate, paid
    the way the row's `feed_in_kind` says (an EEG FIXED_TARIFF held for `StatedPrices.FEED_IN_DURATION_IN_YEARS`, or
    Ireland's MARKET_LINKED Clean Export Guarantee), and the row's sources join the contract's. With a ledger, every
    field actually copied from a row is recorded in it; fields skipped because a stated price replaces them are neither
    read from the row nor recorded in the ledger (cost provenance spec §4.5).

    Args:
        carrier: The carrier to bill.
        year: The price basis year the rows are read for.
        database: The cost database.
        country: The country of the rows.
        ledger: The provenance ledger the fields read are recorded in, or None for a caller outside an evaluation.
        skip_working: Skip reading/recording `working_price_in_euro_per_kwh` (overridden by a stated term).
        skip_standing: Skip reading/recording `standing_charge_in_euro_per_year` (overridden by a stated term).
        skip_feed_in_rate: Skip reading/recording the feed-in row's `working_price_in_euro_per_kwh` (overridden).

    Returns:
        The contract.
    """
    entry = database.get_energy_price(carrier, year, country)
    contract = contract_from_price_entry(entry, country, skip_working=skip_working, skip_standing=skip_standing)
    if ledger is not None:
        if not skip_working:
            database.provenance_for_price(entry, ledger, StatedEnergyPrice.WORKING_PRICE_KEY)
        if not skip_standing:
            database.provenance_for_price(entry, ledger, StatedEnergyPrice.STANDING_CHARGE_KEY)
    if carrier == EnergyCarrier.ELECTRICITY and database.has_energy_price(
        EnergyCarrier.ELECTRICITY_FEED_IN, country
    ):
        feed_in_entry = database.get_energy_price(EnergyCarrier.ELECTRICITY_FEED_IN, year, country)
        if ledger is not None:
            if not skip_feed_in_rate:
                database.provenance_for_price(feed_in_entry, ledger, StatedEnergyPrice.WORKING_PRICE_KEY)
            database.provenance_for_price(feed_in_entry, ledger, "feed_in_kind")
        feed_in_source_fields: Tuple[str, ...] = (
            ("feed_in_kind",) if skip_feed_in_rate else ("working_price_in_euro_per_kwh", "feed_in_kind")
        )
        feed_in = FeedIn(
            kind=feed_in_entry.feed_in_kind,
            rate_in_euro_per_kwh=(
                UncertainValue.exact(0.0) if skip_feed_in_rate else feed_in_entry.working_price_in_euro_per_kwh
            ),
            duration_in_years=StatedPrices.FEED_IN_DURATION_IN_YEARS,
        )
        feed_in_source_ids = tuple(
            source_id for source_id in feed_in_entry.cited_source_ids(feed_in_source_fields) if source_id not in contract.source_ids
        )
        contract = replace(contract, feed_in=feed_in, source_ids=contract.source_ids + feed_in_source_ids)
    return contract


def year_one_co2_price_per_kwh(
    entry: EnergyPriceEntry,
    parameters: EconomicParameters,
    database: CostDatabase,
    price_basis_year: int,
    ledger: Optional[ProvenanceLedger] = None,
) -> float:
    """Return the carbon price booked on top of one kWh's working price in year 1, in EUR/kWh.

    Exposure times emission factor times the CO2 price of the price basis year. Zero when the entry declares no
    exposure or the run prices no carbon (`co2_price_scenario: "none"`). A stated all-in working price is this plus the
    contract's working price. With a ledger, each value read is recorded in it: the exposure, and where it is
    positive the emission factor and the path point of the price basis year.

    Args:
        entry: The carrier's price entry at the price basis year.
        parameters: The run's parameters, for the country and the CO2 price scenario.
        database: The cost database, for the CO2 price path.
        price_basis_year: The economic "today".
        ledger: The provenance ledger the values read are recorded in, or None for a caller that records them itself.

    Returns:
        The year-1 carbon price per kWh bought.
    """
    path = database.get_co2_price_path(parameters.country, parameters.co2_price_scenario)
    if path is None:
        return 0.0
    if ledger is not None:
        database.provenance_for_price(entry, ledger, "co2_price_exposure")
    if entry.co2_price_exposure <= 0:
        return 0.0
    if ledger is not None:
        database.provenance_for_price(entry, ledger, "emission_factor_in_kg_per_kwh")
        if path.point_at(price_basis_year) is not None:
            database.provenance_for_co2_price(path, price_basis_year, ledger)
    return entry.co2_price_exposure * entry.emission_factor_in_kg_per_kwh * path.price(price_basis_year) / 1000.0


def with_stated_terms(
    contract: TariffContract,
    entry: EnergyPriceEntry,
    parameters: EconomicParameters,
    co2_per_kwh: float,
) -> TariffContract:
    """Return a carrier's default contract with the terms a plan stated put in place.

    A stated working price is the all-in year-1 price, so the year-1 carbon price is subtracted and the rest is billed
    as the working price. A stated standing charge replaces the fixed annual charge, and a stated ELECTRICITY_FEED_IN
    price becomes the electricity contract's feed-in rate, paid the way the country's feed-in row says (a FIXED_TARIFF
    for 20 years, also when the country has no feed-in row, or MARKET_LINKED). Unstated terms stay the database's. A
    contract with anything stated gets its own id, so the assumptions table does not cite a database entry for it.

    Args:
        contract: The carrier's default contract, from `default_contract`.
        entry: The carrier's price entry at the price basis year.
        parameters: The run's parameters, holding the stated terms.
        co2_per_kwh: `year_one_co2_price_per_kwh` of the entry.

    Returns:
        The contract to bill under; the given one when nothing is stated for its carrier.

    Raises:
        StatedPriceError: If a stated working price is below the year-1 carbon price.
    """
    carrier = contract.carrier
    own, feed_in = StatedPrices.stated_for(carrier, parameters)
    if own is None and feed_in is None:
        return contract
    supply = contract.supply
    standing = contract.standing_charge_in_euro_per_year
    if own is not None and own.working_price_in_euro_per_kwh is not None:
        stated = own.working_price_in_euro_per_kwh
        if stated.minimum < co2_per_kwh - StatedPrices.TOLERANCE_IN_EURO_PER_KWH:
            raise StatedPriceError(
                f"the stated all-in working price of {carrier.value} ({stated.minimum:.6g} EUR/kWh at "
                f"its lowest) is below the year-1 carbon price of {co2_per_kwh:.6g} EUR/kWh the engine "
                "books on top of the working price, so no working price would be left."
            )
        working = stated if not co2_per_kwh else stated - UncertainValue.exact(co2_per_kwh)
        supply = replace(supply, working_price_in_euro_per_kwh=working)
    if own is not None and own.standing_charge_in_euro_per_year is not None:
        standing = own.standing_charge_in_euro_per_year
    remuneration = contract.feed_in
    if feed_in is not None and feed_in.working_price_in_euro_per_kwh is not None:
        remuneration = FeedIn(
            kind=contract.feed_in.kind if contract.feed_in.kind.pays_rate_per_kwh else FeedInKind.FIXED_TARIFF,
            rate_in_euro_per_kwh=feed_in.working_price_in_euro_per_kwh,
            duration_in_years=StatedPrices.FEED_IN_DURATION_IN_YEARS,
        )
    return replace(
        contract,
        id=StatedPrices.contract_id(parameters.country, carrier, entry.year),
        supply=supply,
        standing_charge_in_euro_per_year=standing,
        feed_in=remuneration,
        source_ids=tuple(contract.source_ids) + (StatedPrices.CONTRACT_SOURCE_ID,),
        is_default_contract=False,
    )


def priced_contract(
    carrier: EnergyCarrier, year: int, database: CostDatabase, parameters: EconomicParameters, ledger: Optional[ProvenanceLedger] = None
) -> TariffContract:
    """Return the contract for a carrier without an explicit one: the default, with stated terms in place.

    Args:
        carrier: The carrier to price.
        year: The price basis year.
        database: The cost database.
        parameters: The run's parameters, holding the country and any stated terms.
        ledger: The provenance ledger the database values read are recorded in, or None to record nothing.

    Returns:
        `with_stated_terms` applied to `default_contract`.

    Raises:
        StatedPriceError: See `with_stated_terms`.
    """
    own, feed_in = StatedPrices.stated_for(carrier, parameters)
    skip_working = own is not None and own.working_price_in_euro_per_kwh is not None
    skip_standing = own is not None and own.standing_charge_in_euro_per_year is not None
    skip_feed_in_rate = feed_in is not None and feed_in.working_price_in_euro_per_kwh is not None
    entry = database.get_energy_price(carrier, year, parameters.country)
    contract = default_contract(
        carrier,
        year,
        database,
        parameters.country,
        ledger,
        skip_working=skip_working,
        skip_standing=skip_standing,
        skip_feed_in_rate=skip_feed_in_rate,
    )
    co2_per_kwh = year_one_co2_price_per_kwh(entry, parameters, database, year, ledger) if skip_working else 0.0
    return with_stated_terms(contract, entry, parameters, co2_per_kwh)


def _stated_record(
    ledger: ProvenanceLedger, parameters: EconomicParameters, carrier: EnergyCarrier, field_name: str, value: UncertainValue, detail: str
) -> int:
    """Record one stated price field and return its id: with the origin the parameters state, else as a CONFIG_OVERRIDE.

    Example: a working price of 0.12 EUR/kWh the staged command's `--parameters` block states for NATURAL_GAS carries
    that block's CONFIG_OVERRIDE statement (`EconomicParameters.stated_origins["energy_prices"]`); one whose origin
    nobody states is a CONFIG_OVERRIDE citing `StatedPrices.UNSTATED_ORIGIN_SOURCE_TEXT`: whoever built the parameters
    stated it in place of the database's price.

    Args:
        ledger: The evaluation's provenance ledger.
        parameters: The run's parameters, with their stated origins.
        carrier: The carrier the field was stated for.
        field_name: The stated field, a key of `StatedPrices.UNITS`.
        value: The value as the plan stated it.
        detail: What the record says about it.

    Returns:
        The interned record id.
    """
    parameter = StatedPrices.parameter(carrier, field_name)
    unit = StatedPrices.UNITS[field_name]
    stated = parameters.stated_origins.get(StatedPrices.PARAMETERS_FIELD)
    if stated is not None:
        return ledger.record(stated.record(parameter, value, unit, default_detail=detail))
    return ledger.record(
        ParameterProvenance(
            parameter=parameter,
            value=value,
            origin=ParameterOrigin.CONFIG_OVERRIDE,
            detail=detail,
            unit=unit,
            source_text=StatedPrices.UNSTATED_ORIGIN_SOURCE_TEXT,
        )
    )


def _feed_in_provenance_ids(
    carrier: EnergyCarrier,
    ledger: ProvenanceLedger,
    database: CostDatabase,
    parameters: EconomicParameters,
    price_basis_year: int,
    stated_feed_in: Optional[UncertainValue],
    annual_energy_sold_in_kwh: float,
    simulated_period_fraction: float,
) -> Tuple[int, ...]:
    """Record where the feed-in revenue of a default electricity contract comes from and return the record ids.

    The revenue is the feed-in rate times the annualized energy sold, so it cites one record for each. The rate is the
    plan's stated ELECTRICITY_FEED_IN price when there is one (a REQUEST record), else the country's
    `ELECTRICITY_FEED_IN` price row: its working price, and its `feed_in_kind`, which decides how the rate escalates,
    both with the row's own sources. Example: an Irish run cites `energy_prices_IE.ELECTRICITY_FEED_IN@2026` with
    the Clean Export Guarantee sources and the kind MARKET_LINKED, a German one the EEG row with FIXED_TARIFF.

    Args:
        carrier: The carrier whose contract pays the feed-in, ELECTRICITY for every default contract.
        ledger: The evaluation's provenance ledger.
        database: The cost database, for the feed-in price row.
        parameters: The run's parameters, for the country.
        price_basis_year: The year the price row is read for.
        stated_feed_in: The feed-in rate the plan stated, or None.
        annual_energy_sold_in_kwh: The annualized energy sold the revenue is billed on.
        simulated_period_fraction: The simulated share of a year, named in the energy record.

    Returns:
        The rate record ids followed by the energy-sold record id.
    """
    if stated_feed_in is not None:
        rate_ids: Tuple[int, ...] = (
            _stated_record(
                ledger,
                parameters,
                EnergyCarrier.ELECTRICITY_FEED_IN,
                StatedEnergyPrice.WORKING_PRICE_KEY,
                stated_feed_in,
                StatedPrices.DETAIL + "; the feed-in rate of the electricity contract",
            ),
        )
    else:
        rate_ids = database.resolve_energy_price(
            EnergyCarrier.ELECTRICITY_FEED_IN,
            price_basis_year,
            parameters.country,
            ledger,
            ("working_price_in_euro_per_kwh", "feed_in_kind"),
        ).provenance_ids
    sold_id = ledger.record(SimulatedEnergyRecords.sold(carrier, annual_energy_sold_in_kwh, simulated_period_fraction))
    return rate_ids + (sold_id,)


def build_energy_flows(
    billing: Sequence[BillingDeterminants],
    tariff_contracts: Mapping[EnergyCarrier, TariffContract],
    simulated_period_fraction: float,
    ledger: ProvenanceLedger,
    database: CostDatabase,
    parameters: EconomicParameters,
    price_basis_year: int,
    horizon: int,
    macro: bool,
) -> EnergyFlowResult:
    """Return each carrier's energy cost flows over years 1..T and its operational CO2.

    Per carrier: annualize the measured determinants, bill them once under the tariff contract for a year-1 bill, then
    repeat it for each year with every component escalated at its own rate (see the module docstring). The flexibility
    value (what load shifting saved against the year's average price) is added into the working band, escalated at the
    spread rate and subtracted back out, so it escalates separately from the volume. The CO2 price component uses the
    path value of calendar year `price_basis_year + t - 1` and is emitted only when the entry's `co2_price_exposure >
    0`; entries whose working price already includes carbon declare 0 exposure.

    Args:
        billing: One `BillingDeterminants` per carrier over the simulated period (kWh, peaks, optional integrated cost
            or revenue).
        tariff_contracts: Explicit contracts by carrier; others are billed under `priced_contract`, flat at the
            database price.
        simulated_period_fraction: Simulated share of a year; every determinant is divided by it to annualize.
        ledger: Provenance ledger; every price, quantity and rate an entry is computed from is recorded, and each
            entry cites only those of its own formula (spec D19): the working price the price, the energy bought and
            its rates; the standing charge the charge and the general rate; the feed-in revenue the feed-in rate and
            the energy sold; the CO2 price the energy bought, emission factor, exposure and path point.
        database: Cost database: price entries, escalation defaults and the CO2 price path.
        parameters: Economic parameters: country, escalation rates, CO2 price scenario.
        price_basis_year: The economic "today" prices and the CO2 path are anchored on, not the weather year.
        horizon: Observation period T in years.
        macro: MACROECONOMIC accounting: strips the tax and levy share from the working price and drops feed-in
            revenue and the CO2 price component, all transfers; `calculators/co2.py` adds the CO2 damage cost instead.

    Returns:
        An `EnergyFlowResult`. Entries are nominal euros of their year, cost-positive except negative feed-in, carriers
            in input order and years ascending. `emissions` are kg per year per carrier, unaffected by `macro`.
    """
    params = parameters
    year = price_basis_year
    fraction = simulated_period_fraction
    check_simulated_period_fraction(fraction)
    result = EnergyFlowResult()
    for determinants in billing:
        carrier = determinants.carrier
        annualized = annualize_billing_determinants(determinants, fraction)
        own_terms, feed_in_terms = StatedPrices.stated_for(carrier, params)
        explicit = tariff_contracts.get(carrier)
        if explicit is not None and (own_terms is not None or feed_in_terms is not None):
            raise StatedPriceError(
                f"{carrier.value} is billed under the explicit contract {explicit.id!r}, and a "
                "price stated in parameters.energy_prices cannot replace its terms: the "
                "contract's price signal may have driven the simulation."
            )
        stated_working = own_terms.working_price_in_euro_per_kwh if own_terms is not None else None
        stated_standing = own_terms.standing_charge_in_euro_per_year if own_terms is not None else None
        stated_feed_in = feed_in_terms.working_price_in_euro_per_kwh if feed_in_terms is not None else None
        # One call resolves the price entry and records the provenance of the field this bill is
        # priced from. A working price the plan stated, or an explicit contract, is recorded instead,
        # so the database's figure, which then bills nothing, is not cited.
        resolved_price = database.resolve_energy_price(
            carrier,
            year,
            params.country,
            ledger,
            ("working_price_in_euro_per_kwh",) if stated_working is None and explicit is None else (),
        )
        price_entry = resolved_price.entry
        # The year-1 carbon price matters only to a stated all-in working price, which it is taken off.
        co2_per_kwh = year_one_co2_price_per_kwh(price_entry, params, database, year, ledger) if stated_working is not None else 0.0
        contract = explicit or with_stated_terms(
            default_contract(
                carrier,
                year,
                database,
                params.country,
                ledger,
                skip_working=stated_working is not None,
                skip_standing=stated_standing is not None,
                skip_feed_in_rate=stated_feed_in is not None,
            ),
            price_entry,
            params,
            co2_per_kwh,
        )
        # An explicit contract's bill cites the contract's terms, each category its own.
        contract_term_ids = ContractTermRecords.record_all(explicit, ledger) if explicit is not None else {}
        if explicit is not None:
            price_provenance_ids = contract_term_ids[CostCategory.ENERGY_WORKING]
        elif stated_working is None:
            price_provenance_ids = (resolved_price.provenance_id("working_price_in_euro_per_kwh"),)
        else:
            detail = StatedPrices.DETAIL + "; the all-in year-1 price"
            if co2_per_kwh:
                detail += (
                    f", less the year-1 CO2 price of {co2_per_kwh:.6g} EUR/kWh booked separately, is "
                    f"billed as a working price of "
                    f"{contract.supply.working_price_in_euro_per_kwh.best_estimate:.6g} EUR/kWh"
                )
            price_provenance_ids = (_stated_record(ledger, params, carrier, StatedEnergyPrice.WORKING_PRICE_KEY, stated_working, detail),)
        energy_provenance = ledger.record(SimulatedEnergyRecords.bought(carrier, annualized.energy_bought_in_kwh, fraction))
        provenance_ids: Tuple[int, ...] = price_provenance_ids + (energy_provenance,)
        standing_provenance_ids = provenance_ids
        if explicit is not None:
            standing_provenance_ids = contract_term_ids[CostCategory.ENERGY_STANDING]
        elif stated_standing is not None:
            standing_provenance_ids = (
                _stated_record(
                    ledger,
                    params,
                    carrier,
                    StatedEnergyPrice.STANDING_CHARGE_KEY,
                    stated_standing,
                    StatedPrices.DETAIL + "; replaces the fixed annual charge",
                ),
            )
        else:
            # The row's standing charge bills it; it depends on neither the working price nor the energy (D19).
            standing_provenance_ids = (database.provenance_for_price(price_entry, ledger, StatedEnergyPrice.STANDING_CHARGE_KEY),)
        bill = apply_tariff(annualized, contract)
        capacity_provenance_ids = contract_term_ids.get(CostCategory.ENERGY_CAPACITY_CHARGE, ())
        if CostCategory.ENERGY_CAPACITY_CHARGE in bill.by_category:
            # The capacity price times the billed peak, a simulation output.
            charge = contract.capacity_charge
            capacity_provenance_ids += (
                ledger.record(
                    SimulatedEnergyRecords.billed_peak(carrier, charge.billed_peak_in_kw(annualized), charge.kind.value, charge.billing_interval_in_minutes)
                ),
            )
        # A stated rate is always recorded, so the ledger names every term the plan stated; the
        # database's rate and an explicit contract's sold energy only when feed-in earns a revenue.
        books_feed_in = CostCategory.FEED_IN_REVENUE in bill.by_category and not macro
        feed_in_provenance_ids: Tuple[int, ...] = ()
        if explicit is not None:
            if books_feed_in:
                # An explicit contract's feed-in terms times the energy sold.
                sold_id = ledger.record(SimulatedEnergyRecords.sold(carrier, annualized.energy_sold_in_kwh, fraction))
                feed_in_provenance_ids = contract_term_ids.get(CostCategory.FEED_IN_REVENUE, ()) + (sold_id,)
        elif stated_feed_in is not None or books_feed_in:
            feed_in_provenance_ids = _feed_in_provenance_ids(
                carrier, ledger, database, params, year, stated_feed_in, annualized.energy_sold_in_kwh, fraction
            )

        # Each rate is recorded where an entry escalates with it, and that entry cites the record.
        rates = EscalationRecords(ledger, params, database)
        carrier_rate = rates.carrier(carrier)
        working_provenance_ids = provenance_ids + (carrier_rate.provenance_id,)
        if macro:
            # Strip taxes/levies and VAT from the working price (§4.5). Migrated AS_LEGACY
            # entries carry tax_and_levy_share=0, so this is approximate for them.
            strip = 1.0 - price_entry.tax_and_levy_share
            working_component: Optional[UncertainValue] = bill.by_category.get(CostCategory.ENERGY_WORKING)
            if working_component is not None:
                bill.by_category[CostCategory.ENERGY_WORKING] = working_component.scale(strip)
                working_provenance_ids += (database.provenance_for_price(price_entry, ledger, "tax_and_levy_share"),)
        co2_path = database.get_co2_price_path(params.country, params.co2_price_scenario)
        emission_factor = price_entry.emission_factor_in_kg_per_kwh
        annual_emissions = annualized.energy_bought_in_kwh * emission_factor
        emission_provenance_ids = (database.provenance_for_price(price_entry, ledger, "emission_factor_in_kg_per_kwh"), energy_provenance)
        # The carbon price per kWh is the exposure times the emission factor times a path point.
        co2_operand_ids: Tuple[int, ...] = ()
        books_co2_price = not macro or (stated_working is not None and co2_per_kwh)
        # The exposure decides whether the carrier pays a carbon price at all, so it is recorded wherever that is asked:
        # where a carbon price is booked, and where a stated all-in price has the year-1 carbon price taken off.
        asks_exposure = co2_path is not None and (books_co2_price or stated_working is not None)
        exposure_id = database.provenance_for_price(price_entry, ledger, "co2_price_exposure") if asks_exposure else None
        if exposure_id is not None and price_entry.co2_price_exposure > 0:
            co2_operand_ids = (emission_provenance_ids[0], exposure_id)
        if stated_working is not None and co2_per_kwh:
            # The year-1 carbon price was taken off the stated all-in price, at the path point of the price basis year.
            assert co2_path is not None
            working_provenance_ids += co2_operand_ids + (database.provenance_for_co2_price(co2_path, year, ledger),)

        working_band = bill.by_category.get(CostCategory.ENERGY_WORKING, UncertainValue.exact(0.0))
        # The clamp keeps the §8.5 decomposition well-formed: a negative flexibility value would
        # escalate the volume effect and the correction apart. The raw figure travels on the result
        # so the plausibility panel can flag a load timed worse than the mean price.
        result.raw_flexibility_value_by_carrier[carrier.value] = bill.flexibility_value_in_euro
        flexibility = max(0.0, bill.flexibility_value_in_euro)
        volume_band = working_band + UncertainValue.exact(flexibility)
        # The flexibility correction escalates at the spread rate, recorded only when there is one.
        spread_rate = rates.spread(carrier) if flexibility else carrier_rate
        if flexibility and spread_rate.provenance_id not in working_provenance_ids:
            working_provenance_ids += (spread_rate.provenance_id,)
        general_rate = rates.general()

        for projection_year in range(1, horizon + 1):
            working = escalate(volume_band, carrier_rate.rate, projection_year - 1)
            if flexibility:
                working = working - escalate(
                    UncertainValue.exact(flexibility), spread_rate.rate, projection_year - 1
                )
            if working.maximum != 0 or working.minimum != 0:
                result.entries.append(
                    CashFlowEntry(
                        year=projection_year,
                        amount_in_euro=working,
                        category=CostCategory.ENERGY_WORKING,
                        subject=carrier.value,
                        subject_kind=SubjectKind.CARRIER,
                        provenance_ids=working_provenance_ids,
                    )
                )
            standing = bill.by_category.get(CostCategory.ENERGY_STANDING)
            if standing is not None and (standing.maximum or standing.minimum):
                result.entries.append(
                    CashFlowEntry(
                        year=projection_year,
                        amount_in_euro=escalate(standing, general_rate.rate, projection_year - 1),
                        category=CostCategory.ENERGY_STANDING,
                        subject=carrier.value,
                        subject_kind=SubjectKind.CARRIER,
                        provenance_ids=standing_provenance_ids + (general_rate.provenance_id,),
                    )
                )
            capacity = bill.by_category.get(CostCategory.ENERGY_CAPACITY_CHARGE)
            if capacity is not None and capacity.maximum:
                grid_rate = rates.grid_fee()
                result.entries.append(
                    CashFlowEntry(
                        year=projection_year,
                        amount_in_euro=escalate(capacity, grid_rate.rate, projection_year - 1),
                        category=CostCategory.ENERGY_CAPACITY_CHARGE,
                        subject=carrier.value,
                        subject_kind=SubjectKind.CARRIER,
                        provenance_ids=capacity_provenance_ids + (grid_rate.provenance_id,),
                    )
                )
            feed_in = bill.by_category.get(CostCategory.FEED_IN_REVENUE)
            if feed_in is not None and not macro and feed_in.minimum != 0:
                # An EEG-style fixed tariff stays nominal for its duration (§8.5); a market-linked
                # rate has no fixed period and follows the electricity price from year 2 on.
                within_fixed_period = projection_year <= contract.feed_in.fixed_period_in_years
                feed_escalation = 1.0
                escalated_provenance_ids = feed_in_provenance_ids
                if not within_fixed_period:
                    feed_in_rate = rates.feed_in(contract)
                    feed_escalation = escalation_factor(feed_in_rate.rate, projection_year - 1)
                    escalated_provenance_ids += (feed_in_rate.provenance_id,)
                result.entries.append(
                    CashFlowEntry(
                        year=projection_year,
                        amount_in_euro=feed_in.scale(feed_escalation),
                        category=CostCategory.FEED_IN_REVENUE,
                        subject=revenue_subject(carrier),
                        subject_kind=SubjectKind.CARRIER,
                        provenance_ids=escalated_provenance_ids,
                    )
                )
            # Explicit CO2 price component (§3.5): exposure share of emissions.
            if not macro and co2_path is not None and price_entry.co2_price_exposure > 0 and annual_emissions:
                # The CO2 path is anchored on the price basis year (the economic "today").
                co2_price = co2_path.price(year + projection_year - 1)
                amount = annual_emissions * price_entry.co2_price_exposure * co2_price / 1000.0
                if amount:
                    result.entries.append(
                        CashFlowEntry(
                            year=projection_year,
                            amount_in_euro=UncertainValue.exact(amount),
                            category=CostCategory.ENERGY_CO2_PRICE,
                            subject=carrier.value,
                            subject_kind=SubjectKind.CARRIER,
                            # The energy bought times emission factor, exposure and path point; no working price.
                            provenance_ids=(energy_provenance,)
                            + co2_operand_ids
                            + (database.provenance_for_co2_price(co2_path, year + projection_year - 1, ledger),),
                        )
                    )
        result.emissions.append(
            CarrierEmissions(
                carrier_value=carrier.value,
                annual_emissions_in_kg=annual_emissions,
                emission_factor_in_kg_per_kwh=emission_factor,
                provenance_ids=emission_provenance_ids,
            )
        )
        result.tariffs_applied.append(contract)
    return result
