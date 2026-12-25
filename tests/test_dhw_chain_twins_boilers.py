"""DHW tank per-step closure and circuit agreement for the gas, hydrogen, oil, pellet, and wood-chip boiler twins."""

import pytest

from tests.dhw_chain_twins_helper import DhwTwins, check_file


@pytest.mark.extendedbase2
@pytest.mark.parametrize("name", DhwTwins.SPLIT_FILES["boilers"])
def test_the_boiler_twins_close_their_tank_and_agree_on_every_circuit(
    name: str, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """Boiler twins at 900 s: closure, circuit agreement and iteration histogram."""
    check_file(name, tmp_path_factory)
