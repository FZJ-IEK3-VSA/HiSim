"""The component harness of the PV system, run as Python, as the stand-in of its twin, and as its twin.

D9 of ``roadmap/rust_ideas/renovisor_rust_engine_spec.md``, as for the other twins. Every case builds a ``PVSystem``
(``hisim/components/generic_pv_system/pv_system.py``) beside a real ``Weather`` that shares its simulation repository,
prepares both as a run does (the weather first), steps the PV through a sequence of timesteps and asserts that the
implementation gives Python's outputs bit for bit (:func:`harness.assert_same_as_python`).

The PV system is a whole component (D18) that reads prepared data (D19) and a value another component publishes (D20):
built from its configuration, the run's parameters and the weather's key digest, which its hand-over carries as the
simulation repository entry ``weather_series_artifact_key``, it hashes its module and inverter databases, computes the
key of its series (:class:`hisim.components.generic_pv_system.calculation.PvSeriesInputs`, the weather's digest inside)
and reads that entry from the run's cache directories, in their order. Python's preparation fills a missing entry
before the twin is built, so every case below finds its entry; a twin whose cache directories hold no entry refuses,
naming the digest Python files the series under (:func:`test_a_missing_entry_is_refused_naming_its_key`), and so does
one whose entry lacks its metadata, or one handed another weather's digest.

The step reads no input: it multiplies the ratios of its timestep by the peak power and splits the inverter's loss by
the installation location. The configurations (:data:`CONFIGURATIONS`) cover the preset's CEC module and inverter and
the Sandia pair, with and without the inverter, three powers, the three installation locations, tilts and azimuths,
steps of 60 s to 3600 s, windows from 1 January and from later days, two stations and two cache directories of which
only the second holds the entry. The cases: every timestep in order, repeated and forced passes, inputs not read, a
timestep past the series (Python's ``IndexError``), a forecasting PV system, which the twin refuses, and the missing
entries. Recorded traces (the directories ``HISIM_TWIN_TRACES`` names) are replayed in order from the run's first
timestep.
"""

import dataclasses
import datetime
import math
import os
import random
import shutil
import tempfile
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import pytest

from hisim import loadtypes as lt
from hisim.components.generic_pv_system.calculation import PVLibModuleAndInverterEnum
from hisim.components.generic_pv_system.config import PVSystemConfig
from hisim.components.generic_pv_system.pv_system import PVSystem
from hisim.components.weather.config import LocationEnum, WeatherConfig
from hisim.components.weather.weather import Weather
from hisim.rust_engine import trace, twins
from hisim.sim_repository import SimRepository
from hisim.simulationparameters import SimulationParameters
from tests.rust_twins import harness
from tests.rust_twins.harness import Step

pytestmark = pytest.mark.base

TWIN = "pv_system"


def window(start: datetime.date, days: int, seconds_per_timestep: int,
           cache_directories: Optional[Callable[[], Sequence[str]]] = None) -> Callable[[], SimulationParameters]:
    """The run's parameters: ``days`` days from ``start`` at the given step, and the cache directories when given."""

    def make() -> SimulationParameters:
        begin = datetime.datetime(start.year, start.month, start.day)
        return SimulationParameters(begin, begin + datetime.timedelta(days=days), seconds_per_timestep,
                                    cache_directories=None if cache_directories is None else list(cache_directories()))

    return make


def default_cache_directories() -> Tuple[str, ...]:
    """The cache directories a run without its own list reads: ``HISIM_CACHE_DIRECTORIES``, else the default one."""
    return SimulationParameters.one_day_only(2021, 900).cache_locations().directories


def empty_then_default() -> Tuple[str, ...]:
    """A new, empty temporary cache directory, then the default ones: Python finds the entry in the second (or, on a
    cold cache, files it in the first), and so must the twin."""
    return (tempfile.mkdtemp(prefix="pv_harness_empty_cache_"), *default_cache_directories())


def sandia(config: PVSystemConfig) -> PVSystemConfig:
    """The Sandia module and inverter pair of ``tests/test_controller_l2_energy_management_system.py``."""
    return dataclasses.replace(config, module_name="Hanwha HSL60P6-PA-4-250T [2013]",
                               module_database=PVLibModuleAndInverterEnum.SANDIA_MODULE_DATABASE,
                               inverter_name="ABB__MICRO_0_25_I_OUTD_US_208_208V__CEC_2014_",
                               inverter_database=PVLibModuleAndInverterEnum.SANDIA_INVERTER_DATABASE)


def pv_system_factory(parameters: Callable[[], SimulationParameters], *, location: LocationEnum = LocationEnum.AACHEN,
                      power_in_watt: float = 8000.0,
                      installation: lt.InstallationLocation = lt.InstallationLocation.UNHEATED_SPACE,
                      tilt: float = 30.0, azimuth: float = 180.0, integrate_inverter: bool = True,
                      modules: Callable[[PVSystemConfig], PVSystemConfig] = lambda config: config,
                      predictive_control: bool = False) -> Callable[[], PVSystem]:
    """A factory of PV systems of one configuration, a fresh one per call, beside a weather of the same run whose
    preparation has published its key digest and series into the repository the two share."""

    def make() -> PVSystem:
        run = parameters()
        repository = SimRepository()
        weather = Weather(run, WeatherConfig.for_location("Weather", location, heating_reference_temperature_in_celsius=-7.0))
        weather.set_sim_repo(repository)
        weather.i_prepare_simulation()
        config = dataclasses.replace(PVSystemConfig.preset_rooftop("PVSystem"), power_in_watt=power_in_watt,
                                     installation_location=installation, weather_identity=location.name, tilt=tilt,
                                     azimuth=azimuth, integrate_inverter=integrate_inverter,
                                     predictive_control=predictive_control,
                                     prediction_horizon=24 * 3600 if predictive_control else None)
        system: PVSystem = PVSystem(run, modules(config))
        system.set_sim_repo(repository)
        return system

    return make


#: The configurations every case runs in.
CONFIGURATIONS: Dict[str, Callable[[], PVSystem]] = {
    "8kwp_unheated_jan_1_900s": pv_system_factory(window(datetime.date(2021, 1, 1), 1, 900)),
    "8kwp_unheated_jun_14_60s": pv_system_factory(window(datetime.date(2021, 6, 14), 1, 60)),
    "odd_power_heated_zone_jul_2days_900s": pv_system_factory(
        window(datetime.date(2021, 7, 5), 2, 900), power_in_watt=6527.8125, installation=lt.InstallationLocation.HEATED_ZONE),
    "small_outdoors_east_steep_oct_3600s": pv_system_factory(
        window(datetime.date(2021, 10, 4), 3, 3600), power_in_watt=435.0, installation=lt.InstallationLocation.OUTDOORS,
        tilt=55.0, azimuth=90.0),
    "without_inverter_mar_15_900s": pv_system_factory(window(datetime.date(2021, 3, 15), 1, 900), integrate_inverter=False),
    "sandia_west_flat_may_900s": pv_system_factory(
        window(datetime.date(2021, 5, 3), 1, 900), power_in_watt=5000.0, tilt=10.0, azimuth=270.0, modules=sandia),
    "madrid_south_aug_900s": pv_system_factory(window(datetime.date(2021, 8, 2), 1, 900), location=LocationEnum.MADRID,
                                               power_in_watt=10000.0),
    "dec_31_60s": pv_system_factory(window(datetime.date(2021, 12, 31), 1, 60), installation=lt.InstallationLocation.HEATED_ZONE),
    "second_cache_directory_900s": pv_system_factory(window(datetime.date(2021, 1, 1), 1, 900, cache_directories=empty_then_default)),
}


def window_length(configuration: str) -> int:
    """The run's timesteps in a configuration."""
    return int(CONFIGURATIONS[configuration]().my_simulation_parameters.timesteps)


def every_timestep(configuration: str, passes: int = 1) -> List[Step]:
    """Every timestep of the window in order, each with the given number of passes."""
    return [Step({}, passes=passes) for _ in range(window_length(configuration))]


@pytest.fixture(name="implementation", params=harness.IMPLEMENTATIONS)
def fixture_implementation(request: pytest.FixtureRequest) -> str:
    """The implementation under test."""
    return str(request.param)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_every_timestep_agrees_with_python(implementation: str, configuration: str) -> None:
    """The whole window, one pass a step: the AC output is the ratio times the peak power, and the inverter's loss
    goes to the heated zone or to the outside by the installation location."""
    result = harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, every_timestep(configuration))
    system = CONFIGURATIONS[configuration]()
    system.i_prepare_simulation()
    heated = system.installation_location.releases_into_heated_zone
    for timestep, outputs in enumerate(result.outputs):
        ac = system.ac_power_ratios_for_all_timesteps_output[timestep] * system.peak_power_in_watt
        assert outputs[PVSystem.ElectricityOutput] == ac
        loss = outputs[PVSystem.DcPowerInWatt] - ac
        released = (outputs[PVSystem.HeatToHeatedZoneInWatt], outputs[PVSystem.HeatLossInWatt])
        assert released == ((loss, 0.0) if heated else (0.0, loss)) or math.isnan(loss)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("seed", range(2))
def test_repeated_and_forced_passes_agree_with_python(implementation: str, configuration: str, seed: int) -> None:
    """Every timestep with several passes, some forced: the step ignores ``force_convergence`` and every pass agrees."""
    rng = random.Random(seed)
    steps = [Step({}, force_convergence=rng.random() < 0.3, passes=rng.choice([1, 2, 3, 5])) for _ in range(window_length(configuration))]
    harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, steps)


@pytest.mark.parametrize("configuration", ["8kwp_unheated_jan_1_900s", "sandia_west_flat_may_900s"])
def test_inputs_are_not_read(implementation: str, configuration: str) -> None:
    """The weather inputs are wired but not read: any values, or none connected, give the same outputs."""
    rng = random.Random(7)
    names = [component_input.field_name for component_input in CONFIGURATIONS[configuration]().inputs]
    steps = [Step({name: rng.choice([0.0, rng.uniform(-50.0, 1200.0), math.nan]) for name in names})
             for _ in range(window_length(configuration))]
    harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, steps)
    harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, every_timestep(configuration),
                                  unconnected=tuple(names))


@pytest.mark.parametrize("configuration", ["8kwp_unheated_jan_1_900s", "dec_31_60s"])
def test_a_timestep_past_the_series_is_refused(implementation: str, configuration: str) -> None:
    """The series holds one value per timestep of the run: a step past its end raises, as Python's indexing does."""
    result = harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation,
                                           every_timestep(configuration) + [Step({})])
    assert result.raised == "IndexError"


def test_a_forecasting_pv_system_is_refused(implementation: str) -> None:
    """A PV system that writes its forecast into the simulation repository every step has no whole twin: the twin
    refuses its hand-over with NotImplementedError. Python and the stand-in, which is Python, run it."""
    make = pv_system_factory(window(datetime.date(2021, 1, 1), 1, 900), predictive_control=True)
    if implementation != "rust":
        harness.run_sequence(make, implementation, [Step({})])
        return
    with pytest.raises(ValueError, match="^NotImplementedError"):
        harness.Stepper(make(), implementation)


def rust_module() -> object:
    """The Rust twin's module; the case is skipped when it is not built, unless ``HISIM_TWIN_REQUIRED`` is set."""
    if os.environ.get(harness.TWIN_REQUIRED_VARIABLE):
        return __import__(twins.TWINS[TWIN].module)
    return pytest.importorskip(twins.TWINS[TWIN].module)


def python_digest(system: PVSystem) -> str:
    """The digest of the key Python files the PV system's series under, from the file name of its entry."""
    name = Path(system.cache_entry(system.build_calculation_inputs()).path).name
    return name[: -len(".cache")].rsplit("_", 1)[1]


def unprepared_system(configuration: str, cache_directory: Path) -> PVSystem:
    """A PV system of a configuration whose run reads only ``cache_directory`` from now on (its weather prepared before
    with the run's own directories), not prepared itself, so nothing fills it."""
    system = CONFIGURATIONS[configuration]()
    system.my_simulation_parameters.cache_directories = [str(cache_directory)]
    return system


def refusal_of(system: PVSystem) -> str:
    """The message of the Rust twin's refusal to be built from the system's hand-over."""
    module = rust_module()
    with pytest.raises(ValueError) as refusal:
        module.Twin(twins.handover_json(twins.TWINS[TWIN].handover(system)))  # type: ignore[attr-defined]
    return str(refusal.value)


@pytest.mark.parametrize("configuration", ["8kwp_unheated_jan_1_900s", "sandia_west_flat_may_900s", "without_inverter_mar_15_900s"])
def test_a_missing_entry_is_refused_naming_its_key(implementation: str, configuration: str, tmp_path: Path) -> None:
    """A twin whose cache directories hold no entry of its series refuses, naming the digest of the key Python files
    the series under: the twin computes Python's key. Python and the stand-in compute the series instead."""
    if implementation != "rust":
        pytest.skip("Python and its stand-in compute a missing series")
    system = unprepared_system(configuration, tmp_path)
    assert python_digest(system) in refusal_of(system)


def test_another_weathers_digest_is_another_key(implementation: str, tmp_path: Path) -> None:
    """D20: the key holds the weather's digest the hand-over carries. Handed another digest, the twin looks for
    another entry and refuses, naming the digest Python computes with that weather digest."""
    if implementation != "rust":
        pytest.skip("Python and its stand-in compute a missing series")
    system = unprepared_system("8kwp_unheated_jan_1_900s", tmp_path)
    system.simulation_repository.set_entry(Weather.SERIES_ARTIFACT_KEY, "0" * 64)
    assert python_digest(system) in refusal_of(system)


def test_an_entry_without_its_metadata_is_refused(implementation: str, tmp_path: Path) -> None:
    """An entry whose ``.meta`` companion is missing is not shown to belong to its key: Python discards and recomputes
    it, the twin refuses it as missing, deleting nothing."""
    if implementation != "rust":
        pytest.skip("Python and its stand-in recompute an entry they cannot validate")
    prepared = CONFIGURATIONS["8kwp_unheated_jan_1_900s"]()
    prepared.i_prepare_simulation()
    digest = python_digest(prepared)
    source = next(Path(directory) / f"pv_series_{digest}.cache" for directory in default_cache_directories()
                  if (Path(directory) / f"pv_series_{digest}.cache").is_file())
    shutil.copy(source, tmp_path / source.name)
    system = unprepared_system("8kwp_unheated_jan_1_900s", tmp_path)
    assert digest in refusal_of(system)
    assert (tmp_path / source.name).is_file()


def recorded_traces() -> List[Path]:
    """The traces to replay: those in ``HISIM_TWIN_TRACES`` (directories, separated by the path separator) whose
    header names this twin, else ``tests/rust_twins/traces/pv_system/``."""
    directories = [Path(d) for d in os.environ.get("HISIM_TWIN_TRACES", "").split(os.pathsep) if d]
    paths = sorted(path for directory in directories or [Path(__file__).parent / "traces" / TWIN] for path in directory.glob("*.jsonl.gz"))
    return [path for path in paths if next(trace.read(path)).get("handover", {}).get("twin") == TWIN]


TRACES = recorded_traces()


@pytest.mark.parametrize("path", TRACES, ids=[path.name for path in TRACES])
def test_recorded_traces_replay(implementation: str, path: Path) -> None:
    """A recorded run, replayed in order from its first timestep on the PV system built from its hand-over, gives the
    recorded outputs."""
    result = harness.replay_recorded_trace(path, implementation)
    assert result.passed, f"{result.mismatching_calls} of {result.calls} calls disagree: {result.mismatches[:3]}"
