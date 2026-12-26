"""Price escalation: the compound factor `(1 + rate)**n` and the rate fallback chains.

Rates are nominal annual price-change rates as fractions (0.02 = 2 %/a); a negative rate expresses a learning curve.
Callers choose the exponent: year-anchored flows (a replacement in year t, the residual value, the anyway credit) use
the year itself, while recurring payments quoted at year-1 prices (maintenance, energy, feed-in) use `year - 1`, so
year 1 is unescalated. Discounting is not done here. Rate values live in `EconomicParameters` and
`escalation_defaults_<COUNTRY>.json`; which one a feed-in payment follows depends on its kind
(`resolve_feed_in_escalation_rate`). `EscalationRecords` resolves a rate through the same chains and records it in
the provenance ledger, so every entry an escalation rate enters cites the record of that rate.
"""

from __future__ import annotations

from typing import ClassVar, NamedTuple, Tuple

from hisim.economics.carriers import EnergyCarrier
from hisim.economics.database import CostDatabase, EscalationDefaults
from hisim.economics.engine_defaults import EngineDefaults, EngineParameter
from hisim.economics.parameters import EconomicParameters
from hisim.contracts.provenance import ParameterOrigin, ParameterProvenance
from hisim.economics.provenance import ProvenanceLedger
from hisim.economics.results import RateOrigin, ResolvedRate
from hisim.economics.tariffs import FeedInKind, TariffContract
from hisim.contracts.uncertainty import UncertainValue
from hisim.loadtypes import ComponentType


def escalation_factor(rate: float, years: int) -> float:
    """Return the compound escalation factor ``(1 + rate)**years`` for a plain float.

    Example: `escalation_factor(0.02, 2)` is 1.0404. Used where a scalar, not a band, is escalated; everything else
    goes through :func:`escalate`.

    Args:
        rate: Nominal annual price-change rate as a fraction; may be negative.
        years: Compounding exponent in years; 0 yields exactly 1.0.

    Returns:
        The dimensionless multiplier.
    """
    return (1.0 + rate) ** years


def escalate(amount: UncertainValue, rate: float, years: int) -> UncertainValue:
    """Escalate a banded amount by ``(1 + rate)**years`` in every slot.

    A band is an `UncertainValue`: a minimum, best estimate and maximum. The factor is a non-negative scalar, so the
    slots stay a coherent triple and a revenue band keeps its sign.

    Args:
        amount: A euro band at its quoting year's price level.
        rate: Nominal annual price-change rate as a fraction.
        years: Compounding exponent: the flow's own year, or ``year - 1`` for payments quoted at year-1 prices.

    Returns:
        The band in nominal euros of the escalated year.
    """
    return amount.scale(escalation_factor(rate, years))


def carrier_escalation_rate(
    carrier: EnergyCarrier, parameters: EconomicParameters, database: CostDatabase
) -> float:
    """Return a carrier's energy price escalation rate.

    The chain is: the explicit parameter, else the country defaults file, else the general rate.
    `calculators/energy.py` applies it to the working price of every projected year. The chain lets a scenario change
    one carrier without touching data files, and a country without a defaults entry still gets a rate.

    Args:
        carrier: The energy carrier being priced.
        parameters: The run's economic parameters; also supply the country and the general rate.
        database: Loaded cost database, consulted for `escalation_defaults_<COUNTRY>.json`.

    Returns:
        A nominal annual rate as a fraction.
    """
    return resolve_carrier_escalation_rate(carrier, parameters, database).rate


def resolve_carrier_escalation_rate(
    carrier: EnergyCarrier, parameters: EconomicParameters, database: CostDatabase
) -> ResolvedRate:
    """Return the carrier escalation rate together with which step of the fallback chain produced it.

    The report's assumptions section cites the origin of every rate; :func:`carrier_escalation_rate` delegates here.

    Args:
        carrier: The energy carrier being priced.
        parameters: The run's economic parameters.
        database: Loaded cost database, consulted for `escalation_defaults_<COUNTRY>.json`.

    Returns:
        The rate, its origin and, for a defaults-file hit, the source ids of that file's carriers block.
    """
    if carrier in parameters.energy_price_escalation_rates:
        return ResolvedRate(
            rate=parameters.energy_price_escalation_rates[carrier], origin=RateOrigin.CONFIGURATION
        )
    defaults = database.get_escalation_defaults(parameters.country)
    if carrier in defaults.carrier_rates:
        return ResolvedRate(
            rate=defaults.carrier_rates[carrier],
            origin=RateOrigin.COUNTRY_DEFAULTS,
            source_ids=list(defaults.statement_for("carrier_rates").source_ids),
        )
    return ResolvedRate(
        rate=parameters.general_price_escalation_rate, origin=RateOrigin.GENERAL_FALLBACK
    )


def resolve_feed_in_escalation_rate(
    contract: TariffContract, parameters: EconomicParameters, database: CostDatabase
) -> ResolvedRate:
    """Return the rate a contract's feed-in revenue escalates with once its fixed period is over.

    A MARKET_LINKED rate follows the electricity market, so it escalates with the escalation rate of the contract's
    own carrier, resolved through :func:`resolve_carrier_escalation_rate`: for Ireland's Clean Export Guarantee that is
    the ELECTRICITY rate of `escalation_defaults_IE.json` unless the run configures one. Every other kind escalates at
    `EconomicParameters.feed_in_escalation_rate`, which an EEG tariff reaches only after its nominally fixed
    `duration_in_years`. The energy calculator, the year-0 price shift and the assumptions table all call this, so they
    escalate with the same rate.

    Args:
        contract: The contract the carrier was billed under, carrying the feed-in terms.
        parameters: The run's economic parameters.
        database: Loaded cost database, consulted for `escalation_defaults_<COUNTRY>.json`.

    Returns:
        The rate and the step of the fallback chain that produced it.
    """
    if contract.feed_in.kind is FeedInKind.MARKET_LINKED:
        return resolve_carrier_escalation_rate(contract.carrier, parameters, database)
    return ResolvedRate(rate=parameters.feed_in_escalation_rate, origin=RateOrigin.CONFIGURATION)


def investment_escalation_rate(
    asset_class: ComponentType, parameters: EconomicParameters, database: CostDatabase
) -> float:
    """Return an asset class's investment escalation rate through the same three-step chain.

    Technology prices diverge (PV and batteries fall, labour-heavy trades rise), so the rate is per asset class. Used
    for replacements, the residual value and the anyway credit. The shipped per-class tables are empty until reviewed
    sources exist, so the chain normally ends at the general investment rate.

    Args:
        asset_class: The `ComponentType` of the subject being escalated.
        parameters: The run's economic parameters; also supply the country and the fallback rate.
        database: Loaded cost database, consulted for `escalation_defaults_<COUNTRY>.json`.

    Returns:
        A nominal annual rate as a fraction; negative for a falling technology cost.
    """
    return resolve_investment_escalation_rate(asset_class, parameters, database).rate


def resolve_investment_escalation_rate(
    asset_class: ComponentType, parameters: EconomicParameters, database: CostDatabase
) -> ResolvedRate:
    """Return the investment escalation rate together with which step of the fallback chain produced it.

    :func:`investment_escalation_rate` delegates here; the assumptions section cites the origin.

    Args:
        asset_class: The `ComponentType` of the subject being escalated.
        parameters: The run's economic parameters.
        database: Loaded cost database, consulted for `escalation_defaults_<COUNTRY>.json`.

    Returns:
        The rate, its origin and, for a defaults-file hit, the source ids of that file's asset_classes block.
    """
    if asset_class in parameters.investment_price_escalation_rates:
        return ResolvedRate(
            rate=parameters.investment_price_escalation_rates[asset_class],
            origin=RateOrigin.CONFIGURATION,
        )
    defaults = database.get_escalation_defaults(parameters.country)
    if asset_class in defaults.asset_class_rates:
        return ResolvedRate(
            rate=defaults.asset_class_rates[asset_class],
            origin=RateOrigin.COUNTRY_DEFAULTS,
            source_ids=list(defaults.statement_for("asset_class_rates").source_ids),
        )
    return ResolvedRate(
        rate=parameters.investment_price_escalation_rate, origin=RateOrigin.GENERAL_FALLBACK
    )


class RecordedRate(NamedTuple):
    """An escalation rate and the id of its record in the evaluation's provenance ledger.

    Example: ``RecordedRate(rate=0.02, provenance_id=3)``: 2 %/a, explained by ledger record 3.
    """

    rate: float
    provenance_id: int


class EscalationRecords:
    """Resolves the escalation rates of one evaluation through their fallback chains and records each in its ledger.

    A rate is recorded as what it is: a rate the caller set in `EconomicParameters` as CONFIG_OVERRIDE, a rate of
    `escalation_defaults_<COUNTRY>.json` as DATABASE_ENTRY with that table's provenance block, and the general or
    investment rate the chain falls back to (also for a country without a defaults file) as the record of that rate
    itself, which is ENGINE_DEFAULT unless the caller set it (`EngineDefaults.record_for`). The values are the
    resolvers' above, so recording changes no number. The ledger interns records, so asking twice for a rate adds
    one record.

    Example::

        rates = EscalationRecords(ledger, EconomicParameters(country="DE"), database)
        rates.carrier(EnergyCarrier.NATURAL_GAS)  # 0.03, escalation_defaults_DE.carriers.NATURAL_GAS
        rates.investment(ComponentType.HEAT_PUMP)  # 0.02, parameters.investment_price_escalation_rate
    """

    #: Unit of every escalation rate in the ledger: a fraction per year.
    UNIT: ClassVar[str] = "1/a"

    def __init__(self, ledger: ProvenanceLedger, parameters: EconomicParameters, database: CostDatabase) -> None:
        """Hold the ledger to record into, the run's parameters and the database whose defaults files the chains read."""
        self.ledger = ledger
        self.parameters = parameters
        self.database = database

    def general(self) -> RecordedRate:
        """Return the general price escalation rate (maintenance, fixed operation, standing charge) with its record."""
        return self._engine_rate(EngineParameter.GENERAL_PRICE_ESCALATION_RATE)

    def investment(self, asset_class: ComponentType) -> RecordedRate:
        """Return an asset class's investment escalation rate (`resolve_investment_escalation_rate`) with its record."""
        resolved = resolve_investment_escalation_rate(asset_class, self.parameters, self.database)
        return self._recorded(
            resolved,
            f"{EngineDefaults.PARAMETER_PREFIX}.investment_price_escalation_rates.{asset_class.name}",
            ("asset_class_rates", asset_class.name),
            EngineParameter.INVESTMENT_PRICE_ESCALATION_RATE,
        )

    def carrier(self, carrier: EnergyCarrier) -> RecordedRate:
        """Return a carrier's energy price escalation rate (`resolve_carrier_escalation_rate`) with its record."""
        resolved = resolve_carrier_escalation_rate(carrier, self.parameters, self.database)
        return self._recorded(
            resolved,
            f"{EngineDefaults.PARAMETER_PREFIX}.energy_price_escalation_rates.{carrier.value}",
            ("carrier_rates", carrier.value),
            EngineParameter.GENERAL_PRICE_ESCALATION_RATE,
        )

    def feed_in(self, contract: TariffContract) -> RecordedRate:
        """Return the rate a contract's feed-in revenue escalates with (`resolve_feed_in_escalation_rate`) with its record.

        A market-linked rate is its carrier's rate and cites that rate's record; every other kind cites the record of
        `EconomicParameters.feed_in_escalation_rate`.
        """
        if contract.feed_in.kind is FeedInKind.MARKET_LINKED:
            return self.carrier(contract.carrier)
        return self._engine_rate(EngineParameter.FEED_IN_ESCALATION_RATE)

    def spread(self, carrier: EnergyCarrier) -> RecordedRate:
        """Return the rate a carrier's flexibility value escalates with: the configured spread rate, else the carrier rate."""
        configured = self.parameters.spread_escalation_rate
        if configured is None:
            return self.carrier(carrier)
        record = EngineDefaults.caller_record(
            self.parameters, "spread_escalation_rate", f"{EngineDefaults.PARAMETER_PREFIX}.spread_escalation_rate", configured, self.UNIT,
            "replaces the carrier rate on the flexibility value",
        )
        return RecordedRate(rate=configured, provenance_id=self.ledger.record(record))

    def grid_fee(self) -> RecordedRate:
        """Return the rate capacity charges escalate with: the configured grid-fee rate, else the general rate."""
        configured = self.parameters.grid_fee_escalation_rate
        if configured is None:
            return self.general()
        record = EngineDefaults.caller_record(
            self.parameters, "grid_fee_escalation_rate", f"{EngineDefaults.PARAMETER_PREFIX}.grid_fee_escalation_rate", configured, self.UNIT,
            "replaces the general rate on capacity charges",
        )
        return RecordedRate(rate=configured, provenance_id=self.ledger.record(record))

    def _engine_rate(self, parameter: EngineParameter) -> RecordedRate:
        """Return one rate of `EconomicParameters` that has an engine default, with its record."""
        return RecordedRate(
            rate=EngineDefaults.value_of(self.parameters, parameter),
            provenance_id=EngineDefaults.record(self.ledger, self.parameters, parameter),
        )

    def _recorded(
        self, resolved: ResolvedRate, configured_path: str, table_key: Tuple[str, str], fallback: EngineParameter
    ) -> RecordedRate:
        """Record a rate one of the chains resolved and return it with the record's id.

        Args:
            resolved: The rate and the step of the chain that produced it.
            configured_path: The parameter path of the rate when the caller set it, e.g.
                "parameters.energy_price_escalation_rates.ELECTRICITY".
            table_key: The `EscalationDefaults` table and the key in it when the defaults file produced it, e.g.
                ``("carrier_rates", "ELECTRICITY")``.
            fallback: The rate the chain falls back to, whose own record stands for it.

        Returns:
            The resolved rate, unchanged, with the id of its record.
        """
        if resolved.origin is RateOrigin.CONFIGURATION:
            # The path's second element is the field of `EconomicParameters` the caller set the rate in.
            record = EngineDefaults.caller_record(self.parameters, configured_path.split(".")[1], configured_path, resolved.rate, self.UNIT, None)
        elif resolved.origin is RateOrigin.COUNTRY_DEFAULTS:
            defaults = self.database.get_escalation_defaults(self.parameters.country)
            record = self.country_default_record(defaults, table_key[0], table_key[1], resolved.rate)
        else:
            return RecordedRate(rate=resolved.rate, provenance_id=EngineDefaults.record(self.ledger, self.parameters, fallback))
        return RecordedRate(rate=resolved.rate, provenance_id=self.ledger.record(record))

    @staticmethod
    def country_default_record(defaults: EscalationDefaults, table_field: str, key: str, rate: float) -> ParameterProvenance:
        """Return the DATABASE_ENTRY record of one rate of a country's escalation defaults file.

        Example: the gas rate of `escalation_defaults_DE.json` becomes ``escalation_defaults_DE.carriers.NATURAL_GAS`` =
        0.03 (1/a), located at ``escalation_defaults_DE.json#carriers`` and carrying the `carriers` block's sources,
        class and author.

        Args:
            defaults: The country's escalation defaults.
            table_field: `carrier_rates` or `asset_class_rates`.
            key: The carrier or asset class as the file spells it, e.g. "NATURAL_GAS" or "HEAT_PUMP".
            rate: The rate read from the table, as a fraction per year.

        Returns:
            The record, not yet interned.

        Raises:
            CostDataError: If the defaults have no provenance block for the table, as the empty defaults of a country
                without a file have none.
        """
        statement = defaults.statement_for(table_field)
        file_key = EscalationDefaults.FILE_KEY_OF_FIELD[table_field]
        return ParameterProvenance(
            parameter=f"escalation_defaults_{defaults.country}.{file_key}.{key}",
            value=rate,
            origin=ParameterOrigin.DATABASE_ENTRY,
            data_file=f"escalation_defaults_{defaults.country}.json#{file_key}",
            source_ids=statement.source_ids,
            unit=defaults.unit_of(table_field),
            evidence_class=statement.evidence_class,
            author=statement.authorship.author,
            checked=statement.authorship.checked,
            band_basis=statement.band_basis,
            derivation=statement.derivation,
        )
