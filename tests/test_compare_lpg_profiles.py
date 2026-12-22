"""Tests for scripts/compare_lpg_profiles.py: what counts as a difference between two runs of one LoadProfileGenerator request."""

import dataclasses
import json
import pathlib

import pytest

from hisim.lpg.household_result import LpgCarRecord, LpgFlexibilityEvent, LpgHouseholdResult
from scripts.compare_lpg_profiles import ProfileComparison, main

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"

pytestmark = pytest.mark.base


class Profiles:
    """A small household result as a cache entry holds it."""

    @staticmethod
    def one() -> LpgHouseholdResult:
        """Return a result of two minutes with one car and one flexibility event."""
        return LpgHouseholdResult(
            start_time="2021-01-01T00:00:00",
            persons_at_high_activity=[1.0, 2.0],
            persons_at_low_activity=[1.0, 2.0],
            electricity_per_minute_in_kwh=[1.0, 2.0],
            electricity_without_flexible_appliances_per_minute_in_kwh=[1.0, 2.0],
            warm_water_per_minute_in_liter=[1.0, 2.0],
            inner_device_heat_gains_per_minute_in_kwh=[1.0, 2.0],
            cars=[LpgCarRecord("Car 1", "CHR01", [1, 0], [0.0, 500.0])],
            flexibility_events=[LpgFlexibilityEvent("Dryer", "Dryers", 10, 1450, 1, [60.0], [6.0], [0.0])],
        )


def test_every_difference_is_named_by_its_place() -> None:
    """Catches a difference inside a car's or an event's record passed over, or two equal results called different."""
    first = Profiles.one()
    assert not ProfileComparison.differences(first, Profiles.one())

    second = dataclasses.replace(
        first,
        warm_water_per_minute_in_liter=[1.5, 2],
        cars=[dataclasses.replace(first.cars[0], car_name="Car 2", location_code_per_minute=[1, 0, 1])],
        flexibility_events=[dataclasses.replace(first.flexibility_events[0], duration_in_minutes=2), first.flexibility_events[0]],
    )
    assert ProfileComparison.differences(first, second) == [
        "warm_water_per_minute_in_liter[]", "warm_water_per_minute_in_liter[] (type)",
        "cars[].car_name", "cars[].location_code_per_minute (length 2 and 3)",
        "flexibility_events (length 1 and 2)", "flexibility_events[].duration_in_minutes",
    ]


def test_an_int_beside_an_equal_float_differs_at_every_depth() -> None:
    """Catches a type difference passed over because Python takes the lists or records around it for equal."""
    first = Profiles.one()
    second = dataclasses.replace(
        first,
        cars=[dataclasses.replace(first.cars[0], driven_distance_per_minute_in_meter=[0.0, 500])],
        flexibility_events=[dataclasses.replace(first.flexibility_events[0], warm_water_per_minute_in_liter=[0])],
    )
    assert first == second
    assert ProfileComparison.differences(first, second) == [
        "cars[].driven_distance_per_minute_in_meter[] (type)", "flexibility_events[].warm_water_per_minute_in_liter[] (type)",
    ]


def test_the_command_tells_equal_from_different_by_its_exit_code(tmp_path: pathlib.Path, capsys: pytest.CaptureFixture) -> None:
    """Catches a comparison that prints a difference and still reports success."""
    first, second = tmp_path / "first.cache", tmp_path / "second.cache"
    profile = Profiles.one()
    first.write_text(json.dumps(profile, default=vars), encoding="utf-8")
    second.write_text(json.dumps(profile, default=vars), encoding="utf-8")
    assert main([str(first), str(second)]) == 0

    changed = dataclasses.replace(profile, start_time="2022-01-01T00:00:00")
    second.write_text(json.dumps(changed, default=vars), encoding="utf-8")
    assert main([str(first), str(second)]) == 1
    assert "differs: start_time" in capsys.readouterr().out
