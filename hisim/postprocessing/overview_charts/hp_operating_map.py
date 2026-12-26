"""Heat Pump Operating Map & Bivalence Diagram overview chart (Chart 02).

Renders a two-panel engineering figure for heat-pump systems:
- Panel A: Realized step COP (``P_th / P_el``) versus outdoor temperature colored by
  supply temperature, with theoretical Carnot reference envelopes and frost/defrost zone.
- Panel B: Space-heating thermal modulation hexbin density versus outdoor temperature,
  overlaid with defrost points, backup heating-rod activations, and daily building load.
"""

from __future__ import annotations

from typing import Final, Optional

import numpy as np
import pandas as pd

from hisim.postprocessing.overview_charts.common import (
    OverviewChartContext,
    OverviewChartResult,
    create_figure,
    get_building_heat_delivered_in_kw,
    get_hp_series,
    get_outdoor_temp_in_celsius,
    overview_style,
    save_figure,
)

CHART_ID: Final[str] = "hp_operating_map"
CHART_STEM: Final[str] = "overview_02_hp_operating_map"
_ACTIVE_THRESHOLD_IN_KW: Final[float] = 0.05


def _infer_rated_power_in_kw(active_thermal_in_kw: np.ndarray, context: OverviewChartContext) -> Optional[float]:
    """Return rated heating power in kW from metadata or high-quantile thermal output."""
    meta_rated = context.metadata.get("rated_heating_power_in_kw")
    if isinstance(meta_rated, (int, float)) and meta_rated > 0:
        return float(meta_rated)
    if active_thermal_in_kw.size < 10:
        return None
    return float(np.nanpercentile(active_thermal_in_kw, 98.5))


def render_hp_operating_map(context: OverviewChartContext) -> OverviewChartResult:
    """Render the heat-pump COP operating map and modulation/bivalence diagram."""
    df = context.results
    t_out_series = get_outdoor_temp_in_celsius(df)
    hp = get_hp_series(df)
    if t_out_series is None or hp is None:
        return OverviewChartResult(
            chart_id=CHART_ID,
            stem=CHART_STEM,
            skipped_reason="Requires outdoor temperature and heat-pump thermal/electrical columns.",
        )

    zeros = np.zeros(len(df), dtype=float)
    t_out_in_c = t_out_series.to_numpy(dtype=float)
    p_sh_in_kw = hp.thermal_sh_in_kw.to_numpy(dtype=float) if hp.thermal_sh_in_kw is not None else zeros
    p_dhw_in_kw = hp.thermal_dhw_in_kw.to_numpy(dtype=float) if hp.thermal_dhw_in_kw is not None else zeros
    e_sh_in_kw = hp.elec_sh_in_kw.to_numpy(dtype=float) if hp.elec_sh_in_kw is not None else zeros
    e_dhw_in_kw = hp.elec_dhw_in_kw.to_numpy(dtype=float) if hp.elec_dhw_in_kw is not None else zeros
    if hp.elec_sh_in_kw is None and hp.elec_total_in_kw is not None and hp.thermal_dhw_in_kw is None:
        e_sh_in_kw = hp.elec_total_in_kw.to_numpy(dtype=float)

    mask_sh = (p_sh_in_kw > _ACTIVE_THRESHOLD_IN_KW) & (e_sh_in_kw > _ACTIVE_THRESHOLD_IN_KW)
    mask_dhw = (p_dhw_in_kw > _ACTIVE_THRESHOLD_IN_KW) & (e_dhw_in_kw > _ACTIVE_THRESHOLD_IN_KW)
    if not (np.any(mask_sh) or np.any(mask_dhw)):
        return OverviewChartResult(
            chart_id=CHART_ID,
            stem=CHART_STEM,
            skipped_reason="No active heat-pump operating steps found in results.",
        )

    cop_sh = np.where(mask_sh, p_sh_in_kw / np.maximum(e_sh_in_kw, 1e-6), np.nan)
    cop_dhw = np.where(mask_dhw, p_dhw_in_kw / np.maximum(e_dhw_in_kw, 1e-6), np.nan)
    t_sup_sh_in_c = hp.supply_temp_sh_in_celsius.to_numpy(dtype=float) if hp.supply_temp_sh_in_celsius is not None else None
    t_sup_dhw_in_c = hp.supply_temp_dhw_in_celsius.to_numpy(dtype=float) if hp.supply_temp_dhw_in_celsius is not None else None
    defrost_in_kw = hp.defrost_heat_in_kw.to_numpy(dtype=float) if hp.defrost_heat_in_kw is not None else zeros
    rod_in_kw = hp.elec_rod_in_kw.to_numpy(dtype=float) if hp.elec_rod_in_kw is not None else zeros
    bldg_heat_in_kw = get_building_heat_delivered_in_kw(df)

    finite_t_out = t_out_in_c[np.isfinite(t_out_in_c)]
    x_min = min(-11.0, float(np.min(finite_t_out)) - 1.5)
    x_max = max(26.0, float(np.max(finite_t_out)) + 1.5)
    valid_cops = np.concatenate([cop_sh[mask_sh], cop_dhw[mask_dhw]])
    y_cop_max = min(9.5, max(6.5, float(np.nanpercentile(valid_cops, 99.0)) + 1.0))

    with overview_style():
        fig = create_figure((15.0, 6.2), constrained_layout=True)
        ax1, ax2 = fig.subplots(1, 2)
        fig.suptitle(
            "Heat Pump Operating Map & Bivalence Diagram — Realized COP, Carnot Envelope & Modulation",
            fontsize=13.0,
            fontweight="bold",
        )

        # Panel A: COP vs outdoor temperature colored by supply temperature
        mappable = None
        if np.any(mask_sh):
            if t_sup_sh_in_c is not None:
                mappable = ax1.scatter(
                    t_out_in_c[mask_sh],
                    cop_sh[mask_sh],
                    c=t_sup_sh_in_c[mask_sh],
                    cmap="plasma",
                    vmin=25.0,
                    vmax=70.0,
                    s=6,
                    alpha=0.45,
                    label="Space Heating (effective COP)",
                    rasterized=True,
                )
            else:
                ax1.scatter(
                    t_out_in_c[mask_sh],
                    cop_sh[mask_sh],
                    color="#1565c0",
                    s=6,
                    alpha=0.45,
                    label="Space Heating (effective COP)",
                    rasterized=True,
                )
        if np.any(mask_dhw):
            if t_sup_dhw_in_c is not None:
                sc_dhw = ax1.scatter(
                    t_out_in_c[mask_dhw],
                    cop_dhw[mask_dhw],
                    c=t_sup_dhw_in_c[mask_dhw],
                    cmap="plasma",
                    vmin=25.0,
                    vmax=70.0,
                    s=12,
                    marker="^",
                    alpha=0.65,
                    edgecolors="none",
                    label="DHW (▲)",
                    rasterized=True,
                )
                if mappable is None:
                    mappable = sc_dhw
            else:
                ax1.scatter(
                    t_out_in_c[mask_dhw],
                    cop_dhw[mask_dhw],
                    color="#d84315",
                    s=12,
                    marker="^",
                    alpha=0.65,
                    label="DHW (▲)",
                    rasterized=True,
                )

        t_grid = np.linspace(x_min + 1.0, x_max - 1.0, 200)
        for t_sup_ref, ls, color in ((35.0, "--", "#00897b"), (55.0, ":", "#d84315")):
            carnot_cop = 0.45 * (t_sup_ref + 273.15) / np.maximum(t_sup_ref - t_grid, 5.0)
            ax1.plot(t_grid, np.clip(carnot_cop, 1.0, y_cop_max), ls=ls, color=color, lw=1.6, label=f"Carnot ref (η=0.45, T_sup={t_sup_ref:.0f} °C)")
        ax1.axvspan(-5.0, 7.0, color="#bbdefb", alpha=0.22, label="Frost/defrost window (-5..+7 °C)")
        ax1.set_xlim(x_min, x_max)
        ax1.set_ylim(1.0, y_cop_max)
        ax1.set_xlabel("Outdoor Air Temperature [°C]")
        ax1.set_ylabel("Effective Step COP (P_th / P_el) [-]")
        ax1.set_title("A. Realized COP vs Outdoor Temp (colored by supply temp)")
        ax1.grid(True)
        ax1.legend(loc="upper left", fontsize=8.0, framealpha=0.92)
        if mappable is not None:
            cb1 = fig.colorbar(mappable, ax=ax1, pad=0.015)
            cb1.set_label("HP Supply Temperature [°C]")

        # Panel B: Thermal modulation hexbin, defrost, backup rod, and daily load line
        p_tot_in_kw = p_sh_in_kw + p_dhw_in_kw
        mod_mask = mask_sh if np.any(mask_sh) else mask_dhw
        mod_power_in_kw = p_sh_in_kw[mod_mask] if np.any(mask_sh) else p_dhw_in_kw[mod_mask]
        hb = ax2.hexbin(t_out_in_c[mod_mask], mod_power_in_kw, gridsize=36, cmap="YlGnBu", mincnt=1, bins="log")

        mask_defrost = defrost_in_kw > _ACTIVE_THRESHOLD_IN_KW
        if np.any(mask_defrost):
            defrost_hours = float(np.sum(mask_defrost)) * context.timestep_in_hours
            ax2.scatter(
                t_out_in_c[mask_defrost],
                p_tot_in_kw[mask_defrost],
                color="#ef6c00",
                s=14,
                alpha=0.65,
                label=f"Defrost active ({int(np.sum(mask_defrost))} steps / {defrost_hours:.0f} h)",
                zorder=4,
            )
        mask_rod = rod_in_kw > _ACTIVE_THRESHOLD_IN_KW
        if np.any(mask_rod):
            ax2.scatter(
                t_out_in_c[mask_rod],
                p_tot_in_kw[mask_rod],
                color="#d50000",
                marker="X",
                s=45,
                label=f"Backup rod active ({int(np.sum(mask_rod))} steps)",
                zorder=5,
            )
        if bldg_heat_in_kw is not None and isinstance(df.index, pd.DatetimeIndex):
            daily_t = t_out_series.resample("D").mean()
            daily_q = bldg_heat_in_kw.resample("D").mean()
            mask_hd = daily_q > 0.1
            if bool(mask_hd.any()):
                ax2.scatter(daily_t[mask_hd], daily_q[mask_hd], color="#212121", s=12, alpha=0.55, label="Daily mean building heat load", zorder=3)

        rated_in_kw = _infer_rated_power_in_kw(mod_power_in_kw, context)
        if rated_in_kw is not None and rated_in_kw > 0:
            ax2.axhline(rated_in_kw, color="#37474f", ls="--", lw=1.2, label=f"HP high output ({rated_in_kw:.2f} kW)")
            min_mod_in_kw = float(np.nanpercentile(mod_power_in_kw, 5.0))
            if min_mod_in_kw < 0.85 * rated_in_kw:
                ax2.axhline(min_mod_in_kw, color="#78909c", ls=":", lw=1.2, label=f"HP low modulation ({min_mod_in_kw:.2f} kW)")

        design_t_out = float(context.metadata.get("design_outdoor_temp_in_celsius", -7.0))
        if x_min <= design_t_out <= x_max:
            ax2.axvline(design_t_out, color="#c62828", ls="-.", lw=1.0, alpha=0.7, label=f"Design outdoor temp ({design_t_out:.0f} °C)")

        y_max_kw = max(5.0, float(np.nanmax(p_tot_in_kw)) * 1.12)
        ax2.set_xlim(x_min, x_max)
        ax2.set_ylim(0.0, y_max_kw)
        ax2.set_xlabel("Outdoor Air Temperature [°C]")
        ax2.set_ylabel("Thermal Power [kW]")
        ax2.set_title("B. Modulation Density, Defrost Zone & Daily Load Line")
        ax2.grid(True)
        ax2.legend(loc="upper right", fontsize=8.0, framealpha=0.92)
        cb2 = fig.colorbar(hb, ax=ax2, pad=0.015)
        cb2.set_label("log10(steps in bin)")

        paths = save_figure(fig, context.output_dir, CHART_STEM, formats=context.formats, dpi=context.dpi)

    return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, paths=paths)
