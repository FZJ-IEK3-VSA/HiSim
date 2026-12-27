"""The weather's preparation step: which series a weather configuration asks for, and how they are read or computed.

The preparation phase runs this step before sizing. It makes one request per
weather configuration, :class:`~hisim.components.weather.calculation.WeatherSeriesInputs`, and resolves it through the
shared disk cache (:class:`hisim.preparation.disk_cache.PreparedDiskCache`), which looks up hits, locks misses, invokes
the producer and saves each result atomically. The result, a :class:`WeatherYearSeries`, is held once, in the
calculation's prepared series; the :class:`~hisim.components.weather.Weather` component keeps a reference to it.

This module is not part of the producer: :mod:`hisim.components.weather.calculation` does not import it, so an edit here
moves no cache key.
"""

from dataclasses import dataclass
from typing import Any, ClassVar, Iterator, List, Mapping, Sequence

import numpy as np
import pandas as pd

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


@dataclass(frozen=True, eq=False)
class WeatherYearSeries:
    """The weather of the source's whole year, one value per timestep and series, as read-only float64 arrays.

    A reader keeps a reference or a slice, which is a view of the same memory, never a copy; the arrays are read-only so
    that no reader can change them for another. Example: at 60 s for 2021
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

    def to_frame(self) -> pd.DataFrame:
        """Return the series as the producer's frame, indexed by standard time, to write into a cache entry."""
        index = (
            self.standard_time_labels
            if self.standard_time_labels.name == ProducedFrame.INDEX_NAME
            else self.standard_time_labels.rename(ProducedFrame.INDEX_NAME)
        )
        return pd.DataFrame(
            {column: getattr(self, series) for series, column in self.COLUMN_PER_SERIES.items()},
            columns=list(calculation.PRODUCED_COLUMNS),
            index=index,
        )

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
    """The functions of the step ``WEATHER_SERIES``, which :class:`~hisim.components.weather.WeatherConfig` declares."""

    @staticmethod
    def requests_of(config: Any, simulation_parameters: SimulationParameters, upstream: Any) -> List[WeatherSeriesInputs]:
        """Return the request of a weather configuration: the producer's single argument.

        Everything the calculation depends on is taken from the configuration and the simulation parameters, and nothing
        else: the data file enters as the hash of its contents rather than as its path. The run's window is not part of
        it, because the series cover the source's whole year and the component takes the window out of them. The
        component's name and its building are not part of the calculation, so they are not part of its key either.

        Example: a day, a July week and the whole of 2021 over Aachen at 900 s give the same request.

        Args:
            config: the weather configuration, as the phase's unsized view.
            simulation_parameters: the run's parameters, for the calendar year, optional weather year and timestep.
            upstream: unused; the step reads no other kind.

        Returns:
            One request.
        """
        del upstream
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
                weather_year=simulation_parameters.weather_year,
            )
        ]

    @classmethod
    def produce_missing(
        cls, requests: Sequence[WeatherSeriesInputs], simulation_parameters: SimulationParameters
    ) -> Iterator[WeatherYearSeries]:
        """Yield the computed series for each request missing from the disk cache, one by one.

        Args:
            requests: the requests missing from the shared disk cache.
            simulation_parameters: unused; the requests carry every input the producer reads.

        Yields:
            WeatherYearSeries: one result per request, in their order.
        """
        del simulation_parameters
        for request in requests:
            yield cls.series_of(request)

    @staticmethod
    def series_of(request: WeatherSeriesInputs) -> WeatherYearSeries:
        """Compute the weather series of one request via the weather producer.

        Args:
            request: the request.

        Returns:
            WeatherYearSeries: the computed series.
        """
        source = f"{request.source_path} ({request.data_source.value})"
        frame = calculation.produce_weather_series(request)
        return WeatherYearSeries.of_frame(frame, "the weather producer", source)

    @staticmethod
    def read_entry(path: str, request: WeatherSeriesInputs) -> WeatherYearSeries:
        """Read one weather series from a validated CSV cache entry.

        Args:
            path: the cache entry's file path.
            request: the request, for its source description.

        Returns:
            WeatherYearSeries: the series read from disk.
        """
        source = f"{request.source_path} ({request.data_source.value})"
        frame = pd.read_csv(
            path,
            sep=",",
            decimal=".",
            encoding="cp1252",
            index_col=ProducedFrame.INDEX_NAME,
            parse_dates=[ProducedFrame.INDEX_NAME],
        )
        return WeatherYearSeries.of_frame(frame, path, source)

    @staticmethod
    def write_entry(path: str, series: WeatherYearSeries) -> None:
        """Write one weather series to ``path`` as CSV for the shared disk cache.

        Args:
            path: the temporary file path provided by the shared disk cache.
            series: the computed series.
        """
        series.to_frame().to_csv(path)
