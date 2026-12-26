"""Space-heating buffer per-step checks for the heat-pump + solar-thermal twins."""

import pytest

from tests.space_heating_buffer_twins_helper import BufferTwins, check_file


@pytest.mark.extendedbase2
@pytest.mark.parametrize("name", BufferTwins.SPLIT_FILES["heatpump_solar_thermal"])
def test_the_heatpump_solar_thermal_twins_close_their_buffer_and_agree_on_both_circuits(
    name: str, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """Every heat-pump + solar-thermal twin at 900 s: closure and both circuits."""
    check_file(name, tmp_path_factory)


@pytest.mark.extendedbase2
def test_at_60_s_the_heatpump_solar_thermal_twin_closes_its_iterated_buffer_and_agrees_on_both_circuits(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    """The heat-pump + solar-thermal twin at 60 s, where the buffer is an iterated mixed node."""
    check_file(
        "household_heatpump_solar_thermal_building_sizer.composed",
        tmp_path_factory,
        BufferTwins.ITERATED_SECONDS_PER_TIMESTEP,
    )
