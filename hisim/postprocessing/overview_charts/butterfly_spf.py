"""Monthly Butterfly Electricity Balance & True Energy-Weighted SPF overview chart (Chart 06).

Renders a two-panel monthly summary:
- Panel A: Electricity butterfly balance (PV+battery self-supply and grid import upward vs
  household, heat-pump, and export flows downward) overlaid with self-sufficiency rate.
- Panel B: Monthly thermal supply bars overlaid with true energy-weighted monthly
  ``SPF = sum(Q_th) / sum(E_el)`` for space heating, DHW, and total operation.
"""

from __future__ import annotations

from typing import Final, List, Optional

import numpy as np
import pandas as pd
from matplotlib.axes import Axes

from hisim.postprocessing.overview_charts.common import (
    MIN_DAYS_FOR_MONTHLY,
    MONTH_NAMES,
    OverviewChartContext,
    OverviewChartResult,
    create_figure,
    get_grid_export_in_kw,
    get_grid_import_in_kw,
    get_household_elec_in_kw,
    get_thermal_generator_series,
    overview_style,
    save_figure,
)

CHART_ID: Final[str] = "butterfly_spf"
CHART_STEM: Final[str] = "overview_06_monthly_butterfly_spf"


def _monthly_kwh(series_in_kw: Optional[pd.Series], month_index: pd.DatetimeIndex, timestep_in_hours: float) -> np.ndarray:
    """Integrate a power series in kW into monthly kWh aligned to *month_index*."""
    if series_in_kw is None:
        return np.zeros(len(month_index), dtype=float)
    monthly = (series_in_kw * timestep_in_hours).resample("ME").sum().reindex(month_index, fill_value=0.0)
    return np.asarray(monthly.to_numpy(dtype=float), dtype=float)


def render_butterfly_spf(context: OverviewChartContext) -> OverviewChartResult:
    """Render monthly electricity butterfly balance and energy-weighted thermal SPF."""
    df = context.results
    if not isinstance(df.index, pd.DatetimeIndex) or context.number_of_days < MIN_DAYS_FOR_MONTHLY:
        return OverviewChartResult(
            chart_id=CHART_ID,
            stem=CHART_STEM,
            skipped_reason=f"Requires at least {MIN_DAYS_FOR_MONTHLY} datetime-indexed days (got {context.number_of_days:.1f}).",
        )

    dt_h = context.timestep_in_hours
    imp_kw = get_grid_import_in_kw(df, dt_h)
    exp_kw = get_grid_export_in_kw(df, dt_h)
    hh_kw = get_household_elec_in_kw(df)
    gen = get_thermal_generator_series(df)

    has_elec = any(s is not None for s in (imp_kw, exp_kw, hh_kw))
    has_thermal = gen is not None and (gen.thermal_sh_in_kw is not None or gen.thermal_dhw_in_kw is not None or gen.thermal_total_in_kw is not None)
    if not (has_elec or has_thermal):
        return OverviewChartResult(
            chart_id=CHART_ID,
            stem=CHART_STEM,
            skipped_reason="No electrical balance or thermal generator columns found.",
        )

    month_index = df.resample("ME").mean().index
    month_labels = [MONTH_NAMES[int(ts.month) - 1] for ts in month_index]
    x = np.arange(len(month_index), dtype=float)

    n_panels = int(has_elec) + int(has_thermal)
    with overview_style():
        fig = create_figure((14.5, 4.3 * n_panels), constrained_layout=True)
        axes_raw = fig.subplots(n_panels, 1)
        axes_list: List[Axes] = [axes_raw] if n_panels == 1 else list(axes_raw)
        fig.suptitle(
            "Monthly Butterfly Electricity Balance & True Energy-Weighted Thermal SPF",
            fontsize=13.0,
            fontweight="bold",
        )

        ax_idx = 0
        if has_elec:
            ax1 = axes_list[ax_idx]
            ax_idx += 1
            imp_kwh = _monthly_kwh(imp_kw, month_index, dt_h)
            exp_kwh = _monthly_kwh(exp_kw, month_index, dt_h)
            hh_kwh = _monthly_kwh(hh_kw, month_index, dt_h)
            hp_sh_e_kwh = _monthly_kwh(gen.elec_sh_in_kw if gen is not None else None, month_index, dt_h)
            hp_dhw_e_kwh = _monthly_kwh(gen.elec_dhw_in_kw if gen is not None else None, month_index, dt_h)
            hp_tot_e_kwh = _monthly_kwh(gen.elec_total_in_kw if gen is not None else None, month_index, dt_h)
            if float(np.sum(hp_sh_e_kwh + hp_dhw_e_kwh)) < 1e-3 and float(np.sum(hp_tot_e_kwh)) > 1e-3:
                hp_sh_e_kwh = hp_tot_e_kwh

            demand_kwh = hh_kwh + np.maximum(hp_tot_e_kwh, hp_sh_e_kwh + hp_dhw_e_kwh)
            pv_self_kwh = np.maximum(demand_kwh - imp_kwh, 0.0)
            ssr_pct = np.where(demand_kwh > 1e-3, 100.0 * np.clip(1.0 - imp_kwh / np.maximum(demand_kwh, 1e-6), 0.0, 1.0), np.nan)

            bar_w = 0.62
            if float(np.sum(pv_self_kwh)) > 1e-3:
                ax1.bar(x, pv_self_kwh, bar_w, color="#2e7d32", label="PV + Battery Self-Supplied (↑)")
            ax1.bar(x, imp_kwh, bar_w, bottom=pv_self_kwh, color="#c62828", label="Grid Import (↑)")

            down_bottom = np.zeros_like(x)
            if float(np.sum(hh_kwh)) > 1e-3:
                ax1.bar(x, -hh_kwh, bar_w, bottom=down_bottom, color="#546e7a", label="Household Load (↓)")
                down_bottom = down_bottom - hh_kwh
            if float(np.sum(hp_sh_e_kwh)) > 1e-3:
                ax1.bar(x, -hp_sh_e_kwh, bar_w, bottom=down_bottom, color="#ef6c00", label="HP Space Heating Elec (↓)")
                down_bottom = down_bottom - hp_sh_e_kwh
            if float(np.sum(hp_dhw_e_kwh)) > 1e-3:
                ax1.bar(x, -hp_dhw_e_kwh, bar_w, bottom=down_bottom, color="#fbc02d", label="HP DHW Elec (↓)")
                down_bottom = down_bottom - hp_dhw_e_kwh
            if float(np.sum(exp_kwh)) > 1e-3:
                ax1.bar(x, -exp_kwh, bar_w, bottom=down_bottom, color="#81c784", alpha=0.65, label="Grid Export (↓)")

            ax1.axhline(0.0, color="#212121", lw=1.0)
            ax1.set_xticks(x)
            ax1.set_xticklabels(month_labels)
            ax1.set_ylabel("Electricity [kWh/month]\n← Demand/Export | Supply →")
            ax1.set_title("A. Monthly Electricity Butterfly Balance + Self-Sufficiency Rate")
            ax1.grid(True, axis="y")

            ax1r = ax1.twinx()
            if np.any(np.isfinite(ssr_pct)):
                ax1r.plot(x, ssr_pct, "o-", color="#0d47a1", lw=2.0, ms=5, label="Self-Sufficiency [%]")
            ax1r.set_ylim(0.0, 115.0)
            ax1r.set_ylabel("Self-Sufficiency [%]", color="#0d47a1")
            h1, l1 = ax1.get_legend_handles_labels()
            h2, l2 = ax1r.get_legend_handles_labels()
            ax1.legend(h1 + h2, l1 + l2, loc="lower left", ncol=4, fontsize=8.0, framealpha=0.92)

        if has_thermal and gen is not None:
            ax2 = axes_list[ax_idx]
            sh_q_kwh = _monthly_kwh(gen.thermal_sh_in_kw, month_index, dt_h)
            dhw_q_kwh = _monthly_kwh(gen.thermal_dhw_in_kw, month_index, dt_h)
            tot_q_kwh = _monthly_kwh(gen.thermal_total_in_kw, month_index, dt_h)
            has_split = float(np.sum(dhw_q_kwh)) > 1e-3 and float(np.sum(sh_q_kwh)) > 1e-3

            if has_split:
                ax2.bar(x - 0.17, sh_q_kwh, 0.34, color="#ef6c00", alpha=0.85, label=f"{gen.label} Space Heating [kWh]")
                ax2.bar(x + 0.17, dhw_q_kwh, 0.34, color="#fbc02d", alpha=0.90, label=f"{gen.label} DHW [kWh]")
            else:
                ax2.bar(x, tot_q_kwh, 0.54, color="#ef6c00", alpha=0.85, label=f"{gen.label} Thermal Output [kWh]")

            ax2.set_xticks(x)
            ax2.set_xticklabels(month_labels)
            ax2.set_ylabel("Thermal Energy [kWh/month]")
            panel_letter = "B" if has_elec else "A"
            ax2.set_title(f"{panel_letter}. Monthly Thermal Output & True Energy-Weighted SPF (ΣQ_th / ΣE_el)")
            ax2.grid(True, axis="y")

            sh_e_kwh = _monthly_kwh(gen.elec_sh_in_kw, month_index, dt_h)
            dhw_e_kwh = _monthly_kwh(gen.elec_dhw_in_kw, month_index, dt_h)
            tot_e_kwh = _monthly_kwh(gen.elec_total_in_kw, month_index, dt_h)
            has_spf = gen.is_heat_pump and float(np.sum(tot_e_kwh)) > 1.0

            if has_spf:
                ax2r = ax2.twinx()
                spf_sh = np.where(sh_e_kwh > 1.0, sh_q_kwh / np.maximum(sh_e_kwh, 1e-6), np.nan)
                spf_dhw = np.where(dhw_e_kwh > 1.0, dhw_q_kwh / np.maximum(dhw_e_kwh, 1e-6), np.nan)
                spf_tot = np.where(tot_e_kwh > 1.0, tot_q_kwh / np.maximum(tot_e_kwh, 1e-6), np.nan)
                if np.any(np.isfinite(spf_sh)):
                    ax2r.plot(x, spf_sh, "o-", color="#bf360c", lw=2.0, label="Monthly SPF_SH (ΣQ/ΣE)")
                if np.any(np.isfinite(spf_dhw)):
                    ax2r.plot(x, spf_dhw, "s-", color="#00695c", lw=1.8, label="Monthly SPF_DHW (ΣQ/ΣE)")
                if np.any(np.isfinite(spf_tot)):
                    ax2r.plot(x, spf_tot, "^--", color="#263238", lw=1.6, label="Monthly SPF_Total (ΣQ/ΣE)")
                ax2r.axhline(1.0, color="#b71c1c", ls=":", lw=0.9, alpha=0.7)
                all_spfs = np.concatenate([spf_sh[np.isfinite(spf_sh)], spf_dhw[np.isfinite(spf_dhw)], spf_tot[np.isfinite(spf_tot)]])
                y_spf_max = max(5.5, float(np.max(all_spfs)) + 0.8) if all_spfs.size else 6.0
                ax2r.set_ylim(0.0, y_spf_max)
                ax2r.set_ylabel("Energy-Weighted Monthly SPF [-]")
                h1, l1 = ax2.get_legend_handles_labels()
                h2, l2 = ax2r.get_legend_handles_labels()
                ax2.legend(h1 + h2, l1 + l2, loc="upper right", ncol=2, fontsize=8.0, framealpha=0.92)
            else:
                ax2.legend(loc="upper right", fontsize=8.0, framealpha=0.92)

        paths = save_figure(fig, context.output_dir, CHART_STEM, formats=context.formats, dpi=context.dpi)

    return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, paths=paths)
