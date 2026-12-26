"""Pipe-water thermal node for a heat distribution circuit without a space-heating buffer."""

from __future__ import annotations

import math
from typing import ClassVar, NamedTuple

from hisim.hydronics import MixedNode, NegativeMassFlowError, Water, circuit_power_w
from hisim.subcomponents.base import Subcomponent


class PipeWaterStep(NamedTuple):
    """Result of one step of the bufferless distribution pipe-water node.

    ``t_mean_c`` is the step-mean pipe water temperature published as the return of the generator circuit, ``t_end_c``
    is the end-of-step pipe water temperature committed for the next step, ``stored_change_j`` is
    ``C * (t_end_c - t0_c)``, and ``heat_in_j`` is ``m * c * (t_in_c - t_mean_c) * dt_s``.
    """

    t_mean_c: float
    t_end_c: float
    stored_change_j: float
    heat_in_j: float


class PipeWaterNode(Subcomponent):
    """Exact analytical fully-mixed pipe-water node for a bufferless heat distribution circuit.

    Solves ``C dT/dt = m c (T_in - T) - Q_del`` analytically over one step of duration ``dt_s`` with constant flow
    ``m``, inlet ``T_in`` and delivered emitter heat ``Q_del`` (positive heating, negative cooling). With
    ``a = m c dt_s / C``, ``phi = (1 - exp(-a)) / a`` (:meth:`hisim.hydronics.MixedNode.relaxation_mean_factor`) and
    equilibrium return ``T_inf = T_in - Q_del / (m c)``:

    * ``T_mean = T_inf + (T0 - T_inf) * phi``
    * ``T_end = T0 + (T_inf - T0) * a * phi``

    Publishing ``T_mean`` as the generator circuit's return makes the generator's booked heat
    ``m c (T_in - T_mean) dt_s`` equal ``Q_del dt_s + C (T_end - T0)`` identically at every step length (60 s, 900 s,
    3600 s and beyond), while keeping ``T_mean`` and ``T_end`` strictly between ``T0`` and ``T_inf`` without explicit
    Euler overshoot or oscillation.

    The pipes' water volume is an estimate from the floor area, taken from a floor heating's pipe layout. It is used for
    radiator circuits as well, whose pipes and radiators may hold less water.
    """

    #: Inner diameter of the distribution pipes, in m (IEA SHC Task 44 / Annex 38).
    INNER_PIPE_DIAMETER_IN_METER: ClassVar[float] = 0.016
    #: Pipe length per conditioned floor area, in m/m²: a floor heating's pipe layout,
    #: https://www.heizsparer.de/heizung/heizkorper/fussbodenheizung/fussbodenheizung-planen-heizkreise-berechnen
    PIPE_LENGTH_PER_FLOOR_AREA_IN_METER_PER_M2: ClassVar[float] = 8.8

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

    @staticmethod
    def step(
        *,
        t0_c: float,
        t_in_c: float,
        mass_flow_kg_per_s: float,
        heat_delivered_w: float,
        dt_s: float,
        heat_capacity_j_per_k: float,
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

        Returns:
            Step-mean temperature, end-of-step temperature, stored energy change and circuit heat inflow.

        Raises:
            NegativeMassFlowError: If ``mass_flow_kg_per_s`` is negative.
        """
        if mass_flow_kg_per_s < 0.0:
            raise NegativeMassFlowError(f"mass_flow_kg_per_s must be >= 0 kg/s, got {mass_flow_kg_per_s!r}.")
        if mass_flow_kg_per_s == 0.0:
            stored_change_j = -heat_delivered_w * dt_s
            t_end_c = t0_c + stored_change_j / heat_capacity_j_per_k
            return PipeWaterStep(
                t_mean_c=(t0_c + t_end_c) / 2.0,
                t_end_c=t_end_c,
                stored_change_j=stored_change_j,
                heat_in_j=0.0,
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
        return PipeWaterStep(t_mean_c=t_mean_c, t_end_c=t_end_c, stored_change_j=stored_change_j, heat_in_j=heat_in_j)
