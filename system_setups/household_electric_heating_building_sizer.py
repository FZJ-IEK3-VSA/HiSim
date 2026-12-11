"""Household electric heating system setup with building sizing.

This module provides a `setup_function` that configures a HiSim simulation
for a household with electric space heating and domestic hot water preparation.
The setup includes occupancy profiles, weather data, PV system, electric heating
elements, DHW storage, optional battery and EMS, and an electricity meter.
Configuration is loaded from modular household config files or defaults are used.
"""

from typing import Optional, Any, Union, List
import re
import os
from utspclient.helpers.lpgpythonbindings import JsonReference
from hisim.simulator import SimulationParameters
from hisim.components import loadprofilegenerator_utsp_connector
from hisim.components import weather
from hisim.components import heating_curve
from hisim.components import room_thermostat
from hisim.components import generic_pv_system
from hisim.config import SizingContext, concrete
from hisim.components import building
from hisim.components import (
    advanced_battery_bslib,
    controller_l1_battery,
    controller_l2_energy_management_system,
    generic_electric_heating,
    electricity_meter,
    simple_water_storage,
)
from hisim.result_path_provider import ResultPathProviderSingleton, SortingOptionEnum
from hisim.postprocessingoptions import PostProcessingOptions
from hisim import loadtypes as lt
from hisim.loadtypes import HeatingSystems
from hisim.building_sizer_utils.interface_configs.modular_household_config import (
    read_in_configs,
    ModularHouseholdConfig,
)
from hisim import log
from hisim.setup_rules.kinds import SetupKind

__authors__ = "Katharina Rieck"
__copyright__ = "Copyright 2022, FZJ-IEK-3"
__credits__ = ["Noah Pflugradt"]
__license__ = "MIT"
__version__ = "1.0"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"


def setup_function(
    my_sim: Any, my_simulation_parameters: Optional[SimulationParameters] = None
) -> None:  # noqa: too-many-statements
    """Household system setup.

    This setup function emulates an household including the following components:

    - Simulation Parameters
    - Components
        - Occupancy (Residents' Demands)
        - Weather
        - Photovoltaic System
        - Building
        - Electric Heating
        - Battery
        - Energy Management System
        - Electricity Meter
    """
    my_sim.declare_setup_kind(SetupKind.RESIDENTIAL)

    # =================================================================================================================================
    # Set System Parameters from Config

    # household-pv-config
    config_filename = my_sim.my_module_config
    # try reading energ system and archetype configs
    my_config = read_in_configs(my_sim.my_module_config)

    if my_config is None:
        my_config = ModularHouseholdConfig().get_default_config_for_household_electric_heating()
        my_sim.my_module_config = my_config.to_dict()
        log.warning(
            "No modular household config was given. Using the electric heating household default config instead."
        )
    assert my_config.archetype_config_ is not None
    assert my_config.energy_system_config_ is not None
    arche_type_config_ = my_config.archetype_config_
    energy_system_config_ = my_config.energy_system_config_

    # A rooftop share of zero used to switch off the battery and the energy management system as a
    # side effect further down, so the run silently became the metered household while the config
    # still said otherwise. Refuse the combination here, before a single component is built.
    if energy_system_config_.share_of_maximum_pv_potential == 0 and energy_system_config_.use_battery_and_ems:
        raise ValueError(
            "share_of_maximum_pv_potential is 0 while use_battery_and_ems is true. The zero share used to "
            "switch off the battery and the energy manager as a side effect, so this configuration silently "
            "built the metered household instead of the one it asked for. Set use_battery_and_ems to false to "
            "build the metered household explicitly, or give share_of_maximum_pv_potential a value above zero."
        )

    # Set Simulation Parameters
    default_year = 2021
    if my_simulation_parameters is None:
        seconds_per_timestep = 60 * 15
        my_simulation_parameters = SimulationParameters.full_year(
            year=default_year, seconds_per_timestep=seconds_per_timestep
        )
        cache_dir_path_simuparams = "/benchtop/2024-k-rieck-hisim/hisim_inputs_cache/"
        if os.path.exists(cache_dir_path_simuparams):
            my_simulation_parameters.cache_dir_path = cache_dir_path_simuparams
        my_simulation_parameters.post_processing_options.append(
            PostProcessingOptions.PREPARE_OUTPUTS_FOR_SCENARIO_EVALUATION
        )
        my_simulation_parameters.post_processing_options.append(PostProcessingOptions.COMPUTE_OPEX)
        my_simulation_parameters.post_processing_options.append(PostProcessingOptions.COMPUTE_CAPEX)
        my_simulation_parameters.post_processing_options.append(PostProcessingOptions.COMPUTE_KPIS)
        my_simulation_parameters.post_processing_options.append(PostProcessingOptions.WRITE_KPIS_TO_JSON)
        my_simulation_parameters.post_processing_options.append(
            PostProcessingOptions.WRITE_KPIS_TO_JSON_FOR_BUILDING_SIZER
        )
        # my_simulation_parameters.post_processing_options.append(PostProcessingOptions.MAKE_NETWORK_CHARTS)
        # my_simulation_parameters.post_processing_options.append(PostProcessingOptions.PLOT_LINE)
        # my_simulation_parameters.post_processing_options.append(PostProcessingOptions.PLOT_CARPET)
        # my_simulation_parameters.post_processing_options.append(PostProcessingOptions.EXPORT_TO_CSV)
        my_simulation_parameters.logging_level = 3
    my_sim.set_simulation_parameters(my_simulation_parameters)

    # =================================================================================================================================
    # Set System Parameters

    # Set heating systems for space heating and domestic hot water
    heating_system = energy_system_config_.heating_system
    if heating_system != HeatingSystems.ELECTRIC_HEATING:
        raise ValueError(
            f"Heating system was set as {heating_system} but needs to be {HeatingSystems.ELECTRIC_HEATING.value} for this system setup."
        )

    heating_reference_temperature_in_celsius = -7.0
    set_heating_temperature_in_celsius = 20.0
    set_cooling_temperature_in_celsius = 25.0

    # Set Weather
    weather_location = arche_type_config_.weather_location

    # testing AU weather data
    weather_filepath = arche_type_config_.weather_filepath
    weather_datasource_raw = arche_type_config_.weather_datasource
    weather_datasource: Optional[weather.WeatherDataSourceEnum] = None
    if isinstance(weather_datasource_raw, str):
        weather_datasource = weather.WeatherDataSourceEnum[weather_datasource_raw]

    # Set Photovoltaic System
    azimuth = arche_type_config_.pv_azimuth
    tilt = arche_type_config_.pv_tilt
    if arche_type_config_.pv_rooftop_capacity_in_kilowatt is not None:
        pv_power_in_watt = arche_type_config_.pv_rooftop_capacity_in_kilowatt * 1000
    else:
        pv_power_in_watt = None
    share_of_maximum_pv_potential = energy_system_config_.share_of_maximum_pv_potential

    # Set Building (scale building according to total base area and not absolute floor area)
    building_code = arche_type_config_.building_code
    total_base_area_in_m2 = None
    absolute_conditioned_floor_area_in_m2 = arche_type_config_.conditioned_floor_area_in_m2
    number_of_apartments = arche_type_config_.number_of_dwellings_per_building
    if arche_type_config_.norm_heating_load_in_kilowatt is not None:
        max_thermal_building_demand_in_watt = arche_type_config_.norm_heating_load_in_kilowatt * 1000
    else:
        max_thermal_building_demand_in_watt = None

    # Set Occupancy
    # try to get profiles from cluster directory
    cache_dir_path_utsp: Optional[str] = "/benchtop/2024-k-rieck-hisim/lpg-utsp-cache"
    if cache_dir_path_utsp is not None and os.path.exists(cache_dir_path_utsp):
        pass
    # else use default specific cache_dir_path
    else:
        cache_dir_path_utsp = None

    # get household attribute jsonreferences from list of strings
    lpg_households: Union[JsonReference, List[JsonReference]] = arche_type_config_.resolve_lpg_households()

    # =================================================================================================================================
    # Build Basic Components
    # Build Building
    # The weather config is created first: the building and PV configs copy its identity
    # (weather_identity) and must have it before those components are built. The weather
    # component itself is still added further down, so the simulator's component order is unchanged.
    # A catalogue station wins when the archetype names one; the archetype's weather file is
    # the fallback, for a climate LocationEnum does not carry.
    weather_station = getattr(weather.LocationEnum, weather_location.strip(), None)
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
    my_building_config.max_thermal_building_demand_in_watt = max_thermal_building_demand_in_watt
    my_building_config.building_code = building_code
    my_building_config.total_base_area_in_m2 = total_base_area_in_m2
    my_building_config.absolute_conditioned_floor_area_in_m2 = absolute_conditioned_floor_area_in_m2
    my_building_config.number_of_apartments = number_of_apartments
    my_building_config.enable_opening_windows = True

    # Optional building-envelope override from the archetype config. Each field defaults to None,
    # in which case the Building component derives the value from the TABULA building_code as before.
    # Only when a real U-value/area is provided in the config is it used instead (opt-in).
    my_building_config.floor_u_value_in_watt_per_m2_per_kelvin = arche_type_config_.floor_u_value_in_watt_per_m2_per_kelvin
    my_building_config.floor_area_in_m2 = arche_type_config_.floor_area_in_m2
    my_building_config.facade_u_value_in_watt_per_m2_per_kelvin = arche_type_config_.facade_u_value_in_watt_per_m2_per_kelvin
    my_building_config.facade_area_in_m2 = arche_type_config_.facade_area_in_m2
    my_building_config.roof_u_value_in_watt_per_m2_per_kelvin = arche_type_config_.roof_u_value_in_watt_per_m2_per_kelvin
    my_building_config.roof_area_in_m2 = arche_type_config_.roof_area_in_m2
    my_building_config.window_u_value_in_watt_per_m2_per_kelvin = arche_type_config_.window_u_value_in_watt_per_m2_per_kelvin
    my_building_config.window_area_in_m2 = arche_type_config_.window_area_in_m2
    my_building_config.door_u_value_in_watt_per_m2_per_kelvin = arche_type_config_.door_u_value_in_watt_per_m2_per_kelvin
    my_building_config.door_area_in_m2 = arche_type_config_.door_area_in_m2
    if arche_type_config_.building_heat_capacity_class is not None:
        my_building_config.building_heat_capacity_class = arche_type_config_.building_heat_capacity_class

    my_building_config.weather_identity = my_weather_config.identity()
    # The design outside temperature is the weather's, not the building's: the building reads
    # it as a sized field, so it is resolved before the archetype lookup runs on the config.
    my_building_config = my_building_config.resolve(
        SizingContext(heating_reference_temperature_in_celsius=heating_reference_temperature_in_celsius)
    )
    my_building_model_parameters = building.BuildingModelParameters(config=my_building_config)
    my_building = building.Building(config=my_building_config, my_simulation_parameters=my_simulation_parameters)
    # Add to simulator
    my_sim.add_component(my_building, connect_automatically=True)

    # Build the room thermostat, the L2 controller that owns the room band: the building, the heating curve and the
    # emitters read the set points from it
    my_room_thermostat_config = room_thermostat.RoomThermostatConfig.preset_reference_band("RoomThermostat")
    my_room_thermostat_config.set_heating_temperature_in_celsius = set_heating_temperature_in_celsius
    my_room_thermostat_config.set_cooling_temperature_in_celsius = set_cooling_temperature_in_celsius
    my_room_thermostat = room_thermostat.RoomThermostat(
        my_simulation_parameters=my_simulation_parameters, config=my_room_thermostat_config
    )
    my_sim.add_component(my_room_thermostat)

    # Build Occupancy
    # Mode, households and cache directory stay explicit fields rather than for_household()
    # arguments: the constructor also clears name_of_predefined_loadprofile once the generator
    # computes the household, and that name is part of the recorded occupancy identity.
    my_occupancy_config = loadprofilegenerator_utsp_connector.UtspLpgConnectorConfig.preset_couple_both_at_work("UTSPConnector")
    my_occupancy_config.data_acquisition_mode = loadprofilegenerator_utsp_connector.LpgDataAcquisitionMode.USE_LOCAL_LPG
    my_occupancy_config.household = lpg_households
    my_occupancy_config.cache_dir_path = cache_dir_path_utsp

    my_occupancy = loadprofilegenerator_utsp_connector.UtspLpgConnector(
        config=my_occupancy_config, my_simulation_parameters=my_simulation_parameters
    )

    # Add to simulator
    my_sim.add_component(my_occupancy)

    # Build Weather
    my_weather = weather.Weather(config=my_weather_config, my_simulation_parameters=my_simulation_parameters)
    # Add to simulator
    my_sim.add_component(my_weather)

    # Build PV
    my_photovoltaic_system_config = generic_pv_system.PVSystemConfig.preset_rooftop("PVSystem")
    # Orientation, site and share are the archetype's, not the preset's, so they are set on top
    # of it; the share has to be set before resolving, because the rooftop law reads it.
    my_photovoltaic_system_config.location = weather_location
    my_photovoltaic_system_config.share_of_maximum_pv_potential = share_of_maximum_pv_potential
    my_photovoltaic_system_config.azimuth = azimuth
    my_photovoltaic_system_config.tilt = tilt
    if pv_power_in_watt is not None:
        # The archetype states the array's capacity, so the roof law is not asked: the share is
        # applied to that capacity instead, exactly once, and the field holds the result.
        my_photovoltaic_system_config.power_in_watt = pv_power_in_watt * share_of_maximum_pv_potential
    my_photovoltaic_system_config = my_photovoltaic_system_config.resolve(
        SizingContext(
            roof_area_in_m2=my_building_model_parameters.roof_area_in_m2,
            weather_identity=my_weather_config.identity(),
            technical_room_location=concrete(my_building_config.technical_room_location),
        )
    )
    my_photovoltaic_system = generic_pv_system.PVSystem(
        config=my_photovoltaic_system_config,
        my_simulation_parameters=my_simulation_parameters,
    )
    # Add to simulator
    my_sim.add_component(my_photovoltaic_system, connect_automatically=True)

    # Build the heating curve: it owns the heating threshold, and the electric heating controller reads the heating
    # season from it. The house has no water circuit, so the curve's emitter type is pinned by its preset.
    my_heating_curve_config = heating_curve.HeatingCurveControllerConfig.preset_direct_room_heating(
        "HeatingCurveController"
    ).resolve(
        SizingContext(
            heating_load_in_watt=my_building_model_parameters.max_thermal_building_demand_in_watt,
            conditioned_floor_area_in_m2=my_building_model_parameters.scaled_conditioned_floor_area_in_m2,
            heating_reference_temperature_in_celsius=heating_reference_temperature_in_celsius,
            set_heating_temperature_in_celsius=set_heating_temperature_in_celsius,
        )
    )
    my_heating_curve = heating_curve.HeatingCurveController(
        my_simulation_parameters=my_simulation_parameters, config=my_heating_curve_config
    )
    my_sim.add_component(my_heating_curve, connect_automatically=True)

    # Build electric heating controller
    my_electric_heating_controller_sh_config = generic_electric_heating.ElectricHeatingControllerConfig.preset_standard(
        "ElectricHeatingController"
    )
    # This house heats its water electrically as well, and serves both circuits at once.
    my_electric_heating_controller_sh_config.with_domestic_hot_water_preparation = True
    my_electric_heating_controller_sh_config.parallel_space_heating_and_dhw_option = True
    my_electric_heating_controller = generic_electric_heating.ElectricHeatingController(
        my_simulation_parameters=my_simulation_parameters, config=my_electric_heating_controller_sh_config
    )
    my_sim.add_component(my_electric_heating_controller, connect_automatically=True)

    # Build electric heating For Space Heating and DHW
    my_electric_heating_sh_config = generic_electric_heating.ElectricHeatingConfig.preset_resistive(
        "ElectricHeating"
    ).resolve(SizingContext(heating_load_in_watt=my_building_model_parameters.max_thermal_building_demand_in_watt))
    my_electric_heating_sh_config.with_domestic_hot_water_preparation = True
    my_electric_heating = generic_electric_heating.ElectricHeating(
        config=my_electric_heating_sh_config, my_simulation_parameters=my_simulation_parameters
    )
    my_sim.add_component(my_electric_heating, connect_automatically=True)

    my_dhw_storage_config = simple_water_storage.SimpleDHWStorageConfig.preset_standard("DHWStorage").resolve(
        SizingContext(
            number_of_apartments=my_building_model_parameters.number_of_apartments,
            technical_room_location=concrete(my_building_config.technical_room_location),
        )
    )
    my_dhw_storage = simple_water_storage.SimpleDHWStorage(
        my_simulation_parameters=my_simulation_parameters, config=my_dhw_storage_config
    )
    my_sim.add_component(my_dhw_storage, connect_automatically=True)

    # Build Electricity Meter
    my_electricity_meter = electricity_meter.ElectricityMeter(
        my_simulation_parameters=my_simulation_parameters,
        config=electricity_meter.ElectricityMeterConfig.preset_standard("ElectricityMeter"),
    )

    # The battery and the energy manager are one decision. A zero rooftop share can no longer reach
    # this point with the manager switched on: it is refused at the top of the setup.
    if energy_system_config_.use_battery_and_ems:

        # Build EMS
        my_electricity_controller_config = (
            controller_l2_energy_management_system.EMSConfig.preset_optimize_own_consumption(
                "L2EMSElectricityController"
            )
        )

        my_electricity_controller = controller_l2_energy_management_system.L2GenericEnergyManagementSystem(
            my_simulation_parameters=my_simulation_parameters,
            config=my_electricity_controller_config,
        )

        # Build Battery
        my_advanced_battery_config = advanced_battery_bslib.BatteryConfig.preset_sized_to_pv("Battery").resolve(
            SizingContext(
                pv_peak_power_in_watt=(concrete(my_photovoltaic_system_config.power_in_watt),),
                technical_room_location=concrete(my_building_config.technical_room_location),
            )
        )
        my_advanced_battery = advanced_battery_bslib.Battery(
            my_simulation_parameters=my_simulation_parameters,
            config=my_advanced_battery_config,
        )

        # -----------------------------------------------------------------------------------------------------------------
        # Offer the surplus to the battery's L1 controller, which commands the battery
        electricity_offer_to_battery_in_watt = my_electricity_controller.add_component_output(
            source_output_name="LoadingPowerInputForBattery_",
            source_tags=[lt.ComponentType.BATTERY, lt.InandOutputType.ELECTRICITY_TARGET],
            source_weight=6,
            source_load_type=lt.LoadTypes.ELECTRICITY,
            source_unit=lt.Units.WATT,
            output_description="Target electricity for Battery Control. ",
        )
        my_battery_controller = controller_l1_battery.BatteryController(
            my_simulation_parameters=my_simulation_parameters,
            config=controller_l1_battery.BatteryControllerConfig.preset_pass_through("BatteryController"),
        )
        my_battery_controller.connect_dynamic_input(
            input_fieldname=controller_l1_battery.BatteryController.ElectricityOfferFromEMSInWatt,
            src_object=electricity_offer_to_battery_in_watt,
        )
        my_advanced_battery.connect_dynamic_input(
            input_fieldname=advanced_battery_bslib.Battery.LoadingPowerInput,
            src_object=my_battery_controller.loading_power_setpoint_channel,
        )

        # =================================================================================================================================
        # Add Remaining Components to Simulation Parameters

        # the meter reads every electricity port by its role, the battery's too, never the energy manager's balance
        my_sim.add_component(my_electricity_meter, connect_automatically=True)
        my_sim.add_component(my_battery_controller)
        my_sim.add_component(my_advanced_battery)
        # The energy manager raises the room thermostat's heating set point on a PV surplus.
        my_room_thermostat.connect_only_predefined_connections(my_electricity_controller)
        my_sim.add_component(my_electricity_controller, connect_automatically=True)

    # without an energy manager the meter reads every electricity port all the same
    else:
        my_sim.add_component(my_electricity_meter, connect_automatically=True)

    # Set Results Path
    # if config_filename is given, get hash number and sampling mode for result path
    if config_filename is not None:
        config_filename_splitted = config_filename.split("/")

        try:
            scenario_hash_string = re.findall(r"\-?\d+", config_filename_splitted[-1])[0]
            sorting_option = SortingOptionEnum.MASS_SIMULATION_WITH_HASH_ENUMERATION
        except Exception:
            scenario_hash_string = "-"
            sorting_option = SortingOptionEnum.MASS_SIMULATION_WITH_INDEX_ENUMERATION
        try:
            further_result_folder_description = config_filename_splitted[-2]
        except Exception:
            further_result_folder_description = "-"

    # if config_filename is not given, make result path with index enumeration
    else:
        scenario_hash_string = "default_scenario"
        sorting_option = SortingOptionEnum.MASS_SIMULATION_WITH_INDEX_ENUMERATION
        further_result_folder_description = "default_config"

    # The scenario hash names this run; post-processing reads it off the simulator as the
    # pyam "scenario" column.
    my_sim.scenario_name = scenario_hash_string

    if my_simulation_parameters.result_directory == "":

        ResultPathProviderSingleton().set_important_result_path_information(
            module_directory=my_sim.module_directory,  # "/storage_cluster/projects/2024-k-rieck-hisim-mass-simulations/analysis_austria_for_kristina_20_11_2024_2",
            model_name=my_sim.module_filename,
            further_result_folder_description=os.path.join(*[further_result_folder_description]),
            variant_name="_",
            scenario_hash_string=scenario_hash_string,
            sorting_option=sorting_option,
        )
