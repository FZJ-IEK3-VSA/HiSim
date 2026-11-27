"""The component harness of the building: defined cases, run as Python, as the stand-in of its twin, and as its twin.

D9 of ``roadmap/rust_ideas/renovisor_rust_engine_spec.md``, as for the heat pump. Every case steps a building through a
sequence of inputs and asserts that the implementation gives Python's outputs bit for bit
(:func:`harness.assert_same_as_python`); the ``python`` case makes that trivial and exists for the physical
assertions, which hold for every implementation.

The cases cover the building's configurations (:data:`CONFIGURATIONS`: the default single-family home at 900 s and
60 s, a multi-family house of a heavy capacity class, a scaled house that airs and cools, a house that devices release
heat into) and, for each, operating points (heating, cooling, outside temperatures, internal gains, a raised set
temperature), multi-step sequences with repeated and forced passes, and generated sequences. The building's solar gains
are a synthetic series, which the hand-over carries as it carries the fetched one in a run. Recorded traces
(``tests/rust_twins/traces/building/*.jsonl.gz``, or the directories ``HISIM_TWIN_TRACES`` names) are replayed as well.
"""

import dataclasses
import os
import random
from pathlib import Path
from typing import Callable, Dict, List

import pytest

from hisim import loadtypes as lt
from hisim.components.building.building import Building, BuildingConfig
from hisim.config import SizingContext
from hisim.rust_engine import standin, trace, twins
from hisim.simulationparameters import SimulationParameters
from tests.rust_twins import harness
from tests.rust_twins.harness import Step

pytestmark = pytest.mark.base

#: The devices the ``devices_900s`` configuration's building receives heat from: (source component, output, weight).
DEVICE_SOURCES = (("Battery", "ThermalLossInWatt", 2), ("HotWaterStorage", "HeatLossInWatt", 1))


def synthetic_solar_gains(timesteps: int, seconds_per_timestep: int) -> List[float]:
    """A day-shaped solar-gain series in W, zero at night, with clouds; the same for the same arguments."""
    rng = random.Random(timesteps)
    gains = []
    for timestep in range(timesteps):
        hour = (timestep * seconds_per_timestep / 3600.0) % 24.0
        daylight = max(0.0, 1.0 - abs(hour - 12.5) / 5.5)
        gains.append(daylight * rng.uniform(0.0, 4000.0))
    return gains


def building_factory(
    *,
    seconds_per_timestep: int = 900,
    building_code: str = "DE.N.SFH.05.Gen.ReEx.001.002",
    heat_capacity_class: str = "medium",
    floor_area_in_m2: float = 121.2,
    airing_and_cooling: bool = False,
    devices: bool = False,
) -> Callable[[], Building]:
    """A factory of buildings of one configuration, a fresh one per call, with a synthetic solar-gain series."""

    def make() -> Building:
        config = BuildingConfig.preset_german_single_family_home("Building")
        config.weather_identity = "synthetic, no weather component"
        config.heating_reference_temperature_in_celsius = -7.0
        config = dataclasses.replace(
            config,
            building_code=building_code,
            building_heat_capacity_class=heat_capacity_class,
            absolute_conditioned_floor_area_in_m2=floor_area_in_m2,
        )
        if airing_and_cooling:
            # The airing and the cooling side of the theoretical demand need a cooling set temperature a winter house
            # reaches, above the initial temperature an aired room falls back to.
            config = dataclasses.replace(
                config,
                enable_opening_windows=True,
                initial_internal_temperature_in_celsius=20.0,
                set_heating_temperature_in_celsius=19.0,
                set_cooling_temperature_in_celsius=20.5,
            )
        config = config.resolve(SizingContext())
        parameters = SimulationParameters.one_day_only(2021, seconds_per_timestep)
        building: Building = Building(my_simulation_parameters=parameters, config=config)
        building.solar_heat_gain_through_windows = synthetic_solar_gains(parameters.timesteps, seconds_per_timestep)
        if devices:
            for source, output, weight in DEVICE_SOURCES:
                building.add_component_input_and_connect(
                    source_component_output=output,
                    source_object_name=source,
                    source_load_type=lt.LoadTypes.HEATING,
                    source_unit=lt.Units.WATT,
                    source_tags=[lt.InandOutputType.HEAT_TO_BUILDING],
                    source_weight=weight,
                )
        return building

    return make


#: The configurations every case runs in.
CONFIGURATIONS: Dict[str, Callable[[], Building]] = {
    "sfh_900s": building_factory(),
    "sfh_60s": building_factory(seconds_per_timestep=60),
    "mfh_heavy_900s": building_factory(building_code="DE.N.MFH.05.Gen.ReEx.001.001", heat_capacity_class="heavy", floor_area_in_m2=850.0),
    "scaled_airing_cooling_900s": building_factory(floor_area_in_m2=400.0, airing_and_cooling=True),
    "devices_900s": building_factory(devices=True),
}


def device_inputs(make: Callable[[], Building]) -> List[str]:
    """The names of a configuration's device-heat inputs."""
    building = make()
    return [port.field_name for port in building.get_channel_inputs(Building.DEVICE_HEAT_CHANNEL)]


DEVICE_INPUTS = {name: device_inputs(make) for name, make in CONFIGURATIONS.items()}


def operating_point(rng: random.Random, configuration: str) -> Dict[str, float]:
    """The inputs of one step: heat delivered or removed, the weather and the gains around it."""
    point = {
        Building.ThermalPowerDelivered: rng.choice([0.0, 0.0, 3000.0, 9000.0, -4000.0, rng.uniform(-6000.0, 15000.0)]),
        Building.ThermalPowerCHP: rng.choice([0.0, 0.0, 1500.0, rng.uniform(0.0, 5000.0)]),
        Building.TemperatureOutside: rng.choice([-14.0, -7.0, 0.0, 10.0, 28.0, rng.uniform(-20.0, 36.0)]),
        Building.HeatingByResidents: rng.choice([0.0, 120.0, rng.uniform(0.0, 600.0)]),
        Building.HeatingByDevices: rng.choice([0.0, 250.0, rng.uniform(0.0, 900.0)]),
        Building.BuildingTemperatureModifierInKelvin: rng.choice([0.0, 0.0, 0.0, 1.0, 2.5]),
    }
    for name in (Building.Altitude, Building.Azimuth, Building.ApparentZenith, Building.DirectNormalIrradiance,
                 Building.DirectNormalIrradianceExtra, Building.DiffuseHorizontalIrradiance, Building.GlobalHorizontalIrradiance):
        point[name] = rng.uniform(0.0, 800.0)
    for name in DEVICE_INPUTS[configuration]:
        point[name] = rng.choice([0.0, 35.0, rng.uniform(0.0, 300.0)])
    return point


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
    """Single steps at 20 operating points per seed, each from a fresh building."""
    rng = random.Random(1000 * seed + 11)
    for _ in range(20):
        harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, [Step(operating_point(rng, configuration))])


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("seed", range(4))
def test_sequences_agree_with_python(implementation: str, configuration: str, seed: int) -> None:
    """96-step sequences: the thermal mass and the indoor air carried from step to step, the solar series indexed."""
    harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, sequence(seed, 96, configuration))


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_demand_splits_into_heating_and_cooling(implementation: str, configuration: str) -> None:
    """The theoretical demand is its heating part (never negative) plus its cooling part (never positive)."""
    result = harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, sequence(99, 48, configuration))
    for outputs in result.outputs:
        heating, cooling = outputs[Building.TheoreticalHeatingDemand], outputs[Building.TheoreticalCoolingDemand]
        assert heating >= 0.0 >= cooling
        assert outputs[Building.TheoreticalThermalBuildingDemand] == heating + cooling


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_unconnected_optional_inputs_agree_with_python(implementation: str, configuration: str) -> None:
    """A setup that wires no heat delivery, no CHP, no gains and no modifier: the building reads them as absent."""
    unconnected = (Building.ThermalPowerDelivered, Building.ThermalPowerCHP, Building.HeatingByResidents,
                   Building.HeatingByDevices, Building.BuildingTemperatureModifierInKelvin)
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
    header names the building's twin, else ``tests/rust_twins/traces/building/``."""
    directories = [Path(d) for d in os.environ.get("HISIM_TWIN_TRACES", "").split(os.pathsep) if d]
    paths = sorted(path for directory in directories or [Path(__file__).parent / "traces" / "building"] for path in directory.glob("*.jsonl.gz"))
    return [path for path in paths if next(trace.read(path)).get("handover", {}).get("twin") == "building"]


TRACES = recorded_traces()


@pytest.mark.parametrize("path", TRACES, ids=[path.name for path in TRACES])
def test_recorded_traces_replay(implementation: str, path: Path) -> None:
    """Every call of a recorded run, replayed from its recorded state, gives the recorded outputs and next state."""
    header = next(trace.read(path))
    if implementation == "python":
        target: trace.ReplayTarget = trace.PythonReplayTarget(standin.component_from_handover(header["handover"]))
    else:
        module = standin if implementation == "standin" else pytest.importorskip(twins.TWINS["building"].module)
        target = twins.TwinReplayTarget(module, header)
    tolerances = (harness.REL_TOL, harness.ABS_TOL) if implementation == "rust" else (0.0, 0.0)
    result = trace.replay(path, target, *tolerances)
    assert result.passed, f"{result.mismatching_calls} of {result.calls} calls disagree: {result.mismatches[:3]}"
