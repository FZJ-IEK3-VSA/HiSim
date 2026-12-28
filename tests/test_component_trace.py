"""The call recorder of ``hisim/component_trace/``.

A snapshot that restores bit for bit, a recording of every call of the traced components, a replay that agrees with
the component that recorded it, and a diff that names the first call where two traces part.

Nothing in ``hisim/component_trace/`` runs unless the simulation parameters set ``component_trace``; the tests check
that a traced run records and replays, that an untraced run writes no trace, and that it never imports the package.
"""

import dataclasses
import enum
import gzip
import json
import math
import os
import subprocess
import sys
import types
from pathlib import Path
from typing import Any, Dict, List, NamedTuple, Optional, Sequence, Union

import numpy as np
import pytest

from hisim import component as cp, loadtypes as lt
from hisim.component_trace import trace
from hisim.component_trace.snapshot import StateSnapshot
from hisim.config import ComponentID
from hisim.energy_system.errors import EnergySystemFormatError
from hisim.energy_system.executor import SimulationParametersReader, run_energy_system
from hisim.simulationparameters import ComponentTraceSettings, ComponentTraceSettingsError, SimulationParameters
from tests.test_simulator_pass_limit import slow_loop_simulator

REPOSITORY = Path(__file__).resolve().parent.parent
ENERGY_SYSTEM = REPOSITORY / "energy_systems" / "gas_boiler_household.energy_system.yaml"
ONE_DAY_AT_900_S = REPOSITORY / "simulation_parameters" / "one_day_15min_plain.simulation.yaml"
#: Both controllers test whether some of their inputs are wired; they replay cleanly only when the replay leaves the
#: inputs the run left unconnected unconnected.
TRACED = ("GenericBoiler", "HeatDistribution", "GenericBoilerController", "HeatDistributionController")


def write_records(path: Path, records: Sequence[Dict[str, Any]], end: bool = True) -> Path:
    """A trace file of these records, closed by an end record unless ``end`` is False (a trace cut off)."""
    calls = sum(1 for record in records if record["event"] == "call")
    with gzip.open(path, "wt", encoding="utf-8") as file:
        for record in [*records, *([{"event": "end", "calls": calls, "complete": True}] if end else [])]:
            file.write(json.dumps(record) + "\n")
    return path


def write_trace(path: Path, calls: List[Dict[str, Any]], header: Optional[Dict[str, Any]] = None) -> Path:
    """A trace file of a header, these calls (each laid over a default call of timestep = its number) and the end."""
    records: List[Dict[str, Any]] = [{"event": "header", "component": "C", **(header or {})}]
    for number, call in enumerate(calls):
        records.append({"event": "call", "timestep": number, "pass": 0, "force_convergence": False, "inputs": {"x": 1.0},
                        "state_before": {"s": 0.0}, "state_after": {"s": 1.0}, "outputs": {"y": 2.0}, "set": ["y"], **call})
    return write_records(path, records)


def stand_in_wrapper(name: str) -> types.SimpleNamespace:
    """A component wrapper around a component with no ports whose step does nothing, as ``ComponentTrace.install_on`` sees it."""
    component = types.SimpleNamespace(component_name=name, inputs=[], outputs=[])
    return types.SimpleNamespace(my_component=component, calculate_component=lambda *_: None, save_state=lambda: None,
                                 restore_state=lambda: None)


def run_diff_command(first: Path, second: Path) -> int:
    """The exit code of ``python -m hisim.component_trace diff-traces first second``."""
    command = [sys.executable, "-m", "hisim.component_trace", "diff-traces", str(first), str(second)]
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
    return subprocess.run(command, cwd=REPOSITORY, env=env, capture_output=True, check=False).returncode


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
def test_the_diff_applies_its_tolerances_inside_lists(tmp_path: Path) -> None:
    """A list state one ulp apart parts bit for bit and agrees within a relative tolerance, as a scalar does."""
    layers = write_trace(tmp_path / "a.jsonl.gz", [{"state_after": {"layers": [40.0, 45.0]}}])
    one_ulp = write_trace(tmp_path / "b.jsonl.gz", [{"state_after": {"layers": [40.0, math.nextafter(45.0, math.inf)]}}])
    assert "state after layers" in str(trace.first_divergence(layers, one_ulp))
    assert trace.first_divergence(layers, one_ulp, rel_tol=1e-9) is None


@pytest.mark.base
def test_traces_without_calls_are_refused_not_agreed_with(tmp_path: Path) -> None:
    """Zero calls would make two traces agree and a replay pass; both refuse such a trace and name its file."""
    empty = write_trace(tmp_path / "empty.jsonl.gz", [])
    full = write_trace(tmp_path / "full.jsonl.gz", [{}])
    with pytest.raises(trace.TraceReadError, match="holds no calls"):
        trace.first_divergence(full, empty)
    with pytest.raises(trace.TraceReadError, match="hold no calls"):
        trace.first_divergence(empty, empty)
    with pytest.raises(trace.TraceReadError, match="empty.jsonl.gz: holds no calls"):
        trace.replay(empty, trace.ReplayTarget(), keys=[])
    with pytest.raises(trace.TraceReadError, match="holds no calls"):
        trace.replay_in_order(empty, trace.ReplayTarget())


@pytest.mark.base
def test_a_trace_cut_off_or_missing_is_a_read_error_naming_the_file(tmp_path: Path) -> None:
    """A file without its end record, a gzip stream cut short and a missing file each raise a ``TraceReadError``."""
    no_end = write_records(tmp_path / "no_end.jsonl.gz", [{"event": "header"}], end=False)
    with pytest.raises(trace.TraceReadError, match="no_end.jsonl.gz: ends without its end record"):
        list(trace.read(no_end))
    whole = write_trace(tmp_path / "whole.jsonl.gz", [{} for _ in range(50)]).read_bytes()
    cut = tmp_path / "cut.jsonl.gz"
    cut.write_bytes(whole[: len(whole) // 2])
    with pytest.raises(trace.TraceReadError, match="cut.jsonl.gz: cannot be read as a trace"):
        list(trace.read(cut))
    with pytest.raises(trace.TraceReadError, match="missing.jsonl.gz"):
        list(trace.read(tmp_path / "missing.jsonl.gz"))


@pytest.mark.base
def test_the_diff_command_exits_by_whether_the_traces_agree(tmp_path: Path) -> None:
    """``diff-traces`` exits 0 on agreeing traces, 1 on traces that part, and 2 when a trace cannot be compared.

    Exit 2 covers a missing file, a file cut off before its end record and a trace without calls, so a gate on the exit
    code never takes an unreadable file for a divergence or an empty one for agreement.
    """
    base = write_trace(tmp_path / "a.jsonl.gz", [{}, {}])
    same = write_trace(tmp_path / "b.jsonl.gz", [{}, {}])
    other = write_trace(tmp_path / "c.jsonl.gz", [{}, {"outputs": {"y": 3.0}}])
    cut = write_records(tmp_path / "cut.jsonl.gz", [{"event": "header"}], end=False)
    empty = write_trace(tmp_path / "empty.jsonl.gz", [])

    assert run_diff_command(base, same) == 0
    assert run_diff_command(base, other) == 1
    assert run_diff_command(base, tmp_path / "missing.jsonl.gz") == 2
    assert run_diff_command(cut, base) == 2
    assert run_diff_command(empty, empty) == 2


def traced_parameters_file(path: Path, component_trace: str) -> Path:
    """A copy of the one-day 900 s parameters file with this ``component_trace`` block (YAML) appended."""
    path.write_text(ONE_DAY_AT_900_S.read_text(encoding="utf-8") + component_trace, encoding="utf-8")
    return path


@pytest.mark.base
def test_the_settings_name_components_and_an_inclusive_step_range() -> None:
    """Names by class or component name, ``*`` for all; the range includes both ends, and an open end is open."""

    class GenericBoiler:  # pylint: disable=too-few-public-methods
        """A component of that class name."""

        component_name = "Boiler"

    settings = ComponentTraceSettings(("GenericBoiler", "Building"), 96, 191)
    assert settings.covers(96) and settings.covers(191) and not settings.covers(192) and not settings.covers(95)
    assert settings.wants(GenericBoiler())
    assert ComponentTraceSettings(("Boiler",)).wants(GenericBoiler()) and ComponentTraceSettings(("*",)).wants(GenericBoiler())
    assert not ComponentTraceSettings(("Building",)).wants(GenericBoiler())
    assert ComponentTraceSettings(("GenericBoiler",), 96).covers(10**9) and not ComponentTraceSettings(("GenericBoiler",), 96).covers(95)
    assert ComponentTraceSettings(("GenericBoiler",), last_timestep=191).covers(0)


@pytest.mark.base
@pytest.mark.parametrize("components, first, last, reason", [
    ((), None, None, "must name at least one"),
    (["GenericBoiler"], None, None, "as a tuple of strings"),
    (("",), None, None, "no class or component name"),
    (("GenericBoiler",), 50, 10, "covers no timestep"),
    (("GenericBoiler",), -1, 10, "first_timestep must be a timestep"),
    (("GenericBoiler",), None, -1, "last_timestep must be a timestep"),
    (("GenericBoiler",), "96", None, "first_timestep must be a timestep"),
    (("GenericBoiler",), True, None, "first_timestep must be a timestep"),
])
def test_settings_that_cover_no_component_or_no_timestep_are_refused(components: Any, first: Any, last: Any, reason: str) -> None:
    """An empty component list, a bound that is no integer or negative, or a range ending before it starts is refused."""
    with pytest.raises(ComponentTraceSettingsError, match=reason):
        ComponentTraceSettings(components, first, last)


@pytest.mark.base
def test_the_simulation_parameters_hold_the_settings_and_refuse_anything_else() -> None:
    """``component_trace`` is None by default, takes the settings, and refuses a mapping handed in code."""
    parameters = SimulationParameters.one_day_only(2021, 900)
    assert parameters.component_trace is None
    settings = ComponentTraceSettings(("GenericBoiler",))
    assert SimulationParameters(parameters.start_date, parameters.end_date, 900, component_trace=settings).component_trace is settings
    with pytest.raises(ComponentTraceSettingsError, match="must be a ComponentTraceSettings or None"):
        SimulationParameters(parameters.start_date, parameters.end_date, 900, component_trace={"components": ["GenericBoiler"]})  # type: ignore[arg-type]


@pytest.mark.base
def test_a_parameters_file_with_component_trace_gives_the_settings(tmp_path: Path) -> None:
    """The key ``component_trace`` of a simulation-parameters file becomes the settings; without it there are none."""
    path = traced_parameters_file(tmp_path / "traced.simulation.yaml",
                                  "component_trace:\n  components: [GenericBoiler, HeatDistribution]\n  first_timestep: 4\n  last_timestep: 7\n")
    assert SimulationParametersReader.read(path).component_trace == ComponentTraceSettings(("GenericBoiler", "HeatDistribution"), 4, 7)
    single = traced_parameters_file(tmp_path / "single.simulation.yaml", "component_trace:\n  components: GenericBoiler\n")
    assert SimulationParametersReader.read(single).component_trace == ComponentTraceSettings(("GenericBoiler",))
    assert SimulationParametersReader.read(ONE_DAY_AT_900_S).component_trace is None


@pytest.mark.base
@pytest.mark.parametrize("block, reason", [
    ("component_trace:\n  components: []\n", "must name at least one"),
    ("component_trace:\n  first_timestep: 4\n", "must name its components"),
    ("component_trace:\n  components: [GenericBoiler]\n  steps: 4\n", "not \\['steps'\\]"),
    ("component_trace:\n  components: [GenericBoiler]\n  first_timestep: 9\n  last_timestep: 4\n", "covers no timestep"),
    ("component_trace: GenericBoiler\n", "must be a mapping"),
])
def test_a_parameters_file_with_a_malformed_component_trace_is_refused(tmp_path: Path, block: str, reason: str) -> None:
    """A malformed ``component_trace`` block is refused as a malformed parameters file, with the settings' reason."""
    path = traced_parameters_file(tmp_path / "bad.simulation.yaml", block)
    with pytest.raises(EnergySystemFormatError, match=reason):
        SimulationParametersReader.read(path)


@pytest.mark.base
def test_install_warns_about_names_that_match_no_component(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A typo in the component names is logged with the run's names and the settings field; ``*`` and a match are not."""
    warnings: List[str] = []
    monkeypatch.setattr(trace.log, "warning", lambda message, *_args, **_kwargs: warnings.append(message))
    traces = trace.ComponentTrace.install_on([stand_in_wrapper("boiler")], ComponentTraceSettings(("boiler", "GenericBoilr", "*")),
                                             str(tmp_path), lambda component: {})
    paths = traces.paths
    traces.close()
    assert [path.name for path in paths] == ["boiler.jsonl.gz"]
    assert len(warnings) == 1 and "component_trace.components names 'GenericBoilr'" in warnings[0] and "['boiler']" in warnings[0]


@pytest.mark.base
def test_install_refuses_a_step_range_after_the_run(tmp_path: Path) -> None:
    """A range that starts after the run's last timestep would leave every trace empty; it is refused."""
    with pytest.raises(ValueError, match="the run has 96 timesteps"):
        trace.ComponentTrace.install_on([stand_in_wrapper("boiler")], ComponentTraceSettings(("*",), 96, 200), str(tmp_path),
                                        lambda component: {}, timesteps=96)
    assert not (tmp_path / "traces").exists()


@pytest.mark.base
def test_every_recorder_is_closed_even_when_building_or_closing_another_fails(tmp_path: Path) -> None:
    """A recorder built before one that raises is closed by the install, and closing goes on past a failing close."""

    def header_extra(component: Any) -> Dict[str, Any]:
        if component.component_name == "second":
            raise RuntimeError("the second header cannot be built")
        return {}

    with pytest.raises(RuntimeError):
        trace.ComponentTrace.install_on([stand_in_wrapper("first"), stand_in_wrapper("second")], ComponentTraceSettings(("*",)),
                                        str(tmp_path), header_extra)
    assert list(trace.read(tmp_path / "traces" / "first.jsonl.gz"))[-1] == {"event": "end", "calls": 0, "complete": False}
    closed: List[str] = []

    class FailingRecorder:  # pylint: disable=too-few-public-methods
        """A recorder whose close raises."""

        def close(self, complete: bool) -> None:
            """Note the call and fail, as a full disk would."""
            closed.append(f"failing {complete}")
            raise OSError("disk full")

    traces = trace.ComponentTrace.install_on([stand_in_wrapper("third")], ComponentTraceSettings(("*",)), str(tmp_path), lambda component: {})
    traces.recorders.insert(0, FailingRecorder())  # type: ignore[arg-type]
    with pytest.raises(OSError, match="disk full"):
        traces.close(complete=False)
    assert closed == ["failing False"] and not traces.recorders
    assert list(trace.read(tmp_path / "traces" / "third.jsonl.gz"))[-1] == {"event": "end", "calls": 0, "complete": False}


@pytest.mark.base
def test_a_run_that_raises_leaves_readable_traces_marked_as_ending_early(tmp_path: Path) -> None:
    """A run that stops at the pass limit closes its traces: every call is readable and the end record says it stopped.

    The leader of the slowly contracting loop needs more than the 100 passes a 60 s step allows, so the simulator
    raises in step 0; the trace still ends with its end record, which counts the calls and is marked incomplete.
    """
    simulator, leader = slow_loop_simulator(tmp_path, seconds_per_timestep=60)
    simulator.simulation_parameters.component_trace = ComponentTraceSettings(("SlowLeader",))
    with pytest.raises(ValueError, match="More than 100 passes in time step 0"):
        simulator.run_all_timesteps()
    [path] = list((tmp_path / "results").rglob("*.jsonl.gz"))
    records = list(trace.read(path))
    calls = [record for record in records if record["event"] == "call"]
    assert len(calls) == leader.passes_per_step()[0] > 100
    assert records[-1] == {"event": "end", "calls": len(calls), "complete": False}


@pytest.mark.base
def test_an_untraced_run_never_imports_the_recorder() -> None:
    """With ``component_trace`` unset, a whole run, loop and post-processing, leaves the package unimported.

    A fresh interpreter runs a day of the slowly contracting loop at 3600 s, so no other test's import can hide one,
    and prints the ``hisim.component_trace`` modules in ``sys.modules`` afterwards: none.
    """
    script = (
        "import sys, tempfile\n"
        "from pathlib import Path\n"
        "from hisim.setup_rules.hooks import RuleHooks\n"
        "from hisim.simulator import Simulator\n"
        "from tests.test_simulator_pass_limit import slow_loop_simulator\n"
        "Simulator.default_hooks = staticmethod(RuleHooks.default)\n"
        "with tempfile.TemporaryDirectory() as directory:\n"
        "    simulator, _ = slow_loop_simulator(Path(directory), seconds_per_timestep=3600)\n"
        "    assert simulator.simulation_parameters.component_trace is None\n"
        "    simulator.run_all_timesteps()\n"
        "print(sorted(name for name in sys.modules if name.startswith('hisim.component_trace')))\n"
    )
    completed = subprocess.run([sys.executable, "-c", script], cwd=REPOSITORY, capture_output=True, text=True, check=False)
    assert completed.returncode == 0, completed.stderr[-3000:]
    assert completed.stdout.strip().splitlines()[-1] == "[]"


@pytest.mark.base
def test_an_untraced_run_writes_no_traces_directory(tmp_path: Path) -> None:
    """``component_trace=None`` leaves the result directory without ``traces/``; the same run traced has one file."""
    untraced, _ = slow_loop_simulator(tmp_path / "untraced", seconds_per_timestep=3600)
    untraced.run_all_timesteps()
    assert (tmp_path / "untraced" / "results").is_dir()
    assert not list((tmp_path / "untraced" / "results").rglob("traces"))
    traced, _ = slow_loop_simulator(tmp_path / "traced", seconds_per_timestep=3600)
    traced.simulation_parameters.component_trace = ComponentTraceSettings(("Leader",))
    traced.run_all_timesteps()
    assert [path.name for path in (tmp_path / "traced" / "results").rglob("*.jsonl.gz")] == ["Leader.jsonl.gz"]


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


class StarterPhase(enum.Enum):
    """The phases of :class:`Starter` without a timer."""

    OFF = "off"
    ON = "on"


class ColdStart(NamedTuple):
    """A start with a timer."""

    remaining_time_in_seconds: float


class WarmStart(NamedTuple):
    """Another start with the same field."""

    remaining_time_in_seconds: float


class StarterState(NamedTuple):
    """The state of :class:`Starter`: its phase is an enum member or one of two records."""

    phase: Union[StarterPhase, ColdStart, WarmStart]


class Starter:  # pylint: disable=too-few-public-methods
    """A step that starts for two calls from off, or for one call from on, and then runs."""

    def __init__(self, phase: Union[StarterPhase, ColdStart, WarmStart] = StarterPhase.OFF) -> None:
        """One output, the time left."""
        self.component_name = "Starter"
        self.inputs: List[cp.ComponentInput] = []
        self.outputs = [cp.ComponentOutput("Starter", "Left", lt.LoadTypes.ANY, lt.Units.ANY, component_id=ComponentID("Starter"))]
        self.outputs[0].global_index = 0
        self.state = StarterState(phase)

    def i_simulate(self, timestep: int, stsv: Any, force_convergence: bool) -> None:  # pylint: disable=unused-argument
        """Take the next phase and output the time left."""
        following: Dict[Any, Union[StarterPhase, ColdStart, WarmStart]] = {
            StarterPhase.OFF: ColdStart(120.0), (ColdStart, 120.0): ColdStart(60.0), (ColdStart, 60.0): StarterPhase.ON,
            StarterPhase.ON: WarmStart(60.0), (WarmStart, 60.0): StarterPhase.OFF,
        }
        phase = self.state.phase
        self.state = StarterState(following[phase if isinstance(phase, StarterPhase) else (type(phase), phase.remaining_time_in_seconds)])
        stsv.set_output_value(self.outputs[0], getattr(self.state.phase, "remaining_time_in_seconds", 0.0))


@pytest.mark.base
@pytest.mark.parametrize("recorded", [StarterPhase.OFF, StarterPhase.ON, ColdStart(120.0), WarmStart(60.0)], ids=str)
@pytest.mark.parametrize("present", [StarterPhase.OFF, ColdStart(120.0), WarmStart(60.0)], ids=str)
def test_a_snapshot_restores_a_state_that_holds_an_enum_member_or_a_record(recorded: Any, present: Any) -> None:
    """Catches a start-up restored onto a stopped component, which has no timer, and the other way round."""
    component = Starter(present)
    StateSnapshot.restore(component, StateSnapshot.take(Starter(recorded)))
    assert type(component.state.phase) is type(recorded) and component.state.phase == recorded


@pytest.mark.base
def test_a_record_the_attribute_is_not_declared_to_hold_is_refused() -> None:
    """Catches a snapshot of another class that would leave a value of the wrong type behind."""
    with pytest.raises(KeyError, match="HotStart"):
        StateSnapshot.restore(Starter(), {"state.phase": {"__record__": "HotStart"}})


@pytest.mark.base
@pytest.mark.parametrize("first_phase", [StarterPhase.OFF, ColdStart(120.0)], ids=str)
def test_a_trace_of_a_state_that_changes_its_fields_reads_back_and_replays(tmp_path: Path, first_phase: Any) -> None:
    """Catches the timer of a start-up that stays in the recorded state after the start-up, or the phase from before it."""
    component = Starter(first_phase)
    wrapper = types.SimpleNamespace(my_component=component, calculate_component=component.i_simulate, save_state=lambda: None,
                                    restore_state=lambda: None)
    recorder = trace.TraceRecorder(wrapper, ComponentTraceSettings(("Starter",)), tmp_path, {})
    expected = []
    for timestep in range(7):
        wrapper.calculate_component(timestep, cp.SingleTimeStepValues(1), False)
        expected.append(StateSnapshot.take(component))
    recorder.close()
    calls = [record for record in trace.read(recorder.path) if record["event"] == "call"]
    assert [record["state_after"] for record in calls] == expected
    for shuffle_seed in (None, 7):
        result = trace.replay(recorder.path, trace.PythonReplayTarget(Starter()), shuffle_seed=shuffle_seed)
        assert result.passed and result.calls == 7, result.mismatches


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


class Counter(trace.ReplayTarget):
    """Adds its input to a running sum, outputs the sum, and keeps the sum by ``i_save_state``/``i_restore_state``.

    Every call it receives and every save and restore lands in ``events``, so a test sees the order the replay drove.
    """

    def __init__(self, reported_sum: Optional[float] = None) -> None:
        """Start at a sum of 0; ``reported_sum`` makes :meth:`get_state` report that value instead of the sum."""
        self.sum = 0.0
        self.saved = 0.0
        self.reported_sum = reported_sum
        self.events: List[str] = []

    def set_state(self, state: Dict[str, Any], keys: Sequence[str]) -> None:
        """Take the recorded sum ``s`` when the replay sets it."""
        if "s" in keys:
            self.sum = state["s"]

    def call(self, timestep: int, inputs: Dict[str, float], force_convergence: bool) -> Dict[str, Optional[float]]:
        """Add the input ``x`` to the sum and output the sum as ``y``."""
        self.events.append(f"call {timestep}")
        self.sum += inputs["x"]
        return {"y": self.sum}

    def get_state(self, keys: Sequence[str]) -> Dict[str, Any]:
        """The sum as ``s``, or the value the test made it report."""
        return {"s": self.sum if self.reported_sum is None else self.reported_sum}

    def save_state(self) -> None:
        """Keep the sum for the restores of this step."""
        self.events.append("save")
        self.saved = self.sum

    def restore_state(self) -> None:
        """Go back to the sum kept at the step's save."""
        self.events.append("restore")
        self.sum = self.saved


@pytest.mark.base
def test_a_replay_compares_the_state_after_each_call(tmp_path: Path) -> None:
    """A target that computes the right outputs but ends in another state fails on ``state s``, with both values."""
    path = write_trace(tmp_path / "s.jsonl.gz", [{"state_before": {"s": 0.0}, "state_after": {"s": 1.0}, "outputs": {"y": 1.0}}])
    assert trace.replay(path, Counter(), keys=["s"]).passed
    result = trace.replay(path, Counter(reported_sum=9.0), keys=["s"])
    assert not result.passed and result.calls == 1
    assert [(mismatch.what, mismatch.expected, mismatch.got) for mismatch in result.mismatches] == [("state s", 1.0, 9.0)]


@pytest.mark.base
def test_a_replay_in_order_drives_saves_restores_and_calls_as_recorded(tmp_path: Path) -> None:
    """Two steps, the second with two passes: the target sees save, restore and call in the recorded order.

    Each pass of step 1 restores the sum saved at its start, so both passes output 1 + 2 = 3; a target that skipped
    the restore would output 5 in the second pass. A trace that starts after timestep 0 is refused.
    """

    def call(timestep: int, pass_index: int, x: float, y: float) -> Dict[str, Any]:
        return {"event": "call", "timestep": timestep, "pass": pass_index, "force_convergence": False, "inputs": {"x": x},
                "state_before": {}, "state_after": {}, "outputs": {"y": y}, "set": ["y"]}

    records: List[Dict[str, Any]] = [
        {"event": "header"},
        {"event": "save", "timestep": 0}, {"event": "restore", "timestep": 0}, call(0, 0, 1.0, 1.0),
        {"event": "save", "timestep": 1}, {"event": "restore", "timestep": 1}, call(1, 0, 2.0, 3.0),
        {"event": "restore", "timestep": 1}, call(1, 1, 2.0, 3.0),
    ]
    target = Counter()
    result = trace.replay_in_order(write_records(tmp_path / "o.jsonl.gz", records), target)
    assert result.passed and result.calls == 3
    assert target.events == ["save", "restore", "call 0", "save", "restore", "call 1", "restore", "call 1"]
    late = write_records(tmp_path / "late.jsonl.gz", [{"event": "header"}, {"event": "save", "timestep": 1}, call(1, 0, 2.0, 2.0)])
    with pytest.raises(ValueError, match="starts at timestep 1"):
        trace.replay_in_order(late, Counter())


class WiringSensitive:  # pylint: disable=too-few-public-methods
    """A step that reads an unconnected ratio input as 1.0 and a connected one as its value, as part-load controllers do."""

    def __init__(self) -> None:
        """One optional input, ``Ratio``, and one output, ``Out``."""
        self.inputs = [cp.ComponentInput("W", "Ratio", lt.LoadTypes.ANY, lt.Units.ANY, mandatory=False)]
        self.outputs = [cp.ComponentOutput("W", "Out", lt.LoadTypes.ANY, lt.Units.ANY, component_id=ComponentID("W"))]

    def i_simulate(self, timestep: int, stsv: Any, force_convergence: bool) -> None:  # pylint: disable=unused-argument
        """Output the ratio, 1.0 when its input is unconnected."""
        ratio_input = self.inputs[0]
        stsv.set_output_value(self.outputs[0], 1.0 if ratio_input.source_output is None else stsv.get_input_value(ratio_input))


@pytest.mark.base
def test_the_replay_leaves_unconnected_the_inputs_the_run_left_unconnected(tmp_path: Path) -> None:
    """The run recorded 0.0 for an unconnected input; feeding that 0.0 would take the wired branch and mismatch."""
    path = write_trace(tmp_path / "w.jsonl.gz", [{"inputs": {"Ratio": 0.0}, "outputs": {"Out": 1.0}, "set": ["Out"],
                                                  "state_before": {}, "state_after": {}}],
                       header={"input_names": ["Ratio"], "unconnected_inputs": ["Ratio"]})
    assert trace.replay(path, trace.PythonReplayTarget.for_trace(WiringSensitive(), path)).passed
    assert trace.replay(path, trace.PythonReplayTarget(WiringSensitive())).passed
    fed = trace.replay(path, trace.PythonReplayTarget(WiringSensitive(), unconnected_inputs=[]))
    assert [(mismatch.what, mismatch.expected, mismatch.got) for mismatch in fed.mismatches] == [("output Out", 1.0, 0.0)]


class AddsToItsLastOutput:  # pylint: disable=too-few-public-methods
    """A step that adds its input to the value its own output holds from the pass before, and reads the sum back."""

    def __init__(self) -> None:
        """One input, ``In``, on a fake output, and one output, ``Sum``."""
        self.component_name = "A"
        self.source = cp.ComponentOutput("Source", "In", lt.LoadTypes.ANY, lt.Units.ANY, component_id=ComponentID("Source"))
        self.inputs = [cp.ComponentInput("A", "In", lt.LoadTypes.ANY, lt.Units.ANY, mandatory=True)]
        self.inputs[0].source_output = self.source
        self.outputs = [cp.ComponentOutput("A", "Sum", lt.LoadTypes.ANY, lt.Units.ANY, component_id=ComponentID("A"))]
        self.source.global_index, self.outputs[0].global_index = 0, 1

    def i_simulate(self, timestep: int, stsv: Any, force_convergence: bool) -> None:  # pylint: disable=unused-argument
        """Add the input to the last sum; the read after the write returns this pass's own value."""
        total = stsv.get_output_value(self.outputs[0]) + stsv.get_input_value(self.inputs[0])
        stsv.set_output_value(self.outputs[0], total)
        assert stsv.get_output_value(self.outputs[0]) == total


@pytest.mark.base
def test_the_replay_sets_the_outputs_a_call_read_from_the_pass_before(tmp_path: Path) -> None:
    """Catches a trace that starts after step 0, or is replayed shuffled, and adds to 0 or to a foreign sum instead."""
    component = AddsToItsLastOutput()
    wrapper = types.SimpleNamespace(my_component=component, calculate_component=component.i_simulate, save_state=lambda: None,
                                    restore_state=lambda: None)
    recorder = trace.TraceRecorder(wrapper, ComponentTraceSettings(("A",), first_timestep=1), tmp_path, {})
    values = cp.SingleTimeStepValues(2)
    for timestep, step_input in enumerate([1.0, 2.0, 4.0, 8.0]):
        values.set_output_value(component.source, step_input)
        wrapper.calculate_component(timestep, values, False)
    recorder.close()
    calls = [record for record in trace.read(recorder.path) if record["event"] == "call"]
    assert [(record["previous_outputs"], record["outputs"]) for record in calls] == [
        ({"Sum": 1.0}, {"Sum": 3.0}), ({"Sum": 3.0}, {"Sum": 7.0}), ({"Sum": 7.0}, {"Sum": 15.0})
    ]
    for shuffle_seed in (None, 7):
        result = trace.replay(recorder.path, trace.PythonReplayTarget(AddsToItsLastOutput()), keys=[], shuffle_seed=shuffle_seed)
        assert result.passed and result.calls == 3, result.mismatches


@pytest.mark.extendedbase
def test_a_traced_run_records_every_call_and_replays_on_its_components(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A day of the gas-boiler household at 900 s with the boiler, the heat distribution and their controllers traced.

    Each trace names the component's ports in their order and the inputs the run left unconnected, and holds a call
    for every step; replayed on the component that recorded it, with those inputs unconnected, in the recorded order
    and shuffled, every call gives the recorded outputs and state bit for bit, so all four are functions of their
    snapshot and inputs. The parameters file asks for the trace (``component_trace``); the same run without it writes
    no trace.
    """
    parameters = traced_parameters_file(tmp_path / "traced.simulation.yaml", f"component_trace:\n  components: [{', '.join(TRACED)}]\n")
    # The simulator releases its components after the run, so they are taken from the recorders as the run installs them.
    recorders: List[trace.TraceRecorder] = []
    install = trace.ComponentTrace.install

    def keeping_the_recorders(simulator: Any, settings: ComponentTraceSettings) -> trace.ComponentTrace:
        traces = install(simulator, settings)
        recorders.extend(traces.recorders)
        return traces

    monkeypatch.setattr(trace.ComponentTrace, "install", keeping_the_recorders)
    run_energy_system(ENERGY_SYSTEM, parameters, result_directory=str(tmp_path / "traced"))
    traces = tmp_path / "traced" / "traces"
    components = {type(recorder.component).__name__: recorder.component for recorder in recorders}
    assert sorted(components) == sorted(TRACED)
    assert sorted(path.name for path in traces.glob("*.jsonl.gz")) == sorted(
        f"{components[name].component_name}.jsonl.gz" for name in TRACED
    )
    unconnected: Dict[str, List[str]] = {}
    for name in TRACED:
        component = components[name]
        path = traces / f"{component.component_name}.jsonl.gz"
        records = list(trace.read(path))
        header = records[0]
        assert header["class"].endswith(f".{name}") and header["implementation"] == "python"
        assert header["input_names"] == [component_input.field_name for component_input in component.inputs]
        assert header["output_names"] == [output.field_name for output in component.outputs]
        assert header["unconnected_inputs"] == [put.field_name for put in component.inputs if put.source_output is None]
        calls = [record for record in records if record["event"] == "call"]
        assert {record["timestep"] for record in calls} == set(range(96))
        assert records[-1] == {"event": "end", "calls": len(calls), "complete": True}
        target = trace.PythonReplayTarget.for_trace(component, path)
        in_order = trace.replay(path, target)
        # More calls than steps: the run took several passes in some steps, and each pass is a call.
        assert in_order.passed and in_order.calls == len(calls) > 96, in_order.mismatches
        shuffled = trace.replay(path, target, shuffle_seed=7)
        assert shuffled.passed, shuffled.mismatches
        unconnected[name] = header["unconnected_inputs"]
    # The controllers are in the test for their unconnected inputs: each step tests whether some input is wired.
    assert unconnected["GenericBoilerController"] and unconnected["HeatDistributionController"]

    run_energy_system(ENERGY_SYSTEM, ONE_DAY_AT_900_S, result_directory=str(tmp_path / "untraced"))
    assert not (tmp_path / "untraced" / "traces").exists()
