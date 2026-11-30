"""The component harness of the generic boiler's controller, run as Python, as its twin's stand-in and as its twin.

D9 of ``roadmap/rust_ideas/renovisor_rust_engine_spec.md``. Every case steps a ``GenericBoilerController``
(``hisim/components/generic_boiler.py``) through a sequence of inputs and asserts that the implementation gives
Python's outputs bit for bit (:func:`harness.assert_same_as_python`); the ``python`` case makes that trivial and exists
for the assertions on the published values, which hold for every implementation.

The controller is an explicit-state controller (``hisim/explicit_state_controller.py``): an unforced pass decides a new
state from the state at the step's start, a forced pass republishes the last unforced one (with the requested ratios
held at the boiler's actual ones above the part-load threshold), and saving commits it. It picks the operating mode
with the diverter valve's hysteresis, limits a hot-water charge's priority over space heating, enforces its minimum
run and rest times, commands the burner (modulating or on/off) and sets the part-load ratios of both charges and the
space-heating remainder of a hot-water step. The configurations (:data:`CONFIGURATIONS`) cover the modulating and the
on/off preset, with and without hot water, at 60 s, 600 s (the part-load threshold itself, so whole steps), 900 s and
3600 s, a burner without a minimal power, absolute and long hot-water priority, and a wider band. For each: operating
points, the switch points of the band and of the hot-water charge hit exactly, sequences with repeated and forced
passes, long hot-water demand that runs into the priority limit, unconnected store inputs, the step's and the
construction's refusals, and generated sequences. Recorded traces (``tests/rust_twins/traces/generic_boiler_controller/``,
or the directories ``HISIM_TWIN_TRACES`` names) are replayed in order as well.
"""

import dataclasses
import importlib
import json
import os
import random
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import pytest

from hisim.components.dual_circuit_system import HeatingMode
from hisim.components.generic_boiler import GenericBoilerController, GenericBoilerControllerConfig
from hisim.config import SizingContext
from hisim.rust_engine import standin, trace, twins
from hisim.simulationparameters import SimulationParameters
from tests.rust_twins import harness
from tests.rust_twins.harness import Step

pytestmark = pytest.mark.base

TWIN = "generic_boiler_controller"
Controller = GenericBoilerController

#: The warm-water aim the controller ends a hot-water charge at, in °C (``warm_water_temperature_aim_in_celsius``).
WARM_WATER_AIM_IN_CELSIUS = 60.0


@dataclasses.dataclass(frozen=True)
class Configuration:
    """One configuration of the controller: a preset, the boiler's power band, the changes and the step length."""

    preset: str = "modulating"
    seconds_per_timestep: int = 900
    maximal_power_in_watt: float = 20000.0
    minimal_power_in_watt: float = 2000.0
    changes: Tuple[Tuple[str, Any], ...] = (("with_domestic_hot_water_preparation", True),)

    def config(self) -> GenericBoilerControllerConfig:
        """The realized configuration: the preset sized for its boiler's power band, then the changes."""
        config = getattr(GenericBoilerControllerConfig, f"preset_{self.preset}")("BoilerController").resolve(
            SizingContext(maximal_thermal_power_in_watt=self.maximal_power_in_watt, minimal_thermal_power_in_watt=self.minimal_power_in_watt)
        )
        realized: GenericBoilerControllerConfig = dataclasses.replace(config, **dict(self.changes))
        return realized

    def parameters(self) -> SimulationParameters:
        """A day of 2021 at the step length."""
        return SimulationParameters.one_day_only(2021, self.seconds_per_timestep)

    def make(self) -> Controller:
        """A fresh controller of this configuration."""
        return Controller(my_simulation_parameters=self.parameters(), config=self.config())

    @property
    def hysteresis_in_kelvin(self) -> float:
        """The band's hysteresis, in K."""
        return float(self.config().hysteresis_water_temperature_offset)

    @property
    def with_hot_water(self) -> bool:
        """Whether the controller charges a hot-water tank."""
        return bool(self.config().with_domestic_hot_water_preparation)


WITH_DHW = (("with_domestic_hot_water_preparation", True),)
#: The times of the pellet setups' on/off controllers: 30 minutes of minimum run, 15 of minimum rest.
PELLET_TIMES = (("minimum_runtime_in_seconds", 1800.0), ("minimum_resting_time_in_seconds", 900.0))

#: The configurations every case runs in.
CONFIGURATIONS: Dict[str, Configuration] = {
    "modulating_dhw_900s": Configuration(),
    "modulating_dhw_60s": Configuration(seconds_per_timestep=60),
    "modulating_dhw_600s": Configuration(seconds_per_timestep=600),
    "modulating_no_dhw_900s": Configuration(changes=()),
    "modulating_no_dhw_60s": Configuration(seconds_per_timestep=60, changes=()),
    "modulating_12kw_without_minimal_power_900s": Configuration(maximal_power_in_watt=12000.0, minimal_power_in_watt=0.0),
    "on_off_dhw_900s": Configuration("on_off", changes=WITH_DHW + PELLET_TIMES),
    "on_off_dhw_60s": Configuration("on_off", 60, changes=WITH_DHW + PELLET_TIMES),
    "on_off_no_dhw_3600s": Configuration("on_off", 3600, changes=PELLET_TIMES),
    "on_off_preset_dhw_900s": Configuration("on_off"),
    "modulating_absolute_priority_900s": Configuration(changes=WITH_DHW + (("maximum_hot_water_priority_time_in_seconds", 0.0),)),
    "modulating_long_priority_60s": Configuration(seconds_per_timestep=60, changes=WITH_DHW + (
        ("maximum_hot_water_priority_time_in_seconds", 3600.0), ("space_heating_interval_after_hot_water_priority_in_seconds", 1800.0))),
    "modulating_short_times_900s": Configuration(changes=WITH_DHW + (("minimum_runtime_in_seconds", 600.0),
                                                                     ("minimum_resting_time_in_seconds", 1500.0))),
    "modulating_wide_band_900s": Configuration(changes=WITH_DHW + (("set_temperature_difference_for_full_power", 10.0),
                                                                   ("hysteresis_water_temperature_offset", 5.0))),
}

MAKERS: Dict[str, Callable[[], Controller]] = {name: configuration.make for name, configuration in CONFIGURATIONS.items()}

#: The inputs of the space-heating part-load rule: the buffer's end temperatures with and without the boiler, the ratio.
SPACE_HEATING_PART_LOAD_INPUTS = (Controller.WaterTemperatureAtEndOfStepFromWaterStorageInCelsius,
                                  Controller.WaterTemperatureAtEndOfStepWithoutBoilerFromWaterStorageInCelsius, Controller.ActualPartLoadRatioSh)
#: The inputs of the hot-water part-load rule: the tank's end temperature and the actual ratio.
HOT_WATER_PART_LOAD_INPUTS = (Controller.WaterTemperatureAtEndOfStepFromDHWStorageInCelsius, Controller.ActualPartLoadRatioDhw)


def operating_point(rng: random.Random, configuration_name: str) -> Dict[str, float]:
    """The inputs of one pass: the buffer, the tank, the heating curve and the boiler's actual ratios."""
    configuration = CONFIGURATIONS[configuration_name]
    hysteresis = configuration.hysteresis_in_kelvin
    supply = rng.choice([35.0, 45.0, 55.0, rng.uniform(25.0, 65.0)])
    buffer_start = rng.choice([supply + hysteresis, supply + hysteresis - 0.01, supply, supply - 3.0, supply - 5.0, supply - 10.0,
                               rng.uniform(supply - 20.0, supply + 15.0)])
    tank_start = rng.choice([WARM_WATER_AIM_IN_CELSIUS - hysteresis, WARM_WATER_AIM_IN_CELSIUS, WARM_WATER_AIM_IN_CELSIUS - 0.01,
                             rng.uniform(35.0, 66.0), rng.uniform(45.0, 62.0)])
    buffer_end = rng.choice([supply, supply + 0.02, supply + 0.06, rng.uniform(supply - 8.0, supply + 4.0)])
    tank_end = rng.choice([WARM_WATER_AIM_IN_CELSIUS, WARM_WATER_AIM_IN_CELSIUS + 0.03, rng.uniform(40.0, 66.0)])
    point = {
        Controller.WaterTemperatureInputFromWaterStorage: buffer_start,
        Controller.WaterTemperatureAtEndOfStepFromWaterStorageInCelsius: buffer_end,
        Controller.WaterTemperatureAtEndOfStepWithoutBoilerFromWaterStorageInCelsius: rng.choice(
            [buffer_end, buffer_end - 1.0, supply, supply + 0.5, buffer_end - rng.uniform(0.0, 9.0)]),
        Controller.ActualPartLoadRatioSh: rng.choice([0.0, 1.0, 0.5, rng.uniform(0.0, 1.0)]),
        Controller.SpaceHeatingSupplyTemperatureSetInCelsius: supply,
        Controller.HeatingSeason: rng.choice([1.0, 1.0, 1.0, 0.0]),
        Controller.WaterTemperatureAtEndOfStepFromDHWStorageInCelsius: tank_end,
        Controller.ActualPartLoadRatioDhw: rng.choice([0.0, 1.0, 0.4, rng.uniform(0.0, 1.0)]),
    }
    if configuration.with_hot_water:
        point[Controller.WaterTemperatureInputFromDHWStorage] = tank_start
    return point


def sequence(seed: int, length: int, configuration: str) -> List[Step]:
    """A sequence of operating points with repeated passes and some forced steps; the same for a seed."""
    rng = random.Random(seed)
    steps = []
    point = operating_point(rng, configuration)
    for _ in range(length):
        if rng.random() < 0.7:  # most steps change only a few inputs, as in a run
            fresh = operating_point(rng, configuration)
            for name in rng.sample(sorted(point), 3):
                point[name] = fresh[name]
        else:
            point = operating_point(rng, configuration)
        steps.append(Step(dict(point), force_convergence=rng.random() < 0.15, passes=rng.choice([1, 1, 2, 3])))
    return steps


def demand(configuration: str, *, buffer_start: float, tank_start: float, supply: float = 45.0, season: float = 1.0,
           actual_sh: float = 0.6, actual_dhw: float = 0.5) -> Dict[str, float]:
    """The inputs of one step with given start temperatures and plausible end temperatures."""
    point = {
        Controller.WaterTemperatureInputFromWaterStorage: buffer_start,
        Controller.WaterTemperatureAtEndOfStepFromWaterStorageInCelsius: buffer_start + 1.0,
        Controller.WaterTemperatureAtEndOfStepWithoutBoilerFromWaterStorageInCelsius: buffer_start - 1.5,
        Controller.ActualPartLoadRatioSh: actual_sh,
        Controller.SpaceHeatingSupplyTemperatureSetInCelsius: supply,
        Controller.HeatingSeason: season,
        Controller.WaterTemperatureAtEndOfStepFromDHWStorageInCelsius: tank_start + 2.0,
        Controller.ActualPartLoadRatioDhw: actual_dhw,
    }
    if CONFIGURATIONS[configuration].with_hot_water:
        point[Controller.WaterTemperatureInputFromDHWStorage] = tank_start
    return point


@pytest.fixture(name="implementation", params=harness.IMPLEMENTATIONS)
def fixture_implementation(request: pytest.FixtureRequest) -> str:
    """The implementation under test."""
    return str(request.param)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("seed", range(4))
def test_operating_points_agree_with_python(implementation: str, configuration: str, seed: int) -> None:
    """Single steps at 20 operating points per seed, each from a fresh controller, which starts off."""
    rng = random.Random(1000 * seed + 5)
    for _ in range(20):
        harness.assert_same_as_python(MAKERS[configuration], implementation, [Step(operating_point(rng, configuration), passes=2)])


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("seed", range(4))
def test_sequences_agree_with_python(implementation: str, configuration: str, seed: int) -> None:
    """96-step sequences: the mode and the priority timer carried from step to step, forced passes republishing."""
    result = harness.assert_same_as_python(MAKERS[configuration], implementation, sequence(seed, 96, configuration))
    assert result.raised is None
    modes = {float(mode.value) for mode in (HeatingMode.OFF, HeatingMode.SPACE_HEATING, HeatingMode.DOMESTIC_HOT_WATER)}
    for outputs in result.outputs:
        assert outputs[Controller.OperatingMode] in modes
        assert 0.0 <= outputs[Controller.ControlSignalToGenericBoiler] <= 1.0
        assert 0.0 <= outputs[Controller.RequestedPartLoadRatioDhw] <= 1.0 and 0.0 <= outputs[Controller.RequestedPartLoadRatioSh] <= 1.0


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_the_switch_points_agree_with_python(implementation: str, configuration: str) -> None:
    """The buffer and the tank at, just below and just above every switch point: the space-heating band's upper end
    (set plus hysteresis), the full-power threshold of a modulating burner, the hot-water charge's start (aim less
    hysteresis) and its end (the aim), in and out of the heating season."""
    hysteresis = CONFIGURATIONS[configuration].hysteresis_in_kelvin
    full_power = float(CONFIGURATIONS[configuration].config().set_temperature_difference_for_full_power)
    steps = []
    for season in (1.0, 0.0):
        for supply in (35.0, 55.0):
            for buffer_start in (supply + hysteresis, supply + hysteresis - 1e-9, supply, supply - full_power, supply - full_power - 0.01,
                                 supply - 0.5 * full_power, supply + 0.5 * hysteresis):
                for tank_start in (WARM_WATER_AIM_IN_CELSIUS - hysteresis, WARM_WATER_AIM_IN_CELSIUS - hysteresis - 0.01,
                                   WARM_WATER_AIM_IN_CELSIUS - 0.5, WARM_WATER_AIM_IN_CELSIUS, 70.0):
                    steps.append(Step(demand(configuration, buffer_start=buffer_start, tank_start=tank_start, supply=supply, season=season),
                                      passes=2))
    harness.assert_same_as_python(MAKERS[configuration], implementation, steps)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_forced_passes_republish_the_last_free_decision(implementation: str, configuration: str) -> None:
    """Steps whose later passes are forced, and steps forced from their first pass, which republish the step before
    with the requested ratios held at the boiler's actual ones above the part-load threshold."""
    rng = random.Random(23)
    steps = [Step(operating_point(rng, configuration), force_convergence=index % 3 != 0, passes=rng.choice([1, 2, 4])) for index in range(40)]
    harness.assert_same_as_python(MAKERS[configuration], implementation, steps)


@pytest.mark.parametrize("configuration", [name for name, configuration in sorted(CONFIGURATIONS.items()) if configuration.with_hot_water])
def test_a_long_hot_water_demand_meets_the_priority_limit(implementation: str, configuration: str) -> None:
    """A cold tank and a cold buffer for many steps: the charge runs for its maximum priority time, space heating gets
    its interval, the interrupted charge resumes; then a warm buffer lets the charge run on, and a warm tank ends it."""
    steps = [Step(demand(configuration, buffer_start=30.0, tank_start=40.0 + 0.05 * index), passes=2) for index in range(60)]
    steps += [Step(demand(configuration, buffer_start=60.0, tank_start=45.0), passes=2) for _ in range(10)]
    steps += [Step(demand(configuration, buffer_start=30.0, tank_start=WARM_WATER_AIM_IN_CELSIUS + 1.0), passes=2) for _ in range(5)]
    harness.assert_same_as_python(MAKERS[configuration], implementation, steps)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("unconnected", ["space_heating_part_load", "hot_water_part_load", "both"])
def test_unconnected_store_inputs_agree_with_python(implementation: str, configuration: str, unconnected: str) -> None:
    """Without the buffer's end temperatures the space-heating charge runs whole steps and gets no remainder; without
    the tank's the hot-water rule reads 0.0."""
    names = {
        "space_heating_part_load": SPACE_HEATING_PART_LOAD_INPUTS,
        "hot_water_part_load": HOT_WATER_PART_LOAD_INPUTS,
        "both": SPACE_HEATING_PART_LOAD_INPUTS + HOT_WATER_PART_LOAD_INPUTS,
    }[unconnected]
    harness.assert_same_as_python(MAKERS[configuration], implementation, sequence(17, 48, configuration), unconnected=names)


@pytest.mark.parametrize(
    "configuration, name, value",
    [
        ("modulating_dhw_900s", Controller.ActualPartLoadRatioDhw, 1.5),
        ("modulating_dhw_900s", Controller.ActualPartLoadRatioSh, -0.25),
        ("on_off_dhw_900s", Controller.ActualPartLoadRatioSh, 1.01),
        ("modulating_no_dhw_900s", Controller.ActualPartLoadRatioSh, 2.0),
    ],
)
def test_the_step_refusals_agree_with_python(implementation: str, configuration: str, name: str, value: float) -> None:
    """An actual ratio outside [0, 1], read above the part-load threshold while its charge runs, fails the step: a
    hot-water charge for the hot-water ratio, a space-heating charge for the space-heating one."""
    cold_tank = name == Controller.ActualPartLoadRatioDhw
    inputs = demand(configuration, buffer_start=30.0, tank_start=40.0 if cold_tank else 65.0)
    refused = {**inputs, name: value}
    result = harness.assert_same_as_python(MAKERS[configuration], implementation, [Step(inputs), Step(inputs), Step(refused)])
    assert result.raised == "ValueError"


#: Configurations the controller's own construction refuses (``GenericBoilerController.__init__``), each a ``ValueError``:
#: a hysteresis not above 0 K or not below the 60 °C warm-water aim.
REFUSED_CONFIGURATIONS: Dict[str, Configuration] = {
    "hysteresis_zero": Configuration(changes=WITH_DHW + (("hysteresis_water_temperature_offset", 0.0),)),
    "hysteresis_negative": Configuration(changes=(("hysteresis_water_temperature_offset", -2.0),)),
    "hysteresis_at_the_aim": Configuration(seconds_per_timestep=60, changes=WITH_DHW + (("hysteresis_water_temperature_offset", 60.0),)),
    "hysteresis_above_the_aim": Configuration("on_off", changes=(("hysteresis_water_temperature_offset", 75.0),)),
}


def construction_refusal(configuration: Configuration, implementation: str) -> Optional[str]:
    """The class of the exception building a controller of the configuration raises, or None if it builds.

    The stand-in and the twin are built from the hand-over of a controller that builds with the same ports, its
    configuration replaced by the refused one: the hand-over a run would write, had its reader realized that
    configuration.
    """
    if implementation == "python":
        try:
            configuration.make()
        except Exception as error:  # pylint: disable=broad-except
            return type(error).__name__
        return None
    valid_config = dataclasses.replace(configuration.config(), hysteresis_water_temperature_offset=10.0)
    valid = Controller(my_simulation_parameters=configuration.parameters(), config=valid_config)
    handover = twins.TWINS[TWIN].handover(valid)
    handover["config"] = json.loads(configuration.config().to_json())
    text = twins.handover_json(handover)
    if implementation == "standin":
        try:
            standin.Twin(text)
        except Exception as error:  # pylint: disable=broad-except
            return type(error).__name__
        return None
    try:
        module: Any = importlib.import_module(twins.TWINS[TWIN].module)
    except ModuleNotFoundError:
        if os.environ.get(harness.TWIN_REQUIRED_VARIABLE):
            raise
        pytest.skip(f"the Rust twin {twins.TWINS[TWIN].module} is not built")
    try:
        module.Twin(text)
    except ValueError as error:
        return str(error).split(":", 1)[0]
    return None


@pytest.mark.parametrize("name", sorted(REFUSED_CONFIGURATIONS))
def test_the_construction_refusals_agree_with_python(implementation: str, name: str) -> None:
    """A hysteresis that is not above 0 K and below the warm-water aim refuses the controller with a ValueError."""
    assert construction_refusal(REFUSED_CONFIGURATIONS[name], implementation) == "ValueError"


def test_generated_sequences_agree_with_python(implementation: str) -> None:
    """Sequences hypothesis draws: any configuration, any seed, up to 30 steps."""
    hypothesis = pytest.importorskip("hypothesis")
    strategies = hypothesis.strategies

    @hypothesis.settings(max_examples=30, deadline=None, derandomize=True)
    @hypothesis.given(configuration=strategies.sampled_from(sorted(CONFIGURATIONS)), seed=strategies.integers(0, 2**31),
                      length=strategies.integers(1, 30))
    def check(configuration: str, seed: int, length: int) -> None:
        harness.assert_same_as_python(MAKERS[configuration], implementation, sequence(seed, length, configuration))

    check()  # pylint: disable=no-value-for-parameter


def recorded_traces() -> List[Path]:
    """The traces to replay: those in ``HISIM_TWIN_TRACES`` (directories, separated by the path separator) whose
    header names this twin, else ``tests/rust_twins/traces/generic_boiler_controller/``."""
    directories = [Path(d) for d in os.environ.get("HISIM_TWIN_TRACES", "").split(os.pathsep) if d]
    paths = sorted(path for directory in directories or [Path(__file__).parent / "traces" / TWIN] for path in directory.glob("*.jsonl.gz"))
    return [path for path in paths if next(trace.read(path)).get("handover", {}).get("twin") == TWIN]


TRACES = recorded_traces()


@pytest.mark.parametrize("path", TRACES, ids=[path.name for path in TRACES])
def test_recorded_traces_replay(implementation: str, path: Path) -> None:
    """Every call of a recorded run gives the recorded outputs: a whole component replays the run in order, as built."""
    result = harness.replay_recorded_trace(path, implementation)
    assert result.passed, f"{result.mismatching_calls} of {result.calls} calls disagree: {result.mismatches[:3]}"
