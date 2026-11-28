"""The component harness of the heat pump's space-heating controller, run as Python, as its twin's stand-in and as its twin.

D9 of ``roadmap/rust_ideas/renovisor_rust_engine_spec.md``, as for the heat pump and the building. Every case steps a
``MoreAdvancedHeatPumpHPLibControllerSpaceHeating`` through a sequence of inputs and asserts that the implementation
gives Python's outputs bit for bit (:func:`harness.assert_same_as_python`); the ``python`` case makes that trivial and
exists for the assertions on the published values, which hold for every implementation.

The cases cover the controller's configurations (:data:`CONFIGURATIONS`: the on/off law on floor heating and
radiators at 900 s, where it sets part-load ratios, and at 60 s, where every ratio is 1; a narrow band whose switch-on
point the building's set temperature floors; the heating-cooling-off law with and without a cooling threshold) and,
for each, operating points, the switch points of the band hit exactly (:func:`edge_points`), sequences with repeated
and forced passes, PV mode (a power target from the energy manager), the part-load rule's every case, unconnected
inputs, refusals and generated sequences. Recorded traces (``tests/rust_twins/traces/heat_pump_controller_sh/``, or
the directories ``HISIM_TWIN_TRACES`` names) are replayed as well.
"""

import dataclasses
import os
import random
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional

import pytest

from hisim.components.heating_curve import HeatDistributionSystemType
from hisim.components.more_advanced_heat_pump.controller_space_heating import (
    MoreAdvancedHeatPumpHPLibControllerSpaceHeating as Controller,
    MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig as ControllerConfig,
)
from hisim.config import SizingContext
from hisim.rust_engine import standin, trace, twins
from hisim.simulationparameters import SimulationParameters
from tests.rust_twins import harness
from tests.rust_twins.harness import Step

pytestmark = pytest.mark.base

TWIN = "heat_pump_controller_sh"


@dataclass(frozen=True)
class Configuration:
    """One configuration of the controller: its control law, emitter, band, building set temperature and step."""

    mode: int = 1
    emitter: HeatDistributionSystemType = HeatDistributionSystemType.FLOORHEATING
    building_set_temperature_in_celsius: float = 20.0
    upper_offset_in_kelvin: float = 5.0
    lower_offset_in_kelvin: float = 5.0
    cooling_threshold_in_celsius: Optional[float] = 20.0
    seconds_per_timestep: int = 900

    def make(self) -> Controller:
        """A fresh controller of this configuration."""
        config = dataclasses.replace(
            ControllerConfig.preset_standard("HeatPumpControllerSH"),
            mode=self.mode,
            upper_temperature_offset_for_state_conditions_in_celsius=self.upper_offset_in_kelvin,
            lower_temperature_offset_for_state_conditions_in_celsius=self.lower_offset_in_kelvin,
            set_cooling_threshold_outside_temperature_in_celsius=self.cooling_threshold_in_celsius,
        ).resolve(SizingContext(set_heating_temperature_in_celsius=self.building_set_temperature_in_celsius,
                                              heat_distribution_system_type=self.emitter))
        return Controller(my_simulation_parameters=SimulationParameters.one_day_only(2021, self.seconds_per_timestep), config=config)


#: The configurations every case runs in.
CONFIGURATIONS: Dict[str, Configuration] = {
    "floor_900s": Configuration(),
    "floor_60s": Configuration(seconds_per_timestep=60),
    "radiator_60s": Configuration(emitter=HeatDistributionSystemType.RADIATOR, seconds_per_timestep=60),
    "radiator_narrow_band_900s": Configuration(emitter=HeatDistributionSystemType.RADIATOR, building_set_temperature_in_celsius=22.0,
                                               upper_offset_in_kelvin=3.0, lower_offset_in_kelvin=8.0),
    "cooling_floor_900s": Configuration(mode=2),
    "cooling_floor_any_weather_60s": Configuration(mode=2, cooling_threshold_in_celsius=None, seconds_per_timestep=60),
}

MAKERS: Dict[str, Callable[[], Controller]] = {name: configuration.make for name, configuration in CONFIGURATIONS.items()}

#: The inputs of the buffer's part-load rule: its end temperature with and without the heat pump, and the actual ratio.
PART_LOAD_INPUTS = (Controller.WaterTemperatureAtEndOfStepFromWaterStorageInCelsius,
                    Controller.WaterTemperatureAtEndOfStepWithoutHeatPumpFromWaterStorageInCelsius, Controller.ActualPartLoadRatioSh)
#: The inputs of PV mode: the energy manager's power target and the heat pump's full-load electricity.
PV_INPUTS = (Controller.ElectricalPowerTargetFromEnergyManagerInWatt, Controller.ElectricalPowerAtFullLoadSpaceHeatingInWatt)


def switch_points(configuration: Configuration, supply_in_celsius: float, modifier_in_kelvin: float) -> Dict[str, float]:
    """The band's switch points as the controller computes them, in the same order of operations, and the target."""
    switch_on = max(supply_in_celsius - configuration.lower_offset_in_kelvin, configuration.building_set_temperature_in_celsius)
    switch_off = max(supply_in_celsius, switch_on) + configuration.upper_offset_in_kelvin
    return {
        "on": switch_on + modifier_in_kelvin,
        "off": switch_off + modifier_in_kelvin,
        "cooling_on": supply_in_celsius + configuration.upper_offset_in_kelvin,
        "cooling_off": supply_in_celsius - configuration.lower_offset_in_kelvin,
        "target": supply_in_celsius + modifier_in_kelvin + 0.5 * configuration.upper_offset_in_kelvin,
    }


def operating_point(rng: random.Random, configuration_name: str) -> Dict[str, float]:
    """The inputs of one pass: the buffer, the heating curve, the weather, the energy manager and the part-load rule."""
    configuration = CONFIGURATIONS[configuration_name]
    supply = rng.choice([35.0, 28.0, 21.0, rng.uniform(18.0, 55.0)])
    modifier = rng.choice([0.0, 0.0, 2.5, rng.uniform(0.0, 10.0)])
    points = switch_points(configuration, supply, modifier)
    water = rng.choice([points["on"], points["off"], points["cooling_on"], points["cooling_off"], points["on"] - 0.01, points["off"] + 0.01,
                        rng.uniform(supply - 15.0, supply + 15.0), rng.uniform(supply - 15.0, supply + 15.0)])
    target = points["target"]
    end = rng.choice([target, target + 0.02, target + 0.05, target + 0.06, rng.uniform(target - 8.0, target + 4.0)])
    end_without = rng.choice([end, end + 1.0, target, target + 0.5, end - rng.uniform(0.0, 9.0), end - rng.uniform(0.0, 9.0)])
    power_target = rng.choice([0.0, 0.0, 0.0, 500.0, rng.uniform(1.0, 4000.0)])
    full_load = rng.choice([2500.0, rng.uniform(500.0, 5000.0)]) if power_target > 0.0 else rng.choice([0.0, 2500.0, rng.uniform(500.0, 5000.0)])
    daily_average = rng.choice([-5.0, 10.0, 25.0, rng.uniform(-15.0, 32.0)])
    if configuration.cooling_threshold_in_celsius is not None and daily_average == configuration.cooling_threshold_in_celsius:
        daily_average += 0.5  # the controller refuses a day exactly at the threshold; test_refusals_agree_with_python covers it
    return {
        Controller.WaterTemperatureInput: water,
        Controller.SpaceHeatingSupplyTemperatureSetInCelsius: supply,
        Controller.HeatingSeason: rng.choice([1.0, 1.0, 1.0, 0.0]),
        Controller.DailyAverageOutsideTemperature: daily_average,
        Controller.SimpleHotWaterStorageTemperatureModifier: modifier,
        Controller.WaterTemperatureAtEndOfStepFromWaterStorageInCelsius: end,
        Controller.WaterTemperatureAtEndOfStepWithoutHeatPumpFromWaterStorageInCelsius: end_without,
        Controller.ActualPartLoadRatioSh: rng.choice([0.0, 1.0, 0.5, rng.uniform(0.0, 1.0)]),
        Controller.ElectricalPowerTargetFromEnergyManagerInWatt: power_target,
        Controller.ElectricalPowerAtFullLoadSpaceHeatingInWatt: full_load,
    }


def sequence(seed: int, length: int, configuration: str) -> List[Step]:
    """A sequence of operating points with repeated passes and some forced steps; the same for a seed."""
    rng = random.Random(seed)
    steps = []
    point = operating_point(rng, configuration)
    for _ in range(length):
        if rng.random() < 0.7:  # most steps change only a few inputs, as in a run
            for name in rng.sample(sorted(point), 3):
                point[name] = operating_point(rng, configuration)[name]
        else:
            point = operating_point(rng, configuration)
        if point[Controller.ElectricalPowerTargetFromEnergyManagerInWatt] > 0.0 >= point[Controller.ElectricalPowerAtFullLoadSpaceHeatingInWatt]:
            # the energy manager sends a target only beside a heat pump with a full load; the refusal has its own case
            point[Controller.ElectricalPowerAtFullLoadSpaceHeatingInWatt] = 2500.0
        steps.append(Step(dict(point), force_convergence=rng.random() < 0.15, passes=rng.choice([1, 1, 2, 3])))
    return steps


def edge_points(configuration_name: str) -> List[Step]:
    """A buffer that walks across every switch point of the band and hits each exactly, with and without a raise.

    The band is ``(on, off]`` for heating in control mode 1 (heating starts below ``on``, ends above ``off``) and ``(on,
    off)`` in mode 2 (heating ends at ``off``); cooling starts above ``cooling_on`` and ends at ``cooling_off``. Every
    temperature is taken at the step's start, so one decision per step.
    """
    configuration = CONFIGURATIONS[configuration_name]
    steps = []
    for supply, modifier, season, daily_average in ((35.0, 0.0, 1.0, 25.0), (21.0, 0.0, 1.0, 25.0), (35.0, 3.0, 1.0, 25.0),
                                                    (30.0, 0.0, 0.0, 25.0), (30.0, 0.0, 0.0, 5.0)):
        points = switch_points(configuration, supply, modifier)
        for water in (points["on"] - 0.5, points["on"], points["off"], points["off"] + 0.5, points["off"], points["cooling_on"],
                      points["cooling_on"] + 0.5, points["cooling_off"] + 0.5, points["cooling_off"], points["cooling_off"] - 0.5, points["on"]):
            inputs = {
                Controller.WaterTemperatureInput: water,
                Controller.SpaceHeatingSupplyTemperatureSetInCelsius: supply,
                Controller.HeatingSeason: season,
                Controller.DailyAverageOutsideTemperature: daily_average,
                Controller.SimpleHotWaterStorageTemperatureModifier: modifier,
                Controller.WaterTemperatureAtEndOfStepFromWaterStorageInCelsius: points["target"] - 1.0,
                Controller.WaterTemperatureAtEndOfStepWithoutHeatPumpFromWaterStorageInCelsius: points["target"] - 3.0,
                Controller.ActualPartLoadRatioSh: 0.6,
                Controller.ElectricalPowerAtFullLoadSpaceHeatingInWatt: 2000.0,
            }
            steps.append(Step(inputs, passes=2))
    return steps


@pytest.fixture(name="implementation", params=harness.IMPLEMENTATIONS)
def fixture_implementation(request: pytest.FixtureRequest) -> str:
    """The implementation under test."""
    return str(request.param)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("seed", range(4))
def test_operating_points_agree_with_python(implementation: str, configuration: str, seed: int) -> None:
    """Single steps at 20 operating points per seed, each from a fresh controller, which starts off."""
    rng = random.Random(1000 * seed + 7)
    for _ in range(20):
        harness.assert_same_as_python(MAKERS[configuration], implementation, [Step(operating_point(rng, configuration), passes=2)])


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("seed", range(4))
def test_sequences_agree_with_python(implementation: str, configuration: str, seed: int) -> None:
    """96-step sequences: the mode carried from step to step, forced passes republishing the last free decision."""
    result = harness.assert_same_as_python(MAKERS[configuration], implementation, sequence(seed, 96, configuration))
    assert result.raised is None
    for outputs in result.outputs:
        assert outputs[Controller.State_SH] in ((0.0, 1.0) if CONFIGURATIONS[configuration].mode == 1 else (-1.0, 0.0, 1.0))
        assert 0.0 <= outputs[Controller.RequestedPartLoadRatioSh] <= 1.0
        assert outputs[Controller.OwnNeedElectricalPowerInWatt] >= 0.0


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_the_switch_points_agree_with_python(implementation: str, configuration: str) -> None:
    """The buffer at, just below and just above every switch point of the band, heating and cooling, in and out of season."""
    result = harness.assert_same_as_python(MAKERS[configuration], implementation, edge_points(configuration))
    states = {outputs[Controller.State_SH] for outputs in result.outputs}
    assert 1.0 in states and 0.0 in states
    if CONFIGURATIONS[configuration].mode == 2:
        assert -1.0 in states


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_forced_passes_republish_the_last_free_decision(implementation: str, configuration: str) -> None:
    """Steps whose later passes are forced, and a step forced from its first pass, which republishes the step before."""
    rng = random.Random(23)
    steps = [Step(operating_point(rng, configuration), force_convergence=index % 3 != 0, passes=rng.choice([1, 2, 4])) for index in range(40)]
    harness.assert_same_as_python(MAKERS[configuration], implementation, steps)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("unconnected", ["part_load", "pv", "modifier", "all_optional"])
def test_unconnected_inputs_agree_with_python(implementation: str, configuration: str, unconnected: str) -> None:
    """Without a buffer on the part-load inputs every ratio is 1; without PV mode's inputs the own need is 0 W."""
    names = {
        "part_load": PART_LOAD_INPUTS,
        "pv": PV_INPUTS,
        "modifier": (Controller.SimpleHotWaterStorageTemperatureModifier,),
        "all_optional": (*PART_LOAD_INPUTS, *PV_INPUTS, Controller.SimpleHotWaterStorageTemperatureModifier),
    }[unconnected]
    harness.assert_same_as_python(MAKERS[configuration], implementation, sequence(17, 48, configuration), unconnected=names)


@pytest.mark.parametrize(
    "configuration, name, value",
    [
        ("floor_900s", Controller.ActualPartLoadRatioSh, 1.5),
        ("floor_900s", Controller.ActualPartLoadRatioSh, -0.25),
        ("floor_900s", Controller.ElectricalPowerTargetFromEnergyManagerInWatt, -100.0),
        ("floor_60s", Controller.ElectricalPowerTargetFromEnergyManagerInWatt, -100.0),
        ("floor_900s", Controller.ElectricalPowerAtFullLoadSpaceHeatingInWatt, 0.0),
        ("radiator_60s", Controller.ElectricalPowerAtFullLoadSpaceHeatingInWatt, -10.0),
        ("cooling_floor_900s", Controller.DailyAverageOutsideTemperature, 20.0),
    ],
)
def test_refusals_agree_with_python(implementation: str, configuration: str, name: str, value: float) -> None:
    """An actual ratio outside [0, 1], a negative power target, a target with no full load, a day exactly at the cooling
    threshold: each fails the step, after a step that switched heating on."""
    heating = {
        Controller.WaterTemperatureInput: 20.0,
        Controller.SpaceHeatingSupplyTemperatureSetInCelsius: 35.0,
        Controller.HeatingSeason: 1.0,
        Controller.DailyAverageOutsideTemperature: 5.0,
        Controller.WaterTemperatureAtEndOfStepFromWaterStorageInCelsius: 30.0,
        Controller.WaterTemperatureAtEndOfStepWithoutHeatPumpFromWaterStorageInCelsius: 25.0,
        Controller.ActualPartLoadRatioSh: 0.5,
        Controller.ElectricalPowerTargetFromEnergyManagerInWatt: 1000.0,
        Controller.ElectricalPowerAtFullLoadSpaceHeatingInWatt: 2500.0,
    }
    refused = {**heating, name: value}
    if name == Controller.ElectricalPowerAtFullLoadSpaceHeatingInWatt:
        refused[Controller.ElectricalPowerTargetFromEnergyManagerInWatt] = 800.0
    result = harness.assert_same_as_python(MAKERS[configuration], implementation, [Step(heating), Step(heating), Step(refused)])
    assert result.raised is not None


def test_generated_sequences_agree_with_python(implementation: str) -> None:
    """Sequences hypothesis draws: any configuration, any seed, up to 30 steps."""
    hypothesis = pytest.importorskip("hypothesis")
    strategies = hypothesis.strategies

    @hypothesis.settings(max_examples=25, deadline=None, derandomize=True)
    @hypothesis.given(configuration=strategies.sampled_from(sorted(CONFIGURATIONS)), seed=strategies.integers(0, 2**31),
                      length=strategies.integers(1, 30))
    def check(configuration: str, seed: int, length: int) -> None:
        harness.assert_same_as_python(MAKERS[configuration], implementation, sequence(seed, length, configuration))

    check()  # pylint: disable=no-value-for-parameter


def recorded_traces() -> List[Path]:
    """The traces to replay: those in ``HISIM_TWIN_TRACES`` (directories, separated by the path separator) whose
    header names this twin, else ``tests/rust_twins/traces/heat_pump_controller_sh/``."""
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
