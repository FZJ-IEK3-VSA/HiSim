"""Event-Triggered 'Worst-Case' 48-72h Diagnostic Zooms overview chart (Chart 07).

Automatically detects and zooms into the three most informative stress windows of a run
instead of fixed January-1 snapshots:
- Panel A: Worst indoor comfort drop (72h window around minimum indoor air temperature).
- Panel B: Coldest 72h winter stress test (generator output, defrost, supply & indoor temps).
- Panel C: Worst DHW depletion (48h window around minimum DHW cylinder temperature).
"""

from __future__ import annotations

from typing import Final, List, Tuple

import matplotlib.dates as mdates
import numpy as np
import pandas as pd
from matplotlib.axes import Axes

from hisim.postprocessing.overview_charts.common import (
    OverviewChartContext,
    OverviewChartResult,
    create_figure,
    get_dhw_draw_in_liter,
    get_dhw_tank_temp_in_celsius,
    get_dhw_unmet_in_wh,
    get_emitter_inlet_temp_in_celsius,
    get_heating_season,
    get_hp_series,
    get_indoor_air_temp_in_celsius,
    get_outdoor_temp_in_celsius,
    get_thermal_generator_series,
    overview_style,
    save_figure,
)

CHART_ID: Final[str] = "worst_case_zooms"
CHART_STEM: Final[str] = "overview_07_worst_case_zooms"


def _slice_window(index: pd.DatetimeIndex, center: pd.Timestamp, before_h: float, after_h: float) -> Tuple[pd.Timestamp, pd.Timestamp]:
    """Return a clamped ``(start, end)`` timestamp slice around *center*."""
    start = max(index[0], center - pd.Timedelta(hours=before_h))
    end = min(index[-1], center + pd.Timedelta(hours=after_h))
    return start, end


def render_worst_case_zooms(context: OverviewChartContext) -> OverviewChartResult:
    """Render auto-detected event-triggered 48-72h worst-case diagnostic zoom panels."""
    df = context.results
    if not isinstance(df.index, pd.DatetimeIndex) or len(df) < 4:
        return OverviewChartResult(
            chart_id=CHART_ID,
            stem=CHART_STEM,
            skipped_reason="Requires a datetime-indexed simulation with at least 4 steps.",
        )

    t_in = get_indoor_air_temp_in_celsius(df)
    t_out = get_outdoor_temp_in_celsius(df)
    t_dhw = get_dhw_tank_temp_in_celsius(df)
    emitter_in = get_emitter_inlet_temp_in_celsius(df)
    heating_season = get_heating_season(df)
    dhw_draw = get_dhw_draw_in_liter(df)
    dhw_unmet = get_dhw_unmet_in_wh(df)
    gen = get_thermal_generator_series(df)
    hp = get_hp_series(df)

    panel_kinds: List[str] = []
    if t_in is not None:
        panel_kinds.append("comfort")
    if t_out is not None and gen is not None and gen.thermal_total_in_kw is not None:
        panel_kinds.append("coldest")
    if t_dhw is not None:
        panel_kinds.append("dhw")

    if not panel_kinds:
        return OverviewChartResult(
            chart_id=CHART_ID,
            stem=CHART_STEM,
            skipped_reason="None of indoor temperature, winter generator, or DHW temperature columns found.",
        )

    n_panels = len(panel_kinds)
    bar_width_days = max(0.004, (context.timestep_in_hours / 24.0) * 0.85)
    letters = ("A", "B", "C")

    with overview_style():
        fig = create_figure((15.0, 3.6 * n_panels), constrained_layout=True)
        axes_raw = fig.subplots(n_panels, 1)
        axes_list: List[Axes] = [axes_raw] if n_panels == 1 else list(axes_raw)
        fig.suptitle(
            "Event-Triggered 'Worst-Case' Diagnostic Zooms (Auto-Detected Stress Windows)",
            fontsize=13.0,
            fontweight="bold",
        )

        for idx, (kind, ax) in enumerate(zip(panel_kinds, axes_list, strict=False)):
            letter = letters[idx]
            if kind == "comfort" and t_in is not None:
                ts_min = pd.Timestamp(t_in.idxmin())
                s0, s1 = _slice_window(df.index, ts_min, 36.0, 36.0)
                sub_in = t_in.loc[s0:s1]
                ax.plot(sub_in.index, sub_in, color="#1565c0", lw=2.0, label="Indoor Air [°C]")
                if t_out is not None:
                    sub_out = t_out.loc[s0:s1]
                    ax.plot(sub_out.index, sub_out, color="#78909c", lw=1.3, ls="--", label="Outdoor Air [°C]")
                ax.axhline(18.0, color="#c62828", ls=":", lw=1.0, label="18 °C comfort floor")
                min_val = float(t_in.loc[ts_min])
                ax.scatter([ts_min], [min_val], color="#d50000", s=50, zorder=5)
                hs_note = ""
                if heating_season is not None and float(heating_season.loc[ts_min]) < 0.5:
                    hs_note = "\nHeatingSeason = 0"
                ax.annotate(
                    f"Min {min_val:.2f} °C ({ts_min:%b %d %H:%M}){hs_note}",
                    xy=(ts_min, min_val),
                    xytext=(min(s1, ts_min + pd.Timedelta(hours=3)), min_val + 1.2),
                    fontsize=8.5,
                    fontweight="bold",
                    color="#b71c1c",
                    arrowprops={"arrowstyle": "->", "color": "#b71c1c"},
                )
                ax.set_ylabel("Temperature [°C]")
                ax.set_title(f"{letter}. Auto-Detected Worst Comfort Drop — {sub_in.index[0]:%Y-%m-%d} to {sub_in.index[-1]:%Y-%m-%d}")
                ax.grid(True)
                if heating_season is not None:
                    axr = ax.twinx()
                    sub_hs = heating_season.loc[s0:s1]
                    axr.fill_between(sub_hs.index, 0.0, sub_hs, color="#ffb74d", alpha=0.25, step="post", label="HeatingSeason (0/1)")
                    axr.set_ylim(0.0, 1.3)
                    axr.set_ylabel("HeatingSeason")
                    h1, l1 = ax.get_legend_handles_labels()
                    h2, l2 = axr.get_legend_handles_labels()
                    ax.legend(h1 + h2, l1 + l2, loc="upper right", ncol=4, fontsize=8.0)
                else:
                    ax.legend(loc="upper right", ncol=3, fontsize=8.0)

            elif kind == "coldest" and t_out is not None and gen is not None and gen.thermal_total_in_kw is not None:
                daily_out = t_out.resample("D").mean()
                ts_cold = pd.Timestamp(daily_out.idxmin())
                s0, s1 = _slice_window(df.index, ts_cold, 24.0, 48.0)
                if gen.thermal_sh_in_kw is not None:
                    sub_sh = gen.thermal_sh_in_kw.loc[s0:s1]
                    ax.fill_between(sub_sh.index, 0.0, sub_sh, color="#ef6c00", alpha=0.45, label=f"{gen.label} SH [kW]")
                else:
                    sub_tot = gen.thermal_total_in_kw.loc[s0:s1]
                    ax.fill_between(sub_tot.index, 0.0, sub_tot, color="#ef6c00", alpha=0.45, label=f"{gen.label} Output [kW]")
                if gen.thermal_dhw_in_kw is not None and float(gen.thermal_dhw_in_kw.loc[s0:s1].max()) > 0.05:
                    sub_dhw_p = gen.thermal_dhw_in_kw.loc[s0:s1]
                    ax.fill_between(sub_dhw_p.index, 0.0, sub_dhw_p, color="#fbc02d", alpha=0.75, label=f"{gen.label} DHW [kW]")
                if hp is not None and hp.defrost_heat_in_kw is not None and float(hp.defrost_heat_in_kw.loc[s0:s1].max()) > 0.05:
                    sub_def = hp.defrost_heat_in_kw.loc[s0:s1]
                    ax.plot(sub_def.index, -sub_def, color="#0288d1", lw=1.3, label="Defrost Extraction [−kW]")
                sub_out = t_out.loc[s0:s1]
                axr = ax.twinx()
                axr.plot(sub_out.index, sub_out, color="#455a64", ls="--", lw=1.2, label="T_out [°C]")
                if emitter_in is not None:
                    sub_em = emitter_in.loc[s0:s1]
                    axr.plot(sub_em.index, sub_em, color="#b71c1c", lw=1.5, label="Emitter Supply [°C]")
                if t_in is not None:
                    sub_in2 = t_in.loc[s0:s1]
                    axr.plot(sub_in2.index, sub_in2, color="#2e7d32", lw=1.5, label="T_indoor [°C]")
                p_max = max(4.0, float(gen.thermal_total_in_kw.loc[s0:s1].max()) * 1.35)
                ax.set_ylim(-1.2, p_max)
                ax.set_ylabel("Power [kW]")
                axr.set_ylabel("Temperature [°C]")
                ax.set_title(f"{letter}. Auto-Detected Coldest 72h Winter Stress Test — {sub_out.index[0]:%Y-%m-%d} to {sub_out.index[-1]:%Y-%m-%d}")
                ax.grid(True)
                h1, l1 = ax.get_legend_handles_labels()
                h2, l2 = axr.get_legend_handles_labels()
                ax.legend(h1 + h2, l1 + l2, loc="upper left", ncol=6, fontsize=7.8, framealpha=0.95)

            elif kind == "dhw" and t_dhw is not None:
                ts_dhw = pd.Timestamp(t_dhw.idxmin())
                s0, s1 = _slice_window(df.index, ts_dhw, 18.0, 30.0)
                sub_t = t_dhw.loc[s0:s1]
                ax.plot(sub_t.index, sub_t, color="#00695c", lw=2.0, label="DHW Tank Temp [°C]")
                ax.axhline(40.0, color="#c62828", ls=":", lw=1.1, label="40 °C minimum comfort")
                min_dhw = float(t_dhw.loc[ts_dhw])
                ax.scatter([ts_dhw], [min_dhw], color="#d50000", s=50, zorder=5)
                ax.annotate(
                    f"Min {min_dhw:.1f} °C",
                    xy=(ts_dhw, min_dhw),
                    xytext=(min(s1, ts_dhw + pd.Timedelta(hours=2)), max(min_dhw - 4.0, float(np.nanmin(sub_t.to_numpy())) - 2.0)),
                    fontsize=8.5,
                    fontweight="bold",
                    color="#b71c1c",
                    arrowprops={"arrowstyle": "->", "color": "#b71c1c"},
                )
                ax.set_ylabel("DHW Temp [°C]")
                ax.set_title(f"{letter}. Auto-Detected Worst DHW Depletion 48h — {sub_t.index[0]:%Y-%m-%d} to {sub_t.index[-1]:%Y-%m-%d}")
                ax.grid(True)
                if dhw_draw is not None or dhw_unmet is not None:
                    axr = ax.twinx()
                    if dhw_draw is not None:
                        sub_draw = dhw_draw.loc[s0:s1]
                        axr.bar(sub_draw.index, sub_draw, width=bar_width_days, color="#1976d2", alpha=0.55, label="Step Draw [L]")
                    if dhw_unmet is not None and float(dhw_unmet.loc[s0:s1].max()) > 1e-3:
                        sub_unmet = dhw_unmet.loc[s0:s1]
                        axr.bar(sub_unmet.index, sub_unmet / 10.0, width=bar_width_days, color="#d50000", alpha=0.85, label="Unmet DHW [10×Wh]")
                    axr.set_ylabel("Draw [L] / Unmet")
                    h1, l1 = ax.get_legend_handles_labels()
                    h2, l2 = axr.get_legend_handles_labels()
                    ax.legend(h1 + h2, l1 + l2, loc="upper right", ncol=4, fontsize=8.0)
                else:
                    ax.legend(loc="upper right", ncol=2, fontsize=8.0)

            ax.xaxis.set_major_formatter(mdates.DateFormatter("%b %d\n%H:%M"))

        paths = save_figure(fig, context.output_dir, CHART_STEM, formats=context.formats, dpi=context.dpi)

    return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, paths=paths)
