"""P1 checks of the rooms, the emitters, the hot water and the cycling of the heat pump."""

from __future__ import annotations

from dataclasses import replace
from typing import Any, ClassVar, Dict, List, Mapping, Optional

import numpy as np
import pandas as pd

from hisim.components.building import Building
from hisim.components.heat_distribution_system import HeatDistribution
from hisim.components.heating_curve import HeatingCurveController
from hisim.components.more_advanced_heat_pump import HeatPumpRefrigerant, MoreAdvancedHeatPumpHPLib as HeatPump, MoreAdvancedHeatPumpHPLibConfig
from hisim.components.more_advanced_heat_pump.cycling import CompressorRunningTime
from hisim.components.more_advanced_heat_pump.refrigerant import SpaceHeatingSupplyLimit
from hisim.components.room_thermostat import RoomThermostat
from hisim.loadtypes import HeatDistributionSystemType
from scripts.plausibility_audit_lib.catalogue import AuditLog, Check, Checks, Evidence
from scripts.plausibility_audit_lib.run_data import RunData


class YearlyHours:
    """The checks that count hours against a bound per year, which only a run of a full year can meet or miss."""

    @staticmethod
    def judge(run: RunData, log: AuditLog, check: Check, hours: float, bound: float, evidence: Evidence, subject: str) -> None:
        """Judge hours of the run against a bound in h a year, or skip the check for a run shorter than a year."""
        log.measure(f"{check.check_id}:{subject}", hours, "h")
        if not run.is_full_year:
            log.skip(check, f"the run is shorter than a year, the bound is {bound:g} h a year", subject)
            return
        log.judge(check, hours < bound, evidence, subject)


class RoomChecks:
    """Family 4: the rooms are neither cold nor hot, the whole year round."""

    #: How far below the heating set point the room air may ever fall, in K (estimate of the specification).
    LARGEST_SHORTFALL_IN_KELVIN: ClassVar[float] = 2.5
    #: From how far below the set point an hour counts as cold, in K, and how many a year may.
    COLD_BELOW_SET_POINT_IN_KELVIN: ClassVar[float] = 2.0
    COLD_HOURS_PER_YEAR: ClassVar[float] = 50.0
    #: Above which temperature an hour counts as hot, in °C, how many a year may, and where the bound holds.
    HOT_ABOVE_IN_CELSIUS: ClassVar[float] = 26.0
    HOT_HOURS_PER_YEAR: ClassVar[float] = 200.0
    HOT_HOURS_COUNTRY: ClassVar[str] = "DE"
    #: The task about rooms that get cold because the heating season is off.
    OUT_OF_SEASON_BEAD: ClassVar[str] = "hisim-audit-heating-season-override-w3x4"

    @classmethod
    def run(cls, run: RunData, log: AuditLog) -> None:
        """Judge the room air of every building against its set point and against the summer limit."""
        buildings = run.publishers(Building.TemperatureIndoorAir)
        if not buildings:
            for check in (Checks.INDOOR_MINIMUM, Checks.INDOOR_COLD_HOURS, Checks.INDOOR_HOT_HOURS):
                log.skip(check, f"no result column {Building.TemperatureIndoorAir}")
        for name in buildings:
            air = run.series(name, Building.TemperatureIndoorAir)
            log.measure(f"indoor_temperature_minimum:{name}", float(air.min()), "°C")
            log.measure(f"indoor_temperature_maximum:{name}", float(air.max()), "°C")
            cls._judge_cold(run, log, name, air)
            cls._judge_hot(run, log, name, air)

    @staticmethod
    def set_points_in_celsius(run: RunData, name: str) -> Optional[pd.Series]:
        """Return a building's heating set point per step in °C, lowered by a night setback and not raised by the energy manager.

        It is the set point the building's underheating KPIs use (``Building.lowered_heating_set_temperatures_in_celsius``):
        the lower of the step's and the configured one. None when the run has not exactly one room thermostat.
        """
        thermostats = run.publishers(RoomThermostat.SetHeatingTemperatureInCelsius)
        if len(thermostats) != 1 or name not in run.publishers(Building.SetHeatingTemperatureOfStepInCelsius):
            return None
        return np.minimum(
            run.series(name, Building.SetHeatingTemperatureOfStepInCelsius),
            run.series(thermostats[0], RoomThermostat.SetHeatingTemperatureInCelsius),
        )

    @classmethod
    def _judge_cold(cls, run: RunData, log: AuditLog, name: str, air: pd.Series) -> None:
        """Judge how far and how long the room air stays below its set point, in a house that something heats."""
        set_points = cls.set_points_in_celsius(run, name)
        is_heated = run.space_heat_of_buildings_in_kilowatt_hour().get(name, 0.0) > 0.0
        if set_points is None or not is_heated:
            reason = "the run has no single room thermostat with a set point" if is_heated else "the energy balance has no space heat for the building"
            for check in (Checks.INDOOR_MINIMUM, Checks.INDOOR_COLD_HOURS):
                log.skip(check, reason, name)
            return
        shortfall = set_points - air
        worst = shortfall.idxmax()
        detail = f"The coldest step is {worst}: {air[worst]:.1f} °C at a set point of {set_points[worst]:.1f} °C."
        path = run.path(RunData.RESULTS_FILE)
        bead = cls.OUT_OF_SEASON_BEAD if cls._is_heating_off(run, worst) else ""
        log.judge(
            replace(Checks.INDOOR_MINIMUM, bead=bead), shortfall[worst] <= cls.LARGEST_SHORTFALL_IN_KELVIN,
            Evidence(f"The rooms of '{name}' fall {shortfall[worst]:.1f} K below their set point (limit {cls.LARGEST_SHORTFALL_IN_KELVIN:g} K)", detail, path), name,
        )
        hours = float((shortfall > cls.COLD_BELOW_SET_POINT_IN_KELVIN).sum()) * run.hours_per_step
        YearlyHours.judge(
            run, log, replace(Checks.INDOOR_COLD_HOURS, bead=bead), hours, cls.COLD_HOURS_PER_YEAR,
            Evidence(
                f"The rooms of '{name}' are more than {cls.COLD_BELOW_SET_POINT_IN_KELVIN:g} K below their set point for {hours:.0f} h "
                f"(limit {cls.COLD_HOURS_PER_YEAR:g} h)",
                detail,
                path,
            ),
            name,
        )

    @staticmethod
    def _is_heating_off(run: RunData, step: pd.Timestamp) -> bool:
        """Return whether the heating curve's season switched the heating off in a step."""
        curves = run.publishers(HeatingCurveController.HeatingSeason)
        return bool(curves) and bool(run.series(curves[0], HeatingCurveController.HeatingSeason)[step] == 0.0)

    @classmethod
    def _judge_hot(cls, run: RunData, log: AuditLog, name: str, air: pd.Series) -> None:
        """Judge the hours above the summer limit, a bound for the German climate."""
        country = (run.simulation or {}).get("country")
        if country != cls.HOT_HOURS_COUNTRY:
            log.skip(Checks.INDOOR_HOT_HOURS, f"the bound is one for {cls.HOT_HOURS_COUNTRY}, the run states the country {country}", name)
            return
        hours = float((air > cls.HOT_ABOVE_IN_CELSIUS).sum()) * run.hours_per_step
        YearlyHours.judge(
            run, log, Checks.INDOOR_HOT_HOURS, hours, cls.HOT_HOURS_PER_YEAR,
            Evidence(
                f"The rooms of '{name}' are above {cls.HOT_ABOVE_IN_CELSIUS:g} °C for {hours:.0f} h (limit {cls.HOT_HOURS_PER_YEAR:g} h)",
                f"The highest is {air.max():.1f} °C on {air.idxmax()}.", run.path(RunData.RESULTS_FILE),
            ),
            name,
        )


class EmitterChecks:
    """Family 4: the emitters stay within their design supply temperature and a plausible temperature difference."""

    HOURS_ABOVE_DESIGN_PER_YEAR: ClassVar[float] = 50.0
    #: The largest difference between supply and return by kind of emitter, in K (estimates of the specification).
    LARGEST_DIFFERENCE_IN_KELVIN: ClassVar[Mapping[str, float]] = {
        HeatDistributionSystemType.FLOORHEATING.value: 12.0,
        HeatDistributionSystemType.RADIATOR.value: 25.0,
    }

    @classmethod
    def run(cls, run: RunData, log: AuditLog) -> None:
        """Judge every heat distribution system: the hours the balance report counts above design, and the largest difference."""
        loops: Dict[str, Dict[str, Any]] = ((run.balance or {}).get("statistics") or {}).get("loops") or {}
        limited = [loop for loop in loops.values() if loop.get("hours_above_design_supply") is not None]
        if not limited:
            log.skip(Checks.EMITTER_ABOVE_DESIGN, f"no loop with a design supply temperature in {RunData.BALANCE_FILE}")
        for loop in limited:
            hours, design = float(loop["hours_above_design_supply"]), float(loop["design_supply_limit_in_celsius"])
            YearlyHours.judge(
                run, log, Checks.EMITTER_ABOVE_DESIGN, hours, cls.HOURS_ABOVE_DESIGN_PER_YEAR,
                Evidence(
                    f"'{loop['receiver']}' is supplied above its design temperature of {design:g} °C for {hours:.0f} h (limit {cls.HOURS_ABOVE_DESIGN_PER_YEAR:g} h)",
                    f"The circuit's mixing valve cuts the supply only {HeatDistribution.SUPPLY_MARGIN_ABOVE_DESIGN_IN_KELVIN:g} K above the design temperature.",
                    run.path(RunData.BALANCE_FILE),
                ),
                loop["receiver"],
            )
        cls._judge_difference(run, log)

    @classmethod
    def _judge_difference(cls, run: RunData, log: AuditLog) -> None:
        """Judge the largest temperature difference between supply and return in the steps that heat."""
        emitters = [name for name in run.publishers(HeatDistribution.WaterTemperatureDifference) if run.config(name).get("heating_system")]
        if not emitters:
            log.skip(Checks.EMITTER_DIFFERENCE, f"no heat distribution system with a result column {HeatDistribution.WaterTemperatureDifference}")
        for name in emitters:
            kind = run.config(name)["heating_system"]
            limit = cls.LARGEST_DIFFERENCE_IN_KELVIN[kind]
            is_heating = run.series(name, HeatDistribution.HeatDeliveredInWatt) > 0.0
            difference = run.series(name, HeatDistribution.WaterTemperatureDifference)[is_heating]
            if difference.empty:
                log.skip(Checks.EMITTER_DIFFERENCE, "the emitters deliver no heat", name)
                continue
            log.judge(
                Checks.EMITTER_DIFFERENCE, difference.max() <= limit,
                Evidence(
                    f"The water of '{name}' ({kind}) cools down by up to {difference.max():.1f} K (limit {limit:g} K)",
                    f"More than {limit:g} K in {(difference > limit).sum() * run.hours_per_step:.0f} h, most on {difference.idxmax()}.", run.path(RunData.RESULTS_FILE),
                ),
                name,
            )


class HotWaterChecks:
    """Family 4: the hot water is warm enough, and the heat pump does not make it hotter than its refrigerant allows."""

    #: Share of the demand that may stay unmet.
    LARGEST_UNMET_SHARE: ClassVar[float] = 0.01
    HOT_SUPPLY_IN_CELSIUS: ClassVar[float] = 65.0
    HOT_SUPPLY_HOURS_PER_YEAR: ClassVar[float] = 50.0
    #: Rounding of a supply temperature that a controller holds at its limit, in K.
    TOLERANCE_IN_KELVIN: ClassVar[float] = 0.1

    @classmethod
    def run(cls, run: RunData, log: AuditLog) -> None:
        """Judge the unmet hot-water heat and the supply temperature of every hot-water heat pump."""
        unmet, demand = run.kpi("Unmet DHW heat demand"), sum(run.kpi("Residents' total warm water energy consumption").values())
        if not unmet or demand <= 0.0:
            log.skip(Checks.HOT_WATER_UNMET, "the run has no KPI of unmet hot-water heat or no hot-water demand")
        else:
            share = sum(unmet.values()) / demand
            log.measure("dhw_unmet_share", 100.0 * share, "%")
            log.judge(
                Checks.HOT_WATER_UNMET, share <= cls.LARGEST_UNMET_SHARE,
                Evidence(
                    f"{100 * share:.1f} % of the hot-water demand stays unmet (limit {100 * cls.LARGEST_UNMET_SHARE:g} %)",
                    f"{sum(unmet.values()):.1f} of {demand:.0f} kWh",
                    run.path(RunData.KPI_FILE),
                ),
            )
        heat_pumps = run.publishers(HeatPump.TemperatureOutputDHW)
        if not heat_pumps:
            for check in (Checks.HOT_WATER_SUPPLY_LIMIT, Checks.HOT_WATER_SUPPLY_HOURS):
                log.skip(check, f"no heat pump with a result column {HeatPump.TemperatureOutputDHW}")
        for name in heat_pumps:
            cls._judge_supply(run, log, name)

    @staticmethod
    def refrigerant_limit_in_celsius(refrigerant: Optional[str]) -> float:
        """Return the highest supply temperature a refrigerant's compressors reach, in °C; HiSim's own table."""
        if refrigerant is None:
            return SpaceHeatingSupplyLimit.OF_AN_UNSTATED_REFRIGERANT_IN_CELSIUS
        return SpaceHeatingSupplyLimit.BY_REFRIGERANT_IN_CELSIUS[HeatPumpRefrigerant(refrigerant)]

    @classmethod
    def _judge_supply(cls, run: RunData, log: AuditLog, name: str) -> None:
        """Judge a heat pump's hot-water supply: against the refrigerant while the compressor works alone, and its hours above 65 °C."""
        is_charging = run.series(name, HeatPump.MassFlowOutputDHW) > 0.0
        supply = run.series(name, HeatPump.TemperatureOutputDHW)[is_charging]
        without_rod = supply[run.series(name, HeatPump.ElectricalInputPowerHeatingRod)[is_charging] == 0.0]
        if without_rod.empty:
            log.skip(Checks.HOT_WATER_SUPPLY_LIMIT, "the heat pump never charges hot water without its backup rod", name)
        else:
            refrigerant = run.config(name).get("refrigerant")
            limit = cls.refrigerant_limit_in_celsius(refrigerant)
            log.judge(
                Checks.HOT_WATER_SUPPLY_LIMIT, without_rod.max() <= limit + cls.TOLERANCE_IN_KELVIN,
                Evidence(
                    f"The compressor of '{name}' supplies hot water at up to {without_rod.max():.1f} °C, its refrigerant "
                    f"{refrigerant or '(unstated)'} allows {limit:g} °C",
                    f"Above the limit for {(without_rod > limit + cls.TOLERANCE_IN_KELVIN).sum() * run.hours_per_step:.0f} h without the backup rod.",
                    run.path(RunData.RESULTS_FILE),
                ),
                name,
            )
        hours = float((supply > cls.HOT_SUPPLY_IN_CELSIUS).sum()) * run.hours_per_step
        YearlyHours.judge(
            run, log, Checks.HOT_WATER_SUPPLY_HOURS, hours, cls.HOT_SUPPLY_HOURS_PER_YEAR,
            Evidence(
                f"'{name}' supplies hot water above {cls.HOT_SUPPLY_IN_CELSIUS:g} °C for {hours:.0f} h (limit {cls.HOT_SUPPLY_HOURS_PER_YEAR:g} h)",
                f"The highest is {supply.max():.1f} °C.",
                run.path(RunData.RESULTS_FILE),
            ),
            name,
        )


class CyclingChecks:
    """Family 4: the heat pump runs in long stretches and starts seldom."""

    SHORTEST_MEDIAN_RUN_IN_MINUTES: ClassVar[float] = 30.0
    STARTS_PER_YEAR: ClassVar[float] = 3000.0
    #: The values of ``OnOffStateHeatpump`` in a step of space heating and in one of hot water.
    SPACE_HEATING_STATE: ClassVar[float] = 1.0
    HOT_WATER_STATE: ClassVar[float] = 2.0

    @classmethod
    def run(cls, run: RunData, log: AuditLog) -> None:
        """Judge the median space-heating run and the yearly starts of every heat pump."""
        heat_pumps = [name for name in run.components_of(MoreAdvancedHeatPumpHPLibConfig.MAIN_CLASS) if name in run.publishers(HeatPump.HeatPumpOnOffState)]
        if not heat_pumps:
            log.skip(Checks.RUN_LENGTH, f"no heat pump with a result column {HeatPump.HeatPumpOnOffState}")
        for name in heat_pumps:
            runs = cls.space_heating_runs_in_minutes(run, name)
            if not runs:
                log.skip(Checks.RUN_LENGTH, "the heat pump never heats the rooms", name)
                continue
            median = float(np.median(runs))
            log.measure(f"heat_pump_median_run:{name}", median, "min")
            log.judge(
                Checks.RUN_LENGTH, median >= cls.SHORTEST_MEDIAN_RUN_IN_MINUTES,
                Evidence(
                    f"Half of the space-heating runs of '{name}' last less than {median:.0f} min (at least {cls.SHORTEST_MEDIAN_RUN_IN_MINUTES:g} min)",
                    f"{len(runs)} runs",
                    run.path(RunData.RESULTS_FILE),
                ),
                name,
            )
        starts = {component: value for (_, component), value in run.kpi("Number of heat pump starts").items()}
        if not starts:
            log.skip(Checks.STARTS, "no KPI 'Number of heat pump starts'")
        for name, count in starts.items():
            if not run.is_full_year:
                log.skip(Checks.STARTS, "the run is shorter than a year, the bound is one per year", name)
                continue
            summary = f"'{name}' starts {count:.0f} times a year (limit {cls.STARTS_PER_YEAR:g})"
            log.judge(Checks.STARTS, count < cls.STARTS_PER_YEAR, Evidence(summary, "", run.path(RunData.KPI_FILE)), name)

    @classmethod
    def space_heating_runs_in_minutes(cls, run: RunData, name: str) -> List[float]:
        """Return how long the compressor runs from each start to its stop, in min, for the runs that heat the rooms.

        A stretch is a row of neighbouring steps of space heating or hot water with at least one of space heating; a
        change between the two does not stop the compressor. A step longer than a cycle can hold several starts, which
        the heat pump adds to its count ``CounterOnOff``; the stretch then counts as so many runs of equal length.
        Example: two space-heating steps of 900 s, each on for half its time with a start of its own, are two runs of
        7.5 min and not one of 30.
        """
        state = run.series(name, HeatPump.HeatPumpOnOffState).to_numpy()
        starts = run.series(name, HeatPump.CounterOnOff).to_numpy()
        on_minutes = cls.compressor_minutes_per_step(run, name)
        edges = np.flatnonzero(np.diff(np.concatenate(([0], (state > 0.0).astype(int), [0]))))
        runs: List[float] = []
        for first, end in zip(edges[::2], edges[1::2], strict=True):
            if (state[first:end] == cls.SPACE_HEATING_STATE).any():
                count = max(1, round(starts[end - 1] - (starts[first - 1] if first else 0.0)))
                runs.extend([float(on_minutes[first:end].sum()) / count] * count)
        return runs

    @classmethod
    def compressor_minutes_per_step(cls, run: RunData, name: str) -> np.ndarray:
        """Return the minutes the compressor runs in each step, by the heat pump's own rule for its heating-time KPI.

        A space-heating step counts by ``CompressorRunningTime.share_of_space_heating_step``, a hot-water step by its
        part-load ratio, and any other step 0.
        """
        state = run.series(name, HeatPump.HeatPumpOnOffState).to_numpy()
        heat = run.series(name, HeatPump.ThermalOutputPowerSH).to_numpy()
        ratio = run.series(name, HeatPump.ActualPartLoadRatioSh).to_numpy()
        has_hot_water = (name, HeatPump.ActualPartLoadRatioDhw) in run.columns
        hot_water_ratio = run.series(name, HeatPump.ActualPartLoadRatioDhw).to_numpy() if has_hot_water else np.zeros(len(state))
        shares = np.where(state == cls.HOT_WATER_STATE, hot_water_ratio, 0.0)
        minimum_output = float(run.config(name)["minimum_thermal_output_power_in_watt"])
        for step in np.flatnonzero(state == cls.SPACE_HEATING_STATE):
            shares[step] = CompressorRunningTime.share_of_space_heating_step(
                heat_in_watt=heat[step], share_of_full_output=ratio[step], minimum_output_in_watt=minimum_output
            )
        return np.asarray(shares * run.hours_per_step * 60.0)
