"""How close each component's step is to a pure function: three measurements for the conversion protocol.

``roadmap/rust_ideas/conversion_protocol_spec.md`` §4.2 starts every conversion with mechanical checks. This module
holds them, run over every component of a run at once:

- **Live replay** (:func:`audit_live`): at the end of a traced run (``HISIM_TRACE_COMPONENTS=*`` and
  ``HISIM_TRACE_AUDIT=1``), every traced component's calls are replayed on the very instance that ran, once in the
  recorded order and once shuffled, each call from its recorded state. A component whose shuffled replay agrees is a
  function of (state snapshot, inputs) as it stands; one that disagrees depends on something the snapshot does not
  hold, and the mismatches name it. The live instance is used because a component's preparation may read what other
  components published, so it cannot be rebuilt alone. The results go to ``traces/audit.json``; the component's end
  state is put back afterwards, but a run with the audit on is a diagnostic, not a result.
- **Passes** (:func:`pass_analysis`, ``python -m hisim.rust_engine passes TRACE_DIR``): from the traces of every
  component of a run, the pass count of each step and, for the long steps, which outputs still moved by more than the
  simulator's convergence threshold in their last passes.
- **Static scan** (:func:`static_scan`, ``python -m hisim.rust_engine scan TRACE_DIR``): the code a step can reach
  from ``i_simulate``, ``i_save_state`` and ``i_restore_state``, through ``self.`` calls and inheritance, with what it
  writes on ``self``, its numpy calls, its uses of ``round``, of the simulation repository and of exact float
  comparisons, and its size.
"""

import ast
import inspect
import json
import textwrap
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from hisim.rust_engine.snapshot import StateSnapshot
from hisim.rust_engine.trace import ReplayTarget, TraceRecorder, _RecordingValues, mutable_keys, read, replay, state_of

#: The simulator's convergence threshold: an output that moves by more than this keeps a step iterating.
CONVERGENCE_THRESHOLD = 1e-4


class LiveReplayTarget(ReplayTarget):
    """A component of a finished run as a replay target, driven through its own wiring without changing it."""

    def __init__(self, component: Any, number_of_values: int) -> None:
        self.component = component
        self.number_of_values = number_of_values

    def set_state(self, state: Dict[str, Any], keys: Sequence[str]) -> None:
        shim = getattr(self.component, "rust_twin", None)
        if shim is not None:
            shim.twin.set_state({key: state[key] for key in keys})
        else:
            StateSnapshot.restore(self.component, state, keys)

    def call(self, timestep: int, inputs: Dict[str, float], force_convergence: bool) -> Dict[str, Optional[float]]:
        from hisim.component import SingleTimeStepValues  # pylint: disable=import-outside-toplevel

        values = SingleTimeStepValues(self.number_of_values)
        values.values = [float("nan")] * self.number_of_values
        for component_input in self.component.inputs:
            if component_input.source_output is not None:
                values.values[component_input.source_output.global_index] = inputs.get(component_input.field_name, 0.0)
        recording = _RecordingValues(values)
        self.component.i_simulate(timestep, recording, force_convergence)
        return {output.field_name: values.values[output.global_index]
                for output in self.component.outputs if output.field_name in recording.set_names}

    def get_state(self, keys: Sequence[str]) -> Dict[str, Any]:
        state = state_of(self.component)
        return {key: state.get(key) for key in keys}


def _kind(value: Any) -> str:
    """The kind of a snapshot value: scalar, sequence, mapping or opaque."""
    if isinstance(value, list):
        return "sequence"
    if isinstance(value, dict):
        return "opaque" if StateSnapshot.OPAQUE_KEY in value else "mapping"
    return "scalar"


def audit_live(recorders: Sequence[TraceRecorder], number_of_values: int, directory: Path, seed: int = 20261125) -> Path:
    """Replay every traced component on its live instance, in order and shuffled; write ``audit.json``; return its path."""
    report: Dict[str, Any] = {}
    for recorder in recorders:
        recorder.close()
        component = recorder.component
        end_state = state_of(component)
        keys = mutable_keys(recorder.path)
        last_state = {}
        for record in read(recorder.path):
            if record["event"] == "call":
                last_state = record["state_after"]
        kinds = {key: _kind(last_state.get(key)) for key in keys}
        target = LiveReplayTarget(component, number_of_values)
        entry: Dict[str, Any] = {"class": f"{type(component).__module__}.{type(component).__qualname__}",
                                 "mutable_state": kinds}
        for order, shuffle in (("recorded", None), ("shuffled", seed)):
            try:
                result = replay(recorder.path, target, keys=keys, shuffle_seed=shuffle, show=5)
                entry[order] = {"calls": result.calls, "disagreeing_calls": result.mismatching_calls,
                                "first_mismatches": [asdict(mismatch) for mismatch in result.mismatches]}
            except Exception as error:  # pylint: disable=broad-except
                entry[order] = {"error": f"{type(error).__name__}: {error}"}
        target.set_state(end_state, [key for key in end_state if _kind(end_state[key]) != "opaque"])
        report[component.component_name] = entry
    path = directory / "audit.json"
    path.write_text(json.dumps(report, indent=1, default=str) + "\n", encoding="utf-8")
    return path


# ---------------------------------------------------------------------------------------------- passes


@dataclass
class PassReport:
    """The passes of a traced run: their distribution, and what still moved in the long steps."""

    steps: int = 0
    histogram: Dict[int, int] = field(default_factory=dict)
    forced_steps: int = 0
    long_step_threshold: int = 10
    long_steps: int = 0
    #: Output names (component.output) by the number of long steps in whose last three passes they moved.
    moving_in_last_passes: Dict[str, int] = field(default_factory=dict)
    #: The ten longest steps: timestep, passes, whether forced, and what moved in the last pass.
    longest: List[Dict[str, Any]] = field(default_factory=list)


def pass_analysis(directory: Path, long_step_threshold: int = 10) -> PassReport:
    """Read every trace of a run and report the passes per step and what kept the long ones iterating."""
    outputs_by_step: Dict[int, Dict[int, Dict[str, float]]] = {}
    forced: Dict[int, bool] = {}
    for path in sorted(directory.glob("*.jsonl.gz")):
        name = path.name[: -len(".jsonl.gz")]
        for record in read(path):
            if record["event"] != "call":
                continue
            passes = outputs_by_step.setdefault(record["timestep"], {})
            values = passes.setdefault(record["pass"], {})
            for output, value in record["outputs"].items():
                values[f"{name}.{output}"] = value
            forced[record["timestep"]] = forced.get(record["timestep"], False) or record["force_convergence"]
    report = PassReport(long_step_threshold=long_step_threshold)
    longest: List[Tuple[int, int]] = []
    for timestep, passes in outputs_by_step.items():
        count = len(passes)
        report.steps += 1
        report.histogram[count] = report.histogram.get(count, 0) + 1
        report.forced_steps += int(forced[timestep])
        longest.append((count, timestep))
        if count >= long_step_threshold:
            report.long_steps += 1
            moved: Set[str] = set()
            for index in range(max(1, count - 3), count):
                moved |= _moved(passes.get(index - 1, {}), passes.get(index, {}))
            for name in moved:
                report.moving_in_last_passes[name] = report.moving_in_last_passes.get(name, 0) + 1
    for count, timestep in sorted(longest, reverse=True)[:10]:
        passes = outputs_by_step[timestep]
        report.longest.append({"timestep": timestep, "passes": count, "forced": forced[timestep],
                               "moved_in_last_pass": sorted(_moved(passes.get(count - 2, {}), passes.get(count - 1, {})))})
    report.histogram = dict(sorted(report.histogram.items()))
    report.moving_in_last_passes = dict(sorted(report.moving_in_last_passes.items(), key=lambda item: -item[1]))
    return report


def _moved(before: Dict[str, float], after: Dict[str, float]) -> Set[str]:
    """The outputs that moved by more than the convergence threshold from one pass to the next."""
    moved = set()
    for name, value in after.items():
        previous = before.get(name)
        if isinstance(value, (int, float)) and isinstance(previous, (int, float)) and abs(value - previous) > CONVERGENCE_THRESHOLD:
            moved.add(name)
    return moved


# ---------------------------------------------------------------------------------------------- static scan

#: The methods a step starts from.
STEP_ENTRY_POINTS = ("i_simulate", "i_save_state", "i_restore_state")


@dataclass
class StaticScan:
    """What the code a step can reach does, read from its source."""

    class_path: str
    methods: List[str] = field(default_factory=list)
    lines: int = 0
    self_writes: List[str] = field(default_factory=list)
    container_mutations: List[str] = field(default_factory=list)
    numpy_calls: List[str] = field(default_factory=list)
    round_calls: int = 0
    repository_uses: List[str] = field(default_factory=list)
    float_equalities: int = 0


class _StepVisitor(ast.NodeVisitor):
    """Collect, from one method's tree, its self calls, writes and the calls the scan counts."""

    MUTATORS = {"append", "extend", "insert", "pop", "remove", "clear", "update", "setdefault", "add", "discard"}

    def __init__(self) -> None:
        self.called: Set[str] = set()
        self.writes: Set[str] = set()
        self.mutations: Set[str] = set()
        self.numpy: Set[str] = set()
        self.rounds = 0
        self.repository: Set[str] = set()
        self.float_equalities = 0

    @staticmethod
    def _self_path(node: ast.AST) -> Optional[str]:
        parts = []
        while isinstance(node, (ast.Attribute, ast.Subscript)):
            if isinstance(node, ast.Attribute):
                parts.append(node.attr)
            node = node.value
        if isinstance(node, ast.Name) and node.id == "self" and parts:
            return ".".join(reversed(parts))
        return None

    def _target(self, target: ast.AST) -> None:
        if isinstance(target, (ast.Tuple, ast.List)):
            for element in target.elts:
                self._target(element)
            return
        path = self._self_path(target)
        if path is not None:
            self.writes.add(path + ("[...]" if isinstance(target, ast.Subscript) else ""))

    def visit_Assign(self, node: ast.Assign) -> None:  # noqa: N802  # pylint: disable=invalid-name
        """Note the attributes of ``self`` an assignment writes."""
        for target in node.targets:
            self._target(target)
        self.generic_visit(node)

    def visit_AugAssign(self, node: ast.AugAssign) -> None:  # noqa: N802  # pylint: disable=invalid-name
        """Note the attribute of ``self`` an augmented assignment writes."""
        self._target(node.target)
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:  # noqa: N802  # pylint: disable=invalid-name
        """Note the attribute of ``self`` an annotated assignment writes."""
        self._target(node.target)
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:  # noqa: N802  # pylint: disable=invalid-name
        """Note self calls, numpy calls, container mutations on ``self``, ``round`` and repository calls."""
        function = node.func
        if isinstance(function, ast.Attribute):
            owner = function.value
            if isinstance(owner, ast.Name) and owner.id == "self":
                self.called.add(function.attr)
            if isinstance(owner, ast.Name) and owner.id in ("np", "numpy"):
                self.numpy.add(f"np.{function.attr}")
            if function.attr in self.MUTATORS:
                path = self._self_path(owner)
                if path is not None:
                    self.mutations.add(f"{path}.{function.attr}()")
            if "repository" in function.attr.lower() or function.attr in ("get_entry", "set_entry", "get_dynamic_entry", "set_dynamic_entry"):
                self.repository.add(function.attr)
        if isinstance(function, ast.Name) and function.id == "round":
            self.rounds += 1
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:  # noqa: N802  # pylint: disable=invalid-name
        """Note a use of the simulation repository."""
        if "repository" in node.attr.lower():
            self.repository.add(node.attr)
        self.generic_visit(node)

    def visit_Compare(self, node: ast.Compare) -> None:  # noqa: N802  # pylint: disable=invalid-name
        """Count an exact comparison with a float constant."""
        if any(isinstance(op, (ast.Eq, ast.NotEq)) for op in node.ops):
            operands = [node.left, *node.comparators]
            if any(isinstance(operand, ast.Constant) and isinstance(operand.value, float) for operand in operands):
                self.float_equalities += 1
        self.generic_visit(node)


def static_scan(component_class: type) -> StaticScan:
    """Scan the code a step of ``component_class`` can reach (module docstring)."""
    scan = StaticScan(class_path=f"{component_class.__module__}.{component_class.__qualname__}")
    queue = list(STEP_ENTRY_POINTS)
    seen: Set[str] = set()
    writes: Set[str] = set()
    mutations: Set[str] = set()
    numpy: Set[str] = set()
    repository: Set[str] = set()
    while queue:
        name = queue.pop()
        if name in seen:
            continue
        seen.add(name)
        function = inspect.getattr_static(component_class, name, None)
        function = getattr(function, "__func__", function)
        if not inspect.isfunction(function) or function.__module__ in ("hisim.component", "hisim.dynamic_component"):
            continue
        try:
            source = textwrap.dedent(inspect.getsource(function))
        except (OSError, TypeError):
            continue
        visitor = _StepVisitor()
        visitor.visit(ast.parse(source))
        scan.methods.append(f"{function.__qualname__}")
        scan.lines += len(source.splitlines())
        writes |= visitor.writes
        mutations |= visitor.mutations
        numpy |= visitor.numpy
        repository |= visitor.repository
        scan.round_calls += visitor.rounds
        scan.float_equalities += visitor.float_equalities
        queue.extend(called for called in visitor.called if called not in seen)
    scan.self_writes = sorted(writes)
    scan.container_mutations = sorted(mutations)
    scan.numpy_calls = sorted(numpy)
    scan.repository_uses = sorted(repository)
    scan.methods.sort()
    return scan
