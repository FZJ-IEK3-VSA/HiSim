"""Tests for MoreAdvancedHeatPumpHPLib with space-heating-only configuration.

Verifies component initialization, state management, and output values
(thermal/electrical power, COP, mass flow, on/off timing) when domestic
hot water preparation is disabled.
"""

import pytest
from tests import functions_for_testing as fft
from hisim import component as cp
from hisim.components.more_advanced_heat_pump.cycling import CompressorControl
from hisim.components.more_advanced_heat_pump.heat_pump import (
    PositionHotWaterStorageInSystemSetup,
    MoreAdvancedHeatPumpHPLib,
    MoreAdvancedHeatPumpHPLibConfig,
    MoreAdvancedHeatPumpHPLibState,
)
from hisim import loadtypes as lt
from hisim.simulationparameters import SimulationParameters
from hisim.config import ComponentID


@pytest.mark.base
def test_heat_pump_new() -> None:
    """Verify MoreAdvancedHeatPumpHPLib outputs for a space-heating-only step.

    Constructs a Generic heat-pump config with domestic hot water preparation
    disabled, wires fake ComponentOutput inputs for the on/off switch, primary
    and secondary inlet temperatures, and ambient temperature, then runs a
    single 60-second timestep and asserts the resulting thermal power, electrical
    power, COP, supply temperature, mass flow, and on/off timing values.
    """

    # Definitions for HeatPump init
    model: str = "Generic"
    group_id: int = 1
    t_in: float = -7
    t_out: float = 52
    p_th_set: float = 10000
    with_domestic_hot_water_preparation: bool = False
    my_simulation_parameters = SimulationParameters.one_day_only(2017, 60)
    # Definitions for i_simulate
    timestep = 1
    force_convergence = False

    # Create fake component outputs as inputs for simulation
    on_off_switch_space_heating = cp.ComponentOutput(
        "Fake_on_off_switch",
        "Fake_on_off_switch",
        lt.LoadTypes.ANY,
        lt.Units.ANY,
        component_id=ComponentID("Fake_on_off_switch"),
    )
    t_in_primary = cp.ComponentOutput(
        "Fake_t_in_primary",
        "Fake_t_in_primary",
        lt.LoadTypes.ANY,
        lt.Units.ANY,
        component_id=ComponentID("Fake_t_in_primary"),
    )
    t_in_secondary_space_heating = cp.ComponentOutput(
        "Fake_t_in_secondary_hot_water",
        "Fake_t_in_secondary_hot_water",
        lt.LoadTypes.ANY,
        lt.Units.ANY,
        component_id=ComponentID("Fake_t_in_secondary_hot_water"),
    )
    t_amb = cp.ComponentOutput(
        "Fake_t_amb", "Fake_t_amb", lt.LoadTypes.ANY, lt.Units.ANY, component_id=ComponentID("Fake_t_amb")
    )
    set_point_space_heating = cp.ComponentOutput(
        "Fake_set_point", "Fake_set_point", lt.LoadTypes.ANY, lt.Units.ANY, component_id=ComponentID("Fake_set_point")
    )

    # Initialize component
    heatpump_config = MoreAdvancedHeatPumpHPLibConfig(
        component_id=ComponentID(name="HeatPump"),
        model=model,
        fluid_primary_side="air",
        group_id=group_id,
        heating_reference_temperature_in_celsius=t_in,
        flow_temperature_in_celsius=t_out,
        set_thermal_output_power_in_watt=p_th_set,
        heating_rod_rated_electrical_power_in_watt=min(p_th_set, 9000.0),
        cycling_mode=True,
        minimum_idle_time_in_seconds=600,
        minimum_running_time_in_seconds=600,
        compressor_control=CompressorControl.INVERTER,
        minimum_thermal_output_power_in_watt=1500,
        position_hot_water_storage_in_system=PositionHotWaterStorageInSystemSetup.PARALLEL,
        with_domestic_hot_water_preparation=with_domestic_hot_water_preparation,
        passive_cooling_with_brine=False,
        electrical_input_power_brine_pump_in_watt=None,
        massflow_nominal_secondary_side_in_kg_per_s=0.333,
        specific_heat_capacity_of_primary_fluid=0,
        device_co2_footprint_in_kg=p_th_set * 1e-3 * 165.84,
        investment_costs_in_euro=p_th_set * 1e-3 * 1513.74,
        lifetime_in_years=10,
        maintenance_costs_in_euro_per_year=0.025 * p_th_set * 1e-3 * 1513.74,
        subsidy_as_percentage_of_investment_costs=0.3,
    )

    heatpump = MoreAdvancedHeatPumpHPLib(config=heatpump_config, my_simulation_parameters=my_simulation_parameters)
    heatpump.state = MoreAdvancedHeatPumpHPLibState(
        time_on_heating=3600,
        time_off=0,
        time_on_cooling=0,
        on_off_previous=1,
        published_time_on_heating=3600,
        published_time_on_cooling=0,
        published_time_off=0,
        published_on_off_previous=1,
        cumulative_electrical_energy_tot_in_watt_hour=0,
        cumulative_thermal_energy_tot_in_watt_hour=0,
        cumulative_thermal_energy_space_heating_in_watt_hour=0,
        cumulative_thermal_energy_dhw_in_watt_hour=0,
        cumulative_electrical_energy_space_heating_in_watt_hour=0,
        cumulative_electrical_energy_dhw_in_watt_hour=0,
        counter_switch_space_heating=0,
        counter_switch_dhw=0,
        counter_onoff=0,
        delta_t_secondary_side=5,
        delta_t_primary_side=5,
    )

    number_of_outputs = fft.get_number_of_outputs(
        [
            on_off_switch_space_heating,
            t_in_primary,
            t_in_secondary_space_heating,
            t_amb,
            set_point_space_heating,
            heatpump,
        ]
    )
    stsv: cp.SingleTimeStepValues = cp.SingleTimeStepValues(number_of_outputs)

    heatpump.on_off_switch_space_heating.source_output = on_off_switch_space_heating
    heatpump.t_in_primary.source_output = t_in_primary
    heatpump.t_in_secondary_space_heating.source_output = t_in_secondary_space_heating
    heatpump.t_amb.source_output = t_amb
    heatpump.temperature_outside_channel.source_output = t_in_primary
    heatpump.set_temperature_hp_space_heating.source_output = set_point_space_heating
    # no energy manager's raise: the unraised set point reads the same fake as the raised one
    heatpump.set_temperature_without_raise_hp_space_heating.source_output = set_point_space_heating

    # Add Global Index and set values for fake Inputs
    fft.add_global_index_of_components(
        [
            on_off_switch_space_heating,
            t_in_primary,
            t_in_secondary_space_heating,
            t_amb,
            set_point_space_heating,
            heatpump,
        ]
    )
    stsv.values[on_off_switch_space_heating.global_index] = 1
    stsv.values[t_in_primary.global_index] = -7
    stsv.values[t_in_secondary_space_heating.global_index] = 47.0
    stsv.values[t_amb.global_index] = -7
    stsv.values[set_point_space_heating.global_index] = 52.0

    # Simulation
    heatpump.i_simulate(timestep=timestep, stsv=stsv, force_convergence=force_convergence)
    # Check
    # The machine, started up an hour ago, holds its outlet at the 52 °C set point over its nominal 0.333 kg/s: the
    # 5 K from the 47 °C return carry 0.333 * 4180 * 5 = 6959.7 W. The COP is the Carnot-efficiency law at A-7/W52,
    # 0.451 * 325.15 / (59 + 4.45) = 2.3112.
    assert stsv.values[heatpump.p_th_space_heating.global_index] == pytest.approx(6959.7, rel=1e-9)
    assert stsv.values[heatpump.p_el_space_heating.global_index] == pytest.approx(6959.7 / 2.311152876280536, rel=1e-9)
    assert stsv.values[heatpump.cop.global_index] == pytest.approx(2.311152876280536)
    assert stsv.values[heatpump.t_out_space_heating.global_index] == pytest.approx(t_out, abs=1e-9)
    assert stsv.values[heatpump.m_dot_space_heating.global_index] == 0.333
    assert 3660 == stsv.values[heatpump.time_on_heating.global_index]
    assert 0 == stsv.values[heatpump.time_off.global_index]
