"""The component harness of the district heating substation's controller: defined cases, run as Python, as the stand-in
of its twin, and as its twin.

D9 of ``roadmap/rust_ideas/renovisor_rust_engine_spec.md``. Every case steps a controller (``DistrictHeatingController``,
``hisim/components/generic_district_heating.py``) through a sequence of inputs and asserts that the implementation gives
Python's outputs bit for bit (:func:`harness.assert_same_as_python`); the ``python`` case makes that trivial and exists
for the assertions that hold for every implementation.

The controller is the diverter valve in front of the substation: each unforced pass decides the mode from the heating
season, the distribution water's temperature against the heating curve's set temperature plus the hysteresis, and the
hot-water tank's start-of-step temperature against the 60 °C aim (a charge starts below the aim less the hysteresis and,
latched by the mode of the step before, goes on up to the aim), then publishes the lifts it asks the substation for, the
hot-water supply set temperature and the mode. The mode is its one state: saved and restored around every pass, kept
by a forced pass, which publishes nothing. The configurations (:data:`CONFIGURATIONS`) are with and without hot water,
exclusive and parallel, at three hysteresis widths and two step lengths. For each: operating points, multi-step
sequences with repeated and forced passes that cross the thresholds, the thresholds themselves, non-finite inputs,
unconnected inputs, the configurations the constructor refuses, and generated sequences. Recorded traces
(``tests/rust_twins/traces/district_heating_controller/``, or the directories ``HISIM_TWIN_TRACES`` names) are replayed
as well.
"""

import dataclasses
import math
import os
import random
from pathlib import Path
from typing import Callable, Dict, List, Tuple

import pytest

from hisim.components.generic_district_heating import DistrictHeatingController, DistrictHeatingControllerConfig
from hisim.config import ComponentID
from hisim.rust_engine import trace, twins
from hisim.simulationparameters import SimulationParameters
from tests.rust_twins import harness
from tests.rust_twins.harness import Step

pytestmark = pytest.mark.base

TWIN = "district_heating_controller"
Ctl = DistrictHeatingController


def controller_factory(with_hot_water: bool, parallel: bool, hysteresis_in_kelvin: float = 15.0,
                       seconds_per_timestep: int = 900) -> Callable[[], DistrictHeatingController]:
    """A factory of controllers of one configuration and step length, a fresh one per call."""

    def make() -> DistrictHeatingController:
        config = DistrictHeatingControllerConfig(component_id=ComponentID(name="DistrictHeatingController"),
                                                 with_domestic_hot_water_preparation=with_hot_water,
                                                 hysteresis_water_temperature_offset_in_celsius=hysteresis_in_kelvin,
                                                 parallel_space_heating_and_dhw_option=parallel)
        return Ctl(my_simulation_parameters=SimulationParameters.one_day_only(2021, seconds_per_timestep), config=config)

    return make


#: The configurations every case runs in: the RenoVisor system's (hot water, parallel, 15 K) at two step lengths, the
#: exclusive one, one without hot water (exclusive and parallel), and two other hysteresis widths.
CONFIGURATIONS: Dict[str, Callable[[], DistrictHeatingController]] = {
    "hot_water_parallel_900s": controller_factory(True, True),
    "hot_water_parallel_60s": controller_factory(True, True, seconds_per_timestep=60),
    "hot_water_exclusive_900s": controller_factory(True, False),
    "hot_water_exclusive_60s": controller_factory(True, False, seconds_per_timestep=60),
    "space_heating_only_900s": controller_factory(False, False),
    "space_heating_only_parallel_900s": controller_factory(False, True),
    "hot_water_parallel_hysteresis_5k_900s": controller_factory(True, True, 5.0),
    "hot_water_exclusive_hysteresis_59k_900s": controller_factory(True, False, 59.5),
}

WITH_HOT_WATER = sorted(name for name in CONFIGURATIONS if name.startswith("hot_water"))


def input_names(configuration: str) -> List[str]:
    """The controller's input names in one configuration."""
    return [port.field_name for port in CONFIGURATIONS[configuration]().inputs]


INPUTS = {name: input_names(name) for name in CONFIGURATIONS}


def same(configuration: str, implementation: str, steps: List[Step], unconnected: Tuple[str, ...] = ()) -> harness.SequenceResult:
    """:func:`harness.assert_same_as_python` on one configuration."""
    return harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, steps, unconnected=unconnected)


def operating_point(rng: random.Random, configuration: str) -> Dict[str, float]:
    """The inputs of one step: a heating curve's set temperature, the distribution water around it, the season, and
    the tank around the thresholds of its charge."""
    set_temperature = rng.uniform(25.0, 55.0)
    point = {
        Ctl.SpaceHeatingSupplyTemperatureSetInCelsius: set_temperature,
        Ctl.WaterTemperatureInputFromHeatDistributionSystem: set_temperature + rng.uniform(-20.0, 25.0),
        Ctl.HeatingSeason: rng.choice([1.0, 1.0, 0.0]),
    }
    if configuration in WITH_HOT_WATER:
        point[Ctl.WaterTemperatureInputFromWarmWaterStorage] = rng.uniform(30.0, 65.0)
    return point


def sequence(seed: int, length: int, configuration: str) -> List[Step]:
    """A sequence whose tank cools by draws and warms by charges, so the charge starts, latches and ends; with repeated
    passes and some forced steps; the same for a seed."""
    rng = random.Random(seed)
    steps = []
    point = operating_point(rng, configuration)
    for _ in range(length):
        if Ctl.WaterTemperatureInputFromWarmWaterStorage in point:
            point[Ctl.WaterTemperatureInputFromWarmWaterStorage] += rng.uniform(-4.0, 4.0)
        point[Ctl.WaterTemperatureInputFromHeatDistributionSystem] += rng.uniform(-3.0, 3.0)
        if rng.random() < 0.1:
            point[Ctl.HeatingSeason] = 1.0 - point[Ctl.HeatingSeason]
        if rng.random() < 0.1:
            point[Ctl.SpaceHeatingSupplyTemperatureSetInCelsius] = rng.uniform(25.0, 55.0)
        steps.append(Step(dict(point), force_convergence=rng.random() < 0.15, passes=rng.choice([1, 1, 2, 3])))
    return steps


@pytest.fixture(name="implementation", params=harness.IMPLEMENTATIONS)
def fixture_implementation(request: pytest.FixtureRequest) -> str:
    """The implementation under test."""
    return str(request.param)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("seed", range(3))
def test_operating_points_agree_with_python(implementation: str, configuration: str, seed: int) -> None:
    """Single steps at 20 operating points per seed, each from a fresh controller (mode off)."""
    rng = random.Random(1000 * seed + 37)
    for _ in range(20):
        same(configuration, implementation, [Step(operating_point(rng, configuration))])


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("seed", range(4))
def test_sequences_agree_with_python(implementation: str, configuration: str, seed: int) -> None:
    """120-step sequences: the mode carried from step to step, restored before every repeated pass, kept by a forced
    pass."""
    same(configuration, implementation, sequence(seed, 120, configuration))


def test_a_forced_pass_publishes_nothing_and_keeps_the_mode(implementation: str) -> None:
    """A forced pass returns before it reads an input: every output stays unset, and the next pass decides from the
    mode before it."""
    configuration = "hot_water_exclusive_900s"
    cold = {Ctl.SpaceHeatingSupplyTemperatureSetInCelsius: 40.0, Ctl.WaterTemperatureInputFromHeatDistributionSystem: 30.0,
            Ctl.HeatingSeason: 1.0, Ctl.WaterTemperatureInputFromWarmWaterStorage: 40.0}
    lukewarm = {**cold, Ctl.WaterTemperatureInputFromWarmWaterStorage: 50.0}
    result = same(configuration, implementation, [Step(cold), Step(lukewarm, force_convergence=True), Step(lukewarm)])
    assert all(math.isnan(value) for value in result.outputs[1].values())
    assert result.outputs[2][Ctl.OperatingMode] == result.outputs[0][Ctl.OperatingMode]


@pytest.mark.parametrize("configuration", WITH_HOT_WATER)
def test_thresholds_agree_with_python(implementation: str, configuration: str) -> None:
    """The tank exactly at the switch-on point and at the aim, the distribution water exactly at the set temperature
    plus the hysteresis, the season at 0.5, each after a step that started a charge and after one that did not."""
    hysteresis = CONFIGURATIONS[configuration]().config.hysteresis_water_temperature_offset_in_celsius
    base = {Ctl.SpaceHeatingSupplyTemperatureSetInCelsius: 40.0, Ctl.WaterTemperatureInputFromHeatDistributionSystem: 30.0,
            Ctl.HeatingSeason: 1.0, Ctl.WaterTemperatureInputFromWarmWaterStorage: 60.0}
    variants = [
        {Ctl.WaterTemperatureInputFromWarmWaterStorage: 60.0 - hysteresis},
        {Ctl.WaterTemperatureInputFromWarmWaterStorage: math.nextafter(60.0 - hysteresis, 0.0)},
        {Ctl.WaterTemperatureInputFromWarmWaterStorage: 60.0},
        {Ctl.WaterTemperatureInputFromWarmWaterStorage: math.nextafter(60.0, 0.0)},
        {Ctl.WaterTemperatureInputFromWarmWaterStorage: 75.0},
        {Ctl.WaterTemperatureInputFromHeatDistributionSystem: 40.0 + hysteresis},
        {Ctl.WaterTemperatureInputFromHeatDistributionSystem: math.nextafter(40.0 + hysteresis, 0.0)},
        {Ctl.WaterTemperatureInputFromHeatDistributionSystem: 41.0},
        {Ctl.HeatingSeason: 0.5},
        {Ctl.HeatingSeason: math.nextafter(0.5, 1.0)},
    ]
    charging = {**base, Ctl.WaterTemperatureInputFromWarmWaterStorage: 20.0}
    for variant in variants:
        same(configuration, implementation, [Step({**base, **variant})])
        same(configuration, implementation, [Step(charging), Step({**base, **variant})])


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf, 1e300, -1e300, -0.0])
@pytest.mark.parametrize("name", [Ctl.SpaceHeatingSupplyTemperatureSetInCelsius, Ctl.WaterTemperatureInputFromHeatDistributionSystem,
                                  Ctl.HeatingSeason, Ctl.WaterTemperatureInputFromWarmWaterStorage])
def test_extreme_inputs_agree_with_python(implementation: str, name: str, value: float) -> None:
    """A non-finite or extreme input, after a step that started a charge: a NaN fails every comparison."""
    configuration = "hot_water_parallel_900s"
    charging = {Ctl.SpaceHeatingSupplyTemperatureSetInCelsius: 40.0, Ctl.WaterTemperatureInputFromHeatDistributionSystem: 30.0,
                Ctl.HeatingSeason: 1.0, Ctl.WaterTemperatureInputFromWarmWaterStorage: 20.0}
    same(configuration, implementation, [Step(charging), Step({**charging, name: value}), Step(charging)])


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_unconnected_inputs_agree_with_python(implementation: str, configuration: str) -> None:
    """Inputs left without a source read 0.0: the season off, a tank at 0 °C that always charges."""
    names = INPUTS[configuration]
    same(configuration, implementation, sequence(17, 24, configuration), unconnected=tuple(names[::2]))
    same(configuration, implementation, sequence(19, 24, configuration), unconnected=tuple(names[1::2]))


def test_the_hot_water_set_temperature_is_the_tank_plus_the_lift(implementation: str) -> None:
    """The hot-water supply set temperature is the tank's start temperature plus the lift asked for."""
    configuration = "hot_water_parallel_60s"
    steps = [dataclasses.replace(step, force_convergence=False) for step in sequence(23, 60, configuration)]
    for step, outputs in zip(steps, same(configuration, implementation, steps).outputs):
        assert outputs[Ctl.SupplyTemperatureSetForDHWInCelsius] == (
            step.inputs[Ctl.WaterTemperatureInputFromWarmWaterStorage] + outputs[Ctl.DeltaTemperatureNeededForDHW])


def rust_module() -> object:
    """The Rust twin's module; the case is skipped when it is not built, unless ``HISIM_TWIN_REQUIRED`` is set."""
    if os.environ.get(harness.TWIN_REQUIRED_VARIABLE):
        return __import__(twins.TWINS[TWIN].module)
    return pytest.importorskip(twins.TWINS[TWIN].module)


@pytest.mark.parametrize("hysteresis", [0.0, -5.0, 60.0, 75.0, math.nan, math.inf])
def test_a_hysteresis_the_constructor_refuses(implementation: str, hysteresis: float) -> None:
    """A hysteresis not above 0 K and below the 60 °C aim is refused when the controller is built (``ValueError``):
    Python's constructor refuses it, and the twin refuses a hand-over that carries it."""
    if implementation != "rust":
        with pytest.raises(ValueError, match="hysteresis_water_temperature_offset_in_celsius"):
            controller_factory(True, True, hysteresis)()
        return
    handover = twins.TWINS[TWIN].handover(CONFIGURATIONS["hot_water_parallel_900s"]())
    handover["config"]["hysteresis_water_temperature_offset_in_celsius"] = hysteresis
    module = rust_module()
    with pytest.raises(ValueError, match="^ValueError"):
        module.Twin(twins.handover_json(handover))  # type: ignore[attr-defined]


def test_generated_sequences_agree_with_python(implementation: str) -> None:
    """Sequences hypothesis draws: any configuration, any seed, up to 40 steps."""
    hypothesis = pytest.importorskip("hypothesis")
    strategies = hypothesis.strategies

    @hypothesis.settings(max_examples=30, deadline=None, derandomize=True)
    @hypothesis.given(configuration=strategies.sampled_from(sorted(CONFIGURATIONS)), seed=strategies.integers(0, 2**31),
                      length=strategies.integers(1, 40))
    def check(configuration: str, seed: int, length: int) -> None:
        same(configuration, implementation, sequence(seed, length, configuration))

    check()  # pylint: disable=no-value-for-parameter


def recorded_traces() -> List[Path]:
    """The traces to replay: those in ``HISIM_TWIN_TRACES`` (directories, separated by the path separator) whose
    header names this twin, else ``tests/rust_twins/traces/district_heating_controller/``."""
    directories = [Path(d) for d in os.environ.get("HISIM_TWIN_TRACES", "").split(os.pathsep) if d]
    paths = sorted(path for directory in directories or [Path(__file__).parent / "traces" / TWIN] for path in directory.glob("*.jsonl.gz"))
    return [path for path in paths if next(trace.read(path)).get("handover", {}).get("twin") == TWIN]


TRACES = recorded_traces()


@pytest.mark.parametrize("path", TRACES, ids=[path.name for path in TRACES])
def test_recorded_traces_replay(implementation: str, path: Path) -> None:
    """Every call of a recorded run gives the recorded outputs: a whole component replays the run in order, as built."""
    result = harness.replay_recorded_trace(path, implementation)
    assert result.passed, f"{result.mismatching_calls} of {result.calls} calls disagree: {result.mismatches[:3]}"
