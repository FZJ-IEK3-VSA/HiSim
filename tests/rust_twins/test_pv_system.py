"""The component harness of the PV system, run as Python, as its twin's stand-in and as its twin.

D9 of ``roadmap/rust_ideas/renovisor_rust_engine_spec.md``, as for the other twins. Every case steps a ``PVSystem``
(``hisim/components/generic_pv_system/pv_system.py``) through a sequence of timesteps and asserts that the
implementation gives Python's outputs bit for bit (:func:`harness.assert_same_as_python`); the ``python`` case makes that
trivial and exists for the assertions on the published values, which hold for every implementation.

The step reads no input: it multiplies the ratios its preparation computed for the timestep by the peak power. A real
preparation runs pvlib over the weather, so the harness gives every system its series instead
(:func:`pv_system_factory`): ratios of a clear and a cloudy day, the inverter's small negative AC power at night, zeros
of both signs, and in some configurations NaN, huge and subnormal ratios, which a real series does not hold but the
arithmetic must carry as Python does. The cases cover the configurations (:data:`CONFIGURATIONS`: three peak powers, the
three installation locations, 900 s, 60 s and 3600 s), every timestep of a series in order and out of order, repeated
and forced passes, and a timestep past the series' end, which the step refuses. Recorded traces
(``tests/rust_twins/traces/pv_system/``, or the directories ``HISIM_TWIN_TRACES`` names) are replayed as well.
"""

import dataclasses
import math
import os
import random
from pathlib import Path
from typing import Callable, Dict, List

import pytest

from hisim import loadtypes as lt
from hisim.components.generic_pv_system.config import PVSystemConfig
from hisim.components.generic_pv_system.pv_system import PVSystem
from hisim.rust_engine import standin, trace, twins
from hisim.simulationparameters import SimulationParameters
from tests.rust_twins import harness
from tests.rust_twins.harness import Step

pytestmark = pytest.mark.base

TWIN = "pv_system"
#: The length of every configuration's series, in timesteps.
SERIES_LENGTH = 192


def series(seed: int, unusual: bool) -> Dict[str, List[float]]:
    """Three series of ratios to the peak power, the AC at most the DC at most the solar power on the modules in daylight.

    Two days: a clear one and a cloudy one; at night the solar and DC ratios are 0 and the AC ratio is the inverter's
    small negative standby, or -0.0. ``unusual`` puts NaN, huge and subnormal ratios at fixed timesteps; the step's
    products and differences of the huge ones overflow to infinities. No infinite ratio: the hand-over's strict JSON
    carries a non-finite value as null, which a series reads back as NaN.
    """
    rng = random.Random(seed)
    solar, dc, ac = [], [], []
    for index in range(SERIES_LENGTH):
        hour = (index % 96) / 4.0
        daylight = max(0.0, math.sin(math.pi * (hour - 6.0) / 12.0)) if 6.0 < hour < 18.0 else 0.0
        clouds = 1.0 if index < 96 else rng.uniform(0.1, 0.7)
        sun = 4.6 * daylight * clouds
        module = sun * rng.uniform(0.17, 0.22) if sun > 0.0 else 0.0
        inverter = module * rng.uniform(0.95, 0.975) if module > 0.0 else rng.choice([-0.0, -2.4e-5, 0.0, -1e-4])
        solar.append(sun)
        dc.append(module)
        ac.append(inverter)
    if unusual:
        for index, (s, d, a) in {40: (math.nan, math.nan, math.nan), 41: (1.0, math.nan, 0.5), 42: (1e300, 1e300, 1e300),
                                 43: (5e-324, 5e-324, 0.0), 44: (1.0, -0.0, 0.0), 45: (1.7e308, 1.7e308, -1.7e308)}.items():
            solar[index], dc[index], ac[index] = s, d, a
    return {"solar_power_ratios_for_all_timesteps": solar, "dc_power_ratios_for_all_timesteps": dc,
            "ac_power_ratios_for_all_timesteps_output": ac}


def pv_system_factory(*, seconds_per_timestep: int = 900, power_in_watt: float = 8000.0,
                      location: lt.InstallationLocation = lt.InstallationLocation.UNHEATED_SPACE, seed: int = 1,
                      unusual: bool = False) -> Callable[[], PVSystem]:
    """A factory of PV systems of one configuration, a fresh one per call, each prepared with the same series."""
    ratios = series(seed, unusual)

    def make() -> PVSystem:
        config = dataclasses.replace(PVSystemConfig.preset_rooftop("PVSystem"), power_in_watt=power_in_watt,
                                     installation_location=location, weather_identity="harness")
        system: PVSystem = PVSystem(SimulationParameters.one_day_only(2021, seconds_per_timestep), config)

        def prepare() -> None:  # what i_prepare_simulation leaves, without pvlib and the weather
            system.peak_power_in_watt = float(power_in_watt)
            for name, values in ratios.items():
                setattr(system, name, list(values))

        system.i_prepare_simulation = prepare  # type: ignore[method-assign]
        return system

    return make


#: The configurations every case runs in.
CONFIGURATIONS: Dict[str, Callable[[], PVSystem]] = {
    "8kwp_unheated_900s": pv_system_factory(),
    "8kwp_unheated_60s": pv_system_factory(seconds_per_timestep=60),
    "odd_power_heated_zone_900s": pv_system_factory(power_in_watt=6527.8125, location=lt.InstallationLocation.HEATED_ZONE, seed=2),
    "small_outdoors_3600s": pv_system_factory(seconds_per_timestep=3600, power_in_watt=435.0, location=lt.InstallationLocation.OUTDOORS, seed=3),
    "unusual_ratios_heated_zone_900s": pv_system_factory(power_in_watt=10000.0, location=lt.InstallationLocation.HEATED_ZONE, seed=4,
                                                         unusual=True),
    "unusual_ratios_unheated_60s": pv_system_factory(seconds_per_timestep=60, power_in_watt=3333.3, seed=5, unusual=True),
}


def every_timestep(passes: int = 1) -> List[Step]:
    """Every timestep of the series in order, each with the given number of passes."""
    return [Step({}, passes=passes) for _ in range(SERIES_LENGTH)]


@pytest.fixture(name="implementation", params=harness.IMPLEMENTATIONS)
def fixture_implementation(request: pytest.FixtureRequest) -> str:
    """The implementation under test."""
    return str(request.param)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_every_timestep_agrees_with_python(implementation: str, configuration: str) -> None:
    """The whole series, one pass a step: the outputs are the ratios times the peak power, and the balance closes."""
    result = harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, every_timestep())
    system = CONFIGURATIONS[configuration]()
    system.i_prepare_simulation()
    heated = system.installation_location.releases_into_heated_zone
    for timestep, outputs in enumerate(result.outputs):
        ac = system.ac_power_ratios_for_all_timesteps_output[timestep] * system.peak_power_in_watt
        if math.isnan(ac):
            continue
        assert outputs[PVSystem.ElectricityOutput] == ac
        loss = outputs[PVSystem.DcPowerInWatt] - ac
        released = (outputs[PVSystem.HeatToHeatedZoneInWatt], outputs[PVSystem.HeatLossInWatt])
        assert released == ((loss, 0.0) if heated else (0.0, loss)) or math.isnan(loss)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("seed", range(3))
def test_repeated_and_forced_passes_agree_with_python(implementation: str, configuration: str, seed: int) -> None:
    """Every timestep with several passes, some forced: the step ignores ``force_convergence`` and every pass agrees."""
    rng = random.Random(seed)
    steps = [Step({}, force_convergence=rng.random() < 0.3, passes=rng.choice([1, 2, 3, 5])) for _ in range(SERIES_LENGTH)]
    harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, steps)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_inputs_are_not_read(implementation: str, configuration: str) -> None:
    """The weather inputs are wired but not read: any values, or none connected, give the same outputs."""
    rng = random.Random(7)
    names = [component_input.field_name for component_input in CONFIGURATIONS[configuration]().inputs]
    steps = [Step({name: rng.choice([0.0, rng.uniform(-50.0, 1200.0), math.nan]) for name in names}) for _ in range(SERIES_LENGTH)]
    harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, steps)
    harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, every_timestep(), unconnected=tuple(names))


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_a_timestep_past_the_series_is_refused(implementation: str, configuration: str) -> None:
    """A step past the series' end raises, as Python's indexing does, in every implementation."""
    result = harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, every_timestep() + [Step({})])
    assert result.raised == "IndexError"


def recorded_traces() -> List[Path]:
    """The traces to replay: those in ``HISIM_TWIN_TRACES`` (directories, separated by the path separator) whose
    header names this twin, else ``tests/rust_twins/traces/pv_system/``."""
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
