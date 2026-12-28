"""Calendar of the daily grid exchange and the daily warm water use (Chart 05).

Each day is one cell: a column is a week, a row a weekday. Holidays show as blocks, weekends as rows, and the grid panel
shows from when to when the house exports more than it imports. Lines separate the months.

The exchange with the grid and the warm water each have a panel. A house that has only one of the two gets the chart with
one panel. A panel whose values are all zero is drawn as well, since its title says so.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar, Final, List, Optional, Tuple

import numpy as np
import pandas as pd
from matplotlib.axes import Axes
from matplotlib.figure import Figure

from hisim.postprocessing.overview_charts.common import (
    MIN_DAYS_FOR_CALENDAR,
    OverviewChartContext,
    OverviewChartResult,
    create_figure,
    get_dhw_draw_in_liter,
    get_signed_net_grid_in_kw,
    overview_style,
    reshape_to_carpet,
    save_figure,
)

CHART_ID: Final[str] = "calendar_heatmap"
CHART_STEM: Final[str] = "overview_05_calendar_heatmaps"


def daily_sums(per_step: pd.Series, steps_per_day: int, source: str) -> pd.Series:
    """Add up the steps of each day.

    Args:
        per_step: An amount per step, over whole days that begin at midnight.
        steps_per_day: The number of steps per day.
        source: What the values are, for the error message.

    Returns:
        One sum per day, indexed by the day.

    Raises:
        ValueError: If a value is not finite; the message names the source.
    """
    values = per_step.to_numpy(dtype=float)
    if not np.isfinite(values).all():
        raise ValueError(f"The results have values that are not finite in {source}.")
    return pd.Series(values.reshape(-1, steps_per_day).sum(axis=1), index=per_step.index[::steps_per_day])


@dataclass(frozen=True)
class CalendarPanel:
    """One panel: a daily sum and how it is shown.

    Attributes:
        title: What the values are, with the numbers that sum them up.
        scale_label: The label of the colour scale, with the unit.
        colour_map: The name of the Matplotlib colour map.
        per_day: One value for each day, without a gap.
        has_sign: True if the values can be negative; the colour scale then reaches equally far on both sides of zero.
    """

    title: str
    scale_label: str
    colour_map: str
    per_day: pd.Series
    has_sign: bool

    @classmethod
    def of_the_grid(cls, context: OverviewChartContext) -> Optional["CalendarPanel"]:
        """Read the daily export less the daily import, or return None without an electricity meter.

        A day with 10 kWh to the grid and 4 kWh from it counts 6 kWh. The title names the first and the last day with
        more export than import.
        """
        net_export_in_kw = get_signed_net_grid_in_kw(context.results, context.timestep_in_hours)
        if net_export_in_kw is None:
            return None
        per_day = daily_sums(net_export_in_kw * context.timestep_in_hours, context.steps_per_day, "the electricity meter's exchange with the grid")
        export_days = per_day.index[per_day > 0.0]
        title = f"Exchange with the grid. Days with net export: {len(export_days)}"
        if len(export_days):
            title += f", the first {export_days[0].date()}, the last {export_days[-1].date()}"
        return cls(title=title, scale_label="Net export [kWh/day]\n(import negative)", colour_map="RdBu_r", per_day=per_day, has_sign=True)

    @classmethod
    def of_the_warm_water(cls, context: OverviewChartContext) -> Optional["CalendarPanel"]:
        """Read the warm water the household draws per day, or return None if no component publishes it."""
        draw_in_liter = get_dhw_draw_in_liter(context.results)
        if draw_in_liter is None:
            return None
        per_day = daily_sums(draw_in_liter, context.steps_per_day, "WaterConsumption")
        title = f"Warm water drawn, {per_day.sum():,.0f} L in total. Days without any: {np.count_nonzero(per_day == 0.0)}"
        return cls(title=title, scale_label="Warm water [L/day]", colour_map="YlGnBu", per_day=per_day, has_sign=False)

    @property
    def scale(self) -> Tuple[float, float]:
        """Return the ends of the colour scale; it reaches the largest value, or 1 if every value is zero."""
        largest = float(self.per_day.abs().max()) or 1.0
        return (-largest if self.has_sign else 0.0, largest)


class CalendarStyle:
    """The labels and sizes of the chart."""

    #: English like the names of the months; ``calendar.day_abbr`` would follow the language set on the computer.
    WEEKDAYS: ClassVar[Tuple[str, ...]] = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
    #: The width of a week in inches.
    WEEK_WIDTH: ClassVar[float] = 0.27
    #: The width in inches of the names of the weekdays and the colour scale together.
    MARGIN_WIDTH: ClassVar[float] = 1.7
    #: The narrowest figure in inches that holds the titles.
    MIN_WIDTH: ClassVar[float] = 8.0
    PANEL_HEIGHT: ClassVar[float] = 2.4


def draw_calendar(ax: Axes, panel: CalendarPanel) -> None:
    """Draw one value per day, Monday at the top and the first week on the left, with the colour scale beside it.

    Args:
        ax: The axes to draw on.
        panel: The values.

    Raises:
        ValueError: If a day is missing between the first and the last.
    """
    days = reshape_to_carpet(panel.per_day, steps_per_day=1)
    if days is None:
        raise ValueError("A calendar needs one value for each day from the first to the last.")
    first_weekday = days.day_dates[0].weekday()
    places = first_weekday + np.arange(len(panel.per_day))
    weeks = int(places[-1]) // 7 + 1
    cells = np.full((7, weeks), np.nan)
    cells[places % 7, places // 7] = days.matrix[0]
    low, high = panel.scale
    image = ax.imshow(cells, cmap=panel.colour_map, vmin=low, vmax=high)

    ax.set_xticks(np.arange(0.5, weeks - 1), minor=True)
    ax.set_yticks(np.arange(0.5, 6), minor=True)
    ax.grid(which="minor", color="white", linewidth=1.2)
    for start in (*days.month_starts, len(panel.per_day)):
        week, weekday = divmod(first_weekday + start, 7)
        ax.plot([week + 0.5, week + 0.5, week - 0.5, week - 0.5], [-0.5, weekday - 0.5, weekday - 0.5, 6.5], color="#424242", lw=1.0, zorder=3.0)
    ax.set_xlim(-0.5, weeks - 0.5)
    ax.set_ylim(6.5, -0.5)

    ax.set_yticks(range(7), CalendarStyle.WEEKDAYS)
    # The middle of a month on an axis of days, divided into weeks; column i lies from i - 0.5 to i + 0.5.
    ax.set_xticks((first_weekday + np.array(days.month_midpoints) + 0.5) / 7.0 - 0.5, days.month_labels)
    ax.tick_params(which="both", length=0.0)
    ax.set_title(panel.title, loc="left")
    ax.set_anchor("W")
    # The scale is as high as the calendar, half a week beside it and half a week wide, however many weeks there are.
    scale = ax.inset_axes((1.0 + 0.5 / weeks, 0.0, 0.5 / weeks, 1.0))
    ax.figure.colorbar(image, cax=scale).set_label(panel.scale_label)


def draw_calendar_heatmap(panels: List[CalendarPanel]) -> Figure:
    """Draw the panels below each other, each with its colour scale.

    Args:
        panels: The daily sums, at least one.

    Returns:
        The figure.
    """
    width = max(CalendarStyle.MIN_WIDTH, CalendarStyle.MARGIN_WIDTH + CalendarStyle.WEEK_WIDTH * len(panels[0].per_day) / 7.0)
    fig = create_figure((width, 0.5 + CalendarStyle.PANEL_HEIGHT * len(panels)))
    fig.suptitle("Calendar of the Daily Sums (one column per week)", x=0.01, ha="left", fontsize=13.0, fontweight="bold")
    for ax, panel in zip(fig.subplots(len(panels), 1, squeeze=False)[:, 0], panels, strict=True):
        draw_calendar(ax, panel)
    return fig


def render_calendar_heatmap(context: OverviewChartContext) -> OverviewChartResult:
    """Write the calendar of the daily grid exchange and warm water use, or say why it is left out."""
    if context.number_of_days < MIN_DAYS_FOR_CALENDAR:
        reason = f"Requires at least {MIN_DAYS_FOR_CALENDAR} days (got {context.number_of_days:.1f})."
        return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, skipped_reason=reason)
    start = context.results.index[0]
    if start != start.normalize() or len(context.results) % context.steps_per_day:
        reason = "The results are not whole days that begin at midnight."
        return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, skipped_reason=reason)
    candidates = (CalendarPanel.of_the_grid(context), CalendarPanel.of_the_warm_water(context))
    panels = [panel for panel in candidates if panel is not None]
    if not panels:
        reason = "The run has neither an electricity meter nor a component that publishes the warm water drawn."
        return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, skipped_reason=reason)
    with overview_style():
        fig = draw_calendar_heatmap(panels)
        paths = save_figure(fig, context.output_dir, CHART_STEM, formats=context.formats, dpi=context.dpi)
    return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, paths=paths)
