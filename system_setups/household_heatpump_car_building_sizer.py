"""Basic household new system setup."""

from typing import Optional, Any, Union, List
import re

from utspclient.helpers.lpgpythonbindings import JsonReference
from utspclient.helpers.lpgdata import (
    ChargingStationSets,
)
from hisim.simulator import SimulationParameters
from hisim.config import ContributionContext, SizingContext, concrete
from hisim.components import heating_curve
from hisim.components import room_thermostat
from hisim.components import loadprofilegenerator_utsp_connector
from hisim.components import weather
from hisim.components import generic_pv_system
from hisim.components import building
from hisim.components import (
    advanced_battery_bslib,
    controller_l1_battery,
    controller_l2_energy_management_system,
    simple_water_storage,
    heat_distribution_system,
    electricity_meter,
    advanced_ev_battery_bslib,
    generic_car,
    controller_l1_generic_ev_charge,
)
from hisim.components.more_advanced_heat_pump.heat_pump import (
    MoreAdvancedHeatPumpHPLib,
    MoreAdvancedHeatPumpHPLibConfig,
)
from hisim.components.more_advanced_heat_pump.controller_dhw import (
    MoreAdvancedHeatPumpHPLibControllerDHW,
    MoreAdvancedHeatPumpHPLibControllerDHWConfig,
)
from hisim.components.more_advanced_heat_pump.controller_space_heating import (
    MoreAdvancedHeatPumpHPLibControllerSpaceHeating,
    MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig,
)
from hisim.components.lpg_car_information import GenericCarInformation
from hisim.result_path_provider import ResultPathProviderSingleton, SortingOptionEnum
from hisim.postprocessingoptions import PostProcessingOptions
from hisim import loadtypes as lt
from hisim.loadtypes import HeatingSystems, ComponentType
from hisim.building_sizer_utils.interface_configs.archetype_config import ArcheTypeConfig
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
        - Heat Pump
        - Heat Pump Controller
        - Heat Distribution System
        - Heat Distribution Controller
        - Heat Water Storage
        - DHW Storage
        - Battery
        - Energy Management System
        - Electricity Meter
        - Electric Car
        - Electric Car Controller
        - Electric Car Battery
        -
    """
    my_sim.declare_setup_kind(SetupKind.RESIDENTIAL)

    # =================================================================================================================================
    # Set System Parameters from Config

    # household-pv-config
    config_filename = my_sim.my_module_config
    # try reading energ system and archetype configs
    my_config = read_in_configs(my_sim.my_module_config)
    if my_config is None:
        my_config = ModularHouseholdConfig().get_default_config_for_household_heatpump()
        log.warning(
            "No modular household config was given. Using the heatpump household default config instead."
        )
    assert my_config.energy_system_config_ is not None
    arche_type_config_ = my_config.resolved_archetype_config()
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
    if heating_system != HeatingSystems.HEAT_PUMP:
        raise ValueError("Heating system needs to be heat pump for this system setup.")
    heating_reference_temperature_in_celsius = -7.0
    set_heating_temperature_in_celsius = 20.0
    set_cooling_temperature_in_celsius = 25.0
    hp_controller_mode = 1  # hp controller mode 1 for only heating and off (2 would be heating, cooling, off)

    # Set heat distribution system
    if energy_system_config_.heat_distribution_system == ComponentType.HEAT_DISTRIBUTION_SYSTEM_FLOORHEATING:
        my_hds_system = heat_distribution_system.HeatDistributionSystemType.FLOORHEATING
    elif energy_system_config_.heat_distribution_system == ComponentType.HEAT_DISTRIBUTION_SYSTEM_RADIATOR:
        my_hds_system = heat_distribution_system.HeatDistributionSystemType.RADIATOR
    else:
        raise ValueError(f"Heat distrbution system not recognized: {energy_system_config_.heat_distribution_system}")
    # Set Weather
    weather_location = arche_type_config_.weather_location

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
    # get household attribute jsonreferences from list of strings
    lpg_households: Union[JsonReference, List[JsonReference]] = arche_type_config_.resolve_lpg_households()

    # Set electric car, if it will accept surplus charging or not
    car_surplus_charging = True

    # =================================================================================================================================
    # Build Basic Components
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
    my_building_information = building.BuildingInformation(config=my_building_config)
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
    # Mode and households stay explicit fields rather than for_household()
    # arguments: the constructor also clears name_of_predefined_loadprofile once the generator
    # computes the household, and that name is part of the recorded occupancy identity.
    my_occupancy_config = loadprofilegenerator_utsp_connector.UtspLpgConnectorConfig.preset_couple_both_at_work("UTSPConnector")
    my_occupancy_config.data_acquisition_mode = loadprofilegenerator_utsp_connector.LpgDataAcquisitionMode.USE_LOCAL_LPG
    my_occupancy_config.household = lpg_households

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
            roof_area_in_m2=my_building_information.roof_area_in_m2,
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

    # Build Heat Distribution Controller
    my_heat_distribution_controller_config = heat_distribution_system.HeatDistributionControllerConfig.preset_building_derived(
        "HeatDistributionController"
    ).resolve(
        SizingContext(
            generator_design_supply_class=MoreAdvancedHeatPumpHPLibConfig.DESIGN_SUPPLY_CLASS,
            heating_load_in_watt=my_building_information.max_thermal_building_demand_in_watt,
            conditioned_floor_area_in_m2=my_building_information.scaled_conditioned_floor_area_in_m2,
            heating_reference_temperature_in_celsius=heating_reference_temperature_in_celsius,
            set_heating_temperature_in_celsius=set_heating_temperature_in_celsius,
        )
    )
    # The emitter is the author's choice, not a property of the building, so it stays a plain field.
    my_heat_distribution_controller_config.heating_system = my_hds_system
    my_heat_distribution_controller = heat_distribution_system.HeatDistributionController(
        my_simulation_parameters=my_simulation_parameters,
        config=my_heat_distribution_controller_config,
    )
    my_hds_controller_information = heat_distribution_system.HeatDistributionControllerInformation(
        config=my_heat_distribution_controller_config
    )
    # Add to simulator
    my_sim.add_component(my_heat_distribution_controller, connect_automatically=True)

    # Build the heating curve, the L2 controller that sends the supply temperature and the heating season to the
    # generator's controller and the heat distribution controller
    my_heating_curve_config = heating_curve.HeatingCurveControllerConfig.preset_building_derived(
        "HeatingCurveController"
    ).resolve(
        SizingContext(
            heating_load_in_watt=my_building_information.max_thermal_building_demand_in_watt,
            conditioned_floor_area_in_m2=my_building_information.scaled_conditioned_floor_area_in_m2,
            heating_reference_temperature_in_celsius=heating_reference_temperature_in_celsius,
            set_heating_temperature_in_celsius=set_heating_temperature_in_celsius,
            heat_distribution_system_type=my_hds_controller_information.heat_distribution_system_type,
            emitter_design_load_in_watt=my_hds_controller_information.emitter_design_load_in_watt,
            emitter_design_supply_temperature_in_celsius=(
                my_hds_controller_information.emitter_design_supply_temperature_in_celsius
            ),
            emitter_design_return_temperature_in_celsius=(
                my_hds_controller_information.emitter_design_return_temperature_in_celsius
            ),
        )
    )
    my_heating_curve = heating_curve.HeatingCurveController(
        my_simulation_parameters=my_simulation_parameters, config=my_heating_curve_config
    )
    my_sim.add_component(my_heating_curve, connect_automatically=True)

    # The heat pump's and the buffer's configurations are resolved before the space-heating controller's: the
    # controller copies the buffer's heat capacity and the heat pump's minimum times, which the two contribute.
    my_heatpump_config = MoreAdvancedHeatPumpHPLibConfig.preset_air_water(
        "MoreAdvancedHeatPumpHPLib"
    ).resolve(
        SizingContext(
            heating_load_in_watt=my_building_information.max_thermal_building_demand_in_watt,
            heating_reference_temperature_in_celsius=heating_reference_temperature_in_celsius,
        )
    )
    my_heatpump_config.with_domestic_hot_water_preparation = True

    my_simple_heat_water_storage_config = simple_water_storage.SimpleHotWaterStorageConfig.preset_buffer(
        "SimpleHotWaterStorage"
    )
    # The litres-per-kilowatt figure is per kind of generator, and the volume law reads the field,
    # so the option is set on the preset before the configuration is resolved.
    my_simple_heat_water_storage_config.sizing_option = (
        simple_water_storage.HotWaterStorageSizingEnum.SIZE_ACCORDING_TO_HEAT_PUMP
    )
    my_simple_heat_water_storage_config = my_simple_heat_water_storage_config.resolve(
        SizingContext(
            maximal_thermal_power_in_watt=concrete(my_heatpump_config.set_thermal_output_power_in_watt),
            technical_room_location=concrete(my_building_config.technical_room_location),
        )
    )

    # Build Heat Pump Controller for space heating
    my_heatpump_controller_sh_config = (
        MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig.preset_standard(
            "MoreAdvancedHeatPumpHPLibControllerSH"
        ).resolve(
            SizingContext(
                **MoreAdvancedHeatPumpHPLibConfig.minimum_time_facts(my_heatpump_config, SizingContext()),
                **simple_water_storage.SimpleHotWaterStorageConfig.sizing_facts(
                    my_simple_heat_water_storage_config, SizingContext()
                ),
                set_heating_temperature_in_celsius=set_heating_temperature_in_celsius,
                heat_distribution_system_type=my_hds_controller_information.heat_distribution_system_type,
            )
        )
    )
    my_heatpump_controller_sh_config.mode = hp_controller_mode

    my_heatpump_controller_sh = MoreAdvancedHeatPumpHPLibControllerSpaceHeating(
        config=my_heatpump_controller_sh_config, my_simulation_parameters=my_simulation_parameters
    )
    my_sim.add_component(my_heatpump_controller_sh, connect_automatically=True)

    my_heatpump_controller_dhw_config = (
        MoreAdvancedHeatPumpHPLibControllerDHWConfig.preset_standard(
            "HeatPumpControllerDHW"
        )
    )

    # Build Heat Pump Controller for dhw
    my_heatpump_controller_dhw = MoreAdvancedHeatPumpHPLibControllerDHW(
        config=my_heatpump_controller_dhw_config, my_simulation_parameters=my_simulation_parameters
    )
    my_sim.add_component(my_heatpump_controller_dhw, connect_automatically=True)

    # Build Heat Pump (for dhw and space heating)
    my_heatpump = MoreAdvancedHeatPumpHPLib(
        config=my_heatpump_config,
        my_simulation_parameters=my_simulation_parameters,
    )
    # Verknüpfung mit Luft als Umgebungswärmeqzuelle
    if my_heatpump.group_id in (1, 4):
        my_heatpump.connect_input(
            my_heatpump.TemperatureInputPrimary,
            my_weather.component_name,
            my_weather.DailyAverageOutsideTemperatures,
        )
    else:
        raise KeyError(
            "Wasser oder Sole als primäres Wärmeträgermedium muss über extra Wärmenetz-Modell noch bereitgestellt werden"
        )
    # Add to simulator
    my_sim.add_component(my_heatpump, connect_automatically=True)

    # DHW storage configs
    my_dhw_storage_config = simple_water_storage.SimpleDHWStorageConfig.preset_standard("DHWStorage").resolve(
        SizingContext(
            number_of_apartments=my_building_information.number_of_apartments,
            technical_room_location=concrete(my_building_config.technical_room_location),
        )
    )

    my_dhw_storage = simple_water_storage.SimpleDHWStorage(
        my_simulation_parameters=my_simulation_parameters, config=my_dhw_storage_config
    )

    my_sim.add_component(my_dhw_storage, connect_automatically=True)

    # Build Heat Water Storage
    my_simple_water_storage = simple_water_storage.SimpleHotWaterStorage(
        config=my_simple_heat_water_storage_config,
        my_simulation_parameters=my_simulation_parameters,
    )
    # Add to simulator
    my_sim.add_component(my_simple_water_storage, connect_automatically=True)

    # Build Heat Distribution System
    my_heat_distribution_system_config = (
        heat_distribution_system.HeatDistributionConfig.preset_building_derived("HeatDistributionSystem").resolve(
            SizingContext(
                water_mass_flow_rate_in_kg_per_second=my_hds_controller_information.water_mass_flow_rate_in_kg_per_second,
                emitter_design_load_in_watt=my_hds_controller_information.emitter_design_load_in_watt,
                emitter_design_supply_temperature_in_celsius=(
                    my_hds_controller_information.emitter_design_supply_temperature_in_celsius
                ),
                emitter_design_return_temperature_in_celsius=(
                    my_hds_controller_information.emitter_design_return_temperature_in_celsius
                ),
                conditioned_floor_area_in_m2=my_building_information.scaled_conditioned_floor_area_in_m2,
                heat_distribution_system_type=my_hds_controller_information.hds_controller_config.heating_system,
                heat_distribution_cooling_enabled=my_hds_controller_information.hds_controller_config.cooling_enabled,
            )
        )
    )
    my_heat_distribution_system = heat_distribution_system.HeatDistribution(
        config=my_heat_distribution_system_config,
        my_simulation_parameters=my_simulation_parameters,
    )
    # Add to simulator
    my_sim.add_component(my_heat_distribution_system, connect_automatically=True)

    # Build Electric Car(s)
    # How many cars there are is a property of the LPG result, not of any configuration, so the
    # occupancy is still what decides the count. Each car is then built from (parameters, config)
    # like every other component and finds its own driving profile through the repository.
    my_car_information = GenericCarInformation(my_occupancy_instance=my_occupancy)
    charging_station_set = ChargingStationSets.Charging_At_Home_with_11_kW

    # create all cars, each with a configuration of its own naming the profile it drives by
    my_cars: List[generic_car.Car] = []
    for idx, car_information_dict in enumerate(my_car_information.data_dict_for_car_component.values()):
        my_car_config = generic_car.CarConfig.for_household(
            name=car_information_dict["car_name"] + f"_{idx}",
            household_name=car_information_dict["household_name"],
            car_name=car_information_dict["car_name"],
        )
        my_car_config.occupancy_identity = my_occupancy_config.identity()
        my_cars.append(
            generic_car.Car(
                my_simulation_parameters=my_simulation_parameters,
                config=my_car_config,
            )
        )

    # Build Electric Vehicle Battery
    my_car_batteries: List[advanced_ev_battery_bslib.CarBattery] = []
    my_car_battery_controllers: List[controller_l1_generic_ev_charge.L1Controller] = []
    car_number = 1

    for car in my_cars:
        my_car_battery_config = advanced_ev_battery_bslib.CarBatteryConfig.preset_standard(
            f"CarBattery_{car_number}"
        )
        my_car_battery_config.source_weight = car.config.source_weight
        my_car_battery = advanced_ev_battery_bslib.CarBattery(
            my_simulation_parameters=my_simulation_parameters,
            config=my_car_battery_config,
        )
        my_car_batteries.append(my_car_battery)

        my_car_battery_controller_config = (
            controller_l1_generic_ev_charge.ChargingStationConfig.for_charging_station_set(
                f"L1EVChargeControl_{car_number}", charging_station_set=charging_station_set
            )
        )
        my_car_battery_controller_config.source_weight = car.config.source_weight
        if car_surplus_charging:
            # lower threshold for soc of car battery in clever case. This enables more surplus charging
            my_car_battery_controller_config.battery_set_soc = 0.4
        else:
            my_car_battery_controller_config.battery_set_soc = 1.0

        my_car_battery_controller = controller_l1_generic_ev_charge.L1Controller(
            my_simulation_parameters=my_simulation_parameters,
            config=my_car_battery_controller_config,
        )
        my_car_battery_controllers.append(my_car_battery_controller)

        car_number += 1
    # Make car component connections
    for car, car_battery, car_battery_controller in zip(my_cars, my_car_batteries, my_car_battery_controllers):
        car_battery_controller.connect_only_predefined_connections(car)
        car_battery_controller.connect_only_predefined_connections(car_battery)
        car_battery.connect_only_predefined_connections(car_battery_controller)
        # the car takes its electricity from its battery
        car.connect_only_predefined_connections(car_battery)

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
                household_electricity_consumption_in_kwh_per_year=(
                    loadprofilegenerator_utsp_connector.UtspLpgConnectorConfig.household_electricity_facts(
                        my_occupancy_config,
                        ContributionContext(
                            simulation_year=my_simulation_parameters.year,
                            simulation_repository=my_sim.simulation_repository,
                        ),
                    )["household_electricity_consumption_in_kwh_per_year"]
                ),
                pv_peak_power_in_watt=(concrete(my_photovoltaic_system_config.power_in_watt),),
                technical_room_location=concrete(my_building_config.technical_room_location),
            )
        )
        my_advanced_battery = advanced_battery_bslib.Battery(
            my_simulation_parameters=my_simulation_parameters,
            config=my_advanced_battery_config,
        )
        # -----------------------------------------------------------------------------------------------------------------
        # connect Electric Vehicle
        for car, car_battery, car_battery_controller in zip(my_cars, my_car_batteries, my_car_battery_controllers):
            car_battery_controller.connect_only_predefined_connections(my_electricity_controller)
            if car_surplus_charging:
                my_electricity_controller.add_component_input_and_connect(
                    source_object_name=car_battery_controller.component_name,
                    source_component_output=car_battery_controller.BatteryChargingPowerToEMS,
                    source_load_type=lt.LoadTypes.ELECTRICITY,
                    source_unit=lt.Units.WATT,
                    source_tags=[
                        lt.ComponentType.CAR_BATTERY,
                        lt.InandOutputType.ELECTRICITY_CONSUMPTION_EMS_CONTROLLED,
                    ],
                    source_weight=5,
                )
                electricity_target = my_electricity_controller.add_component_output(
                    source_output_name=f"ElectricityToOrFromGridOf{car_battery_controller.get_classname()}_",
                    source_tags=[
                        lt.ComponentType.CAR_BATTERY,
                        lt.InandOutputType.ELECTRICITY_TARGET,
                    ],
                    source_component_class=car_battery_controller.get_classname(),
                    source_weight=5,
                    source_load_type=lt.LoadTypes.ELECTRICITY,
                    source_unit=lt.Units.WATT,
                    output_description="Target electricity for battery of electric car.",
                )
                car_battery_controller.connect_dynamic_input(
                    input_fieldname=controller_l1_generic_ev_charge.L1Controller.ElectricityTargetFromEMS,
                    src_object=electricity_target,
                )
            else:
                # car is normal consumer and won't receive surplus energy for extra charging
                my_electricity_controller.add_component_input_and_connect(
                    source_object_name=car_battery_controller.component_name,
                    source_component_output=car_battery_controller.BatteryChargingPowerToEMS,
                    source_load_type=lt.LoadTypes.ELECTRICITY,
                    source_unit=lt.Units.WATT,
                    source_tags=[
                        lt.InandOutputType.ELECTRICITY_CONSUMPTION_UNCONTROLLED,
                    ],
                    source_weight=999,
                )

        # -----------------------------------------------------------------------------------------------------------------
        # Offer the surplus to the battery's L1 controller, which commands the battery
        electricity_offer_to_battery_in_watt = my_electricity_controller.add_component_output(
            source_output_name="ChargingPowerForBattery_",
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
        # Add Remaining Components to Simulator
        # add cars to components
        for car, car_battery, car_battery_controller in zip(my_cars, my_car_batteries, my_car_battery_controllers):
            # add to simulator
            my_sim.add_component(car)
            my_sim.add_component(car_battery)
            my_sim.add_component(car_battery_controller)

        # the meter reads every electricity port by its role, the battery's too, never the energy manager's balance
        my_sim.add_component(my_electricity_meter, connect_automatically=True)
        my_sim.add_component(my_battery_controller)
        my_sim.add_component(my_advanced_battery)
        # The energy manager raises the room thermostat's heating set point on a PV surplus.
        my_room_thermostat.connect_only_predefined_connections(my_electricity_controller)
        my_sim.add_component(my_electricity_controller, connect_automatically=True)

    # without an energy manager the meter reads every electricity port all the same
    else:
        for car, car_battery, car_battery_controller in zip(my_cars, my_car_batteries, my_car_battery_controllers):
            # add to simulator
            my_sim.add_component(car)
            my_sim.add_component(car_battery)
            my_sim.add_component(car_battery_controller)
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
        further_result_folder_description = (
            f"{car_surplus_charging}_{my_config.energy_system_config_.use_battery_and_ems}"  # "default_config"
        )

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
