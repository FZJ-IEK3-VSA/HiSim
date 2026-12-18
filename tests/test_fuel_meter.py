"""Integration tests for the FuelMeter component.

Builds a household simulation with an oil boiler heating system. The test
asserts that the fuel meter's recorded total energy consumption matches the
oil boiler's consumption within tolerance, and logs the OPEX cost and CO2
footprint KPI values for inspection.
"""

import os
from pathlib import Path
import json
from typing import Optional
import pytest
import numpy as np
import hisim.simulator as sim
from hisim.simulator import SimulationParameters
from hisim import loadtypes as lt
from hisim.config import SizingContext, concrete
from hisim.components import heating_curve
from hisim.components import room_thermostat
from hisim.components import loadprofilegenerator_utsp_connector
from hisim.components import weather
from hisim.components import (
    building,
    electricity_meter,
    fuel_meter,
    generic_boiler,
    simple_water_storage,
    heat_distribution_system,
    generic_pv_system,
)
from hisim import utils

from hisim.postprocessingoptions import PostProcessingOptions
from hisim.postprocessing.kpi_computation.kpi_address import KpiFinder
from hisim import log
from hisim.setup_rules.kinds import SetupKind


# PATH and FUNC needed to build simulator, PATH is fake
PATH: str = "../system_setups/household_for_test_fuel_meter.py"


@utils.measure_execution_time
@pytest.mark.extendedbase
def test_house(
    my_simulation_parameters: Optional[SimulationParameters] = None,
) -> None:  # noqa: too-many-statements
    """Integration test for FuelMeter with an oil boiler heating system.

    Builds a complete household simulation including weather, PV, building,
    heat distribution, oil boiler, and fuel meter. Asserts that the fuel
    meter's total energy consumption matches the oil boiler's consumption
    within a 5% relative tolerance, and logs the OPEX cost and CO2 footprint
    KPI values for inspection.

    Args:
        my_simulation_parameters: Optional simulation parameters. If None,
            defaults to a one-day simulation with 1-hour timesteps.
    """

    # =========================================================================================================================================================
    # System Parameters

    # Set Simulation Parameters
    year = 2021
    timestep_duration_in_s = 60 * 60  # duration of one timestep in seconds

    # =========================================================================================================================================================
    # Build Components

    # Build Simulation Parameters
    if my_simulation_parameters is None:
        my_simulation_parameters = SimulationParameters.one_day_only(year=year, seconds_per_timestep=timestep_duration_in_s)

        my_simulation_parameters.post_processing_options.append(PostProcessingOptions.EXPORT_TO_CSV)
        my_simulation_parameters.post_processing_options.append(PostProcessingOptions.COMPUTE_KPIS)
        my_simulation_parameters.post_processing_options.append(PostProcessingOptions.WRITE_KPIS_TO_JSON)
        my_simulation_parameters.logging_level = 4

    # this part is copied from hisim_main
    # Build Simulator
    path_to_be_added = str(Path(PATH).resolve().parent)

    my_sim: sim.Simulator = sim.Simulator(
        module_directory=path_to_be_added,
        my_simulation_parameters=my_simulation_parameters,
        module_filename="household_for_test_fuel_meter",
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
                generator_design_supply_class=generic_boiler.GenericBoilerConfig.DESIGN_SUPPLY_CLASS,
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

    # Oil boiler and controller
    my_oil_heater_config = generic_boiler.GenericBoilerConfig.preset_oil("ConventionalOilBoiler").resolve(
        SizingContext(heating_load_in_watt=my_building_model_parameters.max_thermal_building_demand_in_watt)
    )
    my_oil_heater = generic_boiler.GenericBoiler(
        config=my_oil_heater_config,
        my_simulation_parameters=my_simulation_parameters,
    )

    my_oil_heater_controller_config = generic_boiler.GenericBoilerControllerConfig.preset_modulating(
        "ModulatingBoilerController"
    ).resolve(
        SizingContext(
            minimal_thermal_power_in_watt=concrete(my_oil_heater_config.minimal_thermal_power_in_watt),
            maximal_thermal_power_in_watt=concrete(my_oil_heater_config.maximal_thermal_power_in_watt),
        )
    )
    my_oil_heater_controller_config.with_domestic_hot_water_preparation = True
    my_oil_heater_controller = generic_boiler.GenericBoilerController(
        my_simulation_parameters=my_simulation_parameters,
        config=my_oil_heater_controller_config,
    )

    # Build Heat Water Storage
    my_simple_heat_water_storage_config = simple_water_storage.SimpleHotWaterStorageConfig.preset_buffer(
        "SimpleHotWaterStorage"
    )
    # The litres-per-kilowatt figure is per kind of generator, and the volume law reads the field,
    # so the option is set on the preset before the configuration is resolved.
    my_simple_heat_water_storage_config.sizing_option = (
        simple_water_storage.HotWaterStorageSizingEnum.SIZE_ACCORDING_TO_GENERAL_HEATING_SYSTEM
    )
    my_simple_heat_water_storage_config = my_simple_heat_water_storage_config.resolve(
        SizingContext(
            maximal_thermal_power_in_watt=concrete(my_oil_heater_config.maximal_thermal_power_in_watt),
            technical_room_location=concrete(my_building_config.technical_room_location),
        )
    )
    my_simple_hot_water_storage = simple_water_storage.SimpleHotWaterStorage(
        config=my_simple_heat_water_storage_config,
        my_simulation_parameters=my_simulation_parameters,
    )

    # DHW storage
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

    # Build Fuel Meter
    fuel_heating_value_in_kwh_per_liter, fuel_density_in_kg_per_m3 = (
        generic_boiler.GenericBoilerConfig.fuel_constants(my_oil_heater_config.energy_carrier)
    )
    my_fuel_meter_config = fuel_meter.FuelMeterConfig.preset_standard("FuelMeter").resolve(
        SizingContext(
            energy_carrier=my_oil_heater_config.energy_carrier,
            heating_value_of_fuel_in_kwh_per_liter=fuel_heating_value_in_kwh_per_liter,
            fuel_density_in_kg_per_m3=fuel_density_in_kg_per_m3,
        )
    )
    my_fuel_meter = fuel_meter.FuelMeter(
        my_simulation_parameters=my_simulation_parameters,
        config=my_fuel_meter_config,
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
    my_sim.add_component(my_oil_heater_controller, connect_automatically=True)
    my_sim.add_component(my_oil_heater, connect_automatically=True)

    my_sim.add_component(my_electricity_meter, connect_automatically=True)
    my_sim.add_component(my_fuel_meter, connect_automatically=True)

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

    heat_consumption_in_kilowatt_hour = finder.value(building="BUI1", tag="Fuel Meter", name="Total energy consumption")
    oil_consumption_in_kilowatt_hour = finder.value(
        building="BUI1", tag="Oil Boiler", name=f"Total {my_oil_heater.energy_carrier.value} consumption (energy)"
    )

    opex_costs_for_heating_in_euro = finder.value(building="BUI1", tag="Fuel Meter", name="OPEX - Energy costs")

    # Filtered by its source component: the oil boiler of this setup reports an
    # "OPEX - CO2 Footprint" of its own.
    co2_footprint_due_to_heating_use_in_kg = finder.value(
        building="BUI1", tag="Fuel Meter", name="OPEX - CO2 Footprint", source=my_fuel_meter.component_name
    )

    # The carrier is a sizable field now, so the log lines read it through ``concrete``.
    fuel_carrier = concrete(my_fuel_meter_config.fuel_loadtype)
    log.information(
        f"Total {fuel_carrier.value} consumption [kWh] {oil_consumption_in_kilowatt_hour}"
    )

    log.information(
        f"Total {fuel_carrier.value} consumption measured by fuel meter [kWh] {heat_consumption_in_kilowatt_hour}"
    )
    log.information(
        f"Opex costs for total {fuel_carrier.value} consumption [€] {opex_costs_for_heating_in_euro}"
    )
    log.information(
        f"CO2 footprint for total {fuel_carrier.value} consumption [kg] {co2_footprint_due_to_heating_use_in_kg}"
    )

    # test and compare with relative error of 5%
    np.testing.assert_allclose(
        heat_consumption_in_kilowatt_hour,
        oil_consumption_in_kilowatt_hour,
        rtol=0.05,
    )

    # The qualified key has to hold the meter's real emissions: a lookup that found nothing, or
    # found an entry the qualification had emptied, would otherwise be logged and pass.
    assert co2_footprint_due_to_heating_use_in_kg is not None
    assert co2_footprint_due_to_heating_use_in_kg > 0


@pytest.mark.base
@pytest.mark.parametrize(
    "carrier, expected_heating_value, expected_density",
    [
        (lt.LoadTypes.OIL, 9.821666666666667, 830.0),
        (lt.LoadTypes.PELLETS, 3.25, 650),
        (lt.LoadTypes.WOOD_CHIPS, 15.6e6 * 268 / 3.6e9, 268),  # 15.6 MJ/kg at 268 kg/m3 (hisim-cost-data-l07.15)
    ],
)
def test_the_preset_copies_carrier_and_fuel_constants_from_the_generator_beside_it(
    carrier: lt.LoadTypes, expected_heating_value: float, expected_density: float
) -> None:
    """Pins the three copy laws against the numbers the boiler derives for each fuel.

    ``preset_standard`` leaves all three fields ``AUTO`` and the boiler contributes
    ``energy_carrier`` plus the two constants it derives from that carrier and its boiler type,
    so a pellet boiler produces a pellet meter with the pellet heating value and nothing is
    stated twice. The expected numbers are the unrounded ones the twins carry -- the deleted
    factory's 9.82 was a rounded oil value every one of these setups overrode.
    """
    heating_value, density = generic_boiler.GenericBoilerConfig.fuel_constants(carrier)

    resolved = fuel_meter.FuelMeterConfig.preset_standard("FuelMeter").resolve(
        SizingContext(
            energy_carrier=carrier,
            heating_value_of_fuel_in_kwh_per_liter=heating_value,
            fuel_density_in_kg_per_m3=density,
        )
    )

    assert resolved.fuel_loadtype is carrier
    assert resolved.heating_value_of_fuel_in_kwh_per_liter == pytest.approx(expected_heating_value)
    assert resolved.fuel_density_in_kg_per_m3 == pytest.approx(expected_density)


@pytest.mark.base
def test_the_two_fuel_constants_may_legitimately_be_none() -> None:
    """Pins that a meter for a carrier that burns nothing is a resolved configuration.

    District heat has no heating value and no fuel density, so the two fields are declared
    ``optional=True``: written as ``None`` they count as resolved and no law runs for them,
    which is what lets a district-heating meter be built at all. Without the flag a ``None``
    would read as unresolved and the construction guard would refuse the component.
    """
    import dataclasses

    from hisim.config import auto_fields

    config = dataclasses.replace(
        fuel_meter.FuelMeterConfig.preset_standard("FuelMeter"),
        heating_value_of_fuel_in_kwh_per_liter=None,
        fuel_density_in_kg_per_m3=None,
    ).resolve(SizingContext(energy_carrier=lt.LoadTypes.DISTRICTHEATING))

    assert config.fuel_loadtype is lt.LoadTypes.DISTRICTHEATING
    assert config.heating_value_of_fuel_in_kwh_per_liter is None
    assert config.fuel_density_in_kg_per_m3 is None
    assert not auto_fields(config)
