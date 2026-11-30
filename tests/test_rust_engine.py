"""The Python half of the Rust twins: choosing the twins, the state snapshot, the trace and its diff.

``hisim/rust_engine/`` is only active when a run asks for it; these tests check that asking works, that not asking
changes nothing, and the tools the pilot relies on: a snapshot that restores bit for bit, a trace whose replay on the
component that recorded it agrees, and a diff that names the first call where two traces part.
"""

import dataclasses
import enum
import gzip
import json
import math
import sys
import types
from pathlib import Path
from typing import Any, Dict, List, NamedTuple, Optional

import numpy as np

import pytest

from hisim import loadtypes as lt
from hisim.energy_system.executor import SimulationParametersReader
from hisim.energy_system.parameters_format import ParameterFileWriter, ParameterNormalisation
from hisim.components.more_advanced_heat_pump.heat_pump import MoreAdvancedHeatPumpHPLib
from hisim.rust_engine import audit, census, standin, trace, twins
from hisim.rust_engine.snapshot import StateSnapshot
from hisim.simulationparameters import SimulationParameters
from tests.rust_twins import harness
from tests.rust_twins.test_more_advanced_heat_pump import CONFIGURATIONS, sequence

pytestmark = pytest.mark.base


class Choosing:
    """Which twins a run asks for."""

    @staticmethod
    def parameters(rust_twins: Any = None) -> SimulationParameters:
        """One day at 900 s with the given ``rust_twins``."""
        parameters = SimulationParameters.one_day_only(2021, 900)
        parameters.rust_twins = SimulationParameters.validated_rust_twins(rust_twins)
        return parameters


def test_no_twin_is_asked_for_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without the field and the variable, no twin is switched on."""
    monkeypatch.delenv(twins.TWINS_VARIABLE, raising=False)
    assert not SimulationParameters.one_day_only(2021, 900).rust_twins
    assert not twins.switched_on(Choosing.parameters())


def test_the_field_names_twins_and_the_variable_overrides_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """``rust_twins`` chooses; ``HISIM_TWINS``, when set, replaces it, also by an empty value."""
    monkeypatch.delenv(twins.TWINS_VARIABLE, raising=False)
    assert [spec.name for spec in twins.switched_on(Choosing.parameters(["heat_pump"]))] == ["heat_pump"]
    assert sorted(spec.name for spec in twins.switched_on(Choosing.parameters(["*"]))) == sorted(twins.TWINS)
    monkeypatch.setenv(twins.TWINS_VARIABLE, "")
    assert not twins.switched_on(Choosing.parameters(["heat_pump"]))


def test_an_unknown_name_and_a_bare_string_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """A name no twin has fails the run; a string instead of a list fails the parameters."""
    monkeypatch.delenv(twins.TWINS_VARIABLE, raising=False)
    with pytest.raises(ValueError, match="not registered twins"):
        twins.switched_on(Choosing.parameters(["heatpump"]))
    with pytest.raises(TypeError, match="list of twin names"):
        SimulationParameters.validated_rust_twins("heat_pump")


def test_a_named_twin_must_be_installed_while_every_twin_takes_what_is_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    """``["heat_pump"]`` without its module fails; ``["*"]`` leaves the heat pump in Python."""
    monkeypatch.delenv(twins.TWINS_VARIABLE, raising=False)
    monkeypatch.setitem(sys.modules, twins.TWINS["heat_pump"].module, None)  # an import of it now fails
    heat_pump = CONFIGURATIONS["air_parallel_900s"]()
    with pytest.raises(ModuleNotFoundError):
        twins.attach_switched_on([heat_pump], Choosing.parameters(["heat_pump"]))
    assert not twins.attach_switched_on([heat_pump], Choosing.parameters(["*"]))
    assert not hasattr(heat_pump, "rust_twin")


def test_an_installed_twin_is_attached(monkeypatch: pytest.MonkeyPatch) -> None:
    """With a module that serves the contract, the heat pump's step, save and restore go to it."""
    monkeypatch.delenv(twins.TWINS_VARIABLE, raising=False)
    module = types.ModuleType(twins.TWINS["heat_pump"].module)
    module.Twin = standin.Twin  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, module.__name__, module)
    heat_pump = CONFIGURATIONS["air_parallel_900s"]()
    assert twins.attach_switched_on([heat_pump], Choosing.parameters(["*"])) == ["HeatPump -> hisim_rust_heat_pump"]
    shim = getattr(heat_pump, "rust_twin")
    assert heat_pump.i_simulate.__func__ is type(shim).i_simulate  # type: ignore[attr-defined]


def test_the_run_record_names_the_twins_only_when_there_are_any() -> None:
    """A parameter set without twins normalises and renders as before; one with twins carries a ``rust_twins`` line."""
    plain = ParameterNormalisation.normalise(Choosing.parameters())
    assert ParameterNormalisation.RUST_TWINS_KEY not in plain
    assert "rust_twins" not in ParameterFileWriter.text(plain)
    named = ParameterNormalisation.normalise(Choosing.parameters(["heat_pump"]))
    text = ParameterFileWriter.text(named)
    assert 'rust_twins: ["heat_pump"]' in text


def test_a_parameters_file_with_twins_reads_back(tmp_path: Path) -> None:
    """The rendered line is read back into the same list."""
    path = tmp_path / "twins.simulation.yaml"
    path.write_text(ParameterFileWriter.text(ParameterNormalisation.normalise(Choosing.parameters(["heat_pump", "*"]))), encoding="utf-8")
    assert SimulationParametersReader.read(path).rust_twins == ["heat_pump", "*"]


def test_a_snapshot_restores_the_state_bit_for_bit() -> None:
    """After a few steps, a snapshot put on a fresh heat pump makes it take the same next step."""
    make = CONFIGURATIONS["air_series_cycling_900s"]
    stepped = harness.Stepper(make(), "python")
    for timestep, step in enumerate(sequence(3, 12)):
        stepped.step(timestep, step.inputs, step.force_convergence, step.passes)
    snapshot = StateSnapshot.take(stepped.component)
    assert snapshot["state.time_on_heating"] == stepped.component.state.time_on_heating
    assert "heatpump.hplib_heat_pump.delta_t" in snapshot
    fresh = harness.Stepper(make(), "python")
    StateSnapshot.restore(fresh.component, snapshot, [key for key in snapshot if key.startswith(("state.", "previous_state."))])
    probe = sequence(4, 1)[0]
    assert fresh.step(12, probe.inputs) == pytest.approx(stepped.step(12, probe.inputs), nan_ok=True, rel=0, abs=0)


def write_trace(path: Path, calls: List[Dict[str, Any]]) -> Path:
    """A trace file of a header and these calls."""
    with gzip.open(path, "wt", encoding="utf-8") as file:
        file.write(json.dumps({"event": "header", "component": "C"}) + "\n")
        for number, call in enumerate(calls):
            record = {"event": "call", "timestep": number, "pass": 0, "force_convergence": False, "inputs": {"x": 1.0},
                      "state_before": {"s": 0.0}, "state_after": {"s": 1.0}, "outputs": {"y": 2.0}, "set": ["y"], **call}
            file.write(json.dumps(record) + "\n")
    return path


class WiredOrNot:
    """A step that asks whether its input ``b`` is wired, as ``StartOfStepPartLoadControl.store_is_wired`` does: wired,
    it outputs ``a + b``; unwired, -1."""

    def __init__(self) -> None:
        source = types.SimpleNamespace(load_type=lt.LoadTypes.ANY, unit=lt.Units.ANY, energy_port=None)
        self.component_name = "WiredOrNot"
        self.a = types.SimpleNamespace(field_name="a", source_output=source)
        self.b = types.SimpleNamespace(field_name="b", source_output=source)
        self.inputs = [self.a, self.b]
        self.y = types.SimpleNamespace(field_name="y", global_index=-1)
        self.outputs = [self.y]

    def i_simulate(self, timestep: int, stsv: Any, force_convergence: bool) -> None:  # pylint: disable=unused-argument
        """Output ``a + b`` when ``b`` is wired, else -1."""
        wired = self.b.source_output is not None
        stsv.set_output_value(self.y, stsv.get_input_value(self.a) + stsv.get_input_value(self.b) if wired else -1.0)


def test_a_python_replay_leaves_the_inputs_the_run_left_unwired(tmp_path: Path) -> None:
    """Bead 4fhq.47: a run that left ``b`` unwired took the unwired branch on every call. Replayed with the run's
    connection flags, the Python component takes it too; fed on every input, it computes a step the run never took."""
    path = write_trace(tmp_path / "w.jsonl.gz", [{"inputs": {"a": 1.0, "b": 0.0}, "outputs": {"y": -1.0}} for _ in range(3)])
    assert trace.replay(path, trace.PythonReplayTarget(WiredOrNot(), [True, False]), keys=[]).passed
    assert not trace.replay(path, trace.PythonReplayTarget(WiredOrNot()), keys=[]).passed
    with pytest.raises(ValueError, match="1 connection flags for the 2 inputs"):
        trace.PythonReplayTarget(WiredOrNot(), [True])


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


def test_the_trace_selection_reads_names_and_steps(monkeypatch: pytest.MonkeyPatch) -> None:
    """Names by class or component name, an inclusive step range, nothing traced without names."""
    monkeypatch.delenv(trace.COMPONENTS_VARIABLE, raising=False)
    assert trace.TraceSelection.from_environment() is None
    monkeypatch.setenv(trace.COMPONENTS_VARIABLE, "MoreAdvancedHeatPumpHPLib, Building")
    monkeypatch.setenv(trace.STEPS_VARIABLE, "96:191")
    selection = trace.TraceSelection.from_environment()
    assert selection is not None and selection.names == ("MoreAdvancedHeatPumpHPLib", "Building")
    assert selection.covers(96) and selection.covers(191) and not selection.covers(192) and not selection.covers(95)
    assert selection.wants(CONFIGURATIONS["air_parallel_900s"]())
    monkeypatch.setenv(trace.STEPS_VARIABLE, "soon")
    with pytest.raises(ValueError, match="first:last"):
        trace.TraceSelection.from_environment()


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


def test_state_set_between_calls_counts_as_mutable(tmp_path: Path) -> None:
    """A path that only ``i_save_state`` changes, between calls, is part of the state a replay sets."""
    path = write_trace(tmp_path / "a.jsonl.gz", [{"state_before": {"s": 0.0, "step_start": 1.0}, "state_after": {"s": 0.0, "step_start": 1.0}},
                                                 {"state_before": {"s": 0.0, "step_start": 2.0}, "state_after": {"s": 0.0, "step_start": 2.0}}])
    assert trace.mutable_keys(path) == ["step_start"]


def test_the_static_scan_follows_the_step_and_finds_what_the_protocol_asks_about() -> None:
    """The heat pump's step: its state writes, the hplib lift, the cache, np.exp and the grid rounding."""
    scan = audit.static_scan(MoreAdvancedHeatPumpHPLib)
    assert "state.time_on_heating" in scan.self_writes and "heatpump.delta_t" in scan.self_writes
    assert "calculation_cache[...]" in scan.self_writes and scan.numpy_calls == ["np.exp"] and scan.round_calls >= 1
    assert not scan.repository_uses and scan.lines > 500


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


def test_handover_json_is_strict_and_writes_null_for_non_finite_floats() -> None:
    """A NaN or infinity in a hand-over would reach a twin as a bare token that strict JSON parsers refuse."""
    text = twins.handover_json({"a": math.nan, "b": [1.0, math.inf, {"c": -math.inf}], "d": 2})
    assert json.loads(text) == {"a": None, "b": [1.0, None, {"c": None}], "d": 2}
    assert "NaN" not in text and "Infinity" not in text


def test_state_types_follow_the_annotation_over_the_value() -> None:
    """A float field initialised with the int 0 would be handed over as an int, and the twin's snapshot would drift."""
    @dataclasses.dataclass
    class State:
        """A state with an int and a float field, both holding ints."""

        counter: int
        energy_in_joule: float
        limit_in_watt: Optional[float]

    class Plain:
        """An object without annotations."""

        lift_in_kelvin = 5.0

    class Component:
        """A component holding the state and the plain object."""

        state = State(counter=0, energy_in_joule=0, limit_in_watt=0)
        device = Plain()

    attributes = {"state.counter": 0, "state.energy_in_joule": 0, "state.limit_in_watt": 0, "device.lift_in_kelvin": 5.0}
    assert twins.state_types(Component(), attributes, list(attributes)) == {
        "state.counter": "int", "state.energy_in_joule": "float", "state.limit_in_watt": "float", "device.lift_in_kelvin": "float"}
    with pytest.raises(ValueError, match="device.missing"):
        twins.state_types(Component(), {"device.missing": None}, ["device.missing"])


def test_the_loop_census_counts_types_unconnected_reads_direct_access_and_foreign_writes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A census that missed an int output, an unconnected read or a write past the ports would let the Rust loop's
    float vector change results unnoticed."""
    from hisim import component as cp  # pylint: disable=import-outside-toplevel

    def port(name: str, index: int) -> types.SimpleNamespace:
        """An output with a name and a slot."""
        return types.SimpleNamespace(field_name=name, global_index=index, get_pretty_name=lambda: f"other - {name}")

    own, foreign = port("Power", 0), port("Elsewhere", 1)
    unconnected = types.SimpleNamespace(field_name="Ratio", source_output=None)

    class Stepper:
        """A component that does each thing the census looks for once per call."""

        component_name = "Stepper"
        outputs = [own]

        def i_simulate(self, _timestep: int, stsv: Any, _force_convergence: bool) -> None:
            """Publish an int, a float and a numpy float, read an unconnected input and the values past the ports."""
            stsv.get_input_value(unconnected)
            stsv.set_output_value(own, 3)
            stsv.set_output_value(own, 2.5)
            stsv.set_output_value(own, np.float64(1.5))
            stsv.set_output_value(foreign, stsv.values[0])

    stepper = Stepper()
    wrapper = types.SimpleNamespace(my_component=stepper, calculate_component=stepper.i_simulate)
    monkeypatch.setenv(census.CENSUS_VARIABLE, "1")
    assert census.install([wrapper]) == 1
    values = cp.SingleTimeStepValues(2)
    wrapper.calculate_component(0, values, False)
    wrapper.calculate_component(1, values, False)
    path = census.write(str(tmp_path))
    assert path is not None
    record = json.loads(path.read_text(encoding="utf-8"))["Stepper"]
    assert record["calls"] == 2
    assert record["published_types"]["Power"] == {"int": 2, "float": 2, "numpy.float64": 2}
    assert record["unconnected_reads"] == {"Ratio": 2}
    assert record["direct_values_access"] == 2
    assert record["foreign_writes"] == {"other - Elsewhere": 2}
    assert census.write(str(tmp_path)) is None
