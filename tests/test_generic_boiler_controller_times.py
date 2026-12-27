"""Minimum run and idle time enforcement for :class:`hisim.components.generic_boiler.GenericBoilerController`.

Checks that the controller records its switch-on and switch-off steps in its state, keeps both minimum times in the
steps that follow, changes freely between space heating and hot water, may heat in the first step of a run, does not
count hot-water priority time while the minimum resting time keeps it off, survives repeated and forced passes, and
asks for no fire once the tank is at its aim above the part-load threshold.
"""

from typing import Dict, List, Tuple

import pytest

from hisim import component as cp
from hisim.components.generic_boiler import GenericBoiler, GenericBoilerConfig, GenericBoilerController, GenericBoilerControllerConfig, GenericBoilerControllerState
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
        #: DHW tank temperature above the 60 °C aim, so hot water is satisfied, in °C.
        self.tank_satisfied_in_celsius: float = 62.0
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
        tank_temperature_in_celsius = self.TANK_COLD_IN_CELSIUS if dhw else self.tank_satisfied_in_celsius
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
    """Catches a controller whose initial deactivation_timestep=0 locks out heating at step 0."""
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

    # Stay idle through step 9 so the switch-on occurs well past the first steps of the run.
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


@pytest.mark.parametrize(
    ("seconds_per_timestep", "tank_temperature_in_celsius", "expected_ratio", "expected_control_signal"),
    [(900, 62.0, 0.0, 0.0), (60, 62.0, 1.0, 1.0), (60, 71.0, 1.0, 0.0)],
)
def test_a_hot_water_step_held_by_the_minimum_runtime_sends_no_signal_when_it_asks_for_no_fire(
    seconds_per_timestep: int, tank_temperature_in_celsius: float, expected_ratio: float, expected_control_signal: float
) -> None:
    """Catches a controller that asks for no hot water but still sends the control signal of full power.

    The tank is above its 60 °C aim, and only the minimum running time keeps the hot-water mode. At 900 s the requested
    ratio is 0, so the signal is 0 too. At 60 s the charge goes on at full signal, until the tank reaches the 70 °C of
    the supply and no lift is left.
    """
    rig = ControllerStepRig(seconds_per_timestep=seconds_per_timestep)
    rig.tank_satisfied_in_celsius = tank_temperature_in_celsius
    mode_10, state_10 = rig.simulate_and_commit(10, space_heating=False, dhw=True, heating_season=False)
    assert (mode_10, state_10.control_signal) == (HeatingMode.DOMESTIC_HOT_WATER, 1.0)

    mode_11, state_11 = rig.simulate_and_commit(11, space_heating=False, dhw=False, heating_season=False)

    assert mode_11 == HeatingMode.DOMESTIC_HOT_WATER
    assert state_11.requested_part_load_ratio_dhw == expected_ratio
    assert rig.stsv.values[rig.controller.control_signal_to_generic_boiler_channel.global_index] == expected_control_signal


def test_a_wood_chip_burner_held_lit_after_a_hot_water_charge_burns_at_its_minimal_power_into_the_buffer() -> None:
    """Catches a burner burning at full power after the tank reached its aim, the real controller driving the boiler.

    At 900 s the charge of step 10 lights the burner. In step 11 the tank is at its aim: the controller holds the
    hot-water mode and asks for no fire, and the burner's own minimum firing time keeps it lit. It then burns at its
    minimal power, a twelfth of its maximal one, into the space-heating buffer, and charges no hot water.
    """
    rig = ControllerStepRig(seconds_per_timestep=900)
    config = GenericBoilerConfig.preset_wood_chips("WoodChipBoiler").resolve(
        SizingContext(heating_load_in_watt=12000.0, number_of_apartments=1)
    )
    boiler = GenericBoiler(rig.controller.my_simulation_parameters, config)
    controller = rig.controller
    for boiler_input, command in (
        (boiler.control_signal_channel, controller.control_signal_to_generic_boiler_channel),
        (boiler.operating_mode_channel, controller.operating_mode_channel),
        (boiler.temperature_delta_channel, controller.temperature_delta_channel),
        (boiler.is_modulating_channel, controller.is_modulating_channel),
        (boiler.supply_temperature_set_for_dhw_in_celsius_channel, controller.supply_temperature_set_for_dhw_in_celsius_channel),
        (boiler.dhw_part_load_command.requested_ratio_channel, controller.dhw_part_load.requested_ratio_channel),
        (boiler.space_heating_part_load_command.requested_ratio_channel, controller.space_heating_part_load.requested_ratio_channel),
        (boiler.control_signal_for_space_heating_remainder_channel, controller.control_signal_for_space_heating_remainder_channel),
        (boiler.temperature_delta_for_space_heating_remainder_channel, controller.temperature_delta_for_space_heating_remainder_channel),
        (boiler.water_input_temperature_sh_channel, rig.fakes[GenericBoilerController.WaterTemperatureInputFromWaterStorage]),
        (boiler.water_input_temperature_dhw_channel, rig.fakes[GenericBoilerController.WaterTemperatureInputFromDHWStorage]),
    ):
        boiler_input.source_output = command
    components = [*rig.fakes.values(), controller, boiler]
    fft.add_global_index_of_components(components)
    rig.stsv = cp.SingleTimeStepValues(fft.get_number_of_outputs(components))

    def step(timestep: int, *, dhw: bool) -> Tuple[float, float, float]:
        """Run one step of both; return the fuel power, the buffer's heat and the tank's heat, in W."""
        rig.simulate_and_commit(timestep, space_heating=False, dhw=dhw, heating_season=False)
        boiler.i_restore_state()
        boiler.i_simulate(timestep, rig.stsv, False)
        boiler.i_save_state()
        fuel, buffer, tank = (
            float(rig.stsv.values[channel.global_index])
            for channel in (boiler.total_fuel_input_power_channel, boiler.thermal_output_power_sh_channel, boiler.thermal_output_power_dhw_channel)
        )
        return fuel, buffer, tank

    fuel_in_watt, buffer_heat_in_watt, tank_heat_in_watt = step(10, dhw=True)
    assert fuel_in_watt == pytest.approx(boiler.burner.maximal_power_in_watt)
    assert buffer_heat_in_watt == 0.0 and tank_heat_in_watt > 0.0

    fuel_in_watt, buffer_heat_in_watt, tank_heat_in_watt = step(11, dhw=False)
    assert fuel_in_watt == pytest.approx(boiler.burner.maximal_power_in_watt / 12.0)
    assert buffer_heat_in_watt > 0.0 and tank_heat_in_watt == 0.0
