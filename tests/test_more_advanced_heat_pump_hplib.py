"""Test for the advanced heat pump component."""

import importlib
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml

from hisim import component as cp, loadtypes as lt
from hisim.components import weather
from hisim.components.more_advanced_heat_pump.cycling import CompressorControl
from hisim.components.more_advanced_heat_pump.heat_pump import (
    MoreAdvancedHeatPumpHPLib,
    MoreAdvancedHeatPumpHPLibConfig,
    MoreAdvancedHeatPumpHPLibState,
    PositionHotWaterStorageInSystemSetup,
)
from hisim.components.more_advanced_heat_pump.heat_pump_operation import HeatPumpRunTimers
from hisim.config import ComponentID, SizingContext
from hisim.energy_system.assemblies.expansion import expand_imports
from hisim.energy_system.assemblies.resolver import AssemblyResolver
from hisim.energy_system.emitter import EnergySystemEmitter
from hisim.energy_system.executor import build_energy_system
from hisim.energy_system.loader import load_energy_system
from hisim.simulationparameters import SimulationParameters
from hisim.simulator import Simulator
from tests import functions_for_testing as fft
from tests.test_heat_pump_flow_booking import SingleStep


def _eight_kilowatt_heat_pump_config() -> MoreAdvancedHeatPumpHPLibConfig:
    """Builds the 8 kW air/water heat pump the postprocessing tests below run on.

    The ``air_water`` preset leaves the machine's rated thermal power and the outside
    temperature it is rated at to the building's sizing facts. These tests have no
    building, so both are stated here; 8 kW is the size the tests have always used.

    Returns:
        MoreAdvancedHeatPumpHPLibConfig: A concrete 8 kW air/water configuration.
    """
    config = MoreAdvancedHeatPumpHPLibConfig.preset_air_water("MoreAdvancedHeatPumpHPLib")
    config.set_thermal_output_power_in_watt = 8000.0
    config.heating_rod_rated_electrical_power_in_watt = 8000.0
    config.compressor_control = CompressorControl.INVERTER
    config.minimum_thermal_output_power_in_watt = 1800.0
    config.massflow_nominal_secondary_side_in_kg_per_s = 0.333
    config.heating_reference_temperature_in_celsius = -7.0
    config.maximal_space_heating_supply_temperature_in_celsius = 75.0
    return config


@pytest.mark.base
@pytest.mark.parametrize("thermal_power_in_watt", [0.0, 0.5, -8000.0, float("nan"), float("inf")])
def test_a_thermal_power_that_is_not_finite_or_below_1_watt_is_refused_when_the_heat_pump_is_built(
    thermal_power_in_watt: float,
) -> None:
    """Catches a stated power that builds: the capacity law and the buffer would both follow it.

    A power stated in the configuration replaces the heating-load law, so the heat pump checks it when it is built.
    Without the check, 0 and -8000 W give the buffer beside the machine a volume of 0 l or a negative volume, NaN
    gives it NaN, and 0.5 W gives the machine a vanishing rated capacity.
    """
    config = _eight_kilowatt_heat_pump_config()
    config.set_thermal_output_power_in_watt = thermal_power_in_watt
    config.heating_rod_rated_electrical_power_in_watt = min(thermal_power_in_watt, 9000.0)
    with pytest.raises(
        ValueError,
        match=rf"MoreAdvancedHeatPumpHPLib: the heat pump's set_thermal_output_power_in_watt must be a finite power "
        rf"of at least 1 W, got {thermal_power_in_watt!r} W",
    ):
        MoreAdvancedHeatPumpHPLib(config=config, my_simulation_parameters=SimulationParameters.one_day_only(2021, 60))


@pytest.mark.base
@pytest.mark.parametrize("thermal_power_in_watt", [0.0, 0.5, -8000.0, float("nan")])
def test_a_thermal_power_that_is_not_finite_or_below_1_watt_is_refused_before_the_buffer_is_sized_from_it(
    thermal_power_in_watt: float,
) -> None:
    """Catches a sizing fact that hands an impossible power to the buffer vessel beside the machine.

    The buffer's volume law reads the heat pump's power during sizing, before any component is built, so a
    sizing-only path such as ``hisim energy-system facts`` would otherwise report a volume of 0 l or less.
    """
    config = _eight_kilowatt_heat_pump_config()
    config.set_thermal_output_power_in_watt = thermal_power_in_watt
    config.heating_rod_rated_electrical_power_in_watt = min(thermal_power_in_watt, 9000.0)
    with pytest.raises(ValueError, match="must be a finite power of at least 1 W"):
        MoreAdvancedHeatPumpHPLibConfig.sizing_facts(config, SizingContext())


@pytest.mark.base
def test_the_heat_pump_contributes_the_low_temperature_design_supply_class() -> None:
    """Catches a heat pump whose radiators would be designed for a boiler's 70/55 °C instead of 55/45 °C.

    The heat-distribution controller reads the class as the sizing fact ``generator_design_supply_class``; every heat
    pump is ``LOW_TEMPERATURE`` (owner decision D11 of 2026-12-10).
    """
    facts = MoreAdvancedHeatPumpHPLibConfig.sizing_facts(_eight_kilowatt_heat_pump_config(), SizingContext())
    assert facts["generator_design_supply_class"] is lt.DesignSupplyClass.LOW_TEMPERATURE


@pytest.mark.base
@pytest.mark.parametrize(("thermal_power_in_watt", "set_power_in_watt"), [(8000.0, 8000), (1.0, 1)])
def test_a_heat_pump_is_built_at_its_stated_power(thermal_power_in_watt: float, set_power_in_watt: int) -> None:
    """Catches a guard that refuses a valid power or changes it: the rated capacity is exactly what was stated.

    1 W is the smallest power accepted, so a bound moved above it fails here.
    """
    config = _eight_kilowatt_heat_pump_config()
    config.set_thermal_output_power_in_watt = thermal_power_in_watt
    config.heating_rod_rated_electrical_power_in_watt = min(thermal_power_in_watt, 9000.0)
    heat_pump = MoreAdvancedHeatPumpHPLib(
        config=config, my_simulation_parameters=SimulationParameters.one_day_only(2021, 60)
    )
    assert heat_pump.heatpump.rated_thermal_power_in_watt == set_power_in_watt


@pytest.mark.base
def test_the_initial_secondary_side_temperature_lift_is_a_float() -> None:
    """Catches an initial state whose secondary-side lift is an int while later steps write a float."""
    heat_pump = MoreAdvancedHeatPumpHPLib(
        config=_eight_kilowatt_heat_pump_config(),
        my_simulation_parameters=SimulationParameters.one_day_only(2021, 60),
    )
    assert isinstance(heat_pump.state.delta_t_secondary_side, float)
    assert isinstance(heat_pump.previous_state.delta_t_secondary_side, float)


@pytest.mark.base
def test_heat_pump_new() -> None:
    """Test MoreAdvancedHeatPumpHPLib with the pooled machine in heating mode.

    Verifies that the heat pump correctly computes thermal power output,
    electrical power consumption, COP, flow temperature, mass flow rate,
    and state timers when operating in space heating mode with DHW preparation
    enabled.
    """

    # Definitions for HeatPump init
    model: str = "Generic"
    group_id: int = 1
    t_in: float = -7
    t_out: float = 52
    p_th_set: float = 10000
    with_domestic_hot_water_preparation: bool = True
    simpars = SimulationParameters.one_day_only(2017, 60)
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
    on_off_switch_dhw = cp.ComponentOutput(
        "Fake_on_off_switch",
        "Fake_on_off_switch",
        lt.LoadTypes.ANY,
        lt.Units.ANY,
        component_id=ComponentID("Fake_on_off_switch"),
    )
    supply_temperature_set_for_dhw = cp.ComponentOutput(
        "Fake_supply_temperature_set_for_dhw",
        "Fake_supply_temperature_set_for_dhw",
        lt.LoadTypes.ANY,
        lt.Units.ANY,
        component_id=ComponentID("Fake_supply_temperature_set_for_dhw"),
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
    t_in_secondary_dhw = cp.ComponentOutput(
        "Fake_t_in_secondary_dhw",
        "Fake_t_in_secondary_dhw",
        lt.LoadTypes.ANY,
        lt.Units.ANY,
        component_id=ComponentID("Fake_t_in_secondary_dhw"),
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
        maximal_space_heating_supply_temperature_in_celsius=75.0,
    )
    heatpump = MoreAdvancedHeatPumpHPLib(config=heatpump_config, my_simulation_parameters=simpars)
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
            on_off_switch_dhw,
            supply_temperature_set_for_dhw,
            t_in_primary,
            t_in_secondary_space_heating,
            t_in_secondary_dhw,
            t_amb,
            set_point_space_heating,
            heatpump,
        ]
    )
    stsv: cp.SingleTimeStepValues = cp.SingleTimeStepValues(number_of_outputs)

    heatpump.on_off_switch_space_heating.source_output = on_off_switch_space_heating
    heatpump.on_off_switch_dhw.source_output = on_off_switch_dhw
    heatpump.supply_temperature_set_for_dhw_in_celsius_channel.source_output = supply_temperature_set_for_dhw
    heatpump.t_in_primary.source_output = t_in_primary
    heatpump.t_in_secondary_space_heating.source_output = t_in_secondary_space_heating
    heatpump.t_in_secondary_dhw.source_output = t_in_secondary_dhw
    heatpump.t_amb.source_output = t_amb
    heatpump.temperature_outside_channel.source_output = t_in_primary
    heatpump.set_temperature_hp_space_heating.source_output = set_point_space_heating
    # no energy manager's raise: each unraised set point reads the same fake as its raised one
    heatpump.set_temperature_without_raise_hp_space_heating.source_output = set_point_space_heating
    heatpump.supply_temperature_set_without_raise_in_celsius_channel.source_output = supply_temperature_set_for_dhw

    # Add Global Index and set values for fake Inputs
    fft.add_global_index_of_components(
        [
            on_off_switch_space_heating,
            on_off_switch_dhw,
            supply_temperature_set_for_dhw,
            t_in_primary,
            t_in_secondary_space_heating,
            t_in_secondary_dhw,
            t_amb,
            set_point_space_heating,
            heatpump,
        ]
    )
    stsv.values[on_off_switch_space_heating.global_index] = 1
    stsv.values[on_off_switch_dhw.global_index] = 0
    stsv.values[supply_temperature_set_for_dhw.global_index] = 60.0
    stsv.values[t_in_primary.global_index] = -7
    stsv.values[t_in_secondary_space_heating.global_index] = 47.0
    stsv.values[t_in_secondary_dhw.global_index] = 55.0
    stsv.values[t_amb.global_index] = -7
    stsv.values[set_point_space_heating.global_index] = 52.0

    # Simulation
    heatpump.i_simulate(timestep=timestep, stsv=stsv, force_convergence=force_convergence)
    # Check
    # The machine, started up an hour ago, holds its outlet at the 52 °C set point over its nominal 0.333 kg/s: the
    # 5 K from the 47 °C return carry 0.333 * 4180 * 5 = 6959.7 W, within its capacity at 52 °C, and it draws them
    # at the Carnot-efficiency COP at that outlet, 0.451 * 325.15 / (59 + 4.45) = 2.3112.
    assert stsv.values[heatpump.p_th_space_heating.global_index] == pytest.approx(6959.7, rel=1e-9)
    assert stsv.values[heatpump.p_el_space_heating.global_index] == pytest.approx(6959.7 / 2.311152876280536, rel=1e-9)
    assert stsv.values[heatpump.cop.global_index] == pytest.approx(2.311152876280536)
    assert stsv.values[heatpump.t_out_space_heating.global_index] == pytest.approx(t_out, abs=1e-9)
    assert 0.333 == stsv.values[heatpump.m_dot_space_heating.global_index]
    assert 3660 == stsv.values[heatpump.time_on_heating.global_index]
    assert 0 == stsv.values[heatpump.time_off.global_index]


@pytest.mark.base
def test_heat_pump_starts_are_the_growth_of_the_start_counter() -> None:
    """The starts are the published ``CounterOnOff`` at the end less at the start: a start in the first step is not one.

    The counter 0, 0, 0, 1, 1, 2 holds two starts; 1, 1, 1 none, its start being the first step's; a one-step series
    none. Catches a count that includes the first step's start or reads anything but the counter's growth.
    """
    assert MoreAdvancedHeatPumpHPLib.heat_pump_starts(np.array([0.0, 0.0, 0.0, 1.0, 1.0, 2.0])) == 2
    assert MoreAdvancedHeatPumpHPLib.heat_pump_starts(np.array([1.0, 1.0, 1.0])) == 0
    assert MoreAdvancedHeatPumpHPLib.heat_pump_starts(np.array([1.0])) == 0


@pytest.mark.base
def test_the_start_kpis_count_every_start_and_the_space_heating_starts_whatever_output_comes_after_them() -> None:
    """Catches a start KPI that ends as the count of the component's last output, or counts hot-water starts as SH.

    The KPI entries walk every output of the heat pump; the starts are computed once all of them are read. The
    published modes 0, 1, 1, 0, 2, 2, 0, 1, 2, 1, 0, -1, 0, 1 (1 space heating, 2 hot water, -1 cooling, 0 off) hold
    five starts: into space heating at steps 1, 7 and 13, into hot water at step 4 and into cooling at step 11. The
    switch from hot water to space heating at step 9 is no start: the machine did not stop. ``CounterOnOff`` grows at
    exactly these steps, so "Number of heat pump starts" is 5 and "Number of space-heating starts" is 3.
    """
    simpars = SimulationParameters.one_day_only(2017, 60)
    heatpump = MoreAdvancedHeatPumpHPLib(config=_eight_kilowatt_heat_pump_config(), my_simulation_parameters=simpars)
    published_modes = [0, 1, 1, 0, 2, 2, 0, 1, 2, 1, 0, -1, 0, 1]
    counter = [0]
    for previous, mode in zip(published_modes[:-1], published_modes[1:], strict=True):
        counter.append(counter[-1] + (1 if previous == 0 and mode != 0 else 0))
    postprocessing_results = pd.DataFrame(
        {
            heatpump.HeatPumpOnOffState: published_modes,
            heatpump.CounterOnOff: counter,
            heatpump.TimeOnHeating: [60 if mode in (1, 2) else 0 for mode in published_modes],
            heatpump.ThermalOutputPowerSH: [4000.0 if mode == 1 else 0.0 for mode in published_modes],
            heatpump.ActualPartLoadRatioSh: [1.0 if mode == 1 else 0.0 for mode in published_modes],
            heatpump.ThermalPowerDrawnForCooling: [0.0] * len(published_modes),
        }
    )

    kpi_entries = heatpump.get_component_kpi_entries(
        all_outputs=[output for name in postprocessing_results for output in heatpump.outputs if output.field_name == name],
        postprocessing_results=postprocessing_results,
    )

    values = {entry.name: entry.value for entry in kpi_entries}
    assert values["Number of heat pump starts"] == 5
    assert values["Number of space-heating starts"] == 3
    assert "Number of SH heat pump cycles" not in values


@pytest.mark.base
@pytest.mark.parametrize(
    "is_active_profile",
    [
        [0] * 1440,
        [1] * 1440,
        [1] * 700 + [0] * 100 + [1] * 200 + [0] * 440,
    ],
    ids=["never_active", "always_active", "two_active_periods"],
)
def test_get_component_kpi_entries_heating_and_cooling_hours_match_active_time(is_active_profile: list) -> None:
    """Heating/cooling hours must equal the actual time the heat pump was on.

    A step at a part-load ratio of 1 is a whole step of heating time; cooling counts the steps that draw heat for it.
    """
    simpars = SimulationParameters.one_day_only(2017, 60)
    config = _eight_kilowatt_heat_pump_config()
    heatpump = MoreAdvancedHeatPumpHPLib(config=config, my_simulation_parameters=simpars)

    postprocessing_results = pd.DataFrame(
        {
            heatpump.HeatPumpOnOffState: [1 if active else 0 for active in is_active_profile],
            heatpump.ThermalPowerDrawnForCooling: [3000.0 * active for active in is_active_profile],
            heatpump.ThermalOutputPowerSH: [4000.0 * active for active in is_active_profile],
            heatpump.ActualPartLoadRatioSh: [float(active) for active in is_active_profile],
        }
    )

    kpi_entries = heatpump.get_component_kpi_entries(
        # The component's own output objects, so the test cannot drift from how they are declared.
        all_outputs=[output for name in postprocessing_results for output in heatpump.outputs if output.field_name == name],
        postprocessing_results=postprocessing_results,
    )
    heating_hours = next(e for e in kpi_entries if e.name == "Heating hours of SH heat pump").value
    cooling_hours = next(e for e in kpi_entries if e.name == "Cooling hours of SH heat pump").value

    expected_hours = sum(is_active_profile) * simpars.seconds_per_timestep / 3600
    assert heating_hours == pytest.approx(expected_hours)
    assert cooling_hours == pytest.approx(expected_hours)


@pytest.mark.base
def test_the_cooling_of_a_long_hot_water_step_counts_as_cooling() -> None:
    """A step in mode 2 that also cooled adds its heat to the cooling and its length to the cooling hours, not to the heating."""
    heatpump = MoreAdvancedHeatPumpHPLib(
        config=_eight_kilowatt_heat_pump_config(), my_simulation_parameters=SimulationParameters.one_day_only(2017, 3600)
    )
    frame = pd.DataFrame(
        {
            heatpump.HeatPumpOnOffState: [1.0, 2.0, -1.0],
            heatpump.ThermalOutputPowerSH: [4000.0, -2000.0, -3000.0],
            heatpump.ThermalPowerDrawnForCooling: [0.0, 2000.0, 3000.0],
            heatpump.ActualPartLoadRatioSh: [1.0, 0.6, 1.0],
        }
    )
    outputs = [output for name in frame for output in heatpump.outputs if output.field_name == name]
    values = {entry.name: entry.value for entry in heatpump.get_component_kpi_entries(all_outputs=outputs, postprocessing_results=frame)}
    assert values["Heating output energy of SH heat pump"] == pytest.approx(4.0)
    assert values["Cooling output energy of SH heat pump"] == pytest.approx(5.0)
    assert values["Cooling hours of SH heat pump"] == pytest.approx(2.0)


@pytest.mark.base
@pytest.mark.parametrize(
    ("mode_before", "seconds_in_mode", "expected_mode"),
    [(1, 540, 1), (1, 600, 0), (2, 540, 2), (2, 600, 0), (-1, 540, -1), (-1, 600, 0)],
    ids=[
        "space_heating_540_s_keeps_heating",
        "space_heating_600_s_stops",
        "hot_water_540_s_keeps_heating",
        "hot_water_600_s_stops",
        "cooling_540_s_keeps_cooling",
        "cooling_600_s_stops",
    ],
)
def test_a_machine_asked_to_stop_runs_on_until_the_default_minimum_running_time_of_600_s(
    mode_before: int, seconds_in_mode: int, expected_mode: int
) -> None:
    """The preset's minimum running time is 600 s, and a stop is obeyed exactly at it, not one step later.

    A machine that has heated (1 space heating, 2 hot water) or cooled (-1) for 540 s and is asked to stop (0) keeps
    its mode; at 600 s it stops. Catches a default that drifts from the sourced 600 s (it was 3600 s, which held
    every 60 s run on for an hour) and a comparison at the edge that cuts the minimum short or holds it one step longer.
    """
    config = MoreAdvancedHeatPumpHPLibConfig.preset_air_water("HeatPump")
    minimum_running_time_in_seconds = config.minimum_running_time_in_seconds
    minimum_idle_time_in_seconds = config.minimum_idle_time_in_seconds
    assert minimum_running_time_in_seconds == 600 and minimum_idle_time_in_seconds == 600
    heating_seconds = seconds_in_mode if mode_before in (1, 2) else 0
    cooling_seconds = seconds_in_mode if mode_before == -1 else 0
    timers = HeatPumpRunTimers(
        time_on_heating_in_seconds=heating_seconds, time_on_cooling_in_seconds=cooling_seconds, time_off_in_seconds=0
    )
    mode = MoreAdvancedHeatPumpHPLib.on_off_after_minimum_times(
        on_off=0,
        on_off_previous=mode_before,
        timers=timers,
        minimum_running_time_in_seconds=minimum_running_time_in_seconds,
        minimum_idle_time_in_seconds=minimum_idle_time_in_seconds,
    )
    assert mode == expected_mode


@pytest.mark.base
@pytest.mark.parametrize(
    ("requested_mode", "seconds_off", "expected_mode"),
    [(1, 540, 0), (1, 600, 1), (2, 540, 0), (2, 600, 2), (-1, 540, 0), (-1, 600, -1)],
    ids=[
        "space_heating_after_540_s_stays_off",
        "space_heating_after_600_s_starts",
        "hot_water_after_540_s_stays_off",
        "hot_water_after_600_s_starts",
        "cooling_after_540_s_stays_off",
        "cooling_after_600_s_starts",
    ],
)
def test_a_machine_asked_to_start_rests_until_the_default_minimum_idle_time_of_600_s(
    requested_mode: int, seconds_off: int, expected_mode: int
) -> None:
    """The preset's minimum idle time is 600 s, and a start is obeyed exactly at it, not one step later.

    A machine that has been off for 540 s and is asked to heat space (1), heat water (2) or cool (-1) stays off; at
    600 s it starts in the requested mode. Catches a default that drifts from the sourced 600 s (it was 3600 s, which
    held the machine off through the evening's hot-water draws at 60 s) and a comparison at the edge that cuts the
    rest short or holds it one step longer.
    """
    config = MoreAdvancedHeatPumpHPLibConfig.preset_air_water("HeatPump")
    minimum_running_time_in_seconds = config.minimum_running_time_in_seconds
    minimum_idle_time_in_seconds = config.minimum_idle_time_in_seconds
    assert minimum_running_time_in_seconds == 600 and minimum_idle_time_in_seconds == 600
    timers = HeatPumpRunTimers(time_on_heating_in_seconds=0, time_on_cooling_in_seconds=0, time_off_in_seconds=seconds_off)
    mode = MoreAdvancedHeatPumpHPLib.on_off_after_minimum_times(
        on_off=requested_mode,
        on_off_previous=0,
        timers=timers,
        minimum_running_time_in_seconds=minimum_running_time_in_seconds,
        minimum_idle_time_in_seconds=minimum_idle_time_in_seconds,
    )
    assert mode == expected_mode


class _ReachedSimulationRun(Exception):
    """Signal that a setup built and wired its system, stopping before the simulation loop."""


def _assert_heat_pump_reads_hourly_outdoor_temperature(simulator: Simulator, source: str) -> None:
    """Assert a wired simulator connects the heat pump's three outdoor-air inputs to Weather.TemperatureOutside."""
    pumps = [
        wrapped.my_component
        for wrapped in simulator.wrapped_components
        if isinstance(wrapped.my_component, MoreAdvancedHeatPumpHPLib)
    ]
    assert len(pumps) == 1, source
    weathers = [
        wrapped.my_component for wrapped in simulator.wrapped_components if isinstance(wrapped.my_component, weather.Weather)
    ]
    assert len(weathers) == 1, source
    pump = pumps[0]
    weather_component_name = weathers[0].component_name
    for input_name in (
        pump.TemperatureInputPrimary,
        pump.TemperatureAmbient,
        pump.TemperatureOutsideInCelsius,
    ):
        component_input = next(item for item in pump.inputs if item.field_name == input_name)
        assert component_input.source_output is not None, (source, input_name)
        assert component_input.source_output.component_name == weather_component_name, (source, input_name)
        assert component_input.source_output.field_name == weather.Weather.TemperatureOutside, (
            source,
            input_name,
            component_input.source_output.field_name,
        )


@pytest.mark.base
def test_the_cop_and_capacity_inputs_read_the_hourly_outdoor_temperature() -> None:
    """Catches a heat pump whose COP or capacity input is wired to the daily mean instead of the hour's temperature.

    The defrost already reads Weather.TemperatureOutside; the COP and capacity laws read TemperatureInputPrimary and
    TemperatureAmbient, which must carry the same hourly outdoor air in every composed heat-pump file, non-composed
    heat-pump file, air-source assembly and the class's default weather connections. The space-heating controller and
    heating curve keep the daily mean on purpose, so only the heat pump's own inputs are checked.
    """
    heat_pump = MoreAdvancedHeatPumpHPLib(
        config=_eight_kilowatt_heat_pump_config(),
        my_simulation_parameters=SimulationParameters.one_day_only(2021, 60),
    )
    weather_class = weather.Weather.get_classname()
    expected = {
        (MoreAdvancedHeatPumpHPLib.TemperatureAmbient, weather.Weather.TemperatureOutside),
        (MoreAdvancedHeatPumpHPLib.TemperatureOutsideInCelsius, weather.Weather.TemperatureOutside),
    }
    connections = {
        (connection.target_input_name, connection.source_output_name)
        for connection in heat_pump.default_connections[weather_class]
    }
    assert expected <= connections
    assert not any(
        connection.source_output_name == weather.Weather.DailyAverageOutsideTemperatures
        for connection in heat_pump.default_connections[weather_class]
    )

    root = Path(__file__).resolve().parents[1]
    energy_system_files = sorted((root / "energy_systems").glob("*heatpump*.energy_system.yaml")) + [
        root / "energy_systems" / "automatic_default_connections.energy_system.yaml"
    ]
    assembly_files = sorted((root / "energy_systems" / "assemblies" / "heating").glob("*heat_pump*.assembly.yaml"))
    partner_file = root / "energy_systems" / "assemblies" / "test_partners.yaml"
    assert len(energy_system_files) == 5
    assert len(assembly_files) == 2

    def check_mapping(path: Path, mapping: dict[str, str]) -> None:
        """Assert the heat pump's source and ambient inputs map to the hourly outdoor temperature."""
        assert mapping.get("TemperatureAmbient") in ("TemperatureOutside", "Weather.TemperatureOutside"), path
        assert mapping.get("TemperatureInputPrimary") in ("TemperatureOutside", "Weather.TemperatureOutside"), path
        assert mapping.get("TemperatureOutsideInCelsius") in ("TemperatureOutside", "Weather.TemperatureOutside"), path

    resolver = AssemblyResolver.default()
    for path in energy_system_files:
        expanded, _ = expand_imports(load_energy_system(path), resolver)
        data = EnergySystemEmitter.to_document(expanded)
        pumps = [
            component
            for component in data["components"].values()
            if component.get("class", "").endswith("MoreAdvancedHeatPumpHPLib")
        ]
        assert len(pumps) == 1, path
        mapping = {
            item["input"]: item["from"]
            for item in pumps[0].get("inputs", [])
            if isinstance(item, dict) and "input" in item
        }
        check_mapping(path, mapping)

    for path in assembly_files:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        check_mapping(path, data["interface"]["needs"]["ambient"]["wires"])

    partners = yaml.safe_load(partner_file.read_text(encoding="utf-8"))["partners"]
    partner_mapping = {
        item["input"]: item["from"]
        for item in partners["HeatPump"]["component"]["inputs"]
        if isinstance(item, dict) and "input" in item
    }
    check_mapping(partner_file, partner_mapping)


@pytest.mark.base
@pytest.mark.parametrize("module_name", ["automatic_default_connections"])
def test_every_heat_pump_setup_wires_the_hourly_outdoor_temperature(module_name: str, tmp_path: Path) -> None:
    """Exercises each shipped energy-system setup and checks the resolved primary, ambient and defrost source output."""
    energy_system_path = Path(__file__).resolve().parents[1] / "energy_systems" / f"{module_name}.energy_system.yaml"
    parameters = SimulationParameters.one_day_only(2021, 60 * 15)
    parameters.result_directory = str(tmp_path / "result")
    simulator = build_energy_system(energy_system_path, parameters).simulator
    simulator.prepare_calculation()
    simulator.connect_all_components()
    _assert_heat_pump_reads_hourly_outdoor_temperature(simulator, module_name)


@pytest.mark.base
@pytest.mark.parametrize(
    "module_name, test_name",
    [
        ("tests.test_heating_meter", "test_house"),
        ("tests.test_time_resolution", "run_cluster_house"),
        ("tests.test_controller_l2_energy_management_system", "test_house"),
    ],
)
def test_integration_setups_wire_the_hourly_outdoor_temperature(
    module_name: str, test_name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exercises the integration tests' own setups and checks their resolved heat pump wiring before the loop."""
    module = importlib.import_module(module_name)
    parameters = SimulationParameters.one_day_only(2021, 60 * 15)
    parameters.result_directory = str(tmp_path / "result")
    reached: list[bool] = []

    def stop_after_wiring(simulator: Simulator) -> None:
        """Wire the system, assert its heat pump inputs, and stop before running any time step."""
        simulator.prepare_calculation()
        simulator.connect_all_components()
        _assert_heat_pump_reads_hourly_outdoor_temperature(simulator, module_name)
        reached.append(True)
        raise _ReachedSimulationRun

    with monkeypatch.context() as context:
        context.setattr(Simulator, "run_all_timesteps", stop_after_wiring)
        if test_name == "run_cluster_house":
            context.setattr(module.TestingUtils, "get_result_directory", lambda test_name=None: str(tmp_path / "result"))
            with pytest.raises(_ReachedSimulationRun):
                module.run_cluster_house(
                    seconds_per_timestep=60 * 15,
                    yearly_result_dict={},
                    run_id="wiring",
                )
        else:
            with pytest.raises(_ReachedSimulationRun):
                getattr(module, test_name)(my_simulation_parameters=parameters)
    assert reached == [True]


@pytest.mark.base
def test_an_air_source_heat_pump_refuses_different_source_ambient_and_defrost_temperatures() -> None:
    """Catches an air-source machine silently running COP and defrost at different outdoor air temperatures."""
    heat_pump = SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL)
    values = {
        MoreAdvancedHeatPumpHPLib.OnOffSwitchSH: 1.0,
        MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: 2.0,
        MoreAdvancedHeatPumpHPLib.TemperatureAmbient: 2.0,
        MoreAdvancedHeatPumpHPLib.TemperatureOutsideInCelsius: 3.0,
        MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH: 30.0,
        MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureSH: 35.0,
    }
    with pytest.raises(ValueError, match="must all be the same hourly outdoor air"):
        SingleStep.step(heat_pump, values)
