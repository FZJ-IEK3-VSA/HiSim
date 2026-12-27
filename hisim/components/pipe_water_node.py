"""Pipe-water thermal node for a heat distribution circuit without a space-heating buffer."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import ClassVar, NamedTuple, Optional

from hisim.hydronics import MixedNode, NegativeHeatLossCoefficientError, NegativeMassFlowError, Water, circuit_power_w
from hisim.subcomponents.base import Subcomponent


class PipeWaterStep(NamedTuple):
    """Result of one step of the bufferless distribution pipe-water node.

    ``t_mean_c`` is the step-mean pipe water temperature published as the return of the generator circuit, ``t_end_c``
    is the end-of-step pipe water temperature committed for the next step, ``stored_change_j`` is
    ``C * (t_end_c - t0_c)``, ``heat_in_j`` is ``m * c * (t_in_c - t_mean_c) * dt_s``, and ``heat_delivered_w`` is the
    signed thermal power delivered to the building (positive heating, negative cooling).
    """

    t_mean_c: float
    t_end_c: float
    stored_change_j: float
    heat_in_j: float
    heat_delivered_w: float = 0.0


@dataclass(frozen=True)
class PipeWaterNode(Subcomponent):
    """Exact analytical fully-mixed pipe-water node for a bufferless heat distribution circuit.

    While water flows (``m > 0``), solves ``C dT/dt = m c (T_in - T) - Q_del`` analytically over one step of duration
    ``dt_s`` with constant flow ``m``, inlet ``T_in`` and delivered emitter heat ``Q_del`` (positive heating, negative
    cooling). With ``a = m c dt_s / C``, ``phi = (1 - exp(-a)) / a``
    (:meth:`hisim.hydronics.MixedNode.relaxation_mean_factor`) and equilibrium return ``T_inf = T_in - Q_del / (m c)``:

    * ``T_mean = T_inf + (T0 - T_inf) * phi``
    * ``T_end = T0 + (T_inf - T0) * a * phi``

    While the pump stands (``m == 0``), standing water exchanges heat with the room at its start-of-step temperature
    ``T_room`` by free convection through the pipe/screed conductance ``UA`` (IEA SHC Task 44 / Annex 38 geometry):
    ``C dT/dt = -UA (T - T_room)``, with ``a = UA dt_s / C``, ``T_mean = T_room + (T0 - T_room) * phi``,
    ``T_end = T0 + (T_room - T0) * a * phi`` and ``Q_del = -C (T_end - T0) / dt_s = UA (T_mean - T_room)``. When
    cooling is not enabled, standing water at or below ``T_room`` exchanges nothing so heating-only circuits never draw
    passive summer cooling from the building.

    Publishing ``T_mean`` as the generator circuit's return makes the generator's booked heat
    ``m c (T_in - T_mean) dt_s`` equal ``Q_del dt_s + C (T_end - T0)`` identically at every step length (60 s, 900 s,
    3600 s and beyond), while keeping ``T_mean`` and ``T_end`` strictly bounded without explicit Euler overshoot.

    The pipes' water volume is an estimate from the floor area, taken from a floor heating's pipe layout. It is used for
    radiator circuits as well, whose pipes and radiators may hold less water.
    """

    #: Inner diameter of the distribution pipes, in m (IEA SHC Task 44 / Annex 38).
    INNER_PIPE_DIAMETER_IN_METER: ClassVar[float] = 0.016
    #: Outer diameter of the distribution pipes, in m (16 mm inner + 2 mm wall, IEA SHC Task 44 / Annex 38).
    OUTER_PIPE_DIAMETER_IN_METER: ClassVar[float] = 0.018
    #: Pipe length per conditioned floor area, in m/m²: a floor heating's pipe layout,
    #: https://www.heizsparer.de/heizung/heizkorper/fussbodenheizung/fussbodenheizung-planen-heizkreise-berechnen
    PIPE_LENGTH_PER_FLOOR_AREA_IN_METER_PER_M2: ClassVar[float] = 8.8
    #: Screed cover thickness above the pipes, in m.
    SCREED_HEIGHT_IN_METER: ClassVar[float] = 0.04
    #: Thermal conductivity of screed, in W/(m·K).
    SCREED_THERMAL_CONDUCTIVITY_IN_WATT_PER_METER_KELVIN: ClassVar[float] = 1.4
    #: Free-convection heat transfer coefficient from screed surface to still indoor air, in W/(m²·K).
    SCREED_TO_AIR_HEAT_TRANSFER_COEFFICIENT_IN_WATT_PER_M2_KELVIN: ClassVar[float] = 5.8

    #: Thermal heat capacity ``C = M * c`` of the pipe water, in J/K.
    heat_capacity_j_per_k: float
    #: Free-convection conductance ``UA`` from standing pipe water to indoor air, in W/K.
    standing_conductance_w_per_k: float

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
    def heat_capacity_in_joule_per_kelvin(cls, floor_area_in_m2: float) -> float:
        """Return the thermal heat capacity ``C = M * c`` of the water in the distribution pipes, in J/K.

        Args:
            floor_area_in_m2: Conditioned floor area served by the circuit, in m², above 0.

        Returns:
            Heat capacity of the pipe water, in J/K.

        Raises:
            ValueError: If ``floor_area_in_m2`` is not finite or not above 0.
        """
        if not math.isfinite(floor_area_in_m2) or floor_area_in_m2 <= 0.0:
            raise ValueError(f"floor_area_in_m2 must be finite and > 0, got {floor_area_in_m2!r}.")
        length_m = cls.PIPE_LENGTH_PER_FLOOR_AREA_IN_METER_PER_M2 * floor_area_in_m2
        volume_m3 = (math.pi / 4.0) * (cls.INNER_PIPE_DIAMETER_IN_METER**2) * length_m
        mass_kg = volume_m3 * Water.DENSITY_KG_PER_M3
        return mass_kg * Water.SPECIFIC_HEAT_J_PER_KG_K

    @classmethod
    def standing_conductance_in_watt_per_kelvin(cls, floor_area_in_m2: float) -> float:
        """Return the free-convection conductance ``UA`` from standing pipe water to indoor air, in W/K.

        Uses the outer pipe surface area (IEA SHC Task 44 / Annex 38) and the series thermal resistance of screed
        conduction plus still-air free convection (``height / k + 1 / h``).

        Args:
            floor_area_in_m2: Conditioned floor area served by the circuit, in m², above 0.

        Returns:
            Thermal conductance ``UA`` from standing pipe water to indoor air, in W/K.

        Raises:
            ValueError: If ``floor_area_in_m2`` is not finite or not above 0.
        """
        if not math.isfinite(floor_area_in_m2) or floor_area_in_m2 <= 0.0:
            raise ValueError(f"floor_area_in_m2 must be finite and > 0, got {floor_area_in_m2!r}.")
        length_m = cls.PIPE_LENGTH_PER_FLOOR_AREA_IN_METER_PER_M2 * floor_area_in_m2
        outer_surface_m2 = math.pi * cls.OUTER_PIPE_DIAMETER_IN_METER * length_m
        thermal_resistance_m2_k_per_w = (
            cls.SCREED_HEIGHT_IN_METER / cls.SCREED_THERMAL_CONDUCTIVITY_IN_WATT_PER_METER_KELVIN
            + 1.0 / cls.SCREED_TO_AIR_HEAT_TRANSFER_COEFFICIENT_IN_WATT_PER_M2_KELVIN
        )
        return outer_surface_m2 / thermal_resistance_m2_k_per_w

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
            heat_delivered_w: Signed emitter thermal power while flowing, in W (ignored when standing).
            room_temperature_c: Start-of-step indoor air temperature, in °C.
            dt_s: Step duration, in s, above 0.
            allow_cooling: Whether cold standing water may absorb heat from a warmer room.

        Returns:
            Step-mean temperature, end-of-step temperature, stored energy change, circuit heat inflow and delivered heat.
        """
        return self.step(
            t0_c=t0_c,
            t_in_c=t_in_c,
            mass_flow_kg_per_s=mass_flow_kg_per_s,
            heat_delivered_w=heat_delivered_w,
            dt_s=dt_s,
            heat_capacity_j_per_k=self.heat_capacity_j_per_k,
            room_temperature_c=room_temperature_c,
            standing_conductance_w_per_k=self.standing_conductance_w_per_k,
            allow_cooling=allow_cooling,
        )

    @staticmethod
    def standing_step(
        *,
        t0_c: float,
        room_temperature_c: float,
        dt_s: float,
        heat_capacity_j_per_k: float,
        standing_conductance_w_per_k: float,
        allow_cooling: bool = False,
    ) -> PipeWaterStep:
        """Integrate standing pipe water toward room temperature by free convection without mass flow.

        Solves ``C dT/dt = -UA (T - T_room)`` analytically over ``dt_s`` via
        :meth:`hisim.hydronics.MixedNode.relaxation_mean_factor` so that ``t_mean_c`` and ``t_end_c`` approach
        ``room_temperature_c`` monotonically at any step length and ``heat_delivered_w * dt_s + stored_change_j == 0``
        identically. When ``allow_cooling`` is False, water at or below room temperature exchanges nothing so a
        heating-only circuit never books passive summer cooling.

        Args:
            t0_c: Pipe water temperature at the start of the step, in °C.
            room_temperature_c: Start-of-step indoor air temperature, in °C.
            dt_s: Step duration, in s, above 0.
            heat_capacity_j_per_k: Pipe-water heat capacity ``C = M * c``, in J/K, above 0.
            standing_conductance_w_per_k: Free-convection conductance ``UA``, in W/K, at least 0.
            allow_cooling: Whether water cooler than the room may absorb heat from it.

        Returns:
            Step-mean temperature, end-of-step temperature, stored energy change, zero inflow heat and delivered power.

        Raises:
            NegativeHeatLossCoefficientError: If ``standing_conductance_w_per_k`` is negative.
        """
        if standing_conductance_w_per_k < 0.0:
            raise NegativeHeatLossCoefficientError(
                f"standing_conductance_w_per_k must be >= 0 W/K, got {standing_conductance_w_per_k!r}."
            )
        if standing_conductance_w_per_k == 0.0 or (not allow_cooling and t0_c <= room_temperature_c):
            return PipeWaterStep(
                t_mean_c=t0_c,
                t_end_c=t0_c,
                stored_change_j=0.0,
                heat_in_j=0.0,
                heat_delivered_w=0.0,
            )
        a = standing_conductance_w_per_k * dt_s / heat_capacity_j_per_k
        phi = MixedNode.relaxation_mean_factor(a)
        t_mean_c = room_temperature_c + (t0_c - room_temperature_c) * phi
        delta_t_c = (room_temperature_c - t0_c) * a * phi
        t_end_c = t0_c + delta_t_c
        stored_change_j = heat_capacity_j_per_k * delta_t_c
        heat_delivered_w = -stored_change_j / dt_s
        return PipeWaterStep(
            t_mean_c=t_mean_c,
            t_end_c=t_end_c,
            stored_change_j=stored_change_j,
            heat_in_j=0.0,
            heat_delivered_w=heat_delivered_w,
        )

    @staticmethod
    def step(
        *,
        t0_c: float,
        t_in_c: float,
        mass_flow_kg_per_s: float,
        heat_delivered_w: float,
        dt_s: float,
        heat_capacity_j_per_k: float,
        room_temperature_c: Optional[float] = None,
        standing_conductance_w_per_k: float = 0.0,
        allow_cooling: bool = False,
    ) -> PipeWaterStep:
        """Integrate the pipe-water temperature analytically over one step.

        For example, water at 21 °C heated by 0.27 kg/s at 35 °C whose emitters give 7900 W moves towards an
        equilibrium of 28 °C. Without flow the heat delivered alone changes the temperature, linearly over the step.

        Args:
            t0_c: Pipe water temperature at the start of the step, in °C.
            t_in_c: Supply temperature entering from the generator, in °C.
            mass_flow_kg_per_s: Mass flow through the generator circuit, in kg/s, at least 0.
            heat_delivered_w: Signed thermal power delivered to the building, in W (positive heating, negative cooling).
            dt_s: Step duration, in s, above 0.
            heat_capacity_j_per_k: Pipe-water heat capacity ``C = M * c``, in J/K, above 0.
            room_temperature_c: Optional start-of-step indoor air temperature, in °C, for standing free convection.
            standing_conductance_w_per_k: Free-convection conductance ``UA`` while standing, in W/K, at least 0.
            allow_cooling: Whether standing water cooler than the room may absorb heat from it.

        Returns:
            Step-mean temperature, end-of-step temperature, stored energy change, circuit heat inflow and delivered heat.

        Raises:
            NegativeMassFlowError: If ``mass_flow_kg_per_s`` is negative.
            NegativeHeatLossCoefficientError: If ``standing_conductance_w_per_k`` is negative.
        """
        if mass_flow_kg_per_s < 0.0:
            raise NegativeMassFlowError(f"mass_flow_kg_per_s must be >= 0 kg/s, got {mass_flow_kg_per_s!r}.")
        if standing_conductance_w_per_k < 0.0:
            raise NegativeHeatLossCoefficientError(
                f"standing_conductance_w_per_k must be >= 0 W/K, got {standing_conductance_w_per_k!r}."
            )
        if mass_flow_kg_per_s == 0.0:
            if room_temperature_c is not None and standing_conductance_w_per_k > 0.0:
                return PipeWaterNode.standing_step(
                    t0_c=t0_c,
                    room_temperature_c=room_temperature_c,
                    dt_s=dt_s,
                    heat_capacity_j_per_k=heat_capacity_j_per_k,
                    standing_conductance_w_per_k=standing_conductance_w_per_k,
                    allow_cooling=allow_cooling,
                )
            stored_change_j = -heat_delivered_w * dt_s
            t_end_c = t0_c + stored_change_j / heat_capacity_j_per_k
            return PipeWaterStep(
                t_mean_c=(t0_c + t_end_c) / 2.0,
                t_end_c=t_end_c,
                stored_change_j=stored_change_j,
                heat_in_j=0.0,
                heat_delivered_w=heat_delivered_w,
            )
        mc_w_per_k = mass_flow_kg_per_s * Water.SPECIFIC_HEAT_J_PER_KG_K
        a = mc_w_per_k * dt_s / heat_capacity_j_per_k
        phi = MixedNode.relaxation_mean_factor(a)
        t_inf_c = t_in_c - heat_delivered_w / mc_w_per_k
        t_mean_c = t_inf_c + (t0_c - t_inf_c) * phi
        delta_t_c = (t_inf_c - t0_c) * a * phi
        t_end_c = t0_c + delta_t_c
        heat_in_j = circuit_power_w(mass_flow_kg_per_s=mass_flow_kg_per_s, t_supply_c=t_in_c, t_return_c=t_mean_c) * dt_s
        stored_change_j = heat_capacity_j_per_k * delta_t_c
        return PipeWaterStep(
            t_mean_c=t_mean_c,
            t_end_c=t_end_c,
            stored_change_j=stored_change_j,
            heat_in_j=heat_in_j,
            heat_delivered_w=heat_delivered_w,
        )
