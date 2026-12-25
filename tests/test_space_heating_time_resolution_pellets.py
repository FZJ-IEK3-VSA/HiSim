"""Live space-heating week-convergence checks for ``household_pellets_building_sizer``."""

from pathlib import Path

import pytest

from tests.space_heating_time_resolution_helper import SpaceHeatingWeekRuns, check_iterated_week

TWIN = "household_pellets_building_sizer"


@pytest.mark.system_setups
@pytest.mark.parametrize("seconds_per_timestep, week", SpaceHeatingWeekRuns.iterated_parameters())
def test_the_iterated_buffer_finishes_a_week_at_300_and_600_s_within_50_passes_per_step(
    seconds_per_timestep: int, week: str, tmp_path: Path
) -> None:
    """January and July weeks of the pellet-boiler twin at 300 s and 600 s finish within 50 passes per step."""
    check_iterated_week(TWIN, seconds_per_timestep, week, tmp_path)
