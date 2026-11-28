"""The component harness of the occupancy, the LoadProfileGenerator connector, run as Python, as its twin's stand-in and
as its twin.

D9 of ``roadmap/rust_ideas/renovisor_rust_engine_spec.md``, as for the other twins. Every case steps a
``UtspLpgConnector`` (``hisim/components/loadprofilegenerator_utsp_connector.py``) through a sequence of inputs and
asserts that the implementation gives Python's outputs bit for bit (:func:`harness.assert_same_as_python`).

The step publishes its five series' values of the timestep, the electricity's energy over the step and the appliance
electricity not released indoors. Where ``WarmWaterMassInput`` is wired it also runs its warm-water branch, which
publishes nothing but divides by the difference between the storage's supply temperature and the return, and so
raises ``ZeroDivisionError`` where they are equal. Building the connector reads the shipped CHR01 profile; the harness
then gives every connector its own series (:func:`connector_factory`): a working couple's day, and in some
configurations NaN, huge, subnormal and negative values and zeros of both signs. The cases cover the configurations
(:data:`CONFIGURATIONS`: 60 s, 900 s and 3600 s), every timestep, repeated and forced passes, the warm-water inputs
wired, half wired and unwired, the placeholder the branch reads before the storage has published, the supply at the
return's temperature (refused), non-finite supplies and flows, a timestep past the series (refused) and a forecasting
occupancy, which the twin refuses. Recorded traces (``tests/rust_twins/traces/utsp_connector/``, or the directories
``HISIM_TWIN_TRACES`` names) are replayed as well.
"""

import dataclasses
import math
import os
import random
from pathlib import Path
from typing import Callable, Dict, List

import pytest

from hisim.components.loadprofilegenerator_utsp_connector import UtspLpgConnector as Occupancy, UtspLpgConnectorConfig
from hisim.rust_engine import standin, trace, twins
from hisim.simulationparameters import SimulationParameters
from tests.rust_twins import harness
from tests.rust_twins.harness import Step

pytestmark = pytest.mark.base

TWIN = "utsp_connector"

#: The return temperature of the warm-water branch, the fresh water's 10 °C plus 6 K: a supply at it is refused.
RETURN_TEMPERATURE_IN_CELSIUS = 16.0

#: Unusual values the configurations that ask for them put at the start of each series: NaN, huge, subnormal,
#: negative and zeros of both signs. No infinite value: the hand-over's strict JSON carries a non-finite value as null,
#: which a series reads back as NaN.
UNUSUAL_VALUES = [math.nan, 1.7e308, -1.7e308, 5e-324, -5e-324, -0.0, 0.0, 1e-300, -12.5, 123456789.123456789]


def series(length: int, seconds_per_timestep: int, seed: int, unusual: bool) -> Dict[str, List[float]]:
    """Five series of ``length`` steps: residents at home in the morning and evening, their body heat, the appliances'
    electricity and its heat, and warm water drawn now and then; with ``unusual`` the values of
    :data:`UNUSUAL_VALUES` at its first steps, each series its own permutation of them."""
    rng = random.Random(seed)
    result: Dict[str, List[float]] = {name: [] for name in twins.UTSP_CONNECTOR_SERIES}
    for step in range(length):
        hour = (step * seconds_per_timestep / 3600.0) % 24.0
        residents = 0.0 if 8.0 <= hour < 17.0 else rng.choice([1.0, 2.0, 2.0])
        electricity = rng.uniform(60.0, 120.0) + (rng.uniform(0.0, 2500.0) if residents and rng.random() < 0.2 else 0.0)
        result["number_of_residents"].append(residents)
        result["heating_by_residents"].append(150.0 * residents)
        result["electricity_consumption"].append(electricity)
        result["heating_by_devices"].append(electricity * rng.choice([1.0, 1.0, 0.8, 0.35]))
        result["water_consumption"].append(rng.choice([0.0, 0.0, 0.0, rng.uniform(0.1, 70.0)]) if residents else 0.0)
    if unusual:
        for values in result.values():
            values[:len(UNUSUAL_VALUES)] = rng.sample(UNUSUAL_VALUES, len(UNUSUAL_VALUES))
    return result


def connector_factory(*, seconds_per_timestep: int = 900, seed: int = 1, unusual: bool = False,
                      predictive_control: bool = False) -> Callable[[], Occupancy]:
    """A factory of occupancies of one configuration over one day, a fresh one per call, each given the same series."""
    parameters = SimulationParameters.one_day_only(2021, seconds_per_timestep)
    prepared = series(parameters.timesteps, seconds_per_timestep, seed, unusual)

    def make() -> Occupancy:
        config = dataclasses.replace(UtspLpgConnectorConfig.preset_couple_both_at_work("Occupancy"), predictive_control=predictive_control)
        occupancy: Occupancy = Occupancy(SimulationParameters.one_day_only(2021, seconds_per_timestep), config)
        for name, values in prepared.items():  # what build leaves, from the harness's series instead of CHR01's
            setattr(occupancy, name, list(values))
        return occupancy

    return make


#: The configurations every case runs in.
CONFIGURATIONS: Dict[str, Callable[[], Occupancy]] = {
    "couple_900s": connector_factory(),
    "couple_60s": connector_factory(seconds_per_timestep=60, seed=2),
    "couple_3600s": connector_factory(seconds_per_timestep=3600, seed=3),
    "unusual_900s": connector_factory(seed=4, unusual=True),
    "unusual_60s": connector_factory(seconds_per_timestep=60, seed=5, unusual=True),
}


def length_of(configuration: str) -> int:
    """The run's timesteps in a configuration."""
    return int(CONFIGURATIONS[configuration]().my_simulation_parameters.timesteps)


def warm_water(rng: random.Random) -> Dict[str, float]:
    """The storage's supply: before it has published (zeros), a usual one, or an unusual one, never at the return's
    temperature."""
    return {
        Occupancy.WW_MassInput: rng.choice([0.0, 0.0, 0.05, rng.uniform(0.0, 0.3)]),
        Occupancy.WW_TemperatureInput: rng.choice([0.0, 0.0, 50.0, 45.0, rng.uniform(17.0, 70.0), rng.uniform(0.0, 15.9)]),
    }


def steps_of(configuration: str, seed: int) -> List[Step]:
    """Every timestep with a warm-water supply, repeated and forced passes; the same for a seed."""
    rng = random.Random(seed)
    return [Step(warm_water(rng), force_convergence=rng.random() < 0.15, passes=rng.choice([1, 1, 2, 3]))
            for _ in range(length_of(configuration))]


@pytest.fixture(name="implementation", params=harness.IMPLEMENTATIONS)
def fixture_implementation(request: pytest.FixtureRequest) -> str:
    """The implementation under test."""
    return str(request.param)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("seed", range(3))
def test_every_timestep_agrees_with_python(implementation: str, configuration: str, seed: int) -> None:
    """The whole day with the warm water wired: each output is its series' value, the energy and the difference
    derived from them."""
    result = harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, steps_of(configuration, seed))
    occupancy = CONFIGURATIONS[configuration]()
    for timestep, outputs in enumerate(result.outputs):
        electricity = occupancy.electricity_consumption[timestep]
        if math.isnan(electricity) or math.isnan(occupancy.heating_by_devices[timestep]):
            continue
        assert outputs[Occupancy.ElectricalPowerConsumption] == electricity
        assert outputs[Occupancy.ApplianceElectricityNotReleasedIndoorsInWatt] == electricity - occupancy.heating_by_devices[timestep]


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("unconnected", [(Occupancy.WW_MassInput, Occupancy.WW_TemperatureInput), (Occupancy.WW_MassInput,),
                                         (Occupancy.WW_TemperatureInput,)], ids=["unwired", "temperature_only", "mass_only"])
def test_warm_water_wired_in_part_or_not_agrees_with_python(implementation: str, configuration: str, unconnected: tuple) -> None:
    """Without the mass input the branch is not run; with it but without the temperature, the temperature reads 0."""
    harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, steps_of(configuration, 7), unconnected=unconnected)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("value", [math.inf, -math.inf, math.nan, 1.7e308, -1.7e308, 5e-324, -0.0])
@pytest.mark.parametrize("name", [Occupancy.WW_MassInput, Occupancy.WW_TemperatureInput])
def test_extreme_warm_water_inputs_agree_with_python(implementation: str, configuration: str, value: float, name: str) -> None:
    """A non-finite, huge, subnormal or negative-zero supply or flow is carried as Python carries it."""
    steps = steps_of(configuration, 9)
    for step in steps:
        step.inputs[name] = value
    harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, steps)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("supply", [RETURN_TEMPERATURE_IN_CELSIUS, math.nextafter(RETURN_TEMPERATURE_IN_CELSIUS, 0.0),
                                    math.nextafter(RETURN_TEMPERATURE_IN_CELSIUS, 99.0)])
def test_a_supply_at_the_return_temperature_is_refused(implementation: str, configuration: str, supply: float) -> None:
    """A supply at exactly the return's temperature raises ZeroDivisionError at the first step that draws warm water,
    in every implementation; one a bit above or below does not."""
    steps = [Step({Occupancy.WW_MassInput: 0.1, Occupancy.WW_TemperatureInput: supply}) for _ in range(length_of(configuration))]
    result = harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, steps)
    occupancy = CONFIGURATIONS[configuration]()
    draws = any(value > 0 for value in occupancy.water_consumption)
    assert (result.raised == "ZeroDivisionError") == (draws and supply == RETURN_TEMPERATURE_IN_CELSIUS)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_a_timestep_past_the_series_is_refused(implementation: str, configuration: str) -> None:
    """A step past the series' end raises, as Python's indexing does, with the warm water wired or not."""
    steps = steps_of(configuration, 11) + [Step({Occupancy.WW_MassInput: 0.1, Occupancy.WW_TemperatureInput: 50.0})]
    assert harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, steps).raised == "IndexError"
    result = harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, steps,
                                           unconnected=(Occupancy.WW_MassInput, Occupancy.WW_TemperatureInput))
    assert result.raised == "IndexError"


def test_a_forecasting_occupancy_is_refused(implementation: str) -> None:
    """An occupancy that writes the 24 h electricity forecast into the simulation repository has no twin: the twin
    refuses its hand-over with NotImplementedError. Python and the stand-in, which is Python, run it."""
    make = connector_factory(predictive_control=True)
    if implementation != "rust":
        harness.run_sequence(make, implementation, [Step({})])
        return
    with pytest.raises(ValueError, match="^NotImplementedError"):
        harness.Stepper(make(), implementation)


def recorded_traces() -> List[Path]:
    """The traces to replay: those in ``HISIM_TWIN_TRACES`` (directories, separated by the path separator) whose
    header names this twin, else ``tests/rust_twins/traces/utsp_connector/``."""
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
