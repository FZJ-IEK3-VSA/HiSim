"""EN 16798-1 Adaptive Thermal Comfort Scatter & Band Breakdown overview chart (Chart 10).

Grades indoor thermal comfort across the entire simulation against EN 16798-1 adaptive
comfort categories (Cat I / II / III) as a function of the exponentially weighted running
mean outdoor temperature ``T_rm`` (alpha = 0.8), paired with an hours-per-band breakdown.
"""

from __future__ import annotations

from typing import Final, List, Tuple

import numpy as np
import pandas as pd

from hisim.postprocessing.overview_charts.common import (
    OverviewChartContext,
    OverviewChartResult,
    create_figure,
    get_heating_season,
    get_indoor_air_temp_in_celsius,
    get_outdoor_temp_in_celsius,
    overview_style,
    save_figure,
)

CHART_ID: Final[str] = "en16798_comfort"
CHART_STEM: Final[str] = "overview_10_en16798_adaptive_comfort"
_RUNNING_MEAN_ALPHA: Final[float] = 0.8


def compute_running_mean_outdoor_temp_in_celsius(daily_outdoor_in_celsius: pd.Series) -> pd.Series:
    """Compute EN 16798-1 exponentially weighted running mean outdoor temperature ``T_rm``."""
    vals = daily_outdoor_in_celsius.to_numpy(dtype=float)
    t_rm = np.zeros(len(vals), dtype=float)
    if len(vals) == 0:
        return pd.Series(t_rm, index=daily_outdoor_in_celsius.index)
    t_rm[0] = vals[0]
    for i in range(1, len(vals)):
        t_rm[i] = (1.0 - _RUNNING_MEAN_ALPHA) * vals[i - 1] + _RUNNING_MEAN_ALPHA * t_rm[i - 1]
    return pd.Series(t_rm, index=daily_outdoor_in_celsius.index)


def render_en16798_comfort(context: OverviewChartContext) -> OverviewChartResult:
    """Render EN 16798-1 adaptive thermal comfort scatter and band-hours breakdown."""
    df = context.results
    if not isinstance(df.index, pd.DatetimeIndex) or context.number_of_days < 1.0:
        return OverviewChartResult(
            chart_id=CHART_ID,
            stem=CHART_STEM,
            skipped_reason="Requires at least one datetime-indexed day of simulation results.",
        )

    t_out_series = get_outdoor_temp_in_celsius(df)
    t_in_series = get_indoor_air_temp_in_celsius(df)
    if t_out_series is None or t_in_series is None:
        return OverviewChartResult(
            chart_id=CHART_ID,
            stem=CHART_STEM,
            skipped_reason="Requires both outdoor temperature and indoor air temperature columns.",
        )

    daily_out = t_out_series.resample("D").mean()
    t_rm_daily = compute_running_mean_outdoor_temp_in_celsius(daily_out)

    t_in_hr = t_in_series.resample("h").mean().dropna()
    if len(t_in_hr) < 2:
        return OverviewChartResult(
            chart_id=CHART_ID,
            stem=CHART_STEM,
            skipped_reason="Insufficient hourly indoor temperature points.",
        )

    t_rm_hr = t_rm_daily.reindex(t_in_hr.index.normalize()).ffill().bfill().to_numpy(dtype=float)
    t_in_val = t_in_hr.to_numpy(dtype=float)

    heating_season = get_heating_season(df)
    hs_mask = None
    if heating_season is not None:
        hs_hr = heating_season.resample("h").mean().reindex(t_in_hr.index).fillna(0.0).to_numpy(dtype=float)
        hs_mask = hs_hr > 0.5

    x_min = min(-6.0, float(np.nanmin(t_rm_hr)) - 1.5)
    x_max = max(26.0, float(np.nanmax(t_rm_hr)) + 1.5)
    y_min = min(13.0, float(np.nanmin(t_in_val)) - 1.0)
    y_max = max(31.5, float(np.nanmax(t_in_val)) + 1.5)

    with overview_style():
        fig = create_figure((15.5, 6.2), constrained_layout=True)
        gs = fig.add_gridspec(1, 2, width_ratios=[1.55, 1.0])
        ax1 = fig.add_subplot(gs[0, 0])
        ax2 = fig.add_subplot(gs[0, 1])
        fig.suptitle(
            "EN 16798-1 Adaptive Thermal Comfort Scatter — Winter Underheating & Summer Overheating",
            fontsize=13.0,
            fontweight="bold",
        )

        # Adaptive corridor for T_rm >= 10 °C
        x_ad = np.linspace(10.0, max(30.0, x_max), 200)
        tc_in_c = 0.33 * x_ad + 18.8
        ax1.fill_between(x_ad, tc_in_c - 5.0, tc_in_c + 4.0, color="#ffe0b2", alpha=0.35, label="EN 16798 Cat III (+4 / −5 K)")
        ax1.fill_between(x_ad, tc_in_c - 4.0, tc_in_c + 3.0, color="#c8e6c9", alpha=0.45, label="EN 16798 Cat II (+3 / −4 K)")
        ax1.fill_between(x_ad, tc_in_c - 3.0, tc_in_c + 2.0, color="#81c784", alpha=0.45, label="EN 16798 Cat I (+2 / −3 K)")
        ax1.plot(x_ad, tc_in_c, color="#1b5e20", lw=1.4, ls="--", label="Adaptive comfort center (0.33·T_rm + 18.8)")

        # Static winter heating band below 10 °C
        x_st = np.linspace(x_min, 10.0, 50)
        ax1.fill_between(x_st, 20.0, 25.0, color="#c8e6c9", alpha=0.40)
        ax1.fill_between(x_st, 18.0, 20.0, color="#ffe0b2", alpha=0.30)

        if hs_mask is not None:
            ax1.scatter(t_rm_hr[hs_mask], t_in_val[hs_mask], s=6, alpha=0.35, color="#ef6c00", label=f"HeatingSeason = 1 ({int(np.sum(hs_mask))} h)", rasterized=True)
            ax1.scatter(t_rm_hr[~hs_mask], t_in_val[~hs_mask], s=6, alpha=0.40, color="#1565c0", label=f"HeatingSeason = 0 ({int(np.sum(~hs_mask))} h)", rasterized=True)
        else:
            ax1.scatter(t_rm_hr, t_in_val, s=6, alpha=0.38, color="#1565c0", label=f"Hourly operating points ({len(t_in_val)} h)", rasterized=True)

        idx_min = int(np.nanargmin(t_in_val))
        min_temp = float(t_in_val[idx_min])
        if min_temp < 17.5:
            min_ts = t_in_hr.index[idx_min]
            hs_text = ",\nHeatingSeason = 0" if (hs_mask is not None and not hs_mask[idx_min]) else ""
            ax1.scatter([t_rm_hr[idx_min]], [min_temp], color="#d50000", s=65, zorder=6)
            text_x = max(x_min + 0.5, float(t_rm_hr[idx_min]) - 9.0) if t_rm_hr[idx_min] > x_min + 10.0 else float(t_rm_hr[idx_min]) + 3.0
            ax1.annotate(
                f"{min_ts:%b %d}: {min_temp:.1f} °C\n(T_rm = {t_rm_hr[idx_min]:.1f} °C{hs_text})",
                xy=(float(t_rm_hr[idx_min]), min_temp),
                xytext=(text_x, max(y_min + 0.6, min_temp + 0.3)),
                fontsize=8.5,
                fontweight="bold",
                color="#b71c1c",
                arrowprops={"arrowstyle": "->", "color": "#b71c1c", "lw": 1.2},
            )

        ax1.set_xlim(x_min, x_max)
        ax1.set_ylim(y_min, y_max)
        ax1.set_xlabel("Running Mean Outdoor Temperature T_rm [°C] (EN 16798-1, α = 0.8)")
        ax1.set_ylabel("Indoor Air Temperature [°C]")
        ax1.set_title("A. Hourly Operating Points vs EN 16798-1 Comfort Categories")
        ax1.grid(True)
        ax1.legend(loc="upper left", fontsize=7.8, ncol=2, framealpha=0.92)

        # Panel B: Hours breakdown by EN 16798-1 comfort band
        upper_cat1 = np.where(t_rm_hr >= 10.0, 0.33 * t_rm_hr + 20.8, 25.0)
        lower_cat1 = np.where(t_rm_hr >= 10.0, 0.33 * t_rm_hr + 15.8, 21.0)
        upper_cat2 = np.where(t_rm_hr >= 10.0, 0.33 * t_rm_hr + 21.8, 25.0)
        lower_cat2 = np.where(t_rm_hr >= 10.0, 0.33 * t_rm_hr + 14.8, 20.0)
        upper_cat3 = np.where(t_rm_hr >= 10.0, 0.33 * t_rm_hr + 22.8, 26.0)
        lower_cat3 = np.where(t_rm_hr >= 10.0, 0.33 * t_rm_hr + 13.8, 18.0)

        band_rows: List[Tuple[str, int, str]] = [
            ("Too Cold (< Cat III)", int(np.sum(t_in_val < lower_cat3)), "#1565c0"),
            ("Cool (Cat III only)", int(np.sum((t_in_val >= lower_cat3) & (t_in_val < lower_cat2))), "#64b5f6"),
            (
                "Comfort Cat II",
                int(np.sum(((t_in_val >= lower_cat2) & (t_in_val < lower_cat1)) | ((t_in_val > upper_cat1) & (t_in_val <= upper_cat2)))),
                "#81c784",
            ),
            ("Optimal Cat I", int(np.sum((t_in_val >= lower_cat1) & (t_in_val <= upper_cat1))), "#2e7d32"),
            ("Warm (Cat III only)", int(np.sum((t_in_val > upper_cat2) & (t_in_val <= upper_cat3))), "#ffb74d"),
            ("Too Hot (> Cat III)", int(np.sum(t_in_val > upper_cat3)), "#d32f2f"),
        ]
        labels = [row[0] for row in band_rows]
        vals = [row[1] for row in band_rows]
        cols = [row[2] for row in band_rows]
        y_pos = np.arange(len(labels), dtype=float)
        ax2.barh(y_pos, vals, color=cols, edgecolor="#37474f", lw=0.6)
        max_val = max(vals) if vals else 1
        pad_x = max(1.0, float(max_val) * 0.015)
        for i, v in enumerate(vals):
            ax2.text(float(v) + pad_x, float(i), f"{v:,} h ({100.0 * v / len(t_in_val):.1f}%)", va="center", fontsize=8.5, fontweight="bold")
        ax2.set_yticks(y_pos)
        ax2.set_yticklabels(labels)
        ax2.set_xlim(0.0, max(10.0, float(max_val) * 1.35))
        ax2.set_xlabel("Hours [h]")
        ax2.set_title("B. Hours by EN 16798-1 Comfort Band")
        ax2.grid(True, axis="x")

        paths = save_figure(fig, context.output_dir, CHART_STEM, formats=context.formats, dpi=context.dpi)

    return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, paths=paths)
