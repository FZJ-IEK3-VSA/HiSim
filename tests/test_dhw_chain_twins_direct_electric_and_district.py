"""DHW tank per-step closure and circuit agreement for the district-heating and direct-electric twins."""

import pytest

from tests.dhw_chain_twins_helper import DhwTwins, check_file


@pytest.mark.extendedbase2
@pytest.mark.parametrize("name", DhwTwins.SPLIT_FILES["direct_electric_and_district"])
def test_the_district_and_electric_twins_close_their_tank_and_agree_on_every_circuit(
    name: str, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """District-heating and direct-electric twins at 900 s: closure, circuit agreement and iteration histogram."""
    check_file(name, tmp_path_factory)
