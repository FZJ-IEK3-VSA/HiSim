"""Unit, invariant, iteration-safety, and trajectory tests for HeatPumpMode and OperatingTrack."""

import math
import random
from typing import Dict, List, Tuple

import pytest

from hisim.component import ComponentOutput, SingleTimeStepValues
from hisim.component_trace.snapshot import StateSnapshot
from hisim.config import ComponentID
from hisim.components.more_advanced_heat_pump.cycling import CompressorControl
from hisim.components.more_advanced_heat_pump.heat_pump import (
    MoreAdvancedHeatPumpHPLib,
    MoreAdvancedHeatPumpHPLibConfig,
    MoreAdvancedHeatPumpHPLibState,
    PositionHotWaterStorageInSystemSetup,
)
from hisim.components.more_advanced_heat_pump.heat_pump_operation import (
    HeatPumpMode,
    OperatingTrack,
)
from hisim.loadtypes import LoadTypes, Units
from hisim.simulationparameters import SimulationParameters


def _legacy_on_off_after_minimum_times(
    *,
    on_off: int,
    on_off_previous: int,
    time_on_heating: int,
    time_on_cooling: int,
    time_off: int,
    minimum_running_time_in_seconds: float,
    minimum_idle_time_in_seconds: float,
) -> int:
    """Reference implementation of the historical 4-field minimum-time transition rule."""
    if on_off_previous == 1 and time_on_heating < minimum_running_time_in_seconds:
        if on_off == 0:
            return 1
    elif on_off_previous == 2 and time_on_heating < minimum_running_time_in_seconds:
        if on_off == 0:
            return 2
    elif on_off_previous == -1 and time_on_cooling < minimum_running_time_in_seconds:
        return -1
    elif on_off_previous == 0 and time_off < minimum_idle_time_in_seconds:
        return 0
    return on_off


def _legacy_advance_timers(
    *, on_off: int, time_on_heating: int, time_on_cooling: int, time_off: int, seconds_per_timestep: int
) -> Tuple[int, int, int]:
    """Reference implementation of the historical 4-field timer advance rule."""
    if on_off in (1, 2):
        return (time_on_heating + seconds_per_timestep, 0, 0)
    if on_off == -1:
        return (0, time_on_cooling + seconds_per_timestep, 0)
    if on_off == 0:
        return (0, 0, time_off + seconds_per_timestep)
    raise ValueError(f"Unknown legacy mode: {on_off!r}")


def _build_heat_pump(
    *, seconds_per_timestep: int = 60, cycling_mode: bool = True, minimum_running_time_in_seconds: int = 600, minimum_idle_time_in_seconds: int = 600
) -> MoreAdvancedHeatPumpHPLib:
    """Build a deterministic air-water heat pump with DHW preparation for component-level state tests."""
    config = MoreAdvancedHeatPumpHPLibConfig.preset_air_water("HeatPump")
    config.set_thermal_output_power_in_watt = 8000.0
    config.heating_rod_rated_electrical_power_in_watt = 0.0
    config.compressor_control = CompressorControl.INVERTER
    config.minimum_thermal_output_power_in_watt = 1500.0
    config.massflow_nominal_secondary_side_in_kg_per_s = 0.333
    config.position_hot_water_storage_in_system = PositionHotWaterStorageInSystemSetup.PARALLEL
    config.with_domestic_hot_water_preparation = True
    config.maximal_space_heating_supply_temperature_in_celsius = 75.0
    config.heating_reference_temperature_in_celsius = -7.0
    config.cycling_mode = cycling_mode
    config.minimum_running_time_in_seconds = minimum_running_time_in_seconds
    config.minimum_idle_time_in_seconds = minimum_idle_time_in_seconds
    return MoreAdvancedHeatPumpHPLib(
        config=config,
        my_simulation_parameters=SimulationParameters.one_day_only(year=2021, seconds_per_timestep=seconds_per_timestep),
    )


def _wire_and_step(
    heat_pump: MoreAdvancedHeatPumpHPLib,
    step_inputs: List[Dict[str, float]],
    *,
    save_each_step: bool = True,
) -> Tuple[List[Dict[str, float]], List[SingleTimeStepValues]]:
    """Wire fake inputs to ``heat_pump``, run ``step_inputs`` sequentially, and return output dicts and raw stsvs."""
    fake_outputs: Dict[str, ComponentOutput] = {}
    fake_id = ComponentID("Fake")
    for idx, comp_input in enumerate(heat_pump.inputs):
        fake = ComponentOutput("Fake", comp_input.field_name, LoadTypes.ANY, Units.ANY, component_id=fake_id)
        fake.global_index = idx
        comp_input.source_output = fake
        fake_outputs[comp_input.field_name] = fake
    offset = len(heat_pump.inputs)
    for idx, comp_output in enumerate(heat_pump.outputs):
        comp_output.global_index = offset + idx
    total_channels = offset + len(heat_pump.outputs)

    results: List[Dict[str, float]] = []
    stsv_history: List[SingleTimeStepValues] = []
    for timestep, values in enumerate(step_inputs):
        if save_each_step:
            heat_pump.i_save_state()
        stsv = SingleTimeStepValues(total_channels)
        for field_name, val in values.items():
            stsv.values[fake_outputs[field_name].global_index] = float(val)
        heat_pump.i_simulate(timestep, stsv, False)
        results.append({out.field_name: stsv.values[out.global_index] for out in heat_pump.outputs})
        stsv_history.append(stsv)
    return results, stsv_history


def _base_step_inputs(
    *,
    sh_signal: float = 0.0,
    dhw_signal: float = 0.0,
    sh_ratio: float = 1.0,
    dhw_ratio: float = 1.0,
    outdoor_c: float = 7.0,
) -> Dict[str, float]:
    """Return a physically valid input dictionary for one heat-pump step."""
    hp = MoreAdvancedHeatPumpHPLib
    return {
        hp.OnOffSwitchSH: sh_signal,
        hp.OnOffSwitchDHW: dhw_signal,
        hp.TemperatureInputPrimary: outdoor_c,
        hp.TemperatureAmbient: outdoor_c,
        hp.TemperatureOutsideInCelsius: outdoor_c,
        hp.RelativeHumidityOutsideInPercent: 50.0,
        hp.PressureOutsideInPascal: 101325.0,
        hp.TemperatureInputSecondarySH: 30.0,
        hp.TemperatureInputSecondaryDHW: 45.0,
        hp.SetHeatingTemperatureSH: 35.0,
        hp.SetHeatingTemperatureWithoutRaiseInCelsius: 35.0,
        hp.SupplyTemperatureSetForDHWInCelsius: 55.0,
        hp.SupplyTemperatureSetWithoutRaiseInCelsius: 55.0,
        hp.CoolingSupplyTemperatureFloorInCelsius: 19.0,
        hp.RequestedPartLoadRatioSh: sh_ratio,
        hp.RequestedPartLoadRatioDhw: dhw_ratio,
        hp.SpaceHeatingStorageTemperatureAtStartOfStepInCelsius: 30.0,
    }


@pytest.mark.base
class TestHeatPumpMode:
    """Verify signal conversion and heating classification of :class:`HeatPumpMode`."""

    @pytest.mark.parametrize(
        ("signal", "expected"),
        [
            (-1, HeatPumpMode.COOLING),
            (-1.0, HeatPumpMode.COOLING),
            (HeatPumpMode.COOLING, HeatPumpMode.COOLING),
            (0, HeatPumpMode.OFF),
            (0.0, HeatPumpMode.OFF),
            (HeatPumpMode.OFF, HeatPumpMode.OFF),
            (1, HeatPumpMode.SPACE_HEATING),
            (1.0, HeatPumpMode.SPACE_HEATING),
            (HeatPumpMode.SPACE_HEATING, HeatPumpMode.SPACE_HEATING),
            (2, HeatPumpMode.DHW),
            (2.0, HeatPumpMode.DHW),
            (HeatPumpMode.DHW, HeatPumpMode.DHW),
        ],
    )
    def test_from_signal_accepts_every_valid_int_float_and_enum(self, signal: float, expected: HeatPumpMode) -> None:
        """Catches broken signal decoding or numeric value drift on HeatPumpMode."""
        parsed = HeatPumpMode.from_signal(signal)
        assert parsed is expected
        assert int(parsed) == int(expected)

    @pytest.mark.parametrize("bad_signal", [True, False, 3, -2, 0.5, 1.5, float("nan"), float("inf"), float("-inf")])
    def test_from_signal_rejects_invalid_and_boolean_values(self, bad_signal: float) -> None:
        """Catches silent acceptance of unknown mode signals, NaNs, or booleans."""
        with pytest.raises(ValueError, match="Unknown mode"):
            HeatPumpMode.from_signal(bad_signal)

    def test_is_heating_matches_space_heating_and_dhw_only(self) -> None:
        """Catches misclassified heating regimes on HeatPumpMode.is_heating."""
        assert HeatPumpMode.SPACE_HEATING.is_heating is True
        assert HeatPumpMode.DHW.is_heating is True
        assert HeatPumpMode.COOLING.is_heating is False
        assert HeatPumpMode.OFF.is_heating is False


@pytest.mark.base
class TestOperatingTrackTimersAndTransitions:
    """Verify derived timers, exhaustive minimum-time table, advance table, and validation on :class:`OperatingTrack`."""

    @pytest.mark.parametrize("mode", list(HeatPumpMode))
    @pytest.mark.parametrize("elapsed", [0, 60, 900, 3600])
    def test_derived_timers_are_mutually_exclusive_and_sum_to_elapsed(self, mode: HeatPumpMode, elapsed: int) -> None:
        """Catches two mutually exclusive timers being non-zero together or losing elapsed duration."""
        track = OperatingTrack(mode=mode, elapsed_time_in_seconds=elapsed)
        timers = (track.time_on_heating_in_seconds, track.time_on_cooling_in_seconds, track.time_off_in_seconds)
        assert sum(timers) == elapsed
        assert sum(1 for value in timers if value > 0) == (1 if elapsed > 0 else 0)
        if mode in (HeatPumpMode.SPACE_HEATING, HeatPumpMode.DHW):
            assert track.time_on_heating_in_seconds == elapsed
            assert track.time_on_cooling_in_seconds == 0
            assert track.time_off_in_seconds == 0
        elif mode is HeatPumpMode.COOLING:
            assert track.time_on_cooling_in_seconds == elapsed
            assert track.time_on_heating_in_seconds == 0
            assert track.time_off_in_seconds == 0
        else:
            assert track.time_off_in_seconds == elapsed
            assert track.time_on_heating_in_seconds == 0
            assert track.time_on_cooling_in_seconds == 0

    def test_idle_factory_sets_off_mode_and_validates_elapsed_time(self) -> None:
        """Catches invalid idle track construction or acceptance of negative/boolean idle durations."""
        assert OperatingTrack.idle() == OperatingTrack(HeatPumpMode.OFF, 0)
        assert OperatingTrack.idle(600) == OperatingTrack(HeatPumpMode.OFF, 600)
        with pytest.raises(ValueError, match="non-negative"):
            OperatingTrack.idle(-1)
        with pytest.raises(ValueError, match="non-negative"):
            OperatingTrack.idle(True)  # type: ignore[arg-type]

    #: Complete 16-entry transition table below minimum times (elapsed = 540 s < 600 s).
    #: Explicitly documents the heating-vs-cooling asymmetry preserved for bit-identical simulation behavior:
    #: - SPACE_HEATING / DHW below min runtime block OFF only (allowing SH <-> DHW handover and non-OFF requests).
    #: - COOLING below min runtime blocks every requested mode unconditionally.
    #: - OFF below min idle time blocks every start request unconditionally.
    BELOW_MINIMUM_TABLE: List[Tuple[HeatPumpMode, HeatPumpMode, HeatPumpMode]] = [
        (HeatPumpMode.SPACE_HEATING, HeatPumpMode.OFF, HeatPumpMode.SPACE_HEATING),
        (HeatPumpMode.SPACE_HEATING, HeatPumpMode.SPACE_HEATING, HeatPumpMode.SPACE_HEATING),
        (HeatPumpMode.SPACE_HEATING, HeatPumpMode.DHW, HeatPumpMode.DHW),
        (HeatPumpMode.SPACE_HEATING, HeatPumpMode.COOLING, HeatPumpMode.COOLING),
        (HeatPumpMode.DHW, HeatPumpMode.OFF, HeatPumpMode.DHW),
        (HeatPumpMode.DHW, HeatPumpMode.SPACE_HEATING, HeatPumpMode.SPACE_HEATING),
        (HeatPumpMode.DHW, HeatPumpMode.DHW, HeatPumpMode.DHW),
        (HeatPumpMode.DHW, HeatPumpMode.COOLING, HeatPumpMode.COOLING),
        (HeatPumpMode.COOLING, HeatPumpMode.OFF, HeatPumpMode.COOLING),
        (HeatPumpMode.COOLING, HeatPumpMode.SPACE_HEATING, HeatPumpMode.COOLING),
        (HeatPumpMode.COOLING, HeatPumpMode.DHW, HeatPumpMode.COOLING),
        (HeatPumpMode.COOLING, HeatPumpMode.COOLING, HeatPumpMode.COOLING),
        (HeatPumpMode.OFF, HeatPumpMode.OFF, HeatPumpMode.OFF),
        (HeatPumpMode.OFF, HeatPumpMode.SPACE_HEATING, HeatPumpMode.OFF),
        (HeatPumpMode.OFF, HeatPumpMode.DHW, HeatPumpMode.OFF),
        (HeatPumpMode.OFF, HeatPumpMode.COOLING, HeatPumpMode.OFF),
    ]

    def test_apply_minimum_times_covers_all_16_edges_below_and_at_threshold(self) -> None:
        """Catches any missing, swapped, or off-by-one transition across all 4x4 mode pairs."""
        all_pairs = {(prev, req) for prev in HeatPumpMode for req in HeatPumpMode}
        covered_pairs = {(prev, req) for prev, req, _ in self.BELOW_MINIMUM_TABLE}
        assert covered_pairs == all_pairs

        for prev_mode, requested_mode, expected_below in self.BELOW_MINIMUM_TABLE:
            below_track = OperatingTrack(prev_mode, 540)
            assert (
                below_track.apply_minimum_times(
                    requested_mode=requested_mode,
                    minimum_running_time_in_seconds=600,
                    minimum_idle_time_in_seconds=600,
                )
                is expected_below
            )
            at_boundary_track = OperatingTrack(prev_mode, 600)
            assert (
                at_boundary_track.apply_minimum_times(
                    requested_mode=requested_mode,
                    minimum_running_time_in_seconds=600,
                    minimum_idle_time_in_seconds=600,
                )
                is requested_mode
            )
            zero_min_track = OperatingTrack(prev_mode, 0)
            assert (
                zero_min_track.apply_minimum_times(
                    requested_mode=requested_mode,
                    minimum_running_time_in_seconds=0,
                    minimum_idle_time_in_seconds=0,
                )
                is requested_mode
            )

    def test_advance_covers_all_16_mode_pairs_and_shares_heating_timer(self) -> None:
        """Catches timer reset errors on SH<->DHW handovers or stale timers on cross-regime switches."""
        for prev_mode in HeatPumpMode:
            for next_mode in HeatPumpMode:
                track = OperatingTrack(prev_mode, 600)
                updated = track.advance(next_mode=next_mode, seconds_per_timestep=60)
                same_regime = (
                    (prev_mode.is_heating and next_mode.is_heating)
                    or (prev_mode is HeatPumpMode.COOLING and next_mode is HeatPumpMode.COOLING)
                    or (prev_mode is HeatPumpMode.OFF and next_mode is HeatPumpMode.OFF)
                )
                expected_elapsed = 660 if same_regime else 60
                assert updated == OperatingTrack(next_mode, expected_elapsed)

    def test_transition_methods_reject_invalid_durations(self) -> None:
        """Catches missing boundary validation on negative, zero, NaN, or boolean durations."""
        with pytest.raises(ValueError, match="non-negative"):
            OperatingTrack(HeatPumpMode.OFF, -60).apply_minimum_times(
                requested_mode=HeatPumpMode.SPACE_HEATING,
                minimum_running_time_in_seconds=600,
                minimum_idle_time_in_seconds=600,
            )
        with pytest.raises(ValueError, match="Minimum running time"):
            OperatingTrack.idle(600).apply_minimum_times(
                requested_mode=HeatPumpMode.SPACE_HEATING,
                minimum_running_time_in_seconds=-1,
                minimum_idle_time_in_seconds=600,
            )
        with pytest.raises(ValueError, match="Minimum idle time"):
            OperatingTrack.idle(600).apply_minimum_times(
                requested_mode=HeatPumpMode.SPACE_HEATING,
                minimum_running_time_in_seconds=600,
                minimum_idle_time_in_seconds=math.nan,
            )
        with pytest.raises(ValueError, match="positive"):
            OperatingTrack.idle(600).advance(next_mode=HeatPumpMode.OFF, seconds_per_timestep=0)
        with pytest.raises(ValueError, match="positive"):
            OperatingTrack.idle(600).advance(next_mode=HeatPumpMode.OFF, seconds_per_timestep=-60)
        with pytest.raises(ValueError, match="non-negative"):
            OperatingTrack(HeatPumpMode.OFF, -10).advance(next_mode=HeatPumpMode.OFF, seconds_per_timestep=60)


@pytest.mark.base
class TestOperatingTrackInvariantsAndLegacyParity:
    """Verify randomized multi-step invariants and bit-for-bit parity with the legacy 4-field logic."""

    @pytest.mark.parametrize("seconds_per_timestep", [60, 900])
    def test_five_thousand_step_random_sweep_matches_legacy_and_holds_all_invariants(
        self, seconds_per_timestep: int
    ) -> None:
        """Catches any behavioral divergence from the legacy 4-field state or invariant break over 5,000 steps."""
        rng = random.Random(20261226 + seconds_per_timestep)
        modes = list(HeatPumpMode)
        min_run = 600
        min_idle = 600

        track = OperatingTrack.idle()
        legacy_mode = 0
        legacy_heat = 0
        legacy_cool = 0
        legacy_off = 0

        for _ in range(5000):
            requested = rng.choice(modes)
            prev_track = track

            effective = track.apply_minimum_times(
                requested_mode=requested,
                minimum_running_time_in_seconds=min_run,
                minimum_idle_time_in_seconds=min_idle,
            )
            track = track.advance(next_mode=effective, seconds_per_timestep=seconds_per_timestep)

            legacy_effective = _legacy_on_off_after_minimum_times(
                on_off=int(requested),
                on_off_previous=legacy_mode,
                time_on_heating=legacy_heat,
                time_on_cooling=legacy_cool,
                time_off=legacy_off,
                minimum_running_time_in_seconds=min_run,
                minimum_idle_time_in_seconds=min_idle,
            )
            legacy_heat, legacy_cool, legacy_off = _legacy_advance_timers(
                on_off=legacy_effective,
                time_on_heating=legacy_heat,
                time_on_cooling=legacy_cool,
                time_off=legacy_off,
                seconds_per_timestep=seconds_per_timestep,
            )
            legacy_mode = legacy_effective

            # Exact parity with legacy 4-field implementation.
            assert int(effective) == legacy_effective
            assert int(track.mode) == legacy_mode
            assert track.time_on_heating_in_seconds == legacy_heat
            assert track.time_on_cooling_in_seconds == legacy_cool
            assert track.time_off_in_seconds == legacy_off

            # Structural invariants.
            assert track.elapsed_time_in_seconds >= seconds_per_timestep
            timers = (track.time_on_heating_in_seconds, track.time_on_cooling_in_seconds, track.time_off_in_seconds)
            assert sum(1 for value in timers if value > 0) == 1
            assert sum(timers) == track.elapsed_time_in_seconds

            # Minimum-time enforcement invariants.
            if prev_track.mode is HeatPumpMode.OFF and prev_track.elapsed_time_in_seconds < min_idle:
                assert effective is HeatPumpMode.OFF
            if prev_track.mode is HeatPumpMode.COOLING and prev_track.elapsed_time_in_seconds < min_run:
                assert effective is HeatPumpMode.COOLING
            if prev_track.mode.is_heating and prev_track.elapsed_time_in_seconds < min_run:
                assert effective is not HeatPumpMode.OFF


@pytest.mark.base
class TestHeatPumpStateAndIterationSafety:
    """Verify state invariants, save/restore iteration safety, snapshot round-trip, and multi-step trajectories."""

    def test_state_post_init_rejects_invalid_tracks(self) -> None:
        """Catches invalid OperatingTrack types, non-Enum modes, or negative timers on state construction."""
        def make_state(control: OperatingTrack, published: OperatingTrack) -> MoreAdvancedHeatPumpHPLibState:
            return MoreAdvancedHeatPumpHPLibState(
                control=control,
                published=published,
                cumulative_thermal_energy_tot_in_watt_hour=0.0,
                cumulative_thermal_energy_space_heating_in_watt_hour=0.0,
                cumulative_thermal_energy_dhw_in_watt_hour=0.0,
                cumulative_electrical_energy_tot_in_watt_hour=0.0,
                cumulative_electrical_energy_space_heating_in_watt_hour=0.0,
                cumulative_electrical_energy_dhw_in_watt_hour=0.0,
                counter_switch_space_heating=0,
                counter_switch_dhw=0,
                counter_onoff=0,
                delta_t_secondary_side=5.0,
                delta_t_primary_side=0.0,
            )

        with pytest.raises(TypeError, match="control must be an OperatingTrack"):
            make_state((HeatPumpMode.OFF, 0), OperatingTrack.idle())  # type: ignore[arg-type]
        with pytest.raises(TypeError, match="published.mode must be a HeatPumpMode"):
            make_state(OperatingTrack.idle(), OperatingTrack(1, 0))  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="control.elapsed_time_in_seconds"):
            make_state(OperatingTrack(HeatPumpMode.SPACE_HEATING, -60), OperatingTrack.idle())

    def test_self_copy_is_independent_and_preserves_both_tracks(self) -> None:
        """Catches shared mutable state or dropped track fields in MoreAdvancedHeatPumpHPLibState.self_copy."""
        heat_pump = _build_heat_pump()
        heat_pump.state.control = OperatingTrack(HeatPumpMode.SPACE_HEATING, 1500)
        heat_pump.state.published = OperatingTrack(HeatPumpMode.OFF, 900)
        copied = heat_pump.state.self_copy()
        assert copied == heat_pump.state
        assert copied is not heat_pump.state

        heat_pump.state.control = OperatingTrack(HeatPumpMode.COOLING, 60)
        heat_pump.state.published = OperatingTrack(HeatPumpMode.COOLING, 60)
        assert copied.control == OperatingTrack(HeatPumpMode.SPACE_HEATING, 1500)
        assert copied.published == OperatingTrack(HeatPumpMode.OFF, 900)

    @pytest.mark.parametrize("seconds_per_timestep", [60, 900])
    def test_save_restore_iteration_safety_across_conflicting_passes(self, seconds_per_timestep: int) -> None:
        """Catches any state leak across Picard iteration passes when restoring before re-simulating a step."""
        initial_control = OperatingTrack(HeatPumpMode.SPACE_HEATING, 600)
        initial_published = OperatingTrack(HeatPumpMode.SPACE_HEATING, 600)

        dirty_hp = _build_heat_pump(seconds_per_timestep=seconds_per_timestep, cycling_mode=True)
        dirty_hp.state.control = initial_control
        dirty_hp.state.published = initial_published

        clean_hp = _build_heat_pump(seconds_per_timestep=seconds_per_timestep, cycling_mode=True)
        clean_hp.state.control = initial_control
        clean_hp.state.published = initial_published

        # Wire both identically.
        fake_dirty: Dict[str, ComponentOutput] = {}
        fake_clean: Dict[str, ComponentOutput] = {}
        fake_id = ComponentID("Fake")
        for idx, (inp_d, inp_c) in enumerate(zip(dirty_hp.inputs, clean_hp.inputs, strict=True)):
            fd = ComponentOutput("Fake", inp_d.field_name, LoadTypes.ANY, Units.ANY, component_id=fake_id)
            fc = ComponentOutput("Fake", inp_c.field_name, LoadTypes.ANY, Units.ANY, component_id=fake_id)
            fd.global_index = idx
            fc.global_index = idx
            inp_d.source_output = fd
            inp_c.source_output = fc
            fake_dirty[inp_d.field_name] = fd
            fake_clean[inp_c.field_name] = fc
        offset = len(dirty_hp.inputs)
        for idx, (out_d, out_c) in enumerate(zip(dirty_hp.outputs, clean_hp.outputs, strict=True)):
            out_d.global_index = offset + idx
            out_c.global_index = offset + idx
        n_channels = offset + len(dirty_hp.outputs)

        def run_pass(hp: MoreAdvancedHeatPumpHPLib, fakes: Dict[str, ComponentOutput], values: Dict[str, float]) -> SingleTimeStepValues:
            stsv = SingleTimeStepValues(n_channels)
            for key, val in values.items():
                stsv.values[fakes[key].global_index] = float(val)
            hp.i_simulate(5, stsv, False)
            return stsv

        # Save, run multiple conflicting passes (DHW, OFF, ratio-0 SH, COOLING), restore before each.
        dirty_hp.i_save_state()
        for disruptive in (
            _base_step_inputs(dhw_signal=2.0),
            _base_step_inputs(sh_signal=0.0, dhw_signal=0.0),
            _base_step_inputs(sh_signal=1.0, sh_ratio=0.0),
            _base_step_inputs(sh_signal=-1.0, outdoor_c=30.0),
        ):
            dirty_hp.i_restore_state()
            run_pass(dirty_hp, fake_dirty, disruptive)

        # Now restore and execute the target input X on both dirty and clean heat pumps.
        target_input = _base_step_inputs(sh_signal=1.0, sh_ratio=0.5 if seconds_per_timestep == 900 else 1.0)
        dirty_hp.i_restore_state()
        stsv_dirty = run_pass(dirty_hp, fake_dirty, target_input)

        clean_hp.i_save_state()
        stsv_clean = run_pass(clean_hp, fake_clean, target_input)

        assert stsv_dirty.values == stsv_clean.values
        assert dirty_hp.state == clean_hp.state

    def test_divergent_control_and_published_tracks_at_900s_and_snapshot_round_trip(self) -> None:
        """Catches control/published track conflation on a ratio-0 step or broken StateSnapshot round-trip."""
        hp = _build_heat_pump(seconds_per_timestep=900, cycling_mode=True)
        started = OperatingTrack(HeatPumpMode.SPACE_HEATING, 600)
        hp.state.control = started
        hp.state.published = started

        outputs, _ = _wire_and_step(hp, [_base_step_inputs(sh_signal=1.0, sh_ratio=0.0)])
        assert hp.state.control == OperatingTrack(HeatPumpMode.SPACE_HEATING, 1500)
        assert hp.state.published == OperatingTrack(HeatPumpMode.OFF, 900)
        assert outputs[0][MoreAdvancedHeatPumpHPLib.HeatPumpOnOffState] == 0.0
        assert outputs[0][MoreAdvancedHeatPumpHPLib.TimeOnHeating] == 0.0
        assert outputs[0][MoreAdvancedHeatPumpHPLib.TimeOff] == 900.0

        # Snapshot and restore onto a fresh component in a completely different state.
        snapshot = StateSnapshot.take(hp)
        restored = _build_heat_pump(seconds_per_timestep=900, cycling_mode=True)
        restored.state.control = OperatingTrack(HeatPumpMode.COOLING, 1800)
        restored.state.published = OperatingTrack(HeatPumpMode.COOLING, 1800)
        StateSnapshot.restore(restored, snapshot)
        assert restored.state.control == OperatingTrack(HeatPumpMode.SPACE_HEATING, 1500)
        assert restored.state.published == OperatingTrack(HeatPumpMode.OFF, 900)

    def test_multi_step_cycling_trajectory_enforces_handover_holds_and_counters(self) -> None:
        """Catches broken mode/timer progression across cold start, SH->DHW handover, minimum-run hold, and idle hold."""
        hp = _build_heat_pump(
            seconds_per_timestep=300,
            cycling_mode=True,
            minimum_running_time_in_seconds=600,
            minimum_idle_time_in_seconds=600,
        )
        # Start after resting 600 s so step 0 starts immediately.
        hp.state.control = OperatingTrack.idle(600)
        hp.state.published = OperatingTrack.idle(600)

        steps = [
            _base_step_inputs(sh_signal=1.0),  # step 0: OFF(600) -> SH, elapsed 300 (<600)
            _base_step_inputs(dhw_signal=2.0),  # step 1: SH(300) -> DHW allowed, shared heating timer -> 600
            _base_step_inputs(sh_signal=0.0, dhw_signal=0.0),  # step 2: DHW(600) -> OFF obeyed, elapsed 300 (<600)
            _base_step_inputs(sh_signal=1.0),  # step 3: OFF(300) held OFF by min_idle, elapsed -> 600
            _base_step_inputs(sh_signal=1.0),  # step 4: OFF(600) -> SH starts, elapsed 300 (<600)
            _base_step_inputs(sh_signal=0.0),  # step 5: SH(300) held SH by min_run, elapsed -> 600
        ]
        outputs, _ = _wire_and_step(hp, steps)

        expected_published_modes = [1.0, 2.0, 0.0, 0.0, 1.0, 1.0]
        expected_time_on_heating = [300.0, 600.0, 0.0, 0.0, 300.0, 600.0]
        expected_time_off = [0.0, 0.0, 300.0, 600.0, 0.0, 0.0]
        expected_on_off_counters = [1.0, 1.0, 1.0, 1.0, 2.0, 2.0]

        assert [row[MoreAdvancedHeatPumpHPLib.HeatPumpOnOffState] for row in outputs] == expected_published_modes
        assert [row[MoreAdvancedHeatPumpHPLib.TimeOnHeating] for row in outputs] == expected_time_on_heating
        assert [row[MoreAdvancedHeatPumpHPLib.TimeOff] for row in outputs] == expected_time_off
        assert [row[MoreAdvancedHeatPumpHPLib.CounterOnOff] for row in outputs] == expected_on_off_counters
        assert hp.state.control == OperatingTrack(HeatPumpMode.SPACE_HEATING, 600)
        assert hp.state.published == OperatingTrack(HeatPumpMode.SPACE_HEATING, 600)
