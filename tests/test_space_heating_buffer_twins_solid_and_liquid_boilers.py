"""Space-heating buffer per-step checks for the hydrogen, oil, pellet, and wood-chip boiler twins."""

import pytest

from tests.space_heating_buffer_twins_helper import BufferTwins, check_file


@pytest.mark.extendedbase2
@pytest.mark.parametrize("name", BufferTwins.SPLIT_FILES["solid_and_liquid_boilers"])
def test_the_boiler_twins_close_their_buffer_and_agree_on_both_circuits(
    name: str, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """Every hydrogen, oil, pellet, and wood-chip boiler twin at 900 s: closure and both circuits."""
    check_file(name, tmp_path_factory)


@pytest.mark.extendedbase2
def test_at_60_s_the_pellets_twin_closes_its_iterated_buffer_and_agrees_on_both_circuits(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    """The pellet-boiler twin at 60 s, where the buffer is an iterated mixed node."""
    check_file("household_pellets_building_sizer.composed", tmp_path_factory, BufferTwins.ITERATED_SECONDS_PER_TIMESTEP)
