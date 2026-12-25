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
  first step (relaxation 0.3). Once a pass moves the opening by less than the hold tolerance (1e-4), the opening is
  held so outputs repeat exactly; openings below 1e-5 snap to 0.
"""

from dataclasses import dataclass
from typing import ClassVar, NamedTuple, Optional, Tuple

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


class PiValveStepResult(NamedTuple):
    """Output of one pass of :class:`PiThermostatValve`: the new opening and updated within-step secant memory."""

    #: New valve opening in ``[0, 1]``.
    opening: float
    #: Updated secant memory to store in the controller's state for the next pass of the step.
    memory: PiValveSecantMemory


class PiValveDecision(NamedTuple):
    """Complete decision of one pass of :class:`PiThermostatValve` across heating, cooling and off."""

    #: Published valve direction: ``1`` heating, ``-1`` cooling, ``0`` closed.
    state: int
    #: Valve opening in ``[0, 1]``.
    opening: float
    #: Heating integral bias committed for the next step.
    integral_heating: float
    #: Cooling integral bias committed for the next step.
    integral_cooling: float
    #: Updated within-step secant memory.
    secant: PiValveSecantMemory


@dataclass(frozen=True)
class PiThermostatValve(Subcomponent):
    """Pure PI room-thermostat valve law with anti-windup and within-step bracketed secant convergence.

    Defaults are the measured settings of ``roadmap/emitters_and_room_temperature_spec.md`` section 4.7 (646 runs
    across 9 TABULA houses): a 2 K centred proportional band, 1 h integral time, 1e-4 hold tolerance, and bracketed
    secant step starting from 0.3 relaxation.
    """

    #: Default proportional band, in K (centred around the set point).
    DEFAULT_PROPORTIONAL_BAND_IN_KELVIN: ClassVar[float] = 2.0
    #: Default integral time constant ``T_i``, in s (1 hour).
    DEFAULT_INTEGRAL_TIME_IN_SECONDS: ClassVar[float] = 3600.0
    #: Default opening change below which a pass holds the previous opening so the iteration settles cleanly.
    DEFAULT_HOLD_TOLERANCE: ClassVar[float] = 1e-4
    #: Default opening below which the valve snaps fully shut.
    DEFAULT_CLOSED_THRESHOLD: ClassVar[float] = 1e-5
    #: Default relaxation factor for the first pass of a step, before two secant points exist.
    DEFAULT_INITIAL_RELAXATION: ClassVar[float] = 0.3
    #: Residual magnitude treated as exact convergence.
    RESIDUAL_EPSILON: ClassVar[float] = 1e-12
    #: Bounds on the dimensionless integral bias.
    INTEGRAL_BOUNDS: ClassVar[Tuple[float, float]] = (-1.0, 1.0)

    proportional_band_in_kelvin: float = DEFAULT_PROPORTIONAL_BAND_IN_KELVIN
    integral_time_in_seconds: float = DEFAULT_INTEGRAL_TIME_IN_SECONDS
    hold_tolerance: float = DEFAULT_HOLD_TOLERANCE
    closed_threshold: float = DEFAULT_CLOSED_THRESHOLD
    initial_relaxation: float = DEFAULT_INITIAL_RELAXATION

    def __post_init__(self) -> None:
        """Refuse non-positive band or invalid tuning parameters."""
        if self.proportional_band_in_kelvin <= 0.0:
            raise ValueError(
                f"proportional_band_in_kelvin must be above 0 K, got {self.proportional_band_in_kelvin}."
            )
        if self.integral_time_in_seconds < 0.0:
            raise ValueError(
                f"integral_time_in_seconds must be at least 0 s, got {self.integral_time_in_seconds}."
            )
        if not 0.0 < self.initial_relaxation <= 1.0:
            raise ValueError(
                f"initial_relaxation must lie in (0, 1], got {self.initial_relaxation}."
            )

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
        half_band = 0.5 * self.proportional_band_in_kelvin
        raw = (error_in_kelvin + half_band) / self.proportional_band_in_kelvin + integral
        return min(1.0, max(0.0, raw))

    def step_opening(
        self,
        *,
        target: float,
        previous_opening: float,
        timestep: int,
        active_mode: int,
        memory: PiValveSecantMemory,
    ) -> PiValveStepResult:
        """Advance the valve opening by one pass using a bracketed secant step on ``P(u) - u = 0``.

        Because a larger opening pushes the room temperature toward (and past) the set point, ``P(u) - u`` decreases
        monotonically with ``u``. A positive residual raises the lower bracket bound; a negative residual lowers the
        upper bound. If another component's signal shifts the root outside the old bracket, the opposing bound resets
        to ``0.0`` or ``1.0``.

        Args:
            target: Target opening ``P(previous_opening)`` in ``[0, 1]``.
            previous_opening: Opening published on the preceding pass (or the previous step's converged opening on
                pass 0).
            timestep: Current simulation timestep index.
            active_mode: Active direction (``1`` heating, ``-1`` cooling).
            memory: Secant memory from the previous pass.

        Returns:
            The new opening in ``[0, 1]`` and updated secant memory.
        """
        residual = target - previous_opening
        is_first_pass = not (memory.timestep == timestep and memory.active_mode == active_mode)
        if is_first_pass:
            low = 0.0
            high = 1.0
            older_opening = None
            older_residual = None
        else:
            low = memory.bracket_low
            high = memory.bracket_high
            older_opening = memory.last_opening
            older_residual = memory.last_residual
            # Only tighten the bracket from pass 1 onward, after every component in the loop has run this timestep at
            # least once (pass 0 may still see warm-started values from the previous step). Also reopen a collapsed
            # opposing bound if an upstream signal shifted the root after an earlier pass.
            if residual > self.RESIDUAL_EPSILON:
                low = previous_opening
                if high <= previous_opening or (high - low < 1e-3 and high < 1.0 and residual > 1e-3):
                    high = 1.0
            elif residual < -self.RESIDUAL_EPSILON:
                high = previous_opening
                if low >= previous_opening or (high - low < 1e-3 and low > 0.0 and residual < -1e-3):
                    low = 0.0

        opening = previous_opening + self.initial_relaxation * residual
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
        if abs(residual) > self.RESIDUAL_EPSILON:
            # Allow one direct test of a saturated endpoint (0.0 or 1.0) when the secant points there and neither
            # recent pass already evaluated that endpoint; otherwise safeguard strictly inside (low, high).
            testing_upper_boundary = (
                opening == 1.0
                and high == 1.0
                and previous_opening < 1.0
                and (older_opening is None or older_opening < 1.0)
            )
            testing_lower_boundary = (
                opening == 0.0
                and low == 0.0
                and previous_opening > 0.0
                and (older_opening is None or older_opening > 0.0)
            )
            if not (low < opening < high) and not testing_upper_boundary and not testing_lower_boundary:
                opening = 0.5 * (low + high)

        if self.hold_tolerance > 0.0 and abs(opening - previous_opening) < self.hold_tolerance:
            opening = previous_opening
        if opening < self.closed_threshold:
            opening = 0.0
        elif opening > 1.0 - self.closed_threshold:
            opening = 1.0

        next_memory = PiValveSecantMemory(
            timestep=timestep,
            active_mode=active_mode,
            bracket_low=low,
            bracket_high=high,
            last_opening=None if is_first_pass else previous_opening,
            last_residual=None if is_first_pass else residual,
        )
        return PiValveStepResult(opening=opening, memory=next_memory)

    def next_integral(
        self,
        *,
        integral: float,
        error_in_kelvin: float,
        opening: float,
        seconds_per_timestep: int,
        active: bool,
    ) -> float:
        """Return the integral bias for the next step, updated once per step with anti-windup.

        When the mode is inactive (for example heating outside the heating season), the integral resets to ``0.0`` so
        no stale bias carries across seasons. When active, integration is suppressed whenever the valve is saturated
        in the same direction as the error (``opening >= 1`` with positive error, or ``opening <= 0`` with negative
        error).

        Args:
            integral: Integral bias at the start of the current step.
            error_in_kelvin: Signed temperature error in K of the converged pass.
            opening: Converged valve opening in ``[0, 1]``.
            seconds_per_timestep: Length of one simulation step, in s.
            active: Whether this direction (heating or cooling) is active in this step.

        Returns:
            Integral bias clamped to :attr:`INTEGRAL_BOUNDS`.
        """
        if not active:
            return 0.0
        if self.integral_time_in_seconds <= 0.0:
            return integral
        saturated = (opening >= 1.0 and error_in_kelvin > 0.0) or (opening <= 0.0 and error_in_kelvin < 0.0)
        if saturated:
            return integral
        normalized_error = error_in_kelvin / self.proportional_band_in_kelvin
        step = normalized_error * seconds_per_timestep / self.integral_time_in_seconds
        low_bound, high_bound = self.INTEGRAL_BOUNDS
        return min(high_bound, max(low_bound, integral + step))

    def decide_step(
        self,
        *,
        room_temperature_in_celsius: float,
        set_heating_temperature_in_celsius: float,
        set_cooling_temperature_in_celsius: float,
        is_heating_season: bool,
        cooling_enabled: bool,
        integral_heating: float,
        integral_cooling: float,
        previous_state: int,
        previous_opening: float,
        previous_secant: PiValveSecantMemory,
        timestep: int,
        seconds_per_timestep: int,
    ) -> PiValveDecision:
        """Compute one pass's direction, valve opening, next-step integrals and secant memory."""
        if is_heating_season:
            direction = 1
            error = set_heating_temperature_in_celsius - room_temperature_in_celsius
            active_integral = integral_heating
        elif cooling_enabled:
            direction = -1
            error = room_temperature_in_celsius - set_cooling_temperature_in_celsius
            active_integral = integral_cooling
        else:
            return PiValveDecision(0, 0.0, 0.0, 0.0, PiValveSecantMemory())

        target = self.target_opening(error_in_kelvin=error, integral=active_integral)
        prev_open = previous_opening if previous_state == direction else 0.0
        step = self.step_opening(
            target=target,
            previous_opening=prev_open,
            timestep=timestep,
            active_mode=direction,
            memory=previous_secant,
        )
        next_int = self.next_integral(
            integral=active_integral,
            error_in_kelvin=error,
            opening=step.opening,
            seconds_per_timestep=seconds_per_timestep,
            active=True,
        )
        pub_state = direction if step.opening > 0.0 else 0
        return PiValveDecision(
            state=pub_state,
            opening=step.opening,
            integral_heating=next_int if direction == 1 else 0.0,
            integral_cooling=next_int if direction == -1 else 0.0,
            secant=step.memory,
        )
