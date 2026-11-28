"""The component harness of the weather, run as Python, as its twin's stand-in and as its twin.

D9 of ``roadmap/rust_ideas/renovisor_rust_engine_spec.md``, as for the other twins. Every case steps a ``Weather``
(``hisim/components/weather/weather.py``) through a sequence of timesteps and asserts that the implementation gives
Python's outputs bit for bit (:func:`harness.assert_same_as_python`).

The step reads no input: it publishes row ``window_offset_in_timesteps + timestep`` of its twelve prepared series, the
pressure times 100, once per timestep; a second pass of the same timestep and a forced pass set nothing. A real
preparation reads the weather file or its cache, so the harness gives every weather its series instead
(:func:`weather_factory`): a smooth day of each quantity, and in some configurations NaN, huge, subnormal and negative
values and zeros of both signs, which a real series does not hold but the step must carry as Python does. The run's
window always ends at the series' end, so a timestep past the window is past the series too and both refuse it. The
cases cover the configurations (:data:`CONFIGURATIONS`: 60 s, 900 s and 3600 s, windows from row 0 and from later
rows), every timestep in order, repeated and forced passes, timesteps out of order and repeated across steps
(:func:`run_calls`), a timestep past the window, and a forecasting weather, which the twin refuses. Recorded traces
(``tests/rust_twins/traces/weather/``, or the directories ``HISIM_TWIN_TRACES`` names) are replayed as well.
"""

import dataclasses
import math
import os
import random
import struct
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import pytest

from hisim.components.weather.config import WeatherConfig
from hisim.components.weather.weather import Weather
from hisim.rust_engine import standin, trace, twins
from hisim.simulationparameters import SimulationParameters
from tests.rust_twins import harness
from tests.rust_twins.harness import Step

pytestmark = pytest.mark.base

TWIN = "weather"

#: Each series' attribute, with the range of its smooth day: (attribute, mean, amplitude).
SMOOTH_DAYS = {
    "temperature_list": (4.0, 6.0),
    "dni_list": (180.0, 180.0),
    "dniextra_list": (1360.0, 40.0),
    "dhi_list": (60.0, 60.0),
    "ghi_list": (150.0, 150.0),
    "altitude_list": (0.0, 35.0),
    "azimuth_list": (180.0, 90.0),
    "apparent_zenith_list": (90.0, 35.0),
    "wind_speed_list": (3.5, 2.0),
    "pressure_list": (1013.25, 8.0),
    "daily_average_outside_temperature_list_in_celsius": (4.0, 0.0),
    "relative_humidity_list_in_percent": (75.0, 15.0),
}

#: Unusual values at fixed rows of a series, in the configurations that ask for them: NaN, huge (the pressure's
#: product by 100 overflows to an infinity), subnormal, negative and zeros of both signs. No infinite value: the
#: hand-over's strict JSON carries a non-finite value as null, which a series reads back as NaN.
UNUSUAL_VALUES = [math.nan, 1.7e308, -1.7e308, 5e-324, -5e-324, -0.0, 0.0, 1e-300, -273.15, 123456789.123456789]


def series(length: int, seconds_per_timestep: int, seed: int, unusual: bool) -> Dict[str, List[float]]:
    """Twelve series of ``length`` rows: a smooth day of each quantity with a little noise, and with ``unusual`` the
    values of :data:`UNUSUAL_VALUES` in the series' last rows, each series its own permutation of them."""
    rng = random.Random(seed)
    result: Dict[str, List[float]] = {}
    for name, (mean, amplitude) in SMOOTH_DAYS.items():
        values = []
        for row in range(length):
            hour = (row * seconds_per_timestep / 3600.0) % 24.0
            values.append(mean + amplitude * math.sin(math.pi * (hour - 9.0) / 12.0) + rng.uniform(-0.01, 0.01) * amplitude)
        result[name] = values
    if unusual:
        for values in result.values():
            for row, value in zip(range(length - 1, -1, -1), rng.sample(UNUSUAL_VALUES, len(UNUSUAL_VALUES))):
                values[row] = value
    return result


def weather_factory(*, seconds_per_timestep: int = 900, rows_before_the_window: int = 0, seed: int = 1,
                    unusual: bool = False, predictive_control: bool = False) -> Callable[[], Weather]:
    """A factory of weathers of one configuration, a fresh one per call, each prepared with the same series.

    The run is one day (``SimulationParameters.one_day_only``); the series hold ``rows_before_the_window`` rows before
    the window and end where the window ends.
    """
    parameters = SimulationParameters.one_day_only(2021, seconds_per_timestep)
    length = rows_before_the_window + parameters.timesteps
    prepared = series(length, seconds_per_timestep, seed, unusual)
    if unusual:  # put the unusual values inside the window, where the step reads them
        for values in prepared.values():
            values[rows_before_the_window:rows_before_the_window + len(UNUSUAL_VALUES)] = values[length - len(UNUSUAL_VALUES):]

    def make() -> Weather:
        config = dataclasses.replace(WeatherConfig.preset_aachen("Weather"), predictive_control=predictive_control)
        weather: Weather = Weather(SimulationParameters.one_day_only(2021, seconds_per_timestep), config)

        def prepare() -> None:  # what i_prepare_simulation leaves, without the weather file and the cache
            for name, values in prepared.items():
                setattr(weather, name, list(values))
            weather.window_offset_in_timesteps = rows_before_the_window

        weather.i_prepare_simulation = prepare  # type: ignore[method-assign]
        return weather

    return make


#: The configurations every case runs in.
CONFIGURATIONS: Dict[str, Callable[[], Weather]] = {
    "from_row_0_900s": weather_factory(),
    "from_row_0_60s": weather_factory(seconds_per_timestep=60, seed=2),
    "from_row_96_900s": weather_factory(rows_before_the_window=96, seed=3),
    "from_row_100_3600s": weather_factory(seconds_per_timestep=3600, rows_before_the_window=100, seed=4),
    "unusual_from_row_0_900s": weather_factory(seed=5, unusual=True),
    "unusual_from_row_7_60s": weather_factory(seconds_per_timestep=60, rows_before_the_window=7, seed=6, unusual=True),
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


def test_the_hand_over_names_every_series_the_step_reads() -> None:
    """The twin module's list of series is the class's, which it does not import."""
    assert sorted(twins.WEATHER_SERIES) == sorted(set(Weather.LIST_ATTRIBUTE_PER_COLUMN.values()))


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
@pytest.mark.parametrize("seed", range(3))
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


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
@pytest.mark.parametrize("seed", range(4))
def test_timesteps_out_of_order_agree_with_python(implementation: str, configuration: str, seed: int) -> None:
    """Timesteps in any order, the same one in consecutive steps, forced first passes: the step publishes at a timestep
    other than the last it published, and a forced pass neither publishes nor counts as published."""
    rng = random.Random(seed)
    length = window_length(configuration)
    calls: List[Tuple[int, bool, int]] = []
    for _ in range(80):
        timestep = rng.choice([rng.randrange(length), calls[-1][0] if calls else 0, 0, length - 1])
        calls.append((timestep, rng.random() < 0.25, rng.choice([1, 1, 2])))
    expected, expected_raised = run_calls(CONFIGURATIONS[configuration], "python", calls)
    got, raised = run_calls(CONFIGURATIONS[configuration], implementation, calls)
    assert raised == expected_raised
    for call, (want, have) in enumerate(zip(expected, got)):
        differing = [name for name in want if not same_bits(want[name], have[name])]
        assert not differing, f"call {call} {calls[call]}: {[(name, want[name], have[name]) for name in differing]}"


@pytest.mark.parametrize("configuration", sorted(CONFIGURATIONS))
def test_a_timestep_past_the_window_is_refused(implementation: str, configuration: str) -> None:
    """A step past the window, which ends at the series' end, raises, as Python's indexing does."""
    result = harness.assert_same_as_python(CONFIGURATIONS[configuration], implementation, every_timestep(configuration) + [Step({})])
    assert result.raised == "IndexError"


def test_a_forecasting_weather_is_refused(implementation: str) -> None:
    """A weather that writes the 24 h forecast into the simulation repository has no twin: the twin refuses its
    hand-over with NotImplementedError. Python and the stand-in, which is Python, run it."""
    make = weather_factory(predictive_control=True)
    if implementation != "rust":
        harness.run_sequence(make, implementation, [Step({})])
        return
    with pytest.raises(ValueError, match="^NotImplementedError"):
        harness.Stepper(make(), implementation)


def recorded_traces() -> List[Path]:
    """The traces to replay: those in ``HISIM_TWIN_TRACES`` (directories, separated by the path separator) whose
    header names this twin, else ``tests/rust_twins/traces/weather/``."""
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
