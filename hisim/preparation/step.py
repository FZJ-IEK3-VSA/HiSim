"""How a configuration class declares its preparation work: the kind of a result, its requests and their producer.

A configuration class names its steps in the class constant ``PREPARATION_STEPS``, the way it names its sizing
contributions in ``SIZING_CONTRIBUTIONS``::

    class UtspLpgConnectorConfig(ConfigBase):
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
differ only in what the sizing gave them (``roadmap/preparation_phase_spec.md`` §4.4).
"""

import enum
from dataclasses import dataclass
from types import ModuleType
from typing import Any, Callable, ClassVar, FrozenSet, Mapping, Optional, Sequence, Tuple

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
    #: summed. Held in memory, never cached (D11).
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


@dataclass(frozen=True)
class PreparationStep:
    """One declared computation of the phase: a kind, the kinds it reads, how its requests are made and produced.

    The functions are plain static functions of the declaring configuration class or of a service package:

    - ``requests_of(config, simulation_parameters, upstream)`` returns the step's requests, frozen dataclasses with a
      canonical JSON, usually one. ``config`` is the :class:`UnsizedConfigView` of the configuration; ``upstream`` maps
      each kind in :attr:`reads` to the provider's results in their order.
    - ``produce_missing(requests, simulation_parameters)`` returns one answer per request, in their order: the result,
      or a :class:`FailedRequest`. The phase calls it once per kind with every request neither the store nor an
      earlier call holds, so a producer that submits jobs can submit all before it waits for the first.
    """

    #: The name of the class attribute in which a configuration class declares its steps.
    CLASS_ATTRIBUTE: ClassVar[str] = "PREPARATION_STEPS"

    kind: PreparedKind
    requests_of: Callable[[Any, Any, Mapping[PreparedKind, Tuple[PreparedResult, ...]]], Sequence[Any]]
    produce_missing: Callable[[Sequence[Any], Any], Sequence[Any]]
    #: The module whose import closure is fingerprinted into the key (:meth:`CacheKey.for_producer`): the producer's,
    #: or for the LPG the reader's (D16), so only an edit to what decides the result moves the key.
    key_module: ModuleType
    #: The kinds whose results the step needs; the whole dependency declaration.
    reads: Tuple[PreparedKind, ...] = ()
    #: The request types whose results the producer files in the cache, under :meth:`cache_key_of`; the result of any
    #: other request is held in memory only. Example: the LPG step names ``LpgCalcSpec``, so a computed household is in
    #: the manifest of ``hisim energy-system prepare`` and a shipped profile, read from its files, is not; the run-series
    #: step names nothing (D11).
    filed_request_types: Tuple[type, ...] = ()
    #: Optional: receives the requests of every step of the kind in plan order, before their keys are computed, and
    #: returns them numbered, one for one. The LPG step gives its calcspecs the seeds 1, 2, 3, ... with it (D17),
    #: because a seed depends on the calcspec's position in the calculation, not on one configuration alone.
    number_requests: Optional[Callable[[Sequence[Any]], Sequence[Any]]] = None
    #: Optional: returns the component name of the configuration whose results the step reads, for a configuration that
    #: states it. Without it the plan finds the provider itself and refuses several. Example: a ``CarDriving`` states
    #: the occupancy its car belongs to, so a house may hold one occupancy per flat.
    provider_name_of: Optional[Callable[[Any], str]] = None

    def cache_key_of(self, request: Any) -> CacheKey:
        """Return the cache key of a request's result.

        The key is the cache service's producer key: the kind, the code fingerprint of :attr:`key_module`, the
        third-party fingerprint and the request's canonical JSON. Example: the LPG step's key of a calcspec equals
        :meth:`hisim.lpg.store.LpgProfileStore.key_of`, so the phase and the LPG store name one entry alike.

        Args:
            request: one request of :attr:`requests_of`.

        Returns:
            The key.
        """
        return CacheKey.for_producer(self.kind.value, self.key_module, request)

    def key_of(self, request: Any) -> str:
        """Return the digest a request's result is filed under, in the store and in the cache (:meth:`cache_key_of`).

        Args:
            request: one request of :attr:`requests_of`.

        Returns:
            The key's digest.
        """
        return self.cache_key_of(request).digest

    def files(self, request: Any) -> bool:
        """Return whether the producer files the request's result in the cache (:attr:`filed_request_types`).

        Args:
            request: one request of :attr:`requests_of`.

        Returns:
            True for a request of one of the filed types.
        """
        return isinstance(request, self.filed_request_types)

    @classmethod
    def steps_of(cls, config_class: type) -> Tuple["PreparationStep", ...]:
        """Return the steps a configuration class declares, empty for a class without preparation work.

        Example: ``PreparationStep.steps_of(UtspLpgConnectorConfig)`` gives the household's two steps,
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
                "only what the file or the preset states, because the phase runs before sizing "
                "(roadmap/preparation_phase_spec.md §4.4)."
            )
        return getattr(config, name)

    def __setattr__(self, name: str, value: Any) -> None:
        """Refuses every write: a step reads its configuration and changes nothing.

        Raises:
            TypeError: always.
        """
        raise TypeError(f"An UnsizedConfigView is read-only; a preparation step may not set '{name}'.")
