"""The weather and the household of a run stand in the same clock, for every weather file HiSim ships.

The two clocks were corrected one at a time: #1029 put the household onto standard time, #1480 put Amsterdam's weather onto
UTC, and each was tested against its own convention only. Here a run's two prepared series are compared with each other. At one
timestep, the household says what time it is by the row of its profile it reads, and the weather by the height of its sun. The
place's zone comes from a map of the time zones and the sun's true height from pvlib, so no reader's own idea of its clock is
used to check it.

Preparing a run takes seconds, and the way from a file's rows to the run's timesteps is the same for every file of one data
source. So the whole run is compared once per data source, and of every file only the year its reader returns. Every station of
``LocationEnum`` is a case of its own accord, and so is every other weather file; a file no case reads fails
:func:`test_every_shipped_weather_file_is_compared`.
"""

import datetime
import pathlib
import re
import zoneinfo
from typing import ClassVar, Dict, List

import numpy as np
import pandas as pd
import pvlib
import pytest
import timezonefinder

from hisim import utils
from hisim.components.lpg_household import LpgHousehold, LpgHouseholdConfig
from hisim.components.weather import LocationEnum, Weather, WeatherConfig, calculation
from hisim.components.weather.calculation import WeatherSeriesInputs, WeatherSourceFiles
from hisim.components.weather.config import WeatherDataSourceEnum
from hisim.simulationparameters import SimulationParameters
from hisim.window_offset import WindowOffset
from tests import functions_for_testing as fft
from tests.test_weather_humidity import ShippedWeatherFiles


class Cases:
    """Every shipped weather file, by the station that names it or by its path."""

    #: What a data file of the weather directory is called; ``data_raw`` folders hold what the files were made from.
    DATA_FILE: ClassVar["re.Pattern[str]"] = re.compile(r"\.(csv|dat|epw)$")

    @classmethod
    def stations(cls) -> Dict[str, WeatherConfig]:
        """Return a configuration per station of the catalogue."""
        return {station.name: WeatherConfig.for_location("Weather", station, -5.0) for station in LocationEnum}

    @classmethod
    def all(cls) -> Dict[str, WeatherConfig]:
        """Return a configuration per station, and one per shipped file that is no station's."""
        cases = cls.stations()
        read = {pathlib.Path(config.source_path) for config in cases.values()}
        for data_source, relative_path in ShippedWeatherFiles.all():
            path = ShippedWeatherFiles.WEATHER_DIRECTORY / relative_path
            if path not in read:
                cases[relative_path] = WeatherConfig.for_data_file("Weather", str(path), data_source, -5.0)
        return cases

    @classmethod
    def one_per_data_source(cls) -> Dict[str, WeatherConfig]:
        """Return the first case of every data source."""
        first: Dict[WeatherDataSourceEnum, str] = {}
        cases = cls.all()
        for name, config in cases.items():
            first.setdefault(config.data_source, name)
        return {name: cases[name] for name in first.values()}

    @classmethod
    def files_of(cls, config: WeatherConfig) -> List[pathlib.Path]:
        """Return the files one configuration reads."""
        candidates = WeatherSourceFiles.candidates(config.data_source, config.source_path)
        return [pathlib.Path(path) for _, path in candidates if pathlib.Path(path).is_file()]


class TrueClock:
    """What time it is at a place, from the time-zone database, and how high the sun stands there, from pvlib."""

    #: Reads its map of the time zones once for all cases.
    ZONES: ClassVar[timezonefinder.TimezoneFinder] = timezonefinder.TimezoneFinder()

    @classmethod
    def zone_at(cls, latitude: float, longitude: float) -> zoneinfo.ZoneInfo:
        """Return the time zone of a place."""
        zone = cls.ZONES.timezone_at(lat=latitude, lng=longitude)
        assert zone is not None
        return zoneinfo.ZoneInfo(zone)

    @staticmethod
    def minutes_after_solar_noon(irradiance: np.ndarray, true_height_in_degrees: np.ndarray) -> float:
        """Return how long after the true solar noon the sun shines most, on average over the 40 clearest days of a 365-day year.

        Both series are evenly spaced. The middle of a day is the mean of its times, weighted by the irradiance or by the sine of
        the sun's height.
        """
        sun = irradiance.reshape(365, -1)
        true_sine = np.sin(np.radians(true_height_in_degrees)).clip(0.0).reshape(sun.shape)
        clearest = np.argsort(-sun.sum(axis=1) / true_sine.sum(axis=1))[:40]
        minutes = np.arange(sun.shape[1]) * 1440 / sun.shape[1]
        centre_of_sun, solar_noon = ((day[clearest] * minutes).sum(axis=1) / day[clearest].sum(axis=1) for day in (sun, true_sine))
        return float((centre_of_sun - solar_noon).mean())

    @staticmethod
    def instants(standard_times: pd.DatetimeIndex, zone: zoneinfo.ZoneInfo) -> pd.DatetimeIndex:
        """Return the instants, in UTC, at which the clock of a zone shows the given standard times."""
        year = standard_times[0].year
        offsets = [datetime.datetime(year, month, 1, tzinfo=zone).utcoffset() for month in (1, 7)]
        standard_offset = min(offset for offset in offsets if offset is not None)
        return (standard_times - pd.Timedelta(standard_offset)).tz_localize("UTC")


class OneRun:
    """One full-year run window at 900 s, and the household's clock in it."""

    SECONDS_PER_TIMESTEP: ClassVar[int] = 900
    MINUTES_PER_TIMESTEP: ClassVar[int] = 15
    STEPS_PER_DAY: ClassVar[int] = 96

    @classmethod
    def parameters(cls, cache_directory: pathlib.Path) -> SimulationParameters:
        """Return the parameters both components are prepared with."""
        parameters = SimulationParameters.full_year(year=2019, seconds_per_timestep=cls.SECONDS_PER_TIMESTEP)
        parameters.cache_dir_path = str(cache_directory)
        return parameters

    @classmethod
    def household_wall_clock(cls, parameters: SimulationParameters, day: datetime.date) -> pd.DatetimeIndex:
        """Return what the household's wall clock shows at each timestep of one day of the run.

        The day's warm-water draws are looked for in the shipped profile, whose rows are minutes on the wall clock. They are
        found at one place only, and that place is the time.
        """
        household = LpgHousehold(my_simulation_parameters=parameters, config=LpgHouseholdConfig.preset_couple_both_at_work("Household"))
        fft.prepare_alone(household)
        first_step = (day - datetime.date(2019, 1, 1)).days * cls.STEPS_PER_DAY
        drawn = np.asarray(household.water_consumption)[first_step: first_step + cls.STEPS_PER_DAY]
        profile = pd.read_csv(
            pathlib.Path(utils.HISIMPATH["inputs"]) / "loadprofiles/predefined_lpg_household_chr01/data_processed/SumProfiles.HH1.Warm Water.csv", sep=";"
        )
        minutes = profile.iloc[:, 2].astype(str).str.replace(",", ".").astype(float).to_numpy()
        first_minute = first_step * cls.MINUTES_PER_TIMESTEP
        found = [
            shift
            for shift in range(-180, 181, cls.MINUTES_PER_TIMESTEP)
            if first_minute + shift >= 0
            and np.allclose(minutes[first_minute + shift: first_minute + shift + 1440].reshape(-1, cls.MINUTES_PER_TIMESTEP).sum(axis=1), drawn)
        ]
        assert len(found) == 1, f"the day's draws are in the profile at the shifts {found}, in minutes"
        return pd.date_range(day, periods=cls.STEPS_PER_DAY, freq="15min") + pd.Timedelta(minutes=found[0])


@pytest.fixture(name="household_standard_time", scope="module")
def fixture_household_standard_time(tmp_path_factory: pytest.TempPathFactory) -> pd.DatetimeIndex:
    """What time it is for the household at each timestep of a full-year run, in standard time.

    Read off one day in winter and one in summer, in which the wall clock is an hour ahead of standard time.
    """
    parameters = OneRun.parameters(tmp_path_factory.mktemp("household"))
    january = OneRun.household_wall_clock(parameters, datetime.date(2019, 1, 16))
    july = OneRun.household_wall_clock(parameters, datetime.date(2019, 7, 17)) - pd.Timedelta(hours=1)
    every_step = pd.date_range(january[0] - pd.Timedelta(days=15), periods=365 * OneRun.STEPS_PER_DAY, freq="15min")
    assert every_step[197 * OneRun.STEPS_PER_DAY] == july[0], "the household's standard time runs on evenly from winter to summer"
    return every_step


@pytest.mark.base
@pytest.mark.parametrize("case", Cases.all())
def test_the_year_of_every_file_stands_in_the_places_standard_time(case: str) -> None:
    """The labels a reader gives the rows show the place's standard time, and the sun shines most around the true solar noon.

    The shipped files stay within 20 minutes of it (every hourly NSRDB file, Seville included, within 2 minutes), and rows an
    hour off show as 60.
    """
    config = Cases.all()[case]
    place = calculation.get_coordinates(config.source_path, config.data_source)
    latitude, longitude = float(place["latitude"]), float(place["longitude"])
    year = calculation.read_source_data(
        WeatherSeriesInputs(
            data_source=config.data_source, source_content_hash="0" * 64, year=2019, seconds_per_timestep=OneRun.SECONDS_PER_TIMESTEP,
            latitude_in_degrees=latitude, longitude_in_degrees=longitude, source_path=config.source_path,
        )
    )
    days_in_file = 366 if len(year) % 366 == 0 else 365
    rows = year.index[: len(year) // days_in_file * 365]
    instants = TrueClock.instants(WindowOffset.standard_time_labels(rows), TrueClock.zone_at(latitude, longitude))
    hours_off = np.abs((rows - instants).total_seconds()).max() / 3600
    true_height = pvlib.solarposition.get_solarposition(instants, latitude, longitude)["elevation"].to_numpy()
    minutes_late = TrueClock.minutes_after_solar_noon(year["GHI"].to_numpy()[: len(rows)], true_height)

    max_minutes_late = 2.0 if config.data_source == WeatherDataSourceEnum.NSRDB else 25.0
    assert hours_off == 0.0 and abs(minutes_late) < max_minutes_late, (
        f"the labels are up to {hours_off:.0f} hours off the place's standard time, and on clear days the sun shines most "
        f"{minutes_late:+.0f} minutes from the true solar noon"
    )


@pytest.mark.base
@pytest.mark.parametrize("case", Cases.one_per_data_source())
def test_at_one_timestep_it_is_the_same_time_for_the_weather_and_the_household(
    case: str, household_standard_time: pd.DatetimeIndex, tmp_path: pathlib.Path
) -> None:
    """The run's sun stands as high as the true sun at the household's time, and shines most around the true solar noon.

    An hour between the two clocks moves the sun's height by up to 15 degrees and the middle of the irradiance by 60 minutes.
    """
    config = Cases.all()[case]
    parameters = OneRun.parameters(tmp_path)
    weather = Weather(my_simulation_parameters=parameters, config=config)
    fft.prepare_alone(weather)
    window = slice(weather.window_offset_in_timesteps, weather.window_offset_in_timesteps + parameters.timesteps)
    place = calculation.get_coordinates(config.source_path, config.data_source)
    latitude, longitude = float(place["latitude"]), float(place["longitude"])

    middle_of_each_step = household_standard_time + pd.Timedelta(seconds=OneRun.SECONDS_PER_TIMESTEP / 2)
    instants = TrueClock.instants(middle_of_each_step, TrueClock.zone_at(latitude, longitude))
    true_height = pvlib.solarposition.get_solarposition(instants, latitude, longitude)["elevation"].to_numpy()
    height = weather.year_series.altitude_in_degrees[window]
    degrees_off = float(np.abs(height - true_height).max())

    minutes_late = TrueClock.minutes_after_solar_noon(weather.year_series.global_horizontal_irradiance_in_watt_per_square_meter[window], true_height)
    assert degrees_off < 1.0 and abs(minutes_late) < 25.0, (
        f"at the household's time the weather's sun stands up to {degrees_off:.1f} degrees off its true height, and on clear days "
        f"it shines most {minutes_late:+.0f} minutes from the true solar noon"
    )


@pytest.mark.base
def test_every_shipped_weather_file_is_compared() -> None:
    """A new file is a case above by itself when a station names it; any other has to be found by ``ShippedWeatherFiles``."""
    compared = {path for config in Cases.all().values() for path in Cases.files_of(config)}
    shipped = {
        path
        for path in ShippedWeatherFiles.WEATHER_DIRECTORY.rglob("*")
        if Cases.DATA_FILE.search(path.name) and "data_raw" not in path.parts
    }

    assert not sorted(str(path) for path in shipped - compared)


@pytest.mark.base
def test_standard_time_is_the_winter_clock() -> None:
    """13:00 in Madrid's standard time is 12:00 UTC in January and in July; Dublin's is UTC in both."""
    noon = pd.DatetimeIndex(["2019-01-16 13:00", "2019-07-17 13:00"])

    assert TrueClock.instants(noon, zoneinfo.ZoneInfo("Europe/Madrid")).strftime("%H:%M").tolist() == ["12:00", "12:00"]
    assert TrueClock.instants(noon, zoneinfo.ZoneInfo("Europe/Dublin")).strftime("%H:%M").tolist() == ["13:00", "13:00"]
