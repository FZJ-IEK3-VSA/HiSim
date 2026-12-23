"""Tests for scripts/compare_lpg_profiles.py: what counts as a difference between two runs of one LoadProfileGenerator request."""

import copy
import json
import pathlib
from typing import Any, Dict

import pytest

from scripts.compare_lpg_profiles import ProfileComparison, main

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"

pytestmark = pytest.mark.base


class Profiles:
    """A small minute profile as a cache entry holds it."""

    @staticmethod
    def one() -> Dict[str, Any]:
        """Return the fields of a profile of two minutes with one flexibility event."""
        series = ("persons_at_high_activity", "persons_at_low_activity", "electricity_per_minute_in_kwh", "electricity_without_flexible_appliances_per_minute_in_kwh",
                  "warm_water_per_minute_in_liter", "inner_device_heat_gains_per_minute_in_kwh")
        device = {"Name": "Dryer", "DeviceInstanceGuid": {"StrVal": "a"}, "Loads": [{"Name": "Electricity", "Guid": {"StrVal": "b"}}]}
        return {
            "start_time": "2021-01-01T00:00:00", **{name: [1.0, 2.0] for name in series},
            "flexibility": [{"Device": device, "TotalDuration": 90}],
            "car_states": {}, "car_locations": {"Values": ["Home", None]}, "driving_distances": {},
        }


def test_guids_the_lpg_draws_anew_are_no_difference_and_everything_else_is() -> None:
    """Catches the exception widened to an event's times or loads, or a guid elsewhere passed over."""
    first, second = Profiles.one(), Profiles.one()
    second["flexibility"][0]["Device"]["DeviceInstanceGuid"]["StrVal"] = "x"
    second["flexibility"][0]["Device"]["Loads"][0]["Guid"]["StrVal"] = "y"
    assert not ProfileComparison.differences(first, second)

    second["flexibility"][0]["TotalDuration"] = 91
    second["flexibility"][0]["Device"]["Name"] = "Washer"
    second["warm_water_per_minute_in_liter"] = [1.5, 2]
    second["car_locations"]["Values"].append("Home")
    second["car_locations"]["Guid"] = {"StrVal": "z"}
    assert ProfileComparison.differences(first, second) == [
        "warm_water_per_minute_in_liter[]", "warm_water_per_minute_in_liter[] (type)",
        "flexibility[].Device.Name", "flexibility[].TotalDuration",
        "car_locations.Guid (only in one)", "car_locations.Values (length 2 and 3)",
    ]


def test_an_int_beside_an_equal_float_differs_at_every_depth() -> None:
    """Catches a type difference passed over because Python takes the lists or objects around it for equal."""
    first, second = Profiles.one(), Profiles.one()
    second["flexibility"][0]["TotalDuration"] = 90.0
    second["car_locations"]["Values"] = [["Home", 1]]
    first["car_locations"]["Values"] = [["Home", True]]
    assert first == second
    assert ProfileComparison.differences(first, second) == ["flexibility[].TotalDuration (type)", "car_locations.Values[][] (type)"]


def test_the_command_tells_equal_from_different_by_its_exit_code(tmp_path: pathlib.Path, capsys: pytest.CaptureFixture) -> None:
    """Catches a comparison that prints a difference and still reports success."""
    first, second = tmp_path / "first.cache", tmp_path / "second.cache"
    profile = Profiles.one()
    first.write_text(json.dumps(profile), encoding="utf-8")
    second.write_text(json.dumps(profile), encoding="utf-8")
    assert main([str(first), str(second)]) == 0

    changed = copy.deepcopy(profile)
    changed["start_time"] = "2022-01-01T00:00:00"
    second.write_text(json.dumps(changed), encoding="utf-8")
    assert main([str(first), str(second)]) == 1
    assert "differs: start_time" in capsys.readouterr().out
