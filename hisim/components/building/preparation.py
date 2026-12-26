"""The building's preparation step: which solar-gain series a building asks for, and how it is read or computed.

The preparation phase runs this step after the weather's and before sizing. A
building's request, :class:`~hisim.components.building.solar_gains.SolarGainsInputs`, holds its windows, walls and roof
planes as plain numbers and names the weather by its prepared key; the weather's series over the run's window travel as a payload that is not part
of the key. The result, a :class:`SolarGainSeries`, is held once, in the calculation's prepared series; the
:class:`~hisim.components.building.Building` component keeps a reference to it. Buildings with equal windows, walls and roof share
one result.

This module is not part of the producer: :mod:`hisim.components.building.solar_gains` does not import it, so an edit here
moves no cache key.
"""

import dataclasses
from typing import Any, ClassVar, Dict, List, Mapping, Sequence, Tuple

import numpy as np
import pandas as pd

from hisim import log
from hisim.caching import CacheClient, CacheKey

# The module object itself is what the cache key is fingerprinted from (``CacheKey.for_producer``), the window optics
# included.
from hisim.components.building import solar_gains
from hisim.components.building.model_parameters import BuildingModelParameters
from hisim.components.building.solar_gains import SolarGainsInputs
from hisim.preparation.step import PreparedKind, PreparedResult
from hisim.simulationparameters import SimulationParameters

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"


@dataclasses.dataclass(frozen=True, eq=False)
class SolarGainSeries:
    """The solar gains through a building's windows and through its walls and roof over the run's window, as read-only float64 arrays.

    A component keeps a reference to it, not a copy.
    """

    #: The heat the sun brings in through all windows, in W, one value per timestep.
    solar_gain_through_windows_in_watt: np.ndarray
    #: The solar radiation the walls and the roof absorb and pass inside, in W, one value per timestep.
    solar_gain_through_opaque_elements_in_watt: np.ndarray

    @classmethod
    def of_frame(cls, frame: pd.DataFrame, timesteps: int, origin: str) -> "SolarGainSeries":
        """Take the series out of the producer's frame, the same way for a cache hit and a fresh computation.

        Args:
            frame: the frame from the cache or from the producer.
            timesteps: the length the request asked for.
            origin: where the frame came from, the cache entry's path or the producer, named in an error.

        Returns:
            SolarGainSeries: the series.

        Raises:
            ValueError: if the frame does not have one row per timestep.
        """
        if len(frame) != timesteps:
            raise ValueError(f"The solar gains from {origin} have {len(frame)} rows, but the run has {timesteps} timesteps.")
        series_in_watt = {column: frame[column.value].to_numpy(dtype=float) for column in solar_gains.SeriesColumn}
        for values_in_watt in series_in_watt.values():
            values_in_watt.setflags(write=False)
        return cls(
            solar_gain_through_windows_in_watt=series_in_watt[solar_gains.SeriesColumn.THROUGH_WINDOWS],
            solar_gain_through_opaque_elements_in_watt=series_in_watt[solar_gains.SeriesColumn.THROUGH_OPAQUE_ELEMENTS],
        )


class SolarGainsStep:
    """The functions of the step ``BUILDING_SOLAR_GAIN_SERIES``, which :class:`~hisim.components.building.BuildingConfig` declares."""

    #: The six payload fields of the request. The weather's prepared result names its series the same way.
    WEATHER_SERIES: ClassVar[Tuple[str, ...]] = (
        "azimuth_in_degrees",
        "direct_normal_irradiance_in_watt_per_square_meter",
        "diffuse_horizontal_irradiance_in_watt_per_square_meter",
        "global_horizontal_irradiance_in_watt_per_square_meter",
        "direct_normal_irradiance_extra_in_watt_per_square_meter",
        "apparent_zenith_in_degrees",
    )

    @classmethod
    def requests_of(
        cls, config: Any, simulation_parameters: SimulationParameters, upstream: Mapping[PreparedKind, Tuple[PreparedResult, ...]]
    ) -> List[SolarGainsInputs]:
        """Return the request of a building: its windows, walls and roof, the run's window and the weather's key and series.

        The windows, walls and roof planes follow from the building description or the TABULA row with the stated areas and
        U-values (:meth:`hisim.components.building.BuildingModelParameters.solar_geometries_of`), none of which is sized. A
        window's U-value is not among their numbers: it decides what the windows lose, not what the sun brings in. A wall's
        is, because it decides how much of the absorbed radiation reaches the inside.

        Example: two stages of a renovation that differ in the window U-value only give equal keys; with another window
        area or wall U-value they give two.

        Args:
            config: the building's configuration, as the phase's unsized view.
            simulation_parameters: the run's parameters, for its window.
            upstream: the weather's prepared result.

        Returns:
            One request, whose weather series are views of the prepared arrays until :meth:`series_of` needs them.

        Raises:
            WindowOffsetError: if the weather does not cover the run's window.
            ZeroReferenceWindowAreaError: if the TABULA row cannot distribute the windows it is asked for.
            UnclearRoofError: if the TABULA row does not say how its roof lies.
            ValueError: if a wall, roof, window or door would pass on more radiation than it receives.
        """
        [weather] = upstream[PreparedKind.WEATHER_SERIES]
        offset = weather.result.run_window_offset(simulation_parameters)
        window = slice(offset, offset + simulation_parameters.timesteps)
        windows, opaque_surfaces = BuildingModelParameters.solar_geometries_of(config)
        weather_series: Dict[str, Any] = {name: getattr(weather.result, name)[window] for name in cls.WEATHER_SERIES}
        return [
            SolarGainsInputs(
                weather_artifact_key=weather.key,
                year=simulation_parameters.year,
                seconds_per_timestep=simulation_parameters.seconds_per_timestep,
                timesteps=simulation_parameters.timesteps,
                window_start=simulation_parameters.start_date.isoformat(),
                windows=windows,
                opaque_surfaces=opaque_surfaces,
                **weather_series,
            )
        ]

    @classmethod
    def produce_missing(cls, requests: Sequence[SolarGainsInputs], simulation_parameters: SimulationParameters) -> List[SolarGainSeries]:
        """Return the series of each request, from the cache or, on a miss, from the producer, which files them there.

        Args:
            requests: the requests the calculation's store does not hold.
            simulation_parameters: the run's parameters, for its cache directories.

        Returns:
            One result per request, in their order.
        """
        return [cls.series_of(request, simulation_parameters) for request in requests]

    @classmethod
    def with_python_floats(cls, request: SolarGainsInputs) -> SolarGainsInputs:
        """Return a request whose weather series are tuples of Python floats, which the producer computes with value by value.

        Only a miss needs them: at 60 s for a year the six tuples take about 100 MB, so a request carries views of the
        prepared arrays, and the tuples live as long as the computation.

        Args:
            request: the request, with its series as arrays.

        Returns:
            SolarGainsInputs: an equal request with the series as tuples.
        """
        series: Dict[str, Any] = {name: tuple(np.asarray(getattr(request, name)).tolist()) for name in cls.WEATHER_SERIES}
        return dataclasses.replace(request, **series)

    @classmethod
    def series_of(cls, request: SolarGainsInputs, simulation_parameters: SimulationParameters) -> SolarGainSeries:
        """Return the series of one request, computing and filing it if no cache directory holds it.

        The entry's key is the cache service's producer key, whose digest is also the
        prepared key. It holds the weather's key, so an edit to the weather's calculation or data file moves it too.

        Args:
            request: the request.
            simulation_parameters: the run's parameters, for its cache directories.

        Returns:
            SolarGainSeries: the series.
        """
        key = CacheKey.for_producer(solar_gains.ARTIFACT_KIND, solar_gains, request)
        entry = CacheClient.from_environment().lookup_producer(key, simulation_parameters.cache_locations())
        if entry.exists:
            log.information(f"Building solar gains cache hit: {entry.path}")
            return SolarGainSeries.of_frame(pd.read_csv(entry.path, sep=",", decimal="."), request.timesteps, str(entry.path))
        log.information(f"Building solar gains cache miss: computing them and filing them at {entry.path}")
        frame = solar_gains.produce_solar_gains(cls.with_python_floats(request))
        with entry.writing() as temporary_cache_filepath:
            frame.to_csv(temporary_cache_filepath, sep=",", decimal=".", index=False)
        return SolarGainSeries.of_frame(frame, request.timesteps, "the solar-gains producer")
