"""The component harness of the heat distribution system, run as Python, as its twin's stand-in and as its twin.

D9 of ``roadmap/rust_ideas/renovisor_rust_engine_spec.md``, as for the other twins. Every case steps a
``HeatDistribution`` (``hisim/components/heat_distribution_system.py``) through a sequence of inputs and asserts that the
implementation gives Python's outputs bit for bit (:func:`harness.assert_same_as_python`); the ``python`` case makes
that trivial and exists for the assertions on the published values, which hold for every implementation.

The step exchanges heat between the circuit's water and the rooms: with its own design flow behind a buffer
(``PARALLEL``) or without one (``NO_STORAGE_MASS_FLOW_FIX``), with the flow its heat generator pumps (``SERIES``,
``NO_STORAGE_MASS_FLOW_FROM_HEAT_GENERATOR``), by free convection from its last state while no water moves (numpy's
``exp``), heating or cooling, with the requested part-load ratio behind a buffer, and publishing either this step's
values (behind a buffer) or the last step's state. The cases cover the configurations (:data:`CONFIGURATIONS`: the four
positions, cooling enabled or not, three floor areas, 60 s, 900 s and 3600 s): operating points, sequences carrying the
state from step to step with repeated and forced passes, a flow of zero of either sign, a negative and a subnormal flow,
the requested ratio unwired, extreme and non-finite inputs, and the five refusals (cooling commanded while it is not
enabled, an unknown valve state, a NaN demand, a requested ratio outside [0, 1] or NaN). Recorded traces
(``tests/rust_twins/traces/heat_distribution/``, or the directories ``HISIM_TWIN_TRACES`` names) are replayed as well.
"""

import dataclasses
import math
import os
import random
from pathlib import Path
from typing import Callable, Dict, List

import pytest

from hisim.components.heat_distribution_system import (
    HeatDistribution as Hds,
    HeatDistributionConfig,
    PositionHotWaterStorageInSystemSetup as Position,
)
from hisim.components.heating_curve import HeatDistributionSystemType
from hisim.config import SizingContext
from hisim.rust_engine import standin, trace, twins
from hisim.simulationparameters import SimulationParameters
from tests.rust_twins import harness
from tests.rust_twins.harness import Step

pytestmark = pytest.mark.base

TWIN = "heat_distribution"

#: The positions where the circuit pumps its own design flow; the others read their heat generator's.
PUMPING = (Position.PARALLEL, Position.NO_STORAGE_MASS_FLOW_FIX)


def hds_factory(*, position: Position = Position.PARALLEL, seconds_per_timestep: int = 900, flow_in_kg_per_second: float = 0.35,
                floor_area_in_m2: float = 150.0, cooling_enabled: bool = False) -> Callable[[], Hds]:
    """A factory of heat distribution systems of one configuration, a fresh one per call."""

    def make() -> Hds:
        config = dataclasses.replace(
            HeatDistributionConfig.preset_building_derived("HeatDistributionSystem"),
            heating_system=HeatDistributionSystemType.FLOORHEATING,
            water_mass_flow_rate_in_kg_per_second=flow_in_kg_per_second,
            absolute_conditioned_floor_area_in_m2=floor_area_in_m2,
            cooling_enabled=cooling_enabled,
            position_hot_water_storage_in_system=position,
            pumps_the_distribution_loop=position in PUMPING,
        ).resolve(SizingContext())
        system: Hds = Hds(config, SimulationParameters.one_day_only(2021, seconds_per_timestep))
        return system

    return make


#: The configurations every case runs in.
CONFIGURATIONS: Dict[str, Callable[[], Hds]] = {
    "parallel_900s": hds_factory(),
    "parallel_60s": hds_factory(seconds_per_timestep=60, flow_in_kg_per_second=0.21),
    "parallel_cooling_900s": hds_factory(cooling_enabled=True, floor_area_in_m2=92.5),
    "fixed_flow_900s": hds_factory(position=Position.NO_STORAGE_MASS_FLOW_FIX, cooling_enabled=True),
    "fixed_flow_large_60s": hds_factory(position=Position.NO_STORAGE_MASS_FLOW_FIX, seconds_per_timestep=60, floor_area_in_m2=400.0,
                                        flow_in_kg_per_second=0.8),
    "generator_flow_900s": hds_factory(position=Position.NO_STORAGE_MASS_FLOW_FROM_HEAT_GENERATOR, cooling_enabled=True),
    "generator_flow_small_60s": hds_factory(position=Position.NO_STORAGE_MASS_FLOW_FROM_HEAT_GENERATOR, seconds_per_timestep=60,
                                            floor_area_in_m2=40.0),
    "series_3600s": hds_factory(position=Position.SERIES, seconds_per_timestep=3600, cooling_enabled=True),
}


def cooling(configuration: str) -> bool:
    """Whether a configuration enables cooling."""
    return bool(CONFIGURATIONS[configuration]().cooling_enabled)


def operating_point(rng: random.Random, configuration: str) -> Dict[str, float]:
    """The inputs of one step: the valve, the building's demand and room, the supply, the generator's flow, the ratio."""
    valves = [1.0, 1.0, 0.0] + ([-1.0] if cooling(configuration) else [])
    return {
        Hds.State: rng.choice(valves),
        Hds.TheoreticalThermalBuildingDemand: rng.choice([0.0, 3000.0, -1500.0, rng.uniform(-4000.0, 9000.0)]),
        Hds.ResidenceTemperatureIndoorAir: rng.choice([20.0, rng.uniform(14.0, 28.0)]),
        Hds.WaterTemperatureInput: rng.choice([35.0, 21.0, 16.0, rng.uniform(8.0, 65.0)]),
        Hds.WaterMassFlowInput: rng.choice([0.0, 0.0, 0.3, rng.uniform(0.0, 0.7)]),
        Hds.RequestedPartLoadRatio: rng.choice([1.0, 1.0, 0.0, rng.uniform(0.0, 1.0)]),
    }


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
    """Single steps at 25 operating points per seed, each from a fresh system at its initial 21 °C."""
    rng = random.Random(1000 * seed + 17)
    for _ in range(25):
        harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, [Step(operating_point(rng, configuration))])


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("seed", range(4))
def test_sequences_agree_with_python(implementation: str, configuration: str, seed: int) -> None:
    """96-step sequences: the circuit's state carried from step to step, free convection decaying it while no water
    moves, and, without a buffer, the outputs one step behind."""
    result = harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, sequence(seed, 96, configuration))
    assert result.raised is None
    for outputs in result.outputs:
        power = outputs[Hds.ThermalPowerDelivered]
        assert outputs[Hds.HeatDeliveredInWatt] == max(0.0, power)
        assert outputs[Hds.HeatDrawnForCoolingInWatt] == max(0.0, -power)
        assert 0.0 <= outputs[Hds.ActualPartLoadRatio] <= 1.0


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("flow", [0.0, -0.0, -0.2, 5e-324, 1e-300, 50.0])
def test_unusual_flows_agree_with_python(implementation: str, configuration: str, flow: float) -> None:
    """A generator's flow of zero of either sign (free convection), negative, subnormal, tiny or huge, at each valve
    state: a pumping circuit does not read it, the others run on it."""
    rng = random.Random(5)
    steps = []
    for valve in [1.0, 0.0, 1.0, 0.0, 0.0] + ([-1.0, -1.0] if cooling(configuration) else []):
        point = operating_point(rng, configuration)
        point.update({Hds.State: valve, Hds.WaterMassFlowInput: flow})
        steps.append(Step(point, passes=2))
    harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, steps)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_branch_points_agree_with_python(implementation: str, configuration: str) -> None:
    """The edges of the heat exchange: a supply at, above and below the room, a demand of zero of either sign, a return
    clamped at the room, while heating and, where enabled, cooling."""
    steps = []
    for valve in [1.0] + ([-1.0] if cooling(configuration) else []):
        for demand in [0.0, -0.0, 2500.0, -2500.0, 1e6, -1e6, 5e-324]:
            for supply in [20.0, 19.999999999999996, 20.000000000000004, 45.0, 12.0]:
                steps.append(Step({Hds.State: valve, Hds.TheoreticalThermalBuildingDemand: demand, Hds.ResidenceTemperatureIndoorAir: 20.0,
                                   Hds.WaterTemperatureInput: supply, Hds.WaterMassFlowInput: 0.3, Hds.RequestedPartLoadRatio: 0.75}))
    harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, steps)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("value", [math.inf, -math.inf, math.nan, 1.7e308, -1.7e308])
@pytest.mark.parametrize("name", [Hds.ResidenceTemperatureIndoorAir, Hds.WaterTemperatureInput])
def test_extreme_temperatures_agree_with_python(implementation: str, configuration: str, value: float, name: str) -> None:
    """A non-finite or huge room or supply temperature is carried as Python carries it, through the state too."""
    rng = random.Random(11)
    steps = []
    for index in range(8):
        point = operating_point(rng, configuration)
        if index in (2, 3):
            point[name] = value
        steps.append(Step(point))
    harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, steps)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("value", [math.inf, -math.inf, 1.7e308])
def test_extreme_demands_agree_with_python(implementation: str, configuration: str, value: float) -> None:
    """An infinite or huge demand is carried as Python carries it."""
    steps = [Step({Hds.State: 1.0, Hds.TheoreticalThermalBuildingDemand: value, Hds.ResidenceTemperatureIndoorAir: 20.0,
                   Hds.WaterTemperatureInput: 40.0, Hds.WaterMassFlowInput: 0.3, Hds.RequestedPartLoadRatio: 1.0})] * 3
    harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, steps)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_an_unwired_requested_ratio_requests_the_whole_step(implementation: str, configuration: str) -> None:
    """The requested ratio unwired, which a valid system does not do: it reads as 1, the whole step."""
    harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, sequence(3, 24, configuration),
                                  unconnected=(Hds.RequestedPartLoadRatio,))


@pytest.mark.parametrize("configuration", [name for name in sorted(CONFIGURATIONS) if CONFIGURATIONS[name]().pumps_its_design_flow])
def test_a_pumping_circuit_does_not_read_the_generators_flow(implementation: str, configuration: str) -> None:
    """Where the circuit pumps its own design flow, the generator's flow is an optional input it does not read."""
    harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, sequence(4, 24, configuration),
                                  unconnected=(Hds.WaterMassFlowInput,))


@pytest.mark.parametrize("position", [Position.NO_STORAGE_MASS_FLOW_FROM_HEAT_GENERATOR, Position.SERIES])
def test_free_convection_with_no_floor_area_agrees_with_python(implementation: str, position: Position) -> None:
    """A floor area of 0, which the configuration does not refuse: free convection divides the screed's resistance by a
    pipe surface of 0, ``np.pi * diameter * length``; ``np.pi`` is a plain Python float, so the surface is one and the
    division raises ``ZeroDivisionError`` at the first step without flow, not numpy's infinity."""
    make = hds_factory(position=position, floor_area_in_m2=0.0, cooling_enabled=True)
    rng = random.Random(13)
    steps = []
    for index in range(12):
        point = operating_point(rng, "generator_flow_900s")
        point[Hds.WaterMassFlowInput] = 0.0 if index % 3 else 0.3
        steps.append(Step(point))
    result = harness.assert_same_as_python(make, implementation, steps)
    assert result.raised == "ZeroDivisionError"


#: Refusals by name: the inputs of the refused step over an ordinary one, and whether it needs a configuration without
#: cooling. Each follows two ordinary steps.
REFUSALS = {
    "cooling_while_disabled": ({Hds.State: -1.0}, True),
    "unknown_valve_state": ({Hds.State: 0.5, Hds.WaterMassFlowInput: 0.3}, False),
    "nan_valve_state": ({Hds.State: math.nan, Hds.WaterMassFlowInput: 0.3}, False),
    "nan_demand": ({Hds.State: 1.0, Hds.TheoreticalThermalBuildingDemand: math.nan, Hds.WaterMassFlowInput: 0.3}, False),
    "ratio_above_one": ({Hds.State: 1.0, Hds.RequestedPartLoadRatio: 1.2, Hds.WaterMassFlowInput: 0.3}, False),
    "ratio_below_zero": ({Hds.State: 1.0, Hds.RequestedPartLoadRatio: -1e-12, Hds.WaterMassFlowInput: 0.3}, False),
    "nan_ratio": ({Hds.State: 1.0, Hds.RequestedPartLoadRatio: math.nan, Hds.WaterMassFlowInput: 0.3}, False),
}


#: Every configuration with every refusal it can reach: cooling while it is not enabled needs a configuration without
#: cooling. A gate refuses a skipped case, so the pairs are listed rather than skipped.
REFUSAL_CASES = [(configuration, refusal) for configuration in sorted(CONFIGURATIONS) for refusal in sorted(REFUSALS)
                 if not (REFUSALS[refusal][1] and cooling(configuration))]


@pytest.mark.parametrize("configuration,refusal", REFUSAL_CASES)
def test_refusals_agree_with_python(implementation: str, configuration: str, refusal: str) -> None:
    """Each refusal where its configuration reaches it: the same exception class as Python, or none where Python has
    none (a ratio is read only behind a buffer, a valve state is not tested while no water moves)."""
    inputs, _ = REFUSALS[refusal]
    point = {Hds.State: 1.0, Hds.TheoreticalThermalBuildingDemand: 2000.0, Hds.ResidenceTemperatureIndoorAir: 20.0,
             Hds.WaterTemperatureInput: 40.0, Hds.WaterMassFlowInput: 0.3, Hds.RequestedPartLoadRatio: 1.0}
    steps = [Step(dict(point)), Step(dict(point), passes=2), Step({**point, **inputs})]
    harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, steps)


def recorded_traces() -> List[Path]:
    """The traces to replay: those in ``HISIM_TWIN_TRACES`` (directories, separated by the path separator) whose
    header names this twin, else ``tests/rust_twins/traces/heat_distribution/``."""
    directories = [Path(d) for d in os.environ.get("HISIM_TWIN_TRACES", "").split(os.pathsep) if d]
    paths = sorted(path for directory in directories or [Path(__file__).parent / "traces" / TWIN] for path in directory.glob("*.jsonl.gz"))
    return [path for path in paths if next(trace.read(path)).get("handover", {}).get("twin") == TWIN]


TRACES = recorded_traces()


@pytest.mark.parametrize("path", TRACES, ids=[path.name for path in TRACES])
def test_recorded_traces_replay(implementation: str, path: Path) -> None:
    """Every call of a recorded run, replayed from its recorded state, gives the recorded outputs."""
    header = next(trace.read(path))
    if implementation == "python":
        target: trace.ReplayTarget = trace.PythonReplayTarget(standin.component_from_handover(header["handover"]))
    else:
        module = standin if implementation == "standin" else pytest.importorskip(twins.TWINS[TWIN].module)
        target = twins.TwinReplayTarget(module, header)
    tolerances = (harness.REL_TOL, harness.ABS_TOL) if implementation == "rust" else (0.0, 0.0)
    result = trace.replay(path, target, *tolerances)
    assert result.passed, f"{result.mismatching_calls} of {result.calls} calls disagree: {result.mismatches[:3]}"
