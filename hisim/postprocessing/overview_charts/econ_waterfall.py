"""Lifecycle Economics 20-yr NPV Waterfall Bridge & Cost-Driver Bubble overview chart (Chart 09).

Renders a two-panel publication figure from ``lifecycle_costs.json`` and
``component_costs.json``:
- Panel A: Lifecycle NPV waterfall bridge from Year-0 CAPEX through replacements,
  maintenance/fixed costs, energy charges, feed-in revenue, subsidies, and residual value.
- Panel B: Component Year-0 CAPEX versus net ongoing lifecycle cost bubble chart
  (bubble area proportional to total component NPV) using clean human display names.
"""

from __future__ import annotations

from typing import Any, Final, List, Mapping, Optional, Tuple

import numpy as np
from matplotlib.axes import Axes

from hisim.postprocessing.overview_charts.common import (
    OverviewChartContext,
    OverviewChartResult,
    create_figure,
    humanize_component_name,
    overview_style,
    save_figure,
)

CHART_ID: Final[str] = "econ_waterfall"
CHART_STEM: Final[str] = "overview_09_economics_waterfall_bubbles"

_PERSPECTIVE_ORDER: Final[Tuple[str, ...]] = ("greenfield_gross", "greenfield_net", "operating")
_BUBBLE_PALETTE: Final[Tuple[str, ...]] = (
    "#f9a825",
    "#e65100",
    "#8d6e63",
    "#00897b",
    "#5c6bc0",
    "#78909c",
    "#2e7d32",
    "#ab47bc",
    "#0288d1",
    "#c2185b",
)


def _select_perspective(data: Mapping[str, Any]) -> Tuple[str, Optional[Mapping[str, Any]]]:
    """Select the primary lifecycle perspective dictionary from a JSON root mapping."""
    for key in _PERSPECTIVE_ORDER:
        candidate = data.get(key)
        if isinstance(candidate, Mapping) and candidate:
            return key, candidate
    for key, candidate in data.items():
        if isinstance(candidate, Mapping) and "npv_by_category" in candidate:
            return str(key), candidate
    return "", None


def _place_bubble_labels(points: List[Tuple[float, float, str, float]], x_span: float, y_span: float) -> List[Tuple[float, float]]:
    """Compute non-overlapping annotation target offsets in data coordinates for bubble labels."""
    candidates_norm: Tuple[Tuple[float, float], ...] = (
        (0.06, 0.10),
        (-0.14, 0.11),
        (0.06, -0.11),
        (-0.14, -0.11),
        (0.10, 0.03),
        (-0.18, 0.03),
        (0.02, 0.16),
        (0.02, -0.16),
    )
    placed: List[Tuple[float, float]] = []
    offsets: List[Tuple[float, float]] = []
    for idx, (x0, y0, _name, _tot) in enumerate(points):
        best_pos = (x0 + candidates_norm[idx % len(candidates_norm)][0] * x_span, y0 + candidates_norm[idx % len(candidates_norm)][1] * y_span)
        best_score = -1.0
        for cx, cy in candidates_norm:
            tx = x0 + cx * x_span
            ty = y0 + cy * y_span
            min_dist = float("inf")
            for px, py in placed:
                dist = float(np.hypot((tx - px) / max(x_span, 1e-6), (ty - py) / max(y_span, 1e-6)))
                if dist < min_dist:
                    min_dist = dist
            for ox, oy, _, _ in points:
                dist = float(np.hypot((tx - ox) / max(x_span, 1e-6), (ty - oy) / max(y_span, 1e-6)))
                if dist < min_dist:
                    min_dist = dist
            if min_dist > best_score:
                best_score = min_dist
                best_pos = (tx, ty)
        placed.append(best_pos)
        offsets.append(best_pos)
    return offsets


def render_econ_waterfall(context: OverviewChartContext) -> OverviewChartResult:
    """Render the lifecycle NPV waterfall bridge and component cost-driver bubble chart."""
    if not context.lifecycle_costs:
        return OverviewChartResult(
            chart_id=CHART_ID,
            stem=CHART_STEM,
            skipped_reason="No lifecycle_costs.json data available in context.",
        )

    perspective_key, gg = _select_perspective(context.lifecycle_costs)
    if gg is None or not isinstance(gg.get("npv_by_category"), Mapping):
        return OverviewChartResult(
            chart_id=CHART_ID,
            stem=CHART_STEM,
            skipped_reason="Lifecycle cost payload lacks npv_by_category data.",
        )

    cats: Mapping[str, Any] = gg["npv_by_category"]
    params = gg.get("parameters") if isinstance(gg.get("parameters"), Mapping) else {}
    horizon_years = int(params.get("horizon_in_years", params.get("observation_period_in_years", 20))) if isinstance(params, Mapping) else 20

    items: List[Tuple[str, float]] = [
        ("Year-0\nCAPEX", float(cats.get("INVESTMENT", 0.0))),
        ("Replace-\nments", float(cats.get("REPLACEMENT", 0.0))),
        ("Maint. &\nFixed Op", float(cats.get("MAINTENANCE", 0.0)) + float(cats.get("FIXED_OPERATION", 0.0))),
        ("Energy &\nCO₂", float(cats.get("ENERGY_WORKING", 0.0)) + float(cats.get("CO2_LEVY", 0.0))),
    ]
    subsidies_eur = float(cats.get("SUBSIDY", 0.0)) + float(cats.get("SUBSIDIES", 0.0))
    if abs(subsidies_eur) > 1.0:
        items.append(("Subsidies", subsidies_eur))
    items.extend(
        [
            ("Feed-in\nRevenue", float(cats.get("FEED_IN_REVENUE", 0.0))),
            ("Residual\nValue", float(cats.get("RESIDUAL_VALUE", 0.0))),
        ]
    )

    vals_in_keuro = [val / 1000.0 for _, val in items]
    total_in_keuro = float(gg.get("total_npv_in_euro", sum(val for _, val in items))) / 1000.0
    if all(abs(v) < 1e-6 for v in vals_in_keuro) and abs(total_in_keuro) < 1e-6:
        return OverviewChartResult(
            chart_id=CHART_ID,
            stem=CHART_STEM,
            skipped_reason="Lifecycle cost categories are all zero (free-of-cost system).",
        )

    # Extract component bubbles if component_costs.json is available
    comp_points: List[Tuple[float, float, str, float]] = []
    if context.component_costs and isinstance(context.component_costs.get(perspective_key), Mapping):
        comp_map: Mapping[str, Any] = context.component_costs[perspective_key]
        for raw_key, entry in comp_map.items():
            if not isinstance(entry, Mapping):
                continue
            subject_kind = str(entry.get("subject_kind", "COMPONENT")).upper()
            if subject_kind != "COMPONENT":
                continue
            nc = entry.get("npv_by_category")
            if not isinstance(nc, Mapping):
                continue
            capex_k = float(nc.get("INVESTMENT", 0.0)) / 1000.0
            ongoing_k = (
                float(nc.get("MAINTENANCE", 0.0))
                + float(nc.get("FIXED_OPERATION", 0.0))
                + float(nc.get("REPLACEMENT", 0.0))
                + float(nc.get("RESIDUAL_VALUE", 0.0))
            ) / 1000.0
            tot_k = float(entry.get("total_npv_in_euro", (capex_k + ongoing_k) * 1000.0)) / 1000.0
            if abs(capex_k) < 1e-4 and abs(ongoing_k) < 1e-4 and abs(tot_k) < 1e-4:
                continue
            comp_points.append((capex_k, ongoing_k, humanize_component_name(str(raw_key), entry), tot_k))

    has_bubbles = len(comp_points) > 0
    n_panels = 2 if has_bubbles else 1
    persp_title = perspective_key.replace("_", " ").title()

    with overview_style():
        fig = create_figure((8.2 * n_panels, 6.2), constrained_layout=True)
        axes_raw = fig.subplots(1, n_panels)
        axes_list: List[Axes] = [axes_raw] if n_panels == 1 else list(axes_raw)
        fig.suptitle(
            f"Lifecycle Economics Bridge & Cost-Driver Bubbles ({persp_title}, {horizon_years} yr)",
            fontsize=13.0,
            fontweight="bold",
        )

        # Panel A: Waterfall Bridge
        ax1 = axes_list[0]
        labels = [name for name, _ in items] + [f"Total\n{horizon_years}-yr NPV"]
        running = 0.0
        bottoms: List[float] = []
        heights: List[float] = []
        colors: List[str] = []
        for val_k in vals_in_keuro:
            if val_k >= 0.0:
                bottoms.append(running)
                heights.append(val_k)
                colors.append("#d84315" if val_k > 15.0 else "#fb8c00")
            else:
                bottoms.append(running + val_k)
                heights.append(-val_k)
                colors.append("#2e7d32")
            running += val_k
        bottoms.append(min(0.0, total_in_keuro))
        heights.append(abs(total_in_keuro))
        colors.append("#1565c0")

        xs = np.arange(len(labels), dtype=float)
        ax1.bar(xs, heights, bottom=bottoms, width=0.58, color=colors, edgecolor="#263238", lw=0.7)
        cum = np.cumsum([0.0] + vals_in_keuro)
        for i in range(len(vals_in_keuro)):
            ax1.plot([i + 0.29, i + 0.71], [cum[i + 1], cum[i + 1]], color="#757575", ls="--", lw=0.8)

        y_lo = min(0.0, float(np.min(bottoms))) - 2.0
        y_hi = max(float(np.max(cum)), total_in_keuro, 5.0)
        pad_label = max(0.8, (y_hi - y_lo) * 0.025)
        for i, (b_val, h_val, val_k) in enumerate(zip(bottoms, heights, vals_in_keuro + [total_in_keuro], strict=False)):
            txt = f"{val_k:+.1f}k" if i < len(vals_in_keuro) else f"€{val_k:.1f}k"
            ax1.text(float(i), b_val + h_val + pad_label, txt, ha="center", va="bottom", fontsize=9.0, fontweight="bold")
        ax1.axhline(0.0, color="#424242", lw=0.8)
        ax1.set_xticks(xs)
        ax1.set_xticklabels(labels, fontsize=8.8)
        ax1.set_ylim(y_lo, y_hi + max(6.0, (y_hi - y_lo) * 0.16))
        ax1.set_ylabel("Present Value [k€]")
        ax1.set_title(f"A. {horizon_years}-Year NPV Waterfall Bridge (Costs vs Credits)")
        ax1.grid(True, axis="y")

        # Panel B: Component CAPEX vs Ongoing Cost Bubbles
        if has_bubbles:
            ax2 = axes_list[1]
            xs_b = [p[0] for p in comp_points]
            ys_b = [p[1] for p in comp_points]
            sizes_b = [max(abs(p[3]) * 55.0, 80.0) for p in comp_points]
            cols_b = [_BUBBLE_PALETTE[i % len(_BUBBLE_PALETTE)] for i in range(len(comp_points))]
            ax2.scatter(xs_b, ys_b, s=sizes_b, c=cols_b, alpha=0.72, edgecolors="#263238", lw=1.0)

            x_min_b = min(0.0, min(xs_b)) - max(1.0, (max(xs_b) - min(xs_b)) * 0.15)
            x_max_b = max(xs_b) + max(2.5, (max(xs_b) - min(xs_b)) * 0.25)
            y_min_b = min(0.0, min(ys_b)) - max(1.5, (max(ys_b) - min(ys_b)) * 0.20)
            y_max_b = max(ys_b) + max(2.5, (max(ys_b) - min(ys_b)) * 0.25)
            label_positions = _place_bubble_labels(comp_points, x_max_b - x_min_b, y_max_b - y_min_b)

            for (x0, y0, nice_name, tot_k), (tx, ty) in zip(comp_points, label_positions, strict=False):
                tx_clamped = float(np.clip(tx, x_min_b + 0.4, x_max_b - 0.8))
                ty_clamped = float(np.clip(ty, y_min_b + 0.4, y_max_b - 0.6))
                ax2.annotate(
                    f"{nice_name}\n(NPV €{tot_k:.1f}k)",
                    xy=(x0, y0),
                    xytext=(tx_clamped, ty_clamped),
                    fontsize=8.0,
                    fontweight="bold" if abs(tot_k) >= 15.0 else "normal",
                    arrowprops={"arrowstyle": "-", "color": "#616161", "lw": 0.7},
                )
            ax2.axhline(0.0, color="#9e9e9e", lw=0.8)
            ax2.set_xlim(x_min_b, x_max_b)
            ax2.set_ylim(y_min_b, y_max_b)
            ax2.set_xlabel("Year-0 CAPEX [k€]")
            ax2.set_ylabel("Net Lifecycle Ongoing Cost (Maint + Repl + Fixed − Residual) [k€]")
            ax2.set_title("B. Component CAPEX vs Ongoing Cost (Bubble Area = Total NPV)")
            ax2.grid(True)

        paths = save_figure(fig, context.output_dir, CHART_STEM, formats=context.formats, dpi=context.dpi)

    return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, paths=paths)
