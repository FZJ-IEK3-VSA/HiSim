"""The water in the pipes of a heat distribution circuit as a thermal node."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import ClassVar, NamedTuple, Tuple

from hisim.hydronics import MixedNode, NegativeMassFlowError, Water, circuit_power_w
from hisim.subcomponents.base import Subcomponent


class PipeWaterDrawDidNotConvergeError(ArithmeticError):
    """The Newton iteration of :meth:`PipeWaterNode.running_fraction_for_draw` found no root within its limit."""


class PipeWaterStep(NamedTuple):
    """Result of one step of the distribution pipe-water node.

    ``t_mean_c`` is the pipe water's mean temperature while water flows (or over the whole step while standing),
    published as the circuit's return to the buffer or generator; ``t_end_c`` is the end-of-step pipe water
    temperature committed for the next step; ``stored_change_j`` is ``C * (t_end_c - t0_c)``; ``heat_in_j`` is
    ``m_mean * c * (t_in_c - t_mean_c) * dt_s`` with the whole-step mean flow ``m_mean = m * running_fraction``; and
    ``heat_delivered_w`` is the whole-step mean signed thermal power delivered to the building (positive heating,
    negative cooling).
    """

    t_mean_c: float
    t_end_c: float
    stored_change_j: float
    heat_in_j: float
    heat_delivered_w: float


@dataclass(frozen=True, kw_only=True)
class PipeWaterNode(Subcomponent):
    """Exact analytical fully-mixed pipe-water node of a heat distribution circuit.

    While water flows (``m > 0``), solves ``C dT/dt = m c (T_in - T) - Q_del`` analytically over one step of duration
    ``dt_s`` with constant flow ``m``, inlet ``T_in`` and delivered emitter heat ``Q_del`` (positive heating, negative
    cooling). With ``a = m c dt_s / C``, ``phi = (1 - exp(-a)) / a``
    (:meth:`hisim.hydronics.MixedNode.relaxation_mean_factor`) and equilibrium return ``T_inf = T_in - Q_del / (m c)``:

    * ``T_mean = T_inf + (T0 - T_inf) * phi``
    * ``T_end = T0 + (T_inf - T0) * a * phi``

    While the pump stands (``m == 0``), standing water exchanges heat with the room at its start-of-step temperature
    ``T_room`` by free convection through the pipe/screed conductance ``UA`` (IEA SHC Task 44 / Annex 38 geometry):
    ``C dT/dt = -UA (T - T_room)``, the node of :meth:`hisim.hydronics.MixedNode.step` without an inflow, whose loss
    ``Q_del = UA (T_mean - T_room)`` goes to the room. When cooling is not enabled, standing water at or below
    ``T_room`` exchanges nothing so heating-only circuits never draw passive summer cooling from the building.

    Publishing ``T_mean`` as the circuit's return makes the heat the buffer or generator books,
    ``m c (T_in - T_mean) dt_s``, equal ``Q_del dt_s + C (T_end - T0)`` identically at every step length (60 s, 900 s,
    3600 s and beyond), while keeping ``T_mean`` and ``T_end`` strictly bounded without explicit Euler overshoot.

    The pipes' water volume and ``UA`` are estimates from the floor area, taken from a floor heating's pipe layout and
    screed. They are used for radiator circuits as well, whose pipes and radiators may hold less water and give it off
    at another rate. ``UA`` decides how fast the standing water cools and hardly how much heat it gives, which is what it
    stores above the room's temperature. The time constant ``C / UA`` is 28 minutes for every floor area.

    The node checks its two constants when it is built. No step checks its duration ``dt_s``: it is the run's step length,
    which :class:`hisim.simulationparameters.SimulationParameters` refuses when it is not finite and above 0, or the part of it
    the circuit runs or stands (:meth:`advance_part_of_a_step`), which is above 0 too.
    """

    #: Inner diameter of the distribution pipes, in m (IEA SHC Task 44 / Annex 38).
    INNER_PIPE_DIAMETER_IN_METER: ClassVar[float] = 0.016
    #: Outer diameter of the distribution pipes, in m (16 mm inner and a wall of 1 mm on each side, IEA SHC Task 44 / Annex 38).
    OUTER_PIPE_DIAMETER_IN_METER: ClassVar[float] = 0.018
    #: Pipe length per conditioned floor area, in m/m²: a floor heating's pipe layout,
    #: https://www.heizsparer.de/heizung/heizkorper/fussbodenheizung/fussbodenheizung-planen-heizkreise-berechnen
    PIPE_LENGTH_PER_FLOOR_AREA_IN_METER_PER_M2: ClassVar[float] = 8.8
    #: Screed cover thickness above the pipes, in m. This and the next two values are estimates for a floor heating without
    #: floor covering below still air, after the floor heating models of https://www.mdpi.com/1996-1073/16/15/5850 and
    #: https://www.sciencedirect.com/science/article/pii/S0378778816312749.
    SCREED_HEIGHT_IN_METER: ClassVar[float] = 0.04
    #: Thermal conductivity of screed, in W/(m·K); an estimate, see the screed's thickness.
    SCREED_THERMAL_CONDUCTIVITY_IN_WATT_PER_METER_KELVIN: ClassVar[float] = 1.4
    #: Free-convection heat transfer coefficient from screed surface to still indoor air, in W/(m²·K); an estimate, see the
    #: screed's thickness.
    SCREED_TO_AIR_HEAT_TRANSFER_COEFFICIENT_IN_WATT_PER_M2_KELVIN: ClassVar[float] = 5.8

    #: Relative difference of two draws below which :meth:`running_fraction_for_draw` takes them as equal.
    _DRAW_TOLERANCE: ClassVar[float] = 1e-12
    #: Change of the running fraction below which :meth:`running_fraction_for_draw` stops.
    _FRACTION_TOLERANCE: ClassVar[float] = 1e-13
    #: Largest number of steps of :meth:`running_fraction_for_draw`; it needs about five.
    _LARGEST_NUMBER_OF_NEWTON_STEPS: ClassVar[int] = 20

    #: Thermal heat capacity ``C = M * c`` of the pipe water, in J/K.
    heat_capacity_j_per_k: float
    #: Free-convection conductance ``UA`` from standing pipe water to indoor air, in W/K.
    standing_conductance_w_per_k: float

    def __post_init__(self) -> None:
        """Refuse a heat capacity or conductance the node cannot be integrated with, once, so that no step has to check them.

        Raises:
            NegativeHeatLossCoefficientError: If ``standing_conductance_w_per_k`` is not finite or negative.
            NonPositiveHeatCapacityError: If ``heat_capacity_j_per_k`` is not finite or not above 0.
        """
        MixedNode.check_loss_and_heat_capacity(ua_w_per_k=self.standing_conductance_w_per_k, heat_capacity_j_per_k=self.heat_capacity_j_per_k)

    @classmethod
    def for_floor_area(cls, floor_area_in_m2: float) -> "PipeWaterNode":
        """Build a pipe-water node sized to the conditioned floor area served by the circuit.

        Args:
            floor_area_in_m2: Conditioned floor area served by the circuit, in m², above 0.

        Returns:
            A :class:`PipeWaterNode` with its heat capacity and standing free-convection conductance.
        """
        return cls(
            heat_capacity_j_per_k=cls.heat_capacity_in_joule_per_kelvin(floor_area_in_m2),
            standing_conductance_w_per_k=cls.standing_conductance_in_watt_per_kelvin(floor_area_in_m2),
        )

    @classmethod
    def pipe_length_in_meter(cls, floor_area_in_m2: float) -> float:
        """Return the length of the distribution pipes, in m; 100 m² of floor have 880 m.

        Args:
            floor_area_in_m2: Conditioned floor area served by the circuit, in m², above 0.

        Returns:
            The length of the pipes, in m.

        Raises:
            ValueError: If ``floor_area_in_m2`` is not finite or not above 0.
        """
        if not math.isfinite(floor_area_in_m2) or floor_area_in_m2 <= 0.0:
            raise ValueError(f"floor_area_in_m2 must be finite and > 0, got {floor_area_in_m2!r}.")
        return cls.PIPE_LENGTH_PER_FLOOR_AREA_IN_METER_PER_M2 * floor_area_in_m2

    @classmethod
    def heat_capacity_in_joule_per_kelvin(cls, floor_area_in_m2: float) -> float:
        """Return the thermal heat capacity ``C = M * c`` of the water in the distribution pipes, in J/K.

        Args:
            floor_area_in_m2: Conditioned floor area served by the circuit, in m², above 0.

        Returns:
            Heat capacity of the pipe water, in J/K.

        Raises:
            ValueError: If ``floor_area_in_m2`` is not finite or not above 0.
        """
        length_m = cls.pipe_length_in_meter(floor_area_in_m2)
        volume_m3 = (math.pi / 4.0) * (cls.INNER_PIPE_DIAMETER_IN_METER**2) * length_m
        mass_kg = volume_m3 * Water.DENSITY_KG_PER_M3
        return mass_kg * Water.SPECIFIC_HEAT_J_PER_KG_K

    @classmethod
    def standing_conductance_in_watt_per_kelvin(cls, floor_area_in_m2: float) -> float:
        """Return the free-convection conductance ``UA`` from standing pipe water to indoor air, in W/K.

        Two resistances in series: the screed's conduction ``height / k`` on the pipes' outer surface, and the free
        convection ``1 / h`` of still air on the floor above them. For example, 121.2 m² of floor with 60.3 m² of pipe
        surface have 527 W/K.

        Args:
            floor_area_in_m2: Conditioned floor area served by the circuit, in m², above 0.

        Returns:
            Thermal conductance ``UA`` from standing pipe water to indoor air, in W/K.

        Raises:
            ValueError: If ``floor_area_in_m2`` is not finite or not above 0.
        """
        length_m = cls.pipe_length_in_meter(floor_area_in_m2)
        outer_surface_m2 = math.pi * cls.OUTER_PIPE_DIAMETER_IN_METER * length_m
        screed_resistance_k_per_w = cls.SCREED_HEIGHT_IN_METER / (cls.SCREED_THERMAL_CONDUCTIVITY_IN_WATT_PER_METER_KELVIN * outer_surface_m2)
        air_resistance_k_per_w = 1.0 / (cls.SCREED_TO_AIR_HEAT_TRANSFER_COEFFICIENT_IN_WATT_PER_M2_KELVIN * floor_area_in_m2)
        return 1.0 / (screed_resistance_k_per_w + air_resistance_k_per_w)

    def advance(
        self,
        *,
        t0_c: float,
        t_in_c: float,
        mass_flow_kg_per_s: float,
        heat_delivered_w: float,
        room_temperature_c: float,
        dt_s: float,
        allow_cooling: bool = False,
    ) -> PipeWaterStep:
        """Advance this pipe-water node by one step, applying standing free convection when ``mass_flow_kg_per_s == 0``.

        Args:
            t0_c: Pipe water temperature at the start of the step, in °C.
            t_in_c: Supply temperature entering from the generator, in °C.
            mass_flow_kg_per_s: Mass flow through the generator circuit, in kg/s, at least 0.
            heat_delivered_w: Signed emitter thermal power while flowing, in W; 0 when standing, because the heat of
                standing water is this node's result.
            room_temperature_c: Start-of-step indoor air temperature, in °C.
            dt_s: Step duration, in s, above 0.
            allow_cooling: Whether cold standing water may absorb heat from a warmer room.

        Returns:
            Step-mean temperature, end-of-step temperature, stored energy change, circuit heat inflow and delivered heat.

        Raises:
            ValueError: If ``heat_delivered_w`` is not 0 while the water stands.
            NegativeMassFlowError: If ``mass_flow_kg_per_s`` is negative.
        """
        if mass_flow_kg_per_s == 0.0:
            if heat_delivered_w != 0.0:
                raise ValueError(f"heat_delivered_w must be 0 W without a mass flow, got {heat_delivered_w!r}.")
            return self.standing_step(t0_c=t0_c, room_temperature_c=room_temperature_c, dt_s=dt_s, allow_cooling=allow_cooling)
        return self.step(t0_c=t0_c, t_in_c=t_in_c, mass_flow_kg_per_s=mass_flow_kg_per_s, heat_delivered_w=heat_delivered_w, dt_s=dt_s)

    def advance_part_of_a_step(
        self,
        *,
        running_fraction: float,
        t0_c: float,
        t_in_c: float,
        mass_flow_kg_per_s: float,
        heat_delivered_w: float,
        room_temperature_c: float,
        dt_s: float,
        allow_cooling: bool = False,
    ) -> PipeWaterStep:
        """Advance this node by a step in which the circuit runs first and then stands for the rest of the step.

        For example, in an hourly step a circuit that runs 0.4 of the step warms its pipe water for 24 minutes; for the
        other 36 minutes the standing water gives heat to the room. At a fraction of 1 the result is that of
        :meth:`advance`.

        Args:
            running_fraction: The fraction of the step the circuit runs, finite and from 0 to 1.
            t0_c: Pipe water temperature at the start of the step, in °C.
            t_in_c: Supply temperature entering from the generator, in °C.
            mass_flow_kg_per_s: Mass flow while the circuit runs, in kg/s, at least 0.
            heat_delivered_w: Signed emitter thermal power while the circuit runs, in W; 0 when ``mass_flow_kg_per_s``
                is 0.
            room_temperature_c: Start-of-step indoor air temperature, in °C.
            dt_s: Duration of the whole step, in s, above 0.
            allow_cooling: Whether cold standing water may absorb heat from a warmer room.

        Returns:
            The mean temperature while the circuit runs (or over the step while standing), which is its return, and the
            end temperature, the stored energy, the heat brought and the mean heat delivered of the whole step.

        Raises:
            ValueError: If ``running_fraction`` is not finite or outside [0, 1], or ``heat_delivered_w`` is not 0 when
                ``mass_flow_kg_per_s`` is 0.
            NegativeMassFlowError: If ``mass_flow_kg_per_s`` is not finite or negative.
        """
        if not math.isfinite(running_fraction) or not 0.0 <= running_fraction <= 1.0:
            raise ValueError(f"running_fraction must be finite and in [0, 1], got {running_fraction!r}.")
        if not math.isfinite(mass_flow_kg_per_s) or mass_flow_kg_per_s < 0.0:
            raise NegativeMassFlowError(f"mass_flow_kg_per_s must be finite and >= 0 kg/s, got {mass_flow_kg_per_s!r}.")
        if mass_flow_kg_per_s == 0.0 and heat_delivered_w != 0.0:
            raise ValueError(f"heat_delivered_w must be 0 W without a mass flow, got {heat_delivered_w!r}.")
        if running_fraction == 0.0 or mass_flow_kg_per_s == 0.0:
            return self.standing_step(t0_c=t0_c, room_temperature_c=room_temperature_c, dt_s=dt_s, allow_cooling=allow_cooling)
        if running_fraction == 1.0:
            return self.step(
                t0_c=t0_c,
                t_in_c=t_in_c,
                mass_flow_kg_per_s=mass_flow_kg_per_s,
                heat_delivered_w=heat_delivered_w,
                dt_s=dt_s,
            )
        running = self.step(
            t0_c=t0_c,
            t_in_c=t_in_c,
            mass_flow_kg_per_s=mass_flow_kg_per_s,
            heat_delivered_w=heat_delivered_w,
            dt_s=dt_s * running_fraction,
        )
        standing = self.standing_step(
            t0_c=running.t_end_c,
            room_temperature_c=room_temperature_c,
            dt_s=dt_s * (1.0 - running_fraction),
            allow_cooling=allow_cooling,
        )
        return PipeWaterStep(
            t_mean_c=running.t_mean_c,
            t_end_c=standing.t_end_c,
            stored_change_j=running.stored_change_j + standing.stored_change_j,
            heat_in_j=running.heat_in_j,
            heat_delivered_w=running.heat_delivered_w * running_fraction + standing.heat_delivered_w * (1.0 - running_fraction),
        )

    def _flow_relaxation_parameters(
        self, *, t_in_c: float, mass_flow_kg_per_s: float, heat_delivered_w: float, dt_s: float
    ) -> Tuple[float, float, float]:
        """Return ``(m * c, a = m * c * dt / C, T_inf)`` for flowing pipe water."""
        mc_w_per_k = mass_flow_kg_per_s * Water.SPECIFIC_HEAT_J_PER_KG_K
        a = mc_w_per_k * dt_s / self.heat_capacity_j_per_k
        t_inf_c = t_in_c - heat_delivered_w / mc_w_per_k
        return mc_w_per_k, a, t_inf_c

    def running_fraction_for_draw(
        self,
        *,
        draw_w: float,
        requested_fraction: float,
        t0_c: float,
        t_in_c: float,
        mass_flow_kg_per_s: float,
        heat_delivered_w: float,
        dt_s: float,
    ) -> float:
        """Return the fraction of the step the circuit runs to draw a given heating power from its buffer.

        A circuit that runs the fraction ``r`` draws ``r Q + (C / dt) (T_ret - T0) (1 - exp(-r m c dt / C))``, the heat of the
        emitters and the heat that warms the pipe water, with ``T_ret = T_in - Q / (m c)``. For ``Q >= 0`` and
        ``draw_w > 0``, the draw is either concave-increasing (``T_ret >= T0``) or strictly convex from 0 (``T_ret < T0``),
        so Newton's steps starting at 0 or 1 respectively approach the unique root in (0, 1) from one side. For example,
        water at 20 °C that has to be warmed takes a larger share of a short run than of a long one, so half the draw of a
        whole step needs less than half the step.

        Args:
            draw_w: The heat to draw, in W as a mean over the whole step, finite and above 0.
            requested_fraction: The fraction the controller asks for, finite and from 0 to 1. Where it draws ``draw_w``
                it is returned as it is, so a converged step repeats exactly.
            t0_c: Pipe water temperature at the start of the step, in °C, finite.
            t_in_c: Supply temperature entering from the buffer, in °C, finite.
            mass_flow_kg_per_s: Mass flow while the circuit runs, in kg/s, finite and above 0.
            heat_delivered_w: Emitter heating power while the circuit runs, in W, finite and at least 0.
            dt_s: Duration of the whole step, in s, finite and above 0.

        Returns:
            The fraction, from 0 to 1; 1 where the whole step draws no more than ``draw_w``.

        Raises:
            ValueError: If any argument is non-finite or outside its documented domain.
            NegativeMassFlowError: If ``mass_flow_kg_per_s`` is not finite or not above 0.
            PipeWaterDrawDidNotConvergeError: If Newton's method does not converge within its iteration limit.
        """
        if not math.isfinite(draw_w) or draw_w <= 0.0:
            raise ValueError(f"draw_w must be finite and > 0 W, got {draw_w!r}.")
        if not math.isfinite(requested_fraction) or not 0.0 <= requested_fraction <= 1.0:
            raise ValueError(f"requested_fraction must be finite and in [0, 1], got {requested_fraction!r}.")
        if not math.isfinite(mass_flow_kg_per_s) or mass_flow_kg_per_s <= 0.0:
            raise NegativeMassFlowError(f"mass_flow_kg_per_s must be finite and > 0 kg/s, got {mass_flow_kg_per_s!r}.")
        if not math.isfinite(heat_delivered_w) or heat_delivered_w < 0.0:
            raise ValueError(f"heat_delivered_w must be finite and >= 0 W, got {heat_delivered_w!r}.")
        if not math.isfinite(dt_s) or dt_s <= 0.0:
            raise ValueError(f"dt_s must be finite and > 0 s, got {dt_s!r}.")
        if not math.isfinite(t0_c) or not math.isfinite(t_in_c):
            raise ValueError(f"t0_c and t_in_c must be finite, got t0_c={t0_c!r}, t_in_c={t_in_c!r}.")
        _, a, t_inf_c = self._flow_relaxation_parameters(
            t_in_c=t_in_c, mass_flow_kg_per_s=mass_flow_kg_per_s, heat_delivered_w=heat_delivered_w, dt_s=dt_s
        )
        warming_w = (t_inf_c - t0_c) * self.heat_capacity_j_per_k / dt_s
        requested_draw_w = requested_fraction * heat_delivered_w + warming_w * (-math.expm1(-a * requested_fraction))
        if abs(requested_draw_w - draw_w) <= self._DRAW_TOLERANCE * draw_w:
            return requested_fraction
        if heat_delivered_w + warming_w * (-math.expm1(-a)) <= draw_w:
            return 1.0
        fraction = 0.0 if warming_w >= 0.0 else 1.0
        for _ in range(self._LARGEST_NUMBER_OF_NEWTON_STEPS):
            decay = math.exp(-a * fraction)
            slope = heat_delivered_w + warming_w * a * decay
            if slope <= 0.0:
                break
            change = (draw_w - fraction * heat_delivered_w - warming_w * (-math.expm1(-a * fraction))) / slope
            fraction += change
            if abs(change) < self._FRACTION_TOLERANCE:
                return min(max(fraction, 0.0), 1.0)
        raise PipeWaterDrawDidNotConvergeError(
            f"running_fraction_for_draw did not converge in {self._LARGEST_NUMBER_OF_NEWTON_STEPS} Newton steps for "
            f"draw_w={draw_w} W, heat_delivered_w={heat_delivered_w} W, mass_flow_kg_per_s={mass_flow_kg_per_s} kg/s, "
            f"t0_c={t0_c} °C, t_in_c={t_in_c} °C, dt_s={dt_s} s."
        )

    def standing_step(self, *, t0_c: float, room_temperature_c: float, dt_s: float, allow_cooling: bool = False) -> PipeWaterStep:
        """Integrate standing pipe water toward room temperature by free convection without mass flow.

        This is :meth:`hisim.hydronics.MixedNode.step` without an inflow, so ``t_mean_c`` and ``t_end_c`` approach
        ``room_temperature_c`` monotonically at any step length and ``heat_delivered_w * dt_s + stored_change_j == 0``.
        For example, the 889 kJ/K of a 121.2 m² house at 34 °C with 527 W/K to a room at 20 °C cool to 28.2 °C in 900 s.
        When ``allow_cooling`` is False, water at or below room temperature exchanges nothing so a heating-only circuit
        never books passive summer cooling.

        Args:
            t0_c: Pipe water temperature at the start of the step, in °C.
            room_temperature_c: Start-of-step indoor air temperature, in °C.
            dt_s: Step duration, in s, above 0.
            allow_cooling: Whether water cooler than the room may absorb heat from it.

        Returns:
            Step-mean temperature, end-of-step temperature, stored energy change, zero inflow heat and delivered power.
        """
        if t0_c <= room_temperature_c and not allow_cooling:
            return PipeWaterStep(t_mean_c=t0_c, t_end_c=t0_c, stored_change_j=0.0, heat_in_j=0.0, heat_delivered_w=0.0)
        node = MixedNode.step(
            t0_c=t0_c,
            inflows=(),
            ua_w_per_k=self.standing_conductance_w_per_k,
            t_amb_c=room_temperature_c,
            dt_s=dt_s,
            heat_capacity_j_per_k=self.heat_capacity_j_per_k,
        )
        return PipeWaterStep(
            t_mean_c=node.t_mean_c,
            t_end_c=node.t_end_c,
            stored_change_j=0.0 - node.loss_j,
            heat_in_j=0.0,
            heat_delivered_w=node.loss_j / dt_s,
        )

    def step(self, *, t0_c: float, t_in_c: float, mass_flow_kg_per_s: float, heat_delivered_w: float, dt_s: float) -> PipeWaterStep:
        """Integrate the temperature of flowing pipe water analytically over one step.

        For example, water at 21 °C heated by 0.27 kg/s at 35 °C whose emitters give 7900 W moves towards an
        equilibrium of 28 °C. Water without flow is :meth:`standing_step`'s.

        Args:
            t0_c: Pipe water temperature at the start of the step, in °C.
            t_in_c: Supply temperature entering from the generator, in °C.
            mass_flow_kg_per_s: Mass flow through the generator circuit, in kg/s, above 0.
            heat_delivered_w: Signed thermal power delivered to the building, in W (positive heating, negative cooling).
            dt_s: Step duration, in s, above 0.

        Returns:
            Step-mean temperature, end-of-step temperature, stored energy change, circuit heat inflow and delivered heat.

        Raises:
            NegativeMassFlowError: If ``mass_flow_kg_per_s`` is not above 0.
        """
        if not mass_flow_kg_per_s > 0.0:
            raise NegativeMassFlowError(f"mass_flow_kg_per_s of flowing pipe water must be > 0 kg/s, got {mass_flow_kg_per_s!r}.")
        _, a, t_inf_c = self._flow_relaxation_parameters(
            t_in_c=t_in_c, mass_flow_kg_per_s=mass_flow_kg_per_s, heat_delivered_w=heat_delivered_w, dt_s=dt_s
        )
        phi = MixedNode.relaxation_mean_factor(a)
        t_mean_c = t_inf_c + (t0_c - t_inf_c) * phi
        delta_t_c = (t_inf_c - t0_c) * a * phi
        t_end_c = t0_c + delta_t_c
        heat_in_j = circuit_power_w(mass_flow_kg_per_s=mass_flow_kg_per_s, t_supply_c=t_in_c, t_return_c=t_mean_c) * dt_s
        stored_change_j = self.heat_capacity_j_per_k * delta_t_c
        return PipeWaterStep(
            t_mean_c=t_mean_c,
            t_end_c=t_end_c,
            stored_change_j=stored_change_j,
            heat_in_j=heat_in_j,
            heat_delivered_w=heat_delivered_w,
        )
