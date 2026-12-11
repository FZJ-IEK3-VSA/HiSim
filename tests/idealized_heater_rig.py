"""The controller the building tests put between the building and the idealized electric heater."""

from hisim.components import building, idealized_electric_heater
from hisim.components.room_set_points import RoomSetPointInputs


def controller_between(
    my_building: building.Building,
    my_heater: idealized_electric_heater.IdealizedElectricHeater,
    config: idealized_electric_heater.IdealizedHeaterControllerConfig | None = None,
) -> idealized_electric_heater.IdealizedElectricHeaterController:
    """Build the idealized heater's controller and wire it between the building and the heater.

    The controller owns the room band and publishes it to the building, reads the building's theoretical demand and
    sets the heater's thermal power to it, so the pair delivers exactly what the building needs. The caller adds the
    returned controller to its simulator.

    Args:
        my_building: The building that reads the controller's set points and publishes the demand.
        my_heater: The idealized heater.
        config: The controller's configuration; the standard room band when omitted.

    Returns:
        The wired controller.
    """
    controller = idealized_electric_heater.IdealizedElectricHeaterController(
        my_simulation_parameters=my_heater.my_simulation_parameters,
        config=config or idealized_electric_heater.IdealizedHeaterControllerConfig.preset_standard("IdealizedHeaterController"),
    )
    controller.connect_input(
        controller.TheoreticalThermalBuildingDemand,
        my_building.component_name,
        my_building.TheoreticalThermalBuildingDemand,
    )
    my_heater.connect_input(
        my_heater.ThermalPowerSetInWatt, controller.component_name, controller.ThermalPowerSetInWatt
    )
    for connection in RoomSetPointInputs.connections_from(controller.get_classname()):
        my_building.connect_input(connection.target_input_name, controller.component_name, connection.source_output_name)
    return controller


def set_point_controller_into(my_building: building.Building) -> idealized_electric_heater.IdealizedElectricHeaterController:
    """Wire a room thermostat into a building that has no heating device, and return it for the simulator.

    A building's set-point inputs are mandatory. Isolated component tests that simulate a building without a heater
    still need one L1 controller to own the room band; the idealized heater's controller declares no device, so it
    serves as that source without adding heat.
    """
    controller = idealized_electric_heater.IdealizedElectricHeaterController(
        my_simulation_parameters=my_building.my_simulation_parameters,
        config=idealized_electric_heater.IdealizedHeaterControllerConfig.preset_standard("RoomSetPointController"),
    )
    controller.connect_input(
        controller.TheoreticalThermalBuildingDemand,
        my_building.component_name,
        my_building.TheoreticalThermalBuildingDemand,
    )
    for connection in RoomSetPointInputs.connections_from(controller.get_classname()):
        my_building.connect_input(connection.target_input_name, controller.component_name, connection.source_output_name)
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
