"""The trace recorder of ``hisim/rust_engine/``.

A snapshot that restores bit for bit, a recording of every call of the traced components, a replay that agrees with
the component that recorded it, and a diff that names the first call where two traces part.

Nothing in ``hisim/rust_engine/`` is active unless a run sets ``HISIM_TRACE_COMPONENTS``; the end-to-end test checks
both that a traced run records and replays, and that an untraced run writes no trace.
"""

import dataclasses
import enum
import gzip
import json
import math
import subprocess
import sys
import types
from pathlib import Path
from typing import Any, Dict, List, NamedTuple

import numpy as np
import pytest

from hisim.energy_system.executor import run_energy_system
from hisim.rust_engine import trace
from hisim.rust_engine.snapshot import StateSnapshot

REPOSITORY = Path(__file__).resolve().parent.parent
ENERGY_SYSTEM = REPOSITORY / "energy_systems" / "gas_boiler_household.energy_system.yaml"
ONE_DAY_AT_900_S = REPOSITORY / "simulation_parameters" / "one_day_15min_plain.simulation.yaml"
TRACED = ("GenericBoiler", "HeatDistribution")


def write_trace(path: Path, calls: List[Dict[str, Any]]) -> Path:
    """A trace file of a header and these calls."""
    with gzip.open(path, "wt", encoding="utf-8") as file:
        file.write(json.dumps({"event": "header", "component": "C"}) + "\n")
        for number, call in enumerate(calls):
            record = {"event": "call", "timestep": number, "pass": 0, "force_convergence": False, "inputs": {"x": 1.0},
                      "state_before": {"s": 0.0}, "state_after": {"s": 1.0}, "outputs": {"y": 2.0}, "set": ["y"], **call}
            file.write(json.dumps(record) + "\n")
    return path


@pytest.mark.base
def test_the_diff_names_the_first_call_where_two_traces_part(tmp_path: Path) -> None:
    """Equal traces agree; a changed output, a changed state or a missing call is named with its call."""
    base = write_trace(tmp_path / "a.jsonl.gz", [{}, {}, {}])
    assert trace.first_divergence(base, write_trace(tmp_path / "b.jsonl.gz", [{}, {}, {}])) is None
    output = write_trace(tmp_path / "c.jsonl.gz", [{}, {"outputs": {"y": 2.0000000000000004}}, {}])
    assert str(trace.first_divergence(base, output)).startswith("call 1 (timestep 1, pass 0): output y")
    assert trace.first_divergence(base, output, rel_tol=1e-9) is None
    state = write_trace(tmp_path / "d.jsonl.gz", [{"state_after": {"s": math.nan}}, {}, {}])
    assert "state after s" in str(trace.first_divergence(base, state))
    assert "ends here" in str(trace.first_divergence(base, write_trace(tmp_path / "e.jsonl.gz", [{}, {}])))


@pytest.mark.base
def test_the_diff_command_exits_by_whether_the_traces_agree(tmp_path: Path) -> None:
    """``python -m hisim.rust_engine diff-traces`` exits 0 on agreeing traces and 1 on traces that part."""
    base = write_trace(tmp_path / "a.jsonl.gz", [{}, {}])
    same = write_trace(tmp_path / "b.jsonl.gz", [{}, {}])
    other = write_trace(tmp_path / "c.jsonl.gz", [{}, {"outputs": {"y": 3.0}}])

    def diff(first: Path, second: Path) -> int:
        command = [sys.executable, "-m", "hisim.rust_engine", "diff-traces", str(first), str(second)]
        return subprocess.run(command, cwd=REPOSITORY, capture_output=True, check=False).returncode

    assert diff(base, same) == 0
    assert diff(base, other) == 1


@pytest.mark.base
def test_the_trace_selection_reads_names_and_steps(monkeypatch: pytest.MonkeyPatch) -> None:
    """Names by class or component name, an inclusive step range, nothing traced without names."""

    class GenericBoiler:  # pylint: disable=too-few-public-methods
        """A component of that class name."""

        component_name = "Boiler"

    monkeypatch.delenv(trace.COMPONENTS_VARIABLE, raising=False)
    assert trace.TraceSelection.from_environment() is None
    monkeypatch.setenv(trace.COMPONENTS_VARIABLE, "GenericBoiler, Building")
    monkeypatch.setenv(trace.STEPS_VARIABLE, "96:191")
    selection = trace.TraceSelection.from_environment()
    assert selection is not None and selection.names == ("GenericBoiler", "Building")
    assert selection.covers(96) and selection.covers(191) and not selection.covers(192) and not selection.covers(95)
    assert selection.wants(GenericBoiler())
    assert trace.TraceSelection(("Boiler",)).wants(GenericBoiler()) and trace.TraceSelection(("*",)).wants(GenericBoiler())
    assert not trace.TraceSelection(("Building",)).wants(GenericBoiler())
    monkeypatch.setenv(trace.STEPS_VARIABLE, "soon")
    with pytest.raises(ValueError, match="first:last"):
        trace.TraceSelection.from_environment()


@pytest.mark.base
def test_a_snapshot_restores_named_tuples_frozen_dataclasses_and_arrays_to_their_types() -> None:
    """Immutable records are replaced in their parent with their types and enums intact; arrays keep dtype and shape."""

    class Mode(enum.Enum):
        """A controller mode."""

        OFF = "off"
        ON = "on"

    class Timer(NamedTuple):
        """A nested immutable record."""

        seconds: float

    class State(NamedTuple):
        """A controller's immutable state."""

        mode: Mode
        timer: Timer

    @dataclasses.dataclass(frozen=True)
    class Valve:
        """A frozen value."""

        opening: float

    holder = types.SimpleNamespace(state=State(Mode.ON, Timer(60.0)), valve=Valve(0.5), layers=np.array([[40.0, 45.0]]))
    shared_valve = holder.valve
    snapshot = StateSnapshot.take(holder)
    assert snapshot["state.mode"] == "on" and snapshot["state.timer.seconds"] == 60.0 and snapshot["layers"] == [[40.0, 45.0]]
    holder.state, holder.valve, holder.layers = State(Mode.OFF, Timer(0.0)), Valve(1.0), np.zeros((1, 2))
    StateSnapshot.restore(holder, snapshot)
    assert holder.state == State(Mode.ON, Timer(60.0)) and isinstance(holder.state.mode, Mode)
    assert holder.valve == Valve(0.5) and shared_valve == Valve(0.5)
    assert holder.layers.shape == (1, 2) and holder.layers.dtype == np.float64 and holder.layers[0, 1] == 45.0


@pytest.mark.base
def test_state_set_between_calls_counts_as_mutable(tmp_path: Path) -> None:
    """A path that only ``i_save_state`` changes, between calls, is part of the state a replay sets."""
    path = write_trace(tmp_path / "a.jsonl.gz", [{"state_before": {"s": 0.0, "step_start": 1.0}, "state_after": {"s": 0.0, "step_start": 1.0}},
                                                 {"state_before": {"s": 0.0, "step_start": 2.0}, "state_after": {"s": 0.0, "step_start": 2.0}}])
    assert trace.mutable_keys(path) == ["step_start"]


@pytest.mark.base
def test_a_shuffled_replay_finds_state_the_snapshot_does_not_hold(tmp_path: Path) -> None:
    """A step that keeps a counter in a container the snapshot leaves out agrees in order and disagrees shuffled."""

    class Hidden(trace.ReplayTarget):
        """Outputs how often it was called: memory no snapshot holds."""

        def __init__(self) -> None:
            self.memory = [object()]

        def set_state(self, state: Dict[str, Any], keys: List[str]) -> None:  # type: ignore[override]
            return None

        def call(self, timestep: int, inputs: Dict[str, float], force_convergence: bool) -> Dict[str, Any]:
            self.memory.append(object())
            return {"y": float(len(self.memory) - 1)}

        def get_state(self, keys: List[str]) -> Dict[str, Any]:  # type: ignore[override]
            return {}

    path = write_trace(tmp_path / "h.jsonl.gz", [{"outputs": {"y": float(n)}} for n in range(1, 9)])
    assert trace.replay(path, Hidden(), keys=[]).passed
    assert not trace.replay(path, Hidden(), keys=[], shuffle_seed=3).passed


@pytest.mark.extendedbase
def test_a_traced_run_records_every_call_and_replays_on_its_components(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A day of the gas-boiler household at 900 s with the boiler and the heat distribution traced.

    Each trace names the component's ports in their order and holds a call for every step; replayed on the component
    that recorded it, in the recorded order and shuffled, every call gives the recorded outputs and state bit for bit,
    so both are pure functions of their snapshot and inputs. The same run without the variable writes no trace.
    """
    monkeypatch.setenv(trace.COMPONENTS_VARIABLE, ",".join(TRACED))
    # The simulator releases its components after the run, so they are taken from the recorders as the run installs them.
    recorders: List[trace.TraceRecorder] = []
    install = trace.install

    def keeping_the_recorders(*arguments: Any) -> List[Path]:
        paths = install(*arguments)
        recorders.extend(trace._RECORDERS)  # pylint: disable=protected-access
        return paths

    monkeypatch.setattr(trace, "install", keeping_the_recorders)
    run_energy_system(ENERGY_SYSTEM, ONE_DAY_AT_900_S, result_directory=str(tmp_path / "traced"))
    traces = tmp_path / "traced" / "traces"
    components = {type(recorder.component).__name__: recorder.component for recorder in recorders}
    assert sorted(components) == sorted(TRACED)
    assert sorted(path.name for path in traces.glob("*.jsonl.gz")) == sorted(
        f"{components[name].component_name}.jsonl.gz" for name in TRACED
    )
    for name in TRACED:
        component = components[name]
        path = traces / f"{component.component_name}.jsonl.gz"
        records = list(trace.read(path))
        header = records[0]
        assert header["class"].endswith(f".{name}") and header["implementation"] == "python"
        assert header["input_names"] == [component_input.field_name for component_input in component.inputs]
        assert header["output_names"] == [output.field_name for output in component.outputs]
        assert {record["timestep"] for record in records if record["event"] == "call"} == set(range(96))
        target = trace.PythonReplayTarget(component)
        in_order = trace.replay(path, target)
        assert in_order.passed and in_order.calls >= 96, in_order.mismatches
        assert trace.replay(path, target, shuffle_seed=7).passed

    monkeypatch.delenv(trace.COMPONENTS_VARIABLE)
    run_energy_system(ENERGY_SYSTEM, ONE_DAY_AT_900_S, result_directory=str(tmp_path / "untraced"))
    assert not (tmp_path / "untraced" / "traces").exists()
