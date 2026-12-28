"""How a configuration class declares its preparation work: the kind of a result, its requests and their producer.

A configuration class names its steps in the class constant ``PREPARATION_STEPS``, the way it names its sizing
contributions in ``SIZING_CONTRIBUTIONS``::

    class LpgHouseholdConfig(ConfigBase):
        PREPARATION_STEPS: ClassVar[Tuple[PreparationStep, ...]] = (
            PreparationStep(
                kind=PreparedKind.LPG_HOUSEHOLD_RESULT,
                requests_of=lpg_requests_of,
                produce_missing=produce_lpg_results,
                key_module=result_files,
            ),
        )

A step's ``requests_of`` sees the configuration through an :class:`UnsizedConfigView`, which refuses every sized field:
the phase runs before sizing, and a result that depended on sizing could not be shared between two systems that
differ only in what the sizing gave them.
"""

import enum
from dataclasses import dataclass
from types import ModuleType
from typing import Any, Callable, ClassVar, FrozenSet, Iterable, Mapping, Optional, Sequence, Tuple

from hisim.caching.keys import CacheKey
from hisim.config import sizable_fields


class PreparedKind(enum.Enum):
    """What a prepared result is. The value is the artifact kind of the result's cache key.

    Example: ``PreparedKind.LPG_HOUSEHOLD_RESULT.value`` is ``"lpg_household_result"``, the prefix of every cache entry
    of a household the LoadProfileGenerator computed.
    """

    #: One household's minute profile of a calendar year, as the LoadProfileGenerator wrote it, or a shipped profile.
    LPG_HOUSEHOLD_RESULT = "lpg_household_result"
    #: The run series of one occupancy: its households' profiles cut to the run's window, averaged to its timestep and
    #: summed. Held in memory, never cached.
    HOUSEHOLD_RUN_SERIES = "household_run_series"
    #: The weather of a source's whole year at the run's timestep. The value is the artifact kind the weather's producer
    #: always filed its entries under.
    WEATHER_SERIES = "weather_series"
    #: An array's AC, DC and solar power divided by its peak power, over the run's window. The value is the artifact kind
    #: the PV producer always filed its entries under.
    PV_POWER_RATIO_SERIES = "pv_series"
    #: The solar gains through a building's windows over the run's window. The value is the artifact kind the gains'
    #: producer always filed its entries under.
    BUILDING_SOLAR_GAIN_SERIES = "building_solar_gains"
    #: Where one car is and how far it drives, over the run's window at its timestep. The value is the artifact kind the
    #: car's producer always filed its entries under.
    CAR_DRIVING_SERIES = "car_profile"


@dataclass(frozen=True)
class PreparedResult:
    """One result the phase prepared, with the key it is filed under in the store.

    A step that reads another kind gets the provider's results in this form (``upstream``), so a request can name an
    upstream result by its key and carry the result itself as a payload that is not hashed.
    """

    #: The digest of the result's cache key (:meth:`PreparationStep.key_of`).
    key: str
    #: The result, as the producer returned it.
    result: Any


@dataclass(frozen=True)
class FailedRequest:
    """Stands in a producer's answer for a request it could not compute, so the producer can go on with the others.

    Example: a source of four households whose second job failed answers ``[a, FailedRequest("timeout"), c, d]``; the
    phase files ``a``, ``c`` and ``d`` and raises one :class:`hisim.preparation.phase.PreparationError` naming the
    configuration of the second request.
    """

    #: The producer's message, naming what failed.
    message: str
    #: The exception behind the failure, so the phase's error can be raised from it; ``None`` if there was none.
    error: Optional[Exception] = None


@dataclass(frozen=True)
class PreparationStep:
    """One declared computation of the phase: a kind, the kinds it reads, how its requests are made, produced and cached.

    The functions are plain static functions of the declaring configuration class or of a service package:

    - ``requests_of(config, simulation_parameters, upstream)`` returns the step's requests, frozen dataclasses with a
      canonical JSON, usually one. ``config`` is the :class:`UnsizedConfigView` of the configuration; ``upstream`` maps
      each kind in :attr:`reads` to the provider's results in their order.
    - ``produce_missing(requests, simulation_parameters)`` returns or yields one answer per request, in their order: the
      result or a :class:`FailedRequest`. It gets only distinct requests whose results are not there yet, those kept
      on disk and the others in calls of their own. For requests kept on disk, a generator is asked for its next answer,
      and for its end, only once the last one is saved.
    - ``write_entry(path, result)`` and ``read_entry(path, request)`` keep the step's results on disk, for the next runs
      and for other processes (:class:`hisim.preparation.disk_cache.PreparedDiskCache`). What is read must equal what was
      written bit for bit, so that a run gives the same results with a cold and a warm cache. The entry's layout is part
      of the key only if the functions stand in :attr:`key_module`; elsewhere a new layout needs a change there too, or
      old entries would be read as new ones. A step without them keeps its results in the calculation's
      :class:`hisim.preparation.store.PreparedSeriesStore` only.
    """

    #: The name of the class attribute in which a configuration class declares its steps.
    CLASS_ATTRIBUTE: ClassVar[str] = "PREPARATION_STEPS"

    kind: PreparedKind
    requests_of: Callable[[Any, Any, Mapping[PreparedKind, Tuple[PreparedResult, ...]]], Sequence[Any]]
    produce_missing: Callable[[Sequence[Any], Any], Iterable[Any]]
    #: The module whose import closure is fingerprinted into the key (:meth:`CacheKey.for_producer`): the producer's,
    #: or for the LPG the reader's, so only an edit to what decides the result moves the key.
    key_module: ModuleType
    #: The kinds whose results the step needs; the whole dependency declaration.
    reads: Tuple[PreparedKind, ...] = ()
    #: Optional: receives the requests of every step of the kind in plan order, before their keys are computed, and
    #: returns them numbered, one for one. The LPG step gives its calcspecs the seeds 1, 2, 3, ... with it, because a
    #: seed depends on the calcspec's position in the calculation, not on one configuration alone.
    number_requests: Optional[Callable[[Sequence[Any]], Sequence[Any]]] = None
    #: Optional: returns the component name, with its path where it has one, of the configuration whose results the step
    #: reads, or ``None`` if the configuration states none. Without a name the plan takes the only provider and refuses
    #: several. Example: a ``CarDriving`` states the occupancy its car belongs to, so a house may hold one occupancy per flat.
    provider_name_of: Optional[Callable[[Any], Optional[str]]] = None
    #: Optional: reads a cache entry, ``read_entry(path, request) -> result``. Stated together with :attr:`write_entry`.
    read_entry: Optional[Callable[[str, Any], Any]] = None
    #: Optional: writes a cache entry, ``write_entry(path, result)``, to a temporary file the disk cache then moves into
    #: place. Stated together with :attr:`read_entry`.
    write_entry: Optional[Callable[[str, Any], None]] = None
    #: Optional: tells which requests of a step with a cache entry are kept on disk; without it, all are. The LPG step
    #: leaves the shipped profiles out: they are read from their own files, whose paths are part of their key and differ
    #: between machines. The producer gets such requests in a call of their own.
    is_cached: Optional[Callable[[Any], bool]] = None

    def __post_init__(self) -> None:
        """Refuse a step that states a part of what the disk cache needs.

        Raises:
            ValueError: if only one of :attr:`read_entry` and :attr:`write_entry` is provided, or :attr:`is_cached`
                without them.
        """
        if (self.read_entry is None) != (self.write_entry is None):
            raise ValueError(f"The preparation step {self.kind.name} must state both read_entry and write_entry, or neither.")
        if self.is_cached is not None and self.read_entry is None:
            raise ValueError(f"The preparation step {self.kind.name} states is_cached, but no read_entry and write_entry.")

    @property
    def uses_disk_cache(self) -> bool:
        """Whether the step keeps results on disk across runs."""
        return self.read_entry is not None

    def keeps_on_disk(self, request: Any) -> bool:
        """Return whether the result of a request is kept in the disk cache.

        Example: the LPG step keeps a computed household there and not a shipped profile; the household's run series, a
        step without a cache entry, keeps nothing there.

        Args:
            request: one request of :attr:`requests_of`.
        """
        return self.uses_disk_cache and (self.is_cached is None or self.is_cached(request))

    def cache_key_of(self, request: Any) -> CacheKey:
        """Return the producer cache key of a request (:meth:`CacheKey.for_producer`).

        Args:
            request: one request of :attr:`requests_of`.

        Returns:
            CacheKey: the full key, holding the artifact kind, material and digest.
        """
        return CacheKey.for_producer(self.kind.value, self.key_module, request)

    def key_of(self, request: Any) -> str:
        """Return the digest a request's result is filed under, in the store and in the cache.

        The key is the cache service's producer key: the kind, the code fingerprint of :attr:`key_module`, the
        third-party fingerprint and the request's canonical JSON. Example: the LPG step's key of a calcspec equals
        :meth:`hisim.lpg.store.LpgProfileStore.key_of`, so the phase and the LPG store name one entry alike.

        Args:
            request: one request of :attr:`requests_of`.

        Returns:
            The key's digest.
        """
        return self.cache_key_of(request).digest

    @classmethod
    def steps_of(cls, config_class: type) -> Tuple["PreparationStep", ...]:
        """Return the steps a configuration class declares, empty for a class without preparation work.

        Example: ``PreparationStep.steps_of(LpgHouseholdConfig)`` gives the household's two steps,
        ``PreparationStep.steps_of(BatteryConfig)`` gives ``()``.

        Args:
            config_class: the configuration class.

        Returns:
            The steps, in declaration order.
        """
        return tuple(getattr(config_class, cls.CLASS_ATTRIBUTE, ()))


class PreparationReadsSizedFieldError(Exception):
    """Raised when a preparation step reads a sized field of its configuration.

    It derives from :class:`Exception`, not from :class:`AttributeError`, so ``getattr(view, field, default)`` cannot
    swallow it and hand the step the default instead.
    """


class UnsizedConfigView:
    """A read-only view of a configuration that refuses every sized field, handed to a step's ``requests_of``.

    Example: ``UnsizedConfigView(occupancy_config, PreparedKind.LPG_HOUSEHOLD_RESULT).household`` gives the stated
    household; the view of a configuration with a field declared through ``sized_field``, a PV system's
    ``power_in_watt`` say, raises :class:`PreparationReadsSizedFieldError` for it, naming the class, the field and the
    step. A method called through the view runs on the configuration itself, so the rule covers the
    fields a step reads, not what a method of the configuration reads.
    """

    def __init__(self, config: Any, kind: PreparedKind) -> None:
        """Wraps a configuration for one step.

        Args:
            config: the configuration, sized or not.
            kind: the kind of the step that reads it, for the error message.
        """
        object.__setattr__(self, "_config", config)
        object.__setattr__(self, "_kind", kind)
        object.__setattr__(self, "_sized_field_names", frozenset(sizable_fields(type(config))))

    def __getattr__(self, name: str) -> Any:
        """Return the configuration's attribute, unless it is a sized field.

        Raises:
            PreparationReadsSizedFieldError: for a field declared with ``sized_field``.
        """
        sized: FrozenSet[str] = object.__getattribute__(self, "_sized_field_names")
        config = object.__getattribute__(self, "_config")
        if name in sized:
            kind: PreparedKind = object.__getattribute__(self, "_kind")
            raise PreparationReadsSizedFieldError(
                f"The preparation step {kind.name} of {type(config).__name__} reads the sized field '{name}'. A step reads "
                "only what the file or the preset states, because the phase runs before sizing."
            )
        return getattr(config, name)

    def __setattr__(self, name: str, value: Any) -> None:
        """Refuses every write: a step reads its configuration and changes nothing.

        Raises:
            TypeError: always.
        """
        raise TypeError(f"An UnsizedConfigView is read-only; a preparation step may not set '{name}'.")
