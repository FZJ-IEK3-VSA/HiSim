"""Unit tests for the pure PI room-thermostat valve subcomponent on hand numbers."""

from typing import List, Tuple

import pytest

from hisim.subcomponents.pi_thermostat import PiThermostatValve, PiValveDecision, PiValveSecantMemory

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
        valve = PiThermostatValve()
        # 1 K error over 900 s with 2 K band and 3600 s T_i: (1/2) * (900/3600) = 0.125
        assert valve.next_integral(
            integral=0.0, error_in_kelvin=1.0, opening=0.5, seconds_per_timestep=900
        ) == pytest.approx(0.125)
        # Anti-windup at upper saturation: error > 0 does not integrate
        assert valve.next_integral(
            integral=0.4, error_in_kelvin=1.5, opening=1.0, seconds_per_timestep=900
        ) == pytest.approx(0.4)
        # Error < 0 at upper saturation unwinds the integral
        assert valve.next_integral(
            integral=0.4, error_in_kelvin=-1.0, opening=1.0, seconds_per_timestep=900
        ) == pytest.approx(0.275)
        # Anti-windup at lower saturation: error < 0 does not integrate
        assert valve.next_integral(
            integral=-0.3, error_in_kelvin=-1.0, opening=0.0, seconds_per_timestep=900
        ) == pytest.approx(-0.3)
        # A device with only 70 % of its power left is saturated there: more heat cannot come, so the integral waits,
        # whereas just below that ceiling positive error still integrates.
        assert valve.next_integral(
            integral=0.4, error_in_kelvin=1.0, opening=0.7, seconds_per_timestep=900, largest_opening=0.7
        ) == pytest.approx(0.4)
        assert valve.next_integral(
            integral=0.4, error_in_kelvin=1.0, opening=0.6, seconds_per_timestep=900, largest_opening=0.7
        ) == pytest.approx(0.525)
        # Clamped to [-1, 1]
        assert valve.next_integral(
            integral=0.95, error_in_kelvin=2.0, opening=0.5, seconds_per_timestep=900
        ) == pytest.approx(1.0)
        # Outside the heating season nothing is carried into the next one (without cooling)
        half_open = PiValveDecision(state=1, opening=0.5, integral_heating=0.5, integral_cooling=0.0, secant=PiValveSecantMemory())
        out_of_season = valve.decide_step(
            room_temperature_in_celsius=19.0, set_heating_temperature_in_celsius=20.0, set_cooling_temperature_in_celsius=None,
            is_heating_season=False, at_step_start=half_open, last_pass=half_open, timestep=1, seconds_per_timestep=900,
        )
        assert out_of_season == PiValveDecision.shut()
        # Outside the heating season with cooling enabled, heating integral resets to 0 and cooling integrates
        cooling = valve.decide_step(
            room_temperature_in_celsius=25.5, set_heating_temperature_in_celsius=20.0, set_cooling_temperature_in_celsius=25.0,
            is_heating_season=False, at_step_start=half_open, last_pass=half_open, timestep=1, seconds_per_timestep=900,
        )
        assert cooling.state == -1
        assert cooling.opening > 0.0
        assert cooling.integral_heating == 0.0
        assert cooling.integral_cooling == pytest.approx(0.0625)

    def test_a_shut_valve_keeps_only_the_integral_it_is_given(self) -> None:
        """Catches a shut valve that is a little open, or that forgets the integral a controller keeps for later."""
        assert PiValveDecision.shut() == PiValveDecision(
            state=0, opening=0.0, integral_heating=0.0, integral_cooling=0.0, secant=PiValveSecantMemory()
        )
        assert PiValveDecision.shut(integral_heating=0.3) == PiValveDecision(
            state=0, opening=0.0, integral_heating=0.3, integral_cooling=0.0, secant=PiValveSecantMemory()
        )

    @pytest.mark.parametrize(
        ("kwargs", "match"),
        [
            ({"state": 2, "opening": 0.5}, "state"),
            ({"state": True, "opening": 0.5}, "state"),
            ({"state": 1, "opening": 1.5}, "opening"),
            ({"state": 1, "opening": float("nan")}, "opening"),
            ({"state": 1, "opening": 0.0}, "state must be 0"),
            ({"state": 0, "opening": 0.2}, "state must be 0"),
            ({"state": 0, "opening": 0.0, "integral_heating": 1.5}, "integral_heating"),
            ({"state": 0, "opening": 0.0, "integral_cooling": float("nan")}, "integral_cooling"),
        ],
    )
    def test_pi_valve_decision_enforces_domain_invariants(self, kwargs: dict, match: str) -> None:
        """Refuses illegal valve directions, openings, state/opening mismatches or unbounded integrals."""
        params = {
            "state": 0,
            "opening": 0.0,
            "integral_heating": 0.0,
            "integral_cooling": 0.0,
            "secant": PiValveSecantMemory(),
            **kwargs,
        }
        with pytest.raises(ValueError, match=match):
            PiValveDecision(**params)
        with pytest.raises(ValueError, match="integral_heating"):
            PiValveDecision.shut(integral_heating=2.0)

    @pytest.mark.parametrize("bad_largest", [-0.1, 1.1, float("nan"), float("inf")])
    def test_next_integral_refuses_invalid_largest_opening(self, bad_largest: float) -> None:
        """Refuses a largest_opening outside [0, 1] or non-finite rather than silently disabling anti-windup."""
        valve = PiThermostatValve()
        with pytest.raises(ValueError, match="largest_opening"):
            valve.next_integral(
                integral=0.0, error_in_kelvin=1.0, opening=0.5, seconds_per_timestep=900, largest_opening=bad_largest
            )

    @pytest.mark.parametrize(
        ("room", "heat_set", "cool_set", "heating_season"),
        [
            (float("nan"), 20.0, None, True),
            (19.0, float("nan"), None, True),
            (float("inf"), 20.0, None, True),
            (float("nan"), 20.0, 25.0, False),
            (26.0, 20.0, float("nan"), False),
        ],
    )
    def test_decide_step_refuses_non_finite_temperatures(
        self, room: float, heat_set: float, cool_set: float | None, heating_season: bool
    ) -> None:
        """Refuses NaN or infinite room/set-point temperatures instead of returning a finite shut decision with integral -1."""
        valve = PiThermostatValve()
        shut = PiValveDecision.shut()
        with pytest.raises(ValueError, match="finite"):
            valve.decide_step(
                room_temperature_in_celsius=room,
                set_heating_temperature_in_celsius=heat_set,
                set_cooling_temperature_in_celsius=cool_set,
                is_heating_season=heating_season,
                at_step_start=shut,
                last_pass=shut,
                timestep=0,
                seconds_per_timestep=900,
            )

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
        valve = PiThermostatValve()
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

    def test_lower_boundary_is_not_retested_after_positive_residual(self) -> None:
        """Once u=0 returns a positive residual, later zero-saturated passes must not jump back to u=0."""
        valve = PiThermostatValve()
        # Pass 0 warm start -> pass 1 tests u=0 and gets positive residual (room too cold at u=0).
        mem = PiValveSecantMemory(timestep=5, active_mode=1, bracket_low=0.0, bracket_high=1.0, last_opening=0.2, last_residual=-0.2)
        res_zero = valve.step_opening(target=1.0, previous_opening=0.0, timestep=5, active_mode=1, memory=mem)
        assert res_zero.memory.lower_boundary_ruled_out is True
        # Two later passes saturated at target=0 must bisect inside (0, high), never re-testing 0.0.
        res_hot1 = valve.step_opening(target=0.0, raw_target=-0.5, previous_opening=0.4, timestep=5, active_mode=1, memory=res_zero.memory)
        assert res_hot1.opening > 0.0
        res_hot2 = valve.step_opening(target=0.0, raw_target=-0.2, previous_opening=res_hot1.opening, timestep=5, active_mode=1, memory=res_hot1.memory)
        assert res_hot2.opening > 0.0

    def test_unclamped_secant_preserves_slope_outside_proportional_band(self) -> None:
        """Passing raw_target keeps the room-temperature slope outside the 2 K band instead of jumping to u=0."""
        valve = PiThermostatValve()
        # Plant: T_room(u) = 19.0 + 10.0 * u -> P_raw(u) = (21 - 19 - 10u)/2 = 1.0 - 5u; true root u* = 1/6 = 0.1667.
        # Both u=0.5 (P_raw=-1.5, target=0) and u=0.3 (P_raw=-0.5, target=0) saturate at target=0.
        mem = PiValveSecantMemory(timestep=7, active_mode=1, bracket_low=0.0, bracket_high=0.5, last_opening=0.5, last_residual=-2.0)
        res = valve.step_opening(target=0.0, raw_target=-0.5, previous_opening=0.3, timestep=7, active_mode=1, memory=mem)
        # Exact unclamped secant: u = 0.3 - (-0.8) * (0.3 - 0.5) / (-0.8 - (-2.0)) = 0.3 - 0.1333 = 0.1667.
        assert res.opening == pytest.approx(1.0 / 6.0, abs=1e-6)

    def test_stale_interior_bound_reopens_after_one_bisection(self) -> None:
        """A poisoned interior upper bound reopens after one safeguarded bisection instead of burning 6+ passes."""
        valve = PiThermostatValve()
        # Poisoned upper bound high=0.25 while true root is u*=0.6 (P(u) = 0.6 constant).
        mem = PiValveSecantMemory(
            timestep=3, active_mode=1, bracket_low=0.15, bracket_high=0.25, last_opening=0.15, last_residual=0.45
        )
        # First pass hitting high=0.25 bisects once and increments bisection_streak.
        step1 = valve.step_opening(target=0.6, raw_target=0.6, previous_opening=0.2, timestep=3, active_mode=1, memory=mem)
        assert step1.opening == pytest.approx(0.225)
        assert step1.memory.bracket_high == pytest.approx(0.25)
        assert step1.memory.bisection_streak == 1
        # Next pass still trying to exceed 0.25 reopens high=1.0 and lands directly on the plateau root 0.6.
        step2 = valve.step_opening(
            target=0.6, raw_target=0.6, previous_opening=step1.opening, timestep=3, active_mode=1, memory=step1.memory
        )
        assert step2.memory.bracket_high == 1.0
        assert step2.opening == pytest.approx(0.6, abs=1e-6)

    def test_hold_tolerance_preserves_prior_secant_anchor(self) -> None:
        """Holding the opening under hold_tolerance keeps the prior secant point so a later pass still takes secant."""
        valve = PiThermostatValve()
        mem = PiValveSecantMemory(
            timestep=4, active_mode=1, bracket_low=0.0, bracket_high=1.0, last_opening=0.3, last_residual=0.1
        )
        # Residual near 0 holds previous_opening=0.5; last_opening must remain 0.3 (not 0.5).
        held = valve.step_opening(
            target=0.50002, raw_target=0.50002, previous_opening=0.5, timestep=4, active_mode=1, memory=mem
        )
        assert held.opening == 0.5
        assert held.memory.last_opening == pytest.approx(0.3)
        assert held.memory.last_residual == pytest.approx(0.1)

    def test_monotonicity_bound_lands_on_buffer_floor_plateau(self) -> None:
        """On a flat plateau P(u)=c (floor-limited buffer), noisy wrong-way secant jumps to target instead of bisecting past it."""
        valve = PiThermostatValve()
        # Tiny positive residual jitter between 0.18 and 0.19 gives wrong-sign secant slope (would go < 0.18).
        mem = PiValveSecantMemory(
            timestep=9, active_mode=1, bracket_low=0.18, bracket_high=1.0, last_opening=0.18, last_residual=0.12
        )
        res = valve.step_opening(
            target=0.315, raw_target=0.315, previous_opening=0.19, timestep=9, active_mode=1, memory=mem
        )
        # Must land directly on target=0.315 rather than bisecting (0.19 + 1.0)/2 = 0.595.
        assert res.opening == pytest.approx(0.315)

    def test_brent_kink_guard_bisects_slow_shrinking_interior_bracket(self) -> None:
        """Two consecutive slow-shrinking steps inside an interior bracket trigger a bisection step."""
        valve = PiThermostatValve()
        mem = PiValveSecantMemory(
            timestep=11,
            active_mode=1,
            bracket_low=0.10,
            bracket_high=0.90,
            last_opening=0.90,
            last_residual=-0.80,
            last_bracket_width=0.80,
            slow_shrink_streak=1,
        )
        # Secant shrinks bracket from 0.80 to 0.70 (> 0.55 * 0.80) for the second pass in a row -> must bisect [0.10, 0.80].
        res = valve.step_opening(
            target=0.12, raw_target=0.12, previous_opening=0.80, timestep=11, active_mode=1, memory=mem
        )
        assert res.opening == pytest.approx(0.45)
        assert res.memory.slow_shrink_streak == 0

    @staticmethod
    def sunny_day(seconds_per_timestep: int, opening_at_the_start: float) -> Tuple[List[float], List[float], List[float]]:
        """Run the valve on a room of 150 W/K and 6 MJ/K at 0 °C outside with 4 kW of radiators: 8 h with 6 kW of sun, 14 h without.

        Returns:
            Per step the room temperature in °C, the opening and the integral.
        """
        valve = PiThermostatValve()
        capacity_in_watt_seconds_per_kelvin, loss_in_watt_per_kelvin, power_in_watt = 6e6, 150.0, 4000.0
        room_in_celsius = 20.0
        at_step_start = PiValveDecision.shut()
        last_pass = at_step_start._replace(state=1, opening=opening_at_the_start)
        rooms, openings, integrals = [], [], []
        for timestep in range(22 * 3600 // seconds_per_timestep):
            sun_in_watt = 6000.0 if timestep * seconds_per_timestep < 8 * 3600 else 0.0
            for _ in range(30):
                rise = seconds_per_timestep * (power_in_watt * last_pass.opening + sun_in_watt) / capacity_in_watt_seconds_per_kelvin
                room_at_end = (room_in_celsius + rise) / (1.0 + seconds_per_timestep * loss_in_watt_per_kelvin / capacity_in_watt_seconds_per_kelvin)
                decision = valve.decide_step(
                    room_temperature_in_celsius=room_at_end,
                    set_heating_temperature_in_celsius=20.0,
                    set_cooling_temperature_in_celsius=None,
                    is_heating_season=True,
                    at_step_start=at_step_start,
                    last_pass=last_pass,
                    timestep=timestep,
                    seconds_per_timestep=seconds_per_timestep,
                )
                settled = decision.opening == last_pass.opening
                last_pass = decision
                if settled:
                    break
            assert settled
            room_in_celsius, at_step_start = room_at_end, last_pass
            rooms.append(room_in_celsius)
            openings.append(last_pass.opening)
            integrals.append(last_pass.integral_heating)
        return rooms, openings, integrals

    @pytest.mark.parametrize("opening_at_the_start", [0.4, 3e-4, 2e-4, 5e-5])
    @pytest.mark.parametrize("seconds_per_timestep", [60, 900, 3600])
    def test_a_sunny_day_leaves_the_room_warm_in_the_evening(self, seconds_per_timestep: int, opening_at_the_start: float) -> None:
        """The sun shuts the valve, the integral waits, and after sunset the room comes back to its set point.

        Catches: a valve left open by a hair, which counts as not closed: the integral runs to -1 in the sun and the room falls
        to 18.9 °C at 3600 s; and an integral that is not carried from step to step, which leaves the room 0.5 K below it.
        """
        rooms, openings, integrals = self.sunny_day(seconds_per_timestep, opening_at_the_start)
        steps_of_sun = 8 * 3600 // seconds_per_timestep
        assert openings[steps_of_sun - 1] == 0.0
        assert integrals[steps_of_sun - 1] > -0.1
        assert min(rooms) > 19.4
        assert rooms[-1] == pytest.approx(20.0, abs=0.02)
