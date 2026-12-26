"""The cost engine's default assumptions and the ledger records that state where each value came from.

An engine default is a value the engine uses when the caller states none: the 20-year horizon, the 3 % interest
rate, the 2 % general and investment escalation rates, the 250 EUR/t CO2 damage cost, the 2-year anyway threshold,
the 20-year service life of a replaced asset the database does not price, the VAT rate (0) and the energy-related
cost share (1) of a subject without a device row, and the tenant's CO2-price share (1) and apportionable maintenance
share (0) where no allocation file states them. `EngineDefaults.record_evaluation_defaults`
records each of them once per evaluation: with the origin the builder of the parameters states for it
(`EconomicParameters.stated_origins`, cost provenance spec D20), else as ENGINE_DEFAULT, citing the registry entry of
the engine's default table and rated judgement by a human, when the run uses the engine's value, and as CONFIG_OVERRIDE
when the caller set another. The interest rate and the horizon are the discounting parameters a `ProvenanceReport` lists beside its entries.
"""

from __future__ import annotations

import enum
from types import MappingProxyType
from typing import ClassVar, Collection, Dict, List, Mapping, Optional, Tuple, Union

from hisim.economics.catalog_entries import CostDataError
from hisim.contracts.evidence_vocabulary import EvidenceAuthor, EvidenceClass
from hisim.economics.parameters import EconomicParameters
from hisim.contracts.provenance import ParameterOrigin, ParameterProvenance
from hisim.economics.provenance import ProvenanceLedger


class EngineParameter(str, enum.Enum):
    """An assumption of the cost engine that has an engine default; the value is the name of its field.

    The first seven are fields of `EconomicParameters`, which the caller may set. The others are constants of the
    engine, used where no data file states the value: the service life of a replaced asset that the register prices by
    an override and the database has no row for; the VAT rate and the energy-related cost share of a subject priced
    wholly by overrides, which has no device row; the tenant's share of the CO2 price when no CO2KostAufG tier applies
    (the building's emission intensity is unknown, or the country's allocation has no tier table); and the tenant's
    share of maintenance in a rented building outside Germany, which has no allocation file.
    """

    OBSERVATION_PERIOD = "observation_period_in_years"
    INTEREST_RATE = "interest_rate"
    GENERAL_PRICE_ESCALATION_RATE = "general_price_escalation_rate"
    INVESTMENT_PRICE_ESCALATION_RATE = "investment_price_escalation_rate"
    FEED_IN_ESCALATION_RATE = "feed_in_escalation_rate"
    CO2_DAMAGE_COST = "co2_damage_cost_in_euro_per_ton"
    ANYWAY_THRESHOLD = "anyway_threshold_years"
    FALLBACK_SERVICE_LIFE = "fallback_service_life_in_years"
    ROWLESS_VAT_RATE = "vat_rate_without_device_row"
    ROWLESS_ENERGY_RELATED_COST_SHARE = "energy_related_cost_share_without_device_row"
    TENANT_CO2_SHARE_WITHOUT_TIER = "tenant_co2_share_without_tier"
    FALLBACK_MAINTENANCE_APPORTIONABLE_SHARE = "maintenance_apportionable_share_without_allocation_file"

    @property
    def parameter_path(self) -> str:
        """Return the dotted path the ledger records this assumption under, e.g. "parameters.interest_rate"."""
        return f"{EngineDefaults.PARAMETER_PREFIX}.{self.value}"


class EngineDefaults:
    """The engine's default table: the statement behind every engine default and the records built from it.

    Every engine default cites one registry entry, `SOURCE_ID`, rated judgement by a human, until the data track
    sources each value. A field the builder of the parameters states an origin for (`EconomicParameters.stated_origins`)
    is recorded with that origin, whatever its value: the staged command's `--parameters` block states the horizon it
    sets as CONFIG_OVERRIDE even when it is 20 years. Only for a field nobody states is the origin inferred, by comparing
    the value with the engine's own default: equal is the engine default, anything else the caller's CONFIG_OVERRIDE
    with the source text `CONFIGURED_SOURCE_TEXT`. A value a caller sets to exactly the default without stating it
    cannot be told apart and is recorded as the engine default it equals.

    Example: with ``EconomicParameters(interest_rate=0.05)`` the evaluation records ``parameters.interest_rate`` = 0.05
    as CONFIG_OVERRIDE and ``parameters.observation_period_in_years`` = 20 as ENGINE_DEFAULT.
    """

    #: The registry entry of the engine's default table (`hisim/cost_database/sources.json`).
    SOURCE_ID: ClassVar[str] = "src_expert_engine_defaults"
    #: The evidence class of every engine default: no source states these values.
    EVIDENCE_CLASS: ClassVar[EvidenceClass] = EvidenceClass.JUDGEMENT
    #: Who set the engine defaults: the team that wrote the engine.
    AUTHOR: ClassVar[EvidenceAuthor] = EvidenceAuthor.HUMAN
    #: The source text of a value the caller set in `EconomicParameters`.
    CONFIGURED_SOURCE_TEXT: ClassVar[str] = "set by the caller in EconomicParameters"
    #: First element of the dotted path of a parameter record.
    PARAMETER_PREFIX: ClassVar[str] = "parameters"
    #: Service life assumed for a replaced asset priced by an override that has no database row, in years.
    FALLBACK_SERVICE_LIFE_IN_YEARS: ClassVar[float] = 20.0
    #: VAT rate of a subject without a device row, a fraction: its price is taken as stating no VAT, so a scheme
    #: that funds the net cost strips nothing from it.
    ROWLESS_VAT_RATE: ClassVar[float] = 0.0
    #: Energy-related cost share of a subject without a device row, dimensionless: the whole purchase is energy-related,
    #: so a replacement it makes is credited like for like rather than by a non-energy share.
    ROWLESS_ENERGY_RELATED_COST_SHARE: ClassVar[float] = 1.0
    #: Tenant's share of the CO2 price when no CO2KostAufG tier applies, dimensionless: the tenant pays it all, as
    #: before the CO2KostAufG.
    TENANT_CO2_SHARE_WITHOUT_TIER: ClassVar[float] = 1.0
    #: Tenant's share of maintenance in a rented building outside Germany, dimensionless: the landlord pays it all.
    FALLBACK_MAINTENANCE_APPORTIONABLE_SHARE: ClassVar[float] = 0.0
    #: Unit of each assumption as the ledger records it: "a" years, "1/a" a rate per year, "EUR/t" euro per ton CO2.
    UNITS: ClassVar[Mapping[EngineParameter, str]] = MappingProxyType({
        EngineParameter.OBSERVATION_PERIOD: "a",
        EngineParameter.INTEREST_RATE: "1/a",
        EngineParameter.GENERAL_PRICE_ESCALATION_RATE: "1/a",
        EngineParameter.INVESTMENT_PRICE_ESCALATION_RATE: "1/a",
        EngineParameter.FEED_IN_ESCALATION_RATE: "1/a",
        EngineParameter.CO2_DAMAGE_COST: "EUR/t",
        EngineParameter.ANYWAY_THRESHOLD: "a",
        EngineParameter.FALLBACK_SERVICE_LIFE: "a",
        EngineParameter.ROWLESS_VAT_RATE: "1",
        EngineParameter.ROWLESS_ENERGY_RELATED_COST_SHARE: "1",
        EngineParameter.TENANT_CO2_SHARE_WITHOUT_TIER: "1",
        EngineParameter.FALLBACK_MAINTENANCE_APPORTIONABLE_SHARE: "1",
    })
    #: The assumptions every evaluation records once, whether or not an entry cites them. The feed-in rate is
    #: recorded when a feed-in revenue escalates with it.
    EVALUATION_PARAMETERS: ClassVar[Tuple[EngineParameter, ...]] = (
        EngineParameter.OBSERVATION_PERIOD,
        EngineParameter.INTEREST_RATE,
        EngineParameter.GENERAL_PRICE_ESCALATION_RATE,
        EngineParameter.INVESTMENT_PRICE_ESCALATION_RATE,
        EngineParameter.CO2_DAMAGE_COST,
        EngineParameter.ANYWAY_THRESHOLD,
        EngineParameter.FALLBACK_SERVICE_LIFE,
    )
    #: The assumptions that discount the timeline into a present value and annuitize it.
    DISCOUNTING_PARAMETERS: ClassVar[Tuple[EngineParameter, ...]] = (
        EngineParameter.INTEREST_RATE,
        EngineParameter.OBSERVATION_PERIOD,
    )

    @staticmethod
    def value_of(parameters: EconomicParameters, parameter: EngineParameter) -> float:
        """Return the value an evaluation with these parameters uses for one assumption.

        Example: ``EngineDefaults.value_of(EconomicParameters(), EngineParameter.CO2_DAMAGE_COST)`` is 250.0 (EUR/t).

        Args:
            parameters: The run's economic parameters.
            parameter: The assumption.

        Returns:
            The value in the unit of `UNITS`; the horizon as a float number of years.
        """
        values: Dict[EngineParameter, float] = {
            EngineParameter.OBSERVATION_PERIOD: float(parameters.observation_period_in_years),
            EngineParameter.INTEREST_RATE: parameters.interest_rate,
            EngineParameter.GENERAL_PRICE_ESCALATION_RATE: parameters.general_price_escalation_rate,
            EngineParameter.INVESTMENT_PRICE_ESCALATION_RATE: parameters.investment_price_escalation_rate,
            EngineParameter.FEED_IN_ESCALATION_RATE: parameters.feed_in_escalation_rate,
            EngineParameter.CO2_DAMAGE_COST: parameters.co2_damage_cost_in_euro_per_ton,
            EngineParameter.ANYWAY_THRESHOLD: parameters.anyway_threshold_years,
            EngineParameter.FALLBACK_SERVICE_LIFE: EngineDefaults.FALLBACK_SERVICE_LIFE_IN_YEARS,
            EngineParameter.ROWLESS_VAT_RATE: EngineDefaults.ROWLESS_VAT_RATE,
            EngineParameter.ROWLESS_ENERGY_RELATED_COST_SHARE: EngineDefaults.ROWLESS_ENERGY_RELATED_COST_SHARE,
            EngineParameter.TENANT_CO2_SHARE_WITHOUT_TIER: EngineDefaults.TENANT_CO2_SHARE_WITHOUT_TIER,
            EngineParameter.FALLBACK_MAINTENANCE_APPORTIONABLE_SHARE: EngineDefaults.FALLBACK_MAINTENANCE_APPORTIONABLE_SHARE,
        }
        return values[parameter]

    @staticmethod
    def record_for(parameters: EconomicParameters, parameter: EngineParameter) -> ParameterProvenance:
        """Return the ledger record of one assumption, with its stated origin or, without one, by comparison with the default.

        A field `parameters.stated_origins` names is recorded with that statement (`stated_record`). Otherwise the
        engine's value, the field's default in `EconomicParameters` (the constant for the fallback service life), is an
        ENGINE_DEFAULT record citing `SOURCE_ID`, rated judgement by a human; another value is a CONFIG_OVERRIDE record
        citing the caller's stated source (`CONFIGURED_SOURCE_TEXT`), with no rating, naming the default it replaces.

        Example: for ``EconomicParameters(interest_rate=0.05)`` and `INTEREST_RATE` the record is
        ``parameters.interest_rate`` = 0.05 (1/a), CONFIG_OVERRIDE, detail "replaces the engine default 0.03"; with
        ``stated_origins={"interest_rate": StatedProvenance(ParameterOrigin.CONFIG_OVERRIDE, source_text="...")}`` and
        the value 0.03 it is a CONFIG_OVERRIDE with that source text, not the engine default.

        Args:
            parameters: The run's economic parameters.
            parameter: The assumption to record.

        Returns:
            The record, not yet interned.
        """
        value = EngineDefaults.value_of(parameters, parameter)
        default = EngineDefaults.value_of(EconomicParameters(), parameter)
        detail = f"replaces the engine default {default:g}" if value != default else None
        stated = parameters.stated_origins.get(parameter.value)
        if stated is not None:
            return stated.record(parameter.parameter_path, value, EngineDefaults.UNITS[parameter], default_detail=detail)
        if value == default:
            return EngineDefaults.default_record(parameter)
        return EngineDefaults.configured_record(parameter.parameter_path, value, EngineDefaults.UNITS[parameter], detail)

    @staticmethod
    def default_record(parameter: EngineParameter) -> ParameterProvenance:
        """Return the ENGINE_DEFAULT record of one assumption at the engine's own value.

        The record cites `SOURCE_ID` and is rated judgement by a human. It is the record of every constant of the
        engine, which no caller can set, and of a field of `EconomicParameters` the run leaves at its default.

        Example: for `TENANT_CO2_SHARE_WITHOUT_TIER` the record is ``parameters.tenant_co2_share_without_tier`` = 1.0
        (unit "1"), ENGINE_DEFAULT, citing ``src_expert_engine_defaults``.

        Args:
            parameter: The assumption to record.

        Returns:
            The record, not yet interned.
        """
        return ParameterProvenance(
            parameter=parameter.parameter_path,
            value=EngineDefaults.value_of(EconomicParameters(), parameter),
            origin=ParameterOrigin.ENGINE_DEFAULT,
            source_ids=(EngineDefaults.SOURCE_ID,),
            unit=EngineDefaults.UNITS[parameter],
            evidence_class=EngineDefaults.EVIDENCE_CLASS,
            author=EngineDefaults.AUTHOR,
        )

    @staticmethod
    def default_value_record(parameter_path: str, value: Union[float, str], unit: Optional[str], detail: str) -> ParameterProvenance:
        """Return the ENGINE_DEFAULT record of an input that holds the value the engine assumes when the caller states none.

        Unlike the assumptions of `EngineParameter`, such an input lives in an object the caller fills, such as the
        subsidy context, and its default is the object's own default value. The record cites `SOURCE_ID` and is rated
        judgement by a human. Example: ``subsidy_context.building.dwelling_units`` = 1.0 (unit "1"), ENGINE_DEFAULT,
        detail "the subsidy context's value when the caller states none".

        Args:
            parameter_path: The dotted path of the input.
            value: The default value, a number or a categorical text.
            unit: Its unit, or None.
            detail: Where the default comes from.

        Returns:
            The record, not yet interned.
        """
        return ParameterProvenance(
            parameter=parameter_path,
            value=value,
            origin=ParameterOrigin.ENGINE_DEFAULT,
            source_ids=(EngineDefaults.SOURCE_ID,),
            detail=detail,
            unit=unit,
            evidence_class=EngineDefaults.EVIDENCE_CLASS,
            author=EngineDefaults.AUTHOR,
        )

    @staticmethod
    def caller_record(
        parameters: EconomicParameters, field_name: str, parameter_path: str, value: float, unit: str, detail: Optional[str]
    ) -> ParameterProvenance:
        """Return the record of a value the caller set in a field of `EconomicParameters` that has no engine default.

        Such a field (a per-carrier rate, the spread or grid-fee rate) is read only when the caller set it, so the
        value is the caller's: recorded with the origin `parameters.stated_origins` states for the field, else as
        the caller's CONFIG_OVERRIDE (`configured_record`). Example: ``spread_escalation_rate=0.01`` that the staged
        command's `--parameters` block sets carries that block's statement.

        Args:
            parameters: The run's economic parameters, with their stated origins.
            field_name: The field of `EconomicParameters`, e.g. "energy_price_escalation_rates".
            parameter_path: The dotted path of the value, starting with `PARAMETER_PREFIX`.
            value: The value the caller set.
            unit: Its unit, e.g. "1/a".
            detail: What the value replaces, or None.

        Returns:
            The record, not yet interned.
        """
        stated = parameters.stated_origins.get(field_name)
        if stated is not None:
            return stated.record(parameter_path, value, unit, default_detail=detail)
        return EngineDefaults.configured_record(parameter_path, value, unit, detail)

    @staticmethod
    def configured_record(parameter_path: str, value: float, unit: str, detail: Optional[str]) -> ParameterProvenance:
        """Return the CONFIG_OVERRIDE record of a value the caller set in `EconomicParameters`.

        Example: an explicit ``energy_price_escalation_rates={EnergyCarrier.ELECTRICITY: 0.04}`` is recorded as
        ``parameters.energy_price_escalation_rates.ELECTRICITY`` = 0.04 (1/a), with the source text
        `CONFIGURED_SOURCE_TEXT`.

        Args:
            parameter_path: The dotted path of the field, starting with `PARAMETER_PREFIX`.
            value: The value the caller set.
            unit: Its unit, e.g. "1/a".
            detail: What the value replaces, or None.

        Returns:
            The record, not yet interned.
        """
        return ParameterProvenance(
            parameter=parameter_path,
            value=value,
            origin=ParameterOrigin.CONFIG_OVERRIDE,
            detail=detail,
            unit=unit,
            source_text=EngineDefaults.CONFIGURED_SOURCE_TEXT,
        )

    @staticmethod
    def record(ledger: ProvenanceLedger, parameters: EconomicParameters, parameter: EngineParameter) -> int:
        """Record one assumption in the ledger (`record_for`) and return its id; a second call returns the same id."""
        return ledger.record(EngineDefaults.record_for(parameters, parameter))

    @staticmethod
    def record_evaluation_defaults(ledger: ProvenanceLedger, parameters: EconomicParameters) -> Dict[EngineParameter, int]:
        """Record every assumption of `EVALUATION_PARAMETERS` once and return the ledger id of each.

        Called at the start of every evaluation, so `cost_provenance.json` states the horizon, the rates and the
        thresholds the run assumed even where no entry cites them.

        Args:
            ledger: The evaluation's provenance ledger; seven records are added (or found, if already there).
            parameters: The run's economic parameters.

        Returns:
            The ledger id of each recorded assumption.
        """
        return {parameter: EngineDefaults.record(ledger, parameters, parameter) for parameter in EngineDefaults.EVALUATION_PARAMETERS}

    @staticmethod
    def require_registered(ledger: ProvenanceLedger, registered_source_ids: Collection[str], registry_name: str) -> None:
        """Refuse an evaluation whose engine defaults cite a source the cost database's registry does not hold.

        Every ENGINE_DEFAULT record cites `SOURCE_ID`, the registry entry of the engine's default table, and a cost
        database kept outside the repository, or a test fixture, may lack it. The ledger would then cite an id that
        no input list can resolve, so the evaluation fails instead. Example: a ledger holding
        ``parameters.interest_rate`` as ENGINE_DEFAULT and a registry without ``src_expert_engine_defaults`` raise.

        Args:
            ledger: The evaluation's ledger, after the evaluation recorded everything it read.
            registered_source_ids: The ids of the cost database's source registry.
            registry_name: The registry's file, named in the error.

        Raises:
            CostDataError: If an ENGINE_DEFAULT record cites an id the registry does not hold; the message names the
                ids and the records citing them.
        """
        missing: Dict[str, List[str]] = {}
        for record in ledger.records:
            if record.origin is ParameterOrigin.ENGINE_DEFAULT:
                for source_id in record.source_ids:
                    if source_id not in registered_source_ids:
                        missing.setdefault(source_id, []).append(record.parameter)
        if missing:
            listed = "; ".join(f"{source_id!r} (cited by {', '.join(parameters)})" for source_id, parameters in sorted(missing.items()))
            raise CostDataError(
                f"The evaluation records engine defaults whose source is not in the cost database's {registry_name}: {listed}. "
                f"Add the engine's default table ({EngineDefaults.SOURCE_ID!r}) to that registry."
            )

    @staticmethod
    def discounting_records(ledger: ProvenanceLedger) -> List[ParameterProvenance]:
        """Return the records of the interest rate and the horizon in a ledger, in that order.

        The two discount every entry of a result into its present value, so a `ProvenanceReport` lists them beside the
        entries. A ledger archived before the engine recorded its assumptions has none and yields an empty list.

        Args:
            ledger: An evaluation's ledger.

        Returns:
            The first record of each discounting parameter that the ledger holds.
        """
        records: List[ParameterProvenance] = []
        for parameter in EngineDefaults.DISCOUNTING_PARAMETERS:
            found = next((record for record in ledger.records if record.parameter == parameter.parameter_path), None)
            if found is not None:
                records.append(found)
        return records
