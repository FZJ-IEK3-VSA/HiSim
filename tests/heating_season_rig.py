"""The heating curve the building tests put beside a building as its heating-season source."""

from hisim.components import building, heating_curve, weather
from hisim.components.room_set_points import RoomSetPointDefaults
from hisim.config import SizingContext


def heating_season_into(
    my_building: building.Building,
    my_weather: weather.Weather,
    set_heating_temperature_in_celsius: float = RoomSetPointDefaults.SET_HEATING_TEMPERATURE_IN_CELSIUS,
) -> heating_curve.HeatingCurveController:
    """Build a heating curve from the building's facts and wire its heating season into the building.

    Every building reads ``HeatingSeason``: its theoretical demand heats only in the heating season and cools only
    outside it. A test system without space heating still needs the signal, so this builds the curve of a house heated
    directly in its rooms (``preset_direct_room_heating``, which pins the emitter type no heat distribution controller
    states), sized from the building's heating load, floor area and the thermostat's heating set point and the
    weather's design day, reading the weather's daily mean outside temperature. The caller adds the returned curve to
    its simulator.

    Args:
        my_building: The building that reads the heating season.
        my_weather: The weather whose daily mean outside temperature decides the season.
        set_heating_temperature_in_celsius: The thermostat's heating set point, in °C.

    Returns:
        The wired heating curve.
    """
    information = my_building.my_building_information
    config = heating_curve.HeatingCurveControllerConfig.preset_direct_room_heating("HeatingCurveController").resolve(
        SizingContext(
            heating_load_in_watt=information.max_thermal_building_demand_in_watt,
            conditioned_floor_area_in_m2=information.scaled_conditioned_floor_area_in_m2,
            heating_reference_temperature_in_celsius=information.heating_reference_temperature_in_celsius,
            set_heating_temperature_in_celsius=set_heating_temperature_in_celsius,
        )
    )
    curve = heating_curve.HeatingCurveController(my_simulation_parameters=my_building.my_simulation_parameters, config=config)
    curve.connect_only_predefined_connections(my_weather)
    my_building.connect_input(my_building.HeatingSeason, curve.component_name, curve.HeatingSeason)
    return curve
