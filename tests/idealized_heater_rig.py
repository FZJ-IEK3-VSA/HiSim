"""The controller the building tests put between the building and the idealized electric heater."""

from hisim.components import building, heating_curve, idealized_electric_heater, room_thermostat
from hisim.config import SizingContext


def controller_between(
    my_building: building.Building,
    my_heater: idealized_electric_heater.IdealizedElectricHeater,
    my_room_thermostat: room_thermostat.RoomThermostat,
    my_heating_curve: heating_curve.HeatingCurveController,
) -> idealized_electric_heater.IdealizedElectricHeaterController:
    """Build the idealized heater's PI room-thermostat controller and wire it to the building, thermostat, curve and heater.

    The controller reads the building's indoor air temperature, the room thermostat's effective heating and cooling set
    points, and the heating curve's season, and commands ``ThermalPowerSetInWatt`` on the idealized heater. Its maximum
    power comes from the building's heating load. The caller adds the returned controller to its simulator.

    Args:
        my_building: The building whose indoor air temperature the controller regulates.
        my_heater: The idealized heater.
        my_room_thermostat: The room thermostat publishing the effective room band.
        my_heating_curve: The heating curve publishing ``HeatingSeason``.

    Returns:
        The wired controller.
    """
    controller = idealized_electric_heater.IdealizedElectricHeaterController(
        my_simulation_parameters=my_heater.my_simulation_parameters,
        config=idealized_electric_heater.IdealizedHeaterControllerConfig.preset_standard("IdealizedHeaterController").resolve(
            SizingContext(heating_load_in_watt=my_building.model_parameters.max_thermal_building_demand_in_watt)
        ),
    )
    controller.connect_only_predefined_connections(my_building, my_room_thermostat, my_heating_curve)
    my_heater.connect_input(
        my_heater.ThermalPowerSetInWatt, controller.component_name, controller.ThermalPowerSetInWatt
    )
    return controller


def heat_into(my_building: building.Building, my_heater: idealized_electric_heater.IdealizedElectricHeater) -> None:
    """Wire the heater's heat into the building: the signed heat it computes with, and the two directions it books.

    The building computes with the signed ``ThermalPowerDelivered``; its energy ports book the heating direction on
    ``HeatReceivedInWatt`` and the cooling direction on ``HeatRemovedByCoolingInWatt``, so a run with the heater
    closes the building's energy balance.

    Args:
        my_building: The building the heater heats or cools.
        my_heater: The idealized heater.
    """
    for building_input, heater_output in (
        (my_building.ThermalPowerDelivered, my_heater.ThermalPowerDelivered),
        (my_building.HeatReceivedInWatt, my_heater.HeatingPowerDelivered),
        (my_building.HeatRemovedByCoolingInWatt, my_heater.HeatDrawnForCoolingInWatt),
    ):
        my_building.connect_input(building_input, my_heater.component_name, heater_output)
