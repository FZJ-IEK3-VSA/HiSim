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
from typing import Any, ClassVar, Dict, Iterator, List, Mapping, Sequence, Tuple

import numpy as np
import pandas as pd

from hisim.components.building import solar_gains
from hisim.components.building.model_parameters import BuildingModelParameters
from hisim.components.building.solar_gains import OpaqueSurfaceGeometry, SolarGainsInputs, WindowGeometry
from hisim.components.building.tabula_derivation import TabulaBuildingDerivation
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
        through_windows = frame[solar_gains.SeriesColumn.THROUGH_WINDOWS.value].to_numpy(dtype=float)
        through_opaque_elements = frame[solar_gains.SeriesColumn.THROUGH_OPAQUE_ELEMENTS.value].to_numpy(dtype=float)
        through_windows.setflags(write=False)
        through_opaque_elements.setflags(write=False)
        return cls(solar_gain_through_windows_in_watt=through_windows, solar_gain_through_opaque_elements_in_watt=through_opaque_elements)

    def to_frame(self) -> pd.DataFrame:
        """Return the two solar-gain series as the producer's frame, to write into a CSV cache entry."""
        return pd.DataFrame(
            {
                solar_gains.SeriesColumn.THROUGH_WINDOWS.value: self.solar_gain_through_windows_in_watt,
                solar_gains.SeriesColumn.THROUGH_OPAQUE_ELEMENTS.value: self.solar_gain_through_opaque_elements_in_watt,
            }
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

    @staticmethod
    def solar_geometries_of(config: Any) -> Tuple[Tuple[WindowGeometry, ...], Tuple[OpaqueSurfaceGeometry, ...]]:
        """Return the windows, walls and roof planes of a building whose configuration is not sized yet.

        They are those of the building description, the building's own or the one derived from its TABULA row, which
        reads no sized field. The model parameters also need the outside design temperature, which the sizing takes from
        the weather, for the heating load; no window, wall or roof depends on it.

        Args:
            config: the building configuration, or a view of it that refuses its sized fields.

        Returns:
            The same geometries :meth:`BuildingModelParameters.window_geometries` and
            :meth:`BuildingModelParameters.opaque_surface_geometries` give for the sized configuration.

        Raises:
            ZeroReferenceWindowAreaError: if the TABULA row cannot distribute the windows it is asked for.
            UnclearRoofError: if the TABULA row does not say how its roof lies.
            ValueError: if the description is refused by its ranges, or an element would pass on more radiation than it
                receives (:meth:`BuildingModelParameters.refuse_an_inward_share_above_one`).
        """
        description = config.description if config.description is not None else TabulaBuildingDerivation(config).description
        return BuildingModelParameters.solar_geometries_of_description(description, config.envelope_radiation_parameters())

    @classmethod
    def requests_of(
        cls, config: Any, simulation_parameters: SimulationParameters, upstream: Mapping[PreparedKind, Tuple[PreparedResult, ...]]
    ) -> List[SolarGainsInputs]:
        """Return the request of a building: its windows, walls and roof, the run's window and the weather's key and series.

        The windows, walls and roof planes follow from the building description or the TABULA row with the stated areas and
        U-values (:meth:`solar_geometries_of`), none of which is sized. A
        window's U-value is not among their numbers: it decides what the windows lose, not what the sun brings in. A wall's
        is, because it decides how much of the absorbed radiation reaches the inside.

        Example: two stages of a renovation that differ in the window U-value only give equal keys; with another window
        area or wall U-value they give two.

        Args:
            config: the building's configuration, as the phase's unsized view.
            simulation_parameters: the run's parameters, for its window.
            upstream: the weather's prepared result.

        Returns:
            One request, whose weather series are views of the prepared arrays.

        Raises:
            WindowOffsetError: if the weather does not cover the run's window.
            ZeroReferenceWindowAreaError: if the TABULA row cannot distribute the windows it is asked for.
            UnclearRoofError: if the TABULA row does not say how its roof lies.
            ValueError: if a wall, roof, window or door would pass on more radiation than it receives.
        """
        [weather] = upstream[PreparedKind.WEATHER_SERIES]
        offset = weather.result.run_window_offset(simulation_parameters)
        window = slice(offset, offset + simulation_parameters.timesteps)
        windows, opaque_surfaces = cls.solar_geometries_of(config)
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
    def produce_missing(
        cls, requests: Sequence[SolarGainsInputs], simulation_parameters: SimulationParameters
    ) -> Iterator[SolarGainSeries]:
        """Yield the computed solar-gain series for each request missing from the disk cache, one by one.

        Args:
            requests: the requests missing from the shared disk cache.
            simulation_parameters: unused; the requests carry every input the producer reads.

        Yields:
            SolarGainSeries: one result per request, in their order.
        """
        del simulation_parameters
        for request in requests:
            yield cls.series_of(request)

    @staticmethod
    def series_of(request: SolarGainsInputs) -> SolarGainSeries:
        """Compute the solar-gain series of one request via the solar-gains producer.

        Args:
            request: the request.

        Returns:
            SolarGainSeries: the computed series.
        """
        frame = solar_gains.produce_solar_gains(request)
        return SolarGainSeries.of_frame(frame, request.timesteps, "the solar-gains producer")

    @staticmethod
    def read_entry(path: str, request: SolarGainsInputs) -> SolarGainSeries:
        """Read one solar-gain series from a validated CSV cache entry.

        Args:
            path: the cache entry's file path.
            request: the request, for the expected timestep count.

        Returns:
            SolarGainSeries: the series read from disk.
        """
        return SolarGainSeries.of_frame(pd.read_csv(path, sep=",", decimal="."), request.timesteps, path)

    @staticmethod
    def write_entry(path: str, series: SolarGainSeries) -> None:
        """Write one solar-gain series to ``path`` as CSV for the shared disk cache.

        Args:
            path: the temporary file path provided by the shared disk cache.
            series: the computed series.
        """
        series.to_frame().to_csv(path, sep=",", decimal=".", index=False)
