"""The component harness of the gas meter: defined cases, run as Python, as the stand-in of its twin, and as its twin.

D9 of ``roadmap/rust_ideas/renovisor_rust_engine_spec.md``, as for the electricity meter. Every case steps a gas meter
(``GasMeter``, ``hisim/components/gas_meter.py``) through a sequence of inputs and asserts that the implementation gives
Python's outputs bit for bit (:func:`harness.assert_same_as_python`); the ``python`` case makes that trivial and exists
for the assertions that hold for every implementation.

The meter's inputs are grown by the wiring, and its first step sorts them into four channels by their tags: gas burned
and gas produced, each as an energy per step in Wh or as a mass flow in kg/s, which the meter converts by its gas's
lower heating value. Each channel is summed in the shared participant order (weight, source component, source output),
so a sum's bits depend on that order. The configurations (:data:`CONFIGURATIONS`) feed a meter as the setups do: a
natural-gas and a hydrogen boiler at 900 s and 60 s; hydrogen with a CHP's and an electrolyzer's mass flows and a
producer in Wh; natural gas burned by a CHP at 3600 s; feeds whose creation order, weights and source names disagree
with the summation order; a meter with no feed; and two wirings the first step refuses (a mass flow without the
``MASS_FLOW`` tag, an energy in Wh with it). For each: operating points, multi-step sequences with repeated and forced
passes, an exact balance of production and consumption, non-finite inputs, unconnected inputs and generated sequences.
Recorded traces (``tests/rust_twins/traces/gas_meter/*.jsonl.gz``, or the directories ``HISIM_TWIN_TRACES`` names) are
replayed as well.
"""

import dataclasses
import math
import os
import random
from pathlib import Path
from typing import Callable, Dict, List, Tuple

import pytest

from hisim import loadtypes as lt
from hisim.components.gas_meter import GasMeter, GasMeterConfig
from hisim.config import SizingContext
from hisim.dynamic_component import DynamicConnectionChannel
from hisim.rust_engine import trace
from hisim.simulationparameters import SimulationParameters
from tests.rust_twins import harness
from tests.rust_twins.harness import Step

pytestmark = pytest.mark.base

Meter = GasMeter
Tag = lt.InandOutputType
MONITORED = DynamicConnectionChannel.MONITORED_ONLY_WEIGHT
WATT_HOUR = lt.Units.WATT_HOUR
KG_PER_SEC = lt.Units.KG_PER_SEC


@dataclasses.dataclass(frozen=True)
class Feed:
    """One output the meter reads: its source, its unit, the tags of its feed and its weight."""

    source: str
    output: str
    unit: lt.Units
    tags: Tuple[Tag, ...]
    weight: int = MONITORED

    @property
    def produces(self) -> bool:
        """Whether the feed is gas a participant makes."""
        return Tag.GAS_PRODUCTION in self.tags


BURNED = (Tag.GAS_CONSUMPTION_UNCONTROLLED,)
BURNED_MASS = (Tag.GAS_CONSUMPTION_UNCONTROLLED, Tag.MASS_FLOW)
MADE = (Tag.GAS_PRODUCTION,)
MADE_MASS = (Tag.GAS_PRODUCTION, Tag.MASS_FLOW)

#: A boiler's two feeds, as the meter's default connection from a generic gas heater grows them.
BOILER = (Feed("GenericBoiler", "EnergyDemandSh", WATT_HOUR, BURNED), Feed("GenericBoiler", "EnergyDemandDhw", WATT_HOUR, BURNED))

#: The feeds of each wiring, in the order a setup creates them.
WIRINGS: Dict[str, Tuple[Feed, ...]] = {
    "boiler": BOILER,
    "hydrogen_mass_flows": (
        *BOILER,
        Feed("CHP", "GasDemandReal", KG_PER_SEC, BURNED_MASS),
        Feed("Electrolyzer", "CurrentHydrogenFlowRate", KG_PER_SEC, MADE_MASS),
        Feed("HydrogenStorage", "HydrogenReleasedInWattHour", WATT_HOUR, MADE),
    ),
    "chp": (Feed("CHP", "GasDemandReal", KG_PER_SEC, BURNED_MASS), Feed("CHP2", "GasDemandReal", KG_PER_SEC, BURNED_MASS), *BOILER),
    # Created in an order the summation order reverses: by weight, then source name, then source output.
    "out_of_order": (
        Feed("ZBoiler", "EnergyDemandSh", WATT_HOUR, BURNED),
        Feed("ABoiler", "EnergyDemandSh", WATT_HOUR, BURNED),
        Feed("ABoiler", "EnergyDemandDhw", WATT_HOUR, BURNED),
        Feed("MBoiler", "EnergyDemandSh", WATT_HOUR, BURNED, weight=1),
        Feed("ZElectrolyzer", "CurrentHydrogenFlowRate", KG_PER_SEC, MADE_MASS),
        Feed("AElectrolyzer", "CurrentHydrogenFlowRate", KG_PER_SEC, MADE_MASS, weight=2),
        Feed("ZCHP", "GasDemandReal", KG_PER_SEC, BURNED_MASS, weight=3),
        Feed("ACHP", "GasDemandReal", KG_PER_SEC, BURNED_MASS, weight=3),
    ),
    "no_feed": (),
    "refused_mass_flow_without_tag": (*BOILER, Feed("CHP", "GasDemandReal", KG_PER_SEC, BURNED)),
    "refused_energy_as_mass_flow": (Feed("Producer", "GasInWattHour", WATT_HOUR, MADE_MASS), *BOILER),
}


def wire(meter: Meter, feeds: Tuple[Feed, ...], load_type: lt.LoadTypes) -> None:
    """Feed the meter one input per output, as its default connections and an energy-system file grow them."""
    for feed in feeds:
        meter.add_component_input_and_connect(source_component_output=feed.output, source_object_name=feed.source,
                                              source_load_type=load_type, source_unit=feed.unit, source_tags=list(feed.tags),
                                              source_weight=feed.weight)


def meter_factory(wiring: str, gas: lt.LoadTypes = lt.LoadTypes.GAS, seconds_per_timestep: int = 900) -> Callable[[], Meter]:
    """A factory of meters of one wiring, gas and step length, a fresh one per call."""

    def make() -> Meter:
        config = GasMeterConfig.preset_standard("GasMeter").resolve(SizingContext(energy_carrier=gas))
        meter = Meter(my_simulation_parameters=SimulationParameters.one_day_only(2021, seconds_per_timestep), config=config)
        wire(meter, WIRINGS[wiring], gas)
        return meter

    return make


HYDROGEN = lt.LoadTypes.GREEN_HYDROGEN

#: The configurations every case runs in: (factory, wiring).
CONFIGURATIONS: Dict[str, Tuple[Callable[[], Meter], str]] = {
    "gas_boiler_900s": (meter_factory("boiler"), "boiler"),
    "gas_boiler_60s": (meter_factory("boiler", seconds_per_timestep=60), "boiler"),
    "hydrogen_boiler_900s": (meter_factory("boiler", HYDROGEN), "boiler"),
    "hydrogen_mass_flows_900s": (meter_factory("hydrogen_mass_flows", HYDROGEN), "hydrogen_mass_flows"),
    "hydrogen_mass_flows_60s": (meter_factory("hydrogen_mass_flows", HYDROGEN, 60), "hydrogen_mass_flows"),
    "gas_chp_3600s": (meter_factory("chp", seconds_per_timestep=3600), "chp"),
    "hydrogen_out_of_order_900s": (meter_factory("out_of_order", HYDROGEN), "out_of_order"),
    "gas_no_feed_900s": (meter_factory("no_feed"), "no_feed"),
    "refused_mass_flow_without_tag_900s": (meter_factory("refused_mass_flow_without_tag"), "refused_mass_flow_without_tag"),
    "refused_energy_as_mass_flow_900s": (meter_factory("refused_energy_as_mass_flow", HYDROGEN), "refused_energy_as_mass_flow"),
}
REFUSED = {"refused_mass_flow_without_tag_900s", "refused_energy_as_mass_flow_900s"}
ACCEPTED = sorted(set(CONFIGURATIONS) - REFUSED)


def input_feeds(configuration: str) -> Dict[str, Feed]:
    """The feed of each input, by input name."""
    make, wiring = CONFIGURATIONS[configuration]
    return {port.field_name: feed for port, feed in zip(make().inputs, WIRINGS[wiring])}


FEEDS = {name: input_feeds(name) for name in CONFIGURATIONS}


def same(configuration: str, implementation: str, steps: List[Step], unconnected: Tuple[str, ...] = ()) -> harness.SequenceResult:
    """:func:`harness.assert_same_as_python` on one configuration."""
    return harness.assert_same_as_python(CONFIGURATIONS[configuration][0], implementation, steps, unconnected=unconnected)


def input_value(rng: random.Random, feed: Feed) -> float:
    """A plausible value of one input: an energy per step in Wh or a mass flow in kg/s, with zeros and round values."""
    if feed.unit == KG_PER_SEC:
        return rng.choice([0.0, 0.0, 0.0005, 1e-4, rng.uniform(0.0, 0.003)])
    return rng.choice([0.0, 0.0, 250.0, 1800.0, rng.uniform(0.0, 6000.0)])


def operating_point(rng: random.Random, configuration: str) -> Dict[str, float]:
    """The inputs of one step, every input given a value."""
    return {name: input_value(rng, feed) for name, feed in FEEDS[configuration].items()}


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


@pytest.mark.parametrize("configuration", ACCEPTED)
@pytest.mark.parametrize("seed", range(3))
def test_operating_points_agree_with_python(implementation: str, configuration: str, seed: int) -> None:
    """Single steps at 20 operating points per seed, each from a fresh meter."""
    rng = random.Random(1000 * seed + 31)
    for _ in range(20):
        same(configuration, implementation, [Step(operating_point(rng, configuration))])


@pytest.mark.parametrize("configuration", ACCEPTED)
@pytest.mark.parametrize("seed", range(3))
def test_sequences_agree_with_python(implementation: str, configuration: str, seed: int) -> None:
    """96-step sequences: the cumulative totals carried from step to step, restored before every repeated pass."""
    same(configuration, implementation, sequence(seed, 96, configuration))


@pytest.mark.parametrize("configuration", sorted(REFUSED))
def test_a_refused_wiring_is_refused_at_the_first_step(implementation: str, configuration: str) -> None:
    """An input whose unit is not its channel's: the first step raises a ValueError, for every implementation."""
    result = same(configuration, implementation, sequence(5, 4, configuration))
    assert result.raised == "ValueError" and not result.outputs


@pytest.mark.parametrize("configuration", ACCEPTED)
def test_the_grid_balance_closes(implementation: str, configuration: str) -> None:
    """Gas from and to the grid are never both positive, and their difference is consumption minus production.

    Steps whose production equals their consumption exactly, and steps one bit apart, hit the zero branch and both
    edges of it.
    """
    rng = random.Random(3)
    steps = sequence(43, 30, configuration)
    feeds = FEEDS[configuration]
    in_wh = [name for name, feed in feeds.items() if feed.unit == WATT_HOUR]
    makers = [name for name in in_wh if feeds[name].produces]
    burners = [name for name in in_wh if not feeds[name].produces]
    for step in steps[::3]:
        for name, feed in feeds.items():
            if feed.unit == KG_PER_SEC:
                step.inputs[name] = 0.0
        if makers and burners:
            for name in makers[1:] + burners[1:]:
                step.inputs[name] = 0.0
            made = step.inputs[makers[0]]
            step.inputs[burners[0]] = rng.choice([made, math.nextafter(made, 0.0), math.nextafter(made, math.inf)])
    result = same(configuration, implementation, steps)
    for outputs in result.outputs:
        from_grid, to_grid = outputs[Meter.GasFromGrid], outputs[Meter.GasToGridInWattHour]
        assert from_grid == 0.0 or to_grid == 0.0
        assert from_grid - to_grid == pytest.approx(outputs[Meter.GasConsumption] - outputs[Meter.GasProduction])
        assert outputs[Meter.GasAvailable] == outputs[Meter.GasProduction] - outputs[Meter.GasConsumption]


def test_a_mass_flow_is_counted_by_the_lower_heating_value(implementation: str) -> None:
    """1 g/s of hydrogen over 900 s is 0.9 kg, counted as 29,989 Wh; the Wh feeds are summed as they are."""
    configuration = "hydrogen_mass_flows_900s"
    names = {feed.output: name for name, feed in FEEDS[configuration].items()}
    step = Step({names["GasDemandReal"]: 0.001, names["EnergyDemandSh"]: 100.0, names["EnergyDemandDhw"]: 20.0})
    outputs = same(configuration, implementation, [step]).outputs[0]
    assert outputs[Meter.GasConsumption] == pytest.approx(120.0 + 29989.431527422406, rel=1e-12)
    assert outputs[Meter.GasProduction] == 0.0


def test_non_finite_inputs_agree_with_python(implementation: str) -> None:
    """A NaN reading makes the totals NaN and the grid exchange zero; an infinity passes through the sums."""
    configuration = "hydrogen_mass_flows_900s"
    names = sorted(FEEDS[configuration])
    steps = sequence(9, 10, configuration)
    steps[2].inputs[names[0]] = math.nan
    steps[4].inputs[names[1]] = math.inf
    steps[5].inputs[names[2]] = -math.inf
    steps[7].inputs[names[3]] = math.inf
    steps[7].inputs[names[4]] = math.inf
    same(configuration, implementation, steps)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_unconnected_inputs_agree_with_python(implementation: str, configuration: str) -> None:
    """A feed left without a source reads 0.0 and stays in its channel."""
    names = sorted(FEEDS[configuration])
    same(configuration, implementation, sequence(17, 24, configuration), unconnected=tuple(names[::2]))


def test_the_cumulative_totals_add_the_step_energies(implementation: str) -> None:
    """Over a sequence the cumulative totals are the running sums of the steps' totals (single passes, unforced)."""
    configuration = "hydrogen_mass_flows_60s"
    steps = [dataclasses.replace(step, passes=1, force_convergence=False) for step in sequence(23, 40, configuration)]
    result = same(configuration, implementation, steps)
    consumed, produced = 0.0, 0.0
    for outputs in result.outputs:
        consumed += outputs[Meter.GasConsumption]
        produced += outputs[Meter.GasProduction]
        assert outputs[Meter.CumulativeConsumption] == consumed
        assert outputs[Meter.CumulativeProduction] == produced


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
    header names the gas meter's twin, else ``tests/rust_twins/traces/gas_meter/``."""
    directories = [Path(d) for d in os.environ.get("HISIM_TWIN_TRACES", "").split(os.pathsep) if d]
    paths = sorted(path for directory in directories or [Path(__file__).parent / "traces" / "gas_meter"]
                   for path in directory.glob("*.jsonl.gz"))
    return [path for path in paths if next(trace.read(path)).get("handover", {}).get("twin") == "gas_meter"]


TRACES = recorded_traces()


@pytest.mark.parametrize("path", TRACES, ids=[path.name for path in TRACES])
def test_recorded_traces_replay(implementation: str, path: Path) -> None:
    """Every call of a recorded run gives the recorded outputs: a whole component replays the run in order, as built."""
    result = harness.replay_recorded_trace(path, implementation)
    assert result.passed, f"{result.mismatching_calls} of {result.calls} calls disagree: {result.mismatches[:3]}"
