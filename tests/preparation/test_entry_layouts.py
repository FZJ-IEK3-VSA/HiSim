"""Tests for the layout of the CSV cache entries of the weather, the solar gains and the car's driving.

Their readers and writers do not stand in the modules whose code is part of the key, so an entry written by an older
HiSim is read by a newer one and the other way round. The files here are written out as text: a reader and a writer
that changed together would still agree with each other.
"""

import pathlib
from types import SimpleNamespace
from typing import Any, ClassVar, List, Tuple

import pytest

from hisim.components.building.preparation import SolarGainsStep
from hisim.components.generic_car.driving import CarDrivingStep
from hisim.components.weather.calculation import WeatherDataSourceEnum
from hisim.components.weather.preparation import WeatherSeriesStep

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"

pytestmark = pytest.mark.base


class StoredEntries:
    """Entries of two timesteps, as the caches in use hold them. 0.30000000000000004 needs all its digits to be read back."""

    SOLAR_GAINS: ClassVar[str] = "solar_gain_through_windows,solar_gain_through_opaque_elements\n0.0,0.5\n0.30000000000000004,120.25\n"
    CAR_DRIVING: ClassVar[str] = "car_location,meters_driven\n1,0.0\n0,0.30000000000000004\n"
    WEATHER: ClassVar[str] = (
        "standard_time,DNI,DHI,GHI,t_out,altitude,azimuth,apparent_zenith,Wspd,Pressure,DNIextra,t_out_daily_average,"
        "t_out_previous_three_days_average,relative_humidity_in_percent\n"
        "2021-01-01 00:00:00,1.0,2.0,3.0,0.30000000000000004,5.0,6.0,7.0,8.0,9.0,10.0,11.0,12.0,13.0\n"
        "2021-01-01 00:15:00,1.5,2.5,3.5,-4.5,5.5,6.5,7.5,8.5,9.5,10.5,11.5,12.5,13.5\n"
    )


@pytest.mark.parametrize(
    ("step", "stored", "expected"),
    [
        (
            SolarGainsStep,
            StoredEntries.SOLAR_GAINS,
            [("solar_gain_through_windows_in_watt", [0.0, 0.1 + 0.2]), ("solar_gain_through_opaque_elements_in_watt", [0.5, 120.25])],
        ),
        (CarDrivingStep, StoredEntries.CAR_DRIVING, [("location_code", [1, 0]), ("driven_distance_in_meter", [0.0, 0.1 + 0.2])]),
        (
            WeatherSeriesStep,
            StoredEntries.WEATHER,
            [
                ("direct_normal_irradiance_in_watt_per_square_meter", [1.0, 1.5]),
                ("diffuse_horizontal_irradiance_in_watt_per_square_meter", [2.0, 2.5]),
                ("temperature_outside_in_celsius", [0.1 + 0.2, -4.5]),
                ("relative_humidity_in_percent", [13.0, 13.5]),
            ],
        ),
    ],
    ids=["solar gains", "car driving", "weather"],
)
def test_a_stored_entry_is_read_and_written_again_byte_for_byte(
    tmp_path: pathlib.Path, step: Any, stored: str, expected: List[Tuple[str, List[float]]]
) -> None:
    """Catches a layout that changed although the key did not: old entries would be misread, or refused in the middle of a run."""
    entry, again = tmp_path / "stored.cache", tmp_path / "again.cache"
    entry.write_text(stored, encoding="utf-8")
    request = SimpleNamespace(timesteps=2, source_path="aachen.dat", data_source=next(iter(WeatherDataSourceEnum)))

    series = step.read_entry(str(entry), request)
    step.write_entry(str(again), series)

    for name, values in expected:
        assert getattr(series, name).tolist() == values, name
    assert again.read_text(encoding="utf-8") == stored
