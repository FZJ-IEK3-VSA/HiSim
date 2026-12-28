"""A brine/water heat pump's brine pump draws its rated power while the compressor runs."""

import pytest

from hisim.components.more_advanced_heat_pump.heat_pump import MoreAdvancedHeatPumpHPLib, PositionHotWaterStorageInSystemSetup
from hisim.components.more_advanced_heat_pump.heat_pump_operation import OperatingTrack
from hisim.contracts.compressor_running_time import HeatPumpMode
from tests.test_heat_pump_defrost import SteadyAir
from tests.test_heat_pump_flow_booking import SingleStep

pytestmark = pytest.mark.base


@pytest.mark.parametrize(
    ("seconds_per_timestep", "part_load_ratio", "expected_in_watt"),
    [(60, 1.0, 100.0), (60, 0.5, 100.0), (900, 0.5, 100.0), (900, 0.125, 50.0), (900, 0.0, 0.0)],
)
def test_the_brine_pump_runs_as_long_as_the_compressor(
    seconds_per_timestep: int, part_load_ratio: float, expected_in_watt: float
) -> None:
    """An 8 kW machine with a 2 kW minimum and a 100 W brine pump, asked for 8 kW in a share of the step.

    At a ratio of 0.5, which the energy manager's PV mode also asks for at 60 s, the compressor delivers 4 kW in one
    continuous run; at 0.125 it delivers 1 kW and cycles for half of the step. Catches a pump that draws the ratio's
    share of its power, 50 W and 12.5 W.
    """
    steady = SteadyAir(
        seconds_per_timestep=seconds_per_timestep,
        relative_humidity_in_percent=0.0,
        outdoor_temperature_in_celsius=5.0,
        brine=True,
        part_load_ratio=part_load_ratio,
    )
    steady.heat_pump.state.control = OperatingTrack(HeatPumpMode.SPACE_HEATING, 10**6)  # the start-up ramp is over
    assert steady.step()[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerBrinePump] == pytest.approx(expected_in_watt, rel=1e-6)


def test_a_hot_water_charge_runs_the_brine_pump_for_its_share_of_the_step() -> None:
    """At 900 s a hot-water charge at a ratio of 0.4 runs at the full output for 0.4 of the step: 40 W of 100 W."""
    heat_pump = SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL, seconds_per_timestep=900)
    heat_pump.electrical_input_power_brine_pump_in_watt = 100.0  # the rig's machine is an air/water one
    outputs = SingleStep.step(
        heat_pump,
        {
            MoreAdvancedHeatPumpHPLib.OnOffSwitchDHW: 2,
            MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: 7.0,
            MoreAdvancedHeatPumpHPLib.TemperatureInputSecondaryDHW: 45.0,
            MoreAdvancedHeatPumpHPLib.RequestedPartLoadRatioDhw: 0.4,
        },
    )
    assert outputs[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerBrinePump] == pytest.approx(40.0, rel=1e-6)
