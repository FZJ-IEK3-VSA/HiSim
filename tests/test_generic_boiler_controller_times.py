"""Minimum run and idle time enforcement for :class:`hisim.components.generic_boiler.GenericBoilerController`.

Checks that the controller records its switch-on and switch-off steps in its immutable state, enforces both
minimums across subsequent timesteps, allows mode changes between active heating modes without triggering a false
OFF transition, does not lock out startup at timestep 0 before any switch has occurred, does not advance the
hot-water priority timer while forced OFF by minimum resting time, and preserves save/restore and forced-pass
safety.
"""

from typing import Dict, List, Tuple

import pytest

from hisim import component as cp, loadtypes as lt
from hisim.components.generic_boiler import (
    GenericBoiler,
    GenericBoilerConfig,
    GenericBoilerController,
    GenericBoilerControllerConfig,
    GenericBoilerControllerState,
)
from hisim.config import ComponentID, DisplayConfig, SizingContext
from hisim.loadtypes import HeatingMode
from hisim.simulationparameters import SimulationParameters
from hisim.subcomponents.priority import HotWaterPriorityTimer
from tests import functions_for_testing as fft

pytestmark = pytest.mark.base


class ControllerStepRig:
    """Isolated :class:`GenericBoilerController` wired to fake input outputs for multi-step unit tests."""

    #: Supply temperature set point of the heating curve in every test step, in °C.
    SUPPLY_SET_IN_CELSIUS: float = 45.0
    #: Buffer temperature well below the 45 °C heating curve so space heating demands heat, in °C.
    BUFFER_COLD_IN_CELSIUS: float = 35.0
    #: Buffer temperature well above the 45 °C curve + 5 K offset + 10 K hysteresis so space heating is satisfied, in °C.
    BUFFER_HOT_IN_CELSIUS: float = 65.0
    #: DHW tank temperature below the 50 °C switch-on point so hot water demands heat, in °C.
    TANK_COLD_IN_CELSIUS: float = 45.0
    #: DHW tank temperature at/above the 60 °C aim so hot water is satisfied, in °C.
    TANK_HOT_IN_CELSIUS: float = 62.0

    def __init__(
        self,
        *,
        seconds_per_timestep: int = 900,
        minimum_runtime_in_seconds: float = 1800.0,
        minimum_resting_time_in_seconds: float = 1800.0,
        with_domestic_hot_water_preparation: bool = True,
        is_modulating: bool = False,
        maximum_hot_water_priority_time_in_seconds: float = 900.0,
        space_heating_interval_after_hot_water_priority_in_seconds: float = 900.0,
    ) -> None:
        """Build a controller with fake sources for every declared input channel.

        Args:
            seconds_per_timestep: Step length, in s.
            minimum_runtime_in_seconds: Minimum active duration after switching on, in s.
            minimum_resting_time_in_seconds: Minimum OFF duration after switching off, in s.
            with_domestic_hot_water_preparation: Whether DHW preparation is enabled.
            is_modulating: Whether the controller modulates power or runs on/off.
            maximum_hot_water_priority_time_in_seconds: Maximum consecutive DHW priority duration, in s.
            space_heating_interval_after_hot_water_priority_in_seconds: Space-heating interval after DHW interruption, in s.
        """
        preset = GenericBoilerControllerConfig.preset_modulating if is_modulating else GenericBoilerControllerConfig.preset_on_off
        config = preset("BoilerController").resolve(
            SizingContext(maximal_thermal_power_in_watt=20000.0, minimal_thermal_power_in_watt=4000.0)
        )
        config.minimum_runtime_in_seconds = minimum_runtime_in_seconds
        config.minimum_resting_time_in_seconds = minimum_resting_time_in_seconds
        config.with_domestic_hot_water_preparation = with_domestic_hot_water_preparation
        config.maximum_hot_water_priority_time_in_seconds = maximum_hot_water_priority_time_in_seconds
        config.space_heating_interval_after_hot_water_priority_in_seconds = (
            space_heating_interval_after_hot_water_priority_in_seconds
        )
        parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=seconds_per_timestep)
        self.controller = GenericBoilerController(parameters, config, DisplayConfig())
        self.fakes: Dict[str, cp.ComponentOutput] = {}
        fake_list: List[cp.ComponentOutput] = []
        for component_input in self.controller.inputs:
            fake = cp.ComponentOutput(
                "FakeSource",
                component_input.field_name,
                component_input.loadtype,
                component_input.unit,
                component_id=ComponentID(name="FakeSource"),
            )
            component_input.source_output = fake
            self.fakes[component_input.field_name] = fake
            fake_list.append(fake)
        fft.add_global_index_of_components([*fake_list, self.controller])
        self.stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([*fake_list, self.controller]))

    def set_demand(
        self,
        *,
        space_heating: bool,
        dhw: bool = False,
        heating_season: bool = True,
    ) -> None:
        """Populate input channels for the requested space-heating and DHW demand combination.

        Args:
            space_heating: Whether the buffer temperature calls for space heating.
            dhw: Whether the DHW tank temperature calls for a hot-water charge.
            heating_season: Whether the heating curve reports heating season.
        """
        buffer_temperature_in_celsius = self.BUFFER_COLD_IN_CELSIUS if space_heating else self.BUFFER_HOT_IN_CELSIUS
        tank_temperature_in_celsius = self.TANK_COLD_IN_CELSIUS if dhw else self.TANK_HOT_IN_CELSIUS
        values: Dict[str, float] = {
            GenericBoilerController.WaterTemperatureInputFromWaterStorage: buffer_temperature_in_celsius,
            GenericBoilerController.WaterTemperatureAtEndOfStepFromWaterStorageInCelsius: buffer_temperature_in_celsius,
            GenericBoilerController.WaterTemperatureAtEndOfStepWithoutBoilerFromWaterStorageInCelsius: buffer_temperature_in_celsius,
            GenericBoilerController.ActualPartLoadRatioSh: 1.0,
            GenericBoilerController.ActualControlSignalShAsFraction: 1.0,
            GenericBoilerController.SpaceHeatingSupplyTemperatureSetInCelsius: self.SUPPLY_SET_IN_CELSIUS,
            GenericBoilerController.HeatingSeason: 1.0 if heating_season else 0.0,
            GenericBoilerController.WaterTemperatureInputFromDHWStorage: tank_temperature_in_celsius,
            GenericBoilerController.WaterTemperatureAtEndOfStepFromDHWStorageInCelsius: tank_temperature_in_celsius,
            GenericBoilerController.WaterTemperatureAtEndOfStepWithoutBoilerFromDHWStorageInCelsius: tank_temperature_in_celsius,
            GenericBoilerController.ActualPartLoadRatioDhw: 1.0,
        }
        for field_name, fake in self.fakes.items():
            self.stsv.values[fake.global_index] = values.get(field_name, 0.0)

    def simulate_and_commit(
        self,
        timestep: int,
        *,
        space_heating: bool,
        dhw: bool = False,
        heating_season: bool = True,
    ) -> Tuple[HeatingMode, GenericBoilerControllerState]:
        """Run one converged step (restore, simulate, save) and return the published mode and committed state.

        Args:
            timestep: Step index.
            space_heating: Whether space heating demands heat.
            dhw: Whether DHW demands heat.
            heating_season: Whether it is heating season.

        Returns:
            The published :class:`HeatingMode` and the newly committed :class:`GenericBoilerControllerState`.
        """
        self.set_demand(space_heating=space_heating, dhw=dhw, heating_season=heating_season)
        self.controller.i_restore_state()
        self.controller.i_simulate(timestep, self.stsv, False)
        self.controller.i_save_state()
        published_mode = HeatingMode(int(self.stsv.values[self.controller.operating_mode_channel.global_index]))
        return published_mode, self.controller.state_at_step_start


def test_startup_at_timestep_zero_has_no_false_resting_lockout() -> None:
    """Catches a controller whose initial deactivation_timestep=0 falsely locks out heating at step 0."""
    rig = ControllerStepRig(seconds_per_timestep=900, minimum_runtime_in_seconds=1800.0, minimum_resting_time_in_seconds=1800.0)
    initial = rig.controller.initial_state()
    assert initial.activation_timestep is None
    assert initial.deactivation_timestep is None

    mode, committed = rig.simulate_and_commit(0, space_heating=True)

    assert mode == HeatingMode.SPACE_HEATING
    assert committed.activation_timestep == 0
    assert committed.deactivation_timestep is None


def test_minimum_runtime_holds_active_mode_across_subsequent_timesteps_after_switch_on() -> None:
    """Catches activation_timestep not being recorded on OFF->ON transitions or not holding active mode."""
    rig = ControllerStepRig(seconds_per_timestep=900, minimum_runtime_in_seconds=1800.0, minimum_resting_time_in_seconds=1800.0)

    # Stay idle through step 9 so the switch-on occurs well past step 0 (where the old hardcoded 0 failed).
    mode_9, state_9 = rig.simulate_and_commit(9, space_heating=False)
    assert mode_9 == HeatingMode.OFF
    assert state_9.activation_timestep is None

    # Step 10: OFF -> SH records activation_timestep=10 (1st active step of 2).
    mode_10, state_10 = rig.simulate_and_commit(10, space_heating=True)
    assert mode_10 == HeatingMode.SPACE_HEATING
    assert state_10.activation_timestep == 10

    # Step 11: demand disappears, but 10 + 2 > 11 holds SH (2nd active step of 2).
    mode_11, state_11 = rig.simulate_and_commit(11, space_heating=False)
    assert mode_11 == HeatingMode.SPACE_HEATING
    assert state_11.activation_timestep == 10
    assert state_11.deactivation_timestep is None

    # Step 12: minimum runtime satisfied (10 + 2 == 12), switches OFF and records deactivation_timestep=12.
    mode_12, state_12 = rig.simulate_and_commit(12, space_heating=False)
    assert mode_12 == HeatingMode.OFF
    assert state_12.activation_timestep == 10
    assert state_12.deactivation_timestep == 12


def test_minimum_resting_time_locks_out_restart_across_subsequent_timesteps_after_switch_off() -> None:
    """Catches deactivation_timestep not being recorded on ON->OFF transitions or not enforcing minimum idle time."""
    rig = ControllerStepRig(seconds_per_timestep=900, minimum_runtime_in_seconds=900.0, minimum_resting_time_in_seconds=1800.0)

    # Step 10: OFF -> SH (1 step runtime satisfies 900 s).
    mode_10, state_10 = rig.simulate_and_commit(10, space_heating=True)
    assert mode_10 == HeatingMode.SPACE_HEATING
    assert state_10.activation_timestep == 10

    # Step 11: SH -> OFF records deactivation_timestep=11 (1st idle step of 2).
    mode_11, state_11 = rig.simulate_and_commit(11, space_heating=False)
    assert mode_11 == HeatingMode.OFF
    assert state_11.deactivation_timestep == 11

    # Step 12: demand returns, but 11 + 2 > 12 keeps controller OFF (2nd idle step of 2).
    mode_12, state_12 = rig.simulate_and_commit(12, space_heating=True)
    assert mode_12 == HeatingMode.OFF
    assert state_12.deactivation_timestep == 11
    assert state_12.activation_timestep == 10

    # Step 13: minimum resting time satisfied (11 + 2 == 13), switches ON and updates activation_timestep=13.
    mode_13, state_13 = rig.simulate_and_commit(13, space_heating=True)
    assert mode_13 == HeatingMode.SPACE_HEATING
    assert state_13.activation_timestep == 13
    assert state_13.deactivation_timestep == 11


def test_minimum_runtime_and_resting_time_at_60_second_resolution() -> None:
    """Catches step-count scaling errors at 60 s resolution where 180 s runtime and 120 s resting are 3 and 2 steps."""
    rig = ControllerStepRig(seconds_per_timestep=60, minimum_runtime_in_seconds=180.0, minimum_resting_time_in_seconds=120.0)

    # Switch on at step 20, drop demand immediately: must stay active on steps 20, 21, 22 (3 steps) and turn off at 23.
    assert rig.simulate_and_commit(20, space_heating=True)[0] == HeatingMode.SPACE_HEATING
    assert rig.simulate_and_commit(21, space_heating=False)[0] == HeatingMode.SPACE_HEATING
    assert rig.simulate_and_commit(22, space_heating=False)[0] == HeatingMode.SPACE_HEATING
    mode_23, state_23 = rig.simulate_and_commit(23, space_heating=False)
    assert mode_23 == HeatingMode.OFF
    assert state_23.deactivation_timestep == 23

    # Demand returns immediately: must stay OFF on steps 23 and 24 (2 steps) and switch back on at step 25.
    assert rig.simulate_and_commit(24, space_heating=True)[0] == HeatingMode.OFF
    mode_25, state_25 = rig.simulate_and_commit(25, space_heating=True)
    assert mode_25 == HeatingMode.SPACE_HEATING
    assert state_25.activation_timestep == 25


def test_switching_between_space_heating_and_dhw_while_active_does_not_trigger_lockout_or_reset_activation() -> None:
    """Catches active-to-active mode switches (SH<->DHW) being misclassified as OFF transitions."""
    rig = ControllerStepRig(seconds_per_timestep=900, minimum_runtime_in_seconds=1800.0, minimum_resting_time_in_seconds=1800.0)

    # Step 10: OFF -> SH, activation_timestep=10.
    mode_10, state_10 = rig.simulate_and_commit(10, space_heating=True, dhw=False)
    assert mode_10 == HeatingMode.SPACE_HEATING
    assert state_10.activation_timestep == 10

    # Step 11: SH -> DHW (both active) must be allowed immediately and preserve activation_timestep=10.
    mode_11, state_11 = rig.simulate_and_commit(11, space_heating=False, dhw=True)
    assert mode_11 == HeatingMode.DOMESTIC_HOT_WATER
    assert state_11.activation_timestep == 10
    assert state_11.deactivation_timestep is None

    # Step 12: DHW -> SH via HotWaterPriorityLimit or demand change must also preserve activation_timestep=10.
    mode_12, state_12 = rig.simulate_and_commit(12, space_heating=True, dhw=True)
    assert mode_12 == HeatingMode.SPACE_HEATING
    assert state_12.activation_timestep == 10
    assert state_12.deactivation_timestep is None

    # Step 13: total active time is 3 steps >= 2, so switching OFF is allowed immediately.
    mode_13, state_13 = rig.simulate_and_commit(13, space_heating=False, dhw=False)
    assert mode_13 == HeatingMode.OFF
    assert state_13.deactivation_timestep == 13


def test_minimum_resting_lockout_does_not_advance_hot_water_priority_timer() -> None:
    """Catches HotWaterPriorityLimit counting priority time while enforce_minimum_run_and_idle_times forces OFF."""
    rig = ControllerStepRig(
        seconds_per_timestep=900,
        minimum_runtime_in_seconds=900.0,
        minimum_resting_time_in_seconds=1800.0,
        maximum_hot_water_priority_time_in_seconds=900.0,
        space_heating_interval_after_hot_water_priority_in_seconds=900.0,
    )

    # Run at step 10 and turn off at step 11 -> locked OFF at step 12.
    assert rig.simulate_and_commit(10, space_heating=True)[0] == HeatingMode.SPACE_HEATING
    assert rig.simulate_and_commit(11, space_heating=False)[0] == HeatingMode.OFF

    # Step 12: both SH and DHW demand heat, but controller is locked OFF; priority timer must stay idle.
    mode_12, state_12 = rig.simulate_and_commit(12, space_heating=True, dhw=True)
    assert mode_12 == HeatingMode.OFF
    assert state_12.hot_water_priority_timer == HotWaterPriorityTimer()

    # Step 13: resting time expires; DHW must get its full first priority step rather than being pre-interrupted.
    mode_13, state_13 = rig.simulate_and_commit(13, space_heating=True, dhw=True)
    assert mode_13 == HeatingMode.DOMESTIC_HOT_WATER
    assert state_13.hot_water_priority_timer.charge_time_in_seconds == 900.0


def test_save_restore_and_forced_pass_preserve_activation_and_deactivation_timesteps() -> None:
    """Catches dirty convergence passes leaking switch timesteps or forced passes dropping them."""
    rig = ControllerStepRig(seconds_per_timestep=900, minimum_runtime_in_seconds=1800.0, minimum_resting_time_in_seconds=1800.0)

    # Step 10, dirty pass 1: demand switches OFF -> SH (tentatively sets activation_timestep=10 in last free pass).
    rig.set_demand(space_heating=True)
    rig.controller.i_restore_state()
    rig.controller.i_simulate(10, rig.stsv, False)
    dirty_state = rig.controller.state_of_last_free_pass
    assert dirty_state.activation_timestep == 10
    assert rig.controller.state_at_step_start.activation_timestep is None

    # Step 10, clean pass 2 after restore: demand is absent -> activation_timestep must NOT leak from dirty pass.
    rig.set_demand(space_heating=False)
    rig.controller.i_restore_state()
    rig.controller.i_simulate(10, rig.stsv, False)
    clean_state = rig.controller.state_of_last_free_pass
    assert clean_state.mode == HeatingMode.OFF
    assert clean_state.activation_timestep is None
    rig.controller.i_save_state()
    committed_step_10 = rig.controller.state_at_step_start
    assert committed_step_10.activation_timestep is None

    # Step 11: unforced pass switches OFF -> SH, then forced pass with different inputs holds the unforced decision.
    rig.set_demand(space_heating=True)
    rig.controller.i_restore_state()
    rig.controller.i_simulate(11, rig.stsv, False)
    rig.set_demand(space_heating=False)
    rig.controller.i_restore_state()
    rig.controller.i_simulate(11, rig.stsv, True)
    assert HeatingMode(int(rig.stsv.values[rig.controller.operating_mode_channel.global_index])) == HeatingMode.SPACE_HEATING
    rig.controller.i_save_state()
    committed_step_11 = rig.controller.state_at_step_start
    assert committed_step_11.mode == HeatingMode.SPACE_HEATING
    assert committed_step_11.activation_timestep == 11


def test_zero_minimum_runtime_and_zero_minimum_resting_time_allow_immediate_switching() -> None:
    """Catches zero minimum times erroneously blocking OFF->ON or ON->OFF transitions on consecutive steps."""
    rig = ControllerStepRig(seconds_per_timestep=900, minimum_runtime_in_seconds=0.0, minimum_resting_time_in_seconds=0.0)

    assert rig.simulate_and_commit(0, space_heating=True)[0] == HeatingMode.SPACE_HEATING
    assert rig.simulate_and_commit(1, space_heating=False)[0] == HeatingMode.OFF
    assert rig.simulate_and_commit(2, space_heating=True)[0] == HeatingMode.SPACE_HEATING
    assert rig.simulate_and_commit(3, space_heating=False)[0] == HeatingMode.OFF


def test_parallel_heating_mode_is_treated_as_active_by_minimum_time_enforcement() -> None:
    """Catches SPACE_HEATING_AND_DOMESTIC_HOT_WATER_IN_PARALLEL being mishandled as inactive or triggering lockout."""
    rig = ControllerStepRig(seconds_per_timestep=900, minimum_runtime_in_seconds=1800.0, minimum_resting_time_in_seconds=1800.0)
    parallel = HeatingMode.SPACE_HEATING_AND_DOMESTIC_HOT_WATER_IN_PARALLEL
    base = rig.controller.initial_state()

    # Active in parallel mode since step 10: held on at step 11 when OFF is requested, allowed to turn off at step 12.
    active_state = base._replace(mode=parallel, activation_timestep=10)
    assert rig.controller.enforce_minimum_run_and_idle_times(active_state, HeatingMode.OFF, timestep=11) == parallel
    assert rig.controller.enforce_minimum_run_and_idle_times(active_state, HeatingMode.OFF, timestep=12) == HeatingMode.OFF
    # Switching from parallel mode to SH while active is allowed immediately.
    assert (
        rig.controller.enforce_minimum_run_and_idle_times(active_state, HeatingMode.SPACE_HEATING, timestep=11)
        == HeatingMode.SPACE_HEATING
    )

    # Inactive since step 12: blocked from entering parallel mode at step 13, allowed at step 14.
    idle_state = base._replace(mode=HeatingMode.OFF, deactivation_timestep=12)
    assert rig.controller.enforce_minimum_run_and_idle_times(idle_state, parallel, timestep=13) == HeatingMode.OFF
    assert rig.controller.enforce_minimum_run_and_idle_times(idle_state, parallel, timestep=14) == parallel


def test_burner_held_lit_in_idle_dhw_mode_burns_at_minimal_power_not_full_power() -> None:
    """Catches a held-lit burner burning at full power when the controller holds DHW mode with requested ratio 0.

    When an on/off wood-chip or pellet controller holds DOMESTIC_HOT_WATER for its minimum runtime after the tank
    reaches its 60 °C aim, it sends control_signal=1.0 with requested_part_load_ratio_dhw=0.0. Because no circuit
    requested heat (asked_to_burn=False), BurnerTimes holds the burner lit into the space-heating buffer; that
    burn-out must run at minimal_thermal_power_in_watt, not maximal_thermal_power_in_watt.
    """
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
    config = GenericBoilerConfig.preset_wood_chips("WoodChipBoiler").resolve(
        SizingContext(heating_load_in_watt=12000.0 / 1.1, number_of_apartments=1)
    )
    boiler = GenericBoiler(parameters, config)
    channels = [
        (boiler.control_signal_channel, lt.LoadTypes.ANY, lt.Units.PERCENT),
        (boiler.operating_mode_channel, lt.LoadTypes.ANY, lt.Units.ANY),
        (boiler.temperature_delta_channel, lt.LoadTypes.TEMPERATURE, lt.Units.KELVIN),
        (boiler.water_input_temperature_sh_channel, lt.LoadTypes.TEMPERATURE, lt.Units.CELSIUS),
        (boiler.water_input_temperature_dhw_channel, lt.LoadTypes.TEMPERATURE, lt.Units.CELSIUS),
        (boiler.supply_temperature_set_for_dhw_in_celsius_channel, lt.LoadTypes.TEMPERATURE, lt.Units.CELSIUS),
        (boiler.dhw_part_load_command.requested_ratio_channel, lt.LoadTypes.ANY, lt.Units.FRACTION),
        (boiler.space_heating_part_load_command.requested_ratio_channel, lt.LoadTypes.ANY, lt.Units.FRACTION),
        (boiler.control_signal_for_space_heating_remainder_channel, lt.LoadTypes.ANY, lt.Units.PERCENT),
        (boiler.temperature_delta_for_space_heating_remainder_channel, lt.LoadTypes.TEMPERATURE, lt.Units.KELVIN),
        (boiler.is_modulating_channel, lt.LoadTypes.ANY, lt.Units.BINARY),
    ]
    fakes: Dict[str, cp.ComponentOutput] = {}
    fake_list: List[cp.ComponentOutput] = []
    for index, (channel, load_type, unit) in enumerate(channels):
        fake = cp.ComponentOutput(f"Fake{index}", channel.field_name, load_type, unit, component_id=ComponentID(f"Fake{index}"))
        channel.source_output = fake
        fakes[channel.field_name] = fake
        fake_list.append(fake)
    fft.add_global_index_of_components([*fake_list, boiler])
    stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs([*fake_list, boiler]))

    def step(timestep: int, requested_dhw_ratio: float, tank_temperature_in_celsius: float) -> Tuple[float, float, float]:
        values = {
            GenericBoiler.ControlSignal: 1.0,
            GenericBoiler.OperatingMode: float(HeatingMode.DOMESTIC_HOT_WATER.value),
            GenericBoiler.TemperatureDelta: max(70.0 - tank_temperature_in_celsius, 0.0),
            GenericBoiler.WaterInputTemperatureSh: 35.0,
            GenericBoiler.WaterInputTemperatureDhw: tank_temperature_in_celsius,
            GenericBoiler.SupplyTemperatureSetForDHWInCelsius: 70.0,
            GenericBoiler.RequestedPartLoadRatioDhw: requested_dhw_ratio,
            GenericBoiler.RequestedPartLoadRatioSh: 0.0,
            GenericBoiler.ControlSignalForSpaceHeatingRemainder: 0.0,
            GenericBoiler.TemperatureDeltaForSpaceHeatingRemainderInKelvin: 0.0,
            GenericBoiler.IsModulating: 0.0,
        }
        for name, fake in fakes.items():
            stsv.values[fake.global_index] = values[name]
        boiler.i_restore_state()
        boiler.i_simulate(timestep, stsv, False)
        boiler.i_save_state()
        return (
            float(stsv.values[boiler.total_fuel_input_power_channel.global_index]),
            float(stsv.values[boiler.thermal_output_power_sh_channel.global_index]),
            float(stsv.values[boiler.thermal_output_power_dhw_channel.global_index]),
        )

    # Step 0: active DHW charge lights the wood-chip burner (1 of 4 minimum firing steps).
    fuel_0, sh_0, dhw_0 = step(0, requested_dhw_ratio=1.0, tank_temperature_in_celsius=48.0)
    assert fuel_0 > 0.0 and dhw_0 > 0.0 and sh_0 == 0.0

    # Step 1: tank reached 60 °C, controller still holds DHW mode with control_signal=1.0 and requested_dhw_ratio=0.0.
    fuel_1, sh_1, dhw_1 = step(1, requested_dhw_ratio=0.0, tank_temperature_in_celsius=60.0)
    assert dhw_1 == 0.0
    assert sh_1 > 0.0
    # Must burn at minimal_power_in_watt, not maximal_power_in_watt (12000 W).
    assert fuel_1 == pytest.approx(boiler.burner.minimal_power_in_watt, rel=1e-12)
    assert fuel_1 < boiler.burner.maximal_power_in_watt
    assert boiler.burner_state.is_lit
