"""GitHub-Style Calendar Heatmaps (Mon-Sun x N Weeks) overview chart (Chart 05).

Renders stacked weekday-by-week calendar heatmaps for daily net grid energy (diverging
around zero) and daily domestic hot water draw volume, exposing vacation blocks,
weekday/weekend patterns, and exact seasonal import/export transition dates.
"""

from __future__ import annotations

from typing import Final, List, Tuple

import matplotlib
import numpy as np
import pandas as pd
from matplotlib.axes import Axes
from matplotlib.colors import Normalize, TwoSlopeNorm

from hisim.postprocessing.overview_charts.common import (
    MIN_DAYS_FOR_CALENDAR,
    MONTH_NAMES,
    OverviewChartContext,
    OverviewChartResult,
    create_figure,
    get_daily_net_grid_in_kwh,
    get_dhw_draw_in_liter,
    overview_style,
    save_figure,
)

CHART_ID: Final[str] = "calendar_heatmap"
CHART_STEM: Final[str] = "overview_05_calendar_heatmaps"
_WEEKDAY_LABELS: Final[Tuple[str, ...]] = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def _plot_calendar_strip(
    ax: Axes,
    daily: pd.Series,
    *,
    cmap_name: str,
    norm: Normalize,
    title: str,
) -> object:
    """Plot a single 7 x N_weeks calendar heatmap onto *ax* and return the image mappable."""
    start_wd = int(daily.index[0].weekday())
    n_days = len(daily)
    n_weeks = ((start_wd + n_days - 1) // 7) + 1
    grid = np.full((7, n_weeks), np.nan, dtype=float)
    for idx, val in enumerate(daily.to_numpy(dtype=float)):
        pos = start_wd + idx
        grid[pos % 7, pos // 7] = val

    cmap = matplotlib.colormaps[cmap_name].with_extremes(bad="#f5f5f5")
    im = ax.imshow(grid, aspect="equal", cmap=cmap, norm=norm)
    ax.set_yticks(list(range(7)))
    ax.set_yticklabels(list(_WEEKDAY_LABELS), fontsize=8.5)

    # Derive month tick positions directly from the actual dates in daily.index
    month_ticks: List[float] = []
    month_labels: List[str] = []
    prev_ym: Tuple[int, int] = (-1, -1)
    for idx, ts in enumerate(daily.index):
        ym = (int(ts.year), int(ts.month))
        if ym != prev_ym:
            col = (start_wd + idx) // 7
            month_ticks.append(float(col) + 1.5)
            month_labels.append(MONTH_NAMES[int(ts.month) - 1])
            prev_ym = ym
    ax.set_xticks(month_ticks)
    ax.set_xticklabels(month_labels, fontsize=9.0)
    ax.set_xticks(np.arange(-0.5, n_weeks, 1.0), minor=True)
    ax.set_yticks(np.arange(-0.5, 7.0, 1.0), minor=True)
    ax.grid(which="minor", color="white", linewidth=1.2)
    ax.tick_params(which="minor", bottom=False, left=False)
    ax.set_title(title, loc="left", fontsize=10.5)
    return im


def render_calendar_heatmap(context: OverviewChartContext) -> OverviewChartResult:
    """Render Mon-Sun x N-week calendar heatmaps for daily net grid energy and DHW draw."""
    df = context.results
    if not isinstance(df.index, pd.DatetimeIndex) or context.number_of_days < MIN_DAYS_FOR_CALENDAR:
        return OverviewChartResult(
            chart_id=CHART_ID,
            stem=CHART_STEM,
            skipped_reason=f"Requires at least {MIN_DAYS_FOR_CALENDAR} datetime-indexed days (got {context.number_of_days:.1f}).",
        )

    panels: List[Tuple[str, pd.Series]] = []
    daily_grid_kwh = get_daily_net_grid_in_kwh(df, context.timestep_in_hours)
    if daily_grid_kwh is not None and len(daily_grid_kwh) >= MIN_DAYS_FOR_CALENDAR:
        panels.append(("grid", daily_grid_kwh))

    dhw_draw_l = get_dhw_draw_in_liter(df)
    if dhw_draw_l is not None:
        daily_dhw_l = dhw_draw_l.resample("D").sum()
        if len(daily_dhw_l) >= MIN_DAYS_FOR_CALENDAR and float(np.nanmax(daily_dhw_l.to_numpy(dtype=float))) > 1e-3:
            panels.append(("dhw", daily_dhw_l))

    if not panels:
        return OverviewChartResult(
            chart_id=CHART_ID,
            stem=CHART_STEM,
            skipped_reason="Neither grid energy nor DHW draw columns found for calendar heatmaps.",
        )

    n_panels = len(panels)
    with overview_style():
        fig = create_figure((15.5, 3.0 * n_panels), constrained_layout=True)
        axes_raw = fig.subplots(n_panels, 1)
        axes_list: List[Axes] = [axes_raw] if n_panels == 1 else list(axes_raw)
        fig.suptitle(
            "Calendar Heatmaps (Mon–Sun × Weeks) — Vacations, Weekday Rhythm & Seasonal Flip",
            fontsize=13.0,
            fontweight="bold",
        )

        letters = ("A", "B")
        for idx, ((kind, daily), ax) in enumerate(zip(panels, axes_list, strict=False)):
            vals = daily.to_numpy(dtype=float)
            finite = vals[np.isfinite(vals)]
            if kind == "grid":
                vmin = min(-1.0, float(np.percentile(finite, 1.0))) if finite.size else -10.0
                vmax = max(1.0, float(np.percentile(finite, 99.0))) if finite.size else 10.0
                norm: Normalize = TwoSlopeNorm(vmin=vmin, vcenter=0.0, vmax=vmax)
                im = _plot_calendar_strip(
                    ax,
                    daily,
                    cmap_name="RdBu_r",
                    norm=norm,
                    title=f"{letters[idx]}. Daily Net Grid Energy [kWh/day] — Blue = Net Import Day, Red = Net Export Day",
                )
                cb = fig.colorbar(im, ax=ax, pad=0.012, aspect=12)  # type: ignore[arg-type]
                cb.set_label("kWh/day (+ export)", fontsize=8.5)
            else:
                vmax_l = max(10.0, float(np.percentile(finite, 99.0))) if finite.size else 200.0
                im = _plot_calendar_strip(
                    ax,
                    daily,
                    cmap_name="YlGnBu",
                    norm=Normalize(vmin=0.0, vmax=vmax_l),
                    title=f"{letters[idx]}. Daily Warm Water Draw [L/day] — Pale blocks highlight absence/vacation periods",
                )
                cb = fig.colorbar(im, ax=ax, pad=0.012, aspect=12)  # type: ignore[arg-type]
                cb.set_label("L/day", fontsize=8.5)

        paths = save_figure(fig, context.output_dir, CHART_STEM, formats=context.formats, dpi=context.dpi)

    return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, paths=paths)
