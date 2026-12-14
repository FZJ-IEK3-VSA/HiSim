"""The room thermostat and the heating curve the building tests put beside a building: its band and its season."""

from typing import Optional

from hisim.components import building, heating_curve, room_thermostat, weather
from hisim.config import SizingContext


def room_thermostat_into(
    my_building: building.Building, config: Optional[room_thermostat.RoomThermostatConfig] = None
) -> room_thermostat.RoomThermostat:
    """Build a room thermostat and wire its configured and effective band into the building.

    Every building reads its four set-point inputs from the house's room thermostat, so a test system with a building
    needs one even without a heating device. The caller adds the returned thermostat to its simulator.

    Args:
        my_building: The building that reads the band.
        config: The thermostat's configuration; the reference band, 20 °C heating and 25 °C cooling, when omitted.

    Returns:
        The wired thermostat.
    """
    thermostat = room_thermostat.RoomThermostat(
        my_simulation_parameters=my_building.my_simulation_parameters,
        config=config or room_thermostat.RoomThermostatConfig.preset_reference_band("RoomThermostat"),
    )
    my_building.connect_only_predefined_connections(thermostat)
    return thermostat


def heating_season_into(
    my_building: building.Building, my_weather: weather.Weather, my_room_thermostat: room_thermostat.RoomThermostat
) -> heating_curve.HeatingCurveController:
    """Build a heating curve from the building's facts and wire its heating season into the building.

    Every building reads ``HeatingSeason``: its theoretical demand heats only in the heating season and cools only
    outside it. A test system without space heating still needs the signal, so this builds the curve of a house heated
    directly in its rooms (``preset_direct_room_heating``, which pins the emitter type no heat distribution controller
    states), sized from the building's heating load and floor area, the thermostat's heating set point and the
    weather's design day, reading the weather's daily mean outside temperature and the thermostat's effective heating
    set point. The caller adds the returned curve to its simulator.

    Args:
        my_building: The building that reads the heating season.
        my_weather: The weather whose daily mean outside temperature decides the season.
        my_room_thermostat: The house's room thermostat, whose set point the curve is sized for and reads.

    Returns:
        The wired heating curve.
    """
    information = my_building.my_building_information
    config = heating_curve.HeatingCurveControllerConfig.preset_direct_room_heating("HeatingCurveController").resolve(
        SizingContext(
            heating_load_in_watt=information.max_thermal_building_demand_in_watt,
            conditioned_floor_area_in_m2=information.scaled_conditioned_floor_area_in_m2,
            heating_reference_temperature_in_celsius=information.heating_reference_temperature_in_celsius,
            set_heating_temperature_in_celsius=my_room_thermostat.config.set_heating_temperature_in_celsius,
        )
    )
    curve = heating_curve.HeatingCurveController(my_simulation_parameters=my_building.my_simulation_parameters, config=config)
    curve.connect_only_predefined_connections(my_weather, my_room_thermostat)
    my_building.connect_input(my_building.HeatingSeason, curve.component_name, curve.HeatingSeason)
    return curve
