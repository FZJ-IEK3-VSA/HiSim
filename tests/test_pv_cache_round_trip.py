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
import yaml

from hisim import loadtypes as lt
from hisim import sim_repository
from hisim.caching import CacheClient, CacheKey, CacheSettings
from hisim.components import generic_pv_system
from hisim.components import weather
from hisim.components.generic_pv_system import calculation as pv_calculation
from hisim.components.generic_pv_system.pv_system import read_pv_series, write_pv_series
from hisim.energy_system.executor import run_energy_system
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
        """Return an unprepared PV component wired to the published weather window."""
        pv_system: generic_pv_system.PVSystem = generic_pv_system.PVSystem(
            config=self.pv_config, my_simulation_parameters=self.parameters
        )
        pv_system.set_sim_repo(self.repository)
        return pv_system

    def prepared(self) -> generic_pv_system.PVSystem:
        """Return a PV component after its series was computed or read from the cache."""
        pv_system = self.component()
        pv_system.i_prepare_simulation()
        return pv_system


class AwkwardPvFrame:
    """Float64 values that a decimal text rendering can lose, in the PV frame's three columns."""

    #: A quiet NaN with a payload bit, which CSV reads back as the canonical quiet NaN.
    NAN_PAYLOAD_BITS: ClassVar[int] = 0x7FF8000000000001

    @classmethod
    def build(cls) -> pd.DataFrame:
        """Return three columns of denormals, decimal sums, extreme magnitudes, signed zero and NaNs.

        Returns:
            A frame with the producer's column names and order, each column holding the same eight
            awkward values in a different rotation so a swapped column is visible.
        """
        nan_with_payload = np.array([cls.NAN_PAYLOAD_BITS], dtype=np.uint64).view(np.float64)[0]
        values = np.array(
            [
                nan_with_payload,
                np.nan,
                np.nextafter(0.0, 1.0),
                0.1 + 0.2,
                1e308,
                1e-308,
                -0.0,
                -np.nextafter(0.0, 1.0),
            ],
            dtype=np.float64,
        )
        columns = [column.value for column in generic_pv_system.PvSeriesColumn]
        return pd.DataFrame({name: np.roll(values, index) for index, name in enumerate(columns)}, columns=columns)


class OldPvCache:
    """The unversioned artifact kind and CSV format the binary PV entry replaces."""

    ARTIFACT_KIND: ClassVar[str] = "pv_series"


class OneDayTwin:
    """The recorded PV household run twice over one June day at 15-minute resolution."""

    ROOT: ClassVar[pathlib.Path] = pathlib.Path(__file__).resolve().parents[1]
    ENERGY_SYSTEM: ClassVar[pathlib.Path] = ROOT / "energy_systems" / "basic_household.energy_system.yaml"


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
        elif cold.dtype.hasobject:
            assert np.array_equal(cold, cached), column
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


@pytest.mark.base
def test_awkward_float64_bits_survive_the_binary_cache_entry(tmp_path: pathlib.Path) -> None:
    """Denormals, decimal sums, extreme magnitudes, signed zero and NaN payloads survive the cache entry.

    Catches: a text writer, a reader with a lossy float parser, or any conversion that turns a
    non-canonical NaN into another double. With the old CSV round trip three cells change from
    ``0x7ff8000000000001`` to ``0x7ff8000000000000``.
    """
    frame = AwkwardPvFrame.build()
    entry = CacheClient.from_environment().lookup("pv_series_bit_pattern", "awkward float64 values", str(tmp_path))
    assert not entry.exists

    with entry.writing() as temporary_path:
        write_pv_series(frame, temporary_path)
    read_back = read_pv_series(entry.path)

    assert pathlib.Path(entry.path).read_bytes().startswith(np.lib.format.MAGIC_PREFIX)
    assert_frames_are_bit_identical(frame, read_back)


@pytest.mark.base
def test_the_binary_cache_entry_refuses_object_columns(tmp_path: pathlib.Path) -> None:
    """A frame that would need pickle to be stored is refused instead of written.

    Catches: an object-valued column slipping into the entry, which would make loading the cache
    execute code and tie the entry to a Python version.
    """
    frame = pd.DataFrame({generic_pv_system.PvSeriesColumn.AC_POWER_RATIO.value: np.array(["not a float"], dtype=object)})

    with pytest.raises(ValueError, match="object"):
        write_pv_series(frame, str(tmp_path / "refused.cache"))
    assert not (tmp_path / "refused.cache").exists()


@pytest.mark.base
def test_the_binary_cache_entry_keeps_column_names_order_and_dtypes(tmp_path: pathlib.Path) -> None:
    """A frame with float32, int64 and float64 columns reads back with every dtype in its place.

    Catches: a format that names columns after their position or silently promotes every column to
    float64.
    """
    columns = [column.value for column in generic_pv_system.PvSeriesColumn]
    frame = pd.DataFrame(
        {
            columns[0]: np.array([0.1 + 0.2, -0.0], dtype=np.float32),
            columns[1]: np.array([1, -2], dtype=np.int64),
            columns[2]: np.array([1e308, -0.0], dtype=np.float64),
        },
        columns=columns,
    )
    entry = CacheClient.from_environment().lookup("pv_series_dtypes", "mixed numeric dtypes", str(tmp_path))

    with entry.writing() as temporary_path:
        write_pv_series(frame, temporary_path)

    assert_frames_are_bit_identical(frame, read_pv_series(entry.path))


@pytest.mark.base
def test_a_csv_entry_written_under_the_old_key_is_not_found_under_the_new_key(tmp_path: pathlib.Path) -> None:
    """An entry of the retired CSV format is not read as a binary entry under the versioned key.

    Catches: a format change that reuses the old cache key, so a reader would try to parse a CSV file
    as binary data. Old entries are left where they are; nothing is migrated.
    """
    harness = OneDayPv(tmp_path)
    pv_system = harness.component()
    inputs = pv_system.build_calculation_inputs()
    client = CacheClient.from_environment()
    old_key = CacheKey.for_producer(OldPvCache.ARTIFACT_KIND, pv_calculation, inputs)
    old_entry = client.lookup_producer(old_key, str(harness.cache_directory))
    with old_entry.writing() as temporary_path:
        AwkwardPvFrame.build().to_csv(temporary_path, sep=",", decimal=".", index=False)
    assert client.lookup_producer(old_key, str(harness.cache_directory)).exists

    new_entry = pv_system.cache_entry(inputs)

    assert not new_entry.exists
    assert new_entry.path != old_entry.path
    assert new_entry.key_material != old_entry.key_material
    assert pathlib.Path(old_entry.path).is_file(), "the old entry is left alone, not migrated or deleted"


@pytest.mark.extendedbase
def test_a_one_day_pv_twin_cold_and_cached_have_identical_result_columns(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every result column of one PV twin's one-day run is identical when the PV cache is warm.

    Catches: the PV series' cache changing a value, column or dtype in a way the component-level
    tests miss, and a second run that computes a different entry instead of reading the first one.
    """
    work = tmp_path / "twin"
    work.mkdir()
    cache_directory = work / "cache"
    cache_directory.mkdir()
    monkeypatch.setenv(CacheSettings.Variables.DIRECTORIES, str(cache_directory))
    for retired in CacheSettings.Variables.RETIRED:
        monkeypatch.delenv(retired, raising=False)
    parameters = work / "june_day.simulation.yaml"
    parameters.write_text(
        yaml.safe_dump(
            {
                "start_date": "2021-06-01T00:00:00",
                "end_date": "2021-06-02T00:00:00",
                "seconds_per_timestep": 3600,
                "country": "DE",
                "logging_level": 3,
                "post_processing_options": [],
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    results: dict[str, pd.DataFrame] = {}
    for label in ("cold", "cached"):
        built = run_energy_system(OneDayTwin.ENERGY_SYSTEM, parameters, result_directory=str(work / label / "results"))
        results[label] = built.simulator.results_data_frame

    cold = results["cold"]
    cached = results["cached"]
    assert cold.equals(cached)
    assert_frames_are_bit_identical(cold, cached)
    entries = list(cache_directory.glob(f"{generic_pv_system.ARTIFACT_KIND}_*.cache"))
    assert len(entries) == 1, "both runs must file the PV series under the same key"
