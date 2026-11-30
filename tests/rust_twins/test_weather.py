"""The component harness of the weather, run as Python, as the stand-in of its twin, and as its twin.

D9 of ``roadmap/rust_ideas/renovisor_rust_engine_spec.md``, as for the other twins. Every case builds a ``Weather``
(``hisim/components/weather/weather.py``) of a real station, prepares it as a run does, steps it through a sequence of
timesteps and asserts that the implementation gives Python's outputs bit for bit (:func:`harness.assert_same_as_python`).

The weather is a whole component (D18) that reads prepared data (D19): built from its configuration and the run's
parameters, it reads the station header of its data file, hashes the file's contents, computes the key of the processed
series (:class:`hisim.caching.keys.CacheKey`, from the producer manifest the build embeds) and reads that entry from the
run's cache directories, in their order. Python's preparation fills a missing entry before the twin is built, so every
case below finds its entry; a twin built from a hand-over whose entry is missing refuses, naming the key Python would
file it under (:func:`test_a_missing_entry_is_refused_naming_its_key`), and so does a twin whose entry lacks its
metadata, which Python would discard.

The step reads no input: it publishes row ``window_offset_in_timesteps + timestep`` of its twelve series, the pressure
times 100, once per timestep; a second pass of the same timestep and a forced pass set nothing. The configurations
(:data:`CONFIGURATIONS`) cover every data source the repository ships (the DWD test reference years of 1995-2012 and
2015-2045, the hourly and the 15-minute NSRDB, the 10- and 15-minute DWD exports, an EPW file), steps of 60 s to 3600 s,
windows from 1 January and from later days, a leap day, the year's last day and two cache directories of which only the
second holds the entry. The cases: every timestep in order, repeated and forced passes, timesteps out of order and
repeated, timesteps past the window (the next rows of the series, then Python's ``IndexError`` past its end), a
forecasting weather, which the twin refuses, and the missing entries. Recorded traces (the directories
``HISIM_TWIN_TRACES`` names) are replayed in order from the run's first timestep.
"""

import dataclasses
import datetime
import json
import math
import os
import random
import shutil
import struct
import tempfile
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import pytest

from hisim import utils
from hisim.components.weather.calculation import WeatherDataSourceEnum, get_coordinates
from hisim.components.weather.config import LocationEnum, WeatherConfig
from hisim.components.weather.weather import Weather
from hisim.rust_engine import trace, twins
from hisim.sim_repository import SimRepository
from hisim.simulationparameters import SimulationParameters
from tests.rust_twins import harness
from tests.rust_twins.harness import Step

pytestmark = pytest.mark.base

TWIN = "weather"

WEATHER_DIRECTORY = os.path.join(utils.get_input_directory(), "weather")


def station(location: LocationEnum) -> Callable[[], WeatherConfig]:
    """The weather of a catalogue station, with its shipped data set and reader."""
    return lambda: WeatherConfig.for_location("Weather", location, heating_reference_temperature_in_celsius=-7.0)


def data_file(relative_path: str, data_source: WeatherDataSourceEnum) -> Callable[[], WeatherConfig]:
    """The weather of a data file the catalogue does not name, by its path below ``hisim/inputs/weather``."""
    return lambda: WeatherConfig.for_data_file("Weather", os.path.join(WEATHER_DIRECTORY, relative_path), data_source,
                                               heating_reference_temperature_in_celsius=-7.0)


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
    return (tempfile.mkdtemp(prefix="weather_harness_empty_cache_"), *default_cache_directories())


def weather_factory(config: Callable[[], WeatherConfig], parameters: Callable[[], SimulationParameters],
                    predictive_control: bool = False) -> Callable[[], Weather]:
    """A factory of weathers of one configuration, a fresh one per call; the harness prepares it as a run does."""

    def make() -> Weather:
        weather_config = config()
        if predictive_control:
            weather_config = dataclasses.replace(weather_config, predictive_control=True)
        weather: Weather = Weather(parameters(), weather_config)
        weather.set_sim_repo(SimRepository())
        return weather

    return make


#: The configurations every case runs in.
CONFIGURATIONS: Dict[str, Callable[[], Weather]] = {
    "aachen_try_jan_1_900s": weather_factory(station(LocationEnum.AACHEN), window(datetime.date(2021, 1, 1), 1, 900)),
    "aachen_try_jan_1_60s": weather_factory(station(LocationEnum.AACHEN), window(datetime.date(2021, 1, 1), 1, 60)),
    "aachen_try_jul_week_3600s": weather_factory(station(LocationEnum.AACHEN), window(datetime.date(2021, 7, 1), 7, 3600)),
    "aachen_try_dec_31_900s": weather_factory(station(LocationEnum.AACHEN), window(datetime.date(2021, 12, 31), 1, 900)),
    "bremerhaven_try_2045_mar_15_900s": weather_factory(station(LocationEnum.BREMERHAVEN), window(datetime.date(2021, 3, 15), 2, 900)),
    "madrid_nsrdb_jun_1_900s": weather_factory(station(LocationEnum.MADRID), window(datetime.date(2021, 6, 1), 1, 900)),
    "paris_nsrdb_15min_jan_1_900s": weather_factory(station(LocationEnum.FR), window(datetime.date(2021, 1, 1), 1, 900)),
    "aachen_dwd_10min_feb_2_600s": weather_factory(
        data_file("dwd_10min_data/dwd_10min_2021-2022_AACHEN_6.08_50.77.csv", WeatherDataSourceEnum.DWD_10MIN),
        window(datetime.date(2021, 2, 2), 1, 600)),
    "duesseldorf_dwd_15min_leap_day_900s": weather_factory(
        data_file("dwd_15min_data/dwd_15min_2024_Duesseldorf_6.7686_51.2960.csv", WeatherDataSourceEnum.DWD_15MIN),
        window(datetime.date(2024, 2, 29), 1, 900)),
    "denver_epw_oct_10_3600s": weather_factory(station(LocationEnum.DENVER_INTL_AP), window(datetime.date(2021, 10, 10), 1, 3600)),
    "aachen_try_second_cache_directory_900s": weather_factory(
        station(LocationEnum.AACHEN), window(datetime.date(2021, 1, 1), 1, 900, cache_directories=empty_then_default)),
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
    """The whole window, one pass a step: each output is its series' row of the timestep, the pressure in pascal."""
    result = harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, every_timestep(configuration))
    weather = CONFIGURATIONS[configuration]()
    weather.i_prepare_simulation()
    offset = weather.window_offset_in_timesteps
    for timestep, outputs in enumerate(result.outputs):
        expected = weather.temperature_list[offset + timestep]
        assert outputs[Weather.TemperatureOutside] == expected or math.isnan(expected)
        pressure = weather.pressure_list[offset + timestep] * 100
        assert outputs[Weather.Pressure] == pressure or math.isnan(pressure)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("seed", range(2))
def test_repeated_and_forced_passes_agree_with_python(implementation: str, configuration: str, seed: int) -> None:
    """Several passes a step, some forced: only a step's first free pass publishes, a later pass sets nothing."""
    rng = random.Random(seed)
    steps = [Step({}, force_convergence=rng.random() < 0.3, passes=rng.choice([1, 2, 3, 5])) for _ in range(window_length(configuration))]
    result = harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, steps)
    for step, outputs in zip(steps, result.outputs):
        if step.passes > 1 or step.force_convergence:
            assert all(math.isnan(value) for value in outputs.values())


def run_calls(make: Callable[[], Weather], implementation: str,
              calls: Sequence[Tuple[int, bool, int]]) -> Tuple[List[Dict[str, float]], Optional[str]]:
    """Step a weather through ``(timestep, force_convergence, passes)`` calls, timesteps in any order, and return the
    outputs of every call and the exception class name a call raised, which ends the calls."""
    stepper = harness.Stepper(make(), implementation)
    outputs: List[Dict[str, float]] = []
    for timestep, force_convergence, passes in calls:
        try:
            outputs.append(stepper.step(timestep, {}, force_convergence, passes))
        except ValueError as error:
            prefix = str(error).split(":", 1)[0]
            return outputs, prefix if implementation != "python" and prefix.isidentifier() else type(error).__name__
        except Exception as error:  # pylint: disable=broad-except
            return outputs, type(error).__name__
    return outputs, None


def same_bits(a: float, b: float) -> bool:
    """Whether two floats are the same, NaN being the same as NaN."""
    return (math.isnan(a) and math.isnan(b)) or struct.pack("<d", a) == struct.pack("<d", b)


def assert_same_calls(configuration: str, implementation: str, calls: Sequence[Tuple[int, bool, int]]) -> Optional[str]:
    """Run the calls on Python and the implementation, assert the same outputs and refusal; return the refusal."""
    expected, expected_raised = run_calls(CONFIGURATIONS[configuration], "python", calls)
    got, raised = run_calls(CONFIGURATIONS[configuration], implementation, calls)
    assert raised == expected_raised, f"python raised {expected_raised}, {implementation} raised {raised}"
    assert len(got) == len(expected)
    for call, (want, have) in enumerate(zip(expected, got)):
        differing = [name for name in want if not same_bits(want[name], have[name])]
        assert not differing, f"call {call} {calls[call]}: {[(name, want[name], have[name]) for name in differing]}"
    return raised


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("seed", range(3))
def test_timesteps_out_of_order_agree_with_python(implementation: str, configuration: str, seed: int) -> None:
    """Timesteps in any order, the same one in consecutive steps, forced first passes: the step publishes at a timestep
    other than the last it published, and a forced pass neither publishes nor counts as published."""
    rng = random.Random(seed)
    length = window_length(configuration)
    calls: List[Tuple[int, bool, int]] = []
    for _ in range(80):
        timestep = rng.choice([rng.randrange(length), calls[-1][0] if calls else 0, 0, length - 1])
        calls.append((timestep, rng.random() < 0.25, rng.choice([1, 1, 2])))
    assert_same_calls(configuration, implementation, calls)


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_timesteps_past_the_window_agree_with_python(implementation: str, configuration: str) -> None:
    """Past the window the step reads the series' next rows, as Python's indexing does, until the series ends; the
    windows that end on 31 December end with their series, so their first step past the window raises IndexError."""
    length = window_length(configuration)
    calls = [(timestep, False, 1) for timestep in range(length - 2, length + 4)]
    raised = assert_same_calls(configuration, implementation, calls)
    if configuration == "aachen_try_dec_31_900s":
        assert raised == "IndexError"


def test_a_forecasting_weather_is_refused(implementation: str) -> None:
    """A weather that writes the 24 h forecast into the simulation repository has no twin: the twin refuses its
    hand-over with NotImplementedError. Python and the stand-in, which is Python, run it."""
    make = weather_factory(station(LocationEnum.AACHEN), window(datetime.date(2021, 1, 1), 1, 900), predictive_control=True)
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


def python_digest(weather: Weather) -> str:
    """The digest of the key Python files the weather's processed series under."""
    location = get_coordinates(filepath=weather.weather_config.source_path, source_enum=weather.weather_config.data_source)
    return weather.series_cache_key(weather.build_calculation_inputs(location)).digest


def unprepared_weather(configuration: str, cache_directory: Path) -> Weather:
    """A weather of a configuration whose run reads only ``cache_directory``, not prepared, so nothing fills it."""
    weather = CONFIGURATIONS[configuration]()
    weather.my_simulation_parameters.cache_directories = [str(cache_directory)]
    return weather


@pytest.mark.parametrize("configuration", ["aachen_try_jan_1_900s", "madrid_nsrdb_jun_1_900s", "denver_epw_oct_10_3600s",
                                           "aachen_try_second_cache_directory_900s"])
def test_the_published_key_digest_is_pythons(implementation: str, configuration: str) -> None:
    """D20: the weather publishes the digest of its series' key under ``weather_series_artifact_key``, which the PV and
    the building put into their own keys. Every implementation publishes Python's digest; attaching a twin that
    published another would refuse (:func:`hisim.rust_engine.twins.publish`)."""
    stepper = harness.Stepper(CONFIGURATIONS[configuration](), implementation)
    weather = stepper.component
    expected = python_digest(weather)
    assert weather.simulation_repository.get_entry(Weather.SERIES_ARTIFACT_KEY) == expected
    if implementation != "python":
        assert json.loads(weather.rust_twin.twin.published()) == {Weather.SERIES_ARTIFACT_KEY: expected}


@pytest.mark.parametrize("configuration", ["aachen_try_jan_1_900s", "madrid_nsrdb_jun_1_900s", "denver_epw_oct_10_3600s"])
def test_a_missing_entry_is_refused_naming_its_key(implementation: str, configuration: str, tmp_path: Path) -> None:
    """A twin whose cache directories hold no entry of its series refuses, naming the digest of the key Python files
    the series under: the twin computes Python's key. Python and the stand-in compute the series instead."""
    if implementation != "rust":
        pytest.skip("Python and its stand-in compute a missing series")
    weather = unprepared_weather(configuration, tmp_path)
    module = rust_module()
    with pytest.raises(ValueError) as refusal:
        module.Twin(twins.handover_json(twins.TWINS[TWIN].handover(weather)))  # type: ignore[attr-defined]
    assert python_digest(weather) in str(refusal.value)


def test_an_entry_without_its_metadata_is_refused(implementation: str, tmp_path: Path) -> None:
    """An entry whose ``.meta`` companion is missing is not shown to belong to its key: Python discards and recomputes
    it, the twin refuses it as missing, deleting nothing."""
    if implementation != "rust":
        pytest.skip("Python and its stand-in recompute an entry they cannot validate")
    prepared = CONFIGURATIONS["aachen_try_jan_1_900s"]()
    prepared.i_prepare_simulation()
    digest = python_digest(prepared)
    source = next(Path(directory) / f"weather_series_{digest}.cache" for directory in default_cache_directories()
                  if (Path(directory) / f"weather_series_{digest}.cache").is_file())
    shutil.copy(source, tmp_path / source.name)
    weather = unprepared_weather("aachen_try_jan_1_900s", tmp_path)
    module = rust_module()
    with pytest.raises(ValueError) as refusal:
        module.Twin(twins.handover_json(twins.TWINS[TWIN].handover(weather)))  # type: ignore[attr-defined]
    assert digest in str(refusal.value)
    assert (tmp_path / source.name).is_file()


def recorded_traces() -> List[Path]:
    """The traces to replay: those in ``HISIM_TWIN_TRACES`` (directories, separated by the path separator) whose
    header names this twin, else ``tests/rust_twins/traces/weather/``."""
    directories = [Path(d) for d in os.environ.get("HISIM_TWIN_TRACES", "").split(os.pathsep) if d]
    paths = sorted(path for directory in directories or [Path(__file__).parent / "traces" / TWIN] for path in directory.glob("*.jsonl.gz"))
    return [path for path in paths if next(trace.read(path)).get("handover", {}).get("twin") == TWIN]


TRACES = recorded_traces()


@pytest.mark.parametrize("path", TRACES, ids=[path.name for path in TRACES])
def test_recorded_traces_replay(implementation: str, path: Path) -> None:
    """A recorded run, replayed in order from its first timestep on the weather built from its hand-over, gives the
    recorded outputs."""
    result = harness.replay_recorded_trace(path, implementation)
    assert result.passed, f"{result.mismatching_calls} of {result.calls} calls disagree: {result.mismatches[:3]}"
