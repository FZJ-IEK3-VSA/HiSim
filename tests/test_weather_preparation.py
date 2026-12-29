"""Tests for the weather's preparation step (hisim/components/weather/preparation.py) and what the component does with its result."""

import dataclasses
import datetime
import pathlib
from typing import Any, ClassVar, List, Tuple

import numpy as np
import pandas as pd
import pytest

from hisim.caching import CacheKey
from hisim.caching.keys import CanonicalJson
from hisim.component import SingleTimeStepValues
from hisim.components.weather import LocationEnum, Weather, WeatherConfig, WeatherDataSourceEnum, calculation
from hisim.components.weather.calculation import WeatherSeriesInputs
from hisim.components.weather.preparation import WeatherSeriesStep, WeatherYearSeries
from hisim.energy_system.configure import ConfigurationOutcome
from hisim.energy_system.errors import EnergySystemPreparationError
from hisim.preparation.disk_cache import PreparedDiskCache
from hisim.preparation.step import PreparationStep, PreparedKind
from hisim.preparation.store import PreparedSeriesStore, SeriesNotPreparedError
from hisim.simulationparameters import SimulationParameters
from hisim.simulator import Simulator
from hisim.window_offset import WindowOffsetError
from tests import functions_for_testing as fft

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"

pytestmark = pytest.mark.base


class Given:
    """The runs and frames the tests share."""

    #: The weather's own columns, in the producer's order.
    COLUMNS: ClassVar[Tuple[str, ...]] = tuple(calculation.PRODUCED_COLUMNS)

    @staticmethod
    def day(cache_directory: pathlib.Path) -> SimulationParameters:
        """Return the parameters of 1 January 2021 at one hour, with a cache directory of their own."""
        parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600)
        parameters.cache_directories = [str(cache_directory)]
        return parameters

    @classmethod
    def frame(cls, first_value: float, rows: int = 24) -> pd.DataFrame:
        """Return a produced frame whose temperature starts at a value and rises by one per row; the other series are ten times it."""
        labels = pd.date_range("2021-01-01", periods=rows, freq="h", name=calculation.ProducedFrame.INDEX_NAME)
        values = first_value + np.arange(float(rows))
        return pd.DataFrame({column: values if column == "t_out" else values * 10 for column in cls.COLUMNS}, index=labels)

    @classmethod
    def simulator(cls, location: LocationEnum, first_value: float, cache_directory: pathlib.Path, results: pathlib.Path) -> Tuple[Simulator, Weather]:
        """Return a simulator with a weather whose series are filed in the cache as :meth:`frame`."""
        parameters = cls.day(cache_directory)
        parameters.result_directory = str(results)
        config = WeatherConfig.for_location("Weather", location, -10.0)
        with fft.weather_cache_entry(config, parameters).writing() as temporary_path:
            cls.frame(first_value).to_csv(temporary_path)
        simulator = Simulator(module_directory=str(results), module_filename="two_weathers", my_simulation_parameters=parameters)
        weather = Weather(my_simulation_parameters=parameters, config=config)
        simulator.add_component(weather)
        return simulator, weather


def test_the_prepared_key_is_the_key_the_weather_always_had() -> None:
    """Catches a moved key: every weather entry, and every PV and solar-gains entry chained to it, would be computed again.

    The kind and the request's canonical JSON are pinned; the code fingerprint is the producer module's, which the step
    names as its key module. An edit of the producer may change these on purpose, an edit of the step may not.
    """
    request = WeatherSeriesInputs(
        data_source=WeatherDataSourceEnum.DWD_TRY, source_content_hash="0" * 64, year=2021, seconds_per_timestep=900,
        latitude_in_degrees=50.78, longitude_in_degrees=6.09, source_path="/on/this/machine",
    )
    [step] = PreparationStep.steps_of(WeatherConfig)

    assert step.kind.value == calculation.ARTIFACT_KIND == "weather_series"
    assert step.key_of(request) == CacheKey.for_producer("weather_series", calculation, request).digest
    assert CanonicalJson.dumps(request) == (
        '{"data_source":"DWD_TRY","latitude_in_degrees":50.78,"longitude_in_degrees":6.09,'
        f'"seconds_per_timestep":900,"source_content_hash":"{"0" * 64}","year":2021}}'
    )


def test_the_request_names_the_station_the_year_and_the_timestep() -> None:
    """Catches a request made for another year, timestep or station than the run's."""
    config = WeatherConfig.for_location("Weather", LocationEnum.SEVILLE, 0.0)

    [request] = WeatherSeriesStep.requests_of(config, SimulationParameters.one_week_july(year=2022, seconds_per_timestep=900), {})

    station = calculation.get_coordinates(config.source_path, config.data_source)
    assert (request.year, request.seconds_per_timestep, request.data_source) == (2022, 900, config.data_source)
    assert (request.latitude_in_degrees, request.longitude_in_degrees) == (station["latitude"], station["longitude"])
    assert request.source_path == config.source_path


def test_the_request_carries_the_weather_year_and_separates_its_cache_key() -> None:
    """Catches a weather_year dropped between SimulationParameters and WeatherSeriesInputs."""
    config = WeatherConfig.for_location("Weather", LocationEnum.DE, -10.0)
    unset_parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600)
    set_parameters = SimulationParameters(
        datetime.datetime(2021, 1, 1), datetime.datetime(2021, 1, 2), 3600, weather_year=2019
    )

    [unset_request] = WeatherSeriesStep.requests_of(config, unset_parameters, {})
    [set_request] = WeatherSeriesStep.requests_of(config, set_parameters, {})
    [step] = PreparationStep.steps_of(WeatherConfig)

    assert unset_request.weather_year is None
    assert set_request.weather_year == 2019
    assert "weather_year" not in CanonicalJson.dumps(unset_request)
    assert f'"{unset_request.source_content_hash} weather_year=2019"' in CanonicalJson.dumps(set_request)
    assert dataclasses.replace(set_request, seconds_per_timestep=3600) == set_request
    assert step.key_of(unset_request) != step.key_of(set_request)


def test_a_request_whose_hash_does_not_name_its_weather_year_is_refused() -> None:
    """Catches the series of one weather year filed under the key of another or of an unset run, also when a request is copied."""
    config = WeatherConfig.for_location("Weather", LocationEnum.DE, -10.0)
    [unset] = WeatherSeriesStep.requests_of(config, SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600), {})
    content_hash = unset.source_content_hash
    year_as_text: Any = "2019"
    of_2019 = dataclasses.replace(unset, weather_year=2019, source_content_hash=WeatherSeriesInputs.hash_of_rows(content_hash, 2019))

    assert of_2019.source_content_hash == f"{content_hash} weather_year=2019"
    assert WeatherSeriesInputs.hash_of_rows(content_hash, None) == content_hash
    assert dataclasses.replace(of_2019, weather_year=None, source_content_hash=content_hash) == unset
    for request, weather_year in ((unset, 2019), (of_2019, 2020), (of_2019, None)):
        with pytest.raises(ValueError, match=f"does not belong to weather_year={weather_year}"):
            dataclasses.replace(request, weather_year=weather_year)
    with pytest.raises(ValueError, match="has to be an int such as 2019, not '2019'"):
        dataclasses.replace(of_2019, weather_year=year_as_text)


def test_the_series_of_a_miss_are_computed_once_and_a_hit_gives_the_same_bits(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a computed result that is not filed, or a cached one that differs from the computed one in a bit or a label."""
    computed: List[WeatherSeriesInputs] = []

    def produce(request: WeatherSeriesInputs) -> pd.DataFrame:
        """Stand in for the producer."""
        computed.append(request)
        return Given.frame(1 / 3)

    monkeypatch.setattr(calculation, "produce_weather_series", produce)
    parameters = Given.day(tmp_path)
    [step] = PreparationStep.steps_of(WeatherConfig)
    [request] = WeatherSeriesStep.requests_of(WeatherConfig.preset_aachen("Weather"), parameters, {})

    [cold] = PreparedDiskCache.resolve(step, [request], parameters)
    [warm] = PreparedDiskCache.resolve(step, [request], parameters)

    assert computed == [request]
    assert list(cold.standard_time_labels) == list(warm.standard_time_labels)
    for name in WeatherYearSeries.COLUMN_PER_SERIES:
        assert getattr(cold, name).tobytes() == getattr(warm, name).tobytes(), name
    assert cold.temperature_outside_in_celsius[0] == 1 / 3


def test_produce_missing_answers_the_requests_in_their_order(monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches two weathers of one calculation given each other's series."""
    monkeypatch.setattr(WeatherSeriesStep, "series_of", lambda request: request)

    assert list(WeatherSeriesStep.produce_missing(["b", "a"], SimulationParameters.one_day_only(year=2021))) == ["b", "a"]  # type: ignore[list-item, comparison-overlap]


def test_the_series_are_read_only_views_and_a_foreign_frame_is_refused() -> None:
    """Catches a reader that could change the series for another, a second copy, or a truncated cache file read as if whole."""
    frame = Given.frame(5.0)

    series = WeatherYearSeries.of_frame(frame, "here", "station.dat (DWD_TRY)")

    for name, column in WeatherYearSeries.COLUMN_PER_SERIES.items():
        array = getattr(series, name)
        assert not array.flags.writeable and array.dtype == np.float64 and array.flags.c_contiguous, name
        assert list(array) == list(frame[column]), name
        assert np.shares_memory(array, frame[column].to_numpy()), name
    with pytest.raises(KeyError, match="from here has no column 'Pressure'"):
        WeatherYearSeries.of_frame(frame.drop(columns="Pressure"), "here", "station.dat")
    with pytest.raises(ValueError, match="from here is not indexed by the time of its rows"):
        WeatherYearSeries.of_frame(frame.reset_index(drop=True), "here", "station.dat")


def test_the_run_window_starts_at_the_row_of_the_runs_start_and_a_missing_one_names_the_file() -> None:
    """Catches a window read from another row by the component than by the PV system, or a refusal that does not say which file is too short."""
    series = WeatherYearSeries.of_frame(Given.frame(5.0, rows=48), "here", "station.dat (DWD_TRY)")
    second_day = SimulationParameters(datetime.datetime(2021, 1, 2), datetime.datetime(2021, 1, 3), 3600)

    assert series.run_window_offset(SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600)) == 0
    assert series.run_window_offset(second_day) == 24
    with pytest.raises(WindowOffsetError, match=r"The weather series of station.dat \(DWD_TRY\) ends before the run does"):
        series.run_window_offset(SimulationParameters.one_week_only(year=2021, seconds_per_timestep=3600))


def test_the_component_keeps_the_prepared_series(tmp_path: pathlib.Path) -> None:
    """Catches the year held twice, by the store and the component."""
    simulator, weather = Given.simulator(LocationEnum.AACHEN, 3.0, tmp_path / "cache", tmp_path / "results")

    simulator.prepare_calculation()

    [prepared] = simulator.prepared_series.prepared_results_for("Weather", PreparedKind.WEATHER_SERIES)
    assert weather.year_series is prepared.result


def test_a_weather_whose_configuration_was_not_prepared_is_refused() -> None:
    """Catches a component that computes its series on its own when the phase left it out, or reads its data file before it looks them up."""
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600)
    config = WeatherConfig.preset_aachen("Weather")
    weather = Weather(my_simulation_parameters=parameters, config=config)
    config.source_path = "/there/is/no/such/file"
    weather.set_prepared_series(PreparedSeriesStore())

    with pytest.raises(SeriesNotPreparedError, match="Weather has no prepared WEATHER_SERIES"):
        weather.i_prepare_simulation()


def test_a_broken_weather_file_is_refused_at_its_entry_before_sizing(tmp_path: pathlib.Path) -> None:
    """Catches the raw error of a reader, which names neither the entry of the energy-system file nor the step."""
    (tmp_path / "broken.dat").write_text("this is no weather file\n", encoding="utf-8")
    config = WeatherConfig.for_data_file("Weather", str(tmp_path / "broken.dat"), WeatherDataSourceEnum.DWD_TRY, -10.0)

    with pytest.raises(EnergySystemPreparationError, match="WEATHER_SERIES") as refusal:
        ConfigurationOutcome.prepare([config], ["outside"], Given.day(tmp_path / "cache"), PreparedSeriesStore())

    assert refusal.value.error_id.value == "EF-4L"
    assert refusal.value.location == "components.outside"


@pytest.mark.parametrize("weather_year", [2019, 2021])
@pytest.mark.parametrize("location", [LocationEnum.AACHEN, LocationEnum.DENVER_INTL_AP])
def test_a_weather_year_over_a_source_without_one_is_refused_before_sizing(tmp_path: pathlib.Path, location: LocationEnum, weather_year: int) -> None:
    """Catches a run whose typical year is simulated although it asked for the weather of a year."""
    parameters = Given.day(tmp_path / "cache")
    parameters.weather_year = weather_year
    config = WeatherConfig.for_location("Weather", location, -10.0)

    with pytest.raises(EnergySystemPreparationError, match="declares no calendar data year"):
        ConfigurationOutcome.prepare([config], ["outside"], parameters, PreparedSeriesStore())


def test_two_calculations_in_one_process_never_see_each_others_weather(tmp_path: pathlib.Path) -> None:
    """Catches a store, a repository or a class attribute shared by two simulators, as in the stages of a RenoVisor run.

    Two simulators over two stations, whose components have the same name, are prepared one after the other and then
    stepped alternately. Each keeps and simulates its own series throughout, and only its own.
    """
    first, aachen = Given.simulator(LocationEnum.AACHEN, 1.0, tmp_path / "cache", tmp_path / "first")
    second, seville = Given.simulator(LocationEnum.SEVILLE, 500.0, tmp_path / "cache", tmp_path / "second")

    for simulator in (first, second):
        simulator.prepare_calculation()

    assert first.prepared_series is not second.prepared_series
    for weather, first_value in ((aachen, 1.0), (seville, 500.0), (aachen, 1.0)):
        assert list(weather.year_series.temperature_outside_in_celsius) == [first_value + hour for hour in range(24)]
    assert not np.shares_memory(aachen.year_series.temperature_outside_in_celsius, seville.year_series.temperature_outside_in_celsius)
    keys = [simulator.prepared_series.prepared_results_for("Weather", PreparedKind.WEATHER_SERIES)[0].key for simulator in (first, second)]
    assert keys[0] != keys[1]
    values = [SingleTimeStepValues(len(simulator.all_outputs)) for simulator in (first, second)]
    for hour in range(24):
        for weather, stsv, first_value in ((aachen, values[0], 1.0), (seville, values[1], 500.0)):
            weather.i_simulate(hour, stsv, False)
            assert stsv.values[weather.air_temperature_output.global_index] == first_value + hour
