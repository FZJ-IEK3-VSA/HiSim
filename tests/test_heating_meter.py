"""Test for heating meter component."""

import os
from pathlib import Path
import json
from typing import Optional
import pytest
import numpy as np
import hisim.simulator as sim
from hisim.simulator import SimulationParameters
from hisim.config import SizingContext, concrete
from hisim.components import heating_curve
from hisim.components import room_thermostat
from hisim.components import loadprofilegenerator_utsp_connector
from hisim.components import weather
from hisim.components import (
    building,
    electricity_meter,
    heating_meter,
    simple_water_storage,
    heat_distribution_system,
    generic_pv_system,
)
from hisim.components.more_advanced_heat_pump.cycling import CompressorControl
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
from hisim import utils
from hisim import loadtypes as lt

from hisim.postprocessingoptions import PostProcessingOptions
from hisim.postprocessing.kpi_computation.kpi_address import KpiFinder
from hisim.setup_rules.kinds import SetupKind


# PATH and FUNC needed to build simulator, PATH is fake
PATH: str = "../system_setups/household_for_test_gas_meter.py"


@utils.measure_execution_time
@pytest.mark.extendedbase
def test_house(
    my_simulation_parameters: Optional[SimulationParameters] = None,
) -> None:  # noqa: too-many-statements
    """Run a household simulation with a heating meter and verify heat-consumption KPIs.

    Builds a full household system (building, heat pump, heat distribution system,
    hot-water and DHW storages, PV, electricity meter, and heating meter), runs the
    simulation, and asserts that the heating meter's total heat consumption matches
    the heat distribution system output (within 5% relative tolerance) and that
    OPEX costs and CO2 footprint KPIs are non-negative.

    Args:
        my_simulation_parameters: Optional simulation parameters. If None, a
            one-day simulation for 2021 with hourly timesteps is used, with CSV
            export and KPI computation enabled.
    """

    # =========================================================================================================================================================
    # System Parameters

    # Set Simulation Parameters
    year = 2021
    seconds_per_timestep = 60 * 60

    # =========================================================================================================================================================
    # Build Components

    # Build Simulation Parameters
    if my_simulation_parameters is None:
        my_simulation_parameters = SimulationParameters.one_day_only(
            year=year, seconds_per_timestep=seconds_per_timestep
        )

        my_simulation_parameters.post_processing_options.append(PostProcessingOptions.EXPORT_TO_CSV)
        my_simulation_parameters.post_processing_options.append(PostProcessingOptions.COMPUTE_KPIS)
        my_simulation_parameters.post_processing_options.append(PostProcessingOptions.WRITE_KPIS_TO_JSON)
        my_simulation_parameters.logging_level = 3

    # this part is copied from hisim_main
    # Build Simulator
    path_to_be_added = str(Path(PATH).resolve().parent)

    my_sim: sim.Simulator = sim.Simulator(
        module_directory=path_to_be_added,
        my_simulation_parameters=my_simulation_parameters,
        module_filename="household_for_test_heating_meter",
    )
    my_sim.declare_setup_kind(SetupKind.DEMO)
    my_sim.set_simulation_parameters(my_simulation_parameters)
    # Set some parameters
    heating_reference_temperature_in_celsius: float = -7.0

    # Build Weather
    my_weather_config = weather.WeatherConfig.preset_aachen("Weather")
    my_weather = weather.Weather(config=my_weather_config, my_simulation_parameters=my_simulation_parameters)

    # Build PV
    my_photovoltaic_system_config = generic_pv_system.PVSystemConfig.preset_rooftop("PVSystem").resolve(
        SizingContext(
            roof_area_in_m2=120,
            weather_identity=my_weather_config.identity(),
            technical_room_location=lt.InstallationLocation.UNHEATED_SPACE,
        )
    )
    my_photovoltaic_system = generic_pv_system.PVSystem(
        config=my_photovoltaic_system_config,
        my_simulation_parameters=my_simulation_parameters,
    )

    # Build Building
    my_building_config = building.BuildingConfig.preset_german_single_family_home("Building")
    my_building_config.weather_identity = my_weather_config.identity()
    # The design outside temperature is the weather's, not the building's: the building reads
    # it as a sized field (D-21), so it is resolved before the component is built.
    my_building_config = my_building_config.resolve(
        SizingContext(heating_reference_temperature_in_celsius=heating_reference_temperature_in_celsius)
    )
    my_building = building.Building(config=my_building_config, my_simulation_parameters=my_simulation_parameters)
    my_building_model_parameters = building.BuildingModelParameters(config=my_building_config)

    # Build the room thermostat, the L2 controller that owns the room band the building, the heating curve and the
    # emitters read
    my_room_thermostat = room_thermostat.RoomThermostat(
        my_simulation_parameters=my_simulation_parameters,
        config=room_thermostat.RoomThermostatConfig.preset_reference_band("RoomThermostat"),
    )

    # Occupancy
    my_occupancy_config = loadprofilegenerator_utsp_connector.UtspLpgConnectorConfig.preset_couple_both_at_work("UTSPConnector")
    my_occupancy = loadprofilegenerator_utsp_connector.UtspLpgConnector(
        config=my_occupancy_config, my_simulation_parameters=my_simulation_parameters
    )

    # Build Heat Distribution Controller
    my_heat_distribution_controller_config = (
        heat_distribution_system.HeatDistributionControllerConfig.preset_building_derived(
            "HeatDistributionController"
        ).resolve(
            SizingContext(
                generator_design_supply_class=MoreAdvancedHeatPumpHPLibConfig.DESIGN_SUPPLY_CLASS,
                heating_load_in_watt=my_building_model_parameters.max_thermal_building_demand_in_watt,
                conditioned_floor_area_in_m2=my_building_model_parameters.scaled_conditioned_floor_area_in_m2,
                heating_reference_temperature_in_celsius=heating_reference_temperature_in_celsius,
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
    # Build Heat Distribution System
    my_heat_distribution_system_config = (
        heat_distribution_system.HeatDistributionConfig.preset_building_derived("HeatDistributionSystem").resolve(
            SizingContext(
                water_mass_flow_rate_in_kg_per_second=my_hds_controller_information.water_mass_flow_rate_in_kg_per_second,
                emitter_design_load_in_watt=my_hds_controller_information.emitter_design_load_in_watt,
                emitter_design_supply_temperature_in_celsius=my_hds_controller_information.emitter_design_supply_temperature_in_celsius,
                emitter_design_return_temperature_in_celsius=my_hds_controller_information.emitter_design_return_temperature_in_celsius,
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

    # Build the heat pump's config first: the buffer storage below is sized from the heat
    # pump's rated thermal output, not from the building's heating load.
    my_heatpump_config = MoreAdvancedHeatPumpHPLibConfig.preset_air_water(
        "MoreAdvancedHeatPumpHPLib"
    )
    # The preset sizes both fields from the building; this setup states the machine instead,
    # because the buffer volume asserted below is the one an 8 kW machine gets.
    my_heatpump_config.set_thermal_output_power_in_watt = 8000.0
    my_heatpump_config.heating_rod_rated_electrical_power_in_watt = 8000.0
    my_heatpump_config.compressor_control = CompressorControl.INVERTER
    my_heatpump_config.minimum_thermal_output_power_in_watt = 1800.0
    my_heatpump_config.massflow_nominal_secondary_side_in_kg_per_s = 0.333
    my_heatpump_config.heating_reference_temperature_in_celsius = -7.0
    my_heatpump_config.with_domestic_hot_water_preparation = True

    # Build Heat Water Storage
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
    my_simple_hot_water_storage = simple_water_storage.SimpleHotWaterStorage(
        config=my_simple_heat_water_storage_config,
        my_simulation_parameters=my_simulation_parameters,
    )

    # Build Heat Pump Controller for space heating
    my_heatpump_controller_sh_config = (
        MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig.preset_standard(
            "MoreAdvancedHeatPumpHPLibControllerSH"
        ).resolve(
            SizingContext(
                set_heating_temperature_in_celsius=my_room_thermostat.config.set_heating_temperature_in_celsius,
                heat_distribution_system_type=my_hds_controller_information.heat_distribution_system_type,
            )
        )
    )

    my_heatpump_controller_space_heating = (
        MoreAdvancedHeatPumpHPLibControllerSpaceHeating(
            config=my_heatpump_controller_sh_config, my_simulation_parameters=my_simulation_parameters
        )
    )

    # Build Heat Pump Controller for dhw
    my_heatpump_controller_dhw_config = (
        MoreAdvancedHeatPumpHPLibControllerDHWConfig.preset_standard(
            "HeatPumpControllerDHW"
        )
    )

    my_heatpump_controller_dhw = MoreAdvancedHeatPumpHPLibControllerDHW(
        config=my_heatpump_controller_dhw_config, my_simulation_parameters=my_simulation_parameters
    )

    # Build Heat Pump
    my_heatpump = MoreAdvancedHeatPumpHPLib(
        config=my_heatpump_config,
        my_simulation_parameters=my_simulation_parameters,
    )

    # Build DHW Storage
    my_dhw_storage_config = simple_water_storage.SimpleDHWStorageConfig.preset_standard("DHWStorage").resolve(
        SizingContext(
            number_of_apartments=my_building_model_parameters.number_of_apartments,
            technical_room_location=concrete(my_building_config.technical_room_location),
        )
    )

    my_dhw_storage = simple_water_storage.SimpleDHWStorage(
        my_simulation_parameters=my_simulation_parameters, config=my_dhw_storage_config
    )

    # Build Electricity Meter
    my_electricity_meter = electricity_meter.ElectricityMeter(
        my_simulation_parameters=my_simulation_parameters,
        config=electricity_meter.ElectricityMeterConfig.preset_standard("ElectricityMeter"),
    )

    # Build Gas Meter
    my_heating_meter = heating_meter.HeatingMeter(
        my_simulation_parameters=my_simulation_parameters,
        config=heating_meter.HeatingMeterConfig.preset_standard("HeatingMeter"),
    )

    # =========================================================================================================================================================
    # Connect some components

    my_heatpump.connect_input(
        my_heatpump.TemperatureInputPrimary,
        my_weather.component_name,
        my_weather.DailyAverageOutsideTemperatures,
    )

    # =========================================================================================================================================================
    # Add Components to Simulator and run all timesteps

    my_sim.add_component(my_weather)
    my_sim.add_component(my_photovoltaic_system, connect_automatically=True)
    my_sim.add_component(my_occupancy)
    my_sim.add_component(my_room_thermostat)
    my_sim.add_component(my_building, connect_automatically=True)
    my_sim.add_component(my_heat_distribution_controller, connect_automatically=True)

    # Build the heating curve, the L2 controller that sends the supply temperature and the heating season to the
    # generator's controller and the heat distribution controller
    my_heating_curve_config = heating_curve.HeatingCurveControllerConfig.preset_building_derived(
        "HeatingCurveController"
    ).resolve(
        SizingContext(
            heating_load_in_watt=my_building_model_parameters.max_thermal_building_demand_in_watt,
            conditioned_floor_area_in_m2=my_building_model_parameters.scaled_conditioned_floor_area_in_m2,
            heating_reference_temperature_in_celsius=heating_reference_temperature_in_celsius,
            set_heating_temperature_in_celsius=my_room_thermostat.config.set_heating_temperature_in_celsius,
            heat_distribution_system_type=my_hds_controller_information.heat_distribution_system_type,
            emitter_design_load_in_watt=my_hds_controller_information.emitter_design_load_in_watt,
            emitter_design_supply_temperature_in_celsius=my_hds_controller_information.emitter_design_supply_temperature_in_celsius,
            emitter_design_return_temperature_in_celsius=my_hds_controller_information.emitter_design_return_temperature_in_celsius,
        )
    )
    my_heating_curve = heating_curve.HeatingCurveController(
        my_simulation_parameters=my_simulation_parameters, config=my_heating_curve_config
    )
    my_sim.add_component(my_heating_curve, connect_automatically=True)
    my_sim.add_component(my_heat_distribution_system, connect_automatically=True)
    my_sim.add_component(my_simple_hot_water_storage, connect_automatically=True)
    my_sim.add_component(my_heatpump_controller_dhw, connect_automatically=True)
    my_sim.add_component(my_heatpump_controller_space_heating, connect_automatically=True)
    my_sim.add_component(my_heatpump, connect_automatically=True)
    my_sim.add_component(my_dhw_storage, connect_automatically=True)
    my_sim.add_component(my_electricity_meter, connect_automatically=True)
    my_sim.add_component(my_heating_meter, connect_automatically=True)

    my_sim.run_all_timesteps()

    # =========================================================================================================================================================
    # Compare with kpi computation results

    # read kpi data
    with open(
        os.path.join(my_sim._simulation_parameters.result_directory, "all_kpis.json"),  # pylint: disable=W0212
        "r",
        encoding="utf-8",
    ) as file:
        jsondata = json.load(file)

    finder = KpiFinder(jsondata)

    heat_consumption_in_kilowatt_hour = finder.value(  # pylint: disable=unused-variable
        building="BUI1", tag="Heating Meter", name="Total heat consumption from grid"
    )

    heat_consumption_for_space_heating_in_kilowatt_hour = finder.value(  # pylint: disable=unused-variable
        building="BUI1", tag="Heat Distribution System", name="Thermal output energy of heat distribution system"
    )

    # The residents' domestic-hot-water thermal consumption is published under the
    # "Residents' total warm water energy consumption" KPI (the thermal energy needed to heat
    # the tapped warm water, in kWh). It is read here so a regression that drops or breaks this
    # KPI is caught. Note: in this system setup the domestic-hot-water circuit is served by a
    # dedicated heat pump and storage and is NOT wired into the HeatingMeter (its
    # SimpleDHWStorage connection is disabled in heating_meter.py). The HeatingMeter therefore
    # only measures the space-heating circuit, so its "Total heat consumption from grid" must
    # match the heat distribution system output and must NOT include the domestic-hot-water
    # energy below.
    heat_consumption_for_domestic_hot_water_in_kilowatt_hour = finder.value(
        building="BUI1", tag="Residents", name="Residents' total warm water energy consumption"
    )

    # The residents' domestic-hot-water thermal consumption is published under the
    # "Residents' total warm water energy consumption" KPI (the thermal energy needed to heat
    # the tapped warm water, in kWh). It is read here so a regression that drops or breaks this
    # KPI is caught. Note: in this system setup the domestic-hot-water circuit is served by a
    # dedicated heat pump and storage and is NOT wired into the HeatingMeter (its
    # SimpleDHWStorage connection is disabled in heating_meter.py). The HeatingMeter therefore
    # only measures the space-heating circuit, so its "Total heat consumption from grid" must
    # match the heat distribution system output and must NOT include the domestic-hot-water
    # energy below.
    heat_consumption_for_domestic_hot_water_in_kilowatt_hour = finder.value(
        building="BUI1", tag="Residents", name="Residents' total warm water energy consumption"
    )

    # The residents' domestic-hot-water thermal consumption is published under the
    # "Residents' total warm water energy consumption" KPI (the thermal energy needed to heat
    # the tapped warm water, in kWh). It is read here so a regression that drops or breaks this
    # KPI is caught. Note: in this system setup the domestic-hot-water circuit is served by a
    # dedicated heat pump and storage and is NOT wired into the HeatingMeter (its
    # SimpleDHWStorage connection is disabled in heating_meter.py). The HeatingMeter therefore
    # only measures the space-heating circuit, so its "Total heat consumption from grid" must
    # match the heat distribution system output and must NOT include the domestic-hot-water
    # energy below.
    heat_consumption_for_domestic_hot_water_in_kilowatt_hour = finder.value(
        building="BUI1", tag="Residents", name="Residents' total warm water energy consumption"
    )

    opex_costs_for_heat_in_euro = finder.value(  # pylint: disable=unused-variable
        building="BUI1", tag="Heating Meter", name="Opex costs of heat consumption from grid"
    )

    co2_footprint_due_to_heat_use_in_kg = finder.value(  # pylint: disable=unused-variable
        building="BUI1", tag="Heating Meter", name="CO2 footprint of heat consumption from grid"
    )

    # The HeatingMeter measures only the space-heating circuit (see comment above), so its
    # total heat consumption has to match the thermal energy delivered by the heat distribution
    # system. The domestic-hot-water energy is tracked separately and is not part of this
    # balance. Compare with a relative tolerance of 5%.
    np.testing.assert_allclose(
        heat_consumption_in_kilowatt_hour,
        heat_consumption_for_space_heating_in_kilowatt_hour,
        rtol=0.05,
    )

    # Guard against regressions that silently produce zero/None KPIs.
    assert heat_consumption_in_kilowatt_hour > 0
    assert heat_consumption_for_space_heating_in_kilowatt_hour > 0
    assert heat_consumption_for_domestic_hot_water_in_kilowatt_hour >= 0
    assert opex_costs_for_heat_in_euro >= 0
    assert co2_footprint_due_to_heat_use_in_kg >= 0
