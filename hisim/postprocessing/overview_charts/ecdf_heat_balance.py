"""Empirical Temperature Exceedance Curves (ECDF) & Weekly Building Heat Balance (Chart 12).

Combines two complementary diagnostic panels:
- Panel A: Exceedance probability curves (``% of time >= T``) for indoor air, active
  emitter inlet, and DHW cylinder temperatures with comfort and design threshold markers.
- Panel B: Weekly stacked building thermal supply and internal/solar heat gains.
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
    first_series,
    get_building_heat_delivered_in_kw,
    get_dhw_tank_temp_in_celsius,
    get_emitter_inlet_temp_in_celsius,
    get_emitter_mass_flow_in_kg_per_second,
    get_indoor_air_temp_in_celsius,
    overview_style,
    save_figure,
    sum_series,
)

CHART_ID: Final[str] = "ecdf_heat_balance"
CHART_STEM: Final[str] = "overview_12_ecdf_and_heat_balance"
_MIN_DAYS_FOR_WEEKLY: Final[int] = 14


def _exceedance_xy(values: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """Return sorted temperatures and exceedance probabilities in percent (100 -> 0)."""
    finite = values[np.isfinite(values)]
    if finite.size == 0:
        return np.array([], dtype=float), np.array([], dtype=float)
    ordered = np.sort(finite)
    probs_pct = 100.0 * (1.0 - np.linspace(0.0, 1.0, ordered.size))
    return ordered, probs_pct


def render_ecdf_heat_balance(context: OverviewChartContext) -> OverviewChartResult:
    """Render temperature exceedance ECDF curves and weekly building thermal gain stacks."""
    df = context.results
    if len(df) < 4:
        return OverviewChartResult(
            chart_id=CHART_ID,
            stem=CHART_STEM,
            skipped_reason="Requires at least 4 simulation steps.",
        )

    t_in_s = get_indoor_air_temp_in_celsius(df)
    t_em_s = get_emitter_inlet_temp_in_celsius(df)
    mdot_s = get_emitter_mass_flow_in_kg_per_second(df)
    t_dhw_s = get_dhw_tank_temp_in_celsius(df)

    ecdf_curves: List[Tuple[str, np.ndarray, str, str]] = []
    if t_in_s is not None:
        ecdf_curves.append(("indoor", t_in_s.to_numpy(dtype=float), "#1565c0", "Indoor Air Temp (all steps)"))
    if t_em_s is not None:
        em_vals = t_em_s.to_numpy(dtype=float)
        if mdot_s is not None:
            active_em = em_vals[mdot_s.to_numpy(dtype=float) > 0.005]
            if active_em.size > 0:
                ecdf_curves.append(("emitter", active_em, "#ef6c00", "Emitter Inlet Temp (active flow)"))
            else:
                ecdf_curves.append(("emitter", em_vals, "#ef6c00", "Emitter Inlet Temp (all steps)"))
        else:
            ecdf_curves.append(("emitter", em_vals, "#ef6c00", "Emitter Inlet Temp"))
    if t_dhw_s is not None:
        ecdf_curves.append(("dhw", t_dhw_s.to_numpy(dtype=float), "#00897b", "DHW Tank Temp (all steps)"))

    # Weekly building thermal inputs (in kWh/week)
    dt_h = context.timestep_in_hours
    weekly_series: List[Tuple[str, pd.Series, str]] = []
    if isinstance(df.index, pd.DatetimeIndex) and context.number_of_days >= _MIN_DAYS_FOR_WEEKLY:
        q_sh_kw = get_building_heat_delivered_in_kw(df)
        q_dev_kw = sum_series(df, field_names=("HeatingByDevices", "HeatReleasedByDevicesInWatt"), power_to_kw=True)
        q_res_kw = sum_series(df, field_names=("BodyHeatToBuildingInWatt", "HeatingByResidents"), power_to_kw=True)
        q_sol_kw = first_series(df, field_names=("SolarGainThroughWindows",), component_hints=("building",), power_to_kw=True)

        candidates = (
            ("Space Heating Delivered", q_sh_kw, "#ef6c00"),
            ("Solar Window Gains", q_sol_kw, "#ffd54f"),
            ("Internal Appliance Gains", q_dev_kw, "#42a5f5"),
            ("Occupant Body Heat", q_res_kw, "#8d6e63"),
        )
        for label, series_kw, color in candidates:
            if series_kw is not None:
                wk_kwh = (series_kw.clip(lower=0.0) * dt_h).resample("W").sum()
                if len(wk_kwh) >= 2 and float(wk_kwh.max()) > 1e-3:
                    weekly_series.append((label, wk_kwh, color))

    has_ecdf = len(ecdf_curves) > 0
    has_weekly = len(weekly_series) > 0
    if not (has_ecdf or has_weekly):
        return OverviewChartResult(
            chart_id=CHART_ID,
            stem=CHART_STEM,
            skipped_reason="Neither temperature ECDF columns nor weekly building heat-gain columns found.",
        )

    n_panels = int(has_ecdf) + int(has_weekly)
    with overview_style():
        fig = create_figure((7.8 * n_panels, 5.8), constrained_layout=True)
        axes_raw = fig.subplots(1, n_panels)
        axes_list: List[Axes] = [axes_raw] if n_panels == 1 else list(axes_raw)
        fig.suptitle(
            "Empirical Temperature Exceedance Curves (ECDF) & Weekly Building Thermal Balance",
            fontsize=13.0,
            fontweight="bold",
        )

        ax_idx = 0
        if has_ecdf:
            ax1 = axes_list[ax_idx]
            ax_idx += 1
            all_vals: List[np.ndarray] = []
            present_kinds = set()
            emitter_p95 = 35.0
            for kind, vals, color, label in ecdf_curves:
                xs, ys = _exceedance_xy(vals)
                if xs.size == 0:
                    continue
                ax1.plot(xs, ys, color=color, lw=2.0, label=label)
                all_vals.append(xs)
                present_kinds.add(kind)
                if kind == "emitter":
                    emitter_p95 = float(np.nanpercentile(xs, 95.0))

            if "indoor" in present_kinds:
                ax1.axvline(18.0, color="#1565c0", ls=":", lw=1.0, alpha=0.75, label="18 °C indoor floor")
            if "emitter" in present_kinds:
                meta_lim = context.metadata.get("design_supply_temp_in_celsius")
                lim_c = float(meta_lim) if isinstance(meta_lim, (int, float)) and meta_lim > 20.0 else (35.0 if emitter_p95 <= 46.0 else 55.0)
                ax1.axvline(lim_c, color="#ef6c00", ls="--", lw=1.1, alpha=0.8, label=f"{lim_c:.0f} °C emitter limit")
            if "dhw" in present_kinds:
                ax1.axvline(40.0, color="#00897b", ls=":", lw=1.0, alpha=0.75, label="40 °C DHW floor")
                ax1.axvline(65.0, color="#d32f2f", ls="-.", lw=1.0, alpha=0.75, label="65 °C HP DHW upper bound")

            combined = np.concatenate(all_vals) if all_vals else np.array([15.0, 65.0])
            ax1.set_xlim(min(13.0, float(np.min(combined)) - 1.5), max(45.0, float(np.max(combined)) + 2.0))
            ax1.set_ylim(0.0, 102.0)
            ax1.set_xlabel("Temperature [°C]")
            ax1.set_ylabel("Exceedance Probability (% of time ≥ T)")
            ax1.set_title("A. Temperature Exceedance Curves (Read Any Threshold % Instantly)")
            ax1.grid(True)
            ax1.legend(loc="upper right", fontsize=8.0, framealpha=0.92)

        if has_weekly:
            ax2 = axes_list[ax_idx]
            common_index = weekly_series[0][1].index
            stack_arrays = [s.reindex(common_index, fill_value=0.0).to_numpy(dtype=float) for _, s, _ in weekly_series]
            stack_labels = [lab for lab, _, _ in weekly_series]
            stack_colors = [col for _, _, col in weekly_series]
            ax2.stackplot(common_index, *stack_arrays, labels=stack_labels, colors=stack_colors, alpha=0.85)
            ax2.xaxis.set_major_formatter(mdates.DateFormatter("%b"))
            ax2.set_ylabel("Weekly Thermal Energy [kWh/week]")
            letter = "B" if has_ecdf else "A"
            ax2.set_title(f"{letter}. Weekly Building Thermal Supply & Internal/Solar Gains")
            ax2.grid(True, axis="y")
            ax2.legend(loc="upper center", fontsize=8.3, framealpha=0.92)

        paths = save_figure(fig, context.output_dir, CHART_STEM, formats=context.formats, dpi=context.dpi)

    return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, paths=paths)
