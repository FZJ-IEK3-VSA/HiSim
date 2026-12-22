"""The weather's preparation step: which series a weather configuration asks for, and how they are read or computed.

The preparation phase (``roadmap/preparation_phase_spec.md`` §4) runs this step before sizing. It makes one request per
weather configuration, :class:`~hisim.components.weather.calculation.WeatherSeriesInputs`, looks the series up in the cache
under the producer key and computes them on a miss. The result, a :class:`WeatherYearSeries`, is held once, in the
calculation's prepared series; the :class:`~hisim.components.weather.Weather` component keeps a reference to it.

This module is not part of the producer: :mod:`hisim.components.weather.calculation` does not import it, so an edit here
moves no cache key.
"""

from dataclasses import dataclass
from typing import Any, ClassVar, List, Mapping, Sequence

import numpy as np
import pandas as pd

from hisim import log
from hisim.caching import CacheClient, CacheKey
# The module object itself is what the cache key is fingerprinted from (``CacheKey.for_producer``).
from hisim.components.weather import calculation
from hisim.components.weather.calculation import ProducedFrame, WeatherSeriesInputs, WeatherSourceFiles
from hisim.simulationparameters import SimulationParameters
from hisim.window_offset import WindowOffset

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"


class WeatherYearNotImplementedError(NotImplementedError):
    """A run sets ``SimulationParameters.weather_year``, which the weather cannot honour yet.

    Selecting the rows of one year from a weather file and remapping them onto the calendar year is
    PR C of ``roadmap/weather_year.md`` (hisim-weather-year-wps1.3). Until it lands the parameter is accepted,
    keyed and recorded, and the weather refuses the run rather than silently reading the file by position
    as if the parameter were unset.
    """

    @classmethod
    def refuse(cls, simulation_parameters: SimulationParameters) -> None:
        """Refuse a run that sets ``weather_year``.

        Args:
            simulation_parameters: the run's parameters.

        Raises:
            WeatherYearNotImplementedError: if ``weather_year`` is set.
        """
        if simulation_parameters.weather_year is not None:
            raise cls(
                f"The simulation parameters set weather_year={simulation_parameters.weather_year}, but "
                "selecting a weather year from the data file and remapping it onto the calendar year "
                f"{simulation_parameters.year} is not implemented yet (hisim-weather-year-wps1.3, "
                "roadmap/weather_year.md). Leave weather_year unset to lay the file onto the calendar "
                "year by position, as every run so far has."
            )


@dataclass(frozen=True, eq=False)
class WeatherYearSeries:
    """The weather of the source's whole year, one value per timestep and series, as read-only float64 arrays.

    A reader keeps a reference or a slice, which is a view of the same memory, never a copy; the arrays are read-only so
    that no reader can change them for another (``roadmap/preparation_phase_spec.md`` §4.6). Example: at 60 s for 2021
    each series has 525 600 values, 4.2 MB, and the thirteen take 55 MB.
    """

    #: What the series were read from, for the error of :meth:`run_window_offset`: the data file and its source.
    source: str
    #: Each row's label in the source's standard time; what the run's window is looked up in.
    standard_time_labels: pd.DatetimeIndex
    direct_normal_irradiance_in_watt_per_square_meter: np.ndarray
    diffuse_horizontal_irradiance_in_watt_per_square_meter: np.ndarray
    global_horizontal_irradiance_in_watt_per_square_meter: np.ndarray
    direct_normal_irradiance_extra_in_watt_per_square_meter: np.ndarray
    temperature_outside_in_celsius: np.ndarray
    altitude_in_degrees: np.ndarray
    azimuth_in_degrees: np.ndarray
    apparent_zenith_in_degrees: np.ndarray
    wind_speed_in_meter_per_second: np.ndarray
    pressure_in_hectopascal: np.ndarray
    daily_average_temperature_outside_in_celsius: np.ndarray
    previous_three_days_average_temperature_outside_in_celsius: np.ndarray
    relative_humidity_in_percent: np.ndarray

    #: The column of the produced frame each series is read from. It names every column of
    #: :data:`hisim.components.weather.calculation.PRODUCED_COLUMNS` once, which ``tests/test_weather.py`` checks, so a column
    #: added to the producer without a field here is a test failure.
    COLUMN_PER_SERIES: ClassVar[Mapping[str, str]] = {
        "direct_normal_irradiance_in_watt_per_square_meter": "DNI",
        "diffuse_horizontal_irradiance_in_watt_per_square_meter": "DHI",
        "global_horizontal_irradiance_in_watt_per_square_meter": "GHI",
        "direct_normal_irradiance_extra_in_watt_per_square_meter": "DNIextra",
        "temperature_outside_in_celsius": "t_out",
        "altitude_in_degrees": "altitude",
        "azimuth_in_degrees": "azimuth",
        "apparent_zenith_in_degrees": "apparent_zenith",
        "wind_speed_in_meter_per_second": "Wspd",
        "pressure_in_hectopascal": "Pressure",
        "daily_average_temperature_outside_in_celsius": "t_out_daily_average",
        "previous_three_days_average_temperature_outside_in_celsius": "t_out_previous_three_days_average",
        "relative_humidity_in_percent": calculation.RelativeHumidity.COLUMN,
    }

    @classmethod
    def of_frame(cls, frame: pd.DataFrame, origin: str, source: str) -> "WeatherYearSeries":
        """Take the series out of the produced frame, the same way for a cache hit and a fresh computation.

        A column that is not there is refused rather than filled in. An entry filed under a producer key was written by
        that producer and carries every column it produces; reading a missing one as zeros would put a fabricated
        series, the pressure the PV system reads, say, into a run that reports its results as measurements.

        Args:
            frame: the frame from the cache or from the producer.
            origin: where the frame came from, the cache entry's path or the producer, named in an error.
            source: the data file and its source, kept as :attr:`source`.

        Returns:
            WeatherYearSeries: the series.

        Raises:
            KeyError: if the frame lacks a column.
            ValueError: if the frame's index is not the rows' labels in time.
        """
        if not isinstance(frame.index, pd.DatetimeIndex):
            raise ValueError(
                f"The weather series from {origin} is not indexed by the time of its rows (index "
                f"{frame.index.name!r} of type {type(frame.index).__name__}), so the run's "
                "window cannot be looked up in it. A frame filed under this producer's key carries the "
                f"labels as its first column, {ProducedFrame.INDEX_NAME!r}; delete it and let the run "
                "recompute the series."
            )
        arrays = {}
        for series, column in cls.COLUMN_PER_SERIES.items():
            if column not in frame.columns:
                raise KeyError(
                    f"The weather series from {origin} has no column {column!r}, which is read as "
                    f"{series}. A frame filed under this producer's key carries every "
                    f"column the producer writes, so this one was not written by it; delete it and let "
                    f"the run recompute the series. Columns found: {sorted(frame.columns)}."
                )
            array = frame[column].to_numpy(dtype=float)
            array.setflags(write=False)
            arrays[series] = array
        return cls(source=source, standard_time_labels=frame.index, **arrays)

    def run_window_offset(self, simulation_parameters: SimulationParameters) -> int:
        """Return the row of the series the run's timestep 0 reads.

        The run's window is the ``timesteps`` rows from there. Example: 0 for a run from 1 January, 4344 for a run
        from 1 July 2021 at 3600 s.

        Args:
            simulation_parameters: the run's parameters, for its start, length and timestep.

        Returns:
            int: the row.

        Raises:
            WindowOffsetError: if the series do not cover the window, as a source of 365 days does not cover a leap year.
        """
        return WindowOffset.resolve(
            labels=self.standard_time_labels,
            window_start=simulation_parameters.start_date,
            timesteps=simulation_parameters.timesteps,
            seconds_per_timestep=simulation_parameters.seconds_per_timestep,
            source=f"The weather series of {self.source}",
        )


class WeatherSeriesStep:
    """The two functions of the step ``WEATHER_SERIES``, which :class:`~hisim.components.weather.WeatherConfig` declares."""

    @staticmethod
    def requests_of(config: Any, simulation_parameters: SimulationParameters, upstream: Any) -> List[WeatherSeriesInputs]:
        """Return the request of a weather configuration: the producer's single argument.

        Everything the calculation depends on is taken from the configuration and the simulation parameters, and nothing
        else: the data file enters as the hash of its contents rather than as its path. The run's window is not part of
        it, because the series cover the source's whole year and the component takes the window out of them. The
        component's name, its building and the predictive-control flag are not part of the calculation, so they are not
        part of its key either.

        Example: a day, a July week and the whole of 2021 over Aachen at 900 s give the same request.

        Args:
            config: the weather configuration, as the phase's unsized view.
            simulation_parameters: the run's parameters, for the calendar year and the timestep.
            upstream: unused; the step reads no other kind.

        Returns:
            One request.

        Raises:
            WeatherYearNotImplementedError: if the run sets ``weather_year``.
        """
        del upstream
        WeatherYearNotImplementedError.refuse(simulation_parameters)
        station = calculation.get_coordinates(filepath=config.source_path, source_enum=config.data_source)
        return [
            WeatherSeriesInputs(
                data_source=config.data_source,
                source_content_hash=WeatherSourceFiles.content_hash(config.data_source, config.source_path),
                year=simulation_parameters.year,
                seconds_per_timestep=simulation_parameters.seconds_per_timestep,
                latitude_in_degrees=float(station["latitude"]),
                longitude_in_degrees=float(station["longitude"]),
                source_path=config.source_path,
            )
        ]

    @classmethod
    def produce_missing(cls, requests: Sequence[WeatherSeriesInputs], simulation_parameters: SimulationParameters) -> List[WeatherYearSeries]:
        """Return the series of each request, from the cache or, on a miss, from the producer, which files them there.

        Args:
            requests: the requests the calculation's store does not hold.
            simulation_parameters: the run's parameters, for its cache directories.

        Returns:
            One result per request, in their order.
        """
        return [cls.series_of(request, simulation_parameters) for request in requests]

    @staticmethod
    def series_of(request: WeatherSeriesInputs, simulation_parameters: SimulationParameters) -> WeatherYearSeries:
        """Return the series of one request, computing and filing them if no cache directory holds them.

        The entry's key is the cache service's producer key (``roadmap/cache_service_spec.md`` §3), whose digest is also the
        prepared key: it stands for the producer's code, its libraries and every input, so a producer that computes from
        the weather names it in its own key.

        Args:
            request: the request.
            simulation_parameters: the run's parameters, for its cache directories.

        Returns:
            WeatherYearSeries: the series.
        """
        source = f"{request.source_path} ({request.data_source.value})"
        key = CacheKey.for_producer(calculation.ARTIFACT_KIND, calculation, request)
        entry = CacheClient.from_environment().lookup_producer(key, simulation_parameters.cache_locations())
        if entry.exists:
            log.information(f"Weather series cache hit: {entry.path}")
            frame = pd.read_csv(
                entry.path,
                sep=",",
                decimal=".",
                encoding="cp1252",
                index_col=ProducedFrame.INDEX_NAME,
                parse_dates=[ProducedFrame.INDEX_NAME],
            )
            return WeatherYearSeries.of_frame(frame, str(entry.path), source)
        log.information(f"Weather series cache miss: computing it and filing it at {entry.path}")
        frame = calculation.produce_weather_series(request)
        with entry.writing() as temporary_cache_filepath:
            frame.to_csv(temporary_cache_filepath)
        return WeatherYearSeries.of_frame(frame, "the weather producer", source)
