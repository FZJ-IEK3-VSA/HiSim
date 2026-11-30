"""The component harness of the heat pump: defined cases, run as Python, as the stand-in of its twin, and as its twin.

D9 of ``roadmap/rust_ideas/renovisor_rust_engine_spec.md``. Every case steps a heat pump through a sequence of inputs
and asserts that the implementation gives Python's outputs bit for bit (:func:`harness.assert_same_as_python`); the
``python`` case makes that trivial and exists for the physical assertions, which hold for every implementation.

The cases cover the machine's configurations (:data:`CONFIGURATIONS`: air and brine sources, the hot-water storage in
parallel or in series, cycling with minimum times or not, 60 s and 900 s steps, a stated SCOP the machine is calibrated
to) and, for each, operating points
(every mode the controllers command, source and return temperatures, part-load ratios), multi-step sequences with
repeated and forced passes, and generated sequences. Recorded traces (``tests/rust_twins/traces/*.jsonl.gz``, or the
directories ``HISIM_TWIN_TRACES`` names) are replayed as well.
"""

import os
import random
from importlib import metadata
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import hplib
import pytest

from hisim.components.more_advanced_heat_pump.heat_pump import (
    MoreAdvancedHeatPumpHPLib as HeatPump,
    MoreAdvancedHeatPumpHPLibConfig,
    PositionHotWaterStorageInSystemSetup,
)
from hisim.simulationparameters import SimulationParameters
from tests.rust_twins import harness
from tests.rust_twins.harness import Step

pytestmark = pytest.mark.base


def heat_pump_factory(
    *,
    seconds_per_timestep: int = 900,
    position: PositionHotWaterStorageInSystemSetup = PositionHotWaterStorageInSystemSetup.PARALLEL,
    cycling_mode: bool = False,
    with_domestic_hot_water: bool = True,
    brine: bool = False,
    passive_cooling: bool = False,
    stated_scops: Optional[Tuple[float, float]] = None,
) -> Callable[[], HeatPump]:
    """A factory of 10 kW generic heat pumps of one configuration, a fresh one per call."""

    def make() -> HeatPump:
        config = MoreAdvancedHeatPumpHPLibConfig.preset_air_water("HeatPump")
        config.set_thermal_output_power_in_watt = 10000.0
        config.heating_rod_rated_electrical_power_in_watt = 9000.0
        config.heating_reference_temperature_in_celsius = -7.0
        config.flow_temperature_in_celsius = 52.0
        config.cycling_mode = cycling_mode
        config.minimum_running_time_in_seconds = 3600
        config.minimum_idle_time_in_seconds = 3600
        config.minimum_thermal_output_power_in_watt = 1500.0
        config.massflow_nominal_secondary_side_in_kg_per_s = 0.333
        config.with_domestic_hot_water_preparation = with_domestic_hot_water
        config.position_hot_water_storage_in_system = position
        if stated_scops is not None:
            config.standardized_scop_en14825_w35, config.standardized_scop_en14825_w55 = stated_scops
        if brine:
            config.group_id = 2
            config.fluid_primary_side = "brine"
            config.specific_heat_capacity_of_primary_fluid = 3976.8
            config.electrical_input_power_brine_pump_in_watt = 150.0
            config.passive_cooling_with_brine = passive_cooling
        return HeatPump(config=config, my_simulation_parameters=SimulationParameters.one_day_only(2021, seconds_per_timestep))

    return make


#: The configurations every case runs in.
CONFIGURATIONS: Dict[str, Callable[[], HeatPump]] = {
    "air_parallel_900s": heat_pump_factory(),
    "air_parallel_60s": heat_pump_factory(seconds_per_timestep=60),
    "air_series_cycling_900s": heat_pump_factory(position=PositionHotWaterStorageInSystemSetup.SERIES, cycling_mode=True),
    "air_no_hot_water_cycling_60s": heat_pump_factory(seconds_per_timestep=60, with_domestic_hot_water=False, cycling_mode=True),
    "brine_passive_cooling_900s": heat_pump_factory(brine=True, passive_cooling=True),
    "air_scop_calibrated_900s": heat_pump_factory(stated_scops=(4.1, 3.0)),
}


def operating_point(rng: random.Random) -> Dict[str, float]:
    """The inputs of one step: a mode the controllers command and the temperatures and flows around it."""
    space_heating_return = rng.choice([22.0, 28.0, 35.0, 45.0, rng.uniform(20.0, 55.0)])
    return {
        HeatPump.OnOffSwitchSH: rng.choice([0.0, 1.0, 1.0, -1.0]),
        HeatPump.OnOffSwitchDHW: rng.choice([0.0, 0.0, 2.0]),
        HeatPump.TemperatureInputPrimary: rng.choice([-15.0, -7.0, 2.0, 7.0, 15.0, rng.uniform(-20.0, 25.0)]),
        HeatPump.TemperatureAmbient: rng.uniform(-15.0, 30.0),
        HeatPump.TemperatureInputSecondarySH: space_heating_return,
        HeatPump.TemperatureInputSecondaryDHW: rng.choice([40.0, 50.0, 60.0, rng.uniform(10.0, 70.0)]),
        HeatPump.ReturningMassFlowSH: rng.choice([0.0, 0.333, rng.uniform(0.0, 0.6)]),
        HeatPump.ReturningMassFlowDHW: rng.choice([0.0, 0.2, rng.uniform(0.0, 0.5)]),
        HeatPump.SupplyTemperatureSetForDHWInCelsius: rng.choice([55.0, 60.0, 75.0]),
        HeatPump.SetHeatingTemperatureSH: rng.choice([35.0, 45.0, 55.0]),
        HeatPump.RequestedPartLoadRatioSh: rng.choice([1.0, 1.0, 0.0, 0.25, rng.random()]),
        HeatPump.SpaceHeatingStorageTemperatureAtStartOfStepInCelsius: space_heating_return + rng.uniform(-2.0, 2.0),
    }


def sequence(seed: int, length: int) -> List[Step]:
    """A sequence of operating points with repeated passes and some forced steps; the same for a seed."""
    rng = random.Random(seed)
    steps = []
    point = operating_point(rng)
    for _ in range(length):
        if rng.random() < 0.6:  # most steps change only a few inputs, as in a run
            for name in rng.sample(sorted(point), 2):
                point[name] = operating_point(rng)[name]
        else:
            point = operating_point(rng)
        steps.append(Step(dict(point), force_convergence=rng.random() < 0.1, passes=rng.choice([1, 1, 2, 3])))
    return steps


@pytest.fixture(name="implementation", params=harness.IMPLEMENTATIONS)
def fixture_implementation(request: pytest.FixtureRequest) -> str:
    """The implementation under test."""
    return str(request.param)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("seed", range(6))
def test_operating_points_agree_with_python(implementation: str, configuration: str, seed: int) -> None:
    """Single steps at 20 operating points per seed, each from a fresh heat pump."""
    rng = random.Random(1000 * seed + 7)
    for _ in range(20):
        harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, [Step(operating_point(rng))])


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("seed", range(4))
def test_sequences_agree_with_python(implementation: str, configuration: str, seed: int) -> None:
    """96-step sequences: the run timers, minimum times, counters and totals carried from step to step."""
    harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, sequence(seed, 96))


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_energy_books_close(implementation: str, configuration: str) -> None:
    """The total electricity is the sum of its parts in every step: space heating, hot water (when the machine has it),
    cooling, brine pump, rod."""
    result = harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, sequence(99, 48))
    for outputs in result.outputs:
        part_names = (HeatPump.ElectricalInputPowerSH, HeatPump.ElectricalInputPowerDHW, HeatPump.ElectricalInputPowerForCooling,
                      HeatPump.ElectricalInputPowerBrinePump, HeatPump.ElectricalInputPowerHeatingRod)
        parts = sum(outputs.get(name, 0.0) for name in part_names)
        assert outputs[HeatPump.ElectricalInputPowerTotal] == pytest.approx(parts, rel=1e-12, abs=1e-9)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_unconnected_optional_inputs_agree_with_python(implementation: str, configuration: str) -> None:
    """A setup that wires neither the buffer's start temperature nor the part-load ratio: the heat pump falls back."""
    unconnected = (HeatPump.SpaceHeatingStorageTemperatureAtStartOfStepInCelsius, HeatPump.RequestedPartLoadRatioSh)
    harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, sequence(17, 48), unconnected=unconnected)


@pytest.mark.parametrize("mode", [(0.5, 0.0), (3.0, 0.0), (0.0, 1.0), (float("nan"), 0.0)])
def test_unknown_modes_are_refused_alike(implementation: str, mode: tuple) -> None:
    """A mode signal no controller sends is refused by every implementation with the same exception class."""
    inputs = operating_point(random.Random(5))
    inputs[HeatPump.OnOffSwitchSH], inputs[HeatPump.OnOffSwitchDHW] = mode
    for configuration in ("air_parallel_900s", "air_series_cycling_900s"):
        harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, [Step(dict(inputs))])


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
    """The traces to replay: those in ``HISIM_TWIN_TRACES`` (directories, separated by the path separator), else
    ``tests/rust_twins/traces/``."""
    directories = [Path(d) for d in os.environ.get("HISIM_TWIN_TRACES", "").split(os.pathsep) if d]
    return sorted(path for directory in directories or [Path(__file__).parent / "traces"] for path in directory.glob("*.jsonl.gz"))


TRACES = recorded_traces()


@pytest.mark.parametrize("path", TRACES, ids=[path.name for path in TRACES])
def test_recorded_traces_replay(implementation: str, path: Path) -> None:
    """Every call of a recorded run gives the recorded outputs: a whole component replays the run in order, as built."""
    result = harness.replay_recorded_trace(path, implementation)
    assert result.passed, f"{result.mismatching_calls} of {result.calls} calls disagree: {result.mismatches[:3]}"


def test_the_rust_heat_pump_carries_the_installed_hplib_database() -> None:
    """The Rust heat pump reads hplib's database from its own copy (§4.9's rule for a library's data): an upgraded
    hplib or a drifted copy would let Python and Rust fit their models from different tables."""
    installed = Path(hplib.__file__).parent / "hplib_database.csv"
    copy = Path(__file__).resolve().parents[2] / "rust" / "components" / "more_advanced_heat_pump" / "heat_pump" / "data" / "hplib_database.csv"
    assert metadata.version("hplib") == "1.9", "the Rust heat pump mirrors hplib 1.9: update its copy and its recorded fits with hplib"
    assert copy.read_bytes() == installed.read_bytes(), f"{copy} is not the installed hplib's {installed}"
