"""How long the temperatures of the house are exceeded, and the weekly heat balance of the rooms (Chart 12).

Up to two panels stand side by side:

- For the room air, the water that enters the emitters and the hot-water tank: during which share of the time each
  temperature is reached or exceeded. The legend says for how long a limit is passed, counted like the KPIs and the balance
  report count it.
- What heats and what cools the rooms in each calendar week. The flows are those of the building's energy balance, so
  gains and losses agree up to the remainder the title names.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import ClassVar, Dict, Final, List, Mapping, Optional, Tuple, Union

import matplotlib.dates as mdates
import numpy as np
import pandas as pd
from matplotlib.axes import Axes
from matplotlib.figure import Figure

from hisim import loadtypes as lt, log
from hisim.contracts.kpi_names import ComfortKpiNames
from hisim.postprocessing.energy_balance.check import BalanceCheck
from hisim.postprocessing.energy_balance.ports import PortSeries
from hisim.postprocessing.energy_balance.statistics import LoopStatistics, StateStatistics, StorageTemperatureThresholds
from hisim.postprocessing.overview_charts.columns import get_heating_set_temp_of_comfort_kpis_in_celsius, refuse_not_finite
from hisim.postprocessing.overview_charts.common import (
    OverviewChartContext,
    OverviewChartResult,
    create_figure,
    first_series,
    get_dhw_tank_temp_in_celsius,
    get_emitter_inlet_temp_in_celsius,
    get_indoor_air_temp_in_celsius,
    overview_style,
    parse_column_name,
    save_figure,
)

CHART_ID: Final[str] = "ecdf_heat_balance"
CHART_STEM: Final[str] = "overview_12_ecdf_and_heat_balance"


@dataclass(frozen=True)
class TemperatureLimit:
    """A limit of a temperature and for how long it is passed.

    Attributes:
        meaning: What it means to pass the limit, for example ``"Room overheated, above 26 °C"``.
        at_in_celsius: Where the limit is drawn, or None for one that changes during the run, which has no place on the axis.
        is_upper: Whether the time above the limit counts and not the time below it.
        hours: How long the temperature is beyond the limit, in h.
        degree_hours_in_kelvin_hours: The distance to the limit summed over that time, in K·h; None where no KPI counts it.
    """

    meaning: str
    at_in_celsius: Optional[float]
    is_upper: bool
    hours: float
    degree_hours_in_kelvin_hours: Optional[float] = None

    @property
    def label(self) -> str:
        """Return the limit for the legend, for example ``"Room overheated, above 26 °C: 12.5 h, 8.3 K·h"``."""
        degree_hours = "" if self.degree_hours_in_kelvin_hours is None else f", {self.degree_hours_in_kelvin_hours:,.1f} K·h"
        return f"{self.meaning}: {self.hours:,.1f} h{degree_hours}"

    @classmethod
    def of_a_cold_room(cls, room_in_celsius: np.ndarray, set_temp_in_celsius: np.ndarray, step_in_hours: float) -> "TemperatureLimit":
        """Return for how long the room is colder than the building's comfort KPIs allow.

        Example: with a set temperature of 20 °C the limit is 19 °C, and one hour at 18.5 °C is 1 h and 0.5 K·h.

        Args:
            room_in_celsius: The room air temperature by step.
            set_temp_in_celsius: The heating set temperature by step, lower during a night setback.
            step_in_hours: The length of a step.

        Returns:
            The limit; without a place on the axis if the set temperature changes.
        """
        below = f"{ComfortKpiNames.UNDERHEATING_TOLERANCE_IN_KELVIN:g} K below the heating set temperature"
        limit = set_temp_in_celsius - ComfortKpiNames.UNDERHEATING_TOLERANCE_IN_KELVIN
        is_fixed = bool((limit == limit[0]).all())
        shortfall_in_kelvin = np.clip(limit - room_in_celsius, 0.0, None)
        return cls(
            meaning=f"Room more than {below}, " + (f"below {limit[0]:g} °C" if is_fixed else "which changes"),
            at_in_celsius=float(limit[0]) if is_fixed else None,
            is_upper=False,
            hours=float(np.count_nonzero(shortfall_in_kelvin) * step_in_hours),
            degree_hours_in_kelvin_hours=float(shortfall_in_kelvin.sum() * step_in_hours),
        )

    @classmethod
    def of_an_overheated_room(cls, room_in_celsius: np.ndarray, step_in_hours: float) -> "TemperatureLimit":
        """Return for how long the room is warmer than the limit of the building's overheating KPI.

        Args:
            room_in_celsius: The room air temperature by step.
            step_in_hours: The length of a step.

        Returns:
            The limit.
        """
        limit = ComfortKpiNames.OVERHEATING_THRESHOLD_IN_CELSIUS
        excess_in_kelvin = np.clip(room_in_celsius - limit, 0.0, None)
        return cls(
            meaning=f"Room overheated, above {limit:g} °C",
            at_in_celsius=limit,
            is_upper=True,
            hours=float(np.count_nonzero(excess_in_kelvin) * step_in_hours),
            degree_hours_in_kelvin_hours=float(excess_in_kelvin.sum() * step_in_hours),
        )


@dataclass(frozen=True)
class TemperatureCurve:
    """A temperature with its limits.

    Attributes:
        name: What the temperature is of.
        color: The colour of the curve and its limits.
        temps_in_celsius: The temperature by step, only of the steps that count; at least one.
        step_in_hours: The length of a step.
        limits: The limits, those the run does not tell left out.
    """

    #: At how many temperatures the curve is drawn. A year of one-minute steps has too many to draw each.
    POINTS: ClassVar[int] = 1000

    name: str
    color: str
    temps_in_celsius: np.ndarray
    step_in_hours: float
    limits: Tuple[TemperatureLimit, ...] = ()

    @classmethod
    def of_the_room(cls, context: OverviewChartContext) -> Tuple[Optional["TemperatureCurve"], str]:
        """Read the room air of the first building, with the limits of its comfort KPIs.

        Args:
            context: The results of the run.

        Returns:
            The curve and an empty text, or None and what the run has instead.

        Raises:
            ValueError: If a value is not finite.
        """
        room = get_indoor_air_temp_in_celsius(context.results)
        if room is None:
            return None, "no building that publishes its room temperature"
        set_temp = get_heating_set_temp_of_comfort_kpis_in_celsius(context.results)
        refuse_not_finite({str(room.name): room, "the heating set temperature": set_temp})
        temps, step_in_hours = room.to_numpy(dtype=float), context.timestep_in_hours
        limits = [TemperatureLimit.of_an_overheated_room(temps, step_in_hours)]
        if set_temp is not None:
            limits.insert(0, TemperatureLimit.of_a_cold_room(temps, set_temp.to_numpy(dtype=float), step_in_hours))
        return cls("Room air", "#1565c0", temps, step_in_hours, tuple(limits)), ""

    @classmethod
    def of_the_emitters(cls, context: OverviewChartContext) -> Tuple[Optional["TemperatureCurve"], str]:
        """Read the water that enters the emitters of one heat distribution system, in the steps in which water flows.

        The limit is the design supply temperature. The balance report counts the hours above it for the water in front of the
        mixing valve. They are the same hours, since the valve mixes only water hotter than its own, higher limit.

        Args:
            context: The results of the run and the design supply temperature.

        Returns:
            The curve and an empty text, or None and what the run has instead.

        Raises:
            ValueError: If a value is not finite, or if the system publishes no flow.
        """
        inlet = get_emitter_inlet_temp_in_celsius(context.results)
        if inlet is None:
            return None, "no heat distribution system that publishes the temperature of its emitters"
        name = parse_column_name(str(inlet.name)).component_name
        flow = first_series(context.results, field_names=("WaterMassFlowHDS",), component_names=(name,), units=("kg/s",))
        if flow is None:
            raise ValueError(f"The heat distribution system {name!r} publishes no WaterMassFlowHDS.")
        refuse_not_finite({str(series.name): series for series in (inlet, flow)})
        temps, flow_in_kg_per_second = inlet.to_numpy(dtype=float), flow.to_numpy(dtype=float)
        flows = LoopStatistics.flowing_steps(flow_in_kg_per_second)
        if not flows.any():
            return None, "a heat distribution system in which water never flows"
        design_supply_in_celsius: Optional[float] = context.metadata.get("design_supply_temp_in_celsius")
        limits: Tuple[TemperatureLimit, ...] = ()
        if design_supply_in_celsius is not None:
            hours = LoopStatistics.hours_above_design_supply(
                supply_temperature_in_celsius=temps,
                mass_flow_in_kg_per_second=flow_in_kg_per_second,
                design_supply_limit_in_celsius=design_supply_in_celsius,
                seconds_per_timestep=context.timestep_in_seconds,
            )
            limits = (TemperatureLimit(f"Emitters above their design supply of {design_supply_in_celsius:g} °C", design_supply_in_celsius, True, hours),)
        return cls("Water entering the emitters while it flows", "#ef6c00", temps[flows], context.timestep_in_hours, limits), ""

    @classmethod
    def of_the_hot_water_tank(cls, context: OverviewChartContext) -> Tuple[Optional["TemperatureCurve"], str]:
        """Read the temperature of the hot-water tank, with the lower limit of the balance report.

        Args:
            context: The results of the run.

        Returns:
            The curve and an empty text, or None and what the run has instead.

        Raises:
            ValueError: If a value is not finite.
        """
        tank = get_dhw_tank_temp_in_celsius(context.results)
        if tank is None:
            return None, "no hot-water tank that publishes its temperature"
        refuse_not_finite({str(tank.name): tank})
        temps = tank.to_numpy(dtype=float)
        hours = StateStatistics.storage_temperature(temps, seconds_per_timestep=context.timestep_in_seconds)["hours_below_40_celsius"]
        limit = StorageTemperatureThresholds.BELOW_IN_CELSIUS
        limits = (TemperatureLimit(f"Tank too cold for a warm tap, below {limit:g} °C", limit, False, hours),)
        return cls("Hot-water tank", "#00897b", temps, context.timestep_in_hours, limits), ""

    def points(self) -> Tuple[np.ndarray, np.ndarray]:
        """Return the curve: temperatures and the share of the steps that are at least as warm, in %.

        The temperatures reach evenly from the lowest to the highest one; at the highest the curve falls to 0. Example: of the
        steps at 20, 21, 21 and 24 °C all are at 20 °C or above, 75 % at 21 °C or above and 25 % at 24 °C.

        Returns:
            The temperatures in °C, rising, and the shares in %, falling from 100 to 0.
        """
        ordered = np.sort(self.temps_in_celsius)
        temps = np.linspace(ordered[0], ordered[-1], self.POINTS)
        shares = 100.0 * (1.0 - np.searchsorted(ordered, temps, side="left") / len(ordered))
        return np.append(temps, ordered[-1]), np.append(shares, 0.0)

    def draw(self, ax: Axes) -> None:
        """Draw the curve and its limits; one that changes during the run is only in the legend."""
        ax.plot(*self.points(), color=self.color, lw=2.0, label=f"{self.name}, 100 % = {len(self.temps_in_celsius) * self.step_in_hours:,.0f} h")
        for limit in self.limits:
            if limit.at_in_celsius is None:
                ax.plot([], [], ls="none", label=limit.label)
            else:
                ax.axvline(limit.at_in_celsius, color=self.color, ls="--" if limit.is_upper else ":", lw=1.3, label=limit.label)


@dataclass(frozen=True)
class TemperaturePanel:
    """The curves of the temperatures over one axis.

    Attributes:
        curves: The curves, at least one.
    """

    curves: Tuple[TemperatureCurve, ...]

    @classmethod
    def from_context(cls, context: OverviewChartContext) -> Tuple[Optional["TemperaturePanel"], List[str]]:
        """Read the temperatures the run has.

        Args:
            context: The results of the run.

        Returns:
            The panel, or None without any temperature, and what the run has instead of each missing curve.

        Raises:
            ValueError: As the three curves raise it.
        """
        found = [read(context) for read in (TemperatureCurve.of_the_room, TemperatureCurve.of_the_emitters, TemperatureCurve.of_the_hot_water_tank)]
        curves = tuple(curve for curve, _ in found if curve is not None)
        return cls(curves) if curves else None, [instead for curve, instead in found if curve is None]

    @property
    def title(self) -> str:
        """Return the title of the panel."""
        return "How long each temperature is reached or exceeded"

    def draw(self, ax: Axes) -> None:
        """Draw the curves with their limits."""
        for curve in self.curves:
            curve.draw(ax)
        ax.set_ylim(0.0, 102.0)
        ax.set_xlabel("Temperature [°C]")
        ax.set_ylabel("Share of the time at this temperature or above [%]")
        ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.12), fontsize=8.0)


class HeatFlowNames:
    """The names and colours of the heat flows of the rooms."""

    HEATING: ClassVar[str] = "Heating"
    OTHER_DEVICES: ClassVar[str] = "Tanks, battery and inverter in the rooms"
    COOLING: ClassVar[str] = "Cooling"
    THERMAL_MASS: ClassVar[str] = "Heat stored in the building"
    #: What is missing for the gains and the losses to agree; drawn only if the balance does not close.
    REMAINDER: ClassVar[str] = "Missing from the balance"

    #: The flows a port of the building tells by its name.
    BY_PORT: ClassVar[Mapping[str, str]] = MappingProxyType(
        {
            "SolarGainThroughWindows": "Sun through the windows",
            "SolarGainThroughOpaqueElementsInWatt": "Sun on walls and roof",
            "HeatingByResidents": "Residents",
            "HeatingByDevices": "Appliances",
            "TransmissionLossOpaqueInWatt": "Through walls, roof and floor",
            "TransmissionLossWindowsAndDoorsInWatt": "Through windows and doors",
            "GainsLostThroughWindowsInWatt": "Through windows and doors",
            "VentilationLossInWatt": "Ventilation and open windows",
            "AiringLossInWatt": "Ventilation and open windows",
            "SkyRadiationLossInWatt": "Radiation to the sky",
            "ThermalMassStoredEnergyIncreaseInWattHour": THERMAL_MASS,
        }
    )
    #: The colours in the order in which the flows are stacked, from the axis outwards.
    COLORS: ClassVar[Mapping[str, str]] = MappingProxyType(
        {
            HEATING: "#e65100",
            "Sun through the windows": "#fbc02d",
            "Sun on walls and roof": "#fff176",
            "Appliances": "#ab47bc",
            "Residents": "#f48fb1",
            OTHER_DEVICES: "#8d6e63",
            "Through walls, roof and floor": "#1565c0",
            "Through windows and doors": "#64b5f6",
            "Ventilation and open windows": "#00897b",
            "Radiation to the sky": "#3949ab",
            COOLING: "#4dd0e1",
            THERMAL_MASS: "#9e9e9e",
            REMAINDER: "#d50000",
        }
    )

    @classmethod
    def of_port(cls, series: PortSeries) -> str:
        """Return the name of the flow a port of the building belongs to.

        The heating and cooling devices are told by the carrier, and what else releases heat into the rooms by the role, since
        the building has a port for each such device. Example: the port that reads the buffer's heat loss into the rooms is
        "Tanks, battery and inverter in the rooms".

        Args:
            series: The port.

        Returns:
            The name.

        Raises:
            ValueError: If the port is none of these, so that no flow is left out of the balance.
        """
        by_carrier = {lt.EnergyBalanceCarrier.SPACE_HEATING_HEAT: cls.HEATING, lt.EnergyBalanceCarrier.COOLING: cls.COOLING}
        if series.channel in cls.BY_PORT:
            return cls.BY_PORT[series.channel]
        if series.port.carrier in by_carrier:
            return by_carrier[series.port.carrier]
        if (series.port.role, series.port.carrier) == (lt.EnergyRole.CONSUMPTION, lt.EnergyBalanceCarrier.ROOM_HEAT):
            return cls.OTHER_DEVICES
        raise ValueError(f"The chart of the heat balance has no name for the port {series.name}.")


@dataclass(frozen=True)
class HeatBalancePanel:
    """The heat balance of the rooms of one building by calendar week, from Monday to Sunday.

    A flow is positive where it warms the rooms. Its sum over a week can have the other sign than usual: in a hot week heat
    comes in through the walls. What the building stores is negative while it warms up, since the heat goes into the walls.

    Attributes:
        flows_in_kwh: The heat of each flow by week.
        starts: When each week begins; the first one with the run.
        days: How many days of each week are in the run, 7 except in the first and the last.
        closes: Whether the balance closes within the tolerance of the energy balance, in each step and over the run.
    """

    flows_in_kwh: Mapping[str, np.ndarray]
    starts: pd.DatetimeIndex
    days: np.ndarray
    closes: bool

    @classmethod
    def from_context(cls, context: OverviewChartContext) -> Tuple[Optional["HeatBalancePanel"], List[str]]:
        """Sum the energy balance of the first building by week.

        Args:
            context: The results of the run and the energy balances of its components.

        Returns:
            The panel and an empty list, or None and what the run has instead.

        Raises:
            ValueError: If a value is not finite, if the balance has another number of steps than the results, or if a port
                has no name here.
        """
        room = get_indoor_air_temp_in_celsius(context.results)
        if room is None:
            return None, ["no building whose heat could be balanced"]
        name = parse_column_name(str(room.name)).component_name
        balance = next((balance for balance in context.balances if balance.component == name), None)
        if balance is None:
            return None, [f"no energy balance of {name!r}"]
        if len(balance.residual_per_step) != len(context.results):
            raise ValueError(f"The energy balance of {name!r} has {len(balance.residual_per_step)} steps, the results have {len(context.results)}.")
        refuse_not_finite({port.name: pd.Series(port.kilowatt_hours) for port in balance.ports})
        times = pd.DatetimeIndex(context.results.index)
        week_of_step = cls.week_of_step(times)
        flows: Dict[str, np.ndarray] = {}
        for port in balance.ports:
            by_week = np.bincount(week_of_step, weights=BalanceCheck.SIGN_OF_ROLE[port.port.role] * port.kilowatt_hours)
            flow = HeatFlowNames.of_port(port)
            flows[flow] = flows[flow] + by_week if flow in flows else by_week
        steps = np.bincount(week_of_step)
        panel = cls(
            flows_in_kwh=flows,
            starts=times[np.cumsum(steps) - steps],
            days=steps / context.steps_per_day,
            closes=balance.closes,
        )
        return panel, []

    @staticmethod
    def week_of_step(times: pd.DatetimeIndex) -> np.ndarray:
        """Return for each step the number of its calendar week in the run, from 0 for the first.

        Example: 2021-01-01 is a Friday, so its week has three days in a run that begins then, and Monday the 4th is in week 1.

        Args:
            times: The time of each step, in order.

        Returns:
            The number of the week, which begins on Monday, by step.
        """
        days = times.tz_localize(None).normalize()
        first_monday = days[0] - pd.Timedelta(days=days[0].weekday())
        return np.asarray((days - first_monday).days) // 7

    @property
    def remainder_in_kwh(self) -> np.ndarray:
        """Return by week how much more heat comes into the rooms than leaves them or is stored, 0 in a balance that closes."""
        return np.asarray(np.sum(list(self.flows_in_kwh.values()), axis=0))

    @property
    def title(self) -> str:
        """Return the heat of the run and whether the balance closes.

        Example: "Heat balance of the rooms by week, 4,606 kWh gained in the run", and below it "Gains and losses agree
        (remainder 0.0 kWh)". The heat gained is the sum of the flows that are positive over the run.
        """
        gained_in_kwh = sum(max(float(by_week.sum()), 0.0) for by_week in self.flows_in_kwh.values())
        remainder = f"remainder {abs(self.remainder_in_kwh.sum()):,.1f} kWh"
        verdict = f"Gains and losses agree ({remainder})" if self.closes else f"GAINS AND LOSSES DO NOT AGREE ({remainder})"
        return f"Heat balance of the rooms by week, {gained_in_kwh:,.0f} kWh gained in the run\n{verdict}"

    def draw(self, ax: Axes) -> None:
        """Draw for each week the flows that warm the rooms above the axis and the others below it, per day.

        A bar is as wide as the days of its week that are in the run, and its height is the mean of those days. A week the run
        has only a part of is therefore narrower, not lower, and the area of a bar is its heat.
        """
        shown = dict(self.flows_in_kwh)
        if not self.closes:
            shown[HeatFlowNames.REMAINDER] = -self.remainder_in_kwh
        left = mdates.date2num(self.starts.to_pydatetime())
        top, bottom = np.zeros(len(self.days)), np.zeros(len(self.days))
        for name, color in HeatFlowNames.COLORS.items():
            if name not in shown or not shown[name].any():
                continue
            per_day = shown[name] / self.days
            base = np.where(per_day >= 0.0, top, bottom)
            label = f"{name}: {shown[name].sum():+,.0f} kWh"
            ax.bar(left, per_day, width=self.days, bottom=base, align="edge", color=color, edgecolor="white", lw=0.3, label=label)
            top, bottom = top + np.maximum(per_day, 0.0), bottom + np.minimum(per_day, 0.0)
        ax.axhline(0.0, color="#212121", lw=1.0)
        ax.set_xlim(left[0], left[-1] + self.days[-1])
        locator = mdates.AutoDateLocator()
        ax.xaxis.set_major_locator(locator)
        ax.xaxis.set_major_formatter(mdates.ConciseDateFormatter(locator))
        ax.set_ylabel("Heat into (+) and out of (−) the rooms,\nmean of the week's days in the run [kWh/day]")
        ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.12), ncol=2, fontsize=8.0)


Panel = Union[TemperaturePanel, HeatBalancePanel]


def draw_ecdf_heat_balance(panels: List[Panel]) -> Figure:
    """Draw the panels beside each other.

    Args:
        panels: The panels, at least one.

    Returns:
        The figure.
    """
    fig = create_figure((0.6 + 7.6 * len(panels), 7.0))
    for ax, panel in zip(fig.subplots(1, len(panels), squeeze=False)[0], panels, strict=True):
        panel.draw(ax)
        ax.set_title(panel.title)
        ax.grid(True)
        ax.set_axisbelow(True)
    return fig


def render_ecdf_heat_balance(context: OverviewChartContext) -> OverviewChartResult:
    """Write how long the temperatures are exceeded and the weekly heat balance, or say why the chart is left out."""
    if len(context.results) == 0:
        return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, skipped_reason="The results have no steps.")
    temperatures, no_temperatures = TemperaturePanel.from_context(context)
    heat_balance, no_balance = HeatBalancePanel.from_context(context)
    panels: List[Panel] = [panel for panel in (temperatures, heat_balance) if panel is not None]
    lacks = ", ".join(no_temperatures + no_balance)
    if not panels:
        return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, skipped_reason=f"The run has {lacks}.")
    if lacks:
        log.information(f"Overview chart '{CHART_ID}' does not show everything: the run has {lacks}.")
    with overview_style():
        fig = draw_ecdf_heat_balance(panels)
        paths = save_figure(fig, context.output_dir, CHART_STEM, formats=context.formats, dpi=context.dpi)
    return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, paths=paths)
