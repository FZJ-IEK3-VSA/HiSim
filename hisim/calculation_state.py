"""The survey of process-wide in-memory state and the one registry of per-calculation resets.

A reused container runs several HiSim calculations in one Python process. Everything a module keeps
outside an instance survives the calculation that filled it. This module holds the survey of that
state and the resets that clear the part of it belonging to one calculation. Each owner module
registers its own reset function here at import time; :func:`reset_per_calculation_state` is called
once, at the start of :meth:`hisim.calculation_scope.CalculationScope.open`, so no module reaches
into another module's state and no reset point is added on a second entry point.

The registry lives in the ``leaves`` group of the module graph, below the calculation scope, because
every group may import ``leaves`` but the scope's own group (``infrastructure``) may not import
components, postprocessing, economics or the RenoVisor translator.

Every row says where the state is, what it holds, what its value is keyed by and its class:

* ``PURE`` -- read-only import-time tables, constants, or memos of pure functions of their arguments
  (same key gives the same value whatever ran before, deliberately kept warm). Note: pandas sets no
  global options in HiSim, and bslib keeps its state on the instance.
* ``PER_CALCULATION`` -- state belonging to one calculation (a result path, a logger target, a
  warn-once flag, a guard's context and redirects, a counter). Each item is either cleared by a
  registered reset in :data:`RESET_NAMES` at the start of a top-level calculation or scoped by
  ``try/finally`` inside :meth:`hisim.write_guard.WriteGuard.calculation`.
* ``LEAK`` -- state of one calculation that can change a later calculation's answer. Every leak
  carries the bead ID tracking its fix in ``tracked``.

Names found by the static scan are ``<dotted module>:<name>``, exactly as
``tests/test_calculation_state.py`` spells them. Rows whose name starts with ``library:`` describe
state in a third-party library that the AST scan cannot see.

The logger's reset is registered here rather than in :mod:`hisim.log` so ``hisim.log`` stays
untouched and import-minimal inside the solar-gains producer's hashed import closure.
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


#: The two remaining legacy per-calculation globals cleared by registered resets at the start of a
#: top-level scope, in deterministic call order (tracked for retirement to natural object lifetimes
#: in bead ``hisim-retire-global-logger-and-path-provider-9d4e``).
LOGGER_RESET = "hisim.log:logger"
PROVIDER_RESET = "hisim.result_path_provider:SingletonMeta._instances"

#: Marker for per-calculation state restored by ``try/finally`` in :meth:`hisim.write_guard.WriteGuard.calculation`
#: rather than by :func:`reset_per_calculation_state`.
SCOPED_BY_WRITE_GUARD = "scoped_by:WriteGuard.calculation"

#: The ordered tuple of survey names whose owner registers a start-of-calculation reset.
RESET_NAMES: Tuple[str, ...] = (
    LOGGER_RESET,
    PROVIDER_RESET,
)

#: Bead tracking the process-wide legacy cost-table leak in ``PlaceholderCountryFactors.register``.
PLACEHOLDER_FACTORS_LEAK_BEAD = "hisim-placeholder-country-factors-leak-6f2b"


@dataclass(frozen=True)
class SurveyEntry:
    """One row of the survey of process-wide state.

    Args:
        name: Where the state is, as ``<dotted module>:<name>`` for scanned names or ``library:...``.
        holds: What the state contains.
        keyed_by: What part of the calculation decides its value.
        kind: Whether it is pure/read-only, per-calculation state, or a tracked leak.
        reset_name: The registered reset or scoping mechanism that restores it (required iff ``PER_CALCULATION``).
        tracked: The bead ID tracking the fix (required iff ``LEAK``).
    """

    name: str
    holds: str
    keyed_by: str
    kind: StateKind
    reset_name: Optional[str] = None
    tracked: Optional[str] = None

    def __post_init__(self) -> None:
        """Enforce row invariants between ``kind``, ``reset_name``, and ``tracked``."""
        if self.kind is StateKind.PER_CALCULATION:
            if self.reset_name not in (*RESET_NAMES, SCOPED_BY_WRITE_GUARD):
                raise ValueError(f"{self.name!r}: PER_CALCULATION row must name a reset in RESET_NAMES or SCOPED_BY_WRITE_GUARD")
            if self.tracked is not None:
                raise ValueError(f"{self.name!r}: PER_CALCULATION row must not set tracked")
        elif self.kind is StateKind.LEAK:
            if not self.tracked or not self.tracked.startswith("hisim-"):
                raise ValueError(f"{self.name!r}: LEAK row must carry a tracking bead id")
            if self.reset_name is not None:
                raise ValueError(f"{self.name!r}: LEAK row must not set reset_name")
        else:
            if self.reset_name is not None or self.tracked is not None:
                raise ValueError(f"{self.name!r}: PURE row must leave reset_name and tracked unset")


#: Every process-wide piece of mutable state under ``hisim/``, with its class. Adding or removing a
#: module-level cache, memoized function, lazy class attribute, global statement or library setting
#: without updating this table fails ``tests/test_calculation_state.py``.
SURVEY: Tuple[SurveyEntry, ...] = (
    # -- the registry itself and third-party library state ----------------------------------------
    SurveyEntry("hisim.calculation_state:_resets", "the registered reset functions", "the survey name of their owner", StateKind.PURE),
    SurveyEntry("library:matplotlib.rcParams", "the Agg backend and the path chunk size", "the value HiSim sets at import", StateKind.PURE),
    SurveyEntry("library:matplotlib.backend", "the selected plotting backend", "the value HiSim sets at import", StateKind.PURE),
    SurveyEntry("library:pvlib.temperature.TEMPERATURE_MODEL_PARAMETERS", "pvlib's read-only temperature-model tables", "the library's bundled data", StateKind.PURE),
    SurveyEntry("library:pvlib.pvsystem.retrieve_sam", "a module or inverter table read from a bundled CSV", "the database name or file path", StateKind.PURE),
    SurveyEntry("library:hplib.hplib.HeatPump.df", "hplib's parameter table on the heat pump instance", "the bundled CSV, read per instance", StateKind.PURE),
    # -- leaves -----------------------------------------------------------------------------------
    SurveyEntry("hisim.building_sizer_utils.interface_configs.kpi_config:KPIConfig._KPI_TO_FIELD", "the KPI-to-config-field table", "the enum members", StateKind.PURE),
    SurveyEntry("hisim.config.sizing:AutoSize._instance", "the singleton AUTO sentinel", "nothing, the sentinel has no state", StateKind.PURE),
    SurveyEntry("hisim.economics.report_plots:matplotlib.use()", "the headless Agg backend", "the import-time call", StateKind.PURE),
    SurveyEntry("hisim.energy_port:EnergyPort.HEAT_RELEASED_INTO_THE_HEATED_ZONE", "one shared energy-port value object", "nothing", StateKind.PURE),
    SurveyEntry("hisim.hisim_commit:HiSimCommit._git_at", "the checkout's commit per repository root", "the root path", StateKind.PURE),
    SurveyEntry(
        "hisim.hisim_main:warnings.filterwarnings()",
        "warning suppression set only by the standalone CLI entry point main_cli()",
        "CLI invocation (not called by worker entry points)",
        StateKind.PURE,
    ),
    SurveyEntry(
        "hisim.log:logger",
        "the logger's path, level, buffers and setup flag",
        "the running calculation's result directory and logging level",
        StateKind.PER_CALCULATION,
        reset_name=LOGGER_RESET,
    ),
    SurveyEntry("hisim.postprocessing.charts:mpl.rcParams['agg.path.chunksize']", "the path chunk size", "the import-time assignment", StateKind.PURE),
    SurveyEntry("hisim.project_code_overview_generator:BUILT_IN_ATTRIBUTES", "the attribute names of the code overview", "nothing", StateKind.PURE),
    SurveyEntry("hisim.units:UnitType._types_registered", "the unit types registered at import", "the unit symbol", StateKind.PURE),
    SurveyEntry("hisim.utils:HISIMPATH", "the paths of the shipped input files", "nothing, read-only after import", StateKind.PURE),
    SurveyEntry("hisim.utils:_load_smart_appliances_file", "the parsed smart-appliances JSON", "nothing, a bundled file", StateKind.PURE),
    # -- infrastructure: result paths, write guard, caches ----------------------------------------
    SurveyEntry("hisim.caching:_MODULE_PER_NAME", "the lazy facade's submodule names", "the exported name", StateKind.PURE),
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
        reset_name=PROVIDER_RESET,
    ),
    SurveyEntry("hisim.result_path_provider:SingletonMeta._lock", "the lock guarding the singleton's first creation", "nothing", StateKind.PURE),
    SurveyEntry(
        "hisim.write_guard:WriteGuard._active",
        "the running calculation's guard in a context variable",
        "the running calculation",
        StateKind.PER_CALCULATION,
        reset_name=SCOPED_BY_WRITE_GUARD,
    ),
    SurveyEntry("hisim.write_guard:WriteGuard._hook_installed", "whether the audit hook was installed", "nothing, a once flag", StateKind.PURE),
    SurveyEntry("hisim.write_guard:WriteGuard._inside_hook", "the hook's re-entrancy marker per thread", "the thread", StateKind.PURE),
    SurveyEntry("hisim.write_guard:WriteGuard._install_lock", "the lock guarding the hook's first installation", "nothing", StateKind.PURE),
    SurveyEntry(
        "hisim.write_guard:os.environ[cls.MATPLOTLIB_VARIABLE]",
        "matplotlib's config directory for the calculation",
        "the guard's registry",
        StateKind.PER_CALCULATION,
        reset_name=SCOPED_BY_WRITE_GUARD,
    ),
    SurveyEntry(
        "hisim.write_guard:sys.dont_write_bytecode",
        "bytecode writing disabled for the calculation",
        "the guard's registry",
        StateKind.PER_CALCULATION,
        reset_name=SCOPED_BY_WRITE_GUARD,
    ),
    SurveyEntry(
        "hisim.write_guard:tempfile.tempdir",
        "the temporary directory for the calculation",
        "the guard's registry",
        StateKind.PER_CALCULATION,
        reset_name=SCOPED_BY_WRITE_GUARD,
    ),
    # -- components -------------------------------------------------------------------------------
    SurveyEntry("hisim.components.building:_MODULE_PER_NAME", "the lazy facade's submodule names", "the exported name", StateKind.PURE),
    SurveyEntry(
        "hisim.components.building.information:BuildingInformation._housing_reference_dataframe",
        "the parsed TABULA housing CSV with its corrections",
        "nothing, two bundled read-only files",
        StateKind.PURE,
    ),
    SurveyEntry(
        "hisim.components.building.tabula_corrections:TabulaCorrections.shipped",
        "the corrections of the TABULA table",
        "nothing, a bundled read-only file",
        StateKind.PURE,
    ),
    SurveyEntry(
        "hisim.components.building.information:BuildingInformation._national_mean_door_u_values",
        "mean door U-values per country and variant",
        "the (country, variant) pair",
        StateKind.PURE,
    ),
    SurveyEntry(
        "hisim.components.building.window:_plane_of_array_global_irradiance_in_watt_per_m2",
        "global plane-of-array irradiance on a window; moved off the instance method so no Window instances are retained",
        "all nine weather, geometry and albedo arguments",
        StateKind.PURE,
    ),
    SurveyEntry(
        "hisim.components.configuration:PlaceholderCountryFactors.register()",
        "import-time registration of the IE placeholder rows in both legacy cost tables",
        "the country registered at import",
        StateKind.PURE,
    ),
    SurveyEntry(
        "hisim.components.configuration:capex_techno_economic_parameters",
        "the legacy capex/emission table mutated by runtime PlaceholderCountryFactors.register calls",
        "the (country, year) pair",
        StateKind.LEAK,
        tracked=PLACEHOLDER_FACTORS_LEAK_BEAD,
    ),
    SurveyEntry(
        "hisim.components.configuration:PlaceholderCountryFactors.REGISTERED",
        "the countries registered as placeholders, mutated by runtime register calls",
        "the registered country",
        StateKind.LEAK,
        tracked=PLACEHOLDER_FACTORS_LEAK_BEAD,
    ),
    SurveyEntry(
        "hisim.components.configuration:opex_techno_economic_parameters",
        "the legacy opex/emission table mutated by runtime PlaceholderCountryFactors.register calls",
        "the (country, year) pair",
        StateKind.LEAK,
        tracked=PLACEHOLDER_FACTORS_LEAK_BEAD,
    ),
    SurveyEntry("hisim.components.generic_pv_system:_MODULE_PER_NAME", "the lazy facade's submodule names", "the exported name", StateKind.PURE),
    SurveyEntry("hisim.components.generic_pv_system.calculation:DATABASE_FILE_KEYS", "pvlib database keys per enum member", "the enum member", StateKind.PURE),
    SurveyEntry("hisim.lpg.workspace:PylpgWorkspace._release", "the pylpg release read from its source", "nothing, fixed for the process", StateKind.PURE),
    SurveyEntry("hisim.components.simple_heat_source:SimpleHeatSourceConfig.from_dict", "the legacy-field alias reader", "nothing", StateKind.PURE),
    SurveyEntry("hisim.components.simple_heat_source:_LEGACY_CONFIG_FIELD_ALIASES", "the legacy config-field aliases", "the legacy field name", StateKind.PURE),
    SurveyEntry("hisim.components.weather:_MODULE_PER_NAME", "the lazy facade's submodule names", "the exported name", StateKind.PURE),
    SurveyEntry(
        "hisim.components.weather.calculation:_declared_years",
        "the years declared in a weather file",
        "path, mtime_ns, size, year column and skipped lines",
        StateKind.PURE,
    ),
    # -- economics --------------------------------------------------------------------------------
    SurveyEntry("hisim.economics.carriers:_REVENUE_SUBJECT_BY_CARRIER", "the revenue subject per energy carrier", "the carrier", StateKind.PURE),
    SurveyEntry("hisim.economics.reporting.summary:_ASSUMPTION_VALUE_FORMATS", "the display format per assumption kind", "the assumption kind", StateKind.PURE),
    SurveyEntry("hisim.economics.uncertainty:UncertainValue.ZERO", "the shared exact-zero band", "nothing", StateKind.PURE),
    # -- energy system ----------------------------------------------------------------------------
    SurveyEntry("hisim.energy_system.assemblies.testing.isolation:SIMULATION_PARAMETERS", "the isolation harness's fixed parameters", "nothing", StateKind.PURE),
    SurveyEntry("hisim.energy_system.names:NameRules._ADMITTED_EXPANDED_NAMES", "the admitted expanded component names", "the name", StateKind.PURE),
    # -- RenoVisor translator ---------------------------------------------------------------------
    SurveyEntry("hisim.renovisor.apply:MeasureRegistry.BY_ID", "the measure-application functions by measure id", "the measure id", StateKind.PURE),
    SurveyEntry(
        "hisim.renovisor.base_models:_BASE_MODELS",
        "the loaded base energy-system files, one entry per path",
        "path, mtime_ns and size",
        StateKind.PURE,
    ),
    SurveyEntry("hisim.renovisor.capabilities:ProbeSet._BUILT", "the built probe set and field plan", "the built artifact's key", StateKind.PURE),
    SurveyEntry(
        "hisim.renovisor.contract:ContractFiles._CACHED",
        "the parsed vendored contract files, one entry per file name",
        "filename, path, mtime_ns and size",
        StateKind.PURE,
    ),
    SurveyEntry("hisim.renovisor.contract:ContractFiles._PINNED", "the parsed PINNED.yaml", "path, mtime_ns and size", StateKind.PURE),
    SurveyEntry("hisim.renovisor.asset_age:UnknownAge._database", "the shipped immutable cost database", "nothing, a bundled database", StateKind.PURE),
    SurveyEntry("hisim.renovisor.envelope_cost_overlay:EnvelopeCostOverlay.shipped", "the shipped envelope cost overlay", "nothing, a bundled file", StateKind.PURE),
    SurveyEntry("hisim.renovisor.insulation_price:InsulationPriceGrowth.shipped", "the shipped price growth table", "nothing, a bundled file", StateKind.PURE),
    SurveyEntry(
        "hisim.renovisor.layers:SimulatedEnvelope._INFORMATION",
        "the computed building information per building configuration, bounded to 256 entries",
        "the type-tagged frozen configuration mapping and design temperature",
        StateKind.PURE,
    ),
    SurveyEntry(
        "hisim.renovisor.layers:SimulatedEnvelope._INFORMATION_LOCK",
        "the lock guarding SimulatedEnvelope._INFORMATION reads, writes, and FIFO eviction",
        "nothing",
        StateKind.PURE,
    ),
    SurveyEntry(
        "hisim.renovisor.request:InventorySchema.validator",
        "the JSON-schema validator of the home inventory",
        "nothing, the resolved vendored schema",
        StateKind.PURE,
    ),
    SurveyEntry("hisim.renovisor.request:MaterialTable.rows", "the rows of the vendored materials.yaml", "nothing, the vendored file", StateKind.PURE),
    SurveyEntry(
        "hisim.renovisor.request:SchemaProblems.validator_class",
        "the JSON-schema validator class for calculation requests",
        "nothing, the vendored schema",
        StateKind.PURE,
    ),
    SurveyEntry("hisim.renovisor.tabula:ArchetypeEnvelope._cached", "one archetype envelope", "code, floor area and door area", StateKind.PURE),
    SurveyEntry(
        "hisim.renovisor.tabula:TabulaIndex.bands",
        "the TABULA age bands",
        "country and typology, from the processed table and tabula_corrections.yaml",
        StateKind.PURE,
    ),
    SurveyEntry(
        "hisim.renovisor.tabula:TabulaIndex.codes",
        "the generic-example codes",
        "nothing, the processed table and tabula_corrections.yaml",
        StateKind.PURE,
    ),
    SurveyEntry(
        "hisim.renovisor.tabula:TabulaIndex.rows_by_code",
        "the processed TABULA rows with their corrections",
        "the code, from the processed table and tabula_corrections.yaml",
        StateKind.PURE,
    ),
    SurveyEntry(
        "hisim.renovisor.translate:BatteryCapacityLaw._daily_kilowatt_hours",
        "the CHR01 profile's mean daily electricity",
        "nothing, a bundled profile",
        StateKind.PURE,
    ),
    SurveyEntry("hisim.renovisor.translate:_REPLACING_MEASURES", "the house paths a replacing measure writes", "the measure id", StateKind.PURE),
    SurveyEntry("hisim.renovisor.translate_editor:default_assembly_resolver", "the parsed assembly files", "nothing, bundled files", StateKind.PURE),
    SurveyEntry("hisim.renovisor.variants:TabulaMeasures.entries", "the refurbishment-variant mapping", "the TABULA code", StateKind.PURE),
    SurveyEntry(
        "hisim.renovisor.whitelist:Whitelist._LOADED",
        "the parsed not_implemented_yet.yaml entries, one entry per path",
        "path, mtime_ns and size",
        StateKind.PURE,
    ),
)

_resets: Dict[str, Callable[[], None]] = {}


def register_per_calculation_reset(name: str, reset: Callable[[], None]) -> None:
    """Register the reset function of one surveyed per-calculation state, at its owner's import.

    Args:
        name: The survey row's name; it must appear in both :data:`RESET_NAMES` and :data:`SURVEY`.
        reset: The owner's reset function, called at the start of every top-level calculation.

    Raises:
        ValueError: If the name is not in :data:`RESET_NAMES` / :data:`SURVEY`, or a different
            function already holds that name.
    """
    if name not in RESET_NAMES or not any(entry.name == name and entry.reset_name == name for entry in SURVEY):
        raise ValueError(
            f"{name!r} is not a registered per-calculation reset of the module-state survey; "
            "add it to both RESET_NAMES and SURVEY in hisim/calculation_state.py"
        )
    previous = _resets.get(name)
    if previous is not None and previous is not reset:
        raise ValueError(f"the reset of {name!r} is already registered by another function")
    _resets[name] = reset


def reset_per_calculation_state() -> None:
    """Call every registered reset once, in :data:`RESET_NAMES` order, at the start of one calculation."""
    for name in RESET_NAMES:
        reset = _resets.get(name)
        if reset is not None:
            reset()


def registered_resets() -> Tuple[str, ...]:
    """Return the names whose reset is currently registered, in :data:`RESET_NAMES` order."""
    return tuple(name for name in RESET_NAMES if name in _resets)


def _reset_logger_if_used() -> None:
    """Reset the process-wide logger only when an earlier calculation already set it up.

    Preserves a caller-configured logging level and messages buffered before
    :meth:`~hisim.calculation_scope.CalculationScope.open` ran.
    """
    if not log.logger.before_result_dir_created:
        log.logger.reset()


register_per_calculation_reset(LOGGER_RESET, _reset_logger_if_used)
