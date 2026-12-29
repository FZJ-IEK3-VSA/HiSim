"""PI room-thermostat valve: proportional band, once-per-step integral with anti-windup, and bracketed secant solve.

This subcomponent implements the room-thermostat valve law of ``roadmap/emitters_and_room_temperature_spec.md``
section 4.7 and Appendix A.9-A.11:

* **Centred proportional band (2 K by default).** With zero integral bias the valve is half open at the set point,
  fully closed 1 K past it and fully open 1 K short of it.
* **Integral action (T_i = 1 h by default), updated once per step with anti-windup.** Within a step's convergence
  passes the integral bias is held constant at the value committed at the end of the previous step. When the step
  commits, the bias shifts by ``(error / band) * dt / T_i``, clamped to ``[-1, 1]``, unless the valve is already
  saturated in the direction of the error.
* **Bracketed secant step on the residual ``P(u) - u``.** Because a radiator in the 5R1C air node has a loop gain
  above 1, plain fixed-point iteration can oscillate. Within a step, successive passes solve ``P(u) - u = 0`` on
  ``[0, 1]`` with a secant step safeguarded by a narrowing bracket and a bisection fallback, starting with a damped
  first step (relaxation 0.3). The residual uses the target before it is limited to ``[0, 1]``, so that it still has a
  slope where the room is outside the band. Once a pass moves the opening by less than the hold tolerance (1e-4), the opening is
  held so outputs repeat exactly, and a valve that close to an end position it aims at goes there.
"""

import math
from dataclasses import dataclass
from typing import Any, ClassVar, NamedTuple, Optional, Tuple

from hisim.subcomponents.base import Subcomponent


class PiValveSecantMemory(NamedTuple):
    """Within-step bracketed secant memory of one valve pass, kept inside the controller's immutable state.

    Keeping this in the controller's ``NamedTuple`` state ensures the controller holds no mutable attributes outside
    ``ExplicitStateController``'s two state references. Whenever ``timestep`` or ``active_mode`` changes, the bracket
    resets to ``[0, 1]`` with no previous residual.
    """

    #: Timestep this bracket belongs to; ``-1`` before any pass has run.
    timestep: int = -1
    #: Direction the bracket belongs to: ``1`` heating, ``-1`` cooling, ``0`` inactive.
    active_mode: int = 0
    #: Lower bound of the root bracket on ``[0, 1]``.
    bracket_low: float = 0.0
    #: Upper bound of the root bracket on ``[0, 1]``.
    bracket_high: float = 1.0
    #: Previous pass's opening ``u`` in this step, or ``None`` on the first pass.
    last_opening: Optional[float] = None
    #: Previous pass's residual ``P(u) - u`` in this step, or ``None`` on the first pass.
    last_residual: Optional[float] = None
    #: Whether ``u = 0.0`` was already evaluated with a positive residual in the current bracket.
    lower_boundary_ruled_out: bool = False
    #: Whether ``u = 1.0`` was already evaluated with a negative residual in the current bracket.
    upper_boundary_ruled_out: bool = False
    #: Signed count of consecutive passes that bisected against an interior opposing bound (+: against high, -: low).
    bisection_streak: int = 0
    #: Bracket width (``high - low``) on the preceding pass, for slow-contraction kink bisection.
    last_bracket_width: float = 1.0
    #: Consecutive passes in which the bracket shrank by less than 45 % while the opening still moved.
    slow_shrink_streak: int = 0


class PiValveStepResult(NamedTuple):
    """Output of one pass of :class:`PiThermostatValve`: the new opening and updated within-step secant memory."""

    #: New valve opening in ``[0, 1]``.
    opening: float
    #: Updated secant memory to store in the controller's state for the next pass of the step.
    memory: PiValveSecantMemory


class _PiValveDecisionFields(NamedTuple):
    """Tuple layout of :class:`PiValveDecision`."""

    state: int
    opening: float
    integral_heating: float
    integral_cooling: float
    secant: PiValveSecantMemory


class PiValveDecision(_PiValveDecisionFields):
    """What :class:`PiThermostatValve` decides in one pass, which is all a controller with the valve has to remember.

    A controller keeps it in its state, or uses it as its state, and hands it back in the next pass and the next step
    (:meth:`PiThermostatValve.decide_step`). The integrals of a pass count from the state the step started with, so
    repeating a pass does not add them up; the opening and the search for it go on from the last unforced pass.
    """

    def __new__(
        cls,
        state: int,
        opening: float,
        integral_heating: float,
        integral_cooling: float,
        secant: PiValveSecantMemory,
    ) -> "PiValveDecision":
        """Construct a decision after enforcing direction, opening and integral bounds."""
        if isinstance(state, bool) or state not in (-1, 0, 1):
            raise ValueError(f"PiValveDecision.state must be -1, 0 or 1, got {state!r}.")
        if not 0.0 <= opening <= 1.0:
            raise ValueError(f"PiValveDecision.opening must be in [0, 1], got {opening!r}.")
        if (state == 0) != (opening == 0.0):
            raise ValueError(
                f"PiValveDecision.state must be 0 exactly when opening is 0, got state={state!r}, opening={opening!r}."
            )
        low_bound, high_bound = PiThermostatValve.INTEGRAL_BOUNDS
        if not low_bound <= integral_heating <= high_bound:
            raise ValueError(
                f"PiValveDecision.integral_heating must be in [{low_bound}, {high_bound}], got {integral_heating!r}."
            )
        if not low_bound <= integral_cooling <= high_bound:
            raise ValueError(
                f"PiValveDecision.integral_cooling must be in [{low_bound}, {high_bound}], got {integral_cooling!r}."
            )
        return super().__new__(cls, state, opening, integral_heating, integral_cooling, secant)

    def _replace(self, **kwargs: Any) -> "PiValveDecision":  # type: ignore[override]  # pylint: disable=arguments-differ
        """Return a new decision with selected fields replaced, re-enforcing invariants."""
        return type(self)(**{**self._asdict(), **kwargs})

    @classmethod
    def shut(cls, *, integral_heating: float = 0.0) -> "PiValveDecision":
        """Return a closed valve with no search under way, the state before the first step and while the valve is not used.

        Args:
            integral_heating: The heating integral to keep for the next step the valve is used in, in ``[-1, 1]``.

        Returns:
            The closed valve.
        """
        return cls(state=0, opening=0.0, integral_heating=integral_heating, integral_cooling=0.0, secant=PiValveSecantMemory())


@dataclass(frozen=True)
class PiThermostatValve(Subcomponent):
    """Pure PI room-thermostat valve law with anti-windup and within-step bracketed secant convergence.

    Defaults are the measured settings of ``roadmap/emitters_and_room_temperature_spec.md`` section 4.7 (646 runs
    across 9 TABULA houses): a 2 K centred proportional band, 1 h integral time and 1e-4 hold tolerance. The other numbers
    are settings of the search, which change how many passes it takes and not where it ends.
    """

    #: Proportional band, in K, centred around the set point.
    PROPORTIONAL_BAND_IN_KELVIN: ClassVar[float] = 2.0
    #: Integral time ``T_i``, in s.
    INTEGRAL_TIME_IN_SECONDS: ClassVar[float] = 3600.0
    #: Opening change below which a pass holds the previous opening, so that the iteration settles.
    HOLD_TOLERANCE: ClassVar[float] = 1e-4
    #: Distance from fully shut or fully open within which a held opening goes there when the target is there: a valve left
    #: open by a hair would count as not closed, and the integral would run to its bound while the sun heats the room.
    END_POSITION_TOLERANCE: ClassVar[float] = 1e-3
    #: Opening below which the valve snaps fully shut, and distance from 1 within which it snaps fully open.
    CLOSED_THRESHOLD: ClassVar[float] = 1e-5
    #: Relaxation factor for the first pass of a step, before two secant points exist.
    INITIAL_RELAXATION: ClassVar[float] = 0.3
    #: Residual magnitude treated as exact convergence.
    RESIDUAL_EPSILON: ClassVar[float] = 1e-12
    #: Bounds on the dimensionless integral bias.
    INTEGRAL_BOUNDS: ClassVar[Tuple[float, float]] = (-1.0, 1.0)

    def raw_target_opening(self, *, error_in_kelvin: float, integral: float) -> float:
        """Return the unclamped PI target opening ``P_raw(u)`` before ``[0, 1]`` saturation."""
        half_band = 0.5 * self.PROPORTIONAL_BAND_IN_KELVIN
        return (error_in_kelvin + half_band) / self.PROPORTIONAL_BAND_IN_KELVIN + integral

    def target_opening(self, *, error_in_kelvin: float, integral: float) -> float:
        """Return the unclamped-then-saturated PI target opening ``P(u)`` in ``[0, 1]``.

        ``error_in_kelvin`` is positive when the room needs more action: ``T_set_heat - T_room`` for heating, and
        ``T_room - T_set_cool`` for cooling. With ``integral == 0``, an error of ``0 K`` gives ``0.5``,
        ``+band / 2`` gives ``1.0`` and ``-band / 2`` gives ``0.0``.

        Args:
            error_in_kelvin: Signed temperature error in K (positive asks for more opening).
            integral: Dimensionless integral bias committed at the start of the step.

        Returns:
            Target opening clamped to ``[0.0, 1.0]``.
        """
        return min(1.0, max(0.0, self.raw_target_opening(error_in_kelvin=error_in_kelvin, integral=integral)))

    def step_opening(
        self,
        *,
        target: float,
        previous_opening: float,
        timestep: int,
        active_mode: int,
        memory: PiValveSecantMemory,
        raw_target: Optional[float] = None,
    ) -> PiValveStepResult:
        """Advance the valve opening by one pass using a bracketed secant step on ``P(u) - u = 0``.

        Because a larger opening pushes the room temperature toward (and past) the set point, ``P(u) - u`` decreases
        monotonically with ``u``. A positive residual raises the lower bracket bound; a negative residual lowers the
        upper bound. When the opening of the last pass has crossed the opposing bound, another component's signal
        has moved the root, and that bound goes back to ``0.0`` or ``1.0``.

        Args:
            target: Target opening ``P(previous_opening)`` in ``[0, 1]``.
            previous_opening: Opening published on the preceding pass (or the previous step's converged opening on
                pass 0); 0 when the direction has just changed.
            timestep: Current simulation timestep index.
            active_mode: Active direction (``1`` heating, ``-1`` cooling).
            memory: Secant memory from the previous pass.
            raw_target: The target before it was limited to ``[0, 1]``, which keeps the slope of the room's answer; ``None`` uses *target*.

        Returns:
            The new opening in ``[0, 1]`` and updated secant memory.
        """
        clamped_residual = target - previous_opening
        # Use the unclamped residual P_raw(u) - u for secant interpolation so points outside the 2 K proportional band
        # keep the true room-temperature slope instead of collapsing to the clamped line r(u) = -u or 1 - u. At a
        # converged saturated endpoint (clamped_residual == 0), keep residual == 0.
        residual = (
            clamped_residual
            if raw_target is None or abs(clamped_residual) <= self.RESIDUAL_EPSILON
            else raw_target - previous_opening
        )
        is_first_pass = not (memory.timestep == timestep and memory.active_mode == active_mode)
        if is_first_pass:
            low = 0.0
            high = 1.0
            older_opening = None
            older_residual = None
            lower_ruled_out = False
            upper_ruled_out = False
            bisection_streak = 0
            slow_shrink_streak = 0
        else:
            low = memory.bracket_low
            high = memory.bracket_high
            older_opening = memory.last_opening
            older_residual = memory.last_residual
            lower_ruled_out = memory.lower_boundary_ruled_out
            upper_ruled_out = memory.upper_boundary_ruled_out
            bisection_streak = memory.bisection_streak
            slow_shrink_streak = memory.slow_shrink_streak
            # Only tighten the bracket from pass 1 onward, after every component in the loop has run this timestep at
            # least once (pass 0 may still see warm-started values from the previous step). Also reopen a collapsed
            # opposing bound if an upstream signal shifted the root after an earlier pass.
            if residual > self.RESIDUAL_EPSILON:
                low = previous_opening
                if previous_opening == 0.0:
                    lower_ruled_out = True
                if high <= previous_opening or (high - low < 1e-3 and high < 1.0 and residual > 1e-3):
                    high = 1.0
                    upper_ruled_out = False
                    bisection_streak = 0
                    slow_shrink_streak = 0
            elif residual < -self.RESIDUAL_EPSILON:
                high = previous_opening
                if previous_opening == 1.0:
                    upper_ruled_out = True
                if low >= previous_opening or (high - low < 1e-3 and low > 0.0 and residual < -1e-3):
                    low = 0.0
                    bisection_streak = 0
                    slow_shrink_streak = 0

        opening = previous_opening + self.INITIAL_RELAXATION * clamped_residual
        if older_opening is not None and older_residual is not None:
            if (
                abs(residual - older_residual) > self.RESIDUAL_EPSILON
                and abs(previous_opening - older_opening) > self.RESIDUAL_EPSILON
            ):
                opening = previous_opening - residual * (previous_opening - older_opening) / (
                    residual - older_residual
                )
            elif abs(residual) <= self.RESIDUAL_EPSILON:
                opening = previous_opening

        opening = min(1.0, max(0.0, opening))
        # Monotonicity bound: because P(u) is non-increasing, the fixed point u* = P(u*) always lies between
        # previous_opening and target = P(previous_opening). When P(u) is nearly flat (for example on a buffer-floor
        # plateau), a noisy secant can overshoot past target toward 0 or 1; clamping to target keeps the iterate in
        # the valid range and lands directly on the plateau root.
        if residual < -self.RESIDUAL_EPSILON and opening < target:
            opening = target
        elif residual > self.RESIDUAL_EPSILON and opening > target:
            opening = target

        if opening < self.CLOSED_THRESHOLD and previous_opening > self.CLOSED_THRESHOLD:
            opening = 0.0
        elif opening > 1.0 - self.CLOSED_THRESHOLD and previous_opening < 1.0 - self.CLOSED_THRESHOLD:
            opening = 1.0

        next_streak = 0
        if abs(residual) > self.RESIDUAL_EPSILON:
            # If the secant step repeatedly falls outside (low, high) against an interior opposing bound, that bound
            # was likely set before an upstream signal (buffer supply temperature or part-load ratio) settled; reopen
            # it after one safeguarded bisection rather than burning 6-8 passes down to 1e-3.
            if not is_first_pass and not low < opening < high:
                if residual > 1e-3 and high < 1.0:
                    if bisection_streak >= 1:
                        high = 1.0
                        upper_ruled_out = False
                    else:
                        next_streak = 1
                elif residual < -1e-3 and low > 0.0:
                    if bisection_streak <= -1:
                        low = 0.0
                    else:
                        next_streak = -1

            # Allow one direct test of a saturated endpoint (0.0 or 1.0) when the secant points there and that
            # endpoint has not already been ruled out in the current bracket. For u = 0.0, two consecutive points
            # saturated at target == 0 always produce secant = 0 identically (r = -u); bisect down first while
            # previous_opening is still large so a hot transient does not shut off the circuit and disturb the boiler
            # and buffer.
            older_was_zero_saturated = (
                older_opening is not None
                and older_residual is not None
                and older_residual + older_opening <= self.RESIDUAL_EPSILON
            )
            testing_upper_boundary = (
                opening == 1.0
                and high == 1.0
                and not upper_ruled_out
                and target == 1.0
                and previous_opening < 1.0
                and (older_opening is None or older_opening < 1.0)
            )
            testing_lower_boundary = (
                opening == 0.0
                and low == 0.0
                and not lower_ruled_out
                and target == 0.0
                and previous_opening > 0.0
                and (older_opening is None or older_opening > 0.0)
                and (not older_was_zero_saturated or previous_opening <= 0.15)
            )
            if not low < opening < high and not testing_upper_boundary and not testing_lower_boundary:
                if residual > self.RESIDUAL_EPSILON and low < target < high:
                    opening = target if opening <= previous_opening else 0.5 * (low + target)
                elif residual < -self.RESIDUAL_EPSILON and low < target < high:
                    opening = target if opening >= previous_opening else 0.5 * (target + high)
                else:
                    opening = 0.5 * (low + high)

            # Brent-style slow-contraction guard: on a piecewise-kinked curve (e.g. a buffer-floor knee where slope
            # jumps 10x), secant steps can hug one side of an interior bracket [low, high]. If the bracket width
            # shrank by less than 45% on two consecutive passes and the opening still moves, bisect.
            bracket_width = high - low
            if (
                not is_first_pass
                and low > 0.0
                and high < 1.0
                and bracket_width > 0.55 * memory.last_bracket_width
                and abs(opening - previous_opening) >= self.HOLD_TOLERANCE
            ):
                slow_shrink_streak += 1
                if slow_shrink_streak >= 2:
                    opening = 0.5 * (low + high)
                    slow_shrink_streak = 0
            else:
                slow_shrink_streak = 0

        held = abs(opening - previous_opening) < self.HOLD_TOLERANCE
        if held:
            at_an_end = target in (0.0, 1.0) and abs(clamped_residual) <= self.END_POSITION_TOLERANCE
            opening = target if at_an_end else previous_opening
        if opening < self.CLOSED_THRESHOLD:
            opening = 0.0
        elif opening > 1.0 - self.CLOSED_THRESHOLD:
            opening = 1.0

        # When HOLD_TOLERANCE held the opening unchanged, keep the prior secant anchor so a later pass (while another
        # component finishes settling) does not see previous_opening == older_opening and fall back to relaxation.
        keep_prior_anchor = held and older_opening is not None
        next_memory = PiValveSecantMemory(
            timestep=timestep,
            active_mode=active_mode,
            bracket_low=low,
            bracket_high=high,
            last_opening=None if is_first_pass else (older_opening if keep_prior_anchor else previous_opening),
            last_residual=None if is_first_pass else (older_residual if keep_prior_anchor else residual),
            lower_boundary_ruled_out=lower_ruled_out,
            upper_boundary_ruled_out=upper_ruled_out,
            bisection_streak=next_streak,
            last_bracket_width=high - low,
            slow_shrink_streak=slow_shrink_streak,
        )
        return PiValveStepResult(opening=opening, memory=next_memory)

    def next_integral(
        self,
        *,
        integral: float,
        error_in_kelvin: float,
        opening: float,
        seconds_per_timestep: int,
        largest_opening: float = 1.0,
    ) -> float:
        """Return the integral bias for the next step, updated once per step with anti-windup.

        Integration is suppressed whenever the valve is saturated
        in the same direction as the error (``opening >= largest_opening`` with positive error, or ``opening <= 0`` with
        negative error).

        Args:
            integral: Integral bias at the start of the current step.
            error_in_kelvin: Signed temperature error in K of the converged pass.
            opening: Converged valve opening in ``[0, 1]``. A device that cannot run below a smallest power passes the larger of
                what the law asks for and what the device gives, so that the bias keeps falling while it has to run on.
            seconds_per_timestep: Length of one simulation step, in s.
            largest_opening: The opening above which the device gives no more, in ``[0, 1]``: below 1 for an electric heater
                that charges the hot-water tank in the same step, 1 for a device with all its power left for the room.

        Returns:
            Integral bias clamped to :attr:`INTEGRAL_BOUNDS`.

        Raises:
            ValueError: If ``largest_opening`` is not a finite number in ``[0, 1]``.
        """
        if not 0.0 <= largest_opening <= 1.0:
            raise ValueError(f"largest_opening must be in [0, 1], got {largest_opening!r}.")
        saturated = (opening >= largest_opening and error_in_kelvin > 0.0) or (opening <= 0.0 and error_in_kelvin < 0.0)
        if saturated:
            return integral
        normalized_error = error_in_kelvin / self.PROPORTIONAL_BAND_IN_KELVIN
        step = normalized_error * seconds_per_timestep / self.INTEGRAL_TIME_IN_SECONDS
        low_bound, high_bound = self.INTEGRAL_BOUNDS
        return min(high_bound, max(low_bound, integral + step))

    def decide_step(
        self,
        *,
        room_temperature_in_celsius: float,
        set_heating_temperature_in_celsius: float,
        set_cooling_temperature_in_celsius: Optional[float],
        is_heating_season: bool,
        at_step_start: PiValveDecision,
        last_pass: PiValveDecision,
        timestep: int,
        seconds_per_timestep: int,
        largest_opening: float = 1.0,
    ) -> PiValveDecision:
        """Compute one pass's direction, valve opening, next-step integrals and secant memory.

        The season alone chooses the direction: the valve heats only in the heating season and cools only outside it.

        Args:
            room_temperature_in_celsius: The room temperature of this pass, in °C.
            set_heating_temperature_in_celsius: The heating set point, in °C.
            set_cooling_temperature_in_celsius: The cooling set point, in °C; ``None`` for a device that does not cool.
            is_heating_season: Whether the day is in the heating season.
            at_step_start: The valve at the start of the step, whose integrals this pass counts from.
            last_pass: The valve of the last unforced pass, whose opening the room temperature answers.
            timestep: The step.
            seconds_per_timestep: Length of one simulation step, in s.
            largest_opening: The opening above which the device gives no more (:meth:`next_integral`).

        Returns:
            The valve after this pass.
        """
        if is_heating_season:
            direction = 1
            error = set_heating_temperature_in_celsius - room_temperature_in_celsius
            active_integral = at_step_start.integral_heating
        elif set_cooling_temperature_in_celsius is not None:
            direction = -1
            error = room_temperature_in_celsius - set_cooling_temperature_in_celsius
            active_integral = at_step_start.integral_cooling
        else:
            return PiValveDecision.shut()

        if not -math.inf < error < math.inf:
            raise ValueError(
                "PiThermostatValve.decide_step requires finite room and set-point temperatures, "
                f"got room={room_temperature_in_celsius!r}, heat_set={set_heating_temperature_in_celsius!r}, "
                f"cool_set={set_cooling_temperature_in_celsius!r}."
            )

        raw_target = self.raw_target_opening(error_in_kelvin=error, integral=active_integral)
        target = min(1.0, max(0.0, raw_target))
        prev_open = last_pass.opening if last_pass.state == direction else 0.0
        step = self.step_opening(
            target=target,
            raw_target=raw_target,
            previous_opening=prev_open,
            timestep=timestep,
            active_mode=direction,
            memory=last_pass.secant,
        )
        next_int = self.next_integral(
            integral=active_integral,
            error_in_kelvin=error,
            opening=step.opening,
            seconds_per_timestep=seconds_per_timestep,
            largest_opening=largest_opening,
        )
        pub_state = direction if step.opening > 0.0 else 0
        return PiValveDecision(
            state=pub_state,
            opening=step.opening,
            integral_heating=next_int if direction == 1 else 0.0,
            integral_cooling=next_int if direction == -1 else 0.0,
            secant=step.memory,
        )
