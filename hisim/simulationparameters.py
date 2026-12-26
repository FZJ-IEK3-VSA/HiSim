""" Defines the simulation parameters class. This defines how the simulation will proceed. """
from __future__ import annotations
import math
import numbers
import os
from typing import Any, ClassVar, List, Optional, Sequence, Tuple, Union
import enum
import urllib.parse

import datetime
from dataclasses import dataclass

from hisim import log
from hisim.caching.checkout import CheckoutCache
from hisim.caching.locations import CacheLocations
from hisim.caching.settings import CacheSettings
from hisim.loadtypes import LpgSourceKind
from hisim.postprocessingoptions import PostProcessingOptions
from hisim.simulation_day import SimulationDay


class PartLoadThresholdError(ValueError):
    """A ``part_load_above_seconds`` that is not a step length: not a number, a ``bool``, or negative.

    Raised by :class:`SimulationParameters` at construction, so a simulation-parameters file with such a value is
    refused before anything runs.
    """


class WeatherYearError(ValueError):
    """A ``weather_year`` that is not a year HiSim can select weather data for.

    Raised by :class:`SimulationParameters` when the value is not an ``int`` (a ``bool`` included,
    which Python would otherwise accept as one) or lies outside
    :attr:`SimulationParameters.WEATHER_YEAR_RANGE`.
    """


class CacheDirectoriesError(ValueError):
    """A ``cache_directories`` entry or a ``cache_dir_path`` that is not an absolute path.

    Raised by :class:`SimulationParameters` at construction. A relative cache directory would name a
    different directory for every working directory, so two workers sharing a cache would not agree
    on where it is.
    """


class LpgServiceSettingsError(ValueError):
    """An ``lpg_source`` that is no source, or an ``lpg_service_address`` HiSim would not send a request to.

    Raised by :class:`SimulationParameters` at construction, so a simulation-parameters file with such a value is
    refused before anything runs.
    """


class SimulationWindowError(ValueError):
    """A simulated period that breaks the window contract of :class:`SimulationParameters`.

    The window is the span from ``start_date`` to ``end_date`` that a run simulates. It must start at
    midnight, cover whole days, lie within one calendar year and divide into whole timesteps, with a step
    length that divides a day; see
    :meth:`SimulationParameters.validated_window`. Raised at construction, so a simulation-parameters
    file with such a window is refused before anything runs.
    """


class ComponentTraceSettingsError(ValueError):
    """A ``component_trace`` setting that names no component or no timestep, or is not a mapping of known keys.

    Raised by :class:`ComponentTraceSettings` at construction and by :meth:`ComponentTraceSettings.from_mapping`, so a
    simulation-parameters file with such a setting is refused before anything runs.
    """


@dataclass(frozen=True)
class ComponentTraceSettings:
    """Which components a run records call by call, and in which timesteps (``SimulationParameters.component_trace``).

    The call recorder (:mod:`hisim.component_trace`) writes every ``i_simulate`` of the named components, with its
    inputs, outputs and state, to ``<result directory>/traces/<component name>.jsonl.gz``. A name is a class name
    (``GenericBoiler``) or a component name; ``*`` names every component. The timesteps run from ``first_timestep``
    to ``last_timestep``, both included; ``None`` leaves that end open. Example:
    ``ComponentTraceSettings(("GenericBoiler",), first_timestep=96, last_timestep=191)`` records the boiler in the
    second day of a 900 s run. In a simulation-parameters file it reads::

        component_trace:
          components: [GenericBoiler]
          first_timestep: 96
          last_timestep: 191

    A range that starts after the run's last timestep is refused when the recorder is installed, since only the run
    knows its number of timesteps.

    Attributes:
        components: The class or component names to record, at least one; ``*`` for all.
        first_timestep: The first timestep recorded; ``None`` for the run's first.
        last_timestep: The last timestep recorded, included; ``None`` for the run's last.

    Raises:
        ComponentTraceSettingsError: If ``components`` is not a non-empty tuple of non-empty strings, a bound is not
            an integer or negative, or ``first_timestep`` lies after ``last_timestep``.
    """

    components: Tuple[str, ...]
    first_timestep: Optional[int] = None
    last_timestep: Optional[int] = None

    #: The keys of the ``component_trace`` mapping in a simulation-parameters file.
    KEYS: ClassVar[Tuple[str, ...]] = ("components", "first_timestep", "last_timestep")

    #: The name that records every component.
    ALL_COMPONENTS: ClassVar[str] = "*"

    def __post_init__(self) -> None:
        """Refuse a setting that would record nothing or other timesteps than asked for (class docstring)."""
        if not isinstance(self.components, tuple) or not self.components:
            raise ComponentTraceSettingsError(
                f"component_trace.components must name at least one class or component (or '*' for all) as a tuple of strings, "
                f"not {self.components!r}."
            )
        for name in self.components:
            if not isinstance(name, str) or not name.strip():
                raise ComponentTraceSettingsError(f"component_trace.components holds {name!r}, which is no class or component name.")
        for key, bound in (("first_timestep", self.first_timestep), ("last_timestep", self.last_timestep)):
            if bound is not None and (isinstance(bound, bool) or not isinstance(bound, int) or bound < 0):
                raise ComponentTraceSettingsError(f"component_trace.{key} must be a timestep, an integer >= 0, or None; got {bound!r}.")
        if self.first_timestep is not None and self.last_timestep is not None and self.first_timestep > self.last_timestep:
            raise ComponentTraceSettingsError(
                f"component_trace covers no timestep: first_timestep {self.first_timestep} lies after last_timestep {self.last_timestep}."
            )

    @classmethod
    def from_mapping(cls, values: Any) -> ComponentTraceSettings:
        """The settings a simulation-parameters file's ``component_trace`` mapping describes.

        Example: ``{"components": ["GenericBoiler"], "first_timestep": 96}`` gives
        ``ComponentTraceSettings(("GenericBoiler",), 96, None)``. The list of components becomes a tuple; a single
        string is one name.

        Args:
            values: The mapping the file holds under ``component_trace``.

        Returns:
            The settings.

        Raises:
            ComponentTraceSettingsError: If ``values`` is not a mapping, holds a key other than :attr:`KEYS` or lacks
                ``components``, or the settings are refused (class docstring).
        """
        if not isinstance(values, dict):
            raise ComponentTraceSettingsError(f"component_trace must be a mapping with the keys {list(cls.KEYS)}, not {values!r}.")
        unknown = sorted(str(key) for key in values if key not in cls.KEYS)
        if unknown:
            raise ComponentTraceSettingsError(f"component_trace has the keys {list(cls.KEYS)}, not {unknown}.")
        if "components" not in values:
            raise ComponentTraceSettingsError("component_trace must name its components (components: [GenericBoiler], or ['*'] for all).")
        components = values["components"]
        return cls(
            (components,) if isinstance(components, str) else tuple(components) if isinstance(components, list) else components,
            values.get("first_timestep"),
            values.get("last_timestep"),
        )

    def covers(self, timestep: int) -> bool:
        """Whether the timestep lies in the recorded range.

        Example: with the range 96 to 191, the timesteps 96 and 191 are covered, 95 and 192 are not.
        """
        return (self.first_timestep is None or timestep >= self.first_timestep) and (self.last_timestep is None or timestep <= self.last_timestep)

    def wants(self, component: Any) -> bool:
        """Whether the component is recorded: its class name or its component name is named, or ``*`` is."""
        return (
            self.ALL_COMPONENTS in self.components
            or type(component).__name__ in self.components
            or getattr(component, "component_name", None) in self.components
        )

    def unmatched(self, components: Sequence[Any]) -> List[str]:
        """The names that match no class name and no component name of these components (``*`` always matches).

        Example: ``GenericBoilr`` (a typo) against a run with a ``GenericBoiler`` is returned, ``GenericBoiler`` is not.
        """
        known = {type(component).__name__ for component in components} | {getattr(component, "component_name", None) for component in components}
        return [name for name in self.components if name != self.ALL_COMPONENTS and name not in known]


@dataclass()
class SimulationParameters:

    """Defines HOW the simulation is going to proceed: Time resolution, time span and all these things."""

    start_date: datetime.datetime
    end_date: datetime.datetime
    seconds_per_timestep: int
    post_processing_options: List[int]
    logging_level: int
    result_directory: str
    skip_finished_results: bool
    surplus_control: bool
    cache_dir_path: Optional[str]
    multiple_buildings: bool
    log_connections: bool

    def __init__(
        self,
        start_date: datetime.datetime,
        end_date: datetime.datetime,
        seconds_per_timestep: int,
        country: str = 'DE',
        result_directory: str = "",
        post_processing_options: Optional[Sequence[int]] = None,
        logging_level: int = log.LogPrio.INFORMATION,
        skip_finished_results: bool = False,
        surplus_control: bool = True,
        cache_dir_path: Optional[str] = None,
        multiple_buildings: bool = False,
        log_connections: bool = False,
        cache_directories: Optional[Sequence[str]] = None,
        weather_year: Optional[int] = None,
        part_load_above_seconds: Optional[float] = None,
        component_trace: Optional[ComponentTraceSettings] = None,
        lpg_source: Optional[Union[LpgSourceKind, str]] = None,
        lpg_service_address: Optional[str] = None,
    ):
        """Initialize the SimulationParameters.

        Defines how the simulation will proceed, including time resolution, time span,
        logging configuration, and various simulation options.

        The window from ``start_date`` to ``end_date`` must obey the window contract of
        :meth:`validated_window`: start at midnight, whole days, one calendar year, whole timesteps, a step
        length that divides a day.

        Args:
            start_date: The start of the simulation period, at midnight.
            end_date: The end of the simulation period, excluded, a whole number of days after
                ``start_date``. The start of the last timestep, ``end_date - seconds_per_timestep``,
                lies in the year of ``start_date``; ``end_date`` itself may be 1 January of the next
                year, as it is for a full year.
            seconds_per_timestep: The duration of each simulation timestep in seconds; it divides a day of
                86 400 s, and with it the period, into whole timesteps.
            country: Country code for location-specific data (e.g., weather, tariffs).
                Defaults to 'DE' (Germany).
            result_directory: Directory path where simulation results will be stored.
                Defaults to empty string (will be set by the simulation runner).
            post_processing_options: List of post-processing option flags to enable.
                Each integer corresponds to a specific post-processing task.
                Defaults to None (empty list).
            logging_level: Logging verbosity level. Use values from log.LogPrio.
                Defaults to log.LogPrio.INFORMATION.
            skip_finished_results: If True, skip computation for timesteps that have
                already been completed. Useful for resuming interrupted simulations.
                Defaults to False.
            surplus_control: If True, enable surplus energy control logic for managing
                excess generation (e.g., from PV systems). Defaults to True.
            cache_dir_path: Directory path for caching intermediate data (e.g., weather
                data, processed inputs). Defaults to ``.hisim-cache`` at the root of the checkout, and to
                ``None`` for an installed HiSim, which has no checkout. ``HISIM_CACHE_DIRECTORIES``,
                when set, replaces it (see :meth:`cache_locations`).
            multiple_buildings: If True, configure the simulation for multiple buildings.
                Defaults to False (single building).
            log_connections: If True, enable logging of component connections for
                debugging and verification. Defaults to False.
            cache_directories: Ordered cache directories, read in order and written to the
                first writable one, for a container that maps a read-only seed directory and a writable
                one in (hisim-renovisor-translator-epc.22). Given, they outrank ``HISIM_CACHE_DIRECTORIES``.
                Empty (the default) means the variable's list when it is set, else the single
                ``cache_dir_path``; see :meth:`cache_locations`. A single string is one directory, not a
                sequence of one-letter ones. Every entry has to be absolute; see
                :meth:`validated_cache_directories`.
            weather_year: The year whose weather the run reads, when it is not the calendar year
                (``roadmap/weather_year.md``). ``None`` (the default) means today's behaviour: the
                weather file's rows are laid onto the calendar year by position. ``self.year``
                stays the calendar year either way. An int from 1900 to 2100; anything else raises
                :class:`WeatherYearError`.
            part_load_above_seconds: The step length above which a device its controller has switched on runs
                only the fraction of the step that brings its store to the controller's target (:mod:`hisim.part_load`).
                At and below it every device runs whole steps, as before. Six circuit ends and the air conditioner's
                controller read it today: the boiler's hot-water charge and its space-heating charge
                (:class:`~hisim.components.generic_boiler.GenericBoilerController`), the heat pump's space-heating
                charge and its hot-water charge (``MoreAdvancedHeatPumpHPLibControllerSpaceHeating`` in
                :mod:`hisim.components.more_advanced_heat_pump.controller_space_heating` and
                ``MoreAdvancedHeatPumpHPLibControllerDHW`` in
                :mod:`hisim.components.more_advanced_heat_pump.controller_dhw`),
                the heat distribution system's circuit
                (:class:`~hisim.components.heat_distribution_system.HeatDistributionController`), the solar
                collector's pump (:class:`~hisim.components.solar_thermal_system.SolarThermalSystemController`) and the air
                conditioner, whose store is the room (:class:`~hisim.components.air_conditioner.AirConditionerController`);
                every other device, district heating and the electric heaters among them, runs whole steps at any step
                length. The space-heating buffer chooses its model by the same
                threshold: an iterated mixed node at and below it, a start-of-step node above it, which relies on the
                fractions. It refuses a step above 600 s with a threshold at or above that step
                (:meth:`~hisim.components.simple_water_storage.SimpleHotWaterStorage.check_mixed_node_step_is_safe`).
                ``None`` (the default) means
                :attr:`PART_LOAD_ABOVE_SECONDS_DEFAULT`, 600 s; a number at least 0 otherwise, anything else raises
                :class:`PartLoadThresholdError`.
            component_trace: The components the run records call by call (:class:`ComponentTraceSettings`,
                :mod:`hisim.component_trace`). ``None`` (the default) records nothing, and the simulator does not
                import the recorder. Recording changes no result.
            lpg_source: Who computes the households the cache does not hold (:class:`~hisim.loadtypes.LpgSourceKind`):
                the local LoadProfileGenerator or the backend's pylpg service, as a member or, from a parameters file, by its
                name (``"PYLPG_SERVICE"``). ``None`` (the default) means
                :attr:`DEFAULT_LPG_SOURCE`, the local one. The same household has the same profile from both, so the
                choice is in no cache key. A shipped profile is read from its files whatever this says.
            lpg_service_address: Where the pylpg service is: ``https://host/prefix``, whose key comes from the environment
                variable ``RENOVISOR_LPG_KEY``, or ``unix:///path/of/the.sock`` without a key. ``None`` (the default)
                means :attr:`DEFAULT_LPG_SERVICE_ADDRESS`. Read only with ``lpg_source`` ``PYLPG_SERVICE``.

        Raises:
            SimulationWindowError: If the window breaks the window contract.
            WeatherYearError: If ``weather_year`` is not a year in range.
            PartLoadThresholdError: If ``part_load_above_seconds`` is not a step length.
            CacheDirectoriesError: If an entry of ``cache_directories`` or ``cache_dir_path`` is not an absolute path.
            LpgServiceSettingsError: If ``lpg_source`` is no source or ``lpg_service_address`` no usable address.
        """
        self.start_date: datetime.datetime = start_date
        self.end_date: datetime.datetime = end_date
        self.seconds_per_timestep = seconds_per_timestep
        self.duration = end_date - start_date
        # The one place that decides the run's window: everything a component, the simulator or the
        # postprocessing derives from these dates relies on the contract checked here.
        self.timesteps: int = self.validated_window(start_date, end_date, seconds_per_timestep)
        self.year: int = int(start_date.year)
        self.country: str = country
        if post_processing_options is None:
            post_processing_options = []
        self.post_processing_options: List[int] = list(post_processing_options)
        self.logging_level: int = logging_level  # Info # noqa
        self.result_directory: str = result_directory
        self.skip_finished_results: bool = skip_finished_results
        self.surplus_control = surplus_control
        self.cache_dir_path: Optional[str] = self.validated_cache_dir_path(cache_dir_path)
        self.cache_directories: List[str] = self.validated_cache_directories(cache_directories)
        self.multiple_buildings = multiple_buildings
        self.figure_format = FigureFormat.PNG
        self.log_connections = log_connections
        # Parameters of the parallel lifecycle cost engine (roadmap/cost_spec.md §3.2). Deliberately a
        # plain attribute (not a dataclass field) so *.simulation.json round-trips stay
        # byte-identical during the parallel phase; set via set_economic_parameters() or the
        # RenoVisor request (see roadmap/cost_module_issues.md #5).
        self.economic_parameters: Optional[Any] = None
        # Optional hisim.economics.bridge.EconomicContext: existing assets, subsidy context,
        # envelope measures, tenancy data and scenario sets a system setup declares for the
        # lifecycle cost engine (see examples/economics/).
        self.economic_context: Optional[Any] = None
        # Whether a failed lifecycle cost engine fails the run (see require_lifecycle_costs). A
        # plain attribute for the same round-trip reason as the two above.
        self.lifecycle_costs_required: bool = False
        # The year whose weather the run reads (roadmap/weather_year.md). A plain attribute rather
        # than a dataclass field for the same round-trip reason as the three above: unset, every
        # key, record and file this object produces stays byte-identical.
        self.weather_year: Optional[int] = self.validated_weather_year(weather_year)
        # The part-load threshold (hisim.part_load). A plain attribute for the same round-trip
        # reason as the four above: at its default, every key, record and file this object produces stays
        # byte-identical.
        self.part_load_above_seconds: float = self.validated_part_load_above_seconds(part_load_above_seconds)
        # The call recorder's settings (hisim.component_trace). A plain attribute for the same round-trip reason as
        # the five above, and left out of the unique key and the written parameter files: recording changes no result.
        if component_trace is not None and not isinstance(component_trace, ComponentTraceSettings):
            raise ComponentTraceSettingsError(f"component_trace must be a ComponentTraceSettings or None, not {component_trace!r}.")
        self.component_trace: Optional[ComponentTraceSettings] = component_trace
        # Where the LoadProfileGenerator's households are computed. Plain attributes for the same round-trip reason as
        # the six above, and left out of the unique key and the written parameter files: they change no result.
        self.lpg_source: LpgSourceKind = self.validated_lpg_source(lpg_source)
        self.lpg_service_address: str = self.validated_lpg_service_address(lpg_service_address)

    #: The source of a run that states none. A test session may set another.
    DEFAULT_LPG_SOURCE: ClassVar[LpgSourceKind] = LpgSourceKind.LOCAL_PYLPG

    #: The backend's pylpg service, the one server there is.
    DEFAULT_LPG_SERVICE_ADDRESS: ClassVar[str] = "https://its11205.its.kfa-juelich.de/renoapi"

    @classmethod
    def validated_lpg_source(cls, lpg_source: Optional[Union[LpgSourceKind, str]]) -> LpgSourceKind:
        """Return the source, from its name too and :attr:`DEFAULT_LPG_SOURCE` for ``None``, or refuse what is no source.

        A parameters file, YAML or JSON, holds the name; code passes the member. Example: ``"PYLPG_SERVICE"`` and
        ``LpgSourceKind.PYLPG_SERVICE`` both give the member.

        Args:
            lpg_source: the source, its name or ``None``.

        Returns:
            LpgSourceKind: the source.

        Raises:
            LpgServiceSettingsError: if it is neither a member of :class:`~hisim.loadtypes.LpgSourceKind` nor a member's
                name; the message lists the names.
        """
        if lpg_source is None:
            return cls.DEFAULT_LPG_SOURCE
        if isinstance(lpg_source, str) and lpg_source in LpgSourceKind.__members__:
            return LpgSourceKind[lpg_source]
        if not isinstance(lpg_source, LpgSourceKind):
            raise LpgServiceSettingsError(f"lpg_source must be one of {[kind.name for kind in LpgSourceKind]}, not {lpg_source!r}.")
        return lpg_source

    @classmethod
    def validated_lpg_service_address(cls, address: Optional[str]) -> str:
        """Return the service's address, :attr:`DEFAULT_LPG_SERVICE_ADDRESS` for ``None``, or refuse an unusable one.

        Example: ``https://its11205.its.kfa-juelich.de/renoapi`` and ``unix:///run/renovisor/backend.sock`` pass;
        ``http://...`` would send the key unencrypted, ``https://key@host`` would write one into the parameters, and
        ``https://host:renoapi`` or an address with a blank would fail only when the first household is asked for.

        Args:
            address: the address, or ``None``.

        Returns:
            str: the address, unchanged.

        Raises:
            LpgServiceSettingsError: if it is neither ``https`` with a host nor ``unix`` with an absolute path, or holds a
                user, a port that is no number, a query, a fragment, a blank or a character outside ASCII. The message does
                not repeat the address, which may hold a secret.
        """
        if address is None:
            return cls.DEFAULT_LPG_SERVICE_ADDRESS
        is_usable = isinstance(address, str) and all("!" <= character <= "~" for character in address) and not set(address) & {"?", "#"}
        if is_usable:
            try:
                parts = urllib.parse.urlsplit(address)
                is_https = parts.scheme == "https" and bool(parts.hostname) and "@" not in parts.netloc and parts.port != 0
            except ValueError:  # a port that is no number, or brackets that hold no IPv6 address
                is_usable = False
            else:
                is_usable = is_https or (parts.scheme == "unix" and not parts.netloc and parts.path.startswith("/") and parts.path != "/")
        if not is_usable:
            raise LpgServiceSettingsError(
                "lpg_service_address must be https://host/prefix or unix:///path/of/the.sock, without a user, a query, a "
                "fragment or a blank. The service's key belongs in the environment variable RENOVISOR_LPG_KEY."
            )
        return address

    #: The length of the days a window is made of. A window is a whole number of these.
    SECONDS_PER_DAY: ClassVar[int] = SimulationDay.SECONDS_PER_DAY

    @property
    def timesteps_per_day(self) -> int:
        """The exact number of timesteps in each day of the run, which rule 5 of the window contract makes whole.

        Example: 96 at 900 s, 24 at 3600 s. The single-day chart finds the same number from
        ``seconds_per_timestep`` through :meth:`SimulationDay.timesteps_per_day`.

        Returns:
            The number of timesteps per day.
        """
        return SimulationDay.timesteps_per_day(self.seconds_per_timestep)

    @classmethod
    def validated_window(
        cls, start_date: datetime.datetime, end_date: datetime.datetime, seconds_per_timestep: int
    ) -> int:
        """Checks the run's window against the window contract and returns its number of timesteps.

        The window is the span from ``start_date`` (included) to ``end_date`` (excluded). It must:

        1. start at midnight, so that every day of the run begins at the start of a row of a carpet
           plot and at the start of a day of every profile;
        2. cover a whole number of days, at least one;
        3. lie within one calendar year: ``start_date`` and the start of the last timestep,
           ``end_date - seconds_per_timestep``, fall in the same year. The profiles a run reads are
           one year long, so a window across 31 December has no single source to read from;
        4. divide into whole timesteps: the duration is a multiple of ``seconds_per_timestep``;
        5. split every day into whole timesteps: ``seconds_per_timestep`` divides the 86 400 s of a day.
           Every day of the run then starts a timestep and has the same number of them
           (:attr:`timesteps_per_day`), which the single-day chart, the carpet and the weather's daily
           average outside temperature rely on. A step longer than a day is refused by this rule too.

        Example: 1 July 2021 to 8 July 2021 at 900 s passes and gives 672 timesteps; 1 July 2021
        06:00 to 8 July 2021 is refused (not midnight), as is 30 December 2021 to 2 January 2022
        (two years), one day at 7000 s (86 400 s is not a multiple of 7000 s), and two days at 16 h
        (three whole timesteps, but a day is one and a half of them). A full year,
        1 January 2021 to 1 January 2022, passes: its last timestep starts on 31 December 2021.

        Whether a profile source can serve the window's dates -- an 8760-row source and a leap year,
        say -- is not decided here, but by the component that owns the source. The contract fixes the
        window's shape, not that its dates are served: the weather and its readers deliver the window
        (hisim-midyear-windows-9g2.4), while the other profiles read a window that starts after 1 January from
        1 January until the later steps of the mid-year epic, as :meth:`one_week_july` explains.

        Args:
            start_date: The first moment of the run.
            end_date: The moment the run ends; the last timestep ends here.
            seconds_per_timestep: The length of one timestep, in seconds.

        Returns:
            The number of timesteps in the window.

        Raises:
            SimulationWindowError: If the window breaks any of the five rules, or if
                ``seconds_per_timestep`` is not a positive, finite real number (``inf``, ``nan`` and
                ``True`` are refused; a numpy integer or float is accepted).
        """
        # Any real number counts, numpy's included, as it did before the contract; a bool does not.
        if isinstance(seconds_per_timestep, bool) or not isinstance(seconds_per_timestep, (int, float, numbers.Real)):
            raise SimulationWindowError(
                f"seconds_per_timestep must be a positive number of seconds, not {seconds_per_timestep!r}."
            )
        if not (math.isfinite(seconds_per_timestep) and seconds_per_timestep > 0):
            raise SimulationWindowError(
                f"seconds_per_timestep must be a positive number of seconds, not {seconds_per_timestep}."
            )
        if start_date.time() != datetime.time(0, 0):
            raise SimulationWindowError(
                f"The simulation must start at midnight, but start_date is {start_date.isoformat()}."
            )
        duration = end_date - start_date
        one_day = datetime.timedelta(seconds=cls.SECONDS_PER_DAY)
        if duration < one_day or duration % one_day:
            raise SimulationWindowError(
                f"The simulation must cover a whole number of days, at least one, but {start_date.isoformat()} "
                f"to {end_date.isoformat()} is {duration}."
            )
        # timedelta takes no numpy scalar; float() is exact for every step length a run can have.
        timestep = datetime.timedelta(seconds=float(seconds_per_timestep))
        if duration % timestep:
            raise SimulationWindowError(
                f"The simulated duration of {duration} is not a whole number of {seconds_per_timestep} s "
                f"timesteps."
            )
        last_timestep_start = end_date - timestep
        if last_timestep_start.year != start_date.year:
            raise SimulationWindowError(
                f"The simulation must lie within one calendar year, but it starts in {start_date.year} and "
                f"its last timestep starts in {last_timestep_start.year} ({last_timestep_start.isoformat()}). "
                f"The profiles a run reads are one year long; split the run at 1 January."
            )
        if not SimulationDay.divides_a_day(seconds_per_timestep):
            raise SimulationWindowError(
                f"A step length of {seconds_per_timestep} s does not divide a day of {cls.SECONDS_PER_DAY} s, so "
                f"the days of the run are not whole numbers of timesteps. Every day must start a timestep: the "
                f"single-day plot, the carpet and the daily average outside temperature are taken per day. Use a "
                f"step length that divides {cls.SECONDS_PER_DAY} s, such as 60, 900 or 3600 s."
            )
        return duration // timestep

    #: The step length above which devices run part load, s, when the parameters name none. 600 s keeps every 60 s
    #: run, the reference, on whole steps, and lets a 900 s run, RenoVisor's resolution, run part load.
    PART_LOAD_ABOVE_SECONDS_DEFAULT: ClassVar[float] = 600.0

    @classmethod
    def validated_part_load_above_seconds(cls, part_load_above_seconds: Any) -> float:
        """Returns the part-load threshold in seconds as a float: the value given, or the default for ``None``.

        The default is :attr:`PART_LOAD_ABOVE_SECONDS_DEFAULT`. Example: ``None`` gives 600.0; ``900`` and ``900.0``
        both give 900.0, which keeps a 900 s run on whole steps. Returning a float for every number keeps one spelling
        of one threshold in keys and records.

        Args:
            part_load_above_seconds: The threshold handed to the constructor, s, or ``None``.

        Returns:
            The threshold in seconds, as a float.

        Raises:
            PartLoadThresholdError: If ``part_load_above_seconds`` is a ``bool``, not a number, not finite, or
                negative.
        """
        if part_load_above_seconds is None:
            return cls.PART_LOAD_ABOVE_SECONDS_DEFAULT
        if isinstance(part_load_above_seconds, bool) or not isinstance(part_load_above_seconds, (int, float)):
            raise PartLoadThresholdError(
                f"part_load_above_seconds must be a number of seconds, not {part_load_above_seconds!r} "
                f"({type(part_load_above_seconds).__name__})."
            )
        if not part_load_above_seconds >= 0 or part_load_above_seconds == float("inf"):
            raise PartLoadThresholdError(
                f"part_load_above_seconds must be a finite number >= 0, not {part_load_above_seconds}."
            )
        return float(part_load_above_seconds)

    def runs_part_load(self) -> bool:
        """Whether this run's steps are longer than the part-load threshold, so generators may run part load.

        Example: a 900 s run with the default 600 s threshold runs part load; a 60 s run never does, nor a 600 s
        run, since the rule applies strictly above the threshold.
        """
        return self.seconds_per_timestep > self.part_load_above_seconds

    def part_load_threshold_is_default(self) -> bool:
        """Whether the part-load threshold is the default, so keys, records and files omit it."""
        return self.part_load_above_seconds == self.PART_LOAD_ABOVE_SECONDS_DEFAULT

    #: The years a ``weather_year`` may name, inclusive.
    WEATHER_YEAR_RANGE: ClassVar[Tuple[int, int]] = (1900, 2100)

    @classmethod
    def validated_weather_year(cls, weather_year: Any) -> Optional[int]:
        """Returns ``weather_year`` unchanged when it is ``None`` or a year in range, else refuses it.

        Args:
            weather_year: The value handed to the constructor.

        Returns:
            The value itself.

        Raises:
            WeatherYearError: When the value is not an int, is a bool, or lies outside
                :attr:`WEATHER_YEAR_RANGE`.
        """
        if weather_year is None:
            return None
        first, last = cls.WEATHER_YEAR_RANGE
        if isinstance(weather_year, bool) or not isinstance(weather_year, int):
            raise WeatherYearError(
                f"weather_year must be an int from {first} to {last}, not {weather_year!r} "
                f"({type(weather_year).__name__})."
            )
        if not first <= weather_year <= last:
            raise WeatherYearError(f"weather_year must lie from {first} to {last}, not {weather_year}.")
        return weather_year

    @classmethod
    def validated_cache_dir_path(cls, cache_dir_path: Optional[str]) -> Optional[str]:
        """Return the default cache directory: the stated absolute path, or without one the checkout's ``.hisim-cache``.

        A relative path is refused, because it would name another directory for every working directory.

        Args:
            cache_dir_path: The value handed to the constructor.

        Returns:
            The absolute path, or ``None`` when none is stated and HiSim runs from no checkout.

        Raises:
            CacheDirectoriesError: When an explicit path is empty or relative.
        """
        if cache_dir_path is None:
            return CheckoutCache.directory()
        if not cache_dir_path or not os.path.isabs(cache_dir_path):
            raise CacheDirectoriesError(
                f"cache_dir_path {cache_dir_path!r} has to be a non-empty absolute path; a relative or empty "
                "path would depend on the working directory"
            )
        return cache_dir_path

    @classmethod
    def validated_cache_directories(cls, cache_directories: Optional[Sequence[str]]) -> List[str]:
        """Returns the cache directories as a list, refusing an entry that is not an absolute path.

        Example: ``"/data/cache"`` gives ``["/data/cache"]``, ``["/seed", "/volume"]`` gives the same
        two entries, ``None`` gives ``[]``. A single string is one directory: ``list()`` on it would
        split the path into one-letter directories, which is what a scalar in a
        ``*.simulation.yaml`` file would otherwise produce.

        Args:
            cache_directories: The value handed to the constructor: ``None``, one path, or a
                sequence of paths.

        Returns:
            The directories, in the given order.

        Raises:
            CacheDirectoriesError: When an entry is not an absolute path, the empty string included.
        """
        if cache_directories is None:
            return []
        if isinstance(cache_directories, str):
            directories = [cache_directories]
        else:
            directories = list(cache_directories)
        relative = [entry for entry in directories if not os.path.isabs(entry)]
        if relative:
            raise CacheDirectoriesError(
                f"cache_directories holds relative path(s) {relative!r}; every cache directory has to be "
                "absolute, so two workers agree on where the cache is whatever their working directory is"
            )
        return directories

    def require_lifecycle_costs(self) -> None:
        """Makes a failure of the lifecycle cost engine fail the run instead of being logged.

        A plain HiSim simulation treats the cost engine as an addition: when it fails, the error
        is logged and the legacy outputs are written as always. A caller whose answer *is* the
        money -- a RenoVisor calculation, whose frontend cannot show a result without it -- calls
        this before the run, and postprocessing then re-raises the engine's error as a
        `LifecycleCostEngineError` naming it (owner decision 2026-09-27, renovisorissues #66).
        """
        self.lifecycle_costs_required = True

    def set_economic_parameters(self, economic_parameters: Any) -> None:
        """Attaches EconomicParameters for the lifecycle cost engine (roadmap/cost_spec.md §3.2).

        The economy-wide assumptions of a run — country, price basis year, horizon, discount and
        escalation rates, subsidy catalog path — travel with the simulation parameters because
        that is the one object postprocessing already receives; the setter exists so a system
        setup does not have to know that they are carried as a plain attribute rather than a
        dataclass field (which is what keeps `*.simulation.json` round-trips byte-identical).

        Attaching nothing is valid: the engine then falls back to its documented defaults for the
        simulation's country. Typed as `Any` on purpose, so `hisim.simulationparameters` does not
        import the economics package.

        Args:
            economic_parameters: A `hisim.economics.EconomicParameters` instance.
        """
        self.economic_parameters = economic_parameters

    def set_economic_context(self, economic_context: Any) -> None:
        """Attaches an EconomicContext for the lifecycle cost engine (roadmap/cost_spec.md §4-§6).

        The counterpart to the parameters above: not the economy, but *this* decision situation —
        what already stands in the building, who applies for which subsidy, which non-simulated
        envelope measures belong to the package, how the building is tenanted, which scenarios to
        sweep. None of it is derivable from a physics simulation, so whoever defines the variant
        declares it once here and `hisim.economics.bridge` merges it into the simulation-derived
        inputs after the run.

        Without a context the run still produces lifecycle costs, but only greenfield ones — every
        device charged as a new purchase into an empty building. See
        `examples/economics/` for a fully worked attachment.

        Args:
            economic_context: A `hisim.economics.bridge.EconomicContext` instance.
        """
        self.economic_context = economic_context

    @classmethod
    def full_year(cls, year: int, seconds_per_timestep: int) -> SimulationParameters:
        """Generates a parameter set for a full year without any post processing, primarily for unit testing."""
        return cls(
            datetime.datetime(year, 1, 1),
            datetime.datetime(year + 1, 1, 1),
            seconds_per_timestep,
        )

    def enable_all_options(self) -> None:
        """Enables all the post processing options ."""
        self.post_processing_options.extend(PostProcessingOptions)

    def enable_plots_only(self) -> None:
        """Enables line and carpet plots."""
        self.post_processing_options.extend([
            PostProcessingOptions.PLOT_LINE,
            PostProcessingOptions.PLOT_CARPET,
            # PostProcessingOptions.PLOT_SANKEY,
            PostProcessingOptions.PLOT_SINGLE_DAYS,
            PostProcessingOptions.PLOT_MONTHLY_BAR_CHARTS,
            PostProcessingOptions.OPEN_DIRECTORY_IN_EXPLORER,
        ])

    @classmethod
    def full_year_all_options(cls, year: int, seconds_per_timestep: int) -> SimulationParameters:
        """Generates a parameter set for a full year with all the post processing, primarily for unit testing."""
        simulation_parameters = cls(
            datetime.datetime(year, 1, 1),
            datetime.datetime(year + 1, 1, 1),
            seconds_per_timestep,
        )
        simulation_parameters.enable_all_options()
        return simulation_parameters

    @classmethod
    def full_year_with_only_plots(cls, year: int, seconds_per_timestep: int) -> SimulationParameters:
        """Generates a parameter set for a full year with all the post processing, primarily for unit testing."""
        simulation_parameters = cls(
            datetime.datetime(year, 1, 1),
            datetime.datetime(year + 1, 1, 1),
            seconds_per_timestep,
        )
        simulation_parameters.enable_plots_only()
        return simulation_parameters

    @classmethod
    def january_only_with_all_options(cls, year: int, seconds_per_timestep: int) -> SimulationParameters:
        """Generates a parameter set for a single january, primarily for unit testing."""
        simulation_parameters = cls(
            datetime.datetime(year, 1, 1),
            datetime.datetime(year, 1, 31),
            seconds_per_timestep,
        )
        simulation_parameters.enable_all_options()
        return simulation_parameters

    @classmethod
    def january_only_with_only_plots(cls, year: int, seconds_per_timestep: int) -> SimulationParameters:
        """Generates a parameter set for a single january, primarily for unit testing."""
        simulation_parameters = cls(
            datetime.datetime(year, 1, 1),
            datetime.datetime(year, 1, 31),
            seconds_per_timestep,
        )
        simulation_parameters.enable_plots_only()
        return simulation_parameters

    @classmethod
    def three_months_only(cls, year: int, seconds_per_timestep: int) -> SimulationParameters:
        """Generates a parameter set for a three months, primarily for unit testing."""
        return cls(
            datetime.datetime(year, 3, 1),
            datetime.datetime(year, 5, 31),
            seconds_per_timestep,
        )

    @classmethod
    def three_months_with_plots_only(cls, year: int, seconds_per_timestep: int) -> SimulationParameters:
        """Generates a parameter set for a three months, primarily for unit testing."""
        simulation_parameters = cls(
            datetime.datetime(year, 6, 1),
            datetime.datetime(year, 8, 31),
            seconds_per_timestep,
        )
        simulation_parameters.enable_plots_only()
        return simulation_parameters

    @classmethod
    def _first_week_of(cls, year: int, month: int, seconds_per_timestep: int) -> SimulationParameters:
        """Builds the parameter set of the first seven days of one month.

        The one spelling of "a week starting on the first", shared by the January, the July and
        the October window so an off-by-one fixed in one cannot survive in the others.

        Args:
            year: Calendar year the week is taken from.
            month: The month whose first week is covered.
            seconds_per_timestep: Resolution of the simulation in seconds.

        Returns:
            Parameters covering the 1st to the 8th of that month.
        """
        return cls(
            datetime.datetime(year, month, 1),
            datetime.datetime(year, month, 8),
            seconds_per_timestep,
        )

    @classmethod
    def one_week_only(cls, year: int, seconds_per_timestep: int) -> SimulationParameters:
        """Generates a parameter set for a single week, primarily for unit testing."""
        return cls._first_week_of(year, 1, seconds_per_timestep)

    @classmethod
    def one_week_july(cls, year: int, seconds_per_timestep: int) -> SimulationParameters:
        """Generates a parameter set for the first week of July, the summer counterpart of ``one_week_only``.

        Every other week- and day-sized parameter set of this class starts on the first of January,
        which measures a cooling device, a solar-thermal collector or an air conditioner at its annual
        minimum, and a component that does nothing for the whole run proves nothing about itself. This
        week exercises the summer side; the golden gate's ``july_week`` pairs run it.

        Every profile reads July (``roadmap/midyear_start_epic.md``): the weather looks the run's start
        up in its series (``hisim/window_offset.py``), and with it the PV system, the building's solar
        gains and the solar-thermal collector read July; the LoadProfileGenerator occupancy and its cars
        read July from their profiles (``hisim/lpg/local_time.py``); the CHP controller's
        heating season counts the days of the year. The CSV loader reads July from a file with a time
        column and refuses a July run from a file without one (hisim-midyear-windows-9g2.14).

        Args:
            year: Calendar year the week is taken from.
            seconds_per_timestep: Resolution of the simulation in seconds.

        Returns:
            Parameters covering the 1st to the 8th of July of that year.
        """
        return cls._first_week_of(year, 7, seconds_per_timestep)

    @classmethod
    def one_week_october(cls, year: int, seconds_per_timestep: int) -> SimulationParameters:
        """Generates a parameter set for the first week of October, when the heating season comes and goes.

        In Aachen in 2021 the season is on for the first two days, off for two and on again for the rest, so the week
        exercises the switch between heating and no heating and the devices at part load. Neither the January nor the
        July week does. Every profile reads October, as :meth:`one_week_july` explains for July.

        Args:
            year: Calendar year the week is taken from.
            seconds_per_timestep: Resolution of the simulation in seconds.

        Returns:
            Parameters covering the 1st to the 8th of October of that year.
        """
        return cls._first_week_of(year, 10, seconds_per_timestep)

    @classmethod
    def one_week_with_only_plots(cls, year: int, seconds_per_timestep: int) -> SimulationParameters:
        """Generates a parameter set for a single week, primarily for unit testing."""
        simulation_parameters = cls(
            datetime.datetime(year, 1, 1),
            datetime.datetime(year, 1, 8),
            seconds_per_timestep,
        )

        simulation_parameters.enable_plots_only()
        return simulation_parameters

    @classmethod
    def one_day_only(cls, year: int, seconds_per_timestep: int = 60) -> SimulationParameters:
        """Generates a parameter set for a single day, primarily for unit testing."""
        return cls(
            datetime.datetime(year, 1, 1),
            datetime.datetime(year, 1, 2),
            seconds_per_timestep,
        )

    @classmethod
    def one_day_only_with_all_options(cls, year: int, seconds_per_timestep: int) -> SimulationParameters:
        """Generates a parameter set for a single day, primarily for unit testing."""
        simulation_parameters = cls(
            datetime.datetime(year, 1, 1),
            datetime.datetime(year, 1, 2),
            seconds_per_timestep,
        )
        simulation_parameters.enable_all_options()
        return simulation_parameters

    @classmethod
    def one_day_only_with_only_plots(cls, year: int, seconds_per_timestep: int) -> SimulationParameters:
        """Generates a parameter set for a single day, primarily for unit testing."""
        simulation_parameters = cls(
            datetime.datetime(year, 1, 1),
            datetime.datetime(year, 1, 2),
            seconds_per_timestep,
        )
        simulation_parameters.enable_plots_only()
        return simulation_parameters

    def get_unique_key(self) -> str:
        """Gets a unique key from a simulation parameter class.

        A part-load threshold other than the default is part of the key, spelled with ``:g`` (``900`` for 900 and
        900.0 alike). The occupancy's cache of the LoadProfileGenerator's minute profile does not append this
        key, because its entries serve every window, timestep and threshold of a year.
        """
        return "###".join(
            str(value) for value in (
                self.start_date,
                self.end_date,
                self.seconds_per_timestep,
                self.year,
                self.timesteps,
                self.country,
            )
        ) + ("" if self.weather_year is None else f"###weather={self.weather_year}") + (
            "" if self.part_load_threshold_is_default() else f"###part_load_above={self.part_load_above_seconds:g}"
        )

    def get_unique_key_as_list(self) -> List[str]:
        """Gets unique key from a simulation parameter class as list."""
        return [
            f"Start date: {self.start_date}",
            f"End date: {self.end_date}",
            f"Simulation year: {self.year}",
            f"Seconds per timestep: {self.seconds_per_timestep}",
            f"Total number of timesteps: {self.timesteps}",
            f"Country: {self.country}",
        ] + ([] if self.weather_year is None else [f"Weather year: {self.weather_year}"]) + (
            []
            if self.part_load_threshold_is_default()
            else [f"Part load above: {self.part_load_above_seconds:g} s per timestep"]
        )

    def cache_locations(self) -> "CacheLocations":
        """Return the ordered cache directories this calculation reads, and of which it writes the first writable one.

        Every cache reader and writer of a run goes through this, so a container that maps a
        read-only seed directory and a writable one in (hisim-renovisor-translator-epc.22) redirects the whole cache
        at once. The directories are, in this order of precedence: ``cache_directories`` when the
        parameters were given any (in code or a simulation file), else the list in the environment variable
        ``HISIM_CACHE_DIRECTORIES`` when it is set, else the single ``cache_dir_path``. It is ``.hisim-cache`` at the
        root of a checkout; an installed HiSim has no such default and refuses the run without a list
        (:meth:`hisim.caching.settings.CacheSettings.resolve_directories`). Reading the environment here
        also refuses the retired ``HISIM_CACHE_DIR`` and ``HISIM_CACHE_SHARED_DIR``.

        Returns:
            CacheLocations: the directories, which registers them with the running calculation's write guard.

        Raises:
            hisim.caching.settings.CacheSettingsError: When a retired variable is set, or a cache variable
                holds a value that cannot be used, or nothing names a cache directory.
        """
        settings = CacheSettings.from_environment()
        return CacheLocations(settings.resolve_directories(self.cache_directories, self.cache_dir_path))


class FigureFormat(str, enum.Enum):

    """Set Figure Formats."""

    PNG = ".png"
    JPG = ".jpg"
