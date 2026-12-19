"""Test for energy management system.

Run a normal house with heatpumps, PV and battery and compare EMS outputs with KPI values.
Investigate total consumption, total grid consumption and grid injection.
"""

import os
import json
import dataclasses
from dataclasses import dataclass
from typing import Any, ClassVar, Dict, Iterator, List, Optional, Tuple, cast
import pytest
import numpy as np
import pandas as pd
import hisim.component as cp
import hisim.simulator as sim
from hisim.simulator import SimulationParameters
from hisim.components import heating_curve
from hisim.components import room_thermostat
from hisim.components import loadprofilegenerator_utsp_connector
from hisim.components import weather
from hisim.components import (
    building,
    electricity_meter,
    generic_pv_system,
    heat_distribution_system,
    advanced_battery_bslib,
    controller_l2_energy_management_system,
    simple_water_storage,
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
from hisim.config import ComponentID, DisplayConfig, SizingContext, concrete
from hisim.energy_system.schema_export import build_schema
from hisim.postprocessing.kpi_computation.kpi_address import KpiFinder
from hisim.postprocessing.kpi_computation.kpi_structure import KpiSource
import hisim.loadtypes as lt

from hisim.postprocessingoptions import PostProcessingOptions
from hisim.setup_rules.kinds import SetupKind

# PATH and FUNC needed to build simulator, PATH is fake
PATH = "../system_setups/household_for_test_ems.py"


@utils.measure_execution_time
@pytest.mark.extendedbase
def test_house(
    my_simulation_parameters: Optional[SimulationParameters] = None,
) -> None:  # noqa: too-many-statements
    """Run a one-week household simulation with an EMS and compare outputs to KPIs.

    Builds a residential energy system (building, occupancy loads via UTSP LPG,
    PV, space-heating and DHW heat pumps, hot-water storages, battery, and an
    L2 energy management system), runs the simulation, then reads KPI values
    from the post-processed ``all_kpis.json`` and asserts that the EMS
    time-series outputs for total electricity consumption, grid consumption,
    and grid injection agree with the corresponding KPI values and with the
    sum of per-component consumptions (5 % relative tolerance).

    Args:
        my_simulation_parameters: Optional simulation parameters. When None,
            defaults to one week of 2021 with 60-second timesteps and KPI
            post-processing options enabled.

    Raises:
        AssertionError: If any EMS output disagrees with the corresponding
            KPI value or component sum beyond a 5 % relative tolerance.
    """

    # =========================================================================================================================================================
    # System Parameters

    # Set Simulation Parameters
    year = 2021
    seconds_per_timestep = 60

    # =========================================================================================================================================================
    # Build Components

    # Build Simulation Parameters
    if my_simulation_parameters is None:
        my_simulation_parameters = SimulationParameters.one_week_only(
            year=year, seconds_per_timestep=seconds_per_timestep
        )
        my_simulation_parameters.post_processing_options.append(PostProcessingOptions.COMPUTE_KPIS)
        my_simulation_parameters.post_processing_options.append(PostProcessingOptions.WRITE_KPIS_TO_JSON)
        my_simulation_parameters.logging_level = 3
    # this part is copied from hisim_main
    # Build Simulator
    normalized_path = os.path.normpath(PATH)
    path_in_list = normalized_path.split(os.sep)
    if len(path_in_list) >= 1:
        path_to_be_added = os.path.join(os.getcwd(), *path_in_list[:-1])

    my_sim: sim.Simulator = sim.Simulator(
        module_directory=path_to_be_added,
        my_simulation_parameters=my_simulation_parameters,
        module_filename="household_for_test_ems",
    )
    my_sim.declare_setup_kind(SetupKind.DEMO)
    my_sim.set_simulation_parameters(my_simulation_parameters)

    # =================================================================================================================================
    # Build Components
    # Every component in this single-building setup carries no building of its own, so KPI
    # results are grouped under the default building label.
    building_label = ComponentID.DEFAULT_BUILDING_LABEL
    heating_reference_temperature_in_celsius = -7.0

    # Build Building
    # The weather config is created first: the building and PV configs copy its identity
    # (weather_identity) and must have it before those components are built. The weather
    # component itself is still added further down, so the simulator's component order is unchanged.
    my_weather_config = weather.WeatherConfig.preset_aachen("Weather")

    my_building_config = building.BuildingConfig.preset_german_single_family_home("Building")
    my_building_config.weather_identity = my_weather_config.identity()
    # The design outside temperature is the weather's, not the building's: the building reads
    # it as a sized field (D-21), so it is resolved before the component is built.
    my_building_config = my_building_config.resolve(
        SizingContext(heating_reference_temperature_in_celsius=heating_reference_temperature_in_celsius)
    )
    my_building_information = building.BuildingInformation(config=my_building_config)

    # Build the room thermostat, the L2 controller that owns the room band the building, the heating curve and the
    # emitters read
    my_room_thermostat = room_thermostat.RoomThermostat(
        my_simulation_parameters=my_simulation_parameters,
        config=room_thermostat.RoomThermostatConfig.preset_reference_band("RoomThermostat"),
    )
    my_building = building.Building(config=my_building_config, my_simulation_parameters=my_simulation_parameters)
    # Add to simulator
    my_sim.add_component(my_room_thermostat, connect_automatically=True)
    my_sim.add_component(my_building, connect_automatically=True)

    # Build Occupancy
    my_occupancy_config = loadprofilegenerator_utsp_connector.UtspLpgConnectorConfig.preset_couple_both_at_work("UTSPConnector")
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
    my_photovoltaic_system_config.module_name = "Hanwha HSL60P6-PA-4-250T [2013]"
    my_photovoltaic_system_config.module_database = (
        generic_pv_system.PVLibModuleAndInverterEnum.SANDIA_MODULE_DATABASE
    )
    my_photovoltaic_system_config.inverter_name = "ABB__MICRO_0_25_I_OUTD_US_208_208V__CEC_2014_"
    my_photovoltaic_system_config.inverter_database = (
        generic_pv_system.PVLibModuleAndInverterEnum.SANDIA_INVERTER_DATABASE
    )
    my_photovoltaic_system_config = my_photovoltaic_system_config.resolve(
        SizingContext(
            roof_area_in_m2=my_building_information.roof_area_in_m2,
            weather_identity=my_weather_config.identity(),
            technical_room_location=concrete(my_building_config.technical_room_location),
        )
    )
    my_photovoltaic_system = generic_pv_system.PVSystem(
        config=my_photovoltaic_system_config,
        my_simulation_parameters=my_simulation_parameters,)
    # Add to simulator
    my_sim.add_component(my_photovoltaic_system, connect_automatically=True)

    # Build Heat Distribution Controller
    my_heat_distribution_controller_config = (
        heat_distribution_system.HeatDistributionControllerConfig.preset_building_derived(
            "HeatDistributionController"
        ).resolve(
            SizingContext(
                generator_design_supply_class=MoreAdvancedHeatPumpHPLibConfig.DESIGN_SUPPLY_CLASS,
                heating_load_in_watt=my_building_information.max_thermal_building_demand_in_watt,
                conditioned_floor_area_in_m2=my_building_information.scaled_conditioned_floor_area_in_m2,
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
    my_heatpump_config = MoreAdvancedHeatPumpHPLibConfig.preset_air_water(
        "MoreAdvancedHeatPumpHPLib"
    ).resolve(
        SizingContext(
            heating_load_in_watt=my_building_information.max_thermal_building_demand_in_watt,
            heating_reference_temperature_in_celsius=heating_reference_temperature_in_celsius,
        )
    )
    my_heatpump_config.with_domestic_hot_water_preparation = True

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
    my_simple_water_storage = simple_water_storage.SimpleHotWaterStorage(
        config=my_simple_heat_water_storage_config,
        my_simulation_parameters=my_simulation_parameters,
    )
    # Add to simulator
    my_sim.add_component(my_simple_water_storage, connect_automatically=True)

    # Build Heat Distribution System
    my_heat_distribution_system_config = heat_distribution_system.HeatDistributionConfig.preset_building_derived(
        "HeatDistributionSystem"
    ).resolve(
        SizingContext(
            water_mass_flow_rate_in_kg_per_second=my_hds_controller_information.water_mass_flow_rate_in_kg_per_second,
            emitter_design_load_in_watt=my_hds_controller_information.emitter_design_load_in_watt,
            emitter_design_supply_temperature_in_celsius=my_hds_controller_information.emitter_design_supply_temperature_in_celsius,
            emitter_design_return_temperature_in_celsius=my_hds_controller_information.emitter_design_return_temperature_in_celsius,
            conditioned_floor_area_in_m2=my_building_information.scaled_conditioned_floor_area_in_m2,
            heat_distribution_system_type=my_hds_controller_information.hds_controller_config.heating_system,
            heat_distribution_cooling_enabled=my_hds_controller_information.hds_controller_config.cooling_enabled,
        )
    )
    my_heat_distribution_system = heat_distribution_system.HeatDistribution(
        config=my_heat_distribution_system_config,
        my_simulation_parameters=my_simulation_parameters,
    )
    # Add to simulator
    my_sim.add_component(my_heat_distribution_system, connect_automatically=True)

    # Build Electricity Meter
    my_electricity_meter = electricity_meter.ElectricityMeter(
        my_simulation_parameters=my_simulation_parameters,
        config=electricity_meter.ElectricityMeterConfig.preset_standard("ElectricityMeter"),
    )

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
            household_electricity_consumption_in_kwh_per_year=4_000.0,
            pv_peak_power_in_watt=(concrete(my_photovoltaic_system_config.power_in_watt),),
            technical_room_location=concrete(my_building_config.technical_room_location),
        )
    )
    my_advanced_battery = advanced_battery_bslib.Battery(
        my_simulation_parameters=my_simulation_parameters,
        config=my_advanced_battery_config,
    )

    # -----------------------------------------------------------------------------------------------------------------
    # Add outputs to EMS
    loading_power_input_for_battery_in_watt = my_electricity_controller.add_component_output(
        source_output_name="LoadingPowerInputForBattery_",
        source_tags=[lt.ComponentType.BATTERY, lt.InandOutputType.ELECTRICITY_TARGET],
        source_weight=6,
        source_load_type=lt.LoadTypes.ELECTRICITY,
        source_unit=lt.Units.WATT,
        output_description="Target electricity for Battery Control. ",
    )

    # -----------------------------------------------------------------------------------------------------------------
    # Connect Battery
    my_advanced_battery.connect_dynamic_input(
        input_fieldname=advanced_battery_bslib.Battery.LoadingPowerInput,
        src_object=loading_power_input_for_battery_in_watt,
    )

    # =================================================================================================================================
    # Add Remaining Components to Simulation Parameters

    # the meter reads every electricity port by its role, never the energy manager's balance
    my_sim.add_component(my_electricity_meter, connect_automatically=True)
    my_sim.add_component(my_advanced_battery)
    my_sim.add_component(my_electricity_controller, connect_automatically=True)

    my_sim.run_all_timesteps()

    # =========================================================================================================================================================
    # Compare EMS outputs and KPI values

    # Read kpi data
    with open(
        os.path.join(my_sim._simulation_parameters.result_directory, "all_kpis.json"), "r", encoding="utf-8"  # pylint: disable=W0212
    ) as file:
        jsondata = json.load(file)

    finder = KpiFinder(jsondata)

    # Get general KPI values
    total_consumption_kpi_in_kilowatt_hour = finder.value(
        building=building_label, tag="General", name="Total electricity consumption"
    )
    electricity_from_grid_kpi_in_kilowatt_hour = finder.value(
        building=building_label, tag="Electricity Meter", name="Total energy from grid"
    )
    electricity_to_grid_kpi_in_kilowatt_hour = finder.value(
        building=building_label, tag="Electricity Meter", name="Total energy to grid"
    )
    other_kpi_grid_injection_in_kilowatt_hour = finder.value(
        building=building_label, tag="General", name="Grid injection of electricity"
    )

    # Get battery KPI values
    battery_charging_energy_in_kilowatt_hour = finder.value(
        building=building_label, tag="Battery", name="Battery charging energy"
    )
    battery_discharging_energy_in_kilowatt_hour = finder.value(
        building=building_label, tag="Battery", name="Battery discharging energy"
    )
    battery_losses_in_kilowatt_hour = finder.value(building=building_label, tag="Battery", name="Battery losses")
    print("battery charging energy ", battery_charging_energy_in_kilowatt_hour)
    print("battery discharging energy ", battery_discharging_energy_in_kilowatt_hour)
    print("battery losses ", battery_losses_in_kilowatt_hour)
    print("\n")

    # Get total consumptions of components
    residents_total_consumption_kpi_in_kilowatt_hour = finder.value(
        building=building_label, tag="Residents", name="Residents' total electricity consumption"
    )
    space_heating_heatpump_total_consumption_kpi_in_kilowatt_hour = finder.value(
        building=building_label, tag="Heat Pump For Space Heating", name="Total electrical input energy of SH heat pump"
    )
    domestic_hot_water_heatpump_total_consumption_kpi_in_kilowatt_hour = finder.value(
        building=building_label, tag="Heat Pump For Domestic Hot Water", name="DHW heat pump total electricity consumption"
    )

    sum_component_total_consumptions_in_kilowatt_hour = (
        residents_total_consumption_kpi_in_kilowatt_hour
        + space_heating_heatpump_total_consumption_kpi_in_kilowatt_hour
        + domestic_hot_water_heatpump_total_consumption_kpi_in_kilowatt_hour
        + battery_losses_in_kilowatt_hour
    )
    print("occupancy total consumption ", residents_total_consumption_kpi_in_kilowatt_hour)
    print("sh hp total consumption ", space_heating_heatpump_total_consumption_kpi_in_kilowatt_hour)
    print("dhw hp total consumption ", domestic_hot_water_heatpump_total_consumption_kpi_in_kilowatt_hour)
    print("sum of components' total consumptions ", sum_component_total_consumptions_in_kilowatt_hour)
    print("\n")

    # Get grid consumptions of components
    residents_grid_consumption_kpi_in_kilowatt_hour = finder.value(
        building=building_label, tag="Energy Management System", name="Residents' electricity consumption from grid"
    )
    space_heating_heatpump_grid_consumption_kpi_in_kilowatt_hour = finder.value(
        building=building_label, tag="Energy Management System", name="Space heating heat pump electricity from grid"
    )
    domestic_hot_water_heatpump_grid_consumption_kpi_in_kilowatt_hour = finder.value(
        building=building_label, tag="Energy Management System", name="Domestic hot water heat pump electricity from grid"
    )

    sum_component_grid_consumptions_in_kilowatt_hour = (
        residents_grid_consumption_kpi_in_kilowatt_hour
        + space_heating_heatpump_grid_consumption_kpi_in_kilowatt_hour
        + domestic_hot_water_heatpump_grid_consumption_kpi_in_kilowatt_hour
        - battery_discharging_energy_in_kilowatt_hour
    )

    print("occupancy grid consumption ", residents_grid_consumption_kpi_in_kilowatt_hour)
    print("sh hp grid consumption ", space_heating_heatpump_grid_consumption_kpi_in_kilowatt_hour)
    print("dhw hp grid consumption ", domestic_hot_water_heatpump_grid_consumption_kpi_in_kilowatt_hour)
    print("sum of components' grid consumptions ", sum_component_grid_consumptions_in_kilowatt_hour)
    print("\n")

    # Get EMS output TotalElectricityConsumption
    simulation_results_ems_total_consumption_in_watt = my_sim.results_data_frame[
        "L2EMSElectricityController - TotalElectricityConsumption [Electricity - W]"
    ]

    ems_total_consumption_in_kilowatt_hour = (
        simulation_results_ems_total_consumption_in_watt.sum() * seconds_per_timestep / 3.6e6
    )

    # Get EMS output ElectricityToOrFromGrid -> get grid consumption by filterig only values < 0
    simulation_results_ems_grid_consumption_in_watt = abs(
        my_sim.results_data_frame["L2EMSElectricityController - TotalElectricityToOrFromGrid [Electricity - W]"].loc[
            my_sim.results_data_frame["L2EMSElectricityController - TotalElectricityToOrFromGrid [Electricity - W]"]
            < 0.0
        ]
    )
    ems_grid_consumption_in_kilowatt_hour = (
        simulation_results_ems_grid_consumption_in_watt.sum() * seconds_per_timestep / 3.6e6
    )

    # Get EMS output ElectricityToOrFromGrid -> get grid injection by filterig only values > 0
    simulation_results_ems_grid_injection_in_watt = my_sim.results_data_frame[
        "L2EMSElectricityController - TotalElectricityToOrFromGrid [Electricity - W]"].loc[
        my_sim.results_data_frame["L2EMSElectricityController - TotalElectricityToOrFromGrid [Electricity - W]"] > 0.0
    ]
    ems_grid_injection_in_kilowatt_hour = (
        simulation_results_ems_grid_injection_in_watt.sum() * seconds_per_timestep / 3.6e6
    )

    # =========================================================================================================================================================
    # Test total electricity consumption
    print("ems total consumption ", ems_total_consumption_in_kilowatt_hour)
    print("kpi total consumption ", total_consumption_kpi_in_kilowatt_hour)
    print("sum of components' total consumptions ", sum_component_total_consumptions_in_kilowatt_hour)
    print("\n")
    np.testing.assert_allclose(
        ems_total_consumption_in_kilowatt_hour,
        total_consumption_kpi_in_kilowatt_hour,
        rtol=0.05,
    )
    np.testing.assert_allclose(
        total_consumption_kpi_in_kilowatt_hour,
        sum_component_total_consumptions_in_kilowatt_hour,
        rtol=0.05,
    )

    # Test grid consumption
    print("ems grid consumption ", ems_grid_consumption_in_kilowatt_hour)
    print("em grid consumption ", electricity_from_grid_kpi_in_kilowatt_hour)
    print("sum of components' grid consumptions ", sum_component_grid_consumptions_in_kilowatt_hour)
    print("\n")
    np.testing.assert_allclose(
        ems_grid_consumption_in_kilowatt_hour,
        electricity_from_grid_kpi_in_kilowatt_hour,
        rtol=0.05,
    )
    np.testing.assert_allclose(
        electricity_from_grid_kpi_in_kilowatt_hour,
        sum_component_grid_consumptions_in_kilowatt_hour,
        rtol=0.05,
    )

    # Test grid injection
    print("ems grid injection ", ems_grid_injection_in_kilowatt_hour)
    print("em grid injection ", electricity_to_grid_kpi_in_kilowatt_hour)
    print("other kpi grid injection ", other_kpi_grid_injection_in_kilowatt_hour)

    print("\n")
    np.testing.assert_allclose(
        ems_grid_injection_in_kilowatt_hour,
        electricity_to_grid_kpi_in_kilowatt_hour,
        rtol=0.05,
    )
    np.testing.assert_allclose(
        electricity_to_grid_kpi_in_kilowatt_hour,
        other_kpi_grid_injection_in_kilowatt_hour,
        rtol=0.05,
    )


def _energy_manager(incentive_signals_are_on: bool = True) -> controller_l2_energy_management_system.L2GenericEnergyManagementSystem:
    """Builds a bare energy manager, the way every setup with one does.

    Args:
        incentive_signals_are_on: Whether the manager publishes set-temperature raises and a heat-pump target.

    Returns:
        A freshly constructed controller, before anything has been wired to it.
    """
    config = controller_l2_energy_management_system.EMSConfig.preset_optimize_own_consumption(
        "L2EMSElectricityController"
    )
    config.incentive_signals_are_on = incentive_signals_are_on
    manager: controller_l2_energy_management_system.L2GenericEnergyManagementSystem = (
        controller_l2_energy_management_system.L2GenericEnergyManagementSystem(
            my_simulation_parameters=SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60 * 15),
            config=config,
        )
    )
    return manager


@pytest.mark.base
def test_the_manager_grows_no_target_output_until_something_is_wired_to_it() -> None:
    """Catches the manager declaring target ports for devices the house does not have.

    Asking a default connection to *describe* itself used to create the target output as a side
    effect, and the constructor asks all six. A district-heated house therefore carried five
    target ports — two for a heat pump, two for an electric heater, one for a solar collector —
    wired to nothing, and because the ports were named after their position in the list, deleting
    one dead device renamed every port after it in every setup (F-1).
    """
    manager = _energy_manager()

    assert manager.my_component_outputs == []
    assert [output.field_name for output in manager.outputs if "ElectricityToOrFromGridOf" in output.field_name] == []


@pytest.mark.base
def test_a_present_device_gets_its_target_output_where_its_input_is_created() -> None:
    """Catches the target output going missing for a device that is there, or being misnamed.

    This is the other half: what the simulator does for a source component the setup actually
    built. Both of the heat pump's feeds are wired and both of its target ports appear, named
    after what they steer and the weight they are steered on — and nothing belonging to the
    electric heater or the solar collector comes with them.
    """
    manager = _energy_manager()
    connections = manager.dynamic_default_connections["MoreAdvancedHeatPumpHPLib"]
    for connection in connections:
        connection.source_instance_name = "MoreAdvancedHeatPumpHPLib"

    manager.connect_with_dynamic_connections_list(connections)

    grown = [output.field_name for output in manager.outputs if "ElectricityToOrFromGridOf" in output.field_name]
    assert grown == [
        "ElectricityToOrFromGridOfSHMoreAdvancedHeatPumpHPLib_2",
        "ElectricityToOrFromGridOfDHWMoreAdvancedHeatPumpHPLib_3",
    ]
    assert [entry.source_weight for entry in manager.my_component_outputs] == [2, 3]


@pytest.mark.base
def test_two_target_outputs_of_one_name_are_refused() -> None:
    """Catches a port name that is no longer an identity.

    A target port is named after what it steers and the weight it steers on, so two ports of one
    name would be one and the same port to every tag-and-weight lookup the dispatch uses. That is
    a setup wiring one participant twice, or two participants sharing a weight, and it has to say
    so rather than be absorbed by a counter.
    """
    manager = _energy_manager()

    def add_the_battery_target() -> None:
        """Adds the battery target port the ten energy-manager sizers add by hand."""
        manager.add_component_output(
            source_output_name="LoadingPowerInputForBattery_",
            source_tags=[lt.ComponentType.BATTERY, lt.InandOutputType.ELECTRICITY_TARGET],
            source_weight=6,
            source_load_type=lt.LoadTypes.ELECTRICITY,
            source_unit=lt.Units.WATT,
            output_description="Target electricity for Battery Control. ",
        )

    add_the_battery_target()
    assert manager.outputs[-1].field_name == "LoadingPowerInputForBattery_6"

    with pytest.raises(ValueError, match="LoadingPowerInputForBattery_6"):
        add_the_battery_target()


@pytest.mark.base
def test_the_kpi_block_finds_a_dispatch_port_that_is_not_named_after_a_class() -> None:
    """Catches a per-participant KPI going missing because the port carries no class name.

    The KPI block used to find the residents' electricity target by looking for the string
    ``UtspLpgConnector`` inside the port's name, which only the legacy wiring puts there: an
    energy-system file names the very same port ``DispatchFor<instance>_<output>``. While the
    manager still declared a target port for every device it might ever meet, the substring found
    that phantom and the KPI came out anyway; once the phantoms went, five declarative houses
    silently lost a KPI their golden expects. The port is found by the tags it carries instead,
    which is what the dispatch itself steers by.
    """
    manager = _energy_manager()
    dispatch_output = manager.add_component_output(
        source_output_name="DispatchForUTSPConnector_",
        source_tags=[lt.ComponentType.RESIDENTS, lt.InandOutputType.ELECTRICITY_TARGET],
        source_weight=1,
        source_load_type=lt.LoadTypes.ELECTRICITY,
        source_unit=lt.Units.WATT,
        output_description="Target electricity for Occupancy. ",
    )
    assert "UtspLpgConnector" not in dispatch_output.field_name
    residents_output = _wire_measured_participant(manager, "UTSPConnector", lt.ComponentType.RESIDENTS, 1)
    results = pd.DataFrame({dispatch_output.field_name: [-1000.0, -1000.0]})

    kpi_entries = manager.component_kpi_entries(all_outputs=[dispatch_output], postprocessing_results=results)

    assert [entry.name for entry in kpi_entries] == ["Residents' electricity consumption from grid"]
    expected_source = KpiSource.for_component(residents_output.component_id, DisplayConfig.show("Residents"))
    assert kpi_entries[0].source == expected_source
    assert kpi_entries[0].source.display_name == "Residents"
    assert kpi_entries[0].name_of_source_component == "UTSPConnector"
    assert kpi_entries[0].unit == "kWh"
    assert kpi_entries[0].value == pytest.approx(0.5)


def _wire_measured_participant(
    manager: controller_l2_energy_management_system.L2GenericEnergyManagementSystem,
    participant_name: str,
    component_type: lt.ComponentType,
    weight: int,
) -> cp.ComponentOutput:
    """Feeds the manager the participant's consumption, as the default connections do.

    The ComponentWrapper resolves the input's source output when the simulator wires the run; the
    test does that step by hand, since it builds no simulator.

    Returns:
        The participant's output the manager's input is connected to.
    """
    participant_output = cp.ComponentOutput(
        participant_name,
        "ElectricalPowerConsumption",
        lt.LoadTypes.ELECTRICITY,
        lt.Units.WATT,
        output_description="the participant's consumption",
        component_id=ComponentID(name=participant_name),
        display_config=DisplayConfig.show("Residents"),
    )
    manager.add_component_input_and_connect(
        source_object_name=participant_name,
        source_component_output="ElectricalPowerConsumption",
        source_load_type=lt.LoadTypes.ELECTRICITY,
        source_unit=lt.Units.WATT,
        source_tags=[component_type, lt.InandOutputType.ELECTRICITY_CONSUMPTION_EMS_CONTROLLED],
        source_weight=weight,
    )
    manager.inputs[-1].source_output = participant_output
    return participant_output


def _wire_measured_signal(
    manager: controller_l2_energy_management_system.L2GenericEnergyManagementSystem,
    source_name: str,
    field_name: str,
    tags: List[lt.ComponentType | lt.InandOutputType],
) -> cp.ComponentOutput:
    """Feeds the manager a signal it only measures, at the monitored-only weight, as the default connections do.

    Args:
        manager: The manager to feed.
        source_name: The name of the component that publishes the signal.
        field_name: The signal's output name.
        tags: The input's tags, the component type first.

    Returns:
        The source's output the manager's input is connected to.
    """
    load_type = lt.LoadTypes.ANY if lt.InandOutputType.OWN_NEED_CHARGE in tags else lt.LoadTypes.ELECTRICITY
    unit = lt.Units.BINARY if lt.InandOutputType.OWN_NEED_CHARGE in tags else lt.Units.WATT
    signal_output = cp.ComponentOutput(
        source_name,
        field_name,
        load_type,
        unit,
        output_description="a signal the manager measures",
        component_id=ComponentID(name=source_name),
    )
    manager.add_component_input_and_connect(
        source_object_name=source_name,
        source_component_output=field_name,
        source_load_type=load_type,
        source_unit=unit,
        source_tags=list(tags),
        source_weight=999,
    )
    manager.inputs[-1].source_output = signal_output
    return signal_output


@dataclass
class HeatPumpInformationOutputs:
    """The outputs that tell a test manager what its space-heating heat pump can draw and would draw on its own."""

    full_load: cp.ComponentOutput
    minimum_load: cp.ComponentOutput
    own_need: cp.ComponentOutput
    hot_water_own_charge: Optional[cp.ComponentOutput]

    def all(self) -> List[cp.ComponentOutput]:
        """Return the outputs that exist, in a fixed order."""
        candidates = [self.full_load, self.minimum_load, self.own_need, self.hot_water_own_charge]
        return [output for output in candidates if output is not None]


def _wire_heat_pump_information(
    manager: controller_l2_energy_management_system.L2GenericEnergyManagementSystem, with_hot_water: bool = True
) -> HeatPumpInformationOutputs:
    """Feeds the manager the heat pump's full and minimum load, the own need and, with hot water, the own-charge signal.

    Args:
        manager: The manager to feed.
        with_hot_water: Whether the heat pump makes hot water, so its hot-water controller's signal is wired too.

    Returns:
        The outputs the manager's inputs are connected to.
    """
    space_heating = lt.ComponentType.HEAT_PUMP_BUILDING
    hot_water_own_charge = None
    if with_hot_water:
        hot_water_own_charge = _wire_measured_signal(
            manager,
            "HotWaterController",
            "ChargesWithoutRaise",
            [lt.ComponentType.HEAT_PUMP_DHW, lt.InandOutputType.OWN_NEED_CHARGE],
        )
    return HeatPumpInformationOutputs(
        full_load=_wire_measured_signal(
            manager, "HeatPump", "FullLoad", [space_heating, lt.InandOutputType.FULL_LOAD_ELECTRICITY]
        ),
        minimum_load=_wire_measured_signal(
            manager, "HeatPump", "MinimumLoad", [space_heating, lt.InandOutputType.MINIMUM_LOAD_ELECTRICITY]
        ),
        own_need=_wire_measured_signal(
            manager, "SpaceHeatingController", "OwnNeed", [space_heating, lt.InandOutputType.OWN_NEED_ELECTRICITY]
        ),
        hot_water_own_charge=hot_water_own_charge,
    )


@pytest.mark.base
def test_a_grid_share_kpi_names_no_participant_it_cannot_find() -> None:
    """Catches a dispatch KPI reported for a participant nothing identifies.

    The grid share of a dispatch is reported on behalf of the participant, which the manager finds
    through the input sharing the dispatch's weight and component type. A dispatch with no such
    input has no participant to name; it used to be credited to a class name instead, which is no
    component of the run at all.
    """
    manager = _energy_manager()
    dispatch_output = manager.add_component_output(
        source_output_name="DispatchForUTSPConnector_",
        source_tags=[lt.ComponentType.RESIDENTS, lt.InandOutputType.ELECTRICITY_TARGET],
        source_weight=1,
        source_load_type=lt.LoadTypes.ELECTRICITY,
        source_unit=lt.Units.WATT,
        output_description="Target electricity for Occupancy. ",
    )
    results = pd.DataFrame({dispatch_output.field_name: [-1000.0, -1000.0]})

    with pytest.raises(ValueError, match="pairs with 0 inputs"):
        manager.component_kpi_entries(all_outputs=[dispatch_output], postprocessing_results=results)


def _heat_pump(
    name: str, with_domestic_hot_water_preparation: bool = False
) -> MoreAdvancedHeatPumpHPLib:
    """Builds a heat pump, the cheapest participant the energy manager steers by default.

    Args:
        name: The instance name, which is also what the simulator knows the component by.
        with_domestic_hot_water_preparation: Whether the device prepares domestic hot water. A
            device that does not publishes no DHW electrical power, which is the configuration
            the manager must not grow a DHW target for.

    Returns:
        The heat pump.
    """
    config = MoreAdvancedHeatPumpHPLibConfig.preset_air_water(name)
    # No building in this test, so the two fields the preset leaves to the building's facts are
    # stated here: an 8 kW machine rated at the German design outside temperature.
    config.set_thermal_output_power_in_watt = 8000.0
    config.heating_rod_rated_electrical_power_in_watt = 8000.0
    config.compressor_control = CompressorControl.INVERTER
    config.minimum_thermal_output_power_in_watt = 1800.0
    config.massflow_nominal_secondary_side_in_kg_per_s = 0.333
    config.heating_reference_temperature_in_celsius = -7.0
    config.with_domestic_hot_water_preparation = with_domestic_hot_water_preparation
    heat_pump: MoreAdvancedHeatPumpHPLib = (
        MoreAdvancedHeatPumpHPLib(
            my_simulation_parameters=SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60 * 15),
            config=config,
        )
    )
    return heat_pump


def _space_heating_controller(name: str) -> MoreAdvancedHeatPumpHPLibControllerSpaceHeating:
    """Build the space-heating controller whose own-need signal completes a heat pump's PV-mode wiring.

    Args:
        name: The instance name the simulator knows the controller by.

    Returns:
        The controller.
    """
    config = MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig.preset_standard(name).resolve(
        SizingContext(
            set_heating_temperature_in_celsius=21.0,
            heat_distribution_system_type=heating_curve.HeatDistributionSystemType.FLOORHEATING,
        )
    )
    return MoreAdvancedHeatPumpHPLibControllerSpaceHeating(
        config=config,
        my_simulation_parameters=SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60 * 15),
    )


def _simulator(result_directory: str) -> sim.Simulator:
    """Builds a simulator that writes nothing but its own directory.

    Args:
        result_directory: A directory of the test's own, used as both module and result directory.

    Returns:
        The simulator.
    """
    simulation_parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60 * 15)
    simulation_parameters.result_directory = result_directory
    my_sim: sim.Simulator = sim.Simulator(
        module_directory=result_directory,
        module_filename="household_for_test_grown_ports",
        my_simulation_parameters=simulation_parameters,
    )
    my_sim.declare_setup_kind(SetupKind.DEMO)
    my_sim.set_simulation_parameters(simulation_parameters)
    return my_sim


@pytest.mark.base
def test_a_port_grown_while_wiring_becomes_a_result_column(tmp_path) -> None:
    """Catches a grown dispatch port that never reaches the values vector it is written into.

    The port is created after the component was registered, so nothing but the wiring pass gives
    it a global index; a port left without one would silently write into index 0 or off the end
    of the vector. This drives the whole seam — the simulator's automatic connection, the
    wrapper's registration of what grew, and the sizing that follows — rather than the component
    method alone.
    """
    my_sim = _simulator(str(tmp_path))
    my_sim.add_component(_heat_pump("HeatPump"))
    my_sim.add_component(_space_heating_controller("SpaceHeatingController"))
    my_sim.add_component(_energy_manager(), connect_automatically=True)

    my_sim.prepare_calculation()

    grown = [
        output
        for output in my_sim.all_outputs
        if output.field_name == "ElectricityToOrFromGridOfSHMoreAdvancedHeatPumpHPLib_2"
    ]
    assert len(grown) == 1
    assert [output.global_index for output in my_sim.all_outputs] == list(range(len(my_sim.all_outputs)))
    values = cp.SingleTimeStepValues(len(my_sim.all_outputs))
    values.set_output_value(grown[0], 42.0)
    assert values.values[grown[0].global_index] == 42.0


@pytest.mark.base
def test_a_meter_connected_automatically_beside_the_manager_reads_the_devices_not_the_balance(tmp_path) -> None:
    """Catches the meter billing the manager's grid balance instead of the devices' electricity ports.

    A meter reads physics ports only (bead hisim-component-physics-4g9.39): with both added with
    ``connect_automatically=True``, the meter reads each of the heat pump's electricity ports once and nothing of
    the manager, whose ``TotalElectricityToOrFromGrid`` is a controller's sum for its own decisions.
    """
    my_sim = _simulator(str(tmp_path))
    heat_pump = _heat_pump("HeatPump")
    my_sim.add_component(heat_pump)
    my_sim.add_component(_space_heating_controller("SpaceHeatingController"))
    manager = _energy_manager()
    my_sim.add_component(manager, connect_automatically=True)
    meter = electricity_meter.ElectricityMeter(
        my_simulation_parameters=SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60 * 15),
        config=electricity_meter.ElectricityMeterConfig.preset_standard("ElectricityMeter"),
    )
    my_sim.add_component(meter, connect_automatically=True)

    my_sim.prepare_calculation()

    assert not [item for item in meter.inputs if item.src_object_name == manager.component_name]
    heat_pump_reads = [
        str(item.src_field_name) for item in meter.inputs if item.src_object_name == heat_pump.component_name
    ]
    assert sorted(heat_pump_reads) == [
        "ElectricalInputPowerBrinePump",
        "ElectricalInputPowerForCooling",
        "ElectricalInputPowerHeatingRod",
        "ElectricalInputPowerSH",
    ]


@pytest.mark.base
def test_two_instances_of_one_steered_class_are_refused_by_name(tmp_path) -> None:
    """Catches the two-instance case being absorbed instead of refused, or refused mutely.

    A default connection names its target after the participant's class and the one weight that
    class is dispatched on, so two instances of one class ask for one port. That is refused, and
    the refusal has to say what happened and where to go instead: hand wiring with a weight per
    instance, or the declarative energy-system format, which gives every feed its own weight.
    """
    my_sim = _simulator(str(tmp_path))
    my_sim.add_component(_heat_pump("HeatPumpA"))
    my_sim.add_component(_heat_pump("HeatPumpB"))
    my_sim.add_component(_energy_manager(), connect_automatically=True)

    with pytest.raises(ValueError, match="ElectricityToOrFromGridOfSHMoreAdvancedHeatPumpHPLib_2") as refusal:
        my_sim.prepare_calculation()

    message = str(refusal.value)
    assert "Two components of the class 'MoreAdvancedHeatPumpHPLib'" in message
    assert "its own source weight" in message
    assert "declarative energy-system format" in message


@pytest.mark.base
def test_a_device_that_publishes_no_dhw_power_grows_no_dhw_target() -> None:
    """Catches a dispatch port grown for a flow the device does not have.

    A heat pump that prepares no domestic hot water publishes no DHW electrical power, which is
    why that feed is allowed to stay unconnected. Wiring it anyway gives the run a measurement
    that reads zero forever and a target column nobody steers — the phantom ports F-1 removed,
    back one flow at a time. Both halves have to go together: the manager ranks every feed it
    has and pairs each with a target of the same weight, so a feed without its target would make
    the ranking refuse the run when the simulation is prepared.
    """
    without_dhw = _energy_manager()
    heat_pump = _heat_pump("HeatPump")
    assert "ElectricalInputPowerDHW" not in [output.field_name for output in heat_pump.outputs]

    without_dhw.connect_with_dynamic_connections_list(without_dhw.get_dynamic_default_connections(heat_pump))

    assert [
        output.field_name for output in without_dhw.outputs if "ElectricityToOrFromGridOf" in output.field_name
    ] == ["ElectricityToOrFromGridOfSHMoreAdvancedHeatPumpHPLib_2"]
    assert [entry.source_component_field_name for entry in without_dhw.my_component_inputs] == [
        "ElectricalInputPowerSH",
        "ElectricalPowerAtFullLoadSpaceHeatingInWatt",
        "ElectricalPowerAtMinimumLoadSpaceHeatingInWatt",
    ]

    with_dhw = _energy_manager()
    dhw_heat_pump = _heat_pump("HeatPump", with_domestic_hot_water_preparation=True)

    with_dhw.connect_with_dynamic_connections_list(with_dhw.get_dynamic_default_connections(dhw_heat_pump))

    assert [entry.source_component_field_name for entry in with_dhw.my_component_inputs] == [
        "ElectricalInputPowerSH",
        "ElectricalInputPowerDHW",
        "ElectricalPowerAtFullLoadSpaceHeatingInWatt",
        "ElectricalPowerAtMinimumLoadSpaceHeatingInWatt",
    ]
    assert [
        output.field_name for output in with_dhw.outputs if "ElectricityToOrFromGridOf" in output.field_name
    ] == [
        "ElectricityToOrFromGridOfSHMoreAdvancedHeatPumpHPLib_2",
        "ElectricityToOrFromGridOfDHWMoreAdvancedHeatPumpHPLib_3",
    ]


class TestSurplusHysteresis:

    """The energy manager raises the set temperatures on a PV surplus, with a hysteresis band around zero."""

    BAND_IN_WATT = controller_l2_energy_management_system.L2GenericEnergyManagementSystem.SURPLUS_HYSTERESIS_BAND_IN_WATT

    #: The transition table: surplus after the battery in W, the previous step's decision, the decision.
    TRANSITIONS = [
        (500.0, False, True),
        (500.0, True, True),
        (0.0, False, False),
        (0.0, True, True),
        (5e-12, False, False),
        (-5e-12, True, True),
        (BAND_IN_WATT, False, False),
        (-BAND_IN_WATT, True, True),
        (BAND_IN_WATT * 1.5, False, True),
        (-BAND_IN_WATT * 1.5, True, False),
        (-500.0, False, False),
        (-500.0, True, False),
    ]

    @pytest.mark.base
    @pytest.mark.parametrize(("surplus_in_watt", "raised_in_previous_step", "expected"), TRANSITIONS)
    def test_every_transition_of_the_table(self, surplus_in_watt: float, raised_in_previous_step: bool, expected: bool) -> None:
        """Catches a decision that lags a real surplus, or that follows the sign of float noise inside the band.

        Outside the band the sign decides at once; inside it, edges included, the previous step's decision holds.
        """
        decision = controller_l2_energy_management_system.L2GenericEnergyManagementSystem.raises_set_temperatures(
            surplus_after_battery_in_watt=surplus_in_watt,
            raised_in_previous_step=raised_in_previous_step,
        )
        assert decision is expected

    #: The battery's share: the surplus offered, the maximum and minimum charging powers in W, and the share in W.
    SHARES = [
        (1000.0, 5000.0, 200.0, 1000.0),
        (8000.0, 5000.0, 200.0, 5000.0),
        (5000.0, 5000.0, 200.0, 5000.0),
        (150.0, 5000.0, 200.0, 0.0),
        (200.0, 5000.0, 200.0, 0.0),
        (200.5, 5000.0, 200.0, 200.5),
        (1000.0, 150.0, 200.0, 0.0),
        (1000.0, 0.0, 200.0, 0.0),
        (0.0, 5000.0, 200.0, 0.0),
        (-300.0, 5000.0, 200.0, 0.0),
        (-8000.0, 5000.0, 0.0, 0.0),
    ]

    @pytest.mark.base
    @pytest.mark.parametrize(("surplus_in_watt", "maximum_in_watt", "minimum_in_watt", "expected_in_watt"), SHARES)
    def test_every_battery_share_of_the_table(
        self, surplus_in_watt: float, maximum_in_watt: float, minimum_in_watt: float, expected_in_watt: float
    ) -> None:
        """Catches a share beyond the battery's limits, a share below its minimum, or a battery that covers a deficit.

        A battery counts only as a sink: whatever it could discharge, it covers no deficit in the decision.
        """
        share_in_watt = controller_l2_energy_management_system.L2GenericEnergyManagementSystem.battery_charging_share_in_watt(
            surplus_in_watt=surplus_in_watt,
            maximum_charging_power_in_watt=maximum_in_watt,
            minimum_charging_power_in_watt=minimum_in_watt,
        )
        assert share_in_watt == expected_in_watt

    @pytest.mark.base
    @pytest.mark.parametrize(
        ("surplus_in_watt", "maximum_in_watt", "minimum_in_watt"),
        [(100.0, -1.0, 200.0), (100.0, 5000.0, -1.0)],
    )
    def test_an_invalid_battery_limit_is_refused(self, surplus_in_watt: float, maximum_in_watt: float, minimum_in_watt: float) -> None:
        """Catches a negative limit turning into a share that silently decides the raise."""
        with pytest.raises(ValueError):
            controller_l2_energy_management_system.L2GenericEnergyManagementSystem.battery_charging_share_in_watt(
                surplus_in_watt=surplus_in_watt,
                maximum_charging_power_in_watt=maximum_in_watt,
                minimum_charging_power_in_watt=minimum_in_watt,
            )

    @staticmethod
    def manager_with_pv_and_hot_water_heat_pump() -> Tuple[
        controller_l2_energy_management_system.L2GenericEnergyManagementSystem,
        cp.ComponentOutput,
        cp.SingleTimeStepValues,
    ]:
        """Build an energy manager fed by a PV system and a hot-water heat pump, and step values for it.

        The PV system's production is a measured input; the heat pump is the one participant the manager steers. The
        test wires the ports by hand and gives every output its index, as the simulator would.

        Returns:
            The manager, the PV system's electricity output in W, and the step values.
        """
        manager, outputs = TestSurplusHysteresis.manager_with_pv_and_heat_pump_outputs()
        manager.i_prepare_simulation()
        return manager, outputs.pv, TestSurplusHysteresis.indexed_step_values(manager, outputs)

    @dataclass
    class ParticipantOutputs:
        """The outputs of the participants a test manager reads, each a port of a stand-in component."""

        pv: cp.ComponentOutput
        heat_pump: cp.ComponentOutput
        battery: Optional[cp.ComponentOutput] = None
        battery_maximum_charging_power: Optional[cp.ComponentOutput] = None
        battery_minimum_charging_power: Optional[cp.ComponentOutput] = None

        def all(self) -> List[cp.ComponentOutput]:
            """Return every participant output that exists, in a fixed order."""
            candidates = [
                self.pv,
                self.heat_pump,
                self.battery,
                self.battery_maximum_charging_power,
                self.battery_minimum_charging_power,
            ]
            return [output for output in candidates if output is not None]

    @staticmethod
    def manager_with_pv_and_heat_pump_outputs(
        incentive_signals_are_on: bool = True,
    ) -> Tuple[
        controller_l2_energy_management_system.L2GenericEnergyManagementSystem, "TestSurplusHysteresis.ParticipantOutputs"
    ]:
        """Build an energy manager fed by a PV system and a hot-water heat pump steered at weight 3.

        Args:
            incentive_signals_are_on: Whether the manager publishes incentive signals.

        Returns:
            The manager and the participants' outputs.
        """
        manager = _energy_manager(incentive_signals_are_on)
        pv_output = cp.ComponentOutput(
            "PV",
            "ElectricityOutput",
            lt.LoadTypes.ELECTRICITY,
            lt.Units.WATT,
            output_description="the PV system's production",
            component_id=ComponentID(name="PV"),
        )
        manager.add_component_input_and_connect(
            source_object_name="PV",
            source_component_output="ElectricityOutput",
            source_load_type=lt.LoadTypes.ELECTRICITY,
            source_unit=lt.Units.WATT,
            source_tags=[lt.ComponentType.PV, lt.InandOutputType.ELECTRICITY_PRODUCTION],
            source_weight=999,
        )
        manager.inputs[-1].source_output = pv_output
        heat_pump_output = _wire_measured_participant(manager, "HeatPump", lt.ComponentType.HEAT_PUMP_DHW, 3)
        manager.add_component_output(
            source_output_name="ElectricityToOrFromGridOfDHWHeatPump_",
            source_tags=[lt.ComponentType.HEAT_PUMP_DHW, lt.InandOutputType.ELECTRICITY_TARGET],
            source_load_type=lt.LoadTypes.ELECTRICITY,
            source_unit=lt.Units.WATT,
            source_weight=3,
            output_description="Target electricity for the hot-water heat pump.",
        )
        return manager, TestSurplusHysteresis.ParticipantOutputs(pv=pv_output, heat_pump=heat_pump_output)

    @staticmethod
    def wire_battery(
        manager: controller_l2_energy_management_system.L2GenericEnergyManagementSystem,
        outputs: "TestSurplusHysteresis.ParticipantOutputs",
        with_limits: bool = True,
    ) -> None:
        """Add a battery steered at weight 6 and, unless told otherwise, its two charging limits.

        Args:
            manager: The manager to wire the battery to.
            outputs: The participants' outputs; the battery's are added to it.
            with_limits: Whether the battery's charging limits are wired.
        """
        battery_name = "Battery"
        outputs.battery = cp.ComponentOutput(
            battery_name,
            "AcBatteryPowerUsed",
            lt.LoadTypes.ELECTRICITY,
            lt.Units.WATT,
            output_description="the battery's realized power",
            component_id=ComponentID(name=battery_name),
        )
        manager.add_component_input_and_connect(
            source_object_name=battery_name,
            source_component_output="AcBatteryPowerUsed",
            source_load_type=lt.LoadTypes.ELECTRICITY,
            source_unit=lt.Units.WATT,
            source_tags=[lt.ComponentType.BATTERY, lt.InandOutputType.ELECTRICITY_CONSUMPTION_EMS_CONTROLLED],
            source_weight=6,
        )
        manager.inputs[-1].source_output = outputs.battery
        manager.add_component_output(
            source_output_name="LoadingPowerInputForBattery_",
            source_tags=[lt.ComponentType.BATTERY, lt.InandOutputType.ELECTRICITY_TARGET],
            source_load_type=lt.LoadTypes.ELECTRICITY,
            source_unit=lt.Units.WATT,
            source_weight=6,
            output_description="Target electricity for the battery.",
        )

        if not with_limits:
            return
        for field_name, limit_tag in (
            ("MaximumChargingPowerInWatt", lt.InandOutputType.MAXIMUM_CHARGING_POWER),
            ("MinimumChargingPowerInWatt", lt.InandOutputType.MINIMUM_CHARGING_POWER),
        ):
            limit_output = cp.ComponentOutput(
                battery_name,
                field_name,
                lt.LoadTypes.ELECTRICITY,
                lt.Units.WATT,
                output_description="a charging limit of the battery",
                component_id=ComponentID(name=battery_name),
            )
            manager.add_component_input_and_connect(
                source_object_name=battery_name,
                source_component_output=field_name,
                source_load_type=lt.LoadTypes.ELECTRICITY,
                source_unit=lt.Units.WATT,
                source_tags=[lt.ComponentType.BATTERY, limit_tag],
                source_weight=999,
            )
            manager.inputs[-1].source_output = limit_output
            if limit_tag == lt.InandOutputType.MAXIMUM_CHARGING_POWER:
                outputs.battery_maximum_charging_power = limit_output
            else:
                outputs.battery_minimum_charging_power = limit_output

    @staticmethod
    def indexed_step_values(
        manager: controller_l2_energy_management_system.L2GenericEnergyManagementSystem,
        outputs: "TestSurplusHysteresis.ParticipantOutputs",
    ) -> cp.SingleTimeStepValues:
        """Give every output its index, as the simulator would, and return step values with the heat pump at 1000 W.

        Returns:
            The step values.
        """
        all_outputs = [*outputs.all(), *manager.outputs]
        for index, output in enumerate(all_outputs):
            output.global_index = index
        stsv = cp.SingleTimeStepValues(len(all_outputs))
        stsv.set_output_value(outputs.heat_pump, 1000.0)
        return stsv

    @staticmethod
    def hot_water_raise_in_kelvin(
        manager: controller_l2_energy_management_system.L2GenericEnergyManagementSystem,
        pv_output: cp.ComponentOutput,
        stsv: cp.SingleTimeStepValues,
        surplus_in_watt: float,
    ) -> float:
        """Run one pass with the PV production that leaves this surplus beside the heat pump's 1000 W.

        Returns:
            The hot-water set-temperature raise the manager publishes, in K.
        """
        stsv.set_output_value(pv_output, 1000.0 + surplus_in_watt)
        manager.i_restore_state()
        manager.i_simulate(0, stsv, False)
        return stsv.values[manager.domestic_hot_water_storage_temperature_modifier.global_index]

    @pytest.mark.base
    def test_the_band_keeps_the_decision_of_the_previous_step_not_of_the_previous_pass(self) -> None:
        """Catches a decision that advances inside ``i_simulate``, which would make a pass depend on the pass before.

        A surplus inside the band keeps the decision the last step converged to, whatever an earlier pass of the
        same step decided; the converged decision becomes the next step's start only through ``i_save_state``.
        """
        manager, pv_output, stsv = self.manager_with_pv_and_hot_water_heat_pump()
        offset_in_kelvin = manager.domestic_hot_water_storage_temperature_offset_value
        manager.i_save_state()
        assert self.hot_water_raise_in_kelvin(manager, pv_output, stsv, 200.0) == offset_in_kelvin
        assert self.hot_water_raise_in_kelvin(manager, pv_output, stsv, 5e-12) == 0.0
        assert self.hot_water_raise_in_kelvin(manager, pv_output, stsv, 200.0) == offset_in_kelvin
        manager.i_save_state()
        assert self.hot_water_raise_in_kelvin(manager, pv_output, stsv, -5e-12) == offset_in_kelvin
        assert self.hot_water_raise_in_kelvin(manager, pv_output, stsv, -200.0) == 0.0

    def manager_with_battery(
        self, maximum_charging_power_in_watt: float, minimum_charging_power_in_watt: float
    ) -> Tuple[
        controller_l2_energy_management_system.L2GenericEnergyManagementSystem,
        "TestSurplusHysteresis.ParticipantOutputs",
        cp.SingleTimeStepValues,
    ]:
        """Build a manager with PV, a hot-water heat pump drawing 1000 W and a battery with these charging limits.

        Returns:
            The manager, the participants' outputs and the step values.
        """
        manager, outputs = self.manager_with_pv_and_heat_pump_outputs()
        self.wire_battery(manager, outputs)
        manager.i_prepare_simulation()
        stsv = self.indexed_step_values(manager, outputs)
        stsv.set_output_value(cast(cp.ComponentOutput, outputs.battery_maximum_charging_power), maximum_charging_power_in_watt)
        stsv.set_output_value(cast(cp.ComponentOutput, outputs.battery_minimum_charging_power), minimum_charging_power_in_watt)
        return manager, outputs, stsv

    @staticmethod
    def one_pass(
        manager: controller_l2_energy_management_system.L2GenericEnergyManagementSystem,
        outputs: "TestSurplusHysteresis.ParticipantOutputs",
        stsv: cp.SingleTimeStepValues,
        *,
        pv_production_in_watt: float,
        realized_battery_power_in_watt: float,
    ) -> Tuple[float, float]:
        """Run one pass from the saved state with this PV production and the battery's answer to an earlier offer.

        Returns:
            The hot-water set-temperature raise in K and the published grid balance in W.
        """
        stsv.set_output_value(outputs.pv, pv_production_in_watt)
        stsv.set_output_value(cast(cp.ComponentOutput, outputs.battery), realized_battery_power_in_watt)
        manager.i_restore_state()
        manager.i_simulate(0, stsv, False)
        return (
            stsv.values[manager.domestic_hot_water_storage_temperature_modifier.global_index],
            stsv.values[manager.total_electricity_to_or_from_grid.global_index],
        )

    @pytest.mark.base
    def test_the_battery_share_comes_from_its_limits_and_not_from_its_answer(self) -> None:
        """Catches a decision taken on the battery's answer to an earlier pass's offer, which makes the passes cycle.

        With 3000 W of PV beside 1000 W of heat pump, a battery that can take 1500 W leaves 500 W of surplus, and the
        set temperatures are raised whatever the battery answered before. The published grid balance still books the
        battery's realized power.
        """
        manager, outputs, stsv = self.manager_with_battery(1500.0, 200.0)
        offset_in_kelvin = manager.domestic_hot_water_storage_temperature_offset_value
        manager.i_save_state()
        for realized_battery_power_in_watt in (2000.0, 0.0, -3000.0, 1500.0):
            raise_in_kelvin, grid_balance_in_watt = self.one_pass(
                manager, outputs, stsv, pv_production_in_watt=3000.0, realized_battery_power_in_watt=realized_battery_power_in_watt
            )
            assert raise_in_kelvin == offset_in_kelvin
            assert grid_balance_in_watt == pytest.approx(2000.0 - realized_battery_power_in_watt)

    @pytest.mark.base
    def test_a_battery_that_takes_the_whole_surplus_keeps_the_previous_decision(self) -> None:
        """Catches a battery charging below its maximum read as a surplus or a deficit: what it takes leaves zero."""
        manager, outputs, stsv = self.manager_with_battery(5000.0, 200.0)
        manager.i_save_state()
        raise_in_kelvin, _ = self.one_pass(manager, outputs, stsv, pv_production_in_watt=3000.0, realized_battery_power_in_watt=0.0)
        assert raise_in_kelvin == 0.0

    @pytest.mark.base
    def test_a_surplus_below_the_batterys_minimum_raises(self) -> None:
        """Catches a surplus the battery does not take, because it lies below its minimum, kept from the raise."""
        manager, outputs, stsv = self.manager_with_battery(5000.0, 200.0)
        manager.i_save_state()
        raise_in_kelvin, _ = self.one_pass(manager, outputs, stsv, pv_production_in_watt=1059.0, realized_battery_power_in_watt=0.0)
        assert raise_in_kelvin == manager.domestic_hot_water_storage_temperature_offset_value

    @pytest.mark.base
    def test_a_raise_that_needs_the_battery_to_discharge_ends(self) -> None:
        """Catches a raise kept alive by the battery: only PV electricity keeps it.

        The raised heat pump draws 1000 W beside 800 W of PV, and the battery discharges the missing 200 W. The
        realized balance is zero, inside the band, which kept the raise before; counting the battery only as a sink
        leaves a deficit of 200 W, and the raise ends.
        """
        manager, outputs, stsv = self.manager_with_battery(5000.0, 200.0)
        manager.state = controller_l2_energy_management_system.EMSState(set_temperatures_are_raised=True)
        manager.i_save_state()
        raise_in_kelvin, grid_balance_in_watt = self.one_pass(
            manager, outputs, stsv, pv_production_in_watt=800.0, realized_battery_power_in_watt=-200.0
        )
        assert grid_balance_in_watt == pytest.approx(0.0)
        assert raise_in_kelvin == 0.0

    @pytest.mark.base
    def test_a_battery_without_its_limits_is_refused(self) -> None:
        """Catches a battery whose limits nobody wired, refused before the loop rather than at its first step."""
        manager, outputs = self.manager_with_pv_and_heat_pump_outputs()
        self.wire_battery(manager, outputs, with_limits=False)
        with pytest.raises(ValueError, match="MaximumChargingPowerInWatt"):
            manager.i_prepare_simulation()

    @pytest.mark.base
    def test_the_manager_is_safe_to_iterate(self) -> None:
        """Catches state written in ``i_simulate`` or not restored: any passes before must not change the next one.

        The iteration-safety test: save, run passes with other inputs, restore and run with input X; the outputs must
        equal those of a fresh save followed by one pass with X.
        """

        def outputs_after(earlier_passes: List[Tuple[float, float]]) -> List[float]:
            manager, outputs, stsv = self.manager_with_battery(1500.0, 200.0)
            manager.i_simulate(0, stsv, False)
            manager.i_save_state()
            for pv_production_in_watt, realized_battery_power_in_watt in earlier_passes:
                self.one_pass(
                    manager,
                    outputs,
                    stsv,
                    pv_production_in_watt=pv_production_in_watt,
                    realized_battery_power_in_watt=realized_battery_power_in_watt,
                )
            self.one_pass(manager, outputs, stsv, pv_production_in_watt=1100.0, realized_battery_power_in_watt=50.0)
            return list(stsv.values)

        assert outputs_after([(9000.0, 1500.0), (0.0, -800.0), (2600.0, 0.0)]) == outputs_after([])


@pytest.mark.base
def test_preparation_derives_the_participants_and_pairs_their_inputs() -> None:
    """Catches participant derivation left in the first i_simulate instead of the preparation.

    The ranked inputs, dispatch outputs and battery limits come from the wiring alone, so preparation fills them
    once before the loop: the first pass is already a function of the manager's state and inputs.
    """
    manager, outputs = TestSurplusHysteresis.manager_with_pv_and_heat_pump_outputs()
    TestSurplusHysteresis.wire_battery(manager, outputs)
    assert not manager.inputs_sorted
    assert not manager.battery_charging_limit_inputs

    manager.i_prepare_simulation()

    assert [item.src_object_name for item in manager.inputs_sorted] == ["HeatPump", "Battery"]
    assert manager.component_types_sorted == [lt.ComponentType.HEAT_PUMP_DHW, lt.ComponentType.BATTERY]
    assert [item.src_object_name for item in manager.production_inputs] == ["PV"]
    assert list(manager.battery_charging_limit_inputs) == ["Battery"]
    assert manager.heat_pump_information is None


@pytest.mark.base
def test_preparation_refuses_a_ranked_participant_without_a_dispatch_output() -> None:
    """Catches a ranked participant whose dispatch output is missing, refused before the loop rather than at step 0."""
    manager = _energy_manager()
    _wire_measured_participant(manager, "HeatPump", lt.ComponentType.HEAT_PUMP_DHW, 3)

    with pytest.raises(ValueError, match="Lengths of inputs, component types, and outputs must match"):
        manager.i_prepare_simulation()


class TestHoldUnderForcedConvergence:
    """The energy manager keeps its set-temperature raise under forced convergence and keeps booking realized values.

    The house has PV, a space-heating heat pump at weight 2, a hot-water heat pump at weight 3, a car at weight 5 and
    a battery at weight 6. An unforced pass with a surplus raises the set temperatures; a forced pass after it sees
    a deficit, because the participants draw more. The heat pump publishes a full load of 3,000 W and a minimum load
    of 1,500 W, and its hot-water charge is its own need, so its own need is the hot-water draw of 1,000 W and PV
    mode needs 500 W more: it switches on at a budget of 600 W and stays on down to 400 W.
    """

    #: The PV production of the unforced pass, in W: 3,000 W left after the two heat pumps' 1,000 W each.
    UNFORCED_PV_PRODUCTION_IN_WATT: ClassVar[float] = 5000.0
    #: The PV production of the forced pass, in W: 1,500 W short of the two heat pumps' draw.
    FORCED_PV_PRODUCTION_IN_WATT: ClassVar[float] = 500.0

    @dataclass
    class House:
        """A manager wired to its participants, the step values, and the outputs a test reads or sets."""

        manager: controller_l2_energy_management_system.L2GenericEnergyManagementSystem
        stsv: cp.SingleTimeStepValues
        pv: cp.ComponentOutput
        space_heating_draw: cp.ComponentOutput
        hot_water_draw: cp.ComponentOutput
        car_draw: cp.ComponentOutput
        battery_power: cp.ComponentOutput
        space_heating_signal: cp.ComponentOutput
        hot_water_signal: cp.ComponentOutput
        car_offer: cp.ComponentOutput
        battery_offer: cp.ComponentOutput

        def value(self, output: cp.ComponentOutput) -> float:
            """Return an output's value in the step values."""
            return self.stsv.values[output.global_index]

        def one_pass(
            self, *, pv_production_in_watt: float, car_draw_in_watt: float, battery_power_in_watt: float, forced: bool
        ) -> None:
            """Run one pass, as the simulator does: restore, then simulate with these participant values.

            Args:
                pv_production_in_watt: The PV production, in W.
                car_draw_in_watt: The car's realized charging power, in W.
                battery_power_in_watt: The battery's realized power, in W; negative while it discharges.
                forced: Whether the simulator forces the step to converge.
            """
            self.stsv.set_output_value(self.pv, pv_production_in_watt)
            self.stsv.set_output_value(self.car_draw, car_draw_in_watt)
            self.stsv.set_output_value(self.battery_power, battery_power_in_watt)
            self.manager.i_restore_state()
            self.manager.i_simulate(0, self.stsv, forced)

    @staticmethod
    def steered_participant(
        manager: controller_l2_energy_management_system.L2GenericEnergyManagementSystem,
        name: str,
        component_type: lt.ComponentType,
        weight: int,
    ) -> Tuple[cp.ComponentOutput, cp.ComponentOutput]:
        """Wire a participant's draw to the manager and grow the manager's signal output for it.

        Returns:
            The participant's draw output and the manager's signal output to it.
        """
        draw = _wire_measured_participant(manager, name, component_type, weight)
        signal = manager.add_component_output(
            source_output_name=f"SignalTo{name}_",
            source_tags=[component_type, lt.InandOutputType.ELECTRICITY_TARGET],
            source_load_type=lt.LoadTypes.ELECTRICITY,
            source_unit=lt.Units.WATT,
            source_weight=weight,
            output_description=f"The manager's signal to {name}.",
        )
        return draw, signal

    def house(self, incentive_signals_are_on: bool = True) -> "TestHoldUnderForcedConvergence.House":
        """Build the house, index every output as the simulator would, and set the draws and battery limits.

        Each heat pump draws 1,000 W; the battery takes up to 1,500 W and nothing below 200 W.

        Args:
            incentive_signals_are_on: Whether the manager publishes incentive signals.

        Returns:
            The house, its start-of-step state saved.
        """
        manager, outputs = TestSurplusHysteresis.manager_with_pv_and_heat_pump_outputs(incentive_signals_are_on)
        space_heating_draw, space_heating_signal = self.steered_participant(
            manager, "SpaceHeatingHeatPump", lt.ComponentType.HEAT_PUMP_BUILDING, 2
        )
        car_draw, car_offer = self.steered_participant(manager, "Car", lt.ComponentType.CAR_BATTERY, 5)
        TestSurplusHysteresis.wire_battery(manager, outputs)
        information = _wire_heat_pump_information(manager)
        all_outputs = [*outputs.all(), space_heating_draw, car_draw, *information.all(), *manager.outputs]
        for index, output in enumerate(all_outputs):
            output.global_index = index
        stsv = cp.SingleTimeStepValues(len(all_outputs))
        stsv.set_output_value(outputs.heat_pump, 1000.0)
        stsv.set_output_value(space_heating_draw, 1000.0)
        stsv.set_output_value(information.full_load, 3000.0)
        stsv.set_output_value(information.minimum_load, 1500.0)
        stsv.set_output_value(cast(cp.ComponentOutput, information.hot_water_own_charge), 1.0)
        stsv.set_output_value(cast(cp.ComponentOutput, outputs.battery_maximum_charging_power), 1500.0)
        stsv.set_output_value(cast(cp.ComponentOutput, outputs.battery_minimum_charging_power), 200.0)
        signals = {output.field_name: output for output in manager.outputs}
        manager.i_prepare_simulation()
        manager.i_save_state()
        return self.House(
            manager=manager,
            stsv=stsv,
            pv=outputs.pv,
            space_heating_draw=space_heating_draw,
            hot_water_draw=outputs.heat_pump,
            car_draw=car_draw,
            battery_power=cast(cp.ComponentOutput, outputs.battery),
            space_heating_signal=space_heating_signal,
            hot_water_signal=signals["ElectricityToOrFromGridOfDHWHeatPump_3"],
            car_offer=car_offer,
            battery_offer=signals["LoadingPowerInputForBattery_6"],
        )

    def raised_then_forced_into_a_deficit(self) -> "TestHoldUnderForcedConvergence.House":
        """Run an unforced pass with a surplus and then a forced pass with a deficit.

        The unforced pass leaves 3,000 W after the heat pumps: the car, drawing nothing, is offered 3,000 W, the
        battery 3,000 W, and its share of 1,500 W leaves 1,500 W. The raise's budget, with the own need of 1,000 W in
        place of the two draws, is 2,500 W, so PV mode raises the set temperatures. In the forced pass the PV produces
        500 W, the car draws 1,000 W and the battery discharges 200 W.

        Returns:
            The house after the forced pass.
        """
        house = self.house()
        house.one_pass(
            pv_production_in_watt=self.UNFORCED_PV_PRODUCTION_IN_WATT,
            car_draw_in_watt=0.0,
            battery_power_in_watt=0.0,
            forced=False,
        )
        house.one_pass(
            pv_production_in_watt=self.FORCED_PV_PRODUCTION_IN_WATT,
            car_draw_in_watt=1000.0,
            battery_power_in_watt=-200.0,
            forced=True,
        )
        return house

    @pytest.mark.base
    def test_a_forced_pass_keeps_the_raise_and_offers_this_pass_s_surplus(self) -> None:
        """Catches the manager re-deciding its raise under forced convergence, or holding the battery's offer.

        The forced pass sees a deficit, on which an unforced pass would end the raise. The three modifiers keep the
        values of the unforced pass. The car and the battery are offered the surplus of the forced pass itself: 500 W
        of PV less 2,000 W of heat pumps leave the car -1,500 W, and its 1,000 W leave the battery -2,500 W. A held
        offer of 3,000 W would let the battery charge from the grid on a surplus that is gone.
        """
        house = self.raised_then_forced_into_a_deficit()
        manager = house.manager

        assert house.value(manager.building_indoor_temperature_modifier) == (
            manager.building_indoor_temperature_offset_in_kelvin
        )
        assert house.value(manager.space_heating_water_storage_temperature_modifier) == (
            manager.space_heating_water_storage_temperature_offset_value
        )
        assert house.value(manager.domestic_hot_water_storage_temperature_modifier) == (
            manager.domestic_hot_water_storage_temperature_offset_value
        )
        assert manager.building_indoor_temperature_offset_in_kelvin != 0.0
        assert house.value(house.car_offer) == pytest.approx(-1500.0)
        assert house.value(house.battery_offer) == pytest.approx(-2500.0)

    @pytest.mark.base
    def test_a_forced_pass_keeps_the_power_target(self) -> None:
        """Catches a power target re-decided under forced convergence, which would let the heat pump's ratio move.

        The unforced pass sends the heat pump its own need of 1,000 W plus the budget of 2,500 W, at most its full load
        of 3,000 W; the forced pass, whose deficit would end PV mode, keeps it.
        """
        house = self.raised_then_forced_into_a_deficit()
        assert house.value(house.manager.heat_pump_electrical_power_target) == pytest.approx(3000.0)

    @pytest.mark.base
    def test_a_forced_pass_books_the_realized_values(self) -> None:
        """Catches the bookkeeping frozen with the decisions, which would put a wrong balance into the KPIs.

        In the forced pass 500 W of PV meet 2,000 W of heat pumps and 1,000 W of car, and the battery covers 200 W:
        the grid supplies 2,300 W. The total consumption sums the realized powers of the steered participants, the
        battery's -200 W included, to 2,800 W, and the heat pumps' signals book their grid shares, 500 W and 1,000 W.
        """
        house = self.raised_then_forced_into_a_deficit()
        manager = house.manager

        assert house.value(manager.total_electricity_to_or_from_grid) == pytest.approx(-2300.0)
        assert house.value(manager.total_electricity_consumption_channel) == pytest.approx(2800.0)
        assert house.value(house.space_heating_signal) == pytest.approx(-500.0)
        assert house.value(house.hot_water_signal) == pytest.approx(-1000.0)

    @pytest.mark.base
    def test_the_step_after_a_forced_step_starts_from_the_held_decision(self) -> None:
        """Catches a saved state that differs from the decision the held outputs show.

        The step started without a raise, its last unforced pass raised, and the forced pass held the raise. The
        saved state is the raise, so a pass of the next step with a budget inside PV mode's band keeps it: 3,000 W of
        PV less the own need of 1,000 W and the battery's 1,500 W leave 500 W, between the 400 W PV mode stays on at
        and the 600 W it switches on at.
        """
        house = self.raised_then_forced_into_a_deficit()
        manager = house.manager
        manager.i_save_state()

        held_decision = controller_l2_energy_management_system.EMSState(set_temperatures_are_raised=True)
        assert manager.previous_state == held_decision
        house.one_pass(pv_production_in_watt=3000.0, car_draw_in_watt=0.0, battery_power_in_watt=0.0, forced=False)
        assert house.value(manager.domestic_hot_water_storage_temperature_modifier) == (
            manager.domestic_hot_water_storage_temperature_offset_value
        )

    @pytest.mark.base
    def test_off_mode_publishes_no_incentives_in_unforced_and_forced_passes(self) -> None:
        """Catches an off switch that still raises set temperatures, targets the heat pump, or decides in a forced pass.

        The same large surplus raises all three modifiers and sends the heat pump 3,000 W with the switch on. With
        the switch off every incentive stays at zero after both the unforced pass and the forced pass whose deficit
        would end a raise, and the car's charge controller is told that surplus control is off.
        """
        off_house = self.house(incentive_signals_are_on=False)
        on_house = self.house()
        assert controller_l2_energy_management_system.EMSConfig.preset_optimize_own_consumption(
            "Default"
        ).incentive_signals_are_on

        def assert_incentives(house: "TestHoldUnderForcedConvergence.House", incentives_are_on: bool) -> None:
            manager = house.manager
            expected_building_modifier = (
                manager.building_indoor_temperature_offset_in_kelvin if incentives_are_on else 0.0
            )
            expected_storage_modifier = (
                manager.space_heating_water_storage_temperature_offset_value if incentives_are_on else 0.0
            )
            expected_hot_water_modifier = (
                manager.domestic_hot_water_storage_temperature_offset_value if incentives_are_on else 0.0
            )
            assert house.value(manager.building_indoor_temperature_modifier) == expected_building_modifier
            assert house.value(manager.space_heating_water_storage_temperature_modifier) == expected_storage_modifier
            assert house.value(manager.domestic_hot_water_storage_temperature_modifier) == expected_hot_water_modifier
            expected_power_target = pytest.approx(3000.0, rel=1e-9) if incentives_are_on else 0.0
            assert house.value(manager.heat_pump_electrical_power_target) == expected_power_target
            assert house.value(manager.surplus_control_is_off_channel) == (0.0 if incentives_are_on else 1.0)
            assert manager.state.set_temperatures_are_raised is incentives_are_on

        for house, incentives_are_on in ((off_house, False), (on_house, True)):
            house.one_pass(
                pv_production_in_watt=self.UNFORCED_PV_PRODUCTION_IN_WATT,
                car_draw_in_watt=0.0,
                battery_power_in_watt=0.0,
                forced=False,
            )
            assert_incentives(house, incentives_are_on)
            house.one_pass(
                pv_production_in_watt=self.FORCED_PV_PRODUCTION_IN_WATT,
                car_draw_in_watt=1000.0,
                battery_power_in_watt=-200.0,
                forced=True,
            )
            assert_incentives(house, incentives_are_on)

    @pytest.mark.base
    @pytest.mark.parametrize(
        ("pv_production_in_watt", "car_draw_in_watt", "battery_power_in_watt", "district_in_watt"),
        [
            # Deficit step: battery covers part of the shortfall, no raise decided.
            (500.0, 1000.0, -200.0, 400.0),
            # Moderate surplus step: positive battery offer (500 W) below PV-mode switch-on threshold, no raise.
            (2100.0, 0.0, 500.0, 400.0),
        ],
    )
    def test_off_mode_keeps_offers_grid_balance_and_consumers_grid_shares(
        self,
        pv_production_in_watt: float,
        car_draw_in_watt: float,
        battery_power_in_watt: float,
        district_in_watt: float,
    ) -> None:
        """Catches the off switch also turning off self-consumption dispatch, metering or the consumers' grid shares.

        Both a deficit step and a below-threshold surplus step decide no raise with the switch on, so every other
        output has to be identical with it off: the car's and the battery's offers, the grid balance, the total
        consumption, the non-zero district pass-through and the heat pumps' grid-share signals.
        """
        off_house = self.house(incentive_signals_are_on=False)
        on_house = self.house()
        for house in (off_house, on_house):
            district_output = cp.ComponentOutput(
                "DistrictEMS",
                "UnusedElectricity",
                lt.LoadTypes.ELECTRICITY,
                lt.Units.WATT,
                component_id=ComponentID("DistrictEMS"),
            )
            district_output.global_index = len(house.stsv.values)
            house.stsv.values.append(district_in_watt)
            house.manager.electricity_to_building_from_district.source_output = district_output
            house.one_pass(
                pv_production_in_watt=pv_production_in_watt,
                car_draw_in_watt=car_draw_in_watt,
                battery_power_in_watt=battery_power_in_watt,
                forced=False,
            )
        assert on_house.value(on_house.manager.building_indoor_temperature_modifier) == 0.0
        assert off_house.value(off_house.manager.electricity_to_building_from_district_output) == pytest.approx(
            district_in_watt, abs=1e-9
        )

        # Both houses read the same inputs and the dispatch is pure arithmetic; 1e-9 W only absorbs float noise.
        pairs = (
            (off_house.battery_offer, on_house.battery_offer),
            (off_house.car_offer, on_house.car_offer),
            (off_house.space_heating_signal, on_house.space_heating_signal),
            (off_house.hot_water_signal, on_house.hot_water_signal),
            (off_house.manager.total_electricity_to_or_from_grid, on_house.manager.total_electricity_to_or_from_grid),
            (
                off_house.manager.total_electricity_consumption_channel,
                on_house.manager.total_electricity_consumption_channel,
            ),
            (
                off_house.manager.electricity_to_building_from_district_output,
                on_house.manager.electricity_to_building_from_district_output,
            ),
        )
        for off_output, on_output in pairs:
            assert off_house.value(off_output) == pytest.approx(on_house.value(on_output), abs=1e-9)

    @pytest.mark.base
    @pytest.mark.parametrize("bad_value", [None, "false", 1])
    def test_ems_config_refuses_non_bool_incentive_switch_and_keeps_positional_order(self, bad_value: Any) -> None:
        """Catches a non-bool incentive switch silently flipping mode or a shifted positional EMSConfig field."""
        with pytest.raises(ValueError, match="incentive_signals_are_on"):
            controller_l2_energy_management_system.EMSConfig(
                component_id=ComponentID("EMS"),
                incentive_signals_are_on=bad_value,
            )
        positional = controller_l2_energy_management_system.EMSConfig(
            ComponentID("EMS"), "optimize_own_consumption", 0
        )
        assert positional.strategy == "optimize_own_consumption"
        assert positional.limit_to_shave == 0
        assert positional.incentive_signals_are_on is True

    @pytest.mark.base
    def test_off_mode_still_reports_component_kpis(self) -> None:
        """Catches off mode leaving the manager without the sorted inputs its dispatch KPIs read.

        Two steps of a space-heating grid share of -500 W and -1,000 W at 900 s give 0.375 kWh from the grid.
        """
        house = self.house(incentive_signals_are_on=False)
        house.one_pass(
            pv_production_in_watt=self.FORCED_PV_PRODUCTION_IN_WATT,
            car_draw_in_watt=1000.0,
            battery_power_in_watt=-200.0,
            forced=False,
        )
        results = pd.DataFrame({house.space_heating_signal.field_name: [-500.0, -1000.0]})

        entries = house.manager.component_kpi_entries(all_outputs=[house.space_heating_signal], postprocessing_results=results)

        grid_share = [entry for entry in entries if entry.name == "Space heating heat pump electricity from grid"]
        assert len(grid_share) == 1
        assert grid_share[0].unit == "kWh"
        assert grid_share[0].value == pytest.approx(0.375, rel=1e-9)


class TestPvMode:
    """The raise as PV mode: decided on a budget with the heat pump's own need in place of its draw, with a target."""

    MANAGER = controller_l2_energy_management_system.L2GenericEnergyManagementSystem

    #: The budget through the ranking: participant, budget before in W, realized change in W, own need in W, after.
    BUDGETS = [
        (lt.ComponentType.HEAT_PUMP_BUILDING, 3000.0, -2500.0, 500.0, 2500.0),
        (lt.ComponentType.HEAT_PUMP_BUILDING, 300.0, -2500.0, 500.0, -200.0),
        (lt.ComponentType.HEAT_PUMP_DHW, 2500.0, -2000.0, 500.0, 2500.0),
        (lt.ComponentType.RESIDENTS, 2500.0, -700.0, 500.0, 1800.0),
        (lt.ComponentType.SOLAR_THERMAL_SYSTEM, 1800.0, -50.0, 500.0, 1750.0),
        (lt.ComponentType.CHP, 0.0, 1000.0, 500.0, 1000.0),
    ]

    @pytest.mark.base
    @pytest.mark.parametrize(("component_type", "budget_in_watt", "change_in_watt", "own_in_watt", "expected_in_watt"), BUDGETS)
    def test_every_budget_row(
        self, component_type: lt.ComponentType, budget_in_watt: float, change_in_watt: float, own_in_watt: float, expected_in_watt: float
    ) -> None:
        """Catches the heat pump's draw, which contains the raise's extra draw, counted in the budget the raise is decided on.

        The space-heating heat pump takes its own need, its hot water nothing (that is in the own need), every other
        participant its realized change.
        """
        assert self.MANAGER.raise_budget_after_participant_in_watt(
            budget_in_watt=budget_in_watt,
            component_type=component_type,
            realized_change_in_watt=change_in_watt,
            heat_pump_own_need_in_watt=own_in_watt,
        ) == pytest.approx(expected_in_watt)

    @pytest.mark.base
    @pytest.mark.parametrize(
        ("space_heating_in_watt", "hot_water_in_watt", "own_charge", "expected_in_watt"),
        [(800.0, 2000.0, True, 2000.0), (800.0, 2000.0, False, 800.0), (0.0, 0.0, False, 0.0), (0.0, 1500.0, True, 1500.0)],
    )
    def test_the_own_need_is_the_hot_water_draw_only_on_an_own_charge(
        self, space_heating_in_watt: float, hot_water_in_watt: float, own_charge: bool, expected_in_watt: float
    ) -> None:
        """Catches a hot-water charge that only the raise started counted as own need, which ends the raise it caused.

        On a charge the hot-water controller would run on its own the heat pump draws for it and space heating waits;
        otherwise the own need is the space-heating controller's.
        """
        assert self.MANAGER.heat_pump_own_need_in_watt(
            space_heating_own_need_in_watt=space_heating_in_watt,
            hot_water_draw_in_watt=hot_water_in_watt,
            hot_water_charge_is_own_need=own_charge,
        ) == expected_in_watt

    @pytest.mark.base
    @pytest.mark.parametrize(("space_heating_in_watt", "hot_water_in_watt"), [(-1.0, 0.0), (0.0, -1.0)])
    def test_a_negative_own_need_or_draw_is_refused(self, space_heating_in_watt: float, hot_water_in_watt: float) -> None:
        """Catches a negative own need that would inflate the budget without a word."""
        with pytest.raises(ValueError, match="must not be negative"):
            self.MANAGER.heat_pump_own_need_in_watt(
                space_heating_own_need_in_watt=space_heating_in_watt,
                hot_water_draw_in_watt=hot_water_in_watt,
                hot_water_charge_is_own_need=False,
            )

    #: PV mode's transitions: budget in W, own need in W, minimum load in W, previous step's decision, the decision.
    TRANSITIONS = [
        (700.0, 0.0, 600.0, False, True),
        (699.9, 0.0, 600.0, False, False),
        (650.0, 0.0, 600.0, True, True),
        (500.0, 0.0, 600.0, True, True),
        (499.9, 0.0, 600.0, True, False),
        (650.0, 300.0, 600.0, False, True),
        (350.0, 300.0, 600.0, False, False),
        (200.0, 300.0, 600.0, True, True),
        (150.0, 300.0, 600.0, True, False),
        (100.0, 800.0, 600.0, False, True),
        (99.0, 800.0, 600.0, False, False),
        (0.01, 800.0, 600.0, True, True),
        (0.005, 800.0, 600.0, True, False),
        (-50.0, 800.0, 600.0, True, False),
    ]

    @pytest.mark.base
    @pytest.mark.parametrize(("budget_in_watt", "own_in_watt", "minimum_in_watt", "previous", "expected"), TRANSITIONS)
    def test_every_transition_of_pv_mode(
        self, budget_in_watt: float, own_in_watt: float, minimum_in_watt: float, previous: bool, expected: bool
    ) -> None:
        """Catches a threshold off its edge, a band that is not held from the previous step, or PV mode on grid power.

        On at the minimum load's extra draw plus 100 W, edge included; kept down to that minus 100 W, edge included;
        never kept on a budget below 0.01 W.
        """
        assert self.MANAGER.runs_pv_mode(
            raise_budget_in_watt=budget_in_watt,
            own_need_in_watt=own_in_watt,
            minimum_load_electrical_power_in_watt=minimum_in_watt,
            pv_mode_in_previous_step=previous,
        ) is expected

    @pytest.mark.base
    @pytest.mark.parametrize(
        ("own_in_watt", "budget_in_watt", "minimum_in_watt", "full_in_watt", "expected_in_watt"),
        [
            (300.0, 900.0, 450.0, 1500.0, 1200.0),
            (300.0, 2000.0, 450.0, 1500.0, 1500.0),
            (0.0, 300.0, 450.0, 1500.0, 450.0),
            (0.0, 1500.0, 1500.0, 1500.0, 1500.0),
        ],
    )
    def test_every_power_target(
        self, own_in_watt: float, budget_in_watt: float, minimum_in_watt: float, full_in_watt: float, expected_in_watt: float
    ) -> None:
        """Catches a target outside the heat pump's range, or one that leaves the own need out of what it may draw."""
        assert self.MANAGER.pv_mode_power_target_in_watt(
            own_need_in_watt=own_in_watt,
            raise_budget_in_watt=budget_in_watt,
            minimum_load_electrical_power_in_watt=minimum_in_watt,
            full_load_electrical_power_in_watt=full_in_watt,
        ) == pytest.approx(expected_in_watt)

    @pytest.mark.base
    @pytest.mark.parametrize(("minimum_in_watt", "full_in_watt"), [(1600.0, 1500.0), (-1.0, 1500.0)])
    def test_an_impossible_load_range_is_refused(self, minimum_in_watt: float, full_in_watt: float) -> None:
        """Catches a minimum above the full load, which would clamp the target to a power the heat pump cannot draw."""
        with pytest.raises(ValueError, match="minimum-load electricity"):
            self.MANAGER.pv_mode_power_target_in_watt(
                own_need_in_watt=0.0,
                raise_budget_in_watt=1000.0,
                minimum_load_electrical_power_in_watt=minimum_in_watt,
                full_load_electrical_power_in_watt=full_in_watt,
            )

    @staticmethod
    def house(
        participant: lt.ComponentType, *, informed: bool
    ) -> Tuple[controller_l2_energy_management_system.L2GenericEnergyManagementSystem, cp.ComponentOutput, cp.ComponentOutput, cp.SingleTimeStepValues]:
        """A manager fed by PV and one heat-pump participant at its default weight, and step values for it.

        With ``informed``, the heat pump's full load (1,500 W), minimum load (450 W) and own need (0 W) are wired too.

        Returns:
            The manager, the PV output, the heat pump's draw output and the step values.
        """
        manager = _energy_manager()
        pv = _wire_measured_signal(manager, "PV", "ElectricityOutput", [lt.ComponentType.PV, lt.InandOutputType.ELECTRICITY_PRODUCTION])
        weight = controller_l2_energy_management_system.L2GenericEnergyManagementSystem.DEFAULT_WEIGHTS[participant]
        draw = _wire_measured_participant(manager, "HeatPump", participant, weight)
        manager.add_component_output(
            source_output_name="SignalToHeatPump_",
            source_tags=[participant, lt.InandOutputType.ELECTRICITY_TARGET],
            source_load_type=lt.LoadTypes.ELECTRICITY,
            source_unit=lt.Units.WATT,
            source_weight=weight,
            output_description="The manager's signal to the heat pump.",
        )
        outputs = [pv, draw]
        information = _wire_heat_pump_information(manager, with_hot_water=False) if informed else None
        if information is not None:
            outputs += information.all()
        all_outputs = [*outputs, *manager.outputs]
        for index, output in enumerate(all_outputs):
            output.global_index = index
        stsv = cp.SingleTimeStepValues(len(all_outputs))
        if information is not None:
            stsv.set_output_value(information.full_load, 1500.0)
            stsv.set_output_value(information.minimum_load, 450.0)
        manager.i_prepare_simulation()
        manager.i_save_state()
        return manager, pv, draw, stsv

    @staticmethod
    def decisions_of_passes(
        manager: controller_l2_energy_management_system.L2GenericEnergyManagementSystem,
        draw: cp.ComponentOutput,
        stsv: cp.SingleTimeStepValues,
        draw_when_raised_in_watt: float,
    ) -> List[bool]:
        """Run six passes of one step in which the heat pump answers each raise decision, and return the decisions.

        The heat pump draws nothing without the raise and ``draw_when_raised_in_watt`` with it, as it would once its
        controller acts on the raised set points.
        """
        decisions = []
        for _ in range(6):
            manager.i_restore_state()
            manager.i_simulate(0, stsv, False)
            raised = manager.state.set_temperatures_are_raised
            decisions.append(raised)
            stsv.set_output_value(draw, draw_when_raised_in_watt if raised else 0.0)
        return decisions

    @pytest.mark.base
    def test_the_raise_does_not_switch_within_a_step_on_a_surplus_near_the_heat_pump_s_draw(self) -> None:
        """Catches a raise decided on a figure its own effect moves, which flips it between the passes of a step.

        1,000 W of PV and a heat pump that draws 1,500 W once raised. Decided on the surplus after the battery (here a
        hot-water heat pump, the case without a space-heating heat pump), the raise comes on with 1,000 W left, the
        heat pump's draw leaves -500 W, the raise goes off, and so on. Decided as PV mode, on the budget with the own
        need (0 W) in place of the draw, it stays on through every pass, and the target, 1,000 W, holds.
        """
        plain, plain_pv, plain_draw, plain_stsv = self.house(lt.ComponentType.HEAT_PUMP_DHW, informed=False)
        plain_stsv.set_output_value(plain_pv, 1000.0)
        assert self.decisions_of_passes(plain, plain_draw, plain_stsv, 1500.0) == [True, False, True, False, True, False]

        manager, pv, draw, stsv = self.house(lt.ComponentType.HEAT_PUMP_BUILDING, informed=True)
        stsv.set_output_value(pv, 1000.0)
        assert self.decisions_of_passes(manager, draw, stsv, 1500.0) == [True] * 6
        assert stsv.values[manager.heat_pump_electrical_power_target.global_index] == pytest.approx(1000.0)

    @pytest.mark.base
    def test_without_a_raise_the_target_is_zero(self) -> None:
        """Catches a target sent outside PV mode, which would make the controller modulate on no surplus.

        400 W of PV lie below the 450 W minimum load plus the 100 W margin.
        """
        manager, pv, draw, stsv = self.house(lt.ComponentType.HEAT_PUMP_BUILDING, informed=True)
        stsv.set_output_value(pv, 400.0)
        assert self.decisions_of_passes(manager, draw, stsv, 450.0) == [False] * 6
        assert stsv.values[manager.heat_pump_electrical_power_target.global_index] == 0.0

    @pytest.mark.base
    def test_a_space_heating_heat_pump_without_its_information_is_refused(self) -> None:
        """Catches a space-heating heat pump whose loads and own need nobody wired, refused before the loop."""
        with pytest.raises(ValueError, match="PV mode needs"):
            self.house(lt.ComponentType.HEAT_PUMP_BUILDING, informed=False)


@pytest.mark.base
def test_the_car_is_offered_the_surplus_before_its_own_charging() -> None:
    """Catches the manager sending the car the surplus left after the car's own charging.

    The car's charge controller charges with the signal it gets. Sent the remainder after its own charging, it
    answered every pass with that remainder and the next pass sent it the surplus minus it, so its charging
    alternated between the passes of a step. The car is offered what is left before it, as the house battery is,
    and what it takes is subtracted for the participants after it. A heat pump after it keeps the booking signal:
    with 3,000 W of surplus, a car above its set point is offered 3,000 W, charges at 3,000 W and leaves 0 W, and a
    heat pump drawing 2,000 W is then sent -2,000 W, the part it takes from the grid.
    """
    manager = _energy_manager()

    def output(component_name: str, field_name: str) -> cp.ComponentOutput:
        return cp.ComponentOutput(
            component_name, field_name, lt.LoadTypes.ELECTRICITY, lt.Units.WATT,
            component_id=ComponentID(name=component_name),
        )

    car_draw = output("Car", "Draw")
    heat_pump_draw = output("HeatPump", "Draw")
    car_signal = output("Manager", "CarSignal")
    heat_pump_signal = output("Manager", "HeatPumpSignal")
    car_input = cp.ComponentInput("Manager", "CarDraw", lt.LoadTypes.ELECTRICITY, lt.Units.WATT, True)
    car_input.source_output = car_draw
    heat_pump_input = cp.ComponentInput("Manager", "HeatPumpDraw", lt.LoadTypes.ELECTRICITY, lt.Units.WATT, True)
    heat_pump_input.source_output = heat_pump_draw
    for position, each_output in enumerate([car_draw, heat_pump_draw, car_signal, heat_pump_signal]):
        each_output.global_index = position
    stsv = cp.SingleTimeStepValues(4)
    stsv.values[car_draw.global_index] = 3000.0
    stsv.values[heat_pump_draw.global_index] = 2000.0

    left_after_car_in_watt = manager.control_electricity_component_iterative(
        available_surplus_electricity_in_watt=3000.0,
        stsv=stsv,
        current_component_type=lt.ComponentType.CAR_BATTERY,
        current_input=car_input,
        current_output=car_signal,
    )
    left_after_heat_pump_in_watt = manager.control_electricity_component_iterative(
        available_surplus_electricity_in_watt=left_after_car_in_watt,
        stsv=stsv,
        current_component_type=lt.ComponentType.HEAT_PUMP_BUILDING,
        current_input=heat_pump_input,
        current_output=heat_pump_signal,
    )

    assert stsv.values[car_signal.global_index] == 3000.0
    assert left_after_car_in_watt == 0.0
    assert stsv.values[heat_pump_signal.global_index] == -2000.0
    assert left_after_heat_pump_in_watt == -2000.0


@pytest.mark.base
def test_the_car_takes_from_the_grid_what_its_draw_exceeds_the_offer_by() -> None:
    """Catches the car's grid KPI booked from the offer's sign, as for the consumers that get a remainder.

    Offered 3,000 W and drawing 11,000 W the car takes 8,000 W from the grid; offered 5,000 W and drawing 4,000 W
    it takes nothing; offered a deficit of -2,000 W and drawing 11,000 W it takes all 11,000 W.
    """
    grid_draw_in_watt = (
        controller_l2_energy_management_system.L2GenericEnergyManagementSystem.offered_participant_grid_draw_in_watt(
            surplus_offered_in_watt=pd.Series([3000.0, 5000.0, -2000.0, 0.0]),
            realized_draw_in_watt=pd.Series([11000.0, 4000.0, 11000.0, 0.0]),
        )
    )

    assert grid_draw_in_watt.tolist() == [8000.0, 0.0, 11000.0, 0.0]
    with pytest.raises(ValueError, match="same steps"):
        controller_l2_energy_management_system.L2GenericEnergyManagementSystem.offered_participant_grid_draw_in_watt(
            surplus_offered_in_watt=pd.Series([1.0]), realized_draw_in_watt=pd.Series([1.0, 2.0])
        )


@pytest.mark.base
def test_the_car_grid_kpi_reads_the_draw_beside_the_offer() -> None:
    """Catches the car's grid KPI computed from the offer alone.

    Over two 15-minute steps the car is offered 3,000 W and -1,000 W and draws 11,000 W in both: 8,000 W and
    11,000 W from the grid, 4.75 kWh. The negative part of the offer alone would book 0.25 kWh.
    """
    manager = _energy_manager()
    dispatch_output = manager.add_component_output(
        source_output_name="DispatchToL1EVChargeControl_1_",
        source_tags=[lt.ComponentType.CAR_BATTERY, lt.InandOutputType.ELECTRICITY_TARGET],
        source_weight=5,
        source_load_type=lt.LoadTypes.ELECTRICITY,
        source_unit=lt.Units.WATT,
        output_description="Surplus offered to the car. ",
    )
    car_output = _wire_measured_participant(manager, "L1EVChargeControl_1", lt.ComponentType.CAR_BATTERY, 5)
    # The draw's column comes before the offer's, so the KPI finds it by the draw's own global index, not by its
    # place beside the offer.
    car_output.global_index = 0
    dispatch_output.global_index = 1
    results = pd.DataFrame({car_output.field_name: [11000.0, 11000.0], dispatch_output.field_name: [3000.0, -1000.0]})

    kpi_entries = manager.component_kpi_entries(
        all_outputs=[car_output, dispatch_output], postprocessing_results=results
    )

    car_entries = [entry for entry in kpi_entries if entry.name == "Electric car electricity consumption from grid"]
    assert len(car_entries) == 1
    assert car_entries[0].value == pytest.approx(4.75)


@pytest.mark.base
def test_the_car_grid_kpi_refuses_a_draw_without_its_column() -> None:
    """Catches the car's grid KPI reading another column for a draw output that was never registered.

    An unregistered output keeps the global index -1, which would read the last result column without a word.
    """
    manager = _energy_manager()
    dispatch_output = manager.add_component_output(
        source_output_name="DispatchToL1EVChargeControl_1_",
        source_tags=[lt.ComponentType.CAR_BATTERY, lt.InandOutputType.ELECTRICITY_TARGET],
        source_weight=5,
        source_load_type=lt.LoadTypes.ELECTRICITY,
        source_unit=lt.Units.WATT,
        output_description="Surplus offered to the car. ",
    )
    car_output = _wire_measured_participant(manager, "L1EVChargeControl_1", lt.ComponentType.CAR_BATTERY, 5)
    car_output.global_index = -1
    dispatch_output.global_index = 0
    results = pd.DataFrame({dispatch_output.field_name: [3000.0, -1000.0]})

    with pytest.raises(ValueError, match="global index"):
        manager.component_kpi_entries(all_outputs=[dispatch_output], postprocessing_results=results)


@pytest.mark.base
def test_the_energy_manager_state_is_iteration_safe() -> None:
    """Catches a state that a pass writes into the start-of-step state, so restoring cannot replay a pass.

    The manager keeps two frozen states: ``previous_state`` is read by every pass of a step and changed only by
    ``i_save_state``. Save, simulate twice with different production, restore, then simulate the first production
    again; the decision and every output must be the ones of the first pass.
    """
    manager = _energy_manager()
    production_output = cp.ComponentOutput(
        object_name="Source",
        field_name="ElectricityOutput",
        load_type=lt.LoadTypes.ELECTRICITY,
        unit=lt.Units.WATT,
        component_id=ComponentID(name="Source"),
    )
    production_output.global_index = len(manager.outputs)
    manager.add_component_input_and_connect(
        source_object_name="Source",
        source_component_output="ElectricityOutput",
        source_load_type=lt.LoadTypes.ELECTRICITY,
        source_unit=lt.Units.WATT,
        source_tags=[lt.InandOutputType.ELECTRICITY_PRODUCTION],
        source_weight=999,
    )
    manager.inputs[-1].source_output = production_output
    for index, output in enumerate(manager.outputs):
        output.global_index = index
    manager.i_prepare_simulation()

    def step(production_in_watt: float, timestep: int) -> cp.SingleTimeStepValues:
        """Return the values after one unforced pass with the given production, in W."""
        values = cp.SingleTimeStepValues(len(manager.outputs) + 1)
        values.set_output_value(production_output, production_in_watt)
        manager.i_restore_state()
        manager.i_simulate(timestep, values, False)
        return values

    manager.state = controller_l2_energy_management_system.EMSState(set_temperatures_are_raised=False)
    manager.i_save_state()
    assert manager.previous_state is not manager.state
    saved_state = manager.previous_state

    first = step(100.0, 0)
    first_decision = manager.state
    assert first_decision.set_temperatures_are_raised
    step(-100.0, 1)
    second_decision = manager.state
    assert not second_decision.set_temperatures_are_raised
    assert manager.previous_state == saved_state

    manager.i_restore_state()
    replayed = step(100.0, 2)
    replayed_decision = manager.state
    assert replayed_decision.set_temperatures_are_raised
    assert replayed.values == first.values


class TestANegativeStorageOffsetIsRefused:
    """The energy manager's two storage offsets are raises, 0 or more, refused below where they are configured."""

    OFFSETS: ClassVar[Tuple[str, ...]] = (
        "space_heating_water_storage_temperature_offset_value",
        "domestic_hot_water_storage_temperature_offset_value",
    )

    @pytest.mark.base
    @pytest.mark.parametrize("field_name", OFFSETS)
    @pytest.mark.parametrize("offset", [-5.0, float("nan")])
    def test_the_config_refuses_it_naming_the_field(self, field_name: str, offset: float) -> None:
        """Catches a negative raise that would put the raised set point below the unraised one mid-run.

        The heat pump's backup rod then refuses the step somewhere in the year, far from the cause; the configuration
        refuses it at once, naming the field.
        """
        preset = controller_l2_energy_management_system.EMSConfig.preset_optimize_own_consumption("EMS")
        changes: Dict[str, Any] = {field_name: offset}
        with pytest.raises(ValueError, match=field_name):
            dataclasses.replace(preset, **changes)

    @pytest.mark.base
    @pytest.mark.parametrize("field_name", OFFSETS)
    def test_zero_is_accepted(self, field_name: str) -> None:
        """Catches a bound that refuses the offset that raises nothing."""
        preset = controller_l2_energy_management_system.EMSConfig.preset_optimize_own_consumption("EMS")
        changes: Dict[str, Any] = {field_name: 0.0}
        config = dataclasses.replace(preset, **changes)
        assert getattr(config, field_name) == 0.0

    @staticmethod
    def schemas_of_property(node: Any, name: str) -> Iterator[Any]:
        """Yield the schema of every property called ``name`` anywhere in a JSON Schema document."""
        if isinstance(node, dict):
            properties = node.get("properties")
            if isinstance(properties, dict) and name in properties:
                yield properties[name]
            for value in node.values():
                yield from TestANegativeStorageOffsetIsRefused.schemas_of_property(value, name)
        elif isinstance(node, list):
            for value in node:
                yield from TestANegativeStorageOffsetIsRefused.schemas_of_property(value, name)

    @pytest.mark.base
    @pytest.mark.parametrize("field_name", OFFSETS)
    def test_the_energy_system_schema_states_the_minimum(self, field_name: str) -> None:
        """Catches a schema that lets an editor write a negative offset the configuration refuses."""
        schema = build_schema([controller_l2_energy_management_system.L2GenericEnergyManagementSystem])
        assert list(self.schemas_of_property(schema, field_name)) == [{"type": "number", "minimum": 0.0}]
