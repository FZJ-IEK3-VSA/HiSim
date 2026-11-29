"""The series read from the weather's, the PV system's and the solar gains' cache files agree with Python's, bit for bit.

A run without Python reads the series the data sources prepare from the cache files Python writes
(``tests/rust_references/cache_readers.py``, bead 4fhq.34): the weather's, the PV system's and the building's CSV files
(4fhq.51) and the occupancy's JSON minute profiles (4fhq.52). Every case runs as each implementation:

- ``standin``: :mod:`tests.rust_references.cache_readers`, the reading in Python from the file alone;
- ``rust``: the module ``hisim_rust_cache`` (``rust/python/hisim-rust-cache``), whose functions of the same names
  and arguments are the plain crate ``rust/hisim-cache``'s. Skipped when it is not installed, unless
  ``HISIM_CACHE_READERS_REQUIRED`` is set.

``HISIM_CACHE_READERS_IMPLEMENTATIONS`` (comma separated) limits the implementations, as a gate does. Two oracles:

- the components themselves: every golden setup at 900 s and 60 s is built and prepared, which reads (or first
  writes) its cache files, and each implementation reads those files into what the components hold;
- files written as the producers write them (``DataFrame.to_csv`` with the producers' arguments, the occupancy's
  ``json.dump`` of its ``LpgMinuteProfile`` list), holding values a real series rarely does: NaN (an empty field, a
  bare ``NaN`` token), zeros of both signs, subnormal, huge and long decimals, ints, windows across the daylight-saving
  switches, read by the stand-in, which the first oracle checks against the components.
"""

import datetime
import importlib
import importlib.util
import json
import math
import os
import struct
from pathlib import Path
from typing import Any, Dict, List, Sequence

import numpy as np
import pandas as pd
import pytest

from hisim.calculation_scope import CalculationScope
from hisim.components.building.building import Building
from hisim.components.generic_pv_system.pv_system import PVSystem
from hisim.components.loadprofilegenerator_utsp_connector import LpgMinuteProfile, UtspLpgConnector
from hisim.components.weather.weather import Weather
from hisim.energy_system.executor import build_energy_system
from hisim.simulationparameters import SimulationParameters
from hisim.window_offset import WindowOffsetError
from tests.rust_references import cache_readers
from tests.test_rust_wiring import GOLDEN_SETUPS, STEP_LENGTHS_IN_SECONDS

#: The implementations every case runs as.
IMPLEMENTATIONS = tuple(name for name in os.environ.get("HISIM_CACHE_READERS_IMPLEMENTATIONS", "standin,rust").split(",") if name)

#: Set, the Rust module must be installed: a missing module fails instead of skipping.
REQUIRED_VARIABLE = "HISIM_CACHE_READERS_REQUIRED"

#: The Python module of the Rust implementation.
RUST_MODULE = "hisim_rust_cache"

#: The weather's columns in the producer's order, after its index ``standard_time``.
WEATHER_COLUMNS = list(Weather.LIST_ATTRIBUTE_PER_COLUMN)

#: Values a real series rarely holds; NaN is written as an empty field and read back as NaN.
UNUSUAL_VALUES = [math.nan, -0.0, 0.0, 5e-324, -5e-324, 1.7976931348623157e308, -1e-300, 0.30000000000000004, 123456789.12345679, 1e22, 2.5e-05]


def implementation_module(name: str) -> Any:
    """The module whose functions the implementation is."""
    if name == "standin":
        return cache_readers
    if os.environ.get(REQUIRED_VARIABLE):
        return importlib.import_module(RUST_MODULE)
    return pytest.importorskip(RUST_MODULE)


def installed_implementations() -> List[str]:
    """The implementations a test that checks all of them in one case runs: a Rust module not installed is left out,
    unless ``HISIM_CACHE_READERS_REQUIRED`` asks for it, in which case its import fails the case."""
    return [name for name in IMPLEMENTATIONS if name != "rust" or os.environ.get(REQUIRED_VARIABLE) or importlib.util.find_spec(RUST_MODULE)]


@pytest.fixture(name="implementation", params=IMPLEMENTATIONS)
def fixture_implementation(request: pytest.FixtureRequest) -> Any:
    """The module of the implementation under test."""
    return implementation_module(str(request.param))


def bits(values: Sequence[float]) -> List[int]:
    """The IEEE bits of every value, so NaN equals NaN and -0.0 differs from 0.0."""
    return [struct.unpack("<q", struct.pack("<d", value))[0] for value in values]


def assert_same_series(actual: Dict[str, List[float]], expected: Dict[str, List[float]], what: str) -> None:
    """Every series has the same names and the same values, bit for bit."""
    assert sorted(actual) == sorted(expected), what
    for name, values in expected.items():
        assert len(actual[name]) == len(values), f"{what}: {name} has {len(actual[name])} values, not {len(values)}"
        mismatches = [index for index, (a, b) in enumerate(zip(bits(actual[name]), bits(values))) if a != b]
        assert not mismatches, f"{what}: {name} differs at {len(mismatches)} rows, first {mismatches[0]}: {actual[name][mismatches[0]]!r} != {values[mismatches[0]]!r}"


# --- the components' own cache files ---------------------------------------------------------------------------------


def prepared_components(setup: str, seconds_per_timestep: int, directory: Path) -> Dict[str, Any]:
    """Build and prepare a golden setup; return what its weather, PV systems and buildings read and the files they read.

    Returns:
        ``window`` (start, timesteps, step), and per kind the components' series with the cache file each read.
    """
    results = directory / "results"
    found: Dict[str, Any] = {"weather": [], "pv": [], "solar_gains": [], "occupancy": []}
    with CalculationScope.open(label=setup, run_directory=str(results)):
        parameters = SimulationParameters.full_year(year=2021, seconds_per_timestep=seconds_per_timestep)
        parameters.result_directory = str(results)
        simulator = build_energy_system(f"energy_systems/{setup}.energy_system.yaml", parameters, assembly_resolver=None).simulator
        simulator.prepare_calculation()
        found["window"] = (parameters.start_date, parameters.timesteps, parameters.seconds_per_timestep)
        found["end"] = parameters.end_date
        for wrapper in simulator.wrapped_components:
            component = wrapper.my_component
            if isinstance(component, Weather):
                key = component.series_cache_key(component.build_calculation_inputs(component.simulation_repository.get_entry("weather_location")))
                series = {attribute: component.run_window_of(getattr(component, attribute)) for attribute in Weather.LIST_ATTRIBUTE_PER_COLUMN.values()}
                found["weather"].append((str(component.cache_entry(key).path), series))
            elif isinstance(component, PVSystem):
                path = str(component.cache_entry(component.build_calculation_inputs()).path)
                series = {
                    name: list(getattr(component, name))
                    for name in ("ac_power_ratios_for_all_timesteps_output", "dc_power_ratios_for_all_timesteps", "solar_power_ratios_for_all_timesteps")
                }
                found["pv"].append((path, series))
            elif isinstance(component, Building):
                gains = component.fetch_solar_heat_gains_through_windows()
                found["solar_gains"].append((str(component.cache_entry(component.build_solar_gains_inputs()).path), list(gains)))
            elif isinstance(component, UtspLpgConnector) and getattr(component, "minute_profile_cache_entries", None):
                # An occupancy reading the shipped profile has no cache entry; one the generator computes has one per request
                paths = [str(entry.path) for entry in component.minute_profile_cache_entries]
                found["occupancy"].append((paths, {attribute: list(getattr(component, attribute)) for attribute in cache_readers.OCCUPANCY_ATTRIBUTES}))
    return found


@pytest.mark.system_setups
@pytest.mark.parametrize("step", STEP_LENGTHS_IN_SECONDS)
@pytest.mark.parametrize("setup", GOLDEN_SETUPS)
def test_the_cache_files_of_a_golden_setup_read_as_its_components_read_them(setup: str, step: int, tmp_path: Path) -> None:
    """Every implementation reads the files a prepared golden setup read into exactly the series its components hold."""
    found = prepared_components(setup, step, tmp_path)
    start, timesteps, seconds_per_timestep = found["window"]
    for name in installed_implementations():
        module = implementation_module(name)
        for path, series in found["weather"]:
            assert_same_series(module.weather_series(path, start, timesteps, seconds_per_timestep), series, f"{name}: weather {path}")
        for path, series in found["pv"]:
            assert_same_series(module.pv_series(path, timesteps), series, f"{name}: PV {path}")
        for path, gains in found["solar_gains"]:
            assert_same_series({"gains": module.solar_gains(path)}, {"gains": gains}, f"{name}: solar gains {path}")
        for paths, series in found["occupancy"]:
            assert_same_series(module.occupancy_series(paths, start, found["end"], seconds_per_timestep), series, f"{name}: occupancy {paths}")


@pytest.mark.system_setups
def test_the_golden_setups_read_every_kind_of_cache_file(tmp_path: Path) -> None:
    """At least one golden setup reads a weather, a PV, a solar-gains and an occupancy file, so the case above checks all four."""
    found = prepared_components("household_heatpump_building_sizer", 900, tmp_path)
    assert found["weather"] and found["pv"] and found["solar_gains"] and found["occupancy"]


# --- files written as the producers write them -----------------------------------------------------------------------


def weather_frame(start: str, rows: int, seconds_per_timestep: int, seed: int, unusual: bool) -> pd.DataFrame:
    """A weather frame as the producer files it: indexed by naive standard-time labels, its columns in its order."""
    generator = np.random.default_rng(seed)
    index = pd.date_range(start=start, periods=rows, freq=f"{seconds_per_timestep}s", name="standard_time")
    data = {column: generator.normal(loc=10.0 * position, scale=50.0, size=rows) for position, column in enumerate(WEATHER_COLUMNS)}
    frame = pd.DataFrame(data, index=index)
    if unusual:
        for position, column in enumerate(WEATHER_COLUMNS):
            for offset, value in enumerate(UNUSUAL_VALUES):
                frame.iloc[(position * 7 + offset * 3) % rows, frame.columns.get_loc(column)] = value
    return frame


def write_weather(directory: Path, frame: pd.DataFrame) -> str:
    """Write a weather frame with the producer's call (``weather_series.to_csv(path)``, every default)."""
    path = directory / "weather_series_test.cache"
    frame.to_csv(path)
    return str(path)


WEATHER_CASES = [
    # (first label, rows, step, window start, timesteps): a window at the start, inside, ending at the last row.
    ("2021-01-01 00:00:00", 96, 900, "2021-01-01 00:00:00", 96),
    ("2021-01-01 00:00:00", 96, 900, "2021-01-01 06:00:00", 40),
    ("2021-01-01 00:00:00", 1440, 60, "2021-01-01 23:00:00", 60),
    ("2021-03-27 00:00:00", 72, 3600, "2021-03-28 00:00:00", 24),
    ("2020-02-28 00:00:00", 72, 3600, "2020-02-29 00:00:00", 48),
    ("2021-01-01 00:00:00", 10, 900, "2021-01-01 00:00:00", 5),
]


@pytest.mark.base
@pytest.mark.parametrize("unusual", [False, True])
@pytest.mark.parametrize("case", WEATHER_CASES)
def test_a_weather_file_reads_as_python_reads_it(implementation: Any, case: tuple, unusual: bool, tmp_path: Path) -> None:
    """The twelve series over the window, the pressure in hPa, NaN and signed zeros kept."""
    first, rows, step, window_start, timesteps = case
    path = write_weather(tmp_path, weather_frame(first, rows, step, seed=rows + step, unusual=unusual))
    start = datetime.datetime.fromisoformat(window_start)
    expected = cache_readers.weather_series(path, start, timesteps, step)
    assert_same_series(implementation.weather_series(path, start, timesteps, step), expected, path)


@pytest.mark.base
@pytest.mark.parametrize(
    "window_start, timesteps, step",
    [
        ("2021-01-01 00:07:00", 4, 900),  # no row is labelled with the window's start
        ("2021-01-01 20:00:00", 40, 900),  # the file ends before the window does
        ("2021-01-01 00:00:00", 4, 600),  # the file is on another grid than the run
        ("2020-12-31 23:45:00", 4, 900),  # the window starts before the file
    ],
)
def test_a_weather_file_that_does_not_cover_the_window_is_refused(implementation: Any, window_start: str, timesteps: int, step: int, tmp_path: Path) -> None:
    """As ``WindowOffset.resolve`` refuses it, with its class name."""
    path = write_weather(tmp_path, weather_frame("2021-01-01 00:00:00", 96, 900, seed=3, unusual=False))
    start = datetime.datetime.fromisoformat(window_start)
    with pytest.raises(WindowOffsetError):
        cache_readers.weather_series(path, start, timesteps, step)
    with pytest.raises((WindowOffsetError, ValueError)) as raised:
        implementation.weather_series(path, start, timesteps, step)
    assert "WindowOffsetError" in f"{type(raised.value).__name__}: {raised.value}"


@pytest.mark.base
def test_a_weather_file_missing_a_column_is_refused(implementation: Any, tmp_path: Path) -> None:
    """A file without a column the component reads is refused, naming the column (KeyError in Python)."""
    path = write_weather(tmp_path, weather_frame("2021-01-01 00:00:00", 8, 900, seed=4, unusual=False).drop(columns=["Pressure"]))
    with pytest.raises((KeyError, ValueError)) as raised:
        implementation.weather_series(path, datetime.datetime(2021, 1, 1), 8, 900)
    assert "Pressure" in str(raised.value)


def write_ratio_file(directory: Path, name: str, columns: Dict[str, List[float]]) -> str:
    """Write a PV or solar-gains frame with the producers' call (``to_csv(path, sep=",", decimal=".", index=False)``)."""
    path = directory / f"{name}_test.cache"
    pd.DataFrame(columns).to_csv(path, sep=",", decimal=".", index=False)
    return str(path)


def ratio_values(rows: int, seed: int, unusual: bool) -> List[float]:
    """A ratio series of the given length, with the unusual values spread over it."""
    generator = np.random.default_rng(seed)
    values = list(generator.uniform(-1e-4, 1.0, size=rows))
    if unusual:
        for offset, value in enumerate(UNUSUAL_VALUES):
            values[(offset * 5 + seed) % rows] = value
    return [float(value) for value in values]


@pytest.mark.base
@pytest.mark.parametrize("unusual", [False, True])
@pytest.mark.parametrize("rows", [1, 96, 1000])
def test_a_pv_file_reads_as_python_reads_it(implementation: Any, rows: int, unusual: bool, tmp_path: Path) -> None:
    """The three ratios in the producer's column order, one value per timestep."""
    columns = {
        "output_power": ratio_values(rows, 1, unusual),
        "dc_power_ratio": ratio_values(rows, 2, unusual),
        "solar_power_on_modules_ratio": ratio_values(rows, 3, unusual),
    }
    path = write_ratio_file(tmp_path, "pv_series", columns)
    assert_same_series(implementation.pv_series(path, rows), cache_readers.pv_series(path, rows), path)


@pytest.mark.base
@pytest.mark.parametrize("timesteps", [95, 97])
def test_a_pv_file_of_another_length_than_the_run_is_refused(implementation: Any, timesteps: int, tmp_path: Path) -> None:
    """One value per timestep or a ValueError naming both lengths."""
    path = write_ratio_file(tmp_path, "pv_series", {"output_power": [0.5] * 96, "dc_power_ratio": [0.5] * 96, "solar_power_on_modules_ratio": [0.5] * 96})
    with pytest.raises(ValueError) as raised:
        implementation.pv_series(path, timesteps)
    assert "96" in str(raised.value) and str(timesteps) in str(raised.value)


@pytest.mark.base
@pytest.mark.parametrize("unusual", [False, True])
@pytest.mark.parametrize("rows", [1, 35040])
def test_a_solar_gains_file_reads_as_python_reads_it(implementation: Any, rows: int, unusual: bool, tmp_path: Path) -> None:
    """The one column, as many values as the file holds."""
    path = write_ratio_file(tmp_path, "building_solar_gains", {"solar_gain_through_windows": [value * 3000.0 for value in ratio_values(rows, 7, unusual)]})
    assert_same_series({"gains": implementation.solar_gains(path)}, {"gains": cache_readers.solar_gains(path)}, path)


@pytest.mark.base
@pytest.mark.parametrize("reader", ["pv", "solar_gains"])
def test_a_file_missing_its_column_is_refused(implementation: Any, reader: str, tmp_path: Path) -> None:
    """A PV or solar-gains file without its column is refused, naming it (KeyError in Python)."""
    path = write_ratio_file(tmp_path, "other", {"something_else": [1.0, 2.0]})
    with pytest.raises((KeyError, ValueError)) as raised:
        if reader == "pv":
            implementation.pv_series(path, 2)
        else:
            implementation.solar_gains(path)
    assert ("output_power" if reader == "pv" else "solar_gain_through_windows") in str(raised.value)



# --- the occupancy's minute profiles, written as write_minute_profiles writes them --------------------------------------


def minute_profile(start_time: str, minutes: int, seed: int, unusual: bool = False, int_persons: bool = False, lengths: Sequence[int] = ()) -> LpgMinuteProfile:
    """A household's minute profile as the generator hands it over, with car and flexibility data the reader ignores.

    ``lengths`` shortens the five series one by one (persons high, persons low, electricity, warm water, device heat),
    so the rows run as long as the shortest; ``int_persons`` writes the persons as JSON ints, as the generator may.
    """
    generator = np.random.default_rng(seed)
    high = [float(value) for value in generator.integers(0, 4, size=minutes)]
    low = [float(value) for value in generator.integers(0, 3, size=minutes)]
    series: List[List[Any]] = [
        [int(value) for value in high] if int_persons else high,
        [int(value) for value in low] if int_persons else low,
        [float(value) for value in generator.exponential(0.002, size=minutes)],
        [float(value) for value in generator.exponential(0.3, size=minutes)],
        [float(value) for value in generator.exponential(0.001, size=minutes)],
    ]
    if unusual:
        for position in (2, 3, 4):
            for offset, value in enumerate(UNUSUAL_VALUES):
                series[position][(position * 11 + offset * 7) % minutes] = value
    for position, length in enumerate(lengths):
        series[position] = series[position][:length]
    return LpgMinuteProfile(
        start_time=start_time,
        persons_at_high_activity=series[0],
        persons_at_low_activity=series[1],
        electricity_per_minute_in_kwh=series[2],
        warm_water_per_minute_in_liter=series[3],
        inner_device_heat_gains_per_minute_in_kwh=series[4],
        flexibility=[{"Device": "washing machine", "Start": 42, "Profile": [0.1, float("nan")]}] if seed % 2 else {},
        car_states={"0": "ParkingAndCharging", "1": "Driving"} if seed % 3 else [],
        car_locations={"0": "Home"} if seed % 3 else [],
        driving_distances={"0": 0.0, "1": 1.5} if seed % 3 else [],
    )


def write_minute_profiles(directory: Path, name: str, profiles: Sequence[LpgMinuteProfile]) -> str:
    """Write one request's profiles with the producer's call (``json.dump([vars(profile) ...], file)``)."""
    path = directory / f"{name}.cache"
    with open(path, "w", encoding="utf-8") as file:
        json.dump([vars(profile) for profile in profiles], file)
    return str(path)


OCCUPANCY_CASES = [
    # (profile start, minutes, window start, window end, step): the start of a year, the spring switch, the autumn
    # switch, a summer week, a profile of another year laid onto the run's, a leap day.
    ("2021-01-01T00:00:00", 3 * 1440, "2021-01-01", "2021-01-03", 60),
    ("2021-01-01T00:00:00", 3 * 1440, "2021-01-01", "2021-01-03", 900),
    ("2021-01-01T00:00:00", 3 * 1440, "2021-01-01", "2021-01-02", 3600),
    ("2021-01-01T00:00:00", 3 * 1440, "2021-01-01", "2021-01-02", 420),
    ("2021-03-27T00:00:00", 3 * 1440, "2021-03-28", "2021-03-29", 60),
    ("2021-03-27T00:00:00", 3 * 1440, "2021-03-27", "2021-03-29", 900),
    ("2021-10-30T00:00:00", 3 * 1440, "2021-10-31", "2021-11-01", 60),
    ("2021-10-30T00:00:00", 3 * 1440, "2021-10-30", "2021-11-01", 900),
    ("2021-07-01T00:00:00", 8 * 1440, "2021-07-01", "2021-07-08", 900),
    ("2019-03-30T00:00:00", 3 * 1440, "2021-03-30", "2021-04-01", 900),
    ("2020-02-28T00:00:00", 3 * 1440, "2020-02-29", "2020-03-01", 300),
]


def window_of(start: str, end: str) -> tuple:
    """The run's start and end dates of a case."""
    return datetime.datetime.fromisoformat(start), datetime.datetime.fromisoformat(end)


@pytest.mark.base
@pytest.mark.parametrize("unusual", [False, True])
@pytest.mark.parametrize("case", OCCUPANCY_CASES)
def test_an_occupancy_file_reads_as_python_reads_it(implementation: Any, case: tuple, unusual: bool, tmp_path: Path) -> None:
    """One household's five series over the window, through both daylight-saving switches, NaN and signed zeros kept."""
    profile_start, minutes, start, end, step = case
    path = write_minute_profiles(tmp_path, "occupancy", [minute_profile(profile_start, minutes, seed=minutes + step, unusual=unusual)])
    window_start, window_end = window_of(start, end)
    expected = cache_readers.occupancy_series([path], window_start, window_end, step)
    assert_same_series(implementation.occupancy_series([path], window_start, window_end, step), expected, path)


@pytest.mark.base
@pytest.mark.parametrize("step", [60, 900])
def test_the_households_of_several_entries_are_summed(implementation: Any, step: int, tmp_path: Path) -> None:
    """Two households in one entry and one in another, summed per timestep; ints in the persons, a shorter series."""
    first = write_minute_profiles(
        tmp_path,
        "first",
        [minute_profile("2021-01-01T00:00:00", 3 * 1440, seed=1, int_persons=True), minute_profile("2021-01-01T00:00:00", 3 * 1440, seed=2, unusual=True)],
    )
    second = write_minute_profiles(tmp_path, "second", [minute_profile("2021-01-01T00:00:00", 3 * 1440, seed=3, lengths=(3 * 1440, 3 * 1440 - 30))])
    window_start, window_end = window_of("2021-01-01", "2021-01-03")
    expected = cache_readers.occupancy_series([first, second], window_start, window_end, step)
    assert_same_series(implementation.occupancy_series([first, second], window_start, window_end, step), expected, f"{first} + {second}")


@pytest.mark.base
@pytest.mark.parametrize("step", [60, 900])
def test_the_rows_run_as_long_as_the_shortest_series(implementation: Any, step: int, tmp_path: Path) -> None:
    """Each series cut short in turn: the minutes are as many as the shortest has, and the window must fit them."""
    for position in range(5):
        lengths = [3 * 1440] * 5
        lengths[position] = 2 * 1440 + 120
        path = write_minute_profiles(tmp_path, f"short_{position}", [minute_profile("2021-01-01T00:00:00", 3 * 1440, seed=position, lengths=lengths)])
        window_start, window_end = window_of("2021-01-01", "2021-01-03")
        expected = cache_readers.occupancy_series([path], window_start, window_end, step)
        assert_same_series(implementation.occupancy_series([path], window_start, window_end, step), expected, path)


@pytest.mark.base
def test_a_nan_number_of_residents_reads_at_a_minute_and_is_refused_when_averaged(implementation: Any, tmp_path: Path) -> None:
    """At 60 s the NaN is a value; at 900 s Python's ``int`` of the step's mean raises a ValueError."""
    profile = minute_profile("2021-01-01T00:00:00", 2 * 1440, seed=5)
    profile.persons_at_low_activity[100] = math.nan
    path = write_minute_profiles(tmp_path, "nan_persons", [profile])
    window_start, window_end = window_of("2021-01-01", "2021-01-02")
    assert_same_series(implementation.occupancy_series([path], window_start, window_end, 60), cache_readers.occupancy_series([path], window_start, window_end, 60), path)
    with pytest.raises(ValueError):
        cache_readers.occupancy_series([path], window_start, window_end, 900)
    with pytest.raises(ValueError):
        implementation.occupancy_series([path], window_start, window_end, 900)


@pytest.mark.base
@pytest.mark.parametrize(
    "start, end, step, error",
    [
        ("2021-01-01", "2021-01-02", 90, ValueError),  # not a whole number of minutes
        ("2021-01-02", "2021-01-04", 900, WindowOffsetError),  # the profile ends before the window does
        ("2020-12-31", "2021-01-01", 900, WindowOffsetError),  # the window starts before the profile
        ("2021-01-01 00:07:30", "2021-01-02 00:07:30", 900, WindowOffsetError),  # no minute is labelled with the start
    ],
)
def test_an_occupancy_window_the_profile_cannot_give_is_refused(implementation: Any, start: str, end: str, step: int, error: type, tmp_path: Path) -> None:
    """As ``series_of_the_run`` refuses it, with the Python class name."""
    path = write_minute_profiles(tmp_path, "refused", [minute_profile("2021-01-01T00:00:00", 2 * 1440, seed=6)])
    window_start, window_end = window_of(start, end)
    with pytest.raises(error):
        cache_readers.occupancy_series([path], window_start, window_end, step)
    with pytest.raises((error, ValueError)) as raised:
        implementation.occupancy_series([path], window_start, window_end, step)
    assert error.__name__ in f"{type(raised.value).__name__}: {raised.value}"


@pytest.mark.base
def test_an_occupancy_entry_with_another_field_is_refused(implementation: Any, tmp_path: Path) -> None:
    """A household without a field of ``LpgMinuteProfile`` is a TypeError in Python, naming the field."""
    household = vars(minute_profile("2021-01-01T00:00:00", 2 * 1440, seed=7))
    del household["warm_water_per_minute_in_liter"]
    path = tmp_path / "missing.cache"
    path.write_text(json.dumps([household]), encoding="utf-8")
    window_start, window_end = window_of("2021-01-01", "2021-01-02")
    with pytest.raises(TypeError):
        cache_readers.occupancy_series([str(path)], window_start, window_end, 900)
    with pytest.raises((TypeError, ValueError)) as raised:
        implementation.occupancy_series([str(path)], window_start, window_end, 900)
    assert "warm_water_per_minute_in_liter" in str(raised.value)
