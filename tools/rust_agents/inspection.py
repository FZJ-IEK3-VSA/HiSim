"""The mechanical half of a component's inspection (``roadmap/rust_ideas/conversion_protocol_spec.md``, §4.2).

Before a component is converted, its step code is read against a checklist. The checks a script can make come first
and go to the inspecting agent with the source; this module makes them from one short real run of the component, so
it needs no harness (which the protocol writes after the inspection):

- **The step code**: every function that runs while the component saves, restores or simulates a step, found by
  coverage.py with the run's step calls marked as a context of their own, so construction and preparation do not
  count. It follows the step into other modules (``hisim/hydronics.py``) and into the packages a twin mirrors
  (hplib, bslib).
- **What the run does not reach**: the lines and branches of that step code no step of the run took, and the methods
  of the class a step can call but the run never did (found by following ``self`` calls from the entry points, as
  the audit's scan does). A real run that never takes a branch is a test gap the harness must close (the heat
  pump's SCOP calibration was one), and a method it never calls still gets every static check.
- **State completeness**: the component is traced over the run and the trace replayed on the live instance in the
  recorded and in a shuffled order (:func:`hisim.rust_engine.audit.audit_live`); a call that does not reproduce
  means state outside save/restore.
- **Static checks** over exactly that step code, each a list of source lines: numpy calls, exact comparisons,
  rounding and casts, writes outside the instance, writes to the instance outside its state record (caches, memos),
  the simulation repository, nondeterminism, reads of the step values past the ports, and the exceptions a step
  raises. Framework code (:data:`FRAMEWORK_FILES`) is left out.

``python tools/rust_agents/inspection.py CLASS --setup FILE [--setup FILE ...] [--days N] --out DIR`` writes
``mechanical.json`` and ``mechanical.md`` to DIR. Coverage slows the run, so a few days suffice.
"""

import argparse
import ast
import json
import os
import textwrap
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Set, Tuple

import yaml

#: The methods whose calls are the component's step (as the audit's).
STEP_ENTRY_POINTS = ("i_simulate", "i_save_state", "i_restore_state")

#: The coverage context of everything that runs inside a step call.
STEP_CONTEXT = "step"

#: The packages whose equations a twin mirrors, measured beside ``hisim``.
MIRRORED_PACKAGES = ("hplib", "bslib")

#: Container methods that change their object in place.
MUTATORS = {"append", "extend", "insert", "pop", "remove", "clear", "update", "setdefault", "add", "discard", "sort"}

#: Framework code a step runs that no twin mirrors: the step values, the wrapper and this package.
FRAMEWORK_FILES = ("hisim/component.py", "hisim/dynamic_component.py", "hisim/component_wrapper.py", "hisim/log.py", "hisim/rust_engine/")

#: The attributes of a component that hold its state record; a step's other writes to ``self`` are checked.
STATE_ATTRIBUTES = ("state", "previous_state")

#: Calls that make a result depend on something besides state and inputs.
NONDETERMINISTIC = {"random", "uniform", "randint", "choice", "shuffle", "now", "today", "time", "perf_counter", "uuid4"}


@dataclass(frozen=True)
class Hit:
    """One source line a static check found in the step code."""

    check: str
    file: str
    line: int
    function: str
    code: str


@dataclass
class FunctionCoverage:
    """How much of one step function the run executed inside steps."""

    file: str
    function: str
    first_line: int
    last_line: int
    statements: int
    executed_statements: int
    branches: int
    executed_branches: int
    missing_lines: List[int] = field(default_factory=list)
    missing_branches: List[Tuple[int, int]] = field(default_factory=list)


@dataclass
class Report:
    """What the mechanical checks found for one component class."""

    class_path: str
    setups: List[str]
    days: int
    step_functions: List[FunctionCoverage] = field(default_factory=list)
    hits: List[Hit] = field(default_factory=list)
    state_replay: Dict[str, Any] = field(default_factory=dict)

    def totals(self) -> Dict[str, Any]:
        """Lines and branches of the step code, and how many a step of the run executed."""
        statements = sum(function.statements for function in self.step_functions)
        branches = sum(function.branches for function in self.step_functions)
        return {
            "step_functions": len(self.step_functions),
            "statements": statements,
            "executed_statements": sum(function.executed_statements for function in self.step_functions),
            "branches": branches,
            "executed_branches": sum(function.executed_branches for function in self.step_functions),
        }


@dataclass(frozen=True)
class FunctionSpan:
    """A function's place in its source file; ``body_line`` is its first statement's (the ``def`` runs at import)."""

    qualname: str
    first_line: int
    last_line: int
    body_line: int
    node: ast.AST


def function_spans(source: str) -> List[FunctionSpan]:
    """Every function and method of a module, innermost last, with its qualified name and line range."""
    spans: List[FunctionSpan] = []

    def visit(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                name = f"{prefix}{child.name}"
                spans.append(FunctionSpan(name, child.lineno, child.end_lineno or child.lineno, child.body[0].lineno, child))
                visit(child, f"{name}.<locals>.")
            elif isinstance(child, ast.ClassDef):
                visit(child, f"{prefix}{child.name}.")
            else:
                visit(child, prefix)

    visit(ast.parse(source), "")
    return spans


def innermost(spans: Sequence[FunctionSpan], line: int) -> Optional[FunctionSpan]:
    """The innermost function holding a line, or None for module-level code."""
    holding = [span for span in spans if span.first_line <= line <= span.last_line]
    return min(holding, key=lambda span: span.last_line - span.first_line) if holding else None


class _Checks(ast.NodeVisitor):
    """The static checks over one function's tree; nested functions are left to their own visit."""

    def __init__(self, file: str, function: str, lines: Sequence[str], module_names: Set[str]) -> None:
        self.file = file
        self.function = function
        self.lines = lines
        self.module_names = module_names
        self.hits: List[Hit] = []
        self.depth = 0

    def hit(self, check: str, node: ast.AST) -> None:
        """Record one finding at the node's line."""
        line = getattr(node, "lineno", 0)
        code = self.lines[line - 1].strip() if 0 < line <= len(self.lines) else ""
        self.hits.append(Hit(check, self.file, line, self.function, code))

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:  # noqa: N802  # pylint: disable=invalid-name
        """Visit the function itself, not the functions nested in it."""
        self.depth += 1
        if self.depth == 1:
            self.generic_visit(node)
        self.depth -= 1

    visit_AsyncFunctionDef = visit_FunctionDef  # type: ignore[assignment]  # noqa: N815

    def visit_Call(self, node: ast.Call) -> None:  # noqa: N802  # pylint: disable=invalid-name
        """numpy, rounding and casts, nondeterminism, container mutations outside the instance, the repository."""
        function = node.func
        if isinstance(function, ast.Attribute):
            owner = function.value
            if isinstance(owner, ast.Name) and owner.id in ("np", "numpy"):
                self.hit("numpy", node)
            if function.attr in ("floor", "ceil", "trunc") and isinstance(owner, ast.Name) and owner.id in ("math", "np", "numpy"):
                self.hit("rounding_and_casts", node)
            if function.attr in NONDETERMINISTIC:
                self.hit("nondeterminism", node)
            if function.attr in MUTATORS and isinstance(owner, ast.Name) and owner.id in self.module_names:
                self.hit("state_outside_the_instance", node)
            if function.attr in MUTATORS and _self_attribute(owner) not in (None, *STATE_ATTRIBUTES):
                self.hit("instance_write_outside_the_state_record", node)
            if "repository" in function.attr.lower() or function.attr in ("get_entry", "set_entry", "get_dynamic_entry", "set_dynamic_entry"):
                self.hit("simulation_repository", node)
        if isinstance(function, ast.Name):
            if function.id in ("round", "int"):
                self.hit("rounding_and_casts", node)
            if function.id in ("set", "frozenset"):
                self.hit("unordered_iteration", node)
        self.generic_visit(node)

    def visit_Compare(self, node: ast.Compare) -> None:  # noqa: N802  # pylint: disable=invalid-name
        """An exact comparison that is not with a string, None, a bool or an int literal."""
        if any(isinstance(op, (ast.Eq, ast.NotEq)) for op in node.ops):
            operands = [node.left, *node.comparators]
            literal = [operand for operand in operands if isinstance(operand, ast.Constant)]
            if any(isinstance(operand.value, float) for operand in literal):
                self.hit("exact_float_comparison", node)
            elif not any(isinstance(operand.value, (str, bool, int, type(None))) for operand in literal):
                self.hit("exact_comparison_to_review", node)
        self.generic_visit(node)

    def visit_Global(self, node: ast.Global) -> None:  # noqa: N802  # pylint: disable=invalid-name
        """A step that writes a module global."""
        self.hit("state_outside_the_instance", node)

    def visit_Nonlocal(self, node: ast.Nonlocal) -> None:  # noqa: N802  # pylint: disable=invalid-name
        """A step that writes a closure's variable."""
        self.hit("state_outside_the_instance", node)

    def visit_Assign(self, node: ast.Assign) -> None:  # noqa: N802  # pylint: disable=invalid-name
        """A write to a class's or a module's attribute."""
        for target in node.targets:
            self._write(target)
        self.generic_visit(node)

    def visit_AugAssign(self, node: ast.AugAssign) -> None:  # noqa: N802  # pylint: disable=invalid-name
        """An augmented write to a class's or a module's attribute."""
        self._write(node.target)
        self.generic_visit(node)

    def _write(self, target: ast.AST) -> None:
        root = target
        path = []
        while isinstance(root, (ast.Attribute, ast.Subscript)):
            if isinstance(root, ast.Attribute):
                path.append(root.attr)
            root = root.value
        if root is target or not isinstance(root, ast.Name):
            return
        if root.id == "self":
            if path and path[-1] not in STATE_ATTRIBUTES:
                self.hit("instance_write_outside_the_state_record", target)
            return
        if root.id in self.module_names or root.id[:1].isupper() or (isinstance(target, ast.Attribute) and _is_type_of_self(target.value)):
            self.hit("state_outside_the_instance", target)

    def visit_Subscript(self, node: ast.Subscript) -> None:  # noqa: N802  # pylint: disable=invalid-name
        """A read of the step values past the ports (``stsv.values[...]``)."""
        if isinstance(node.value, ast.Attribute) and node.value.attr == "values" and isinstance(node.value.value, ast.Name) \
                and node.value.value.id == "stsv":
            self.hit("step_values_past_the_ports", node)
        self.generic_visit(node)

    def visit_For(self, node: ast.For) -> None:  # noqa: N802  # pylint: disable=invalid-name
        """Iteration over a set or a set comprehension, whose order is not defined."""
        if isinstance(node.iter, (ast.Set, ast.SetComp)):
            self.hit("unordered_iteration", node)
        self.generic_visit(node)

    def visit_Raise(self, node: ast.Raise) -> None:  # noqa: N802  # pylint: disable=invalid-name
        """An exception the step can raise: a refusal the twin must raise as well."""
        self.hit("raises", node)
        self.generic_visit(node)


def _self_attribute(node: ast.AST) -> Optional[str]:
    """The first attribute of ``self`` a chain like ``self.cache[key].values`` starts with, or None."""
    first = None
    while isinstance(node, (ast.Attribute, ast.Subscript)):
        if isinstance(node, ast.Attribute):
            first = node.attr
        node = node.value
    return first if isinstance(node, ast.Name) and node.id == "self" else None


def _is_type_of_self(node: ast.AST) -> bool:
    """Whether a node is ``type(self)`` or ``self.__class__``."""
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "type":
        return bool(node.args) and isinstance(node.args[0], ast.Name) and node.args[0].id == "self"
    return isinstance(node, ast.Attribute) and node.attr == "__class__" and isinstance(node.value, ast.Name) and node.value.id == "self"


def module_level_names(tree: ast.Module) -> Set[str]:
    """The names a module binds at its top level, which a step must not change."""
    names: Set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names |= {target.id for target in targets if isinstance(target, ast.Name)}
    return names


def static_checks(file: str, source: str, spans: Sequence[FunctionSpan]) -> List[Hit]:
    """Run every static check over the given functions of one source file."""
    lines = source.splitlines()
    module_names = module_level_names(ast.parse(source))
    hits: List[Hit] = []
    for span in spans:
        checks = _Checks(file, span.qualname, lines, module_names)
        checks.visit(span.node)
        hits.extend(checks.hits)
    return hits


@contextmanager
def step_context(coverage: Any, component_class: type) -> Iterator[None]:
    """Mark every step call of instances of ``component_class`` as the coverage context :data:`STEP_CONTEXT`."""
    originals = {name: component_class.__dict__.get(name) for name in STEP_ENTRY_POINTS}

    def marked(method: Any) -> Any:
        def call(self: Any, *arguments: Any, **keywords: Any) -> Any:
            coverage.switch_context(STEP_CONTEXT)
            try:
                return method(self, *arguments, **keywords)
            finally:
                coverage.switch_context("")

        call.__wrapped__ = method  # type: ignore[attr-defined]
        return call

    for name in STEP_ENTRY_POINTS:
        setattr(component_class, name, marked(getattr(component_class, name)))
    try:
        yield
    finally:
        for name, original in originals.items():
            if original is None:
                delattr(component_class, name)
            else:
                setattr(component_class, name, original)


def measured_sources() -> List[str]:
    """The source roots coverage measures: HiSim and the packages a twin mirrors that are installed."""
    import importlib.util  # pylint: disable=import-outside-toplevel

    roots = [str(Path(__file__).resolve().parents[1])]
    for package in MIRRORED_PACKAGES:
        spec = importlib.util.find_spec(package)
        if spec is not None and spec.submodule_search_locations:
            roots.extend(spec.submodule_search_locations)
    return roots


def reachable_methods(component_class: type) -> Dict[str, Set[str]]:
    """The methods a step of the class can call, by following ``self`` calls from the entry points.

    Returns, per source file, the qualified name of each method, whether a run calls it or not.
    """
    import inspect as inspection_module  # pylint: disable=import-outside-toplevel

    from hisim.rust_engine import audit  # pylint: disable=import-outside-toplevel

    reachable: Dict[str, Set[str]] = {}
    for qualname in audit.static_scan(component_class).methods:
        owner_name, _, method_name = qualname.rpartition(".")
        owner = next((klass for klass in component_class.__mro__ if klass.__qualname__ == owner_name), None)
        function = getattr(owner.__dict__.get(method_name), "__func__", owner.__dict__.get(method_name)) if owner else None
        function = getattr(function, "__wrapped__", function)
        if not inspection_module.isfunction(function):
            continue
        filename = inspection_module.getsourcefile(function)
        if filename is not None:
            reachable.setdefault(str(Path(filename).resolve()), set()).add(function.__qualname__)
    return reachable


def step_coverage(coverage: Any, root: Path, component_class: Optional[type] = None) -> Tuple[List[FunctionCoverage], List[Hit]]:
    """The step functions with their coverage inside steps, and the static checks over them.

    The step functions are those a step of the run executed, and, with ``component_class``, the methods a step can
    reach that the run never called (with nothing executed).
    """
    data = coverage.get_data()
    data.set_query_contexts([STEP_CONTEXT])
    reachable = reachable_methods(component_class) if component_class is not None else {}
    functions: List[FunctionCoverage] = []
    hits: List[Hit] = []
    for filename in sorted(set(data.measured_files()) | set(reachable)):
        executed = set(data.lines(filename) or [])
        shown = _relative(filename, root)
        if shown.startswith(FRAMEWORK_FILES) or not Path(filename).is_file():
            continue
        source = Path(filename).read_text(encoding="utf-8")
        spans = function_spans(source)
        stepped: Set[FunctionSpan] = {span for span in (innermost(spans, line) for line in executed) if span is not None}
        stepped |= {span for span in spans if span.qualname in reachable.get(str(Path(filename).resolve()), set())}
        if not stepped:
            continue
        analysis = coverage._analyze(filename)  # pylint: disable=protected-access
        executed_arcs = set(data.arcs(filename) or [])
        branch_lines = set(analysis._branch_lines())  # pylint: disable=protected-access
        possible_arcs = set(analysis.arc_possibilities)
        for span in sorted(stepped, key=lambda span: span.first_line):
            inside = range(span.first_line, span.last_line + 1)
            own = {line for line in analysis.statements if line in inside and line >= span.body_line and innermost(spans, line) == span}
            arcs = {arc for arc in possible_arcs if arc[0] in branch_lines and arc[0] in own}
            missing_arcs = sorted(arcs - executed_arcs)
            functions.append(FunctionCoverage(
                file=shown, function=span.qualname, first_line=span.first_line, last_line=span.last_line,
                statements=len(own), executed_statements=len(own & executed), branches=len(arcs),
                executed_branches=len(arcs) - len(missing_arcs), missing_lines=sorted(own - executed),
                missing_branches=missing_arcs))
        hits.extend(static_checks(shown, source, sorted(stepped, key=lambda span: span.first_line)))
    data.set_query_contexts(None)
    return functions, hits


def _relative(filename: str, root: Path) -> str:
    """A file's path relative to the repository, or under its package for a mirrored library."""
    path = Path(filename).resolve()
    try:
        return str(path.relative_to(root))
    except ValueError:
        parts = path.parts
        for package in MIRRORED_PACKAGES:
            if package in parts:
                return "/".join(parts[parts.index(package):])
        return str(path)


def simulation_parameters_file(directory: Path, days: int) -> Path:
    """A simulation-parameters file of ``days`` January days at 900 s, without postprocessing."""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "inspection.simulation.yaml"
    settings = {"start_date": "2021-01-10T00:00:00", "end_date": f"2021-01-{10 + days:02d}T00:00:00", "seconds_per_timestep": 900,
                "country": "DE", "logging_level": 3, "post_processing_options": []}
    path.write_text(yaml.safe_dump(settings, sort_keys=False), encoding="utf-8")
    return path


def inspect(class_path: str, setups: Sequence[Path], days: int, out: Path) -> Report:
    """Run the setups for ``days`` days with the class's steps marked and traced; return the mechanical report."""
    import importlib  # pylint: disable=import-outside-toplevel

    # coverage.py comes with pytest-cov (requirements.txt); only the inspection needs it, so it is imported here.
    import coverage as coverage_module  # type: ignore[import-not-found]  # pylint: disable=import-outside-toplevel,import-error

    from hisim.energy_system.executor import run_energy_system  # pylint: disable=import-outside-toplevel

    module_name, _, class_name = class_path.rpartition(".")
    component_class = getattr(importlib.import_module(module_name), class_name)
    root = Path(__file__).resolve().parents[2]
    report = Report(class_path=class_path, setups=[str(setup) for setup in setups], days=days)
    coverage = coverage_module.Coverage(branch=True, data_file=None, source=measured_sources())
    previous = {name: os.environ.get(name) for name in ("HISIM_TRACE_COMPONENTS", "HISIM_TRACE_AUDIT")}
    os.environ["HISIM_TRACE_COMPONENTS"] = class_name
    os.environ["HISIM_TRACE_AUDIT"] = "1"
    try:
        for index, setup in enumerate(setups):
            directory = out / f"run_{index}"
            parameters = simulation_parameters_file(directory, days)
            coverage.start()
            try:
                with step_context(coverage, component_class):
                    run_energy_system(setup, parameters, result_directory=str(directory / "results"))
            finally:
                coverage.stop()
            for audit_file in sorted((directory / "results").rglob("audit.json")):
                report.state_replay[f"{setup.name}"] = json.loads(audit_file.read_text(encoding="utf-8"))
    finally:
        for name, value in previous.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
    report.step_functions, report.hits = step_coverage(coverage, root, component_class)
    write(report, out)
    return report


def write(report: Report, out: Path) -> None:
    """Write the report as ``mechanical.json`` and ``mechanical.md``."""
    out.mkdir(parents=True, exist_ok=True)
    payload = {"class": report.class_path, "setups": report.setups, "days": report.days, "totals": report.totals(),
               "step_functions": [asdict(function) for function in report.step_functions],
               "hits": [asdict(hit) for hit in report.hits], "state_replay": report.state_replay}
    (out / "mechanical.json").write_text(json.dumps(payload, indent=1, default=str) + "\n", encoding="utf-8")
    (out / "mechanical.md").write_text(markdown(report), encoding="utf-8")


def markdown(report: Report) -> str:
    """The report for the inspecting agent: the step code, what the run did not reach, and every check's lines."""
    totals = report.totals()
    out = [f"# Mechanical checks of `{report.class_path}`", "",
           f"From {report.days} January days at 900 s of {', '.join(Path(setup).name for setup in report.setups)}.", "",
           "## The step code and what the run reached", "",
           f"{totals['step_functions']} functions; statements {totals['executed_statements']} of {totals['statements']} "
           f"executed in steps, branches {totals['executed_branches']} of {totals['branches']}.", "",
           "| Function | File:lines | Statements | Branches | Not reached (lines) |", "|---|---|---|---|---|"]
    for function in report.step_functions:
        missing = ", ".join(str(line) for line in function.missing_lines[:12]) + (" …" if len(function.missing_lines) > 12 else "")
        out.append(f"| `{function.function}` | `{function.file}:{function.first_line}-{function.last_line}` | "
                   f"{function.executed_statements}/{function.statements} | {function.executed_branches}/{function.branches} | {missing} |")
    out += ["", "## State replay (recorded and shuffled order)", ""]
    for setup, entries in report.state_replay.items():
        for component, entry in entries.items():
            orders = "; ".join(f"{order}: {_replay_line(entry.get(order, {}))}" for order in ("recorded", "shuffled"))
            out.append(f"- `{setup}`, {component}: {orders}")
    if not report.state_replay:
        out.append("- no trace: the class did not run in these setups")
    out += ["", "## Static checks", ""]
    for check in sorted({hit.check for hit in report.hits}):
        hits = [hit for hit in report.hits if hit.check == check]
        out += [f"### {check} ({len(hits)})", ""]
        out += [f"- `{hit.file}:{hit.line}` in `{hit.function}`: `{textwrap.shorten(hit.code, 140)}`" for hit in hits]
        out.append("")
    return "\n".join(out) + "\n"


def _replay_line(entry: Dict[str, Any]) -> str:
    if "error" in entry:
        return f"error {entry['error']}"
    return f"{entry.get('disagreeing_calls', '?')} of {entry.get('calls', '?')} calls disagree"


def main() -> int:
    """Run the mechanical checks of one component and write its report."""
    from hisim import log  # pylint: disable=import-outside-toplevel

    parser = argparse.ArgumentParser(prog="python tools/rust_agents/inspection.py", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("class_path", help="the component class, module.ClassName")
    parser.add_argument("--setup", type=Path, action="append", required=True, help="an energy-system file with the class")
    parser.add_argument("--days", type=int, default=3, help="January days to run at 900 s (default 3)")
    parser.add_argument("--out", type=Path, required=True, help="the directory for mechanical.json and mechanical.md")
    arguments = parser.parse_args()
    found = inspect(arguments.class_path, arguments.setup, arguments.days, arguments.out)
    log.information(f"{found.class_path}: {json.dumps(found.totals())}; {len(found.hits)} static hits; written to {arguments.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
