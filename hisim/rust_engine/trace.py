"""Record what chosen components do in every call of a run, replay it, and find where two runs part.

**Recording.** ``HISIM_TRACE_COMPONENTS`` names the components to trace, by class name or component name, comma
separated (for example ``MoreAdvancedHeatPumpHPLib``); ``HISIM_TRACE_STEPS`` limits it to a range of timesteps,
``first:last`` inclusive (all by default). :func:`install` wraps those components' wrappers, and each traced component
gets one file, ``<result directory>/traces/<component name>.jsonl.gz``, one JSON object per line:

- ``header``: the component's name and class, its input and output names in their order, and, when a Rust twin is
  registered for its class, the twin's hand-over (:mod:`hisim.rust_engine.twins`);
- ``save`` and ``restore``: the simulator saved or restored the component's state, with the timestep;
- ``call``: one ``i_simulate`` — the timestep, the pass within it (0, 1, ...), ``force_convergence``, every input's
  value by name, the state before and after (:class:`~hisim.rust_engine.snapshot.StateSnapshot`), every output's
  value after the call and the names of those the call set.

Floats are written with ``repr``, so a trace holds every value bit for bit. Tracing costs nothing for an untraced
component and slows a traced one by its snapshots; a week at 900 s of one heat pump is a few MB.

**Replay** (:func:`replay`) feeds a trace's calls one by one to an implementation, the Python component or its twin,
from the recorded state, and compares its outputs and next state with the recorded ones. Replaying a trace on the
component that recorded it must reproduce every call; if it does not, the component depends on state the snapshot
misses, and the save/restore premise of the simulator does not hold for it.

**Diff** (:func:`first_divergence`, ``python -m hisim.rust_engine diff-traces A B``) finds the first call where two
traces of the same component disagree, for example a Python run and a mixed-mode run with a Rust twin.
"""

import gzip
import itertools
import json
import math
import os
import random
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Sequence, Set, Tuple

from hisim.rust_engine.snapshot import StateSnapshot

COMPONENTS_VARIABLE = "HISIM_TRACE_COMPONENTS"
STEPS_VARIABLE = "HISIM_TRACE_STEPS"


@dataclass
class TraceSelection:
    """Which components and timesteps to trace, read from the environment."""

    names: Tuple[str, ...]
    first_timestep: int = 0
    last_timestep: Optional[int] = None

    @classmethod
    def from_environment(cls) -> Optional["TraceSelection"]:
        """The selection ``HISIM_TRACE_COMPONENTS`` and ``HISIM_TRACE_STEPS`` describe, or None when nothing is traced.

        Raises:
            ValueError: If ``HISIM_TRACE_STEPS`` is not ``first:last``.
        """
        names = tuple(name.strip() for name in os.environ.get(COMPONENTS_VARIABLE, "").split(",") if name.strip())
        if not names:
            return None
        steps = os.environ.get(STEPS_VARIABLE, "").strip()
        if not steps:
            return cls(names)
        first, _, last = steps.partition(":")
        try:
            return cls(names, int(first or 0), int(last) if last else None)
        except ValueError as error:
            raise ValueError(f"{STEPS_VARIABLE} must be 'first:last', got {steps!r}.") from error

    def wants(self, component: Any) -> bool:
        """Whether the component is traced, by its class name or its component name; ``*`` traces every component."""
        return "*" in self.names or type(component).__name__ in self.names or getattr(component, "component_name", None) in self.names

    def covers(self, timestep: int) -> bool:
        """Whether the timestep lies in the traced range."""
        return timestep >= self.first_timestep and (self.last_timestep is None or timestep <= self.last_timestep)


class _RecordingValues:
    """A ``SingleTimeStepValues`` stand-in that notes which outputs a call sets and passes everything else through."""

    def __init__(self, values: Any) -> None:
        self._values = values
        self.set_names: List[str] = []

    def set_output_value(self, output: Any, value: float) -> None:
        """Set the output and note its name."""
        self.set_names.append(output.field_name)
        self._values.set_output_value(output, value)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._values, name)


def state_of(component: Any) -> Dict[str, Any]:
    """The component's state: its twin's in mixed mode (:mod:`hisim.rust_engine.twins`), else its snapshot."""
    shim = getattr(component, "rust_twin", None)
    return dict(shim.twin.get_state()) if shim is not None else StateSnapshot.take(component)


class TraceRecorder:
    """The recorder of one component, wrapped around its component wrapper (module docstring)."""

    def __init__(self, wrapper: Any, selection: TraceSelection, directory: Path, header_extra: Dict[str, Any]) -> None:
        self.wrapper = wrapper
        self.component = wrapper.my_component
        self.selection = selection
        self.path = directory / f"{self.component.component_name}.jsonl.gz"
        directory.mkdir(parents=True, exist_ok=True)
        self.file = gzip.open(self.path, "wt", encoding="utf-8")  # pylint: disable=consider-using-with
        self.timestep = -1
        self.pass_index = 0
        #: The state when tracing starts; every call records only the paths that differ from it (:func:`read` puts the
        #: whole state back together), so a year-long table the component holds is written once.
        self.baseline = state_of(self.component)
        self._write(
            {
                "event": "header",
                "component": self.component.component_name,
                "class": f"{type(self.component).__module__}.{type(self.component).__qualname__}",
                "input_names": [component_input.field_name for component_input in self.component.inputs],
                "output_names": [output.field_name for output in self.component.outputs],
                "baseline": self.baseline,
                **header_extra,
            }
        )
        self._calculate = wrapper.calculate_component
        self._save = wrapper.save_state
        self._restore = wrapper.restore_state
        wrapper.calculate_component = self.calculate_component
        wrapper.save_state = self.save_state
        wrapper.restore_state = self.restore_state

    def _write(self, record: Dict[str, Any]) -> None:
        self.file.write(json.dumps(record, allow_nan=True) + "\n")

    def save_state(self) -> None:
        """Save the component's state and note it."""
        self._save()
        self.timestep += 1
        self.pass_index = 0
        if self.selection.covers(self.timestep):
            self._write({"event": "save", "timestep": self.timestep})

    def restore_state(self) -> None:
        """Restore the component's state and note it."""
        self._restore()
        if self.selection.covers(self.timestep):
            self._write({"event": "restore", "timestep": self.timestep})

    def calculate_component(self, timestep: int, single_time_step_values: Any, force_convergence: bool) -> None:
        """Run the component's step and record it, when the timestep is traced."""
        self.timestep = timestep
        if not self.selection.covers(timestep):
            self._calculate(timestep, single_time_step_values, force_convergence)
            return
        inputs = {
            component_input.field_name: single_time_step_values.get_input_value(component_input)
            for component_input in self.component.inputs
        }
        state_before = state_of(self.component)
        recording = _RecordingValues(single_time_step_values)
        self._calculate(timestep, recording, force_convergence)
        self._write(
            {
                "event": "call",
                "timestep": timestep,
                "pass": self.pass_index,
                "force_convergence": force_convergence,
                "inputs": inputs,
                "state_before": self._delta(state_before),
                "state_after": self._delta(state_of(self.component)),
                "outputs": {output.field_name: single_time_step_values.values[output.global_index] for output in self.component.outputs},
                "set": recording.set_names,
            }
        )
        self.pass_index += 1

    def _delta(self, state: Dict[str, Any]) -> Dict[str, Any]:
        """The paths of a state that differ from the baseline."""
        return {key: value for key, value in state.items() if key not in self.baseline or not same_value(value, self.baseline[key])}

    def close(self) -> None:
        """Close the trace file."""
        if not self.file.closed:
            self.file.close()


_RECORDERS: List[TraceRecorder] = []


def install(wrapped_components: Sequence[Any], result_directory: str, header_extra: Callable[[Any], Dict[str, Any]]) -> List[Path]:
    """Wrap the traced components of a run; return their trace files. Does nothing when nothing is traced.

    Args:
        wrapped_components: The simulator's component wrappers.
        result_directory: The run's result directory; the traces go to its ``traces`` directory.
        header_extra: What to add to a component's header, such as its twin's hand-over.
    """
    selection = TraceSelection.from_environment()
    if selection is None:
        return []
    directory = Path(result_directory) / "traces"
    recorders = [
        TraceRecorder(wrapper, selection, directory, header_extra(wrapper.my_component))
        for wrapper in wrapped_components
        if selection.wants(wrapper.my_component)
    ]
    _RECORDERS.extend(recorders)
    return [recorder.path for recorder in recorders]


def close_all() -> None:
    """Close every open trace file; the simulator calls it after the last timestep."""
    while _RECORDERS:
        _RECORDERS.pop().close()


# ---------------------------------------------------------------------------------------------- reading and replay


def read(path: Path) -> Iterator[Dict[str, Any]]:
    """The records of a trace file, in order, every call's state whole again.

    A call records only the state paths that differ from the header's ``baseline``; here they are laid over it. A
    trace without a baseline (written before it existed) records whole states and is read as it is.
    """
    baseline: Dict[str, Any] = {}
    with gzip.open(path, "rt", encoding="utf-8") as file:
        for line in file:
            record = json.loads(line)
            if record["event"] == "header":
                baseline = record.get("baseline", {})
            elif record["event"] == "call" and baseline:
                record["state_before"] = {**baseline, **record["state_before"]}
                record["state_after"] = {**baseline, **record["state_after"]}
            yield record


def same_value(a: Any, b: Any) -> bool:
    """Whether two snapshot values are the same: floats bit for bit (NaN equal to NaN), lists element by element."""
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(same_value(x, y) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(same_value(a[key], b[key]) for key in a)
    return same_float(a, b)


def same_float(a: Any, b: Any, rel_tol: float = 0.0, abs_tol: float = 0.0) -> bool:
    """Whether two values agree: bit-identical floats (NaN equal to NaN), or within the tolerances when given."""
    if isinstance(a, bool) or isinstance(b, bool) or not isinstance(a, (int, float)) or not isinstance(b, (int, float)):
        return bool(a == b)
    a, b = float(a), float(b)
    if math.isnan(a) or math.isnan(b):
        return math.isnan(a) and math.isnan(b)
    if struct.pack("<d", a) == struct.pack("<d", b):
        return True
    return bool((rel_tol > 0.0 or abs_tol > 0.0) and math.isclose(a, b, rel_tol=rel_tol, abs_tol=abs_tol))


def mutable_keys(path: Path) -> List[str]:
    """The state paths whose value changes anywhere in a trace: the state a twin must reproduce.

    A path counts when a call changes it, and also when it differs between calls, as a value ``i_save_state`` sets
    between steps does (the step-start state of an explicit-state controller).
    """
    first: Dict[str, Any] = {}
    changed: Set[str] = set()
    for record in read(path):
        if record["event"] == "call":
            for state in (record["state_before"], record["state_after"]):
                for key, value in state.items():
                    if key not in first:
                        first[key] = value
                    elif key not in changed and not same_value(first[key], value):
                        changed.add(key)
    return sorted(changed)


@dataclass
class ReplayMismatch:
    """One call whose replay disagreed with the trace."""

    timestep: int
    pass_index: int
    what: str
    expected: Any
    got: Any


@dataclass
class ReplayResult:
    """What a replay found: how many calls it replayed and the first mismatches."""

    calls: int = 0
    mismatches: List[ReplayMismatch] = field(default_factory=list)
    mismatching_calls: int = 0

    @property
    def passed(self) -> bool:
        """Whether every replayed call agreed."""
        return self.mismatching_calls == 0


class ReplayTarget:
    """What :func:`replay` drives: set the state, run one call, read the outputs and the state.

    :class:`PythonReplayTarget` drives a Python component; a twin's target is in :mod:`hisim.rust_engine.twins`.
    """

    def set_state(self, state: Dict[str, Any], keys: Sequence[str]) -> None:
        """Set the implementation's state to the recorded one, for the given paths."""
        raise NotImplementedError

    def call(self, timestep: int, inputs: Dict[str, float], force_convergence: bool) -> Dict[str, Optional[float]]:
        """Run one ``i_simulate`` with these inputs; return the outputs it set by name."""
        raise NotImplementedError

    def get_state(self, keys: Sequence[str]) -> Dict[str, Any]:
        """The implementation's state, for the given paths."""
        raise NotImplementedError

    def save_state(self) -> None:
        """``i_save_state``, for the replay in order (:func:`replay_in_order`)."""
        raise NotImplementedError

    def restore_state(self) -> None:
        """``i_restore_state``, for the replay in order (:func:`replay_in_order`)."""
        raise NotImplementedError


class PythonReplayTarget(ReplayTarget):
    """A Python component as a replay target, its inputs fed from fake outputs."""

    def __init__(self, component: Any, connected_inputs: Optional[Sequence[bool]] = None) -> None:
        """Feed every input the recorded run had wired from a fake output of its own, and number the outputs after them.

        An input the run left unwired (``connected_inputs``, as a hand-over states it; every input wired when None)
        stays unwired here too: it reads 0.0, as the simulator's unconnected input does, and a step that asks whether
        it is wired (``source_output is None``) takes the branch the run took.

        Raises:
            ValueError: If ``connected_inputs`` does not have one flag per input.
        """
        from hisim import component as cp  # pylint: disable=import-outside-toplevel
        from hisim import loadtypes as lt  # pylint: disable=import-outside-toplevel
        from hisim.config import ComponentID  # pylint: disable=import-outside-toplevel

        self.component = component
        self.fakes: Dict[str, Any] = {}
        index = 0
        wired = [True] * len(component.inputs) if connected_inputs is None else list(connected_inputs)
        if len(wired) != len(component.inputs):
            raise ValueError(f"{len(wired)} connection flags for the {len(component.inputs)} inputs of {component.component_name}.")
        for component_input, connected in zip(component.inputs, wired):
            if not connected:
                component_input.source_output = None
                continue
            # A fake keeps the load type, unit and energy port of the output the input reads, if any: a component may
            # derive something from them (the electricity meter's factor of each input).
            source = component_input.source_output
            fake = cp.ComponentOutput("ReplayInput", component_input.field_name, lt.LoadTypes.ANY if source is None else source.load_type,
                                      lt.Units.ANY if source is None else source.unit, component_id=ComponentID("ReplayInput"),
                                      energy_port=None if source is None else source.energy_port)
            fake.global_index = index
            component_input.source_output = fake
            self.fakes[component_input.field_name] = fake
            index += 1
        for output in component.outputs:
            output.global_index = index
            index += 1
        self.values = cp.SingleTimeStepValues(index)

    def set_state(self, state: Dict[str, Any], keys: Sequence[str]) -> None:
        StateSnapshot.restore(self.component, state, keys)

    def call(self, timestep: int, inputs: Dict[str, float], force_convergence: bool) -> Dict[str, Optional[float]]:
        for name, fake in self.fakes.items():
            self.values.values[fake.global_index] = inputs.get(name, 0.0)
        recording = _RecordingValues(self.values)
        self.component.i_simulate(timestep, recording, force_convergence)
        return {name: self.values.values[output.global_index]
                for output in self.component.outputs for name in [output.field_name] if name in recording.set_names}

    def get_state(self, keys: Sequence[str]) -> Dict[str, Any]:
        snapshot = StateSnapshot.take(self.component)
        return {key: snapshot.get(key) for key in keys}

    def save_state(self) -> None:
        self.component.i_save_state()

    def restore_state(self) -> None:
        self.component.i_restore_state()


def agree(a: Any, b: Any, rel_tol: float = 0.0, abs_tol: float = 0.0) -> bool:
    """:func:`same_float` that also compares lists and dicts element by element."""
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(agree(x, y, rel_tol, abs_tol) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(agree(a[key], b[key], rel_tol, abs_tol) for key in a)
    return same_float(a, b, rel_tol, abs_tol)


def replay(path: Path, target: ReplayTarget, rel_tol: float = 0.0, abs_tol: float = 0.0, show: int = 10,
           keys: Optional[Sequence[str]] = None, shuffle_seed: Optional[int] = None) -> ReplayResult:
    """Replay every call of a trace on a target and compare it with the recording.

    Each call starts from the recorded state before it (the paths of :func:`mutable_keys` unless ``keys`` names
    others), so a mismatch stays local to its call instead of carrying into the rest of the trace. With
    ``shuffle_seed`` the calls run in a random order: a step that is a function of its recorded state and inputs
    agrees in any order, while one that depends on something the snapshot does not hold (a history-dependent cache,
    an attribute it cannot see) disagrees, and the first mismatches name the calls.

    Args:
        path: The trace file.
        target: The implementation to drive.
        rel_tol: Relative tolerance; 0 asks for bit-identical values.
        abs_tol: Absolute tolerance.
        show: How many mismatches to keep.
        keys: The state paths to set and compare.
        shuffle_seed: Replay in a random order drawn with this seed; in the recorded order when None.

    Returns:
        The calls replayed and the mismatches found.
    """
    keys = mutable_keys(path) if keys is None else list(keys)
    result = ReplayResult()
    records: Iterable[Dict[str, Any]] = (record for record in read(path) if record["event"] == "call")
    if shuffle_seed is not None:
        records = list(records)
        random.Random(shuffle_seed).shuffle(records)  # type: ignore[arg-type]
    for record in records:
        result.calls += 1
        target.set_state(record["state_before"], [key for key in keys if key in record["state_before"]])
        outputs: Dict[str, Any]
        try:
            outputs = dict(target.call(record["timestep"], record["inputs"], record["force_convergence"]))
        except Exception as error:  # pylint: disable=broad-except
            outputs = {"<raised>": f"{type(error).__name__}: {error}"}
        mismatches = [
            ReplayMismatch(record["timestep"], record["pass"], f"output {name}", record["outputs"].get(name), outputs.get(name))
            for name in sorted(set(record["set"]) | set(outputs))
            if not agree(record["outputs"].get(name) if name in record["set"] else None, outputs.get(name), rel_tol, abs_tol)
        ]
        state = target.get_state(keys)
        mismatches += [
            ReplayMismatch(record["timestep"], record["pass"], f"state {key}", record["state_after"].get(key), state.get(key))
            for key in keys
            if key in record["state_after"] and not agree(record["state_after"][key], state.get(key), rel_tol, abs_tol)
        ]
        if mismatches:
            result.mismatching_calls += 1
            result.mismatches.extend(mismatches[: max(0, show - len(result.mismatches))])
    return result


def replay_in_order(path: Path, target: ReplayTarget, rel_tol: float = 0.0, abs_tol: float = 0.0, show: int = 10) -> ReplayResult:
    """Replay a whole trace in its recorded order, saves and restores included, and compare the outputs of every call.

    The target starts as built and carries its own state from call to call; nothing is set from the recording. This is
    the check of a whole component (:mod:`hisim.rust_engine.twins`): built from the configuration of the traced run,
    it must give every recorded output, so the trace must start at the run's first timestep. The first mismatching
    call is where the two part; every later one may follow from it.

    Args:
        path: The trace file, recorded from the run's first timestep.
        target: The implementation to drive, as built.
        rel_tol: Relative tolerance; 0 asks for bit-identical values.
        abs_tol: Absolute tolerance.
        show: How many mismatches to keep.

    Returns:
        The calls replayed and the mismatches found.

    Raises:
        ValueError: If the trace does not start at timestep 0.
    """
    result = ReplayResult()
    for record in read(path):
        event = record["event"]
        if event == "save":
            target.save_state()
        elif event == "restore":
            target.restore_state()
        elif event == "call":
            if result.calls == 0 and record["timestep"] != 0:
                raise ValueError(f"{path} starts at timestep {record['timestep']}; a replay in order needs the run from its first timestep.")
            result.calls += 1
            outputs: Dict[str, Any]
            try:
                outputs = dict(target.call(record["timestep"], record["inputs"], record["force_convergence"]))
            except Exception as error:  # pylint: disable=broad-except
                outputs = {"<raised>": f"{type(error).__name__}: {error}"}
            mismatches = [
                ReplayMismatch(record["timestep"], record["pass"], f"output {name}", record["outputs"].get(name), outputs.get(name))
                for name in sorted(set(record["set"]) | set(outputs))
                if not agree(record["outputs"].get(name) if name in record["set"] else None, outputs.get(name), rel_tol, abs_tol)
            ]
            if mismatches:
                result.mismatching_calls += 1
                result.mismatches.extend(mismatches[: max(0, show - len(result.mismatches))])
    return result


def first_divergence(path_a: Path, path_b: Path, rel_tol: float = 0.0, abs_tol: float = 0.0) -> Optional[str]:
    """Describe the first call where two traces of the same component disagree, or return None when none does.

    The calls are paired in order; a disagreement is a different timestep, pass or ``force_convergence``, an input, an
    output or a state value that differs, or one trace ending before the other.
    """
    calls_a = (record for record in read(path_a) if record["event"] == "call")
    calls_b = (record for record in read(path_b) if record["event"] == "call")
    for number, (a, b) in enumerate(itertools.zip_longest(calls_a, calls_b)):
        if a is None or b is None:
            return f"call {number}: the {'first' if a is None else 'second'} trace ends here, the other goes on"
        where = f"call {number} (timestep {a['timestep']}, pass {a['pass']})"
        for key in ("timestep", "pass", "force_convergence"):
            if a[key] != b[key]:
                return f"{where}: {key} {a[key]!r} against {b[key]!r}"
        for section, label in (("inputs", "input"), ("outputs", "output"), ("state_after", "state after")):
            for key in sorted(set(a[section]) | set(b[section])):
                if not same_float(a[section].get(key), b[section].get(key), rel_tol, abs_tol):
                    return f"{where}: {label} {key} = {a[section].get(key)!r} against {b[section].get(key)!r}"
    return None
