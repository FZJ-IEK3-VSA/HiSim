"""The anchors of a run's window in a year-long profile: the offset primitive, the leap-year refusal and the weather.

A run that starts on 1 July has to read the weather of 1 July, and the only way to find that row is to
look the start up among the labels the source delivered (``hisim/window_offset.py``). These tests pin
the four anchors that make the lookup trustworthy:

1. **First-timestep identity.** For every source, the first delivered label is 1 January 00:00 and a
   run from 1 January resolves to row 0, which is what every run did before.
2. **The DST phase pins.** The clock is standard time, so 1 July resolves to row 260 640 of a minutely
   Berlin profile -- the row a full-year run labels "1 July 00:00" -- and not to the wall-clock row
   260 580 or, in a profile anchored at 00:30, to 260 550. A December window, where standard time and
   wall-clock time agree, is the mirror. No aggregate or KPI could catch an error here: it moves the
   weather by one hour and keeps every daily sum.
3. **Each reader's first label.** Every reader anchors its rows in the place's standard time -- 00:30 for
   the German test reference years and EPW files, each file's declared ``Minute`` (00:30 for Madrid, 00:10
   for Seville) for hourly NSRDB files, 00:00 once the interpolation has padded the hourly sources, and
   00:00 for the sub-hourly and ERA5/Open-Meteo sources -- which is why the window is resolved against the
   delivered frame and not counted from 1 January.
4. **Cold then warm.** A July window read from a freshly filed cache entry is the window computed
   without one.
"""

import datetime
import pathlib
from typing import Any, Callable, ClassVar, Dict, List, Tuple

import numpy as np
import pandas as pd
import pytest

from hisim.caching import CacheSettings
from hisim.component import SingleTimeStepValues
from hisim.components import weather
from hisim.components.weather import calculation
from hisim.components.weather.calculation import WeatherDataSourceEnum, WeatherSeriesInputs
from hisim.components.weather.preparation import WeatherYearSeries
from hisim.simulationparameters import SimulationParameters
from hisim.window_offset import WindowOffset, WindowOffsetError
from tests import functions_for_testing as fft

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__email__ = "n.pflugradt@fz-juelich.de"
__status__ = "development"


class ShippedSources:
    """The weather files of each data source the anchors are measured on, relative to the weather directory.

    ``ERA5`` ships no file, so its test writes a small one of its own (:func:`write_era5_file`).
    """

    WEATHER_DIRECTORY: pathlib.Path = pathlib.Path(__file__).resolve().parent.parent / "hisim" / "inputs" / "weather"

    PATHS: ClassVar[Dict[WeatherDataSourceEnum, str]] = {
        WeatherDataSourceEnum.DWD_TRY: "test-reference-years_1995-2012_1-location/data_processed/aachen_center",
        WeatherDataSourceEnum.NSRDB: "NSRDB/Madrid/Madrid",
        WeatherDataSourceEnum.NSRDB_15MIN: "NSRDB_15min/Potsdam/742114_52.41_13.06_2019.csv",
        WeatherDataSourceEnum.DWD_10MIN: "dwd_10min_data/dwd_10min_2021-2022_AACHEN_6.08_50.77.csv",
        WeatherDataSourceEnum.DWD_15MIN: "dwd_15min_data/dwd_15min_2024_Duesseldorf_6.7686_51.2960.csv",
        WeatherDataSourceEnum.EPW: "EPW/Denver_Intl_AP/725650TYCST.epw",
        WeatherDataSourceEnum.OPEN_METEO: "open_meteo/spain/bilbao-airport_43.298_-2.906_2019.csv",
    }

    #: The first label of each sample file's raw frame: the anchor that file's own rows carry (for hourly NSRDB,
    #: each file declares its own sampling minute -- Madrid carries 00:30, Seville carries 00:10).
    RAW_FIRST_LABEL: ClassVar[Dict[WeatherDataSourceEnum, str]] = {
        WeatherDataSourceEnum.DWD_TRY: "2021-01-01 00:30:00+01:00",
        WeatherDataSourceEnum.NSRDB: "2021-01-01 00:30:00+01:00",
        WeatherDataSourceEnum.NSRDB_15MIN: "2021-01-01 00:00:00+01:00",
        WeatherDataSourceEnum.DWD_10MIN: "2021-01-01 00:00:00+01:00",
        WeatherDataSourceEnum.DWD_15MIN: "2021-01-01 00:00:00+01:00",
        WeatherDataSourceEnum.ERA5: "2021-01-01 00:00:00+00:00",
        WeatherDataSourceEnum.EPW: "2021-01-01 00:30:00-07:00",
        WeatherDataSourceEnum.OPEN_METEO: "2021-01-01 00:00:00+01:00",
    }

    #: The first label of the one-minute frame the producer computes from: the hourly sources are
    #: padded back to midnight by the interpolation, the others start where their file does.
    DELIVERED_FIRST_LABEL: ClassVar[Dict[WeatherDataSourceEnum, str]] = {
        WeatherDataSourceEnum.DWD_TRY: "2021-01-01 00:00:00+01:00",
        WeatherDataSourceEnum.NSRDB: "2021-01-01 00:00:00+01:00",
        WeatherDataSourceEnum.NSRDB_15MIN: "2021-01-01 00:00:00+01:00",
        WeatherDataSourceEnum.DWD_10MIN: "2021-01-01 00:00:00+01:00",
        WeatherDataSourceEnum.DWD_15MIN: "2021-01-01 00:00:00+01:00",
        WeatherDataSourceEnum.ERA5: "2021-01-01 00:00:00+00:00",
        WeatherDataSourceEnum.EPW: "2021-01-01 00:00:00-07:00",
        WeatherDataSourceEnum.OPEN_METEO: "2021-01-01 00:00:00+01:00",
    }

    @classmethod
    def path(cls, data_source: WeatherDataSourceEnum, tmp_path: pathlib.Path) -> str:
        """Return the file the reader of ``data_source`` opens, writing the ERA5 one when it is asked for.

        Args:
            data_source: the data source.
            tmp_path: where a written file goes.

        Returns:
            str: the configured source path.
        """
        if data_source == WeatherDataSourceEnum.ERA5:
            return write_era5_file(tmp_path)
        return str(cls.WEATHER_DIRECTORY / cls.PATHS[data_source])


def write_era5_file(tmp_path: pathlib.Path) -> str:
    """Write an hourly ERA5 export of 2021 with the header the reader expects, constant in every column.

    Args:
        tmp_path: the directory to write into.

    Returns:
        str: the file's path.
    """
    hours = pd.date_range("2021-01-01", periods=8760, freq="h")
    rows = pd.DataFrame(
        {
            "year": hours.year,
            "month": hours.month,
            "day": hours.day,
            "hour": hours.hour,
            "minute": 0,
            "temperature": 5.0,
            "pressure": 1013.0,
            "wind_direction": 180.0,
            "wind_speed": 3.0,
            "global_irradiance": 0.0,
            "direct_irradiance": 0.0,
            "relative_humidity": 80.0,
        }
    )
    path = tmp_path / "era5_2021.csv"
    with open(path, "w", encoding="utf-8") as stream:
        stream.write("location,longitude,latitude,utc_offset_in_hours\nSomewhere,6.08,50.77,0\n")
        rows.to_csv(stream, index=False)
    return str(path)


def one_minute_index(data_source: WeatherDataSourceEnum, tmp_path: pathlib.Path, year: int = 2021) -> pd.Series:
    """Read a source and bring it to one minute, exactly as the producer does before the sun position.

    Args:
        data_source: the data source.
        tmp_path: where the ERA5 file goes.
        year: the simulated year.

    Returns:
        pd.Series: the one-minute direct normal irradiance, whose index every produced column shares.
    """
    inputs = WeatherSeriesInputs(
        data_source=data_source,
        source_content_hash="not read here",
        year=year,
        seconds_per_timestep=60,
        latitude_in_degrees=50.78,
        longitude_in_degrees=6.08,
        source_path=ShippedSources.path(data_source, tmp_path),
    )
    raw = calculation.read_source_data(inputs)
    one_minute: pd.Series = calculation.resample_to_one_minute(raw, inputs)["DNI"]
    return one_minute


def berlin_wall_clock(labels: pd.DatetimeIndex, row: int) -> pd.Timestamp:
    """Return a standard-time label of a Berlin profile as German wall-clock time.

    Args:
        labels: standard-time labels of a Berlin profile (UTC+1 all year).
        row: the row.

    Returns:
        pd.Timestamp: the same instant in Europe/Berlin.
    """
    return (labels[row] - pd.Timedelta(hours=1)).tz_localize("UTC").tz_convert("Europe/Berlin")


@pytest.mark.base
def test_standard_time_labels_skip_no_hour_in_spring_and_repeat_none_in_autumn() -> None:
    """A Berlin index becomes evenly spaced labels in UTC+1; a UTC or naive index keeps its clock.

    Catches: wall-clock labels, which skip 02:00 on the last Sunday of March and repeat it in October,
    so an even grid of timesteps could not be laid over them.
    """
    berlin = pd.date_range("2021-01-01", "2021-12-31 23:00", freq="h", tz="Europe/Berlin")
    labels = WindowOffset.standard_time_labels(berlin)

    assert labels.tz is None
    assert len(labels) == 8760
    assert set(labels.to_series().diff().dropna()) == {pd.Timedelta(hours=1)}
    july = berlin.get_loc(pd.Timestamp("2021-07-01 02:00", tz="Europe/Berlin"))
    assert labels[july] == pd.Timestamp("2021-07-01 01:00")

    utc = pd.date_range("2021-01-01", periods=24, freq="h", tz="UTC")
    assert list(WindowOffset.standard_time_labels(utc)) == list(utc.tz_localize(None))
    naive = pd.date_range("2021-01-01", periods=24, freq="h")
    assert WindowOffset.standard_time_labels(naive) is naive


@pytest.mark.base
def test_the_offset_is_the_row_labelled_with_the_start_and_the_window_must_fit() -> None:
    """A start is found among the labels, and a window the profile does not cover is refused with its reason.

    Catches: an offset computed from 1 January, a window read past the profile's end, and a profile at
    another resolution than the run's.
    """
    hourly = pd.date_range("2021-01-01", periods=8760, freq="h")

    assert WindowOffset.resolve(hourly, datetime.datetime(2021, 1, 1), 24, 3600, "the profile") == 0
    assert WindowOffset.resolve(hourly, datetime.datetime(2021, 7, 1), 168, 3600, "the profile") == 4344
    with pytest.raises(WindowOffsetError, match="has no row labelled 2022-01-01"):
        WindowOffset.resolve(hourly, datetime.datetime(2022, 1, 1), 24, 3600, "the profile")
    with pytest.raises(WindowOffsetError, match="ends before the run does"):
        WindowOffset.resolve(hourly, datetime.datetime(2021, 12, 31), 48, 3600, "the profile")
    with pytest.raises(WindowOffsetError, match="even grid of 900 s"):
        WindowOffset.resolve(hourly, datetime.datetime(2021, 1, 1), 96, 900, "the profile")
    with pytest.raises(WindowOffsetError, match="time zone"):
        WindowOffset.resolve(hourly.tz_localize("UTC"), datetime.datetime(2021, 1, 1), 24, 3600, "the profile")
    with pytest.raises(WindowOffsetError, match="has no rows"):
        WindowOffset.resolve(pd.DatetimeIndex([]), datetime.datetime(2021, 1, 1), 24, 3600, "the profile")
    with pytest.raises(WindowOffsetError, match="carries a time zone"):
        WindowOffset.resolve(
            hourly, datetime.datetime(2021, 1, 1, tzinfo=datetime.UTC), 24, 3600, "the profile"
        )


@pytest.mark.base
def test_a_365_day_source_refuses_the_last_day_of_a_leap_year_and_serves_the_rest() -> None:
    """Laid onto 2020 by position, a 365-day source covers 1 January to 30 December 2020.

    A January week of 2020 is served; 31 December and a full year of 2020 are refused at the lookup,
    which says that the year is a leap year. Before the lookup existed, a full-year run of 2020 failed
    at timestep 8760 with an index error, or published series one day short.
    """
    leap_year_profile = pd.date_range("2020-01-01", periods=8760, freq="h")

    assert WindowOffset.resolve(leap_year_profile, datetime.datetime(2020, 1, 1), 168, 3600, "the profile") == 0
    with pytest.raises(WindowOffsetError, match="2020 is a leap year of 366 days and this source delivers 365"):
        WindowOffset.resolve(leap_year_profile, datetime.datetime(2020, 12, 31), 24, 3600, "the profile")
    with pytest.raises(WindowOffsetError, match="2020 is a leap year"):
        WindowOffset.resolve(leap_year_profile, datetime.datetime(2020, 1, 1), 8784, 3600, "the profile")


@pytest.mark.base
def test_a_full_leap_year_of_weather_is_refused_when_the_weather_prepares(tmp_path: pathlib.Path) -> None:
    """The Aachen test reference year cannot serve 2020 in full, and the Weather says so before the first timestep.

    Catches: the refusal living anywhere but at the lookup, where the missing date is discovered.
    """
    parameters = SimulationParameters.full_year(year=2020, seconds_per_timestep=3600)
    parameters.cache_dir_path = str(tmp_path)
    component = weather.Weather(
        my_simulation_parameters=parameters, config=weather.WeatherConfig.preset_aachen("Weather")
    )
    fft.prepare_components(component)

    with pytest.raises(WindowOffsetError, match="2020 is a leap year"):
        component.i_prepare_simulation()


@pytest.mark.base
@pytest.mark.parametrize("data_source", list(ShippedSources.RAW_FIRST_LABEL), ids=lambda source: source.value)
def test_each_reader_starts_where_its_source_does(data_source: WeatherDataSourceEnum, tmp_path: pathlib.Path) -> None:
    """Each reader's first label, before and after the interpolation, and the run's first timestep.

    The seven sources use four anchors. Whatever the anchor, the produced frame's first label is
    1 January 00:00 in the source's standard time at every resolution, and a run from 1 January
    resolves to row 0 -- the first-timestep identity that keeps every January run unchanged.
    """
    inputs_path = ShippedSources.path(data_source, tmp_path)
    raw = calculation.read_source_data(
        WeatherSeriesInputs(
            data_source=data_source,
            source_content_hash="not read here",
            year=2021,
            seconds_per_timestep=60,
            latitude_in_degrees=50.78,
            longitude_in_degrees=6.08,
            source_path=inputs_path,
        )
    )
    assert raw.index[0] == pd.Timestamp(ShippedSources.RAW_FIRST_LABEL[data_source])

    one_minute = one_minute_index(data_source, tmp_path)
    assert one_minute.index[0] == pd.Timestamp(ShippedSources.DELIVERED_FIRST_LABEL[data_source])

    for seconds_per_timestep in (60, 900, 3600):
        labels = calculation.timestep_labels(one_minute, seconds_per_timestep)
        assert labels[0] == pd.Timestamp("2021-01-01 00:00")
        assert WindowOffset.resolve(labels, datetime.datetime(2021, 1, 1), 24, seconds_per_timestep, "the source") == 0


@pytest.mark.base
def test_the_dwd_15min_reader_lays_the_whole_file_onto_the_year() -> None:
    """The quarter-hourly DWD reader has one label per row of the file, whatever the run's span.

    The shipped file is a leap year, 366 days of quarter hours. The reader used to size its index by
    the run's span, so only a run of exactly 366 days could read it at all.
    """
    path = str(ShippedSources.WEATHER_DIRECTORY / ShippedSources.PATHS[WeatherDataSourceEnum.DWD_15MIN])

    raw = calculation.read_dwd_15min_data(path, 2024)

    assert len(raw.index) == 366 * 96
    assert raw.index[-1] == pd.Timestamp("2024-12-31 23:45+01:00")


@pytest.mark.base
def test_a_utc_source_whose_last_sample_is_before_midnight_covers_a_minutely_full_year(tmp_path: pathlib.Path) -> None:
    """The quarter-hourly NSRDB file ends at 23:45, and that sample is held to the year's last minute.

    The one-minute frame used to lack the last 14 minutes, so a full minutely year was refused.
    """
    one_minute = one_minute_index(WeatherDataSourceEnum.NSRDB_15MIN, tmp_path)

    for seconds_per_timestep, timesteps in ((60, 525600), (900, 35040)):
        labels = calculation.timestep_labels(one_minute, seconds_per_timestep)
        assert WindowOffset.resolve(labels, datetime.datetime(2021, 1, 1), timesteps, seconds_per_timestep, "the source") == 0


@pytest.mark.base
def test_a_utc_file_of_a_place_in_utc_keeps_its_frame_bit_for_bit() -> None:
    """London stands in UTC in both senses, so its frame is the file's rows by position, value for value and label for label."""
    path = ShippedSources.WEATHER_DIRECTORY / "NSRDB_15min/London/337089_51.49_-0.10_2019.csv"
    source = pd.read_csv(path, encoding="utf-8", skiprows=[0, 1])
    source.index = pd.date_range("2019-01-01 00:00", periods=24 * 4 * 365, freq="900s", tz="UTC")
    expected = source.rename(
        columns={
            "Temperature": "T",
            "Wind Speed": "Wspd",
            calculation.RelativeHumidity.FILE_COLUMNS[WeatherDataSourceEnum.NSRDB_15MIN]: (
                calculation.RelativeHumidity.COLUMN
            ),
        }
    )

    raw = calculation.read_nsrdb_15min_data(str(path), 2019)

    pd.testing.assert_frame_equal(raw, expected)


@pytest.mark.base
def test_a_file_in_its_places_standard_time_keeps_its_rows() -> None:
    """Stockholm's rows stand in UTC+1, the place's standard time, so none is moved, dropped or repeated."""
    path = ShippedSources.WEATHER_DIRECTORY / "NSRDB_15min/Stockholm/984998_59.33_18.06_2019.csv"
    source = pd.read_csv(path, encoding="utf-8", skiprows=[0, 1])

    raw = calculation.read_nsrdb_15min_data(str(path), 2019)

    assert str(raw.index[0]) == "2019-01-01 00:00:00+01:00"
    assert str(raw.index[-1]) == "2019-12-31 23:45:00+01:00"
    assert raw["GHI"].tolist() == source["GHI"].tolist()
    assert raw["T"].tolist() == source["Temperature"].tolist()


@pytest.mark.base
@pytest.mark.parametrize("label", ["Time Zone", "Local Time Zone"])
@pytest.mark.parametrize("time_zone", ["not-a-number", "nan", "inf", "-inf", "1.5", "15", "-15", "24", "8760"])
def test_the_nsrdb_15min_reader_refuses_a_malformed_or_implausible_time_zone(
    tmp_path: pathlib.Path, time_zone: str, label: str
) -> None:
    """A corrupt offset in the header, the rows' or the place's, is refused by name instead of turning the year by it."""
    source = ShippedSources.WEATHER_DIRECTORY / "NSRDB_15min/London/337089_51.49_-0.10_2019.csv"
    lines = source.read_text(encoding="utf-8").splitlines()
    names = lines[0].split(",")
    values = lines[1].split(",")
    values[names.index(label)] = time_zone
    lines[1] = ",".join(values)
    target = tmp_path / f"nsrdb_time_zone_{time_zone}.csv"
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")

    with pytest.raises(ValueError, match=f"states {label}") as error:
        calculation.read_nsrdb_15min_data(str(target), 2019)

    assert str(target) in str(error.value)
    assert time_zone in str(error.value)


@pytest.mark.base
class TestInStandardTime:
    """:func:`calculation.in_standard_time`, on rows whose value is the hour they stand at in their own clock."""

    @staticmethod
    def hours_seen(rows_per_hour: int, rows_offset: float, place_offset: float, days: int = 365) -> pd.Series:
        """Return the moved year: per label, the hour of the year of the row it got."""
        rows = pd.DataFrame({"hour": [row / rows_per_hour for row in range(days * 24 * rows_per_hour)]})
        return calculation.in_standard_time(rows, 2024 if days == 366 else 2019, rows_offset_in_hours=rows_offset, place_offset_in_hours=place_offset)["hour"]

    @pytest.mark.parametrize("rows_per_hour", [1, 2, 4, 6])
    @pytest.mark.parametrize("rows_offset, place_offset", [(0, 1), (0, 2), (1, 0), (0, -7), (1, 1), (0, 0)])
    def test_every_row_keeps_its_instant(self, rows_per_hour: int, rows_offset: float, place_offset: float) -> None:
        """At the place's noon of 21 June the rows' own clock is behind by the difference of the two offsets."""
        hours = self.hours_seen(rows_per_hour, rows_offset, place_offset)
        noon = hours.loc[pd.Timestamp("2019-06-21 12:00").tz_localize(hours.index.tz)]

        assert noon == 171 * 24 + 12 - (place_offset - rows_offset)
        assert hours.index[0].utcoffset() == datetime.timedelta(hours=place_offset)
        assert (hours.index[0].hour, hours.index[-1].hour) == (0, 23)

    def test_an_hour_the_file_does_not_hold_repeats_the_nearest_one(self) -> None:
        """For UTC rows of a place at UTC+1 the first hour is repeated and the last one dropped; west of the rows' clock the other way round."""
        hours = self.hours_seen(2, 0, 1)
        assert hours.iloc[:6].tolist() == [0.0, 0.5, 0.0, 0.5, 1.0, 1.5]
        assert hours.iloc[-1] == 8758.5

        assert self.hours_seen(1, 0, 2).iloc[:4].tolist() == [0.0, 0.0, 0.0, 1.0]
        assert self.hours_seen(1, 1, 0).iloc[[0, -2, -1]].tolist() == [1.0, 8759.0, 8759.0]

    def test_a_leap_year_and_a_mid_hour_label(self) -> None:
        """366 days keep their 31 December, and an hourly mean stands at the middle of its hour."""
        hours = self.hours_seen(4, 0, 1, days=366)
        assert str(hours.index[-1]) == "2024-12-31 23:45:00+01:00"

        means = calculation.in_standard_time(
            pd.DataFrame({"value": range(8760)}), 2019, rows_offset_in_hours=0, place_offset_in_hours=1, minutes_to_first_label=30
        )
        assert str(means.index[0]) == "2019-01-01 00:30:00+01:00"
        numpy_means = calculation.in_standard_time(
            pd.DataFrame({"value": range(8760)}),
            2019,
            rows_offset_in_hours=0,
            place_offset_in_hours=1,
            minutes_to_first_label=np.int64(30),  # type: ignore[arg-type]
        )
        assert str(numpy_means.index[0]) == "2019-01-01 00:30:00+01:00"

    @pytest.mark.parametrize("rows", [0, 96, 8759])
    def test_rows_that_are_no_year_are_refused(self, rows: int) -> None:
        """Turning a day or an incomplete year would put its end at its beginning."""
        with pytest.raises(ValueError, match=f"The {rows} rows of the weather file are not a year"):
            calculation.in_standard_time(pd.DataFrame({"value": range(rows)}), 2019, rows_offset_in_hours=0, place_offset_in_hours=1)

    @pytest.mark.parametrize(
        "bad_minute",
        [
            pytest.param(-1, id="negative"),
            pytest.param(60, id="above_59"),
            pytest.param(30.5, id="float"),
            pytest.param(True, id="bool"),
            pytest.param("30", id="str"),
            pytest.param(None, id="none"),
        ],
    )
    def test_an_invalid_first_label_minute_is_refused(self, bad_minute: Any) -> None:
        """Catches an out-of-range, fractional, boolean or non-integer sampling minute shifting labels outside the hour or year."""
        rows = pd.DataFrame({"value": range(365 * 24)})
        with pytest.raises(ValueError, match="minutes_to_first_label must be an integer in 0..59"):
            calculation.in_standard_time(rows, 2019, rows_offset_in_hours=0, place_offset_in_hours=1, minutes_to_first_label=bad_minute)


@pytest.mark.base
@pytest.mark.parametrize("stated, expected", [("1", 1.0), ("+2", 2.0), ("-7.0", -7.0), ("0", 0.0)])
def test_a_stated_offset_is_read(stated: str, expected: float) -> None:
    """The headers spell an offset as a whole number of hours, with or without a sign."""
    assert calculation.standard_time_offset_in_hours(stated, label="Time Zone", clock="the clock of its rows", filepath="file") == expected


@pytest.mark.base
@pytest.mark.parametrize("stated", [None, "", "CET", "nan", "1.5", "15"])
def test_a_missing_or_impossible_offset_is_refused(stated: Any) -> None:
    """The error names the file and the entry it needs."""
    with pytest.raises(ValueError, match="'?file.csv'? states.*Time Zone"):
        calculation.standard_time_offset_in_hours(stated, label="Time Zone", clock="the clock of its rows", filepath="file.csv")


def _madrid(folder: pathlib.Path, edit: Callable[[List[str]], List[str]]) -> str:
    """Write the shipped file of Madrid with its lines edited, and return its source path, which has no extension."""
    lines = (ShippedSources.WEATHER_DIRECTORY / "NSRDB/Madrid/Madrid.dat").read_text(encoding="utf-8").splitlines(keepends=True)
    (folder / "Madrid.dat").write_text("".join(edit(lines)), encoding="utf-8")
    return str(folder / "Madrid")


@pytest.mark.base
def test_an_hourly_nsrdb_file_without_its_standard_time_is_refused(tmp_path: pathlib.Path) -> None:
    """The hourly files say nothing else about their clock, so a file without the line cannot be placed."""
    source_path = _madrid(tmp_path, lambda lines: [line for line in lines if not line.startswith("Normalzeit")])

    with pytest.raises(ValueError, match="states no 'Normalzeit' in its header"):
        calculation.read_nsrdb_data(source_path, 2019)


@pytest.mark.base
def test_an_hourly_nsrdb_file_of_two_years_is_refused(tmp_path: pathlib.Path) -> None:
    """Twice the rows are two years, not one year of half-hours."""
    source_path = _madrid(tmp_path, lambda lines: lines + lines[12:])

    with pytest.raises(ValueError, match="holds 17520 rows, not the 8760 of a 365-day year"):
        calculation.read_nsrdb_data(source_path, 2019)


@pytest.mark.base
def test_the_standard_time_of_an_hourly_nsrdb_file_may_stand_anywhere_above_its_table(tmp_path: pathlib.Path) -> None:
    """Here it stands in the tenth line of the eleven, and is a bare UTC."""
    source_path = _madrid(tmp_path, lambda lines: [*lines[:4], *lines[5:10], "Normalzeit : UTC\n", *lines[10:]])

    assert calculation.read_nsrdb_data(source_path, 2019).index[0] == pd.Timestamp("2019-01-01 00:30", tz="UTC")


def _set_minute_column(lines: List[str], value: str) -> List[str]:
    """Replace the ``Minute`` field (field 5, index 4 in ``line.split(",")``) in every data row of an hourly NSRDB file."""
    return [
        *lines[:12],
        *[",".join([*parts[:4], value, *parts[5:]]) for line in lines[12:] for parts in [line.split(",")]],
    ]


@pytest.mark.base
def test_the_hourly_nsrdb_reader_honours_the_minute_column_and_interpolates_to_the_full_year(tmp_path: pathlib.Path) -> None:
    """Seville's hh:10 timestamps, Madrid's hh:30 timestamps and boundary minutes (:00, :59) all interpolate to 00:00..23:59.

    Catches a reader hardcoding :30 instead of reading the ``Minute`` column, or ``interpolate`` truncating the
    year's last hour (e.g. ending at 23:39 for a :10 file) or crashing on duplicate timestamps for :00 / :59 files.
    """
    madrid_path = str(ShippedSources.WEATHER_DIRECTORY / "NSRDB/Madrid/Madrid")
    madrid_raw = calculation.read_nsrdb_data(madrid_path, 2019)
    assert madrid_raw.index[0] == pd.Timestamp("2019-01-01 00:30:00+01:00")
    assert madrid_raw.index[-1] == pd.Timestamp("2019-12-31 23:30:00+01:00")
    madrid_one_minute = calculation.interpolate(madrid_raw["GHI"], 2019)
    assert len(madrid_one_minute) == 365 * 24 * 60
    assert madrid_one_minute.index[0] == pd.Timestamp("2019-01-01 00:00:00+01:00")
    assert madrid_one_minute.index[-1] == pd.Timestamp("2019-12-31 23:59:00+01:00")

    seville_path = str(ShippedSources.WEATHER_DIRECTORY / "NSRDB/Seville/Seville")
    seville_raw = calculation.read_nsrdb_data(seville_path, 2019)
    assert seville_raw.index[0] == pd.Timestamp("2019-01-01 00:10:00+01:00")
    assert seville_raw.index[-1] == pd.Timestamp("2019-12-31 23:10:00+01:00")

    seville_one_minute = calculation.interpolate(seville_raw["GHI"], 2019)
    assert len(seville_one_minute) == 365 * 24 * 60
    assert seville_one_minute.index[0] == pd.Timestamp("2019-01-01 00:00:00+01:00")
    assert seville_one_minute.index[-1] == pd.Timestamp("2019-12-31 23:59:00+01:00")
    for seconds_per_timestep, timesteps in ((60, 525600), (900, 35040), (3600, 8760)):
        labels = calculation.timestep_labels(seville_one_minute, seconds_per_timestep)
        assert WindowOffset.resolve(labels, datetime.datetime(2019, 1, 1), timesteps, seconds_per_timestep, "Seville") == 0

    # Laid onto leap year 2020 without weather_year, Seville ends on 30 December 23:59 (does not invent 31 December).
    seville_2020_pos = calculation.interpolate(calculation.read_nsrdb_data(seville_path, 2020)["GHI"], 2020)
    assert seville_2020_pos.index[-1] == pd.Timestamp("2020-12-30 23:59:00+01:00")

    # Remapped onto leap year 2020 with weather_year=2019, Seville covers all 366 days cleanly.
    seville_2020_remapped = calculation.read_nsrdb_data(seville_path, 2020, weather_year=2019)
    assert seville_2020_remapped.index[0] == pd.Timestamp("2020-01-01 00:10:00+01:00")
    assert seville_2020_remapped.index[-1] == pd.Timestamp("2020-12-31 23:10:00+01:00")
    seville_2020_one_minute = calculation.interpolate(seville_2020_remapped["GHI"], 2020)
    assert len(seville_2020_one_minute) == 366 * 24 * 60
    assert seville_2020_one_minute.index[-1] == pd.Timestamp("2020-12-31 23:59:00+01:00")

    # Boundary minutes :00 and :59 must not create duplicate midnight or 23:59 labels during interpolation.
    for boundary_minute in (0, 59):
        boundary_dir = tmp_path / f"min_{boundary_minute}"
        boundary_dir.mkdir()
        source_path = _madrid(boundary_dir, lambda lines, minute=boundary_minute: _set_minute_column(lines, str(minute)))
        raw_boundary = calculation.read_nsrdb_data(source_path, 2019)
        assert raw_boundary.index[0] == pd.Timestamp(f"2019-01-01 00:{boundary_minute:02d}:00+01:00")
        one_min_temp = calculation.interpolate(raw_boundary["T"], 2019)
        assert len(one_min_temp) == 365 * 24 * 60
        assert one_min_temp.index[0] == pd.Timestamp("2019-01-01 00:00:00+01:00")
        assert one_min_temp.index[-1] == pd.Timestamp("2019-12-31 23:59:00+01:00")
        expected_start = float(raw_boundary["T"].iloc[0]) if boundary_minute == 0 else 0.0
        assert one_min_temp.iloc[0] == pytest.approx(expected_start)
        assert one_min_temp.iloc[-1] == pytest.approx(float(raw_boundary["T"].iloc[-1]))


@pytest.mark.base
@pytest.mark.parametrize(
    "case_name, edit_fn, expected_tokens",
    [
        (
            "missing_column",
            lambda lines: [*lines[:11], lines[11].replace(",Minute", ",Min"), *lines[12:]],
            ("Minute",),
        ),
        (
            "mixed_minutes",
            lambda lines: [
                *lines[:512],
                ",".join([*lines[512].split(",")[:4], "10", *lines[512].split(",")[5:]]),
                *lines[513:],
            ],
            ("'10'", "line 513", "30", "line 13"),
        ),
        (
            "single_text_cell",
            lambda lines: [
                *lines[:512],
                ",".join([*lines[512].split(",")[:4], "oops", *lines[512].split(",")[5:]]),
                *lines[513:],
            ],
            ("'oops'", "line 513"),
        ),
        (
            "scientific_notation_raw_cell",
            lambda lines: _set_minute_column(lines, "1e1"),
            ("'1e1'", "line 13"),
        ),
        (
            "blank_cell",
            lambda lines: _set_minute_column(lines, ""),
            ("line 13",),
        ),
    ],
)
def test_an_hourly_nsrdb_file_with_an_invalid_minute_column_is_refused(
    tmp_path: pathlib.Path, case_name: str, edit_fn: Callable[[List[str]], List[str]], expected_tokens: Tuple[str, ...]
) -> None:
    """Catches a missing, mixed, non-integer or blank ``Minute`` column silently passing the NSRDB reader."""
    case_dir = tmp_path / case_name
    case_dir.mkdir()
    source_path = _madrid(case_dir, edit_fn)

    with pytest.raises(ValueError, match="Minute") as error:
        calculation.read_nsrdb_data(source_path, 2019)
    message = str(error.value)
    assert "Madrid.dat" in message
    for token in expected_tokens:
        assert token in message


@pytest.mark.base
def test_an_hourly_nsrdb_file_checks_its_minute_column_across_all_years(tmp_path: pathlib.Path) -> None:
    """Catches a multi-year file whose unselected year carries a different sampling minute passing validation."""
    second_year_line_start = 12 + 8760

    def two_years_with_bad_second(lines: List[str]) -> List[str]:
        year_2021 = [line.replace("2019,", "2021,", 1) for line in lines[12:]]
        parts = year_2021[0].split(",")
        year_2021[0] = ",".join([*parts[:4], "10", *parts[5:]])
        return [*lines, *year_2021]

    source_path = _madrid(tmp_path, two_years_with_bad_second)
    with pytest.raises(ValueError, match=f"'10' in its column 'Minute' in line {second_year_line_start + 1}"):
        calculation.read_nsrdb_data(source_path, 2019, weather_year=2019)


@pytest.mark.base
def test_a_quarter_hourly_file_without_the_clock_of_its_rows_is_told_what_is_missing(tmp_path: pathlib.Path) -> None:
    """The error asks for the clock of the rows and not for the place's standard time, which another entry states."""
    lines = (ShippedSources.WEATHER_DIRECTORY / "NSRDB_15min/Stockholm/984998_59.33_18.06_2019.csv").read_text(encoding="utf-8").splitlines(keepends=True)
    path = tmp_path / "file.csv"
    path.write_text("".join([lines[0].replace(",Time Zone", ",Zone"), *lines[1:]]), encoding="utf-8")

    with pytest.raises(ValueError, match="states no 'Time Zone' in its header.*how many hours the clock of its rows is ahead of UTC"):
        calculation.read_nsrdb_15min_data(str(path), 2019)


@pytest.mark.base
@pytest.mark.parametrize(
    "data_source, relative_path, noon_of_21_june",
    [
        (WeatherDataSourceEnum.DWD_TRY, "test-reference-years_1995-2012_1-location/data_processed/aachen_center", "12:37"),
        (WeatherDataSourceEnum.NSRDB, "NSRDB/Madrid/Madrid", "13:16"),
        (WeatherDataSourceEnum.NSRDB, "NSRDB/Athens/Athens", "12:27"),
        (WeatherDataSourceEnum.NSRDB_15MIN, "NSRDB_15min/London/337089_51.49_-0.10_2019.csv", "12:02"),
        (WeatherDataSourceEnum.NSRDB_15MIN, "NSRDB_15min/Stockholm/984998_59.33_18.06_2019.csv", "11:49"),
        (WeatherDataSourceEnum.NSRDB_15MIN, "NSRDB_15min/Nicosia/1809004_35.17_33.38_2019.csv", "11:48"),
        (WeatherDataSourceEnum.DWD_10MIN, "dwd_10min_data/dwd_10min_2021-2022_AACHEN_6.08_50.77.csv", "12:37"),
        (WeatherDataSourceEnum.DWD_15MIN, "dwd_15min_data/dwd_15min_2024_Duesseldorf_6.7686_51.2960.csv", "12:35"),
        (WeatherDataSourceEnum.EPW, "EPW/Denver_Intl_AP/725650TYCST.epw", "12:00"),
        (WeatherDataSourceEnum.OPEN_METEO, "open_meteo/spain/bilbao-airport_43.298_-2.906_2019.csv", "13:13"),
    ],
)
def test_the_sun_stands_highest_at_the_places_own_solar_noon(
    data_source: WeatherDataSourceEnum, relative_path: str, noon_of_21_june: str
) -> None:
    """Every source delivers the sun in the place's standard time.

    The noon follows from the place's longitude alone: 12:00 less four minutes per degree east of its zone's meridian, plus
    two minutes on 21 June. That the irradiance stands in the same clock is ``tests/test_weather_and_household_clock.py``.
    """
    path = str(ShippedSources.WEATHER_DIRECTORY / relative_path)
    place = calculation.get_coordinates(path, data_source)
    year = 2024 if data_source == WeatherDataSourceEnum.DWD_15MIN else 2019
    series = calculation.produce_weather_series(
        WeatherSeriesInputs(
            data_source=data_source,
            source_content_hash="0" * 64,
            year=year,
            seconds_per_timestep=300,
            latitude_in_degrees=float(place["latitude"]),
            longitude_in_degrees=float(place["longitude"]),
            source_path=path,
        )
    )
    noon = series.loc[f"{year}-06-21", "altitude"].idxmax()
    expected_noon = pd.Timestamp(f"{year}-06-21 {noon_of_21_june}")
    assert abs(noon - expected_noon) <= pd.Timedelta(minutes=5)


@pytest.mark.base
def test_the_dst_phase_pins_on_a_profile_anchored_at_half_past() -> None:
    """On a minutely Berlin profile from 00:30, 1 July is row 260 610; 260 550 and 260 640 are the wrong answers.

    The profile is the hourly test reference year's own labels at one-minute resolution, before the
    interpolation pads it to midnight. In standard time its rows are 181 days of minutes after 1 January
    00:00, less the 30 minutes before its first label: 260 610. Reading 1 July as German summer time
    gives the row an hour earlier, 260 550, which a full-year run labels "30 June 23:00". Counting 181
    days of minutes from the first row, as if it were midnight, gives 260 640, half an hour late.
    """
    profile = pd.date_range("2021-01-01 00:30", "2021-12-31 23:30", freq="min", tz="Europe/Berlin")
    labels = WindowOffset.standard_time_labels(profile)

    july = WindowOffset.resolve(labels, datetime.datetime(2021, 7, 1), 10080, 60, "the profile")

    assert july == 260610
    wall_clock_row = profile.get_loc(pd.Timestamp("2021-07-01 00:00", tz="Europe/Berlin"))
    assert wall_clock_row == 260550
    counted_from_the_first_row = 181 * 24 * 60
    assert counted_from_the_first_row == 260640
    assert july not in (wall_clock_row, counted_from_the_first_row)


@pytest.mark.base
def test_the_dst_phase_pins_on_the_delivered_aachen_frame(tmp_path: pathlib.Path) -> None:
    """On the delivered Aachen frame, 1 July is row 260 640 at 60 s, 17 376 at 900 s and 4344 at 3600 s.

    The delivered frame starts at midnight, so the standard-time row of 1 July is 181 days of
    timesteps after it. In German summer time that row is 01:00: it is the row a full-year run labels
    "1 July 00:00", so a July window is the same slice of the year as the full-year run's. The
    wall-clock reading would give 260 580. The December mirror: 1 December is row 480 960 at 60 s and
    is 00:00 on the wall clock as well, since standard time and wall-clock time agree in winter.
    """
    one_minute = one_minute_index(WeatherDataSourceEnum.DWD_TRY, tmp_path)
    expected: Dict[int, Any] = {60: (260640, 480960), 900: (17376, 32064), 3600: (4344, 8016)}

    for seconds_per_timestep, (july_row, december_row) in expected.items():
        labels = calculation.timestep_labels(one_minute, seconds_per_timestep)
        july = WindowOffset.resolve(labels, datetime.datetime(2021, 7, 1), 24, seconds_per_timestep, "Aachen")
        december = WindowOffset.resolve(labels, datetime.datetime(2021, 12, 1), 24, seconds_per_timestep, "Aachen")
        assert (july, december) == (july_row, december_row)
        assert berlin_wall_clock(labels, july) == pd.Timestamp("2021-07-01 01:00", tz="Europe/Berlin")
        assert berlin_wall_clock(labels, december) == pd.Timestamp("2021-12-01 00:00", tz="Europe/Berlin")

    wall_clock_row = one_minute.index.get_loc(pd.Timestamp("2021-07-01 00:00", tz="Europe/Berlin"))
    assert wall_clock_row == 260580


@pytest.mark.base
def test_a_quarter_hourly_source_resolves_july_without_a_daylight_saving_correction(tmp_path: pathlib.Path) -> None:
    """A fixed standard time has no daylight saving: 1 July is 181 days of quarter hours after 1 January, 17 376."""
    one_minute = one_minute_index(WeatherDataSourceEnum.NSRDB_15MIN, tmp_path)
    labels = calculation.timestep_labels(one_minute, 900)

    assert WindowOffset.resolve(labels, datetime.datetime(2021, 7, 1), 96, 900, "Potsdam") == 17376
    assert WindowOffset.resolve(labels, datetime.datetime(2021, 12, 1), 96, 900, "Potsdam") == 32064


def prepared_july_weather(cache_directory: pathlib.Path) -> weather.Weather:
    """Prepare an Aachen weather for the first week of July 2021 at 3600 s, with ``cache_directory`` as its cache.

    Args:
        cache_directory: the cache directory.

    Returns:
        weather.Weather: the prepared component.
    """
    parameters = SimulationParameters.one_week_july(year=2021, seconds_per_timestep=3600)
    parameters.cache_dir_path = str(cache_directory)
    component: weather.Weather = weather.Weather(
        my_simulation_parameters=parameters, config=weather.WeatherConfig.preset_aachen("Weather")
    )
    fft.prepare_alone(component)
    return component


@pytest.mark.base
def test_a_july_window_from_a_warm_cache_is_the_window_from_a_cold_one(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same July week prepared twice over one cache directory has the same series, read from row 4344.

    The first preparation computes the year and files it; the second reads it back. Both resolve the
    window to row 4344, and the 168 values from there are not January's.

    Catches: a window lost on the way through the cache -- labels not written or not read back, which
    would resolve a warm run to another row or refuse it -- and the window not moving at all.
    """
    monkeypatch.delenv(CacheSettings.Variables.DIRECTORIES, raising=False)
    cold = prepared_july_weather(tmp_path)
    warm = prepared_july_weather(tmp_path)

    assert cold.window_offset_in_timesteps == warm.window_offset_in_timesteps == 4344
    for name in WeatherYearSeries.COLUMN_PER_SERIES:
        cold_window = getattr(cold.year_series, name)[4344:4512]
        assert len(cold_window) == 168
        assert cold_window.tobytes() == getattr(warm.year_series, name)[4344:4512].tobytes(), name
    temperatures = cold.year_series.temperature_outside_in_celsius
    assert list(temperatures[4344:4512]) != list(temperatures[:168])


@pytest.mark.base
def test_a_july_window_feeds_july_into_the_weather_outputs_at_every_timestep(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The per-timestep outputs of a July week read row 4344 + t, not row t.

    The window's row is pinned above; this pins the outputs
    other components are wired to. Catches: ``i_simulate`` dropping the window offset, which would hand
    every wired consumer January's temperature and irradiance while the PV system computes with July's.
    """
    monkeypatch.delenv(CacheSettings.Variables.DIRECTORIES, raising=False)
    july = prepared_july_weather(tmp_path)
    outputs = july.get_outputs()
    for global_index, output in enumerate(outputs):
        output.global_index = global_index
    stsv = SingleTimeStepValues(len(outputs))

    for timestep in (0, 1, 167):
        july.i_simulate(timestep, stsv, False)
        assert stsv.values[july.air_temperature_output.global_index] == july.year_series.temperature_outside_in_celsius[4344 + timestep]
        assert stsv.values[july.ghi_output.global_index] == july.year_series.global_horizontal_irradiance_in_watt_per_square_meter[4344 + timestep]
    temperatures = july.year_series.temperature_outside_in_celsius
    assert list(temperatures[4344:4347]) != list(temperatures[0:3])
