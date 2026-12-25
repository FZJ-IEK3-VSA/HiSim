"""Space-heating buffer per-step checks for the heat-pump twins without solar thermal or EV."""

import pytest

from hisim.components.more_advanced_heat_pump.heat_pump import MoreAdvancedHeatPumpHPLib
from tests.space_heating_buffer_twins_helper import (
    BufferTwins,
    check_file,
    check_threshold_part_load_ratios,
)


@pytest.mark.extendedbase2
@pytest.mark.parametrize("name", BufferTwins.SPLIT_FILES["heatpump"])
def test_the_heatpump_twins_close_their_buffer_and_agree_on_both_circuits(
    name: str, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """Every plain heat-pump twin at 900 s: closure, the generator's circuit and the distribution's circuit."""
    check_file(name, tmp_path_factory)


@pytest.mark.extendedbase2
def test_at_60_s_the_heatpump_twin_closes_its_iterated_buffer_and_agrees_on_both_circuits(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    """The heat-pump twin at 60 s, where the buffer is an iterated mixed node."""
    check_file("household_heatpump_building_sizer.composed", tmp_path_factory, BufferTwins.ITERATED_SECONDS_PER_TIMESTEP)


@pytest.mark.extendedbase2
def test_at_the_threshold_every_part_load_ratio_is_0_or_1_for_the_heatpump_twin(
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    """At 600 s every non-PV-mode part-load ratio of the heat-pump twin is 0 or 1."""
    check_threshold_part_load_ratios(
        "household_heatpump_building_sizer.composed",
        f"heating-HeatPump - {MoreAdvancedHeatPumpHPLib.MassFlowOutputSH}",
        tmp_path_factory,
    )
