"""Four-week DHW time-resolution agreement for ``household_heatpump_solar_thermal_building_sizer``."""

import pytest

from tests.test_dhw_chain_time_resolution import ResolutionRuns, check_hot_water_heat_agrees_across_resolutions

TWIN = "household_heatpump_solar_thermal_building_sizer"


@pytest.mark.extendedbase2
@pytest.mark.parametrize("seconds_per_timestep", ResolutionRuns.COMPARED_SECONDS)
def test_the_hot_water_heat_agrees_across_resolutions(
    seconds_per_timestep: int, tmp_path_factory: pytest.TempPathFactory, request: pytest.FixtureRequest
) -> None:
    """The heat-pump + solar-thermal twin's tap heat, net generator heat and backup energy at 900 s and 3600 s match its 60 s reference."""
    check_hot_water_heat_agrees_across_resolutions(TWIN, seconds_per_timestep, tmp_path_factory, request)
