"""Controller State-Machine Carpet Timeline, 48h Swimlane Gantt & Transition Counts (Chart 11).

Classifies every simulation step into physically accurate operating modes — distinguishing
normal Space Heating, Space Heating with coarse-step frost/defrost duty fraction, SH+EMS,
DHW, DHW+EMS, discrete Defrost Events, and Backup Heating Rod activations — and displays:
- Panel A: Full-window categorical operating-mode carpet (when >= 28 days).
- Panel B: 48-hour swimlane Gantt strip over the highest-activity switching window.
- Panel C: Top mode-switching transition counts flagging controller chatter.
"""

from __future__ import annotations

from typing import Dict, Final, Tuple

import matplotlib.dates as mdates
import numpy as np
import pandas as pd
from matplotlib.colors import BoundaryNorm, ListedColormap
from matplotlib.patches import Patch

from hisim.postprocessing.overview_charts.common import (
    MIN_DAYS_FOR_CARPET,
    OverviewChartContext,
    OverviewChartResult,
    create_figure,
    first_series,
    get_heating_season,
    get_hp_series,
    get_thermal_generator_series,
    overview_style,
    reshape_to_carpet,
    save_figure,
)

CHART_ID: Final[str] = "state_timeline"
CHART_STEM: Final[str] = "overview_11_controller_state_timeline"
_ACTIVE_KW: Final[float] = 0.05

STATE_OFF_SUMMER: Final[int] = 0
STATE_OFF_STANDBY: Final[int] = 1
STATE_SH_NORMAL: Final[int] = 2
STATE_SH_FROST_FRACTION: Final[int] = 3
STATE_SH_EMS: Final[int] = 4
STATE_DHW_NORMAL: Final[int] = 5
STATE_DHW_EMS: Final[int] = 6
STATE_DEFROST_EVENT: Final[int] = 7
STATE_BACKUP_ROD: Final[int] = 8

_STATE_META: Final[Tuple[Tuple[int, str, str], ...]] = (
    (STATE_OFF_SUMMER, "OFF (Summer / HS=0)", "#eceff1"),
    (STATE_OFF_STANDBY, "OFF (Winter Standby)", "#cfd8dc"),
    (STATE_SH_NORMAL, "Space Heating (Normal)", "#fb8c00"),
    (STATE_SH_FROST_FRACTION, "SH (Frost/Defrost Fraction)", "#d84315"),
    (STATE_SH_EMS, "Space Heating (+EMS Boost)", "#ffca28"),
    (STATE_DHW_NORMAL, "DHW Charging (Normal)", "#00897b"),
    (STATE_DHW_EMS, "DHW Charging (+EMS Boost)", "#7e57c2"),
    (STATE_DEFROST_EVENT, "Defrost Event", "#0288d1"),
    (STATE_BACKUP_ROD, "Backup Rod Active", "#d32f2f"),
)

_GANTT_LANES: Final[Tuple[Tuple[int, str, str], ...]] = (
    (STATE_BACKUP_ROD, "Backup Rod", "#d32f2f"),
    (STATE_DEFROST_EVENT, "Defrost Event", "#0288d1"),
    (STATE_DHW_EMS, "DHW + EMS", "#7e57c2"),
    (STATE_DHW_NORMAL, "DHW Normal", "#00897b"),
    (STATE_SH_EMS, "SH + EMS", "#ffca28"),
    (STATE_SH_FROST_FRACTION, "SH (Frost Frac.)", "#d84315"),
    (STATE_SH_NORMAL, "SH Normal", "#fb8c00"),
    (STATE_OFF_STANDBY, "Idle Standby", "#90a4ae"),
)


def classify_operating_states(context: OverviewChartContext) -> np.ndarray:
    """Classify each timestep into operating mode code 0..8 without conflating coarse defrost with backup rod."""
    df = context.results
    n = len(df)
    zeros = np.zeros(n, dtype=float)
    gen = get_thermal_generator_series(df)
    hp = get_hp_series(df)

    p_sh = gen.thermal_sh_in_kw.to_numpy(dtype=float) if (gen is not None and gen.thermal_sh_in_kw is not None) else zeros
    p_dhw = gen.thermal_dhw_in_kw.to_numpy(dtype=float) if (gen is not None and gen.thermal_dhw_in_kw is not None) else zeros
    p_tot = p_sh + p_dhw
    defrost = hp.defrost_heat_in_kw.to_numpy(dtype=float) if (hp is not None and hp.defrost_heat_in_kw is not None) else zeros
    rod = hp.elec_rod_in_kw.to_numpy(dtype=float) if (hp is not None and hp.elec_rod_in_kw is not None) else zeros

    ems_sh_s = first_series(df, field_names=("SpaceHeatingWaterStorageTemperatureModifier",))
    ems_dhw_s = first_series(df, field_names=("DomesticHotWaterStorageTemperatureModifier",))
    ems_sh = ems_sh_s.to_numpy(dtype=float) if ems_sh_s is not None else zeros
    ems_dhw = ems_dhw_s.to_numpy(dtype=float) if ems_dhw_s is not None else zeros

    hs_s = get_heating_season(df)
    hs = hs_s.to_numpy(dtype=float) if hs_s is not None else np.ones(n, dtype=float)

    state = np.full(n, STATE_OFF_SUMMER, dtype=int)
    state[hs > 0.5] = STATE_OFF_STANDBY
    state[(p_sh > _ACTIVE_KW) & (ems_sh <= 0.1)] = STATE_SH_NORMAL
    # Coarse-step time-averaged frost/defrost fraction remains Space Heating (distinct dark-orange shade)
    state[(p_sh > _ACTIVE_KW) & (defrost > _ACTIVE_KW) & (defrost < 0.5 * p_sh)] = STATE_SH_FROST_FRACTION
    state[(p_sh > _ACTIVE_KW) & (ems_sh > 0.1)] = STATE_SH_EMS
    state[(p_dhw > _ACTIVE_KW) & (ems_dhw <= 0.1)] = STATE_DHW_NORMAL
    state[(p_dhw > _ACTIVE_KW) & (ems_dhw > 0.1)] = STATE_DHW_EMS
    # Pure / dominant defrost event (e.g. 60 s reverse-cycle defrost step)
    state[(defrost > _ACTIVE_KW) & ((p_tot <= _ACTIVE_KW) | (defrost >= 0.5 * p_tot))] = STATE_DEFROST_EVENT
    # Backup heating rod gets its own distinct red state
    state[rod > _ACTIVE_KW] = STATE_BACKUP_ROD
    return state


def _select_gantt_window(state: np.ndarray, steps_per_day: int) -> slice:
    """Pick a 48h window with active heating/switching (preferring early winter if active)."""
    window_len = min(len(state), 2 * steps_per_day)
    if len(state) <= window_len:
        return slice(0, len(state))
    best_start = min(steps_per_day, len(state) - window_len)
    best_score = -1
    for day_start in range(0, len(state) - window_len + 1, max(1, steps_per_day)):
        chunk = state[day_start : day_start + window_len]
        transitions = int(np.sum(chunk[1:] != chunk[:-1]))
        active = int(np.sum(chunk >= STATE_SH_NORMAL))
        score = transitions * 4 + active
        if score > best_score:
            best_score = score
            best_start = day_start
    return slice(best_start, best_start + window_len)


def render_state_timeline(context: OverviewChartContext) -> OverviewChartResult:
    """Render categorical operating-mode carpet, 48h swimlane Gantt, and transition counts."""
    df = context.results
    if not isinstance(df.index, pd.DatetimeIndex) or len(df) < 4:
        return OverviewChartResult(
            chart_id=CHART_ID,
            stem=CHART_STEM,
            skipped_reason="Requires a datetime-indexed simulation with at least 4 steps.",
        )

    gen = get_thermal_generator_series(df)
    if gen is None:
        return OverviewChartResult(
            chart_id=CHART_ID,
            stem=CHART_STEM,
            skipped_reason="No thermal generator (heat pump, boiler, or district heating) columns found.",
        )

    state = classify_operating_states(context)
    if not np.any(state >= STATE_SH_NORMAL):
        return OverviewChartResult(
            chart_id=CHART_ID,
            stem=CHART_STEM,
            skipped_reason="Thermal generator remained inactive across the entire run.",
        )

    cmap = ListedColormap([color for _, _, color in _STATE_META])
    norm = BoundaryNorm(np.arange(-0.5, len(_STATE_META) + 0.5, 1.0), cmap.N)

    carpet = reshape_to_carpet(pd.Series(state.astype(float), index=df.index), context.steps_per_day) if context.number_of_days >= MIN_DAYS_FOR_CARPET else None
    has_carpet = carpet is not None

    with overview_style():
        if has_carpet and carpet is not None:
            fig = create_figure((15.5, 9.2), constrained_layout=True)
            gs = fig.add_gridspec(3, 1, height_ratios=[2.2, 1.15, 0.85])
            ax_carpet = fig.add_subplot(gs[0])
            ax_gantt = fig.add_subplot(gs[1])
            ax_trans = fig.add_subplot(gs[2])
        else:
            fig = create_figure((15.5, 5.8), constrained_layout=True)
            gs = fig.add_gridspec(2, 1, height_ratios=[1.25, 1.0])
            ax_carpet = None
            ax_gantt = fig.add_subplot(gs[0])
            ax_trans = fig.add_subplot(gs[1])

        fig.suptitle(
            "Controller State-Machine Timeline — Operating Mode Carpet, 48h Swimlane Gantt & Switching Counts",
            fontsize=13.0,
            fontweight="bold",
        )

        dt_h = context.timestep_in_hours
        if ax_carpet is not None and carpet is not None:
            ax_carpet.imshow(carpet.matrix, aspect="auto", origin="lower", cmap=cmap, norm=norm, interpolation="nearest")
            steps = carpet.steps_per_day
            ax_carpet.set_yticks([0, steps * 0.25, steps * 0.5, steps * 0.75, max(steps - 1, 1)])
            ax_carpet.set_yticklabels(["00:00", "06:00", "12:00", "18:00", "24:00"])
            ax_carpet.set_xticks(list(carpet.month_midpoints))
            ax_carpet.set_xticklabels(list(carpet.month_labels), fontsize=9.5, fontweight="bold")
            for x_bound in carpet.month_starts[1:]:
                ax_carpet.axvline(x_bound - 0.5, color="white", alpha=0.5, lw=0.7)
            ax_carpet.set_title("A. Full-Window Operating Mode Carpet (Every Step Color-Coded by Dominant Mode)", loc="left")
            patches = [
                Patch(facecolor=col, edgecolor="#455a64", lw=0.5, label=f"{lab} ({int(np.sum(state == code)) * dt_h:,.1f} h)")
                for code, lab, col in _STATE_META
            ]
            ax_carpet.legend(handles=patches, loc="upper center", bbox_to_anchor=(0.5, -0.11), ncol=3, fontsize=8.1, frameon=True)

        # Swimlane Gantt zoom
        sl = _select_gantt_window(state, context.steps_per_day)
        sub_state = state[sl]
        sub_idx = df.index[sl]
        step_days = dt_h / 24.0
        t_nums = np.asarray(mdates.date2num(sub_idx), dtype=float)
        for row_i, (code, _label, color) in enumerate(_GANTT_LANES):
            bars = [(float(t_nums[i]), step_days) for i in np.where(sub_state == code)[0]]
            if bars:
                ax_gantt.broken_barh(bars, (row_i - 0.38, 0.76), facecolors=color, edgecolors="none")
        ax_gantt.set_yticks(list(range(len(_GANTT_LANES))))
        ax_gantt.set_yticklabels([lab for _, lab, _ in _GANTT_LANES], fontsize=8.3)
        ax_gantt.xaxis.set_major_formatter(mdates.DateFormatter("%b %d %H:%M"))
        ax_gantt.set_xlim(float(t_nums[0]), float(t_nums[-1]) + step_days)
        gantt_letter = "B" if has_carpet else "A"
        ax_gantt.set_title(
            f"{gantt_letter}. 48-Hour Peak-Switching Swimlane Gantt ({sub_idx[0]:%Y-%m-%d} to {sub_idx[-1]:%Y-%m-%d})",
            loc="left",
        )
        ax_gantt.grid(True, axis="x")

        # Top mode transitions
        trans_counts: Dict[str, int] = {}
        short_names = {code: lab.split(" (", maxsplit=1)[0] for code, lab, _ in _STATE_META}
        short_names[STATE_SH_FROST_FRACTION] = "SH (Frost)"
        short_names[STATE_SH_EMS] = "SH + EMS"
        short_names[STATE_DHW_EMS] = "DHW + EMS"
        for prev_code, next_code in zip(state[:-1], state[1:], strict=False):
            if prev_code != next_code:
                key = f"{short_names[int(prev_code)]} → {short_names[int(next_code)]}"
                trans_counts[key] = trans_counts.get(key, 0) + 1
        top_transitions = sorted(trans_counts.items(), key=lambda kv: kv[1], reverse=True)[:8]
        trans_letter = "C" if has_carpet else "B"
        if top_transitions:
            t_labs = [k for k, _ in reversed(top_transitions)]
            t_vals = [v for _, v in reversed(top_transitions)]
            ax_trans.barh(list(range(len(t_labs))), t_vals, color="#455a64", alpha=0.85)
            pad_t = max(1.0, float(max(t_vals)) * 0.015)
            for i, v in enumerate(t_vals):
                ax_trans.text(float(v) + pad_t, float(i), f"{v:,}×", va="center", fontsize=8.5, fontweight="bold")
            ax_trans.set_yticks(list(range(len(t_labs))))
            ax_trans.set_yticklabels(t_labs, fontsize=8.5)
            ax_trans.set_xlim(0.0, float(max(t_vals)) * 1.18)
        else:
            ax_trans.text(0.5, 0.5, "Zero state transitions observed", ha="center", va="center", transform=ax_trans.transAxes, color="#616161")
        ax_trans.set_xlabel("State Transitions")
        ax_trans.set_title(f"{trans_letter}. Top Mode-Switching Transitions (High Switching Flags Controller Chatter)", loc="left")
        ax_trans.grid(True, axis="x")

        paths = save_figure(fig, context.output_dir, CHART_STEM, formats=context.formats, dpi=context.dpi)

    return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, paths=paths)
