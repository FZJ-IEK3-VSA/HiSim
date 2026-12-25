"""Space-heating buffer per-step checks for the heat-pump + EV twins."""

import pytest

from tests.space_heating_buffer_twins_helper import BufferTwins, check_file


@pytest.mark.extendedbase2
@pytest.mark.parametrize("name", BufferTwins.SPLIT_FILES["heatpump_car"])
def test_the_heatpump_car_twins_close_their_buffer_and_agree_on_both_circuits(
    name: str, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """Every heat-pump + EV twin at 900 s: closure, the generator's circuit and the distribution's circuit."""
    check_file(name, tmp_path_factory)
