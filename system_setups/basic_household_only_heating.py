"""Shows a single household with only heating."""

from typing import Optional, Any
from hisim.simulator import SimulationParameters
from hisim.config import SizingContext, concrete
from hisim.components import heating_curve
from hisim.components import room_thermostat
from hisim.components import (
    electricity_meter,
    gas_meter,
    heat_distribution_system,
    loadprofilegenerator_utsp_connector,
    simple_water_storage,
)
from hisim.components import weather
from hisim.components import building
from hisim.components import generic_boiler
from hisim.setup_rules.kinds import SetupKind
from hisim.loadtypes import HeatDistributionSystemType


__authors__ = "Maximilian Hillen"
__copyright__ = "Copyright 2021-2022, FZJ-IEK-3"
__credits__ = ["Noah Pflugradt"]
__license__ = "MIT"
__version__ = "1.0"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"


def setup_function(my_sim: Any, my_simulation_parameters: Optional[SimulationParameters] = None) -> None:
    """Gas heater + buffer storage.

    This setup function emulates an household including
    the basic components. Here the residents have their
    heating needs covered by a gas heater and a heating
    water storage. The controller_l2_ems controls according
    to the storage tempreature the gas heater.

    - Simulation Parameters
    - Components
        - Occupancy (Residents' Demands)
        - Weather
        - GasHeater and its controller
        - HeatingStorage
        - Heat distribution system and its controller
        - Electricity meter
        - Gas meter
    """
    my_sim.declare_setup_kind(SetupKind.RESIDENTIAL)

    # =================================================================================================================================
    # Set System Parameters

    # Set simulation parameters
    year = 2021
    seconds_per_timestep = 60 * 15
    heating_reference_temperature_in_celsius = -12.2

    # =================================================================================================================================
    # Build Components

    # Build Simulation Parameters
    if my_simulation_parameters is None:
        my_simulation_parameters = SimulationParameters.full_year_with_only_plots(
            year=year, seconds_per_timestep=seconds_per_timestep
        )
    my_sim.set_simulation_parameters(my_simulation_parameters)

    # Build Building. The weather config comes first because the building config copies its identity
    # (weather_identity); the weather component itself is added further down.
    my_weather_config = weather.WeatherConfig.preset_aachen("Weather")
    my_building_config = building.BuildingConfig.preset_german_single_family_home("Building")
    my_building_config.weather_identity = my_weather_config.identity()
    # The design outside temperature is the weather's, not the building's: the building reads
    # it as a sized field, so it is resolved before the component is built.
    my_building_config = my_building_config.resolve(
        SizingContext(
            heating_reference_temperature_in_celsius=(
                my_weather_config.heating_reference_temperature_in_celsius
            )
        )
    )
    my_building = building.Building(
        config=my_building_config,
        my_simulation_parameters=my_simulation_parameters,
    )
    my_building_model_parameters = my_building.model_parameters

    # Build the room thermostat, the L2 controller that owns the room band the building, the heating curve and the
    # emitters read
    my_room_thermostat = room_thermostat.RoomThermostat(
        my_simulation_parameters=my_simulation_parameters,
        config=room_thermostat.RoomThermostatConfig.preset_reference_band("RoomThermostat"),
    )

    # Build occupancy
    my_occupancy_config = loadprofilegenerator_utsp_connector.UtspLpgConnectorConfig.preset_couple_both_at_work("UTSPConnector")
    my_occupancy = loadprofilegenerator_utsp_connector.UtspLpgConnector(
        config=my_occupancy_config, my_simulation_parameters=my_simulation_parameters
    )

    # Build Weather
    my_weather = weather.Weather(
        config=my_weather_config,
        my_simulation_parameters=my_simulation_parameters,
    )

    # Build Heat Distribution. Every fact the controller sizes from is the building's own, so that
    # the context here says exactly what the building contributes -- except the design outside
    # temperature, which the weather owns and the building itself reads (D-21). That is also the one
    # number this setup does not take from the fact: it has always run its heating curve against
    # -12.2 °C while the place is stated at -7.0 °C, and that is an assignment on top of the sized
    # configuration rather than a different fact, so a recorded twin writes it as the override it is
    # instead of claiming a law produced it.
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
    my_heat_distribution_controller_config.heating_system = HeatDistributionSystemType.RADIATOR

    my_heat_distribution_controller = heat_distribution_system.HeatDistributionController(
        my_simulation_parameters=my_simulation_parameters,
        config=my_heat_distribution_controller_config,
    )
    my_hds_controller_information = heat_distribution_system.HeatDistributionControllerInformation(
        config=my_heat_distribution_controller_config
    )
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

    # Build Gas Heater
    my_gas_heater_config = generic_boiler.GenericBoilerConfig.preset_condensing_gas_12kw("CondensingGasBoiler")
    my_gas_heater = generic_boiler.GenericBoiler(
        config=my_gas_heater_config,
        my_simulation_parameters=my_simulation_parameters,
    )
    my_gas_heater_controller_config = generic_boiler.GenericBoilerControllerConfig.preset_modulating(
        "ModulatingBoilerController"
    ).resolve(
        SizingContext(
            minimal_thermal_power_in_watt=concrete(my_gas_heater_config.minimal_thermal_power_in_watt),
            maximal_thermal_power_in_watt=concrete(my_gas_heater_config.maximal_thermal_power_in_watt),
        )
    )
    my_gas_heater_controller = generic_boiler.GenericBoilerController(
        my_simulation_parameters=my_simulation_parameters,
        config=my_gas_heater_controller_config,
    )

    # Build Storage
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

    # Build Meters
    # Both meters exist for the sake of the KPI layer, which derives every energy-balance
    # figure from a meter rather than from the components themselves. Without the electricity
    # meter the grid exchange is unknown, the self-sufficiency chain in kpi_preparation.py has
    # nothing to work from, and the run dies in post-processing.
    my_electricity_meter = electricity_meter.ElectricityMeter(
        my_simulation_parameters=my_simulation_parameters,
        config=electricity_meter.ElectricityMeterConfig.preset_standard("ElectricityMeter"),
    )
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

    # The building reads the heat the distribution system delivers (ThermalPowerDelivered); without it the boiler
    # heats a buffer whose heat reaches no room.
    my_building.connect_only_predefined_connections(
        my_weather, my_occupancy, my_heat_distribution_system, my_room_thermostat
    )
    # The building reads the standby heat the buffer releases into its heated zone (HeatToHeatedZoneInWatt), which is
    # 0 in every step while the buffer stands in an unheated cellar; a run refuses that output unread.
    my_building.connect_with_dynamic_connections_list(
        my_building.get_dynamic_default_connections(my_simple_water_storage)
    )

    # =================================================================================================================================
    # Add Components to Simulation Parameters

    my_sim.add_component(my_gas_heater_controller, connect_automatically=True)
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
    # The curve runs against this setup's own design day, not the place's: see the comment above.
    my_heating_curve_config.heating_reference_temperature_in_celsius = heating_reference_temperature_in_celsius
    my_heating_curve = heating_curve.HeatingCurveController(
        my_simulation_parameters=my_simulation_parameters, config=my_heating_curve_config
    )
    my_sim.add_component(my_room_thermostat)
    my_sim.add_component(my_heating_curve, connect_automatically=True)
    # The building reads the heating season: its theoretical demand heats only in the heating season and cools only
    # outside it.
    my_building.connect_input(my_building.HeatingSeason, my_heating_curve.component_name, my_heating_curve.HeatingSeason)
    my_sim.add_component(my_heat_distribution_system, connect_automatically=True)
    my_sim.add_component(my_simple_water_storage, connect_automatically=True)
    my_sim.add_component(my_gas_heater, connect_automatically=True)
    my_sim.add_component(my_building)
    my_sim.add_component(my_weather)
    my_sim.add_component(my_occupancy)
    # Both meters are wired by their own default connections and nothing else. Feeding a meter
    # explicitly *and* registering it automatically is how household_gas_solar_thermal came to
    # count the occupancy's electricity twice (P3 finding F-4): the simulator does not
    # de-duplicate two feeds of one source, so the sum is genuinely taken twice.
    my_sim.add_component(my_electricity_meter, connect_automatically=True)
    my_sim.add_component(my_gas_meter, connect_automatically=True)
