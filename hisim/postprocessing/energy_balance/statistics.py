"""Flow-weighted statistics of the fluid loops of a finished run.

One fluid loop has three result columns: its mass flow in kg/s and its supply and return temperatures in °C, one row
per simulation step. The balance report states how many steps the loop carried water, the flow-weighted mean of both
temperatures, the 99th percentile of the supply, the plain time average of the supply and the hours above the
emitter's design supply. Every statistic is a pure function of those arrays, so a few steps pin it without a run.
The functions return unrounded floats; the report writes them as it writes its other numbers.
"""

from __future__ import annotations

from typing import Any, ClassVar, Dict, Optional, Tuple

import numpy as np
import pandas as pd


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
    #: The quantile of the flow-weighted cooling supply: the fraction at or below it (1st percentile).
    COOLING_SUPPLY_QUANTILE: ClassVar[float] = 0.01
    #: Minimum temperature drop (return - supply) in K above which a flowing step counts as cooling rather than noise.
    COOLING_DELTA_THRESHOLD_IN_KELVIN: ClassVar[float] = 1e-6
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

    @staticmethod
    def heating_mass_flow(
        *,
        mass_flow_in_kg_per_second: np.ndarray,
        supply_temperature_in_celsius: np.ndarray,
        return_temperature_in_celsius: np.ndarray,
    ) -> np.ndarray:
        """Return mass flow on non-cooling flowing steps (supply >= return - noise) and 0 elsewhere, in kg/s."""
        flow = np.asarray(mass_flow_in_kg_per_second, dtype=float)
        supply = np.asarray(supply_temperature_in_celsius, dtype=float)
        returned = np.asarray(return_temperature_in_celsius, dtype=float)
        is_heating = LoopStatistics.flowing_steps(flow) & (supply >= returned - LoopStatistics.COOLING_DELTA_THRESHOLD_IN_KELVIN)
        return np.where(is_heating, flow, 0.0)

    @staticmethod
    def cooling_mass_flow(
        *,
        mass_flow_in_kg_per_second: np.ndarray,
        supply_temperature_in_celsius: np.ndarray,
        return_temperature_in_celsius: np.ndarray,
    ) -> np.ndarray:
        """Return mass flow on strictly cooling flowing steps (supply < return - noise) and 0 elsewhere, in kg/s."""
        flow = np.asarray(mass_flow_in_kg_per_second, dtype=float)
        supply = np.asarray(supply_temperature_in_celsius, dtype=float)
        returned = np.asarray(return_temperature_in_celsius, dtype=float)
        is_cooling = LoopStatistics.flowing_steps(flow) & (supply < returned - LoopStatistics.COOLING_DELTA_THRESHOLD_IN_KELVIN)
        return np.where(is_cooling, flow, 0.0)

    @staticmethod
    def supply_p01_flow_weighted_in_celsius(
        *, supply_temperature_in_celsius: np.ndarray, mass_flow_in_kg_per_second: np.ndarray
    ) -> Optional[float]:
        """Return the 1st percentile of a cooling loop's supply temperature weighted by mass flow, in °C."""
        flowing = LoopStatistics.flowing_steps(mass_flow_in_kg_per_second)
        if not flowing.any():
            return None
        supplies = np.asarray(supply_temperature_in_celsius, dtype=float)[flowing]
        weights = np.asarray(mass_flow_in_kg_per_second, dtype=float)[flowing]
        order = np.argsort(supplies)
        cumulative_weight_fraction = np.cumsum(weights[order]) / weights.sum()
        return float(np.interp(LoopStatistics.COOLING_SUPPLY_QUANTILE, cumulative_weight_fraction, supplies[order]))

    @staticmethod
    def cooling_summary(
        *,
        mass_flow_in_kg_per_second: np.ndarray,
        supply_temperature_in_celsius: np.ndarray,
        return_temperature_in_celsius: np.ndarray,
        seconds_per_timestep: float,
    ) -> Optional[Dict[str, Any]]:
        """Return cooling-step loop statistics when the loop carries cooling steps, else None."""
        cooling_flow = LoopStatistics.cooling_mass_flow(
            mass_flow_in_kg_per_second=mass_flow_in_kg_per_second,
            supply_temperature_in_celsius=supply_temperature_in_celsius,
            return_temperature_in_celsius=return_temperature_in_celsius,
        )
        if not LoopStatistics.flowing_steps(cooling_flow).any():
            return None
        return {
            "steps_with_flow": LoopStatistics.steps_with_flow(cooling_flow),
            "hours_with_flow": LoopStatistics.hours_with_flow(cooling_flow, seconds_per_timestep),
            "supply_mean_flow_weighted_in_celsius": LoopStatistics.supply_mean_flow_weighted_in_celsius(
                supply_temperature_in_celsius=supply_temperature_in_celsius, mass_flow_in_kg_per_second=cooling_flow
            ),
            "return_mean_flow_weighted_in_celsius": LoopStatistics.return_mean_flow_weighted_in_celsius(
                return_temperature_in_celsius=return_temperature_in_celsius, mass_flow_in_kg_per_second=cooling_flow
            ),
            "supply_p01_flow_weighted_in_celsius": LoopStatistics.supply_p01_flow_weighted_in_celsius(
                supply_temperature_in_celsius=supply_temperature_in_celsius, mass_flow_in_kg_per_second=cooling_flow
            ),
        }


class StorageTemperatureThresholds:
    """Temperature thresholds counted for tagged storage temperature outputs (§5.2)."""

    #: Warm-water tap temperature below which a DHW cylinder cannot meet full tap temperature, °C.
    BELOW_IN_CELSIUS: ClassVar[float] = 40.0
    #: Hygiene threshold (DVGW W 551), °C.
    AT_OR_ABOVE_IN_CELSIUS: ClassVar[float] = 60.0


class StateStatistics:
    """Pure static functions deriving device, storage and site statistics from tagged result columns (§5.2)."""

    #: Thermal power above which a heat generator counts as running, in W.
    ACTIVE_THERMAL_POWER_THRESHOLD_IN_WATT: ClassVar[float] = 1.0
    #: Seconds per hour, in s/h.
    SECONDS_PER_HOUR: ClassVar[float] = 3600.0
    #: Watts per kilowatt, in W/kW.
    WATTS_PER_KILOWATT: ClassVar[float] = 1000.0

    @staticmethod
    def coldest_day(
        outdoor_temperature_in_celsius: np.ndarray, index: Optional[pd.Index]
    ) -> Tuple[Optional[str], Optional[float]]:
        """Return ``(YYYY-MM-DD, mean_celsius)`` of the calendar day with the lowest daily mean outdoor temperature."""
        values = np.asarray(outdoor_temperature_in_celsius, dtype=float)
        if values.size == 0 or not isinstance(index, pd.DatetimeIndex) or len(index) != values.size:
            return None, None
        series = pd.Series(values, index=index)
        daily_means = series.groupby(index.normalize()).mean()
        coldest_ts = daily_means.idxmin()
        return str(pd.Timestamp(coldest_ts).strftime("%Y-%m-%d")), float(daily_means.loc[coldest_ts])

    @staticmethod
    def thermal_output_power(
        power_in_watt: np.ndarray,
        *,
        rated_in_watt: float,
        seconds_per_timestep: float,
        index: Optional[pd.Index] = None,
        coldest_day: Optional[str] = None,
        coldest_day_mean_outdoor_in_celsius: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Return runtime, full-load hours, peak power and optional coldest-day peak for a thermal power output."""
        values = np.asarray(power_in_watt, dtype=float)
        hours_per_step = seconds_per_timestep / StateStatistics.SECONDS_PER_HOUR
        active = values > StateStatistics.ACTIVE_THERMAL_POWER_THRESHOLD_IN_WATT
        positive = np.maximum(values, 0.0)
        entry: Dict[str, Any] = {
            "role": "thermal_output_power",
            "rated_in_watt": float(rated_in_watt),
            "runtime_hours": float(np.count_nonzero(active)) * hours_per_step,
            "full_load_hours": float(np.sum(positive)) * hours_per_step / float(rated_in_watt),
            "peak_in_watt": float(np.max(positive)) if positive.size > 0 else 0.0,
        }
        if coldest_day is not None and isinstance(index, pd.DatetimeIndex) and len(index) == values.size:
            day_mask = index.strftime("%Y-%m-%d") == coldest_day
            if np.any(day_mask):
                entry["peak_on_coldest_day_in_watt"] = float(np.max(positive[day_mask]))
                entry["coldest_day"] = coldest_day
                entry["coldest_day_mean_outdoor_in_celsius"] = coldest_day_mean_outdoor_in_celsius
        return entry

    @staticmethod
    def electric_output_power(
        power_in_watt: np.ndarray,
        *,
        rated_in_watt: float,
        seconds_per_timestep: float,
        module_area_in_square_metre: Optional[float] = None,
        solar_consumption_in_kilowatt_hour: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Return energy, specific yield, peak power and optional irradiation/performance ratio for AC output."""
        values = np.asarray(power_in_watt, dtype=float)
        hours_per_step = seconds_per_timestep / StateStatistics.SECONDS_PER_HOUR
        energy_kwh = float(np.sum(values)) * hours_per_step / StateStatistics.WATTS_PER_KILOWATT
        rated_kw = float(rated_in_watt) / StateStatistics.WATTS_PER_KILOWATT
        specific_yield = energy_kwh / rated_kw
        entry: Dict[str, Any] = {
            "role": "electric_output_power",
            "rated_in_watt": float(rated_in_watt),
            "energy_in_kilowatt_hour": energy_kwh,
            "specific_yield_in_kilowatt_hour_per_kilowatt": specific_yield,
            "peak_in_watt": float(np.max(values)) if values.size > 0 else 0.0,
        }
        if module_area_in_square_metre is not None:
            entry["module_area_in_square_metre"] = float(module_area_in_square_metre)
            if solar_consumption_in_kilowatt_hour is not None:
                irradiation = float(solar_consumption_in_kilowatt_hour) / float(module_area_in_square_metre)
                entry["irradiation_on_modules_in_kilowatt_hour_per_square_metre"] = irradiation
                entry["performance_ratio"] = specific_yield / irradiation if irradiation > 0.0 else None
        return entry

    @staticmethod
    def start_counter(counter: np.ndarray) -> Dict[str, Any]:
        """Return the net number of starts over the run from a cumulative counter."""
        values = np.asarray(counter, dtype=float)
        starts = float(values[-1] - values[0]) if values.size > 0 else 0.0
        return {"role": "start_counter", "starts": starts}

    @staticmethod
    def storage_temperature(temperature_in_celsius: np.ndarray, *, seconds_per_timestep: float) -> Dict[str, Any]:
        """Return min, max, hours below 40 °C and hours at or above 60 °C for a storage temperature series."""
        values = np.asarray(temperature_in_celsius, dtype=float)
        hours_per_step = seconds_per_timestep / StateStatistics.SECONDS_PER_HOUR
        return {
            "role": "storage_temperature",
            "min_in_celsius": float(np.min(values)) if values.size > 0 else None,
            "max_in_celsius": float(np.max(values)) if values.size > 0 else None,
            "hours_below_40_celsius": float(np.count_nonzero(values < StorageTemperatureThresholds.BELOW_IN_CELSIUS))
            * hours_per_step,
            "hours_at_or_above_60_celsius": float(
                np.count_nonzero(values >= StorageTemperatureThresholds.AT_OR_ABOVE_IN_CELSIUS)
            )
            * hours_per_step,
        }

    @staticmethod
    def state_of_charge(soc: np.ndarray, *, capacity_in_kilowatt_hour: float) -> Dict[str, Any]:
        """Return mean state of charge and equivalent full cycles (sum of positive SOC increments)."""
        values = np.asarray(soc, dtype=float)
        cycles = float(np.sum(np.maximum(np.diff(values), 0.0))) if values.size > 1 else 0.0
        return {
            "role": "state_of_charge",
            "capacity_in_kilowatt_hour": float(capacity_in_kilowatt_hour),
            "mean_state_of_charge": float(np.mean(values)) if values.size > 0 else None,
            "equivalent_full_cycles": cycles,
        }

    @staticmethod
    def indoor_air_temperature(temperature_in_celsius: np.ndarray) -> Dict[str, Any]:
        """Return minimum and maximum indoor air temperature over the run, in °C."""
        values = np.asarray(temperature_in_celsius, dtype=float)
        return {
            "role": "indoor_air_temperature",
            "min_in_celsius": float(np.min(values)) if values.size > 0 else None,
            "max_in_celsius": float(np.max(values)) if values.size > 0 else None,
        }

    @staticmethod
    def outdoor_air_temperature(temperature_in_celsius: np.ndarray, *, index: Optional[pd.Index] = None) -> Dict[str, Any]:
        """Return the coldest calendar day and its daily mean outdoor air temperature."""
        day, mean_c = StateStatistics.coldest_day(temperature_in_celsius, index)
        return {
            "role": "outdoor_air_temperature",
            "coldest_day": day,
            "coldest_day_mean_in_celsius": mean_c,
        }

    @staticmethod
    def occupants(residents: np.ndarray) -> Dict[str, Any]:
        """Return the time-mean number of residents."""
        values = np.asarray(residents, dtype=float)
        return {
            "role": "occupants",
            "mean_occupants": float(np.mean(values)) if values.size > 0 else None,
        }
