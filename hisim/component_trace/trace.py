"""Record what chosen components do in every call of a run, replay it, and find where two runs part.

**Recording.** ``SimulationParameters.component_trace``
(:class:`~hisim.simulationparameters.ComponentTraceSettings`) names the components to trace, by class name or
component name (for example ``MoreAdvancedHeatPumpHPLib``, or ``*`` for all), and optionally a range of timesteps,
``first_timestep`` to ``last_timestep`` inclusive; a name that matches no component of the run is warned about. When
it is set, the simulator calls :meth:`ComponentTrace.install`, which wraps those components' wrappers, and closes the
returned :class:`ComponentTrace` when its loop ends or raises. Each traced component gets one file,
``<result directory>/traces/<component name>.jsonl.gz``, one record per line:

- ``header``: the component's name and class, its input and output names in their order, the inputs the run left
  unconnected (``unconnected_inputs``; a call records 0.0 for them, which is what ``get_input_value`` returns), and the
  state when tracing starts (``baseline``; every call records only the paths that differ from it, and
  ``{"__absent__": true}`` for a path of the baseline that its state does not have);
- ``save`` and ``restore``: the simulator saved or restored the component's state, with the timestep;
- ``call``: one ``i_simulate`` — the timestep, the pass within it (0, 1, ...), ``force_convergence``, every input's
  value by name, the state before and after (:class:`~hisim.component_trace.snapshot.StateSnapshot`), every output's
  value after the call and the names of those the call set; and, only where the call read its component's own outputs
  before it set them, ``previous_outputs``, the values of the pass before that it found there;
- ``end``: the last record, written when the simulator closes the traces, also when the run raised: ``calls`` counts the
  call records, and ``complete`` is false when the run stopped with an exception. A file without it was cut off (the
  process was killed), and :func:`read` refuses it.

**The dialect.** Each line is one JSON object as Python's ``json`` module writes it by default (``allow_nan=True``):
a float is written with ``repr``, so a trace holds every value bit for bit, and a NaN or an infinity is the bare token
``NaN``, ``Infinity`` or ``-Infinity``. Strict JSON has no such tokens and a strict parser refuses them; Python's
``json.loads`` (and :func:`read`) reads them back, any other reader must accept them or replace them before parsing.
Tracing costs nothing for an untraced component and slows a traced one by its snapshots; a week at 900 s of one heat
pump is a few MB.

**Replay** (:func:`replay`, :func:`replay_in_order`) feeds a trace's calls one by one to an implementation, the Python
component or, later, its Rust twin (``roadmap/rust_ideas/renovisor_rust_engine_spec.md``). :func:`replay` starts every
call from the recorded state and compares the outputs and the next state; :func:`replay_in_order` lets the target
carry its own state and compares the outputs only. Replaying a trace on the component that recorded it
(:meth:`PythonReplayTarget.for_trace`) must reproduce every call. Where a call read its component's own
outputs of the pass before, as the heat distribution system does behind a buffer, :func:`replay` sets those recorded
values too (:meth:`ReplayTarget.set_previous_outputs`). A call that is not reproduced has one of two causes: the
component depends on something the trace does not hold (an attribute whose name starts with ``_``, a container the
snapshot leaves out, a value outside the component), so the simulator's save/restore premise may not hold for it; or
the target does not call the component as the run did, for example one that feeds an input the run left unconnected.

**Diff** (:func:`first_divergence`, ``python -m hisim.component_trace diff-traces A B``) finds the first call where two
traces of the same component disagree, for example two runs before and after a change to the component.

What is not here: a ``replay`` command, the audit of every class (``HISIM_TRACE_AUDIT``) and the hand-over to the Rust
twins live on the engine branch (#1307), which also still selects the traced components by environment variables
until it is rebased; here a replay is a call of the functions below.
"""

import gzip
import itertools
import json
import math
import random
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, ClassVar, Dict, Iterable, Iterator, List, Optional, Sequence, Set

from hisim import log
from hisim.component_trace.snapshot import StateSnapshot
from hisim.simulationparameters import ComponentTraceSettings


class _RecordingValues:
    """A ``SingleTimeStepValues`` stand-in that notes which outputs a call sets, and which it reads before it sets them.

    Everything else passes through.
    """

    def __init__(self, values: Any) -> None:
        self._values = values
        self.set_names: List[str] = []
        self.previous_outputs: Dict[str, float] = {}

    def get_output_value(self, output: Any) -> float:
        """Return what the output holds and, while the call has not set it, note it as a value of the pass before."""
        value: float = self._values.get_output_value(output)
        if output.field_name not in self.set_names:
            self.previous_outputs[output.field_name] = value
        return value

    def set_output_value(self, output: Any, value: float) -> None:
        """Set the output and note its name."""
        self.set_names.append(output.field_name)
        self._values.set_output_value(output, value)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._values, name)


def state_of(component: Any) -> Dict[str, Any]:
    """The component's state, as its snapshot (:class:`~hisim.component_trace.snapshot.StateSnapshot`)."""
    return StateSnapshot.take(component)


class TraceRecorder:
    """The recorder of one component, wrapped around its component wrapper (module docstring)."""

    #: Recorded for a path of the baseline that the state of a call does not have, such as the timer of a start-up that ended.
    ABSENT: ClassVar[Dict[str, bool]] = {"__absent__": True}

    def __init__(self, wrapper: Any, settings: ComponentTraceSettings, directory: Path, header_extra: Dict[str, Any]) -> None:
        """Open the component's trace file, write its header and wrap the wrapper's step, save and restore."""
        self.wrapper = wrapper
        self.component = wrapper.my_component
        self.settings = settings
        self.path = directory / f"{self.component.component_name}.jsonl.gz"
        self.timestep = -1
        self.pass_index = 0
        #: The call records written so far; the end record states it.
        self.calls = 0
        #: The state when tracing starts; every call records only the paths that differ from it (:func:`read` puts the
        #: whole state back together), so a value that no call changes, a prepared table of up to
        #: :attr:`~hisim.component_trace.snapshot.StateSnapshot.MAXIMUM_CONTAINER_LENGTH` numbers for example, is written
        #: once, in the header. Longer tables are never written: the snapshot leaves them out.
        self.baseline = state_of(self.component)
        directory.mkdir(parents=True, exist_ok=True)
        self.file = gzip.open(self.path, "wt", encoding="utf-8")  # pylint: disable=consider-using-with
        try:
            self._write(
                {
                    "event": "header",
                    "component": self.component.component_name,
                    "class": f"{type(self.component).__module__}.{type(self.component).__qualname__}",
                    "input_names": [component_input.field_name for component_input in self.component.inputs],
                    "unconnected_inputs": [
                        component_input.field_name for component_input in self.component.inputs if component_input.source_output is None
                    ],
                    "output_names": [output.field_name for output in self.component.outputs],
                    "baseline": self.baseline,
                    **header_extra,
                }
            )
        except Exception:
            self.file.close()
            raise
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
        if self.settings.covers(self.timestep):
            self._write({"event": "save", "timestep": self.timestep})

    def restore_state(self) -> None:
        """Restore the component's state and note it."""
        self._restore()
        if self.settings.covers(self.timestep):
            self._write({"event": "restore", "timestep": self.timestep})

    def calculate_component(self, timestep: int, single_time_step_values: Any, force_convergence: bool) -> None:
        """Run the component's step and record it, when the timestep is traced."""
        self.timestep = timestep
        if not self.settings.covers(timestep):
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
                **({"previous_outputs": recording.previous_outputs} if recording.previous_outputs else {}),
            }
        )
        self.calls += 1
        self.pass_index += 1

    def _delta(self, state: Dict[str, Any]) -> Dict[str, Any]:
        """The paths of a state that differ from the baseline, those it lacks marked :attr:`ABSENT`."""
        delta = {key: value for key, value in state.items() if key not in self.baseline or not agree(value, self.baseline[key])}
        return {**delta, **{key: self.ABSENT for key in self.baseline if key not in state}}

    @classmethod
    def laid_over(cls, baseline: Dict[str, Any], delta: Dict[str, Any]) -> Dict[str, Any]:
        """The state a call recorded: the baseline with the paths of :meth:`_delta` changed, added or taken out."""
        return {key: value for key, value in {**baseline, **delta}.items() if value != cls.ABSENT}

    def close(self, complete: bool = True) -> None:
        """Write the end record and close the trace file; a second call does nothing.

        Args:
            complete: False when the run stopped with an exception, so the trace ends before the run's last step.
        """
        if self.file.closed:
            return
        try:
            self._write({"event": "end", "calls": self.calls, "complete": complete})
        finally:
            self.file.close()


class ComponentTrace:
    """The trace recorders of one run: built by :meth:`install`, held by the simulator and closed by :meth:`close`.

    The simulator builds it only when ``SimulationParameters.component_trace`` is set; a run without the setting never
    imports this package. Example of the call site::

        traces = ComponentTrace.install(simulator, settings)
        try:
            ...  # the timestep loop
        finally:
            traces.close(complete=loop_completed)
    """

    def __init__(self) -> None:
        """No recorder yet; :meth:`install` and :meth:`install_on` add them."""
        self.recorders: List[TraceRecorder] = []

    @property
    def paths(self) -> List[Path]:
        """The trace files, one per traced component, in the order the components were added."""
        return [recorder.path for recorder in self.recorders]

    @classmethod
    def install(cls, simulator: Any, settings: ComponentTraceSettings) -> "ComponentTrace":
        """Wrap the traced components of a connected simulator; each trace header names the implementation ``python``.

        Args:
            simulator: The simulator, its components connected.
            settings: The components and timesteps to record.

        Returns:
            The recorders, for the simulator to close when its loop ends or raises.

        Raises:
            ValueError: If the step range starts after the run's last timestep (:meth:`install_on`).
        """

        def header_extra(component: Any) -> Dict[str, Any]:  # pylint: disable=unused-argument
            return {"implementation": "python"}

        parameters = simulator.simulation_parameters
        traces = cls.install_on(simulator.wrapped_components, settings, parameters.result_directory, header_extra, parameters.timesteps)
        for path in traces.paths:
            log.information(f"Tracing to {path}")
        return traces

    @classmethod
    def install_on(cls, wrapped_components: Sequence[Any], settings: ComponentTraceSettings, result_directory: str,
                   header_extra: Callable[[Any], Dict[str, Any]], timesteps: Optional[int] = None) -> "ComponentTrace":
        """Wrap the traced components among these wrappers; their traces go to ``<result_directory>/traces/``.

        A name in ``component_trace.components`` that matches no component is logged as a warning naming the run's
        classes and components, since the run would otherwise finish without the trace it was meant to write. When
        building a recorder raises, the recorders built before it are closed, marked incomplete, before the error goes
        on, so no file is left open.

        Args:
            wrapped_components: The simulator's component wrappers.
            settings: The components and timesteps to record.
            result_directory: The run's result directory.
            header_extra: What to add to a component's header.
            timesteps: The run's number of timesteps; a step range that starts after the last one is refused.

        Returns:
            The recorders.

        Raises:
            ValueError: If ``settings.first_timestep`` lies after the run's last timestep.
        """
        first_timestep = settings.first_timestep or 0
        if timesteps is not None and first_timestep >= timesteps:
            raise ValueError(
                f"component_trace.first_timestep is {first_timestep}, but the run has {timesteps} timesteps (0 to {timesteps - 1})."
            )
        components = [wrapper.my_component for wrapper in wrapped_components]
        for name in settings.unmatched(components):
            log.warning(
                f"component_trace.components names {name!r}, which is neither the class nor the name of a component of this run, "
                f"so it traces nothing. The classes are {sorted({type(component).__name__ for component in components})}, "
                f"the components {sorted(str(getattr(component, 'component_name', '')) for component in components)}."
            )
        directory = Path(result_directory) / "traces"
        traces = cls()
        try:
            for wrapper in wrapped_components:
                if settings.wants(wrapper.my_component):
                    traces.recorders.append(TraceRecorder(wrapper, settings, directory, header_extra(wrapper.my_component)))
        except Exception:
            traces.close(complete=False)
            raise
        return traces

    def close(self, complete: bool = True) -> None:
        """Close every open trace file, each with its end record; the simulator calls it when its loop ends or raises.

        Every recorder is closed even when closing one raises; the first error is raised after the last is closed.

        Args:
            complete: False when the run stopped with an exception (:meth:`TraceRecorder.close`).
        """
        errors: List[Exception] = []
        while self.recorders:
            try:
                self.recorders.pop().close(complete)
            except Exception as error:  # pylint: disable=broad-except
                errors.append(error)
        if errors:
            raise errors[0]


# ---------------------------------------------------------------------------------------------- reading and replay


class TraceReadError(ValueError):
    """A trace file that cannot be read as a trace: missing, not gzip, cut off, not JSON, or holding no calls."""


def read(path: Path) -> Iterator[Dict[str, Any]]:
    """The records of a trace file, in order, every call's state whole again.

    A call records only the state paths that differ from the header's ``baseline``; here they are laid over it. The
    last record is the end record (module docstring); a file that ends without it was cut off and is refused once the
    records before the cut have been yielded.

    Raises:
        TraceReadError: If the file is missing or unreadable, not gzip, cut off, a line is not JSON or not a record,
            or the end record is missing. The message starts with the file's path.
    """
    baseline: Dict[str, Any] = {}
    ended = False
    try:
        with gzip.open(path, "rt", encoding="utf-8") as file:
            for line in file:
                record = json.loads(line)
                if record["event"] == "header":
                    baseline = record.get("baseline", {})
                elif record["event"] == "call":
                    record["state_before"] = TraceRecorder.laid_over(baseline, record["state_before"])
                    record["state_after"] = TraceRecorder.laid_over(baseline, record["state_after"])
                elif record["event"] == "end":
                    ended = True
                yield record
    except (OSError, EOFError, json.JSONDecodeError, KeyError, TypeError) as error:
        raise TraceReadError(f"{path}: cannot be read as a trace ({type(error).__name__}: {error}).") from error
    if not ended:
        raise TraceReadError(f"{path}: ends without its end record, so the process stopped before it closed the trace.")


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
                    elif key not in changed and not agree(first[key], value):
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
        """Whether every replayed call agreed; the replays refuse a trace without calls, so at least one did."""
        return self.calls > 0 and self.mismatching_calls == 0


class ReplayTarget:
    """What :func:`replay` drives: set the state, run one call, read the outputs and the state.

    :class:`PythonReplayTarget` drives a Python component; a Rust twin brings a target of its own.
    """

    def set_state(self, state: Dict[str, Any], keys: Sequence[str]) -> None:
        """Set the implementation's state to the recorded one, for the given paths."""
        raise NotImplementedError

    def set_previous_outputs(self, previous_outputs: Dict[str, float]) -> None:
        """Set the outputs the next call reads before it sets them; called only for a record that names some."""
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
    """A Python component as a replay target, its connected inputs fed from fake outputs.

    The target rewires the component it is given, so it is meant for a component whose run is over. Build it with
    :meth:`for_trace`, which leaves unconnected exactly the inputs the traced run left unconnected: a step that tests
    whether an input is wired (an unconnected requested part-load ratio means 1.0, a wired one reading 0.0 means 0.0)
    then takes the branch it took in the run.
    """

    def __init__(self, component: Any, unconnected_inputs: Optional[Iterable[str]] = None) -> None:
        """Feed every connected input of the component from a fake output of its own, and number the outputs after them.

        Args:
            component: The component to drive.
            unconnected_inputs: The inputs to leave unconnected, by name; by default those the component has
                unconnected now. A trace's header names those of its run (:meth:`for_trace`).
        """
        from hisim import (
            component as cp,  # pylint: disable=import-outside-toplevel
            loadtypes as lt,  # pylint: disable=import-outside-toplevel
        )
        from hisim.config import ComponentID  # pylint: disable=import-outside-toplevel

        self.component = component
        self.fakes: Dict[str, Any] = {}
        unconnected = (
            {component_input.field_name for component_input in component.inputs if component_input.source_output is None}
            if unconnected_inputs is None
            else set(unconnected_inputs)
        )
        index = 0
        for component_input in component.inputs:
            if component_input.field_name in unconnected:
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

    @classmethod
    def for_trace(cls, component: Any, path: Path) -> "PythonReplayTarget":
        """The target for replaying a trace on a component: the inputs the traced run left unconnected stay unconnected.

        Args:
            component: The component, the one that recorded the trace or one built the same way.
            path: The trace file; its header's ``unconnected_inputs`` names the inputs.

        Raises:
            TraceReadError: If the file does not start with a header.
        """
        header = next(read(path), None)
        if header is None or header.get("event") != "header":
            raise TraceReadError(f"{path}: does not start with a header record.")
        return cls(component, header.get("unconnected_inputs", []))

    def set_state(self, state: Dict[str, Any], keys: Sequence[str]) -> None:
        """Restore these paths of the recorded state on the component."""
        StateSnapshot.restore(self.component, state, keys)

    def set_previous_outputs(self, previous_outputs: Dict[str, float]) -> None:
        """Write these values to the component's outputs of the same names."""
        for output in self.component.outputs:
            if output.field_name in previous_outputs:
                self.values.set_output_value(output, previous_outputs[output.field_name])

    def call(self, timestep: int, inputs: Dict[str, float], force_convergence: bool) -> Dict[str, Optional[float]]:
        """Run the component's step on these inputs and return the outputs it set; unconnected inputs get none."""
        for name, fake in self.fakes.items():
            self.values.values[fake.global_index] = inputs.get(name, 0.0)
        recording = _RecordingValues(self.values)
        self.component.i_simulate(timestep, recording, force_convergence)
        return {name: self.values.values[output.global_index]
                for output in self.component.outputs for name in [output.field_name] if name in recording.set_names}

    def get_state(self, keys: Sequence[str]) -> Dict[str, Any]:
        """The component's snapshot at these paths."""
        snapshot = StateSnapshot.take(self.component)
        return {key: snapshot.get(key) for key in keys}

    def save_state(self) -> None:
        """The component's ``i_save_state``."""
        self.component.i_save_state()

    def restore_state(self) -> None:
        """The component's ``i_restore_state``."""
        self.component.i_restore_state()


def agree(a: Any, b: Any, rel_tol: float = 0.0, abs_tol: float = 0.0) -> bool:
    """:func:`same_float` that also compares lists and dicts element by element."""
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(agree(x, y, rel_tol, abs_tol) for x, y in zip(a, b, strict=True))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(agree(a[key], b[key], rel_tol, abs_tol) for key in a)
    return same_float(a, b, rel_tol, abs_tol)


def replay(path: Path, target: ReplayTarget, rel_tol: float = 0.0, abs_tol: float = 0.0, show: int = 10,
           keys: Optional[Sequence[str]] = None, shuffle_seed: Optional[int] = None) -> ReplayResult:
    """Replay every call of a trace on a target and compare it with the recording.

    Each call starts from the recorded state before it (the paths of :func:`mutable_keys` unless ``keys`` names
    others) and from the recorded outputs of the pass before that it read, so a mismatch stays local to its call instead of carrying into the rest of the trace. With
    ``shuffle_seed`` the calls run in a random order: a step that is a function of what the call records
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

    Raises:
        TraceReadError: If the trace cannot be read or holds no calls; zero calls would otherwise count as agreement.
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
        if "previous_outputs" in record:
            target.set_previous_outputs(record["previous_outputs"])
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
    if result.calls == 0:
        raise TraceReadError(f"{path}: holds no calls, so there is nothing to replay (is the step range outside the run?).")
    return result


def replay_in_order(path: Path, target: ReplayTarget, rel_tol: float = 0.0, abs_tol: float = 0.0, show: int = 10) -> ReplayResult:
    """Replay a whole trace in its recorded order, saves and restores included, and compare the outputs of every call.

    The target starts as built and carries its own state and outputs from call to call; nothing is set from the recording, and the
    state is not compared, only the outputs. This is the check of a whole component
    (``roadmap/rust_ideas/renovisor_rust_engine_spec.md``, D14): built from the configuration of the traced run, it
    must give every recorded output, so the trace must start at the run's first timestep. The first mismatching call
    is where the two part; every later one may follow from it.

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
        TraceReadError: If the trace cannot be read or holds no calls.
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
    if result.calls == 0:
        raise TraceReadError(f"{path}: holds no calls, so there is nothing to replay (is the step range outside the run?).")
    return result


def first_divergence(path_a: Path, path_b: Path, rel_tol: float = 0.0, abs_tol: float = 0.0) -> Optional[str]:
    """Describe the first call where two traces of the same component disagree, or return None when none does.

    The calls are paired in order; a disagreement is a different timestep, pass or ``force_convergence``, an input, an
    output or a state value that differs (beyond the tolerances, element by element in a list or dict: :func:`agree`),
    or one trace ending before the other.

    Raises:
        TraceReadError: If a trace cannot be read or holds no calls; two empty traces would otherwise agree.
    """
    ends: Dict[Path, Dict[str, Any]] = {}

    def calls(path: Path) -> Iterator[Dict[str, Any]]:
        for record in read(path):
            if record["event"] == "call":
                yield record
            elif record["event"] == "end":
                ends[path] = record

    number = -1
    for number, (a, b) in enumerate(itertools.zip_longest(calls(path_a), calls(path_b))):
        if a is None or b is None:
            ended = path_a if a is None else path_b
            if number == 0:
                raise TraceReadError(f"{ended}: holds no calls, so there is nothing to compare.")
            cut = "" if ends.get(ended, {}).get("complete", True) else " (its run raised)"
            return f"call {number}: the {'first' if a is None else 'second'} trace ends here{cut}, the other goes on"
        where = f"call {number} (timestep {a['timestep']}, pass {a['pass']})"
        for key in ("timestep", "pass", "force_convergence"):
            if a[key] != b[key]:
                return f"{where}: {key} {a[key]!r} against {b[key]!r}"
        for section, label in (("inputs", "input"), ("outputs", "output"), ("state_after", "state after")):
            for key in sorted(set(a[section]) | set(b[section])):
                if not agree(a[section].get(key), b[section].get(key), rel_tol, abs_tol):
                    return f"{where}: {label} {key} = {a[section].get(key)!r} against {b[section].get(key)!r}"
    if number < 0:
        raise TraceReadError(f"{path_a} and {path_b}: hold no calls, so there is nothing to compare.")
    return None
