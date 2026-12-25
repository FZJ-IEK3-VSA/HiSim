"""Space-heating buffer per-step checks for the gas-boiler twins."""

import pytest

from hisim.components.generic_boiler import GenericBoiler
from tests.space_heating_buffer_twins_helper import (
    BufferTwins,
    check_file,
    check_modulating_boiler_target_landing,
    check_threshold_part_load_ratios,
)


@pytest.mark.extendedbase2
@pytest.mark.parametrize("name", BufferTwins.SPLIT_FILES["gas"])
def test_the_gas_twins_close_their_buffer_and_agree_on_both_circuits(
    name: str, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """Every gas-boiler twin at 900 s: closure, the generator's circuit and the distribution's circuit."""
    check_file(name, tmp_path_factory)


@pytest.mark.extendedbase2
def test_at_60_s_the_gas_twin_closes_its_iterated_buffer_and_agrees_on_both_circuits(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    """The gas twin at 60 s, where the buffer is an iterated mixed node."""
    check_file("household_gas_building_sizer.composed", tmp_path_factory, BufferTwins.ITERATED_SECONDS_PER_TIMESTEP)


@pytest.mark.extendedbase2
def test_at_the_threshold_every_part_load_ratio_is_0_or_1_for_the_gas_twin(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    """At 600 s every part-load ratio of the gas twin is 0 or 1, and 1 while the boiler heats its buffer."""
    check_threshold_part_load_ratios(
        "household_gas_building_sizer.composed",
        f"heating-Boiler - {GenericBoiler.WaterOutputMassFlowSh}",
        tmp_path_factory,
    )


@pytest.mark.extendedbase2
@pytest.mark.parametrize("seconds_per_timestep", [900, 3600])
def test_a_modulating_boiler_lands_its_buffer_on_the_target_in_every_space_heating_step(
    seconds_per_timestep: int, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """Above the threshold the gas twin's buffer ends every space-heating step the boiler modulates at its target."""
    check_modulating_boiler_target_landing(seconds_per_timestep, tmp_path_factory)
