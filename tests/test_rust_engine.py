"""The Python half of the Rust twins: choosing the twins, the state snapshot, the trace and its diff.

``hisim/rust_engine/`` is only active when a run asks for it; these tests check that asking works, that not asking
changes nothing, and the tools the pilot relies on: a snapshot that restores bit for bit, a trace whose replay on the
component that recorded it agrees, and a diff that names the first call where two traces part.
"""

import gzip
import json
import math
import sys
import types
from pathlib import Path
from typing import Any, Dict, List

import pytest

from hisim.energy_system.executor import SimulationParametersReader
from hisim.energy_system.parameters_format import ParameterFileWriter, ParameterNormalisation
from hisim.rust_engine import standin, trace, twins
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
    assert [spec.name for spec in twins.switched_on(Choosing.parameters(["*"]))] == sorted(twins.TWINS)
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
