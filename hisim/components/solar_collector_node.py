"""Thermal capacitance node and efficiency curve for a flat-plate solar collector."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import ClassVar, NamedTuple, Tuple

import numpy as np

from hisim import hydronics
from hisim.subcomponents.base import Subcomponent
from hisim.subcomponents.pumps import FixedLiftPump, PumpOperatingPoint


def flat_plate_collector_heat_w_m2(
    eta_0: float,
    a_1: float,
    a_2: float,
    temperature_collector_inlet_deg_c: float,
    delta_temperature_n_k: float,
    ambient_air_temperature_deg_c: float,
    collector_irradiance_w_m2: np.float64,
) -> np.float64:
    """Return the heat one square metre of flat plate collector delivers, in W/m².

    ``oemof.thermal.solar_thermal_collector.calc_eta_c_flate_plate`` times the irradiance, for one
    instant, written out in scalars. The operations and their order are oemof's, down to squaring
    the temperature difference as a numpy float64 (which is what oemof's Series element is), so the
    result is bit for bit what the Series call gave; ``tests/test_solar_thermal_system.py`` pins
    that. An efficiency is clipped at zero, and with no irradiance it is zero.
    """
    delta_t = np.float64(temperature_collector_inlet_deg_c + delta_temperature_n_k - ambient_air_temperature_deg_c)
    efficiency: float = 0
    if collector_irradiance_w_m2 > 0:
        eta = eta_0 - a_1 * delta_t / collector_irradiance_w_m2 - a_2 * delta_t**2 / collector_irradiance_w_m2
        if eta > 0:
            efficiency = eta
    return np.float64(efficiency * collector_irradiance_w_m2)


@dataclass(frozen=True, kw_only=True)
class FlatPlateCollectorCurve(Subcomponent):
    """A flat-plate collector's efficiency curve, the subcomponent that turns irradiance into heat at a mean temperature.

    The efficiency is ``eta_0 - a_1 dT / G - a_2 dT^2 / G`` with ``dT`` the collector's mean temperature (the inlet
    plus the inlet-to-mean difference, half the lift from inlet to outlet) above the air and ``G`` the irradiance on
    its plane; a subcomponent built once from the configuration, so each method is a pure function of its arguments.
    """

    #: The optical efficiency, dimensionless.
    eta_0: float
    #: The linear heat loss coefficient, in W/(m² K).
    a_1_in_watt_per_m2_per_kelvin: float
    #: The quadratic heat loss coefficient, in W/(m² K²).
    a_2_in_watt_per_m2_per_kelvin_squared: float

    def __post_init__(self) -> None:
        """Refuse non-finite or unphysical optical efficiency or heat-loss coefficients when built.

        Raises:
            ValueError: If ``eta_0`` is not finite or not in ``(0, 1]``, if ``a_1_in_watt_per_m2_per_kelvin`` is not
                finite or not above 0, or if ``a_2_in_watt_per_m2_per_kelvin_squared`` is not finite or negative.
        """
        if not math.isfinite(self.eta_0) or not 0.0 < self.eta_0 <= 1.0:
            raise ValueError(f"FlatPlateCollectorCurve.eta_0 must be finite and in (0, 1], got {self.eta_0!r}.")
        a_1 = self.a_1_in_watt_per_m2_per_kelvin
        if not math.isfinite(a_1) or a_1 <= 0.0:
            raise ValueError(
                f"FlatPlateCollectorCurve.a_1_in_watt_per_m2_per_kelvin must be finite and above 0 W/(m2 K), got {a_1!r}."
            )
        a_2 = self.a_2_in_watt_per_m2_per_kelvin_squared
        if not math.isfinite(a_2) or a_2 < 0.0:
            raise ValueError(
                f"FlatPlateCollectorCurve.a_2_in_watt_per_m2_per_kelvin_squared must be finite and at least 0 W/(m2 K2), got {a_2!r}."
            )

    def heat_in_watt_per_m2(
        self,
        *,
        inlet_temperature_in_celsius: float,
        inlet_to_mean_temperature_difference_in_kelvin: float,
        ambient_temperature_in_celsius: float,
        irradiance_in_watt_per_m2: float,
    ) -> float:
        """Return the heat one square metre of collector delivers at an inlet and a mean temperature, in W/m².

        It is :func:`flat_plate_collector_heat_w_m2`, zero when the efficiency is not positive. For example, at
        500 W/m², a 40 °C inlet, a 10 K inlet-to-mean difference and 5 °C outside a typical collector delivers about
        215 W/m².

        Args:
            inlet_temperature_in_celsius: The collector's inlet temperature, in °C.
            inlet_to_mean_temperature_difference_in_kelvin: How far the collector's mean temperature lies above its
                inlet, in K: half the lift from inlet to outlet.
            ambient_temperature_in_celsius: The outside air temperature, in °C.
            irradiance_in_watt_per_m2: The irradiance on the collector plane, in W/m².

        Returns:
            The heat per square metre of collector, in W/m².
        """
        return float(
            flat_plate_collector_heat_w_m2(
                eta_0=self.eta_0,
                a_1=self.a_1_in_watt_per_m2_per_kelvin,
                a_2=self.a_2_in_watt_per_m2_per_kelvin_squared,
                temperature_collector_inlet_deg_c=inlet_temperature_in_celsius,
                delta_temperature_n_k=inlet_to_mean_temperature_difference_in_kelvin,
                ambient_air_temperature_deg_c=ambient_temperature_in_celsius,
                collector_irradiance_w_m2=np.float64(irradiance_in_watt_per_m2),
            )
        )

    def lift_at_mass_flow_in_kelvin(
        self,
        *,
        inlet_temperature_in_celsius: float,
        ambient_temperature_in_celsius: float,
        irradiance_in_watt_per_m2: float,
        mass_flow_in_kg_per_second_per_m2: float,
    ) -> float:
        """Return the lift from inlet to outlet a collector gives at a fixed flow per m², in K; 0 without heat.

        At a fixed flow the lift ``L`` and the heat set each other: the heat is the curve's at the mean temperature,
        the inlet plus ``L / 2``, and the water carries it, ``c m L``. With ``x`` the inlet above the air and ``q_0``
        the heat at a mean temperature equal to the inlet, the balance ``c m L = q_0 - (a_1 / 2 + a_2 x) L -
        a_2 L^2 / 4`` is a quadratic in ``L`` with one positive root while ``q_0`` is positive. For example, the
        flat-plate preset's curve at 200 W/m², a 45 °C inlet and 20 °C air, at 5 kg/(m² h), lifts the water by
        8.5 K.

        Args:
            inlet_temperature_in_celsius: The collector's inlet temperature, in °C.
            ambient_temperature_in_celsius: The outside air temperature, in °C.
            irradiance_in_watt_per_m2: The irradiance on the collector plane, in W/m².
            mass_flow_in_kg_per_second_per_m2: The flow through one m² of collector, in kg/(s m²), above 0.

        Returns:
            The lift, in K.
        """
        if irradiance_in_watt_per_m2 <= 0.0:
            return 0.0
        inlet_above_air_in_kelvin = inlet_temperature_in_celsius - ambient_temperature_in_celsius
        a_1 = self.a_1_in_watt_per_m2_per_kelvin
        a_2 = self.a_2_in_watt_per_m2_per_kelvin_squared
        heat_at_the_inlet_in_watt_per_m2 = (
            self.eta_0 * irradiance_in_watt_per_m2
            - a_1 * inlet_above_air_in_kelvin
            - a_2 * inlet_above_air_in_kelvin * inlet_above_air_in_kelvin
        )
        if heat_at_the_inlet_in_watt_per_m2 <= 0.0:
            return 0.0
        linear_in_watt_per_m2_per_kelvin = (
            hydronics.Water.SPECIFIC_HEAT_J_PER_KG_K * mass_flow_in_kg_per_second_per_m2
            + a_1 / 2.0
            + a_2 * inlet_above_air_in_kelvin
        )
        # the root of a_2/4 L^2 + linear L - q_0 = 0 in the form that stays exact for a_2 = 0
        return (
            2.0
            * heat_at_the_inlet_in_watt_per_m2
            / (
                linear_in_watt_per_m2_per_kelvin
                + math.sqrt(
                    linear_in_watt_per_m2_per_kelvin * linear_in_watt_per_m2_per_kelvin
                    + a_2 * heat_at_the_inlet_in_watt_per_m2
                )
            )
        )

    def stagnation_temperature_in_celsius(
        self, *, ambient_temperature_in_celsius: float, irradiance_in_watt_per_m2: float
    ) -> float:
        """Return the temperature a collector reaches while no water flows through it, in °C.

        Without flow the collector warms until its heat loss equals the irradiance it absorbs, so its temperature
        ``T`` solves ``eta_0 G = a_1 (T - T_a) + a_2 (T - T_a)^2``: the efficiency curve at zero heat, with the whole
        collector at one temperature. For example, the flat-plate preset's curve (``eta_0`` 0.78, ``a_1`` 3.2,
        ``a_2`` 0.015) stagnates 40.9 K above the air at 200 W/m², at 60.9 °C in 20 °C air. Without irradiance the
        collector is at the air temperature.

        Args:
            ambient_temperature_in_celsius: The outside air temperature, in °C.
            irradiance_in_watt_per_m2: The irradiance on the collector plane, in W/m².

        Returns:
            The stagnation temperature, in °C.
        """
        absorbed_in_watt_per_m2 = self.eta_0 * max(irradiance_in_watt_per_m2, 0.0)
        a_1 = self.a_1_in_watt_per_m2_per_kelvin
        a_2 = self.a_2_in_watt_per_m2_per_kelvin_squared
        if a_2 > 0.0:
            excess_in_kelvin = (math.sqrt(a_1 * a_1 + 4.0 * a_2 * absorbed_in_watt_per_m2) - a_1) / (2.0 * a_2)
        else:
            excess_in_kelvin = absorbed_in_watt_per_m2 / a_1
        return ambient_temperature_in_celsius + excess_in_kelvin


class CollectorThermalStep(NamedTuple):
    """Result of one analytically integrated thermal step of the solar collector node.

    Attributes:
        t_mean_flowing_c: Step-mean collector outlet temperature during the flowing part of the step (°C); equals
            the inlet temperature when no water flows.
        t_end_c: Collector temperature at the end of the step (°C), committed as state for the next step.
        effective_mass_flow_kg_per_s: Step-averaged mass flow delivered to the solar loop (kg/s).
        active_flow_fraction: Fraction of the step during which water actually flowed (0 to ``requested_ratio``).
        stored_change_j: Change in thermal energy stored in the collector mass over the step, ``C * (t_end - t0)`` (J).
    """

    t_mean_flowing_c: float
    t_end_c: float
    effective_mass_flow_kg_per_s: float
    active_flow_fraction: float
    stored_change_j: float


@dataclass(frozen=True)
class SolarCollectorThermalNode(Subcomponent):
    """Exact analytical lumped thermal-capacitance node for a flat-plate solar collector (EN ISO 9806).

    Integrates the collector temperature state ``T(t)`` analytically over a step of duration ``dt_s`` with effective
    thermal capacity ``C'`` per m² of aperture area (total ``C = C' * A``):

    * While standing (``m = 0``), the collector is isothermal at ``T`` and solves
      ``C' dT/dt = eta_0 G - a_1 (T - T_a) - a_2 (T - T_a)^2``, relaxing analytically toward stagnation.
    * While flowing (``m > 0``), fluid enters at ``T_in`` and leaves at ``T``, with EN ISO 9806 thermal loss at the
      mean fluid temperature ``T_m = (T_in + T) / 2``:
      ``C' dT/dt = eta_0 G - a_1 (T_m - T_a) - a_2 (T_m - T_a)^2 - (m / A) c_p (T - T_in)``.

    Both regimes are constant-coefficient Riccati equations in ``u = T - T_inf``, ``C' du/dt = -k_1 u - k_2 u^2``,
    whose closed-form solution gives exact step-end and step-mean temperatures at any timestep without Euler overshoot
    or splitting error. A flowing step stops its flow at the exact analytical crossing time if the collector cools to
    ``T_in`` (and warms passively until ``T_in`` if started colder than ``T_in``), so the collector never cools the
    storage on a ``may_cool=False`` loop and closes its energy balance identically.
    """

    #: Threshold below which ``log1p(x) / x`` uses its 4-term Taylor polynomial (remainder < 2e-17).
    SMALL_X_THRESHOLD: ClassVar[float] = 1e-4

    curve: FlatPlateCollectorCurve
    area_m2: float
    heat_capacity_per_area_in_joule_per_m2_kelvin: float

    def __post_init__(self) -> None:
        """Refuse non-finite or non-positive collector area or heat capacity per area.

        Raises:
            ValueError: If ``area_m2`` or ``heat_capacity_per_area_in_joule_per_m2_kelvin`` is not finite or <= 0.
        """
        if not math.isfinite(self.area_m2) or self.area_m2 <= 0.0:
            raise ValueError(f"area_m2 must be finite and above 0 m2, got {self.area_m2!r}.")
        cap = self.heat_capacity_per_area_in_joule_per_m2_kelvin
        if not math.isfinite(cap) or cap <= 0.0:
            raise ValueError(
                f"heat_capacity_per_area_in_joule_per_m2_kelvin must be finite and above 0 J/(m2 K), got {cap!r}."
            )

    @property
    def heat_capacity_in_joule_per_kelvin(self) -> float:
        """Total effective thermal capacity of the collector field ``C = C' * A``, in J/K."""
        return self.area_m2 * self.heat_capacity_per_area_in_joule_per_m2_kelvin

    @classmethod
    def _log1p_over_x(cls, x: float) -> float:
        """Return ``ln(1 + x) / x``, evaluated via Taylor series near zero to avoid cancellation."""
        if abs(x) < cls.SMALL_X_THRESHOLD:
            return 1.0 - x * (0.5 - x * (1.0 / 3.0 - x * 0.25))
        return math.log1p(x) / x

    @classmethod
    def _riccati_step(
        cls,
        *,
        t0_c: float,
        t_inf_c: float,
        k1_w_per_m2_k: float,
        k2_w_per_m2_k2: float,
        cap_j_per_m2_k: float,
        dt_s: float,
    ) -> Tuple[float, float]:
        """Solve ``C' du/dt = -k_1 u - k_2 u^2`` analytically over ``dt_s`` for ``u = T - T_inf``.

        Returns:
            ``(t_mean_c, t_end_c)`` over the interval ``[0, dt_s]``.
        """
        u0 = t0_c - t_inf_c
        if dt_s <= 0.0 or u0 == 0.0:
            return t0_c, t0_c
        a = k1_w_per_m2_k * dt_s / cap_j_per_m2_k
        phi = hydronics.MixedNode.relaxation_mean_factor(a)
        exp_decay = a * phi  # 1 - exp(-a), cancellation-free for small a
        beta = (k2_w_per_m2_k2 * u0 / k1_w_per_m2_k) if k1_w_per_m2_k > 0.0 else 0.0
        beta_e = beta * exp_decay
        denom = 1.0 + beta_e
        delta_t_c = -u0 * (1.0 + beta) * exp_decay / denom
        t_end_c = t0_c + delta_t_c
        t_mean_c = t_inf_c + u0 * phi * cls._log1p_over_x(beta_e)
        return t_mean_c, t_end_c

    @staticmethod
    def _riccati_cross_time(
        *,
        t0_c: float,
        t_target_c: float,
        t_inf_c: float,
        k1_w_per_m2_k: float,
        k2_w_per_m2_k2: float,
        cap_j_per_m2_k: float,
    ) -> float:
        """Return the exact time in s at which ``T(t)`` crosses ``t_target_c`` lying strictly between ``t0_c`` and ``t_inf_c``."""
        u0 = t0_c - t_inf_c
        u_target = t_target_c - t_inf_c
        ratio = (u0 * (k1_w_per_m2_k + k2_w_per_m2_k2 * u_target)) / (
            u_target * (k1_w_per_m2_k + k2_w_per_m2_k2 * u0)
        )
        return (cap_j_per_m2_k / k1_w_per_m2_k) * math.log(ratio)

    def _standing_parameters(
        self, *, ambient_temperature_in_celsius: float, irradiance_in_watt_per_m2: float
    ) -> Tuple[float, float, float]:
        """Return ``(t_inf_c, k1_w_per_m2_k, k2_w_per_m2_k2)`` for a standing collector (zero mass flow)."""
        t_inf_c = self.curve.stagnation_temperature_in_celsius(
            ambient_temperature_in_celsius=ambient_temperature_in_celsius,
            irradiance_in_watt_per_m2=irradiance_in_watt_per_m2,
        )
        a_1 = self.curve.a_1_in_watt_per_m2_per_kelvin
        a_2 = self.curve.a_2_in_watt_per_m2_per_kelvin_squared
        k1 = a_1 + 2.0 * a_2 * (t_inf_c - ambient_temperature_in_celsius)
        return t_inf_c, k1, a_2

    def _flowing_parameters(
        self,
        *,
        inlet_temperature_in_celsius: float,
        ambient_temperature_in_celsius: float,
        irradiance_in_watt_per_m2: float,
        mass_flow_per_area_kg_per_s_m2: float,
    ) -> Tuple[float, float, float]:
        """Return ``(t_inf_c, k1_w_per_m2_k, k2_w_per_m2_k2)`` for a flowing collector at constant mass flow per m²."""
        inlet_above_air = inlet_temperature_in_celsius - ambient_temperature_in_celsius
        a_1 = self.curve.a_1_in_watt_per_m2_per_kelvin
        a_2 = self.curve.a_2_in_watt_per_m2_per_kelvin_squared
        q_at_inlet = (
            self.curve.eta_0 * max(irradiance_in_watt_per_m2, 0.0)
            - a_1 * inlet_above_air
            - a_2 * inlet_above_air * inlet_above_air
        )
        mc_per_area = mass_flow_per_area_kg_per_s_m2 * hydronics.Water.SPECIFIC_HEAT_J_PER_KG_K
        linear = mc_per_area + 0.5 * a_1 + a_2 * inlet_above_air
        if a_2 > 0.0:
            discriminant = linear * linear + a_2 * q_at_inlet
            # positive physical root of (a_2/4) L^2 + linear * L - q_at_inlet = 0
            sqrt_disc = math.sqrt(max(discriminant, 0.0))
            lift_eq = (2.0 * q_at_inlet / (linear + sqrt_disc)) if q_at_inlet >= 0.0 else ((-linear + sqrt_disc) / (0.5 * a_2))
        else:
            lift_eq = q_at_inlet / linear
        t_inf_c = inlet_temperature_in_celsius + lift_eq
        t_mean_inf_above_air = inlet_above_air + 0.5 * lift_eq
        k1 = mc_per_area + 0.5 * a_1 + a_2 * t_mean_inf_above_air
        return t_inf_c, k1, 0.25 * a_2

    def step_standing(
        self, *, t0_c: float, ambient_temperature_in_celsius: float, irradiance_in_watt_per_m2: float, dt_s: float
    ) -> Tuple[float, float]:
        """Integrate the standing collector temperature analytically over ``dt_s`` seconds.

        Args:
            t0_c: Collector temperature at the start of the interval, in °C.
            ambient_temperature_in_celsius: Outside air temperature, in °C.
            irradiance_in_watt_per_m2: Plane-of-array irradiance, in W/m².
            dt_s: Duration of the interval, in s.

        Returns:
            ``(t_mean_c, t_end_c)`` over ``dt_s``.
        """
        t_inf_c, k1, k2 = self._standing_parameters(
            ambient_temperature_in_celsius=ambient_temperature_in_celsius,
            irradiance_in_watt_per_m2=irradiance_in_watt_per_m2,
        )
        return self._riccati_step(
            t0_c=t0_c,
            t_inf_c=t_inf_c,
            k1_w_per_m2_k=k1,
            k2_w_per_m2_k2=k2,
            cap_j_per_m2_k=self.heat_capacity_per_area_in_joule_per_m2_kelvin,
            dt_s=dt_s,
        )

    def step(
        self,
        *,
        t0_c: float,
        inlet_temperature_in_celsius: float,
        ambient_temperature_in_celsius: float,
        irradiance_in_watt_per_m2: float,
        full_mass_flow_kg_per_s: float,
        requested_ratio: float,
        dt_s: float,
    ) -> CollectorThermalStep:
        """Integrate the collector temperature and fluid heat delivery analytically over one timestep.

        Args:
            t0_c: Collector temperature at the start of the step, in °C.
            inlet_temperature_in_celsius: Return fluid temperature entering from the storage, in °C.
            ambient_temperature_in_celsius: Outside air temperature, in °C.
            irradiance_in_watt_per_m2: Plane-of-array irradiance, in W/m².
            full_mass_flow_kg_per_s: Full-load pump mass flow while flowing, in kg/s (0 while standing).
            requested_ratio: Commanded part-load fraction of the step, in ``[0, 1]``.
            dt_s: Step duration, in s, above 0.

        Returns:
            :class:`CollectorThermalStep` with flowing mean temperature, end temperature, averaged flow,
            active flow fraction, and stored thermal energy change ``C * (t_end - t0)``.
        """
        cap_total = self.heat_capacity_in_joule_per_kelvin
        cap_area = self.heat_capacity_per_area_in_joule_per_m2_kelvin
        if requested_ratio <= 0.0 or full_mass_flow_kg_per_s <= 0.0:
            _, t_end_c = self.step_standing(
                t0_c=t0_c,
                ambient_temperature_in_celsius=ambient_temperature_in_celsius,
                irradiance_in_watt_per_m2=irradiance_in_watt_per_m2,
                dt_s=dt_s,
            )
            return CollectorThermalStep(
                t_mean_flowing_c=inlet_temperature_in_celsius,
                t_end_c=t_end_c,
                effective_mass_flow_kg_per_s=0.0,
                active_flow_fraction=0.0,
                stored_change_j=cap_total * (t_end_c - t0_c),
            )

        t_run = requested_ratio * dt_s
        t_idle_after = dt_s - t_run
        t_inf_flow, k1_flow, k2_flow = self._flowing_parameters(
            inlet_temperature_in_celsius=inlet_temperature_in_celsius,
            ambient_temperature_in_celsius=ambient_temperature_in_celsius,
            irradiance_in_watt_per_m2=irradiance_in_watt_per_m2,
            mass_flow_per_area_kg_per_s_m2=full_mass_flow_kg_per_s / self.area_m2,
        )

        # Case D: neither initial stored heat nor irradiance can heat fluid above inlet
        if t0_c <= inlet_temperature_in_celsius and t_inf_flow <= inlet_temperature_in_celsius:
            _, t_end_c = self.step_standing(
                t0_c=t0_c,
                ambient_temperature_in_celsius=ambient_temperature_in_celsius,
                irradiance_in_watt_per_m2=irradiance_in_watt_per_m2,
                dt_s=dt_s,
            )
            return CollectorThermalStep(
                t_mean_flowing_c=inlet_temperature_in_celsius,
                t_end_c=t_end_c,
                effective_mass_flow_kg_per_s=0.0,
                active_flow_fraction=0.0,
                stored_change_j=cap_total * (t_end_c - t0_c),
            )

        # Case C: collector starts below inlet while irradiance can heat above inlet (warm passively to inlet first)
        if t0_c < inlet_temperature_in_celsius < t_inf_flow:
            t_stag, k1_stag, k2_stag = self._standing_parameters(
                ambient_temperature_in_celsius=ambient_temperature_in_celsius,
                irradiance_in_watt_per_m2=irradiance_in_watt_per_m2,
            )
            t_warm = self._riccati_cross_time(
                t0_c=t0_c,
                t_target_c=inlet_temperature_in_celsius,
                t_inf_c=t_stag,
                k1_w_per_m2_k=k1_stag,
                k2_w_per_m2_k2=k2_stag,
                cap_j_per_m2_k=cap_area,
            )
            if t_warm >= t_run:
                _, t_end_c = self.step_standing(
                    t0_c=t0_c,
                    ambient_temperature_in_celsius=ambient_temperature_in_celsius,
                    irradiance_in_watt_per_m2=irradiance_in_watt_per_m2,
                    dt_s=dt_s,
                )
                return CollectorThermalStep(
                    t_mean_flowing_c=inlet_temperature_in_celsius,
                    t_end_c=t_end_c,
                    effective_mass_flow_kg_per_s=0.0,
                    active_flow_fraction=0.0,
                    stored_change_j=cap_total * (t_end_c - t0_c),
                )
            t_flow = t_run - t_warm
            t_mean_flow, t_after_run = self._riccati_step(
                t0_c=inlet_temperature_in_celsius,
                t_inf_c=t_inf_flow,
                k1_w_per_m2_k=k1_flow,
                k2_w_per_m2_k2=k2_flow,
                cap_j_per_m2_k=cap_area,
                dt_s=t_flow,
            )
            if t_idle_after > 0.0:
                _, t_end_c = self.step_standing(
                    t0_c=t_after_run,
                    ambient_temperature_in_celsius=ambient_temperature_in_celsius,
                    irradiance_in_watt_per_m2=irradiance_in_watt_per_m2,
                    dt_s=t_idle_after,
                )
            else:
                t_end_c = t_after_run
            active_fraction = t_flow / dt_s
            return CollectorThermalStep(
                t_mean_flowing_c=t_mean_flow,
                t_end_c=t_end_c,
                effective_mass_flow_kg_per_s=active_fraction * full_mass_flow_kg_per_s,
                active_flow_fraction=active_fraction,
                stored_change_j=cap_total * (t_end_c - t0_c),
            )

        # Case B: collector starts hotter than inlet, but equilibrium lies below inlet (stops flowing at inlet crossing)
        if t0_c > inlet_temperature_in_celsius > t_inf_flow:
            t_cross = self._riccati_cross_time(
                t0_c=t0_c,
                t_target_c=inlet_temperature_in_celsius,
                t_inf_c=t_inf_flow,
                k1_w_per_m2_k=k1_flow,
                k2_w_per_m2_k2=k2_flow,
                cap_j_per_m2_k=cap_area,
            )
            if t_cross < t_run:
                t_mean_flow, _ = self._riccati_step(
                    t0_c=t0_c,
                    t_inf_c=t_inf_flow,
                    k1_w_per_m2_k=k1_flow,
                    k2_w_per_m2_k2=k2_flow,
                    cap_j_per_m2_k=cap_area,
                    dt_s=t_cross,
                )
                _, t_end_c = self.step_standing(
                    t0_c=inlet_temperature_in_celsius,
                    ambient_temperature_in_celsius=ambient_temperature_in_celsius,
                    irradiance_in_watt_per_m2=irradiance_in_watt_per_m2,
                    dt_s=dt_s - t_cross,
                )
                active_fraction = t_cross / dt_s
                return CollectorThermalStep(
                    t_mean_flowing_c=t_mean_flow,
                    t_end_c=t_end_c,
                    effective_mass_flow_kg_per_s=active_fraction * full_mass_flow_kg_per_s,
                    active_flow_fraction=active_fraction,
                    stored_change_j=cap_total * (t_end_c - t0_c),
                )

        # Case A (and Case B with t_cross >= t_run): collector stays >= inlet throughout t_run
        t_mean_flow, t_after_run = self._riccati_step(
            t0_c=t0_c,
            t_inf_c=t_inf_flow,
            k1_w_per_m2_k=k1_flow,
            k2_w_per_m2_k2=k2_flow,
            cap_j_per_m2_k=cap_area,
            dt_s=t_run,
        )
        if t_idle_after > 0.0:
            _, t_end_c = self.step_standing(
                t0_c=t_after_run,
                ambient_temperature_in_celsius=ambient_temperature_in_celsius,
                irradiance_in_watt_per_m2=irradiance_in_watt_per_m2,
                dt_s=t_idle_after,
            )
        else:
            t_end_c = t_after_run
        return CollectorThermalStep(
            t_mean_flowing_c=t_mean_flow,
            t_end_c=t_end_c,
            effective_mass_flow_kg_per_s=requested_ratio * full_mass_flow_kg_per_s,
            active_flow_fraction=requested_ratio,
            stored_change_j=cap_total * (t_end_c - t0_c),
        )


def collector_operating_point(
    *,
    pump: FixedLiftPump,
    curve: FlatPlateCollectorCurve,
    inlet_temperature_in_celsius: float,
    ambient_temperature_in_celsius: float,
    irradiance_in_watt_per_m2: float,
    area_m2: float,
) -> PumpOperatingPoint:
    """Return the flow and the supply of a collector field and its temperature-sensor pump, at an inlet.

    First the pump's target lift: the collector heat at a mean temperature half the target lift above the inlet,
    and the pump's flow for that heat (:meth:`FixedLiftPump.operating_point`). Within the pump's bounds that is
    the point, and the supply is the inlet plus the target lift. Outside them the pump runs the nearer bound, and
    the collector's heat depends on its own outlet, so the collector evaluates its lift again at that flow
    (:meth:`FlatPlateCollectorCurve.lift_at_mass_flow_in_kelvin`): below the target lift at the smallest flow,
    above it at the largest. Without heat even at the bound the pump stands: no flow, the water at the inlet.
    The heat is what the water carries, ``c m (T_sup - T_in)``. For example, 4 m² of the flat-plate preset at a
    45 °C inlet in 20 °C air with a 20 K target lift and 5 to 40 kg/(m² h) run 0.0236 kg/s to 65 °C (1975 W) at
    800 W/m², and the smallest flow, 0.0056 kg/s, with an 8.5 K lift (198 W) at 200 W/m².

    Args:
        pump: The collector's pump, a temperature-sensor pump whose bounds are for the whole field.
        curve: The collector's efficiency curve.
        inlet_temperature_in_celsius: The collector's inlet temperature, in °C.
        ambient_temperature_in_celsius: The outside air temperature, in °C.
        irradiance_in_watt_per_m2: The irradiance on the collector plane, in W/m².
        area_m2: The collector area, in m².

    Returns:
        The operating point.
    """
    heat_in_watt = (
        curve.heat_in_watt_per_m2(
            inlet_temperature_in_celsius=inlet_temperature_in_celsius,
            inlet_to_mean_temperature_difference_in_kelvin=pump.target_lift_in_kelvin / 2,
            ambient_temperature_in_celsius=ambient_temperature_in_celsius,
            irradiance_in_watt_per_m2=irradiance_in_watt_per_m2,
        )
        * area_m2
    )
    point = pump.operating_point(
        heat_power_in_watt=max(heat_in_watt, 0.0), return_temperature_in_celsius=inlet_temperature_in_celsius
    )
    if not point.flow_is_clamped:
        return point
    lift_in_kelvin = curve.lift_at_mass_flow_in_kelvin(
        inlet_temperature_in_celsius=inlet_temperature_in_celsius,
        ambient_temperature_in_celsius=ambient_temperature_in_celsius,
        irradiance_in_watt_per_m2=irradiance_in_watt_per_m2,
        mass_flow_in_kg_per_second_per_m2=point.mass_flow_in_kg_per_second / area_m2,
    )
    if lift_in_kelvin <= 0.0:
        return PumpOperatingPoint(
            mass_flow_in_kg_per_second=0.0,
            supply_temperature_in_celsius=inlet_temperature_in_celsius,
            flow_is_clamped=False,
        )
    return PumpOperatingPoint(
        mass_flow_in_kg_per_second=point.mass_flow_in_kg_per_second,
        supply_temperature_in_celsius=inlet_temperature_in_celsius + lift_in_kelvin,
        flow_is_clamped=True,
    )
