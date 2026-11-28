"""The component harness of the space-heating buffer: defined cases, run as Python, as the stand-in of its twin, and as
its twin.

D9 of ``roadmap/rust_ideas/renovisor_rust_engine_spec.md``, as for the heat pump and the building. Every case steps a
``SimpleHotWaterStorage`` through a sequence of inputs and asserts that the implementation gives Python's outputs bit for
bit (:func:`harness.assert_same_as_python`); the ``python`` case makes that trivial and exists for the physical
assertions, which hold for every implementation.

The cases cover the buffer's three models and where it stands (:data:`CONFIGURATIONS`): the iterated mixed node at
60 s, the start-of-step node at 900 s, both in the heated zone, in an unheated space and outdoors, a buffer in series
with its heat source, a small and a large vessel, and the mass-mixing path without a heat exchanger, whose outlets
depend on the controller state. For each: operating points (generators charging or idle, a second generator, the
distribution drawing or not, cold and warm surroundings), multi-step sequences with repeated and forced passes,
unconnected optional inputs, and generated sequences. Recorded traces (``tests/rust_twins/traces/hot_water_storage/``,
or the directories ``HISIM_TWIN_TRACES`` names) are replayed as well.
"""

import dataclasses
import os
import random
from pathlib import Path
from typing import Callable, Dict, List

import pytest

from hisim import loadtypes as lt
from hisim.components.simple_water_storage import (
    PositionHotWaterStorageInSystemSetup,
    SimpleHotWaterStorage as Buffer,
    SimpleHotWaterStorageConfig,
)
from hisim.config import SizingContext
from hisim.rust_engine import standin, trace, twins
from hisim.simulationparameters import SimulationParameters
from tests.rust_twins import harness
from tests.rust_twins.harness import Step

pytestmark = pytest.mark.base


def buffer_factory(
    *,
    seconds_per_timestep: int = 60,
    volume_in_liter: float = 250.0,
    location: lt.InstallationLocation = lt.InstallationLocation.HEATED_ZONE,
    position: PositionHotWaterStorageInSystemSetup = PositionHotWaterStorageInSystemSetup.PARALLEL_TO_HEAT_SOURCE,
    heat_exchanger: bool = True,
) -> Callable[[], Buffer]:
    """A factory of buffers of one configuration, a fresh one per call."""

    def make() -> Buffer:
        config = dataclasses.replace(
            SimpleHotWaterStorageConfig.preset_buffer("HotWaterStorage"),
            volume_heating_water_storage_in_liter=volume_in_liter,
            installation_location=location,
            position_hot_water_storage_in_system=position,
            heat_exchanger_is_present=heat_exchanger,
        ).resolve(SizingContext())
        parameters = SimulationParameters.one_day_only(2021, seconds_per_timestep)
        return Buffer(my_simulation_parameters=parameters, config=config)

    return make


#: The configurations every case runs in.
CONFIGURATIONS: Dict[str, Callable[[], Buffer]] = {
    "mixed_node_60s": buffer_factory(),
    "start_of_step_900s": buffer_factory(seconds_per_timestep=900),
    "mixed_node_unheated_60s": buffer_factory(location=lt.InstallationLocation.UNHEATED_SPACE),
    "start_of_step_outdoors_900s": buffer_factory(seconds_per_timestep=900, location=lt.InstallationLocation.OUTDOORS),
    "series_60s": buffer_factory(position=PositionHotWaterStorageInSystemSetup.SERIES_TO_HEAT_SOURCE),
    "series_900s": buffer_factory(seconds_per_timestep=900, position=PositionHotWaterStorageInSystemSetup.SERIES_TO_HEAT_SOURCE),
    "small_vessel_900s": buffer_factory(seconds_per_timestep=900, volume_in_liter=60.0),
    "large_vessel_60s": buffer_factory(volume_in_liter=1500.0),
    "mass_mixing_60s": buffer_factory(heat_exchanger=False),
    "mass_mixing_900s": buffer_factory(seconds_per_timestep=900, heat_exchanger=False),
}


def input_names(make: Callable[[], Buffer]) -> List[str]:
    """The names of a configuration's inputs."""
    return [component_input.field_name for component_input in make().inputs]


INPUT_NAMES = {name: input_names(make) for name, make in CONFIGURATIONS.items()}


def operating_point(rng: random.Random, configuration: str) -> Dict[str, float]:
    """The inputs of one step: the generators' supplies, the distribution's return and the surroundings."""
    point = {
        Buffer.WaterTemperatureFromHeatGenerator: rng.choice([35.0, 45.0, 55.0, rng.uniform(20.0, 70.0)]),
        Buffer.WaterMassFlowRateFromHeatGenerator: rng.choice([0.0, 0.0, 0.3, rng.uniform(0.0, 0.6)]),
        Buffer.WaterTemperatureFromSecondaryHeatGenerator: rng.choice([0.0, 60.0, rng.uniform(20.0, 80.0)]),
        Buffer.WaterMassFlowRateFromSecondaryHeatGenerator: rng.choice([0.0, 0.0, 0.0, 0.1, rng.uniform(0.0, 0.3)]),
        Buffer.WaterTemperatureFromHeatDistribution: rng.choice([28.0, 31.0, rng.uniform(15.0, 50.0)]),
        Buffer.WaterMassFlowRateFromHeatDistributionSystem: rng.choice([0.0, 0.25, 0.5, rng.uniform(0.0, 0.8)]),
        Buffer.State: rng.choice([0.0, 1.0]),
        Buffer.IndoorAirTemperatureInCelsius: rng.choice([20.0, rng.uniform(15.0, 26.0)]),
        Buffer.UnheatedCellarTemperatureInCelsius: rng.choice([8.0, rng.uniform(0.0, 18.0)]),
        Buffer.OutsideAirTemperatureInCelsius: rng.choice([-10.0, 5.0, rng.uniform(-20.0, 35.0)]),
    }
    return {name: value for name, value in point.items() if name in INPUT_NAMES[configuration]}


def sequence(seed: int, length: int, configuration: str) -> List[Step]:
    """A sequence of operating points with repeated passes and some forced steps; the same for a seed."""
    rng = random.Random(seed)
    steps = []
    point = operating_point(rng, configuration)
    for _ in range(length):
        if rng.random() < 0.7:  # most steps change only a few inputs, as in a run
            for name in rng.sample(sorted(point), 2):
                point[name] = operating_point(rng, configuration)[name]
        else:
            point = operating_point(rng, configuration)
        steps.append(Step(dict(point), force_convergence=rng.random() < 0.1, passes=rng.choice([1, 1, 2, 3])))
    return steps


@pytest.fixture(name="implementation", params=harness.IMPLEMENTATIONS)
def fixture_implementation(request: pytest.FixtureRequest) -> str:
    """The implementation under test."""
    return str(request.param)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("seed", range(4))
def test_operating_points_agree_with_python(implementation: str, configuration: str, seed: int) -> None:
    """Single steps at 20 operating points per seed, each from a fresh buffer at its initial 35 °C."""
    rng = random.Random(1000 * seed + 13)
    for _ in range(20):
        harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, [Step(operating_point(rng, configuration))])


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("seed", range(4))
def test_sequences_agree_with_python(implementation: str, configuration: str, seed: int) -> None:
    """96-step sequences: the buffer's temperature carried from step to step, charged and drawn."""
    harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, sequence(seed, 96, configuration))


@pytest.mark.parametrize("configuration", sorted(name for name in CONFIGURATIONS if not name.startswith("mass_mixing")))
def test_the_node_models_close_their_balance(implementation: str, configuration: str) -> None:
    """With the heat exchanger the heats in, less the loss, are the change of the heat held, on every step.

    The small vessel at 900 s is driven far outside its stable range by the drawn flows (a start-of-step node neither
    clips nor refuses), so the tolerance is relative to the largest term.
    """
    result = harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, sequence(99, 48, configuration))
    seconds = 900 if configuration.endswith("900s") else 60
    for outputs in result.outputs:
        terms = (outputs[Buffer.ThermalEnergyFromHeatGenerator], outputs[Buffer.ThermalEnergyFromSecondaryHeatGenerator],
                 outputs[Buffer.ThermalEnergyFromHeatDistribution],
                 -(outputs[Buffer.HeatToHeatedZoneInWatt] + outputs[Buffer.HeatLossInWatt]) * seconds / 3600.0,
                 -outputs[Buffer.ThermalEnergyIncreaseInStorage])
        assert abs(sum(terms)) <= 1e-9 * max(1.0, *(abs(term) for term in terms))


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_unconnected_optional_inputs_agree_with_python(implementation: str, configuration: str) -> None:
    """A buffer without a second generator and without a controller state: the optional inputs read as absent."""
    optional = (Buffer.WaterTemperatureFromSecondaryHeatGenerator, Buffer.WaterMassFlowRateFromSecondaryHeatGenerator, Buffer.State)
    unconnected = tuple(name for name in optional if name in INPUT_NAMES[configuration])
    harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, sequence(17, 48, configuration), unconnected=unconnected)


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
    header names the buffer's twin, else ``tests/rust_twins/traces/hot_water_storage/``."""
    directories = [Path(d) for d in os.environ.get("HISIM_TWIN_TRACES", "").split(os.pathsep) if d]
    default = Path(__file__).parent / "traces" / "hot_water_storage"
    paths = sorted(path for directory in directories or [default] for path in directory.glob("*.jsonl.gz"))
    return [path for path in paths if next(trace.read(path)).get("handover", {}).get("twin") == "hot_water_storage"]


TRACES = recorded_traces()


@pytest.mark.parametrize("path", TRACES, ids=[path.name for path in TRACES])
def test_recorded_traces_replay(implementation: str, path: Path) -> None:
    """Every call of a recorded run, replayed from its recorded state, gives the recorded outputs and next state."""
    header = next(trace.read(path))
    if implementation == "python":
        target: trace.ReplayTarget = trace.PythonReplayTarget(standin.component_from_handover(header["handover"]))
    else:
        module = standin if implementation == "standin" else pytest.importorskip(twins.TWINS["hot_water_storage"].module)
        target = twins.TwinReplayTarget(module, header)
    tolerances = (harness.REL_TOL, harness.ABS_TOL) if implementation == "rust" else (0.0, 0.0)
    result = trace.replay(path, target, *tolerances)
    assert result.passed, f"{result.mismatching_calls} of {result.calls} calls disagree: {result.mismatches[:3]}"
