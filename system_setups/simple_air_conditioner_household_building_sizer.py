"""Simple air-conditioner household building-sizer system setup.

This setup pairs a :class:`~hisim.components.building.Building` with
:class:`~hisim.components.weather.Weather`, the residents of a
:class:`~hisim.components.loadprofilegenerator_utsp_connector.UtspLpgConnector`, a
:class:`~hisim.components.simple_air_conditioner.SimpleAirConditioner`, its
:class:`~hisim.components.simple_air_conditioner.SimpleAirConditionerController` and an
:class:`~hisim.components.electricity_meter.ElectricityMeter` for the electricity the residents
and the air conditioner buy.

It is derived from ``household_heatpump_building_sizer.py`` but stripped down to
weather + building + occupancy + AC + controller + electricity meter only — no PV, battery,
EMS, heat pump, heat distribution or DHW storage. The residents' body heat and the heat of their
devices warm the building (its internal gains), and their electricity passes the meter. Their
hot-water draw has no consumer here: the setup has no hot-water storage, so it stays unread.
"""

import re
from typing import Optional, Any

from hisim.simulator import SimulationParameters
from hisim.components import weather
from hisim.components import loadprofilegenerator_utsp_connector
from hisim.config import SizingContext
from hisim.components import building
from hisim.components import heating_curve
from hisim.components import room_thermostat
from hisim.components import simple_air_conditioner
from hisim.components import electricity_meter
from hisim.result_path_provider import ResultPathProviderSingleton, SortingOptionEnum
from hisim.postprocessingoptions import PostProcessingOptions
from hisim.building_sizer_utils.interface_configs.archetype_config import ArcheTypeConfig
from hisim.building_sizer_utils.interface_configs.modular_household_config import (
    read_in_configs,
    ModularHouseholdConfig,
)
from hisim import log
from hisim.setup_rules.kinds import SetupKind

__authors__ = "HiSim Project"
__copyright__ = "Copyright 2025, the House Infrastructure Project"
__credits__ = ["Noah Pflugradt"]
__license__ = "MIT"
__version__ = "1.0"
__maintainer__ = "HiSim Project"
__email__ = "n.pflugradt@fz-juelich.de"
__status__ = "development"


def setup_function(
    my_sim: Any, my_simulation_parameters: Optional[SimulationParameters] = None
) -> None:
    """Build a household with a simple Carnot-efficiency air conditioner for cooling.

    Components:
        - Building (German single-family home, cooling setpoint 25 °C)
        - Occupancy (the archetype's LPG households: internal gains and electricity)
        - Weather
        - SimpleAirConditioner (Carnot-efficiency cooling model)
        - SimpleAirConditionerController (hysteresis on indoor temperature)
        - ElectricityMeter (reads the residents' and the air conditioner's electricity)
    """
    my_sim.declare_setup_kind(SetupKind.RESIDENTIAL)
    # =================================================================================================================================
    # Set System Parameters from Config
    config_filename = my_sim.my_module_config
    my_config = read_in_configs(my_sim.my_module_config)
    if my_config is None:
        my_config = ModularHouseholdConfig().get_default_config_for_household_heatpump()
        log.warning(
            "No modular household config was given. "
            "Using the heatpump household default config instead."
        )
    arche_type_config_ = my_config.resolved_archetype_config()

    # Set Simulation Parameters
    if my_simulation_parameters is None:
        seconds_per_timestep = 60 * 15
        my_simulation_parameters = SimulationParameters.full_year(
            year=2021, seconds_per_timestep=seconds_per_timestep
        )
        my_simulation_parameters.post_processing_options.append(
            PostProcessingOptions.COMPUTE_OPEX
        )
        my_simulation_parameters.post_processing_options.append(
            PostProcessingOptions.COMPUTE_CAPEX
        )
        my_simulation_parameters.post_processing_options.append(
            PostProcessingOptions.COMPUTE_KPIS
        )
    my_sim.set_simulation_parameters(my_simulation_parameters)

    # =================================================================================================================================
    # Extract config values
    weather_location = arche_type_config_.weather_location
    heating_reference_temperature_in_celsius = -7.0
    building_code = arche_type_config_.building_code
    total_base_area_in_m2 = None
    absolute_conditioned_floor_area_in_m2 = arche_type_config_.conditioned_floor_area_in_m2
    number_of_apartments = arche_type_config_.number_of_dwellings_per_building
    lpg_households = arche_type_config_.resolve_lpg_households()

    # =================================================================================================================================
    # Build Building
    # The weather config is created first: the building and PV configs copy its identity
    # (weather_identity) and must have it before those components are built. The weather
    # component itself is still added further down, so the simulator's component order is unchanged.
    weather_filepath = arche_type_config_.weather_filepath
    weather_datasource_raw = arche_type_config_.weather_datasource
    weather_datasource: Optional[weather.WeatherDataSourceEnum] = None
    if isinstance(weather_datasource_raw, str):
        weather_datasource = weather.WeatherDataSourceEnum[weather_datasource_raw]
    weather_station = ArcheTypeConfig.station_for_location_name(weather_location)
    if weather_station is not None:
        my_weather_config = weather.WeatherConfig.for_location(
            "Weather", weather_station, heating_reference_temperature_in_celsius
        )
    elif weather_filepath is not None and weather_datasource is not None:
        my_weather_config = weather.WeatherConfig.for_data_file(
            "Weather",
            weather_filepath,
            weather_datasource,
            heating_reference_temperature_in_celsius,
        )
    else:
        raise ValueError(
            f"Weather location '{weather_location}' is no station of LocationEnum, and the "
            "archetype names no weather file with its data source to read instead."
        )

    my_building_config = building.BuildingConfig.preset_german_single_family_home("Building")
    my_building_config.building_code = building_code
    my_building_config.total_base_area_in_m2 = total_base_area_in_m2
    my_building_config.absolute_conditioned_floor_area_in_m2 = (
        absolute_conditioned_floor_area_in_m2
    )
    my_building_config.number_of_apartments = number_of_apartments
    my_building_config.enable_opening_windows = True
    my_building_config.weather_identity = my_weather_config.identity()
    # The design outside temperature is the weather's, not the building's: the building reads
    # it as a sized field, so it is resolved before the component is built.
    my_building_config = my_building_config.resolve(
        SizingContext(heating_reference_temperature_in_celsius=heating_reference_temperature_in_celsius)
    )
    my_building = building.Building(
        config=my_building_config, my_simulation_parameters=my_simulation_parameters
    )

    # =================================================================================================================================
    # Build Occupancy
    # The residents of the other household building-sizer setups: the archetype's LPG households, computed by the
    # local LoadProfileGenerator. Their heat gains reach the building through its default connections.
    my_occupancy_config = loadprofilegenerator_utsp_connector.UtspLpgConnectorConfig.preset_couple_both_at_work("UTSPConnector")
    my_occupancy_config.data_acquisition_mode = loadprofilegenerator_utsp_connector.LpgDataAcquisitionMode.USE_LOCAL_LPG
    my_occupancy_config.household = lpg_households
    my_occupancy = loadprofilegenerator_utsp_connector.UtspLpgConnector(
        config=my_occupancy_config, my_simulation_parameters=my_simulation_parameters
    )

    # =================================================================================================================================
    # Build Weather
    my_weather = weather.Weather(
        config=my_weather_config, my_simulation_parameters=my_simulation_parameters
    )

    # =================================================================================================================================
    # Build the room thermostat, the L2 controller that owns the room band the building reads: 20 °C heating and
    # 25 °C cooling. The simple air conditioner's controller keeps its own control band.
    my_room_thermostat = room_thermostat.RoomThermostat(
        my_simulation_parameters=my_simulation_parameters,
        config=room_thermostat.RoomThermostatConfig.preset_reference_band("RoomThermostat"),
    )

    # =================================================================================================================================
    # Build Heating Curve
    # The heating curve serves only as the building's season source: the building's theoretical demand heats only in
    # the heating season and cools only outside it, and the occupants open the windows only outside it. Nothing reads
    # its supply temperature, because the house has no space heating and no water circuit, so the emitter type is
    # pinned by the preset.
    my_building_information = my_building.my_building_information
    my_heating_curve_config = heating_curve.HeatingCurveControllerConfig.preset_direct_room_heating(
        "HeatingCurveController"
    ).resolve(
        SizingContext(
            heating_load_in_watt=my_building_information.max_thermal_building_demand_in_watt,
            conditioned_floor_area_in_m2=my_building_information.scaled_conditioned_floor_area_in_m2,
            heating_reference_temperature_in_celsius=heating_reference_temperature_in_celsius,
            set_heating_temperature_in_celsius=my_room_thermostat.config.set_heating_temperature_in_celsius,
        )
    )
    my_heating_curve = heating_curve.HeatingCurveController(
        my_simulation_parameters=my_simulation_parameters, config=my_heating_curve_config
    )
    my_heating_curve.connect_only_predefined_connections(my_weather, my_room_thermostat)

    # =================================================================================================================================
    # Build Simple Air Conditioner
    my_air_conditioner_config = simple_air_conditioner.SimpleAirConditionerConfig.preset_standard(
        "SimpleAirConditioner"
    )
    my_air_conditioner = simple_air_conditioner.SimpleAirConditioner(
        config=my_air_conditioner_config,
        my_simulation_parameters=my_simulation_parameters,
    )

    # =================================================================================================================================
    # Build Simple Air Conditioner Controller
    my_air_conditioner_controller_config = (
        simple_air_conditioner.SimpleAirConditionerControllerConfig.preset_standard("SimpleAirConditionerController")
    )
    my_air_conditioner_controller = simple_air_conditioner.SimpleAirConditionerController(
        config=my_air_conditioner_controller_config,
        my_simulation_parameters=my_simulation_parameters,
    )

    # =================================================================================================================================
    # Wire and add components

    # Building: connect weather and heating-season defaults, then add; connecting automatically also wires the
    # residents' heat gains
    my_building.connect_only_predefined_connections(my_weather, my_heating_curve)
    my_sim.add_component(my_building, connect_automatically=True)

    # Occupancy: add (no inputs)
    my_sim.add_component(my_occupancy)

    # Weather: add (no auto-connect needed)
    my_sim.add_component(my_weather)

    # Room thermostat: add (no energy manager and no night setback signal it)
    my_sim.add_component(my_room_thermostat)

    # Heating curve: add (wired to the weather and the room thermostat above)
    my_sim.add_component(my_heating_curve)

    # AC: add with auto-connect (connects to Weather, Building, Controller via default connections)
    my_sim.add_component(my_air_conditioner, connect_automatically=True)

    # Manual wiring: AC ThermalPowerDelivered → Building ThermalPowerDelivered (negative = cooling)
    my_building.connect_input(
        my_building.ThermalPowerDelivered,
        my_air_conditioner.component_name,
        my_air_conditioner.ThermalPowerDelivered,
    )
    # the building books the cooling, >= 0, on its input port
    my_building.connect_input(
        my_building.HeatRemovedByCoolingInWatt,
        my_air_conditioner.component_name,
        my_air_conditioner.HeatDrawnForCoolingInWatt,
    )

    # Controller: add with auto-connect (connects to Building via default connections)
    my_sim.add_component(my_air_conditioner_controller, connect_automatically=True)

    # =================================================================================================================================
    # Build Electricity Meter: the electricity the air conditioner draws is bought, so it passes the meter, which reads
    # every electricity port by its role
    my_electricity_meter = electricity_meter.ElectricityMeter(
        my_simulation_parameters=my_simulation_parameters,
        config=electricity_meter.ElectricityMeterConfig.preset_standard("ElectricityMeter"),
    )
    my_sim.add_component(my_electricity_meter, connect_automatically=True)

    # =================================================================================================================================
    # Set Results Path
    # if config_filename is given, get hash number and sampling mode for result path
    if config_filename is not None:
        config_filename_splitted = config_filename.split("/")
        try:
            scenario_hash_string = re.findall(r"\-?\d+", config_filename_splitted[-1])[0]
            sorting_option = SortingOptionEnum.MASS_SIMULATION_WITH_HASH_ENUMERATION
        except (IndexError, ValueError):
            scenario_hash_string = "-"
            sorting_option = SortingOptionEnum.MASS_SIMULATION_WITH_INDEX_ENUMERATION
        try:
            further_result_folder_description = config_filename_splitted[-2]
        except IndexError:
            further_result_folder_description = "-"
    else:
        scenario_hash_string = "default_scenario"
        sorting_option = SortingOptionEnum.MASS_SIMULATION_WITH_INDEX_ENUMERATION
        further_result_folder_description = "default_config"

    # The scenario hash names this run; post-processing reads it off the simulator as the
    # pyam "scenario" column.
    my_sim.scenario_name = scenario_hash_string

    if my_simulation_parameters.result_directory == "":
        ResultPathProviderSingleton().set_important_result_path_information(
            module_directory=my_sim.module_directory,
            model_name=my_sim.module_filename,
            further_result_folder_description=further_result_folder_description,
            variant_name="_",
            scenario_hash_string=scenario_hash_string,
            sorting_option=sorting_option,
        )
