"""Cold-versus-cached verification protocol across every disk-cached prepared series kind.

Every disk-cached series in HiSim runs through :class:`hisim.preparation.disk_cache.PreparedDiskCache`.
This suite enforces the cold-versus-cached protocol across all five disk-cached
:class:`hisim.preparation.step.PreparedKind` values (``LPG_HOUSEHOLD_RESULT``, ``WEATHER_SERIES``,
``PV_POWER_RATIO_SERIES``, ``BUILDING_SOLAR_GAIN_SERIES``, and ``CAR_DRIVING_SERIES``) and verifies
that the sixth legacy caching component (:class:`~hisim.components.solar_thermal_system.SolarThermalSystemConfig`)
no longer caches:

1. Run 1 (cold) computes into an empty cache directory, writes one validated ``.cache`` + ``.meta`` pair
   whose metadata equals the producer key material, and leaves every configuration unmutated.
2. Run 2 (warm) reads from disk without calling the underlying producer and reproduces Run 1 bit for bit
   (raw IEEE 754 float64 / integer bit patterns, dtypes, read-only flags, and time-index metadata).
3. Awkward float64 values (signed zero, denormals, extreme magnitudes, decimal rounding boundaries)
   survive every disk-cache codec unchanged.
4. Tampered companion metadata is rejected and recomputed for every disk-cached kind.
5. Component outputs published during ``i_simulate`` agree bit for bit between cold and warm runs.
"""

from __future__ import annotations

import copy
import dataclasses
import datetime
import math
import pathlib
import struct
from typing import Any, Callable, ClassVar, Dict, Iterator, List, Sequence, Tuple

import numpy as np
import pandas as pd
import pytest
from pylpg.lpgdata import Households

from hisim import component as cp, loadtypes as lt
from hisim.caching import CacheEntryMetadata
from hisim.components.building import Building, BuildingConfig, solar_gains
from hisim.components.building.preparation import SolarGainSeries, SolarGainsStep
from hisim.components.generic_car import CarDriving, CarDrivingConfig, profile as car_profile
from hisim.components.generic_car.driving import CarDrivingSeries, CarDrivingStep
from hisim.components.generic_car.profile import CarProfileInputs
from hisim.components.generic_pv_system import PvSeriesColumn, PVSystem, PVSystemConfig, calculation as pv_calculation
from hisim.components.generic_pv_system.preparation import PvPowerRatioSeries, PvSeriesStep
from hisim.components.lpg_household import LpgDataAcquisitionMode, LpgHousehold, LpgHouseholdConfig
from hisim.components.solar_thermal_system import SolarThermalSystemConfig
from hisim.components.weather import Weather, WeatherConfig, calculation as weather_calculation
from hisim.components.weather.calculation import WeatherDataSourceEnum, WeatherSeriesInputs
from hisim.components.weather.preparation import WeatherSeriesStep, WeatherYearSeries
from hisim.loadtypes import LpgSourceKind
from hisim.lpg.calcspec import LpgCalcSpec
from hisim.lpg.household_result import LpgCarRecord, LpgFlexibilityEvent, LpgHouseholdResult
from hisim.lpg.result_files import LpgResultFiles, LpgResultReader
from hisim.lpg.run_series import HouseholdRunSeries
from hisim.lpg.sources import LocalPylpgSource
from hisim.lpg.store import LpgProfileStore
from hisim.preparation.disk_cache import PreparedDiskCache
from hisim.preparation.phase import PreparationPhase
from hisim.preparation.step import PreparationStep, PreparedKind, PreparedResult
from hisim.preparation.store import PreparedSeriesStore
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft
from tests.lpg.test_calcspec import chr01_calcspec

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"

pytestmark = pytest.mark.base


class AwkwardFloat64:
    """Float64 edge values that naive decimal serialization or parsing can alter."""

    #: Values spanning signed zero, subnormals, extreme magnitudes, and binary/decimal rounding boundaries.
    VALUES: ClassVar[np.ndarray] = np.array(
        [
            0.0,
            -0.0,
            0.1 + 0.2,
            1.0 / 3.0,
            np.nextafter(0.0, 1.0),
            -np.nextafter(0.0, 1.0),
            1e308,
            -1e308,
            1e-308,
            -1e-308,
            5e-324,
            np.pi,
            498.00000000000006,
        ],
        dtype=np.float64,
    )


class ProtocolFixtures:
    """Deterministic inputs and stand-ins for running the cold-versus-cached protocol quickly in ``base``."""

    #: The kinds of prepared series that lie in the disk cache.
    DISK_CACHED_KINDS: ClassVar[Tuple[PreparedKind, ...]] = (
        PreparedKind.LPG_HOUSEHOLD_RESULT,
        PreparedKind.WEATHER_SERIES,
        PreparedKind.PV_POWER_RATIO_SERIES,
        PreparedKind.BUILDING_SOLAR_GAIN_SERIES,
        PreparedKind.CAR_DRIVING_SERIES,
    )
    #: Car name used across the car driving and LPG household fixtures.
    CAR_NAME: ClassVar[str] = "Car 1, 22kW Charging Power, avg. Speed 30 km/h"
    #: Two days of minute resolution, covering a one-day run from 1 January 2021 on standard time.
    MINUTES: ClassVar[int] = 2 * 24 * 60

    @staticmethod
    def one_day_parameters(cache_directory: pathlib.Path, *, seconds_per_timestep: int = 3600) -> SimulationParameters:
        """Return one-day simulation parameters pointing at ``cache_directory`` with local LPG selected."""
        parameters = SimulationParameters(
            start_date=datetime.datetime(2021, 1, 1, 0, 0, 0),
            end_date=datetime.datetime(2021, 1, 2, 0, 0, 0),
            seconds_per_timestep=seconds_per_timestep,
            result_directory=str(cache_directory.parent / "results"),
            post_processing_options=[],
            cache_directories=[str(cache_directory)],
            lpg_source=LpgSourceKind.LOCAL_PYLPG,
        )
        return parameters

    @staticmethod
    def synthetic_day_weather(hours: int = 24) -> WeatherYearSeries:
        """Return a synthetic hourly weather year with smooth non-zero daytime irradiance."""
        rising = {
            "direct_normal_irradiance_extra_in_watt_per_square_meter": (1360.0, 1360.0),
            "direct_normal_irradiance_in_watt_per_square_meter": (0.0, 750.0),
            "diffuse_horizontal_irradiance_in_watt_per_square_meter": (0.0, 180.0),
            "global_horizontal_irradiance_in_watt_per_square_meter": (0.0, 860.0),
            "azimuth_in_degrees": (90.0, 270.0),
            "apparent_zenith_in_degrees": (30.0, 80.0),
            "temperature_outside_in_celsius": (2.0, 18.0),
            "wind_speed_in_meter_per_second": (1.5, 4.5),
            "pressure_in_hectopascal": (1013.25, 1013.25),
            "relative_humidity_in_percent": (50.0, 80.0),
        }
        arrays: Dict[str, np.ndarray] = {}
        for name in WeatherYearSeries.COLUMN_PER_SERIES:
            array = np.linspace(*rising.get(name, (0.0, 0.0)), hours, dtype=np.float64)
            array.setflags(write=False)
            arrays[name] = array
        return WeatherYearSeries(
            source="synthetic protocol weather",
            standard_time_labels=pd.date_range("2021-01-01", periods=hours, freq="h", name="standard_time"),
            **arrays,
        )

    @classmethod
    def synthetic_lpg_profile(cls) -> LpgHouseholdResult:
        """Return a two-day minute household profile with non-trivial floats, signed zero, a car, and a flexibility event."""
        locations = [1] * cls.MINUTES
        distances = [0.0] * cls.MINUTES
        for minute in range(8 * 60, 8 * 60 + 30):
            locations[minute] = 0
            distances[minute] = 498.00000000000006 + (minute % 7) * (1.0 / 3.0)
        for minute in range(8 * 60 + 30, 17 * 60):
            locations[minute] = 2

        electricity = [0.0014992736178730055 if minute % 2 == 0 else (0.1 + 0.2) * 1e-3 for minute in range(cls.MINUTES)]
        no_flex = [-0.0 if minute == 0 else value / 2.0 for minute, value in enumerate(electricity)]
        warm_water: List[float] = [0 if minute % 10 != 0 else 1.0 / 3.0 for minute in range(cls.MINUTES)]
        device_heat = [5e-324 if minute == 1 else (minute % 5) * 1e-4 for minute in range(cls.MINUTES)]
        return LpgHouseholdResult(
            start_time="2021-01-01T00:00:00",
            persons_at_high_activity=[2.0 if 6 * 60 <= minute < 22 * 60 else 0.0 for minute in range(cls.MINUTES)],
            persons_at_low_activity=[0.0 if 6 * 60 <= minute < 22 * 60 else 2.0 for minute in range(cls.MINUTES)],
            electricity_per_minute_in_kwh=electricity,
            electricity_without_flexible_appliances_per_minute_in_kwh=no_flex,
            warm_water_per_minute_in_liter=warm_water,
            inner_device_heat_gains_per_minute_in_kwh=device_heat,
            cars=[
                LpgCarRecord(
                    car_name=cls.CAR_NAME,
                    household_name="CHR01 Couple both at Work HH1",
                    location_code_per_minute=locations,
                    driven_distance_per_minute_in_meter=distances,
                )
            ],
            flexibility_events=[
                LpgFlexibilityEvent(
                    device_name="Dryer",
                    device_category_name="Dryers",
                    earliest_start_in_minutes_after_profile_start=60,
                    latest_start_in_minutes_after_profile_start=360,
                    duration_in_minutes=3,
                    electricity_per_minute_in_watt=[0.0, 20.8519255737705, -0.0],
                    inner_device_heat_gains_per_minute_in_watt=[0.0, 2.7566245608524604, 1.0 / 3.0],
                    warm_water_per_minute_in_liter=[0, 0.0, 0.0],
                )
            ],
        )

    @classmethod
    def install_lpg_stand_in(cls, monkeypatch: pytest.MonkeyPatch, profile: LpgHouseholdResult) -> List[int]:
        """Replace local pylpg execution with a deterministic stand-in returning ``profile`` and recording seeds."""
        computed_seeds: List[int] = []

        def fake_answer_of(source: LocalPylpgSource, calculation_index: int, calcspec: LpgCalcSpec, cache_directory: str) -> LpgResultFiles:
            del source, calculation_index, cache_directory
            computed_seeds.append(calcspec.random_seed)
            return LpgResultFiles(str(calcspec.random_seed), "", "", "", "", "")

        def fake_reader(reader_cls: Any, files: LpgResultFiles) -> LpgHouseholdResult:
            del reader_cls, files
            return profile

        monkeypatch.setattr(LocalPylpgSource, "answer_of", fake_answer_of)
        monkeypatch.setattr(LpgResultReader, "household_result", classmethod(fake_reader))
        return computed_seeds


def assert_arrays_bit_identical(cold: np.ndarray, warm: np.ndarray, label: str) -> None:
    """Assert two NumPy arrays have identical dtype, shape, read-only flag, and raw bit patterns."""
    assert warm.dtype == cold.dtype, f"{label}: dtype {warm.dtype} != {cold.dtype}"
    assert warm.shape == cold.shape, f"{label}: shape {warm.shape} != {cold.shape}"
    assert warm.flags.writeable == cold.flags.writeable, f"{label}: writeable flag differed"
    assert warm.tobytes() == cold.tobytes(), f"{label}: raw byte representation differed"
    if cold.dtype == np.dtype(np.float64):
        assert np.array_equal(cold.view(np.uint64), warm.view(np.uint64)), f"{label}: float64 bits differed"


def assert_python_number_sequence_bit_identical(cold: Sequence[float], warm: Sequence[float], label: str) -> None:
    """Assert two Python numeric sequences match element-for-element in type, value, sign of zero, and float64 bits."""
    assert len(warm) == len(cold), f"{label}: length {len(warm)} != {len(cold)}"
    for index, (cold_value, warm_value) in enumerate(zip(cold, warm, strict=True)):
        assert type(warm_value) is type(cold_value), f"{label}[{index}]: type {type(warm_value)} != {type(cold_value)}"
        if isinstance(cold_value, int):
            assert warm_value == cold_value, f"{label}[{index}]: int value differed"
        else:
            assert struct.pack("!d", warm_value) == struct.pack("!d", cold_value), f"{label}[{index}]: float64 bits differed"
            assert math.copysign(1.0, warm_value) == math.copysign(1.0, cold_value), f"{label}[{index}]: sign differed"


def assert_lpg_results_bit_identical(cold: LpgHouseholdResult, warm: LpgHouseholdResult) -> None:
    """Assert every scalar, minute series, car record, and flexibility event of two LPG results match bit for bit."""
    assert warm == cold
    assert warm.start_time == cold.start_time
    for field_name in (
        "persons_at_high_activity",
        "persons_at_low_activity",
        "electricity_per_minute_in_kwh",
        "electricity_without_flexible_appliances_per_minute_in_kwh",
        "warm_water_per_minute_in_liter",
        "inner_device_heat_gains_per_minute_in_kwh",
    ):
        assert_python_number_sequence_bit_identical(getattr(cold, field_name), getattr(warm, field_name), field_name)
    assert len(warm.cars) == len(cold.cars)
    for index, (cold_car, warm_car) in enumerate(zip(cold.cars, warm.cars, strict=True)):
        assert warm_car.car_name == cold_car.car_name
        assert warm_car.household_name == cold_car.household_name
        assert_python_number_sequence_bit_identical(cold_car.location_code_per_minute, warm_car.location_code_per_minute, f"cars[{index}].location")
        assert_python_number_sequence_bit_identical(
            cold_car.driven_distance_per_minute_in_meter, warm_car.driven_distance_per_minute_in_meter, f"cars[{index}].distance"
        )
    assert len(warm.flexibility_events) == len(cold.flexibility_events)
    for index, (cold_event, warm_event) in enumerate(zip(cold.flexibility_events, warm.flexibility_events, strict=True)):
        assert warm_event == cold_event
        for field_name in (
            "electricity_per_minute_in_watt",
            "inner_device_heat_gains_per_minute_in_watt",
            "warm_water_per_minute_in_liter",
        ):
            assert_python_number_sequence_bit_identical(
                getattr(cold_event, field_name), getattr(warm_event, field_name), f"flexibility_events[{index}].{field_name}"
            )


def assert_valid_cache_entry(cache_directory: pathlib.Path, kind: PreparedKind, expected_key_material: str) -> pathlib.Path:
    """Assert exactly one cache file exists for ``kind`` and its companion ``.meta`` file matches ``expected_key_material``."""
    entries = list(cache_directory.glob(f"{kind.value}_*.cache"))
    assert len(entries) == 1, f"expected 1 cache entry for {kind.name}, found {len(entries)}"
    entry_path = entries[0]
    assert CacheEntryMetadata.describes(str(entry_path)), f"metadata does not match filename for {entry_path}"
    recorded_material = pathlib.Path(CacheEntryMetadata.metadata_filepath(str(entry_path))).read_text(encoding="utf-8")
    assert recorded_material == expected_key_material
    return entry_path


def _fail_if_called(name: str) -> Callable[..., Any]:
    """Return a callable that fails the test if a warm run invokes the producer."""

    def _raise(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError(f"warm run called producer {name} instead of reading the disk cache")

    return _raise


def test_every_prepared_kind_and_solar_thermal_status_are_accounted_for() -> None:
    """Catches a new disk-cached kind added without protocol coverage, or solar thermal regaining a disk cache."""
    assert set(PreparedKind) == {*ProtocolFixtures.DISK_CACHED_KINDS, PreparedKind.HOUSEHOLD_RUN_SERIES}

    config_classes = {
        PreparedKind.LPG_HOUSEHOLD_RESULT: LpgHouseholdConfig,
        PreparedKind.WEATHER_SERIES: WeatherConfig,
        PreparedKind.PV_POWER_RATIO_SERIES: PVSystemConfig,
        PreparedKind.BUILDING_SOLAR_GAIN_SERIES: BuildingConfig,
        PreparedKind.CAR_DRIVING_SERIES: CarDrivingConfig,
    }
    for kind, config_class in config_classes.items():
        steps = [step for step in PreparationStep.steps_of(config_class) if step.kind is kind]
        assert len(steps) == 1, f"{config_class.__name__} must declare exactly one step for {kind.name}"
        assert steps[0].uses_disk_cache is True
        assert steps[0].read_entry is not None and steps[0].write_entry is not None

    in_memory_steps = [step for step in PreparationStep.steps_of(LpgHouseholdConfig) if step.kind is PreparedKind.HOUSEHOLD_RUN_SERIES]
    assert len(in_memory_steps) == 1 and in_memory_steps[0].uses_disk_cache is False
    assert not PreparationStep.steps_of(SolarThermalSystemConfig)


@pytest.mark.parametrize("kind", ProtocolFixtures.DISK_CACHED_KINDS, ids=lambda kind: kind.value)
def test_cold_and_cached_runs_agree_bit_for_bit_for_every_disk_cached_kind(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, kind: PreparedKind
) -> None:
    """Catches any precision drift, dtype change, config mutation, or missed cache hit between cold and warm runs."""
    cache_directory = tmp_path / "cache"
    cache_directory.mkdir()
    parameters = ProtocolFixtures.one_day_parameters(cache_directory)

    if kind is PreparedKind.WEATHER_SERIES:
        config = WeatherConfig.preset_aachen("Weather")
        snapshot = copy.deepcopy(config)
        [request] = WeatherSeriesStep.requests_of(config, parameters, {})
        expected_material = WeatherConfig.PREPARATION_STEPS[0].cache_key_of(request).material

        cold_store = PreparedSeriesStore()
        PreparationPhase.run([config], parameters, cold_store)
        assert config == snapshot
        assert_valid_cache_entry(cache_directory, kind, expected_material)

        monkeypatch.setattr(weather_calculation, "produce_weather_series", _fail_if_called("produce_weather_series"))
        warm_store = PreparedSeriesStore()
        PreparationPhase.run([config], parameters, warm_store)
        assert config == snapshot

        cold: WeatherYearSeries = cold_store.result_for("Weather", kind)
        warm: WeatherYearSeries = warm_store.result_for("Weather", kind)
        assert np.any(cold.global_horizontal_irradiance_in_watt_per_square_meter != 0.0)
        assert warm.standard_time_labels.equals(cold.standard_time_labels)
        assert warm.standard_time_labels.dtype == cold.standard_time_labels.dtype
        assert warm.standard_time_labels.name == cold.standard_time_labels.name
        for series_name in WeatherYearSeries.COLUMN_PER_SERIES:
            assert_arrays_bit_identical(getattr(cold, series_name), getattr(warm, series_name), series_name)
        return

    if kind is PreparedKind.PV_POWER_RATIO_SERIES:
        weather_config = WeatherConfig.preset_aachen("Weather")
        pv_config = PVSystemConfig.preset_rooftop("PVSystem")
        snapshots = (copy.deepcopy(weather_config), copy.deepcopy(pv_config))
        monkeypatch.setattr(WeatherSeriesStep, "series_of", lambda _request: ProtocolFixtures.synthetic_day_weather())

        cold_store = PreparedSeriesStore()
        PreparationPhase.run([weather_config, pv_config], parameters, cold_store)
        assert (weather_config, pv_config) == snapshots
        weather_upstream = {PreparedKind.WEATHER_SERIES: cold_store.prepared_results_for("Weather", PreparedKind.WEATHER_SERIES)}
        [pv_request] = PvSeriesStep.requests_of(pv_config, parameters, weather_upstream)
        assert_valid_cache_entry(cache_directory, kind, PVSystemConfig.PREPARATION_STEPS[0].cache_key_of(pv_request).material)

        monkeypatch.setattr(pv_calculation, "produce_pv_series", _fail_if_called("produce_pv_series"))
        warm_store = PreparedSeriesStore()
        PreparationPhase.run([weather_config, pv_config], parameters, warm_store)
        assert (weather_config, pv_config) == snapshots

        cold_pv: PvPowerRatioSeries = cold_store.result_for("PVSystem", kind)
        warm_pv: PvPowerRatioSeries = warm_store.result_for("PVSystem", kind)
        assert np.any(cold_pv.ac_power_ratio != 0.0)
        for field_name in ("ac_power_ratio", "dc_power_ratio", "solar_power_on_modules_ratio"):
            assert_arrays_bit_identical(getattr(cold_pv, field_name), getattr(warm_pv, field_name), field_name)
        return

    if kind is PreparedKind.BUILDING_SOLAR_GAIN_SERIES:
        weather_config = WeatherConfig.preset_aachen("Weather")
        building_config = BuildingConfig.preset_german_single_family_home("Building")
        snapshots_bldg = (copy.deepcopy(weather_config), copy.deepcopy(building_config))
        monkeypatch.setattr(WeatherSeriesStep, "series_of", lambda _request: ProtocolFixtures.synthetic_day_weather())

        cold_store = PreparedSeriesStore()
        PreparationPhase.run([weather_config, building_config], parameters, cold_store)
        assert (weather_config, building_config) == snapshots_bldg
        weather_upstream = {PreparedKind.WEATHER_SERIES: cold_store.prepared_results_for("Weather", PreparedKind.WEATHER_SERIES)}
        [gains_request] = SolarGainsStep.requests_of(building_config, parameters, weather_upstream)
        assert_valid_cache_entry(cache_directory, kind, BuildingConfig.PREPARATION_STEPS[0].cache_key_of(gains_request).material)

        monkeypatch.setattr(solar_gains, "produce_solar_gains", _fail_if_called("produce_solar_gains"))
        warm_store = PreparedSeriesStore()
        PreparationPhase.run([weather_config, building_config], parameters, warm_store)
        assert (weather_config, building_config) == snapshots_bldg

        cold_gains: SolarGainSeries = cold_store.result_for("Building", kind)
        warm_gains: SolarGainSeries = warm_store.result_for("Building", kind)
        assert np.any(cold_gains.solar_gain_through_windows_in_watt != 0.0)
        assert np.any(cold_gains.solar_gain_through_opaque_elements_in_watt != 0.0)
        for field_name in ("solar_gain_through_windows_in_watt", "solar_gain_through_opaque_elements_in_watt"):
            assert_arrays_bit_identical(getattr(cold_gains, field_name), getattr(warm_gains, field_name), field_name)
        return

    if kind is PreparedKind.CAR_DRIVING_SERIES:
        profile = ProtocolFixtures.synthetic_lpg_profile()
        ProtocolFixtures.install_lpg_stand_in(monkeypatch, profile)
        occupancy_config = LpgHouseholdConfig.for_household(
            "Occupancy", Households.CHR01_Couple_both_at_Work, data_acquisition_mode=LpgDataAcquisitionMode.USE_COMPUTED_PROFILE
        )
        car_config = CarDrivingConfig.for_car("CarDriving", ProtocolFixtures.CAR_NAME)
        snapshots_car = (copy.deepcopy(occupancy_config), copy.deepcopy(car_config))

        cold_store = PreparedSeriesStore()
        PreparationPhase.run([occupancy_config, car_config], parameters, cold_store)
        assert (occupancy_config, car_config) == snapshots_car
        lpg_upstream = {PreparedKind.LPG_HOUSEHOLD_RESULT: cold_store.prepared_results_for("Occupancy", PreparedKind.LPG_HOUSEHOLD_RESULT)}
        [car_request] = CarDrivingStep.requests_of(car_config, parameters, lpg_upstream)
        assert_valid_cache_entry(cache_directory, kind, CarDrivingConfig.PREPARATION_STEPS[0].cache_key_of(car_request).material)

        monkeypatch.setattr(car_profile, "produce_car_profile", _fail_if_called("produce_car_profile"))
        monkeypatch.setattr(LocalPylpgSource, "answer_of", _fail_if_called("LocalPylpgSource.answer_of"))
        warm_store = PreparedSeriesStore()
        PreparationPhase.run([occupancy_config, car_config], parameters, warm_store)
        assert (occupancy_config, car_config) == snapshots_car

        cold_car: CarDrivingSeries = cold_store.result_for("CarDriving", kind)
        warm_car: CarDrivingSeries = warm_store.result_for("CarDriving", kind)
        assert np.any(cold_car.driven_distance_in_meter != 0.0)
        assert_arrays_bit_identical(cold_car.location_code, warm_car.location_code, "location_code")
        assert_arrays_bit_identical(cold_car.driven_distance_in_meter, warm_car.driven_distance_in_meter, "driven_distance_in_meter")
        return

    assert kind is PreparedKind.LPG_HOUSEHOLD_RESULT
    profile = ProtocolFixtures.synthetic_lpg_profile()
    seeds = ProtocolFixtures.install_lpg_stand_in(monkeypatch, profile)
    occupancy_config = LpgHouseholdConfig.for_household(
        "Occupancy", Households.CHR01_Couple_both_at_Work, data_acquisition_mode=LpgDataAcquisitionMode.USE_COMPUTED_PROFILE
    )
    snapshot_lpg = copy.deepcopy(occupancy_config)
    [calcspec] = LpgCalcSpec.numbered(LpgHouseholdConfig.calcspecs_of_the_households(occupancy_config, parameters))

    cold_store = PreparedSeriesStore()
    PreparationPhase.run([occupancy_config], parameters, cold_store)
    assert occupancy_config == snapshot_lpg
    assert seeds == [1]
    assert_valid_cache_entry(cache_directory, kind, LpgProfileStore.key_of(calcspec).material)

    monkeypatch.setattr(LocalPylpgSource, "answer_of", _fail_if_called("LocalPylpgSource.answer_of"))
    warm_store = PreparedSeriesStore()
    PreparationPhase.run([occupancy_config], parameters, warm_store)
    assert occupancy_config == snapshot_lpg

    cold_lpg: LpgHouseholdResult = cold_store.result_for("Occupancy", kind)
    warm_lpg: LpgHouseholdResult = warm_store.result_for("Occupancy", kind)
    assert_lpg_results_bit_identical(cold_lpg, warm_lpg)

    cold_run_series: HouseholdRunSeries = cold_store.result_for("Occupancy", PreparedKind.HOUSEHOLD_RUN_SERIES)
    warm_run_series: HouseholdRunSeries = warm_store.result_for("Occupancy", PreparedKind.HOUSEHOLD_RUN_SERIES)
    for field_name in (
        "electricity_consumption_in_watt",
        "heating_by_devices_in_watt",
        "water_consumption_in_liter",
        "heating_by_residents_in_watt",
        "number_of_residents",
    ):
        assert_arrays_bit_identical(getattr(cold_run_series, field_name), getattr(warm_run_series, field_name), field_name)


@pytest.mark.parametrize("kind", ProtocolFixtures.DISK_CACHED_KINDS, ids=lambda kind: kind.value)
def test_awkward_float64_values_round_trip_bit_identically_through_every_codec(
    tmp_path: pathlib.Path, kind: PreparedKind
) -> None:
    """Catches any text or binary codec losing signed zero, subnormals, extreme magnitudes, or last-bit precision."""
    values = AwkwardFloat64.VALUES
    count = len(values)
    cache_path = str(tmp_path / f"{kind.value}.cache")

    if kind is PreparedKind.WEATHER_SERIES:
        series_in = WeatherYearSeries(
            source="awkward",
            standard_time_labels=pd.date_range("2021-01-01", periods=count, freq="h", name="standard_time"),
            **{name: np.roll(values, index) for index, name in enumerate(WeatherYearSeries.COLUMN_PER_SERIES)},
        )
        request = WeatherSeriesInputs(
            data_source=WeatherDataSourceEnum.DWD_TRY,
            source_content_hash="0" * 64,
            year=2021,
            seconds_per_timestep=3600,
            latitude_in_degrees=50.78,
            longitude_in_degrees=6.09,
            source_path="awkward",
        )
        WeatherSeriesStep.write_entry(cache_path, series_in)
        series_out = WeatherSeriesStep.read_entry(cache_path, request)
        assert series_out.standard_time_labels.equals(series_in.standard_time_labels)
        for name in WeatherYearSeries.COLUMN_PER_SERIES:
            expected_array = getattr(series_in, name).copy()
            expected_array.setflags(write=False)
            assert_arrays_bit_identical(expected_array, getattr(series_out, name), name)
        return

    if kind is PreparedKind.PV_POWER_RATIO_SERIES:
        ac = values.copy()
        dc = np.roll(values, 2)
        solar = np.roll(values, 4)
        for arr in (ac, dc, solar):
            arr.setflags(write=False)
        pv_in = PvPowerRatioSeries(ac_power_ratio=ac, dc_power_ratio=dc, solar_power_on_modules_ratio=solar)
        pv_request = dataclasses.replace(
            PvSeriesStep.requests_of(
                PVSystemConfig.preset_rooftop("PV"),
                SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600),
                {PreparedKind.WEATHER_SERIES: (PreparedResult(key="a" * 64, result=ProtocolFixtures.synthetic_day_weather()),)},
            )[0],
            number_of_timesteps=count,
        )
        PvSeriesStep.write_entry(cache_path, pv_in)
        pv_out = PvSeriesStep.read_entry(cache_path, pv_request)
        for field_name in ("ac_power_ratio", "dc_power_ratio", "solar_power_on_modules_ratio"):
            assert_arrays_bit_identical(getattr(pv_in, field_name), getattr(pv_out, field_name), field_name)
        return

    if kind is PreparedKind.BUILDING_SOLAR_GAIN_SERIES:
        windows = values.copy()
        opaque = np.roll(values, 3)
        windows.setflags(write=False)
        opaque.setflags(write=False)
        gains_in = SolarGainSeries(solar_gain_through_windows_in_watt=windows, solar_gain_through_opaque_elements_in_watt=opaque)
        gains_request = dataclasses.replace(
            SolarGainsStep.requests_of(
                BuildingConfig.preset_german_single_family_home("Building"),
                SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600),
                {PreparedKind.WEATHER_SERIES: (PreparedResult(key="a" * 64, result=ProtocolFixtures.synthetic_day_weather()),)},
            )[0],
            timesteps=count,
        )
        SolarGainsStep.write_entry(cache_path, gains_in)
        gains_out = SolarGainsStep.read_entry(cache_path, gains_request)
        assert_arrays_bit_identical(gains_in.solar_gain_through_windows_in_watt, gains_out.solar_gain_through_windows_in_watt, "windows")
        assert_arrays_bit_identical(gains_in.solar_gain_through_opaque_elements_in_watt, gains_out.solar_gain_through_opaque_elements_in_watt, "opaque")
        return

    if kind is PreparedKind.CAR_DRIVING_SERIES:
        locations = np.array([index % 3 for index in range(count)], dtype=int)
        distances = values.copy()
        locations.setflags(write=False)
        distances.setflags(write=False)
        car_in = CarDrivingSeries(location_code=locations, driven_distance_in_meter=distances)
        car_request = CarProfileInputs(
            lpg_result_key="a" * 64,
            car_name=ProtocolFixtures.CAR_NAME,
            profile_start="2021-01-01T00:00:00",
            seconds_per_timestep=3600,
            timesteps=count,
            window_start="2021-01-01T00:00:00",
            location_code_per_minute=[1] * (count * 60),
            driven_distance_per_minute_in_meter=[0.0] * (count * 60),
        )
        CarDrivingStep.write_entry(cache_path, car_in)
        car_out = CarDrivingStep.read_entry(cache_path, car_request)
        assert_arrays_bit_identical(car_in.location_code, car_out.location_code, "location_code")
        assert_arrays_bit_identical(car_in.driven_distance_in_meter, car_out.driven_distance_in_meter, "driven_distance_in_meter")
        return

    assert kind is PreparedKind.LPG_HOUSEHOLD_RESULT
    float_list = values.tolist()
    lpg_in = LpgHouseholdResult(
        start_time="2021-01-01T00:00:00",
        persons_at_high_activity=float_list,
        persons_at_low_activity=list(reversed(float_list)),
        electricity_per_minute_in_kwh=float_list,
        electricity_without_flexible_appliances_per_minute_in_kwh=list(reversed(float_list)),
        warm_water_per_minute_in_liter=[0, 1, *float_list[2:]],
        inner_device_heat_gains_per_minute_in_kwh=float_list,
        cars=[LpgCarRecord("Car 1", "CHR01", location_code_per_minute=[index % 3 for index in range(count)], driven_distance_per_minute_in_meter=float_list)],
        flexibility_events=[
            LpgFlexibilityEvent("Dryer", "Dryers", -5, 10, count, float_list, list(reversed(float_list)), [0, *float_list[1:]])
        ],
    )
    LpgProfileStore.write_entry(cache_path, lpg_in)
    lpg_out = LpgProfileStore.read_entry(cache_path)
    assert_lpg_results_bit_identical(lpg_in, lpg_out)


@pytest.mark.parametrize("kind", ProtocolFixtures.DISK_CACHED_KINDS, ids=lambda kind: kind.value)
def test_tampered_metadata_forces_recomputation_for_every_disk_cached_kind(
    tmp_path: pathlib.Path, kind: PreparedKind
) -> None:
    """Catches any disk-cached kind serving an entry whose companion ``.meta`` disagrees with its filename."""
    cache_directory = tmp_path / "cache"
    cache_directory.mkdir()
    parameters = ProtocolFixtures.one_day_parameters(cache_directory)
    producer_calls = 0
    request: Any

    if kind is PreparedKind.WEATHER_SERIES:
        base_step = WeatherConfig.PREPARATION_STEPS[0]
        [request] = WeatherSeriesStep.requests_of(WeatherConfig.preset_aachen("Weather"), parameters, {})

        def produce_weather(requests: Sequence[Any], _params: Any) -> Iterator[WeatherYearSeries]:
            nonlocal producer_calls
            for _req in requests:
                producer_calls += 1
                yield ProtocolFixtures.synthetic_day_weather()

        step = dataclasses.replace(base_step, produce_missing=produce_weather)
    elif kind is PreparedKind.PV_POWER_RATIO_SERIES:
        base_step = PVSystemConfig.PREPARATION_STEPS[0]
        upstream = {PreparedKind.WEATHER_SERIES: (PreparedResult(key="a" * 64, result=ProtocolFixtures.synthetic_day_weather()),)}
        [request] = PvSeriesStep.requests_of(PVSystemConfig.preset_rooftop("PV"), parameters, upstream)

        def produce_pv(requests: Sequence[Any], _params: Any) -> Iterator[PvPowerRatioSeries]:
            nonlocal producer_calls
            for req in requests:
                producer_calls += 1
                frame = pd.DataFrame({col.value: np.full(req.number_of_timesteps, 0.25) for col in PvSeriesColumn})
                yield PvPowerRatioSeries.of_frame(frame, req.number_of_timesteps, "test")

        step = dataclasses.replace(base_step, produce_missing=produce_pv)
    elif kind is PreparedKind.BUILDING_SOLAR_GAIN_SERIES:
        base_step = BuildingConfig.PREPARATION_STEPS[0]
        upstream = {PreparedKind.WEATHER_SERIES: (PreparedResult(key="a" * 64, result=ProtocolFixtures.synthetic_day_weather()),)}
        [request] = SolarGainsStep.requests_of(BuildingConfig.preset_german_single_family_home("Building"), parameters, upstream)

        def produce_gains(requests: Sequence[Any], _params: Any) -> Iterator[SolarGainSeries]:
            nonlocal producer_calls
            for req in requests:
                producer_calls += 1
                frame = pd.DataFrame(
                    {
                        solar_gains.SeriesColumn.THROUGH_WINDOWS.value: np.full(req.timesteps, 10.0),
                        solar_gains.SeriesColumn.THROUGH_OPAQUE_ELEMENTS.value: np.full(req.timesteps, 5.0),
                    }
                )
                yield SolarGainSeries.of_frame(frame, req.timesteps, "test")

        step = dataclasses.replace(base_step, produce_missing=produce_gains)
    elif kind is PreparedKind.CAR_DRIVING_SERIES:
        base_step = CarDrivingConfig.PREPARATION_STEPS[0]
        request = CarProfileInputs(
            lpg_result_key="b" * 64,
            car_name=ProtocolFixtures.CAR_NAME,
            profile_start="2021-01-01T00:00:00",
            seconds_per_timestep=3600,
            timesteps=24,
            window_start="2021-01-01T00:00:00",
            location_code_per_minute=[1] * ProtocolFixtures.MINUTES,
            driven_distance_per_minute_in_meter=[0.0] * ProtocolFixtures.MINUTES,
        )

        def produce_car(requests: Sequence[Any], _params: Any) -> Iterator[CarDrivingSeries]:
            nonlocal producer_calls
            for req in requests:
                producer_calls += 1
                frame = pd.DataFrame({CarProfileInputs.LOCATION_COLUMN: [1] * req.timesteps, CarProfileInputs.DISTANCE_COLUMN: [12.5] * req.timesteps})
                yield CarDrivingSeries.of_frame(frame, req.timesteps, "test")

        step = dataclasses.replace(base_step, produce_missing=produce_car)
    else:
        assert kind is PreparedKind.LPG_HOUSEHOLD_RESULT
        base_step = LpgHouseholdConfig.PREPARATION_STEPS[0]
        request = chr01_calcspec(1)
        profile = ProtocolFixtures.synthetic_lpg_profile()

        def produce_lpg(requests: Sequence[Any], _params: Any) -> Iterator[LpgHouseholdResult]:
            nonlocal producer_calls
            for _req in requests:
                producer_calls += 1
                yield profile

        step = dataclasses.replace(base_step, produce_missing=produce_lpg)

    PreparedDiskCache.resolve(step, [request], parameters)
    assert producer_calls == 1
    entry = PreparedDiskCache.lookup(step.cache_key_of(request), parameters.cache_locations())
    assert entry.exists

    pathlib.Path(CacheEntryMetadata.metadata_filepath(entry.path)).write_text("tampered key material", encoding="utf-8")
    PreparedDiskCache.resolve(step, [request], parameters)
    assert producer_calls == 2
    assert CacheEntryMetadata.describes(entry.path)


def test_component_outputs_are_bit_identical_between_cold_and_warm_cache(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches any discrepancy in component outputs published over ``i_simulate`` between cold and warm caches."""
    cache_directory = tmp_path / "cache"
    cache_directory.mkdir()
    parameters = ProtocolFixtures.one_day_parameters(cache_directory)
    profile = ProtocolFixtures.synthetic_lpg_profile()
    ProtocolFixtures.install_lpg_stand_in(monkeypatch, profile)

    weather_calls = 0

    def synthetic_weather(_request: WeatherSeriesInputs) -> WeatherYearSeries:
        nonlocal weather_calls
        weather_calls += 1
        return ProtocolFixtures.synthetic_day_weather()

    monkeypatch.setattr(WeatherSeriesStep, "series_of", synthetic_weather)

    def build_and_step() -> Dict[str, np.ndarray]:
        weather_config = WeatherConfig.preset_aachen("Weather")
        pv_config = dataclasses.replace(
            PVSystemConfig.preset_rooftop("PVSystem"),
            power_in_watt=8000.0,
            installation_location=lt.InstallationLocation.UNHEATED_SPACE,
        )
        building_config = dataclasses.replace(
            BuildingConfig.preset_german_single_family_home("Building"),
            heating_reference_temperature_in_celsius=-7.0,
            technical_room_location=lt.InstallationLocation.UNHEATED_SPACE,
        )
        occupancy_config = LpgHouseholdConfig.for_household(
            "Occupancy", Households.CHR01_Couple_both_at_Work, data_acquisition_mode=LpgDataAcquisitionMode.USE_COMPUTED_PROFILE
        )
        car_config = CarDrivingConfig.for_car("CarDriving", ProtocolFixtures.CAR_NAME)

        store = PreparedSeriesStore()
        PreparationPhase.run([weather_config, pv_config, building_config, occupancy_config, car_config], parameters, store)

        weather_comp = Weather(my_simulation_parameters=parameters, config=weather_config)
        pv_comp = PVSystem(my_simulation_parameters=parameters, config=pv_config)
        building_comp = Building(my_simulation_parameters=parameters, config=building_config)
        occupancy_comp = LpgHousehold(my_simulation_parameters=parameters, config=occupancy_config)
        car_comp = CarDriving(my_simulation_parameters=parameters, config=car_config)
        building_comp.connect_input(Building.TemperatureOutside, weather_comp.component_name, Weather.TemperatureOutside)
        building_comp.connect_input(Building.Altitude, weather_comp.component_name, Weather.Altitude)
        building_comp.connect_input(Building.Azimuth, weather_comp.component_name, Weather.Azimuth)
        building_comp.connect_input(Building.DirectNormalIrradiance, weather_comp.component_name, Weather.DirectNormalIrradiance)
        building_comp.connect_input(Building.DiffuseHorizontalIrradiance, weather_comp.component_name, Weather.DiffuseHorizontalIrradiance)
        building_comp.connect_input(Building.GlobalHorizontalIrradiance, weather_comp.component_name, Weather.GlobalHorizontalIrradiance)
        building_comp.connect_input(Building.DirectNormalIrradianceExtra, weather_comp.component_name, Weather.DirectNormalIrradianceExtra)
        building_comp.connect_input(Building.ApparentZenith, weather_comp.component_name, Weather.ApparentZenith)
        building_comp.connect_input(Building.HeatingByResidents, occupancy_comp.component_name, LpgHousehold.HeatingByResidents)
        building_comp.connect_input(Building.HeatingByDevices, occupancy_comp.component_name, LpgHousehold.HeatingByDevices)

        components: List[cp.Component] = [weather_comp, pv_comp, building_comp, occupancy_comp, car_comp]
        for component in components:
            component.set_prepared_series(store)
            component.i_prepare_simulation()

        fft.add_global_index_of_components(components)
        stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs(components))
        recorded: Dict[str, List[float]] = {
            f"{component.component_name}.{output.field_name}": []
            for component in components
            for output in component.outputs
        }
        for timestep in range(parameters.timesteps):
            for component in components:
                component.i_save_state()
                component.i_simulate(timestep, stsv, False)
            for component in components:
                for output in component.outputs:
                    recorded[f"{component.component_name}.{output.field_name}"].append(float(stsv.values[output.global_index]))
        return {name: np.array(values, dtype=np.float64) for name, values in recorded.items()}

    cold_outputs = build_and_step()
    assert weather_calls == 1
    assert np.any(cold_outputs[f"PVSystem.{PVSystem.ElectricityOutput}"] > 0.0)
    assert np.any(cold_outputs[f"Building.{Building.SolarGainThroughWindows}"] > 0.0)
    assert np.any(cold_outputs[f"CarDriving.{CarDriving.DrivenDistanceInMeter}"] > 0.0)
    assert np.any(cold_outputs[f"Occupancy.{LpgHousehold.ElectricalPowerConsumption}"] > 0.0)

    monkeypatch.setattr(WeatherSeriesStep, "series_of", _fail_if_called("WeatherSeriesStep.series_of"))
    monkeypatch.setattr(pv_calculation, "produce_pv_series", _fail_if_called("produce_pv_series"))
    monkeypatch.setattr(solar_gains, "produce_solar_gains", _fail_if_called("produce_solar_gains"))
    monkeypatch.setattr(car_profile, "produce_car_profile", _fail_if_called("produce_car_profile"))
    monkeypatch.setattr(LocalPylpgSource, "answer_of", _fail_if_called("LocalPylpgSource.answer_of"))
    warm_outputs = build_and_step()

    assert set(warm_outputs) == set(cold_outputs)
    for channel_name, cold_values in cold_outputs.items():
        assert_arrays_bit_identical(cold_values, warm_outputs[channel_name], channel_name)
