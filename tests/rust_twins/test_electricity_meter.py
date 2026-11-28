"""The component harness of the electricity meter: defined cases, run as Python, as the stand-in of its twin, and as its twin.

D9 of ``roadmap/rust_ideas/renovisor_rust_engine_spec.md``, as for the heat pump, the building and the energy manager.
Every case steps an electricity meter (``ElectricityMeter``) through a sequence of inputs and asserts that the
implementation gives Python's outputs bit for bit (:func:`harness.assert_same_as_python`); the ``python`` case makes
that trivial and exists for the assertions that hold for every implementation.

The meter's inputs are grown by the wiring, and the factor it reads each one with comes from the energy port of the
output that feeds it (-1 for a port published with the opposite sign of its role, the battery's
``DischargingPower``). So every configuration (:data:`CONFIGURATIONS`) feeds a meter as its default connections do,
one feed per electricity port with the port's role as its flow tag, and gives the harness the port of each feed's
source (``source_ports``): PV, a heat pump and a battery at 900 s and 60 s; the same with an electric car; consumption
only; a district meter that also sums its buildings' feeds; feeds from outputs that declare no port; and two wirings
the first step refuses (a loss port, a production port fed as consumption). For each: operating points, multi-step
sequences with repeated and forced passes, an exact balance of production and consumption, non-finite inputs,
unconnected inputs and generated sequences. Recorded traces (``tests/rust_twins/traces/electricity_meter/*.jsonl.gz``,
or the directories ``HISIM_TWIN_TRACES`` names) are replayed as well.
"""

import dataclasses
import math
import os
import random
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import pytest

from hisim import loadtypes as lt
from hisim.components.electricity_meter import ElectricityMeter, ElectricityMeterConfig
from hisim.config import ComponentID
from hisim.dynamic_component import DynamicConnectionChannel
from hisim.energy_port import EnergyPort
from hisim.rust_engine import standin, trace, twins
from hisim.simulationparameters import SimulationParameters
from tests.rust_twins import harness
from tests.rust_twins.harness import Step

pytestmark = pytest.mark.base

Meter = ElectricityMeter
Tag = lt.InandOutputType
Kind = lt.ComponentType
Role = lt.EnergyRole
Carrier = lt.EnergyBalanceCarrier

CONSUMES = EnergyPort(Role.CONSUMPTION, Carrier.ELECTRICITY)
PRODUCES = EnergyPort(Role.PRODUCTION, Carrier.ELECTRICITY)
#: Published with the opposite sign of its role, <= 0: the battery's discharging power.
PRODUCES_NEGATED = EnergyPort(Role.PRODUCTION, Carrier.ELECTRICITY, negated=True)


@dataclasses.dataclass(frozen=True)
class Feed:
    """One output the meter reads: its source, the port it declares (None for none), the tags of its feed."""

    source: str
    output: str
    port: Optional[EnergyPort]
    tags: Tuple = ()

    def feed_tags(self) -> List:
        """The tags the meter's default connection gives the feed: the output's component types and the flow tag."""
        if self.tags:
            return list(self.tags)
        role = self.port.role if self.port is not None else Role.CONSUMPTION
        return [Meter.FLOW_TAG_OF_ROLE[role]]


RESIDENTS = Feed("UTSPConnector", "ElectricityOutput", CONSUMES)
PV = Feed("PVSystem", "ElectricityOutput", PRODUCES, (Kind.PV, Tag.ELECTRICITY_PRODUCTION))
HEAT_PUMP = (Feed("HeatPumpHPLib", "ElectricalInputPowerSH", CONSUMES), Feed("HeatPumpHPLib", "ElectricalInputPowerDHW", CONSUMES),
             Feed("HeatPumpHPLib", "ElectricalInputPowerForCooling", CONSUMES))
HEAT_DISTRIBUTION = Feed("HeatDistributionSystem", "PumpElectricityInWatt", CONSUMES)
BATTERY = (Feed("Battery", "ChargingPower", CONSUMES), Feed("Battery", "DischargingPower", PRODUCES_NEGATED))
CAR = (Feed("CarBattery", "ChargingPower", CONSUMES), Feed("CarBattery", "DischargingPower", PRODUCES_NEGATED))

#: The feeds of each wiring, in the order a setup creates them.
WIRINGS: Dict[str, Tuple[Feed, ...]] = {
    "pv_heat_pump_battery": (RESIDENTS, PV, *HEAT_PUMP, HEAT_DISTRIBUTION, *BATTERY),
    "with_car": (RESIDENTS, PV, *HEAT_PUMP, HEAT_DISTRIBUTION, *BATTERY, *CAR),
    "consumption_only": (RESIDENTS, *HEAT_PUMP),
    "district": (
        Feed("PVSystemDistrict", "ElectricityOutput", PRODUCES, (Kind.PV, Tag.ELECTRICITY_PRODUCTION)),
        Feed("BUI1_EMS", "SurplusUnused", PRODUCES, (Kind.BUILDINGS, Tag.ELECTRICITY_PRODUCTION)),
        Feed("BUI2_EMS", "SurplusUnused", PRODUCES, (Kind.BUILDINGS, Tag.ELECTRICITY_PRODUCTION)),
        Feed("BUI1_EMS", "ConsumptionUncontrolled", CONSUMES, (Kind.BUILDINGS, Tag.ELECTRICITY_CONSUMPTION_UNCONTROLLED)),
        Feed("BUI2_EMS", "ConsumptionUncontrolled", CONSUMES, (Kind.BUILDINGS, Tag.ELECTRICITY_CONSUMPTION_UNCONTROLLED)),
        RESIDENTS, *BATTERY,
    ),
    "undeclared_ports": (Feed("OldPV", "ElectricityOutput", None, (Tag.ELECTRICITY_PRODUCTION,)),
                         Feed("OldDevice", "ElectricityOutput", None, (Tag.ELECTRICITY_CONSUMPTION_UNCONTROLLED,)), RESIDENTS, PV),
    "refused_loss_port": (RESIDENTS, PV, Feed("Battery", "LossInWatt", EnergyPort(Role.LOSS, Carrier.ELECTRICITY),
                                              (Tag.ELECTRICITY_CONSUMPTION_UNCONTROLLED,))),
    "refused_role": (RESIDENTS, Feed("PVSystem", "ElectricityOutput", PRODUCES, (Tag.ELECTRICITY_CONSUMPTION_UNCONTROLLED,))),
}


def wire(meter: Meter, feeds: Tuple[Feed, ...]) -> None:
    """Feed the meter as its default connections do: one input per output, at the monitored-only weight."""
    for feed in feeds:
        meter.add_component_input_and_connect(source_component_output=feed.output, source_object_name=feed.source,
                                              source_load_type=lt.LoadTypes.ELECTRICITY, source_unit=lt.Units.WATT,
                                              source_tags=feed.feed_tags(), source_weight=DynamicConnectionChannel.MONITORED_ONLY_WEIGHT)


def meter_factory(wiring: str, seconds_per_timestep: int = 900, building: Optional[str] = None) -> Callable[[], Meter]:
    """A factory of meters of one wiring, step length and building, a fresh one per call."""

    def make() -> Meter:
        config = ElectricityMeterConfig(component_id=ComponentID(name="ElectricityMeter", building=building))
        meter = Meter(my_simulation_parameters=SimulationParameters.one_day_only(2021, seconds_per_timestep), config=config)
        wire(meter, WIRINGS[wiring])
        return meter

    return make


#: The configurations every case runs in: (factory, wiring).
CONFIGURATIONS: Dict[str, Tuple[Callable[[], Meter], str]] = {
    "pv_heat_pump_battery_900s": (meter_factory("pv_heat_pump_battery"), "pv_heat_pump_battery"),
    "pv_heat_pump_battery_60s": (meter_factory("pv_heat_pump_battery", 60), "pv_heat_pump_battery"),
    "with_car_60s": (meter_factory("with_car", 60), "with_car"),
    "consumption_only_900s": (meter_factory("consumption_only"), "consumption_only"),
    "district_900s": (meter_factory("district", building=lt.DistrictNames.DISTRICT.value), "district"),
    "undeclared_ports_3600s": (meter_factory("undeclared_ports", 3600), "undeclared_ports"),
    "refused_loss_port_900s": (meter_factory("refused_loss_port"), "refused_loss_port"),
    "refused_role_900s": (meter_factory("refused_role"), "refused_role"),
}
REFUSED = {"refused_loss_port_900s", "refused_role_900s"}


def source_ports(configuration: str) -> Dict[str, Optional[EnergyPort]]:
    """The energy port of the output feeding each input, by input name."""
    make, wiring = CONFIGURATIONS[configuration]
    return {port.field_name: feed.port for port, feed in zip(make().inputs, WIRINGS[wiring])}


def input_feeds(configuration: str) -> Dict[str, Feed]:
    """The feed of each input, by input name."""
    make, wiring = CONFIGURATIONS[configuration]
    return {port.field_name: feed for port, feed in zip(make().inputs, WIRINGS[wiring])}


PORTS = {name: source_ports(name) for name in CONFIGURATIONS}
FEEDS = {name: input_feeds(name) for name in CONFIGURATIONS}


def same(configuration: str, implementation: str, steps: List[Step], unconnected: Tuple[str, ...] = ()) -> harness.SequenceResult:
    """:func:`harness.assert_same_as_python` with the configuration's source ports."""
    return harness.assert_same_as_python(CONFIGURATIONS[configuration][0], implementation, steps, unconnected=unconnected,
                                         source_ports=PORTS[configuration])


def input_value(rng: random.Random, feed: Feed) -> float:
    """A plausible value of one input in W, with zeros and round values often; a negated port gives <= 0."""
    if feed.port is not None and feed.port.negated:
        return rng.choice([0.0, 0.0, -1500.0, -rng.uniform(0.0, 5000.0)])
    if feed.output == "ChargingPower":
        return rng.choice([0.0, 0.0, 2000.0, rng.uniform(0.0, 11000.0)])
    if Tag.ELECTRICITY_PRODUCTION in feed.feed_tags():
        return rng.choice([0.0, 0.0, 1200.0, 6500.0, rng.uniform(0.0, 9000.0)])
    return rng.choice([0.0, 0.0, 350.0, 2400.0, rng.uniform(0.0, 4000.0)])


def operating_point(rng: random.Random, configuration: str) -> Dict[str, float]:
    """The inputs of one step, every input given a value."""
    return {name: input_value(rng, feed) for name, feed in FEEDS[configuration].items()}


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


@pytest.mark.parametrize("configuration", sorted(set(CONFIGURATIONS) - REFUSED))
@pytest.mark.parametrize("seed", range(3))
def test_operating_points_agree_with_python(implementation: str, configuration: str, seed: int) -> None:
    """Single steps at 20 operating points per seed, each from a fresh meter."""
    rng = random.Random(1000 * seed + 29)
    for _ in range(20):
        same(configuration, implementation, [Step(operating_point(rng, configuration))])


@pytest.mark.parametrize("configuration", sorted(set(CONFIGURATIONS) - REFUSED))
@pytest.mark.parametrize("seed", range(3))
def test_sequences_agree_with_python(implementation: str, configuration: str, seed: int) -> None:
    """96-step sequences: the cumulative totals carried from step to step, restored before every repeated pass."""
    same(configuration, implementation, sequence(seed, 96, configuration))


@pytest.mark.parametrize("configuration", sorted(REFUSED))
def test_a_refused_wiring_is_refused_at_every_step(implementation: str, configuration: str) -> None:
    """A loss port, or a production port fed as consumption: the first step raises a ValueError, for every implementation."""
    result = same(configuration, implementation, sequence(5, 4, configuration))
    assert result.raised == "ValueError" and not result.outputs


@pytest.mark.parametrize("configuration", sorted(set(CONFIGURATIONS) - REFUSED))
def test_the_grid_balance_closes(implementation: str, configuration: str) -> None:
    """Import and export are never both positive; export minus import is production minus consumption.

    Steps whose production equals their consumption exactly, and steps one bit apart, hit the zero branch and both
    edges of it.
    """
    rng = random.Random(3)
    steps = sequence(41, 30, configuration)
    feeds = FEEDS[configuration]
    for step in steps[::3]:
        produced = math.fsum(value * (-1.0 if feeds[name].port is not None and feeds[name].port.negated else 1.0)
                             for name, value in step.inputs.items() if Tag.ELECTRICITY_PRODUCTION in feeds[name].feed_tags())
        consumers = [name for name in step.inputs if Tag.ELECTRICITY_CONSUMPTION_UNCONTROLLED in feeds[name].feed_tags()]
        if consumers and produced > 0:
            for name in consumers:
                step.inputs[name] = 0.0
            step.inputs[consumers[0]] = rng.choice([produced, math.nextafter(produced, 0.0), math.nextafter(produced, math.inf)])
    result = same(configuration, implementation, steps)
    for outputs in result.outputs:
        to_grid, from_grid = outputs[Meter.ElectricityToGridInWatt], outputs[Meter.ElectricityFromGridInWatt]
        assert to_grid == 0.0 or from_grid == 0.0
        assert to_grid - from_grid == pytest.approx(outputs[Meter.ElectricityProductionInWatt] - outputs[Meter.ElectricityConsumptionInWatt])
        assert outputs[Meter.ElectricityToGrid] == 0.0 or outputs[Meter.ElectricityFromGrid] == 0.0


def test_non_finite_inputs_agree_with_python(implementation: str) -> None:
    """A NaN reading makes the totals NaN and the grid exchange zero; an infinity passes through the sums."""
    configuration = "pv_heat_pump_battery_900s"
    names = sorted(FEEDS[configuration])
    steps = sequence(9, 8, configuration)
    steps[2].inputs[names[0]] = math.nan
    steps[4].inputs[names[1]] = math.inf
    steps[5].inputs[names[2]] = -math.inf
    same(configuration, implementation, steps)


@pytest.mark.parametrize("values, raised", [((math.inf, -math.inf), "ValueError"), ((1.7e308, 1.7e308), "OverflowError")],
                         ids=["inf_minus_inf", "intermediate_overflow"])
def test_a_sum_fsum_refuses_is_refused(implementation: str, values: Tuple[float, float], raised: str) -> None:
    """``math.fsum`` refuses ``inf + -inf`` (ValueError) and an intermediate overflow (OverflowError); so does the twin."""
    configuration = "undeclared_ports_3600s"
    producers = [name for name, feed in FEEDS[configuration].items() if Tag.ELECTRICITY_PRODUCTION in feed.feed_tags()]
    steps = sequence(13, 4, configuration)
    steps[1].inputs[producers[0]], steps[1].inputs[producers[1]] = values
    result = same(configuration, implementation, steps)
    assert result.raised == raised and len(result.outputs) == 1


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_unconnected_inputs_agree_with_python(implementation: str, configuration: str) -> None:
    """A feed left without a source reads 0.0 and, its port unknown, is read with the factor 1."""
    names = sorted(FEEDS[configuration])
    unconnected = tuple(names[::2])
    same(configuration, implementation, sequence(17, 24, configuration), unconnected=unconnected)


def test_the_cumulative_totals_add_the_step_energies(implementation: str) -> None:
    """Over a sequence the cumulative consumption is the sum of the steps' consumption in Wh (single passes, unforced)."""
    configuration = "pv_heat_pump_battery_60s"
    steps = [dataclasses.replace(step, passes=1, force_convergence=False) for step in sequence(23, 40, configuration)]
    result = same(configuration, implementation, steps)
    total = 0.0
    for outputs in result.outputs:
        total += outputs[Meter.ElectricityConsumption]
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
    header names the meter's twin, else ``tests/rust_twins/traces/electricity_meter/``."""
    directories = [Path(d) for d in os.environ.get("HISIM_TWIN_TRACES", "").split(os.pathsep) if d]
    paths = sorted(path for directory in directories or [Path(__file__).parent / "traces" / "electricity_meter"]
                   for path in directory.glob("*.jsonl.gz"))
    return [path for path in paths if next(trace.read(path)).get("handover", {}).get("twin") == "electricity_meter"]


TRACES = recorded_traces()


@pytest.mark.parametrize("path", TRACES, ids=[path.name for path in TRACES])
def test_recorded_traces_replay(implementation: str, path: Path) -> None:
    """Every call of a recorded run, replayed from its recorded state, gives the recorded outputs and next state."""
    header = next(trace.read(path))
    if implementation == "python":
        target: trace.ReplayTarget = trace.PythonReplayTarget(standin.component_from_handover(header["handover"]))
    else:
        module = standin if implementation == "standin" else pytest.importorskip(twins.TWINS["electricity_meter"].module)
        target = twins.TwinReplayTarget(module, header)
    tolerances = (harness.REL_TOL, harness.ABS_TOL) if implementation == "rust" else (0.0, 0.0)
    result = trace.replay(path, target, *tolerances)
    assert result.passed, f"{result.mismatching_calls} of {result.calls} calls disagree: {result.mismatches[:3]}"
