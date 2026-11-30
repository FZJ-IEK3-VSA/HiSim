"""The component harness of the fuel meter: defined cases, run as Python, as the stand-in of its twin, and as its twin.

D9 of ``roadmap/rust_ideas/renovisor_rust_engine_spec.md``, as for the electricity and the gas meter. Every case steps a
fuel meter (``FuelMeter``, ``hisim/components/fuel_meter.py``) through a sequence of inputs and asserts that the
implementation gives Python's outputs bit for bit (:func:`harness.assert_same_as_python`); the ``python`` case makes
that trivial and exists for the assertions that hold for every implementation.

The meter's inputs are grown by the wiring; its first step finds the ones of its one channel by their tag, and every
step sums them in the shared participant order (weight, source component, source output), so the sum's bits depend on
that order. The configurations (:data:`CONFIGURATIONS`) feed a meter as the setups do: an oil, a pellet and a wood-chip
boiler's two feeds, a district-heating source's two, at 900 s, 60 s and 3600 s; feeds whose creation order, weights
and source names disagree with the summation order; a feed of another channel the meter must not count; and a meter
with no feed. For each: operating points, multi-step sequences with repeated and forced passes, non-finite inputs,
unconnected inputs and generated sequences. Recorded traces (``tests/rust_twins/traces/fuel_meter/*.jsonl.gz``, or the
directories ``HISIM_TWIN_TRACES`` names) are replayed as well.
"""

import dataclasses
import math
import os
import random
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import pytest

from hisim import loadtypes as lt
from hisim.components.fuel_meter import FuelMeter, FuelMeterConfig
from hisim.config import ComponentID
from hisim.dynamic_component import DynamicConnectionChannel
from hisim.rust_engine import trace
from hisim.simulationparameters import SimulationParameters
from tests.rust_twins import harness
from tests.rust_twins.harness import Step

pytestmark = pytest.mark.base

Meter = FuelMeter
Tag = lt.InandOutputType
MONITORED = DynamicConnectionChannel.MONITORED_ONLY_WEIGHT


@dataclasses.dataclass(frozen=True)
class Feed:
    """One output the meter reads: its source, its load type, the tags of its feed and its weight."""

    source: str
    output: str
    load_type: lt.LoadTypes = lt.LoadTypes.ANY
    tags: Tuple[Tag, ...] = (Tag.HEAT_CONSUMPTION,)
    weight: int = MONITORED


#: A boiler's two feeds, as the meter's default connection from a generic boiler grows them.
BOILER = (Feed("GenericBoiler", "EnergyDemandSh"), Feed("GenericBoiler", "EnergyDemandDhw"))
#: A district-heating source's two feeds, as the meter's default connection from it grows them.
DISTRICT = (Feed("DistrictHeating", "ThermalOutputShEnergy", lt.LoadTypes.HEATING),
            Feed("DistrictHeating", "ThermalOutputDhwEnergy", lt.LoadTypes.WARM_WATER))

#: The feeds of each wiring, in the order a setup creates them.
WIRINGS: Dict[str, Tuple[Feed, ...]] = {
    "boiler": BOILER,
    "district": DISTRICT,
    # Created in an order the summation order reverses: by weight, then source name, then source output.
    "out_of_order": (
        Feed("ZBoiler", "EnergyDemandSh"),
        Feed("ABoiler", "EnergyDemandSh"),
        Feed("ABoiler", "EnergyDemandDhw"),
        Feed("MBoiler", "EnergyDemandSh", weight=1),
        Feed("CBoiler", "EnergyDemandDhw", weight=2),
        Feed("BBoiler", "EnergyDemandDhw", weight=2),
    ),
    # A feed tagged for no channel of the meter: grown, but never counted.
    "foreign_feed": (*BOILER, Feed("PV", "ElectricityOutput", lt.LoadTypes.ELECTRICITY, (Tag.ELECTRICITY_PRODUCTION,))),
    "no_feed": (),
}

#: The fuel constants of each carrier, as the generator beside a meter contributes them (None for district heat).
FUELS: Dict[lt.LoadTypes, Tuple[Optional[float], Optional[float]]] = {
    lt.LoadTypes.OIL: (10.6, 850.0),
    lt.LoadTypes.PELLETS: (5.0, 650.0),
    lt.LoadTypes.WOOD_CHIPS: (4.0, 250.0),
    lt.LoadTypes.DISTRICTHEATING: (None, None),
}


def wire(meter: Meter, feeds: Tuple[Feed, ...]) -> None:
    """Feed the meter one input per output, as its default connections and an energy-system file grow them."""
    for feed in feeds:
        meter.add_component_input_and_connect(source_component_output=feed.output, source_object_name=feed.source,
                                              source_load_type=feed.load_type, source_unit=lt.Units.WATT_HOUR,
                                              source_tags=list(feed.tags), source_weight=feed.weight)


def meter_factory(wiring: str, fuel: lt.LoadTypes, seconds_per_timestep: int = 900) -> Callable[[], Meter]:
    """A factory of meters of one wiring, fuel and step length, a fresh one per call."""

    def make() -> Meter:
        heating_value, density = FUELS[fuel]
        config = FuelMeterConfig(component_id=ComponentID(name="FuelMeter"), fuel_loadtype=fuel,
                                 heating_value_of_fuel_in_kwh_per_liter=heating_value, fuel_density_in_kg_per_m3=density)
        meter = Meter(my_simulation_parameters=SimulationParameters.one_day_only(2021, seconds_per_timestep), config=config)
        wire(meter, WIRINGS[wiring])
        return meter

    return make


#: The configurations every case runs in: (factory, wiring).
CONFIGURATIONS: Dict[str, Tuple[Callable[[], Meter], str]] = {
    "oil_boiler_900s": (meter_factory("boiler", lt.LoadTypes.OIL), "boiler"),
    "pellets_boiler_60s": (meter_factory("boiler", lt.LoadTypes.PELLETS, 60), "boiler"),
    "wood_chips_boiler_3600s": (meter_factory("boiler", lt.LoadTypes.WOOD_CHIPS, 3600), "boiler"),
    "district_heating_900s": (meter_factory("district", lt.LoadTypes.DISTRICTHEATING), "district"),
    "district_heating_60s": (meter_factory("district", lt.LoadTypes.DISTRICTHEATING, 60), "district"),
    "oil_out_of_order_900s": (meter_factory("out_of_order", lt.LoadTypes.OIL), "out_of_order"),
    "oil_foreign_feed_900s": (meter_factory("foreign_feed", lt.LoadTypes.OIL), "foreign_feed"),
    "pellets_no_feed_900s": (meter_factory("no_feed", lt.LoadTypes.PELLETS), "no_feed"),
}


def input_feeds(configuration: str) -> Dict[str, Feed]:
    """The feed of each input, by input name."""
    make, wiring = CONFIGURATIONS[configuration]
    return {port.field_name: feed for port, feed in zip(make().inputs, WIRINGS[wiring])}


FEEDS = {name: input_feeds(name) for name in CONFIGURATIONS}


def same(configuration: str, implementation: str, steps: List[Step], unconnected: Tuple[str, ...] = ()) -> harness.SequenceResult:
    """:func:`harness.assert_same_as_python` on one configuration."""
    return harness.assert_same_as_python(CONFIGURATIONS[configuration][0], implementation, steps, unconnected=unconnected)


def input_value(rng: random.Random) -> float:
    """A plausible energy per step in Wh, with zeros and round values often."""
    return rng.choice([0.0, 0.0, 250.0, 1800.0, rng.uniform(0.0, 6000.0), rng.uniform(0.0, 1.0)])


def operating_point(rng: random.Random, configuration: str) -> Dict[str, float]:
    """The inputs of one step, every input given a value."""
    return {name: input_value(rng) for name in FEEDS[configuration]}


def sequence(seed: int, length: int, configuration: str) -> List[Step]:
    """A sequence of operating points with repeated passes and some forced steps; the same for a seed."""
    rng = random.Random(seed)
    steps = []
    point = operating_point(rng, configuration)
    for _ in range(length):
        if point and rng.random() < 0.7:  # most steps change only a few inputs, as in a run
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
@pytest.mark.parametrize("seed", range(3))
def test_operating_points_agree_with_python(implementation: str, configuration: str, seed: int) -> None:
    """Single steps at 20 operating points per seed, each from a fresh meter."""
    rng = random.Random(1000 * seed + 37)
    for _ in range(20):
        same(configuration, implementation, [Step(operating_point(rng, configuration))])


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("seed", range(3))
def test_sequences_agree_with_python(implementation: str, configuration: str, seed: int) -> None:
    """96-step sequences: the cumulative total carried from step to step, restored before every repeated pass."""
    same(configuration, implementation, sequence(seed, 96, configuration))


def test_a_feed_of_no_channel_is_not_counted(implementation: str) -> None:
    """The PV feed carries no heat-consumption tag: the meter grows its input but never reads it."""
    configuration = "oil_foreign_feed_900s"
    pv = next(name for name, feed in FEEDS[configuration].items() if feed.source == "PV")
    step = Step({name: (5000.0 if name == pv else 100.0) for name in FEEDS[configuration]})
    outputs = same(configuration, implementation, [step]).outputs[0]
    assert outputs[Meter.HeatConsumption] == 200.0


def test_non_finite_inputs_agree_with_python(implementation: str) -> None:
    """A NaN reading makes the totals NaN from then on; an infinity passes through the sums, and inf - inf is NaN."""
    configuration = "oil_out_of_order_900s"
    names = sorted(FEEDS[configuration])
    steps = sequence(9, 10, configuration)
    steps[2].inputs[names[0]] = math.inf
    steps[3].inputs[names[1]] = -math.inf
    steps[4].inputs[names[2]] = math.inf
    steps[4].inputs[names[3]] = -math.inf
    steps[6].inputs[names[4]] = math.nan
    same(configuration, implementation, steps)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_unconnected_inputs_agree_with_python(implementation: str, configuration: str) -> None:
    """A feed left without a source reads 0.0 and stays in its channel."""
    names = sorted(FEEDS[configuration])
    same(configuration, implementation, sequence(17, 24, configuration), unconnected=tuple(names[::2]))


def test_the_cumulative_total_adds_the_step_energies(implementation: str) -> None:
    """Over a sequence the cumulative consumption is the running sum of the steps' consumption (single passes, unforced)."""
    configuration = "district_heating_60s"
    steps = [dataclasses.replace(step, passes=1, force_convergence=False) for step in sequence(23, 40, configuration)]
    result = same(configuration, implementation, steps)
    total = 0.0
    for outputs in result.outputs:
        total += outputs[Meter.HeatConsumption]
        assert outputs[Meter.CumulativeConsumption] == total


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
    header names the fuel meter's twin, else ``tests/rust_twins/traces/fuel_meter/``."""
    directories = [Path(d) for d in os.environ.get("HISIM_TWIN_TRACES", "").split(os.pathsep) if d]
    paths = sorted(path for directory in directories or [Path(__file__).parent / "traces" / "fuel_meter"]
                   for path in directory.glob("*.jsonl.gz"))
    return [path for path in paths if next(trace.read(path)).get("handover", {}).get("twin") == "fuel_meter"]


TRACES = recorded_traces()


@pytest.mark.parametrize("path", TRACES, ids=[path.name for path in TRACES])
def test_recorded_traces_replay(implementation: str, path: Path) -> None:
    """Every call of a recorded run gives the recorded outputs: a whole component replays the run in order, as built."""
    result = harness.replay_recorded_trace(path, implementation)
    assert result.passed, f"{result.mismatching_calls} of {result.calls} calls disagree: {result.mismatches[:3]}"
