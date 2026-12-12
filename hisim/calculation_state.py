"""The survey of process-wide in-memory state and the one registry of per-calculation resets.

A reused container runs several HiSim calculations in one Python process. Everything a module keeps
outside an instance survives the calculation that filled it. This module holds the survey of that
state and the resets that clear the part of it belonging to one calculation. Each owner module
registers its own reset function here at import time; :meth:`reset_per_calculation_state` is called
once, at the start of :meth:`hisim.calculation_scope.CalculationScope.open`, so no module reaches
into another module's state and no reset point is added on a second entry point.

The registry lives in the ``leaves`` group of the module graph, below the calculation scope, because
every group may import ``leaves`` but the scope's own group (``infrastructure``) may not import
components, postprocessing, economics or the RenoVisor translator. A registry in the scope's module
would therefore be unreachable from the very modules that own most of the state.

Every row says where the state is, what it holds, what its value is keyed by and its class:

* ``PURE`` -- a memo of a pure function of its arguments. The same key gives the same value whatever
  ran before, so the memo is deliberately kept warm.
* ``PER_CALCULATION`` -- state belonging to one calculation (a result path, a logger target, a
  warn-once flag, a guard's context). It is reset once at the start of every calculation.
* ``LEAK`` -- state of one calculation that can change a later calculation's answer. A leak is
  fixed in the code or tracked by a bead; ``tests/renovisor/test_calculation_order.py`` names the
  outstanding one.

Names found by the static scan are ``<dotted module>:<name>``, exactly as
``tests/test_calculation_state.py`` spells them. Rows whose name starts with ``library:`` describe
state in an interpreter or third-party library, which the AST scan cannot see; rows describing a
group of related attributes name the object that owns them.

The logger's reset is registered here rather than in :mod:`hisim.log`: the solar-gains cache
producer hashes the import closure of :mod:`hisim.components.building.window`, which includes
``hisim.log`` but must stay small. The logger still owns its reset; this module only records it.

A module registers its reset when it is imported, which is necessarily before it can fill any state.
A module that no calculation has imported yet has no state to reset, and a module imported during a
calculation was empty at that calculation's start; from the next calculation on its reset is known.
"""

from dataclasses import dataclass
from enum import Enum
from typing import Callable, Dict, Optional, Tuple

from hisim import log


class StateKind(Enum):
    """What a process-wide piece of state means for the next calculation in the same process."""

    PURE = "pure"
    PER_CALCULATION = "per_calculation"
    LEAK = "leak"


@dataclass(frozen=True)
class SurveyEntry:
    """One row of the survey of process-wide state.

    Args:
        name: Where the state is, as ``<dotted module>:<name>`` for scanned names.
        holds: What the state contains.
        keyed_by: What part of the calculation decides its value.
        kind: Whether it is a pure memo, per-calculation state or a leak.
        reset_name: The registered reset that clears it, for a per-calculation row.
    """

    name: str
    holds: str
    keyed_by: str
    kind: StateKind
    reset_name: Optional[str] = None


#: The survey names of the six per-calculation resets, one per owner module.
LOGGER_RESET = "hisim.log:logger"
PROVIDER_RESET = "hisim.result_path_provider:SingletonMeta._instances"
GUARD_RESET = "hisim.write_guard:WriteGuard._active"
UTILS_RESET = "hisim.utils:InstanceCounterMeta.ids"
COST_WARNINGS_RESET = "hisim.economics.evaluator:_PriceBasisYearWarnings.WARNED"
LPG_WARNINGS_RESET = "hisim.components.pylpg_workspace:PylpgWorkspace._reported_preinstallation_problems"

#: Every process-wide piece of mutable state under ``hisim/``, with its class. Adding a module-level
#: cache, a memoized function, a class-level lazy cache, a global statement or a library setting
#: without adding its row here fails ``tests/test_calculation_state.py``.
SURVEY: Tuple[SurveyEntry, ...] = (
    # -- the registry itself, and the interpreter's and libraries' process-wide settings -----------
    SurveyEntry("hisim.calculation_state:_resets", "the registered reset functions", "the survey name of their owner", StateKind.PURE),
    SurveyEntry("library:matplotlib.rcParams", "the Agg backend and the path chunk size", "the value HiSim sets at import", StateKind.PURE),
    SurveyEntry("library:matplotlib.backend", "the selected plotting backend", "the value HiSim sets at import", StateKind.PURE),
    SurveyEntry("library:pandas.options", "no global option: HiSim sets none", "nothing", StateKind.PURE),
    SurveyEntry("library:pvlib.temperature.TEMPERATURE_MODEL_PARAMETERS", "pvlib's read-only temperature-model tables", "the library's bundled data", StateKind.PURE),
    SurveyEntry("library:pvlib.pvsystem.retrieve_sam", "a module or inverter table read from a bundled CSV", "the database name or file path", StateKind.PURE),
    SurveyEntry("library:hplib.hplib.HeatPump.df", "hplib's parameter table on the heat pump instance", "the bundled CSV, read per instance", StateKind.PURE),
    SurveyEntry("library:bslib", "none: the battery model keeps its state on the instance", "nothing", StateKind.PURE),
    SurveyEntry(
        "library:os.environ[MPLCONFIGDIR]",
        "matplotlib's config directory for the running calculation",
        "the guard's registry",
        StateKind.PER_CALCULATION,
        GUARD_RESET,
    ),
    SurveyEntry("library:tempfile.tempdir", "the temporary directory for the running calculation", "the guard's registry", StateKind.PER_CALCULATION, GUARD_RESET),
    SurveyEntry("library:sys.dont_write_bytecode", "whether the running calculation may write bytecode", "the guard's registry", StateKind.PER_CALCULATION, GUARD_RESET),
    SurveyEntry("library:hisim.caching.disk_entries", "content-keyed cache entries in declared cache directories", "the cache key of the producer", StateKind.PURE),
    # -- leaves ----------------------------------------------------------------------------------
    SurveyEntry("hisim.building_sizer_utils.interface_configs.kpi_config:KPIConfig._KPI_TO_FIELD", "the KPI-to-config-field table", "the enum members", StateKind.PURE),
    SurveyEntry(
        "hisim.component:Component.ENERGY_PORTS_EXEMPT_BECAUSE",
        "a class constant naming why a class declares no energy ports",
        "the component class",
        StateKind.PURE,
    ),
    SurveyEntry("hisim.config.sizing:_AutoSize._instance", "the singleton AUTO sentinel", "nothing, the sentinel has no state", StateKind.PURE),
    SurveyEntry("hisim.config.sizing:cls._instance", "the write that memoizes that sentinel", "nothing", StateKind.PURE),
    SurveyEntry("hisim.economics.report_plots:matplotlib.use()", "the headless backend", "the import-time call", StateKind.PURE),
    SurveyEntry("hisim.energy_port:EnergyPort.HEAT_RELEASED_INTO_THE_HEATED_ZONE", "one shared energy-port value object", "nothing", StateKind.PURE),
    SurveyEntry("hisim.hisim_commit:HiSimCommit._git_at", "the checkout's commit per repository root", "the root path", StateKind.PURE),
    SurveyEntry(
        "hisim.log:logger",
        "the logger's path, level, buffers and setup flag",
        "the running calculation's result directory",
        StateKind.PER_CALCULATION,
        LOGGER_RESET,
    ),
    SurveyEntry("hisim.postprocessing.charts:mpl.rcParams['agg.path.chunksize']", "the path chunk size", "the import-time assignment", StateKind.PURE),
    SurveyEntry("hisim.project_code_overview_generator:BUILT_IN_ATTRIBUTES", "the attribute names of the code overview", "nothing", StateKind.PURE),
    SurveyEntry("hisim.units:UnitType._types_registered", "the unit types registered at import", "the unit symbol", StateKind.PURE),
    SurveyEntry("hisim.utils:HISIMPATH", "the paths of the shipped input files", "nothing, read-only after import", StateKind.PURE),
    SurveyEntry(
        "hisim.utils:InstanceCounterMeta.ids",
        "the next instance id of Quantity objects",
        "nothing, a monotonic counter",
        StateKind.PER_CALCULATION,
        UTILS_RESET,
    ),
    SurveyEntry("hisim.utils:cls.ids", "the write that restarts that counter for a calculation", "nothing", StateKind.PURE),
    SurveyEntry("hisim.utils:_load_smart_appliances_file", "the parsed smart-appliances JSON", "nothing, a bundled file", StateKind.PURE),
    # -- infrastructure: result paths, write guard, caches ------------------------------------------
    SurveyEntry(
        "hisim.caching.keys:Fingerprints._THIRD_PARTY_PINS",
        "the third-party versions per import closure",
        "the tuple of third-party top-level names",
        StateKind.PURE,
    ),
    SurveyEntry("hisim.caching.keys:_installed_distributions", "installed distributions by import name", "nothing, fixed for the process", StateKind.PURE),
    SurveyEntry("hisim.result_path_provider:DEFAULT_SORTING_OPTION_FOR_MODE", "the directory layout per run mode", "the run mode", StateKind.PURE),
    SurveyEntry("hisim.result_path_provider:OPTIONAL_CONFIGURE_ARGS_FOR_MODE", "the optional configure arguments per run mode", "the run mode", StateKind.PURE),
    SurveyEntry("hisim.result_path_provider:REQUIRED_CONFIGURE_ARGS_FOR_MODE", "the required configure arguments per run mode", "the run mode", StateKind.PURE),
    SurveyEntry(
        "hisim.result_path_provider:SingletonMeta._instances",
        "the provider instance with the claimed result directory",
        "the singleton class",
        StateKind.PER_CALCULATION,
        PROVIDER_RESET,
    ),
    SurveyEntry("hisim.result_path_provider:SingletonMeta._lock", "the lock guarding the singleton's first creation", "nothing", StateKind.PURE),
    SurveyEntry(
        "hisim.write_guard:WriteGuard._active",
        "the running calculation's guard in a context variable",
        "the running calculation",
        StateKind.PER_CALCULATION,
        GUARD_RESET,
    ),
    SurveyEntry("hisim.write_guard:WriteGuard._hook_installed", "whether the audit hook was installed", "nothing, a once flag", StateKind.PURE),
    SurveyEntry("hisim.write_guard:WriteGuard._inside_hook", "the hook's re-entrancy marker per thread", "the thread", StateKind.PURE),
    SurveyEntry("hisim.write_guard:WriteGuard._install_lock", "the lock guarding the hook's first installation", "nothing", StateKind.PURE),
    SurveyEntry("hisim.write_guard:cls._hook_installed", "the write that sets that once flag", "nothing", StateKind.PURE),
    SurveyEntry(
        "hisim.write_guard:os.environ[cls.MATPLOTLIB_VARIABLE]",
        "matplotlib's config directory for the calculation",
        "the guard's registry",
        StateKind.PER_CALCULATION,
        GUARD_RESET,
    ),
    SurveyEntry(
        "hisim.write_guard:sys.dont_write_bytecode",
        "bytecode writing disabled for the calculation",
        "the guard's registry",
        StateKind.PER_CALCULATION,
        GUARD_RESET,
    ),
    SurveyEntry("hisim.write_guard:tempfile.tempdir", "the temporary directory for the calculation", "the guard's registry", StateKind.PER_CALCULATION, GUARD_RESET),
    SurveyEntry("hisim.write_guard:_Targets.BY_EVENT", "the audit events and their path arguments", "the event name", StateKind.PURE),
    # -- components ------------------------------------------------------------------------------
    SurveyEntry(
        "hisim.components.building.information:BuildingInformation._housing_reference_dataframe",
        "the parsed TABULA housing CSV",
        "nothing, a bundled read-only file",
        StateKind.PURE,
    ),
    SurveyEntry(
        "hisim.components.building.information:BuildingInformation._national_mean_door_u_values",
        "mean door U-values per country and variant",
        "the (country, variant) pair",
        StateKind.PURE,
    ),
    SurveyEntry("hisim.components.building.information:cls._housing_reference_dataframe", "the write that fills that frame", "nothing", StateKind.PURE),
    SurveyEntry("hisim.components.building.information:cls._national_mean_door_u_values", "the write that fills those means", "nothing", StateKind.PURE),
    SurveyEntry(
        "hisim.components.building.window:_plane_of_array_global_irradiance_in_watt_per_m2",
        "the irradiance on a window plane; the former method memo was a LEAK keyed by the Window object's identity, which a later calculation could reuse",
        "all nine weather and geometry arguments plus albedo",
        StateKind.PURE,
    ),
    SurveyEntry(
        "hisim.components.building.window:Window.warning_message_already_shown",
        "whether this window logged its missing-azimuth warning",
        "nothing, an instance flag",
        StateKind.PURE,
    ),
    SurveyEntry(
        "hisim.components.configuration:PlaceholderCountryFactors.register()",
        "the IE placeholder rows in both legacy cost tables",
        "the country registered at import",
        StateKind.PURE,
    ),
    SurveyEntry(
        "hisim.components.configuration:capex_techno_economic_parameters",
        "the legacy capex/emission table per country and year",
        "the (country, year) pair",
        StateKind.LEAK,
    ),
    SurveyEntry("hisim.components.configuration:cls.REGISTERED", "the countries registered as placeholders", "the registered country", StateKind.LEAK),
    SurveyEntry(
        "hisim.components.configuration:opex_techno_economic_parameters",
        "the legacy opex/emission table per country and year",
        "the (country, year) pair",
        StateKind.LEAK,
    ),
    SurveyEntry("hisim.components.generic_chp:L1CHPController.__module__", "the class's public dotted name", "nothing", StateKind.PURE),
    SurveyEntry("hisim.components.generic_chp:SimpleCHP.__module__", "the class's public dotted name", "nothing", StateKind.PURE),
    SurveyEntry("hisim.components.generic_district_heating:DistrictHeatingConfig.FUEL_DENSITY_IN_KG_PER_M3", "an unset class constant", "nothing", StateKind.PURE),
    SurveyEntry("hisim.components.generic_district_heating:DistrictHeatingConfig.HEATING_VALUE_IN_KWH_PER_LITER", "an unset class constant", "nothing", StateKind.PURE),
    SurveyEntry("hisim.components.generic_pv_system:PVSystem.__module__", "the class's public dotted name", "nothing", StateKind.PURE),
    SurveyEntry("hisim.components.generic_pv_system.calculation:DATABASE_FILE_KEYS", "pvlib database keys per enum member", "the enum member", StateKind.PURE),
    SurveyEntry("hisim.components.pylpg_workspace:PylpgWorkspace._release", "the pylpg release read from its source", "nothing, fixed for the process", StateKind.PURE),
    SurveyEntry(
        "hisim.components.pylpg_workspace:PylpgWorkspace._reported_preinstallation_problems",
        "the preinstallation problems already logged",
        "the problem text",
        StateKind.PER_CALCULATION,
        LPG_WARNINGS_RESET,
    ),
    SurveyEntry("hisim.components.pylpg_workspace:cls._release", "the write that memoizes that release", "nothing", StateKind.PURE),
    SurveyEntry("hisim.components.simple_heat_source:SimpleHeatSourceConfig.from_dict", "the legacy-field alias reader", "nothing", StateKind.PURE),
    SurveyEntry("hisim.components.simple_heat_source:_LEGACY_CONFIG_FIELD_ALIASES", "the legacy config-field aliases", "the legacy field name", StateKind.PURE),
    SurveyEntry("hisim.components.weather:_MODULE_PER_NAME", "the lazy facade's submodule names", "the exported name", StateKind.PURE),
    SurveyEntry(
        "hisim.components.weather.calculation:_declared_years",
        "the years declared in a weather file",
        "path, mtime_ns, size, year column and skipped lines",
        StateKind.PURE,
    ),
    SurveyEntry("hisim.components.weather.weather:Weather.__module__", "the class's public dotted name", "nothing", StateKind.PURE),
    # -- economics --------------------------------------------------------------------------------
    SurveyEntry("hisim.economics.carriers:_REVENUE_SUBJECT_BY_CARRIER", "the revenue subject per energy carrier", "the carrier", StateKind.PURE),
    SurveyEntry(
        "hisim.economics.evaluator:_PriceBasisYearWarnings.WARNED",
        "the price-basis-year warnings already logged",
        "country, anchor kind, anchor year and earliest year",
        StateKind.PER_CALCULATION,
        COST_WARNINGS_RESET,
    ),
    SurveyEntry("hisim.economics.reporting.summary:_ASSUMPTION_VALUE_FORMATS", "the display format per assumption kind", "the assumption kind", StateKind.PURE),
    SurveyEntry("hisim.economics.staged_document:CostGroups.assert_total()", "an import-time invariant check, no state", "nothing", StateKind.PURE),
    SurveyEntry("hisim.economics.uncertainty:UncertainValue.ZERO", "the shared exact-zero band", "nothing", StateKind.PURE),
    # -- energy system ----------------------------------------------------------------------------
    SurveyEntry("hisim.energy_system.assemblies.testing.isolation:SIMULATION_PARAMETERS", "the isolation harness's fixed parameters", "nothing", StateKind.PURE),
    SurveyEntry("hisim.energy_system.names:NameRules._ADMITTED_EXPANDED_NAMES", "the admitted expanded component names", "the name", StateKind.PURE),
    # -- RenoVisor translator ---------------------------------------------------------------------
    SurveyEntry("hisim.renovisor.apply:MeasureRegistry.BY_ID", "the measure-application functions by measure id", "the measure id", StateKind.PURE),
    SurveyEntry("hisim.renovisor.capabilities:ProbeSet._BUILT", "the built probe set and field plan", "the built artifact's key", StateKind.PURE),
    SurveyEntry("hisim.renovisor.contract:ContractFiles._PINNED", "the parsed PINNED.yaml", "path, mtime_ns and size", StateKind.PURE),
    SurveyEntry("hisim.renovisor.economics:UnknownAge._database", "the shipped immutable cost database", "nothing, a bundled database", StateKind.PURE),
    SurveyEntry("hisim.renovisor.economics:cls._database", "the write that loads that database", "nothing", StateKind.PURE),
    SurveyEntry(
        "hisim.renovisor.request:InventorySchema.validator",
        "the JSON-schema validator of the home inventory",
        "nothing, the resolved vendored schema",
        StateKind.PURE,
    ),
    SurveyEntry("hisim.renovisor.request:MaterialTable.rows", "the rows of the vendored materials.yaml", "nothing, the vendored file", StateKind.PURE),
    SurveyEntry("hisim.renovisor.tabula:ArchetypeEnvelope._cached", "one archetype envelope", "code, floor area and door area", StateKind.PURE),
    SurveyEntry("hisim.renovisor.tabula:TabulaIndex.bands", "the TABULA age bands", "country and typology", StateKind.PURE),
    SurveyEntry("hisim.renovisor.tabula:TabulaIndex.codes", "the generic-example codes", "nothing, the processed table", StateKind.PURE),
    SurveyEntry("hisim.renovisor.tabula:TabulaIndex.rows_by_code", "the processed TABULA rows", "the code", StateKind.PURE),
    SurveyEntry(
        "hisim.renovisor.translate:BatteryCapacityLaw._daily_kilowatt_hours",
        "the CHR01 profile's mean daily electricity",
        "nothing, a bundled profile",
        StateKind.PURE,
    ),
    SurveyEntry("hisim.renovisor.translate:_REPLACING_MEASURES", "the house paths a replacing measure writes", "the measure id", StateKind.PURE),
    SurveyEntry("hisim.renovisor.translate:cls._daily_kilowatt_hours", "the write that memoizes that profile", "nothing", StateKind.PURE),
    SurveyEntry("hisim.renovisor.variants:TabulaMeasures.entries", "the refurbishment-variant mapping", "the TABULA code", StateKind.PURE),
)

#: The names of the survey rows that register a reset of their own. A calculation calls every one
#: of them through :func:`reset_per_calculation_state`.
RESET_NAMES: Tuple[str, ...] = (LOGGER_RESET, PROVIDER_RESET, GUARD_RESET, UTILS_RESET, COST_WARNINGS_RESET, LPG_WARNINGS_RESET)

_resets: Dict[str, Callable[[], None]] = {}


def register_per_calculation_reset(name: str, reset: Callable[[], None]) -> None:
    """Register the reset function of one surveyed per-calculation state, at its owner's import.

    Args:
        name: The survey row's name; it has to name a per-calculation reset's own state.
        reset: The owner's reset function, called at the start of every calculation.

    Raises:
        ValueError: If the name is not a reset of the survey, or a different function already
            holds that name.
    """
    if name not in RESET_NAMES or not any(entry.name == name and entry.reset_name == name for entry in SURVEY):
        raise ValueError(f"{name!r} is not a per-calculation reset of the module-state survey; add its row to SURVEY")
    previous = _resets.get(name)
    if previous is not None and previous is not reset:
        raise ValueError(f"the reset of {name!r} is already registered by another function")
    _resets[name] = reset


def reset_per_calculation_state() -> None:
    """Call every registered reset once, at the start of one calculation."""
    for name in sorted(_resets):
        _resets[name]()


def registered_resets() -> Tuple[str, ...]:
    """Return the names whose reset is registered, in call order."""
    return tuple(sorted(_resets))


register_per_calculation_reset(LOGGER_RESET, log.reset_for_calculation)
