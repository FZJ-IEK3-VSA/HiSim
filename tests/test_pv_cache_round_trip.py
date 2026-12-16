"""Tests for the PV series' cache: a cached run must be the cold run, bit for bit.

The PV producer returns three float64 columns. The component files them in the shared cache and reads
them back at the start of the next run, so the on-disk representation is part of the run: a cached
run that differs in the last bit from a cold one makes any A/B comparison of two HiSim runs depend on
which of the two happened to fill the cache first (``roadmap/p3_random_findings.md``, F-32).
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
from hisim.components.generic_pv_system import read_pv_series, write_pv_series
from hisim.energy_system.executor import run_energy_system
from hisim.simulationparameters import SimulationParameters

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK3 "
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

        Args:
            directory: The test's temporary directory; the cache is created below it.
        """
        self.cache_directory = directory / "cache"
        self.cache_directory.mkdir()
        self.parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=self.SECONDS_PER_TIMESTEP)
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
        """Return three columns of denormals, decimal sums, extreme magnitudes, signed zero and NaNs."""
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


class OneDayTwin:
    """The recorded PV household run twice over one June day at 1-hour resolution."""

    ROOT: ClassVar[pathlib.Path] = pathlib.Path(__file__).resolve().parents[1]
    ENERGY_SYSTEM: ClassVar[pathlib.Path] = ROOT / "energy_systems" / "basic_household.energy_system.yaml"


def series_frame(pv_system: generic_pv_system.PVSystem) -> pd.DataFrame:
    """Return the three ratio series a prepared PV component holds, in the producer's column order."""
    return pd.DataFrame(
        {
            generic_pv_system.PvSeriesColumn.AC_POWER_RATIO.value: pv_system.ac_power_ratios_for_all_timesteps_output,
            generic_pv_system.PvSeriesColumn.DC_POWER_RATIO.value: pv_system.dc_power_ratios_for_all_timesteps,
            generic_pv_system.PvSeriesColumn.SOLAR_POWER_ON_MODULES_RATIO.value: pv_system.solar_power_ratios_for_all_timesteps,
        },
        columns=[column.value for column in generic_pv_system.PvSeriesColumn],
    )


def assert_frames_are_bit_identical(expected: pd.DataFrame, actual: pd.DataFrame) -> None:
    """Assert that two frames hold the same columns, order, dtypes and float64 bit patterns."""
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
def test_a_cold_pv_series_and_its_cached_read_agree_bit_for_bit(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A second PV preparation takes the cache-hit branch and reads every float64 bit back unchanged."""
    harness = OneDayPv(tmp_path)
    cold = harness.prepared()
    cold_frame = series_frame(cold)
    assert np.any(cold_frame.to_numpy() != 0.0), "the cold series must contain real PV values, not only zeros"
    entry = cold.cache_entry(cold.build_calculation_inputs())
    assert entry.exists, "the cold run must file its PV series in the cache"

    def _must_not_recompute(_inputs: pv_calculation.PvSeriesInputs) -> pd.DataFrame:
        raise AssertionError("warm run recomputed PV series instead of taking the cache hit")

    monkeypatch.setattr(pv_calculation, "produce_pv_series", _must_not_recompute)
    cached = harness.prepared()

    assert_frames_are_bit_identical(cold_frame, series_frame(cached))


@pytest.mark.base
def test_awkward_float64_bits_survive_the_binary_cache_entry(tmp_path: pathlib.Path) -> None:
    """Denormals, decimal sums, extreme magnitudes, signed zero and NaN payloads survive the binary entry."""
    frame = AwkwardPvFrame.build()
    entry = CacheClient.from_environment().lookup("pv_series_bit_pattern", "awkward float64 values", str(tmp_path))
    assert not entry.exists

    with entry.writing() as temporary_path:
        write_pv_series(frame, temporary_path)
    read_back = read_pv_series(entry.path)

    assert pathlib.Path(entry.path).read_bytes().startswith(np.lib.format.MAGIC_PREFIX)
    assert_frames_are_bit_identical(frame, read_back)


@pytest.mark.base
@pytest.mark.parametrize(
    "bad_frame",
    [
        pd.DataFrame(
            {
                generic_pv_system.PvSeriesColumn.AC_POWER_RATIO.value: np.array(["not a float"], dtype=object),
                generic_pv_system.PvSeriesColumn.DC_POWER_RATIO.value: np.array([0.0], dtype=np.float64),
                generic_pv_system.PvSeriesColumn.SOLAR_POWER_ON_MODULES_RATIO.value: np.array([0.0], dtype=np.float64),
            }
        ),
        pd.DataFrame(
            {
                generic_pv_system.PvSeriesColumn.AC_POWER_RATIO.value: np.array([True], dtype=bool),
                generic_pv_system.PvSeriesColumn.DC_POWER_RATIO.value: np.array([0.0], dtype=np.float64),
                generic_pv_system.PvSeriesColumn.SOLAR_POWER_ON_MODULES_RATIO.value: np.array([0.0], dtype=np.float64),
            }
        ),
        pd.DataFrame(
            {
                generic_pv_system.PvSeriesColumn.AC_POWER_RATIO.value: np.array(["2021-01-01"], dtype="datetime64[ns]"),
                generic_pv_system.PvSeriesColumn.DC_POWER_RATIO.value: np.array([0.0], dtype=np.float64),
                generic_pv_system.PvSeriesColumn.SOLAR_POWER_ON_MODULES_RATIO.value: np.array([0.0], dtype=np.float64),
            }
        ),
        pd.DataFrame({"wrong_column": np.array([1.0], dtype=np.float64)}),
        pd.DataFrame(
            {
                generic_pv_system.PvSeriesColumn.DC_POWER_RATIO.value: np.array([0.0], dtype=np.float64),
                generic_pv_system.PvSeriesColumn.AC_POWER_RATIO.value: np.array([0.0], dtype=np.float64),
                generic_pv_system.PvSeriesColumn.SOLAR_POWER_ON_MODULES_RATIO.value: np.array([0.0], dtype=np.float64),
            }
        ),
    ],
)
def test_write_pv_series_refuses_non_numeric_or_wrong_schema_frames(
    tmp_path: pathlib.Path, bad_frame: pd.DataFrame
) -> None:
    """Object, bool, datetime64, missing or reordered columns are refused before creating the file."""
    target = tmp_path / "refused.cache"
    with pytest.raises(ValueError):
        write_pv_series(bad_frame, str(target))
    assert not target.exists()


@pytest.mark.base
def test_read_pv_series_fails_loud_with_path_on_corrupt_or_csv_files(tmp_path: pathlib.Path) -> None:
    """CSV text, empty bytes, an .npz archive and wrong columns all fail with ValueError naming the path."""
    csv_path = tmp_path / "retired.cache"
    AwkwardPvFrame.build().to_csv(csv_path, sep=",", decimal=".", index=False)
    with pytest.raises(ValueError, match=csv_path.name):
        read_pv_series(str(csv_path))

    empty_path = tmp_path / "empty.cache"
    empty_path.write_bytes(b"")
    with pytest.raises(ValueError, match=empty_path.name):
        read_pv_series(str(empty_path))

    npz_path = tmp_path / "archive.cache"
    with open(npz_path, "wb") as handle:
        np.savez(handle, a=np.array([1.0]))
    with pytest.raises(ValueError, match=npz_path.name):
        read_pv_series(str(npz_path))

    wrong_cols_path = tmp_path / "wrong_cols.cache"
    with open(wrong_cols_path, "wb") as handle:
        np.save(handle, np.zeros(2, dtype=[("a", np.float64)]))
    with pytest.raises(ValueError, match=wrong_cols_path.name):
        read_pv_series(str(wrong_cols_path))


@pytest.mark.base
def test_the_binary_cache_entry_keeps_column_names_order_and_dtypes(tmp_path: pathlib.Path) -> None:
    """A frame with float32, int64 and float64 columns reads back with every dtype in its place."""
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
def test_a_csv_entry_from_an_older_producer_fingerprint_is_not_found_under_the_new_key(
    tmp_path: pathlib.Path,
) -> None:
    """Because the binary codec lives in ``calculation.py``, an older CSV entry's fingerprint misses cleanly."""
    harness = OneDayPv(tmp_path)
    pv_system = harness.component()
    inputs = pv_system.build_calculation_inputs()
    client = CacheClient.from_environment()
    new_key = CacheKey.for_producer(generic_pv_system.ARTIFACT_KIND, pv_calculation, inputs)
    assert generic_pv_system.ARTIFACT_KIND == "pv_series"
    # A retired CSV entry filed before the codec entered calculation.py had a different code_fingerprint.
    old_key = CacheKey(
        artifact_kind=new_key.artifact_kind,
        code_fingerprint="0" * 64,
        third_party_fingerprint=new_key.third_party_fingerprint,
        dto_json=new_key.dto_json,
    )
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
    """Every result column of one PV twin's one-day run is identical when the PV cache is warm."""
    work = tmp_path / "twin"
    work.mkdir()
    cache_directory = work / "cache"
    cache_directory.mkdir()
    monkeypatch.setenv(CacheSettings.Variables.DIRECTORIES, str(cache_directory))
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

    assert_frames_are_bit_identical(results["cold"], results["cached"])
    entries = list(cache_directory.glob(f"{generic_pv_system.ARTIFACT_KIND}_*.cache"))
    assert len(entries) == 1, "both runs must file the PV series under the same key"
