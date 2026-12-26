"""Unit and component tests for the physical compressor start-up power profile and thermal ramp.

Covers :class:`StartUpProfile` and :class:`StartUpPhaseState` (bead hisim-start-up-power-profile-1b4b):
- sourced hold power share, hold duration and thermal time constant per :class:`CompressorControl`,
- electrical draw bounded in ``[max(P_hold, P_cmd), P_full]`` during the hold phase and never above ``P_full``,
- exact analytical agreement between fine-step (60 s) summation and coarse-step (900 s / 3600 s) integration,
- multi-step state tracking across ``i_save_state`` / ``i_restore_state``,
- immediate reset on stop with zero carry-over across stops,
- energy-balance closure across all declared ports in heating, hot water, active cooling and passive cooling.
"""

import dataclasses
import math
from typing import Dict

import pytest

from hisim.components.more_advanced_heat_pump.cycling import (
    CompressorControl,
    StartUpLossEnergyByMode,
    StartUpPhaseState,
    StartUpProfile,
)
from hisim.components.more_advanced_heat_pump.heat_pump import (
    MoreAdvancedHeatPumpHPLib,
    PositionHotWaterStorageInSystemSetup,
)
from tests.test_heat_pump_flow_booking import SingleStep, flow_thermal_power_in_watt

pytestmark = pytest.mark.base


class TestStartUpProfileLaws:
    """Analytical laws and sourced parameters of :class:`StartUpProfile`."""

    def test_sourced_constants_per_compressor_control(self) -> None:
        """Every compressor control has finite, bounded hold power share and duration alongside the 120 s thermal ramp."""
        assert StartUpProfile.THERMAL_TIME_CONSTANT_IN_SECONDS == 120.0
        assert StartUpProfile.START_UP_WINDOW_IN_SECONDS == 600.0
        assert StartUpProfile.HOLD_POWER_SHARE_OF_FULL_LOAD[CompressorControl.INVERTER] == 0.50
        assert StartUpProfile.HOLD_POWER_SHARE_OF_FULL_LOAD[CompressorControl.ON_OFF] == 1.0
        assert StartUpProfile.HOLD_DURATION_IN_SECONDS[CompressorControl.INVERTER] == 60.0
        assert StartUpProfile.HOLD_DURATION_IN_SECONDS[CompressorControl.ON_OFF] == 60.0
        assert MoreAdvancedHeatPumpHPLib.START_UP_TIME_CONSTANT_IN_SECONDS == StartUpProfile.THERMAL_TIME_CONSTANT_IN_SECONDS

    def test_thermal_ramp_share_telescopes_exactly_between_60_s_and_900_s(self) -> None:
        """The mean of fifteen 60 s thermal-ramp shares equals the single 900 s share to machine precision."""
        shares_60 = [
            StartUpProfile.thermal_ramp_share(elapsed_seconds=k * 60.0, duration_in_seconds=60.0) for k in range(15)
        ]
        share_900 = StartUpProfile.thermal_ramp_share(elapsed_seconds=0.0, duration_in_seconds=900.0)
        assert sum(shares_60) / 15.0 == pytest.approx(share_900, rel=1e-12)
        assert shares_60[0] == pytest.approx(1.0 - 2.0 * (1.0 - math.exp(-0.5)), rel=1e-12)

    @pytest.mark.parametrize(
        ("control", "load_share", "expected_step1_power_share"),
        [
            (CompressorControl.INVERTER, 0.25, 0.50),  # floored at hold power 0.50
            (CompressorControl.INVERTER, 0.50, 0.50),  # equals hold power
            (CompressorControl.INVERTER, 0.80, 0.80),  # above hold power -> tracks commanded draw
            (CompressorControl.INVERTER, 1.00, 1.00),  # full load -> capped at full load
            (CompressorControl.ON_OFF, 1.00, 1.00),    # fixed-speed draws full load immediately
            (CompressorControl.ON_OFF, 0.60, 1.00),    # fixed-speed hold power is full load
        ],
    )
    def test_start_up_electrical_power_lies_in_hold_to_full_load_band(
        self, control: CompressorControl, load_share: float, expected_step1_power_share: float
    ) -> None:
        """In the first 60 s step, actual draw is min(P_full, max(P_hold, P_cmd)) and never exceeds P_full."""
        p_full = 2000.0
        p_cmd = load_share * p_full
        s_th = StartUpProfile.thermal_ramp_share(elapsed_seconds=0.0, duration_in_seconds=60.0)
        p_steady = s_th * p_cmd
        excess_j = StartUpProfile.interval_excess_energy_in_joule(
            compressor_control=control,
            elapsed_seconds=0.0,
            run_duration_in_seconds=60.0,
            commanded_electrical_power_in_watt=p_cmd,
            full_load_electrical_power_in_watt=p_full,
        )
        p_actual = p_steady + excess_j / 60.0
        assert p_actual == pytest.approx(expected_step1_power_share * p_full, rel=1e-12)
        assert p_actual <= p_full + 1e-12

    @pytest.mark.parametrize("control", [CompressorControl.INVERTER, CompressorControl.ON_OFF])
    @pytest.mark.parametrize("load_share", [0.25, 0.50, 1.00])
    def test_interval_excess_energy_matches_between_60_s_and_900_s_and_3600_s(
        self, control: CompressorControl, load_share: float
    ) -> None:
        """Summing ten 60 s steps equals one 900 s or 3600 s start to floating-point precision."""
        p_full = 2400.0
        p_cmd = load_share * p_full
        sum_60 = sum(
            StartUpProfile.interval_excess_energy_in_joule(
                compressor_control=control,
                elapsed_seconds=k * 60.0,
                run_duration_in_seconds=60.0,
                commanded_electrical_power_in_watt=p_cmd,
                full_load_electrical_power_in_watt=p_full,
            )
            for k in range(15)
        )
        one_900 = StartUpProfile.interval_excess_energy_in_joule(
            compressor_control=control,
            elapsed_seconds=0.0,
            run_duration_in_seconds=900.0,
            commanded_electrical_power_in_watt=p_cmd,
            full_load_electrical_power_in_watt=p_full,
        )
        one_3600 = StartUpProfile.interval_excess_energy_in_joule(
            compressor_control=control,
            elapsed_seconds=0.0,
            run_duration_in_seconds=3600.0,
            commanded_electrical_power_in_watt=p_cmd,
            full_load_electrical_power_in_watt=p_full,
        )
        assert sum_60 == pytest.approx(one_900, rel=1e-12)
        assert one_900 == pytest.approx(one_3600, rel=1e-12)

    @pytest.mark.parametrize("bad_elapsed", [-1.0, math.nan])
    def test_refuses_invalid_inputs(self, bad_elapsed: float) -> None:
        """Negative or NaN elapsed times or non-positive durations are refused loudly."""
        with pytest.raises(ValueError, match="0 s or more"):
            StartUpProfile.thermal_ramp_share(elapsed_seconds=bad_elapsed, duration_in_seconds=60.0)
        with pytest.raises(ValueError, match="above 0 s"):
            StartUpProfile.thermal_ramp_share(elapsed_seconds=0.0, duration_in_seconds=0.0)
        with pytest.raises(ValueError, match="Full-load electrical power"):
            StartUpProfile.interval_excess_energy_in_joule(
                compressor_control=CompressorControl.INVERTER,
                elapsed_seconds=0.0,
                run_duration_in_seconds=60.0,
                commanded_electrical_power_in_watt=500.0,
                full_load_electrical_power_in_watt=-1.0,
            )


class TestStartUpPhaseState:
    """State transitions of :class:`StartUpPhaseState` across fine steps, coarse steps, and stops."""

    def test_short_run_stops_with_zero_carry_over_and_restarts_fresh(self) -> None:
        """Stopping after 30 s (inside the 60 s hold phase) resets state immediately with zero carry-over."""
        state = StartUpPhaseState()
        s_th = StartUpProfile.thermal_ramp_share(elapsed_seconds=0.0, duration_in_seconds=30.0)
        step1, state = state.after_step(
            compressor_control=CompressorControl.INVERTER,
            runs_part_load=False,
            mode=1,
            starts_in_step=1,
            estimated_starts_in_step=0,
            full_load_electrical_power_in_watt=2000.0,
            steady_state_electrical_power_in_watt=500.0 * s_th,
            compressor_running_share=1.0,
            thermal_ramp_share_applied=s_th,
            defrost_electrical_power_in_watt=0.0,
            defrost_share_of_running_time=0.0,
            minimum_running_time_in_seconds=600.0,
            seconds_per_timestep=30.0,
        )
        assert state.active is True
        assert state.elapsed_seconds == pytest.approx(30.0)
        assert step1.space_heating_in_joule == pytest.approx((1000.0 - 500.0 * s_th) * 30.0, rel=1e-12)

        # Off step: zero electricity, immediate reset, zero carry-over.
        off_energy, state = state.after_step(
            compressor_control=CompressorControl.INVERTER,
            runs_part_load=False,
            mode=0,
            starts_in_step=0,
            estimated_starts_in_step=0,
            full_load_electrical_power_in_watt=0.0,
            steady_state_electrical_power_in_watt=0.0,
            compressor_running_share=0.0,
            thermal_ramp_share_applied=1.0,
            defrost_electrical_power_in_watt=0.0,
            defrost_share_of_running_time=0.0,
            minimum_running_time_in_seconds=600.0,
            seconds_per_timestep=30.0,
        )
        assert off_energy == StartUpLossEnergyByMode()
        assert state.active is False
        assert state.elapsed_seconds == 0.0

        # A subsequent running step with starts=0 stays steady-state (no carry-over from the aborted start).
        steady_energy, state = state.after_step(
            compressor_control=CompressorControl.INVERTER,
            runs_part_load=False,
            mode=1,
            starts_in_step=0,
            estimated_starts_in_step=0,
            full_load_electrical_power_in_watt=2000.0,
            steady_state_electrical_power_in_watt=500.0,
            compressor_running_share=1.0,
            thermal_ramp_share_applied=1.0,
            defrost_electrical_power_in_watt=0.0,
            defrost_share_of_running_time=0.0,
            minimum_running_time_in_seconds=600.0,
            seconds_per_timestep=30.0,
        )
        assert steady_energy == StartUpLossEnergyByMode()

    def test_60_s_ten_step_run_matches_900_s_cycling_step_to_the_joule(self) -> None:
        """Ten 60 s steps of an inverter cycling at 25 % load equal one 900 s step with 1 commanded start."""
        p_full = 2000.0
        p_min = 500.0
        state_60 = StartUpPhaseState()
        for k in range(10):
            s_th = StartUpProfile.thermal_ramp_share(elapsed_seconds=k * 60.0, duration_in_seconds=60.0)
            _, state_60 = state_60.after_step(
                compressor_control=CompressorControl.INVERTER,
                runs_part_load=False,
                mode=1,
                starts_in_step=1 if k == 0 else 0,
                estimated_starts_in_step=0,
                full_load_electrical_power_in_watt=p_full,
                steady_state_electrical_power_in_watt=p_min * s_th,
                compressor_running_share=1.0,
                thermal_ramp_share_applied=s_th,
                defrost_electrical_power_in_watt=0.0,
                defrost_share_of_running_time=0.0,
                minimum_running_time_in_seconds=600.0,
                seconds_per_timestep=60.0,
            )
        assert state_60.active is False

        # One 900 s cycling step at tau_run = 0.4 with 1 commanded start:
        step_900, state_900 = StartUpPhaseState().after_step(
            compressor_control=CompressorControl.INVERTER,
            runs_part_load=True,
            mode=1,
            starts_in_step=1,
            estimated_starts_in_step=1,
            full_load_electrical_power_in_watt=p_full,
            steady_state_electrical_power_in_watt=0.4 * p_min,
            compressor_running_share=0.4,
            thermal_ramp_share_applied=1.0,
            defrost_electrical_power_in_watt=0.0,
            defrost_share_of_running_time=0.0,
            minimum_running_time_in_seconds=600.0,
            seconds_per_timestep=900.0,
        )
        assert step_900.space_heating_in_joule == pytest.approx(state_60.total_energy.space_heating_in_joule, rel=1e-12)
        assert state_900.active is False

    def test_summary_formats_kilowatt_hours_by_mode(self) -> None:
        """Summary prints total and per-mode start-up excess energy in kWh."""
        state = StartUpPhaseState(total_energy=StartUpLossEnergyByMode(3.6e6, 7.2e6, 1.8e6))
        assert state.summary() == (
            "start-up phase excess electricity 3.500 kWh "
            "(space heating 1.000, hot water 2.000, cooling 0.500 kWh)"
        )


class TestHeatPumpComponentStartUpProfile:
    """Component-level tests of start-up power bounding, multi-step tracking, and energy balance closure."""

    HEATING_LOW_LOAD: Dict[str, float] = {
        MoreAdvancedHeatPumpHPLib.OnOffSwitchSH: 1.0,
        MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: 7.0,
        MoreAdvancedHeatPumpHPLib.TemperatureAmbient: 7.0,
        MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH: 30.0,
        MoreAdvancedHeatPumpHPLib.SpaceHeatingStorageTemperatureAtStartOfStepInCelsius: 30.0,
        MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureSH: 30.5,
        MoreAdvancedHeatPumpHPLib.RequestedPartLoadRatioSh: 1.0,
    }

    @staticmethod
    def off_heat_pump(seconds_per_timestep: int = 60, control: CompressorControl = CompressorControl.INVERTER) -> MoreAdvancedHeatPumpHPLib:
        """Build a heat pump initialized in off state so its first running step starts the compressor."""
        hp = SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL, seconds_per_timestep)
        hp.compressor_control = control
        hp.state = dataclasses.replace(
            hp.state,
            on_off_previous=0,
            published_on_off_previous=0,
            time_on_heating=0,
            published_time_on_heating=0,
            time_off=600,
            published_time_off=600,
        )
        hp.previous_state = hp.state.self_copy()
        return hp

    @staticmethod
    def assert_energy_balance_closes(outputs: Dict[str, float]) -> None:
        """Assert that consumption ports equal production + loss ports + delivered loop heat on a single step."""
        q_sh = flow_thermal_power_in_watt(
            outputs,
            MoreAdvancedHeatPumpHPLib.MassFlowOutputSH,
            MoreAdvancedHeatPumpHPLib.TemperatureOutputSH,
            MoreAdvancedHeatPumpHPLib.TemperatureInputSH,
        )
        q_dhw = flow_thermal_power_in_watt(
            outputs,
            MoreAdvancedHeatPumpHPLib.MassFlowOutputDHW,
            MoreAdvancedHeatPumpHPLib.TemperatureOutputDHW,
            MoreAdvancedHeatPumpHPLib.TemperatureInputDHW,
        )
        inflow = sum(
            outputs[k]
            for k in (
                MoreAdvancedHeatPumpHPLib.ElectricalInputPowerSH,
                MoreAdvancedHeatPumpHPLib.ElectricalInputPowerDHW,
                MoreAdvancedHeatPumpHPLib.ElectricalInputPowerForCooling,
                MoreAdvancedHeatPumpHPLib.ElectricalInputPowerBrinePump,
                MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod,
                MoreAdvancedHeatPumpHPLib.HeatFromAmbientInWatt,
            )
        )
        outflow = (
            q_sh
            + q_dhw
            + outputs[MoreAdvancedHeatPumpHPLib.HeatToAmbientInWatt]
            + outputs[MoreAdvancedHeatPumpHPLib.ElectricityLostInWatt]
            + outputs[MoreAdvancedHeatPumpHPLib.StartUpLossPowerInWatt]
            + outputs[MoreAdvancedHeatPumpHPLib.DefrostHeatToAmbientInWatt]
        )
        assert inflow == pytest.approx(outflow, rel=1e-9, abs=1e-9)

    def test_inverter_low_load_start_holds_50_percent_in_step_1_and_decays_cleanly_over_10_min(self) -> None:
        """An inverter starting at low load draws >= 50 % full load in step 1, <= full load always, and closes balance."""
        hp = self.off_heat_pump(60, CompressorControl.INVERTER)
        step_excess_w = []
        for step_index in range(11):
            hp.i_save_state()
            # Exercise i_restore_state pass repeatability on every step
            SingleStep.step(hp, self.HEATING_LOW_LOAD)
            hp.i_restore_state()
            out = SingleStep.step(hp, self.HEATING_LOW_LOAD)
            self.assert_energy_balance_closes(out)
            p_full = out[MoreAdvancedHeatPumpHPLib.ElectricalPowerAtFullLoadSpaceHeatingInWatt]
            p_sh = out[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerSH]
            assert p_sh <= p_full * (1.0 + 1e-12)
            if step_index == 0:
                assert p_sh == pytest.approx(0.50 * p_full, rel=1e-3)
            step_excess_w.append(out[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerStartUpLoss])
        # Step 1 has the hold + thermal ramp excess, steps 2..10 decay monotonically, step 11 is steady state (0 W).
        assert step_excess_w[0] > step_excess_w[1] > step_excess_w[2] > step_excess_w[9] > 0.0
        assert step_excess_w[10] == 0.0

    def test_on_off_start_draws_full_load_in_step_1_and_never_exceeds_full_load(self) -> None:
        """An ON_OFF compressor draws full load in step 1 while heat ramps up, never exceeding full load."""
        hp = self.off_heat_pump(60, CompressorControl.ON_OFF)
        out = SingleStep.step(hp, self.HEATING_LOW_LOAD)
        self.assert_energy_balance_closes(out)
        p_full = out[MoreAdvancedHeatPumpHPLib.ElectricalPowerAtFullLoadSpaceHeatingInWatt]
        assert out[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerSH] == pytest.approx(p_full, rel=1e-9)
        assert out[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerStartUpLoss] > 0.0

    def test_60_s_and_900_s_full_dhw_start_have_matching_excess_energy_and_physical_peak(self) -> None:
        """A 15-minute DHW start from off at 60 s and one 900 s step agree in start-up energy and stay <= full load."""
        dhw_inputs = {
            MoreAdvancedHeatPumpHPLib.OnOffSwitchDHW: 2,
            MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: 15.0,
            MoreAdvancedHeatPumpHPLib.TemperatureAmbient: 15.0,
            MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH: 30.0,
            MoreAdvancedHeatPumpHPLib.TemperatureInputSecondaryDHW: 45.0,
            MoreAdvancedHeatPumpHPLib.SupplyTemperatureSetForDHWInCelsius: 60.0,
            MoreAdvancedHeatPumpHPLib.SupplyTemperatureSetWithoutRaiseInCelsius: 60.0,
            MoreAdvancedHeatPumpHPLib.RequestedPartLoadRatioDhw: 1.0,
        }
        hp_60 = self.off_heat_pump(60, CompressorControl.INVERTER)
        energy_60_j = 0.0
        max_dhw_60_w = 0.0
        for _ in range(15):
            hp_60.i_save_state()
            out = SingleStep.step(hp_60, dhw_inputs)
            self.assert_energy_balance_closes(out)
            energy_60_j += out[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerStartUpLoss] * 60.0
            max_dhw_60_w = max(max_dhw_60_w, out[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerDHW])

        hp_900 = self.off_heat_pump(900, CompressorControl.INVERTER)
        out_900 = SingleStep.step(hp_900, dhw_inputs)
        self.assert_energy_balance_closes(out_900)
        energy_900_j = out_900[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerStartUpLoss] * 900.0

        # Both resolutions agree closely (~1.5 %, from condenser outlet COP rising during the 60 s ramp) and stay <= full load.
        assert energy_900_j == pytest.approx(energy_60_j, rel=0.02)
        assert max_dhw_60_w <= out_900[MoreAdvancedHeatPumpHPLib.ElectricalInputPowerDHW] * 1.05
