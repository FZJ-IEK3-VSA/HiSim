"""Synchronized Multi-Track Carpet Strips overview chart (Chart 01).

Renders up to five vertically aligned 24h x N-day carpet strips sharing the exact calendar
day axis: signed net grid power, battery state of charge, EMS temperature raise, emitter
inlet temperature with design-limit contour, and indoor air temperature. A track whose
output the run does not publish is left out and the log says so; the title of a track that
shows one component names it.
"""

from __future__ import annotations

from typing import Final, List, Optional, Tuple

import numpy as np
import pandas as pd
from matplotlib.axes import Axes
from matplotlib.colors import TwoSlopeNorm

from hisim import log
from hisim.postprocessing.energy_balance.statistics import LoopStatistics
from hisim.postprocessing.overview_charts.columns import refuse_not_finite
from hisim.postprocessing.overview_charts.common import (
    MIN_DAYS_FOR_CARPET,
    CarpetGrid,
    OverviewChartContext,
    OverviewChartResult,
    create_figure,
    get_battery_soc_in_percent,
    get_emitter_inlet_temp_in_celsius,
    get_emitter_mass_flow_in_kg_per_second,
    get_ems_temp_shift_in_kelvin,
    get_indoor_air_temp_in_celsius,
    get_signed_net_grid_in_kw,
    overview_style,
    parse_column_name,
    reshape_to_carpet,
    save_figure,
)

CHART_ID: Final[str] = "sync_carpets"
CHART_STEM: Final[str] = "overview_01_synchronized_carpets"
_TRACK_LETTERS: Final[Tuple[str, ...]] = ("A", "B", "C", "D", "E")


def _style_carpet_axis(ax: Axes, grid: CarpetGrid, title: str, *, show_xticks: bool) -> None:
    """Format shared time-of-day y-axis and calendar-month x-axis ticks for one carpet track."""
    ax.set_title(title, loc="left", pad=4.0, fontsize=10.0)
    # Row i is centred on i and covers its step from i - 0.5 to i + 0.5, so midnight lies at -0.5.
    ax.set_yticks([grid.steps_per_day * share_of_day - 0.5 for share_of_day in (0.0, 0.25, 0.5, 0.75, 1.0)])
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
    raw_min, raw_max = np.percentile(matrix, (0.5, 99.5))
    return TwoSlopeNorm(vmin=min(float(raw_min), vcenter - min_span), vcenter=vcenter, vmax=max(float(raw_max), vcenter + min_span))


def _with_component(title: str, series: pd.Series) -> str:
    """Return the title followed by the component the series comes from, for example ``"Indoor Air Temperature [°C], Building"``.

    The name is the one in the results and not a label like "Battery Storage", so that a reader finds the column and can
    tell two batteries apart.
    """
    return f"{title}, {parse_column_name(str(series.name)).component_name}"


def _limit_label(context: OverviewChartContext, inlet_in_celsius: pd.Series, limit_in_celsius: float, *, has_contour: bool) -> str:
    """Return what the title says about the design supply: the limit and for how many hours the emitters got hotter water.

    Only steps in which water flows count. Without a published flow the hours are left out and the log says so.
    Example: ``", design supply 38 °C (cyan contour), 12 h above it with flow"``.
    """
    label = f", design supply {limit_in_celsius:.0f} °C{' (cyan contour)' if has_contour else ''}"
    flow_in_kg_per_second = get_emitter_mass_flow_in_kg_per_second(context.results)
    if flow_in_kg_per_second is None:
        log.warning(f"Overview chart '{CHART_ID}': the results have no water flow of the emitters, so the hours above the design supply are not counted.")
        return label
    refuse_not_finite({"emitter flow": flow_in_kg_per_second})
    hours_above = LoopStatistics.hours_above_design_supply(
        supply_temperature_in_celsius=inlet_in_celsius.to_numpy(),
        mass_flow_in_kg_per_second=flow_in_kg_per_second.to_numpy(),
        design_supply_limit_in_celsius=limit_in_celsius,
        seconds_per_timestep=context.timestep_in_seconds,
    )
    return f"{label}, {hours_above:,.0f} h above it with flow"


def _tracks_with_values(context: OverviewChartContext) -> List[Tuple[str, pd.Series]]:
    """Return the tracks of the chart the run has values for, from top to bottom, by their kind.

    Raises:
        ValueError: If a track has a value that is not finite.
    """
    df = context.results
    candidates = {
        "grid": get_signed_net_grid_in_kw(df, context.timestep_in_hours),
        "soc": get_battery_soc_in_percent(df),
        "ems": get_ems_temp_shift_in_kelvin(df),
        "emitter": get_emitter_inlet_temp_in_celsius(df),
        "indoor": get_indoor_air_temp_in_celsius(df),
    }
    refuse_not_finite(candidates)
    tracks: List[Tuple[str, pd.Series]] = []
    for kind, series in candidates.items():
        if series is None:
            log.information(f"Overview chart '{CHART_ID}': no component publishes the output of the track '{kind}'; the track is left out.")
        elif kind == "ems" and not (series > 1e-6).any():
            log.information(f"Overview chart '{CHART_ID}': the energy manager never raises a storage's set temperature; the track is left out.")
        else:
            tracks.append((kind, series))
    return tracks


def render_sync_carpets(context: OverviewChartContext) -> OverviewChartResult:
    """Render synchronized multi-track carpet strips for all available system channels."""
    if context.number_of_days < MIN_DAYS_FOR_CARPET:
        return OverviewChartResult(
            chart_id=CHART_ID,
            stem=CHART_STEM,
            skipped_reason=f"Requires at least {MIN_DAYS_FOR_CARPET} days (got {context.number_of_days:.1f}).",
        )

    tracks = _tracks_with_values(context)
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
            skipped_reason="The results are not whole days that begin at midnight.",
        )

    n_tracks = len(grids)
    with overview_style():
        fig = create_figure((15.0, max(3.0, 2.3 * n_tracks)))
        axes_arr = fig.subplots(n_tracks, 1)
        axes_list: List[Axes] = [axes_arr] if n_tracks == 1 else list(axes_arr)
        fig.suptitle(
            "Synchronized Multi-Track System Carpets — Diurnal & Seasonal Cause-and-Effect",
            fontsize=13.0,
            fontweight="bold",
        )

        for idx, ((kind, series, carpet), ax) in enumerate(zip(grids, axes_list, strict=False)):
            letter = _TRACK_LETTERS[idx]
            show_xticks = idx == n_tracks - 1
            if kind == "grid":
                norm = _robust_diverging_norm(carpet.matrix, vcenter=0.0, min_span=1.0)
                low, high = norm.vmin or 0.0, norm.vmax or 0.0
                im = ax.imshow(carpet.matrix, aspect="auto", origin="lower", cmap="RdBu_r", norm=norm)
                title = f"{letter}. Signed Net Grid Power [kW] — Blue = Import, White = Zero, Red = Export"
                _style_carpet_axis(ax, carpet, title, show_xticks=show_xticks)
                cb = fig.colorbar(im, ax=ax, pad=0.01, aspect=14, ticks=[low, 0.5 * low, 0.0, 0.5 * high, high], format="%.1f")
                cb.set_label("kW (+ export)", fontsize=8.5)
            elif kind == "soc":
                mean_soc = float(np.mean(carpet.matrix))
                im = ax.imshow(carpet.matrix, aspect="auto", origin="lower", cmap="YlGn", vmin=0.0, vmax=100.0)
                title = f"{letter}. {_with_component('Battery State of Charge [%]', series)} — Mean {mean_soc:.1f} %"
                _style_carpet_axis(ax, carpet, title, show_xticks=show_xticks)
                cb = fig.colorbar(im, ax=ax, pad=0.01, aspect=14)
                cb.set_label("SOC [%]", fontsize=8.5)
            elif kind == "ems":
                highest_raise_in_kelvin = float(np.max(carpet.matrix))
                im = ax.imshow(carpet.matrix, aspect="auto", origin="lower", cmap="Oranges", vmin=0.0, vmax=max(10.0, highest_raise_in_kelvin))
                title = f"{letter}. EMS Storage Temperature Raise [K], larger of space heating and hot water — Max {highest_raise_in_kelvin:.1f} K"
                _style_carpet_axis(ax, carpet, title, show_xticks=show_xticks)
                cb = fig.colorbar(im, ax=ax, pad=0.01, aspect=14)
                cb.set_label("Raise [K]", fontsize=8.5)
            elif kind == "emitter":
                limit_c: Optional[float] = context.metadata.get("design_supply_temp_in_celsius")
                t_min = float(np.min(carpet.matrix))
                t_max = float(np.max(carpet.matrix))
                vmin = min(18.0, float(np.percentile(carpet.matrix, 1)))
                vmax = max(vmin + 1.0, float(np.percentile(carpet.matrix, 99.5)), -np.inf if limit_c is None else limit_c + 8.0)
                im = ax.imshow(carpet.matrix, aspect="auto", origin="lower", cmap="inferno", vmin=vmin, vmax=vmax)
                title = f"{letter}. {_with_component('Emitter Inlet Temperature [°C]', series)} — Max {t_max:.1f} °C"
                if limit_c is not None:
                    crossed = t_min < limit_c < t_max and min(carpet.matrix.shape) >= 2
                    if crossed:
                        ax.contour(carpet.matrix, levels=[limit_c], colors=["#00e5ff"], linewidths=0.7)
                    title += _limit_label(context, series, limit_c, has_contour=crossed)
                _style_carpet_axis(ax, carpet, title, show_xticks=show_xticks)
                cb = fig.colorbar(im, ax=ax, pad=0.01, aspect=14)
                cb.set_label("°C", fontsize=8.5)
            elif kind == "indoor":
                row_idx, col_idx = (int(position) for position in np.unravel_index(int(np.argmin(carpet.matrix)), carpet.matrix.shape))
                t_min = float(carpet.matrix[row_idx, col_idx])
                t_max = float(np.max(carpet.matrix))
                norm = TwoSlopeNorm(vmin=min(14.0, t_min), vcenter=21.5, vmax=max(30.0, t_max))
                im = ax.imshow(carpet.matrix, aspect="auto", origin="lower", cmap="coolwarm", norm=norm)
                if t_min < 17.5:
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
                title = f"{letter}. {_with_component('Indoor Air Temperature [°C]', series)} — Min {t_min:.1f} °C / Max {t_max:.1f} °C"
                _style_carpet_axis(ax, carpet, title, show_xticks=show_xticks)
                cb = fig.colorbar(im, ax=ax, pad=0.01, aspect=14)
                cb.set_label("°C", fontsize=8.5)

        paths = save_figure(fig, context.output_dir, CHART_STEM, formats=context.formats, dpi=context.dpi)

    return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, paths=paths)
