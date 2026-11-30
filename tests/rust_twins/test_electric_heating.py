"""The component harness of the direct electric heater: defined cases, run as Python, as the stand-in of its twin, and
as its twin.

D9 of ``roadmap/rust_ideas/renovisor_rust_engine_spec.md``. Every case steps an electric heater (``ElectricHeating``,
``hisim/components/generic_electric_heating.py``) through a sequence of inputs and asserts that the implementation
gives Python's outputs bit for bit (:func:`harness.assert_same_as_python`); the ``python`` case makes that trivial and
exists for the assertions that hold for every implementation.

The heater keeps no state between steps: each step reads the controller's mode and hot-water lift, runs the hot-water
circuit (its power regulated by the lift, its pump carrying that power over the lift, the supply capped at the lower of
its maximum and the controller's set temperature), covers the building's heating demand up to the power the hot water
leaves, and publishes the heat and the electricity, which equals it. A forced pass publishes nothing. The
configurations (:data:`CONFIGURATIONS`) are the heater with and without hot-water preparation, at 900 s, 60 s and
3600 s, with a large, a small and no maximal power and a lower maximal supply temperature. For each: operating points in
every mode, multi-step sequences with repeated and forced passes, the branch points (a lift of 0, a lift of 100 K, a
negative demand, the demand at the available power, the supply at its cap), non-finite and extreme inputs, unconnected
inputs, every refusal and generated sequences. Recorded traces (``tests/rust_twins/traces/electric_heating/``, or the
directories ``HISIM_TWIN_TRACES`` names) are replayed as well.
"""

import dataclasses
import math
import os
import random
from pathlib import Path
from typing import Callable, Dict, List, Tuple

import pytest

from hisim.components.dual_circuit_system import HeatingMode
from hisim.components.generic_electric_heating import ElectricHeating, ElectricHeatingConfig
from hisim.config import ComponentID
from hisim.rust_engine import trace
from hisim.simulationparameters import SimulationParameters
from tests.rust_twins import harness
from tests.rust_twins.harness import Step

pytestmark = pytest.mark.base

TWIN = "electric_heating"
Eh = ElectricHeating

OFF = float(HeatingMode.OFF.value)
SPACE_HEATING = float(HeatingMode.SPACE_HEATING.value)
HOT_WATER = float(HeatingMode.DOMESTIC_HOT_WATER.value)
PARALLEL = float(HeatingMode.SPACE_HEATING_AND_DOMESTIC_HOT_WATER_IN_PARALLEL.value)
MODES = (OFF, SPACE_HEATING, HOT_WATER, PARALLEL)


def heater_factory(with_hot_water: bool, maximal_power_in_watt: float, seconds_per_timestep: int = 900,
                   maximal_supply_in_celsius: float = 80.0) -> Callable[[], ElectricHeating]:
    """A factory of heaters of one configuration and step length, a fresh one per call."""

    def make() -> ElectricHeating:
        config = ElectricHeatingConfig(component_id=ComponentID(name="ElectricHeating"), with_domestic_hot_water_preparation=with_hot_water,
                                       maximum_electric_power_w=maximal_power_in_watt,
                                       maximal_dhw_supply_temperature_in_celsius=maximal_supply_in_celsius)
        return ElectricHeating(my_simulation_parameters=SimulationParameters.one_day_only(2021, seconds_per_timestep), config=config)

    return make


#: The configurations every case runs in: the heater of the RenoVisor system (hot water, about 8 kW) at three step
#: lengths, one without hot water, one with a small power the hot water nearly takes whole, one with no power, and one
#: whose hot-water supply stops at 65 °C.
CONFIGURATIONS: Dict[str, Callable[[], ElectricHeating]] = {
    "hot_water_8kw_900s": heater_factory(True, 8123.4),
    "hot_water_8kw_60s": heater_factory(True, 8123.4, 60),
    "hot_water_8kw_3600s": heater_factory(True, 8123.4, 3600),
    "space_heating_only_6kw_900s": heater_factory(False, 6000.0),
    "space_heating_only_6kw_60s": heater_factory(False, 6000.0, 60),
    "hot_water_1kw_900s": heater_factory(True, 1250.0),
    "hot_water_no_power_900s": heater_factory(True, 0.0),
    "hot_water_8kw_capped_at_65c_60s": heater_factory(True, 8123.4, 60, 65.0),
}

WITH_HOT_WATER = sorted(name for name in CONFIGURATIONS if not name.startswith("space_heating_only"))


def maximal_supply(configuration: str) -> float:
    """The configuration's maximal hot-water supply temperature, in °C."""
    return float(CONFIGURATIONS[configuration]().config.maximal_dhw_supply_temperature_in_celsius)


def input_names(configuration: str) -> List[str]:
    """The heater's input names in one configuration."""
    return [port.field_name for port in CONFIGURATIONS[configuration]().inputs]


INPUTS = {name: input_names(name) for name in CONFIGURATIONS}


def same(configuration: str, implementation: str, steps: List[Step], unconnected: Tuple[str, ...] = ()) -> harness.SequenceResult:
    """:func:`harness.assert_same_as_python` on one configuration."""
    return harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, steps, unconnected=unconnected)


def operating_point(rng: random.Random, configuration: str, modes: Tuple[float, ...] = MODES) -> Dict[str, float]:
    """The inputs of one step, every input given a plausible value; the mode among ``modes``.

    A mode with hot water on a heater without hot-water preparation is refused (it has no set-temperature input), so
    such a configuration draws only from the modes without hot water. The set temperature is the controller's, 60 °C
    plus its hysteresis, at most the heater's maximal supply temperature.
    """
    if configuration not in WITH_HOT_WATER:
        modes = tuple(mode for mode in modes if mode in (OFF, SPACE_HEATING)) or (OFF,)
    demand = rng.choice([0.0, rng.uniform(0.0, 3000.0), rng.uniform(0.0, 12000.0), -rng.uniform(0.0, 500.0)])
    point = {
        Eh.HeatingMode: rng.choice(modes),
        Eh.DeltaTemperatureNeededForDHW: rng.choice([0.0, 15.0, rng.uniform(15.0, 60.0)]),
        Eh.TheoreticalHeatingDemand: demand,
        # the building's energy of the step, near the power over a 900 s step but not exactly it
        Eh.TheoreticalHeatingEnergyDemand: demand * rng.uniform(0.2, 1.1),
    }
    if configuration in WITH_HOT_WATER:
        point[Eh.WaterInputTemperatureDhw] = rng.uniform(10.0, 65.0)
        point[Eh.SupplyTemperatureSetForDHWInCelsius] = min(rng.choice([75.0, rng.uniform(62.0, 80.0)]), maximal_supply(configuration))
        point[Eh.WaterInputMassFlowRateReturningDhw] = rng.choice([0.0, rng.uniform(0.0, 0.05)])
    return point


def sequence(seed: int, length: int, configuration: str) -> List[Step]:
    """A sequence of operating points with repeated passes and some forced steps; the same for a seed."""
    rng = random.Random(seed)
    steps = []
    point = operating_point(rng, configuration)
    for _ in range(length):
        if rng.random() < 0.7:  # most steps change only a few inputs, as in a run
            fresh = operating_point(rng, configuration)
            for name in rng.sample(sorted(point), min(2, len(point))):
                point[name] = fresh[name]
        else:
            point = operating_point(rng, configuration)
        steps.append(Step(dict(point), force_convergence=rng.random() < 0.15, passes=rng.choice([1, 1, 2, 3])))
    return steps


@pytest.fixture(name="implementation", params=harness.IMPLEMENTATIONS)
def fixture_implementation(request: pytest.FixtureRequest) -> str:
    """The implementation under test."""
    return str(request.param)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("mode", MODES)
def test_operating_points_agree_with_python(implementation: str, configuration: str, mode: float) -> None:
    """Single steps at 20 operating points in each mode the configuration accepts, each from a fresh heater; a parallel
    step the hot water leaves no power for is refused by both."""
    rng = random.Random(int(1000 * mode) + 41)
    for _ in range(20):
        same(configuration, implementation, [Step(operating_point(rng, configuration, (mode,)))])


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("seed", range(3))
def test_sequences_agree_with_python(implementation: str, configuration: str, seed: int) -> None:
    """96-step sequences with repeated and forced passes; a forced pass publishes nothing."""
    same(configuration, implementation, sequence(seed, 96, configuration))


def test_a_forced_pass_publishes_nothing(implementation: str) -> None:
    """Under ``force_convergence`` the step returns before it reads an input: every output stays unset."""
    configuration = "hot_water_8kw_900s"
    point = operating_point(random.Random(5), configuration, (PARALLEL,))
    outputs = same(configuration, implementation, [Step(point, force_convergence=True)]).outputs[0]
    assert all(math.isnan(value) for value in outputs.values())


@pytest.mark.parametrize("configuration", WITH_HOT_WATER)
def test_branch_points_agree_with_python(implementation: str, configuration: str) -> None:
    """The branch points: a lift of exactly 0 and of 100 K, a negative and a zero demand, the demand exactly at the
    power the hot water leaves and its energy above that power's, the supply exactly at its cap and the set temperature
    above or at the maximum."""
    cap = maximal_supply(configuration)
    base = {Eh.HeatingMode: PARALLEL, Eh.DeltaTemperatureNeededForDHW: 25.0, Eh.TheoreticalHeatingDemand: 2000.0,
            Eh.TheoreticalHeatingEnergyDemand: 450.0, Eh.WaterInputTemperatureDhw: 50.0,
            Eh.SupplyTemperatureSetForDHWInCelsius: min(75.0, cap)}
    power = CONFIGURATIONS[configuration]().config.maximum_electric_power_w
    hot_water_power = power * 25.0 / 100.0
    variants = [
        {Eh.DeltaTemperatureNeededForDHW: 0.0},
        {Eh.HeatingMode: HOT_WATER, Eh.DeltaTemperatureNeededForDHW: 100.0},
        {Eh.HeatingMode: HOT_WATER, Eh.DeltaTemperatureNeededForDHW: 99.0, Eh.WaterInputTemperatureDhw: -30.0},
        {Eh.TheoreticalHeatingDemand: -1e-9},
        {Eh.TheoreticalHeatingDemand: 0.0, Eh.TheoreticalHeatingEnergyDemand: 0.0},
        {Eh.TheoreticalHeatingDemand: power - hot_water_power, Eh.TheoreticalHeatingEnergyDemand: 1e9},
        {Eh.TheoreticalHeatingDemand: 1e9, Eh.TheoreticalHeatingEnergyDemand: 1e9},
        {Eh.HeatingMode: SPACE_HEATING, Eh.TheoreticalHeatingDemand: 1e9, Eh.TheoreticalHeatingEnergyDemand: -5.0},
        {Eh.HeatingMode: HOT_WATER, Eh.WaterInputTemperatureDhw: cap - 25.0},
        {Eh.HeatingMode: HOT_WATER, Eh.WaterInputTemperatureDhw: cap + 3.0},
        {Eh.HeatingMode: HOT_WATER, Eh.SupplyTemperatureSetForDHWInCelsius: cap},
        {Eh.HeatingMode: HOT_WATER, Eh.SupplyTemperatureSetForDHWInCelsius: 40.0},
        {Eh.HeatingMode: -0.0},
        {Eh.HeatingMode: 3.0},
    ]
    for variant in variants:
        if power == 0.0 and variant.get(Eh.HeatingMode, PARALLEL) == PARALLEL and variant.get(Eh.TheoreticalHeatingDemand, 0.0) >= 0.0:
            continue  # no power leaves nothing for space heating beside hot water: refused, see the refusals
        same(configuration, implementation, [Step({**base, **variant})])


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf, 1e300, -1e300, 0.0, -0.0])
@pytest.mark.parametrize("name", [Eh.TheoreticalHeatingDemand, Eh.TheoreticalHeatingEnergyDemand, Eh.WaterInputTemperatureDhw,
                                  Eh.SupplyTemperatureSetForDHWInCelsius])
def test_extreme_inputs_agree_with_python(implementation: str, name: str, value: float) -> None:
    """A non-finite or extreme demand or temperature in every mode: the arithmetic carries it, or both refuse."""
    configuration = "hot_water_8kw_900s"
    for mode in MODES:
        point = operating_point(random.Random(11), configuration, (mode,))
        point[name] = value
        same(configuration, implementation, [Step(point)])


@pytest.mark.parametrize("value", [math.nan, 1e-300, 99.999999, 100.0])
def test_extreme_lifts_agree_with_python(implementation: str, value: float) -> None:
    """A NaN lift passes both of the checks, which a NaN fails; a tiny lift and the largest one run."""
    configuration = "hot_water_8kw_60s"
    for mode in MODES:
        point = operating_point(random.Random(13), configuration, (mode,))
        point[Eh.DeltaTemperatureNeededForDHW] = value
        same(configuration, implementation, [Step(point)])


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_unconnected_inputs_agree_with_python(implementation: str, configuration: str) -> None:
    """The returning hot-water flow, which the step never reads, left without a source; and every other input but the
    mode unconnected, read as 0.0."""
    names = INPUTS[configuration]
    same(configuration, implementation, sequence(17, 24, configuration),
         unconnected=tuple(name for name in names if name == Eh.WaterInputMassFlowRateReturningDhw))
    same(configuration, implementation, sequence(19, 24, configuration),
         unconnected=tuple(name for name in names if name != Eh.HeatingMode))


def test_the_electricity_is_the_heat(implementation: str) -> None:
    """A direct electric heater turns every watt into heat: each electric output equals its thermal one."""
    configuration = "hot_water_8kw_900s"
    steps = [dataclasses.replace(step, force_convergence=False) for step in sequence(23, 40, configuration)]
    for outputs in same(configuration, implementation, steps).outputs:
        assert outputs[Eh.ElectricOutputShPower] == outputs[Eh.ThermalOutputShPower]
        assert outputs[Eh.ElectricOutputShEnergy] == outputs[Eh.ThermalOutputShEnergy]
        assert outputs[Eh.ElectricOutputDhwPower] == outputs[Eh.ThermalOutputDhwPower]
        assert outputs[Eh.ElectricOutputDhwEnergy] == outputs[Eh.ThermalOutputDhwEnergy]


#: Refusals by name: the inputs of the refused step over an ordinary space-heating step, and the configurations it is
#: reached in. Each follows two ordinary steps.
REFUSALS: Dict[str, Tuple[Dict[str, float], Tuple[str, ...]]] = {
    "unknown_mode": ({Eh.HeatingMode: 4.0}, tuple(CONFIGURATIONS)),
    "fractional_mode": ({Eh.HeatingMode: 2.5}, tuple(CONFIGURATIONS)),
    "negative_mode": ({Eh.HeatingMode: -1.0}, tuple(CONFIGURATIONS)),
    "nan_mode": ({Eh.HeatingMode: math.nan}, tuple(CONFIGURATIONS)),
    "negative_hot_water_lift": ({Eh.HeatingMode: HOT_WATER, Eh.DeltaTemperatureNeededForDHW: -1e-9}, tuple(WITH_HOT_WATER)),
    "implausible_hot_water_lift": ({Eh.HeatingMode: HOT_WATER, Eh.DeltaTemperatureNeededForDHW: 100.000001}, tuple(WITH_HOT_WATER)),
    "implausible_lift_in_parallel": ({Eh.HeatingMode: PARALLEL, Eh.DeltaTemperatureNeededForDHW: 150.0}, tuple(WITH_HOT_WATER)),
    # The controller's set temperature above the heater's maximal supply: a charge towards it would never end.
    "set_temperature_above_the_maximum": ({Eh.HeatingMode: HOT_WATER, Eh.SupplyTemperatureSetForDHWInCelsius: 80.5},
                                          tuple(WITH_HOT_WATER)),
    # The hot water takes the whole maximal power: a 100 K lift from -20 °C supplies 80 °C uncapped.
    "hot_water_takes_the_whole_power": ({Eh.HeatingMode: PARALLEL, Eh.DeltaTemperatureNeededForDHW: 100.0,
                                         Eh.WaterInputTemperatureDhw: -20.0, Eh.SupplyTemperatureSetForDHWInCelsius: 80.0,
                                         Eh.TheoreticalHeatingDemand: 1000.0},
                                        ("hot_water_8kw_900s", "hot_water_8kw_60s", "hot_water_1kw_900s")),
    "parallel_without_power": ({Eh.HeatingMode: PARALLEL, Eh.TheoreticalHeatingDemand: 1000.0}, ("hot_water_no_power_900s",)),
    # A heater without hot-water preparation has no set-temperature input to read in a hot-water mode.
    "hot_water_mode_without_hot_water": ({Eh.HeatingMode: HOT_WATER, Eh.DeltaTemperatureNeededForDHW: 20.0},
                                         ("space_heating_only_6kw_900s", "space_heating_only_6kw_60s")),
    "parallel_mode_without_hot_water": ({Eh.HeatingMode: PARALLEL, Eh.DeltaTemperatureNeededForDHW: 20.0},
                                        ("space_heating_only_6kw_900s",)),
}

REFUSAL_CASES = [(configuration, refusal) for refusal, (_, configurations) in sorted(REFUSALS.items())
                 for configuration in sorted(configurations)]


@pytest.mark.parametrize("configuration,refusal", REFUSAL_CASES)
def test_refusals_agree_with_python(implementation: str, configuration: str, refusal: str) -> None:
    """Each refusal where its configuration reaches it: the same exception class as Python, after two ordinary steps."""
    inputs, _ = REFUSALS[refusal]
    point = operating_point(random.Random(29), configuration, (SPACE_HEATING,))
    point[Eh.DeltaTemperatureNeededForDHW] = 20.0
    result = same(configuration, implementation, [Step(dict(point)), Step(dict(point), passes=2), Step({**point, **inputs})])
    assert result.raised is not None, f"{refusal} is not refused in {configuration}"


def test_generated_sequences_agree_with_python(implementation: str) -> None:
    """Sequences hypothesis draws: any configuration, any seed, up to 30 steps."""
    hypothesis = pytest.importorskip("hypothesis")
    strategies = hypothesis.strategies

    @hypothesis.settings(max_examples=30, deadline=None, derandomize=True)
    @hypothesis.given(configuration=strategies.sampled_from(sorted(CONFIGURATIONS)), seed=strategies.integers(0, 2**31),
                      length=strategies.integers(1, 30))
    def check(configuration: str, seed: int, length: int) -> None:
        same(configuration, implementation, sequence(seed, length, configuration))

    check()  # pylint: disable=no-value-for-parameter


def recorded_traces() -> List[Path]:
    """The traces to replay: those in ``HISIM_TWIN_TRACES`` (directories, separated by the path separator) whose
    header names this twin, else ``tests/rust_twins/traces/electric_heating/``."""
    directories = [Path(d) for d in os.environ.get("HISIM_TWIN_TRACES", "").split(os.pathsep) if d]
    paths = sorted(path for directory in directories or [Path(__file__).parent / "traces" / TWIN] for path in directory.glob("*.jsonl.gz"))
    return [path for path in paths if next(trace.read(path)).get("handover", {}).get("twin") == TWIN]


TRACES = recorded_traces()


@pytest.mark.parametrize("path", TRACES, ids=[path.name for path in TRACES])
def test_recorded_traces_replay(implementation: str, path: Path) -> None:
    """Every call of a recorded run gives the recorded outputs: a whole component replays the run in order, as built."""
    result = harness.replay_recorded_trace(path, implementation)
    assert result.passed, f"{result.mismatching_calls} of {result.calls} calls disagree: {result.mismatches[:3]}"
