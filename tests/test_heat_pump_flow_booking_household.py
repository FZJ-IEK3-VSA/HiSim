"""Heat-pump flow-booking runs for the plain household heat-pump twins and the frosty-day check."""

from pathlib import Path

import pytest

from tests.test_heat_pump_flow_booking import HeatPumpTwins, check_frosty_day, run_and_check_every_step


@pytest.mark.extendedbase2
@pytest.mark.parametrize("file_name", HeatPumpTwins.SPLIT_FILES["household"])
def test_household_heat_pump_twins_book_flow_heat_at_900_s(file_name: str, tmp_path: Path) -> None:
    """Winter day at 900 s: flow heat equals booked heat on every step, both circuits."""
    run_and_check_every_step(file_name, tmp_path, 900)


@pytest.mark.extendedbase2
@pytest.mark.parametrize("file_name", HeatPumpTwins.SPLIT_FILES["household"])
def test_household_heat_pump_twins_book_flow_heat_at_60_s(file_name: str, tmp_path: Path) -> None:
    """Winter day at 60 s: flow heat equals booked heat on every step, both circuits."""
    run_and_check_every_step(file_name, tmp_path, 60)


@pytest.mark.extendedbase2
@pytest.mark.parametrize("seconds_per_timestep", [60, 900])
def test_a_frosty_day_books_every_defrost_where_its_heat_leaves(seconds_per_timestep: int, tmp_path: Path) -> None:
    """The household twin on a frosty day: defrost booking holds, including in hot-water steps."""
    check_frosty_day(seconds_per_timestep, tmp_path)
