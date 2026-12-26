"""Heat-pump flow-booking runs for the heat-pump + solar-thermal twins."""

from pathlib import Path

import pytest

from tests.test_heat_pump_flow_booking import HeatPumpTwins, run_and_check_every_step


@pytest.mark.extendedbase2
@pytest.mark.parametrize("file_name", HeatPumpTwins.SPLIT_FILES["solar_thermal"])
def test_solar_thermal_heat_pump_twins_book_flow_heat_at_900_s(file_name: str, tmp_path: Path) -> None:
    """Winter day at 900 s: flow heat equals booked heat on every step, both circuits."""
    run_and_check_every_step(file_name, tmp_path, 900)


@pytest.mark.extendedbase2
@pytest.mark.parametrize("file_name", HeatPumpTwins.SPLIT_FILES["solar_thermal"])
def test_solar_thermal_heat_pump_twins_book_flow_heat_at_60_s(file_name: str, tmp_path: Path) -> None:
    """Winter day at 60 s: flow heat equals booked heat on every step, both circuits."""
    run_and_check_every_step(file_name, tmp_path, 60)
