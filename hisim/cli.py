"""The ``hisim`` command line: inspecting what can be configured, and running what is.

A declarative format is only as good as what an author can find out about it without reading
source code. Three questions come up constantly — *what can this class be configured with*,
*where will this file's numbers come from*, and *what does an editor need to check my file* —
and all three are answered from declarations HiSim already carries, so all three are answered
here rather than in a wiki page that goes stale.

The verbs are grouped under the noun they act on. ``hisim energy-system describe`` prints one
configuration class in full: its fields, its named presets and what each leaves to be sized, its
named constructors and their parameters, how each sizable field is computed and from which facts,
and which facts it contributes to the rest of a system. ``hisim energy-system facts`` takes a
whole file and prints the resolution table — every fact somebody provides, every fact somebody
reads, and which provider each read resolved to — without running a single timestep.
``hisim energy-system schema`` writes the JSON Schema an editor binds to. ``hisim energy-system run`` runs a file, which
is the same thing ``hisim_main.py`` does when handed one, and ``hisim energy-system sankey`` redraws the matplotlib
Sankey figure of a finished run from its result directory.
A second noun reads what a run wrote: ``hisim kpis list`` prints the address, value and unit of
every KPI of one ``all_kpis.json``, filtered by building, tag, name, source, import or instance.
A third, ``hisim setup-rules``, lists the rules every setup obeys and the kinds that waive them,
explains one rule, and checks a file against them without simulating (:mod:`hisim.cli_setup_rules`).
A fourth, ``hisim component-record``, writes the tables of a component's record from its class and
checks the committed ones (:mod:`hisim.component_record`).

Two conventions hold throughout. Nothing here decides anything: every command asks the same code
the executor asks, so a command can never report something a run would contradict. And a failure
of the format is reported as the message the executor would print, on the standard error stream,
with the exit code that says a file was rejected rather than that the command was misused.
"""

from __future__ import annotations

import argparse
import dataclasses
import importlib
import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Dict, List, Mapping, Optional, Sequence, TextIO, Type

from hisim import log
from hisim.cli_exit import ExitCodes
from hisim.cli_setup_rules import SetupRuleCommands, Verb
from hisim.energy_system.errors import EnergySystemError
from hisim.energy_system.repository import RepositoryLayout
from hisim.setup_rules.rule import SetupRuleViolation

if TYPE_CHECKING:  # pragma: no cover - imported for type checking only
    from hisim.component import Component
    from hisim.postprocessing.energy_balance.figure.graph import DrawnGraph


class ClassLookup:
    """Resolving the dotted path a caller types into the configuration class to describe.

    Both spellings are accepted, because both are things a caller has in front of them: the
    component class, which an energy-system file writes under ``class``, and the configuration
    class itself, which appears in a traceback or in a source file. A component path is followed
    to its configuration through the same constructor annotation the validator reads.
    """

    #: Configuration class paths whose defining module moved or was renamed, each with what to use instead.
    RENAMED_CONFIG_CLASSES: ClassVar[Mapping[str, str]] = {
        "hisim.components.car_driving.CarDrivingConfig": "Use 'hisim.components.generic_car.CarDrivingConfig'.",
        "hisim.components.controller_l1_electrolyzer_h2.ElectrolyzerControllerConfig": (
            "Use 'hisim.components.generic_electrolyzer_h2.ElectrolyzerControllerConfig'."
        ),
    }

    @staticmethod
    def imported(path: str) -> type:
        """Imports the class a dotted path names, for example ``hisim.components.csvloader.CSVLoader``.

        Raises:
            ValueError: If the path has no module part, names a renamed class, its module cannot be imported,
                or the module has no such class.
        """
        from hisim.energy_system.classes import ClassBinder  # pylint: disable=import-outside-toplevel  # defer heavy CLI verb import

        if "." not in path:
            raise ValueError(f"'{path}' is not a dotted path; write '<module>.<ClassName>'.")
        if path in ClassBinder.RENAMED_CLASSES:
            raise ValueError(f"'{path}' was renamed. {ClassBinder.RENAMED_CLASSES[path]}")
        if path in ClassLookup.RENAMED_CONFIG_CLASSES:
            raise ValueError(f"'{path}' was renamed. {ClassLookup.RENAMED_CONFIG_CLASSES[path]}")
        module_path, class_name = path.rsplit(".", 1)
        try:
            module = importlib.import_module(module_path)
            found = getattr(module, class_name, None)
        except Exception as error:  # pylint: disable=broad-except  # surface any module import failure as a lookup ValueError
            raise ValueError(f"the module '{module_path}' cannot be imported: {error}.") from error
        if not isinstance(found, type):
            raise ValueError(f"the module '{module_path}' has no class '{class_name}'.")
        return found

    @classmethod
    def resolve(cls, path: str) -> type:
        """Imports one dotted path and returns the configuration class it stands for.

        Args:
            path: ``<module>.<ClassName>`` naming either a component or a configuration class.

        Returns:
            The configuration dataclass.

        Raises:
            ValueError: If the path has no module part, cannot be imported, names nothing, or
                names something that is neither a configuration dataclass nor a component with
                one.
        """
        from hisim.energy_system.schema_classes import ComponentClassScan  # pylint: disable=import-outside-toplevel  # defer heavy CLI verb import

        found = cls.imported(path)
        if dataclasses.is_dataclass(found):
            return found
        config_class = ComponentClassScan.config_class_of(found)
        if config_class is None:
            raise ValueError(
                f"'{path}' is neither a configuration dataclass nor a component that annotates "
                "its constructor's 'config' parameter with one."
            )
        return config_class


class EnergySystemCommands:
    """The five verbs of the ``energy-system`` noun, one method each.

    Each method takes the parsed arguments and the two streams, does one thing and returns an
    exit code. Keeping them free of argument parsing is what lets a test drive them the way a
    user does — through :func:`main` with a list of words — while keeping each verb's own logic
    readable on its own.
    """

    @classmethod
    def describe(cls, arguments: argparse.Namespace, out: TextIO, error_stream: TextIO) -> int:
        """Prints everything declared about one configuration class, or about one assembly.

        An argument with a slash (``pv/array``) names an assembly (``assemblies_spec.md`` §9.3),
        resolved along the library search path; anything else is a dotted class path.
        """
        from hisim.cli_render import DescriptionRenderer  # pylint: disable=import-outside-toplevel  # defer heavy CLI verb import
        from hisim.config.introspection import describe_config  # pylint: disable=import-outside-toplevel  # defer heavy CLI verb import
        from hisim.energy_system.assemblies.describe import AssemblyDescription  # pylint: disable=import-outside-toplevel  # defer heavy CLI verb import
        from hisim.energy_system.assemblies.resolver import AssemblyResolver  # pylint: disable=import-outside-toplevel  # defer heavy CLI verb import

        if AssemblyDescription.is_assembly_path(arguments.class_path):
            resolved = AssemblyResolver.default().resolve(arguments.class_path, "describe")
            AssemblyDescription.render(resolved, out)
            return ExitCodes.OK
        try:
            config_class = ClassLookup.resolve(arguments.class_path)
        except ValueError as error:
            log.console(str(error), stream=error_stream)
            return ExitCodes.USAGE
        DescriptionRenderer.render(describe_config(config_class), out)
        return ExitCodes.OK

    @classmethod
    def facts(cls, arguments: argparse.Namespace, out: TextIO, error_stream: TextIO) -> int:
        """Prints the sizing resolution of one energy-system file without running it."""
        from hisim.cli_render import FactsRenderer  # pylint: disable=import-outside-toplevel  # defer heavy CLI verb import

        del error_stream  # every command shares one signature; this one reports nothing separately
        return FactsRenderer.render(Path(arguments.energy_system), out)

    @classmethod
    def schema(cls, arguments: argparse.Namespace, out: TextIO, error_stream: TextIO) -> int:
        """Writes the JSON Schema of the format, either to the committed file or to a given path."""
        from hisim.energy_system.assemblies.schema import export_assembly_schema  # pylint: disable=import-outside-toplevel  # defer heavy CLI verb import
        from hisim.energy_system.schema_export import export_schema  # pylint: disable=import-outside-toplevel  # defer heavy CLI verb import

        del error_stream  # every command shares one signature; this one reports nothing separately
        written = export_schema(arguments.out)
        log.console(
            f"Wrote the schema of the energy-system format to {written}, and the schema of the assembly file "
            f"beside it, {export_assembly_schema(written.parent)}.",
            stream=out,
        )
        return ExitCodes.OK

    @classmethod
    def run(cls, arguments: argparse.Namespace, out: TextIO, error_stream: TextIO) -> int:
        """Runs one energy-system file over one simulation period."""
        from hisim.economics.tariffs import DatabaseTariffResolver  # pylint: disable=import-outside-toplevel  # defer heavy CLI verb import
        from hisim.energy_system.executor import run_energy_system  # pylint: disable=import-outside-toplevel  # defer heavy CLI verb import

        del error_stream  # every command shares one signature; failures propagate as exceptions
        built = run_energy_system(
            arguments.energy_system,
            arguments.simulation_parameters,
            result_directory=arguments.result_dir,
            rerun=arguments.rerun,
            tariff_resolver=DatabaseTariffResolver(),
        )
        directory = built.simulator.get_simulation_parameters().result_directory
        log.console(f"Results of '{built.model.name}' are in {directory}.", stream=out)
        return ExitCodes.OK


class SankeyCommand:
    """The ``energy-system sankey`` verb: redraw the Sankey figure of a finished run without simulating again."""

    @classmethod
    def sankey(cls, arguments: argparse.Namespace, out: TextIO, error_stream: TextIO) -> int:
        """Draws the overall Sankey of a result directory into ``--out`` (default: its ``energy_sankeys``).

        With ``--pins`` the figure is drawn from that pin file; with ``--graph`` only the drawn graph is printed
        (every node with its role and parent, the chain, the residuals). Returns 0 when the layout has no fault, 4 when
        it has faults (``overall.layout_error.json`` lists them), 2 when the directory lacks an input or one lacks a value.
        """
        from hisim.postprocessing.energy_balance.figure import FigureFiles, GraphBuilder, SankeyInputError, SankeyInputs, draw_overall  # pylint: disable=import-outside-toplevel  # defer heavy CLI verb import

        directory = Path(arguments.result_directory)
        target = Path(arguments.out) if arguments.out else directory / FigureFiles.SUBDIRECTORY
        try:
            inputs = SankeyInputs.from_result_directory(directory)
            if arguments.graph:
                for line in cls.graph_lines(GraphBuilder.build(inputs)):
                    log.console(line, stream=out)
                return ExitCodes.OK
            layout, written = draw_overall(inputs, target, Path(arguments.pins) if arguments.pins else None)
        except SankeyInputError as error:
            log.console(str(error), stream=error_stream)
            return ExitCodes.USAGE
        if layout.nothing_to_draw:
            log.console(f"{directory}: the overall view has no component to draw; no figure written.", stream=out)
            return ExitCodes.OK
        log.console(f"Wrote {', '.join(path.name for path in written)} to {target}.", stream=out)
        for fault in layout.faults:
            log.console(f"layout fault ({fault.kind}): {fault.message}", stream=error_stream)
        return ExitCodes.LAYOUT_FAULTS if layout.faults else ExitCodes.OK

    @staticmethod
    def graph_lines(graph: DrawnGraph) -> List[str]:
        """Return the lines that describe a drawn graph: the chain, then one line per node, then the residuals.

        Example: ``chain: GasMeter > Boiler > Building`` and ``Boiler  generator  parent GasMeter  3 flows``.
        A graph without nodes says that the overall view has nothing to draw.
        """
        if not graph.nodes:
            return ["the overall view has no component, meter or undeclared node to draw"]
        parents = {edge.placed: edge.anchor for tree in graph.trees for edge in tree.edges}
        width = max(len(node.name) for node in graph.nodes)
        lines = ["chain: " + " > ".join(graph.chain)]
        for node in graph.nodes:
            parent = parents.get(node.name)
            lines.append(f"{node.name:<{width}}  {graph.roles[node.name].value:<17}  {'parent ' + parent if parent else 'root':<{width + 7}}  {len(node.flows)} flows")
        lines.extend(f"residual of {name}: {value:,.1f} kWh" for name, value in sorted(graph.residual_kwh_of.items()))
        return lines


class ComponentRecordCommands:
    """The two verbs of the ``component-record`` noun, for the documents ``RECORD_<ClassName>.md`` beside the components."""

    @staticmethod
    def _import_component_class(class_path: str) -> Type[Component]:
        """Import ``class_path`` and verify that it names a :class:`~hisim.component.Component` subclass."""
        from hisim.component import Component  # pylint: disable=import-outside-toplevel  # defer heavy CLI verb import

        found = ClassLookup.imported(class_path)
        if not issubclass(found, Component):
            raise ValueError(f"'{class_path}' is not a Component subclass.")
        return found

    @classmethod
    def write(cls, arguments: argparse.Namespace, out: TextIO, error_stream: TextIO) -> int:
        """Write the generated tables of one component class into its record, creating it from the template if absent.

        ``--also-built-with`` inserts ``Also built with:`` lines into section 2 when creating a new record and is
        refused on an existing record so hand-written text outside the generated blocks stays untouched. Returns
        :attr:`ExitCodes.USAGE` when the class path is invalid and :attr:`ExitCodes.FILE_REJECTED` on record or build
        faults.
        """
        from hisim.component_record import ComponentRecord, ComponentRecordError  # pylint: disable=import-outside-toplevel  # defer heavy CLI verb import

        try:
            component_class = cls._import_component_class(arguments.class_path)
            path = ComponentRecord.path_of(component_class)
        except ValueError as error:
            log.console(str(error), stream=error_stream)
            return ExitCodes.USAGE
        try:
            ComponentRecord.write(component_class, path, also_built_with=arguments.also_built_with)
        except (ComponentRecordError, OSError) as error:
            log.console(f"{path}: {error}", stream=error_stream)
            return ExitCodes.FILE_REJECTED
        log.console(f"Wrote {path}.", stream=out)
        return ExitCodes.OK

    @classmethod
    def check(cls, arguments: argparse.Namespace, out: TextIO, error_stream: TextIO) -> int:
        """Compares the tables of one or every record of the repository with what its class gives now."""
        from hisim.component_record import ComponentRecord, ComponentRecordError  # pylint: disable=import-outside-toplevel  # defer heavy CLI verb import

        if arguments.class_path is not None:
            try:
                target_class = cls._import_component_class(arguments.class_path)
                target_path = ComponentRecord.path_of(target_class)
            except ValueError as error:
                log.console(str(error), stream=error_stream)
                return ExitCodes.USAGE
            if not target_path.is_file():
                log.console(f"{target_path}: no component record exists.", stream=error_stream)
                return ExitCodes.FILE_REJECTED
            paths = [target_path]
        else:
            try:
                paths = ComponentRecord.record_paths()
            except ComponentRecordError as error:
                log.console(str(error), stream=error_stream)
                return ExitCodes.FILE_REJECTED
            if not paths:
                log.console(f"{ComponentRecord.REPOSITORY / 'hisim'}: no component records found.", stream=error_stream)
                return ExitCodes.FILE_REJECTED
        faults = 0
        for path in paths:
            fault = ComponentRecord.check_file(path, cls._import_component_class)
            if fault is not None:
                faults += 1
                log.console(f"{path}: {fault}", stream=error_stream)
        log.console(f"{len(paths)} component record(s), {faults} with faults.", stream=out)
        return ExitCodes.FILE_REJECTED if faults else ExitCodes.OK


class KpiCommands:
    """The verbs of the ``kpis`` noun: reading a run's KPI collection by address.

    ``hisim kpis list`` prints every KPI of one ``all_kpis.json`` that matches the filters, one
    ``<dotted address> = <value> <unit>`` per line (``roadmap/kpi_address_spec.md``, "Finder").
    The filters are the finder's own and are exact: ``--building``, ``--tag``, ``--name``,
    ``--source`` (the source's runtime name, ``source.name``), ``--import`` and ``--instance``
    (the source's import and instance keys).
    """

    @classmethod
    def list(cls, arguments: argparse.Namespace, out: TextIO, error_stream: TextIO) -> int:
        """Prints the address, value and unit of every KPI matching the filters."""
        from hisim.cli_render import KpiAddressRenderer  # pylint: disable=import-outside-toplevel  # defer heavy CLI verb import
        from hisim.postprocessing.kpi_computation.kpi_address import KpiFinder  # pylint: disable=import-outside-toplevel  # defer heavy CLI verb import

        try:
            path = KpiAddressRenderer.document_path(Path(arguments.path))
        except FileNotFoundError as error:
            log.console(str(error), stream=error_stream)
            return ExitCodes.FILE_REJECTED
        try:
            finder = KpiFinder(json.loads(path.read_text(encoding="utf-8")))
        except ValueError as error:  # json.JSONDecodeError is a ValueError, and so is a refused collection
            log.console(f"{path}: {error}", stream=error_stream)
            return ExitCodes.FILE_REJECTED
        entries = finder.entries(
            building=arguments.building,
            tag=arguments.tag,
            name=arguments.name,
            source=arguments.source,
            import_key=arguments.import_key,
            instance=arguments.instance,
        )
        KpiAddressRenderer.render(entries, out)
        return ExitCodes.OK


def build_parser() -> argparse.ArgumentParser:
    """Builds the whole argument parser, nouns and verbs included.

    Returns:
        The parser; calling it with no arguments at all prints the help and is treated as a usage
        error by :func:`main`, because a bare ``hisim`` asked for nothing.
    """
    parser = argparse.ArgumentParser(
        prog="hisim",
        description="ETHOS.HiSim — inspect and run declarative energy systems.",
    )
    nouns = parser.add_subparsers(dest="noun")
    energy_system = nouns.add_parser(
        "energy-system", help="inspect and run *.energy_system.yaml files"
    )
    verbs = energy_system.add_subparsers(dest="verb")

    describe = verbs.add_parser("describe", help="print what one class or one assembly offers")
    describe.add_argument(
        "class_path",
        metavar="CLASS_OR_ASSEMBLY",
        help="dotted path of a component or config class, or an assembly's <family>/<name>",
    )

    facts = verbs.add_parser("facts", help="print where a file's sized values would come from")
    facts.add_argument("energy_system", metavar="ENERGY_SYSTEM", help="the *.energy_system.yaml file")

    schema = verbs.add_parser("schema", help="write the JSON Schemas of the energy-system and the assembly file")
    schema.add_argument(
        "--out",
        default=None,
        help=f"where to write the energy-system schema (default: {RepositoryLayout.default_schema_path()}); the assembly "
        f"schema, {RepositoryLayout.ASSEMBLY_SCHEMA_FILENAME}, goes beside it",
    )

    run = verbs.add_parser("run", help="run a file over a simulation period")
    run.add_argument("energy_system", metavar="ENERGY_SYSTEM", help="the *.energy_system.yaml file")
    run.add_argument(
        "simulation_parameters",
        metavar="SIMULATION",
        help="the *.simulation.yaml or *.simulation.json file",
    )
    run.add_argument("--result-dir", dest="result_dir", default=None, help="where the results go")
    run.add_argument("--rerun", action="store_true",
                     help="the file is a generated run record and is expected to reproduce it")

    sankey = verbs.add_parser("sankey", help="redraw the matplotlib Sankey figure of a finished run")
    sankey.add_argument("result_directory", metavar="RESULT_DIR", help="the run's result directory")
    sankey.add_argument("--out", default=None, help="where the figure goes (default: RESULT_DIR/energy_sankeys)")
    sankey.add_argument("--pins", default=None, help="a complete pin file (a hand layout) to draw from")
    sankey.add_argument("--graph", action="store_true", help="print the drawn graph instead of drawing")

    SetupRuleCommands.add_parser(nouns)

    records = nouns.add_parser("component-record", help="write and check the generated tables of the component records")
    record_verbs = records.add_subparsers(dest="verb")
    write = record_verbs.add_parser("write", help="write a component's tables into its RECORD_<ClassName>.md")
    write.add_argument("class_path", metavar="CLASS", help="<module>.<ClassName> of the component")
    write.add_argument(
        "--also-built-with",
        action="append",
        default=[],
        metavar="MAPPING",
        help="extra YAML mapping of fields to record in section 2 when creating a new record (layers on the first preset)",
    )
    check = record_verbs.add_parser("check", help="fail when a record's tables differ from what its class gives now")
    check.add_argument(
        "class_path",
        nargs="?",
        default=None,
        metavar="CLASS",
        help="<module>.<ClassName> of one component; omit to check every record",
    )

    kpis = nouns.add_parser("kpis", help="read a run's all_kpis.json by address")
    kpi_verbs = kpis.add_subparsers(dest="verb")
    kpi_list = kpi_verbs.add_parser(
        "list", help="print '<dotted address> = <value> <unit>' for every matching KPI"
    )
    kpi_list.add_argument("path", metavar="PATH", help="a result directory, or its all_kpis.json")
    kpi_list.add_argument("--building", default=None, help="only this building object")
    kpi_list.add_argument("--tag", default=None, help="only this KPI tag, as written in the JSON")
    kpi_list.add_argument("--name", default=None, help="only KPIs of this name")
    kpi_list.add_argument("--source", default=None, help="only KPIs whose source has this runtime name (source.name)")
    kpi_list.add_argument("--import", dest="import_key", default=None, help="only KPIs whose source has this import")
    kpi_list.add_argument("--instance", default=None, help="only KPIs whose source has this instance")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Runs one command line and returns the process exit code.

    The single entry point, installed as the ``hisim`` console script and called directly by the
    tests, which is why it returns a code rather than exiting: a test drives the real command with
    a list of words and reads what it wrote, without a subprocess and without catching
    ``SystemExit``.

    Args:
        argv: The arguments after the program name; the process arguments when omitted.

    Returns:
        Zero on success, two when the command line itself was wrong, and one when a file was
        rejected — the message having gone to the standard error stream.
    """
    # The two documented ways to run the same setup have to see the same configuration, so the
    # console script reads the `.env` holding HiSim's environment variables exactly as
    # `hisim/hisim_main.py` does: python-dotenv walks up from the directory of the module that
    # calls it, which is `hisim/` for both of them, so both find the same file. It is read here
    # and not at import, because importing a library should not read files.
    from dotenv import load_dotenv  # pylint: disable=import-outside-toplevel  # defer heavy CLI verb import

    load_dotenv()
    parser = build_parser()
    try:
        arguments = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as exit_request:  # argparse reports usage errors by exiting
        return int(exit_request.code or ExitCodes.OK)
    verbs_by_noun: Dict[str, Dict[str, Verb]] = {
        "energy-system": {
            "describe": EnergySystemCommands.describe,
            "facts": EnergySystemCommands.facts,
            "schema": EnergySystemCommands.schema,
            "run": EnergySystemCommands.run,
            "sankey": SankeyCommand.sankey,
        },
        "kpis": {"list": KpiCommands.list},
        "setup-rules": SetupRuleCommands.verbs(),
        "component-record": {"write": ComponentRecordCommands.write, "check": ComponentRecordCommands.check},
    }
    verb = verbs_by_noun.get(arguments.noun or "", {}).get(getattr(arguments, "verb", None) or "")
    if verb is None:
        parser.print_help(sys.stderr)
        return ExitCodes.USAGE
    try:
        return verb(arguments, sys.stdout, sys.stderr)
    except (EnergySystemError, SetupRuleViolation) as error:
        log.console(str(error), error=True)
        return ExitCodes.FILE_REJECTED


if __name__ == "__main__":  # pragma: no cover - the console script calls main() directly
    sys.exit(main())
