"""The reader of hourly files in ERA5's time convention: the whole year in standard time, with the sun where it shone.

ERA5 gives the temperature at the time stamp and the irradiance as the mean of the hour that ends there. The files here
are written from a cloudless sky over three places, so the hour of every value is known exactly.
"""

import pathlib
from typing import ClassVar, Dict, Tuple

import numpy as np
import pandas as pd
import pvlib
import pytest

from hisim.components.weather import calculation
from hisim.components.weather.calculation import WeatherDataSourceEnum, WeatherSeriesInputs


class CloudlessYear:
    """An hourly ERA5 file of 2019 over one place: a cloudless sky, and a temperature that names its own hour."""

    #: Latitude and longitude in degrees. Bilbao and Dublin lie west of Greenwich, Amsterdam east of it; only Dublin's clock is UTC.
    PLACES: ClassVar[Dict[str, Tuple[float, float]]] = {
        "Bilbao": (43.298, -2.906),
        "Dublin": (53.37, -6.26),
        "Amsterdam": (52.37, 4.90),
    }

    #: How far each place's standard time is ahead of UTC, in hours.
    UTC_OFFSET_IN_HOURS: ClassVar[Dict[str, int]] = {"Bilbao": 1, "Dublin": 0, "Amsterdam": 1}

    #: The irradiance at a vertical sun, in W/m2, and the share of it that is direct.
    ZENITH_IRRADIANCE_IN_WATT_PER_M2: ClassVar[float] = 1000.0
    DIRECT_SHARE: ClassVar[float] = 0.8

    @classmethod
    def rows(cls, place: str) -> pd.DataFrame:
        """Return the file's rows: irradiances as means of the hour before the stamp, the temperature as hour / 10 in °C."""
        latitude, longitude = cls.PLACES[place]
        minutes = pd.date_range("2018-12-31 23:00", "2019-12-31 22:59", freq="1min", tz="UTC")
        elevation = pvlib.solarposition.get_solarposition(minutes, latitude, longitude)["elevation"]
        irradiance = cls.ZENITH_IRRADIANCE_IN_WATT_PER_M2 * np.sin(np.radians(elevation.to_numpy())).clip(0.0)
        hours = pd.date_range("2019-01-01", periods=8760, freq="h")
        global_irradiance = irradiance.reshape(-1, 60).mean(axis=1)
        return pd.DataFrame(
            {
                "year": hours.year,
                "month": hours.month,
                "day": hours.day,
                "hour": hours.hour,
                "minute": 0,
                "temperature": hours.hour / 10.0,
                "pressure": 1013.0,
                "wind_direction": 180.0,
                "wind_speed": 3.0,
                "global_irradiance": global_irradiance,
                "direct_irradiance": cls.DIRECT_SHARE * global_irradiance,
                "relative_humidity": 80.0,
            }
        )

    @classmethod
    def write(cls, directory: pathlib.Path, place: str, rows: pd.DataFrame) -> str:
        """Write the rows below the place's header and return the file's path."""
        latitude, longitude = cls.PLACES[place]
        path = directory / f"{place}_2019.csv"
        header = f"location,longitude,latitude,utc_offset_in_hours\n{place},{longitude},{latitude},{cls.UTC_OFFSET_IN_HOURS[place]}\n"
        path.write_text(header + rows.to_csv(index=False), encoding="utf-8")
        return str(path)

    @classmethod
    def series(cls, directory: pathlib.Path, place: str, seconds_per_timestep: int) -> pd.DataFrame:
        """Return the weather year the producer makes of the place's file."""
        latitude, longitude = cls.PLACES[place]
        return calculation.produce_weather_series(
            WeatherSeriesInputs(
                data_source=WeatherDataSourceEnum.ERA5,
                source_content_hash="0" * 64,
                year=2019,
                seconds_per_timestep=seconds_per_timestep,
                latitude_in_degrees=latitude,
                longitude_in_degrees=longitude,
                source_path=cls.write(directory, place, cls.rows(place)),
            )
        )


@pytest.mark.base
class TestTheRawFrame:
    """Where :func:`calculation.read_era5_data` puts each column of the file."""

    def test_the_temperature_stands_at_its_stamp_and_the_sun_in_the_middle_of_its_hour(self, tmp_path: pathlib.Path) -> None:
        """The row of 21 June 12:00 is the temperature at 12:00 and the irradiance of 11:00 to 12:00, centred on 11:30."""
        rows = CloudlessYear.rows("Bilbao")
        frame = calculation.read_era5_data(CloudlessYear.write(tmp_path, "Bilbao", rows), 2019, data_source=WeatherDataSourceEnum.ERA5)
        noon_row = rows[(rows.month == 6) & (rows.day == 21) & (rows.hour == 12)].iloc[0]

        assert frame.loc["2019-06-21 12:00:00+00:00", "T"] == pytest.approx(1.2)
        assert frame.loc["2019-06-21 11:30:00+00:00", "GHI"] == pytest.approx(noon_row["global_irradiance"], abs=1e-3)
        assert frame.loc["2019-06-21 11:30:00+00:00", "DHI"] == pytest.approx(0.2 * noon_row["global_irradiance"], abs=1e-3)

    def test_the_direct_normal_irradiance_belongs_to_the_sun_of_its_own_half_hour(self, tmp_path: pathlib.Path) -> None:
        """The cloudless sky's direct normal irradiance is 800 W/m2 at every height of the sun, so every daytime hour gives about 800."""
        frame = calculation.read_era5_data(CloudlessYear.write(tmp_path, "Bilbao", CloudlessYear.rows("Bilbao")), 2019, data_source=WeatherDataSourceEnum.ERA5)

        day = frame.loc["2019-06-21 07:30:00+00:00":"2019-06-21 17:30:00+00:00", "DNI"]  # type: ignore[misc]  # pandas slices by label
        assert day.to_numpy() == pytest.approx(800.0, rel=0.01)

    def test_the_hours_the_file_does_not_hold_are_filled_from_its_own_year(self, tmp_path: pathlib.Path) -> None:
        """The irradiance from 23:00 UTC on 31 December is stamped in the next year; the row of 1 January 00:00 stands in.

        In Dublin that is the frame's last hour. In Bilbao it falls into the next year, and the frame's first hour, which
        belongs to the year before in UTC, repeats the second one.
        """
        last_and_first = {}
        for place in ("Dublin", "Bilbao"):
            rows = CloudlessYear.rows(place)
            rows.loc[0, ["global_irradiance", "direct_irradiance", "temperature"]] = (7.0, 0.0, -3.0)
            frame = calculation.read_era5_data(CloudlessYear.write(tmp_path, place, rows), 2019, data_source=WeatherDataSourceEnum.ERA5)
            assert (str(frame.index[0])[:16], str(frame.index[-1])[:16]) == ("2019-01-01 00:00", "2019-12-31 23:30")
            assert not frame.isna().any().any()
            last_and_first[place] = (frame["GHI"].iloc[-1], frame.iloc[:2].to_numpy().tolist(), frame.iloc[2:4].to_numpy().tolist())

        assert last_and_first["Dublin"][0] == pytest.approx(7.0)
        assert last_and_first["Bilbao"][0] == 0.0
        assert last_and_first["Bilbao"][1] == last_and_first["Bilbao"][2]

    def test_a_file_without_the_places_standard_time_is_refused(self, tmp_path: pathlib.Path) -> None:
        """Older ERA5 exports have no such column; the error says what to add."""
        path = pathlib.Path(CloudlessYear.write(tmp_path, "Bilbao", CloudlessYear.rows("Bilbao")))
        path.write_text(path.read_text(encoding="utf-8").replace(",utc_offset_in_hours", "", 1), encoding="utf-8")

        with pytest.raises(ValueError, match="states no 'utc_offset_in_hours' in its header.*how many hours the place's standard time is ahead of UTC"):
            calculation.read_era5_data(str(path), 2019, data_source=WeatherDataSourceEnum.ERA5)

    @pytest.mark.parametrize("place", CloudlessYear.PLACES)
    def test_rows_that_are_not_the_hours_of_a_year_are_refused(self, tmp_path: pathlib.Path, place: str) -> None:
        """A missing hour, a year that starts at 01:00, an hour that stands twice and a leap day would each put the sun at a wrong hour."""
        rows = CloudlessYear.rows(place)
        leap_day = rows.iloc[:24].assign(month=2, day=29)
        after_february = (31 + 28) * 24
        first_hours = pd.concat([rows.iloc[:1], rows.iloc[:1], rows.iloc[2:]])
        for faulty, message in (
            (rows.drop(index=5000), "holds 8759 rows, not the 8760 of a 365-day year"),
            (pd.concat([rows.iloc[1:], rows.iloc[:1]]), "has '1' in its column 'hour' in line 4, where 0 is due"),
            (first_hours, "has '0' in its column 'hour' in line 5, where 1 is due"),
            (pd.concat([rows.iloc[:after_february], leap_day, rows.iloc[after_february:]]), "holds 8784 rows, not the 8760 of a 365-day year"),
        ):
            with pytest.raises(ValueError, match=message):
                calculation.read_era5_data(CloudlessYear.write(tmp_path, place, faulty), 2019, data_source=WeatherDataSourceEnum.ERA5)

    @pytest.mark.parametrize("column", ["temperature", "wind_speed", "pressure", "relative_humidity", "global_irradiance", "direct_irradiance"])
    def test_a_gap_or_a_missing_column_is_refused(self, tmp_path: pathlib.Path, column: str) -> None:
        """The interpolation between the hours would fill a gap from its neighbours, and nobody would see it."""
        rows = CloudlessYear.rows("Bilbao")
        with pytest.raises(ValueError, match=f"has no column '{column}'"):
            calculation.read_era5_data(CloudlessYear.write(tmp_path, "Bilbao", rows.drop(columns=column)), 2019, data_source=WeatherDataSourceEnum.ERA5)
        rows.loc[5000, column] = np.nan
        with pytest.raises(ValueError, match=f"no value for '{column}' in its hour 5000"):
            calculation.read_era5_data(CloudlessYear.write(tmp_path, "Bilbao", rows), 2019, data_source=WeatherDataSourceEnum.ERA5)


@pytest.mark.base
class TestTheWeatherYear:
    """What the producer makes of the file at the simulation's timestep."""

    @pytest.mark.parametrize("seconds_per_timestep", [60, 300, 900, 3600])
    def test_every_timestep_of_the_year_has_weather(self, tmp_path: pathlib.Path, seconds_per_timestep: int) -> None:
        """The year has all its rows, to the last minute of 31 December, and the file's yearly sun."""
        series = CloudlessYear.series(tmp_path, "Bilbao", seconds_per_timestep)

        assert len(series) == 365 * 24 * 3600 // seconds_per_timestep
        assert not series.isna().any().any()
        assert series["GHI"].mean() == pytest.approx(CloudlessYear.rows("Bilbao")["global_irradiance"].mean(), rel=1e-4)

    @pytest.mark.parametrize("place, noon_of_21_june", [("Bilbao", "13:13"), ("Dublin", "12:27"), ("Amsterdam", "12:42")])
    def test_the_sun_is_highest_when_it_shines_most(self, tmp_path: pathlib.Path, place: str, noon_of_21_june: str) -> None:
        """On every day the irradiance is centred on HiSim's own solar noon, within two minutes, and that noon is in standard time.

        An irradiance left at its stamp would be centred half an hour later, a year left in UTC would show the noon an hour earlier.
        """
        series = CloudlessYear.series(tmp_path, place, 60)
        irradiance = series["GHI"].to_numpy().reshape(365, 1440)
        noon_in_minutes = series["altitude"].to_numpy().reshape(365, 1440).argmax(axis=1)

        centre_in_minutes = (irradiance * np.arange(1440)).sum(axis=1) / irradiance.sum(axis=1)
        assert np.abs(centre_in_minutes - noon_in_minutes).max() < 2.0
        assert series.loc["2019-06-21", "altitude"].idxmax().strftime("%H:%M") == noon_of_21_june


@pytest.mark.base
def test_the_last_sample_is_held_to_the_end_of_its_interval() -> None:
    """A quarter-hourly series ends at the minute before the next sample would start, with the last value."""
    samples = pd.Series([1.0, 2.0, 3.0], index=pd.date_range("2019-12-31 23:15", periods=3, freq="15min", tz="UTC"))

    held = calculation.hold_last_sample(samples)

    assert held.index[-1] == pd.Timestamp("2019-12-31 23:59", tz="UTC")
    assert held.tolist() == [1.0, 2.0, 3.0, 3.0]


@pytest.mark.base
@pytest.mark.parametrize("seconds_per_timestep", [60, 300, 600])
def test_a_quarter_hourly_file_fills_the_year_at_shorter_timesteps(seconds_per_timestep: int) -> None:
    """The London file used to end 14 minutes early, so no run of it below 900 s could cover the year."""
    path = pathlib.Path(__file__).resolve().parent.parent / "hisim/inputs/weather/NSRDB_15min/London/337089_51.49_-0.10_2019.csv"
    series = calculation.produce_weather_series(
        WeatherSeriesInputs(
            data_source=WeatherDataSourceEnum.NSRDB_15MIN,
            source_content_hash="0" * 64,
            year=2019,
            seconds_per_timestep=seconds_per_timestep,
            latitude_in_degrees=51.49,
            longitude_in_degrees=-0.10,
            source_path=str(path),
        )
    )

    assert len(series) == 365 * 24 * 3600 // seconds_per_timestep
