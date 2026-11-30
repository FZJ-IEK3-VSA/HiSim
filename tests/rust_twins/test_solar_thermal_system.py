"""The component harness of the solar thermal system's collector circuit, run as Python, as its stand-in and in Rust.

D9 of ``roadmap/rust_ideas/renovisor_rust_engine_spec.md``. Every case steps a ``SolarThermalSystem``
(``hisim/components/solar_thermal_system.py``) through a sequence of inputs and asserts that the implementation gives
Python's outputs (:func:`harness.assert_same_as_python`); the ``python`` case makes that trivial and exists for the
assertions on the published values, which hold for every implementation.

The collector is a whole component (D18): it is built from its configuration, the simulation parameters and its ports,
and reads nothing from the simulation repository or the cache (D19, D20). Each step turns the weather's horizontal
irradiance and sun position, which reach it through its ports, into the irradiance on its plane (pvlib's isotropic sky,
:func:`plane_of_array_irradiance_w_m2`), works out the collector's heat on its efficiency curve, the speed-controlled
pump's flow and lift (clamped to its two flows, the lift then solved on the curve), the sensor's temperature at the
step's start (the stagnation temperature after a step without flow, else the outlet of a flow from the inlet's start
temperature), and runs the part-load ratio its controller requests. The plane-of-array irradiance is kept between the
passes of one step, keyed by the step and its weather inputs.

Rust compares within D7's tolerance (relative 1e-9, absolute 1e-12), as the trace replay does: pvlib's trigonometry
runs on numpy, whose ``cos`` and ``sin`` may come from its own vector routines, and Rust's libm may differ in the last
bit. Python and the stand-in compare exactly. The configurations (:data:`CONFIGURATIONS`) cover the preset at 60 s,
600 s (the part-load threshold), 900 s and 3600 s, a field for three apartments, an old pump, a constant-flow pump, a
low-flow pump, a high target lift and two other planes. Recorded traces (the directories ``HISIM_TWIN_TRACES`` names,
else ``tests/rust_twins/traces/solar_thermal_system/``) are replayed in order as well.
"""

import dataclasses
import os
import random
from pathlib import Path
from typing import Any, Callable, Dict, List, Tuple

import pytest

from hisim.components.solar_thermal_system import SolarThermalSystem, SolarThermalSystemConfig
from hisim.config import SizingContext
from hisim.rust_engine import trace
from hisim.simulationparameters import SimulationParameters
from tests.rust_twins import harness
from tests.rust_twins.harness import Step

pytestmark = pytest.mark.base

TWIN = "solar_thermal_system"
Collector = SolarThermalSystem


@dataclasses.dataclass(frozen=True)
class Configuration:
    """One configuration of the collector: the preset sized for a number of apartments, the changes and the step length."""

    seconds_per_timestep: int = 900
    apartments: int = 1
    changes: Tuple[Tuple[str, Any], ...] = ()

    def config(self) -> SolarThermalSystemConfig:
        """The realized configuration: the flat-plate preset sized for the apartments, then the changes."""
        config = SolarThermalSystemConfig.preset_flat_plate("SolarThermalSystem").resolve(
            SizingContext(number_of_apartments=self.apartments)
        )
        realized: SolarThermalSystemConfig = dataclasses.replace(config, **dict(self.changes))
        return realized

    def make(self) -> Collector:
        """A fresh collector of this configuration."""
        return Collector(my_simulation_parameters=SimulationParameters.one_day_only(2021, self.seconds_per_timestep), config=self.config())


#: The configurations every case runs in.
CONFIGURATIONS: Dict[str, Configuration] = {
    "flat_plate_900s": Configuration(),
    "flat_plate_60s": Configuration(60),
    "flat_plate_600s": Configuration(600),
    "flat_plate_3600s": Configuration(3600),
    "three_apartments_900s": Configuration(apartments=3),
    "old_pump_60s": Configuration(60, changes=(("old_solar_pump", True),)),
    "constant_flow_900s": Configuration(changes=(("pump_minimum_mass_flow_in_kg_per_hour_per_m2", 20.0),
                                                 ("pump_maximum_mass_flow_in_kg_per_hour_per_m2", 20.0))),
    "low_flow_900s": Configuration(changes=(("pump_maximum_mass_flow_in_kg_per_hour_per_m2", 8.0),)),
    "high_lift_60s": Configuration(60, changes=(("pump_target_lift_in_kelvin", 45.0),)),
    "east_steep_900s": Configuration(changes=(("azimuth", 90.0), ("tilt", 60.0))),
    "horizontal_3600s": Configuration(3600, apartments=2, changes=(("tilt", 0.0), ("eta_0", 0.7), ("a_2_w_m2_k", 0.0))),
}

MAKERS: Dict[str, Callable[[], Collector]] = {name: configuration.make for name, configuration in CONFIGURATIONS.items()}


def tolerances(implementation: str) -> Tuple[float, float]:
    """D7's tolerance for Rust (pvlib's numpy trigonometry, module docstring); exact for Python and the stand-in."""
    return (harness.REL_TOL, harness.ABS_TOL) if implementation == "rust" else (0.0, 0.0)


def weather(rng: random.Random) -> Dict[str, float]:
    """The weather of one step: day, twilight or night, a clear or an overcast sky, a sun anywhere on its path."""
    zenith = rng.choice([rng.uniform(15.0, 85.0), rng.uniform(85.0, 95.0), rng.uniform(95.0, 140.0), 89.99, 90.0, 90.01])
    ghi = 0.0 if zenith > 95.0 else rng.choice([rng.uniform(0.0, 1000.0), rng.uniform(0.0, 150.0), 0.0, 800.0])
    dhi = rng.choice([rng.uniform(0.0, ghi), ghi, 0.0, rng.uniform(0.0, 1.2 * ghi + 1.0)])
    return {
        Collector.TemperatureOutsideDegC: rng.uniform(-15.0, 35.0),
        Collector.GlobalHorizontalIrradianceWM2: ghi,
        Collector.DiffuseHorizontalIrradianceWM2: dhi,
        Collector.ApparentZenith: zenith,
        Collector.Azimuth: rng.uniform(0.0, 360.0),
    }


def operating_point(rng: random.Random) -> Dict[str, float]:
    """The inputs of one pass: the weather, the tank's water at the inlet, the controller's signal and ratio."""
    inlet = rng.choice([rng.uniform(10.0, 85.0), rng.uniform(15.0, 60.0)])
    return {
        **weather(rng),
        Collector.TemperatureCollectorInletDegC: inlet,
        Collector.TemperatureCollectorInletAtStartOfStepInCelsius: rng.choice([inlet, inlet - rng.uniform(0.0, 3.0), rng.uniform(10.0, 85.0)]),
        Collector.WaterMassFlowInput: rng.uniform(0.0, 0.2),
        Collector.ControlSignal: rng.choice([0.0, 1.0, 1.0]),
        Collector.RequestedPartLoadRatio: rng.choice([1.0, 0.0, 0.5, rng.uniform(0.0, 1.0)]),
    }


def sequence(seed: int, length: int) -> List[Step]:
    """A sequence of operating points with repeated passes, inputs changing between passes, and forced steps."""
    rng = random.Random(seed)
    steps = []
    point = operating_point(rng)
    for _ in range(length):
        if rng.random() < 0.7:  # most steps change a few inputs, as in a run
            fresh = operating_point(rng)
            for name in rng.sample(sorted(point), 3):
                point[name] = fresh[name]
        else:
            point = operating_point(rng)
        steps.append(Step(dict(point), force_convergence=rng.random() < 0.15, passes=rng.choice([1, 1, 2, 3])))
    return steps


def sunny(inlet: float, *, ghi: float = 850.0, dhi: float = 120.0, zenith: float = 35.0, azimuth: float = 180.0, air: float = 20.0,
          signal: float = 1.0, ratio: float = 1.0, inlet_at_start: float = -1.0) -> Dict[str, float]:
    """The inputs of a step at a chosen operating point."""
    return {
        Collector.TemperatureOutsideDegC: air,
        Collector.GlobalHorizontalIrradianceWM2: ghi,
        Collector.DiffuseHorizontalIrradianceWM2: dhi,
        Collector.ApparentZenith: zenith,
        Collector.Azimuth: azimuth,
        Collector.TemperatureCollectorInletDegC: inlet,
        Collector.TemperatureCollectorInletAtStartOfStepInCelsius: inlet if inlet_at_start < 0.0 else inlet_at_start,
        Collector.WaterMassFlowInput: 0.0,
        Collector.ControlSignal: signal,
        Collector.RequestedPartLoadRatio: ratio,
    }


@pytest.fixture(name="implementation", params=harness.IMPLEMENTATIONS)
def fixture_implementation(request: pytest.FixtureRequest) -> str:
    """The implementation under test."""
    return str(request.param)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("seed", range(4))
def test_operating_points_agree_with_python(implementation: str, configuration: str, seed: int) -> None:
    """Single steps at 20 operating points per seed, each from a fresh collector, whose pump did not run before."""
    rng = random.Random(1000 * seed + 11)
    for _ in range(20):
        harness.assert_same_as_python(MAKERS[configuration], implementation, [Step(operating_point(rng), passes=2)], *tolerances(implementation))


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("seed", range(4))
def test_sequences_agree_with_python(implementation: str, configuration: str, seed: int) -> None:
    """96-step sequences: whether the pump ran carried from step to step into the sensor, the plane-of-array irradiance
    kept between passes with unchanged weather and recomputed with changed weather."""
    result = harness.assert_same_as_python(MAKERS[configuration], implementation, sequence(seed, 96), *tolerances(implementation))
    assert result.raised is None
    for outputs in result.outputs:
        assert outputs[Collector.ThermalPowerOutput] >= 0.0 and outputs[Collector.WaterMassFlowOutput] >= 0.0
        assert outputs[Collector.SolarPowerOnCollector] >= 0.0
        assert 0.0 <= outputs[Collector.ActualPartLoadRatio] <= 1.0


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_the_edges_agree_with_python(implementation: str, configuration: str) -> None:
    """The sun at the horizon and below it, a sky without beam (diffuse equal to or above global), a cold collector in
    warm air and a hot one in frost (no heat, then no lift on the curve), a strong sun on a cold inlet (the pump at its
    maximal flow, the lift solved on the curve) and a weak one (the pump at its minimal flow), each with the pump off
    and on, the sensor read after a step without flow (stagnation) and after one with flow (the outlet)."""
    steps = []
    for signal in (0.0, 1.0):
        for zenith in (89.99, 90.0, 90.01, 120.0):
            steps.append(Step(sunny(30.0, ghi=5.0, dhi=5.0, zenith=zenith, signal=signal), passes=2))
        for ghi, dhi in ((300.0, 300.0), (200.0, 260.0), (0.0, 0.0), (1100.0, 0.0)):
            steps.append(Step(sunny(40.0, ghi=ghi, dhi=dhi, signal=signal), passes=2))
        for inlet, air, ghi in ((85.0, -15.0, 150.0), (12.0, 35.0, 1000.0), (20.0, 15.0, 60.0), (60.0, 30.0, 400.0), (75.0, 0.0, 900.0)):
            steps.append(Step(sunny(inlet, air=air, ghi=ghi, signal=signal, inlet_at_start=inlet - 2.0), passes=2))
    harness.assert_same_as_python(MAKERS[configuration], implementation, steps, *tolerances(implementation))


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_part_load_ratios_agree_with_python(implementation: str, configuration: str) -> None:
    """A running pump at every requested ratio from 0 to 1, and a pump the controller switched off whatever ratio it
    requests: the actual ratio, the heat and the pump's electricity scale with the ratio, the sensor follows whether the
    pump ran."""
    steps = [Step(sunny(35.0, ratio=ratio, signal=signal), passes=2)
             for signal in (1.0, 0.0, 1.0) for ratio in (1.0, 0.75, 0.5, 0.01, 0.0, 1.0)]
    result = harness.assert_same_as_python(MAKERS[configuration], implementation, steps, *tolerances(implementation))
    for step, outputs in zip(steps, result.outputs):
        if step.inputs[Collector.ControlSignal] == 0.0:
            assert outputs[Collector.ActualPartLoadRatio] == 0.0 and outputs[Collector.ElectricityConsumptionOutput] == 0.0


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_forced_passes_agree_with_python(implementation: str, configuration: str) -> None:
    """Steps forced from their first pass and steps whose later passes are forced: the collector computes as usual."""
    rng = random.Random(29)
    steps = [Step(operating_point(rng), force_convergence=index % 3 != 0, passes=rng.choice([1, 2, 4])) for index in range(40)]
    harness.assert_same_as_python(MAKERS[configuration], implementation, steps, *tolerances(implementation))


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("unconnected", [Collector.RequestedPartLoadRatio, Collector.WaterMassFlowInput,
                                         Collector.TemperatureCollectorInletAtStartOfStepInCelsius])
def test_unconnected_inputs_agree_with_python(implementation: str, configuration: str, unconnected: str) -> None:
    """Without a requested ratio a running pump runs the whole step; another unconnected input reads 0.0."""
    harness.assert_same_as_python(MAKERS[configuration], implementation, sequence(17, 48), *tolerances(implementation), unconnected=[unconnected])


@pytest.mark.parametrize("configuration", ["flat_plate_900s", "flat_plate_60s", "three_apartments_900s"])
@pytest.mark.parametrize("ratio", [1.5, -0.25, 1.0000001])
def test_a_requested_ratio_outside_zero_to_one_is_refused(implementation: str, configuration: str, ratio: float) -> None:
    """A running pump reads its requested ratio, and one outside [0, 1] fails the step with a ValueError; a pump the
    controller switched off does not read it."""
    switched_off = harness.assert_same_as_python(MAKERS[configuration], implementation, [Step(sunny(35.0, ratio=ratio, signal=0.0))],
                                                 *tolerances(implementation))
    assert switched_off.raised is None
    running = harness.assert_same_as_python(MAKERS[configuration], implementation,
                                            [Step(sunny(35.0)), Step(sunny(35.0, ratio=ratio))], *tolerances(implementation))
    assert running.raised == "ValueError"


def test_generated_sequences_agree_with_python(implementation: str) -> None:
    """Sequences hypothesis draws: any configuration, any seed, up to 30 steps."""
    hypothesis = pytest.importorskip("hypothesis")
    strategies = hypothesis.strategies

    @hypothesis.settings(max_examples=30, deadline=None, derandomize=True)
    @hypothesis.given(configuration=strategies.sampled_from(sorted(CONFIGURATIONS)), seed=strategies.integers(0, 2**31),
                      length=strategies.integers(1, 30))
    def check(configuration: str, seed: int, length: int) -> None:
        harness.assert_same_as_python(MAKERS[configuration], implementation, sequence(seed, length), *tolerances(implementation))

    check()  # pylint: disable=no-value-for-parameter


def recorded_traces() -> List[Path]:
    """The traces to replay: those in ``HISIM_TWIN_TRACES`` (directories, separated by the path separator) whose
    header names this twin, else ``tests/rust_twins/traces/solar_thermal_system/``."""
    directories = [Path(d) for d in os.environ.get("HISIM_TWIN_TRACES", "").split(os.pathsep) if d]
    paths = sorted(path for directory in directories or [Path(__file__).parent / "traces" / TWIN] for path in directory.glob("*.jsonl.gz"))
    return [path for path in paths if next(trace.read(path)).get("handover", {}).get("twin") == TWIN]


TRACES = recorded_traces()


@pytest.mark.parametrize("path", TRACES, ids=[path.name for path in TRACES])
def test_recorded_traces_replay(implementation: str, path: Path) -> None:
    """Every call of a recorded run gives the recorded outputs: a whole component replays the run in order, as built."""
    result = harness.replay_recorded_trace(path, implementation)
    assert result.passed, f"{result.mismatching_calls} of {result.calls} calls disagree: {result.mismatches[:3]}"
