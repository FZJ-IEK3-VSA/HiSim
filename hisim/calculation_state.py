"""The survey of process-wide in-memory state under ``hisim/``.

A reused container runs several HiSim calculations in one Python process. Everything a module keeps
outside an instance survives the calculation that filled it. This module lists that state, and
``tests/test_calculation_state.py`` compares the list with the code, so a new cache or global needs a
row here. The state of one calculation is bound and released by
:meth:`hisim.calculation_scope.CalculationScope.open` and :meth:`hisim.write_guard.WriteGuard.calculation`.

Every row says where the state is, what it holds, what its value is keyed by and its class:

* ``PURE`` -- read-only import-time tables, constants, or memos of pure functions of their arguments
  (same key gives the same value whatever ran before, deliberately kept warm). Note: pandas sets no
  global options in HiSim, and bslib keeps its state on the instance.
* ``PER_CALCULATION`` -- state belonging to one calculation (a result path, a logger target, a
  guard's context and redirects). Each item is scoped by ``try/finally`` inside
  :meth:`hisim.calculation_scope.CalculationScope.open` or
  :meth:`hisim.write_guard.WriteGuard.calculation`.
* ``LEAK`` -- state of one calculation that can change a later calculation's answer. Every leak
  carries the bead ID tracking its fix in ``tracked``.

Names found by the static scan are ``<dotted module>:<name>``, exactly as
``tests/test_calculation_state.py`` spells them. Rows whose name starts with ``library:`` describe
state in a third-party library that the AST scan cannot see.
"""

from dataclasses import dataclass
from enum import Enum
from typing import Optional, Tuple


class StateKind(Enum):
    """What a process-wide piece of state means for the next calculation in the same process."""

    PURE = "pure"
    PER_CALCULATION = "per_calculation"
    LEAK = "leak"


#: Marker for per-calculation state bound and restored by :meth:`hisim.calculation_scope.CalculationScope.open`.
SCOPED_BY_CALCULATION_SCOPE = "scoped_by:CalculationScope.open"

#: Marker for per-calculation state restored by ``try/finally`` in :meth:`hisim.write_guard.WriteGuard.calculation`.
SCOPED_BY_WRITE_GUARD = "scoped_by:WriteGuard.calculation"

#: The valid scoping mechanisms for ``PER_CALCULATION`` survey rows.
SCOPED_BY_MECHANISMS: Tuple[str, ...] = (
    SCOPED_BY_CALCULATION_SCOPE,
    SCOPED_BY_WRITE_GUARD,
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
        reset_name: The scoping mechanism that restores it (required iff ``PER_CALCULATION``).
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
            if self.reset_name not in SCOPED_BY_MECHANISMS:
                raise ValueError(
                    f"{self.name!r}: PER_CALCULATION row must name a scoping mechanism in SCOPED_BY_MECHANISMS"
                )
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
    # -- third-party library state ----------------------------------------------------------------
    SurveyEntry("library:matplotlib.rcParams", "the Agg backend and the path chunk size", "the value HiSim sets at import", StateKind.PURE),
    SurveyEntry("library:matplotlib.backend", "the selected plotting backend", "the value HiSim sets at import", StateKind.PURE),
    SurveyEntry("library:pvlib.temperature.TEMPERATURE_MODEL_PARAMETERS", "pvlib's read-only temperature-model tables", "the library's bundled data", StateKind.PURE),
    SurveyEntry("library:pvlib.pvsystem.retrieve_sam", "a module or inverter table read from a bundled CSV", "the database name or file path", StateKind.PURE),
    SurveyEntry("library:hplib.hplib.HeatPump.df", "hplib's parameter table on the heat pump instance", "the bundled CSV, read per instance", StateKind.PURE),
    # -- leaves -----------------------------------------------------------------------------------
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
        "hisim.log:Logger._active",
        "the running calculation's Logger in a context variable",
        "the running calculation",
        StateKind.PER_CALCULATION,
        reset_name=SCOPED_BY_CALCULATION_SCOPE,
    ),
    SurveyEntry(
        "hisim.log:Logger._ambient",
        "the logger outside every calculation; the next one takes over its level and waiting messages and resets it",
        "pre-scope caller outside CalculationScope",
        StateKind.PER_CALCULATION,
        reset_name=SCOPED_BY_CALCULATION_SCOPE,
    ),
    SurveyEntry("hisim.postprocessing.charts:mpl.rcParams['agg.path.chunksize']", "the path chunk size", "the import-time assignment", StateKind.PURE),
    SurveyEntry("hisim.postprocessingoptions:RETIRED_POST_PROCESSING_OPTIONS", "the reason why each deleted option is gone", "nothing, read-only", StateKind.PURE),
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
        "hisim.result_path_provider:ResultPathProvider._active",
        "the running calculation's ResultPathProvider in a context variable",
        "the running calculation",
        StateKind.PER_CALCULATION,
        reset_name=SCOPED_BY_CALCULATION_SCOPE,
    ),
    SurveyEntry(
        "hisim.result_path_provider:ResultPathProvider._ambient",
        "the provider outside every calculation; the next one takes over what a caller set up",
        "pre-scope caller outside CalculationScope",
        StateKind.PER_CALCULATION,
        reset_name=SCOPED_BY_CALCULATION_SCOPE,
    ),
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
