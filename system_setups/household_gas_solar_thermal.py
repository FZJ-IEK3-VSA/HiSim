"""Household setup with gas boiler and solar thermal system for DHW.

This setup function wires a single-family home with a gas condensing boiler,
a solar thermal collector array, DHW storage, and the standard building/occupancy/weather
models. Residents' electricity, hot-water, and space-heating demands are met by the
gas boiler with solar thermal as the primary DHW heat source.
"""

from typing import Optional, Any
from hisim.building_sizer_utils.interface_configs import archetype_config
from hisim.building_sizer_utils.interface_configs.modular_household_config import (
    ModularHouseholdConfig,
    read_in_configs,
)
from hisim.simulator import SimulationParameters
from hisim.config import SizingContext, concrete
from hisim.components import heating_curve
from hisim.components import room_thermostat
from hisim.components import (
    gas_meter,
    generic_boiler,
    heat_distribution_system,
    loadprofilegenerator_utsp_connector,
    simple_water_storage,
    solar_thermal_system,
)
from hisim.components import weather
from hisim.components import building
from hisim.components import electricity_meter
from hisim import log
from hisim.setup_rules.kinds import SetupKind


__authors__ = "Kristina Dabrock"
__copyright__ = "Copyright 2021, the House Infrastructure Project"
__credits__ = ["Kristina Dabrock"]
__license__ = "MIT"
__version__ = "0.1"
__maintainer__ = "Kristina Dabrock"
__email__ = "k.dabrock@fz-juelich.de"
__status__ = "development"


def setup_function(
    my_sim: Any,
    my_simulation_parameters: Optional[SimulationParameters] = None,
) -> None:  # noqa: too-many-statements
    """Basic household system setup.

    This setup function emulates an household including the basic components. Here the residents have their
    electricity and warm water and heating needs covered by the solar thermal system and a gas boiler.
    Furthermore, a DHW storage is installed.

    - Simulation Parameters
    - Components
        - Occupancy (Residents' Demands)
        - Weather
        - SolarThermalSystem
        - SolarThermalSystemController
        - Building
        - Gas Heater
        - Gas Heater Controller
        - Heat Distribution System
        - Heat Distribution Controller
        - DHW Water Storage
    """
    my_sim.declare_setup_kind(SetupKind.RESIDENTIAL)

    # =================================================================================================================================
    # Set System Parameters
    year = 2021
    seconds_per_timestep = 60 * 15

    # try reading energ system and archetype configs
    my_config = read_in_configs(my_sim.my_module_config)
    if my_config is None:
        my_config = ModularHouseholdConfig().get_default_config_for_household_gas_solar_thermal()
        log.warning(
            "No modular household config was given. Using the gas and solar thermal household default config instead."
        )
    assert my_config.energy_system_config_ is not None
    arche_type_config_ = my_config.resolved_archetype_config()
    if (
        arche_type_config_.weather_location != weather.LocationEnum.AACHEN.name
        or arche_type_config_.building_code != archetype_config.ArcheTypeConfig.GERMAN_REFERENCE_BUILDING_CODE
    ):
        raise ValueError(
            "household_gas_solar_thermal hardcodes Aachen weather and the German reference single-family house "
            f"({archetype_config.ArcheTypeConfig.GERMAN_REFERENCE_BUILDING_CODE}); got weather_location="
            f"{arche_type_config_.weather_location!r} and building_code={arche_type_config_.building_code!r}. "
            "Use household_gas_solar_thermal_building_sizer for other locations or archetypes."
        )

    # Set Simulation Parameters
    if my_simulation_parameters is None:
        my_simulation_parameters = SimulationParameters.full_year_with_only_plots(
            year=year, seconds_per_timestep=seconds_per_timestep
        )

        # TODO: Set postprocessing options

    my_sim.set_simulation_parameters(my_simulation_parameters)

    # =================================================================================================================================
    # Build Components

    # Set Building (scale building according to total base area and not absolute floor area)
    number_of_apartments = arche_type_config_.number_of_dwellings_per_building

    # =================================================================================================================================
    # Build Basic Components

    # Building
    # The weather config is created first: the building and PV configs copy its identity
    # (weather_identity) and must have it before those components are built. The weather
    # component itself is still added further down, so the simulator's component order is unchanged.
    my_weather_config = weather.WeatherConfig.preset_aachen("Weather")

    my_building_config = building.BuildingConfig.preset_german_single_family_home("Building")
    my_building_config.weather_identity = my_weather_config.identity()
    # The building holds as many apartments as the archetype has dwellings, like the sizer setups:
    # the DHW storage is sized from the building's count, the collector and the boiler from this one.
    my_building_config.number_of_apartments = number_of_apartments
    # The design outside temperature is the weather's, not the building's: the building reads
    # it as a sized field, so it is resolved before the archetype lookup runs on the config.
    my_building_config = my_building_config.resolve(
        SizingContext(
            heating_reference_temperature_in_celsius=(
                my_weather_config.heating_reference_temperature_in_celsius
            )
        )
    )
    my_building_model_parameters = building.BuildingModelParameters(config=my_building_config)

    # Build the room thermostat, the L2 controller that owns the room band the building, the heating curve and the
    # emitters read
    my_room_thermostat = room_thermostat.RoomThermostat(
        my_simulation_parameters=my_simulation_parameters,
        config=room_thermostat.RoomThermostatConfig.preset_reference_band("RoomThermostat"),
    )
    my_building = building.Building(
        config=my_building_config,
        my_simulation_parameters=my_simulation_parameters,
    )

    # Occupancy
    my_occupancy_config = loadprofilegenerator_utsp_connector.UtspLpgConnectorConfig.preset_couple_both_at_work("UTSPConnector")
    my_occupancy = loadprofilegenerator_utsp_connector.UtspLpgConnector(
        config=my_occupancy_config,
        my_simulation_parameters=my_simulation_parameters,
    )

    # Weather
    my_weather = weather.Weather(
        config=my_weather_config,
        my_simulation_parameters=my_simulation_parameters,
    )

    # Heat Distribution Controller
    my_heat_distribution_controller_config = (
        heat_distribution_system.HeatDistributionControllerConfig.preset_building_derived(
            "HeatDistributionController"
        ).resolve(
            SizingContext(
                generator_design_supply_class=generic_boiler.GenericBoilerConfig.DESIGN_SUPPLY_CLASS,
                heating_load_in_watt=my_building_model_parameters.max_thermal_building_demand_in_watt,
                conditioned_floor_area_in_m2=my_building_model_parameters.scaled_conditioned_floor_area_in_m2,
                heating_reference_temperature_in_celsius=(
                    my_weather_config.heating_reference_temperature_in_celsius
                ),
                set_heating_temperature_in_celsius=my_room_thermostat.config.set_heating_temperature_in_celsius,
            )
        )
    )

    my_heat_distribution_controller = heat_distribution_system.HeatDistributionController(
        my_simulation_parameters=my_simulation_parameters,
        config=my_heat_distribution_controller_config,
    )
    my_hds_controller_information = heat_distribution_system.HeatDistributionControllerInformation(
        config=my_heat_distribution_controller_config
    )

    # Gas Heater (for space heating and DHW) - Component
    my_gas_heater_config = generic_boiler.GenericBoilerConfig.preset_condensing_gas("CondensingGasBoiler").resolve(
        SizingContext(
            heating_load_in_watt=my_building_model_parameters.max_thermal_building_demand_in_watt,
            number_of_apartments=number_of_apartments,
        )
    )
    my_gas_heater = generic_boiler.GenericBoiler(
        config=my_gas_heater_config,
        my_simulation_parameters=my_simulation_parameters,
    )

    # Gas Heater (for space heating and DHW) - Controller
    my_gas_heater_controller_config = generic_boiler.GenericBoilerControllerConfig.preset_modulating(
        "ModulatingBoilerController"
    ).resolve(
        SizingContext(
            minimal_thermal_power_in_watt=concrete(my_gas_heater_config.minimal_thermal_power_in_watt),
            maximal_thermal_power_in_watt=concrete(my_gas_heater_config.maximal_thermal_power_in_watt),
        )
    )
    my_gas_heater_controller_config.with_domestic_hot_water_preparation = True
    my_gas_heater_controller = generic_boiler.GenericBoilerController(
        my_simulation_parameters=my_simulation_parameters,
        config=my_gas_heater_controller_config,
    )

    # Heat Water Storage
    my_simple_heat_water_storage_config = simple_water_storage.SimpleHotWaterStorageConfig.preset_buffer(
        "SimpleHotWaterStorage"
    )
    # The litres-per-kilowatt figure is per kind of generator, and the volume law reads the field,
    # so the option is set on the preset before the configuration is resolved.
    my_simple_heat_water_storage_config.sizing_option = (
        simple_water_storage.HotWaterStorageSizingEnum.SIZE_ACCORDING_TO_GAS_HEATER
    )
    my_simple_heat_water_storage_config = my_simple_heat_water_storage_config.resolve(
        SizingContext(
            maximal_thermal_power_in_watt=concrete(my_gas_heater_config.maximal_thermal_power_in_watt),
            technical_room_location=concrete(my_building_config.technical_room_location),
        )
    )

    my_simple_water_storage = simple_water_storage.SimpleHotWaterStorage(
        config=my_simple_heat_water_storage_config,
        my_simulation_parameters=my_simulation_parameters,
    )

    # Heat Distribution System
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
                conditioned_floor_area_in_m2=my_building_model_parameters.scaled_conditioned_floor_area_in_m2,
                heat_distribution_system_type=my_hds_controller_information.hds_controller_config.heating_system,
                heat_distribution_cooling_enabled=my_hds_controller_information.hds_controller_config.cooling_enabled,
            )
        )
    )
    my_heat_distribution_system = heat_distribution_system.HeatDistribution(
        config=my_heat_distribution_system_config,
        my_simulation_parameters=my_simulation_parameters,
    )

    # Solar thermal for DHW
    my_solar_thermal_system_config = solar_thermal_system.SolarThermalSystemConfig.preset_flat_plate(
        "SolarThermalSystem"
    ).resolve(SizingContext(number_of_apartments=number_of_apartments))
    my_solar_thermal_system = solar_thermal_system.SolarThermalSystem(
        config=my_solar_thermal_system_config,
        my_simulation_parameters=my_simulation_parameters,
    )

    # Gas Heater (for DHW) - Controller
    my_solar_thermal_system_controller_config = (
        solar_thermal_system.SolarThermalSystemControllerConfig.preset_standard("SolarThermalSystemController")
    )

    my_solar_thermal_system_controller = solar_thermal_system.SolarThermalSystemController(
        my_simulation_parameters=my_simulation_parameters,
        config=my_solar_thermal_system_controller_config,
    )

    # DHW Storage
    my_dhw_storage_config = simple_water_storage.SimpleDHWStorageConfig.preset_standard("DHWStorage").resolve(
        SizingContext(
            number_of_apartments=my_building_model_parameters.number_of_apartments,
            technical_room_location=concrete(my_building_config.technical_room_location),
        )
    )

    my_dhw_storage = simple_water_storage.SimpleDHWStorage(
        my_simulation_parameters=my_simulation_parameters,
        config=my_dhw_storage_config,
    )

    # Electricity Meter
    my_electricity_meter = electricity_meter.ElectricityMeter(
        my_simulation_parameters=my_simulation_parameters,
        config=electricity_meter.ElectricityMeterConfig.preset_standard("ElectricityMeter"),
    )

    # Gas Meter
    my_gas_meter = gas_meter.GasMeter(
        my_simulation_parameters=my_simulation_parameters,
        # The meter measures what the boiler burns, so the carrier is a fact and not a
        # second statement of the same thing.
        config=gas_meter.GasMeterConfig.preset_standard("GasMeter").resolve(
            SizingContext(energy_carrier=my_gas_heater_config.energy_carrier)
        ),
    )

    # =================================================================================================================================
    # Connect Component Inputs with Outputs

    # The occupancy is not fed to the electricity meter here. The meter declares that exact
    # connection itself (electricity_meter.py, get_default_connections_from_utsp_occupancy) and is
    # registered with connect_automatically below, so wiring it by hand as well fed one source into
    # one meter twice -- and hisim/simulator.py does not de-duplicate, so the sum really was taken
    # twice. That is what made the relative electricity demand exceed 100 % and stopped the KPI run.

    my_dhw_storage.connect_input(
        my_dhw_storage.WaterConsumption,
        my_occupancy.component_name,
        my_occupancy.WaterConsumption,
    )

    # Connect the solar thermal collector to the secondary coil, the lower solar coil of the cylinder
    my_dhw_storage.connect_input(
        my_dhw_storage.WaterTemperatureFromSecondaryHeatGenerator,
        my_solar_thermal_system.component_name,
        my_solar_thermal_system.WaterTemperatureOutput,
    )
    my_dhw_storage.connect_input(
        my_dhw_storage.WaterMassFlowRateFromSecondaryHeatGenerator,
        my_solar_thermal_system.component_name,
        my_solar_thermal_system.WaterMassFlowOutput,
    )

    # Connect the boiler to the primary coil
    my_dhw_storage.connect_input(
        my_dhw_storage.WaterTemperatureFromHeatGenerator,
        my_gas_heater.component_name,
        my_gas_heater.WaterOutputTemperatureDhw,
    )
    my_dhw_storage.connect_input(
        my_dhw_storage.WaterMassFlowRateFromHeatGenerator,
        my_gas_heater.component_name,
        my_gas_heater.WaterOutputMassFlowDhw,
    )

    my_building.connect_only_predefined_connections(my_weather, my_occupancy)
    # =================================================================================================================================
    # Add Components to Simulation Parameters

    my_sim.add_component(my_building, connect_automatically=True)
    my_sim.add_component(my_occupancy)
    my_sim.add_component(my_weather)
    my_sim.add_component(my_heat_distribution_system, connect_automatically=True)
    my_sim.add_component(my_heat_distribution_controller, connect_automatically=True)

    # Build the heating curve, the L2 controller that sends the supply temperature and the heating season to the
    # generator's controller and the heat distribution controller
    my_heating_curve_config = heating_curve.HeatingCurveControllerConfig.preset_building_derived(
        "HeatingCurveController"
    ).resolve(
        SizingContext(
            heating_load_in_watt=my_building_model_parameters.max_thermal_building_demand_in_watt,
            conditioned_floor_area_in_m2=my_building_model_parameters.scaled_conditioned_floor_area_in_m2,
            heating_reference_temperature_in_celsius=my_weather_config.heating_reference_temperature_in_celsius,
            set_heating_temperature_in_celsius=my_room_thermostat.config.set_heating_temperature_in_celsius,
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
    my_sim.add_component(my_room_thermostat)
    my_sim.add_component(my_heating_curve, connect_automatically=True)
    # The temperature the cylinder loses its standby heat to, from the building it stands in
    my_dhw_storage.connect_only_predefined_connections(my_building, my_weather)
    my_sim.add_component(my_dhw_storage, connect_automatically=False)
    my_sim.add_component(my_simple_water_storage, connect_automatically=True)
    my_sim.add_component(my_electricity_meter, connect_automatically=True)
    my_sim.add_component(my_gas_heater, connect_automatically=True)
    my_sim.add_component(my_gas_heater_controller, connect_automatically=True)
    my_sim.add_component(my_gas_meter, connect_automatically=True)
    my_sim.add_component(my_solar_thermal_system, connect_automatically=True)
    my_sim.add_component(my_solar_thermal_system_controller, connect_automatically=True)
