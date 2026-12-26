"""Engineering Diagnostics overview chart: HP cycling, hydronics, and battery DOD (Chart 08).

Renders up to three side-by-side diagnostic panels depending on present subsystems:
- Panel A: Log-scale heat-pump SH and DHW continuous run-duration histogram.
- Panel B: Hydronic emitter supply-vs-return scatter colored by mass flow with iso-dT lines.
- Panel C: Monthly daily battery depth-of-discharge (SOC swing) violin distributions.
"""

from __future__ import annotations

from typing import Final, List, Tuple

import numpy as np
import pandas as pd
from matplotlib.axes import Axes

from hisim.postprocessing.overview_charts.common import (
    MONTH_NAMES,
    OverviewChartContext,
    OverviewChartResult,
    create_figure,
    get_battery_soc_in_percent,
    get_emitter_inlet_temp_in_celsius,
    get_emitter_mass_flow_in_kg_per_second,
    get_emitter_return_temp_in_celsius,
    get_hp_series,
    overview_style,
    save_figure,
)

CHART_ID: Final[str] = "cycling_hydronics"
CHART_STEM: Final[str] = "overview_08_cycling_hydronics_battery"
_ACTIVE_KW_THRESHOLD: Final[float] = 0.05


def _run_lengths_in_minutes(active_mask: np.ndarray, step_in_minutes: float) -> np.ndarray:
    """Compute continuous active run durations in minutes from a boolean activity array."""
    if active_mask.size == 0:
        return np.array([], dtype=float)
    binary = active_mask.astype(int)
    padded = np.concatenate(([0], binary, [0]))
    diffs = np.diff(padded)
    starts = np.where(diffs == 1)[0]
    ends = np.where(diffs == -1)[0]
    return np.asarray((ends - starts) * step_in_minutes, dtype=float)


def _infer_emitter_limit_in_celsius(t_sup: np.ndarray, context: OverviewChartContext) -> float:
    """Infer emitter design supply ceiling in °C from metadata or operating quantile."""
    meta_limit = context.metadata.get("design_supply_temp_in_celsius")
    if isinstance(meta_limit, (int, float)) and meta_limit > 20.0:
        return float(meta_limit)
    p95 = float(np.nanpercentile(t_sup, 95.0)) if t_sup.size else 35.0
    return 35.0 if p95 <= 46.0 else 55.0


def render_cycling_hydronics(context: OverviewChartContext) -> OverviewChartResult:
    """Render HP cycling run lengths, hydronic iso-dT scatter, and battery DOD violins."""
    df = context.results
    step_in_minutes = context.timestep_in_seconds / 60.0
    hp = get_hp_series(df)

    sh_runs = np.array([], dtype=float)
    dhw_runs = np.array([], dtype=float)
    if hp is not None:
        if hp.thermal_sh_in_kw is not None:
            sh_runs = _run_lengths_in_minutes(hp.thermal_sh_in_kw.to_numpy(dtype=float) > _ACTIVE_KW_THRESHOLD, step_in_minutes)
        if hp.thermal_dhw_in_kw is not None:
            dhw_runs = _run_lengths_in_minutes(hp.thermal_dhw_in_kw.to_numpy(dtype=float) > _ACTIVE_KW_THRESHOLD, step_in_minutes)
    has_cycling = sh_runs.size > 0 or dhw_runs.size > 0

    t_sup_s = get_emitter_inlet_temp_in_celsius(df)
    t_ret_s = get_emitter_return_temp_in_celsius(df)
    mdot_s = get_emitter_mass_flow_in_kg_per_second(df)
    has_hydronics = t_sup_s is not None and t_ret_s is not None
    if has_hydronics and t_sup_s is not None and t_ret_s is not None:
        t_sup_arr = t_sup_s.to_numpy(dtype=float)
        t_ret_arr = t_ret_s.to_numpy(dtype=float)
        if mdot_s is not None:
            flow_mask = mdot_s.to_numpy(dtype=float) > 0.005
        else:
            flow_mask = (t_sup_arr - t_ret_arr) > 0.2
        has_hydronics = bool(np.any(flow_mask))
    else:
        t_sup_arr = np.array([], dtype=float)
        t_ret_arr = np.array([], dtype=float)
        flow_mask = np.array([], dtype=bool)

    soc_pct = get_battery_soc_in_percent(df)
    has_battery = soc_pct is not None and isinstance(df.index, pd.DatetimeIndex) and context.number_of_days >= 2.0

    panel_kinds: List[str] = []
    if has_cycling:
        panel_kinds.append("cycling")
    if has_hydronics:
        panel_kinds.append("hydronics")
    if has_battery:
        panel_kinds.append("battery")

    if not panel_kinds:
        return OverviewChartResult(
            chart_id=CHART_ID,
            stem=CHART_STEM,
            skipped_reason="No HP cycling, hydronic supply/return, or battery SOC columns found.",
        )

    n_panels = len(panel_kinds)
    letters = ("A", "B", "C")
    with overview_style():
        fig = create_figure((max(6.2, 5.4 * n_panels), 5.6), constrained_layout=True)
        axes_raw = fig.subplots(1, n_panels)
        axes_list: List[Axes] = [axes_raw] if n_panels == 1 else list(axes_raw)
        fig.suptitle(
            "Engineering Diagnostics — HP Cycling Durations, Hydronic Iso-ΔT Map & Battery Daily DOD",
            fontsize=12.5,
            fontweight="bold",
        )

        for idx, (kind, ax) in enumerate(zip(panel_kinds, axes_list, strict=False)):
            letter = letters[idx]
            if kind == "cycling":
                all_runs = np.concatenate([sh_runs, dhw_runs])
                bin_lo = max(1.0, min(12.0, float(np.min(all_runs)) * 0.8))
                bin_hi = max(1500.0, float(np.max(all_runs)) * 1.15)
                bins = [float(v) for v in np.logspace(np.log10(bin_lo), np.log10(bin_hi), 22)]
                if sh_runs.size > 0:
                    ax.hist(sh_runs, bins=bins, alpha=0.72, color="#ef6c00", label=f"SH runs (n={sh_runs.size}, med={np.median(sh_runs):.0f} min)")
                if dhw_runs.size > 0:
                    ax.hist(dhw_runs, bins=bins, alpha=0.75, color="#00897b", label=f"DHW runs (n={dhw_runs.size}, med={np.median(dhw_runs):.0f} min)")
                ax.axvline(30.0, color="#c62828", ls="--", lw=1.1, label="30 min short-cycle threshold")
                ax.set_xscale("log")
                tick_vals = [v for v in (5, 15, 30, 60, 120, 360, 1440) if bin_lo * 0.8 <= v <= bin_hi * 1.2]
                tick_labs = [f"{v}m" if v < 60 else f"{v // 60}h" for v in tick_vals]
                ax.set_xticks(tick_vals)
                ax.set_xticklabels(tick_labs)
                ax.set_xlabel("Continuous Run Duration (log scale)")
                ax.set_ylabel("Number of Cycles")
                ax.set_title(f"{letter}. HP Run-Length Distribution (Cycling Health)")
                ax.grid(True, which="both", alpha=0.4)
                ax.legend(fontsize=7.8)

            elif kind == "hydronics":
                ret_active = t_ret_arr[flow_mask]
                sup_active = t_sup_arr[flow_mask]
                if mdot_s is not None:
                    mdot_active = mdot_s.to_numpy(dtype=float)[flow_mask]
                    sc = ax.scatter(ret_active, sup_active, c=mdot_active, cmap="viridis", s=5, alpha=0.45, rasterized=True)
                    cb = fig.colorbar(sc, ax=ax, pad=0.015)
                    cb.set_label("Mass Flow [kg/s]")
                else:
                    ax.scatter(ret_active, sup_active, color="#1976d2", s=5, alpha=0.45, rasterized=True)

                x_lo = min(17.0, float(np.nanmin(ret_active)) - 1.5)
                x_hi = max(36.0, float(np.nanmax(ret_active)) + 1.5)
                x_line = np.linspace(x_lo, x_hi, 100)
                for dt_k, ls, col in ((0, "-", "#9e9e9e"), (7, "--", "#2e7d32"), (15, ":", "#ef6c00"), (20, ":", "#c62828")):
                    ax.plot(x_line, x_line + dt_k, ls=ls, color=col, lw=1.1, label=f"ΔT = {dt_k} K" if dt_k else "ΔT = 0")
                limit_c = _infer_emitter_limit_in_celsius(sup_active, context)
                ax.axhline(limit_c, color="#c62828", ls="-.", lw=1.3, label=f"{limit_c:.0f} °C design ceiling")
                ax.set_xlim(x_lo, x_hi)
                ax.set_ylim(min(20.0, float(np.nanmin(sup_active)) - 1.5), max(limit_c + 8.0, float(np.nanmax(sup_active)) + 2.0))
                ax.set_xlabel("Emitter Return Temperature [°C]")
                ax.set_ylabel("Emitter Inlet Temperature [°C]")
                ax.set_title(f"{letter}. Hydronic Supply vs Return (Iso-ΔT Map)")
                ax.grid(True)
                ax.legend(loc="lower right", fontsize=7.5, ncol=2, framealpha=0.92)

            elif kind == "battery" and soc_pct is not None:
                daily_dod = soc_pct.resample("D").max() - soc_pct.resample("D").min()
                present_months = sorted({int(m) for m in daily_dod.index.month.unique()})
                violin_data: List[np.ndarray] = []
                violin_pos: List[int] = []
                flat_points: List[Tuple[int, float]] = []
                for pos, month_num in enumerate(present_months, start=1):
                    vals = daily_dod[daily_dod.index.month == month_num].dropna().to_numpy(dtype=float)
                    if vals.size >= 2 and float(np.std(vals)) > 1e-6:
                        violin_data.append(vals)
                        violin_pos.append(pos)
                    elif vals.size >= 1:
                        flat_points.append((pos, float(np.median(vals))))
                if violin_data:
                    parts = ax.violinplot(violin_data, positions=violin_pos, showmedians=True, widths=0.75)
                    for body in parts["bodies"]:  # type: ignore[attr-defined]
                        body.set_facecolor("#43a047")
                        body.set_alpha(0.6)
                    parts["cmedians"].set_color("#1b5e20")
                if flat_points:
                    ax.scatter([p for p, _ in flat_points], [v for _, v in flat_points], color="#1b5e20", s=35, zorder=4)
                ax.axhline(80.0, color="#78909c", ls="--", lw=1.0, label="Healthy 80% full-cycle swing")
                ax.set_xticks(list(range(1, len(present_months) + 1)))
                ax.set_xticklabels([MONTH_NAMES[m - 1] for m in present_months], fontsize=8.0, rotation=45)
                ax.set_ylim(0.0, 105.0)
                ax.set_ylabel("Daily Battery SOC Swing (DOD) [%]")
                ax.set_title(f"{letter}. Daily Battery Utilization by Month (Mean DOD {float(daily_dod.mean()):.1f}%)")
                ax.grid(True, axis="y")
                ax.legend(fontsize=8.0, loc="upper right")

        paths = save_figure(fig, context.output_dir, CHART_STEM, formats=context.formats, dpi=context.dpi)

    return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, paths=paths)
