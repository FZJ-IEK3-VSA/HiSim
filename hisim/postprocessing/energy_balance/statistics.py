"""Flow-weighted statistics of the fluid loops of a finished run.

One fluid loop has three result columns: its mass flow in kg/s and its supply and return temperatures in °C, one row
per simulation step. The balance report states how many steps the loop carried water, the flow-weighted mean of both
temperatures, the 99th percentile of the supply, the plain time average of the supply and the hours above the
emitter's design supply. Every statistic is a pure function of those arrays, so a few steps pin it without a run.
The functions return unrounded floats; the report writes them as it writes its other numbers.
"""

from __future__ import annotations

from typing import ClassVar, Optional

import numpy as np


class LoopStatistics:
    """Computes the statistics of one fluid loop from its mass-flow and temperature columns.

    A step counts as flowing when its mass flow is greater than :attr:`FLOW_THRESHOLD_IN_KG_PER_SECOND`. A stopped
    pump's numerical noise below that threshold must not dilute a mean; a loop with no flowing step has no water
    temperature, so every temperature statistic is None. The supply quantile is the inverse of the mass-flow-weighted
    empirical distribution: the sorted supply values with their cumulative weight fractions, interpolated at 0.99.
    """

    #: A step's mass flow above which the loop carries water, in kg/s: the noise floor of a stopped pump.
    FLOW_THRESHOLD_IN_KG_PER_SECOND: ClassVar[float] = 1e-9
    #: The quantile of the flow-weighted supply the report calls the loop's maximum: the fraction of the loop's water
    #: at or below it, between 0 and 1. A single hot step of a long run must not set the label alone.
    SUPPLY_QUANTILE: ClassVar[float] = 0.99
    #: The length of one hour, in s.
    SECONDS_PER_HOUR: ClassVar[float] = 3600.0

    @staticmethod
    def flowing_steps(mass_flow_in_kg_per_second: np.ndarray) -> np.ndarray:
        """Return the boolean mask of the steps whose mass flow exceeds the flow threshold, dimensionless.

        A step at exactly 1e-9 kg/s counts as stopped: only a strictly larger flow carries water. Every temperature
        statistic uses this one mask, so its steps and its means agree.

        Args:
            mass_flow_in_kg_per_second: The loop's mass flow per step, in kg/s.

        Returns:
            One boolean per step; True for a step with flow.
        """
        return np.asarray(mass_flow_in_kg_per_second, dtype=float) > LoopStatistics.FLOW_THRESHOLD_IN_KG_PER_SECOND

    @staticmethod
    def steps_with_flow(mass_flow_in_kg_per_second: np.ndarray) -> int:
        """Return the number of steps whose mass flow exceeds the flow threshold, dimensionless.

        For example, flows of 0, 1e-9, 0.1 and 0 kg/s give one step with flow.

        Args:
            mass_flow_in_kg_per_second: The loop's mass flow per step, in kg/s.

        Returns:
            The number of flowing steps.
        """
        return int(np.count_nonzero(LoopStatistics.flowing_steps(mass_flow_in_kg_per_second)))

    @staticmethod
    def hours_with_flow(mass_flow_in_kg_per_second: np.ndarray, seconds_per_timestep: float) -> float:
        """Return the hours of the steps whose mass flow exceeds the flow threshold, in h.

        Each step lasts ``seconds_per_timestep``; three flowing steps of 900 s give 0.75 h. A loop that never flows
        gives 0 h.

        Args:
            mass_flow_in_kg_per_second: The loop's mass flow per step, in kg/s.
            seconds_per_timestep: The length of one step, in s.

        Returns:
            The hours with flow, in h.
        """
        return LoopStatistics.steps_with_flow(mass_flow_in_kg_per_second) * seconds_per_timestep / LoopStatistics.SECONDS_PER_HOUR

    @staticmethod
    def flow_weighted_mean_in_celsius(*, temperature_in_celsius: np.ndarray, mass_flow_in_kg_per_second: np.ndarray) -> Optional[float]:
        """Return the mass-flow-weighted mean of a temperature column over the flowing steps, in °C.

        The mean is the sum of mass flow times temperature divided by the sum of mass flow, both over the steps with
        flow; idle steps do not enter it. It is None when no step flows, since the loop then has no water temperature.

        Args:
            temperature_in_celsius: The supply or return temperature per step, in °C.
            mass_flow_in_kg_per_second: The loop's mass flow per step, in kg/s.

        Returns:
            The weighted mean in °C, or None without a flowing step.
        """
        flowing = LoopStatistics.flowing_steps(mass_flow_in_kg_per_second)
        if not flowing.any():
            return None
        weights = np.asarray(mass_flow_in_kg_per_second, dtype=float)[flowing]
        temperatures = np.asarray(temperature_in_celsius, dtype=float)[flowing]
        return float(np.dot(temperatures, weights) / weights.sum())

    @staticmethod
    def supply_mean_flow_weighted_in_celsius(*, supply_temperature_in_celsius: np.ndarray, mass_flow_in_kg_per_second: np.ndarray) -> Optional[float]:
        """Return the mass-flow-weighted mean of a loop's supply temperature, in °C.

        Steps that move more water count more, so this is the temperature the loop's heat actually ran at. The plain
        mean of the same column is :meth:`supply_mean_time_average_in_celsius`.

        Args:
            supply_temperature_in_celsius: The supply temperature per step, in °C.
            mass_flow_in_kg_per_second: The loop's mass flow per step, in kg/s.

        Returns:
            The weighted mean in °C, or None without a flowing step.
        """
        return LoopStatistics.flow_weighted_mean_in_celsius(
            temperature_in_celsius=supply_temperature_in_celsius, mass_flow_in_kg_per_second=mass_flow_in_kg_per_second
        )

    @staticmethod
    def return_mean_flow_weighted_in_celsius(*, return_temperature_in_celsius: np.ndarray, mass_flow_in_kg_per_second: np.ndarray) -> Optional[float]:
        """Return the mass-flow-weighted mean of a loop's return temperature, in °C.

        The same mass flows weight the supply and the return, so the two means describe the same water. Idle steps
        are left out of both.

        Args:
            return_temperature_in_celsius: The return temperature per step, in °C.
            mass_flow_in_kg_per_second: The loop's mass flow per step, in kg/s.

        Returns:
            The weighted mean in °C, or None without a flowing step.
        """
        return LoopStatistics.flow_weighted_mean_in_celsius(
            temperature_in_celsius=return_temperature_in_celsius, mass_flow_in_kg_per_second=mass_flow_in_kg_per_second
        )

    @staticmethod
    def supply_p99_flow_weighted_in_celsius(*, supply_temperature_in_celsius: np.ndarray, mass_flow_in_kg_per_second: np.ndarray) -> Optional[float]:
        """Return the 99th percentile of a loop's supply temperature weighted by mass flow, in °C.

        The supply values are sorted, each carrying its step's mass flow as weight; the result is the temperature where
        the cumulative weight divided by the total weight reaches 0.99, linearly interpolated between the two
        neighbouring sorted values. With equal weights this is the inverse of the empirical distribution whose steps
        end at (k+1)/n: five values 10, 20, 30, 40, 50 °C give 49.5 °C. None without a flowing step.

        Args:
            supply_temperature_in_celsius: The supply temperature per step, in °C.
            mass_flow_in_kg_per_second: The loop's mass flow per step, in kg/s.

        Returns:
            The weighted 99th percentile in °C, or None without a flowing step.
        """
        flowing = LoopStatistics.flowing_steps(mass_flow_in_kg_per_second)
        if not flowing.any():
            return None
        supplies = np.asarray(supply_temperature_in_celsius, dtype=float)[flowing]
        weights = np.asarray(mass_flow_in_kg_per_second, dtype=float)[flowing]
        order = np.argsort(supplies)
        cumulative_weight_fraction = np.cumsum(weights[order]) / weights.sum()
        return float(np.interp(LoopStatistics.SUPPLY_QUANTILE, cumulative_weight_fraction, supplies[order]))

    @staticmethod
    def supply_mean_time_average_in_celsius(*, supply_temperature_in_celsius: np.ndarray, mass_flow_in_kg_per_second: np.ndarray) -> Optional[float]:
        """Return the plain mean of a loop's supply column over all steps, in °C.

        Idle steps keep their published supply temperature here, so the number differs from the flow-weighted mean;
        the report states both so a reader can compare its KPI with the loop's water temperature. The result is None
        when no step flows, as every temperature field of an unused loop is.

        Args:
            supply_temperature_in_celsius: The supply temperature per step, in °C.
            mass_flow_in_kg_per_second: The loop's mass flow per step, in kg/s, used to recognise an unused loop.

        Returns:
            The mean in °C over all steps, or None without a flowing step.
        """
        if not LoopStatistics.flowing_steps(mass_flow_in_kg_per_second).any():
            return None
        return float(np.mean(np.asarray(supply_temperature_in_celsius, dtype=float)))

    @staticmethod
    def hours_above_design_supply(
        *,
        supply_temperature_in_celsius: np.ndarray,
        mass_flow_in_kg_per_second: np.ndarray,
        design_supply_limit_in_celsius: float,
        seconds_per_timestep: float,
    ) -> float:
        """Return the hours of flowing steps whose supply exceeds the design supply limit, in h.

        A step exactly at the limit is not above it, and a hot step in which the pump is stopped is idle. The limit is
        the emitter's maximal supply temperature at design conditions, in °C.

        Args:
            supply_temperature_in_celsius: The supply temperature per step, in °C.
            mass_flow_in_kg_per_second: The loop's mass flow per step, in kg/s.
            design_supply_limit_in_celsius: The design supply limit, in °C.
            seconds_per_timestep: The length of one step, in s.

        Returns:
            The hours above the limit, in h.
        """
        supplies = np.asarray(supply_temperature_in_celsius, dtype=float)
        mass_flow = np.asarray(mass_flow_in_kg_per_second, dtype=float)
        flowing_above = np.where(supplies > design_supply_limit_in_celsius, mass_flow, 0.0)
        return LoopStatistics.hours_with_flow(flowing_above, seconds_per_timestep)
