"""The weather year of a run: ``SimulationParameters.weather_year``.

The parameter is validated, and is keyed and recorded only when set, so every unset key, record and file stays
byte-identical. The years a weather file declares are read (``WeatherSourceFiles.data_years``), and an unset run logs
at INFO when they are not the calendar year its rows are laid onto by position. A set weather year takes the rows of
that year from the file, derives the direct normal irradiance from the sun of that year and lays the rows onto the
same dates of the calendar year; 29 February is a copy of 28 February or is left out.
"""

from __future__ import annotations

import dataclasses
import datetime
import pathlib
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd
import pytest

from hisim import log, utils
from hisim.component import SingleTimeStepValues
from hisim.components import weather
from hisim.components.weather import calculation
from hisim.components.weather.calculation import WeatherDataSourceEnum, WeatherSeriesInputs, WeatherSourceFiles
from hisim.components.weather.preparation import WeatherYearSeries
from hisim.components.weather.year_remapping import WeatherYearSelection, YearLayout
from hisim.energy_system.errors import EnergySystemFormatError
from hisim.energy_system.executor import SimulationParametersReader
from hisim.energy_system.parameters_format import ParameterFileName, ParameterFileWriter, ParameterNormalisation
from hisim.simulationparameters import SimulationParameters, WeatherYearError
from hisim.window_offset import WindowOffsetError
from tests import functions_for_testing as fft

#: The shipped weather directory.
WEATHER_DIRECTORY = pathlib.Path(utils.get_input_directory()) / "weather"


def one_day(weather_year: Optional[int] = None, year: int = 2021) -> SimulationParameters:
    """One hourly day of ``year``, with the weather year given.

    Args:
        weather_year: the weather year, or None.
        year: the calendar year.

    Returns:
        The parameters.
    """
    return SimulationParameters(
        datetime.datetime(year, 1, 1),
        datetime.datetime(year, 1, 2),
        3600,
        weather_year=weather_year,
    )


# --------------------------------------------------------------------------------------------------
# PR A: the parameter
# --------------------------------------------------------------------------------------------------


@pytest.mark.base
@pytest.mark.parametrize("value", [1900, 2019, 2100, None])
def test_a_year_in_range_or_none_is_accepted(value: Optional[int]) -> None:
    """The range is inclusive at both ends, and ``None`` is the default."""
    assert one_day(value).weather_year == value
    assert one_day(value).year == 2021


@pytest.mark.base
@pytest.mark.parametrize("value", [1899, 2101, True, False, "2019", 2019.0])
def test_a_value_that_is_not_a_year_in_range_is_refused_by_name(value: Any) -> None:
    """Out of range, a bool (which Python accepts as an int), a string and a float are all refused."""
    with pytest.raises(WeatherYearError, match="weather_year"):
        one_day(value)


@pytest.mark.base
def test_the_unique_key_is_unchanged_when_unset_and_extended_when_set() -> None:
    """Every cache keyed on the parameters keeps its entries while the weather year is unset."""
    unset = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600)
    assert unset.weather_year is None
    assert unset.get_unique_key() == "2021-01-01 00:00:00###2021-01-02 00:00:00###3600###2021###24###DE"

    set_ = one_day(2019)
    assert set_.get_unique_key() == unset.get_unique_key() + "###weather=2019"


@pytest.mark.base
def test_the_record_is_byte_identical_when_unset() -> None:
    """The parameter record and its name say nothing of a weather year nobody set."""
    normalised = ParameterNormalisation.normalise(one_day())
    assert ParameterNormalisation.WEATHER_YEAR_KEY not in normalised
    assert ParameterFileName.stem(normalised) == "one_day_hourly_plain"
    assert ParameterFileWriter.text(normalised, ParameterFileWriter.RUN_HEADER) == (
        "# one_day at hourly resolution, post-processing for plain. What this run\n"
        "# was given, written beside the realized record of what it built; the two together are\n"
        "# the arguments that re-run it. Machine-specific settings -- the cache and result\n"
        "# directories above all -- are deliberately absent.\n"
        'start_date: "2021-01-01T00:00:00"\n'
        'end_date: "2021-01-02T00:00:00"\n'
        "seconds_per_timestep: 3600\n"
        'country: "DE"\n'
        "logging_level: 3\n"
        "post_processing_options: []\n"
    )


@pytest.mark.base
def test_a_set_weather_year_is_compared_named_and_written() -> None:
    """Set, the weather year is part of the comparison, the file name and the file."""
    normalised = ParameterNormalisation.normalise(one_day(2019))
    assert normalised[ParameterNormalisation.WEATHER_YEAR_KEY] == 2019
    assert normalised != ParameterNormalisation.normalise(one_day())
    assert ParameterFileName.stem(normalised) == "one_day_hourly_plain_weather2019"
    assert "\nweather_year: 2019\n" in ParameterFileWriter.text(normalised)


@pytest.mark.base
@pytest.mark.parametrize("weather_year", [None, 2019])
def test_a_simulation_yaml_round_trips_with_and_without_the_key(
    tmp_path: pathlib.Path, weather_year: Optional[int]
) -> None:
    """What the writer writes, the reader reads back as the same parameters."""
    written = ParameterNormalisation.normalise(one_day(weather_year))
    path = tmp_path / "round_trip.simulation.yaml"
    path.write_text(ParameterFileWriter.text(written), encoding="utf-8")

    read = SimulationParametersReader.read(path)

    assert read.weather_year == weather_year
    assert read.year == 2021
    assert ParameterNormalisation.normalise(read) == written
    assert ("weather_year" in path.read_text(encoding="utf-8")) == (weather_year is not None)


@pytest.mark.base
def test_the_json_spelling_carries_the_key_too(tmp_path: pathlib.Path) -> None:
    """A ``*.simulation.json`` passes the key through ``SimulationParameters(**data)`` like the YAML."""
    path = tmp_path / "weather.simulation.json"
    path.write_text(
        '{"start_date": "2021-01-01T00:00:00", "end_date": "2021-01-02T00:00:00", '
        '"seconds_per_timestep": 3600, "weather_year": 2019}',
        encoding="utf-8",
    )
    assert SimulationParametersReader.read(path).weather_year == 2019


@pytest.mark.base
@pytest.mark.parametrize(
    "extra, match",
    [({"weather_yeer": 2019}, "weather_yeer"), ({"weather_year": 1850}, "weather_year")],
)
def test_an_unknown_key_and_a_bad_weather_year_are_refused_as_format_errors(
    extra: Dict[str, Any], match: str
) -> None:
    """A misspelt key is refused as before, and a bad weather year in a file names the file."""
    values = {"start_date": "2021-01-01T00:00:00", "end_date": "2021-01-02T00:00:00", "seconds_per_timestep": 3600}
    values.update(extra)
    with pytest.raises(EnergySystemFormatError, match=match) as refusal:
        SimulationParametersReader.build(values, "somewhere.simulation.yaml")
    assert "somewhere.simulation.yaml" in str(refusal.value)


@pytest.mark.base
@pytest.mark.parametrize("weather_year", [2019, 2021])
@pytest.mark.parametrize(
    "location",
    [weather.LocationEnum.AACHEN, weather.LocationEnum.DENVER_INTL_AP],
    ids=["DWD_TRY", "EPW"],
)
def test_a_source_without_a_data_year_refuses_weather_year(location: weather.LocationEnum, weather_year: int) -> None:
    """TRY and EPW typical years belong to no single calendar year, so setting weather_year is refused, the calendar year too."""
    config = weather.WeatherConfig.for_location("Weather", location, -10.0)
    station = calculation.get_coordinates(config.source_path, config.data_source)
    inputs = WeatherSeriesInputs(
        data_source=config.data_source,
        source_content_hash="0" * 64,
        year=2021,
        seconds_per_timestep=3600,
        latitude_in_degrees=float(station["latitude"]),
        longitude_in_degrees=float(station["longitude"]),
        source_path=config.source_path,
        weather_year=weather_year,
    )
    with pytest.raises(ValueError, match=f"{config.data_source.value} declares no calendar data year"):
        calculation.read_source_data(inputs)


@pytest.mark.base
def test_the_layout_of_a_source_without_an_entry_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a new source whose reader ignores the weather year: without an entry it is refused, not laid by position."""
    assert WeatherSourceFiles.year_layout(WeatherDataSourceEnum.NSRDB).year_column == "Year"
    monkeypatch.setattr(WeatherSourceFiles, "YEAR_COLUMNS", {})
    with pytest.raises(ValueError, match="NSRDB declares no calendar data year"):
        WeatherSourceFiles.year_layout(WeatherDataSourceEnum.NSRDB)


# --------------------------------------------------------------------------------------------------
# PR B: declared data years
# --------------------------------------------------------------------------------------------------


#: The years each shipped data set declares, as read from the files on 2026-09-27.
DECLARED_PER_SOURCE: Dict[WeatherDataSourceEnum, Optional[frozenset]] = {
    WeatherDataSourceEnum.DWD_TRY: None,
    WeatherDataSourceEnum.NSRDB: frozenset({2019}),
    WeatherDataSourceEnum.NSRDB_15MIN: frozenset({2019}),
    WeatherDataSourceEnum.EPW: None,
    WeatherDataSourceEnum.OPEN_METEO: frozenset({2019}),
}


@pytest.mark.base
@pytest.mark.parametrize("location", list(weather.LocationEnum), ids=lambda location: location.name)
def test_every_catalogue_station_declares_the_years_expected_of_its_source(location: Any) -> None:
    """Every shipped station of the catalogue: 2019 for both NSRDB sets and Open-Meteo, no year for a TRY or an EPW typical year."""
    config = weather.WeatherConfig.for_location("Weather", location, -10.0)
    assert WeatherSourceFiles.data_years(config.data_source, config.source_path) == (
        DECLARED_PER_SOURCE[config.data_source]
    )


@pytest.mark.base
@pytest.mark.parametrize(
    "relative, source, expected",
    [
        ("dwd_10min_data/dwd_10min_2021-2022_AACHEN_6.08_50.77.csv", WeatherDataSourceEnum.DWD_10MIN, {2021}),
        ("dwd_10min_data/dwd_10min_2023-2024_Aachen_6.08_50.77.csv", WeatherDataSourceEnum.DWD_10MIN, {2023}),
        ("dwd_15min_data/dwd_15min_2024_Duesseldorf_6.7686_51.2960.csv", WeatherDataSourceEnum.DWD_15MIN, {2024}),
    ],
)
def test_the_shipped_dwd_files_declare_their_year(
    relative: str, source: WeatherDataSourceEnum, expected: set
) -> None:
    """The DWD files outside the catalogue: each one holds a single year, whatever its name spans."""
    assert WeatherSourceFiles.data_years(source, str(WEATHER_DIRECTORY / relative)) == frozenset(expected)


@pytest.mark.base
def test_every_shipped_dwd_file_is_covered() -> None:
    """A new file in the two DWD directories is a new case above, not an unread one."""
    shipped = sorted(
        path.relative_to(WEATHER_DIRECTORY).as_posix()
        for directory in ("dwd_10min_data", "dwd_15min_data")
        for path in (WEATHER_DIRECTORY / directory).glob("*.csv")
    )
    assert shipped == [
        "dwd_10min_data/dwd_10min_2021-2022_AACHEN_6.08_50.77.csv",
        "dwd_10min_data/dwd_10min_2023-2024_Aachen_6.08_50.77.csv",
        "dwd_15min_data/dwd_15min_2024_Duesseldorf_6.7686_51.2960.csv",
    ]


@pytest.mark.base
def test_an_era5_file_declares_the_years_of_its_rows(tmp_path: pathlib.Path) -> None:
    """No ERA5 file ships, so a small one in the reader's layout stands in; several years are all read."""
    path = tmp_path / "era5.csv"
    path.write_text(
        "location,longitude,latitude\n"
        "Somewhere,6.0,50.0\n"
        "year,month,day,hour,minute,temperature\n"
        "2018,12,31,23,0,1.0\n"
        "2019,1,1,0,0,2.0\n",
        encoding="utf-8",
    )
    assert WeatherSourceFiles.data_years(WeatherDataSourceEnum.ERA5, str(path)) == frozenset({2018, 2019})


@pytest.mark.base
def test_a_file_without_its_year_column_is_refused(tmp_path: pathlib.Path) -> None:
    """A file in the wrong layout names the column it lacks rather than declaring nothing."""
    path = tmp_path / "no_year.csv"
    path.write_text("a\nb\nmonth,day\n1,1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="'year'"):
        WeatherSourceFiles.data_years(WeatherDataSourceEnum.DWD_15MIN, str(path))


@pytest.mark.base
def test_the_years_are_read_once_per_file_state(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A second question about an unchanged file is answered from the cache; a rewritten one is re-read."""
    reads: List[str] = []
    read_csv = pd.read_csv

    def counting_read_csv(path: Any, *args: Any, **kwargs: Any) -> Any:
        reads.append(str(path))
        return read_csv(path, *args, **kwargs)

    monkeypatch.setattr(calculation.pd, "read_csv", counting_read_csv)
    path = tmp_path / "era5.csv"
    header = "location,longitude,latitude\nSomewhere,6.0,50.0\nyear,month\n"
    path.write_text(header + "2019,1\n", encoding="utf-8")
    assert WeatherSourceFiles.data_years(WeatherDataSourceEnum.ERA5, str(path)) == frozenset({2019})
    assert WeatherSourceFiles.data_years(WeatherDataSourceEnum.ERA5, str(path)) == frozenset({2019})
    assert len(reads) == 1

    path.write_text(header + "2019,1\n2020,1\n", encoding="utf-8")
    assert WeatherSourceFiles.data_years(WeatherDataSourceEnum.ERA5, str(path)) == frozenset({2019, 2020})
    assert len(reads) == 2


def prepared_weather(
    tmp_path: pathlib.Path,
    location: Any,
    year: int,
    monkeypatch: pytest.MonkeyPatch,
    weather_year: Optional[int] = None,
) -> List[str]:
    """Run ``i_prepare_simulation`` of a weather over ``location`` in ``year``, from a filed cache entry.

    The series come from a small frame of zeros, so that the test measures what the preparation logs rather than waiting
    for the producer. The frame gets a key of its own: under the key of the station's real weather, every later run that
    shares the cache directory would read the zeros.

    Returns:
        The INFO messages logged.
    """
    parameters = one_day(weather_year=weather_year, year=year)
    parameters.cache_dir_path = str(tmp_path)
    config = weather.WeatherConfig.for_location("Weather", location, -10.0)
    component = weather.Weather(my_simulation_parameters=parameters, config=config)
    monkeypatch.setattr(WeatherSourceFiles, "content_hash", classmethod(lambda *_args: f"{parameters.timesteps} rows of zeros"))
    entry = fft.weather_cache_entry(config, parameters)
    labels = pd.date_range(
        parameters.start_date,
        periods=parameters.timesteps,
        freq=f"{parameters.seconds_per_timestep}s",
        name=calculation.ProducedFrame.INDEX_NAME,
    )
    frame = pd.DataFrame(
        {column: [0.0] * parameters.timesteps for column in calculation.PRODUCED_COLUMNS}, index=labels
    )
    with entry.writing() as temporary_cache_filepath:
        frame.to_csv(temporary_cache_filepath)

    messages: List[str] = []
    monkeypatch.setattr(log, "information", lambda message, *args, **kwargs: messages.append(message))
    fft.prepare_components(component)
    component.i_prepare_simulation()
    return messages


@pytest.mark.base
def test_a_2021_run_over_a_2019_file_says_so_at_info(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The mismatch is one INFO line."""
    monkeypatch.setattr(log, "warning", lambda *args, **kwargs: pytest.fail("the mismatch is not a warning"))
    messages = prepared_weather(tmp_path, weather.LocationEnum.DE, 2021, monkeypatch)

    notes = [message for message in messages if "by position" in message]
    assert len(notes) == 1 and "2019" in notes[0] and "2021" in notes[0]


@pytest.mark.base
def test_a_run_in_the_files_own_year_says_nothing(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A 2019 run over a 2019 file is what the file is, and is not remarked on."""
    messages = prepared_weather(tmp_path, weather.LocationEnum.DE, 2019, monkeypatch)
    assert not [message for message in messages if "by position" in message]


@pytest.mark.base
def test_a_test_reference_year_has_no_weather_year(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A TRY belongs to no year: nothing is remarked on."""
    messages = prepared_weather(tmp_path, weather.LocationEnum.AACHEN, 2021, monkeypatch)
    assert not [message for message in messages if "by position" in message]


@pytest.mark.base
def test_an_unreadable_year_leaves_an_unset_run_as_it_was(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A data file whose year cannot be read (a user's own file without the column) still runs unset."""

    def unreadable(*_args: Any, **_kwargs: Any) -> None:
        raise ValueError("no year column 'Year'")

    monkeypatch.setattr(calculation.WeatherSourceFiles, "data_years", classmethod(unreadable))
    messages = prepared_weather(tmp_path, weather.LocationEnum.DE, 2021, monkeypatch)
    assert [message for message in messages if "no readable year" in message]


# --------------------------------------------------------------------------------------------------
# Select weather year W and move it onto calendar year C by same date
# --------------------------------------------------------------------------------------------------


def _synthetic_year_frame(
    year: int,
    *,
    freq: str = "1h",
    tz: Any = datetime.timezone(datetime.timedelta(hours=1)),
    minutes_offset: int = 0,
    temperature_offset: float = 0.0,
) -> pd.DataFrame:
    """Build a full-year raw frame whose temperature encodes ``(month, day, hour)`` uniquely."""
    days = 366 if pd.Timestamp(year, 1, 1).is_leap_year else 365
    steps_per_day = int(pd.Timedelta(days=1) // pd.Timedelta(freq))
    start = pd.Timestamp(year, 1, 1, tz=tz) + pd.Timedelta(minutes=minutes_offset)
    index = pd.date_range(start=start, periods=days * steps_per_day, freq=freq)
    labels = index.tz_convert("UTC").tz_localize(None) + (
        index[0].utcoffset() - (index[0].dst() or datetime.timedelta(0))
        if index.tz is not None
        else datetime.timedelta(0)
    )
    encoded = labels.month * 10000.0 + labels.day * 100.0 + labels.hour + labels.minute / 60.0 + temperature_offset
    return pd.DataFrame({"T": encoded, "GHI": encoded * 2.0}, index=index)


def _write_multi_year_era5_file(directory: pathlib.Path, years: List[int]) -> str:
    """Write a multi-year hourly ERA5 CSV whose temperature and irradiance identify both year and calendar date."""
    frames: List[pd.DataFrame] = []
    for year in years:
        days = 366 if pd.Timestamp(year, 1, 1).is_leap_year else 365
        hours = pd.date_range(f"{year}-01-01", periods=days * 24, freq="h")
        year_tag = float(year - 2000)
        day_signal = hours.month * 10.0 + hours.day * 0.1 + hours.hour * 0.001
        # Keep irradiance strictly daytime (hours 10..14 UTC) so zenith clamping is untouched and DNI varies cleanly.
        daytime = (hours.hour >= 10) & (hours.hour <= 14)
        ghi = np.where(daytime, 400.0 + year_tag * 5.0 + hours.month * 2.0, 0.0)
        direct = 0.7 * ghi
        frames.append(
            pd.DataFrame(
                {
                    "year": hours.year,
                    "month": hours.month,
                    "day": hours.day,
                    "hour": hours.hour,
                    "minute": 0,
                    "temperature": year_tag + day_signal * 0.01,
                    "pressure": 1013.0,
                    "wind_direction": 180.0,
                    "wind_speed": 2.5,
                    "global_irradiance": ghi,
                    "direct_irradiance": direct,
                    "relative_humidity": 75.0,
                }
            )
        )
    combined = pd.concat(frames, ignore_index=True)
    path = directory / "multi_year_era5.csv"
    header = "location,longitude,latitude,utc_offset_in_hours\nTestCity,6.08,50.77,1\n"
    path.write_text(header + combined.to_csv(index=False), encoding="utf-8")
    return str(path)


def _write_multi_year_nsrdb_15min_file(directory: pathlib.Path) -> str:
    """Write a multi-year (2019 non-leap + 2020 leap) quarter-hourly NSRDB CSV in UTC+0."""
    frames: List[pd.DataFrame] = []
    for year, base_temp in ((2019, 10.0), (2020, 20.0)):
        days = 366 if year == 2020 else 365
        stamps = pd.date_range(f"{year}-01-01", periods=days * 96, freq="15min")
        frames.append(
            pd.DataFrame(
                {
                    "Year": stamps.year,
                    "Month": stamps.month,
                    "Day": stamps.day,
                    "Hour": stamps.hour,
                    "Minute": stamps.minute,
                    "Temperature": base_temp + stamps.month * 0.1 + stamps.day * 0.001,
                    "DHI": 0.0,
                    "GHI": 0.0,
                    "DNI": 0.0,
                    "Pressure": 1013.0,
                    "Wind Speed": 3.0,
                    "Wind Direction": 180.0,
                    "Relative Humidity": 70.0,
                }
            )
        )
    combined = pd.concat(frames, ignore_index=True)
    path = directory / "multi_year_nsrdb_15min.csv"
    header = (
        "Source,Location ID,Latitude,Longitude,Time Zone,Local Time Zone\n"
        "NSRDB,12345,51.49,-0.10,0,0\n"
    )
    path.write_text(header + combined.to_csv(index=False), encoding="utf-8")
    return str(path)


@pytest.mark.base
class TestYearLayout:
    """The year column of a file, read cell by cell."""

    LAYOUT = YearLayout("year", 2, 1, ("month", "day", "hour"))

    def test_years_and_lines(self) -> None:
        """Catches a changed year, and a line number that does not count the header lines."""
        assert self.LAYOUT.years_of(pd.Series([2019, 2020]), "file.csv").tolist() == [2019, 2020]
        assert self.LAYOUT.line_of(0) == 4

    @pytest.mark.parametrize("cell", ["BROKEN", None, 2019.5, float("inf")])
    def test_a_cell_that_is_no_year_is_refused_with_its_line(self, cell: Any) -> None:
        """Catches a row left out without a word because its year cannot be read."""
        with pytest.raises(ValueError, match=r"file\.csv.*'year' in line 5, which is not a year"):
            self.LAYOUT.years_of(pd.Series([2019, cell, 2019]), "file.csv")


def _hours_of(*years: int) -> pd.DataFrame:
    """Return an hourly table of whole years, one after the other, with their dates and a value per row."""
    hours = pd.DatetimeIndex([hour for year in years for hour in pd.date_range(f"{year}-01-01", f"{year}-12-31 23:00", freq="h")])
    return pd.DataFrame({"year": hours.year, "month": hours.month, "day": hours.day, "hour": hours.hour, "value": np.arange(len(hours))})


@pytest.mark.base
class TestRowsOfTheWeatherYear:
    """:meth:`WeatherYearSelection.rows_of`."""

    LAYOUT = YearLayout("year", 2, 1, ("month", "day", "hour"))

    def rows_of(self, table: pd.DataFrame, weather_year: Optional[int]) -> pd.DataFrame:
        """Select a weather year for a run of 2021."""
        return WeatherYearSelection(2021, weather_year).rows_of(table, self.LAYOUT, "multi.csv")

    def test_each_year_is_taken_whole_with_an_index_from_zero(self) -> None:
        """Catches rows of the wrong year, or an index that later lookups by position would misread."""
        table = _hours_of(2019, 2020)
        pd.testing.assert_frame_equal(self.rows_of(table, 2019), table.iloc[:8760], check_exact=True)
        pd.testing.assert_frame_equal(self.rows_of(table, 2020), table.iloc[8760:].reset_index(drop=True), check_exact=True)
        assert self.rows_of(table, None) is table
        assert (WeatherYearSelection(2021).stamped_year, WeatherYearSelection(2021, 2019).stamped_year) == (2021, 2019)

    def test_hours_counted_from_one_are_read_as_such(self) -> None:
        """Catches the hourly NSRDB files, whose day has the hours 1 to 24, taken for shifted ones."""
        table = _hours_of(2019)
        table["hour"] += 1
        selected = WeatherYearSelection(2021, 2019).rows_of(table, self.LAYOUT._replace(first_hour=1), "file.dat")
        pd.testing.assert_frame_equal(selected, table, check_exact=True)
        with pytest.raises(ValueError, match="'1' in its column 'hour' in line 4, where the row of 2019-01-01 00:00:00 is due"):
            self.rows_of(table, 2019)

    def test_a_year_or_column_that_is_missing_and_a_part_of_a_year_are_refused(self) -> None:
        """Catches a year served although the file does not have it whole."""
        table = _hours_of(2019, 2020)
        with pytest.raises(ValueError, match=r"multi\.csv.*weather_year=2022; available years: 2019, 2020"):
            self.rows_of(table, 2022)
        for column in ("year", "day"):
            with pytest.raises(ValueError, match=f"multi.csv.*has no column '{column}'"):
                self.rows_of(table.drop(columns=column), 2019)
        with pytest.raises(ValueError, match=r"Year 2020.*holds 8760 rows, not the 8784.*available years: 2019, 2020"):
            self.rows_of(table.iloc[:-24], 2020)

    def test_rows_out_of_order_are_refused_with_the_first_wrong_line(self) -> None:
        """Catches the right number of rows on the wrong dates: two days swapped, a day twice, an unreadable cell."""
        table = _hours_of(2019, 2020)
        first_day, second_day = table.iloc[8760:8784], table.iloc[8784:8808]
        rest = table.iloc[8808:]
        for days, line in (((second_day, first_day), 8764), ((first_day, first_day), 8788)):
            broken = pd.concat([table.iloc[:8760], *days, rest], ignore_index=True)
            with pytest.raises(ValueError, match=f"in its column 'day' in line {line}, where the row of 2020-01-0"):
                self.rows_of(broken, 2020)
            assert len(self.rows_of(broken, 2019)) == 8760
        unreadable = table.astype({"hour": object})
        unreadable.loc[8765, "hour"] = "?"
        with pytest.raises(ValueError, match=r"'\?' in its column 'hour' in line 8769"):
            self.rows_of(unreadable, 2020)


@pytest.mark.base
class TestOnCalendar:
    """:meth:`WeatherYearSelection.on_calendar` and :meth:`WeatherYearSelection.interpolated_on_calendar`."""

    @pytest.mark.parametrize("year", [2019, 2020])
    def test_same_year_is_the_identity(self, year: int) -> None:
        """Catches any change of a value or a label when the weather year is the calendar year or is not set."""
        raw = _synthetic_year_frame(year)
        pd.testing.assert_frame_equal(WeatherYearSelection(year, year).on_calendar(raw), raw, check_exact=True)
        assert WeatherYearSelection(year).on_calendar(raw) is raw

    @pytest.mark.parametrize("minutes_offset", [0, 30])
    def test_non_leap_onto_leap_copies_feb_28_to_feb_29_and_keeps_real_dec_31(self, minutes_offset: int) -> None:
        """Catches positional drift after 28 Feb, missing 29 Feb copy, or flat-padded 31 Dec on both anchors."""
        raw = _synthetic_year_frame(2019, minutes_offset=minutes_offset)
        moved = WeatherYearSelection(2020, 2019).on_calendar(raw)

        assert moved.index.equals(_synthetic_year_frame(2020, minutes_offset=minutes_offset).index)
        assert moved.loc["2020-02-29", "T"].tolist() == raw.loc["2019-02-28", "T"].tolist()
        for date in ("01-01", "02-28", "03-01", "12-31"):
            assert moved.loc[f"2020-{date}", "T"].tolist() == raw.loc[f"2019-{date}", "T"].tolist()

    def test_leap_onto_non_leap_drops_feb_29_and_aligns_march_through_december(self) -> None:
        """Catches leftover 29 Feb rows or a 1-day shift from 1 March onward when remapping leap -> 365."""
        raw = _synthetic_year_frame(2024, freq="15min")
        moved = WeatherYearSelection(2021, 2024).on_calendar(raw)

        # The temperature encodes the date without the year, so a frame of 2021 itself is what has to come out.
        pd.testing.assert_frame_equal(moved, _synthetic_year_frame(2021, freq="15min"), check_exact=True)

    def test_leap_onto_leap_preserves_feb_29_verbatim(self) -> None:
        """Catches dropping or overwriting 29 Feb when both W and C are leap years."""
        moved = WeatherYearSelection(2024, 2020).on_calendar(_synthetic_year_frame(2020))
        pd.testing.assert_frame_equal(moved, _synthetic_year_frame(2024), check_exact=True)

    def test_only_a_whole_year_at_a_fixed_offset_is_moved(self) -> None:
        """Catches a frame of another year, one with a gap or a late start, or one in a clock with daylight saving."""
        raw = _synthetic_year_frame(2019)
        shifted = raw.set_axis(raw.index + pd.Timedelta(days=1), axis="index")
        for frame in (_synthetic_year_frame(2020), raw.iloc[:-24], raw.drop(index=raw.index[100]), shifted, _synthetic_year_frame(2019, tz="Europe/Berlin")):
            with pytest.raises(ValueError, match="Only a whole year 2019, evenly spaced at a fixed offset from UTC, can be moved onto 2021"):
                WeatherYearSelection(2021, 2019).on_calendar(frame)

    @pytest.mark.parametrize("calendar_year, weather_year", [(2020, 2019), (2021, 2020), (2021, 2019), (2019, 2019), (2019, None)])
    def test_values_between_two_samples_lie_between_the_samples_of_the_calendar_year(
        self, calendar_year: int, weather_year: Optional[int]
    ) -> None:
        """Catches a half hour before or after 29 February that still lies between two samples of the file."""
        selection = WeatherYearSelection(calendar_year, weather_year)
        samples = _synthetic_year_frame(selection.stamped_year, freq="30min")
        samples.loc[samples.index.minute == 30, "T"] = np.nan
        samples.loc[samples.index.minute == 0, "GHI"] = np.nan
        interpolated = samples.interpolate(method="linear", limit_direction="both")

        moved = selection.interpolated_on_calendar(interpolated, samples)

        expected = selection.on_calendar(samples).interpolate(method="linear", limit_direction="both")
        pd.testing.assert_frame_equal(moved, expected, check_exact=True)


@pytest.mark.base
@pytest.mark.parametrize("calendar_year_after_weather_year", [0, 1, 3])
@pytest.mark.parametrize(
    "data_source, relative_path, year",
    [
        (WeatherDataSourceEnum.NSRDB, "NSRDB/Madrid/Madrid", 2019),
        (WeatherDataSourceEnum.NSRDB_15MIN, "NSRDB_15min/Potsdam/742114_52.41_13.06_2019.csv", 2019),
        (WeatherDataSourceEnum.DWD_10MIN, "dwd_10min_data/dwd_10min_2021-2022_AACHEN_6.08_50.77.csv", 2021),
        (WeatherDataSourceEnum.DWD_15MIN, "dwd_15min_data/dwd_15min_2024_Duesseldorf_6.7686_51.2960.csv", 2024),
        (WeatherDataSourceEnum.OPEN_METEO, "open_meteo/spain/bilbao-airport_43.298_-2.906_2019.csv", 2019),
    ],
    ids=lambda item: item.value if isinstance(item, WeatherDataSourceEnum) else str(item),
)
def test_a_weather_year_gives_the_frame_of_an_unset_run_of_that_year_by_date(
    data_source: WeatherDataSourceEnum, relative_path: str, year: int, calendar_year_after_weather_year: int
) -> None:
    """Catches a changed value when W == C, and a reader that is not given W when they differ.

    An unset run of the file's own year reads every row on its own date. A weather year has to bring the same values
    onto the same dates of any calendar year, one with and one without a 29 February among them.
    """
    path = str(WEATHER_DIRECTORY / relative_path)
    station = calculation.get_coordinates(path, data_source)
    own_year = WeatherSeriesInputs(
        data_source=data_source,
        source_content_hash="0" * 64,
        year=year,
        seconds_per_timestep=3600,
        latitude_in_degrees=float(station["latitude"]),
        longitude_in_degrees=float(station["longitude"]),
        source_path=path,
    )
    calendar_year = year + calendar_year_after_weather_year
    with_weather_year = dataclasses.replace(own_year, year=calendar_year, weather_year=year)

    unset = calculation.read_source_data(own_year)
    by_date = calculation.read_source_data(with_weather_year)

    if calendar_year == year:
        pd.testing.assert_frame_equal(by_date, unset, check_exact=True)
    assert set(by_date.index.year) == {calendar_year}
    for date in ("01-01", "02-27", "03-02", "07-01", "12-31"):
        pd.testing.assert_frame_equal(
            by_date.loc[f"{calendar_year}-{date}"].reset_index(drop=True), unset.loc[f"{year}-{date}"].reset_index(drop=True), check_exact=True
        )


@pytest.mark.base
def test_same_year_produced_series_are_bit_identical_to_unset(tmp_path: pathlib.Path) -> None:
    """Catches any end-to-end drift in WeatherYearSeries when W == C compared to leaving weather_year unset."""
    config = weather.WeatherConfig.for_location("Weather", weather.LocationEnum.DE, -10.0)
    params_unset = SimulationParameters.one_day_only(year=2019, seconds_per_timestep=3600)
    params_unset.cache_dir_path = str(tmp_path)
    params_set = SimulationParameters(
        datetime.datetime(2019, 1, 1), datetime.datetime(2019, 1, 2), 3600, weather_year=2019
    )
    params_set.cache_dir_path = str(tmp_path)

    comp_unset = weather.Weather(my_simulation_parameters=params_unset, config=config)
    comp_set = weather.Weather(my_simulation_parameters=params_set, config=config)
    fft.prepare_alone(comp_unset)
    fft.prepare_alone(comp_set)

    assert list(comp_set.year_series.standard_time_labels) == list(comp_unset.year_series.standard_time_labels)
    for name in WeatherYearSeries.COLUMN_PER_SERIES:
        assert getattr(comp_set.year_series, name).tobytes() == getattr(comp_unset.year_series, name).tobytes(), name


@pytest.mark.base
def test_multi_year_era5_selects_w_remaps_onto_c_keeps_sun_on_c_and_derives_dni_on_w(tmp_path: pathlib.Path) -> None:
    """Catches wrong year selection, sun moving off C, or DNI derived on C instead of W."""
    path = _write_multi_year_era5_file(tmp_path, [2019, 2020])
    station = calculation.get_coordinates(path, WeatherDataSourceEnum.ERA5)

    def produce(calendar_year: int, weather_year: int) -> pd.DataFrame:
        return calculation.produce_weather_series(
            WeatherSeriesInputs(
                data_source=WeatherDataSourceEnum.ERA5,
                source_content_hash="0" * 64,
                year=calendar_year,
                seconds_per_timestep=3600,
                latitude_in_degrees=float(station["latitude"]),
                longitude_in_degrees=float(station["longitude"]),
                source_path=path,
                weather_year=weather_year,
            )
        )

    w2019_on_2021 = produce(calendar_year=2021, weather_year=2019)
    w2020_on_2021 = produce(calendar_year=2021, weather_year=2020)
    w2019_on_2020 = produce(calendar_year=2020, weather_year=2019)

    assert len(w2019_on_2021) == 365 * 24 and len(w2020_on_2021) == 365 * 24
    assert len(w2019_on_2020) == 366 * 24
    # Weather values come from W, so 2019 and 2020 differ on the same calendar year 2021.
    assert w2019_on_2021.loc["2021-06-21 12:00", "t_out"] != w2020_on_2021.loc["2021-06-21 12:00", "t_out"]
    assert w2020_on_2021.loc["2021-06-21 12:00", "t_out"] - w2019_on_2021.loc["2021-06-21 12:00", "t_out"] == pytest.approx(
        1.0, abs=1e-6
    )
    # Sun series depend only on calendar year C, so W=2019 and W=2020 on C=2021 are bit-identical.
    for sun_column in ("altitude", "azimuth", "apparent_zenith", "DNIextra"):
        assert w2019_on_2021[sun_column].to_numpy().tobytes() == w2020_on_2021[sun_column].to_numpy().tobytes(), sun_column

    # DNI is derived on the W-stamped frame before remapping onto C.
    raw_2020_on_2020 = calculation.read_era5_data(path, 2020, weather_year=2020)
    raw_2020_on_2021 = calculation.read_era5_data(path, 2021, weather_year=2020)
    assert raw_2020_on_2021.loc["2021-06-21", "DNI"].tolist() == raw_2020_on_2020.loc["2020-06-21", "DNI"].tolist()

    # Non-leap 2019 onto leap 2020: 29 Feb copies 28 Feb and 31 Dec is real 2019-12-31.
    raw_2019_on_2020 = calculation.read_era5_data(path, 2020, weather_year=2019)
    raw_2019_on_2019 = calculation.read_era5_data(path, 2019, weather_year=2019)
    assert raw_2019_on_2020.loc["2020-02-29", "T"].tolist() == raw_2019_on_2019.loc["2019-02-28", "T"].tolist()
    assert raw_2019_on_2020.loc["2020-12-31", "T"].tolist() == raw_2019_on_2019.loc["2019-12-31", "T"].tolist()
    # The half hour before the copied day lies between the samples of 2020, not between those of the file.
    around_midnight = raw_2019_on_2020.loc["2020-02-28 23:00":"2020-02-29 00:00", "T"]  # type: ignore[misc]
    assert around_midnight.iloc[1] == pytest.approx((around_midnight.iloc[0] + around_midnight.iloc[2]) / 2, abs=1e-12)
    assert around_midnight.iloc[1] != raw_2019_on_2019.loc["2019-02-28 23:30", "T"].item()


@pytest.mark.base
def test_multi_year_nsrdb_15min_selects_each_year_and_refuses_missing_year(tmp_path: pathlib.Path) -> None:
    """Catches multi-year NSRDB_15MIN selection failing on leap/non-leap years or missing year errors."""
    path = _write_multi_year_nsrdb_15min_file(tmp_path)

    raw_2020_on_2021 = calculation.read_nsrdb_15min_data(path, 2021, weather_year=2020)
    raw_2019_on_2020 = calculation.read_nsrdb_15min_data(path, 2020, weather_year=2019)

    assert len(raw_2020_on_2021) == 365 * 96
    assert raw_2020_on_2021.loc["2021-07-01 12:00", "T"] == pytest.approx(20.701)
    assert len(raw_2019_on_2020) == 366 * 96
    assert raw_2019_on_2020.loc["2020-02-29", "T"].tolist() == raw_2019_on_2020.loc["2020-02-28", "T"].tolist()
    assert raw_2019_on_2020.loc["2020-12-31 23:45", "T"] == pytest.approx(11.231)

    with pytest.raises(ValueError, match=r"weather_year=2022.*available years: 2019, 2020"):
        calculation.read_nsrdb_15min_data(path, 2021, weather_year=2022)


@pytest.mark.base
def test_shipped_non_leap_sources_cover_full_leap_year_when_remapped_and_refuse_when_unset(
    tmp_path: pathlib.Path,
) -> None:
    """Catches 365->leap remapping failing on shipped hourly NSRDB or 15-min NSRDB, or breaking unset refusal."""
    # Shipped hourly NSRDB (00:30 anchor) remapped 2019 -> 2020: full 366-day year via interpolate(..., 2020).
    madrid_config = weather.WeatherConfig.for_location("Weather", weather.LocationEnum.MADRID, -5.0)
    madrid_raw = calculation.read_nsrdb_data(madrid_config.source_path, 2020, weather_year=2019)
    madrid_one_minute = calculation.interpolate(madrid_raw["T"], 2020)
    assert len(madrid_raw) == 366 * 24
    assert madrid_raw.loc["2020-02-29", "T"].tolist() == madrid_raw.loc["2020-02-28", "T"].tolist()
    assert len(madrid_one_minute) == 366 * 24 * 60
    assert madrid_one_minute.index[0] == pd.Timestamp("2020-01-01 00:00", tz=madrid_raw.index.tz)
    assert madrid_one_minute.index[-1] == pd.Timestamp("2020-12-31 23:59", tz=madrid_raw.index.tz)

    # Shipped NSRDB_15MIN (Potsdam 2019): full leap year 2020 succeeds with weather_year=2019, refuses when unset.
    potsdam = weather.WeatherConfig.for_location("Weather", weather.LocationEnum.DE, -10.0)
    params_remapped = SimulationParameters.full_year(year=2020, seconds_per_timestep=3600)
    params_remapped.weather_year = 2019
    params_remapped.cache_dir_path = str(tmp_path)
    component_remapped = weather.Weather(my_simulation_parameters=params_remapped, config=potsdam)
    fft.prepare_alone(component_remapped)
    assert len(component_remapped.year_series.temperature_outside_in_celsius) == 366 * 24
    assert component_remapped.window_offset_in_timesteps == 0

    params_unset = SimulationParameters.full_year(year=2020, seconds_per_timestep=3600)
    params_unset.cache_dir_path = str(tmp_path)
    component_unset = weather.Weather(my_simulation_parameters=params_unset, config=potsdam)
    fft.prepare_components(component_unset)
    with pytest.raises(WindowOffsetError, match="2020 is a leap year"):
        component_unset.i_prepare_simulation()


@pytest.mark.base
def test_shipped_leap_dwd_15min_remaps_onto_non_leap_year_dropping_feb_29(tmp_path: pathlib.Path) -> None:
    """Catches leap->365 remapping on shipped DWD_15MIN (2024 -> 2021) failing to drop 29 Feb or align dates."""
    dwd_path = str(WEATHER_DIRECTORY / "dwd_15min_data/dwd_15min_2024_Duesseldorf_6.7686_51.2960.csv")
    raw_2024 = calculation.read_dwd_15min_data(dwd_path, 2024, weather_year=2024)
    raw_2021 = calculation.read_dwd_15min_data(dwd_path, 2021, weather_year=2024)

    assert len(raw_2024) == 366 * 96
    assert len(raw_2021) == 365 * 96
    assert raw_2021.loc["2021-02-28", "T"].tolist() == raw_2024.loc["2024-02-28", "T"].tolist()
    assert raw_2021.loc["2021-03-01", "T"].tolist() == raw_2024.loc["2024-03-01", "T"].tolist()
    assert raw_2021.loc["2021-12-31", "T"].tolist() == raw_2024.loc["2024-12-31", "T"].tolist()
    # DNI was derived on the 2024-stamped frame before remapping onto 2021.
    assert raw_2021.loc["2021-06-21", "DNI"].tolist() == raw_2024.loc["2024-06-21", "DNI"].tolist()

    # Mid-year July window on C=2021 with W=2024 resolves to row 4344 and serves 2024-07-01 weather.
    config = weather.WeatherConfig.for_data_file("Weather", dwd_path, WeatherDataSourceEnum.DWD_15MIN, -10.0)
    params = SimulationParameters(
        datetime.datetime(2021, 7, 1), datetime.datetime(2021, 7, 8), 3600, weather_year=2024
    )
    params.cache_dir_path = str(tmp_path)
    component = weather.Weather(my_simulation_parameters=params, config=config)
    fft.prepare_alone(component)
    assert component.window_offset_in_timesteps == 181 * 24
    assert len(component.year_series.temperature_outside_in_celsius) == 365 * 24


@pytest.mark.base
def test_midyear_window_slicing_and_cold_warm_cache_parity_across_remapped_years(
    tmp_path: pathlib.Path
) -> None:
    """Catches wrong window offset across a leap boundary, wrong stepped output, or cold/warm cache mismatch."""
    config = weather.WeatherConfig.for_location("Weather", weather.LocationEnum.DE, -10.0)

    # The reference temperatures of 2019 on its own dates.
    params_2019 = SimulationParameters(
        datetime.datetime(2019, 1, 1), datetime.datetime(2019, 1, 2), 3600, weather_year=2019
    )
    params_2019.cache_dir_path = str(tmp_path)
    ref_2019 = weather.Weather(my_simulation_parameters=params_2019, config=config)
    fft.prepare_alone(ref_2019)

    # The cache holds nothing of 2020 yet, so this is a true cold computation followed by a warm cache hit for W=2019 on C=2020.
    params_leap = SimulationParameters(
        datetime.datetime(2020, 2, 29), datetime.datetime(2020, 3, 2), 3600, weather_year=2019
    )
    params_leap.cache_dir_path = str(tmp_path)
    cold = weather.Weather(my_simulation_parameters=params_leap, config=config)
    warm = weather.Weather(my_simulation_parameters=params_leap, config=config)
    fft.prepare_alone(cold)
    fft.prepare_alone(warm)

    assert cold.window_offset_in_timesteps == warm.window_offset_in_timesteps == 59 * 24
    for name in WeatherYearSeries.COLUMN_PER_SERIES:
        assert getattr(cold.year_series, name).tobytes() == getattr(warm.year_series, name).tobytes(), name

    # Step through 29 Feb (steps 0..23) and 1 Mar (steps 24..47) and verify outputs match 2019-02-28 / 2019-03-01.
    outputs = cold.get_outputs()
    for global_index, output in enumerate(outputs):
        output.global_index = global_index
    stsv = SingleTimeStepValues(len(outputs))
    feb_29_temps: List[float] = []
    mar_1_temps: List[float] = []
    for step in range(48):
        cold.i_simulate(step, stsv, False)
        temp = stsv.values[cold.air_temperature_output.global_index]
        (feb_29_temps if step < 24 else mar_1_temps).append(temp)

    # Interior hours 0..22 of 29 Feb match 28 Feb bit-for-bit; hour 23 bridges to 1 Mar instead of 29 Feb.
    ref_temps = ref_2019.year_series.temperature_outside_in_celsius
    feb_28_offset = 58 * 24
    mar_1_offset = 59 * 24
    assert feb_29_temps[:23] == list(ref_temps[feb_28_offset : feb_28_offset + 23])
    assert mar_1_temps == list(ref_temps[mar_1_offset : mar_1_offset + 24])

    # Mid-year July window in leap 2020 uses leap offset 182 * 24 (not 181 * 24) and hits the warm cache.
    params_july = SimulationParameters(
        datetime.datetime(2020, 7, 1), datetime.datetime(2020, 7, 8), 3600, weather_year=2019
    )
    params_july.cache_dir_path = str(tmp_path)
    july = weather.Weather(my_simulation_parameters=params_july, config=config)
    fft.prepare_alone(july)
    assert july.window_offset_in_timesteps == 182 * 24
    july_ref_offset = 181 * 24
    assert list(july.year_series.temperature_outside_in_celsius[182 * 24 : 182 * 24 + 24]) == list(
        ref_temps[july_ref_offset : july_ref_offset + 24]
    )


@pytest.mark.base
def test_remapped_run_logs_remapping_note_instead_of_positional_note(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches a remapped run falsely logging that weather was laid onto C by position."""
    messages_remapped = prepared_weather(tmp_path / "remapped", weather.LocationEnum.DE, 2021, monkeypatch, weather_year=2019)
    assert not [msg for msg in messages_remapped if "by position" in msg]
    [note] = [msg for msg in messages_remapped if "by date" in msg]
    assert "2019" in note and "2021" in note

    messages_same = prepared_weather(tmp_path / "same", weather.LocationEnum.DE, 2019, monkeypatch, weather_year=2019)
    assert not [msg for msg in messages_same if "by position" in msg or "by date" in msg]
