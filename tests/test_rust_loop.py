"""The Rust loop and its Python stand-in keep the engine contract of ``hisim/rust_engine/rust_loop.py``.

Two kinds of cases, each run for every engine implementation (``standin``, the Python stand-in
:mod:`hisim.rust_engine.engine_standin`, and ``rust``, the module ``hisim_rust_engine``; ``HISIM_ENGINE_IMPLEMENTATIONS``
limits them, and ``rust`` is skipped when the module is not installed unless ``HISIM_ENGINE_REQUIRED`` is set):

- **The protocol**, on generated plans of toy components that log every call: what each component and hook saw, in
  which order, must be the stand-in's, call by call, and so must the result rows, the pass counts and the errors. The
  toy components converge, converge only once forced, or never converge; some raise.
- **Real energy systems** over a winter day at 60 s and 900 s: the result frame and the pass counts must be the
  Python loop's, bit for bit; with the heat pump's twin switched on the engine runs it natively, within the twins'
  tolerance.
"""

import array
import json
import math
import os
import random
import sys
import types
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import pandas as pd
import pytest
import yaml

from hisim.energy_system.executor import run_energy_system
from hisim.rust_engine import engine_standin, reference_loop, rust_loop, standin, twins

#: The engine implementations every case runs on.
IMPLEMENTATIONS = tuple(name for name in os.environ.get("HISIM_ENGINE_IMPLEMENTATIONS", "standin,rust").split(",") if name)

#: Set, a ``rust`` case whose module is not installed fails instead of being skipped (the gate sets it).
REQUIRED_VARIABLE = "HISIM_ENGINE_REQUIRED"

#: How many generated plans the protocol runs; ``HISIM_ENGINE_TOY_PLANS`` raises it (the gate runs ten times as many).
TOY_PLANS = int(os.environ.get("HISIM_ENGINE_TOY_PLANS", "40"))


def engine_module(implementation: str) -> types.ModuleType:
    """The engine module of an implementation."""
    if implementation == "standin":
        return engine_standin
    if os.environ.get(REQUIRED_VARIABLE):
        import importlib  # pylint: disable=import-outside-toplevel

        return importlib.import_module(rust_loop.ENGINE_MODULES["rust"])
    return pytest.importorskip(rust_loop.ENGINE_MODULES["rust"])


@pytest.fixture(name="implementation", params=IMPLEMENTATIONS)
def fixture_implementation(request: pytest.FixtureRequest) -> str:
    """The engine implementation under test."""
    return str(request.param)


# --- the protocol, on toy components ------------------------------------------------------------------------------


class ToyError(Exception):
    """What a toy component raises when told to."""


class PassLimitReached(Exception):
    """What the toy hooks raise at the pass limit, with what they were given."""


class ToyComponent:
    """A callback component that logs every call and computes its outputs from what the engine gathered.

    ``behaviour`` is ``converging`` (a contraction of its inputs, its state and the timestep), ``forced`` (alternates
    until ``force_convergence``), ``flapping`` (alternates for ever), ``raising`` (raises :class:`ToyError` at a given
    call) or ``interrupting`` (raises ``KeyboardInterrupt`` at a given call).
    """

    def __init__(self, name: str, entry: Dict[str, Any], number_of_values: int, behaviour: str, log: List[Tuple[Any, ...]], raise_at: int = 0) -> None:
        self.name = name
        self.entry = entry
        self.values = [0.0] * number_of_values
        self.behaviour = behaviour
        self.log = log
        self.raise_at = raise_at
        self.calls = 0
        self.state = 0.0
        self.saved = 0.0
        self.flip = 1.0

    def save_state(self) -> None:
        """Log the save and keep the state."""
        self.log.append(("save", self.name))
        self.saved = self.state

    def restore_state(self) -> None:
        """Log the restore and go back to the saved state."""
        self.log.append(("restore", self.name))
        self.state = self.saved

    def simulate(self, timestep: int, force_convergence: bool) -> None:
        """Log what the engine gathered, then compute the outputs as the behaviour says."""
        sources = [slot for slot in self.entry["input_sources"] if slot is not None]
        seen = tuple(self.values[slot] for slot in sorted(set(sources) | set(self.entry["output_slots"])))
        self.log.append(("simulate", self.name, timestep, force_convergence, seen))
        self.calls += 1
        if self.behaviour in ("raising", "interrupting") and self.calls == self.raise_at:
            if self.behaviour == "raising":
                raise ToyError(f"{self.name} fails at call {self.calls}")
            raise KeyboardInterrupt
        inputs = sum(value for value in (self.values[slot] for slot in sources) if not math.isnan(value)) / max(1, len(sources))
        self.state = 0.5 * self.state + 0.25 * inputs + math.sin(timestep + len(self.name))
        for number, slot in enumerate(self.entry["output_slots"]):
            value = self.state + number
            if self.behaviour == "flapping" or (self.behaviour == "forced" and not force_convergence):
                self.flip = -self.flip
                value += self.flip
            if self.behaviour == "converging" and number == 1:
                value = -0.0 if timestep % 2 else math.nan  # the bits of -0.0 and NaN must come back as they are
            self.values[slot] = value


class ToyHooks:
    """Hooks that log what the engine gives them."""

    def __init__(self, log: List[Tuple[Any, ...]], returning_pass_limit: bool = False) -> None:
        self.log = log
        self.returning_pass_limit = returning_pass_limit

    def progress(self, step: int, passes: int, last_step: int, force_convergence: bool) -> None:
        """Progress depends on wall time, so it is checked for its arguments' consistency only."""
        assert step > last_step >= 0 and passes > 0 and isinstance(force_convergence, bool)

    def pass_limit(self, timestep: int, current: List[float], previous: List[float]) -> None:
        """Log the values of the last pass and raise, unless told to return."""
        self.log.append(("pass_limit", timestep, tuple(current), tuple(previous)))
        if not self.returning_pass_limit:
            raise PassLimitReached(timestep)

    def doublecheck(self, timestep: int, row: List[float]) -> None:
        """Log the converged row."""
        self.log.append(("doublecheck", timestep, tuple(row)))


def toy_plan(seed: int) -> Tuple[Dict[str, Any], List[str]]:
    """A random plan and one behaviour per component; the same for a seed."""
    rng = random.Random(seed)
    count = rng.randint(1, 6)
    slots = list(range(sum(rng.randint(1, 3) for _ in range(count)) or 1))
    rng.shuffle(slots)
    number_of_values = len(slots)
    sizes = [1] * count
    for _ in range(number_of_values - count):
        sizes[rng.randrange(count)] += 1
    components, start = [], 0
    for position, size in enumerate(sizes):
        components.append({
            "name": f"toy{position}",
            "kind": "PhysicsComponent",
            "output_slots": slots[start:start + size],
            "input_sources": [rng.choice([None, *range(number_of_values)]) for _ in range(rng.randint(0, 4))],
            "native": None,
        })
        start += size
    order = list(range(count))
    rng.shuffle(order)
    behaviours = [rng.choices(["converging", "forced", "flapping"], weights=[8, 3, 1])[0] for _ in range(count)]
    plan = {
        "number_of_values": number_of_values,
        "timesteps": rng.randint(1, 12),
        "seconds_per_timestep": 900,
        "maximum_passes": rng.randint(12, 30),
        "convergence_threshold": 1e-4,
        "forced_after_passes": rng.randint(1, 10),
        "evaluation_order": order,
        "components": components,
    }
    return plan, behaviours


def run_toy(module: types.ModuleType, plan: Dict[str, Any], behaviours: List[str], make: Optional[Callable[..., ToyComponent]] = None,
            returning_pass_limit: bool = False) -> Tuple[List[Tuple[Any, ...]], Any]:
    """Run a toy plan on an engine module; return the log and the result rows and pass counts, or the error raised."""
    log: List[Tuple[Any, ...]] = []
    make = make or ToyComponent
    components = [make(entry["name"], entry, plan["number_of_values"], behaviour, log) for entry, behaviour in zip(plan["components"], behaviours)]
    loop = module.Loop(json.dumps(plan), components, ToyHooks(log, returning_pass_limit))
    try:
        data, pass_counts = loop.run()
    except (ToyError, PassLimitReached, RuntimeError, KeyboardInterrupt) as error:
        return log, (type(error).__name__, str(error))
    rows = array.array("d")
    rows.frombytes(data)
    return log, ([struct_bits(value) for value in rows], list(pass_counts))


def struct_bits(value: float) -> int:
    """The bits of a float, so that a NaN equals itself and -0.0 differs from 0.0."""
    return int.from_bytes(array.array("d", [value]).tobytes(), sys.byteorder)


def same_log(a: List[Tuple[Any, ...]], b: List[Tuple[Any, ...]]) -> bool:
    """Whether two logs are equal, floats compared by their bits."""
    def bits(entry: Any) -> Any:
        if isinstance(entry, float):
            return struct_bits(entry)
        if isinstance(entry, tuple):
            return tuple(bits(item) for item in entry)
        return entry
    return [bits(entry) for entry in a] == [bits(entry) for entry in b]


@pytest.mark.base
@pytest.mark.parametrize("seed", range(TOY_PLANS))
def test_generated_plans_give_the_standins_calls_rows_and_pass_counts(implementation: str, seed: int) -> None:
    """Every call, row and pass count of a generated plan is the stand-in's.

    That is the saves in the order added, the passes in the evaluation order, the gathered values, the force flags, the
    pass limit, the rows (the bits of -0.0 and NaN included) and the pass counts.
    """
    plan, behaviours = toy_plan(seed)
    expected_log, expected = run_toy(engine_standin, plan, behaviours)
    log, result = run_toy(engine_module(implementation), plan, behaviours)
    assert result == expected, rust_loop.describe(plan)
    assert same_log(log, expected_log), rust_loop.describe(plan)


@pytest.mark.base
@pytest.mark.parametrize("behaviour", ["raising", "interrupting"])
@pytest.mark.parametrize("raise_at", [1, 2, 7])
def test_an_exception_in_a_callback_propagates_unchanged(implementation: str, behaviour: str, raise_at: int) -> None:
    """A component's exception (and a Ctrl-C raised in Python code) leaves the loop as it is, after the same calls."""
    plan, behaviours = toy_plan(3)
    behaviours = ["converging"] * len(behaviours)
    behaviours[0] = behaviour

    def make(name: str, entry: Dict[str, Any], number_of_values: int, chosen: str, log: List[Tuple[Any, ...]]) -> ToyComponent:
        return ToyComponent(name, entry, number_of_values, chosen, log, raise_at=raise_at)

    expected_log, expected = run_toy(engine_standin, plan, behaviours, make)
    log, result = run_toy(engine_module(implementation), plan, behaviours, make)
    assert result == expected and isinstance(result, tuple) and result[0] in ("ToyError", "KeyboardInterrupt")
    assert same_log(log, expected_log)


@pytest.mark.base
def test_a_pass_limit_hook_that_returns_is_a_runtime_error(implementation: str) -> None:
    """The hook must raise; one that returns stops the loop with a RuntimeError, not with a wrong row."""
    plan, _ = toy_plan(5)
    behaviours = ["flapping"] * len(plan["components"])
    _, result = run_toy(engine_module(implementation), plan, behaviours, returning_pass_limit=True)
    assert isinstance(result, tuple) and result[0] == "RuntimeError"


@pytest.mark.base
def test_a_callback_list_that_does_not_fit_the_plan_is_refused(implementation: str) -> None:
    """One callback per component of the plan, None exactly where the plan runs one natively."""
    plan, behaviours = toy_plan(8)
    log: List[Tuple[Any, ...]] = []
    components = [ToyComponent(entry["name"], entry, plan["number_of_values"], b, log) for entry, b in zip(plan["components"], behaviours)]
    module = engine_module(implementation)
    with pytest.raises(ValueError):
        module.Loop(json.dumps(plan), components[:-1], ToyHooks(log))
    with pytest.raises(ValueError):
        module.Loop(json.dumps(plan), [None, *components[1:]], ToyHooks(log))


@pytest.mark.base
def test_the_engine_names_the_twins_it_runs_natively(implementation: str) -> None:
    """Every name is a registered twin; the Rust engine runs at least the heat pump natively."""
    names = list(engine_module(implementation).native_twins())
    assert set(names) <= set(twins.TWINS)
    assert "heat_pump" in names


# --- real energy systems ------------------------------------------------------------------------------------------

#: The energy systems compared: the heat-pump household, and the setup whose heat distribution controller reads its
#: own output past its ports.
FILES = (
    "household_heatpump_building_sizer.energy_system.yaml",
    "automatic_default_connections.energy_system.yaml",
)

#: The cache variables the suite was started with, read at import, before ``tests/conftest.py`` clears them for each
#: test. The real setups get them back: in a read-only checkout (the agents' gate) the fallback ``hisim/inputs/cache``
#: cannot be written.
STARTING_CACHE_VARIABLES = {name: value for name, value in os.environ.items() if name.startswith("HISIM_CACHE")}

#: A January day, when the heat pump, the storages and the controllers all switch.
WINTER_DAY = ("2021-01-10T00:00:00", "2021-01-11T00:00:00")


def simulate(file_name: str, directory: Path, seconds_per_timestep: int) -> Any:
    """Simulate one energy system over the winter day; return its simulator."""
    directory.mkdir(parents=True)
    parameters = directory / "winter_day.simulation.yaml"
    settings = {
        "start_date": WINTER_DAY[0],
        "end_date": WINTER_DAY[1],
        "seconds_per_timestep": seconds_per_timestep,
        "country": "DE",
        "logging_level": 3,
        "post_processing_options": [],
    }
    parameters.write_text(yaml.safe_dump(settings, sort_keys=False), encoding="utf-8")
    energy_systems = Path(__file__).resolve().parents[1] / "energy_systems"
    return run_energy_system(energy_systems / file_name, parameters, result_directory=str(directory / "results")).simulator


def engine_of(simulator: Any) -> Optional[rust_loop.RustLoop]:
    """The Rust loop a simulator ran on, or None for the Python loop."""
    engine = getattr(simulator.run_timestep_loop, "__self__", None)
    return engine if isinstance(engine, rust_loop.RustLoop) else None


@pytest.fixture(name="engine_variable")
def fixture_engine_variable(implementation: str, monkeypatch: pytest.MonkeyPatch) -> str:
    """The ``HISIM_ENGINE`` value of the implementation; the module must be importable. Restores the starting cache."""
    engine_module(implementation)
    monkeypatch.delenv(twins.TWINS_VARIABLE, raising=False)
    for name, value in STARTING_CACHE_VARIABLES.items():
        monkeypatch.setenv(name, value)
    return "rust-standin" if implementation == "standin" else "rust"


@pytest.mark.extendedbase
@pytest.mark.parametrize("seconds_per_timestep", [60, 900])
@pytest.mark.parametrize("file_name", FILES)
def test_the_engine_gives_the_python_loops_results_bit_for_bit(
    engine_variable: str, file_name: str, seconds_per_timestep: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every component called back: a difference means the plan, the call order or the gathering is wrong."""
    monkeypatch.delenv(reference_loop.ENGINE_VARIABLE, raising=False)
    python = simulate(file_name, tmp_path / "python", seconds_per_timestep)
    assert engine_of(python) is None
    monkeypatch.setenv(reference_loop.ENGINE_VARIABLE, engine_variable)
    engine = simulate(file_name, tmp_path / "engine", seconds_per_timestep)
    loop = engine_of(engine)
    assert loop is not None and loop.native_names() == []
    pd.testing.assert_frame_equal(engine.results_data_frame, python.results_data_frame, check_exact=True)
    assert engine.pass_counts == python.pass_counts


@pytest.mark.extendedbase
@pytest.mark.parametrize("seconds_per_timestep", [60, 900])
def test_the_heat_pump_runs_natively_within_the_twins_tolerance(
    engine_variable: str, seconds_per_timestep: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the heat pump's twin switched on, the engine runs it natively, within the twins' tolerance.

    The results agree with the Python loop's within rel 1e-9, abs 1e-12 (``np.exp`` against the C library's ``exp`` in
    the start-up ramp).
    """
    file_name = FILES[0]
    monkeypatch.delenv(reference_loop.ENGINE_VARIABLE, raising=False)
    python = simulate(file_name, tmp_path / "python", seconds_per_timestep)
    module_name = twins.TWINS["heat_pump"].module
    if engine_variable == "rust-standin":  # the mixed mode attaches first; a stand-in module serves it
        module = types.ModuleType(module_name)
        module.Twin = standin.Twin  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, module_name, module)
    monkeypatch.setenv(twins.TWINS_VARIABLE, "heat_pump")
    monkeypatch.setenv(reference_loop.ENGINE_VARIABLE, engine_variable)
    engine = simulate(file_name, tmp_path / "engine", seconds_per_timestep)
    loop = engine_of(engine)
    assert loop is not None and len(loop.native_names()) == 1
    pd.testing.assert_frame_equal(engine.results_data_frame, python.results_data_frame, check_exact=False, rtol=1e-9, atol=1e-12)
