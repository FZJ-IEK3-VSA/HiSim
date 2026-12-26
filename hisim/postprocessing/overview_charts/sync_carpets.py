"""Synchronized Multi-Track Carpet Strips overview chart (Chart 01).

Renders up to five vertically aligned 24h x N-day carpet strips sharing the exact calendar
day axis: signed net grid power, battery state of charge, EMS temperature raise, emitter
inlet temperature with design-limit contour, and indoor air temperature. Tracks whose
underlying sensors are absent from the run are omitted dynamically.
"""

from __future__ import annotations

from typing import Final, List, Tuple

import numpy as np
import pandas as pd
from matplotlib.axes import Axes
from matplotlib.colors import TwoSlopeNorm

from hisim.postprocessing.overview_charts.common import (
    MIN_DAYS_FOR_CARPET,
    CarpetGrid,
    OverviewChartContext,
    OverviewChartResult,
    create_figure,
    get_battery_soc_in_percent,
    get_emitter_inlet_temp_in_celsius,
    get_ems_temp_shift_in_kelvin,
    get_indoor_air_temp_in_celsius,
    get_signed_net_grid_in_kw,
    overview_style,
    reshape_to_carpet,
    save_figure,
)

CHART_ID: Final[str] = "sync_carpets"
CHART_STEM: Final[str] = "overview_01_synchronized_carpets"
_TRACK_LETTERS: Final[Tuple[str, ...]] = ("A", "B", "C", "D", "E")


def _style_carpet_axis(ax: Axes, grid: CarpetGrid, title: str, *, show_xticks: bool) -> None:
    """Format shared time-of-day y-axis and calendar-month x-axis ticks for one carpet track."""
    ax.set_title(title, loc="left", pad=4.0, fontsize=10.0)
    steps = grid.steps_per_day
    y_ticks = [0, steps * 0.25, steps * 0.5, steps * 0.75, max(steps - 1, 1)]
    ax.set_yticks(y_ticks)
    ax.set_yticklabels(["00:00", "06:00", "12:00", "18:00", "24:00"], fontsize=8.5)
    ax.set_xticks(list(grid.month_midpoints))
    if show_xticks:
        ax.set_xticklabels(list(grid.month_labels), fontsize=9.0)
    else:
        ax.set_xticklabels([])
    for x_boundary in grid.month_starts[1:]:
        ax.axvline(x_boundary - 0.5, color="white", alpha=0.35, lw=0.6)


def _robust_diverging_norm(matrix: np.ndarray, *, vcenter: float, min_span: float = 0.5) -> TwoSlopeNorm:
    """Build a valid ``TwoSlopeNorm`` centered at *vcenter* even for one-sided or flat data."""
    finite = matrix[np.isfinite(matrix)]
    if finite.size == 0:
        return TwoSlopeNorm(vmin=vcenter - min_span, vcenter=vcenter, vmax=vcenter + min_span)
    raw_min = float(np.percentile(finite, 0.5))
    raw_max = float(np.percentile(finite, 99.5))
    vmin = min(raw_min, vcenter - min_span)
    vmax = max(raw_max, vcenter + min_span)
    return TwoSlopeNorm(vmin=vmin, vcenter=vcenter, vmax=vmax)


def _infer_emitter_design_limit_in_celsius(series: pd.Series, context: OverviewChartContext) -> float:
    """Infer emitter design supply temperature limit in °C from metadata or operating range."""
    meta_limit = context.metadata.get("design_supply_temp_in_celsius")
    if isinstance(meta_limit, (int, float)) and meta_limit > 20.0:
        return float(meta_limit)
    p95 = float(np.nanpercentile(series.to_numpy(dtype=float), 95))
    return 35.0 if p95 <= 46.0 else 55.0


def render_sync_carpets(context: OverviewChartContext) -> OverviewChartResult:
    """Render synchronized multi-track carpet strips for all available system channels."""
    if context.number_of_days < MIN_DAYS_FOR_CARPET:
        return OverviewChartResult(
            chart_id=CHART_ID,
            stem=CHART_STEM,
            skipped_reason=f"Requires at least {MIN_DAYS_FOR_CARPET} days (got {context.number_of_days:.1f}).",
        )

    df = context.results
    tracks: List[Tuple[str, pd.Series]] = []
    grid_kw = get_signed_net_grid_in_kw(df, context.timestep_in_hours)
    if grid_kw is not None:
        tracks.append(("grid", grid_kw))
    soc_pct = get_battery_soc_in_percent(df)
    if soc_pct is not None:
        tracks.append(("soc", soc_pct))
    ems_shift = get_ems_temp_shift_in_kelvin(df)
    if ems_shift is not None and float(np.nanmax(np.abs(ems_shift.to_numpy(dtype=float)))) > 1e-6:
        tracks.append(("ems", ems_shift))
    emitter_in = get_emitter_inlet_temp_in_celsius(df)
    if emitter_in is not None:
        tracks.append(("emitter", emitter_in))
    indoor_temp = get_indoor_air_temp_in_celsius(df)
    if indoor_temp is not None:
        tracks.append(("indoor", indoor_temp))

    if not tracks:
        return OverviewChartResult(
            chart_id=CHART_ID,
            stem=CHART_STEM,
            skipped_reason="No compatible grid, battery, EMS, emitter, or indoor temperature columns found.",
        )

    grids: List[Tuple[str, pd.Series, CarpetGrid]] = []
    for kind, series in tracks:
        carpet = reshape_to_carpet(series, context.steps_per_day)
        if carpet is not None:
            grids.append((kind, series, carpet))

    if not grids:
        return OverviewChartResult(
            chart_id=CHART_ID,
            stem=CHART_STEM,
            skipped_reason="Results index is not a regular datetime grid for carpet reshaping.",
        )

    n_tracks = len(grids)
    with overview_style():
        fig = create_figure((15.0, max(3.0, 2.3 * n_tracks)), constrained_layout=True)
        axes_arr = fig.subplots(n_tracks, 1)
        axes_list: List[Axes] = [axes_arr] if n_tracks == 1 else list(axes_arr)
        fig.suptitle(
            "Synchronized Multi-Track System Carpets — Diurnal & Seasonal Cause-and-Effect",
            fontsize=13.0,
            fontweight="bold",
        )

        for idx, ((kind, series, carpet), ax) in enumerate(zip(grids, axes_list, strict=False)):
            letter = _TRACK_LETTERS[idx] if idx < len(_TRACK_LETTERS) else str(idx + 1)
            show_xticks = idx == n_tracks - 1
            if kind == "grid":
                norm = _robust_diverging_norm(carpet.matrix, vcenter=0.0, min_span=1.0)
                im = ax.imshow(carpet.matrix, aspect="auto", origin="lower", cmap="RdBu_r", norm=norm)
                title = f"{letter}. Signed Net Grid Power [kW] — Blue = Import, White = Zero, Red = Export"
                _style_carpet_axis(ax, carpet, title, show_xticks=show_xticks)
                cb = fig.colorbar(im, ax=ax, pad=0.01, aspect=14)
                cb.set_label("kW (+ export)", fontsize=8.5)
            elif kind == "soc":
                mean_soc = float(np.nanmean(carpet.matrix))
                im = ax.imshow(carpet.matrix, aspect="auto", origin="lower", cmap="YlGn", vmin=0.0, vmax=100.0)
                title = f"{letter}. Battery State of Charge [%] — Mean SOC {mean_soc:.1f}%"
                _style_carpet_axis(ax, carpet, title, show_xticks=show_xticks)
                cb = fig.colorbar(im, ax=ax, pad=0.01, aspect=14)
                cb.set_label("SOC [%]", fontsize=8.5)
            elif kind == "ems":
                vmax = max(10.0, float(np.nanmax(carpet.matrix)))
                im = ax.imshow(carpet.matrix, aspect="auto", origin="lower", cmap="Oranges", vmin=0.0, vmax=vmax)
                title = f"{letter}. EMS PV-Surplus Temperature Raise [K] (max {float(np.nanmax(carpet.matrix)):.1f} K)"
                _style_carpet_axis(ax, carpet, title, show_xticks=show_xticks)
                cb = fig.colorbar(im, ax=ax, pad=0.01, aspect=14)
                cb.set_label("Raise [K]", fontsize=8.5)
            elif kind == "emitter":
                limit_c = _infer_emitter_design_limit_in_celsius(series, context)
                vmin = min(18.0, float(np.nanpercentile(carpet.matrix, 1)))
                vmax = max(limit_c + 8.0, float(np.nanpercentile(carpet.matrix, 99.5)))
                im = ax.imshow(carpet.matrix, aspect="auto", origin="lower", cmap="inferno", vmin=vmin, vmax=vmax)
                hours_above = float(np.sum(carpet.matrix > limit_c)) * context.timestep_in_hours
                if float(np.nanmin(carpet.matrix)) < limit_c < float(np.nanmax(carpet.matrix)):
                    ax.contour(carpet.matrix, levels=[limit_c], colors=["#00e5ff"], linewidths=0.7)
                title = f"{letter}. Emitter Inlet Temperature [°C] — Cyan contour = {limit_c:.0f} °C limit ({hours_above:,.0f} h above)"
                _style_carpet_axis(ax, carpet, title, show_xticks=show_xticks)
                cb = fig.colorbar(im, ax=ax, pad=0.01, aspect=14)
                cb.set_label("°C", fontsize=8.5)
            elif kind == "indoor":
                t_min = float(np.nanmin(carpet.matrix))
                t_max = float(np.nanmax(carpet.matrix))
                norm = TwoSlopeNorm(vmin=min(14.0, t_min), vcenter=21.5, vmax=max(30.0, t_max))
                im = ax.imshow(carpet.matrix, aspect="auto", origin="lower", cmap="coolwarm", norm=norm)
                if t_min < 17.5:
                    min_coords = np.unravel_index(int(np.nanargmin(carpet.matrix)), carpet.matrix.shape)
                    row_idx = int(min_coords[0])
                    col_idx = int(min_coords[1])
                    min_date = carpet.day_dates[col_idx]
                    text_x = max(10, col_idx - max(15, carpet.matrix.shape[1] // 8))
                    if col_idx < carpet.matrix.shape[1] // 4:
                        text_x = min(carpet.matrix.shape[1] - 20, col_idx + max(15, carpet.matrix.shape[1] // 8))
                    text_y = min(carpet.steps_per_day * 0.72, max(carpet.steps_per_day * 0.25, float(row_idx) + carpet.steps_per_day * 0.35))
                    ax.annotate(
                        f"{min_date:%b %d}: {t_min:.2f} °C",
                        xy=(float(col_idx), float(row_idx)),
                        xytext=(float(text_x), float(text_y)),
                        color="white",
                        fontsize=8.5,
                        fontweight="bold",
                        bbox={"boxstyle": "round,pad=0.25", "fc": "#1a237e", "ec": "white", "lw": 0.8},
                        arrowprops={"arrowstyle": "->", "color": "white", "lw": 1.2},
                    )
                title = f"{letter}. Indoor Air Temperature [°C] — Min {t_min:.1f} °C / Max {t_max:.1f} °C"
                _style_carpet_axis(ax, carpet, title, show_xticks=show_xticks)
                cb = fig.colorbar(im, ax=ax, pad=0.01, aspect=14)
                cb.set_label("°C", fontsize=8.5)

        paths = save_figure(fig, context.output_dir, CHART_STEM, formats=context.formats, dpi=context.dpi)

    return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, paths=paths)
