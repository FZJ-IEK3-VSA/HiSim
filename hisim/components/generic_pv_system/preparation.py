"""The PV system's preparation step: which ratio series an array asks for, and how they are read or computed.

The preparation phase runs this step after the weather's and before sizing. An
array's request, :class:`~hisim.components.generic_pv_system.calculation.PvSeriesInputs`, names the weather by its prepared key
and carries the weather's series over the run's window as a payload that is not part of the key. The result, a
:class:`PvPowerRatioSeries`, is the AC, the DC and the solar power divided by the peak power, so it does not depend on
the array's size, which the sizing decides later; the :class:`~hisim.components.generic_pv_system.PVSystem` component
multiplies by the peak power in every timestep. Arrays that differ only in size share one result. The AC and the DC
power are those after the system losses, so arrays with different losses have results of their own.

This module is not part of the producer: :mod:`hisim.components.generic_pv_system.calculation` does not import it, so an
edit here moves no cache key.
"""

from dataclasses import dataclass
from typing import Any, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

from hisim import utils
from hisim.components.generic_pv_system import calculation
from hisim.components.generic_pv_system.calculation import PVLibModuleAndInverterEnum, PvSeriesColumn, PvSeriesInputs, PvWeatherSeries
from hisim.preparation.step import PreparedKind, PreparedResult
from hisim.simulationparameters import SimulationParameters

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"


def write_pv_series(pv_series: pd.DataFrame, cache_filepath: str) -> None:
    """Write the three PV ratio series to a cache entry as one structured NumPy array.

    A structured ``.npy`` array keeps every float64 bit, the column names, their order and each
    column's dtype, with no dependency beyond NumPy. Validation runs before opening the file so an
    invalid frame never creates or truncates the target path.

    Args:
        pv_series: The produced frame, one row per timestep and the columns of :class:`PvSeriesColumn`.
        cache_filepath: The temporary file to write into.

    Raises:
        ValueError: If columns do not match :class:`PvSeriesColumn` or any column is not numeric.
    """
    calculation.validate_pv_series_frame(pv_series, context=cache_filepath)
    with open(cache_filepath, "wb") as cache_file:
        calculation.serialize_pv_series(pv_series, cache_file, context=cache_filepath)


def read_pv_series(cache_filepath: str) -> pd.DataFrame:
    """Read the three PV ratio series from a binary cache entry.

    ``np.load`` with ``allow_pickle=False`` restores the structured array exactly as it was written,
    including the bits of NaNs; :meth:`pandas.DataFrame.from_records` gives each field back as a
    column with its stored dtype. An entry of the retired CSV format or a corrupt file fails loud
    with a :class:`ValueError` naming ``cache_filepath``.

    Args:
        cache_filepath: The path of a validated cache entry.

    Returns:
        The frame with the producer's column names, order and dtypes, one row per timestep.

    Raises:
        ValueError: If the entry is corrupt or does not hold a numeric structured array with
            exactly the :class:`PvSeriesColumn` columns.
    """
    with open(cache_filepath, "rb") as cache_file:
        return calculation.deserialize_pv_series(cache_file, source=cache_filepath)


@dataclass(frozen=True, eq=False)
class PvPowerRatioSeries:
    """An array's three power ratios over the run's window, one value per timestep, as read-only float64 arrays.

    Each is a power divided by the array's peak power, dimensionless: 0.5 is 5 kW for an array of 10 kWp. A component keeps
    a reference to them, not a copy.
    """

    #: The AC power behind the inverter, or the DC power of an array simulated without one.
    ac_power_ratio: np.ndarray
    #: The DC power of the modules after the system losses, which the inverter receives.
    dc_power_ratio: np.ndarray
    #: The solar power on the modules.
    solar_power_on_modules_ratio: np.ndarray

    @classmethod
    def of_frame(cls, frame: pd.DataFrame, number_of_timesteps: int, origin: str) -> "PvPowerRatioSeries":
        """Take the series out of the producer's frame, the same way for a cache hit and a fresh computation.

        Args:
            frame: the frame from the cache or from the producer.
            number_of_timesteps: the length the request asked for.
            origin: where the frame came from, the cache entry's path or the producer, named in an error.

        Returns:
            PvPowerRatioSeries: the series.

        Raises:
            ValueError: if the frame does not have one row per timestep.
        """
        if len(frame) != number_of_timesteps:
            raise ValueError(f"The PV series from {origin} has {len(frame)} rows, but the run has {number_of_timesteps} timesteps.")
        arrays: Dict[PvSeriesColumn, np.ndarray] = {}
        for column in PvSeriesColumn:
            # A copy, so that no reference to the frame is kept.
            arrays[column] = np.array(frame[column.value], dtype=float)
            arrays[column].setflags(write=False)
        return cls(
            ac_power_ratio=arrays[PvSeriesColumn.AC_POWER_RATIO],
            dc_power_ratio=arrays[PvSeriesColumn.DC_POWER_RATIO],
            solar_power_on_modules_ratio=arrays[PvSeriesColumn.SOLAR_POWER_ON_MODULES_RATIO],
        )

    def to_frame(self) -> pd.DataFrame:
        """Return the three ratio series as the producer's frame, to write into a binary cache entry."""
        return pd.DataFrame(
            {
                PvSeriesColumn.AC_POWER_RATIO.value: self.ac_power_ratio,
                PvSeriesColumn.DC_POWER_RATIO.value: self.dc_power_ratio,
                PvSeriesColumn.SOLAR_POWER_ON_MODULES_RATIO.value: self.solar_power_on_modules_ratio,
            },
            columns=[column.value for column in PvSeriesColumn],
        )


class PvSeriesStep:
    """The functions of the step ``PV_POWER_RATIO_SERIES``, which :class:`~hisim.components.generic_pv_system.PVSystemConfig` declares."""

    @classmethod
    def requests_of(
        cls, config: Any, simulation_parameters: SimulationParameters, upstream: Mapping[PreparedKind, Tuple[PreparedResult, ...]]
    ) -> List[PvSeriesInputs]:
        """Return the request of an array: the producer's single argument.

        The module and inverter databases enter as the hashes of their contents rather than as their paths, and the
        weather as its prepared key plus its series over the run's window. The array's peak power is not part of it; the
        phase's view refuses it as a sized field. Its name and its costs are not part of it either.

        Example: two roofs of 5 and 12 kWp that both face south at 30° give equal keys.

        Args:
            config: the array's configuration, as the phase's unsized view.
            simulation_parameters: the run's parameters, for its window.
            upstream: the weather's prepared result.

        Returns:
            One request.

        Raises:
            WindowOffsetError: if the weather does not cover the run's window.
        """
        [weather] = upstream[PreparedKind.WEATHER_SERIES]
        module_database_path = cls.database_path(config.module_database, config.load_module_data)
        uses_inverter_database = config.integrate_inverter and not calculation.is_generic_inverter(config.inverter_name)
        inverter_database_path = cls.database_path(config.inverter_database, config.load_module_data) if uses_inverter_database else None
        return [
            PvSeriesInputs(
                weather_artifact_key=weather.key,
                module_database=config.module_database,
                module_name=config.module_name,
                inverter_database=config.inverter_database,
                inverter_name=config.inverter_name,
                integrate_inverter=config.integrate_inverter,
                load_module_data=config.load_module_data,
                module_database_content_hash=calculation.content_hash(module_database_path),
                inverter_database_content_hash=calculation.content_hash(inverter_database_path) if uses_inverter_database else None,
                # float() rather than the field as it stands: the geometry is declared as a float, but a
                # Python setup writing ``tilt=30`` hands over an int, while the same system read from a
                # YAML file arrives as 30.0. Canonical JSON renders the two differently, so without this
                # the identical array would be computed twice and filed under two keys.
                tilt_in_degrees=float(config.tilt),
                azimuth_in_degrees=float(config.azimuth),
                system_loss_in_percent=float(config.system_loss_in_percent),
                number_of_timesteps=simulation_parameters.timesteps,
                window_start=simulation_parameters.start_date.isoformat(),
                module_database_path=module_database_path,
                inverter_database_path=inverter_database_path,
                weather_series=cls.weather_over_the_window(weather.result, simulation_parameters),
            )
        ]

    @staticmethod
    def weather_over_the_window(weather_year: Any, simulation_parameters: SimulationParameters) -> PvWeatherSeries:
        """Return the eight weather series the producer computes from, over the run's window, as views of the prepared year.

        Args:
            weather_year: the weather's prepared result, a :class:`hisim.components.weather.preparation.WeatherYearSeries`.
            simulation_parameters: the run's parameters, for its window.

        Returns:
            PvWeatherSeries: the series, one value per timestep.

        Raises:
            WindowOffsetError: if the weather does not cover the window.
        """
        offset = weather_year.run_window_offset(simulation_parameters)
        window = slice(offset, offset + simulation_parameters.timesteps)
        return PvWeatherSeries.of(
            dni_extra=weather_year.direct_normal_irradiance_extra_in_watt_per_square_meter[window],
            dni=weather_year.direct_normal_irradiance_in_watt_per_square_meter[window],
            dhi=weather_year.diffuse_horizontal_irradiance_in_watt_per_square_meter[window],
            ghi=weather_year.global_horizontal_irradiance_in_watt_per_square_meter[window],
            azimuth=weather_year.azimuth_in_degrees[window],
            apparent_zenith=weather_year.apparent_zenith_in_degrees[window],
            temperature=weather_year.temperature_outside_in_celsius[window],
            wind_speed=weather_year.wind_speed_in_meter_per_second[window],
        )

    @staticmethod
    def database_path(database: PVLibModuleAndInverterEnum, load_module_data: bool) -> Optional[str]:
        """Return the bundled file a module or inverter database is read from on this machine.

        The mapping from a database to its file is the producer's, because it decides what the calculation reads;
        resolving that file to a path under ``hisim/inputs`` is done here, because a producer may not import
        ``HISIMPATH``.

        Args:
            database: the module or inverter database the configuration names.
            load_module_data: whether the parameters are fetched from pvlib online instead.

        Returns:
            Optional[str]: the path, or ``None`` when the parameters are fetched online or the database has no bundled
                file at all, in which case the producer refuses it.
        """
        file_key = None if load_module_data else calculation.DATABASE_FILE_KEYS.get(database)
        return None if file_key is None else str(utils.HISIMPATH["photovoltaic"][file_key])

    @classmethod
    def module_area_in_square_metre(cls, config: Any, peak_power_in_watt: float) -> float:
        """Return the area of an array's modules, in m²: its peak power over one module's, times that module's area.

        Both module numbers come from the database row the producer reads, so the area is the one the solar power on
        the modules is computed for. For example, 4000 W of the Sandia module "Hanwha HSL60P6-PA-4-250T [2013]"
        (1.65 m², 236.01 W) have 27.97 m².

        Args:
            config: the array's configuration, for its module and database.
            peak_power_in_watt: the array's peak power, in W.

        Returns:
            The area, in m².

        Raises:
            KeyError: if the database is not one the producer implements, or holds no module of that name.
        """
        module = calculation.read_module_of_database(
            module_database=config.module_database,
            module_name=config.module_name,
            load_module_data=config.load_module_data,
            module_database_path=cls.database_path(config.module_database, config.load_module_data),
        )
        area_in_square_metre, module_peak_power_in_watt = calculation.module_area_and_peak_power(config.module_database, module)
        return peak_power_in_watt / module_peak_power_in_watt * area_in_square_metre

    @classmethod
    def produce_missing(
        cls, requests: Sequence[PvSeriesInputs], simulation_parameters: SimulationParameters
    ) -> Iterator[PvPowerRatioSeries]:
        """Yield the computed ratio series for each request missing from the disk cache, one by one.

        Args:
            requests: the requests missing from the shared disk cache.
            simulation_parameters: unused; the requests carry every input the producer reads.

        Yields:
            PvPowerRatioSeries: one result per request, in their order.
        """
        del simulation_parameters
        for request in requests:
            yield cls.series_of(request)

    @staticmethod
    def series_of(request: PvSeriesInputs) -> PvPowerRatioSeries:
        """Compute the PV power ratio series of one request via the PV producer.

        Args:
            request: the request.

        Returns:
            PvPowerRatioSeries: the computed series.
        """
        frame = calculation.produce_pv_series(request)
        return PvPowerRatioSeries.of_frame(frame, request.number_of_timesteps, "the PV producer")

    @staticmethod
    def read_entry(path: str, request: PvSeriesInputs) -> PvPowerRatioSeries:
        """Read one PV ratio series from a validated binary cache entry.

        Args:
            path: the cache entry's file path.
            request: the request, for the expected timestep count.

        Returns:
            PvPowerRatioSeries: the series read from disk.
        """
        return PvPowerRatioSeries.of_frame(read_pv_series(path), request.number_of_timesteps, path)

    @staticmethod
    def write_entry(path: str, series: PvPowerRatioSeries) -> None:
        """Write one PV ratio series to ``path`` as a binary NumPy entry for the shared disk cache.

        Args:
            path: the temporary file path provided by the shared disk cache.
            series: the computed series.
        """
        write_pv_series(series.to_frame(), path)
