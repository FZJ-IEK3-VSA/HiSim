"""Statistics of the fluid loops and of the tagged outputs of a finished run.

One fluid loop has three result columns: its mass flow in kg/s and its supply and return temperatures in °C, one row
per simulation step. The balance report states how many steps the loop carried heating water, the flow-weighted mean
of both temperatures and the 99th percentile of the supply over those steps, the plain time average of the supply, the
hours above the emitter's design supply and, for a loop that also cools, the numbers of its cooling steps
(:class:`LoopStatistics`). An output a component tagged with a role, such as a generator's thermal power or a
battery's state of charge, gives the statistics of that role (:class:`StateStatistics`). Every statistic is a pure
function of those arrays, so a few steps pin it without a run. The functions return unrounded floats; the report
writes them as it writes its other numbers.
"""

from __future__ import annotations

from typing import Any, ClassVar, Dict, Optional, Tuple, TypedDict

import numpy as np
import pandas as pd

from hisim import loadtypes as lt


class CoolingStatisticsEntry(TypedDict):
    """The statistics of the steps in which one fluid loop cools, as ``balance_report.json`` writes them under ``cooling``."""

    steps_with_flow: int
    hours_with_flow: float
    supply_mean_flow_weighted_in_celsius: float
    return_mean_flow_weighted_in_celsius: float
    supply_p01_flow_weighted_in_celsius: float


class LoopStatistics:
    """Computes the statistics of one fluid loop from its mass-flow and temperature columns.

    A step counts as flowing when its mass flow is greater than :attr:`FLOW_THRESHOLD_IN_KG_PER_SECOND`. A stopped
    pump's numerical noise below that threshold must not dilute a mean; a loop with no flowing step has no water
    temperature, so every temperature statistic is None. A caller that wants a flow-weighted statistic of some of the steps
    only, the heating or the cooling ones, passes a mass flow of 0 in the others. A supply quantile is the inverse of the mass-flow-weighted
    empirical distribution: the sorted supply values with their cumulative weight fractions, interpolated at the quantile.
    """

    #: A step's mass flow above which the loop carries water, in kg/s: the noise floor of a stopped pump.
    FLOW_THRESHOLD_IN_KG_PER_SECOND: ClassVar[float] = 1e-9
    #: The quantile of the flow-weighted supply the report calls the loop's maximum: the fraction of the loop's water
    #: at or below it, between 0 and 1. A single hot step of a long run must not set the label alone.
    SUPPLY_QUANTILE: ClassVar[float] = 0.99
    #: The quantile of the flow-weighted supply of the cooling steps that stands for the loop's coldest water, between 0 and 1.
    COOLING_SUPPLY_QUANTILE: ClassVar[float] = 0.01
    #: The length of one hour, in s.
    SECONDS_PER_HOUR: ClassVar[float] = 3600.0

    @staticmethod
    def flowing_steps(mass_flow_in_kg_per_second: np.ndarray) -> np.ndarray:
        """Return the boolean mask of the steps whose mass flow exceeds the flow threshold, dimensionless.

        A step at exactly 1e-9 kg/s counts as stopped: only a strictly larger flow carries water. Every flow-weighted
        statistic applies this mask to the mass flow it is given, so its steps and its means agree.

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

        For example, five steps of 10, 20, 30, 40 and 50 °C with equal flows give 49.5 °C.

        Args:
            supply_temperature_in_celsius: The supply temperature per step, in °C.
            mass_flow_in_kg_per_second: The loop's mass flow per step, in kg/s.

        Returns:
            The weighted 99th percentile in °C, or None without a flowing step.
        """
        return LoopStatistics.supply_quantile_flow_weighted_in_celsius(
            supply_temperature_in_celsius=supply_temperature_in_celsius,
            mass_flow_in_kg_per_second=mass_flow_in_kg_per_second,
            quantile=LoopStatistics.SUPPLY_QUANTILE,
        )

    @staticmethod
    def supply_quantile_flow_weighted_in_celsius(
        *, supply_temperature_in_celsius: np.ndarray, mass_flow_in_kg_per_second: np.ndarray, quantile: float
    ) -> Optional[float]:
        """Return a quantile of a loop's supply temperature weighted by mass flow, in °C.

        The supply values are sorted, each carrying its step's mass flow as weight; the result is the temperature where
        the cumulative weight divided by the total weight reaches ``quantile``, linearly interpolated between the two
        neighbouring sorted values. With equal weights this is the inverse of the empirical distribution whose steps
        end at (k+1)/n: five values 10, 20, 30, 40, 50 °C give 49.5 °C at 0.99, and 10 °C at every quantile up to 0.2.

        Args:
            supply_temperature_in_celsius: The supply temperature per step, in °C.
            mass_flow_in_kg_per_second: The loop's mass flow per step, in kg/s.
            quantile: The fraction of the distribution to read, between 0 and 1; 0.01 gives nearly the coldest water.

        Returns:
            The weighted quantile in °C, or None without a flowing step.
        """
        flowing = LoopStatistics.flowing_steps(mass_flow_in_kg_per_second)
        if not flowing.any():
            return None
        supplies = np.asarray(supply_temperature_in_celsius, dtype=float)[flowing]
        weights = np.asarray(mass_flow_in_kg_per_second, dtype=float)[flowing]
        order = np.argsort(supplies)
        cumulative_weight_fraction = np.cumsum(weights[order]) / weights.sum()
        return float(np.interp(quantile, cumulative_weight_fraction, supplies[order]))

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
    def cooling_summary(
        *,
        cooling_mass_flow_in_kg_per_second: np.ndarray,
        supply_temperature_in_celsius: np.ndarray,
        return_temperature_in_celsius: np.ndarray,
        seconds_per_timestep: float,
    ) -> Optional[CoolingStatisticsEntry]:
        """Return the statistics of the steps in which a loop cools, or None for a loop that never does.

        For example, a loop that cools for two steps of 900 s with 18 and 16 °C at equal flows gives 0.5 h and a mean
        supply of 17 °C. The 1st percentile of the supply stands for the coldest water, as the 99th does for the hottest
        water of the heating steps.

        Args:
            cooling_mass_flow_in_kg_per_second: The loop's mass flow in its cooling steps and 0 in every other, in kg/s.
            supply_temperature_in_celsius: The supply temperature per step, in °C.
            return_temperature_in_celsius: The return temperature per step, in °C.
            seconds_per_timestep: The length of one step, in s.

        Returns:
            The entry the report writes as ``cooling``, or None without a cooling step.
        """
        supply_mean = LoopStatistics.supply_mean_flow_weighted_in_celsius(
            supply_temperature_in_celsius=supply_temperature_in_celsius, mass_flow_in_kg_per_second=cooling_mass_flow_in_kg_per_second
        )
        return_mean = LoopStatistics.return_mean_flow_weighted_in_celsius(
            return_temperature_in_celsius=return_temperature_in_celsius, mass_flow_in_kg_per_second=cooling_mass_flow_in_kg_per_second
        )
        supply_p01 = LoopStatistics.supply_quantile_flow_weighted_in_celsius(
            supply_temperature_in_celsius=supply_temperature_in_celsius,
            mass_flow_in_kg_per_second=cooling_mass_flow_in_kg_per_second,
            quantile=LoopStatistics.COOLING_SUPPLY_QUANTILE,
        )
        if supply_mean is None or return_mean is None or supply_p01 is None:
            return None
        return {
            "steps_with_flow": LoopStatistics.steps_with_flow(cooling_mass_flow_in_kg_per_second),
            "hours_with_flow": LoopStatistics.hours_with_flow(cooling_mass_flow_in_kg_per_second, seconds_per_timestep),
            "supply_mean_flow_weighted_in_celsius": supply_mean,
            "return_mean_flow_weighted_in_celsius": return_mean,
            "supply_p01_flow_weighted_in_celsius": supply_p01,
        }


class StorageTemperatureThresholds:
    """The two temperatures whose hours the report counts for every tagged storage, space-heating buffers included."""

    #: The temperature below which a hot-water tank no longer serves a warm tap, in °C; an estimate.
    BELOW_IN_CELSIUS: ClassVar[float] = 40.0
    #: The temperature DVGW W 551 asks a large hot-water tank to hold against legionella, in °C.
    AT_OR_ABOVE_IN_CELSIUS: ClassVar[float] = 60.0


class StateStatistics:
    """Computes the statistics of the outputs the components tagged with a :class:`~hisim.contracts.energy_ports.StatisticTag`.

    One function per :class:`~hisim.loadtypes.StatisticRole`, each on one result column with one value per step. The
    tag has checked the ratings, the capacity and the module area before, so the functions take them as finite and
    above 0.
    """

    #: The thermal power above which a heat generator counts as running, in W: a choice, far below the smallest power of
    #: any generator, that keeps numerical noise out of the runtime.
    ACTIVE_THERMAL_POWER_THRESHOLD_IN_WATT: ClassVar[float] = 1.0
    #: Watts per kilowatt, in W/kW.
    WATTS_PER_KILOWATT: ClassVar[float] = 1000.0

    @staticmethod
    def coldest_day(
        outdoor_temperature_in_celsius: np.ndarray, index: Optional[pd.Index]
    ) -> Tuple[Optional[str], Optional[float]]:
        """Return the calendar day with the lowest daily mean outdoor temperature, and that mean in °C.

        For example ``("2021-01-02", -6.0)``. The first of several equally cold days is returned.

        Args:
            outdoor_temperature_in_celsius: The outdoor temperature per step, in °C.
            index: The time stamps of the steps.

        Returns:
            The day as YYYY-MM-DD and its mean, or two ``None`` without steps or without time stamps.
        """
        values = np.asarray(outdoor_temperature_in_celsius, dtype=float)
        if values.size == 0 or not isinstance(index, pd.DatetimeIndex):
            return None, None
        daily_means = pd.Series(values, index=index).groupby(index.normalize()).mean()
        coldest = daily_means.idxmin()
        return pd.Timestamp(coldest).strftime("%Y-%m-%d"), float(daily_means.loc[coldest])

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
        """Return a heat generator's runtime, full-load hours and peak, and its peak on the coldest day.

        The full-load hours are the heat divided by the rated power: 6 kWh of a 4 kW boiler are 1.5 h. Only heat
        counts; a reversible heat pump's cooling is a negative power and is left out of all three. The runtime counts a step
        whole, also when the generator ran in a part of it only, so long steps can make it longer.

        Args:
            power_in_watt: The generator's thermal power per step, in W; negative while it cools.
            rated_in_watt: The generator's rated thermal power, in W.
            seconds_per_timestep: The length of one step, in s.
            index: The time stamps of the steps, for the peak on the coldest day.
            coldest_day: The coldest day of the run as YYYY-MM-DD; left out, the entry has no peak on it.
            coldest_day_mean_outdoor_in_celsius: The mean outdoor temperature of that day, in °C.

        Returns:
            The entry of the report.
        """
        heat_in_watt = np.maximum(np.asarray(power_in_watt, dtype=float), 0.0)
        hours_per_step = seconds_per_timestep / LoopStatistics.SECONDS_PER_HOUR
        entry: Dict[str, Any] = {
            "role": lt.StatisticRole.THERMAL_OUTPUT_POWER.value,
            "rated_in_watt": float(rated_in_watt),
            "runtime_hours": float(np.count_nonzero(heat_in_watt > StateStatistics.ACTIVE_THERMAL_POWER_THRESHOLD_IN_WATT)) * hours_per_step,
            "full_load_hours": float(np.sum(heat_in_watt)) * hours_per_step / float(rated_in_watt),
            "peak_in_watt": float(np.max(heat_in_watt)) if heat_in_watt.size > 0 else 0.0,
        }
        if coldest_day is not None and isinstance(index, pd.DatetimeIndex):
            is_coldest_day = index.normalize() == pd.Timestamp(coldest_day, tz=index.tz)
            entry["peak_on_coldest_day_in_watt"] = float(np.max(heat_in_watt[is_coldest_day]))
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
        """Return a generator's electricity, its yield per rated kW and its peak, and a PV array's performance ratio.

        The performance ratio is the yield in kWh/kW over the irradiation on the modules in kWh/m²: 0.8 kWh/kW at
        1.0 kWh/m² are 0.8.

        Args:
            power_in_watt: The AC power per step, in W.
            rated_in_watt: The rated power, in W; the peak power of a PV array.
            seconds_per_timestep: The length of one step, in s.
            module_area_in_square_metre: The area of a PV array's modules, in m²; left out for another generator.
            solar_consumption_in_kilowatt_hour: The solar energy on those modules over the run, in kWh.

        Returns:
            The entry of the report. With a module area it states the irradiation and the performance ratio, which are
            ``None`` when the component books no solar energy; the ratio also when no sun shone.
        """
        values = np.asarray(power_in_watt, dtype=float)
        hours_per_step = seconds_per_timestep / LoopStatistics.SECONDS_PER_HOUR
        energy_in_kilowatt_hour = float(np.sum(values)) * hours_per_step / StateStatistics.WATTS_PER_KILOWATT
        specific_yield = energy_in_kilowatt_hour / (float(rated_in_watt) / StateStatistics.WATTS_PER_KILOWATT)
        entry: Dict[str, Any] = {
            "role": lt.StatisticRole.ELECTRIC_OUTPUT_POWER.value,
            "rated_in_watt": float(rated_in_watt),
            "energy_in_kilowatt_hour": energy_in_kilowatt_hour,
            "specific_yield_in_kilowatt_hour_per_kilowatt": specific_yield,
            "peak_in_watt": float(np.max(values)) if values.size > 0 else 0.0,
        }
        if module_area_in_square_metre is not None:
            irradiation = None if solar_consumption_in_kilowatt_hour is None else solar_consumption_in_kilowatt_hour / module_area_in_square_metre
            entry["module_area_in_square_metre"] = float(module_area_in_square_metre)
            entry["irradiation_on_modules_in_kilowatt_hour_per_square_metre"] = irradiation
            entry["performance_ratio"] = specific_yield / irradiation if irradiation else None
        return entry

    @staticmethod
    def start_counter(counter: np.ndarray) -> Dict[str, Any]:
        """Return the starts in the run from a counter that grows by one per start: 2, 3, 7 hold five.

        A start in the first step has no step before it and is not counted.

        Args:
            counter: The published counter per step.

        Returns:
            The entry of the report.
        """
        values = np.asarray(counter, dtype=float)
        starts = float(values[-1] - values[0]) if values.size > 0 else 0.0
        return {"role": lt.StatisticRole.START_COUNTER.value, "starts": starts}

    @staticmethod
    def storage_temperature(temperature_in_celsius: np.ndarray, *, seconds_per_timestep: float) -> Dict[str, Any]:
        """Return a storage's lowest and highest temperature and its hours below 40 °C and at or above 60 °C.

        The two counts judge a hot-water tank. A space-heating buffer has them as well, where they are no fault: a
        buffer at 35 °C is below 40 °C all year.

        Args:
            temperature_in_celsius: The storage's temperature per step, in °C.
            seconds_per_timestep: The length of one step, in s.

        Returns:
            The entry of the report.
        """
        values = np.asarray(temperature_in_celsius, dtype=float)
        hours_per_step = seconds_per_timestep / LoopStatistics.SECONDS_PER_HOUR
        steps_below = np.count_nonzero(values < StorageTemperatureThresholds.BELOW_IN_CELSIUS)
        steps_at_or_above = np.count_nonzero(values >= StorageTemperatureThresholds.AT_OR_ABOVE_IN_CELSIUS)
        return {
            "role": lt.StatisticRole.STORAGE_TEMPERATURE.value,
            "min_in_celsius": float(np.min(values)) if values.size > 0 else None,
            "max_in_celsius": float(np.max(values)) if values.size > 0 else None,
            "hours_below_40_celsius": float(steps_below) * hours_per_step,
            "hours_at_or_above_60_celsius": float(steps_at_or_above) * hours_per_step,
        }

    @staticmethod
    def state_of_charge(soc: np.ndarray, *, capacity_in_kilowatt_hour: float) -> Dict[str, Any]:
        """Return a battery's mean state of charge and its equivalent full cycles, the sum of all rises of its charge.

        For example, 0.2, 0.6, 0.3, 0.8 rise by 0.4 and 0.5, so 0.9 cycles. The rise within the first step is not
        seen, since the column holds the charge at the end of each step.

        Args:
            soc: The state of charge at the end of each step, between 0 and 1.
            capacity_in_kilowatt_hour: The capacity the state of charge is a share of, in kWh.

        Returns:
            The entry of the report.
        """
        values = np.asarray(soc, dtype=float)
        return {
            "role": lt.StatisticRole.STATE_OF_CHARGE.value,
            "capacity_in_kilowatt_hour": float(capacity_in_kilowatt_hour),
            "mean_state_of_charge": float(np.mean(values)) if values.size > 0 else None,
            "equivalent_full_cycles": float(np.sum(np.maximum(np.diff(values), 0.0))),
        }

    @staticmethod
    def indoor_air_temperature(temperature_in_celsius: np.ndarray) -> Dict[str, Any]:
        """Return the lowest and the highest indoor air temperature of the run, in °C.

        Args:
            temperature_in_celsius: The indoor air temperature per step, in °C.

        Returns:
            The entry of the report.
        """
        values = np.asarray(temperature_in_celsius, dtype=float)
        return {
            "role": lt.StatisticRole.INDOOR_AIR_TEMPERATURE.value,
            "min_in_celsius": float(np.min(values)) if values.size > 0 else None,
            "max_in_celsius": float(np.max(values)) if values.size > 0 else None,
        }

    @staticmethod
    def outdoor_air_temperature(temperature_in_celsius: np.ndarray, *, index: Optional[pd.Index] = None) -> Dict[str, Any]:
        """Return the coldest day of the run and its mean outdoor temperature (:meth:`coldest_day`).

        Args:
            temperature_in_celsius: The outdoor temperature per step, in °C.
            index: The time stamps of the steps.

        Returns:
            The entry of the report.
        """
        day, mean_in_celsius = StateStatistics.coldest_day(temperature_in_celsius, index)
        return {
            "role": lt.StatisticRole.OUTDOOR_AIR_TEMPERATURE.value,
            "coldest_day": day,
            "coldest_day_mean_in_celsius": mean_in_celsius,
        }

    @staticmethod
    def occupants(people_at_home: np.ndarray) -> Dict[str, Any]:
        """Return the mean number of people at home over the run, and the most in any step.

        A step's number is the mean of its minutes, rounded down. The mean over the run is lower than the size of the
        household, because people go out. The largest step's number is that size in every run in which all of them are at home
        together for a whole step once, such as a night. Example: two people who both go to work have a mean of 1.3 and a
        maximum of 2; if they only meet for half an hour of an hourly step, that step counts 1.

        Args:
            people_at_home: The number of people at home per step, whole numbers.

        Returns:
            The entry of the report.
        """
        values = np.asarray(people_at_home, dtype=float)
        return {
            "role": lt.StatisticRole.OCCUPANTS.value,
            "mean_occupants": float(np.mean(values)) if values.size > 0 else None,
            "maximum_occupants": float(np.max(values)) if values.size > 0 else None,
        }
