"""Tests for the PV series' cache: a cached run must be the cold run, bit for bit.

The PV producer returns three float64 columns. The component files them in the shared cache and reads
them back at the start of the next run, so the on-disk representation is part of the run: a cached
run that differs in the last bit from a cold one makes any A/B comparison of two HiSim runs depend on
which of the two happened to fill the cache first (``roadmap/pylpg_flakiness.md`` §13, F-32).
"""

from __future__ import annotations

import pathlib
from typing import ClassVar

import numpy as np
import pandas as pd
import pytest

from hisim import loadtypes as lt
from hisim import sim_repository
from hisim.components import generic_pv_system
from hisim.components import weather
from hisim.simulationparameters import SimulationParameters

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__email__ = "n.pflugradt@fz-juelich.de"
__status__ = "development"


class OneDayPv:
    """A one-day PV component reading a published weather window, with its cache in one temporary directory."""

    SECONDS_PER_TIMESTEP: ClassVar[int] = 3600
    TIMESTEPS: ClassVar[int] = 24

    def __init__(self, directory: pathlib.Path) -> None:
        """Publish a synthetic weather window and point every cache lookup at a fresh directory.

        The weather series stand in for the ones :class:`hisim.components.weather.Weather` publishes.
        Publishing them directly keeps this a unit-scale test: producing a whole reference year is
        not what the PV cache round trip is about.

        Args:
            directory: The test's temporary directory; the cache is created below it.
        """
        self.cache_directory = directory / "cache"
        self.cache_directory.mkdir()
        self.parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=self.SECONDS_PER_TIMESTEP)
        self.parameters.cache_dir_path = str(self.cache_directory)
        self.parameters.cache_directories = [str(self.cache_directory)]
        self.repository = sim_repository.SimRepository()
        self.repository.set_entry(weather.Weather.SERIES_ARTIFACT_KEY, "a" * 64)
        series = {
            weather.Weather.RUN_WINDOW_DIRECT_NORMAL_IRRADIANCE_EXTRA: np.full(self.TIMESTEPS, 1360.0),
            weather.Weather.RUN_WINDOW_DIRECT_NORMAL_IRRADIANCE: np.linspace(0.0, 800.0, self.TIMESTEPS),
            weather.Weather.RUN_WINDOW_DIFFUSE_HORIZONTAL_IRRADIANCE: np.linspace(0.0, 200.0, self.TIMESTEPS),
            weather.Weather.RUN_WINDOW_GLOBAL_HORIZONTAL_IRRADIANCE: np.linspace(0.0, 900.0, self.TIMESTEPS),
            weather.Weather.RUN_WINDOW_AZIMUTH: np.linspace(90.0, 270.0, self.TIMESTEPS),
            weather.Weather.RUN_WINDOW_APPARENT_ZENITH: np.linspace(30.0, 80.0, self.TIMESTEPS),
            weather.Weather.RUN_WINDOW_TEMPERATURE_OUTSIDE: np.linspace(5.0, 25.0, self.TIMESTEPS),
            weather.Weather.RUN_WINDOW_WIND_SPEED: np.linspace(1.0, 5.0, self.TIMESTEPS),
        }
        for key, values in series.items():
            self.repository.set_entry(key, values)

        self.pv_config = generic_pv_system.PVSystemConfig.preset_rooftop("PVSystem")
        self.pv_config.power_in_watt = 10_000.0
        self.pv_config.installation_location = lt.InstallationLocation.UNHEATED_SPACE
        self.pv_config.weather_identity = "Aachen"

    def component(self) -> generic_pv_system.PVSystem:
        """Return an unprepared PV component wired to the prepared weather repository."""
        pv_system = generic_pv_system.PVSystem(config=self.pv_config, my_simulation_parameters=self.parameters)
        pv_system.set_sim_repo(self.repository)
        return pv_system

    def prepared(self) -> generic_pv_system.PVSystem:
        """Return a PV component after its series was computed or read from the cache."""
        pv_system = self.component()
        pv_system.i_prepare_simulation()
        return pv_system


def series_frame(pv_system: generic_pv_system.PVSystem) -> pd.DataFrame:
    """Return the three ratio series a prepared PV component holds, in the producer's column order.

    Args:
        pv_system: The prepared component.

    Returns:
        The AC, DC and solar-power ratios, one row per timestep.
    """
    return pd.DataFrame(
        {
            generic_pv_system.PvSeriesColumn.AC_POWER_RATIO.value: pv_system.ac_power_ratios_for_all_timesteps_output,
            generic_pv_system.PvSeriesColumn.DC_POWER_RATIO.value: pv_system.dc_power_ratios_for_all_timesteps,
            generic_pv_system.PvSeriesColumn.SOLAR_POWER_ON_MODULES_RATIO.value: pv_system.solar_power_ratios_for_all_timesteps,
        },
        columns=[column.value for column in generic_pv_system.PvSeriesColumn],
    )


def assert_frames_are_bit_identical(expected: pd.DataFrame, actual: pd.DataFrame) -> None:
    """Assert that two frames hold the same columns, order, dtypes and float64 bit patterns.

    NaNs are compared by their raw bits too, not by position alone: a text round trip turns any NaN
    payload into the quiet NaN of the reader, which is a different double.

    Args:
        expected: The frame computed cold.
        actual: The frame read back from the cache.

    Raises:
        AssertionError: If one column, dtype, name, order or bit differs.
    """
    assert list(expected.columns) == list(actual.columns)
    assert expected.dtypes.equals(actual.dtypes)
    for column in expected.columns:
        cold = expected[column].to_numpy()
        cached = actual[column].to_numpy()
        if cold.dtype == np.dtype(np.float64):
            assert np.array_equal(cold.view(np.int64), cached.view(np.int64)), column
        else:
            assert np.array_equal(cold.view(np.uint8), cached.view(np.uint8)), column


@pytest.mark.base
def test_a_cold_pv_series_and_its_cached_read_agree_bit_for_bit(tmp_path: pathlib.Path) -> None:
    """A second PV preparation reads the first one's series back without changing one float64 bit.

    Catches: a text cache format whose writer or reader changes a value, a NaN, a column name, the
    column order or a dtype, so that two identical runs on one machine disagree.
    """
    harness = OneDayPv(tmp_path)
    cold = harness.prepared()
    cold_frame = series_frame(cold)
    assert np.any(cold_frame.to_numpy() != 0.0), "the cold series must contain real PV values, not only zeros"
    entry = cold.cache_entry(cold.build_calculation_inputs())
    assert entry.exists, "the cold run must file its PV series in the cache"

    cached = harness.prepared()

    assert_frames_are_bit_identical(cold_frame, series_frame(cached))
