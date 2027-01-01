"""How old an existing asset is when the calculation request does not say: half-way through its service life.

The economic context dates every existing asset it registers: the heat generator, the devices and equipment of the
house, the envelope elements, and the building parts an economics-only measure renews. A year the request states is
read as it stands; an unstated one is the mid-life year of :class:`UnknownAge`, which both the context builder
(:mod:`hisim.renovisor.economics`) and the economics-only cost subjects (:mod:`hisim.renovisor.economics_only_costs`)
use, so the two cannot date the same kind of asset differently.
"""

from typing import Any, ClassVar, Mapping, Optional, Tuple

from hisim.economics.database import CostDatabase
from hisim.economics.evaluator import effective_price_basis_year
from hisim.economics.parameters import EconomicParameters
from hisim.economics.service_life import LifeOrigin, ServiceLifeLookup
from hisim.loadtypes import ComponentType
from hisim.renovisor.simulation import SimulationSetup


class UnknownAge:
    """How old an existing device is when the request does not say: half-way through its life.

    A device whose ``installation_year`` the request leaves out is
    assumed to be at **mid-life**: installed in the price basis year less half its service life,
    rounded to whole years, and never before the building's construction year. Taking it
    "as old as the house" instead would make every undated boiler, buffer and meter of a 1975 house fifty years
    old, i.e. worn out, so the do-nothing reference would replace all of it in year 1 and the anyway
    credit of every replacement would be the whole like-for-like price. Mid-life is the expectation for
    a device of unknown age in a house that is being kept running.

    It applies to the heat generator, the devices of :class:`DeviceAssets` and the equipment of
    :class:`TwinEquipment`, to the five envelope elements and to the building parts an economics-only
    measure renews: the reference renews them at the end of their life, and "as old as the building"
    would put every one of an old house in year 1 at once.

    Both inputs are the engine's own. The price basis year is the one the run prices at
    (:func:`~hisim.economics.evaluator.effective_price_basis_year` for the calculation's country and
    simulation year, which ``economic_inputs.json`` records), and the service life is the one the
    engine reads for the asset class at that year from the cost database -- the entry's
    ``service_life_in_years``, or the engine's fallback
    (:attr:`~hisim.economics.calculators.context_resolution.ContextResolutionConstants.FALLBACK_SERVICE_LIFE_IN_YEARS`)
    for a class the database has no entry for at all, which the mapping report then says. A country
    the database has no device data for at all -- NL, which the request schema admits and the
    capability document lists -- is the same case for every class: its assets take the fallback
    too, at the price basis year the engine derives for such a country (the simulation year, as
    :func:`~hisim.economics.evaluator.effective_price_basis_year` has no earlier year to move to),
    and the note says that it is the country, not the class, the data lacks. That keeps such a
    request translatable; whether it can be *priced* is the engine's question, not the
    translator's. Any other failure of the lookup -- a class priced only from a later year in a
    country that has data -- is an error of the data and propagates.

    The database read is the **shipped** one (``CostDatabase(None)``), which is the one every
    RenoVisor calculation is priced against: the translator has no other database to consult, and a
    run pointed at a different one would age its assets by a service life it is not priced with.
    """

    #: What the mapping report says about a mid-life year.
    NOTE: ClassVar[str] = (
        "the request states no installation year, so the asset is assumed to be at mid-life: the price "
        "basis year {basis} less half its {life:g}-year service life, never before the construction "
        "year {built}"
    )

    #: What it says instead when the cost database has no entry for the class, so the service life
    #: is the engine's fallback rather than a figure of the data.
    FALLBACK_NOTE: ClassVar[str] = (
        "the request states no installation year, so the asset is assumed to be at mid-life: the price "
        "basis year {basis} less half its service life of {life:g} years, the engine's fallback: the "
        "cost database has no entry for {asset_class}; never before the construction year {built}"
    )

    #: What it says when the country has no device data at all, so both the price basis year and
    #: the service life are the engine's own choices for a country it cannot price from data.
    NO_COUNTRY_DATA_NOTE: ClassVar[str] = (
        "the request states no installation year, so the asset is assumed to be at mid-life: the price "
        "basis year {basis} (the simulation year, as the engine takes it for a country without device "
        "data) less half its service life of {life:g} years, the engine's fallback: the cost database "
        "has no device data for {country}; never before the construction year {built}"
    )

    #: The key of an occurrence's installation year (catalogue option ``installation_year``).
    INSTALLATION_YEAR_KEY: ClassVar[str] = "installation_year"

    #: The shipped cost database, loaded once: it is immutable, and loading it is the expensive part.
    _database: ClassVar[Optional[CostDatabase]] = None

    @classmethod
    def database(cls) -> CostDatabase:
        """The shipped cost database, loaded on first use."""
        if cls._database is None:
            cls._database = CostDatabase(None)
        return cls._database

    @classmethod
    def price_basis_year(cls, country: str) -> int:
        """The price basis year a RenoVisor run of this country prices at, as the engine derives it."""
        return effective_price_basis_year(EconomicParameters(country=country), cls.database(), SimulationSetup.YEAR)

    @classmethod
    def service_life(cls, asset_class: ComponentType, year: int, country: str) -> Tuple[float, bool]:
        """The service life the engine reads for one asset class, and whether it is the fallback.

        Args:
            asset_class: The class to look up.
            year: The price basis year the entry must be valid at.
            country: The calculation's country.

        The lookup is the engine's own (:meth:`~hisim.economics.service_life.ServiceLifeLookup.of_asset_class`),
        which an evaluation repeats, with a ledger, to record the life an asset dated at mid-life
        cites.

        Returns:
            ``(years, is_fallback)``: the entry's ``service_life_in_years`` and ``False``, or the
            engine's fallback and ``True`` when the country's data has no entry for the class, or
            when the country has no device data at all.

        Raises:
            CostDataError: When the country prices the class but not at ``year``: a fault of the
                data, not an unknown class.
        """
        life = ServiceLifeLookup.of_asset_class(cls.database(), asset_class, year, country)
        return float(life.years), life.origin is LifeOrigin.ENGINE_FALLBACK

    @classmethod
    def installation_year(cls, asset_class: ComponentType, country: str, construction_year: int) -> Tuple[int, str]:
        """The mid-life installation year of one undated asset, and the sentence that says so.

        Args:
            asset_class: The asset's class, whose service life halves.
            country: The calculation's country, for the database lookup and the basis year.
            construction_year: The building's, the earliest year the asset can be from.

        Returns:
            ``(installation year, mapping-report note)``.
        """
        basis = cls.price_basis_year(country)
        life, is_fallback = cls.service_life(asset_class, basis, country)
        year = max(construction_year, basis - int(round(life / 2.0)))
        if country not in cls.database().devices:
            note = cls.NO_COUNTRY_DATA_NOTE
        else:
            note = cls.FALLBACK_NOTE if is_fallback else cls.NOTE
        return year, note.format(
            basis=basis, life=life, built=construction_year, asset_class=asset_class.name, country=country
        )

    @classmethod
    def stated_year(cls, block: Any) -> Optional[int]:
        """Return the installation year one raw block states, or ``None`` when it states none.

        The one place that decides whether a year is stated, for the register and for the translator's early ``used``
        line alike, so the two cannot disagree about one request. The schema's ``integer`` accepts an integral float
        such as ``2008.0``, so that is a stated year too, and read as the ``int`` it is; a boolean is not a year,
        although ``True`` is an ``int`` in Python.

        Example: ``{"installation_year": 2008.0}`` gives 2008; ``{"installation_year": True}`` and ``"none"`` give None.

        Args:
            block: The raw block, e.g. ``house["heating"]`` or a stage-0 occurrence; anything that is not a mapping
                states no year.

        Returns:
            The stated year, or ``None``.
        """
        if not isinstance(block, Mapping):
            return None
        value = block.get(cls.INSTALLATION_YEAR_KEY)
        if isinstance(value, bool):
            return None
        if isinstance(value, int):
            return value
        if isinstance(value, float) and value.is_integer():
            return int(value)
        return None
