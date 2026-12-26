"""Passive brine cooling aims at the space-heating controller's cooling target, not its heating target.

Before bead ``hisim-passive-cooling-target-272c``, :meth:`MoreAdvancedHeatPumpHPLib.passive_cooling` aimed at
``SetHeatingTemperatureSH`` (the controller's space-heating target, ``supply + 0.5 * upper_offset`` = 22.5 °C for a
20 °C supply and the default 5 K upper offset) while the space-heating controller commanded cooling down to its
cooling target ``max(supply - lower_offset, condensation_floor)`` = 20.0 °C. A passively cooled buffer therefore
stalled at 22.5 °C while the controller kept commanding cooling, running the 100 W brine pump with 0 W of cooling.

These tests verify that:
- the controller publishes ``CoolingTargetTemperatureInCelsius`` as an L1 signal;
- the heat pump connects to it by default, keeps it optional, and falls back to ``SetHeatingTemperatureSH`` when
  disconnected;
- passive brine cooling cools a 22.0 °C return towards a 20.0 °C cooling target (instead of stalling at 22.5 °C) and
  closes its energy balance;
- a coupled controller and passive-cooling heat pump cool a buffer between the cooling target and heating target and
  stop cleanly at the cooling target with 0 W brine pump power.
"""

from typing import Dict, List

import pytest

from hisim import component as cp, hydronics, loadtypes as lt
from hisim.components.heating_curve import HeatingCurveController
from hisim.components.more_advanced_heat_pump.controller_space_heating import (
    HeatPumpSpaceHeatingMode,
    MoreAdvancedHeatPumpHPLibControllerSpaceHeating,
    MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig,
)
from hisim.components.more_advanced_heat_pump.heat_pump import (
    MoreAdvancedHeatPumpHPLib,
    PositionHotWaterStorageInSystemSetup,
)
from hisim.config import ComponentID, SizingContext
from hisim.loadtypes import HeatDistributionSystemType
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft
from tests.test_heat_pump_cooling_into_buffer import CoolingControllerStep, Expected, passive_cooling_heat_pump
from tests.test_heat_pump_flow_booking import SingleStep

pytestmark = pytest.mark.base


def _step_passive_heat_pump_disconnected(
    heat_pump: MoreAdvancedHeatPumpHPLib,
    values: Dict[str, float],
) -> Dict[str, float]:
    """Step ``heat_pump`` with ``CoolingTargetTemperatureInCelsius`` left disconnected (``source_output = None``)."""
    full_values = {
        MoreAdvancedHeatPumpHPLib.SupplyTemperatureSetForDHWInCelsius: SingleStep.UNLIMITING_SET_TEMPERATURE_IN_CELSIUS,
        MoreAdvancedHeatPumpHPLib.RequestedPartLoadRatioSh: 1.0,
        MoreAdvancedHeatPumpHPLib.RequestedPartLoadRatioDhw: 1.0,
        MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureWithoutRaiseInCelsius: values.get(
            MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureSH, 0.0
        ),
        MoreAdvancedHeatPumpHPLib.SupplyTemperatureSetWithoutRaiseInCelsius: SingleStep.UNLIMITING_SET_TEMPERATURE_IN_CELSIUS,
        **values,
    }
    fakes: List[cp.ComponentOutput] = []
    for component_input in heat_pump.inputs:
        if component_input.field_name == MoreAdvancedHeatPumpHPLib.CoolingTargetTemperatureInCelsius:
            component_input.source_output = None
            continue
        fake = cp.ComponentOutput(
            "Fake",
            component_input.field_name,
            lt.LoadTypes.ANY,
            lt.Units.ANY,
            component_id=ComponentID("Fake"),
        )
        component_input.source_output = fake
        fakes.append(fake)
    fft.add_global_index_of_components([*fakes, heat_pump])
    stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([*fakes, heat_pump]))
    for fake in fakes:
        stsv.values[fake.global_index] = full_values.get(fake.field_name, 0.0)
    heat_pump.i_simulate(timestep=0, stsv=stsv, force_convergence=False)
    return {output.field_name: stsv.values[output.global_index] for output in heat_pump.outputs}


def test_the_controller_publishes_the_cooling_target_as_an_l1_signal() -> None:
    """With a 20 °C supply, 5 K upper offset and 0 K lower offset, heating target is 22.5 °C and cooling target 20 °C."""
    controller = MoreAdvancedHeatPumpHPLibControllerSpaceHeating
    for state in (HeatPumpSpaceHeatingMode.COOLING, HeatPumpSpaceHeatingMode.OFF):
        outputs = CoolingControllerStep.outputs(
            state=state,
            buffer_start_in_celsius=22.0,
            supply_set_in_celsius=20.0,
            upper_offset_in_kelvin=5.0,
            lower_offset_in_kelvin=0.0,
            floor_in_celsius=Expected.FLOOR_IN_CELSIUS,
        )
        assert outputs[controller.TargetTemperatureShInCelsius] == pytest.approx(22.5)
        assert outputs[controller.CoolingTargetTemperatureInCelsius] == pytest.approx(20.0)
        assert outputs[controller.CoolingSupplyTemperatureFloorInCelsius] == pytest.approx(Expected.FLOOR_IN_CELSIUS)

    floored = CoolingControllerStep.outputs(
        state=HeatPumpSpaceHeatingMode.COOLING,
        buffer_start_in_celsius=22.0,
        supply_set_in_celsius=20.0,
        lower_offset_in_kelvin=5.0,
        floor_in_celsius=Expected.FLOOR_IN_CELSIUS,
    )
    assert floored[controller.CoolingTargetTemperatureInCelsius] == pytest.approx(Expected.FLOOR_IN_CELSIUS)

    raised_floor = CoolingControllerStep.outputs(
        state=HeatPumpSpaceHeatingMode.COOLING,
        buffer_start_in_celsius=25.0,
        supply_set_in_celsius=20.0,
        lower_offset_in_kelvin=0.0,
        floor_in_celsius=21.0,
    )
    assert raised_floor[controller.CoolingTargetTemperatureInCelsius] == pytest.approx(21.0)


def test_the_heat_pump_wires_the_cooling_target_by_default_and_keeps_it_optional() -> None:
    """The heat pump reads ``CoolingTargetTemperatureInCelsius`` by default and keeps it optional for backward compatibility."""
    heat_pump = SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL)
    connections = heat_pump.get_default_connections_from_heat_pump_controller_space_heating()
    assert (
        MoreAdvancedHeatPumpHPLib.CoolingTargetTemperatureInCelsius,
        MoreAdvancedHeatPumpHPLibControllerSpaceHeating.get_classname(),
        MoreAdvancedHeatPumpHPLibControllerSpaceHeating.CoolingTargetTemperatureInCelsius,
    ) in [(c.target_input_name, c.source_class_name, c.source_output_name) for c in connections]
    target_input = next(
        component_input
        for component_input in heat_pump.inputs
        if component_input.field_name == MoreAdvancedHeatPumpHPLib.CoolingTargetTemperatureInCelsius
    )
    assert not target_input.is_mandatory


def test_passive_brine_cooling_cools_a_22_celsius_return_towards_a_20_celsius_cooling_target() -> None:
    """Probe 4 regression: a 22.0 °C return cools to 20.0 °C even while SetHeatingTemperatureSH is 22.5 °C."""
    hp = MoreAdvancedHeatPumpHPLib
    outputs = SingleStep.step(
        passive_cooling_heat_pump(),
        {
            hp.OnOffSwitchSH: -1,
            hp.TemperatureInputPrimary: 10.0,
            hp.TemperatureAmbient: 28.0,
            hp.TemperatureInputSecondarySH: 22.0,
            hp.SetHeatingTemperatureSH: 22.5,
            hp.CoolingTargetTemperatureInCelsius: 20.0,
            hp.CoolingSupplyTemperatureFloorInCelsius: Expected.FLOOR_IN_CELSIUS,
            hp.RequestedPartLoadRatioSh: 1.0,
        },
    )
    expected_cooling_power_in_watt = 0.333 * hydronics.Water.SPECIFIC_HEAT_J_PER_KG_K * 2.0
    assert outputs[hp.HeatPumpOnOffState] == -1
    assert outputs[hp.TemperatureOutputSH] == pytest.approx(20.0, abs=1e-12)
    assert outputs[hp.ThermalOutputPowerSH] == pytest.approx(-expected_cooling_power_in_watt, rel=1e-12)
    assert outputs[hp.ThermalPowerDrawnForCooling] == pytest.approx(expected_cooling_power_in_watt, rel=1e-12)
    assert outputs[hp.ElectricalInputPowerBrinePump] == pytest.approx(100.0)
    assert outputs[hp.ElectricalPowerBrinePumpForCoolingInWatt] == pytest.approx(100.0)
    assert outputs[hp.ElectricalInputPowerForCooling] == 0.0
    assert outputs[hp.ElectricalInputPowerTotal] == pytest.approx(100.0)
    # Energy balance closes: cooling drawn from circuit + brine pump electricity == heat rejected to source.
    assert outputs[hp.HeatToAmbientInWatt] == pytest.approx(expected_cooling_power_in_watt + 100.0, rel=1e-12)
    assert outputs[hp.HeatFromAmbientInWatt] == 0.0


def test_passive_cooling_falls_back_to_set_heating_temperature_when_cooling_target_is_disconnected() -> None:
    """When ``CoolingTargetTemperatureInCelsius`` is unwired, passive cooling safely falls back to ``SetHeatingTemperatureSH``."""
    hp = MoreAdvancedHeatPumpHPLib
    outputs = _step_passive_heat_pump_disconnected(
        passive_cooling_heat_pump(),
        {
            hp.OnOffSwitchSH: -1,
            hp.TemperatureInputPrimary: 10.0,
            hp.TemperatureAmbient: 28.0,
            hp.TemperatureInputSecondarySH: 22.0,
            hp.SetHeatingTemperatureSH: 20.0,
            hp.CoolingSupplyTemperatureFloorInCelsius: Expected.FLOOR_IN_CELSIUS,
        },
    )
    expected_cooling_power_in_watt = 0.333 * hydronics.Water.SPECIFIC_HEAT_J_PER_KG_K * 2.0
    assert outputs[hp.TemperatureOutputSH] == pytest.approx(20.0, abs=1e-12)
    assert outputs[hp.ThermalOutputPowerSH] == pytest.approx(-expected_cooling_power_in_watt, rel=1e-12)


def test_passive_cooling_holds_the_condensation_floor_and_never_heats_below_the_cooling_target() -> None:
    """Passive cooling never drops below the condensation floor and never heats a return colder than its cooling target."""
    hp = MoreAdvancedHeatPumpHPLib
    floored = SingleStep.step(
        passive_cooling_heat_pump(),
        {
            hp.OnOffSwitchSH: -1,
            hp.TemperatureInputPrimary: 10.0,
            hp.TemperatureAmbient: 28.0,
            hp.TemperatureInputSecondarySH: 22.0,
            hp.SetHeatingTemperatureSH: 22.5,
            hp.CoolingTargetTemperatureInCelsius: 18.0,
            hp.CoolingSupplyTemperatureFloorInCelsius: Expected.FLOOR_IN_CELSIUS,
        },
    )
    assert floored[hp.TemperatureOutputSH] == pytest.approx(Expected.FLOOR_IN_CELSIUS)
    assert floored[hp.ThermalOutputPowerSH] == pytest.approx(-0.333 * hydronics.Water.SPECIFIC_HEAT_J_PER_KG_K * 3.0)

    below_target = SingleStep.step(
        passive_cooling_heat_pump(),
        {
            hp.OnOffSwitchSH: -1,
            hp.TemperatureInputPrimary: 10.0,
            hp.TemperatureAmbient: 28.0,
            hp.TemperatureInputSecondarySH: 19.5,
            hp.SetHeatingTemperatureSH: 22.5,
            hp.CoolingTargetTemperatureInCelsius: 20.0,
            hp.CoolingSupplyTemperatureFloorInCelsius: Expected.FLOOR_IN_CELSIUS,
        },
    )
    assert below_target[hp.TemperatureOutputSH] == pytest.approx(19.5)
    assert below_target[hp.ThermalOutputPowerSH] == 0.0


def test_coupled_controller_and_passive_heat_pump_cool_through_heating_target_and_stop_at_cooling_target() -> None:
    """A buffer between the cooling target (20 °C) and heating target (22.5 °C) is cooled passively and stops cleanly at 20 °C.

    No step runs the brine pump with 0 W of cooling, and every step's energy balance closes.
    """
    sim_params = SimulationParameters.one_day_only(2021, 60)
    ctrl_cfg = MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig.preset_standard("ControllerSH")
    ctrl_cfg.mode = 2
    ctrl = MoreAdvancedHeatPumpHPLibControllerSpaceHeating(
        config=ctrl_cfg.resolve(
            SizingContext(
                set_heating_temperature_in_celsius=20.0,
                heat_distribution_system_type=HeatDistributionSystemType.FLOORHEATING,
            )
        ),
        my_simulation_parameters=sim_params,
    )
    hp = passive_cooling_heat_pump()

    # Wire the controller's space-heating signals directly into the heat pump using default connections.
    hp.connect_only_predefined_connections(ctrl)
    ctrl.connect_only_predefined_connections(hp)
    outputs_by_key = {
        (comp.component_name, output.field_name): output for comp in (ctrl, hp) for output in comp.outputs
    }
    for comp in (ctrl, hp):
        for comp_input in comp.inputs:
            if comp_input.src_object_name is not None and comp_input.src_field_name is not None:
                comp_input.source_output = outputs_by_key[(comp_input.src_object_name, comp_input.src_field_name)]

    # Wire remaining external inputs (weather, heating curve, buffer return/start temperature) to fakes.
    external_defaults: Dict[str, float] = {
        ctrl.SpaceHeatingSupplyTemperatureSetInCelsius: 20.0,
        ctrl.HeatingSeason: 0.0,
        ctrl.CondensationFloorTemperatureInCelsius: HeatingCurveController.MINIMAL_COOLING_SUPPLY_TEMPERATURE_IN_CELSIUS,
        ctrl.DailyAverageOutsideTemperature: 26.0,
        hp.TemperatureInputPrimary: 10.0,
        hp.TemperatureAmbient: 26.0,
        hp.TemperatureOutsideInCelsius: 26.0,
    }
    fakes_by_field: Dict[str, cp.ComponentOutput] = {}
    all_fakes: List[cp.ComponentOutput] = []
    for comp in (ctrl, hp):
        for comp_input in comp.inputs:
            if comp_input.source_output is not None:
                continue
            fake = cp.ComponentOutput(
                f"Fake_{comp.component_name}",
                comp_input.field_name,
                lt.LoadTypes.ANY,
                lt.Units.ANY,
                component_id=ComponentID(f"Fake_{comp.component_name}"),
            )
            comp_input.source_output = fake
            all_fakes.append(fake)
            fakes_by_field[f"{comp.component_name}.{comp_input.field_name}"] = fake

    fft.add_global_index_of_components([*all_fakes, ctrl, hp])
    stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([*all_fakes, ctrl, hp]))

    def run_step(timestep: int, buffer_temperature_in_celsius: float) -> Dict[str, float]:
        for comp in (ctrl, hp):
            for comp_input in comp.inputs:
                key = f"{comp.component_name}.{comp_input.field_name}"
                if key not in fakes_by_field:
                    continue
                if comp_input.field_name in (
                    ctrl.WaterTemperatureInput,
                    hp.TemperatureInputSecondarySH,
                    hp.SpaceHeatingStorageTemperatureAtStartOfStepInCelsius,
                ):
                    val = buffer_temperature_in_celsius
                else:
                    val = external_defaults.get(comp_input.field_name, 0.0)
                stsv.values[fakes_by_field[key].global_index] = val
        ctrl.i_save_state()
        hp.i_save_state()
        for _ in range(3):
            ctrl.i_restore_state()
            hp.i_restore_state()
            hp.i_simulate(timestep=timestep, stsv=stsv, force_convergence=False)
            ctrl.i_simulate(timestep=timestep, stsv=stsv, force_convergence=False)
            hp.i_simulate(timestep=timestep, stsv=stsv, force_convergence=False)
        return {
            **{f"ctrl.{out.field_name}": stsv.values[out.global_index] for out in ctrl.outputs},
            **{f"hp.{out.field_name}": stsv.values[out.global_index] for out in hp.outputs},
        }

    # Step 0: buffer at 26.0 °C (above 25.0 °C switch-on) starts cooling; max 5 K passive lift -> 21.0 °C outlet.
    step_start = run_step(0, 26.0)
    assert step_start[f"ctrl.{ctrl.State_SH}"] == HeatPumpSpaceHeatingMode.COOLING.value
    assert step_start[f"ctrl.{ctrl.TargetTemperatureShInCelsius}"] == pytest.approx(22.5)
    assert step_start[f"ctrl.{ctrl.CoolingTargetTemperatureInCelsius}"] == pytest.approx(20.0)
    assert step_start[f"hp.{hp.TemperatureOutputSH}"] == pytest.approx(21.0)
    assert step_start[f"hp.{hp.ThermalPowerDrawnForCooling}"] > 0.0
    assert step_start[f"hp.{hp.ElectricalInputPowerBrinePump}"] == pytest.approx(100.0)

    # Step 1: buffer at 22.0 °C (between cooling target 20.0 °C and heating target 22.5 °C) MUST keep cooling to 20.0 °C.
    step_mid = run_step(1, 22.0)
    assert step_mid[f"ctrl.{ctrl.State_SH}"] == HeatPumpSpaceHeatingMode.COOLING.value
    assert step_mid[f"hp.{hp.TemperatureOutputSH}"] == pytest.approx(20.0)
    assert step_mid[f"hp.{hp.ThermalPowerDrawnForCooling}"] == pytest.approx(
        0.333 * hydronics.Water.SPECIFIC_HEAT_J_PER_KG_K * 2.0
    )
    assert step_mid[f"hp.{hp.ElectricalInputPowerBrinePump}"] == pytest.approx(100.0)

    # Step 2: buffer at 20.0 °C (at the cooling target) ends cooling: 0 W cooling AND 0 W brine pump.
    step_done = run_step(2, 20.0)
    assert step_done[f"ctrl.{ctrl.State_SH}"] == HeatPumpSpaceHeatingMode.OFF.value
    assert step_done[f"hp.{hp.HeatPumpOnOffState}"] == 0
    assert step_done[f"hp.{hp.ThermalOutputPowerSH}"] == 0.0
    assert step_done[f"hp.{hp.ThermalPowerDrawnForCooling}"] == 0.0
    assert step_done[f"hp.{hp.ElectricalInputPowerBrinePump}"] == 0.0
    assert step_done[f"hp.{hp.MassFlowOutputSH}"] == 0.0

    # In every step, the brine pump never runs without cooling and the heat pump's energy balance closes.
    for step in (step_start, step_mid, step_done):
        if step[f"hp.{hp.ElectricalInputPowerBrinePump}"] > 0.0:
            assert step[f"hp.{hp.ThermalPowerDrawnForCooling}"] > 0.0
        assert step[f"hp.{hp.HeatToAmbientInWatt}"] == pytest.approx(
            step[f"hp.{hp.ThermalPowerDrawnForCooling}"] + step[f"hp.{hp.ElectricalInputPowerTotal}"],
            rel=1e-12,
        )
