"""The component harness of the hot-water tank: defined cases, run as Python, as the stand-in of its twin, and as its twin.

D9 of ``roadmap/rust_ideas/renovisor_rust_engine_spec.md``, as for the heat pump and the building. Every case steps a
``SimpleDHWStorage`` through a sequence of inputs and asserts that the implementation gives Python's outputs bit for
bit (:func:`harness.assert_same_as_python`); the ``python`` case makes that trivial and exists for the physical
assertions, which hold for every implementation.

The cases cover the tank's configurations (:data:`CONFIGURATIONS`: the 250 l preset tank in the heated zone at 900 s
and 60 s, a large tank in an unheated cellar, a small lossy tank outdoors, a very large and lossy tank) and, for each,
operating points (draws, a charging primary coil, a solar secondary coil, the three surrounding temperatures),
multi-step sequences with repeated and forced passes, a tank drained below the tap temperature and the mains
temperature (every branch of the tap valve), unconnected coils, refusals and generated sequences. Recorded traces
(``tests/rust_twins/traces/dhw_storage/*.jsonl.gz``, or the directories ``HISIM_TWIN_TRACES`` names) are replayed as
well.
"""

import dataclasses
import math
import os
import random
from pathlib import Path
from typing import Callable, Dict, List

import pytest

from hisim import loadtypes as lt
from hisim.components.simple_water_storage import SimpleDHWStorage, SimpleDHWStorageConfig
from hisim.config import SizingContext
from hisim.rust_engine import standin, trace, twins
from hisim.simulationparameters import SimulationParameters
from tests.rust_twins import harness
from tests.rust_twins.harness import Step

pytestmark = pytest.mark.base

#: The inputs of the primary charging coil (a boiler's or a heat pump's), and of the secondary one (a solar collector's).
PRIMARY_COIL = (SimpleDHWStorage.WaterTemperatureFromHeatGenerator, SimpleDHWStorage.WaterMassFlowRateFromHeatGenerator)
SECONDARY_COIL = (SimpleDHWStorage.WaterTemperatureFromSecondaryHeatGenerator, SimpleDHWStorage.WaterMassFlowRateFromSecondaryHeatGenerator)


def tank_factory(
    *,
    seconds_per_timestep: int = 900,
    volume_in_liter: float = 250.0,
    location: lt.InstallationLocation = lt.InstallationLocation.HEATED_ZONE,
    heat_transfer_coefficient: float = 0.36,
) -> Callable[[], SimpleDHWStorage]:
    """A factory of tanks of one configuration, a fresh one per call."""

    def make() -> SimpleDHWStorage:
        config = SimpleDHWStorageConfig.preset_standard("DHWStorage")
        config = dataclasses.replace(
            config,
            volume_heating_water_storage_in_liter=volume_in_liter,
            installation_location=location,
            heat_transfer_coefficient_in_watt_per_m2_per_kelvin=heat_transfer_coefficient,
        ).resolve(SizingContext())
        return SimpleDHWStorage(SimulationParameters.one_day_only(2021, seconds_per_timestep), config)

    return make


#: The configurations every case runs in.
CONFIGURATIONS: Dict[str, Callable[[], SimpleDHWStorage]] = {
    "heated_250l_900s": tank_factory(),
    "heated_250l_60s": tank_factory(seconds_per_timestep=60),
    "cellar_500l_900s": tank_factory(volume_in_liter=500.0, location=lt.InstallationLocation.UNHEATED_SPACE),
    "outdoors_150l_60s": tank_factory(seconds_per_timestep=60, volume_in_liter=150.0, location=lt.InstallationLocation.OUTDOORS,
                                      heat_transfer_coefficient=0.9),
    "heated_1000l_lossy_900s": tank_factory(volume_in_liter=1000.0, heat_transfer_coefficient=2.0),
}

SECONDS = {name: make().seconds_per_timestep for name, make in CONFIGURATIONS.items()}


def operating_point(rng: random.Random, configuration: str) -> Dict[str, float]:
    """The inputs of one step: a draw in litres per step, the two coils and the three surrounding temperatures."""
    litres_per_minute = rng.choice([0.0, 0.0, 0.0, 2.0, 8.0, rng.uniform(0.0, 14.0)])
    return {
        SimpleDHWStorage.WaterConsumption: litres_per_minute * SECONDS[configuration] / 60.0,
        SimpleDHWStorage.WaterTemperatureFromHeatGenerator: rng.choice([0.0, 55.0, 65.0, rng.uniform(20.0, 80.0)]),
        SimpleDHWStorage.WaterMassFlowRateFromHeatGenerator: rng.choice([0.0, 0.0, 0.2, rng.uniform(0.0, 0.6)]),
        SimpleDHWStorage.WaterTemperatureFromSecondaryHeatGenerator: rng.choice([0.0, 25.0, rng.uniform(10.0, 95.0)]),
        SimpleDHWStorage.WaterMassFlowRateFromSecondaryHeatGenerator: rng.choice([0.0, 0.0, 0.0, 0.03, rng.uniform(0.0, 0.12)]),
        SimpleDHWStorage.IndoorAirTemperatureInCelsius: rng.choice([20.0, rng.uniform(16.0, 26.0)]),
        SimpleDHWStorage.UnheatedCellarTemperatureInCelsius: rng.choice([10.0, rng.uniform(2.0, 18.0)]),
        SimpleDHWStorage.OutsideAirTemperatureInCelsius: rng.choice([-10.0, 0.0, 25.0, rng.uniform(-20.0, 38.0)]),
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


def drained(configuration: str, length: int) -> List[Step]:
    """A tank drawn hard with no coil charging: it falls below the tap temperature, then towards the mains temperature."""
    rng = random.Random(length)
    steps = []
    for _ in range(length):
        point = {name: 0.0 for name in (*PRIMARY_COIL, *SECONDARY_COIL)}
        point[SimpleDHWStorage.WaterConsumption] = rng.uniform(2.0, 4.0) * SECONDS[configuration] / 60.0
        point[SimpleDHWStorage.IndoorAirTemperatureInCelsius] = 20.0
        point[SimpleDHWStorage.UnheatedCellarTemperatureInCelsius] = 8.0
        point[SimpleDHWStorage.OutsideAirTemperatureInCelsius] = 2.0
        steps.append(Step(point, passes=rng.choice([1, 2])))
    return steps


@pytest.fixture(name="implementation", params=harness.IMPLEMENTATIONS)
def fixture_implementation(request: pytest.FixtureRequest) -> str:
    """The implementation under test."""
    return str(request.param)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("seed", range(4))
def test_operating_points_agree_with_python(implementation: str, configuration: str, seed: int) -> None:
    """Single steps at 20 operating points per seed, each from a fresh tank at its initial 50 °C."""
    rng = random.Random(1000 * seed + 7)
    for _ in range(20):
        harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, [Step(operating_point(rng, configuration))])


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("seed", range(4))
def test_sequences_agree_with_python(implementation: str, configuration: str, seed: int) -> None:
    """96-step sequences: the tank temperature carried from step to step, saved and restored between passes."""
    harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, sequence(seed, 96, configuration))


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_a_drained_tank_agrees_with_python(implementation: str, configuration: str) -> None:
    """Every branch of the tap valve: above the tap temperature, between it and the mains, at the mains; unmet heat grows."""
    length = 200 if SECONDS[configuration] == 60 else 48
    result = harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, drained(configuration, length))
    unmet = [outputs[SimpleDHWStorage.ThermalEnergyUnmetDHWInWattHour] for outputs in result.outputs]
    assert unmet[0] == 0.0 and unmet[-1] > 0.0
    assert result.outputs[-1][SimpleDHWStorage.WaterTemperatureAtEndOfStepInCelsius] < 40.0


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_the_tank_balance_closes(implementation: str, configuration: str) -> None:
    """Coils less tap less standby loss is the change of the heat the tank holds, on every step."""
    result = harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, sequence(99, 48, configuration))
    hours = SECONDS[configuration] / 3600.0
    for outputs in result.outputs:
        loss_in_watt_hour = (outputs[SimpleDHWStorage.HeatToHeatedZoneInWatt] + outputs[SimpleDHWStorage.HeatLossInWatt]) * hours
        balance = (outputs[SimpleDHWStorage.ThermalEnergyFromHeatGenerator] + outputs[SimpleDHWStorage.ThermalEnergyFromSecondaryHeatGenerator]
                   - outputs[SimpleDHWStorage.ThermalEnergyConsumptionDHW] - loss_in_watt_hour)
        assert math.isclose(balance, outputs[SimpleDHWStorage.ThermalEnergyIncreaseInStorage], rel_tol=1e-9, abs_tol=1e-6)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("coil", ["primary", "secondary"])
def test_an_unconnected_coil_agrees_with_python(implementation: str, configuration: str, coil: str) -> None:
    """A tank without a solar coil leaves the secondary coil open; a solar-only cylinder leaves the primary one open."""
    unconnected = PRIMARY_COIL if coil == "primary" else SECONDARY_COIL
    harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, sequence(17, 48, configuration), unconnected=unconnected)


@pytest.mark.parametrize(
    "name, value",
    [(SimpleDHWStorage.WaterMassFlowRateFromHeatGenerator, -0.1), (SimpleDHWStorage.WaterMassFlowRateFromSecondaryHeatGenerator, -0.02),
     (SimpleDHWStorage.WaterConsumption, -5.0)],
)
def test_refusals_agree_with_python(implementation: str, name: str, value: float) -> None:
    """A negative coil flow (``NegativeMassFlowError``) or a negative draw (``NegativeDemandError``) fails the step."""
    rng = random.Random(3)
    point = operating_point(rng, "heated_250l_900s")
    point[name] = value
    steps = [Step(operating_point(rng, "heated_250l_900s")), Step(point)]
    result = harness.assert_same_as_python(CONFIGURATIONS["heated_250l_900s"], implementation, steps)
    assert result.raised is not None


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
    header names the hot-water tank's twin, else ``tests/rust_twins/traces/dhw_storage/``."""
    directories = [Path(d) for d in os.environ.get("HISIM_TWIN_TRACES", "").split(os.pathsep) if d]
    paths = sorted(path for directory in directories or [Path(__file__).parent / "traces" / "dhw_storage"] for path in directory.glob("*.jsonl.gz"))
    return [path for path in paths if next(trace.read(path)).get("handover", {}).get("twin") == "dhw_storage"]


TRACES = recorded_traces()


@pytest.mark.parametrize("path", TRACES, ids=[path.name for path in TRACES])
def test_recorded_traces_replay(implementation: str, path: Path) -> None:
    """Every call of a recorded run, replayed from its recorded state, gives the recorded outputs and next state."""
    header = next(trace.read(path))
    if implementation == "python":
        target: trace.ReplayTarget = trace.PythonReplayTarget(standin.component_from_handover(header["handover"]))
    else:
        module = standin if implementation == "standin" else pytest.importorskip(twins.TWINS["dhw_storage"].module)
        target = twins.TwinReplayTarget(module, header)
    tolerances = (harness.REL_TOL, harness.ABS_TOL) if implementation == "rust" else (0.0, 0.0)
    result = trace.replay(path, target, *tolerances)
    assert result.passed, f"{result.mismatching_calls} of {result.calls} calls disagree: {result.mismatches[:3]}"
