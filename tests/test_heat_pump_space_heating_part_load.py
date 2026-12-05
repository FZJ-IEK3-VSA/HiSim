"""The heat pump's space-heating charge of a start-of-step buffer runs a fraction of a coarse step.

The space-heating controller sets the fraction by :meth:`hisim.part_load.StartOfStepPartLoadRule.raising_signal_and_ratio`
for a generator at full power (signal and minimal signal 1), from the buffer's end temperature and its end temperature
without the heat pump; the heat pump runs that fraction at full load and reports it back. The tests check the heat
pump's scaling of one step, the ratio it reports in each mode, that a step at ratio 0 is published and counted as off
while its minimum times still see it heating, and the controller's ratio and target in a free pass, a forced pass,
without a buffer and while it does not heat.
"""

from typing import ClassVar, Dict, List

import numpy as np
import pytest

from hisim import component as cp
from hisim import loadtypes as lt
from hisim.components.heat_distribution_system import HeatDistributionSystemType
from hisim.components.more_advanced_heat_pump.controller_space_heating import (
    HeatPumpSpaceHeatingMode,
    MoreAdvancedHeatPumpHPLibControllerSpaceHeating,
    MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig,
)
from hisim.components.more_advanced_heat_pump.heat_pump import (
    MoreAdvancedHeatPumpHPLib,
    PositionHotWaterStorageInSystemSetup,
)
from hisim.components.more_advanced_heat_pump.backup_rod import BackupHeatingRod
from hisim.components.more_advanced_heat_pump.hplib_operation import (
    HeatPumpOperation,
    HeatPumpStepConditions,
)
from hisim.config import ComponentID, SizingContext
from hisim.part_load import StartOfStepPartLoadRule
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft
from tests.test_heat_pump_flow_booking import SingleStep

pytestmark = pytest.mark.base


def space_heating_at(part_load_ratio: float) -> HeatPumpOperation:
    """A space-heating step of 0.4 kg/s from 30 to 35 °C at a COP of 4, a 100 W brine pump, at a part-load ratio.

    The compressor's capacity (9 kW) and maximal outlet (60 °C) leave the backup rod nothing to do.

    Args:
        part_load_ratio: The fraction of the step the request asks for at full load.

    Returns:
        The step.
    """
    heating = BackupHeatingRod(rated_electrical_power_in_watt=9000.0).heating(
        part_load_ratio=part_load_ratio,
        mass_flow_in_kg_per_second=0.4,
        return_temperature_in_celsius=30.0,
        required_outlet_temperature_in_celsius=35.0,
        compressor_thermal_capacity_in_watt=9000.0,
        compressor_maximal_outlet_temperature_in_celsius=60.0,
        compressor_cop=4.0,
    )
    conditions = HeatPumpStepConditions(
        source_temperature_in_celsius=2.0,
        ambient_temperature_in_celsius=2.0,
        space_heating_return_temperature_in_celsius=30.0,
        hot_water_return_temperature_in_celsius=45.0,
        space_heating_set_temperature_in_celsius=35.0,
        hot_water_supply_set_temperature_in_celsius=None,
    )
    return HeatPumpOperation.space_heating(conditions, heating=heating, electrical_power_brine_pump_in_watt=100.0, eer=0.0)


def test_a_part_loaded_step_carries_the_averaged_flow_at_the_full_load_outlet() -> None:
    """At a ratio of 0.25: 0.1 kg/s at 35 °C, 2090 W of heat, 522.5 W of electricity and 25 W for the brine pump."""
    step = space_heating_at(0.25)
    assert step.mass_flow_space_heating_in_kg_per_second == pytest.approx(0.1)
    assert step.outlet_temperature_space_heating_in_celsius == 35.0
    assert step.thermal_power_space_heating_in_watt == pytest.approx(2090.0)
    assert step.electrical_power_space_heating_in_watt == pytest.approx(522.5)
    assert step.electrical_power_brine_pump_in_watt == pytest.approx(25.0)
    assert step.electrical_power_heating_rod_in_watt == 0.0


def test_a_whole_step_runs_the_full_flow_and_a_ratio_of_zero_books_nothing() -> None:
    """Ratio 1: 0.4 kg/s at 35 °C, 8360 W at a COP of 4; ratio 0: no flow, heat or electricity, outlet = return, COP 0."""
    whole = space_heating_at(1.0)
    assert whole.mass_flow_space_heating_in_kg_per_second == 0.4
    assert whole.thermal_power_space_heating_in_watt == pytest.approx(8360.0)
    assert whole.cop == pytest.approx(4.0)
    assert whole.electrical_power_brine_pump_in_watt == pytest.approx(100.0)
    nothing = space_heating_at(0.0)
    assert nothing.mass_flow_space_heating_in_kg_per_second == 0.0
    assert nothing.thermal_power_space_heating_in_watt == 0.0
    assert nothing.total_electrical_power_in_watt == 0.0
    assert nothing.outlet_temperature_space_heating_in_celsius == 30.0
    assert nothing.cop == 0.0


class HeatPumpStep:

    """One step of the parallel-buffer heat pump of :class:`tests.test_heat_pump_flow_booking.SingleStep`."""

    #: The inputs of a space-heating step: 2 °C outside, the buffer's return at 30.04 °C.
    SPACE_HEATING: ClassVar[Dict[str, float]] = {
        MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: 2.0,
        MoreAdvancedHeatPumpHPLib.TemperatureAmbient: 2.0,
        MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH: 30.04,
        MoreAdvancedHeatPumpHPLib.TemperatureInputSecondaryDHW: 45.03,
        MoreAdvancedHeatPumpHPLib.OnOffSwitchSH: 1,
    }

    @staticmethod
    def outputs(**values: float) -> Dict[str, float]:
        """Every output of one step with the space-heating inputs, overridden by field name."""
        return SingleStep.step(
            SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL),
            {**HeatPumpStep.SPACE_HEATING, **values},
        )


def test_the_heat_pump_runs_the_commanded_ratio_of_a_space_heating_step_and_reports_it() -> None:
    """At a commanded ratio of 0.5 the flow and the heat are half the whole step's, and the actual ratio is 0.5."""
    whole = HeatPumpStep.outputs(RequestedPartLoadRatioSh=1.0)
    half = HeatPumpStep.outputs(RequestedPartLoadRatioSh=0.5)
    assert whole[MoreAdvancedHeatPumpHPLib.ActualPartLoadRatioSh] == 1.0
    assert half[MoreAdvancedHeatPumpHPLib.ActualPartLoadRatioSh] == 0.5
    assert half[MoreAdvancedHeatPumpHPLib.MassFlowOutputSH] == pytest.approx(
        0.5 * whole[MoreAdvancedHeatPumpHPLib.MassFlowOutputSH]
    )
    assert half[MoreAdvancedHeatPumpHPLib.TemperatureOutputSH] == whole[MoreAdvancedHeatPumpHPLib.TemperatureOutputSH]
    assert half[MoreAdvancedHeatPumpHPLib.ThermalOutputPowerSH] == pytest.approx(
        0.5 * whole[MoreAdvancedHeatPumpHPLib.ThermalOutputPowerSH]
    )


def test_a_ratio_of_zero_is_published_off_and_does_not_start_the_minimum_idle_time() -> None:
    """At 900 s a ratio-0 space-heating step is published off, but does not lock the machine off nor count a start.

    The heat pump cycles with a minimum running and idle time of 3600 s each and has heated for 600 s. The controller
    stays in heating and commands 0. Published: on/off state 0, ``TimeOff`` 900 s, ``TimeOnHeating`` 0, and the
    space-heating circuit idles at its return with a COP of 0. Control: the heat pump is still heating, so the 900 s
    off do not count towards a minimum idle time it would have to wait out. The next step commands 0.5 and the charge
    runs: half the step, heat delivered, published on again with ``TimeOnHeating`` 900 s. The resumed charge is no start
    of its own: above the threshold the controller estimates the starts of the cycles inside such steps, and the next
    step's two commanded starts are what the start counter and the space-heating switch counter add, which the starts
    KPI then reads. Had the ratio-0 step started the minimum idle time, the charge would have been held off for another
    2700 s and delivered nothing.
    """
    heat_pump = SingleStep.heat_pump(
        PositionHotWaterStorageInSystemSetup.PARALLEL, seconds_per_timestep=900, cycling_mode=True
    )
    idle = SingleStep.step(heat_pump, {**HeatPumpStep.SPACE_HEATING, "RequestedPartLoadRatioSh": 0.0})
    assert idle[MoreAdvancedHeatPumpHPLib.HeatPumpOnOffState] == 0
    assert idle[MoreAdvancedHeatPumpHPLib.TimeOff] == 900
    assert idle[MoreAdvancedHeatPumpHPLib.TimeOnHeating] == 0
    assert idle[MoreAdvancedHeatPumpHPLib.ActualPartLoadRatioSh] == 0.0
    assert idle[MoreAdvancedHeatPumpHPLib.MassFlowOutputSH] == 0.0
    assert idle[MoreAdvancedHeatPumpHPLib.ThermalOutputPowerSH] == 0.0
    assert idle[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerTotal] == 0.0
    return_in_celsius = HeatPumpStep.SPACE_HEATING[MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH]
    assert idle[MoreAdvancedHeatPumpHPLib.TemperatureOutputSH] == return_in_celsius
    assert idle[MoreAdvancedHeatPumpHPLib.COP] == 0.0
    assert idle[MoreAdvancedHeatPumpHPLib.CounterOnOff] == 0

    charge = SingleStep.step(heat_pump, {**HeatPumpStep.SPACE_HEATING, "RequestedPartLoadRatioSh": 0.5})
    assert charge[MoreAdvancedHeatPumpHPLib.ActualPartLoadRatioSh] == 0.5
    assert charge[MoreAdvancedHeatPumpHPLib.ThermalOutputPowerSH] > 0.0
    assert charge[MoreAdvancedHeatPumpHPLib.HeatPumpOnOffState] == 1
    assert charge[MoreAdvancedHeatPumpHPLib.TimeOnHeating] == 900
    assert charge[MoreAdvancedHeatPumpHPLib.TimeOff] == 0
    assert charge[MoreAdvancedHeatPumpHPLib.CounterOnOff] == 0
    assert charge[MoreAdvancedHeatPumpHPLib.CounterSwitchToSH] == 0

    fraction = SingleStep.step(
        heat_pump, {**HeatPumpStep.SPACE_HEATING, "RequestedPartLoadRatioSh": 0.3, "CompressorStartsInStep": 2}
    )
    assert fraction[MoreAdvancedHeatPumpHPLib.HeatPumpOnOffState] == 1
    assert fraction[MoreAdvancedHeatPumpHPLib.TimeOnHeating] == 1800
    assert fraction[MoreAdvancedHeatPumpHPLib.CounterOnOff] == 2
    assert fraction[MoreAdvancedHeatPumpHPLib.CounterSwitchToSH] == 2

    counter = np.array([step[MoreAdvancedHeatPumpHPLib.CounterOnOff] for step in (idle, charge, fraction)], dtype=float)
    assert heat_pump.heat_pump_starts(counter) == 2


def test_a_hot_water_step_runs_whole_and_reports_no_space_heating_ratio() -> None:
    """In a hot-water step the space-heating ratio does nothing: the hot-water charge runs whole, the actual ratio is 0."""
    whole = HeatPumpStep.outputs(OnOffSwitchDHW=2, RequestedPartLoadRatioSh=1.0)
    commanded = HeatPumpStep.outputs(OnOffSwitchDHW=2, RequestedPartLoadRatioSh=0.3)
    assert commanded[MoreAdvancedHeatPumpHPLib.ActualPartLoadRatioSh] == 0.0
    assert commanded[MoreAdvancedHeatPumpHPLib.MassFlowOutputDHW] == whole[MoreAdvancedHeatPumpHPLib.MassFlowOutputDHW]


class ControllerStep:

    """One pass of the space-heating controller of a floor-heated house at 900 s, its inputs fake outputs."""

    #: The input of the buffer's end temperature without the heat pump, by its field name.
    WITHOUT_HEAT_PUMP: ClassVar[str] = "WaterTemperatureAtEndOfStepWithoutHeatPumpFromWaterStorageInCelsius"

    #: The pass's inputs: a buffer starting at 34 °C below a 35 °C supply temperature in the heating season, which
    #: a whole step of the heat pump would end at 38 °C and which would end at 30 °C without it.
    VALUES: ClassVar[Dict[str, float]] = {
        MoreAdvancedHeatPumpHPLibControllerSpaceHeating.WaterTemperatureInput: 34.0,
        MoreAdvancedHeatPumpHPLibControllerSpaceHeating.SpaceHeatingSupplyTemperatureSetInCelsius: 35.0,
        MoreAdvancedHeatPumpHPLibControllerSpaceHeating.HeatingSeason: 1.0,
        MoreAdvancedHeatPumpHPLibControllerSpaceHeating.DailyAverageOutsideTemperature: 0.0,
        MoreAdvancedHeatPumpHPLibControllerSpaceHeating.WaterTemperatureAtEndOfStepFromWaterStorageInCelsius: 38.0,
        WITHOUT_HEAT_PUMP: 30.0,
        MoreAdvancedHeatPumpHPLibControllerSpaceHeating.ActualPartLoadRatioSh: 1.0,
    }

    @staticmethod
    def outputs(
        *,
        state: str = "heating",
        force_convergence: bool = False,
        wired: bool = True,
        buffer_charge_offset_in_kelvin: float = 0.0,
        **values: float,
    ) -> Dict[str, float]:
        """Every output of one pass, the controller starting in ``state``; ``wired=False`` leaves the buffer out.

        ``buffer_charge_offset_in_kelvin`` sets the configuration's charge offset above the heating curve.
        """
        config = MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig.preset_standard("SH").resolve(
            SizingContext(
                set_heating_temperature_in_celsius=21.0,
                heat_distribution_system_type=HeatDistributionSystemType.FLOORHEATING,
            )
        )
        config.buffer_charge_offset_above_heating_curve_in_kelvin = buffer_charge_offset_in_kelvin
        controller = MoreAdvancedHeatPumpHPLibControllerSpaceHeating(
            config=config, my_simulation_parameters=SimulationParameters.one_day_only(2021, 900)
        )
        controller.state_at_step_start = controller.state_at_step_start._replace(
            mode=HeatPumpSpaceHeatingMode[state.upper()]
        )
        unwired = {
            MoreAdvancedHeatPumpHPLibControllerSpaceHeating.WaterTemperatureAtEndOfStepFromWaterStorageInCelsius,
            ControllerStep.WITHOUT_HEAT_PUMP,
        }
        fakes: List[cp.ComponentOutput] = []
        for component_input in controller.inputs:
            if not wired and component_input.field_name in unwired:
                continue
            fake = cp.ComponentOutput(
                "Fake", component_input.field_name, lt.LoadTypes.ANY, lt.Units.ANY, component_id=ComponentID("Fake")
            )
            component_input.source_output = fake
            fakes.append(fake)
        fft.add_global_index_of_components([*fakes, controller])
        stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([*fakes, controller]))
        for fake in fakes:
            stsv.values[fake.global_index] = {**ControllerStep.VALUES, **values}.get(fake.field_name, 0.0)
        controller.i_simulate(timestep=0, stsv=stsv, force_convergence=force_convergence)
        return {output.field_name: stsv.values[output.global_index] for output in controller.outputs}


def test_the_controller_sets_the_ratio_that_ends_the_buffer_half_the_upper_offset_above_the_supply() -> None:
    """Heating, the ratio is the raising rule's for 38 °C with and 30 °C without the heat pump, the target 37.5 °C.

    The target is the 35 °C supply temperature plus half the default 5 K upper offset of the band (hisim-hydronics-fxix.27).
    """
    outputs = ControllerStep.outputs()
    assert outputs[MoreAdvancedHeatPumpHPLibControllerSpaceHeating.State_SH] == 1
    assert outputs[MoreAdvancedHeatPumpHPLibControllerSpaceHeating.TargetTemperatureShInCelsius] == 37.5
    _, expected = StartOfStepPartLoadRule.raising_signal_and_ratio(
        actual_signal=1.0,
        actual_ratio=1.0,
        end_temperature_in_celsius=38.0,
        end_temperature_without_circuit_in_celsius=30.0,
        target_temperature_in_celsius=37.5,
        minimal_signal=1.0,
    )
    assert 0.0 < expected < 1.0
    assert outputs[MoreAdvancedHeatPumpHPLibControllerSpaceHeating.RequestedPartLoadRatioSh] == pytest.approx(expected)


def test_the_energy_manager_s_raise_lifts_the_target() -> None:
    """A 5 K raise of the buffer by the energy manager makes the target 42.5 °C."""
    outputs = ControllerStep.outputs(SimpleHotWaterStorageTemperatureModifier=5.0)
    assert outputs[MoreAdvancedHeatPumpHPLibControllerSpaceHeating.TargetTemperatureShInCelsius] == 42.5


def test_the_target_follows_the_configured_upper_offset() -> None:
    """The target lies half the band's upper offset above the supply: 36.5 °C at a 3 K offset, 35 °C at none."""
    target = MoreAdvancedHeatPumpHPLibControllerSpaceHeating.space_heating_target_temperature_in_celsius
    assert target(
        supply_temperature_set_in_celsius=35.0,
        buffer_charge_offset_above_heating_curve_in_kelvin=0.0,
        storage_temperature_modifier_in_kelvin=0.0,
        upper_temperature_offset_in_kelvin=3.0,
    ) == 36.5
    assert target(
        supply_temperature_set_in_celsius=35.0,
        buffer_charge_offset_above_heating_curve_in_kelvin=0.0,
        storage_temperature_modifier_in_kelvin=0.0,
        upper_temperature_offset_in_kelvin=0.0,
    ) == 35.0


def test_the_target_adds_the_buffer_charge_offset_to_the_raise_and_the_band() -> None:
    """35 °C supply, 5 K charge offset, 2 K raise and 5 K upper offset: 35 + 5 + 2 + 2.5 = 44.5 °C."""
    target = MoreAdvancedHeatPumpHPLibControllerSpaceHeating.space_heating_target_temperature_in_celsius
    assert target(
        supply_temperature_set_in_celsius=35.0,
        buffer_charge_offset_above_heating_curve_in_kelvin=5.0,
        storage_temperature_modifier_in_kelvin=2.0,
        upper_temperature_offset_in_kelvin=5.0,
    ) == 44.5


def test_the_controller_aims_the_buffer_at_the_curve_plus_its_charge_offset() -> None:
    """A 5 K charge offset makes the 35 °C curve's target 42.5 °C, and the ratio the raising rule's for that target.

    The buffer starts at 34 °C, below the 35 °C switch-on point of the band around 40 °C, so the controller heats.
    """
    outputs = ControllerStep.outputs(buffer_charge_offset_in_kelvin=5.0, WaterTemperatureAtEndOfStepFromWaterStorageInCelsius=46.0)
    assert outputs[MoreAdvancedHeatPumpHPLibControllerSpaceHeating.State_SH] == 1
    assert outputs[MoreAdvancedHeatPumpHPLibControllerSpaceHeating.TargetTemperatureShInCelsius] == 42.5
    _, expected = StartOfStepPartLoadRule.raising_signal_and_ratio(
        actual_signal=1.0,
        actual_ratio=1.0,
        end_temperature_in_celsius=46.0,
        end_temperature_without_circuit_in_celsius=30.0,
        target_temperature_in_celsius=42.5,
        minimal_signal=1.0,
    )
    assert 0.0 < expected < 1.0
    assert outputs[MoreAdvancedHeatPumpHPLibControllerSpaceHeating.RequestedPartLoadRatioSh] == pytest.approx(expected)


def test_a_controller_off_starts_heating_below_the_band_around_the_curve_plus_its_offset() -> None:
    """At a 35 °C curve and a 5 K offset an idle controller starts below 35 °C: 34 °C starts it, 36 °C does not.

    Without the offset the band lies around 35 °C and 34 °C would leave it off (switch-on below 30 °C).
    """
    state_sh = MoreAdvancedHeatPumpHPLibControllerSpaceHeating.State_SH
    assert ControllerStep.outputs(state="off", buffer_charge_offset_in_kelvin=5.0, WaterTemperatureInput=34.0)[state_sh] == 1
    assert ControllerStep.outputs(state="off", buffer_charge_offset_in_kelvin=5.0, WaterTemperatureInput=36.0)[state_sh] == 0
    assert ControllerStep.outputs(state="off", WaterTemperatureInput=34.0)[state_sh] == 0


@pytest.mark.parametrize("offset_in_kelvin", [-1.0, float("nan"), float("inf")])
def test_a_negative_or_non_finite_buffer_charge_offset_is_refused(offset_in_kelvin: float) -> None:
    """A negative offset would charge the buffer below the curve; NaN and infinity are no offset at all."""
    with pytest.raises(ValueError, match="buffer_charge_offset_above_heating_curve_in_kelvin"):
        MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig(
            component_id=ComponentID(name="SH"), buffer_charge_offset_above_heating_curve_in_kelvin=offset_in_kelvin
        )


def test_a_buffer_at_its_target_that_its_draw_would_empty_is_charged() -> None:
    """A buffer at 38 °C, above the 37.5 °C target, that would end at 30 °C without the heat pump gets a charge."""
    outputs = ControllerStep.outputs(WaterTemperatureInput=38.0)
    assert outputs[MoreAdvancedHeatPumpHPLibControllerSpaceHeating.RequestedPartLoadRatioSh] > 0.0


def test_without_a_buffer_off_and_in_a_forced_pass_the_ratio_follows_its_other_rules() -> None:
    """No buffer wired: the whole step. Off: nothing. A forced pass: the ratio the heat pump reports it ran."""
    ratio = MoreAdvancedHeatPumpHPLibControllerSpaceHeating.RequestedPartLoadRatioSh
    assert ControllerStep.outputs(wired=False)[ratio] == 1.0
    assert ControllerStep.outputs(state="off", WaterTemperatureInput=40.0)[ratio] == 0.0
    assert ControllerStep.outputs(force_convergence=True, ActualPartLoadRatioSh=0.4)[ratio] == 0.4
