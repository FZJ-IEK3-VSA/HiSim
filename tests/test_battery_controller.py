"""The home battery's L1 controller passes the L2 offer to the battery without changing a number."""

import pytest

from hisim import component as cp
from hisim import loadtypes as lt
from hisim.components.controller_l1_battery import BatteryController, BatteryControllerConfig
from hisim.config import ComponentID
from hisim.simulationparameters import SimulationParameters


@pytest.mark.base
def test_the_component_publishes_the_offer_on_its_command_port() -> None:
    """Catches a controller that reads or writes the wrong port, or that shapes or clamps the offer.

    Either would move every battery result: the controller's law is that the set point equals the offer.
    """
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
    config = BatteryControllerConfig.preset_pass_through("BatteryController")
    controller = BatteryController(my_simulation_parameters=parameters, config=config)

    offer_source = cp.ComponentOutput(
        object_name="Source",
        field_name="ElectricityOfferInWatt",
        load_type=lt.LoadTypes.ELECTRICITY,
        unit=lt.Units.WATT,
        component_id=ComponentID(name="Source"),
    )
    offer_source.global_index = 0
    controller.loading_power_setpoint_channel.global_index = 1
    controller.electricity_offer_from_ems_channel.source_output = offer_source
    values = cp.SingleTimeStepValues(2)
    values.set_output_value(offer_source, -1250.0)

    controller.i_simulate(0, values, False)

    assert values.values[controller.loading_power_setpoint_channel.global_index] == -1250.0
