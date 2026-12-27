"""Tests for shared part-load run-time and starts estimation (hisim-7o91).

Covers:
* :class:`hisim.part_load.PartLoadRunTimeEstimator` for devices with and without minimum run/idle times;
* :class:`hisim.components.generic_boiler.GenericBoiler` (gas, oil, hydrogen, pellet, and explicit burner min times)
  publishing ``OperatingTimeInSeconds``, ``NumberOfStarts``, and KPIs at 60 s, 900 s and 3600 s;
* :class:`hisim.components.solar_thermal_system.SolarThermalSystem` publishing ``OperatingTimeInSeconds``,
  ``NumberOfStarts``, and KPIs at 60 s, 900 s and 3600 s;
* :class:`hisim.components.more_advanced_heat_pump.heat_pump.MoreAdvancedHeatPumpHPLib` with cycling off
  (``minimum_running_time == 0`` and ``minimum_idle_time == 0``) at 900 s without division by zero;
* 60 s vs 900 s operating-hours and starts comparison on composed twins.
"""

from pathlib import Path
from typing import Callable, Dict, List, Tuple

import pandas as pd
import pytest
import yaml

from hisim import component as cp, loadtypes as lt
from hisim.calculation_scope import CalculationScope
from hisim.components.generic_boiler import GenericBoiler, GenericBoilerConfig
from hisim.components.more_advanced_heat_pump.controller_space_heating import (
    HeatPumpSpaceHeatingMode,
    MoreAdvancedHeatPumpHPLibControllerSpaceHeating,
    MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig,
)
from hisim.components.more_advanced_heat_pump.heat_pump import MoreAdvancedHeatPumpHPLib, PositionHotWaterStorageInSystemSetup
from hisim.components.solar_thermal_system import SolarThermalSystem, SolarThermalSystemConfig, SolarThermalSystemState
from hisim.config import ComponentID, SizingContext
from hisim.energy_system.executor import SimulationParametersReader, build_energy_system
from hisim.loadtypes import HeatDistributionSystemType, HeatingMode
from hisim.part_load import PartLoadRunTimeEstimator, StepRunTimeAndStarts
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft
from tests.part_load_rigs import AllInputsRig, Parameters, Rig
from tests.test_generic_boiler import BoilerStep
from tests.test_heat_pump_flow_booking import SingleStep

pytestmark = pytest.mark.base

ROOT = Path(__file__).resolve().parents[1]


class TestPartLoadRunTimeEstimator:
    """Unit tests for :class:`PartLoadRunTimeEstimator` with and without minimum run/idle times."""

    def test_zero_min_times_never_divide_by_zero_and_count_one_start_per_cycling_step(self) -> None:
        """With ``t_run_min == 0`` and ``t_idle_min == 0``, cycling steps emit 1 start and ``tau * dt`` seconds."""
        # Non-modulating pump (p_min = 1.0) at ratio 0.4 over 900 s: cycles with tau = 0.4 -> 360 s, 1.0 start.
        pump_step = PartLoadRunTimeEstimator.step_run_time_and_starts(
            part_load_ratio=0.4,
            seconds_per_timestep=900.0,
            runs_part_load=True,
            was_running=True,
            minimum_power_fraction=1.0,
            minimum_running_time_in_seconds=0.0,
            minimum_idle_time_in_seconds=0.0,
        )
        assert pump_step.run_time_in_seconds == pytest.approx(360.0)
        assert pump_step.starts_in_step == 1.0
        assert pump_step.is_running is True

        # Modulating burner (p_min = 0.2) at ratio 0.1 over 900 s: tau = 0.5 -> 450 s, 1.0 start.
        burner_cycling = PartLoadRunTimeEstimator.step_run_time_and_starts(
            part_load_ratio=0.1,
            seconds_per_timestep=900.0,
            runs_part_load=True,
            was_running=False,
            minimum_power_fraction=0.2,
            minimum_running_time_in_seconds=0.0,
            minimum_idle_time_in_seconds=0.0,
        )
        assert burner_cycling.run_time_in_seconds == pytest.approx(450.0)
        assert burner_cycling.starts_in_step == 1.0
        assert burner_cycling.is_running is True

    def test_continuous_modulation_tracks_exact_off_to_on_transitions(self) -> None:
        """Above ``p_min`` the device modulates continuously (``run_time = dt``) and starts only on ``off -> on``."""
        # Step 1: off -> modulating (ratio 0.5 >= p_min 0.2): 1 start, full step run time.
        step1 = PartLoadRunTimeEstimator.step_run_time_and_starts(
            part_load_ratio=0.5,
            seconds_per_timestep=900.0,
            runs_part_load=True,
            was_running=False,
            minimum_power_fraction=0.2,
        )
        assert step1 == StepRunTimeAndStarts(run_time_in_seconds=900.0, starts_in_step=1.0, is_running=True)

        # Step 2: stays modulating at ratio 0.2 (== p_min): 0 extra starts, full step run time.
        step2 = PartLoadRunTimeEstimator.step_run_time_and_starts(
            part_load_ratio=0.2,
            seconds_per_timestep=900.0,
            runs_part_load=True,
            was_running=step1.is_running,
            minimum_power_fraction=0.2,
        )
        assert step2 == StepRunTimeAndStarts(run_time_in_seconds=900.0, starts_in_step=0.0, is_running=True)

        # Step 3: turns off -> 0 s, 0 starts, is_running=False.
        step3 = PartLoadRunTimeEstimator.step_run_time_and_starts(
            part_load_ratio=0.0,
            seconds_per_timestep=900.0,
            runs_part_load=True,
            was_running=step2.is_running,
            minimum_power_fraction=0.2,
        )
        assert step3 == StepRunTimeAndStarts(run_time_in_seconds=0.0, starts_in_step=0.0, is_running=False)

    def test_minimum_times_apply_duty_cycle_formula_and_clamp_cleanly(self) -> None:
        """With ``t_run_min > 0`` or ``t_idle_min > 0``, cycling uses ``dt / max(t_run_min / tau, t_idle_min / (1 - tau))``."""
        # Pellet boiler: t_run_min = 1800 s, t_idle_min = 900 s, dt = 900 s, tau = 0.5 -> period 3600 s -> 0.25 starts.
        pellet_mid = PartLoadRunTimeEstimator.step_run_time_and_starts(
            part_load_ratio=0.5,
            seconds_per_timestep=900.0,
            runs_part_load=True,
            was_running=True,
            minimum_power_fraction=1.0,
            minimum_running_time_in_seconds=1800.0,
            minimum_idle_time_in_seconds=900.0,
        )
        assert pellet_mid.run_time_in_seconds == pytest.approx(450.0)
        assert pellet_mid.starts_in_step == pytest.approx(900.0 / 3600.0)

        # High duty tau = 0.8: max(1800/0.8=2250, 900/0.2=4500) = 4500 s -> 0.20 starts.
        pellet_high = PartLoadRunTimeEstimator.step_run_time_and_starts(
            part_load_ratio=0.8,
            seconds_per_timestep=900.0,
            runs_part_load=True,
            was_running=True,
            minimum_power_fraction=1.0,
            minimum_running_time_in_seconds=1800.0,
            minimum_idle_time_in_seconds=900.0,
        )
        assert pellet_high.run_time_in_seconds == pytest.approx(720.0)
        assert pellet_high.starts_in_step == pytest.approx(900.0 / 4500.0)

        # Asymmetric single minimum time (only t_run_min > 0, or only t_idle_min > 0): never divides by zero.
        only_run = PartLoadRunTimeEstimator.cycling_starts_per_step(
            run_time_fraction=0.25,
            seconds_per_timestep=900.0,
            minimum_running_time_in_seconds=600.0,
            minimum_idle_time_in_seconds=0.0,
        )
        assert only_run == pytest.approx(900.0 / (600.0 / 0.25))
        only_idle = PartLoadRunTimeEstimator.cycling_starts_per_step(
            run_time_fraction=0.75,
            seconds_per_timestep=900.0,
            minimum_running_time_in_seconds=0.0,
            minimum_idle_time_in_seconds=600.0,
        )
        assert only_idle == pytest.approx(900.0 / (600.0 / 0.25))

        # Endpoints tau == 0 and tau == 1 never cycle and never divide by zero.
        assert PartLoadRunTimeEstimator.cycling_starts_per_step(
            run_time_fraction=0.0, seconds_per_timestep=900.0, minimum_running_time_in_seconds=600.0, minimum_idle_time_in_seconds=600.0
        ) == 0.0
        assert PartLoadRunTimeEstimator.cycling_starts_per_step(
            run_time_fraction=1.0, seconds_per_timestep=900.0, minimum_running_time_in_seconds=600.0, minimum_idle_time_in_seconds=600.0
        ) == 0.0

        # Modulating device with min times above p_min runs continuously without cycling starts.
        modulating_above = PartLoadRunTimeEstimator.step_run_time_and_starts(
            part_load_ratio=0.4,
            seconds_per_timestep=900.0,
            runs_part_load=True,
            was_running=True,
            minimum_power_fraction=0.2,
            minimum_running_time_in_seconds=600.0,
            minimum_idle_time_in_seconds=600.0,
        )
        assert modulating_above == StepRunTimeAndStarts(run_time_in_seconds=900.0, starts_in_step=0.0, is_running=True)

    def test_fine_step_below_threshold_counts_exact_transitions_only(self) -> None:
        """At <= 600 s (``runs_part_load=False``), even partial active flow counts exact off-to-on starts."""
        first = PartLoadRunTimeEstimator.step_run_time_and_starts(
            part_load_ratio=0.5, seconds_per_timestep=60.0, runs_part_load=False, was_running=False
        )
        second = PartLoadRunTimeEstimator.step_run_time_and_starts(
            part_load_ratio=0.5, seconds_per_timestep=60.0, runs_part_load=False, was_running=first.is_running
        )
        assert first == StepRunTimeAndStarts(run_time_in_seconds=30.0, starts_in_step=1.0, is_running=True)
        assert second == StepRunTimeAndStarts(run_time_in_seconds=30.0, starts_in_step=0.0, is_running=True)

    @pytest.mark.parametrize(
        ("kwargs", "match"),
        [
            ({"part_load_ratio": -0.1, "seconds_per_timestep": 900.0, "runs_part_load": True, "was_running": False}, "fraction from 0 to 1"),
            ({"part_load_ratio": 1.1, "seconds_per_timestep": 900.0, "runs_part_load": True, "was_running": False}, "fraction from 0 to 1"),
            ({"part_load_ratio": 0.5, "seconds_per_timestep": 0.0, "runs_part_load": True, "was_running": False}, "seconds_per_timestep"),
            (
                {"part_load_ratio": 0.5, "seconds_per_timestep": 900.0, "runs_part_load": True, "was_running": False, "minimum_running_time_in_seconds": -1.0},
                "minimum_running_time_in_seconds",
            ),
            (
                {"part_load_ratio": 0.5, "seconds_per_timestep": 900.0, "runs_part_load": True, "was_running": False, "minimum_idle_time_in_seconds": -1.0},
                "minimum_idle_time_in_seconds",
            ),
        ],
    )
    def test_invalid_inputs_are_refused(self, kwargs: Dict[str, object], match: str) -> None:
        """Out-of-range ratios, step lengths, or negative minimum times raise ValueError."""
        with pytest.raises(ValueError, match=match):
            PartLoadRunTimeEstimator.step_run_time_and_starts(**kwargs)  # type: ignore[arg-type]


class TestBoilerRunTimeAndStarts:
    """Tests for ``GenericBoiler`` run-time and starts outputs, KPIs, and black-box minimum times."""

    @staticmethod
    def _run_boiler_sequence(
        preset: Callable[[str], GenericBoilerConfig],
        seconds_per_timestep: int,
        commands: List[Tuple[float, float, float, float]],
        *,
        is_modulating: bool,
        minimum_firing_time_in_seconds: float | None = None,
        minimum_pause_in_seconds: float | None = None,
    ) -> Tuple[GenericBoiler, List[float], List[float], Dict[str, float]]:
        """Run a boiler over ``(signal, mode, lift_k, requested_sh_ratio)`` steps and return outputs + KPIs."""
        config = preset("Boiler").resolve(SizingContext(heating_load_in_watt=12_000.0, number_of_apartments=1))
        config.minimum_firing_time_in_seconds = minimum_firing_time_in_seconds
        config.minimum_pause_in_seconds = minimum_pause_in_seconds
        boiler = GenericBoiler(
            my_simulation_parameters=SimulationParameters.one_day_only(2021, seconds_per_timestep),
            config=config,
        )
        stsv, fakes = AllInputsRig.build(boiler)
        op_times: List[float] = []
        starts_list: List[float] = []
        rows: List[List[float]] = []
        all_outputs = boiler.outputs
        for step, (signal, mode, lift_k, sh_ratio) in enumerate(commands):
            values = {
                GenericBoiler.ControlSignal: signal,
                GenericBoiler.OperatingMode: mode,
                GenericBoiler.TemperatureDelta: lift_k,
                GenericBoiler.WaterInputTemperatureSh: 35.0,
                GenericBoiler.WaterInputTemperatureDhw: 45.0,
                GenericBoiler.SupplyTemperatureSetForDHWInCelsius: BoilerStep.UNLIMITING_SET_TEMPERATURE_IN_CELSIUS,
                GenericBoiler.RequestedPartLoadRatioDhw: 1.0,
                GenericBoiler.RequestedPartLoadRatioSh: sh_ratio,
                GenericBoiler.IsModulating: 1.0 if is_modulating else 0.0,
            }
            # Run two passes with i_restore_state to verify multi-pass idempotence.
            boiler.i_restore_state()
            AllInputsRig.step(boiler, stsv, fakes, values, timestep=step)
            boiler.i_restore_state()
            out = AllInputsRig.step(boiler, stsv, fakes, values, timestep=step)
            boiler.i_save_state()
            op_times.append(out[GenericBoiler.OperatingTimeInSeconds])
            starts_list.append(out[GenericBoiler.NumberOfStarts])
            rows.append([Rig.output(stsv, ch) for ch in all_outputs])
        df = pd.DataFrame(rows, columns=[out.get_pretty_name() for out in all_outputs])
        kpis = {entry.name: float(entry.value) for entry in boiler.get_component_kpi_entries(all_outputs, df) if entry.value is not None}
        return boiler, op_times, starts_list, kpis

    @pytest.mark.parametrize(
        ("preset", "is_modulating"),
        [
            (GenericBoilerConfig.preset_condensing_gas, True),
            (GenericBoilerConfig.preset_oil, True),
            (GenericBoilerConfig.preset_hydrogen, True),
            (GenericBoilerConfig.preset_pellets, False),
        ],
    )
    @pytest.mark.parametrize("seconds_per_timestep", [60, 900, 3600])
    def test_all_boiler_presets_publish_outputs_with_sum_aggregation_and_kpis(
        self, preset: Callable[[str], GenericBoilerConfig], is_modulating: bool, seconds_per_timestep: int
    ) -> None:
        """Gas, oil, hydrogen and pellet boilers publish SUM outputs and Operating hours / Number of starts KPIs."""
        sh = float(HeatingMode.SPACE_HEATING.value)
        off = float(HeatingMode.OFF.value)
        # 2 steps on, 1 off, 2 on (all whole steps at full signal).
        seq = [(1.0, sh, 10.0, 1.0), (1.0, sh, 10.0, 1.0), (0.0, off, 0.0, 0.0), (1.0, sh, 10.0, 1.0), (1.0, sh, 10.0, 1.0)]
        boiler, op_times, starts, kpis = self._run_boiler_sequence(
            preset, seconds_per_timestep, seq, is_modulating=is_modulating
        )
        assert boiler.operating_time_and_starts.operating_time_channel.aggregation == lt.OutputAggregation.SUM
        assert boiler.operating_time_and_starts.starts_channel.aggregation == lt.OutputAggregation.SUM
        assert "Operating hours" in kpis and "Number of starts" in kpis
        assert kpis["Operating hours"] == pytest.approx(round(sum(op_times) / 3600.0, 1))
        assert kpis["Number of starts"] == int(round(sum(starts)))
        if seconds_per_timestep >= 900:
            # no minimum time outlasts the two steps on or the one step off: 4 active steps and 2 exact starts
            assert sum(op_times) == pytest.approx(4 * seconds_per_timestep)
            assert sum(starts) == pytest.approx(2.0)

    def test_pellet_boiler_at_900s_and_3600s_uses_burner_minimum_times_in_cycling_range(self) -> None:
        """Pellet boiler (1800 s run / 900 s pause) estimates duty-cycle starts at 900 s and 3600 s."""
        sh = float(HeatingMode.SPACE_HEATING.value)
        for dt in (900, 3600):
            steps = 7200 // dt  # 2 hours at 50 % duty -> 1 hour run time, 2 starts (period = 3600 s)
            _, op_times, starts, kpis = self._run_boiler_sequence(
                GenericBoilerConfig.preset_pellets, dt, [(1.0, sh, 10.0, 0.5)] * steps, is_modulating=False
            )
            assert sum(op_times) == pytest.approx(3600.0)
            assert sum(starts) == pytest.approx(2.0)
            assert kpis["Operating hours"] == pytest.approx(1.0)
            assert kpis["Number of starts"] == 2

    def test_gas_boiler_with_and_without_explicit_burner_minimum_times(self) -> None:
        """Gas boiler counts its starts from its 120 s / 600 s minimum times and honours explicit config overrides."""
        sh = float(HeatingMode.SPACE_HEATING.value)
        # Default gas boiler (20 % p_min): signal 1.0, ratio 0.1 -> tau = 0.5 -> 450 s per step,
        # cycle period max(120 / 0.5, 600 / 0.5) = 1200 s -> 0.75 starts/step -> 3 starts over 4 steps.
        _, op_default, starts_default, _ = self._run_boiler_sequence(
            GenericBoilerConfig.preset_condensing_gas, 900, [(1.0, sh, 10.0, 0.1)] * 4, is_modulating=True
        )
        assert sum(op_default) == pytest.approx(1800.0)
        assert sum(starts_default) == pytest.approx(3.0)

        # Gas boiler with explicit minimum firing/pause times (1800 s / 900 s) on its own config (black-box):
        # tau = 0.5 -> cycle period 3600 s -> 0.25 starts/step -> 1.0 start over 4 steps.
        _, op_custom, starts_custom, _ = self._run_boiler_sequence(
            GenericBoilerConfig.preset_condensing_gas,
            900,
            [(1.0, sh, 10.0, 0.1)] * 4,
            is_modulating=True,
            minimum_firing_time_in_seconds=1800.0,
            minimum_pause_in_seconds=900.0,
        )
        assert sum(op_custom) == pytest.approx(1800.0)
        assert sum(starts_custom) == pytest.approx(1.0)

        # Negative minimum times are refused on GenericBoilerConfig.
        with pytest.raises(ValueError, match="minimum_firing_time_in_seconds"):
            GenericBoilerConfig(
                component_id=ComponentID("Bad"),
                energy_carrier=lt.LoadTypes.GAS,
                boiler_type=GenericBoilerConfig.preset_condensing_gas("x").boiler_type,
                minimum_firing_time_in_seconds=-10.0,
            )


class TestSolarThermalRunTimeAndStarts:
    """Tests for ``SolarThermalSystem`` run-time and starts outputs and KPIs at 60 s, 900 s, 3600 s."""

    @pytest.mark.parametrize("seconds_per_timestep", [60, 900, 3600])
    def test_solar_collector_publishes_sum_outputs_and_kpis_across_resolutions(
        self, seconds_per_timestep: int
    ) -> None:
        """Solar pump publishes OperatingTimeInSeconds and NumberOfStarts with exact 60 s and estimated coarse starts."""
        config = SolarThermalSystemConfig.preset_flat_plate("SolarThermalSystem").resolve(
            SizingContext(number_of_apartments=1)
        )
        collector = SolarThermalSystem(
            config=config, my_simulation_parameters=Parameters.one_day(seconds_per_timestep)
        )
        collector.previous_state = SolarThermalSystemState(collector_temperature_in_celsius=65.0)
        stsv, fakes = AllInputsRig.build(collector)
        assert collector.operating_time_and_starts.operating_time_channel.aggregation == lt.OutputAggregation.SUM
        assert collector.operating_time_and_starts.starts_channel.aggregation == lt.OutputAggregation.SUM

        def sunny_inputs(*, control_signal: float, requested_ratio: float) -> Dict[str, float]:
            return {
                SolarThermalSystem.ControlSignal: control_signal,
                SolarThermalSystem.GlobalHorizontalIrradianceWM2: 800.0,
                SolarThermalSystem.DiffuseHorizontalIrradianceWM2: 100.0,
                SolarThermalSystem.TemperatureOutsideDegC: 20.0,
                SolarThermalSystem.ApparentZenith: 30.0,
                SolarThermalSystem.Azimuth: 180.0,
                SolarThermalSystem.TemperatureCollectorInletDegC: 45.0,
                SolarThermalSystem.TemperatureCollectorInletAtStartOfStepInCelsius: 45.0,
                SolarThermalSystem.RequestedPartLoadRatio: requested_ratio,
            }

        # Sequence: 1 full sunny step, 1 full sunny step (same run), 1 off step, 1 partial 0.4 step.
        step_inputs = [
            sunny_inputs(control_signal=1.0, requested_ratio=1.0),
            sunny_inputs(control_signal=1.0, requested_ratio=1.0),
            sunny_inputs(control_signal=0.0, requested_ratio=0.0),
            sunny_inputs(control_signal=1.0, requested_ratio=0.4),
        ]
        op_times: List[float] = []
        starts_list: List[float] = []
        rows: List[List[float]] = []
        for idx, vals in enumerate(step_inputs):
            collector.i_restore_state()
            AllInputsRig.step(collector, stsv, fakes, vals, timestep=idx)
            collector.i_restore_state()
            out = AllInputsRig.step(collector, stsv, fakes, vals, timestep=idx)
            collector.i_save_state()
            op_times.append(out[SolarThermalSystem.OperatingTimeInSeconds])
            starts_list.append(out[SolarThermalSystem.NumberOfStarts])
            rows.append([Rig.output(stsv, o) for o in collector.outputs])

        assert op_times[0] == pytest.approx(seconds_per_timestep)
        assert op_times[1] == pytest.approx(seconds_per_timestep)
        assert op_times[2] == pytest.approx(0.0)
        assert op_times[3] == pytest.approx(0.4 * seconds_per_timestep)
        assert starts_list == pytest.approx([1.0, 0.0, 0.0, 1.0])

        df = pd.DataFrame(rows, columns=[o.get_pretty_name() for o in collector.outputs])
        kpis = {e.name: float(e.value) for e in collector.get_component_kpi_entries(collector.outputs, df) if e.value is not None}
        assert kpis["Operating hours"] == pytest.approx(round(sum(op_times) / 3600.0, 1))
        assert kpis["Number of starts"] == 2


class TestHeatPumpCyclingDisabled:
    """Verify heat pump with cycling disabled (min_running_time == 0, min_idle_time == 0) at 900 s."""

    def test_heat_pump_and_controller_with_cycling_off_at_900s_never_divide_by_zero(self) -> None:
        """With ``cycling_mode=False`` (0 s / 0 s min times), 900 s cycling estimation and stepping succeed cleanly."""
        # Controller hysteresis estimator with 0 s / 0 s minimum times.
        starts_per_step = MoreAdvancedHeatPumpHPLibControllerSpaceHeating.starts_per_step_of_hysteresis_cycle(
            delivered_thermal_power_in_watt=900.0,
            minimum_thermal_power_in_watt=1945.0,
            band_heat_in_joule=5.0e6,
            minimum_running_time_in_seconds=0.0,
            minimum_idle_time_in_seconds=0.0,
            seconds_per_timestep=900.0,
        )
        assert 0.0 < starts_per_step < 1.0

        # Controller configured with 0 s / 0 s minimum times at 900 s.
        ctrl_cfg = MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig.preset_standard("SH").resolve(
            SizingContext(
                set_heating_temperature_in_celsius=21.0,
                heat_distribution_system_type=HeatDistributionSystemType.FLOORHEATING,
                minimum_running_time_in_seconds=0.0,
                minimum_idle_time_in_seconds=0.0,
            )
        )
        ctrl_cfg.storage_heat_capacity_in_joule_per_kelvin = 1.0e6
        ctrl = MoreAdvancedHeatPumpHPLibControllerSpaceHeating(
            config=ctrl_cfg, my_simulation_parameters=SimulationParameters.one_day_only(2021, 900)
        )
        ctrl.state_at_step_start = ctrl.state_at_step_start._replace(mode=HeatPumpSpaceHeatingMode.HEATING)
        fakes: List[cp.ComponentOutput] = []
        for comp_in in ctrl.inputs:
            fake = cp.ComponentOutput("Fake", comp_in.field_name, lt.LoadTypes.ANY, lt.Units.ANY, component_id=ComponentID("Fake"))
            comp_in.source_output = fake
            fakes.append(fake)
        fft.add_global_index_of_components([*fakes, ctrl])
        stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([*fakes, ctrl]))
        defaults = {
            ctrl.WaterTemperatureInput: 37.0,
            ctrl.SpaceHeatingSupplyTemperatureSetInCelsius: 35.0,
            ctrl.HeatingSeason: 1.0,
            ctrl.DailyAverageOutsideTemperature: 0.0,
            ctrl.WaterTemperatureAtEndOfStepFromWaterStorageInCelsius: 38.0,
            ctrl.WaterTemperatureAtEndOfStepWithoutHeatPumpFromWaterStorageInCelsius: 36.0,
            ctrl.ActualPartLoadRatioSh: 0.5,
            ctrl.DeliveredThermalPowerSpaceHeatingInWatt: 900.0,
            ctrl.ThermalPowerAtMinimumLoadSpaceHeatingInWatt: 1945.0,
            ctrl.MaximalSpaceHeatingSupplyTemperatureInCelsius: 60.0,
        }
        for fake in fakes:
            stsv.values[fake.global_index] = defaults.get(fake.field_name, 0.0)
        ctrl.i_simulate(0, stsv, False)
        assert stsv.values[ctrl.compressor_starts_channel.global_index] >= 0

        # Heat pump component with cycling_mode=False at 900 s.
        hp = SingleStep.heat_pump(PositionHotWaterStorageInSystemSetup.PARALLEL, seconds_per_timestep=900, cycling_mode=False)
        out = SingleStep.step(
            hp,
            {
                MoreAdvancedHeatPumpHPLib.TemperatureInputPrimary: 2.0,
                MoreAdvancedHeatPumpHPLib.TemperatureAmbient: 2.0,
                MoreAdvancedHeatPumpHPLib.TemperatureInputSecondarySH: 30.0,
                MoreAdvancedHeatPumpHPLib.TemperatureInputSecondaryDHW: 45.0,
                MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureSH: 35.0,
                MoreAdvancedHeatPumpHPLib.SetHeatingTemperatureWithoutRaiseInCelsius: 35.0,
                MoreAdvancedHeatPumpHPLib.SupplyTemperatureSetForDHWInCelsius: 60.0,
                MoreAdvancedHeatPumpHPLib.SupplyTemperatureSetWithoutRaiseInCelsius: 60.0,
                MoreAdvancedHeatPumpHPLib.OnOffSwitchSH: 1,
                MoreAdvancedHeatPumpHPLib.RequestedPartLoadRatioSh: 0.2,
            },
        )
        assert out[MoreAdvancedHeatPumpHPLib.HeatPumpOnOffState] == 1


def _run_composed_twin_kpis(
    twin: str, window: Tuple[str, str], seconds_per_timestep: int, work: Path
) -> Dict[str, Tuple[float, int]]:
    """Run a composed twin over ``window`` and return ``{component_name: (operating_hours, number_of_starts)}``."""
    work.mkdir(parents=True, exist_ok=True)
    text = (ROOT / "energy_systems" / f"{twin}.composed.energy_system.yaml").read_text(encoding="utf-8")
    es = work / f"{twin}_{seconds_per_timestep}.composed.energy_system.yaml"
    es.write_text(text.replace("USE_COMPUTED_PROFILE", "USE_PREDEFINED_PROFILE"), encoding="utf-8")
    sp_path = work / f"window_{seconds_per_timestep}.simulation.yaml"
    sp_path.write_text(
        yaml.safe_dump(
            {
                "start_date": window[0],
                "end_date": window[1],
                "seconds_per_timestep": seconds_per_timestep,
                "country": "DE",
                "logging_level": 4,
                "post_processing_options": [],
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    res_dir = work / f"results_{seconds_per_timestep}"
    with CalculationScope.open(label=str(es), run_directory=str(res_dir)):
        sp = SimulationParametersReader.read(sp_path)
        sp.result_directory = str(res_dir)
        sim = build_energy_system(es, sp).simulator
        targets = {
            wrapper.my_component.component_name: wrapper.my_component
            for wrapper in sim.wrapped_components
            if wrapper.my_component.component_name in ("heating-Boiler", "solar-Collector")
        }
        sim.run_all_timesteps()
        df = sim.results_data_frame
        result: Dict[str, Tuple[float, int]] = {}
        for name, comp in targets.items():
            kpis = {e.name: e.value for e in comp.get_component_kpi_entries(sim.all_outputs, df)}
            op_val = kpis["Operating hours"]
            starts_val = kpis["Number of starts"]
            assert isinstance(op_val, (int, float))
            assert isinstance(starts_val, (int, float))
            result[name] = (float(op_val), int(starts_val))
        return result


def test_composed_twins_60s_vs_900s_run_time_and_starts_agreement(tmp_path: Path) -> None:
    """900 s operating hours and starts track 60 s closely on gas, pellet, and gas+solar composed twins."""
    winter_2d = ("2021-01-01T00:00:00", "2021-01-03T00:00:00")
    summer_2d = ("2021-06-01T00:00:00", "2021-06-03T00:00:00")

    gas_60 = _run_composed_twin_kpis("household_gas_building_sizer", winter_2d, 60, tmp_path / "gas")
    gas_900 = _run_composed_twin_kpis("household_gas_building_sizer", winter_2d, 900, tmp_path / "gas")
    assert gas_900["heating-Boiler"][0] == pytest.approx(gas_60["heating-Boiler"][0], rel=0.05)
    assert gas_900["heating-Boiler"][1] >= 1

    pellet_60 = _run_composed_twin_kpis("household_pellets_building_sizer", winter_2d, 60, tmp_path / "pellet")
    pellet_900 = _run_composed_twin_kpis("household_pellets_building_sizer", winter_2d, 900, tmp_path / "pellet")
    assert pellet_900["heating-Boiler"][0] == pytest.approx(pellet_60["heating-Boiler"][0], rel=0.10)
    assert pellet_900["heating-Boiler"][1] == pytest.approx(pellet_60["heating-Boiler"][1], rel=0.25)

    solar_60 = _run_composed_twin_kpis("household_gas_solar_thermal_building_sizer", summer_2d, 60, tmp_path / "solar")
    solar_900 = _run_composed_twin_kpis("household_gas_solar_thermal_building_sizer", summer_2d, 900, tmp_path / "solar")
    assert solar_900["solar-Collector"][0] == pytest.approx(solar_60["solar-Collector"][0], rel=0.10)
    assert solar_900["solar-Collector"][1] >= 1
    assert solar_900["heating-Boiler"][0] == pytest.approx(solar_60["heating-Boiler"][0], rel=0.25)
    assert solar_900["heating-Boiler"][1] >= 1
