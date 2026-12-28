"""What the heat pump or the boiler does over the run, and how often it switches (Chart 11).

Four panels for each heat pump and each boiler:

- its operating mode in every step, one column per day; only for runs of at least 28 whole days that begin at midnight,
- the two days with the most starts, with everything it does at the same time in a lane of its own,
- how long it runs for what, by month,
- how often it starts and switches, by month.

The other charts show how long the single runs of a heat pump are and what it does on the coldest day; this one shows when
in the year it does what and when it switches often. Everything is read from what the devices publish. A step can be longer
than a run, so the times are the published shares of the steps, and the starts are the published ones and not changes from
step to step.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import ClassVar, Dict, Final, List, Optional, Tuple, Union

import matplotlib.dates as mdates
import numpy as np
import pandas as pd
from matplotlib.axes import Axes
from matplotlib.colors import to_rgb
from matplotlib.figure import Figure
from matplotlib.patches import Patch
from matplotlib.ticker import MaxNLocator

from hisim import log
from hisim.contracts.compressor_running_time import CompressorRunningTime
from hisim.postprocessing.overview_charts.columns import EnergyManagerRaiseOutputs, refuse_not_finite
from hisim.postprocessing.overview_charts.common import (
    MIN_DAYS_FOR_CARPET,
    CarpetGrid,
    OverviewChartContext,
    OverviewChartResult,
    create_figure,
    find_columns,
    first_series,
    get_heating_season,
    months_of_run,
    overview_style,
    parse_column_name,
    reshape_to_carpet,
    save_figure,
)
from hisim.postprocessing.overview_charts.cycling_hydronics import CompressorSteps
from hisim.postprocessing.overview_charts.hp_operating_map import HeatPumpOperation
from hisim.postprocessing.overview_charts.sync_carpets import style_carpet_axis
from hisim.postprocessing.overview_charts.worst_case_zooms import ZoomWindow

CHART_ID: Final[str] = "state_timeline"
CHART_STEM: Final[str] = "overview_11_controller_state_timeline"


class LabelledColor(Enum):
    """Something the chart shows, with its name in the legend and its colour."""

    @property
    def label(self) -> str:
        """Return the name in the legend."""
        return str(self.value[0])

    @property
    def color(self) -> str:
        """Return the colour."""
        return str(self.value[1])


class Mode(LabelledColor):
    """The operating mode of a step; a step has exactly one."""

    OFF_OUTSIDE_SEASON = ("Off, outside the heating season", "#f5f7f8")
    OFF = ("Off", "#cfd8dc")
    ROOMS = ("For the rooms", "#ef6c00")
    ROOMS_RAISED = ("For the rooms, set temperature raised", "#ffca28")
    HOT_WATER = ("For the hot water", "#00897b")
    HOT_WATER_RAISED = ("For the hot water, set temperature raised", "#7e57c2")
    COOLING = ("Cooling", "#4dd0e1")


class Activity(LabelledColor):
    """What a device does for a part of a step; it can do several of them in one step."""

    ROOMS = ("For the rooms", "#ef6c00")
    HOT_WATER = ("For the hot water", "#00897b")
    COOLING = ("Cooling", "#4dd0e1")
    DEFROSTING = ("Defrosting", "#0288d1")


class Marker(LabelledColor):
    """What holds in a step, without a published duration."""

    ROD = ("Backup rod helps", "#d32f2f")
    ROOMS_RAISED = ("Rooms: set temp. raised", "#ffca28")
    HOT_WATER_RAISED = ("Hot water: set temp. raised", "#7e57c2")
    STARTS = ("Starts", "#263238")


class Switch(LabelledColor):
    """What the device counts when it switches."""

    STARTS = ("Starts", "#263238")
    TO_ROOMS = ("Changes to the rooms, with starts for them", "#ef6c00")
    TO_HOT_WATER = ("Changes to the hot water", "#00897b")
    DEFROSTS = ("Defrosting events", "#0288d1")


@dataclass(frozen=True)
class EnergyManagerRaises:
    """The steps in which the energy manager raises a set temperature to use surplus electricity.

    Attributes:
        for_the_rooms: True where it raises that of the space-heating storage or that of the rooms.
        for_the_hot_water: True where it raises that of the hot-water storage.
    """

    for_the_rooms: np.ndarray
    for_the_hot_water: np.ndarray

    @classmethod
    def from_context(cls, context: OverviewChartContext) -> "EnergyManagerRaises":
        """Read the raises; a run without an energy manager has none.

        Raises:
            ValueError: If a value is not finite.
        """

        def is_raised(*field_names: str) -> np.ndarray:
            raises_in_kelvin = {name: first_series(context.results, field_names=(name,)) for name in field_names}
            refuse_not_finite(raises_in_kelvin)
            raised = np.zeros(len(context.results), dtype=bool)
            for raise_in_kelvin in raises_in_kelvin.values():
                if raise_in_kelvin is not None:
                    raised |= raise_in_kelvin.to_numpy(dtype=float) > 0.0
            return raised

        return cls(
            for_the_rooms=is_raised(EnergyManagerRaiseOutputs.SPACE_HEATING_STORAGE, EnergyManagerRaiseOutputs.ROOMS),
            for_the_hot_water=is_raised(EnergyManagerRaiseOutputs.HOT_WATER_STORAGE),
        )


@dataclass(frozen=True)
class DeviceTimeline:
    """What one heat pump or boiler does in every step.

    Attributes:
        label: What it is and its name in the results, for example ``"Heat pump (heating-HeatPump)"``.
        times: The start of each step.
        modes: The mode of each step.
        shares: The share of each step, from 0 to 1, it spends on what it does in the run.
        markers: The steps in which something else holds that occurs in the run.
        switches: How often it switches in each step, for everything it counts; the starts are always there.
    """

    label: str
    times: pd.DatetimeIndex
    modes: np.ndarray
    shares: Dict[Activity, np.ndarray]
    markers: Dict[Marker, np.ndarray]
    switches: Dict[Switch, np.ndarray]

    @classmethod
    def all_of_run(cls, context: OverviewChartContext) -> Tuple[List["DeviceTimeline"], str]:
        """Read every heat pump and boiler that runs at least once.

        Args:
            context: The results of the run.

        Returns:
            The devices, and what the run has instead if there is none.

        Raises:
            ValueError: If a value is not finite, if a device lacks an output that tells what it does, or if a heat pump has a
                mode without a name.
        """
        heat_pumps = CompressorSteps.names_of_heat_pumps(context)
        boilers = [parse_column_name(column).component_name for column in find_columns(context.results, field_names=("ActualControlSignalShAsFraction",))]
        if not heat_pumps and not boilers:
            return [], "no heat pump and no boiler that publishes what it does in each step"
        devices = [cls.of_heat_pump(context, name) for name in heat_pumps] + [cls.of_boiler(context, name) for name in boilers]
        return [device for device in devices if device.shares], f"only devices that never run: {', '.join(device.label for device in devices)}"

    @classmethod
    def of_heat_pump(cls, context: OverviewChartContext, name: str) -> "DeviceTimeline":
        """Read one heat pump.

        A long step can hold a hot-water charge and cooling after it. Its mode is then the hot water, and the time for
        cooling is the ratio the heat pump publishes for the rooms' circuit, which is above 0 in such a step only if it cools.

        Args:
            context: The results of the run.
            name: The name of the heat pump.

        Returns:
            What it does.

        Raises:
            ValueError: If a value is not finite, if an output is missing, or if a mode has no name.
        """
        steps = CompressorSteps.from_context(context, name)
        state = steps.on_off_state
        rooms, hot_water, cooling, off = (
            state == value
            for value in (
                CompressorRunningTime.SPACE_HEATING_STATE,
                CompressorRunningTime.HOT_WATER_STATE,
                CompressorRunningTime.COOLING_STATE,
                CompressorRunningTime.OFF_STATE,
            )
        )
        if not (rooms | hot_water | cooling | off).all():
            raise ValueError(f"The heat pump {name!r} publishes an operating mode without a name, among {np.unique(state).tolist()}.")
        rod = cls._required(context, name, "ElectricalInputPowerHeatingRod", power_to_kw=True)
        defrosting_in_seconds = np.diff(cls._required(context, name, "DefrostTimeInSeconds"), prepend=0.0)
        raises = EnergyManagerRaises.from_context(context)
        modes = cls._modes_of(context, rooms=rooms, hot_water=hot_water, raises=raises)
        modes[cooling] = Mode.COOLING
        counters = {Switch.STARTS: steps.counter_on_off, Switch.DEFROSTS: cls._required(context, name, "DefrostEvents")}
        # A heat pump that heats no hot water does not publish these counters.
        for switch, field in ((Switch.TO_ROOMS, "CounterSwitchToSH"), (Switch.TO_HOT_WATER, "CounterSwitchToDHW")):
            if find_columns(context.results, field_names=(field,), component_names=(name,)):
                counters[switch] = cls._required(context, name, field)
        return cls._with_what_occurs(
            label=f"Heat pump ({name})",
            context=context,
            modes=modes,
            shares={
                Activity.ROOMS: np.where(rooms, steps.heating_share, 0.0),
                Activity.HOT_WATER: np.where(hot_water, steps.heating_share, 0.0),
                Activity.COOLING: np.where(cooling | hot_water, steps.space_heating_ratio, 0.0),
                Activity.DEFROSTING: defrosting_in_seconds / context.timestep_in_seconds,
            },
            markers={
                Marker.ROD: rod > HeatPumpOperation.ROUNDING_ERROR_IN_KW,
                Marker.ROOMS_RAISED: raises.for_the_rooms,
                Marker.HOT_WATER_RAISED: raises.for_the_hot_water,
            },
            # As in the KPI of the starts, a start in the first step has no step before it and is not counted.
            switches={switch: np.diff(counter, prepend=counter[0]) for switch, counter in counters.items()},
        )

    @classmethod
    def of_boiler(cls, context: OverviewChartContext, name: str) -> "DeviceTimeline":
        """Read one boiler.

        A long step can hold a hot-water charge and heating for the rooms after it. Its mode is then the hot water, and the
        burner's time is divided like the two published ratios. Example: 600 s with a ratio of 0.5 for the hot water and
        0.25 for the rooms are 400 s and 200 s.

        Args:
            context: The results of the run.
            name: The name of the boiler.

        Returns:
            What it does.

        Raises:
            ValueError: If a value is not finite or if an output is missing.
        """
        running_share = cls._required(context, name, "OperatingTimeInSeconds") / context.timestep_in_seconds
        rooms_ratio, hot_water_ratio = (cls._required(context, name, field) for field in ("ActualPartLoadRatioSh", "ActualPartLoadRatioDhw"))
        both = rooms_ratio + hot_water_ratio
        share_per_ratio = np.divide(running_share, both, out=np.zeros_like(both), where=both > 0.0)
        never = np.zeros(len(both), dtype=bool)
        return cls._with_what_occurs(
            label=f"Boiler ({name})",
            context=context,
            modes=cls._modes_of(
                context,
                rooms=(rooms_ratio > 0.0) & (hot_water_ratio == 0.0),
                hot_water=hot_water_ratio > 0.0,
                raises=EnergyManagerRaises(for_the_rooms=never, for_the_hot_water=never),
            ),
            shares={Activity.ROOMS: share_per_ratio * rooms_ratio, Activity.HOT_WATER: share_per_ratio * hot_water_ratio},
            markers={},
            switches={Switch.STARTS: cls._required(context, name, "NumberOfStarts")},
        )

    @staticmethod
    def _required(context: OverviewChartContext, name: str, field: str, *, power_to_kw: bool = False) -> np.ndarray:
        """Return an output every such device publishes; a missing one or a value that is not finite raises ``ValueError``."""
        series = first_series(context.results, field_names=(field,), component_names=(name,), power_to_kw=power_to_kw)
        if series is None:
            raise ValueError(f"The device {name!r} publishes no {field}.")
        refuse_not_finite({str(series.name): series})
        return np.asarray(series, dtype=float)

    @staticmethod
    def _modes_of(context: OverviewChartContext, *, rooms: np.ndarray, hot_water: np.ndarray, raises: EnergyManagerRaises) -> np.ndarray:
        """Return the mode of each step from the steps that heat; the others are off, in or outside the heating season if the run tells it."""
        season = get_heating_season(context.results)
        refuse_not_finite({"HeatingSeason": season})
        modes = np.full(len(rooms), Mode.OFF, dtype=object)
        if season is not None:
            modes[season.to_numpy(dtype=float) == 0.0] = Mode.OFF_OUTSIDE_SEASON
        modes[rooms] = Mode.ROOMS
        modes[rooms & raises.for_the_rooms] = Mode.ROOMS_RAISED
        modes[hot_water] = Mode.HOT_WATER
        modes[hot_water & raises.for_the_hot_water] = Mode.HOT_WATER_RAISED
        return modes

    @classmethod
    def _with_what_occurs(
        cls,
        *,
        label: str,
        context: OverviewChartContext,
        modes: np.ndarray,
        shares: Dict[Activity, np.ndarray],
        markers: Dict[Marker, np.ndarray],
        switches: Dict[Switch, np.ndarray],
    ) -> "DeviceTimeline":
        """Return the timeline without what never occurs in the run, except the starts, whose number is told also if it is 0."""
        return cls(
            label=label,
            times=pd.DatetimeIndex(context.results.index),
            modes=modes,
            shares={activity: share for activity, share in shares.items() if (share > 0.0).any()},
            markers={marker: holds for marker, holds in markers.items() if holds.any()},
            switches={switch: number for switch, number in switches.items() if switch is Switch.STARTS or (number > 0.0).any()},
        )

    @property
    def step_length(self) -> pd.Timedelta:
        """Return the length of a step."""
        return pd.Timedelta(self.times[1] - self.times[0])

    def hours_of(self, activity: Activity) -> np.ndarray:
        """Return the time spent on one activity in each step, in h."""
        return np.asarray(self.shares[activity] * (self.step_length / pd.Timedelta(hours=1)))

    def by_month(self, values: np.ndarray) -> np.ndarray:
        """Return the sum of a value of each step for every month of the run, for example 2 and 3 for 1, 1 in January and 3 in February."""
        month_of_step, names = months_of_run(self.times)
        return np.bincount(month_of_step, weights=values, minlength=len(names))


@dataclass(frozen=True)
class CarpetPanel:
    """The operating mode of every step, one column per day."""

    HEIGHT_IN_INCHES: ClassVar[float] = 3.6
    #: The most rows of the picture, about two dots each at the resolution of the charts.
    MOST_ROWS: ClassVar[int] = 480

    device: DeviceTimeline
    carpet: CarpetGrid

    @classmethod
    def from_device(cls, device: DeviceTimeline, context: OverviewChartContext) -> Optional["CarpetPanel"]:
        """Return the panel, or None for a run that is too short or has no whole days, which the log then says."""
        order = {mode: position for position, mode in enumerate(Mode)}
        positions = pd.Series([float(order[mode]) for mode in device.modes], index=device.times)
        carpet = reshape_to_carpet(positions, context.steps_per_day) if context.number_of_days >= MIN_DAYS_FOR_CARPET else None
        if carpet is None:
            log.information(
                f"Overview chart '{CHART_ID}': the modes of every step are left out, "
                f"since the run is not at least {MIN_DAYS_FOR_CARPET} whole days that begin at midnight."
            )
            return None
        return cls(device=device, carpet=carpet)

    @classmethod
    def picture(cls, positions_of_modes: np.ndarray) -> np.ndarray:
        """Return the colour of each cell of the picture, with neighbouring steps of a day mixed where there are more than it can show.

        Example: 1440 steps of a day are 480 rows, and one minute of hot water in three gives a third of its colour.

        Args:
            positions_of_modes: The position of the mode of each step in :class:`Mode`, with a row for each step of the day and
                a column for each day.

        Returns:
            Red, green and blue from 0 to 1 by row and day.
        """
        steps_per_day, days = positions_of_modes.shape
        rows = max(number for number in range(1, cls.MOST_ROWS + 1) if steps_per_day % number == 0)
        color_of_step = np.array([to_rgb(mode.color) for mode in Mode])[positions_of_modes.astype(int)]
        return np.asarray(color_of_step.reshape(rows, steps_per_day // rows, days, 3).mean(axis=1))

    def draw(self, ax: Axes) -> None:
        """Draw the modes."""
        steps_per_day, days = self.carpet.matrix.shape
        extent = (-0.5, days - 0.5, -0.5, steps_per_day - 0.5)
        ax.imshow(self.picture(self.carpet.matrix), aspect="auto", origin="lower", interpolation="nearest", extent=extent)
        style_carpet_axis(ax, self.carpet, f"{self.device.label}: its operating mode in every step", show_xticks=True)
        occurring = set(self.device.modes)
        handles = [Patch(facecolor=mode.color, edgecolor="#455a64", lw=0.5, label=mode.label) for mode in Mode if mode in occurring]
        ax.legend(handles=handles, loc="upper left", bbox_to_anchor=(1.01, 1.0), borderaxespad=0.0, fontsize=8.5)


@dataclass(frozen=True)
class BusiestDaysPanel:
    """What the device does in the two days with the most starts.

    Attributes:
        device: The device.
        window: The time shown.
    """

    HEIGHT_IN_INCHES: ClassVar[float] = 3.2
    LENGTH: ClassVar[pd.Timedelta] = pd.Timedelta(hours=48)
    #: The height of a lane that is filled for a whole step; the distance of two lanes is 1.
    LANE_HEIGHT: ClassVar[float] = 0.8

    device: DeviceTimeline
    window: ZoomWindow

    @classmethod
    def from_device(cls, device: DeviceTimeline) -> "BusiestDaysPanel":
        """Find the two days with the most starts, the first ones of several.

        Every day of the run can be the first of the two; the last two days before the end of the run are looked at too if
        the run does not end with a whole day.
        """
        windows = [ZoomWindow.from_index(device.times, start, cls.LENGTH) for start in pd.date_range(device.times[0], device.times[-1], freq="D")]
        return cls(device=device, window=max(windows, key=lambda window: cls.number_of_starts(device, window)))

    @staticmethod
    def number_of_starts(device: DeviceTimeline, window: ZoomWindow) -> float:
        """Return the starts in a window; a boiler estimates fractions of starts in long steps."""
        first, end = device.times.searchsorted(pd.DatetimeIndex([window.start, window.end]))
        return float(device.switches[Switch.STARTS][first:end].sum())

    @property
    def title(self) -> str:
        """Return the number of starts, for example ``"Heat pump (HeatPump): 10 starts in 48 h from 2021-10-09 00:00, the most of any two days"``."""
        is_whole_run = self.window.start == self.device.times[0] and self.window.end == self.device.times[-1] + self.device.step_length
        which = "the whole run" if is_whole_run else "the most of any two days"
        return f"{self.device.label}: {self.number_of_starts(self.device, self.window):.0f} starts in {self.window}, {which}"

    def draw(self, ax: Axes) -> None:
        """Draw a lane for everything that occurs in the window, filled up to the share of the step, and one for the starts."""
        starts = self.device.switches[Switch.STARTS] > 0.0
        everything: List[Tuple[Union[Activity, Marker], np.ndarray]] = [*self.device.shares.items(), *self.device.markers.items(), (Marker.STARTS, starts)]
        lanes: Dict[Union[Activity, Marker], pd.Series] = {}
        for lane, values in everything:
            shown = self.window.cut(pd.Series(values.astype(float), index=self.device.times))
            if lane is Marker.STARTS or (shown > 0.0).any():
                lanes[lane] = shown
        for position, (lane, shown) in enumerate(lanes.items()):
            if lane is Marker.STARTS:
                times = shown.index[shown > 0.0]
                ax.plot(times, np.full(len(times), position + self.LANE_HEIGHT / 2.0), ls="none", marker="|", ms=12.0, mew=1.6, color=lane.color)
            else:
                bottom = pd.Series(float(position), index=shown.index)
                self.window.draw_steps(ax, bottom, bottom + self.LANE_HEIGHT * shown, color=lane.color, label=lane.label)
            ax.axhline(position, color="#b0bec5", lw=0.6)
        ax.set_yticks([position + self.LANE_HEIGHT / 2.0 for position in range(len(lanes))], labels=[lane.label for lane in lanes])
        ax.set_ylim(-0.15, len(lanes))
        ax.set_xlim(self.window.start, self.window.end)
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%b %d\n%H:%M"))
        ax.grid(True, axis="x")
        ax.set_axisbelow(True)
        ax.set_title(f"{self.title} (height of a bar: share of the step)", loc="left")


@dataclass(frozen=True)
class RunningTimePanel:
    """How long the device runs for what, by month."""

    HEIGHT_IN_INCHES: ClassVar[float] = 3.4

    device: DeviceTimeline

    def draw(self, ax: Axes) -> None:
        """Draw the hours for the rooms, the hot water and cooling on top of each other and those of defrosting as a line."""
        _, names = months_of_run(self.device.times)
        months = np.arange(len(names))
        top, total_in_hours = np.zeros(len(names)), 0.0
        for activity in self.device.shares:
            hours = self.device.by_month(self.device.hours_of(activity))
            label = f"{activity.label} ({hours.sum():,.0f} h)"
            if activity is Activity.DEFROSTING:
                ax.plot(months, hours, color=activity.color, marker="o", ms=4.0, lw=1.6, label=label)
            else:
                ax.bar(months, hours, bottom=top, color=activity.color, width=0.7, label=label)
                top, total_in_hours = top + hours, total_in_hours + hours.sum()
        length_in_hours = len(self.device.times) * (self.device.step_length / pd.Timedelta(hours=1))
        ax.set_title(f"{self.device.label}: runs {total_in_hours:,.0f} h, {100.0 * total_in_hours / length_in_hours:.0f} % of the time", loc="left")
        ax.set_ylabel("Running time [h per month]")
        style_months(ax, names)


@dataclass(frozen=True)
class SwitchesPanel:
    """How often the device starts and switches, by month."""

    HEIGHT_IN_INCHES: ClassVar[float] = RunningTimePanel.HEIGHT_IN_INCHES
    #: The width of all bars of a month together; the distance of two months is 1.
    WIDTH: ClassVar[float] = 0.8

    device: DeviceTimeline

    def draw(self, ax: Axes) -> None:
        """Draw a bar for everything the device counts beside each other for each month."""
        _, names = months_of_run(self.device.times)
        width = self.WIDTH / len(self.device.switches)
        for position, (switch, number_in_step) in enumerate(self.device.switches.items()):
            offset = (position + 0.5) * width - self.WIDTH / 2.0
            label = f"{switch.label} ({number_in_step.sum():,.0f})"
            ax.bar(np.arange(len(names)) + offset, self.device.by_month(number_in_step), width=width, color=switch.color, label=label)
        starts = self.device.switches[Switch.STARTS].sum()
        per_day = starts / (len(self.device.times) * (self.device.step_length / pd.Timedelta(days=1)))
        ax.set_title(f"{self.device.label}: {starts:,.0f} starts, {per_day:.1f} a day", loc="left")
        ax.set_ylabel("Number per month")
        ax.yaxis.set_major_locator(MaxNLocator(integer=True))
        style_months(ax, names)


def style_months(ax: Axes, names: List[str]) -> None:
    """Name the months on the horizontal axis and place the legend above the bars.

    Args:
        ax: The panel, with the first month at 0 and the others at a distance of 1.
        names: The names of the months.
    """
    ax.set_xticks(range(len(names)), labels=names, rotation=45 if len(names) > 12 else 0)
    ax.margins(y=0.4)
    ax.set_ylim(bottom=0.0)
    ax.legend(loc="upper left", fontsize=8.0, ncol=2)
    ax.grid(True, axis="y")
    ax.set_axisbelow(True)


Panel = Union[CarpetPanel, BusiestDaysPanel, RunningTimePanel, SwitchesPanel]


def rows_of(device: DeviceTimeline, context: OverviewChartContext) -> List[List[Panel]]:
    """Return the panels of one device, row by row from the top; without the carpet where the run is too short for it."""
    carpet = CarpetPanel.from_device(device, context)
    rows: List[List[Panel]] = [] if carpet is None else [[carpet]]
    return [*rows, [BusiestDaysPanel.from_device(device)], [RunningTimePanel(device), SwitchesPanel(device)]]


def draw_state_timeline(rows: List[List[Panel]]) -> Figure:
    """Draw the rows of panels below each other, the panels of a row with the same width.

    Args:
        rows: The panels, at least one row with at least one.

    Returns:
        The figure.
    """
    heights_in_inches = [row[0].HEIGHT_IN_INCHES for row in rows]
    fig = create_figure((15.0, sum(heights_in_inches)))
    grid = fig.add_gridspec(len(rows), 1, height_ratios=heights_in_inches)
    for row, panels in enumerate(rows):
        cells = grid[row].subgridspec(1, len(panels))
        for column, panel in enumerate(panels):
            panel.draw(fig.add_subplot(cells[0, column]))
    return fig


def render_state_timeline(context: OverviewChartContext) -> OverviewChartResult:
    """Write what the heat pumps and boilers do over the run, or say why the chart is left out."""
    if len(context.results) < 2:
        reason = f"Requires at least 2 steps (got {len(context.results)})."
        return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, skipped_reason=reason)
    devices, instead = DeviceTimeline.all_of_run(context)
    if not devices:
        return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, skipped_reason=f"The run has {instead}.")
    with overview_style():
        fig = draw_state_timeline([row for device in devices for row in rows_of(device, context)])
        paths = save_figure(fig, context.output_dir, CHART_STEM, formats=context.formats, dpi=context.dpi)
    return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, paths=paths)
