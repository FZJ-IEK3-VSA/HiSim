"""Sorted Load-Duration Curves & 4-Season Diurnal 'Duck Curves' overview chart (Chart 03).

Combines hourly sorted thermal and electrical load-duration curves on the left with a
2x2 seasonal diurnal quantile grid (Winter DJF, Spring MAM, Summer JJA, Autumn SON)
showing P10-P90 net grid bands and median total electrical load on the right.
"""

from __future__ import annotations

from typing import Final, List, Optional, Tuple

import numpy as np
import pandas as pd

from hisim.postprocessing.overview_charts.common import (
    OverviewChartContext,
    OverviewChartResult,
    create_figure,
    get_building_heat_delivered_in_kw,
    get_grid_export_in_kw,
    get_grid_import_in_kw,
    get_household_elec_in_kw,
    get_pv_output_in_kw,
    get_thermal_generator_series,
    overview_style,
    save_figure,
)

CHART_ID: Final[str] = "duration_duck"
CHART_STEM: Final[str] = "overview_03_duration_and_duck_curves"

_SEASONS: Final[Tuple[Tuple[str, Tuple[int, ...], Tuple[int, int]], ...]] = (
    ("Winter (DJF)", (12, 1, 2), (0, 1)),
    ("Spring (MAM)", (3, 4, 5), (0, 2)),
    ("Summer (JJA)", (6, 7, 8), (1, 1)),
    ("Autumn (SON)", (9, 10, 11), (1, 2)),
)


def _hourly_values(series: Optional[pd.Series]) -> Optional[np.ndarray]:
    """Resample a datetime-indexed power series to hourly mean values."""
    if series is None or not isinstance(series.index, pd.DatetimeIndex) or len(series) == 0:
        return None
    return np.asarray(series.resample("h").mean().to_numpy(dtype=float), dtype=float)


def _season_quantiles(series: pd.Series, months: Tuple[int, ...], steps_per_day: int) -> Optional[Tuple[np.ndarray, np.ndarray, np.ndarray]]:
    """Compute (P10, P50, P90) diurnal profiles across all complete days in *months*."""
    mask = series.index.month.isin(months)
    sub = series.loc[mask]
    n_days = len(sub) // steps_per_day
    if n_days < 1:
        return None
    reshaped = sub.iloc[: n_days * steps_per_day].to_numpy(dtype=float).reshape(n_days, steps_per_day)
    p10 = np.nanpercentile(reshaped, 10.0, axis=0)
    p50 = np.nanpercentile(reshaped, 50.0, axis=0)
    p90 = np.nanpercentile(reshaped, 90.0, axis=0)
    return p10, p50, p90


def render_duration_duck(context: OverviewChartContext) -> OverviewChartResult:
    """Render sorted thermal/electrical load-duration curves and 4-season diurnal duck curves."""
    df = context.results
    if not isinstance(df.index, pd.DatetimeIndex) or len(df) < context.steps_per_day:
        return OverviewChartResult(
            chart_id=CHART_ID,
            stem=CHART_STEM,
            skipped_reason="Requires at least one complete datetime-indexed day of results.",
        )

    gen = get_thermal_generator_series(df)
    bldg_heat_in_kw = get_building_heat_delivered_in_kw(df)
    p_imp_in_kw = get_grid_import_in_kw(df, context.timestep_in_hours)
    p_exp_in_kw = get_grid_export_in_kw(df, context.timestep_in_hours)
    p_pv_in_kw = get_pv_output_in_kw(df)
    p_hh_in_kw = get_household_elec_in_kw(df)
    p_hp_el_in_kw = gen.elec_total_in_kw if gen is not None else None

    has_thermal = (gen is not None and gen.thermal_total_in_kw is not None) or bldg_heat_in_kw is not None
    has_elec = any(s is not None for s in (p_imp_in_kw, p_exp_in_kw, p_pv_in_kw, p_hh_in_kw, p_hp_el_in_kw))
    if not (has_thermal or has_elec):
        return OverviewChartResult(
            chart_id=CHART_ID,
            stem=CHART_STEM,
            skipped_reason="No thermal generator, building heat, grid, PV, or electrical load columns found.",
        )

    zeros = pd.Series(0.0, index=df.index, dtype=float)
    total_load_in_kw: Optional[pd.Series] = None
    if p_hh_in_kw is not None or p_hp_el_in_kw is not None:
        total_load_in_kw = (p_hh_in_kw if p_hh_in_kw is not None else zeros) + (p_hp_el_in_kw if p_hp_el_in_kw is not None else zeros)

    net_import_in_kw: Optional[pd.Series] = None
    if p_imp_in_kw is not None or p_exp_in_kw is not None:
        net_import_in_kw = (p_imp_in_kw if p_imp_in_kw is not None else zeros) - (p_exp_in_kw if p_exp_in_kw is not None else zeros)

    th_tot_hr = _hourly_values(gen.thermal_total_in_kw if gen is not None else None)
    bldg_hr = _hourly_values(bldg_heat_in_kw)
    pv_hr = _hourly_values(p_pv_in_kw)
    exp_hr = _hourly_values(p_exp_in_kw)
    imp_hr = _hourly_values(p_imp_in_kw)
    load_hr = _hourly_values(total_load_in_kw)

    steps_per_day = context.steps_per_day
    hours_24 = np.arange(steps_per_day, dtype=float) * (24.0 / float(steps_per_day))

    season_stats: List[Tuple[str, Tuple[int, int], Optional[Tuple[np.ndarray, np.ndarray, np.ndarray]], Optional[np.ndarray]]] = []
    duck_ymins: List[float] = []
    duck_ymaxs: List[float] = []
    for name, months, slot in _SEASONS:
        net_q = _season_quantiles(net_import_in_kw, months, steps_per_day) if net_import_in_kw is not None else None
        load_q = _season_quantiles(total_load_in_kw, months, steps_per_day) if total_load_in_kw is not None else None
        load_med = load_q[1] if load_q is not None else None
        if net_q is not None:
            duck_ymins.append(float(np.nanmin(net_q[0])))
            duck_ymaxs.append(float(np.nanmax(net_q[2])))
        if load_med is not None:
            duck_ymins.append(float(np.nanmin(load_med)))
            duck_ymaxs.append(float(np.nanmax(load_med)))
        season_stats.append((name, slot, net_q, load_med))

    duck_low = min(-1.0, min(duck_ymins) * 1.08) if duck_ymins else -5.0
    duck_high = max(1.5, max(duck_ymaxs) * 1.12) if duck_ymaxs else 5.0

    with overview_style():
        fig = create_figure((15.5, 7.2), constrained_layout=True)
        gs = fig.add_gridspec(2, 3, width_ratios=[1.25, 1.0, 1.0])
        fig.suptitle(
            "Sorted Load-Duration Curves & Seasonal Diurnal 'Duck Curves' (P10–P90 Bands)",
            fontsize=13.0,
            fontweight="bold",
        )

        # Top-left: Thermal load-duration curve
        ax_th = fig.add_subplot(gs[0, 0])
        if th_tot_hr is not None or bldg_hr is not None:
            n_hrs = len(th_tot_hr) if th_tot_hr is not None else len(bldg_hr)  # type: ignore[arg-type]
            hrs_axis = np.arange(n_hrs, dtype=float)
            if th_tot_hr is not None:
                sorted_th = np.sort(th_tot_hr)[::-1]
                gen_label = gen.label if gen is not None else "Generator"
                ax_th.fill_between(hrs_axis, 0.0, sorted_th, color="#ef6c00", alpha=0.35, label=f"{gen_label} Thermal Output (peak {sorted_th[0]:.1f} kW)")
                ax_th.plot(hrs_axis, sorted_th, color="#e65100", lw=1.6)
                active_hours = int(np.sum(sorted_th > 0.05))
                x_limit_th = min(n_hrs, max(active_hours + max(24, int(0.15 * n_hrs)), min(n_hrs, 6000)))
            else:
                x_limit_th = n_hrs
            if bldg_hr is not None:
                sorted_bldg = np.sort(bldg_hr)[::-1]
                ax_th.plot(hrs_axis[: len(sorted_bldg)], sorted_bldg, color="#1565c0", lw=1.5, ls="--", label="Building Heat Delivered")
            meta_rated = context.metadata.get("rated_heating_power_in_kw")
            if isinstance(meta_rated, (int, float)) and meta_rated > 0:
                ax_th.axhline(float(meta_rated), color="#37474f", ls=":", lw=1.1, label=f"Rated ({float(meta_rated):.2f} kW)")
            ax_th.set_xlim(0.0, float(x_limit_th))
            ax_th.legend(fontsize=8.0, loc="upper right")
        else:
            ax_th.text(0.5, 0.5, "No thermal load columns in run", ha="center", va="center", transform=ax_th.transAxes, color="#616161")
        ax_th.set_ylabel("Thermal Power [kW]")
        ax_th.set_xlabel("Sorted Hours of Run [h]")
        ax_th.set_title("A. Thermal Load-Duration Curve")
        ax_th.grid(True)

        # Bottom-left: Electrical load & grid duration curves
        ax_el = fig.add_subplot(gs[1, 0])
        if any(arr is not None for arr in (pv_hr, exp_hr, load_hr, imp_hr)):
            first_arr = next(arr for arr in (imp_hr, load_hr, pv_hr, exp_hr) if arr is not None)
            hrs_el = np.arange(len(first_arr), dtype=float)
            if pv_hr is not None and float(np.nanmax(pv_hr)) > 0.01:
                sorted_pv = np.sort(pv_hr)[::-1]
                ax_el.plot(hrs_el[: len(sorted_pv)], sorted_pv, color="#f9a825", lw=1.6, label=f"PV Output (peak {sorted_pv[0]:.1f} kW)")
            if exp_hr is not None and float(np.nanmax(exp_hr)) > 0.01:
                sorted_exp = np.sort(exp_hr)[::-1]
                ax_el.plot(hrs_el[: len(sorted_exp)], sorted_exp, color="#2e7d32", lw=1.5, ls="--", label=f"Grid Export (peak {sorted_exp[0]:.1f} kW)")
            if load_hr is not None:
                sorted_load = np.sort(load_hr)[::-1]
                ax_el.plot(hrs_el[: len(sorted_load)], sorted_load, color="#455a64", lw=1.5, label=f"Total Elec Load (peak {sorted_load[0]:.1f} kW)")
            if imp_hr is not None:
                sorted_imp = np.sort(imp_hr)[::-1]
                ax_el.fill_between(hrs_el[: len(sorted_imp)], 0.0, sorted_imp, color="#c62828", alpha=0.30, label=f"Grid Import (peak {sorted_imp[0]:.1f} kW)")
                ax_el.plot(hrs_el[: len(sorted_imp)], sorted_imp, color="#b71c1c", lw=1.4)
            ax_el.set_xlim(0.0, float(len(first_arr)))
            ax_el.legend(fontsize=7.8, loc="upper right")
        else:
            ax_el.text(0.5, 0.5, "No electrical load/grid columns in run", ha="center", va="center", transform=ax_el.transAxes, color="#616161")
        ax_el.set_ylabel("Electrical Power [kW]")
        ax_el.set_xlabel("Sorted Hours of Run [h]")
        ax_el.set_title("B. Electrical Load & Grid Duration Curve")
        ax_el.grid(True)

        # Right 2x2: 4-Season Diurnal Duck Curves
        legend_placed = False
        for name, (row_i, col_i), net_q, load_med in season_stats:
            ax = fig.add_subplot(gs[row_i, col_i])
            ax.axhline(0.0, color="#616161", lw=0.8)
            if net_q is None and load_med is None:
                ax.text(0.5, 0.5, "No days in season", ha="center", va="center", transform=ax.transAxes, color="#757575", fontsize=9.0)
            else:
                if net_q is not None:
                    p10, p50, p90 = net_q
                    ax.fill_between(hours_24, p10, p90, color="#1976d2", alpha=0.22, label="Net Grid P10–P90")
                    ax.plot(hours_24, p50, color="#0d47a1", lw=1.8, label="Net Grid Median (+ import / − export)")
                if load_med is not None:
                    ax.plot(hours_24, load_med, color="#e65100", lw=1.4, ls="--", label="Total Elec Load Median")
                if not legend_placed:
                    ax.legend(loc="lower left", fontsize=7.5, framealpha=0.92)
                    legend_placed = True
            ax.set_xlim(0.0, 24.0)
            ax.set_xticks([0, 6, 12, 18, 24])
            ax.set_ylim(duck_low, duck_high)
            ax.set_title(f"Diurnal Duck Curve — {name}", fontsize=10.0)
            ax.set_ylabel("kW" if col_i == 1 else "")
            ax.set_xlabel("Hour of Day" if row_i == 1 else "")
            ax.grid(True)

        paths = save_figure(fig, context.output_dir, CHART_STEM, formats=context.formats, dpi=context.dpi)

    return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, paths=paths)
