"""The component harness of the heat distribution controller, run as Python, as its twin's stand-in and as its twin.

D9 of ``roadmap/rust_ideas/renovisor_rust_engine_spec.md``, as for the other twins. Every case steps a
``HeatDistributionController`` (``hisim/components/heat_distribution_system.py``) through a sequence of inputs and
asserts that the implementation gives Python's outputs bit for bit (:func:`harness.assert_same_as_python`); the
``python`` case makes that trivial and exists for the assertions on the published values, which hold for every
implementation.

The cases cover the controller's configurations (:data:`CONFIGURATIONS`: heating only and with cooling enabled, at
900 s, where the floor rule sets the circuit's fraction, at 600 s, the part-load threshold, where it does not, and at
60 s) and, for each, operating points, the valve's every transition (a demand of exactly 0, of either sign of zero, of
NaN), sequences with repeated and forced passes (the state of the last free pass republished, also by a step forced
from its first pass), the floor rule's every case, an unwired buffer and an unwired room temperature, the refusal of an
actual ratio outside [0, 1], extreme inputs and generated sequences. Recorded traces
(``tests/rust_twins/traces/heat_distribution_controller/``, or the directories ``HISIM_TWIN_TRACES`` names) are
replayed as well.
"""

import dataclasses
import math
import os
import random
from pathlib import Path
from typing import Callable, Dict, List

import pytest

from hisim.components.heat_distribution_system import HeatDistributionController as Controller
from hisim.components.heat_distribution_system import HeatDistributionControllerConfig as ControllerConfig
from hisim.config import ComponentID
from hisim.rust_engine import standin, trace, twins
from hisim.simulationparameters import SimulationParameters
from tests.rust_twins import harness
from tests.rust_twins.harness import Step

pytestmark = pytest.mark.base

TWIN = "heat_distribution_controller"
DEMAND = Controller.TheoreticalThermalBuildingDemand
SEASON = Controller.HeatingSeason
ROOM = Controller.TemperatureIndoorAirAtStartOfStepInCelsius
END = Controller.WaterTemperatureAtEndOfStepFromWaterStorageInCelsius
END_WITHOUT = Controller.WaterTemperatureAtEndOfStepWithoutHeatDistributionFromWaterStorageInCelsius
ACTUAL = Controller.ActualPartLoadRatio
STATE = Controller.State
REQUESTED = Controller.RequestedPartLoadRatio
#: The buffer's two end temperatures: unwired, the circuit runs whole steps.
BUFFER_INPUTS = (END, END_WITHOUT)


def controller_factory(*, seconds_per_timestep: int = 900, cooling_enabled: bool = False) -> Callable[[], Controller]:
    """A factory of controllers of one configuration, a fresh one per call."""

    def make() -> Controller:
        config = dataclasses.replace(
            ControllerConfig(component_id=ComponentID(name="HeatDistributionController"), heating_load_of_building_in_watt=8000.0),
            cooling_enabled=cooling_enabled,
        )
        controller: Controller = Controller(my_simulation_parameters=SimulationParameters.one_day_only(2021, seconds_per_timestep), config=config)
        return controller

    return make


#: The configurations every case runs in.
CONFIGURATIONS: Dict[str, Callable[[], Controller]] = {
    "heating_900s": controller_factory(),
    "heating_600s_at_threshold": controller_factory(seconds_per_timestep=600),
    "heating_60s": controller_factory(seconds_per_timestep=60),
    "cooling_900s": controller_factory(cooling_enabled=True),
    "cooling_60s": controller_factory(seconds_per_timestep=60, cooling_enabled=True),
}


def operating_point(rng: random.Random) -> Dict[str, float]:
    """The inputs of one pass: the building's demand, the season, the room and the buffer's end temperatures, the ratio.

    The end temperatures lie around the room's start temperature, so every case of the floor rule occurs: the buffer
    ending at or below the room without the circuit, a circuit that took nothing, and a fall that the rule scales.
    """
    room = rng.choice([20.0, 21.5, rng.uniform(15.0, 26.0)])
    end_without = rng.choice([room, room - 0.5, room + 0.01, room + 2.0, rng.uniform(room - 5.0, room + 15.0)])
    end = rng.choice([end_without, end_without + 0.3, end_without - 0.2, end_without - 4.0, room, rng.uniform(room - 8.0, end_without + 1.0)])
    return {
        DEMAND: rng.choice([0.0, 0.0, -0.0, 300.0, -300.0, 1e-300, -1e-300, rng.uniform(-6000.0, 9000.0)]),
        SEASON: rng.choice([1.0, 1.0, 0.0, 0.5, 0.5000001, 0.4999999]),
        ROOM: room,
        END: end,
        END_WITHOUT: end_without,
        ACTUAL: rng.choice([0.0, 1.0, 0.5, 1e-9, rng.uniform(0.0, 1.0)]),
    }


def sequence(seed: int, length: int) -> List[Step]:
    """A sequence of operating points with repeated passes and some forced steps; the same for a seed."""
    rng = random.Random(seed)
    steps = []
    point = operating_point(rng)
    for _ in range(length):
        if rng.random() < 0.7:  # most steps change only a few inputs, as in a run
            for name in rng.sample(sorted(point), 2):
                point[name] = operating_point(rng)[name]
        else:
            point = operating_point(rng)
        steps.append(Step(dict(point), force_convergence=rng.random() < 0.2, passes=rng.choice([1, 1, 2, 3])))
    return steps


def transitions() -> List[Step]:
    """Demands that walk the valve through every transition: closed, heating, closed, cooling, heating again, with
    zeros of both signs, a NaN and the season on and off; each step twice, the second forced on the opposite demand."""
    steps = []
    for demand in (0.0, 500.0, 200.0, -200.0, 0.0, -500.0, -0.0, -300.0, 300.0, math.nan, 0.0, math.nan, -1.0, 0.0, 1.0):
        for season in (1.0, 0.0):
            point = {DEMAND: demand, SEASON: season, ROOM: 20.0, END: 30.0, END_WITHOUT: 31.0, ACTUAL: 0.6}
            steps.append(Step(point, passes=2))
            steps.append(Step({**point, DEMAND: -demand}, force_convergence=True))
    return steps


def floor_rule_points() -> List[Step]:
    """The floor rule's cases hit exactly, each with a heating valve: the buffer ending at, just above and below the
    room without the circuit; a circuit that ran nothing or took nothing; a fall scaled into, at and beyond [0, 1]."""
    steps = [Step({DEMAND: 500.0, SEASON: 1.0, ROOM: 20.0, END: 20.0, END_WITHOUT: 20.0, ACTUAL: 1.0})]
    for end_without, end, actual in ((20.0, 18.0, 1.0), (20.0 + 1e-12, 18.0, 1.0), (19.99, 18.0, 1.0), (25.0, 20.0, 0.0),
                                     (25.0, 25.0, 0.7), (25.0, 25.5, 0.7), (25.0, 20.0, 1.0), (25.0, 15.0, 1.0), (25.0, 24.0, 1.0),
                                     (25.0, 22.5, 0.4), (25.0, 10.0, 0.25), (25.0, -0.0, 1.0), (30.0, 29.999999, 1e-9)):
        steps.append(Step({DEMAND: 500.0, SEASON: 1.0, ROOM: 20.0, END: end, END_WITHOUT: end_without, ACTUAL: actual}, passes=2))
    return steps


@pytest.fixture(name="implementation", params=harness.IMPLEMENTATIONS)
def fixture_implementation(request: pytest.FixtureRequest) -> str:
    """The implementation under test."""
    return str(request.param)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("seed", range(4))
def test_operating_points_agree_with_python(implementation: str, configuration: str, seed: int) -> None:
    """Two steps at 20 operating points per seed, each from a fresh controller: the valve opens in the first."""
    rng = random.Random(1000 * seed + 17)
    for _ in range(20):
        point = operating_point(rng)
        harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, [Step(point, passes=2), Step(operating_point(rng), passes=2)])


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("seed", range(4))
def test_sequences_agree_with_python(implementation: str, configuration: str, seed: int) -> None:
    """96-step sequences with repeated and forced passes; the published state is the valve's, from 1 to -1."""
    steps = sequence(seed, 96)
    result = harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, steps)
    for outputs in result.outputs:
        assert outputs[STATE] in (1.0, 0.0, -1.0)
        assert 0.0 <= outputs[REQUESTED] <= 1.0


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_the_valve_transitions_agree_with_python(implementation: str, configuration: str) -> None:
    """Every transition of the valve, a forced pass after each holding the free pass's state."""
    steps = transitions()
    result = harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, steps)
    for number in range(1, len(steps), 2):  # a forced step republishes the state of the free step before it
        assert result.outputs[number][STATE] == result.outputs[number - 1][STATE]


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_the_floor_rule_agrees_with_python(implementation: str, configuration: str) -> None:
    """The floor rule's every case, hit exactly; above the threshold it sets fractions, at and below it 1."""
    result = harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, floor_rule_points())
    if not CONFIGURATIONS[configuration]().part_load.runs_part_load:
        assert all(outputs[REQUESTED] == 1.0 for outputs in result.outputs)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_forced_steps_agree_with_python(implementation: str, configuration: str) -> None:
    """Steps forced in every pass, also from a step's first pass and over several steps: the state of the last free
    pass is published again, and the fraction is still set by the floor rule from it."""
    rng = random.Random(41)
    steps = [Step(operating_point(rng), force_convergence=index % 4 != 0, passes=rng.choice([1, 2, 4])) for index in range(48)]
    harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, steps)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_a_forced_first_step_publishes_the_initial_state(implementation: str, configuration: str) -> None:
    """A run whose first step is forced publishes the closed valve the controller starts with."""
    result = harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation,
                                           [Step({DEMAND: 500.0, SEASON: 1.0, ROOM: 20.0, END: 30.0, END_WITHOUT: 31.0}, force_convergence=True)])
    assert result.outputs[0][STATE] == 0.0 and result.outputs[0][REQUESTED] == 0.0


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("unconnected", [BUFFER_INPUTS, (END,), (END_WITHOUT,), (ROOM,), (ACTUAL,), (ROOM, ACTUAL, *BUFFER_INPUTS)],
                         ids=["buffer", "end", "end_without", "room", "actual", "all_optional"])
def test_unwired_inputs_agree_with_python(implementation: str, configuration: str, unconnected: tuple) -> None:
    """An unwired buffer (either end temperature) runs the circuit whole steps; an unwired room or ratio reads 0.0."""
    harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, floor_rule_points() + sequence(23, 48), unconnected=unconnected)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("actual", [-1e-12, 1.0000001, math.nan, math.inf], ids=["below_0", "above_1", "nan", "inf"])
@pytest.mark.parametrize("forced", [False, True], ids=["free", "forced"])
def test_refusals_agree_with_python(implementation: str, configuration: str, actual: float, forced: bool) -> None:
    """An actual ratio outside [0, 1] stops a heating step that sets a fraction, free or forced, with the same error;
    where no fraction is set (at and below the threshold, a closed or cooling valve) nothing reads it."""
    point = {DEMAND: 500.0, SEASON: 1.0, ROOM: 20.0, END: 24.0, END_WITHOUT: 25.0, ACTUAL: 0.5}
    steps = [Step(point), Step({**point, ACTUAL: actual}, force_convergence=forced), Step(point)]
    result = harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, steps)
    runs_fractions = CONFIGURATIONS[configuration]().part_load.runs_part_load
    assert result.raised == ("ValueError" if runs_fractions else None)
    cooling = [Step({**point, DEMAND: -500.0}), Step({**point, DEMAND: -500.0, ACTUAL: actual}, force_convergence=forced)]
    harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, cooling)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("value", [math.inf, -math.inf, math.nan, 1e300, -1e300, 5e-324], ids=["inf", "minus_inf", "nan", "huge", "minus_huge", "subnormal"])
def test_extreme_inputs_agree_with_python(implementation: str, configuration: str, value: float) -> None:
    """An infinite, NaN, huge or subnormal demand, room or end temperature, each in turn."""
    base = {DEMAND: 500.0, SEASON: 1.0, ROOM: 20.0, END: 24.0, END_WITHOUT: 25.0, ACTUAL: 0.5}
    for name in (DEMAND, ROOM, END, END_WITHOUT, SEASON):
        harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation,
                                      [Step(base, passes=2), Step({**base, name: value}, passes=2), Step(base)])


def test_generated_sequences_agree_with_python(implementation: str) -> None:
    """Sequences hypothesis draws: any configuration, any seed, up to 30 steps."""
    hypothesis = pytest.importorskip("hypothesis")
    strategies = hypothesis.strategies

    @hypothesis.settings(max_examples=25, deadline=None, derandomize=True)
    @hypothesis.given(configuration=strategies.sampled_from(sorted(CONFIGURATIONS)), seed=strategies.integers(0, 2**31),
                      length=strategies.integers(1, 30))
    def check(configuration: str, seed: int, length: int) -> None:
        harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, sequence(seed, length))

    check()  # pylint: disable=no-value-for-parameter


def recorded_traces() -> List[Path]:
    """The traces to replay: those in ``HISIM_TWIN_TRACES`` (directories, separated by the path separator) whose
    header names this twin, else ``tests/rust_twins/traces/heat_distribution_controller/``."""
    directories = [Path(d) for d in os.environ.get("HISIM_TWIN_TRACES", "").split(os.pathsep) if d]
    paths = sorted(path for directory in directories or [Path(__file__).parent / "traces" / TWIN] for path in directory.glob("*.jsonl.gz"))
    return [path for path in paths if next(trace.read(path)).get("handover", {}).get("twin") == TWIN]


TRACES = recorded_traces()


@pytest.mark.parametrize("path", TRACES, ids=[path.name for path in TRACES])
def test_recorded_traces_replay(implementation: str, path: Path) -> None:
    """Every call of a recorded run, replayed from its recorded state, gives the recorded outputs."""
    header = next(trace.read(path))
    if implementation == "python":
        component = standin.component_from_handover(header["handover"])
        target: trace.ReplayTarget = trace.PythonReplayTarget(component)
        # The replay target feeds every input; an input the run left unwired stays unwired, as in the stand-in, since
        # an unwired buffer makes the circuit run whole steps.
        for component_input, connected in zip(component.inputs, header["handover"]["connected_inputs"]):
            if not connected:
                component_input.source_output = None
    else:
        module = standin if implementation == "standin" else pytest.importorskip(twins.TWINS[TWIN].module)
        target = twins.TwinReplayTarget(module, header)
    tolerances = (harness.REL_TOL, harness.ABS_TOL) if implementation == "rust" else (0.0, 0.0)
    result = trace.replay(path, target, *tolerances)
    assert result.passed, f"{result.mismatching_calls} of {result.calls} calls disagree: {result.mismatches[:3]}"
