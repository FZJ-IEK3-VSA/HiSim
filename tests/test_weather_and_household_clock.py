"""The weather and the household of a run stand in the same clock, for every weather file HiSim ships.

The two clocks were corrected one at a time: #1029 put the household onto standard time, #1480 put Amsterdam's weather onto
UTC, and each was tested against its own convention only. Here a run's two prepared series are compared with each other. At one
timestep, the household says what time it is by the row of its profile it reads, and the weather by the height of its sun. The
place's zone comes from the time-zone database and the sun's true height from pvlib, so no reader's own idea of its clock is
used to check it.

Every station of ``LocationEnum`` is a case of its own accord, and so is every other weather file; a file no case reads fails
:func:`test_every_shipped_weather_file_is_compared`.
"""

import datetime
import pathlib
import re
import zoneinfo
from typing import ClassVar, Dict, List, Tuple

import numpy as np
import pandas as pd
import pvlib
import pytest
import pytz

from hisim import sim_repository, utils
from hisim.components.lpg_household import LpgHousehold, LpgHouseholdConfig
from hisim.components.weather import LocationEnum, Weather, WeatherConfig, calculation
from hisim.components.weather.calculation import WeatherSourceFiles
from hisim.simulationparameters import SimulationParameters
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
    def files_of(cls, config: WeatherConfig) -> List[pathlib.Path]:
        """Return the files one configuration reads."""
        candidates = WeatherSourceFiles.candidates(config.data_source, config.source_path)
        return [pathlib.Path(path) for _, path in candidates if pathlib.Path(path).is_file()]


class TrueClock:
    """What time it is at a place, from the time-zone database and the sun alone."""

    @staticmethod
    def zone_of(latitude_in_degrees: float, longitude_in_degrees: float) -> zoneinfo.ZoneInfo:
        """Return the zone whose principal city in the database's ``zone.tab``, one or more per country, lies nearest.

        Example: Bilbao is nearest to Madrid and gets ``Europe/Madrid``. Near a border the nearest city can lie in another
        zone; the file's own statement would then be right and this one wrong.
        """
        best: Tuple[float, str] = (np.inf, "")
        with pytz.open_resource("zone.tab") as table:
            for line in table.read().decode("utf-8").splitlines():
                if line.startswith("#"):
                    continue
                _, coordinates, name = line.split("\t")[:3]
                match = re.fullmatch(r"([+-]\d+)([+-]\d+)", coordinates)
                assert match is not None
                # ISO 6709: degrees and minutes, with seconds in the longer form; two digits of degrees north, three east.
                north, east = (
                    float(f"{text[0]}1") * (int(text[1:digits]) + int(text[digits:digits + 2]) / 60)
                    for text, digits in zip(match.groups(), (3, 4))
                )
                eastwards = (east - longitude_in_degrees) * np.cos(np.radians(latitude_in_degrees))
                best = min(best, (float(np.hypot(north - latitude_in_degrees, eastwards)), name))
        return zoneinfo.ZoneInfo(best[1])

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
        fft.prepare_alone(household, sim_repository.SimRepository())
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
def test_at_one_timestep_it_is_the_same_time_for_the_weather_and_the_household(
    case: str, household_standard_time: pd.DatetimeIndex, tmp_path: pathlib.Path
) -> None:
    """The run's sun stands as high as the true sun at the household's time, and shines most around the true solar noon.

    An hour between the two clocks moves the sun's height by up to 15 degrees and the middle of the irradiance by 60 minutes.
    """
    config = Cases.all()[case]
    parameters = OneRun.parameters(tmp_path)
    weather = Weather(my_simulation_parameters=parameters, config=config)
    fft.prepare_alone(weather, sim_repository.SimRepository())
    window = slice(weather.window_offset_in_timesteps, weather.window_offset_in_timesteps + parameters.timesteps)
    place = calculation.get_coordinates(config.source_path, config.data_source)
    latitude, longitude = float(place["latitude"]), float(place["longitude"])

    middle_of_each_step = household_standard_time + pd.Timedelta(seconds=OneRun.SECONDS_PER_TIMESTEP / 2)
    instants = TrueClock.instants(middle_of_each_step, TrueClock.zone_of(latitude, longitude))
    true_height = pvlib.solarposition.get_solarposition(instants, latitude, longitude)["elevation"].to_numpy()
    height = weather.year_series.altitude_in_degrees[window]
    degrees_off = float(np.abs(height - true_height).max())

    days = (365, OneRun.STEPS_PER_DAY)
    sun = weather.year_series.global_horizontal_irradiance_in_watt_per_square_meter[window].reshape(days)
    true_sine = np.sin(np.radians(true_height)).clip(0.0).reshape(days)
    clearest = np.argsort(-sun.sum(axis=1) / true_sine.sum(axis=1))[:40]
    minutes = np.arange(OneRun.STEPS_PER_DAY) * OneRun.MINUTES_PER_TIMESTEP
    centre_of_sun, solar_noon = ((day[clearest] * minutes).sum(axis=1) / day[clearest].sum(axis=1) for day in (sun, true_sine))
    minutes_late = float((centre_of_sun - solar_noon).mean())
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
@pytest.mark.parametrize(
    "latitude, longitude, zone",
    [(43.298, -2.906, "Europe/Madrid"), (53.37, -6.26, "Europe/Dublin"), (37.97, 23.74, "Europe/Athens"), (39.83, -104.65, "America/Denver")],
)
def test_a_places_zone_is_that_of_the_nearest_principal_city(latitude: float, longitude: float, zone: str) -> None:
    """North and south, east and west of Greenwich are read from the database's signed coordinates."""
    assert TrueClock.zone_of(latitude, longitude).key == zone


@pytest.mark.base
def test_standard_time_is_the_winter_clock() -> None:
    """13:00 in Madrid's standard time is 12:00 UTC in January and in July; Dublin's is UTC in both."""
    noon = pd.DatetimeIndex(["2019-01-16 13:00", "2019-07-17 13:00"])

    assert TrueClock.instants(noon, zoneinfo.ZoneInfo("Europe/Madrid")).strftime("%H:%M").tolist() == ["12:00", "12:00"]
    assert TrueClock.instants(noon, zoneinfo.ZoneInfo("Europe/Dublin")).strftime("%H:%M").tolist() == ["13:00", "13:00"]
