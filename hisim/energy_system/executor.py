"""Running an energy-system file: the lifecycle from a path on disk to a finished simulation.

This is the module that puts the whole package together. Reading a file, running the setup rules
of the ``LOAD`` stage on the declared file, expanding its imports and then its groups, running the
``LOAD`` rules again on the expanded file, binding its entries to their classes, building and
sizing every configuration, constructing the components and planning their connections, running the
setup rules of the built file, connecting the components and finally running the simulation are
separate stages with separate failure modes, each owned by its own module. What lives here is the
order they run in, the small number of decisions that only make sense once the whole sequence is in
view, and the two entry points a caller reaches for.

The order is not arbitrary. The structural rules (``hisim/energy_system/rules/document.py``) run first on
the file as declared, so a disabled group or an unselected option cannot hide an invalid entry that
only fails when someone switches the variant. Imports are then expanded before groups, and both
before the ``LOAD`` rules run again on the expanded document, so that a switched-off component's
class never has to be imported and the off rule cannot leak into a later stage while imported
members are checked as well. For a schema-4 file the expansion of imports runs the assembly rules
of the setup rules and may import component classes to resolve a member's configuration, facts and
ports, so the expanded structural pass does not run before every class is imported in that case;
the declared pass and ``load_energy_system`` check the file as read without expanding imports.
Sizing completes before the first component exists, so that a contradiction is reported with
nothing built. And the connections are checked only after construction, because a component's ports
come into being inside its constructor.

One thing belongs to this module alone. The **simulation parameters** — the period, the
resolution, the post-processing to run — live in their own file, because the same energy system
is run over different periods and mixing the two would force a copy of the system per run; both
the JSON spelling the existing setups use and the YAML spelling new files prefer are accepted.
A file carrying a ``metadata`` block is refused on a plain run by the structural rule ``EF-09``, which
reads whether the run declared itself a re-run.
"""

from __future__ import annotations

import datetime
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import yaml

from hisim import log, simulator as sim
from hisim.calculation_progress import ProgressCallback
from hisim.calculation_scope import CalculationScope
from hisim.contracts.tariffs import TariffResolver
from hisim.energy_system.assemblies.expansion import expand_imports
from hisim.energy_system.assemblies.record import ImportRecord
from hisim.energy_system.assemblies.resolver import AssemblyResolver
from hisim.energy_system.audit import build_audit, write_audit
from hisim.energy_system.bindings import ClassBindings
from hisim.energy_system.building_record import BUILDING_RECORD_FILENAME, building_record_text
from hisim.energy_system.classes import validate_classes
from hisim.energy_system.comments import AnnotatedEmitter, write_record
from hisim.energy_system.configure import ConfigurationOutcome, ConfiguredSystem, configure_energy_system
from hisim.energy_system.document import RawDocument
from hisim.energy_system.errors import EnergySystemCatalogueError, EnergySystemErrorId, EnergySystemFormatError, EnergySystemRuleError
from hisim.energy_system.groups import ExpansionRecord, expand_groups
from hisim.energy_system.loader import EnergySystemReader
from hisim.energy_system.model import EnergySystemFile
from hisim.energy_system.parameters_format import ParameterFileWriter, ParameterNormalisation
from hisim.energy_system.path_resolver import PathResolver
from hisim.energy_system.record import realize, verify_rerun
from hisim.energy_system.rules import ALL_RULES
from hisim.energy_system.rules.subjects import BoundDocument, BuiltDocument, ConfiguredDocument, LoadedDocument
from hisim.energy_system.rules.wiring import UnconsumedSource
from hisim.energy_system.source_lines import LineIndex
from hisim.energy_system.wiring import WiredSystem, wire_energy_system
from hisim.postprocessingoptions import PostProcessingOptions, RemovedPostProcessingOptions
from hisim.preparation.store import PreparedSeriesStore
from hisim.setup_rules.hooks import RuleHooks
from hisim.setup_rules.registry import SetupRuleRegistry
from hisim.setup_rules.rule import RuleStage, SetupRuleViolation
from hisim.simulationparameters import (
    CacheDirectoriesError,
    ComponentTraceSettings,
    ComponentTraceSettingsError,
    LpgServiceSettingsError,
    PartLoadThresholdError,
    SimulationParameters,
    SimulationWindowError,
    WeatherYearError,
)


class SimulationParametersReader:
    """Reads the run's period, resolution and post-processing from its own file.

    An energy-system file says what the household *is*; this file says what to *do* with it. The
    two are separate on purpose, so the same system can be run over a day and over a year without
    a second copy of it, and so a change of resolution never touches a line describing a boiler.

    Both spellings are read. New files are YAML like everything else in this format; the JSON
    files of ``energy_systems/parameters/`` are read as well. The two carry exactly the same keys — YAML
    is a superset of JSON — so one parser handles both once the text is loaded.
    """

    #: Suffixes read as YAML. JSON is loaded through the same parser, which accepts it, but the
    #: distinction is kept so an unknown suffix can be named in the message.
    YAML_SUFFIXES: Tuple[str, ...] = (".yaml", ".yml")

    #: Suffix of the parameter files in ``energy_systems/parameters/``.
    JSON_SUFFIX: str = ".json"

    #: Keys holding a date, which arrive as ISO strings and are handed over as datetimes.
    DATE_KEYS: Tuple[str, ...] = ("start_date", "end_date")

    #: Key holding the post-processing options, which arrive as member names.
    OPTIONS_KEY: str = "post_processing_options"

    #: Key holding the call recorder's settings, which arrive as a mapping (:class:`ComponentTraceSettings`).
    COMPONENT_TRACE_KEY: str = "component_trace"

    @classmethod
    def read(cls, path: Path) -> SimulationParameters:
        """Reads one simulation-parameters file into the object every component is handed.

        Args:
            path: Path of the ``*.simulation.yaml`` or ``*.simulation.json`` file.

        Returns:
            The parameters of the run.

        Raises:
            EnergySystemFormatError: ``EF-00`` for an unreadable suffix, ``EF-07`` if the file is
                not a mapping or a value cannot be interpreted.
        """
        suffix = path.suffix.lower()
        if suffix not in cls.YAML_SUFFIXES + (cls.JSON_SUFFIX,):
            raise EnergySystemFormatError(
                EnergySystemErrorId.UNSUPPORTED_FORMAT,
                str(path),
                f"'{suffix or path.name}' is not a simulation-parameters format.",
                alternatives=list(cls.YAML_SUFFIXES + (cls.JSON_SUFFIX,)),
                alternatives_label="suffixes",
            )
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(loaded, Mapping):
            raise EnergySystemFormatError(
                EnergySystemErrorId.MALFORMED_BLOCK,
                str(path),
                "a simulation-parameters file is a mapping of parameter names to values.",
            )
        return cls.build(dict(loaded), str(path))

    @classmethod
    def build(cls, values: Dict[str, Any], location: str) -> SimulationParameters:
        """Turns the raw parameter mapping into the parameters object.

        Two kinds of value need interpreting: the dates, which are written as ISO strings, and
        the post-processing options, which are written as member names so that a file says
        ``PLOT_LINE`` rather than an integer nobody can read back.

        Args:
            values: The mapping the file holds.
            location: Path of the file, used in the message.

        Returns:
            The parameters of the run.

        Raises:
            EnergySystemFormatError: ``EF-07`` if a date or an option cannot be interpreted, if
                ``PLOT_SANKEY`` or ``WRITE_KPIS_TO_JSON`` comes without ``COMPUTE_KPIS``, if a key is not a parameter at all, if the window breaks the window contract
                (:meth:`SimulationParameters.validated_window`), if ``weather_year`` is not a year in
                range, if ``part_load_above_seconds`` is not a step length, if a cache directory is not an absolute
                path, if ``component_trace`` is not a valid :class:`ComponentTraceSettings` mapping, or if
                ``lpg_source`` or ``lpg_service_address`` is unusable.
        """
        prepared = dict(values)
        for key in cls.DATE_KEYS:
            if isinstance(prepared.get(key), str):
                prepared[key] = datetime.datetime.fromisoformat(prepared[key])
        prepared[cls.OPTIONS_KEY] = cls._options(prepared.get(cls.OPTIONS_KEY) or [], location)
        cls.refuse_kpi_files_without_kpis(prepared[cls.OPTIONS_KEY], location)
        try:
            if prepared.get(cls.COMPONENT_TRACE_KEY) is not None:
                prepared[cls.COMPONENT_TRACE_KEY] = ComponentTraceSettings.from_mapping(prepared[cls.COMPONENT_TRACE_KEY])
            return SimulationParameters(**prepared)
        except (
            TypeError, SimulationWindowError, WeatherYearError, PartLoadThresholdError, CacheDirectoriesError, ComponentTraceSettingsError,
            LpgServiceSettingsError,
        ) as error:
            raise EnergySystemFormatError(
                EnergySystemErrorId.MALFORMED_BLOCK,
                location,
                f"the simulation parameters could not be built: {error}",
            ) from error

    @staticmethod
    def refuse_kpi_files_without_kpis(options: List[PostProcessingOptions], location: str) -> None:
        """Refuses ``PLOT_SANKEY`` or ``WRITE_KPIS_TO_JSON`` without ``COMPUTE_KPIS``: both write the run's KPIs.

        ``PLOT_SANKEY`` draws the matplotlib Sankey figure, whose metrics (self-consumption, coefficients of
        performance) are the KPIs of the run, and ``WRITE_KPIS_TO_JSON`` writes them to ``all_kpis.json``. Refused
        here, the mistake costs no simulation: the post-processing would find it only after the run.

        Args:
            options: The decoded post-processing options.
            location: Path of the file, used in the message.

        Raises:
            EnergySystemFormatError: ``EF-07`` if either option is set and ``COMPUTE_KPIS`` is not.
        """
        if PostProcessingOptions.COMPUTE_KPIS in options:
            return
        for option in (PostProcessingOptions.PLOT_SANKEY, PostProcessingOptions.WRITE_KPIS_TO_JSON):
            if option in options:
                raise EnergySystemFormatError(
                    EnergySystemErrorId.MALFORMED_BLOCK,
                    location,
                    f"{option.name} writes the run's KPIs, so it requires COMPUTE_KPIS; add COMPUTE_KPIS or drop {option.name}.",
                )

    @classmethod
    def _options(cls, written: Any, location: str) -> List[PostProcessingOptions]:
        """Decodes the post-processing options from their member names.

        Args:
            written: The list of names the file holds.
            location: Path of the file, used in the message.

        Returns:
            The options in the written order.

        Raises:
            EnergySystemFormatError: ``EF-07`` if a name belongs to no option, or to one that was removed.
        """
        decoded: List[PostProcessingOptions] = []
        for name in written:
            option = getattr(PostProcessingOptions, str(name), None)
            if str(name) in RemovedPostProcessingOptions.ADVICE:
                raise EnergySystemFormatError(
                    EnergySystemErrorId.MALFORMED_BLOCK,
                    location,
                    f"the post-processing option '{name}' was removed: {RemovedPostProcessingOptions.ADVICE[str(name)]}.",
                    offending_value=str(name),
                )
            if not isinstance(option, PostProcessingOptions):
                raise EnergySystemFormatError(
                    EnergySystemErrorId.MALFORMED_BLOCK,
                    location,
                    f"'{name}' is not a post-processing option.",
                    alternatives=[entry.name for entry in PostProcessingOptions],
                    alternatives_label="options",
                    offending_value=str(name),
                )
            decoded.append(option)
        return decoded


@dataclass(frozen=True)
class BuiltEnergySystem:
    """Everything one run of an energy-system file produced short of the simulation itself.

    Held together rather than returned piecemeal because a run record is written from all of it
    at once: the file as it was after group expansion, the record of what the off rule removed,
    the resolved configurations with the sizing report that says where every number came from,
    the components and the connections that were made, and the warnings the run should print.

    The simulator is the object a caller runs; everything else is what a caller writes down.
    The three trailing fields exist only for that writing: the two file names a record's metadata
    states, the resolver that turns local paths back into portable references, and whether the
    caller declared this to be the re-execution of a record, which is what turns the reproduction
    guarantee from a claim into a check.
    """

    model: EnergySystemFile
    expansion: ExpansionRecord
    bindings: ClassBindings
    configured: ConfiguredSystem
    wired: WiredSystem
    simulator: sim.Simulator
    warnings: Tuple[str, ...]
    source_energy_system: str = ""
    source_simulation_parameters: str = ""
    path_resolver: Optional[PathResolver] = None
    rerun: bool = False
    imports: ImportRecord = field(default_factory=ImportRecord)

    def bound_document(self) -> BoundDocument:
        """Return the subject the binding rules of a file read: the expanded file and its entries bound to their classes."""
        return BoundDocument(model=self.model, bindings=self.bindings, file=self.source_energy_system or None, source_map=self.imports.source_map)

    def configured_document(self) -> ConfiguredDocument:
        """Return the subject the binding rules of the configured file and the sizing rules read: the configurations and their sizing."""
        return ConfiguredDocument(
            model=self.model,
            outcome=ConfigurationOutcome.of_configured(self.configured),
            file=self.source_energy_system or None,
            source_map=self.imports.source_map,
        )

    def built_document(self) -> BuiltDocument:
        """Return the subject the build rules of a file read: the expanded file, its wired components, the path resolver and the file."""
        return BuiltDocument(
            model=self.model,
            wired=self.wired,
            path_resolver=self.path_resolver,
            file=self.source_energy_system or None,
            source_map=self.imports.source_map,
        )


class EnergySystemExecutor:
    """Runs the stages of the lifecycle in order and hands back everything they produced.

    One executor serves one run of one file. The stages are separate methods so that a caller
    wanting less than a full run — a tool inspecting what a file would build, a test checking
    that configurations size correctly — can stop where it likes, and :meth:`build` is the whole
    sequence for the callers that want all of it.

    Nothing here decides anything a stage could decide for itself. The judgement that genuinely
    belongs to the sequence is the registration of the components with the simulator, which
    needs both the file's order and the simulator's own bookkeeping; whether the caller asked for
    a re-run is handed to the structural rules, which refuse a record run as an authored file.
    """

    #: Whether the simulator should apply its own automatic default connections when a component
    #: is registered. It must not: in this format every connection is an item of the file, and
    #: letting the older mechanism run as well would add wires the file does not declare.
    CONNECT_AUTOMATICALLY: bool = False

    def __init__(
        self,
        model: EnergySystemFile,
        simulation_parameters: SimulationParameters,
        *,
        path_resolver: Optional[PathResolver] = None,
        source_directory: str = "",
        source_filename: str = "",
        source_energy_system: str = "",
        source_simulation_parameters: str = "",
        rerun: bool = False,
        assembly_resolver: Optional[AssemblyResolver] = None,
        source_lines: Optional[LineIndex] = None,
        document: Optional[Mapping[str, Any]] = None,
        tariff_resolver: Optional[TariffResolver] = None,
    ) -> None:
        """Prepares an executor for one loaded energy system.

        Args:
            model: The energy system as read from its file, before group expansion.
            simulation_parameters: Parameters of the run, handed to every component.
            path_resolver: The registry expanding ``${var}`` path references; the default
                registry for this machine when omitted.
            source_directory: Directory reported to the simulator as the run's location.
            source_filename: File name reported to the simulator as the run's name.
            source_energy_system: Path of the energy-system file, as a run record names it.
            source_simulation_parameters: Path of the parameters file, likewise.
            rerun: Whether the caller declared this to be the re-execution of a record, which
                is what makes the reproduction guarantee checkable.
            assembly_resolver: Finds the assemblies the file imports; this machine's search path
                (``energy_systems/assemblies/``, then ``HISIM_ASSEMBLY_PATH``) when omitted.
            source_lines: The file's line index, which the source maps of its imports cite.
            document: The top-level mapping the reader built the model from, which the structural rules may point
                into; ``None`` when the caller holds none.
            tariff_resolver: Optional resolver injected by the driver/CLI/RenoVisor layer so
                tariff-consuming components receive resolved contracts without ``hisim.energy_system``
                or ``hisim.components`` importing ``hisim.economics``.
        """
        self.model = model
        self.simulation_parameters = simulation_parameters
        self.path_resolver = path_resolver
        self.source_directory = source_directory
        self.source_filename = source_filename
        self.source_energy_system = source_energy_system
        self.source_simulation_parameters = source_simulation_parameters
        self.rerun = rerun
        self.assembly_resolver = assembly_resolver
        self.source_lines = source_lines
        self.document = document
        self.tariff_resolver = tariff_resolver
        #: The calculation's prepared series. It is created with the executor, before anything is prepared or sized;
        #: the preparation phase fills it and the sizing reads it (``configure_energy_system``), and the simulator gets
        #: it, so the run has this one store from its preparation to its last step.
        self.prepared_series = PreparedSeriesStore()

    def build(self) -> BuiltEnergySystem:
        """Runs every stage from the loaded file to a registered simulator, then the build rules of the file, then connects it.

        The components are connected (:meth:`WiredSystem.apply`) only once the build rules found nothing, so a file
        the rules refuse leaves no half-wired simulator behind. A refusal of a component that could not be
        constructed is raised ``from`` the exception its constructor raised.

        Returns:
            The built system, its simulator ready for the run.

        Raises:
            EnergySystemError: For any condition of the error catalogue or any setup-rule refusal
                of the ``LOAD`` or ``BUILD`` stage; the file is rejected at the earliest stage that
                can decide it, and nothing is constructed before the sizing of the whole system has
                succeeded.
        """
        built = self.construct()
        with EnergySystemRuleError.wrapping_violations(built.wired.construction_cause()):
            SetupRuleRegistry.from_catalogue(ALL_RULES).run(RuleStage.BUILD, built.built_document(), built.model.setup_kind)
        self.connect(built)
        return built

    @classmethod
    def connect(cls, built: BuiltEnergySystem) -> None:
        """Connects the planned wires and registers every component with the simulator, in file order.

        Called once the build rules found nothing in the file: the wires are applied first, as the wiring
        stage always did, and then the components are added, which reads their outputs and so never sees a
        component the rules refuse. The simulator's automatic default connection is switched off
        (:attr:`CONNECT_AUTOMATICALLY`), because every connection this format makes is an item of the file and
        has already been made.

        Args:
            built: The constructed system, its simulator still empty.
        """
        built.wired.apply(built.model.name)
        for _name, component in built.wired.components:
            built.simulator.add_component(component, connect_automatically=cls.CONNECT_AUTOMATICALLY)

    def construct(self) -> BuiltEnergySystem:
        """Runs every stage from the loaded file to a registered simulator, without the build rules of the built file.

        It runs the ``LOAD`` rules on the declared document, the assembly rules during import
        expansion, the ``LOAD`` rules again on the expanded document, the binding rules of the
        class-bound document and the binding and sizing rules of the configured document. :meth:`build` is this followed by the build rules of the
        ``BuiltDocument`` and the connection of the planned wires; ``hisim setup-rules check`` calls
        it to run the rules itself, so that it can report every fault instead of stopping at the
        first stage that refuses. The wires are planned, not connected: what the wiring could not do
        is recorded in the wired system for the rules to refuse.

        Returns:
            The built system, its components not yet connected and its simulator still empty (:meth:`connect`).

        Raises:
            EnergySystemError: For any condition of the error catalogue or any setup-rule refusal
                of the ``LOAD`` or ``BUILD`` stage.
        """
        self._run_load_rules(self.declared_document())
        expanded, expansion, imports = self.expand()
        self._run_load_rules(self.loaded_document(expanded, imports))
        file = self.source_energy_system or None
        try:
            bindings = validate_classes(expanded, file=file, source_map=imports.source_map)
            configured = configure_energy_system(
                expanded,
                bindings=bindings,
                path_resolver=self.path_resolver,
                file=file,
                source_map=imports.source_map,
                simulation_parameters=self.simulation_parameters,
                prepared_series=self.prepared_series,
            )
            wired = wire_energy_system(
                expanded,
                configured,
                self.simulation_parameters,
                # The rules check every consuming output, those the selection lands at a meter among them. A re-run of
                # a record expands nothing and lands nothing; its record states every output to check.
                consuming=imports.consuming or ImportRecord.consuming_of(self.model.metadata),
                selection=imports.selection if imports.selection else None,
                tariff_resolver=self.tariff_resolver,
            )
            expanded = self.with_selected_feeds(expanded, wired)
        except EnergySystemCatalogueError as error:
            # A refusal of a component the expansion of imports produced names where it came from; the setup rules
            # name it in each fault of theirs.
            if not isinstance(error, SetupRuleViolation):
                imports.source_map.annotate(error)
            raise
        simulator = self.register(expanded, expansion)
        # The run record keeps the facts and the components nothing reads as warnings; the sizing rule EF-4K and the
        # wiring rule EF-34 log them.
        warnings = configured.warnings + UnconsumedSource.lines(wired)
        return BuiltEnergySystem(
            model=expanded,
            expansion=expansion,
            bindings=bindings,
            configured=configured,
            wired=wired,
            simulator=simulator,
            warnings=warnings,
            source_energy_system=self.source_energy_system,
            source_simulation_parameters=self.source_simulation_parameters,
            path_resolver=self.path_resolver,
            rerun=self.rerun,
            imports=imports,
        )

    def _run_load_rules(self, document: LoadedDocument) -> None:
        """Run the ``LOAD`` setup rules on one document, guaranteeing every refusal is an :class:`EnergySystemError`."""
        with EnergySystemRuleError.wrapping_violations():
            SetupRuleRegistry.from_catalogue(ALL_RULES).run(RuleStage.LOAD, document, self.model.setup_kind)

    def expand(self) -> Tuple[EnergySystemFile, ExpansionRecord, ImportRecord]:
        """Expands the file's imports, then its groups and variants: the file the run builds.

        The expansion of imports calls the assembly rules of the ``BUILD`` stage on the assemblies
        it found and on what it could not select, bind or order. Expanding a schema-4 file's
        imports may import component classes to resolve a member's configuration, facts and ports;
        expanding a schema-3 file imports no class.

        Returns:
            The expanded file, what the expansion of the groups resolved and what the expansion of the imports did.

        Raises:
            EnergySystemError: For a condition of the error catalogue the expansion meets, every fault the assembly
                rules find in the imports at once as ``EnergySystemImportsError``.
        """
        imported, imports = expand_imports(self.model, self.assembly_resolver, lines=self.source_lines, file=self.source_energy_system or None)
        expanded, expansion = expand_groups(imported)
        return expanded, expansion, imports

    def declared_document(self) -> LoadedDocument:
        """Returns the subject of the first ``LOAD`` pass in a run: the file as read, before any expansion.

        The structural rules check every declared entry, also those of disabled groups and unselected options, so
        every variant of a file is refused at once, as ``load_energy_system`` refuses it. A file that imports
        assemblies has its imported members checked in the second pass (:meth:`loaded_document`).

        Returns:
            The subject of the declared file.
        """
        return LoadedDocument(
            model=self.model,
            document=self.document or {},
            file=self.source_energy_system or None,
            rerun=self.rerun,
        )

    def loaded_document(self, expanded: EnergySystemFile, imports: ImportRecord) -> LoadedDocument:
        """Returns the subject of the second ``LOAD`` pass in a run: the expanded file, its source map and whether the run is a re-run.

        A run also checks the file it builds, the selected world after its imports and groups were expanded, because
        a file that imports assemblies names their members only once they are expanded. The declared entries the
        expansion dropped were already checked by :meth:`declared_document`.

        Args:
            expanded: The file after :meth:`expand`.
            imports: What the expansion of the imports did, for the source map of the components it produced.

        Returns:
            The subject.
        """
        return LoadedDocument(
            model=expanded,
            document=self.document or {},
            file=self.source_energy_system or None,
            source_map=imports.source_map,
            rerun=self.rerun,
        )

    @staticmethod
    def with_selected_feeds(model: EnergySystemFile, wired: WiredSystem) -> EnergySystemFile:
        """The file with every observer's selected feeds written after its own inputs, as the record states it.

        A re-run of the realized record reads them as written feeds and selects nothing
        (``assemblies_spec.md`` §4.2). A file without observers comes back as the same object.
        """
        if not wired.selected_feeds:
            return model
        components = dict(model.components)
        for observer, feeds in wired.selected_feeds:
            components[observer] = components[observer].model_copy(
                update={"inputs": tuple(components[observer].inputs) + tuple(feeds)}
            )
        return model.model_copy(update={"components": components})

    def register(self, model: EnergySystemFile, expansion: ExpansionRecord) -> sim.Simulator:
        """Creates the simulator of the run, without its components.

        The components are added by :meth:`connect`, in file order, once the build rules found nothing: file
        order decides the order of the global output list and therefore the column order of a result frame,
        so it is preserved exactly.

        The file carries the metadata of the run: its ``name`` becomes the run's scenario name,
        its ``description`` the description of the run, and its ``setup_kind`` the simulator's.

        A grouped file describes more than one system, so its name alone does not identify the
        run: the same file run twice with a different ``variants.<v>.selected`` produces two
        physically different runs. The selection therefore joins the name — see :meth:`scenario_name_of`.

        Args:
            model: The expanded energy system, for its name and description.
            expansion: What the expansion resolved, for the variant selections that name the
                run alongside the file's own name.

        The simulator shares the executor's prepared series (:attr:`prepared_series`) rather than creating its own.

        Returns:
            The simulator, holding no component yet.
        """
        simulator: sim.Simulator = sim.Simulator(
            module_directory=self.source_directory,
            module_filename=self.source_filename,
            setup_function=model.name,
            my_simulation_parameters=self.simulation_parameters,
            prepared_series=self.prepared_series,
            hooks=RuleHooks.for_catalogue(ALL_RULES),
        )
        simulator.scenario_name = self.scenario_name_of(model, expansion)
        simulator.description = model.description or ""
        simulator.declare_setup_kind(model.setup_kind)
        return simulator

    @staticmethod
    def scenario_name_of(model: EnergySystemFile, expansion: ExpansionRecord) -> str:
        """Names the run: the file's own name, and the option every variant selected.

        A variant is a decision the file leaves open, so two runs of one grouped file can be
        two different households. The name says which one ran. The selections are written the way
        a reader would name them — ``Household gas + solar [collector=large]``, and
        ``[a=x, b=y]`` when a file decides more than one thing — in the file's own order, so
        that re-running the same selection reproduces the same name exactly.

        Args:
            model: The expanded energy system, for its ``name``.
            expansion: What the expansion resolved; its selections are empty for a file
                without variants, which is then named by ``name`` alone.

        Returns:
            The scenario name of this run.
        """
        if not expansion.selections:
            return model.name
        selected = ", ".join(
            f"{selection.variant}={selection.selected}" for selection in expansion.selections
        )
        return f"{model.name} [{selected}]"


def build_energy_system(
    energy_system_path: Any,
    simulation_parameters: SimulationParameters,
    *,
    path_resolver: Optional[PathResolver] = None,
    rerun: bool = False,
    simulation_parameters_path: Any = "",
    assembly_resolver: Optional[AssemblyResolver] = None,
    tariff_resolver: Optional[TariffResolver] = None,
) -> BuiltEnergySystem:
    """Loads an energy-system file and builds everything it describes, without running it.

    The half of the lifecycle a tool wants: a caller inspecting what a file would build, a test
    checking that a system wires, or a run that is about to write its record before starting.
    Simulation parameters are handed in rather than read, so that the same system can be built
    against parameters a caller constructed itself.

    Args:
        energy_system_path: Path of the ``*.energy_system.yaml`` file.
        simulation_parameters: Parameters of the run.
        path_resolver: The registry expanding ``${var}`` path references; the default registry
            for this machine when omitted.
        rerun: Whether a generated run record is being re-run, which is what makes a
            ``metadata`` block acceptable.
        simulation_parameters_path: Path of the parameters file, when the caller read them from
            one; a run record names it so that the pair which reproduces the run is written
            down, and nothing else uses it.
        assembly_resolver: Finds the assemblies the file imports; this machine's search path
            when omitted.
        tariff_resolver: Optional resolver turning tariff contract ids into resolved contracts
            and hourly spot series for tariff-consuming components.

    Returns:
        The built system, its simulator registered and wired.

    Raises:
        EnergySystemError: For any condition of the error catalogue or any setup-rule refusal of
            the ``LOAD`` or ``BUILD`` stage.
    """
    path = Path(energy_system_path)
    document, origin = RawDocument.read(path)
    model = EnergySystemReader.build(document, origin)
    source_lines = (
        LineIndex.from_text(path.read_text(encoding="utf-8"), path.name)
        if model.needs_expansion()
        else None
    )
    executor = EnergySystemExecutor(
        model=model,
        simulation_parameters=simulation_parameters,
        path_resolver=path_resolver,
        source_directory=str(path.parent.resolve()),
        source_filename=path.stem,
        source_energy_system=str(path),
        source_simulation_parameters=str(simulation_parameters_path or ""),
        rerun=rerun,
        assembly_resolver=assembly_resolver,
        source_lines=source_lines,
        document=document,
        tariff_resolver=tariff_resolver,
    )
    return executor.build()


#: File name of the parameter set a run was given, written beside its realized record. The pair
#: is what ``hisim energy-system run`` takes as its two arguments, so a result directory carries
#: the command that reproduces it rather than only the system half of it.
PARAMETERS_FILENAME = "realized.simulation.yaml"


def write_parameters(parameters: SimulationParameters, result_directory: str) -> str:
    """Writes the parameter set a run was given, next to the record of what it built.

    The file has the form of the files in ``simulation_parameters/`` and can be handed back to
    ``hisim energy-system run``. Normalisation drops what describes the machine rather than the
    run -- the cache directory, the result directory, the figure format and the two derived
    counts -- so the file says what to do and not where it was done.

    Args:
        parameters: The run's effective parameters, after the file and any override.
        result_directory: Where the file goes; the caller has created it.

    Returns:
        The path written.
    """
    path = os.path.join(result_directory, PARAMETERS_FILENAME)
    text = ParameterFileWriter.text(
        ParameterNormalisation.normalise(parameters), ParameterFileWriter.RUN_HEADER
    )
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)
    return path


def write_records(built: BuiltEnergySystem, result_directory: str) -> Tuple[str, str, str, str]:
    """Writes the five artifacts that describe one built energy system and its run.

    The realized record states what was built, annotated with where every number came from; the
    audit companion states the same provenance as data nothing has to parse out of a comment; the
    wire log lists every connection that was made; and the parameter record states what the run
    was asked to do with the system. The expanded building record (``building.expanded.yaml``)
    states each Building as the run computes with it, every area, U-value and factor resolved; it
    is output for other tools and is never read back, while the realized record stays the input
    that reproduces the run. All five are written before the first timestep runs, so a run that
    crashes halfway still leaves behind a complete description of what it was running — which is
    when such a description is worth the most.

    The record and the parameter file together are the two arguments of the command that produced
    them, which is what makes a result directory reproducible from its own contents rather than
    from whatever the caller remembers typing.

    Nothing has to have been simulated for this to work. A caller that only built a system, to
    see what a file would produce, gets the same five files.

    Args:
        built: The finished build.
        result_directory: Where the artifacts go; created when it does not exist.

    Returns:
        The paths of the record, the audit, the wire log and the parameter record; the expanded
        building record lies beside them under its fixed name.

    Raises:
        EnergySystemRecordError: ``EF-60`` when the record would not be fully concrete, and
            ``EF-61`` when this was a re-run that failed to reproduce the record it was given.
        ValueError: When a Building holds a missing or non-finite value.
    """
    record = realize(built)
    if built.rerun:
        verify_rerun(built, record)
    os.makedirs(result_directory, exist_ok=True)
    record_path = write_record(
        record, build_audit(built), os.path.join(result_directory, AnnotatedEmitter.RECORD_FILENAME)
    )
    audit_path, wire_path = write_audit(built, result_directory)
    parameters_path = write_parameters(built.simulator.get_simulation_parameters(), result_directory)
    building_path = os.path.join(result_directory, BUILDING_RECORD_FILENAME)
    with open(building_path, "w", encoding="utf-8") as file:
        file.write(building_record_text(built))
    log.information(
        f"Wrote the realized record of '{built.model.name}' to '{record_path}', its audit to "
        f"'{audit_path}', its wire log to '{wire_path}', its parameters to '{parameters_path}' "
        f"and its expanded buildings to '{building_path}'."
    )
    return record_path, audit_path, wire_path, parameters_path


def simulate_energy_system(
    energy_system_path: Any,
    simulation_parameters: SimulationParameters,
    *,
    rerun: bool = False,
    simulation_parameters_path: Any = "",
    assembly_resolver: Optional[AssemblyResolver] = None,
    record_directory: Optional[str] = None,
    progress_callbacks: Sequence[ProgressCallback] = (),
    tariff_resolver: Optional[TariffResolver] = None,
) -> BuiltEnergySystem:
    """Builds an energy-system file against parameters in hand, writes its run records and simulates it.

    The run itself, shared by :func:`run_energy_system`, which reads the parameters from a file, and by
    callers that build them in memory (the golden runner, ``scripts/runner.py``, RenoVisor). It does not
    open a calculation: the caller runs it inside one (:class:`~hisim.calculation_scope.CalculationScope`),
    so that its writes are guarded. For example, ``run_energy_system`` calls it with the parameters it read
    and the path of their file, the golden runner with the parameters of a golden parameter set.

    Args:
        energy_system_path: Path of the ``*.energy_system.yaml`` file.
        simulation_parameters: Parameters of the run, their result directory set or left to the simulator.
        rerun: Whether a generated run record is being re-run, which is what makes a
            ``metadata`` block acceptable.
        simulation_parameters_path: Path of the parameters file, when the caller read them from one; the
            run record names it.
        assembly_resolver: Finds the assemblies the file imports; this machine's search path when omitted.
        record_directory: Where the four run records go; the simulation's result directory when omitted. Inside a
            calculation it lies in a directory the calculation may write to, for example the one it was opened
            with (RenoVisor's output directory); the write guard refuses any other when the records are written.
        progress_callbacks: Registered on the simulator before the time loop starts.
        tariff_resolver: Optional resolver turning tariff contract ids into resolved contracts
            and hourly spot series for tariff-consuming components.

    Returns:
        The built system, after the simulation has finished; its simulator's parameters carry the result
        directory the run wrote to.

    Raises:
        EnergySystemError: For any condition of the error catalogue or any refusal of the setup rules that read the
            file, before the simulation starts.
        SetupRuleViolation: For any fault the simulator's rules find in the components before the first step, or in the
            results after the last, as the error of the rules' family (``EnergyPortWiringError``, ``EnergyBalanceError``).
        StrayWriteError: Inside a calculation, if ``record_directory`` lies outside the directories it may write to.
    """
    built = build_energy_system(
        energy_system_path,
        simulation_parameters,
        rerun=rerun,
        simulation_parameters_path=simulation_parameters_path,
        assembly_resolver=assembly_resolver,
        tariff_resolver=tariff_resolver,
    )
    write_records(
        built,
        record_directory if record_directory is not None else built.simulator.get_simulation_parameters().result_directory,
    )
    for callback in progress_callbacks:
        built.simulator.add_progress_callback(callback)
    log.information(f"Starting the simulation of '{built.model.name}'.")
    built.simulator.run_all_timesteps()
    log.information(
        f"Finished the simulation of '{built.model.name}'; results are in "
        f"{built.simulator.get_simulation_parameters().result_directory}."
    )
    return built


def run_energy_system(
    energy_system_path: Any,
    simulation_parameters_path: Any,
    result_directory: Optional[str] = None,
    rerun: bool = False,
    assembly_resolver: Optional[AssemblyResolver] = None,
    progress_callbacks: Sequence[ProgressCallback] = (),
    tariff_resolver: Optional[TariffResolver] = None,
) -> BuiltEnergySystem:
    """Runs one energy-system file over one simulation period and writes its results.

    The whole lifecycle in one call, and the entry point every caller that just wants a run
    reaches for: the two files in, a finished simulation and its result directory out. What the
    run computes and how much it plots afterwards is governed entirely by the post-processing
    options of the parameters file.

    Args:
        energy_system_path: Path of the ``*.energy_system.yaml`` file.
        simulation_parameters_path: Path of the ``*.simulation.yaml`` or ``*.simulation.json``
            file holding the period, the resolution and the post-processing options.
        result_directory: Where to write the results; the parameters file's own choice, or the
            directory the simulator derives from the system's name, when omitted.
        rerun: Whether a generated run record is being re-run, which is what makes a
            ``metadata`` block acceptable.
        assembly_resolver: Finds the assemblies the file imports; this machine's search path
            when omitted (the assembly test harness hands in the library under test).
        progress_callbacks: Registered on the simulator before the time loop starts.
        tariff_resolver: Optional resolver turning tariff contract ids into resolved contracts
            and hourly spot series for tariff-consuming components.

    Returns:
        The built system, after the simulation has finished; its simulator's parameters carry
        the result directory the run actually wrote to.

    The whole call is one calculation (:class:`~hisim.calculation_scope.CalculationScope`): a
    fresh result directory, and a write guard that refuses every write outside it and the cache
    directories.

    Raises:
        EnergySystemError: For any condition of the error catalogue or any refusal of the setup rules that read the
            file, raised before the first component is constructed wherever the condition allows it.
        SetupRuleViolation: For any fault the simulator's rules find in the components before the first step, or in the
            results after the last, as the error of the rules' family (``EnergyPortWiringError``, ``EnergyBalanceError``).
        StrayWriteError: When the run wrote outside its result directory and the cache directories.
    """
    with CalculationScope.open(label=str(energy_system_path), run_directory=result_directory):
        parameters = SimulationParametersReader.read(Path(simulation_parameters_path))
        if result_directory is not None:
            parameters.result_directory = result_directory
            os.makedirs(result_directory, exist_ok=True)
        return simulate_energy_system(
            energy_system_path,
            parameters,
            rerun=rerun,
            simulation_parameters_path=simulation_parameters_path,
            assembly_resolver=assembly_resolver,
            progress_callbacks=progress_callbacks,
            tariff_resolver=tariff_resolver,
        )
