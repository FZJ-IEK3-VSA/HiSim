"""The component harness of the solar thermal system's controller, run as Python, as its stand-in and in Rust.

D9 of ``roadmap/rust_ideas/renovisor_rust_engine_spec.md``. Every case steps a ``SolarThermalSystemController``
(``hisim/components/solar_thermal_system.py``) through a sequence of inputs and asserts that the implementation gives
Python's outputs bit for bit (:func:`harness.assert_same_as_python`); the ``python`` case makes that trivial and exists
for the assertions on the published values, which hold for every implementation.

The controller is a whole component (D18) with no configuration of its own beyond its identity: it switches the solar
pump on when the collector's sensor stands 7 K above the tank's start temperature and off when it falls to 3 K, stops
it while the tank stands above 80 °C until it falls 3 K below, and above the part-load threshold requests the ratio
that ends the tank's step at 80 °C (``hisim/part_load.py``). The saved state, the one the previous step ended with,
chooses both hysteresis edges; restoring does nothing, as the step reads only the saved state. A forced pass republishes
what the collector reported. The configurations cover 60 s, 600 s (the threshold itself, so whole steps), 900 s and
3600 s. Recorded traces (the directories ``HISIM_TWIN_TRACES`` names, else
``tests/rust_twins/traces/solar_thermal_system_controller/``) are replayed in order as well.
"""

import math
import os
import random
from pathlib import Path
from typing import Callable, Dict, List

import pytest

from hisim.components.solar_thermal_system import SolarThermalSystemController, SolarThermalSystemControllerConfig
from hisim.rust_engine import trace
from hisim.simulationparameters import SimulationParameters
from tests.rust_twins import harness
from tests.rust_twins.harness import Step

pytestmark = pytest.mark.base

TWIN = "solar_thermal_system_controller"
Controller = SolarThermalSystemController
MAXIMUM = Controller.MAXIMUM_STORAGE_TEMPERATURE_IN_CELSIUS
RESTART = MAXIMUM - Controller.FULL_STORAGE_RESTART_BELOW_MAXIMUM_IN_KELVIN
SWITCH_ON = Controller.SWITCH_ON_TEMPERATURE_DIFFERENCE_IN_KELVIN
SWITCH_OFF = Controller.SWITCH_OFF_TEMPERATURE_DIFFERENCE_IN_KELVIN


def maker(seconds_per_timestep: int) -> Callable[[], Controller]:
    """A factory of controllers of the standard preset at a step length."""

    def make() -> Controller:
        return Controller(my_simulation_parameters=SimulationParameters.one_day_only(2021, seconds_per_timestep),
                          config=SolarThermalSystemControllerConfig.preset_standard("SolarThermalSystemController"))

    return make


#: The configurations every case runs in: the one preset at four step lengths.
MAKERS: Dict[str, Callable[[], Controller]] = {f"standard_{seconds}s": maker(seconds) for seconds in (60, 600, 900, 3600)}


def point(tank_start: float, sensor: float, *, tank_end: float = -1.0, actual: float = 1.0) -> Dict[str, float]:
    """The inputs of one pass: the tank at the step's start and end, the collector's sensor and its actual ratio."""
    return {
        Controller.StorageTemperatureAtStartOfStepInCelsius: tank_start,
        Controller.StorageTemperatureAtEndOfStepInCelsius: tank_start + 1.0 if tank_end < 0.0 else tank_end,
        Controller.CollectorSensorTemperatureAtStartOfStepInCelsius: sensor,
        Controller.ActualPartLoadRatio: actual,
    }


def operating_point(rng: random.Random) -> Dict[str, float]:
    """A random pass: a tank anywhere from cold to above the stop, a sensor near or far from it."""
    tank = rng.choice([rng.uniform(15.0, 85.0), rng.uniform(70.0, 85.0), MAXIMUM, RESTART, MAXIMUM + 0.01, RESTART - 0.01])
    sensor = tank + rng.choice([SWITCH_ON, SWITCH_OFF, SWITCH_ON + 0.01, SWITCH_OFF - 0.01, rng.uniform(-10.0, 30.0)])
    return point(tank, sensor, tank_end=tank + rng.choice([0.0, 0.5, 3.0, -1.0, rng.uniform(-2.0, 8.0)]),
                 actual=rng.choice([0.0, 1.0, 0.5, rng.uniform(0.0, 1.0)]))


def sequence(seed: int, length: int) -> List[Step]:
    """A sequence of passes with repeated and forced steps; the same for a seed."""
    rng = random.Random(seed)
    steps = []
    current = operating_point(rng)
    for _ in range(length):
        if rng.random() < 0.7:
            fresh = operating_point(rng)
            for name in rng.sample(sorted(current), 2):
                current[name] = fresh[name]
        else:
            current = operating_point(rng)
        steps.append(Step(dict(current), force_convergence=rng.random() < 0.15, passes=rng.choice([1, 1, 2, 3])))
    return steps


@pytest.fixture(name="implementation", params=harness.IMPLEMENTATIONS)
def fixture_implementation(request: pytest.FixtureRequest) -> str:
    """The implementation under test."""
    return str(request.param)


@pytest.mark.parametrize("configuration", sorted(MAKERS))
@pytest.mark.parametrize("seed", range(4))
def test_operating_points_agree_with_python(implementation: str, configuration: str, seed: int) -> None:
    """Single steps at 25 operating points per seed, each from a fresh controller, whose pump did not run before."""
    rng = random.Random(1000 * seed + 3)
    for _ in range(25):
        harness.assert_same_as_python(MAKERS[configuration], implementation, [Step(operating_point(rng), passes=2)])


@pytest.mark.parametrize("configuration", sorted(MAKERS))
@pytest.mark.parametrize("seed", range(6))
def test_sequences_agree_with_python(implementation: str, configuration: str, seed: int) -> None:
    """96-step sequences: both hysteresis bands carried from step to step through the saved state."""
    result = harness.assert_same_as_python(MAKERS[configuration], implementation, sequence(seed, 96))
    assert result.raised is None
    for outputs in result.outputs:
        assert outputs[Controller.ControlSignalToSolarThermalSystem] in (0.0, 1.0)
        # At or below the part-load threshold a forced pass leaves the requested ratio unset (NaN in the harness).
        ratio = outputs[Controller.RequestedPartLoadRatio]
        assert math.isnan(ratio) or 0.0 <= ratio <= 1.0


@pytest.mark.parametrize("configuration", sorted(MAKERS))
def test_the_switch_points_agree_with_python(implementation: str, configuration: str) -> None:
    """The sensor exactly at, just above and just below both switching differences, from a pump that ran and from one
    that did not; the tank exactly at, just above and just below the stop and the restart, with the stop held and not."""
    steps = []
    for tank in (40.0, 76.0):
        for difference in (SWITCH_ON, SWITCH_ON + 1e-9, SWITCH_ON - 1e-9, SWITCH_OFF, SWITCH_OFF + 1e-9, SWITCH_OFF - 1e-9, 5.0):
            steps.append(Step(point(tank, tank + 20.0), passes=2))  # the pump runs: the switch-off edge is next
            steps.append(Step(point(tank, tank + difference), passes=2))
            steps.append(Step(point(tank, tank + difference), passes=2))
    for tank in (MAXIMUM, MAXIMUM + 1e-9, RESTART + 1e-9, RESTART, RESTART - 1e-9, 78.5, MAXIMUM + 2.0, 78.5, RESTART, 60.0):
        steps.append(Step(point(tank, tank + 15.0), passes=2))
    harness.assert_same_as_python(MAKERS[configuration], implementation, steps)


@pytest.mark.parametrize("configuration", sorted(MAKERS))
def test_forced_passes_republish_what_the_collector_reported(implementation: str, configuration: str) -> None:
    """Steps forced from their first pass and steps whose later passes are forced: the pump's signal follows the actual
    ratio the collector reported, and above the part-load threshold the requested ratio holds it."""
    rng = random.Random(41)
    steps = [Step(operating_point(rng), force_convergence=index % 3 != 0, passes=rng.choice([1, 2, 4])) for index in range(48)]
    harness.assert_same_as_python(MAKERS[configuration], implementation, steps)


@pytest.mark.parametrize("configuration", sorted(MAKERS))
def test_part_load_ratios_agree_with_python(implementation: str, configuration: str) -> None:
    """A running pump with the tank's end of step below, inside and above the 80 °C target band, with every actual
    ratio: above the part-load threshold the requested ratio ends the step at the target, at and below it the pump runs
    the whole step."""
    steps = []
    for tank_start in (40.0, 70.0, 79.0):
        for tank_end in (tank_start - 0.5, tank_start, 79.9, 80.0, 80.4, 81.5, 90.0):
            for actual in (1.0, 0.5, 0.0):
                steps.append(Step(point(tank_start, tank_start + 20.0, tank_end=tank_end, actual=actual), passes=2))
    harness.assert_same_as_python(MAKERS[configuration], implementation, steps)


@pytest.mark.parametrize("configuration", sorted(MAKERS))
@pytest.mark.parametrize("unconnected", [Controller.StorageTemperatureAtEndOfStepInCelsius, Controller.ActualPartLoadRatio])
def test_unconnected_store_inputs_agree_with_python(implementation: str, configuration: str, unconnected: str) -> None:
    """An unconnected end temperature or actual ratio reads 0.0."""
    harness.assert_same_as_python(MAKERS[configuration], implementation, sequence(17, 48), unconnected=[unconnected])


@pytest.mark.parametrize("ratio", [1.5, -0.25])
@pytest.mark.parametrize("configuration", sorted(MAKERS))
def test_an_actual_ratio_outside_zero_to_one_is_refused_where_it_is_read(implementation: str, configuration: str, ratio: float) -> None:
    """A forced pass reads the actual ratio always, and an unforced pass of a running pump above the part-load
    threshold reads it too: one outside [0, 1] fails the step with a ValueError there. A pump that stays off, unforced,
    does not read it."""
    off = harness.assert_same_as_python(MAKERS[configuration], implementation, [Step(point(40.0, 30.0, actual=ratio))])
    assert off.raised is None
    forced = harness.assert_same_as_python(MAKERS[configuration], implementation, [Step(point(40.0, 30.0, actual=ratio), force_convergence=True)])
    assert forced.raised == "ValueError"
    running = harness.assert_same_as_python(MAKERS[configuration], implementation, [Step(point(40.0, 60.0, actual=ratio))])
    reads_it = SimulationParameters.one_day_only(2021, int(configuration.split("_")[1][:-1])).runs_part_load()
    assert running.raised == ("ValueError" if reads_it else None)


def test_generated_sequences_agree_with_python(implementation: str) -> None:
    """Sequences hypothesis draws: any step length, any seed, up to 40 steps."""
    hypothesis = pytest.importorskip("hypothesis")
    strategies = hypothesis.strategies

    @hypothesis.settings(max_examples=30, deadline=None, derandomize=True)
    @hypothesis.given(configuration=strategies.sampled_from(sorted(MAKERS)), seed=strategies.integers(0, 2**31),
                      length=strategies.integers(1, 40))
    def check(configuration: str, seed: int, length: int) -> None:
        harness.assert_same_as_python(MAKERS[configuration], implementation, sequence(seed, length))

    check()  # pylint: disable=no-value-for-parameter


def recorded_traces() -> List[Path]:
    """The traces to replay: those in ``HISIM_TWIN_TRACES`` (directories, separated by the path separator) whose
    header names this twin, else ``tests/rust_twins/traces/solar_thermal_system_controller/``."""
    directories = [Path(d) for d in os.environ.get("HISIM_TWIN_TRACES", "").split(os.pathsep) if d]
    paths = sorted(path for directory in directories or [Path(__file__).parent / "traces" / TWIN] for path in directory.glob("*.jsonl.gz"))
    return [path for path in paths if next(trace.read(path)).get("handover", {}).get("twin") == TWIN]


TRACES = recorded_traces()


@pytest.mark.parametrize("path", TRACES, ids=[path.name for path in TRACES])
def test_recorded_traces_replay(implementation: str, path: Path) -> None:
    """Every call of a recorded run gives the recorded outputs: a whole component replays the run in order, as built."""
    result = harness.replay_recorded_trace(path, implementation)
    assert result.passed, f"{result.mismatching_calls} of {result.calls} calls disagree: {result.mismatches[:3]}"
