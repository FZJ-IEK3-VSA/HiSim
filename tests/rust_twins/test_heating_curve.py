"""The component harness of the heating curve, run as Python, as its twin's stand-in and as its twin.

D9 of ``roadmap/rust_ideas/renovisor_rust_engine_spec.md``, as for the other twins. Every case steps a
``HeatingCurveController`` (``hisim/components/heating_curve.py``) through a sequence of inputs and asserts that the
implementation gives Python's outputs bit for bit (:func:`harness.assert_same_as_python`); the ``python`` case makes that
trivial and exists for the assertions on the published values, which hold for every implementation.

The cases cover the curve's configurations (:data:`CONFIGURATIONS`: the three emitter types, the three heating
thresholds the sizing law gives, two design days, a room set temperature below the cooling floor, both step lengths)
and, for each, operating points over the year's day means with and without the energy manager's raise, the branch
points hit exactly (a day mean at the threshold, at the room set temperature, at the design day), the two refusals (a
raise that puts the raised room at or below the design day, or below the day mean), NaN and infinite inputs, forced
passes, an unconnected raise and generated sequences. Recorded traces (``tests/rust_twins/traces/heating_curve/``, or the
directories ``HISIM_TWIN_TRACES`` names) are replayed as well.
"""

import dataclasses
import math
import os
import random
from pathlib import Path
from typing import Any, Callable, Dict, List

import pytest

from hisim.components.heating_curve import HeatDistributionSystemType as EmitterType
from hisim.components.heating_curve import HeatingCurveController as Curve
from hisim.components.heating_curve import HeatingCurveControllerConfig as CurveConfig
from hisim.rust_engine import standin, trace, twins
from hisim.simulationparameters import SimulationParameters
from tests.rust_twins import harness
from tests.rust_twins.harness import Step

pytestmark = pytest.mark.base

TWIN = "heating_curve"
DAY_MEAN = Curve.DailyAverageOutsideTemperature
RAISE = Curve.BuildingTemperatureModifierInKelvin
SUPPLY = Curve.SpaceHeatingSupplyTemperatureSetInCelsius
SEASON = Curve.HeatingSeason


def curve_factory(*, seconds_per_timestep: int = 900, emitter: EmitterType = EmitterType.FLOORHEATING, threshold: float = 18.0,
                  design_day: float = -7.0, room: float = 20.0, **fields: Any) -> Callable[[], Curve]:
    """A factory of heating curves of one resolved configuration, a fresh one per call."""

    def make() -> Curve:
        config = dataclasses.replace(
            CurveConfig.preset_building_derived("HeatingCurve"),
            set_heating_threshold_outside_temperature_in_celsius=threshold,
            heat_distribution_system_type=emitter,
            heating_reference_temperature_in_celsius=design_day,
            set_heating_temperature_for_building_in_celsius=room,
            **fields,
        )
        return Curve(my_simulation_parameters=SimulationParameters.one_day_only(2021, seconds_per_timestep), config=config)

    return make


#: The configurations every case runs in.
CONFIGURATIONS: Dict[str, Callable[[], Curve]] = {
    "floor_18_900s": curve_factory(),
    "floor_18_60s": curve_factory(seconds_per_timestep=60),
    "radiator_20_cold_design_day": curve_factory(emitter=EmitterType.RADIATOR, threshold=20.0, design_day=-14.0),
    "low_temperature_radiator_16_warm_room": curve_factory(emitter=EmitterType.LOW_TEMPERATURE_RADIATOR, threshold=16.0,
                                                           design_day=-10.0, room=22.0),
    "radiator_room_below_cooling_floor": curve_factory(emitter=EmitterType.RADIATOR, threshold=16.0, design_day=-12.0, room=17.5),
}

PARAMETERS = {name: (make().heating_threshold_in_celsius, make().heating_reference_temperature_in_celsius,
                     make().room_set_temperature_in_celsius) for name, make in CONFIGURATIONS.items()}


def operating_point(rng: random.Random, configuration: str) -> Dict[str, float]:
    """The inputs of one pass: a day mean over the year's range or at a branch point, and the energy manager's raise."""
    threshold, design_day, room = PARAMETERS[configuration]
    day_mean = rng.choice([threshold, room, design_day, threshold + 0.1, threshold - 0.1, room - 1e-9, room + 1e-9,
                           rng.uniform(-18.0, 28.0), rng.uniform(-18.0, 28.0), rng.uniform(-18.0, 28.0)])
    raise_in_kelvin = rng.choice([0.0, 0.0, 0.0, 2.0, 5.0, rng.uniform(0.0, 8.0)])
    return {DAY_MEAN: day_mean, RAISE: raise_in_kelvin}


def sequence(seed: int, length: int, configuration: str) -> List[Step]:
    """A sequence of operating points with repeated passes and some forced steps; the same for a seed."""
    rng = random.Random(seed)
    steps = []
    point = operating_point(rng, configuration)
    for _ in range(length):
        if rng.random() < 0.7:  # a day mean holds for a whole day, so most steps change only the raise or nothing
            if rng.random() < 0.5:
                point[RAISE] = operating_point(rng, configuration)[RAISE]
        else:
            point = operating_point(rng, configuration)
        steps.append(Step(dict(point), force_convergence=rng.random() < 0.15, passes=rng.choice([1, 1, 2, 3])))
    return steps


def branch_points(configuration: str) -> List[Step]:
    """Day means that walk across the threshold, the room set temperature and the design day, hitting each exactly,
    with no raise and with one."""
    threshold, design_day, room = PARAMETERS[configuration]
    steps = []
    for raise_in_kelvin in (0.0, 3.0):
        for day_mean in (design_day - 5.0, design_day, design_day + 0.5, 0.0, threshold - 0.01, threshold, threshold + 0.01,
                         room - 0.01, room, room + 0.01, 19.0, 25.0, -0.0):
            steps.append(Step({DAY_MEAN: day_mean, RAISE: raise_in_kelvin}, passes=2))
    return steps


@pytest.fixture(name="implementation", params=harness.IMPLEMENTATIONS)
def fixture_implementation(request: pytest.FixtureRequest) -> str:
    """The implementation under test."""
    return str(request.param)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("seed", range(4))
def test_operating_points_agree_with_python(implementation: str, configuration: str, seed: int) -> None:
    """Single steps at 25 operating points per seed, each from a fresh curve."""
    rng = random.Random(1000 * seed + 11)
    for _ in range(25):
        harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, [Step(operating_point(rng, configuration), passes=2)])


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("seed", range(4))
def test_sequences_agree_with_python(implementation: str, configuration: str, seed: int) -> None:
    """96-step sequences with repeated and forced passes; the curve holds no state, so every free step stands alone."""
    steps = sequence(seed, 96, configuration)
    result = harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, steps)
    threshold, _, _ = PARAMETERS[configuration]
    for step, outputs in zip(steps, result.outputs):
        if step.force_convergence:
            assert math.isnan(outputs[SUPPLY]) and math.isnan(outputs[SEASON])  # a forced pass sets nothing
        else:
            assert outputs[SEASON] == float(step.inputs[DAY_MEAN] <= threshold)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_the_branch_points_agree_with_python(implementation: str, configuration: str) -> None:
    """The day mean at, just below and just above the threshold, the room set temperature and the design day."""
    result = harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, branch_points(configuration))
    make = CONFIGURATIONS[configuration]
    _, design_day, room = PARAMETERS[configuration]
    for step, outputs in zip(branch_points(configuration), result.outputs):
        if step.inputs[DAY_MEAN] > room:
            assert outputs[SUPPLY] == max(room, Curve.MINIMAL_COOLING_SUPPLY_TEMPERATURE_IN_CELSIUS)
        elif step.inputs[DAY_MEAN] == design_day and step.inputs[RAISE] == 0.0:
            assert outputs[SUPPLY] == make().emitter_design.maximal_supply_temperature_in_celsius


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize(
    "inputs",
    [
        {DAY_MEAN: 0.0, RAISE: -60.0},  # the raised room at or below the design day
        {DAY_MEAN: 0.0, RAISE: math.nan},  # a NaN raise
        {DAY_MEAN: math.nan, RAISE: 0.0},  # a NaN day mean takes the heating branch and has a NaN load fraction
        {DAY_MEAN: 15.0, RAISE: -16.0},  # the raised room below the day mean: a negative load fraction
    ],
    ids=["below_design_day", "nan_raise", "nan_day_mean", "negative_load_fraction"],
)
def test_refusals_agree_with_python(implementation: str, configuration: str, inputs: Dict[str, float]) -> None:
    """A step the curve refuses ends the sequence with the same error in every implementation."""
    _, design_day, room = PARAMETERS[configuration]
    refusing = dict(inputs)
    if refusing[RAISE] == -16.0:  # keep the day mean below the room and the raised room below the day mean
        refusing[DAY_MEAN] = room - 1.0
        refusing[RAISE] = -2.0
    if refusing[RAISE] == -60.0:
        refusing[RAISE] = design_day - room - 1.0
    result = harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation,
                                           [Step({DAY_MEAN: 2.0, RAISE: 0.0}), Step(refusing), Step({DAY_MEAN: 2.0, RAISE: 0.0})])
    assert result.raised == "ValueError"


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("day_mean", [math.inf, -math.inf, 1e300, -1e300], ids=["inf", "minus_inf", "huge", "minus_huge"])
def test_extreme_day_means_agree_with_python(implementation: str, configuration: str, day_mean: float) -> None:
    """An infinite or huge day mean: the cooling branch above the room, an unbounded supply far below the design day."""
    harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, [Step({DAY_MEAN: day_mean, RAISE: 0.0}),
                                                                                  Step({DAY_MEAN: day_mean, RAISE: 2.5})])


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_forced_passes_set_nothing(implementation: str, configuration: str) -> None:
    """Steps whose later passes are forced, and steps forced from their first pass, which set no output."""
    rng = random.Random(29)
    steps = [Step(operating_point(rng, configuration), force_convergence=index % 3 != 0, passes=rng.choice([1, 2, 4])) for index in range(40)]
    harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, steps)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_an_unconnected_raise_agrees_with_python(implementation: str, configuration: str) -> None:
    """Without the energy manager the raise reads 0.0."""
    harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, branch_points(configuration) + sequence(17, 48, configuration),
                                  unconnected=(RAISE,))


def test_generated_sequences_agree_with_python(implementation: str) -> None:
    """Sequences hypothesis draws: any configuration, any seed, up to 30 steps."""
    hypothesis = pytest.importorskip("hypothesis")
    strategies = hypothesis.strategies

    @hypothesis.settings(max_examples=25, deadline=None, derandomize=True)
    @hypothesis.given(configuration=strategies.sampled_from(sorted(CONFIGURATIONS)), seed=strategies.integers(0, 2**31),
                      length=strategies.integers(1, 30))
    def check(configuration: str, seed: int, length: int) -> None:
        harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, sequence(seed, length, configuration))

    check()  # pylint: disable=no-value-for-parameter


def recorded_traces() -> List[Path]:
    """The traces to replay: those in ``HISIM_TWIN_TRACES`` (directories, separated by the path separator) whose
    header names this twin, else ``tests/rust_twins/traces/heating_curve/``."""
    directories = [Path(d) for d in os.environ.get("HISIM_TWIN_TRACES", "").split(os.pathsep) if d]
    paths = sorted(path for directory in directories or [Path(__file__).parent / "traces" / TWIN] for path in directory.glob("*.jsonl.gz"))
    return [path for path in paths if next(trace.read(path)).get("handover", {}).get("twin") == TWIN]


TRACES = recorded_traces()


@pytest.mark.parametrize("path", TRACES, ids=[path.name for path in TRACES])
def test_recorded_traces_replay(implementation: str, path: Path) -> None:
    """Every call of a recorded run, replayed from its recorded state, gives the recorded outputs."""
    header = next(trace.read(path))
    if implementation == "python":
        target: trace.ReplayTarget = trace.PythonReplayTarget(standin.component_from_handover(header["handover"]))
    else:
        module = standin if implementation == "standin" else pytest.importorskip(twins.TWINS[TWIN].module)
        target = twins.TwinReplayTarget(module, header)
    tolerances = (harness.REL_TOL, harness.ABS_TOL) if implementation == "rust" else (0.0, 0.0)
    result = trace.replay(path, target, *tolerances)
    assert result.passed, f"{result.mismatching_calls} of {result.calls} calls disagree: {result.mismatches[:3]}"
