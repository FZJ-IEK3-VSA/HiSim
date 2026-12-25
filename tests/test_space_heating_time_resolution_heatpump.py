"""Live space-heating week-convergence checks for ``household_heatpump_building_sizer``."""

from pathlib import Path

import pytest

from tests.space_heating_time_resolution_helper import (
    SpaceHeatingWeekRuns,
    check_iterated_week,
    check_start_of_step_week,
)

TWIN = "household_heatpump_building_sizer"


@pytest.mark.system_setups
@pytest.mark.parametrize("seconds_per_timestep, week", SpaceHeatingWeekRuns.iterated_parameters())
def test_the_iterated_buffer_finishes_a_week_at_300_and_600_s_within_50_passes_per_step(
    seconds_per_timestep: int, week: str, tmp_path: Path
) -> None:
    """January and July weeks of the heat-pump twin at 300 s and 600 s finish within 50 passes per step."""
    check_iterated_week(TWIN, seconds_per_timestep, week, tmp_path)


@pytest.mark.system_setups
@pytest.mark.parametrize("seconds_per_timestep", SpaceHeatingWeekRuns.START_OF_STEP_SECONDS)
def test_the_start_of_step_buffer_finishes_a_january_week_at_900_to_3600_s(
    seconds_per_timestep: int, tmp_path: Path
) -> None:
    """January week of the heat-pump twin at 900 s, 1800 s, and 3600 s finishes without aborting."""
    check_start_of_step_week(TWIN, seconds_per_timestep, tmp_path)
