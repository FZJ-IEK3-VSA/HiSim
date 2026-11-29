"""The prepared series a run reads from the cache files of the weather, the PV system and the building's solar gains.

A run without Python (``roadmap/rust_ideas/renovisor_rust_engine_spec.md`` §4.8, bead 4fhq.34) reads the series the
data sources prepare from the cache files Python writes. This module states that reading in Python, from the file
alone, exactly as the components read a cache hit, so a Rust implementation has a reference to agree with call by
call, and the harness (``tests/test_rust_cache_readers.py``) checks this reference against the components themselves:

- :func:`weather_series`: ``Weather.i_prepare_simulation`` on a cache hit, its ``read_series``, the window lookup
  (:meth:`hisim.window_offset.WindowOffset.resolve`) and ``run_window_of``: the twelve series over the run's window,
  the pressure in hPa as the file holds it;
- :func:`pv_series`: ``PVSystem``'s cache hit, its three power ratios, refused when they are not one per timestep;
- :func:`solar_gains`: ``Building.fetch_solar_heat_gains_through_windows`` on a cache hit, with no length check.

Finding a cache file from its key is not part of it: a key fingerprints the producer's Python source and the
installed libraries (``hisim/caching/keys.py``), which a run without Python must be handed.
"""

import datetime
from typing import Dict, List

import pandas as pd

from hisim.components.building import solar_gains as solar_gains_module
from hisim.components.generic_pv_system.calculation import PvSeriesColumn
from hisim.components.weather.calculation import ProducedFrame
from hisim.components.weather.weather import Weather
from hisim.window_offset import WindowOffset


def weather_series(path: str, window_start: datetime.datetime, timesteps: int, seconds_per_timestep: int) -> Dict[str, List[float]]:
    """Return the weather's twelve series over the run's window, read from its cache file, by the component's attributes.

    Args:
        path: The cache file (``weather_series_<digest>.cache``).
        window_start: The run's ``start_date``, without time zone, in standard time.
        timesteps: The run's number of timesteps.
        seconds_per_timestep: The run's step length.

    Returns:
        For every attribute of ``Weather.LIST_ATTRIBUTE_PER_COLUMN``, its values from the window's first row, as
        ``Weather.run_window_of`` gives them.

    Raises:
        KeyError: If the file lacks a column the component reads.
        ValueError: If the file is not indexed by time.
        WindowOffsetError: If the file does not cover the window on an even grid.
    """
    frame = pd.read_csv(path, sep=",", decimal=".", encoding="cp1252", index_col=ProducedFrame.INDEX_NAME, parse_dates=[ProducedFrame.INDEX_NAME])
    if not isinstance(frame.index, pd.DatetimeIndex):
        raise ValueError(f"The weather series from {path} is not indexed by the time of its rows.")
    series: Dict[str, List[float]] = {}
    for column, attribute in Weather.LIST_ATTRIBUTE_PER_COLUMN.items():
        if column not in frame.columns:
            raise KeyError(f"The weather series from {path} has no column {column!r}, which the component reads into {attribute}.")
        series[attribute] = frame[column].tolist()
    offset = WindowOffset.resolve(
        labels=frame.index, window_start=window_start, timesteps=timesteps, seconds_per_timestep=seconds_per_timestep, source=f"The weather series of {path}"
    )
    return {attribute: values if offset == 0 and len(values) <= timesteps else values[offset : offset + timesteps] for attribute, values in series.items()}


def pv_series(path: str, timesteps: int) -> Dict[str, List[float]]:
    """Return the PV system's three power ratios per timestep, read from its cache file, by the component's attributes.

    Args:
        path: The cache file (``pv_series_<digest>.cache``).
        timesteps: The run's number of timesteps.

    Returns:
        ``ac_power_ratios_for_all_timesteps_output``, ``dc_power_ratios_for_all_timesteps`` and
        ``solar_power_ratios_for_all_timesteps``.

    Raises:
        KeyError: If the file lacks one of the three columns.
        ValueError: If the file does not hold one row per timestep.
    """
    frame = pd.read_csv(path, sep=",", decimal=".")
    series = {
        "ac_power_ratios_for_all_timesteps_output": frame[PvSeriesColumn.AC_POWER_RATIO].tolist(),
        "dc_power_ratios_for_all_timesteps": frame[PvSeriesColumn.DC_POWER_RATIO].tolist(),
        "solar_power_ratios_for_all_timesteps": frame[PvSeriesColumn.SOLAR_POWER_ON_MODULES_RATIO].tolist(),
    }
    for attribute, values in series.items():
        if len(values) != timesteps:
            raise ValueError(f"The PV series from {path} holds {len(values)} values of {attribute}, but the run has {timesteps} timesteps.")
    return series


def solar_gains(path: str) -> List[float]:
    """Return the building's solar gains through its windows per timestep, in W, read from its cache file.

    Args:
        path: The cache file (``building_solar_gains_<digest>.cache``).

    Returns:
        The column ``solar_gain_through_windows``, as many values as the file holds.

    Raises:
        KeyError: If the file lacks the column.
    """
    gains: List[float] = pd.read_csv(path, sep=",", decimal=".")[solar_gains_module.SERIES_COLUMN].tolist()
    return gains
