"""The worst days of a run in detail (Chart 07).

Up to three panels show a few days each, which the chart finds in the results:

- the room, around the step in which it is furthest below its heating set temperature,
- the heat generator, around the coldest day,
- the hot-water tank, around the step in which it is coldest.

A house without the component of a panel gets the chart without that panel.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar, Dict, Final, List, Mapping, Optional, Tuple, Union

import matplotlib.dates as mdates
import numpy as np
import pandas as pd
from matplotlib.axes import Axes
from matplotlib.figure import Figure

from hisim.contracts.kpi_names import ComfortKpiNames
from hisim.postprocessing.energy_balance.statistics import StateStatistics, StorageTemperatureThresholds
from hisim.postprocessing.overview_charts.columns import refuse_not_finite
from hisim.postprocessing.overview_charts.common import (
    OverviewChartContext,
    OverviewChartResult,
    create_figure,
    first_series,
    get_dhw_draw_in_liter,
    get_dhw_tank_temp_in_celsius,
    get_dhw_unmet_in_wh,
    get_emitter_inlet_temp_in_celsius,
    get_heating_season,
    get_indoor_air_temp_in_celsius,
    get_outdoor_temp_in_celsius,
    get_thermal_generator_series,
    overview_style,
    save_figure,
    sum_series,
)
from hisim.postprocessing.overview_charts.hp_operating_map import HeatPumpOperation

CHART_ID: Final[str] = "worst_case_zooms"
CHART_STEM: Final[str] = "overview_07_worst_case_zooms"


class ZoomStyle:
    """The colours of the chart."""

    ROOM: ClassVar[str] = "#2e7d32"
    OUTDOOR: ClassVar[str] = "#455a64"
    TANK: ClassVar[str] = "#00695c"
    LIMIT: ClassVar[str] = "#c62828"
    WORST: ClassVar[str] = "#d50000"
    SEASON_OFF: ClassVar[str] = "#ffb74d"
    DRAWN: ClassVar[str] = "#1976d2"
    #: The colours of the powers of the heat generator.
    POWERS: ClassVar[Mapping[str, str]] = {
        "For the rooms": "#ef6c00",
        "For the hot water": "#fbc02d",
        "For the rooms or the hot water": "#bcaaa4",
        "Cooling": "#4dd0e1",
        "Taken for defrosting": "#0288d1",
    }
    #: The colours and lines of the temperatures beside them.
    TEMPERATURES: ClassVar[Mapping[str, Tuple[str, str]]] = {"Outdoor air": (OUTDOOR, "--"), "Supply of the emitters": ("#b71c1c", "-"), "Room": (ROOM, "-")}


@dataclass(frozen=True)
class ZoomWindow:
    """The time a panel shows, from ``start`` up to but not including ``end``."""

    start: pd.Timestamp
    end: pd.Timestamp

    @classmethod
    def from_index(cls, index: pd.DatetimeIndex, start: pd.Timestamp, length: pd.Timedelta) -> "ZoomWindow":
        """Return a window of a given length, moved into the run where it would reach beyond its first or last step.

        Example: 72 h that should begin 36 h before the first step begin with it. A shorter run is shown whole.

        Args:
            index: The times of the steps, at least two.
            start: When the window should begin.
            length: How long it should be.

        Returns:
            The window.
        """
        end_of_run = index[-1] + (index[1] - index[0])
        length = min(length, end_of_run - index[0])
        start = min(max(start, index[0]), end_of_run - length)
        return cls(start=start, end=start + length)

    def cut(self, series: pd.Series) -> pd.Series:
        """Return the steps of a series that begin in the window."""
        return series[(series.index >= self.start) & (series.index < self.end)]

    def cut_if_present(self, series: Optional[pd.Series]) -> Optional[pd.Series]:
        """Return the steps in the window, or None for a series the run does not have."""
        return None if series is None else self.cut(series)

    def __str__(self) -> str:
        """Return the window for a title, for example ``"72 h from 2021-01-01 00:00"``."""
        return f"{(self.end - self.start) / pd.Timedelta(hours=1):.3g} h from {self.start:%Y-%m-%d %H:%M}"

    def draw_steps(self, ax: Axes, bottom: pd.Series, top: pd.Series, *, color: str, label: str) -> None:
        """Fill the area between two series whose values hold for a whole step, the last one up to the end of the window."""
        times = top.index.append(pd.DatetimeIndex([self.end]))
        low, high = (np.append(values.to_numpy(dtype=float), values.iloc[-1]) for values in (bottom, top))
        ax.fill_between(times, low, high, step="post", color=color, alpha=0.7, lw=0.0, label=label)

    def shade(self, ax: Axes, is_shaded: pd.Series, *, color: str, label: str) -> None:
        """Shade the steps that are True over the whole height of the panel; without any, the legend does not name them."""
        if is_shaded.any():
            times = is_shaded.index.append(pd.DatetimeIndex([self.end]))
            shaded = [*is_shaded.tolist(), bool(is_shaded.iloc[-1])]
            ax.fill_between(times, 0.0, 1.0, where=shaded, step="post", transform=ax.get_xaxis_transform(), color=color, alpha=0.25, lw=0.0, label=label)


@dataclass(frozen=True)
class RoomZoom:
    """The room around the step in which it is furthest below its heating set temperature.

    Attributes:
        window: The time shown.
        worst_time: The step in which the room is furthest below the set temperature, or coldest if the run tells none.
        room_in_celsius: The indoor air temperature.
        set_temp_in_celsius: The heating set temperature the room is compared with, or None if the run tells none.
        outdoor_in_celsius: The outdoor temperature or None.
        heating_season: 1 in the heating season and 0 outside it, or None.
    """

    LENGTH: ClassVar[pd.Timedelta] = pd.Timedelta(hours=72)
    BEFORE: ClassVar[pd.Timedelta] = pd.Timedelta(hours=36)

    window: ZoomWindow
    worst_time: pd.Timestamp
    room_in_celsius: pd.Series
    set_temp_in_celsius: Optional[pd.Series]
    outdoor_in_celsius: Optional[pd.Series]
    heating_season: Optional[pd.Series]

    @classmethod
    def from_results(cls, results: pd.DataFrame) -> Tuple[Optional["RoomZoom"], str]:
        """Find the worst step of the room.

        The set temperature is the one the building's comfort KPIs compare with: that of the step, so that a night setback
        counts, but not more than the configured one, since a room that misses a raise for surplus electricity is not
        cold. Example: configured 20 °C are 16 °C in a setback of 4 K and 20 °C in a raise of 2 K.

        Args:
            results: The result columns of the run.

        Returns:
            The panel and an empty text, or None and what the run lacks.

        Raises:
            ValueError: If a value is not finite.
        """
        room = get_indoor_air_temp_in_celsius(results)
        if room is None:
            return None, "no building that publishes its room temperature"
        set_temps = {
            name: series
            for name in ("SetHeatingTemperatureOfStepInCelsius", "SetHeatingTemperatureInCelsius")
            if (series := first_series(results, field_names=(name,), units=("°C",))) is not None
        }
        outdoor, season = get_outdoor_temp_in_celsius(results), get_heating_season(results)
        refuse_not_finite({"TemperatureIndoorAir": room, "TemperatureOutside": outdoor, "HeatingSeason": season, **set_temps})
        set_temp = pd.concat(list(set_temps.values()), axis=1).min(axis=1) if set_temps else None
        worst_time = pd.Timestamp((room if set_temp is None else room - set_temp).idxmin())
        window = ZoomWindow.from_index(pd.DatetimeIndex(results.index), worst_time - cls.BEFORE, cls.LENGTH)
        panel = cls(
            window=window,
            worst_time=worst_time,
            room_in_celsius=window.cut(room),
            set_temp_in_celsius=window.cut_if_present(set_temp),
            outdoor_in_celsius=window.cut_if_present(outdoor),
            heating_season=window.cut_if_present(season),
        )
        return panel, ""

    @property
    def title(self) -> str:
        """Return what the worst step is, for example ``"Room: 13.7 °C on Sep 28 06:45, 6.3 K below its heating set temperature"``."""
        room = float(self.room_in_celsius.loc[self.worst_time])
        text = f"Room: {room:.1f} °C on {self.worst_time:%b %d %H:%M}, "
        if self.set_temp_in_celsius is None:
            return text + "its lowest temperature"
        above = room - float(self.set_temp_in_celsius.loc[self.worst_time])
        return text + f"{abs(above):.1f} K {'below' if above < 0.0 else 'above'} its heating set temperature"

    def draw(self, ax: Axes) -> List[Axes]:
        """Draw the temperatures and the time outside the heating season; return the axes with a legend."""
        ax.plot(self.room_in_celsius.index, self.room_in_celsius, color=ZoomStyle.ROOM, lw=2.0, label="Room")
        ax.plot([self.worst_time], [self.room_in_celsius.loc[self.worst_time]], ls="none", marker="o", ms=7.0, color=ZoomStyle.WORST, label="Worst step")
        if self.outdoor_in_celsius is not None:
            ax.plot(self.outdoor_in_celsius.index, self.outdoor_in_celsius, color=ZoomStyle.OUTDOOR, lw=1.3, ls="--", label="Outdoor air")
        if self.set_temp_in_celsius is not None:
            limit = self.set_temp_in_celsius - ComfortKpiNames.UNDERHEATING_TOLERANCE_IN_KELVIN
            label = f"{ComfortKpiNames.UNDERHEATING_TOLERANCE_IN_KELVIN:g} K below the heating set temperature"
            ax.step(limit.index, limit, where="post", color=ZoomStyle.LIMIT, ls=":", lw=1.3, label=label)
        if self.heating_season is not None:
            self.window.shade(ax, self.heating_season < 0.5, color=ZoomStyle.SEASON_OFF, label="Outside the heating season")
        ax.set_ylabel("Temperature [°C]")
        return [ax]


@dataclass(frozen=True)
class ColdestDayZoom:
    """The heat generator on the coldest day, the day before and the day after.

    Attributes:
        window: The time shown.
        day: The calendar day with the lowest mean outdoor temperature.
        mean_outdoor_in_celsius: The mean outdoor temperature of that day.
        generator_label: The name of the generator.
        delivered_in_kw: The heat by what it is for; only what occurs in the window.
        taken_in_kw: What is taken out of the heating circuit, not negative; only what occurs in the window.
        defrost_hours: The time spent defrosting in the window, in h, or None if the run does not tell it.
        temps_in_celsius: The temperatures by name.
    """

    LENGTH: ClassVar[pd.Timedelta] = pd.Timedelta(hours=72)
    BEFORE: ClassVar[pd.Timedelta] = pd.Timedelta(hours=24)

    window: ZoomWindow
    day: pd.Timestamp
    mean_outdoor_in_celsius: float
    generator_label: str
    delivered_in_kw: Dict[str, pd.Series]
    taken_in_kw: Dict[str, pd.Series]
    defrost_hours: Optional[float]
    temps_in_celsius: Dict[str, pd.Series]

    @classmethod
    def from_results(cls, results: pd.DataFrame) -> Tuple[Optional["ColdestDayZoom"], str]:
        """Find the coldest day and read the heat generator's output around it.

        A heat pump publishes for the rooms what is left after defrosting has taken its part, a negative value where it
        takes more than is delivered. The chart shows both parts. Example: 5 kW published with 1 kW for defrosting are 6 kW
        delivered and 1 kW taken; -1 kW with 1 kW for defrosting are nothing delivered and 1 kW taken. What is negative
        beyond defrosting is cooling.

        Args:
            results: The result columns of the run.

        Returns:
            The panel and an empty text, or None and what the run lacks.

        Raises:
            ValueError: If a value is not finite.
        """
        outdoor, generator = get_outdoor_temp_in_celsius(results), get_thermal_generator_series(results)
        lacks = [text for text, found in (("no outdoor temperature", outdoor), ("no heat generator that publishes its output", generator)) if found is None]
        if outdoor is None or generator is None or generator.thermal_total_in_kw is None:
            return None, ", ".join(lacks)
        nothing = pd.Series(0.0, index=results.index)
        defrosting = sum_series(results, field_names=("DefrostHeatFromCircuitInWatt",), power_to_kw=True)
        defrost_time_in_seconds = sum_series(results, field_names=("DefrostTimeInSeconds",), units=("s",))
        rooms = nothing if generator.thermal_sh_in_kw is None else generator.thermal_sh_in_kw
        hot_water = nothing if generator.thermal_dhw_in_kw is None else generator.thermal_dhw_in_kw
        temps = {"Outdoor air": outdoor, "Supply of the emitters": get_emitter_inlet_temp_in_celsius(results), "Room": get_indoor_air_temp_in_celsius(results)}
        heats = {"heat for the rooms": rooms, "heat for the hot water": hot_water, "total heat": generator.thermal_total_in_kw}
        refuse_not_finite({**temps, **heats, "DefrostHeatFromCircuitInWatt": defrosting, "DefrostTimeInSeconds": defrost_time_in_seconds})

        day_text, mean_outdoor = StateStatistics.coldest_day(outdoor.to_numpy(dtype=float), results.index)
        if day_text is None or mean_outdoor is None:
            raise ValueError("The results have no coldest day, since they have no steps.")
        day = pd.Timestamp(day_text)
        window = ZoomWindow.from_index(pd.DatetimeIndex(results.index), day - cls.BEFORE, cls.LENGTH)
        before_defrosting = rooms if defrosting is None else rooms + defrosting
        delivered = {
            "For the rooms": before_defrosting.clip(lower=0.0),
            "For the hot water": hot_water,
            "For the rooms or the hot water": generator.thermal_total_in_kw - rooms - hot_water,
        }
        taken = {"Cooling": (-before_defrosting).clip(lower=0.0)}
        if defrosting is not None:
            taken["Taken for defrosting"] = defrosting
        panel = cls(
            window=window,
            day=day,
            mean_outdoor_in_celsius=mean_outdoor,
            generator_label=generator.label,
            delivered_in_kw=cls._occurring(delivered, window),
            taken_in_kw=cls._occurring(taken, window),
            defrost_hours=None if defrost_time_in_seconds is None else cls.defrost_hours_in(window, defrost_time_in_seconds),
            temps_in_celsius={name: window.cut(series) for name, series in temps.items() if series is not None},
        )
        return panel, ""

    @staticmethod
    def defrost_hours_in(window: ZoomWindow, defrost_time_in_seconds: pd.Series) -> float:
        """Return the time spent defrosting in the window, in h.

        Args:
            window: The time shown.
            defrost_time_in_seconds: The time spent defrosting from the start of the run to the end of each step.

        Returns:
            The hours. Example: 3600 s before the window and 10800 s at its end are 2 h.
        """
        before = defrost_time_in_seconds[defrost_time_in_seconds.index < window.start]
        return float(window.cut(defrost_time_in_seconds).iloc[-1] - (before.iloc[-1] if len(before) else 0.0)) / 3600.0

    @staticmethod
    def _occurring(powers_in_kw: Dict[str, pd.Series], window: ZoomWindow) -> Dict[str, pd.Series]:
        """Return the powers in the window without those that are never more than a rounding error."""
        cut = {name: window.cut(power) for name, power in powers_in_kw.items()}
        return {name: power for name, power in cut.items() if (power > HeatPumpOperation.ROUNDING_ERROR_IN_KW).any()}

    @property
    def title(self) -> str:
        """Return the day and its temperature, for example ``"Heat pump on the coldest day: Jan 03 with -4.9 °C on average"``."""
        return f"{self.generator_label.capitalize()} on the coldest day: {self.day:%b %d} with {self.mean_outdoor_in_celsius:.1f} °C on average"

    def draw(self, ax: Axes) -> List[Axes]:
        """Draw the powers on the left axis and the temperatures on the right one; return the axes with a legend."""
        for powers_in_kw, sign in ((self.delivered_in_kw, 1.0), (self.taken_in_kw, -1.0)):
            height = pd.Series(0.0, index=next(iter(self.temps_in_celsius.values())).index)
            for name, power in powers_in_kw.items():
                hours = f" ({self.defrost_hours:.1f} h)" if name == "Taken for defrosting" and self.defrost_hours is not None else ""
                self.window.draw_steps(ax, height, height + sign * power, color=ZoomStyle.POWERS[name], label=name + hours)
                height = height + sign * power
        ax.axhline(0.0, color="#90a4ae", lw=0.8)
        ax.set_ylabel(f"Heat of the {self.generator_label.lower()} [kW]")
        right = ax.twinx()
        for name, temp in self.temps_in_celsius.items():
            color, line = ZoomStyle.TEMPERATURES[name]
            right.plot(temp.index, temp, color=color, ls=line, lw=1.5, label=name)
        right.set_ylabel("Temperature [°C]")
        return [ax, right]


@dataclass(frozen=True)
class HotWaterZoom:
    """The hot-water tank around the step in which it is coldest.

    Attributes:
        window: The time shown.
        worst_time: The step in which the tank is coldest.
        tank_in_celsius: The temperature of the tank.
        drawn_in_liter: The warm water drawn in each step, or None.
        unmet_in_watt_hour: The heat the tank could not give to the warm water drawn, by step, or None.
        timestep_in_hours: The step length in hours.
    """

    LENGTH: ClassVar[pd.Timedelta] = pd.Timedelta(hours=48)
    BEFORE: ClassVar[pd.Timedelta] = pd.Timedelta(hours=18)

    window: ZoomWindow
    worst_time: pd.Timestamp
    tank_in_celsius: pd.Series
    drawn_in_liter: Optional[pd.Series]
    unmet_in_watt_hour: Optional[pd.Series]
    timestep_in_hours: float

    @classmethod
    def from_results(cls, results: pd.DataFrame) -> Tuple[Optional["HotWaterZoom"], str]:
        """Find the step in which the tank is coldest.

        Args:
            results: The result columns of the run.

        Returns:
            The panel and an empty text, or None and what the run lacks.

        Raises:
            ValueError: If a value is not finite.
        """
        tank = get_dhw_tank_temp_in_celsius(results)
        if tank is None:
            return None, "no hot-water tank that publishes its temperature"
        drawn, unmet = get_dhw_draw_in_liter(results), get_dhw_unmet_in_wh(results)
        refuse_not_finite({str(tank.name): tank, "WaterConsumption": drawn, "ThermalEnergyUnmetDHWInWattHour": unmet})
        worst_time = pd.Timestamp(tank.idxmin())
        index = pd.DatetimeIndex(results.index)
        window = ZoomWindow.from_index(index, worst_time - cls.BEFORE, cls.LENGTH)
        panel = cls(
            window=window,
            worst_time=worst_time,
            tank_in_celsius=window.cut(tank),
            drawn_in_liter=window.cut_if_present(drawn),
            unmet_in_watt_hour=window.cut_if_present(unmet),
            timestep_in_hours=(index[1] - index[0]) / pd.Timedelta(hours=1),
        )
        return panel, ""

    @property
    def title(self) -> str:
        """Return the lowest temperature, for example ``"Hot-water tank: 32.6 °C on Dec 11 08:15, its lowest temperature"``."""
        return f"Hot-water tank: {self.tank_in_celsius.loc[self.worst_time]:.1f} °C on {self.worst_time:%b %d %H:%M}, its lowest temperature"

    def draw(self, ax: Axes) -> List[Axes]:
        """Draw the tank on the left axis, the water drawn on the right one and shade unmet demand; return the axes with a legend."""
        limit = StorageTemperatureThresholds.BELOW_IN_CELSIUS
        ax.plot(self.tank_in_celsius.index, self.tank_in_celsius, color=ZoomStyle.TANK, lw=2.0, label="Tank")
        ax.plot([self.worst_time], [self.tank_in_celsius.loc[self.worst_time]], ls="none", marker="o", ms=7.0, color=ZoomStyle.WORST, label="Worst step")
        ax.axhline(limit, color=ZoomStyle.LIMIT, ls=":", lw=1.3, label=f"Too cold for a warm tap below {limit:g} °C")
        ax.set_ylabel("Temperature [°C]")
        if self.unmet_in_watt_hour is not None:
            is_unmet = self.unmet_in_watt_hour / 1000.0 / self.timestep_in_hours > HeatPumpOperation.ROUNDING_ERROR_IN_KW
            label = f"Water colder than asked for ({self.unmet_in_watt_hour.sum() / 1000.0:.2f} kWh missing)"
            self.window.shade(ax, is_unmet, color=ZoomStyle.WORST, label=label)
        if self.drawn_in_liter is None:
            return [ax]
        right = ax.twinx()
        self.window.draw_steps(right, 0.0 * self.drawn_in_liter, self.drawn_in_liter, color=ZoomStyle.DRAWN, label="Warm water drawn")
        right.set_ylim(bottom=0.0)
        # The tank's curve lies above the water drawn, which would hide its lowest point.
        ax.set_zorder(right.get_zorder() + 1.0)
        ax.patch.set_visible(False)
        right.set_ylabel(f"Warm water drawn [L per {self.timestep_in_hours * 60.0:g} min]")
        return [ax, right]


Zoom = Union[RoomZoom, ColdestDayZoom, HotWaterZoom]


def draw_worst_case_zooms(panels: List[Zoom]) -> Figure:
    """Draw the panels below each other.

    Args:
        panels: The panels, at least one.

    Returns:
        The figure.
    """
    fig = create_figure((15.0, 0.6 + 3.6 * len(panels)))
    fig.suptitle("The Worst Days of the Run", fontsize=13.0, fontweight="bold")
    for ax, panel in zip(fig.subplots(len(panels), 1, squeeze=False)[:, 0], panels, strict=True):
        entries = [source.get_legend_handles_labels() for source in panel.draw(ax)]
        handles, labels = [handle for handles, _ in entries for handle in handles], [label for _, labels in entries for label in labels]
        ax.legend(handles, labels, loc="upper left", bbox_to_anchor=(1.05, 1.0), borderaxespad=0.0, fontsize=8.5)
        ax.set_title(f"{panel.title} ({panel.window})")
        ax.set_xlim(panel.window.start, panel.window.end)
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%b %d\n%H:%M"))
        ax.grid(True)
    return fig


def render_worst_case_zooms(context: OverviewChartContext) -> OverviewChartResult:
    """Write the worst days of the room, the heat generator and the hot-water tank, or say why they are left out."""
    if len(context.results) < 2:
        reason = f"Requires at least 2 steps (got {len(context.results)})."
        return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, skipped_reason=reason)
    found = [kind.from_results(context.results) for kind in (RoomZoom, ColdestDayZoom, HotWaterZoom)]
    panels = [panel for panel, _ in found if panel is not None]
    if not panels:
        reason = f"The run has {', '.join(lacks for _, lacks in found)}."
        return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, skipped_reason=reason)
    with overview_style():
        fig = draw_worst_case_zooms(panels)
        paths = save_figure(fig, context.output_dir, CHART_STEM, formats=context.formats, dpi=context.dpi)
    return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, paths=paths)
