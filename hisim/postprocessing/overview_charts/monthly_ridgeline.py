"""Monthly Ridgeline ('Joy') Distribution overview chart (Chart 04).

Renders monthly Gaussian KDE ridgeline distributions for indoor air temperature and
domestic hot water cylinder temperature, highlighting comfort, underheating, overheating,
and EMS overboost threshold bands alongside monthly min/max markers.
"""

from __future__ import annotations

from typing import Final, List, Sequence, Tuple

import matplotlib
import numpy as np
import pandas as pd
from matplotlib.axes import Axes
from scipy.stats import gaussian_kde

from hisim.postprocessing.overview_charts.common import (
    MIN_DAYS_FOR_MONTHLY,
    MONTH_NAMES,
    OverviewChartContext,
    OverviewChartResult,
    create_figure,
    get_dhw_tank_temp_in_celsius,
    get_indoor_air_temp_in_celsius,
    overview_style,
    save_figure,
)

CHART_ID: Final[str] = "monthly_ridgeline"
CHART_STEM: Final[str] = "overview_04_monthly_ridgelines"


def _compute_density(values: np.ndarray, xs: np.ndarray) -> np.ndarray:
    """Compute a normalized KDE curve scaled to [0, 0.85], handling constant series safely."""
    finite = values[np.isfinite(values)]
    if finite.size < 2:
        return np.zeros_like(xs)
    if float(np.std(finite)) > 1e-3 and finite.size >= 4:
        try:
            kde = gaussian_kde(finite, bw_method=0.28)
            dens = np.asarray(kde(xs), dtype=float)
            peak = float(np.max(dens))
            if peak > 0.0:
                return dens / peak * 0.85
        except (ValueError, np.linalg.LinAlgError):
            pass
    # Fallback for constant or near-constant series: narrow Gaussian bump at median
    center = float(np.median(finite))
    sigma = max(0.15, (float(xs[-1]) - float(xs[0])) * 0.01)
    bump = np.exp(-0.5 * ((xs - center) / sigma) ** 2)
    return np.asarray(bump * 0.75, dtype=float)


def _draw_ridgeline_panel(
    ax: Axes,
    series: pd.Series,
    *,
    xmin: float,
    xmax: float,
    bands: Sequence[Tuple[float, float, str, str]],
    title: str,
    xlabel: str,
    cmap_name: str,
    annotate_cold_snap: bool = False,
) -> None:
    """Draw one monthly ridgeline distribution panel onto *ax*."""
    xs = np.linspace(xmin, xmax, 300)
    cmap = matplotlib.colormaps[cmap_name]
    present_months = sorted({int(m) for m in series.index.month.unique()})
    n_months = len(present_months)

    for bx0, bx1, bcol, blab in bands:
        ax.axvspan(bx0, bx1, color=bcol, alpha=0.14, label=blab)

    coldest_val = float("inf")
    coldest_y = 0.0
    coldest_month = ""

    for pos_idx, month_num in enumerate(present_months):
        vals = series[series.index.month == month_num].to_numpy(dtype=float)
        finite = vals[np.isfinite(vals)]
        if finite.size == 0:
            continue
        y_base = float(n_months - 1 - pos_idx)
        dens = _compute_density(finite, xs)
        col = cmap(0.15 + 0.7 * float(month_num - 1) / 11.0)
        z_order = float(pos_idx + 1)
        ax.fill_between(xs, y_base, y_base + dens, color=col, alpha=0.72, zorder=z_order)
        ax.plot(xs, y_base + dens, color="#263238", lw=0.8, zorder=z_order + 0.1)
        ax.axhline(y_base, color="#bdbdbd", lw=0.5, zorder=z_order - 0.1)

        vmin = float(np.min(finite))
        vmax = float(np.max(finite))
        ax.plot([vmin, vmax], [y_base + 0.04, y_base + 0.04], "o", ms=3.0, color="#b71c1c", zorder=z_order + 0.2)
        ax.text(
            xmax - 0.2,
            y_base + 0.18,
            f"min {vmin:.1f} / max {vmax:.1f}",
            ha="right",
            va="bottom",
            fontsize=7.5,
            color="#37474f",
            zorder=25.0,
        )
        if vmin < coldest_val:
            coldest_val = vmin
            coldest_y = y_base
            coldest_month = MONTH_NAMES[month_num - 1]

    if annotate_cold_snap and coldest_val < 17.5:
        y_target = min(float(n_months) - 0.5, coldest_y + 1.8)
        ax.annotate(
            f"{coldest_month} cold tail\n({coldest_val:.2f} °C)",
            xy=(coldest_val, coldest_y + 0.05),
            xytext=(max(xmin + 0.4, coldest_val - 0.5), y_target),
            fontsize=8.5,
            fontweight="bold",
            color="#b71c1c",
            arrowprops={"arrowstyle": "->", "color": "#b71c1c", "lw": 1.2},
            zorder=30.0,
        )

    ax.set_yticks(list(range(n_months)))
    ax.set_yticklabels([MONTH_NAMES[m - 1] for m in reversed(present_months)], fontsize=9.5, fontweight="bold")
    ax.set_xlim(xmin, xmax)
    ax.set_ylim(-0.2, float(n_months) + 0.15)
    ax.set_xlabel(xlabel)
    ax.set_title(title, pad=26.0)
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, 1.045), ncol=3, fontsize=7.8, frameon=False)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)


def render_monthly_ridgeline(context: OverviewChartContext) -> OverviewChartResult:
    """Render monthly KDE ridgeline plots for indoor air and DHW tank temperatures."""
    df = context.results
    if not isinstance(df.index, pd.DatetimeIndex) or context.number_of_days < MIN_DAYS_FOR_MONTHLY:
        return OverviewChartResult(
            chart_id=CHART_ID,
            stem=CHART_STEM,
            skipped_reason=f"Requires at least {MIN_DAYS_FOR_MONTHLY} datetime-indexed days (got {context.number_of_days:.1f}).",
        )

    t_in = get_indoor_air_temp_in_celsius(df)
    t_dhw = get_dhw_tank_temp_in_celsius(df)
    panels: List[Tuple[str, pd.Series]] = []
    if t_in is not None:
        panels.append(("indoor", t_in))
    if t_dhw is not None:
        panels.append(("dhw", t_dhw))

    if not panels:
        return OverviewChartResult(
            chart_id=CHART_ID,
            stem=CHART_STEM,
            skipped_reason="Neither indoor air temperature nor DHW tank temperature columns found.",
        )

    n_panels = len(panels)
    with overview_style():
        fig = create_figure((7.8 * n_panels, 7.8), constrained_layout=True)
        axes_raw = fig.subplots(1, n_panels)
        axes_list: List[Axes] = [axes_raw] if n_panels == 1 else list(axes_raw)
        fig.suptitle(
            "Monthly Ridgeline (Joy) Distributions — Full Temperature Shapes & Extreme Tails",
            fontsize=13.0,
            fontweight="bold",
        )

        letters = ("A", "B")
        for idx, ((kind, series), ax) in enumerate(zip(panels, axes_list, strict=False)):
            finite = series.to_numpy(dtype=float)
            finite = finite[np.isfinite(finite)]
            if kind == "indoor":
                xmin = min(13.0, float(np.min(finite)) - 1.0)
                xmax = max(31.5, float(np.max(finite)) + 2.0)
                _draw_ridgeline_panel(
                    ax,
                    series,
                    xmin=xmin,
                    xmax=xmax,
                    bands=(
                        (xmin, 18.0, "#1565c0", "Underheated (<18 °C)"),
                        (20.0, 24.0, "#2e7d32", "Comfort (20–24 °C)"),
                        (26.0, xmax, "#c62828", "Overheated (>26 °C)"),
                    ),
                    title=f"{letters[idx]}. Indoor Air Temperature by Month (red dots = min/max)",
                    xlabel="Indoor Air Temperature [°C]",
                    cmap_name="coolwarm",
                    annotate_cold_snap=True,
                )
            else:
                xmin = min(29.0, float(np.min(finite)) - 2.0)
                xmax = max(71.0, float(np.max(finite)) + 3.0)
                _draw_ridgeline_panel(
                    ax,
                    series,
                    xmin=xmin,
                    xmax=xmax,
                    bands=(
                        (xmin, 40.0, "#1565c0", "Cold draw (<40 °C)"),
                        (50.0, 60.0, "#2e7d32", "Normal target (50–60 °C)"),
                        (65.0, xmax, "#e65100", "EMS overboost (>65 °C)"),
                    ),
                    title=f"{letters[idx]}. DHW Cylinder Temperature by Month (red dots = min/max)",
                    xlabel="DHW Tank Temperature [°C]",
                    cmap_name="viridis",
                )

        paths = save_figure(fig, context.output_dir, CHART_STEM, formats=context.formats, dpi=context.dpi)

    return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, paths=paths)
