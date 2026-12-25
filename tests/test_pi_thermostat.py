"""Unit tests for the pure PI room-thermostat valve subcomponent on hand numbers."""

import pytest

from hisim.subcomponents.pi_thermostat import PiThermostatValve, PiValveSecantMemory

pytestmark = pytest.mark.base


class TestPiThermostatValve:
    """Band, integral anti-windup, bracketed secant convergence and hold rule on hand numbers."""

    def test_centred_two_kelvin_proportional_band(self) -> None:
        """At zero integral, 2 K band gives 0.5 at setpoint, 1.0 at -1 K, 0.0 at +1 K, clamped outside."""
        valve = PiThermostatValve()
        assert valve.target_opening(error_in_kelvin=0.0, integral=0.0) == pytest.approx(0.5)
        assert valve.target_opening(error_in_kelvin=1.0, integral=0.0) == pytest.approx(1.0)
        assert valve.target_opening(error_in_kelvin=3.0, integral=0.0) == pytest.approx(1.0)
        assert valve.target_opening(error_in_kelvin=-1.0, integral=0.0) == pytest.approx(0.0)
        assert valve.target_opening(error_in_kelvin=-3.0, integral=0.0) == pytest.approx(0.0)
        # Integral shifts the band linearly
        assert valve.target_opening(error_in_kelvin=0.0, integral=0.25) == pytest.approx(0.75)
        assert valve.target_opening(error_in_kelvin=0.0, integral=-0.75) == pytest.approx(0.0)

    def test_integral_updates_once_per_step_with_anti_windup_and_season_reset(self) -> None:
        """Integral integrates error/band * dt/T_i, halts on saturation in error direction, and resets when inactive."""
        valve = PiThermostatValve(proportional_band_in_kelvin=2.0, integral_time_in_seconds=3600.0)
        # 1 K error over 900 s with 2 K band and 3600 s T_i: (1/2) * (900/3600) = 0.125
        assert valve.next_integral(
            integral=0.0, error_in_kelvin=1.0, opening=0.5, seconds_per_timestep=900, active=True
        ) == pytest.approx(0.125)
        # Anti-windup at upper saturation: error > 0 does not integrate
        assert valve.next_integral(
            integral=0.4, error_in_kelvin=1.5, opening=1.0, seconds_per_timestep=900, active=True
        ) == pytest.approx(0.4)
        # Error < 0 at upper saturation unwinds the integral
        assert valve.next_integral(
            integral=0.4, error_in_kelvin=-1.0, opening=1.0, seconds_per_timestep=900, active=True
        ) == pytest.approx(0.275)
        # Anti-windup at lower saturation: error < 0 does not integrate
        assert valve.next_integral(
            integral=-0.3, error_in_kelvin=-1.0, opening=0.0, seconds_per_timestep=900, active=True
        ) == pytest.approx(-0.3)
        # Clamped to [-1, 1]
        assert valve.next_integral(
            integral=0.95, error_in_kelvin=2.0, opening=0.5, seconds_per_timestep=900, active=True
        ) == pytest.approx(1.0)
        # Inactive season resets integral to 0
        assert valve.next_integral(
            integral=0.5, error_in_kelvin=1.0, opening=0.5, seconds_per_timestep=900, active=False
        ) == pytest.approx(0.0)

    def test_bracketed_secant_converges_for_high_loop_gain_plant(self) -> None:
        """A plant with loop gain G = 4 (where plain iteration diverges) converges within a few secant passes."""
        valve = PiThermostatValve()
        # Plant: T_room(u) = 16.0 + 8.0 * u; setpoint = 20.0 -> error = 4 - 8u -> P(u) = (5 - 8u)/2 = 2.5 - 4u
        # Fixed point: 2.5 - 4u = u => u* = 0.5, loop gain G = -dP/du = 4 > 1.
        opening = 0.0
        memory = PiValveSecantMemory()
        converged_pass = None
        for pass_index in range(12):
            room_temp = 16.0 + 8.0 * opening
            target = valve.target_opening(error_in_kelvin=20.0 - room_temp, integral=0.0)
            result = valve.step_opening(
                target=target, previous_opening=opening, timestep=1, active_mode=1, memory=memory
            )
            if result.opening == opening:
                converged_pass = pass_index
                break
            opening = result.opening
            memory = result.memory
        assert converged_pass is not None
        assert converged_pass <= 8
        assert opening == pytest.approx(0.5, abs=1e-4)

    def test_bracketed_secant_reaches_upper_saturation_quickly(self) -> None:
        """When the room stays cold even at u=1, secant tests u=1 directly and settles in <= 3 passes."""
        valve = PiThermostatValve()
        opening = 0.0
        memory = PiValveSecantMemory()
        for _ in range(4):
            target = valve.target_opening(error_in_kelvin=5.0, integral=0.0)
            result = valve.step_opening(
                target=target, previous_opening=opening, timestep=1, active_mode=1, memory=memory
            )
            opening = result.opening
            memory = result.memory
        assert opening == 1.0

    def test_hold_rule_and_closed_threshold(self) -> None:
        """Tiny changes below hold_tolerance hold the previous opening; openings below closed_threshold snap to 0."""
        valve = PiThermostatValve(hold_tolerance=1e-4, closed_threshold=1e-5)
        result = valve.step_opening(
            target=0.50005, previous_opening=0.5, timestep=1, active_mode=1, memory=PiValveSecantMemory()
        )
        assert result.opening == 0.5
        tiny = valve.step_opening(
            target=1e-6, previous_opening=0.0, timestep=1, active_mode=1, memory=PiValveSecantMemory()
        )
        assert tiny.opening == 0.0

    def test_secant_memory_resets_on_new_timestep_or_mode_change(self) -> None:
        """A new timestep or a mode switch discards the previous step's bracket."""
        valve = PiThermostatValve()
        stale = PiValveSecantMemory(
            timestep=1, active_mode=1, bracket_low=0.4, bracket_high=0.6, last_opening=0.5, last_residual=0.01
        )
        result = valve.step_opening(target=1.0, previous_opening=0.0, timestep=2, active_mode=1, memory=stale)
        assert result.opening == pytest.approx(0.3)
        assert result.memory.timestep == 2
        assert result.memory.bracket_low == 0.0
        assert result.memory.bracket_high == 1.0

    def test_pass_zero_warm_start_does_not_trap_bracket_when_room_drops(self) -> None:
        """Pass 0 seeing a warm-started temperature from step t-1 must not lock a stale upper bound for step t."""
        valve = PiThermostatValve()
        # Pass 0 reads warm-started room temp (residual < 0) before Building has run step 10.
        pass0 = valve.step_opening(
            target=0.15, previous_opening=0.175, timestep=10, active_mode=1, memory=PiValveSecantMemory()
        )
        assert pass0.memory.bracket_low == 0.0
        assert pass0.memory.bracket_high == 1.0
        assert pass0.memory.last_opening is None
        # Pass 1 now sees step 10's real cold room (true root around u = 0.25 > 0.175); opening must rise past 0.175.
        opening = pass0.opening
        memory = pass0.memory
        for _ in range(10):
            room_temp = 18.8 + 4.8 * opening  # fixed point: P(u) = (21 - (18.8 + 4.8u))/2 = 1.1 - 2.4u = u => u* = 1.1/3.4 = 0.3235
            target = valve.target_opening(error_in_kelvin=20.0 - room_temp, integral=0.0)
            res = valve.step_opening(target=target, previous_opening=opening, timestep=10, active_mode=1, memory=memory)
            opening = res.opening
            memory = res.memory
        assert opening == pytest.approx(1.1 / 3.4, abs=1e-4)
