"""Passive brine cooling and the space-heating controller together cool a buffer down to the controller's target."""

from typing import Dict, List

import pytest

from hisim import component as cp, loadtypes as lt
from hisim.components.more_advanced_heat_pump.controller_space_heating import (
    HeatPumpSpaceHeatingMode,
    MoreAdvancedHeatPumpHPLibControllerSpaceHeating,
    MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig,
)
from hisim.config import ComponentID, SizingContext
from hisim.loadtypes import HeatDistributionSystemType
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft
from tests.test_heat_pump_cooling_into_buffer import Expected, passive_cooling_heat_pump

pytestmark = pytest.mark.base


def test_passive_cooling_brings_a_warm_buffer_to_the_cooling_target_and_ends_there() -> None:
    """A 400 kg buffer at 26 °C, which nothing else draws from, is cooled to 20 °C within an hour; then the pump rests.

    The controller's space-heating target is 22.5 °C at the same time. The buffer's temperature follows from the heat
    the machine takes out of it, so a machine that aims at the switch-off temperature itself never gets there.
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
        ctrl.CondensationFloorTemperatureInCelsius: Expected.FLOOR_IN_CELSIUS,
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

    buffer_in_celsius = 26.0
    for timestep in range(120):
        step = run_step(timestep, buffer_in_celsius)
        cooling_in_watt = step[f"hp.{hp.ThermalPowerDrawnForCooling}"]
        if timestep < 30:
            assert cooling_in_watt > 0.0
        if step[f"hp.{hp.ElectricalInputPowerBrinePump}"] > 0.0:
            assert cooling_in_watt > 1000.0, f"the brine pump runs in minute {timestep} without cooling"
        buffer_in_celsius -= cooling_in_watt * 60.0 / (400.0 * 4180.0)
        if timestep >= 60:
            assert step[f"ctrl.{ctrl.State_SH}"] == HeatPumpSpaceHeatingMode.OFF.value
            assert step[f"hp.{hp.ElectricalInputPowerBrinePump}"] == 0.0
            assert step[f"hp.{hp.MassFlowOutputSH}"] == 0.0
    assert 19.0 < buffer_in_celsius <= 20.0
