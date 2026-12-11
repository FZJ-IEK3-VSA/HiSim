"""Basic household system setup. Shows how to set up a standard system."""


from typing import Optional
from hisim.simulator import SimulationParameters, Simulator
from hisim.components import loadprofilegenerator_utsp_connector
from hisim.components import weather
from hisim.components import generic_pv_system
from hisim.components import building
from hisim.components import heating_curve
from hisim.components import room_thermostat
from hisim.components import generic_heat_pump
from hisim.components import electricity_meter
from hisim import loadtypes
from hisim.config import SizingContext, concrete
from hisim.setup_rules.kinds import SetupKind


__authors__ = "Vitor Hugo Bellotto Zago, Noah Pflugradt"
__copyright__ = "Copyright 2022, FZJ-IEK-3"
__credits__ = ["Noah Pflugradt"]
__license__ = "MIT"
__version__ = "1.0"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"


def setup_function(
    my_sim: Simulator, my_simulation_parameters: Optional[SimulationParameters] = None
) -> None:  # noqa: too-many-statements
    """Basic household system setup.

    This setup function emulates an household including the basic components. Here the residents have their
    electricity and heating needs covered by the photovoltaic system and the heat pump.

    - Simulation Parameters
    - Components
        - Occupancy (Residents' Demands)
        - Weather
        - Photovoltaic System
        - Building
        - Heat Pump
    """
    my_sim.declare_setup_kind(SetupKind.RESIDENTIAL)

    # =================================================================================================================================
    # Set System Parameters

    # Set Simulation Parameters
    year = 2021
    seconds_per_timestep = 60

    # Default source weight for electricity meter connections
    default_source_weight = 999

    # =================================================================================================================================
    # Build Components

    # Build Simulation Parameters
    if my_simulation_parameters is None:
        my_simulation_parameters = SimulationParameters.full_year_with_only_plots(
            year=year, seconds_per_timestep=seconds_per_timestep
        )

    my_sim.set_simulation_parameters(my_simulation_parameters)

    # Build Building
    # The weather config is created first: the building and PV configs copy its identity
    # (weather_identity) and must have it before those components are built. The weather
    # component itself is still added further down, so the simulator's component order is unchanged.
    my_weather_config = weather.WeatherConfig.preset_aachen("Weather")

    my_building_config = building.BuildingConfig.preset_german_single_family_home("Building")

    my_building_config.weather_identity = my_weather_config.identity()
    my_building_config = my_building_config.resolve(
        SizingContext(
            heating_reference_temperature_in_celsius=(
                my_weather_config.heating_reference_temperature_in_celsius
            )
        )
    )
    my_building = building.Building(config=my_building_config, my_simulation_parameters=my_simulation_parameters)
    # Build Occupancy
    my_occupancy_config = loadprofilegenerator_utsp_connector.UtspLpgConnectorConfig.preset_couple_both_at_work("UTSPConnector")
    my_occupancy = loadprofilegenerator_utsp_connector.UtspLpgConnector(
        config=my_occupancy_config, my_simulation_parameters=my_simulation_parameters
    )

    # Build Weather
    my_weather = weather.Weather(config=my_weather_config, my_simulation_parameters=my_simulation_parameters)

    # Build the room thermostat, the L2 controller that owns the room band the building and the heating curve read
    my_room_thermostat = room_thermostat.RoomThermostat(
        my_simulation_parameters=my_simulation_parameters,
        config=room_thermostat.RoomThermostatConfig.preset_reference_band("RoomThermostat"),
    )

    # Build Heating Curve
    # The heating curve serves only as the building's season source: the building's theoretical demand heats only in
    # the heating season and cools only outside it. Nothing reads its supply temperature, because the heat pump follows
    # its own controller and the house has no water circuit, so the emitter type is pinned by the preset.
    my_building_model_parameters = my_building.model_parameters
    my_heating_curve_config = heating_curve.HeatingCurveControllerConfig.preset_direct_room_heating(
        "HeatingCurveController"
    ).resolve(
        SizingContext(
            heating_load_in_watt=my_building_model_parameters.max_thermal_building_demand_in_watt,
            conditioned_floor_area_in_m2=my_building_model_parameters.scaled_conditioned_floor_area_in_m2,
            heating_reference_temperature_in_celsius=my_weather_config.heating_reference_temperature_in_celsius,
            set_heating_temperature_in_celsius=my_room_thermostat.config.set_heating_temperature_in_celsius,
        )
    )
    my_heating_curve = heating_curve.HeatingCurveController(
        my_simulation_parameters=my_simulation_parameters, config=my_heating_curve_config
    )
    my_heating_curve.connect_only_predefined_connections(my_weather, my_room_thermostat)

    # Build PV
    my_photovoltaic_system_config = generic_pv_system.PVSystemConfig.preset_rooftop("PVSystem")
    # A demo array with no building to size it from, so the power is stated here rather than
    # derived: the 10 kW this setup has always run is now written down where it is used (D-13).
    # Its inverter stands in the building's technical room.
    my_photovoltaic_system_config.power_in_watt = 10000.0
    my_photovoltaic_system_config = my_photovoltaic_system_config.resolve(
        SizingContext(
            weather_identity=my_weather_config.identity(),
            technical_room_location=concrete(my_building_config.technical_room_location),
        )
    )
    my_photovoltaic_system = generic_pv_system.PVSystem(
        config=my_photovoltaic_system_config,
        my_simulation_parameters=my_simulation_parameters,
    )

    # Build Electricity Meter
    my_electricity_meter = electricity_meter.ElectricityMeter(
        my_simulation_parameters=my_simulation_parameters,
        config=electricity_meter.ElectricityMeterConfig.preset_standard("ElectricityMeter"),
    )

    # Build Heat Pump Controller
    my_heat_pump_controller_config = generic_heat_pump.GenericHeatPumpControllerConfig.preset_standard(
        "GenericHeatPumpController"
    )
    my_heat_pump_controller = generic_heat_pump.GenericHeatPumpController(
        config=my_heat_pump_controller_config,
        my_simulation_parameters=my_simulation_parameters,
    )

    # Build Heat Pump
    my_heat_pump = generic_heat_pump.GenericHeatPump(
        config=generic_heat_pump.GenericHeatPumpConfig.preset_vitocal_300_a("HeatPump"),
        my_simulation_parameters=my_simulation_parameters,
    )

    # =================================================================================================================================
    # Connect Component Inputs with Outputs

    my_photovoltaic_system.connect_only_predefined_connections(my_weather)

    # Electricity Grid
    my_electricity_meter.add_component_input_and_connect(
        source_object_name=my_photovoltaic_system.component_name,
        source_component_output=my_photovoltaic_system.ElectricityOutput,
        source_load_type=loadtypes.LoadTypes.ELECTRICITY,
        source_unit=loadtypes.Units.WATT,
        source_tags=[
            loadtypes.ComponentType.PV,
            loadtypes.InandOutputType.ELECTRICITY_PRODUCTION,
        ],
        source_weight=default_source_weight,
    )

    my_electricity_meter.add_component_input_and_connect(
        source_object_name=my_occupancy.component_name,
        source_component_output=my_occupancy.ElectricalPowerConsumption,
        source_load_type=loadtypes.LoadTypes.ELECTRICITY,
        source_unit=loadtypes.Units.WATT,
        source_tags=[loadtypes.InandOutputType.ELECTRICITY_CONSUMPTION_UNCONTROLLED],
        source_weight=default_source_weight,
    )

    my_electricity_meter.add_component_input_and_connect(
        source_object_name=my_heat_pump.component_name,
        source_component_output=my_heat_pump.ElectricityOutput,
        source_load_type=loadtypes.LoadTypes.ELECTRICITY,
        source_unit=loadtypes.Units.WATT,
        source_tags=[
            loadtypes.ComponentType.HEAT_PUMP,
            loadtypes.InandOutputType.ELECTRICITY_CONSUMPTION_UNCONTROLLED,
        ],
        source_weight=default_source_weight,
    )

    my_building.connect_only_predefined_connections(my_weather, my_occupancy, my_heating_curve, my_room_thermostat)
    # The building reads the heat the PV inverter releases into its heated zone (HeatToHeatedZoneInWatt), which is 0
    # in every step while the inverter stands in an unheated cellar; a run refuses that output unread.
    my_building.connect_with_dynamic_connections_list(
        my_building.get_dynamic_default_connections(my_photovoltaic_system)
    )

    my_building.connect_input(
        my_building.ThermalPowerDelivered,
        my_heat_pump.component_name,
        my_heat_pump.ThermalPowerDelivered,
    )
    # the building books the two directions of that heat, each >= 0, on its input ports
    my_building.connect_input(
        my_building.HeatReceivedInWatt,
        my_heat_pump.component_name,
        my_heat_pump.Heating,
    )
    my_building.connect_input(
        my_building.HeatRemovedByCoolingInWatt,
        my_heat_pump.component_name,
        my_heat_pump.HeatDrawnForCoolingInWatt,
    )

    my_heat_pump_controller.connect_only_predefined_connections(my_building)

    my_heat_pump_controller.connect_input(
        my_heat_pump_controller.ElectricityInput,
        my_electricity_meter.component_name,
        my_electricity_meter.ElectricityAvailable,
    )
    my_heat_pump.connect_only_predefined_connections(my_weather, my_heat_pump_controller)
    my_heat_pump.get_default_connections_heatpump_controller()
    # =================================================================================================================================
    # Add Components to Simulation Parameters

    my_sim.add_component(my_occupancy)
    my_sim.add_component(my_weather)
    my_sim.add_component(my_room_thermostat)
    my_sim.add_component(my_heating_curve)
    my_sim.add_component(my_photovoltaic_system)
    my_sim.add_component(my_electricity_meter)
    my_sim.add_component(my_building)
    my_sim.add_component(my_heat_pump_controller)
    my_sim.add_component(my_heat_pump)
