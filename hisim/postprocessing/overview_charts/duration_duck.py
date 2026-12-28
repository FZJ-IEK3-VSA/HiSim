"""Duration curves and typical days of the seasons (Chart 03).

- Duration curves, on the left: the heat output and the electricity of every step, sorted from the highest to the lowest
  value. The curve says for how many hours of the run a power is reached, and its left end is the peak.
- Typical days, on the right: for each season the median over its days and the range that eight of ten days lie in, by
  time of day, of the exchange with the grid and of the house's load. With PV the exchange dips at noon and climbs in the
  evening, which is known as the duck curve.

A curve or a season the run has no values for is left out.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import ClassVar, Dict, Final, List, Mapping, Optional, Tuple

import numpy as np
import pandas as pd
from matplotlib.axes import Axes
from matplotlib.figure import Figure, FigureBase

from hisim import log
from hisim.postprocessing.overview_charts.columns import get_house_load_in_kw
from hisim.postprocessing.overview_charts.common import (
    OverviewChartContext,
    OverviewChartResult,
    create_figure,
    get_building_heat_delivered_in_kw,
    get_grid_export_in_kw,
    get_grid_import_in_kw,
    get_pv_output_in_kw,
    get_signed_net_grid_in_kw,
    get_thermal_generator_series,
    overview_style,
    reshape_to_carpet,
    save_figure,
)

CHART_ID: Final[str] = "duration_duck"
CHART_STEM: Final[str] = "overview_03_duration_and_duck_curves"


@dataclass(frozen=True)
class DailyProfile:
    """The typical day of a season: by step of the day, the values that 10 %, 50 % and 90 % of the days stay below."""

    PERCENTILES: ClassVar[Tuple[float, float, float]] = (10.0, 50.0, 90.0)

    p10_in_kw: np.ndarray
    median_in_kw: np.ndarray
    p90_in_kw: np.ndarray


class Seasons:
    """The seasons of the northern hemisphere, as whole months."""

    #: The name shown in the chart, and the numbers of the months.
    MONTHS_BY_NAME: ClassVar[Mapping[str, Tuple[int, ...]]] = {
        "Winter (Dec to Feb)": (12, 1, 2),
        "Spring (Mar to May)": (3, 4, 5),
        "Summer (Jun to Aug)": (6, 7, 8),
        "Autumn (Sep to Nov)": (9, 10, 11),
    }

    @classmethod
    def daily_profiles(cls, series: pd.Series, steps_per_day: int) -> Dict[str, DailyProfile]:
        """Return the typical day of every season the series has days in.

        Example: 90 days from January 1 on give one profile for the winter from 59 days and one for the spring from 31.

        Args:
            series: The power in kW, indexed by time.
            steps_per_day: The number of steps per day.

        Returns:
            The profiles by the season's name; empty if the series is not made of whole days from midnight on.
        """
        carpet = reshape_to_carpet(series, steps_per_day)
        if carpet is None:
            return {}
        month_of_day = carpet.day_dates.month
        days_by_season = {name: month_of_day.isin(months) for name, months in cls.MONTHS_BY_NAME.items()}
        return {
            name: DailyProfile(*np.percentile(carpet.matrix[:, days], DailyProfile.PERCENTILES, axis=1)) for name, days in days_by_season.items() if days.any()
        }


@dataclass(frozen=True)
class LoadCurves:
    """The powers the chart shows, in kW by step; None for one the run does not publish.

    ``net_import_in_kw`` is what the house takes from the grid minus what it gives. It is positive for an import, so that
    it can be compared with the load above the same axis; the carpets show the same quantity with the opposite sign.
    """

    generator_label: str
    generator_heat_in_kw: Optional[pd.Series]
    building_heat_in_kw: Optional[pd.Series]
    house_load_in_kw: Optional[pd.Series]
    pv_in_kw: Optional[pd.Series]
    grid_import_in_kw: Optional[pd.Series]
    grid_export_in_kw: Optional[pd.Series]
    net_import_in_kw: Optional[pd.Series]

    @classmethod
    def from_results(cls, results: pd.DataFrame, timestep_in_hours: float) -> "LoadCurves":
        """Read the powers from the result columns.

        Args:
            results: The result columns of the run.
            timestep_in_hours: The step length in hours.

        Returns:
            The powers.

        Raises:
            ValueError: If a value is not finite.
        """
        generator = get_thermal_generator_series(results)
        net_export_in_kw = get_signed_net_grid_in_kw(results, timestep_in_hours)
        series = {
            "generator_heat_in_kw": None if generator is None else generator.thermal_total_in_kw,
            "building_heat_in_kw": get_building_heat_delivered_in_kw(results),
            "house_load_in_kw": get_house_load_in_kw(results),
            "pv_in_kw": get_pv_output_in_kw(results),
            "grid_import_in_kw": get_grid_import_in_kw(results, timestep_in_hours),
            "grid_export_in_kw": get_grid_export_in_kw(results, timestep_in_hours),
            "net_import_in_kw": None if net_export_in_kw is None else -net_export_in_kw,
        }
        not_finite = [name for name, values in series.items() if values is not None and not np.isfinite(values.to_numpy(dtype=float)).all()]
        if not_finite:
            raise ValueError(f"The results have values that are not finite in {', '.join(not_finite)}.")
        return cls(generator_label="" if generator is None else generator.label, **series)

    @property
    def has_heat(self) -> bool:
        """Return True if there is a heat curve to draw."""
        return self.generator_heat_in_kw is not None or self.building_heat_in_kw is not None

    @property
    def has_electricity(self) -> bool:
        """Return True if there is a curve of the grid or of the house's load to draw."""
        return self.net_import_in_kw is not None or self.house_load_in_kw is not None


def duration_curve(series: pd.Series, timestep_in_hours: float, *, max_points: int = 2000) -> Tuple[np.ndarray, np.ndarray]:
    """Return a power sorted from the highest to the lowest value over the hours it is reached for.

    Every value is one of the steps, so the peak is the highest step and no mean of several. Example: 1, 4 and 2 kW in
    steps of a quarter of an hour give 4, 2 and 1 kW after 0.25, 0.5 and 0.75 h, with the peak also at 0 h.

    Args:
        series: The power in kW by step.
        timestep_in_hours: The step length in hours.
        max_points: The number of steps above which the curve is drawn from evenly spaced ones, the first and the last included.

    Returns:
        The hours and the power in kW.
    """
    in_kw = np.sort(series.to_numpy(dtype=float))[::-1]
    shown = np.arange(len(in_kw)) if len(in_kw) <= max_points else np.linspace(0, len(in_kw) - 1, max_points).astype(int)
    hours = (shown + 1) * timestep_in_hours
    return np.concatenate([[0.0], hours]), np.concatenate([[in_kw[0]], in_kw[shown]])


def _draw_duration_curves(ax: Axes, title: str, curves: List[Tuple[str, Optional[pd.Series], str, str]], context: OverviewChartContext) -> None:
    """Draw one panel of duration curves; ``curves`` holds the name, the power, the colour and the line style of each."""
    for name, series, color, line_style in curves:
        if series is None or not (series != 0.0).any():
            continue
        hours, in_kw = duration_curve(series, context.timestep_in_hours)
        ax.plot(hours, in_kw, color=color, ls=line_style, lw=1.6, label=f"{name} (peak {in_kw[0]:.1f} kW)")
    ax.axhline(0.0, color="#616161", lw=0.8)
    ax.set_xlim(0.0, len(context.results) * context.timestep_in_hours)
    ax.set_ylabel("Power [kW]")
    ax.set_xlabel("Hours of the run with at least this power [h]")
    ax.set_title(title)
    ax.grid(True)
    if ax.get_legend_handles_labels()[0]:
        ax.legend(loc="upper right", fontsize=8.5)


def _draw_daily_profiles(ax: Axes, name: str, profiles: List[Tuple[str, Dict[str, DailyProfile], str, str]]) -> None:
    """Draw the typical day of the season ``name``; ``profiles`` holds the name, the profiles by season, the colour and the line style of each power."""
    for label, by_season, color, line_style in profiles:
        profile = by_season.get(name)
        if profile is None:
            continue
        # Each value holds for its whole step, from one edge to the next.
        hours = np.linspace(0.0, 24.0, len(profile.median_in_kw) + 1)
        p10_in_kw, median_in_kw, p90_in_kw = (np.append(values, values[-1]) for values in (profile.p10_in_kw, profile.median_in_kw, profile.p90_in_kw))
        ax.fill_between(hours, p10_in_kw, p90_in_kw, step="post", color=color, alpha=0.2, lw=0.0, label=f"{label}, 8 of 10 days")
        ax.plot(hours, median_in_kw, drawstyle="steps-post", color=color, ls=line_style, lw=1.8, label=f"{label}, median")
    ax.axhline(0.0, color="#616161", lw=0.8)
    ax.set_xlim(0.0, 24.0)
    ax.set_xticks([0, 6, 12, 18, 24])
    ax.set_title(name, fontsize=10.0)
    ax.grid(True)


def draw_duration_duck(curves: LoadCurves, context: OverviewChartContext) -> Figure:
    """Draw the duration curves on the left and the typical days on the right.

    Args:
        curves: The powers, with a heat curve or an electricity curve among them.
        context: The inputs of the chart, for the step length and the heat pump's rated output.

    Returns:
        The figure.
    """
    profiles = [
        (label, Seasons.daily_profiles(series, context.steps_per_day), color, line_style)
        for label, series, color, line_style in (("House load", curves.house_load_in_kw, "#e65100", "-"), ("Grid", curves.net_import_in_kw, "#1565c0", "--"))
        if series is not None
    ]
    seasons = [name for name in Seasons.MONTHS_BY_NAME if any(name in by_season for _, by_season, _, _ in profiles)]
    if profiles and not seasons:
        log.information(f"Overview chart '{CHART_ID}': the results are not whole days that begin at midnight; the typical days are left out.")

    fig = create_figure((15.5, 7.6))
    minutes = context.timestep_in_seconds / 60.0
    fig.suptitle(f"Duration Curves and Typical Days (values of {minutes:g}-minute steps)", fontsize=13.0, fontweight="bold")
    left: FigureBase = fig
    right: Optional[FigureBase] = None
    if seasons:
        left, right = fig.subfigures(1, 2, width_ratios=[1.0, 1.35])

    panels = left.subplots(int(curves.has_heat) + int(curves.has_electricity), 1, squeeze=False)[:, 0]
    if curves.has_heat:
        _draw_duration_curves(
            panels[0],
            "Heat",
            [(f"{curves.generator_label} output", curves.generator_heat_in_kw, "#e65100", "-"), ("Heat to the building", curves.building_heat_in_kw, "#1565c0", "--")],
            context,
        )
        rated_in_kw: Optional[float] = context.metadata.get("rated_heating_power_in_kw")
        if rated_in_kw is not None:
            panels[0].axhline(rated_in_kw, color="#37474f", ls=":", lw=1.3, label=f"Rated output of the heat pump ({rated_in_kw:.2f} kW)")
            panels[0].legend(loc="upper right", fontsize=8.5)
    if curves.has_electricity:
        _draw_duration_curves(
            panels[-1],
            "Electricity",
            [
                ("PV output", curves.pv_in_kw, "#f9a825", "-"),
                ("Export to the grid", curves.grid_export_in_kw, "#2e7d32", "-"),
                ("House load", curves.house_load_in_kw, "#e65100", "-"),
                ("Import from the grid", curves.grid_import_in_kw, "#1565c0", "--"),
            ],
            context,
        )

    if right is not None:
        columns = min(2, len(seasons))
        axes = right.subplots(math.ceil(len(seasons) / columns), columns, sharey=True, squeeze=False)
        for index, ax in enumerate(axes.flat):
            if index < len(seasons):
                _draw_daily_profiles(ax, seasons[index], profiles)
                ax.set_xlabel("Hour of the day")
            else:
                ax.set_visible(False)
        right.suptitle("Typical day by season", fontsize=11.0, fontweight="bold")
        right.supylabel("Power [kW], grid: import above 0, export below 0", fontsize=9.5)
        handles, labels = axes[0, 0].get_legend_handles_labels()
        right.legend(handles, labels, loc="outside lower center", ncols=len(labels), fontsize=8.5, frameon=False)
    return fig


def render_duration_duck(context: OverviewChartContext) -> OverviewChartResult:
    """Write the duration curves and the typical days, or say why they are left out."""
    if context.number_of_days < 1.0:
        return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, skipped_reason=f"Requires at least one day (got {context.number_of_days:.2f}).")
    curves = LoadCurves.from_results(context.results, context.timestep_in_hours)
    if not (curves.has_heat or curves.has_electricity):
        reason = "The run has neither a heat generator or heat distribution system nor an electricity meter."
        return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, skipped_reason=reason)
    with overview_style():
        fig = draw_duration_duck(curves, context)
        paths = save_figure(fig, context.output_dir, CHART_STEM, formats=context.formats, dpi=context.dpi)
    return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, paths=paths)
