"""Dynamic Components Module."""

from typing import Optional

# import hisim.components.random_numbers
from hisim.simulator import SimulationParameters, Simulator
from hisim.config import SizingContext
from hisim.components import lpg_household
from hisim.components import advanced_battery_bslib
from hisim.components import controller_l1_battery
from hisim.components import weather

# from hisim.components import generic_gas_heater
from hisim.components import controller_l2_energy_management_system as cl2
from hisim.components import generic_pv_system
from hisim.components import electricity_meter
from hisim.components import gas_meter

# from hisim.components import building
from hisim.components import advanced_fuel_cell
from hisim.components import controller_l1_chp

# from hisim.components.random_numbers import RandomNumbers
# from hisim.components.example_transformer import ExampleTransformer
from hisim import loadtypes as lt
from hisim.setup_rules.kinds import SetupKind

# from hisim import component as cp
# import numpy as np
# import os
# from hisim import utils


def setup_function(my_sim: Simulator, my_simulation_parameters: Optional[SimulationParameters] = None) -> None:
    """Dynamic Components Demonstration.

    In this system setup a generic controller is added. The generic controller
    makes it possible to add component generically.
    Here two fuel_cell/chp_systems and two batteries
    are added. An electricity meter reads every electricity port, and a hydrogen meter
    reads the hydrogen the two CHPs burn.
    """
    my_sim.declare_setup_kind(SetupKind.DEMO)
    year = 2018
    seconds_per_timestep = 60 * 15

    if my_simulation_parameters is None:
        my_simulation_parameters = SimulationParameters.full_year_all_options(
            year=year, seconds_per_timestep=seconds_per_timestep
        )
    # my_simulation_parameters = SimulationParameters.january_only(year=year, seconds_per_timestep=seconds_per_timestep)
    # my_simulation_parameters.enable_all_options( )

    my_sim.set_simulation_parameters(my_simulation_parameters)

    # This setup has no PV array to size a battery from, so neither battery is resolved against a
    # sizing context: both state their own capacity and inverter power, which is what the two
    # sizable fields of the preset are left open for. Nor has it a building whose technical room
    # they could follow, so both stand outdoors and their losses leave the system.
    my_advanced_battery_config_1 = advanced_battery_bslib.BatteryConfig.preset_sized_to_pv("Battery1")
    my_advanced_battery_config_1.system_id = "SG1"
    my_advanced_battery_config_1.custom_battery_capacity_generic_in_kilowatt_hour = 10.0
    my_advanced_battery_config_1.custom_pv_inverter_power_generic_in_watt = 5.0
    my_advanced_battery_config_1.source_weight = 1
    my_advanced_battery_config_1.installation_location = lt.InstallationLocation.OUTDOORS

    my_advanced_battery_config_2 = advanced_battery_bslib.BatteryConfig.preset_sized_to_pv("Battery2")
    my_advanced_battery_config_2.system_id = "SG1"
    my_advanced_battery_config_2.custom_battery_capacity_generic_in_kilowatt_hour = 5.0
    my_advanced_battery_config_2.custom_pv_inverter_power_generic_in_watt = 2.5
    my_advanced_battery_config_2.source_weight = 2
    my_advanced_battery_config_2.installation_location = lt.InstallationLocation.OUTDOORS

    my_advanced_battery_1 = advanced_battery_bslib.Battery(
        my_simulation_parameters=my_simulation_parameters,
        config=my_advanced_battery_config_1,
    )
    my_advanced_battery_2 = advanced_battery_bslib.Battery(
        my_simulation_parameters=my_simulation_parameters,
        config=my_advanced_battery_config_2,
    )

    my_advanced_fuel_cell_config_1 = advanced_fuel_cell.CHPConfig.preset_hydrogen("CHP1")
    my_advanced_fuel_cell_config_2 = advanced_fuel_cell.CHPConfig.preset_hydrogen("CHP2")

    my_advanced_fuel_cell_1 = advanced_fuel_cell.CHP(
        my_simulation_parameters=my_simulation_parameters,
        config=my_advanced_fuel_cell_config_1,
    )
    my_advanced_fuel_cell_2 = advanced_fuel_cell.CHP(
        my_simulation_parameters=my_simulation_parameters,
        config=my_advanced_fuel_cell_config_2,
    )
    my_chp_controller_1 = controller_l1_chp.CHPController(
        my_simulation_parameters=my_simulation_parameters,
        config=controller_l1_chp.CHPControllerConfig.preset_pass_through("CHPController1"),
    )
    my_chp_controller_2 = controller_l1_chp.CHPController(
        my_simulation_parameters=my_simulation_parameters,
        config=controller_l1_chp.CHPControllerConfig.preset_pass_through("CHPController2"),
    )
    my_cl2_config = cl2.EMSConfig.preset_optimize_own_consumption("L2EMSElectricityController")
    my_cl2 = cl2.L2GenericEnergyManagementSystem(
        my_simulation_parameters=my_simulation_parameters, config=my_cl2_config
    )

    # Build Occupancy
    my_occupancy_config = lpg_household.LpgHouseholdConfig.preset_couple_both_at_work("Household")
    my_occupancy = lpg_household.LpgHousehold(
        config=my_occupancy_config, my_simulation_parameters=my_simulation_parameters
    )

    my_weather_config = weather.WeatherConfig.preset_aachen("Weather")
    my_weather = weather.Weather(config=my_weather_config, my_simulation_parameters=my_simulation_parameters)

    my_photovoltaic_system_config = generic_pv_system.PVSystemConfig.preset_rooftop("PVSystem")
    # A demo array with no building to size it from, so the power is stated here rather than
    # derived: the 10 kW this setup has always run is now written down where it is used (D-13).
    # Nor has it a building whose technical room the inverter could follow, so it stands outdoors
    # and its loss leaves the system.
    my_photovoltaic_system_config.power_in_watt = 10000.0
    my_photovoltaic_system_config.installation_location = lt.InstallationLocation.OUTDOORS
    my_photovoltaic_system = generic_pv_system.PVSystem(
        my_simulation_parameters=my_simulation_parameters,
        config=my_photovoltaic_system_config,
    )
    my_photovoltaic_system.connect_only_predefined_connections(my_weather)

    my_cl2.add_component_inputs_and_connect(
        source_component_classes=[my_photovoltaic_system],
        source_component_field_name=my_photovoltaic_system.ElectricityOutput,
        source_load_type=lt.LoadTypes.ELECTRICITY,
        source_unit=lt.Units.WATT,
        source_tags=[lt.InandOutputType.ELECTRICITY_PRODUCTION],
        source_weight=999,
    )
    my_cl2.add_component_input_and_connect(
        source_object_name=my_advanced_battery_1.component_name,
        source_component_output=my_advanced_battery_1.AcBatteryPowerUsed,
        source_load_type=lt.LoadTypes.ELECTRICITY,
        source_unit=lt.Units.WATT,
        source_tags=[lt.ComponentType.BATTERY, lt.InandOutputType.ELECTRICITY_CONSUMPTION_EMS_CONTROLLED],
        source_weight=1,
    )
    my_cl2.add_component_input_and_connect(
        source_object_name=my_advanced_battery_2.component_name,
        source_component_output=my_advanced_battery_2.AcBatteryPowerUsed,
        source_load_type=lt.LoadTypes.ELECTRICITY,
        source_unit=lt.Units.WATT,
        source_tags=[lt.ComponentType.BATTERY, lt.InandOutputType.ELECTRICITY_CONSUMPTION_EMS_CONTROLLED],
        source_weight=2,
    )

    electricity_to_or_from_battery_target_1 = my_cl2.add_component_output(
        source_output_name=lt.InandOutputType.ELECTRICITY_TARGET,
        source_tags=[lt.ComponentType.BATTERY, lt.InandOutputType.ELECTRICITY_TARGET],
        source_weight=my_advanced_battery_1.source_weight,
        source_load_type=lt.LoadTypes.ELECTRICITY,
        source_unit=lt.Units.WATT,
        output_description="Target electricity for battery controller (I). ",
    )
    electricity_to_or_from_battery_target_2 = my_cl2.add_component_output(
        source_output_name=lt.InandOutputType.ELECTRICITY_TARGET,
        source_tags=[lt.ComponentType.BATTERY, lt.InandOutputType.ELECTRICITY_TARGET],
        source_weight=my_advanced_battery_2.source_weight,
        source_load_type=lt.LoadTypes.ELECTRICITY,
        source_unit=lt.Units.WATT,
        output_description="Target electricity for battery controller (II). ",
    )

    # Each battery has its own L1 controller: the energy manager offers the surplus to it, and it commands its battery.
    my_battery_controller_1 = controller_l1_battery.BatteryController(
        my_simulation_parameters=my_simulation_parameters,
        config=controller_l1_battery.BatteryControllerConfig.preset_pass_through("BatteryController1"),
    )
    my_battery_controller_2 = controller_l1_battery.BatteryController(
        my_simulation_parameters=my_simulation_parameters,
        config=controller_l1_battery.BatteryControllerConfig.preset_pass_through("BatteryController2"),
    )
    my_battery_controller_1.connect_dynamic_input(
        input_fieldname=controller_l1_battery.BatteryController.ElectricityOfferFromEMSInWatt,
        src_object=electricity_to_or_from_battery_target_1,
    )
    my_battery_controller_2.connect_dynamic_input(
        input_fieldname=controller_l1_battery.BatteryController.ElectricityOfferFromEMSInWatt,
        src_object=electricity_to_or_from_battery_target_2,
    )
    my_advanced_battery_1.connect_dynamic_input(
        input_fieldname=advanced_battery_bslib.Battery.LoadingPowerInput,
        src_object=my_battery_controller_1.loading_power_setpoint_channel,
    )
    my_advanced_battery_2.connect_dynamic_input(
        input_fieldname=advanced_battery_bslib.Battery.LoadingPowerInput,
        src_object=my_battery_controller_2.loading_power_setpoint_channel,
    )

    my_cl2.add_component_input_and_connect(
        source_object_name=my_advanced_fuel_cell_1.component_name,
        source_component_output=my_advanced_fuel_cell_1.ElectricityOutput,
        source_load_type=lt.LoadTypes.ELECTRICITY,
        source_unit=lt.Units.WATT,
        source_tags=[lt.ComponentType.FUEL_CELL, lt.InandOutputType.ELECTRICITY_CONSUMPTION_EMS_CONTROLLED],
        source_weight=3,
    )
    my_cl2.add_component_input_and_connect(
        source_object_name=my_advanced_fuel_cell_2.component_name,
        source_component_output=my_advanced_fuel_cell_2.ElectricityOutput,
        source_load_type=lt.LoadTypes.ELECTRICITY,
        source_unit=lt.Units.WATT,
        source_tags=[lt.ComponentType.FUEL_CELL, lt.InandOutputType.ELECTRICITY_CONSUMPTION_EMS_CONTROLLED],
        source_weight=4,
    )
    # The energy manager computes each battery's share of a surplus from the charging limits it publishes.
    for my_advanced_battery in (my_advanced_battery_1, my_advanced_battery_2):
        for limit_output, limit_tag in (
            (my_advanced_battery.MaximumChargingPowerInWatt, lt.InandOutputType.MAXIMUM_CHARGING_POWER),
            (my_advanced_battery.MinimumChargingPowerInWatt, lt.InandOutputType.MINIMUM_CHARGING_POWER),
        ):
            my_cl2.add_component_input_and_connect(
                source_object_name=my_advanced_battery.component_name,
                source_component_output=limit_output,
                source_load_type=lt.LoadTypes.ELECTRICITY,
                source_unit=lt.Units.WATT,
                source_tags=[lt.ComponentType.BATTERY, limit_tag],
                source_weight=999,
            )

    # The residents' consumption is uncontrolled, so the manager measures it at the monitored-only weight. It is
    # connected last: the labels of the feeds above embed their insertion index, and adding it earlier would rename
    # every existing port in the recorded twin without changing the system.
    my_cl2.add_component_inputs_and_connect(
        source_component_classes=[my_occupancy],
        source_component_field_name=my_occupancy.ElectricalPowerConsumption,
        source_load_type=lt.LoadTypes.ELECTRICITY,
        source_unit=lt.Units.WATT,
        source_tags=[lt.InandOutputType.ELECTRICITY_CONSUMPTION_UNCONTROLLED],
        source_weight=999,
    )

    electricity_from_fuel_cell_target_1 = my_cl2.add_component_output(
        source_output_name=lt.InandOutputType.ELECTRICITY_TARGET,
        source_tags=[lt.ComponentType.FUEL_CELL, lt.InandOutputType.ELECTRICITY_TARGET],
        source_weight=3,
        source_load_type=lt.LoadTypes.ELECTRICITY,
        source_unit=lt.Units.WATT,
        output_description="Target electricity for fuel cell (I). ",
    )
    electricity_from_fuel_cell_target_2 = my_cl2.add_component_output(
        source_output_name=lt.InandOutputType.ELECTRICITY_TARGET,
        source_tags=[lt.ComponentType.FUEL_CELL, lt.InandOutputType.ELECTRICITY_TARGET],
        source_weight=4,
        source_load_type=lt.LoadTypes.ELECTRICITY,
        source_unit=lt.Units.WATT,
        output_description="Target electricity for fuel cell (II). ",
    )

    # Each CHP has its own L1 controller: the energy manager offers the target to it, and it commands its CHP.
    my_chp_controller_1.connect_dynamic_input(
        input_fieldname=controller_l1_chp.CHPController.ElectricityOfferFromEMSInWatt,
        src_object=electricity_from_fuel_cell_target_1,
    )
    my_chp_controller_2.connect_dynamic_input(
        input_fieldname=controller_l1_chp.CHPController.ElectricityOfferFromEMSInWatt,
        src_object=electricity_from_fuel_cell_target_2,
    )
    my_advanced_fuel_cell_1.connect_dynamic_input(
        input_fieldname=advanced_fuel_cell.CHP.ElectricityFromCHPTarget,
        src_object=my_chp_controller_1.electricity_target_channel,
    )
    my_advanced_fuel_cell_2.connect_dynamic_input(
        input_fieldname=advanced_fuel_cell.CHP.ElectricityFromCHPTarget,
        src_object=my_chp_controller_2.electricity_target_channel,
    )

    # The hydrogen the CHPs burn is bought, so it passes a meter: each CHP publishes it as a mass flow in kg/s, which
    # the meter counts by the lower heating value of hydrogen.
    my_hydrogen_meter = gas_meter.GasMeter(
        my_simulation_parameters=my_simulation_parameters,
        config=gas_meter.GasMeterConfig.preset_standard("HydrogenMeter").resolve(
            SizingContext(energy_carrier=my_advanced_fuel_cell_1.get_fuel_load_type())
        ),
    )
    for my_advanced_fuel_cell in (my_advanced_fuel_cell_1, my_advanced_fuel_cell_2):
        my_hydrogen_meter.add_component_input_and_connect(
            source_object_name=my_advanced_fuel_cell.component_name,
            source_component_output=my_advanced_fuel_cell.GasDemandReal,
            source_load_type=my_advanced_fuel_cell.get_fuel_load_type(),
            source_unit=lt.Units.KG_PER_SEC,
            source_tags=[lt.InandOutputType.GAS_CONSUMPTION_UNCONTROLLED, lt.InandOutputType.MASS_FLOW],
            source_weight=999,
        )

    # The meter reads every electricity port by its role: the residents, the PV system, the batteries and the CHPs.
    my_electricity_meter = electricity_meter.ElectricityMeter(
        my_simulation_parameters=my_simulation_parameters,
        config=electricity_meter.ElectricityMeterConfig.preset_standard("ElectricityMeter"),
    )

    my_sim.add_component(my_battery_controller_1)
    my_sim.add_component(my_battery_controller_2)
    my_sim.add_component(my_chp_controller_1)
    my_sim.add_component(my_chp_controller_2)
    my_sim.add_component(my_advanced_battery_1)
    my_sim.add_component(my_advanced_battery_2)
    my_sim.add_component(my_advanced_fuel_cell_1)
    my_sim.add_component(my_advanced_fuel_cell_2)
    my_sim.add_component(my_cl2)
    my_sim.add_component(my_weather)
    my_sim.add_component(my_occupancy)
    my_sim.add_component(my_photovoltaic_system)
    my_sim.add_component(my_electricity_meter, connect_automatically=True)
    my_sim.add_component(my_hydrogen_meter)
