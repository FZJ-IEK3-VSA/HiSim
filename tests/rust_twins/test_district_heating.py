"""The component harness of the district heating substation: defined cases, run as Python, as the stand-in of its twin,
and as its twin.

D9 of ``roadmap/rust_ideas/renovisor_rust_engine_spec.md``. Every case steps a substation (``DistrictHeating``,
``hisim/components/generic_district_heating.py``) through a sequence of inputs and asserts that the implementation gives
Python's outputs bit for bit (:func:`harness.assert_same_as_python`); the ``python`` case makes that trivial and exists
for the assertions that hold for every implementation.

The substation keeps no state between steps: each step reads the controller's mode and lifts, runs the hot-water
circuit (its pump carries the connected load over a fixed 100 K lift, the supply throttled at the controller's set
temperature) and the space-heating circuit (the distribution system's flow lifted by the controller's lift, limited by
the connected load the hot water leaves), and publishes both circuits and the heat drawn from the network. A forced
pass publishes nothing. The configurations (:data:`CONFIGURATIONS`) are the substation with and without hot-water
preparation, at 900 s, 60 s and 3600 s, with a large, a small and no connected load. For each: operating points in
every mode, multi-step sequences with repeated and forced passes, the branch points (a lift of 0, the space-heating
heat at the available load, the hot-water supply at its set temperature), non-finite and extreme inputs, unconnected
inputs, every refusal and generated sequences. Recorded traces (``tests/rust_twins/traces/district_heating/``, or the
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
from hisim.components.generic_district_heating import DistrictHeating, DistrictHeatingConfig
from hisim.config import ComponentID
from hisim.rust_engine import trace, twins
from hisim.simulationparameters import SimulationParameters
from tests.rust_twins import harness
from tests.rust_twins.harness import Step

pytestmark = pytest.mark.base

TWIN = "district_heating"
Dh = DistrictHeating

OFF = float(HeatingMode.OFF.value)
SPACE_HEATING = float(HeatingMode.SPACE_HEATING.value)
HOT_WATER = float(HeatingMode.DOMESTIC_HOT_WATER.value)
PARALLEL = float(HeatingMode.SPACE_HEATING_AND_DOMESTIC_HOT_WATER_IN_PARALLEL.value)
MODES = (OFF, SPACE_HEATING, HOT_WATER, PARALLEL)


def substation_factory(with_hot_water: bool, connected_load_in_watt: float, seconds_per_timestep: int = 900) -> Callable[[], DistrictHeating]:
    """A factory of substations of one configuration and step length, a fresh one per call."""

    def make() -> DistrictHeating:
        config = DistrictHeatingConfig(component_id=ComponentID(name="DistrictHeating"),
                                       with_domestic_hot_water_preparation=with_hot_water, connected_load_in_w=connected_load_in_watt)
        return DistrictHeating(my_simulation_parameters=SimulationParameters.one_day_only(2021, seconds_per_timestep), config=config)

    return make


#: The configurations every case runs in: the substation of the RenoVisor system (hot water, about 9 kW) at three step
#: lengths, one without hot water, one with a small load the hot water nearly takes whole, and one with no load.
CONFIGURATIONS: Dict[str, Callable[[], DistrictHeating]] = {
    "hot_water_9kw_900s": substation_factory(True, 9123.4),
    "hot_water_9kw_60s": substation_factory(True, 9123.4, 60),
    "hot_water_9kw_3600s": substation_factory(True, 9123.4, 3600),
    "space_heating_only_7kw_900s": substation_factory(False, 7000.0),
    "space_heating_only_7kw_60s": substation_factory(False, 7000.0, 60),
    "hot_water_1kw_900s": substation_factory(True, 1250.0),
    "hot_water_no_load_900s": substation_factory(True, 0.0),
}

WITH_HOT_WATER = sorted(name for name in CONFIGURATIONS if not name.startswith("space_heating_only"))


def input_names(configuration: str) -> List[str]:
    """The substation's input names in one configuration."""
    return [port.field_name for port in CONFIGURATIONS[configuration]().inputs]


INPUTS = {name: input_names(name) for name in CONFIGURATIONS}


def same(configuration: str, implementation: str, steps: List[Step], unconnected: Tuple[str, ...] = ()) -> harness.SequenceResult:
    """:func:`harness.assert_same_as_python` on one configuration."""
    return harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, steps, unconnected=unconnected)


def operating_point(rng: random.Random, configuration: str, modes: Tuple[float, ...] = MODES) -> Dict[str, float]:
    """The inputs of one step, every input given a plausible value; the mode among ``modes``.

    A mode with hot water on a substation without hot-water preparation is refused (it has no set-temperature input),
    so such a configuration draws only from the modes without hot water.
    """
    if configuration not in WITH_HOT_WATER:
        modes = tuple(mode for mode in modes if mode in (OFF, SPACE_HEATING)) or (OFF,)
    point = {
        Dh.HeatingMode: rng.choice(modes),
        Dh.DeltaTemperatureNeededForSH: rng.choice([0.0, rng.uniform(0.0, 5.0), rng.uniform(0.0, 35.0)]),
        Dh.DeltaTemperatureNeededForDHW: rng.choice([0.0, 15.0, rng.uniform(15.0, 40.0)]),
        Dh.WaterInputTemperatureSh: rng.uniform(18.0, 60.0),
        Dh.WaterInputMassFlowRateFromHeatDistributionSystem: rng.choice([0.0, rng.uniform(0.01, 0.5), rng.uniform(0.0, 2.0)]),
    }
    if configuration in WITH_HOT_WATER:
        storage = rng.uniform(10.0, 65.0)
        point[Dh.WaterInputTemperatureDhw] = storage
        point[Dh.SupplyTemperatureSetForDHWInCelsius] = storage + point[Dh.DeltaTemperatureNeededForDHW]
        point[Dh.WaterInputMassFlowRateReturningDhw] = rng.choice([0.0, rng.uniform(0.0, 0.05)])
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
    """Single steps at 20 operating points in each mode the configuration accepts, each from a fresh substation."""
    rng = random.Random(int(1000 * mode) + 37)
    for _ in range(20):
        same(configuration, implementation, [Step(operating_point(rng, configuration, (mode,)))])


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("seed", range(3))
def test_sequences_agree_with_python(implementation: str, configuration: str, seed: int) -> None:
    """96-step sequences with repeated and forced passes; a forced pass publishes nothing."""
    same(configuration, implementation, sequence(seed, 96, configuration))


def test_a_forced_pass_publishes_nothing(implementation: str) -> None:
    """Under ``force_convergence`` the step returns before it reads an input: every output stays unset."""
    configuration = "hot_water_9kw_900s"
    point = operating_point(random.Random(5), configuration, (PARALLEL,))
    outputs = same(configuration, implementation, [Step(point, force_convergence=True)]).outputs[0]
    assert all(math.isnan(value) for value in outputs.values())


@pytest.mark.parametrize("configuration", WITH_HOT_WATER)
def test_branch_points_agree_with_python(implementation: str, configuration: str) -> None:
    """The branch points of both circuits: a lift of exactly 0 (no hot water, the space heating's supply at its
    return), the space-heating heat exactly at the available load, a hot-water supply exactly at its set temperature
    and above it, and the parallel mode's hot water just below the connected load."""
    base = {Dh.HeatingMode: PARALLEL, Dh.DeltaTemperatureNeededForSH: 10.0, Dh.DeltaTemperatureNeededForDHW: 20.0,
            Dh.WaterInputTemperatureSh: 35.0, Dh.WaterInputMassFlowRateFromHeatDistributionSystem: 0.2,
            Dh.WaterInputTemperatureDhw: 45.0, Dh.SupplyTemperatureSetForDHWInCelsius: 65.0}
    load = CONFIGURATIONS[configuration]().config.connected_load_in_w
    exact_flow = load / (4180.0 * 10.0) if load else 0.2
    variants = [
        {Dh.DeltaTemperatureNeededForDHW: 0.0},
        {Dh.DeltaTemperatureNeededForSH: 0.0},
        {Dh.HeatingMode: SPACE_HEATING, Dh.WaterInputMassFlowRateFromHeatDistributionSystem: exact_flow},
        {Dh.HeatingMode: SPACE_HEATING, Dh.WaterInputMassFlowRateFromHeatDistributionSystem: 2.0},
        {Dh.HeatingMode: SPACE_HEATING, Dh.WaterInputMassFlowRateFromHeatDistributionSystem: 0.0},
        {Dh.HeatingMode: HOT_WATER, Dh.SupplyTemperatureSetForDHWInCelsius: 145.0},
        {Dh.HeatingMode: HOT_WATER, Dh.SupplyTemperatureSetForDHWInCelsius: 45.0},
        {Dh.HeatingMode: HOT_WATER, Dh.SupplyTemperatureSetForDHWInCelsius: 30.0},
        {Dh.HeatingMode: HOT_WATER, Dh.SupplyTemperatureSetForDHWInCelsius: 144.99},
        {Dh.DeltaTemperatureNeededForSH: 100.0, Dh.DeltaTemperatureNeededForDHW: 100.0},
        {Dh.HeatingMode: -0.0},
        {Dh.HeatingMode: 1.0},
    ]
    for variant in variants:
        if load == 0.0 and variant.get(Dh.HeatingMode, PARALLEL) == PARALLEL:
            continue  # no load leaves nothing for space heating beside hot water: refused, see the refusals
        same(configuration, implementation, [Step({**base, **variant})])


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf, 1e300, -1e300, 0.0, -0.0])
@pytest.mark.parametrize("name", [Dh.WaterInputTemperatureSh, Dh.WaterInputMassFlowRateFromHeatDistributionSystem,
                                  Dh.WaterInputTemperatureDhw, Dh.SupplyTemperatureSetForDHWInCelsius])
def test_extreme_inputs_agree_with_python(implementation: str, name: str, value: float) -> None:
    """A non-finite or extreme temperature or flow in every mode: the arithmetic carries it, or both refuse."""
    configuration = "hot_water_9kw_900s"
    for mode in MODES:
        point = operating_point(random.Random(11), configuration, (mode,))
        point[name] = value
        same(configuration, implementation, [Step(point)])


@pytest.mark.parametrize("value", [math.nan, 1e-300, 99.999999, 100.0])
@pytest.mark.parametrize("name", [Dh.DeltaTemperatureNeededForSH, Dh.DeltaTemperatureNeededForDHW])
def test_extreme_lifts_agree_with_python(implementation: str, name: str, value: float) -> None:
    """A NaN lift passes both of the checks, which a NaN fails; a tiny lift and the largest plausible one run."""
    configuration = "hot_water_9kw_60s"
    for mode in MODES:
        point = operating_point(random.Random(13), configuration, (mode,))
        point[name] = value
        same(configuration, implementation, [Step(point)])


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_unconnected_inputs_agree_with_python(implementation: str, configuration: str) -> None:
    """The returning hot-water flow, which the step never reads, left without a source; and every other input but the
    mode unconnected, read as 0.0."""
    names = INPUTS[configuration]
    same(configuration, implementation, sequence(17, 24, configuration),
         unconnected=tuple(name for name in names if name == Dh.WaterInputMassFlowRateReturningDhw))
    same(configuration, implementation, sequence(19, 24, configuration),
         unconnected=tuple(name for name in names if name != Dh.HeatingMode))


def test_the_heat_drawn_is_the_sum_of_both_circuits(implementation: str) -> None:
    """The network bills both circuits' heat: the drawn heat is the space heating's plus the hot water's energy."""
    configuration = "hot_water_9kw_900s"
    steps = [dataclasses.replace(step, force_convergence=False) for step in sequence(23, 40, configuration)]
    for outputs in same(configuration, implementation, steps).outputs:
        assert outputs[Dh.DistrictHeatDrawn] == outputs[Dh.ThermalOutputDhwEnergy] + outputs[Dh.ThermalOutputShEnergy]


#: Refusals by name: the inputs of the refused step over an ordinary parallel step, and the configurations it is
#: reached in. Each follows two ordinary steps.
REFUSALS: Dict[str, Tuple[Dict[str, float], Tuple[str, ...]]] = {
    "unknown_mode": ({Dh.HeatingMode: 4.0}, tuple(CONFIGURATIONS)),
    "fractional_mode": ({Dh.HeatingMode: 0.5}, tuple(CONFIGURATIONS)),
    "negative_mode": ({Dh.HeatingMode: -1.0}, tuple(CONFIGURATIONS)),
    "nan_mode": ({Dh.HeatingMode: math.nan}, tuple(CONFIGURATIONS)),
    "negative_hot_water_lift": ({Dh.HeatingMode: HOT_WATER, Dh.DeltaTemperatureNeededForDHW: -1e-9}, tuple(WITH_HOT_WATER)),
    "implausible_hot_water_lift": ({Dh.HeatingMode: HOT_WATER, Dh.DeltaTemperatureNeededForDHW: 100.000001}, tuple(WITH_HOT_WATER)),
    "negative_space_heating_lift": ({Dh.HeatingMode: SPACE_HEATING, Dh.DeltaTemperatureNeededForSH: -0.5}, tuple(CONFIGURATIONS)),
    "implausible_space_heating_lift": ({Dh.HeatingMode: SPACE_HEATING, Dh.DeltaTemperatureNeededForSH: 250.0}, tuple(CONFIGURATIONS)),
    "implausible_lift_in_parallel": ({Dh.HeatingMode: PARALLEL, Dh.DeltaTemperatureNeededForSH: 101.0}, tuple(WITH_HOT_WATER)),
    # The hot water takes the whole connected load: its supply is its return plus the full 100 K lift.
    "hot_water_takes_the_whole_load": ({Dh.HeatingMode: PARALLEL, Dh.WaterInputTemperatureDhw: 40.0,
                                        Dh.SupplyTemperatureSetForDHWInCelsius: 200.0}, tuple(WITH_HOT_WATER)),
    "parallel_without_load": ({Dh.HeatingMode: PARALLEL}, ("hot_water_no_load_900s",)),
    # A substation without hot-water preparation has no set-temperature input to read in a hot-water mode.
    "hot_water_mode_without_hot_water": ({Dh.HeatingMode: HOT_WATER, Dh.DeltaTemperatureNeededForDHW: 20.0},
                                         ("space_heating_only_7kw_900s", "space_heating_only_7kw_60s")),
    "parallel_mode_without_hot_water": ({Dh.HeatingMode: PARALLEL, Dh.DeltaTemperatureNeededForDHW: 20.0},
                                        ("space_heating_only_7kw_900s",)),
}

REFUSAL_CASES = [(configuration, refusal) for refusal, (_, configurations) in sorted(REFUSALS.items())
                 for configuration in sorted(configurations)]


@pytest.mark.parametrize("configuration,refusal", REFUSAL_CASES)
def test_refusals_agree_with_python(implementation: str, configuration: str, refusal: str) -> None:
    """Each refusal where its configuration reaches it: the same exception class as Python, after two ordinary steps."""
    inputs, _ = REFUSALS[refusal]
    point = operating_point(random.Random(29), configuration, (SPACE_HEATING,))
    point[Dh.DeltaTemperatureNeededForDHW] = 20.0
    point[Dh.DeltaTemperatureNeededForSH] = 10.0
    result = same(configuration, implementation, [Step(dict(point)), Step(dict(point), passes=2), Step({**point, **inputs})])
    assert result.raised is not None, f"{refusal} is not refused in {configuration}"


def rust_module() -> object:
    """The Rust twin's module; the case is skipped when it is not built, unless ``HISIM_TWIN_REQUIRED`` is set."""
    if os.environ.get(harness.TWIN_REQUIRED_VARIABLE):
        return __import__(twins.TWINS[TWIN].module)
    return pytest.importorskip(twins.TWINS[TWIN].module)


def test_a_pumped_space_heating_loop_is_refused(implementation: str) -> None:
    """A substation that would pump its space-heating loop has no pump model: Python's constructor refuses it with a
    ``ValueError``, and the twin refuses a hand-over that carries it."""
    if implementation != "rust":
        config = DistrictHeatingConfig(component_id=ComponentID(name="DistrictHeating"), connected_load_in_w=9000.0,
                                       pumps_space_heating_loop=True)
        with pytest.raises(ValueError, match="pumps_space_heating_loop"):
            DistrictHeating(my_simulation_parameters=SimulationParameters.one_day_only(2021, 900), config=config)
        return
    handover = twins.TWINS[TWIN].handover(CONFIGURATIONS["hot_water_9kw_900s"]())
    handover["config"]["pumps_space_heating_loop"] = True
    module = rust_module()
    with pytest.raises(ValueError, match="^ValueError"):
        module.Twin(twins.handover_json(handover))  # type: ignore[attr-defined]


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
    header names this twin, else ``tests/rust_twins/traces/district_heating/``."""
    directories = [Path(d) for d in os.environ.get("HISIM_TWIN_TRACES", "").split(os.pathsep) if d]
    paths = sorted(path for directory in directories or [Path(__file__).parent / "traces" / TWIN] for path in directory.glob("*.jsonl.gz"))
    return [path for path in paths if next(trace.read(path)).get("handover", {}).get("twin") == TWIN]


TRACES = recorded_traces()


@pytest.mark.parametrize("path", TRACES, ids=[path.name for path in TRACES])
def test_recorded_traces_replay(implementation: str, path: Path) -> None:
    """Every call of a recorded run gives the recorded outputs: a whole component replays the run in order, as built."""
    result = harness.replay_recorded_trace(path, implementation)
    assert result.passed, f"{result.mismatching_calls} of {result.calls} calls disagree: {result.mismatches[:3]}"
