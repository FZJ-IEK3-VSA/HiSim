"""The component harness of the heat pump's hot-water controller, run as Python, as its twin's stand-in and as its twin.

D9 of ``roadmap/rust_ideas/renovisor_rust_engine_spec.md``, as for the heat pump and the building. Every case steps a
``MoreAdvancedHeatPumpHPLibControllerDHW`` through a sequence of inputs and asserts that the implementation gives
Python's outputs bit for bit (:func:`harness.assert_same_as_python`); the ``python`` case makes that trivial and exists
for the assertions on the published values, which hold for every implementation.

The cases cover the controller's configurations (:data:`CONFIGURATIONS`: the preset 40/60 °C band with a 15/15 min
hot-water priority at 900 s and 60 s, absolute priority, a long priority at 60 s and a narrow band) and, for each,
operating points, the switch points of the hysteresis hit exactly, with and without the energy manager's raise
(:func:`edge_points`), charges that space heating interrupts and resumes (:func:`priority_run`), sequences with
repeated and forced passes, unconnected inputs and generated sequences. Recorded traces
(``tests/rust_twins/traces/heat_pump_controller_dhw/``, or the directories ``HISIM_TWIN_TRACES`` names) are replayed as
well.
"""

import dataclasses
import os
import random
from pathlib import Path
from typing import Any, Callable, Dict, List

import pytest

from hisim.components.more_advanced_heat_pump.controller_dhw import (
    MoreAdvancedHeatPumpHPLibControllerDHW as Controller,
    MoreAdvancedHeatPumpHPLibControllerDHWConfig as ControllerConfig,
)
from hisim.rust_engine import standin, trace, twins
from hisim.simulationparameters import SimulationParameters
from tests.rust_twins import harness
from tests.rust_twins.harness import Step

pytestmark = pytest.mark.base

TWIN = "heat_pump_controller_dhw"


def controller_factory(*, seconds_per_timestep: int = 900, **fields: Any) -> Callable[[], Controller]:
    """A factory of controllers of one configuration, a fresh one per call; ``fields`` replace the preset's."""

    def make() -> Controller:
        config = dataclasses.replace(ControllerConfig.preset_standard("HeatPumpControllerDHW"), **fields)
        return Controller(my_simulation_parameters=SimulationParameters.one_day_only(2021, seconds_per_timestep), config=config)

    return make


#: The configurations every case runs in.
CONFIGURATIONS: Dict[str, Callable[[], Controller]] = {
    "standard_900s": controller_factory(),
    "standard_60s": controller_factory(seconds_per_timestep=60),
    "absolute_priority_900s": controller_factory(maximum_hot_water_priority_time_in_seconds=0.0),
    "long_priority_60s": controller_factory(seconds_per_timestep=60, maximum_hot_water_priority_time_in_seconds=600.0,
                                            space_heating_interval_after_hot_water_priority_in_seconds=420.0),
    "narrow_band_900s": controller_factory(t_min_dhw_storage_in_celsius=45.0, t_max_dhw_storage_in_celsius=55.0,
                                           charge_end_below_target_in_kelvin=1.5, maximum_hot_water_priority_time_in_seconds=1800.0,
                                           space_heating_interval_after_hot_water_priority_in_seconds=1000.0),
}

BANDS = {name: (make().config.t_min_dhw_storage_in_celsius, make().config.t_max_dhw_storage_in_celsius,
                make().config.charge_end_below_target_in_kelvin) for name, make in CONFIGURATIONS.items()}


def switch_points(configuration: str, raise_in_kelvin: float) -> Dict[str, float]:
    """The hysteresis's switch points as the controller computes them, in the same order of operations."""
    minimum, maximum, charge_end = BANDS[configuration]
    return {"on": minimum, "off": maximum + raise_in_kelvin - charge_end, "raise_on": maximum - charge_end}


def operating_point(rng: random.Random, configuration: str) -> Dict[str, float]:
    """The inputs of one pass: the tank's start-of-step temperature, the energy manager's raise, space heating's signal."""
    raise_in_kelvin = rng.choice([0.0, 0.0, 0.0, 5.0, rng.uniform(0.0, 12.0)])
    points = switch_points(configuration, raise_in_kelvin)
    tank = rng.choice([points["on"], points["off"], points["raise_on"], points["on"] - 0.01, points["off"] - 0.01,
                       points["raise_on"] - 0.01, rng.uniform(25.0, 72.0), rng.uniform(25.0, 72.0)])
    return {
        Controller.WaterTemperatureInputFromDHWStorage: tank,
        Controller.DHWStorageTemperatureModifier: raise_in_kelvin,
        Controller.SpaceHeatingStateFromController: rng.choice([0.0, 1.0, 1.0, -1.0]),
    }


def sequence(seed: int, length: int, configuration: str) -> List[Step]:
    """A sequence of operating points with repeated passes and some forced steps; the same for a seed."""
    rng = random.Random(seed)
    steps = []
    point = operating_point(rng, configuration)
    for _ in range(length):
        if rng.random() < 0.7:  # most steps change only a few inputs, as in a run
            for name in rng.sample(sorted(point), 1):
                point[name] = operating_point(rng, configuration)[name]
        else:
            point = operating_point(rng, configuration)
        steps.append(Step(dict(point), force_convergence=rng.random() < 0.15, passes=rng.choice([1, 1, 2, 3])))
    return steps


def edge_points(configuration: str) -> List[Step]:
    """A tank that walks across every switch point, hitting each exactly, with no raise and with one."""
    steps = []
    for raise_in_kelvin in (0.0, 4.0, 0.0):
        points = switch_points(configuration, raise_in_kelvin)
        for tank in (points["on"] + 0.5, points["on"], points["on"] - 0.01, points["raise_on"] - 0.01, points["raise_on"],
                     points["off"] - 0.01, points["off"], points["off"] + 0.5, points["raise_on"] - 0.01, points["on"]):
            steps.append(Step({Controller.WaterTemperatureInputFromDHWStorage: tank, Controller.DHWStorageTemperatureModifier: raise_in_kelvin,
                               Controller.SpaceHeatingStateFromController: 0.0}, passes=2))
    return steps


def priority_run(configuration: str) -> List[Step]:
    """A cold tank charged while space heating asks for heat throughout, so the priority limit interrupts and resumes
    the charge, then space heating stops asking within an interval, then the tank reaches its target."""
    minimum, maximum, charge_end = BANDS[configuration]
    steps = []
    for index in range(70):
        tank = minimum - 5.0 if index < 55 else maximum - charge_end + 0.1
        heating_asks = 0.0 if 40 <= index < 44 else 1.0
        steps.append(Step({Controller.WaterTemperatureInputFromDHWStorage: tank, Controller.DHWStorageTemperatureModifier: 0.0,
                           Controller.SpaceHeatingStateFromController: heating_asks}, force_convergence=index % 9 == 8, passes=2))
    return steps


@pytest.fixture(name="implementation", params=harness.IMPLEMENTATIONS)
def fixture_implementation(request: pytest.FixtureRequest) -> str:
    """The implementation under test."""
    return str(request.param)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("seed", range(4))
def test_operating_points_agree_with_python(implementation: str, configuration: str, seed: int) -> None:
    """Single steps at 20 operating points per seed, each from a fresh controller, which starts without a charge."""
    rng = random.Random(1000 * seed + 7)
    for _ in range(20):
        harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, [Step(operating_point(rng, configuration), passes=2)])


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("seed", range(4))
def test_sequences_agree_with_python(implementation: str, configuration: str, seed: int) -> None:
    """96-step sequences: the charge and the priority timer carried from step to step, forced passes republishing."""
    result = harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, sequence(seed, 96, configuration))
    for step, outputs in zip(sequence(seed, 96, configuration), result.outputs):
        assert outputs[Controller.State_dhw] in (0.0, 2.0)
        assert outputs[Controller.ChargesWithoutRaise] in (0.0, 1.0)
        assert outputs[Controller.ChargesWithoutRaise] == 0.0 or outputs[Controller.State_dhw] == 2.0
        if not step.force_convergence:
            _, maximum, _ = BANDS[configuration]
            assert outputs[Controller.SupplyTemperatureSetForDHWInCelsius] == maximum + step.inputs[Controller.DHWStorageTemperatureModifier]


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_the_switch_points_agree_with_python(implementation: str, configuration: str) -> None:
    """The tank at, just below and just above every switch point: on below t_min, off at the raised target less the
    charge end, on with a raise below the unraised target less the charge end."""
    result = harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, edge_points(configuration))
    assert {outputs[Controller.State_dhw] for outputs in result.outputs} == {0.0, 2.0}


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_the_priority_limit_agrees_with_python(implementation: str, configuration: str) -> None:
    """A charge interrupted for space heating after its maximum time and resumed after the interval, or never
    interrupted with absolute priority."""
    result = harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, priority_run(configuration))
    commanded = [outputs[Controller.State_dhw] for outputs in result.outputs[:40]]
    assert 2.0 in commanded
    assert (0.0 in commanded) == (configuration != "absolute_priority_900s")


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_forced_passes_republish_the_last_free_decision(implementation: str, configuration: str) -> None:
    """Steps whose later passes are forced, and a step forced from its first pass, which republishes the step before."""
    rng = random.Random(23)
    steps = [Step(operating_point(rng, configuration), force_convergence=index % 3 != 0, passes=rng.choice([1, 2, 4])) for index in range(40)]
    harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, steps)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("unconnected", [(Controller.DHWStorageTemperatureModifier,), (Controller.SpaceHeatingStateFromController,),
                                         (Controller.DHWStorageTemperatureModifier, Controller.SpaceHeatingStateFromController)])
def test_unconnected_inputs_agree_with_python(implementation: str, configuration: str, unconnected: tuple) -> None:
    """Without the energy manager there is no raise; without a space-heating controller no charge is interrupted."""
    harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, priority_run(configuration) + sequence(17, 48, configuration),
                                  unconnected=unconnected)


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
    header names this twin, else ``tests/rust_twins/traces/heat_pump_controller_dhw/``."""
    directories = [Path(d) for d in os.environ.get("HISIM_TWIN_TRACES", "").split(os.pathsep) if d]
    paths = sorted(path for directory in directories or [Path(__file__).parent / "traces" / TWIN] for path in directory.glob("*.jsonl.gz"))
    return [path for path in paths if next(trace.read(path)).get("handover", {}).get("twin") == TWIN]


TRACES = recorded_traces()


@pytest.mark.parametrize("path", TRACES, ids=[path.name for path in TRACES])
def test_recorded_traces_replay(implementation: str, path: Path) -> None:
    """Every call of a recorded run, replayed from its recorded state, gives the recorded outputs and next state."""
    header = next(trace.read(path))
    if implementation == "python":
        target: trace.ReplayTarget = trace.PythonReplayTarget(standin.component_from_handover(header["handover"]))
    else:
        module = standin if implementation == "standin" else pytest.importorskip(twins.TWINS[TWIN].module)
        target = twins.TwinReplayTarget(module, header)
    tolerances = (harness.REL_TOL, harness.ABS_TOL) if implementation == "rust" else (0.0, 0.0)
    result = trace.replay(path, target, *tolerances)
    assert result.passed, f"{result.mismatching_calls} of {result.calls} calls disagree: {result.mismatches[:3]}"
