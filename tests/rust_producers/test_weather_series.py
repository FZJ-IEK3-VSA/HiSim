"""The harness of the Rust weather producer (bead 4fhq.62): Python's ``produce_weather_series`` is the oracle.

On a cache miss the weather computes its full-year frame from the data source's raw file
(:func:`hisim.components.weather.calculation.produce_weather_series`). D19 of
``roadmap/rust_ideas/renovisor_rust_engine_spec.md`` has Rust compute such a miss itself, with Python's results as the
oracle: bit-identical where it can be, else within D7's tolerance (relative 1e-9, absolute 1e-12), every such case
stated; only a producer bit-identical in every case writes under Python's key.

Every case builds one ``WeatherSeriesInputs`` from a file the repository ships (and a synthetic ERA5 year, since none
ships) and compares the implementation's frame with Python's: the row labels exactly, and every column exactly except
those :data:`TOLERATED` states, which must agree within D7's tolerance. ``TOLERATED`` is the measured list of what a
port cannot reproduce bit for bit on this image (numpy's AVX512 kernels of ``arctan2``, ``arcsin``, ``tan`` and
``power`` differ from libm in 0.1 to 9 % of their arguments; ``cos``, ``sin``, ``deg2rad`` and ``rad2deg`` agree): the
sun position and what is computed from it. A conversion that makes one of them exact removes it from the list.

``HISIM_PRODUCER_IMPLEMENTATIONS`` (comma separated, default ``python,rust``) names the implementations: ``python`` runs
Python's producer a second time (the oracle is deterministic), ``rust`` the module ``hisim_rust_weather_calculation``.
The Rust module not installed, its cases skip, unless ``HISIM_PRODUCER_REQUIRED`` is set.
"""

import dataclasses
import functools
import importlib
import json
import math
import os
import struct
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import pytest

from hisim import utils
from hisim.components.weather import calculation
from hisim.components.weather.calculation import PRODUCED_COLUMNS, WeatherDataSourceEnum, WeatherSeriesInputs

#: The implementations every case runs as.
IMPLEMENTATIONS = tuple(name for name in os.environ.get("HISIM_PRODUCER_IMPLEMENTATIONS", "python,rust").split(",") if name)

#: Set, the Rust module must be installed: a missing module fails instead of skipping.
REQUIRED_VARIABLE = "HISIM_PRODUCER_REQUIRED"

#: The Python module of the Rust producer.
RUST_MODULE = "hisim_rust_weather_calculation"

#: D7's tolerance, for the columns :data:`TOLERATED` names.
RELATIVE_TOLERANCE = 1e-9
ABSOLUTE_TOLERANCE = 1e-12

#: The sources whose direct normal irradiance is computed from the sun position (a direct horizontal irradiance divided
#: by the cosine of the apparent zenith); the others read it from the file.
DNI_FROM_SUN_POSITION = frozenset({WeatherDataSourceEnum.DWD_TRY, WeatherDataSourceEnum.DWD_10MIN, WeatherDataSourceEnum.DWD_15MIN,
                                   WeatherDataSourceEnum.ERA5})

#: Why a column may differ from Python's in its last bits, per column: the sun position (pvlib's SPA, ``nrel_numpy``)
#: runs numpy's ``arctan2``, ``arcsin`` and ``tan``, whose AVX512 kernels are not libm's.
SUN_POSITION = "pvlib's SPA (nrel_numpy) runs numpy's arctan2, arcsin and tan, whose AVX512 kernels differ from libm"
TOLERATED_IN_EVERY_SOURCE: Dict[str, str] = {
    "altitude": SUN_POSITION,
    "azimuth": SUN_POSITION,
    "apparent_zenith": SUN_POSITION,
}


def tolerated(data_source: WeatherDataSourceEnum) -> Dict[str, str]:
    """The columns of one data source that agree within D7's tolerance instead of exactly, with the reason."""
    columns = dict(TOLERATED_IN_EVERY_SOURCE)
    if data_source in DNI_FROM_SUN_POSITION:
        columns["DNI"] = "divided by the cosine of the apparent zenith, " + SUN_POSITION
    return columns


WEATHER = Path(utils.get_input_directory()) / "weather"


@dataclasses.dataclass(frozen=True)
class Case:
    """One producer input: a data source's file, the year it is laid onto and the step length."""

    data_source: WeatherDataSourceEnum
    #: The file below ``hisim/inputs/weather`` as the weather configuration names it (a ``.dat`` stem for the DWD test
    #: reference years and NSRDB); ``None`` for the synthetic ERA5 year.
    relative_path: Optional[str]
    year: int
    seconds_per_timestep: int


CASES: Dict[str, Case] = {
    "try_aachen_center_2021_60s": Case(WeatherDataSourceEnum.DWD_TRY, "test-reference-years_1995-2012_1-location/data_processed/aachen_center", 2021, 60),
    "try_aachen_center_2021_900s": Case(WeatherDataSourceEnum.DWD_TRY, "test-reference-years_1995-2012_1-location/data_processed/aachen_center", 2021, 900),
    "try_region_13_2021_3600s": Case(WeatherDataSourceEnum.DWD_TRY, "test-reference-years_2015-2045_15-locations/data_processed/weather_region_13", 2021, 3600),
    "try_region_05_leap_2024_900s": Case(WeatherDataSourceEnum.DWD_TRY, "test-reference-years_2015-2045_15-locations/data_processed/weather_region_05", 2024, 900),
    "nsrdb_madrid_2021_900s": Case(WeatherDataSourceEnum.NSRDB, "NSRDB/Madrid/Madrid", 2021, 900),
    "nsrdb_seville_leap_2024_60s": Case(WeatherDataSourceEnum.NSRDB, "NSRDB/Seville/Seville", 2024, 60),
    "nsrdb_15min_paris_2021_900s": Case(WeatherDataSourceEnum.NSRDB_15MIN, "NSRDB_15min/Paris/403286_48.85_2.34_2019.csv", 2021, 900),
    "nsrdb_15min_oslo_2021_60s": Case(WeatherDataSourceEnum.NSRDB_15MIN, "NSRDB_15min/Oslo/653025_59.93_10.74_2019.csv", 2021, 60),
    "nsrdb_15min_athens_2021_3600s": Case(WeatherDataSourceEnum.NSRDB_15MIN, "NSRDB_15min/Athens/1291832_37.97_23.74_2019.csv", 2021, 3600),
    "dwd_10min_aachen_2021_900s": Case(WeatherDataSourceEnum.DWD_10MIN, "dwd_10min_data/dwd_10min_2021-2022_AACHEN_6.08_50.77.csv", 2021, 900),
    "dwd_10min_aachen_leap_2024_600s": Case(WeatherDataSourceEnum.DWD_10MIN, "dwd_10min_data/dwd_10min_2023-2024_Aachen_6.08_50.77.csv", 2024, 600),
    "dwd_15min_duesseldorf_2024_900s": Case(WeatherDataSourceEnum.DWD_15MIN, "dwd_15min_data/dwd_15min_2024_Duesseldorf_6.7686_51.2960.csv", 2024, 900),
    "dwd_15min_duesseldorf_2021_60s": Case(WeatherDataSourceEnum.DWD_15MIN, "dwd_15min_data/dwd_15min_2024_Duesseldorf_6.7686_51.2960.csv", 2021, 60),
    "epw_denver_2021_3600s": Case(WeatherDataSourceEnum.EPW, "EPW/Denver_Intl_AP/725650TYCST.epw", 2021, 3600),
    "epw_denver_2021_60s": Case(WeatherDataSourceEnum.EPW, "EPW/Denver_Intl_AP/725650TYCST.epw", 2021, 60),
    "era5_synthetic_2021_900s": Case(WeatherDataSourceEnum.ERA5, None, 2021, 900),
    "era5_synthetic_2021_60s": Case(WeatherDataSourceEnum.ERA5, None, 2021, 60),
}


def write_era5_year(path: Path, humidity: Callable[[int], float] = lambda hour: round(70.0 + 20.0 * math.cos(hour / 11.0), 1)) -> Path:
    """A synthetic ERA5 year: the location row the reader takes its coordinates from, then 8760 hourly records of
    one-decimal values (a daily irradiance arch, a yearly and daily temperature wave, a humidity wave)."""
    lines = ["location,longitude,latitude", "SYNTHETIC,6.08,50.77",
             "year,month,day,hour,minute,temperature,pressure,wind_direction,wind_speed,global_irradiance,direct_irradiance,"
             "relative_humidity"]
    for hour in range(8760):
        day, hour_of_day = divmod(hour, 24)
        season = 0.6 + 0.4 * math.cos(2.0 * math.pi * (day - 172) / 365.0)
        global_irradiance = round(max(0.0, 650.0 * math.sin(math.pi * (hour_of_day - 6) / 12.0) * season), 1) if 6 <= hour_of_day <= 18 else 0.0
        lines.append(",".join(str(value) for value in [
            2021, 1 + day * 12 // 365, 1 + day % 28, hour_of_day, 0,
            round(8.0 + 10.0 * math.cos(2.0 * math.pi * (day - 200) / 365.0) + 4.0 * math.sin(math.pi * (hour_of_day - 9) / 12.0), 1),
            round(1013.0 + 5.0 * math.sin(day / 10.0), 1), (hour * 7) % 360, round(3.0 + 2.0 * abs(math.sin(hour / 7.0)), 1),
            global_irradiance, round(0.7 * global_irradiance, 1), humidity(hour),
        ]))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


@functools.lru_cache(maxsize=None)
def synthetic_era5_path() -> str:
    """The synthetic ERA5 year of the cases, written once per process to a directory of its own."""
    return str(write_era5_year(Path(tempfile.mkdtemp(prefix="hisim_weather_producer_")) / "era5_synthetic.csv"))


def inputs_of(data_source: Any, source_path: str, year: int, seconds_per_timestep: int) -> WeatherSeriesInputs:
    """The producer's inputs for a file, with its coordinates from its own header, as the weather builds them."""
    location = calculation.get_coordinates(source_path, data_source)
    return WeatherSeriesInputs(
        data_source=data_source, source_content_hash=calculation.WeatherSourceFiles.content_hash(data_source, source_path),
        year=year, seconds_per_timestep=seconds_per_timestep, latitude_in_degrees=float(location["latitude"]),
        longitude_in_degrees=float(location["longitude"]), source_path=source_path,
    )


def case_inputs(case: Case) -> WeatherSeriesInputs:
    """The inputs of one case."""
    source_path = synthetic_era5_path() if case.relative_path is None else str(WEATHER / case.relative_path)
    return inputs_of(case.data_source, source_path, case.year, case.seconds_per_timestep)


def inputs_json(inputs: WeatherSeriesInputs) -> str:
    """The inputs as the Rust producer reads them: ``dataclasses.asdict``, the data source as its value."""
    fields = dataclasses.asdict(inputs)
    fields["data_source"] = getattr(inputs.data_source, "value", inputs.data_source)
    return json.dumps(fields)


Frame = Tuple[List[str], Dict[str, List[float]]]


def python_frame(inputs: WeatherSeriesInputs) -> Frame:
    """Python's frame as labels (ISO text without a zone) and columns."""
    frame = calculation.produce_weather_series(inputs)
    return [label.isoformat() for label in frame.index], {column: frame[column].tolist() for column in frame.columns}


@functools.lru_cache(maxsize=None)
def oracle(name: str) -> Frame:
    """Python's frame of a case, computed once per process."""
    return python_frame(case_inputs(CASES[name]))


def rust_module() -> Any:
    """The Rust producer's module; the case skips when it is not built, unless ``HISIM_PRODUCER_REQUIRED`` is set."""
    if os.environ.get(REQUIRED_VARIABLE):
        return importlib.import_module(RUST_MODULE)
    return pytest.importorskip(RUST_MODULE)


def produce(implementation: str, inputs: WeatherSeriesInputs) -> Frame:
    """The frame of the implementation under test."""
    if implementation == "python":
        return python_frame(inputs)
    labels, columns = rust_module().produce_weather_series(inputs_json(inputs))
    return list(labels), dict(columns)


def refusal_class(implementation: str, inputs: WeatherSeriesInputs) -> Tuple[str, str]:
    """The class name and message the implementation refuses the inputs with; a Rust refusal is a ``ValueError``
    whose message starts with the Python class's name and a colon."""
    try:
        produce(implementation, inputs)
    except Exception as error:  # pylint: disable=broad-exception-caught
        if implementation == "rust":
            name, _, message = str(error).partition(": ")
            return name, message
        return type(error).__name__, str(error)
    raise AssertionError("the inputs were not refused")


@pytest.fixture(name="implementation", params=IMPLEMENTATIONS)
def fixture_implementation(request: pytest.FixtureRequest) -> str:
    """The implementation under test."""
    return str(request.param)


def bits(value: float) -> int:
    """The IEEE bits of a value, so NaN equals NaN and -0.0 differs from 0.0."""
    return int(struct.unpack("<q", struct.pack("<d", value))[0])


def column_findings(name: str, expected: List[float], actual: List[float], tolerance_reason: Optional[str]) -> List[str]:
    """What is wrong with one column: its length, its first differing row, or a value outside D7's tolerance."""
    if len(actual) != len(expected):
        return [f"{name}: {len(actual)} rows, Python's {len(expected)}"]
    if tolerance_reason is None:
        differing = [row for row, (a, b) in enumerate(zip(actual, expected)) if bits(a) != bits(b)]
        return [f"{name}: {len(differing)} rows differ in their bits, first row {differing[0]}: {actual[differing[0]]!r} != "
                f"{expected[differing[0]]!r}"] if differing else []
    outside = [row for row, (a, b) in enumerate(zip(actual, expected))
               if not (bits(a) == bits(b) or math.isclose(a, b, rel_tol=RELATIVE_TOLERANCE, abs_tol=ABSOLUTE_TOLERANCE))]
    return [f"{name} ({tolerance_reason}): {len(outside)} rows outside rel {RELATIVE_TOLERANCE} / abs {ABSOLUTE_TOLERANCE}, "
            f"first row {outside[0]}: {actual[outside[0]]!r} != {expected[outside[0]]!r}"] if outside else []


@pytest.mark.extendedbase
@pytest.mark.parametrize("name", sorted(CASES))
def test_the_frame_is_pythons(implementation: str, name: str) -> None:
    """The row labels exactly, every column exactly except the ones :func:`tolerated` names, those within D7's
    tolerance; every finding of every column is reported together."""
    expected_labels, expected_columns = oracle(name)
    labels, columns = produce(implementation, case_inputs(CASES[name]))
    assert list(columns) == list(PRODUCED_COLUMNS), f"columns {list(columns)}"
    findings = []
    if labels != expected_labels:
        differing = next(row for row, (a, b) in enumerate(zip(labels, expected_labels)) if a != b) if len(labels) == len(expected_labels) else None
        findings.append(f"labels: {len(labels)} rows, Python's {len(expected_labels)}"
                        + (f"; first differing row {differing}: {labels[differing]} != {expected_labels[differing]}" if differing is not None else ""))
    allowed = tolerated(CASES[name].data_source)
    for column in PRODUCED_COLUMNS:
        findings += column_findings(column, expected_columns[column], columns[column], allowed.get(column))
    assert not findings, "\n".join(findings)


@pytest.mark.base
def test_an_unsupported_data_source_is_refused(implementation: str) -> None:
    """A data source no reader is registered for is a ``ValueError`` naming it, before any file is opened."""
    inputs = dataclasses.replace(case_inputs(CASES["era5_synthetic_2021_900s"]), data_source="GRIB")  # type: ignore[arg-type]
    name, message = refusal_class(implementation, inputs)
    assert name == "ValueError" and "GRIB" in message, (name, message)


@pytest.mark.base
def test_a_humidity_outside_its_range_is_refused(implementation: str, tmp_path: Path) -> None:
    """A relative humidity above 100 % in one record refuses the file with a ``ValueError`` naming the column and the
    number of rows, as every reader's frame passes ``RelativeHumidity.checked``."""
    path = write_era5_year(tmp_path / "era5_wet.csv", humidity=lambda hour: 120.0 if hour == 4000 else 60.0)
    name, message = refusal_class(implementation, inputs_of(WeatherDataSourceEnum.ERA5, str(path), 2021, 900))
    assert name == "ValueError" and "relative_humidity" in message and "1 of 8760" in message, (name, message)


@pytest.mark.base
def test_an_epw_file_short_of_a_year_is_refused(implementation: str, tmp_path: Path) -> None:
    """An EPW file whose records are not the 8760 hours of a year is a ``ValueError`` naming the record count."""
    source = WEATHER / "EPW/Denver_Intl_AP/725650TYCST.epw"
    path = tmp_path / "short.epw"
    path.write_text("".join(source.read_text(encoding="utf-8").splitlines(keepends=True)[:-24]), encoding="utf-8")
    name, message = refusal_class(implementation, inputs_of(WeatherDataSourceEnum.EPW, str(path), 2021, 3600))
    assert name == "ValueError" and "8736" in message, (name, message)


@pytest.mark.base
def test_a_missing_file_is_refused(implementation: str, tmp_path: Path) -> None:
    """An NSRDB stem whose ``.dat`` file does not exist is Python's ``FileNotFoundError``."""
    inputs = dataclasses.replace(case_inputs(CASES["nsrdb_madrid_2021_900s"]), source_path=str(tmp_path / "Nowhere"))
    name, _ = refusal_class(implementation, inputs)
    assert name == "FileNotFoundError", name
