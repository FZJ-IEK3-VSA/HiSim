"""Thermal capacitance node and efficiency curve for a flat-plate solar collector."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import NamedTuple, Tuple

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


class CollectorTemperatureCourse(NamedTuple):
    """How the collector's temperature runs on while the sun, the air, the inlet and the flow stay as they are.

    With ``u`` the distance from the temperature the collector settles at, its balance per m² is the Riccati equation
    ``C' du/dt = -k_1 u - k_2 u^2``. Its solution ``u(t) = u_0 e^(-a) / (1 + b (1 - e^(-a)))``, with ``a = k_1 t / C'``
    and ``b = k_2 u_0 / k_1``, holds for a time of any length, so a long step needs no sub-steps. For example, the
    preset collector (``C'`` 7000 J/(m² K)) standing in 20 °C air without sun has ``k_1`` = 3.2 W/(m² K) and settles
    at 20 °C: from 50 °C it is at 39.0 °C after 900 s.

    Attributes:
        settles_at_c: The temperature the collector approaches (°C).
        k1_w_per_m2_k: The linear coefficient at that temperature (W/(m² K)), above 0.
        k2_w_per_m2_k2: The quadratic coefficient (W/(m² K²)), 0 or more.
        cap_j_per_m2_k: The collector's heat capacity per m² (J/(m² K)).
    """

    settles_at_c: float
    k1_w_per_m2_k: float
    k2_w_per_m2_k2: float
    cap_j_per_m2_k: float

    def mean_and_end_in_celsius(self, *, start_c: float, duration_s: float) -> Tuple[float, float]:
        """Return the mean temperature over a time and the temperature at its end, in °C.

        Args:
            start_c: The collector's temperature at the start of the time, in °C.
            duration_s: The length of the time, in s, 0 or more.

        Returns:
            The mean and the end temperature, in °C; both are the start for a time of 0 s.
        """
        distance_k = start_c - self.settles_at_c
        exponent = self.k1_w_per_m2_k * duration_s / self.cap_j_per_m2_k
        mean_factor = hydronics.MixedNode.relaxation_mean_factor(exponent)
        decayed = exponent * mean_factor  # 1 - exp(-exponent), exact for a small exponent too
        bend = self.k2_w_per_m2_k2 * distance_k / self.k1_w_per_m2_k
        end_c = start_c - distance_k * (1.0 + bend) * decayed / (1.0 + bend * decayed)
        bend_factor = math.log1p(bend * decayed) / (bend * decayed) if bend * decayed != 0.0 else 1.0
        return self.settles_at_c + distance_k * mean_factor * bend_factor, end_c

    def seconds_until(self, *, start_c: float, target_c: float) -> float:
        """Return the time after which the collector reaches a temperature strictly between its start and where it settles.

        Args:
            start_c: The collector's temperature now, in °C.
            target_c: The temperature to reach, in °C.

        Returns:
            The time, in s.
        """
        start_k, target_k = start_c - self.settles_at_c, target_c - self.settles_at_c
        k1, k2 = self.k1_w_per_m2_k, self.k2_w_per_m2_k2
        return self.cap_j_per_m2_k / k1 * math.log(start_k * (k1 + k2 * target_k) / (target_k * (k1 + k2 * start_k)))


@dataclass(frozen=True)
class SolarCollectorThermalNode(Subcomponent):
    """Lumped thermal-capacitance node of a flat-plate solar collector, integrated analytically over a step.

    The collector has one temperature ``T``, the one its water leaves at, and the effective thermal capacity ``C'`` per
    m² of collector (EN ISO 9806), so ``C = C' * A`` in total:

    * While standing, the whole collector is at ``T``:
      ``C' dT/dt = eta_0 G - a_1 (T - T_a) - a_2 (T - T_a)^2``. It approaches the stagnation temperature.
    * While flowing, water enters at ``T_in`` and leaves at ``T``, and the collector loses heat at the mean of the two,
      ``T_m = (T_in + T) / 2``:
      ``C' dT/dt = eta_0 G - a_1 (T_m - T_a) - a_2 (T_m - T_a)^2 - (m / A) c_p (T - T_in)``.

    Both have constant coefficients within a step and one closed solution (:class:`CollectorTemperatureCourse`). The
    pump moves water only while the collector is warmer than the inlet: from a colder start it waits until the sun has
    warmed the collector to ``T_in``, and it stops when a cooling collector reaches ``T_in``. So the collector never
    cools the storage.
    """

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

    def _standing_course(
        self, *, ambient_temperature_in_celsius: float, irradiance_in_watt_per_m2: float
    ) -> CollectorTemperatureCourse:
        """Return the course of a collector without flow: it approaches its stagnation temperature."""
        stagnation_c = self.curve.stagnation_temperature_in_celsius(
            ambient_temperature_in_celsius=ambient_temperature_in_celsius,
            irradiance_in_watt_per_m2=irradiance_in_watt_per_m2,
        )
        a_1 = self.curve.a_1_in_watt_per_m2_per_kelvin
        a_2 = self.curve.a_2_in_watt_per_m2_per_kelvin_squared
        return CollectorTemperatureCourse(
            stagnation_c,
            a_1 + 2.0 * a_2 * (stagnation_c - ambient_temperature_in_celsius),
            a_2,
            self.heat_capacity_per_area_in_joule_per_m2_kelvin,
        )

    def _flowing_course(
        self,
        *,
        inlet_temperature_in_celsius: float,
        ambient_temperature_in_celsius: float,
        irradiance_in_watt_per_m2: float,
        mass_flow_kg_per_s: float,
    ) -> CollectorTemperatureCourse:
        """Return the course of a collector with a constant flow: it approaches its steady outlet at that flow.

        With ``L`` the lift from inlet to outlet the balance is ``C' dL/dt = q - k L - (a_2 / 4) L^2``, ``q`` the heat
        per m² at a mean temperature equal to the inlet, below 0 for a tank too hot for the sun.
        """
        a_1 = self.curve.a_1_in_watt_per_m2_per_kelvin
        a_2 = self.curve.a_2_in_watt_per_m2_per_kelvin_squared
        inlet_above_air_k = inlet_temperature_in_celsius - ambient_temperature_in_celsius
        heat_at_inlet_w_per_m2 = (
            self.curve.eta_0 * max(irradiance_in_watt_per_m2, 0.0) - (a_1 + a_2 * inlet_above_air_k) * inlet_above_air_k
        )
        linear_w_per_m2_k = (
            mass_flow_kg_per_s / self.area_m2 * hydronics.Water.SPECIFIC_HEAT_J_PER_KG_K + 0.5 * a_1 + a_2 * inlet_above_air_k
        )
        root_w_per_m2_k = math.sqrt(linear_w_per_m2_k * linear_w_per_m2_k + a_2 * heat_at_inlet_w_per_m2)
        return CollectorTemperatureCourse(
            # the steady lift in the form that stays exact for a_2 = 0
            inlet_temperature_in_celsius + 2.0 * heat_at_inlet_w_per_m2 / (linear_w_per_m2_k + root_w_per_m2_k),
            root_w_per_m2_k,
            0.25 * a_2,
            self.heat_capacity_per_area_in_joule_per_m2_kelvin,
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

        The step has up to three parts: a wait at the start while the collector is colder than the inlet, the flow, and
        a rest at the end in which the collector stands. The pump's command covers the first ``requested_ratio`` of the
        step; the wait counts towards it. For example, the preset collector of 4 m² that starts a 900 s step at 20 °C
        with a 45 °C inlet, 20 °C air and 800 W/m² warms for 302 s, and then a flow of 0.0111 kg/s runs for 598 s.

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
        standing = self._standing_course(
            ambient_temperature_in_celsius=ambient_temperature_in_celsius,
            irradiance_in_watt_per_m2=irradiance_in_watt_per_m2,
        )
        waiting_fraction = flowing_fraction = 0.0
        supply_c, end_c = inlet_temperature_in_celsius, t0_c
        if requested_ratio > 0.0 and full_mass_flow_kg_per_s > 0.0:
            flowing = self._flowing_course(
                inlet_temperature_in_celsius=inlet_temperature_in_celsius,
                ambient_temperature_in_celsius=ambient_temperature_in_celsius,
                irradiance_in_watt_per_m2=irradiance_in_watt_per_m2,
                mass_flow_kg_per_s=full_mass_flow_kg_per_s,
            )
            sun_heats_the_water = min(standing.settles_at_c, flowing.settles_at_c) > inlet_temperature_in_celsius
            if t0_c > inlet_temperature_in_celsius:
                flowing_fraction = requested_ratio
                if flowing.settles_at_c < inlet_temperature_in_celsius:
                    cooled_after_s = flowing.seconds_until(start_c=t0_c, target_c=inlet_temperature_in_celsius)
                    flowing_fraction = min(requested_ratio, cooled_after_s / dt_s)
            elif sun_heats_the_water:
                warm_after_s = standing.seconds_until(start_c=t0_c, target_c=inlet_temperature_in_celsius)
                if warm_after_s < requested_ratio * dt_s:
                    waiting_fraction = warm_after_s / dt_s
                    flowing_fraction = requested_ratio - waiting_fraction
            if flowing_fraction > 0.0:
                supply_c, end_c = flowing.mean_and_end_in_celsius(
                    start_c=max(t0_c, inlet_temperature_in_celsius), duration_s=flowing_fraction * dt_s
                )
        resting_fraction = 1.0 - waiting_fraction - flowing_fraction
        if resting_fraction > 0.0:
            _, end_c = standing.mean_and_end_in_celsius(start_c=end_c, duration_s=resting_fraction * dt_s)
        return CollectorThermalStep(
            t_mean_flowing_c=supply_c,
            t_end_c=end_c,
            effective_mass_flow_kg_per_s=flowing_fraction * full_mass_flow_kg_per_s,
            active_flow_fraction=flowing_fraction,
            stored_change_j=self.heat_capacity_in_joule_per_kelvin * (end_c - t0_c),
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
    45 °C inlet in 20 °C air with a 20 K target lift and 10 to 40 kg/(m² h) run 0.0236 kg/s to 65 °C (1975 W) at
    800 W/m², and the smallest flow, 0.0111 kg/s, with a 4.9 K lift (227 W) at 200 W/m².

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
