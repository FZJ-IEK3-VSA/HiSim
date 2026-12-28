"""The service life a subject or an asset class is priced with, and the ledger records that say where it came from.

The service life decides when a subject is replaced, how much of it is left at the horizon and, for an existing asset
whose installation year a request leaves out, how old it is assumed to be. The engine reads it in three places: the
context resolution of each subject, the staged plan's residual values and subject lives, and the RenoVisor
translator, which dates an undated existing asset at mid-life. All three use the lookups below, so each reads the
same number from the same row, and an evaluation records the row or the override it came from.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass
from typing import Optional, Tuple

from hisim.contracts.cost_facts import ComponentCostFacts
from hisim.economics.database import CostDatabase
from hisim.economics.engine_defaults import EngineDefaults, EngineParameter
from hisim.economics.facts import InstallationYearOrigin
from hisim.economics.provenance import ProvenanceLedger
from hisim.loadtypes import ComponentType


class LifeOrigin(str, enum.Enum):
    """Where a subject's service life came from, as `economics_result.json` states it.

    `REQUEST` is a `lifetime_override_in_years` on the subject's cost facts; `COST_DATABASE` is the database entry's
    `service_life_in_years` for the asset class at the price basis year; an override wins. `ENGINE_FALLBACK` is the
    engine's fallback life, used where the database has no entry for the class: an override marked as such
    (`ComponentCostFacts.lifetime_is_engine_fallback`), or an asset class looked up without a row.
    """

    REQUEST = "request"
    COST_DATABASE = "cost_database"
    ENGINE_FALLBACK = "engine_fallback"


@dataclass(frozen=True)
class ServiceLife:
    """A service life in years, where it came from, and the ledger records it cites.

    Attributes:
        years: The service life, in years; an override as the facts state it, so an integer stays one.
        origin: Where it came from.
        provenance_ids: The ids of its records in the evaluation's ledger: the device row's `service_life_in_years`,
            the override, or the engine's fallback (with the override that carries it). Empty when looked up without
            a ledger.
    """

    years: float
    origin: LifeOrigin
    provenance_ids: Tuple[int, ...] = ()


@dataclass(frozen=True)
class SubjectLife:
    """The lifetime and age one evaluation priced a cost subject with.

    It lets a reader follow a replacement year in the document, and tells the next stage of a plan which parts are the
    house's own and from which year (`staged_standing_units.StandingUnits`). The life is read by the engine's chain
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


class ServiceLifeLookup:
    """Reads a service life the way the engine prices with it, and records it when given a ledger."""

    @staticmethod
    def of_asset_class(
        database: CostDatabase, asset_class: ComponentType, year: int, country: str, ledger: Optional[ProvenanceLedger] = None
    ) -> ServiceLife:
        """Return the service life of an asset class: its device row's, or the engine's fallback if it has no row.

        Example: a German gas boiler at 2026 returns the `service_life_in_years` of ``devices_DE.GAS_HEATER@2026``,
        origin COST_DATABASE; a class the country has no row for at all returns 20 years, origin ENGINE_FALLBACK, and
        with a ledger cites the ENGINE_DEFAULT record ``parameters.fallback_service_life_in_years``. The RenoVisor
        translator dates an undated existing asset with it, and an evaluation records the same lookup for an asset so
        dated.

        Args:
            database: The cost database.
            asset_class: The class to look up.
            year: The price basis year the row must be valid at.
            country: The country of the device file.
            ledger: The evaluation's ledger, to record the life in; None to look it up without recording.

        Returns:
            The service life, with the id of its record when a ledger was given.

        Raises:
            CostDataError: When the country has rows for the class but none valid at `year`: a fault of the data, not
                an unknown class.
        """
        if not database.has_device_entry(asset_class, country):
            fallback_ids = () if ledger is None else (ledger.record(EngineDefaults.default_record(EngineParameter.FALLBACK_SERVICE_LIFE)),)
            return ServiceLife(EngineDefaults.FALLBACK_SERVICE_LIFE_IN_YEARS, LifeOrigin.ENGINE_FALLBACK, fallback_ids)
        if ledger is None:
            return ServiceLife(database.get_device_entry(asset_class, year, country).service_life_in_years, LifeOrigin.COST_DATABASE)
        resolved = database.resolve_device_entry(asset_class, year, country, ledger, ["service_life_in_years"])
        return ServiceLife(resolved.entry.service_life_in_years, LifeOrigin.COST_DATABASE, resolved.provenance_ids)

    @staticmethod
    def of_subject(
        database: CostDatabase, subject: str, facts: ComponentCostFacts, year: int, country: str, ledger: ProvenanceLedger
    ) -> ServiceLife:
        """Return a cost subject's service life by the engine's chain and record where it came from.

        A `lifetime_override_in_years` on the facts wins and is recorded as the facts' override
        (`ComponentCostFacts.override_record`); an override that is the engine's fallback also cites the ENGINE_DEFAULT
        record of the fallback life. Otherwise the device row of `lifetime_of_asset_class` (the class of the system the
        subject is part of) or of the subject's own class states it. Example: a battery's energy-management controller
        with `lifetime_of_asset_class=BATTERY` lives the battery row's life and cites that row's record.

        Args:
            database: The cost database.
            subject: The subject's name, the first part of its override record's path.
            facts: The subject's cost facts.
            year: The price basis year the row must be valid at.
            country: The country of the device file.
            ledger: The evaluation's ledger.

        Returns:
            The service life with its origin and record ids.

        Raises:
            CostDataError: If the facts state no life and the country has no row for the class at `year`.
        """
        stated = facts.lifetime_override_in_years
        if stated is not None:
            override_id = ledger.record(facts.override_record(subject, "lifetime_override_in_years", stated))
            if facts.lifetime_is_engine_fallback:
                fallback_id = ledger.record(EngineDefaults.default_record(EngineParameter.FALLBACK_SERVICE_LIFE))
                return ServiceLife(stated, LifeOrigin.ENGINE_FALLBACK, (override_id, fallback_id))
            return ServiceLife(stated, LifeOrigin.REQUEST, (override_id,))
        resolved = database.resolve_device_entry(facts.lifetime_of_asset_class or facts.asset_class, year, country, ledger, ["service_life_in_years"])
        return ServiceLife(resolved.entry.service_life_in_years, LifeOrigin.COST_DATABASE, resolved.provenance_ids)
