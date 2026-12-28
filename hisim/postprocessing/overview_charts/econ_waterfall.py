"""What the lifecycle costs of the house consist of (Chart 09).

Up to two panels stand side by side:

- how the investment, the running costs and the income add up to the net present value the cost engine states,
- what each device and building part costs at the investment and afterwards.

The groups of costs, their names, colours and order, the signs and the perspective are those of the cost reports. A
house without a device that costs or brings in something gets the chart without the second panel.
"""

from __future__ import annotations

import textwrap
from dataclasses import dataclass
from typing import ClassVar, Final, List, Sequence, Tuple, Union

import numpy as np
from matplotlib.axes import Axes
from matplotlib.figure import Figure

from hisim.contracts.cost_overview import CostOverview, CostPart, DeviceCosts
from hisim.contracts.uncertainty import UncertainValue
from hisim.postprocessing.overview_charts.common import OverviewChartContext, OverviewChartResult, create_figure, overview_style, save_figure

CHART_ID: Final[str] = "econ_waterfall"
CHART_STEM: Final[str] = "overview_09_economics_waterfall_bubbles"


@dataclass(frozen=True)
class WaterfallPanel:
    """How the kinds of costs add up to the net present value.

    Attributes:
        parts: The costs by kind; an income is negative. The cost engine makes sure that they sum to the total.
        total_in_euro: The net present value, with its lowest and highest value.
    """

    TOTAL_COLOR: ClassVar[str] = "#455a64"
    BAR_WIDTH: ClassVar[float] = 0.62
    #: The number of characters in a line below a bar.
    LETTERS_PER_LINE: ClassVar[int] = 13

    parts: Tuple[CostPart, ...]
    total_in_euro: UncertainValue

    @property
    def title(self) -> str:
        """Return the total and its range, for example ``"The costs add up to 84.2 k€ (71.0 to 98.3 k€)"``."""
        total = f"The costs add up to {self.total_in_euro.best_estimate / 1000.0:z.1f} k€"
        if self.total_in_euro.is_exact():
            return total
        return f"{total} ({self.total_in_euro.minimum / 1000.0:z.1f} to {self.total_in_euro.maximum / 1000.0:z.1f} k€)"

    def draw(self, ax: Axes) -> None:
        """Draw one bar for each part, each from the sum of those before it, and the total from 0.

        A bar has an edge in its colour, so that a few euros are still a line. The total stands on its bar, beside the line of
        its range: above that line it would seem to be the highest value.
        """
        heights_in_keuro = np.array([part.npv_in_euro for part in self.parts]) / 1000.0
        sums_in_keuro = np.cumsum(heights_in_keuro)
        starts_in_keuro = sums_in_keuro - heights_in_keuro
        total, lowest, highest = (value / 1000.0 for value in (self.total_in_euro.best_estimate, self.total_in_euro.minimum, self.total_in_euro.maximum))
        last = len(self.parts)
        colors = [part.color for part in self.parts]
        ax.bar(range(last), heights_in_keuro, bottom=starts_in_keuro, width=self.BAR_WIDTH, color=colors, edgecolor=colors, linewidth=1.0)
        ax.bar([last], [total], width=self.BAR_WIDTH, color=self.TOTAL_COLOR)
        for position, level in enumerate(sums_in_keuro):
            ax.plot([position + self.BAR_WIDTH / 2.0, position + 1.0 - self.BAR_WIDTH / 2.0], [level, level], color="#757575", ls="--", lw=0.8)
        if not self.total_in_euro.is_exact():
            ax.errorbar([last], [total], yerr=[[total - lowest], [highest - total]], fmt="none", ecolor="#0b0b0b", capsize=4.0, lw=1.2)
        for position, (height, top) in enumerate(zip(heights_in_keuro, np.maximum(starts_in_keuro, sums_in_keuro), strict=True)):
            ax.annotate(f"{height:+z.1f}", (position, top), xytext=(0.0, 3.0), textcoords="offset points", ha="center", va="bottom", fontweight="bold")
        ax.annotate(f"{total:z.1f}", (last, max(total, 0.0)), xytext=(4.0, 3.0), textcoords="offset points", va="bottom", fontweight="bold")
        ax.axhline(0.0, color="#424242", lw=0.8)
        ax.set_xticks(range(last + 1), labels=[textwrap.fill(name, self.LETTERS_PER_LINE) for name in (*(part.name for part in self.parts), "Total")], fontsize=8.0)
        ax.use_sticky_edges = False
        ax.margins(y=0.1)
        ax.set_ylabel("Net present value [k€]\n(up: costs, down: income)")
        ax.grid(True, axis="y")


@dataclass(frozen=True)
class DevicePanel:
    """What each device and building part costs at the investment and afterwards.

    Attributes:
        investment_name: How the cost reports call the costs on the horizontal axis.
        devices: The costs by device, at least one: :func:`draw_costs` leaves the panel out otherwise.
    """

    COLOR: ClassVar[str] = "#607d8b"
    #: The area of the largest bubble, in square points.
    LARGEST_AREA_IN_SQUARE_POINTS: ClassVar[float] = 1400.0
    #: The height of the figure that each device needs, so that the names beside the axes do not cover each other.
    HEIGHT_PER_NAME_IN_INCHES: ClassVar[float] = 0.16

    investment_name: str
    devices: Tuple[DeviceCosts, ...]

    @property
    def title(self) -> str:
        """Return the sum of the devices, for example ``"Devices and building parts: 91.5 k€ together, without energy and feed-in"``."""
        return f"Devices and building parts: {sum(device.npv_in_euro for device in self.devices) / 1000.0:z.1f} k€ together, without energy and feed-in"

    @staticmethod
    def spread(values: Sequence[float], gap: float, highest: float) -> List[float]:
        """Move values apart, so that labels at them do not cover each other.

        Args:
            values: Where the labels would stand, in any order.
            gap: The smallest distance between two labels.
            highest: The highest place for a label.

        Returns:
            The new places in the order of ``values``: 1.0, 1.1 and 5.0 with a gap of 0.5 become 1.0, 1.5 and 5.0.
        """
        order = np.argsort(values, kind="stable")
        places = np.array(values, dtype=float)[order]
        for index in range(1, len(places)):
            places[index] = max(places[index], places[index - 1] + gap)
        limit = highest
        for index in reversed(range(len(places))):
            places[index] = min(places[index], limit)
            limit = places[index] - gap
        spread = np.empty_like(places)
        spread[order] = places
        return [float(place) for place in spread]

    def draw(self, ax: Axes) -> None:
        """Draw a bubble for each device and its name in a column beside the axes."""
        investments = np.array([device.investment_npv_in_euro for device in self.devices]) / 1000.0
        further = np.array([device.further_npv_in_euro for device in self.devices]) / 1000.0
        totals = np.array([device.npv_in_euro for device in self.devices]) / 1000.0
        areas = self.LARGEST_AREA_IN_SQUARE_POINTS * np.abs(totals) / max(np.abs(totals).max(), 1e-9)
        for costs_something, face, label in ((True, self.COLOR, "Costs"), (False, "none", "Brings in more than it costs")):
            chosen = (totals >= 0.0) == costs_something
            if chosen.any():
                ax.scatter(investments[chosen], further[chosen], s=areas[chosen], facecolors=face, edgecolors=self.COLOR, alpha=0.6, label=label)
        ax.scatter(investments, further, s=6.0, color="#263238")
        width = max(np.ptp([0.0, *investments]), 1.0)
        height = max(np.ptp([0.0, *further]), 1.0)
        bottom, top = min(0.0, *further) - 0.2 * height, max(0.0, *further) + 0.2 * height
        places = self.spread(further.tolist(), gap=min(0.06, 0.95 / len(self.devices)) * (top - bottom), highest=top - 0.03 * (top - bottom))
        for device, investment, rest, total, place in zip(self.devices, investments, further, totals, places, strict=True):
            ax.annotate(
                f"{device.name}: {total:z.1f} k€", (investment, rest), xytext=(1.03, place), textcoords=ax.get_yaxis_transform(), va="center",
                fontsize=8.5, arrowprops={"arrowstyle": "-", "color": "#90a4ae", "lw": 0.7, "shrinkB": 0.0, "relpos": (0.0, 0.5)},
            )
        ax.axhline(0.0, color="#424242", lw=0.8)
        ax.axvline(0.0, color="#424242", lw=0.8)
        ax.set_xlim(min(0.0, *investments) - 0.15 * width, max(0.0, *investments) + 0.15 * width)
        ax.set_ylim(bottom, top)
        ax.set_xlabel(f"{self.investment_name}, net present value [k€]")
        ax.set_ylabel("Further costs less income, net present value [k€]\n(without energy and feed-in)")
        ax.grid(True)
        if (totals < 0.0).any():
            legend = ax.legend(loc="best", fontsize=8.0, title="Area: net present value")
            for handle in legend.legend_handles:
                handle.set_sizes([60.0])  # type: ignore[union-attr]


def draw_costs(costs: CostOverview) -> Figure:
    """Draw the costs by kind and, if a device costs or brings in something, by device.

    Args:
        costs: The costs in one perspective.

    Returns:
        The figure.
    """
    panels: List[Union[WaterfallPanel, DevicePanel]] = [WaterfallPanel(parts=costs.parts, total_in_euro=costs.npv_in_euro)]
    if costs.devices:
        panels.append(DevicePanel(investment_name=costs.investment_name, devices=costs.devices))
    fig = create_figure((0.6 + 9.0 * len(panels), max(5.8, 1.2 + DevicePanel.HEIGHT_PER_NAME_IN_INCHES * len(costs.devices))))
    fig.suptitle(
        f"Lifecycle costs over {costs.observation_period_in_years} years, price basis {costs.price_basis_year}, perspective {costs.perspective}",
        fontweight="bold",
    )
    for ax, panel in zip(fig.subplots(1, len(panels), squeeze=False)[0], panels, strict=True):
        panel.draw(ax)
        ax.set_title(panel.title)
        ax.set_axisbelow(True)
    return fig


def render_econ_waterfall(context: OverviewChartContext) -> OverviewChartResult:
    """Write what the lifecycle costs consist of, or say why the chart is left out."""
    if context.costs is None:
        return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, skipped_reason="The run did not ask for the lifecycle costs.")
    if not context.costs.parts:
        return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, skipped_reason="Every kind of cost is 0 €.")
    with overview_style():
        fig = draw_costs(context.costs)
        paths = save_figure(fig, context.output_dir, CHART_STEM, formats=context.formats, dpi=context.dpi)
    return OverviewChartResult(chart_id=CHART_ID, stem=CHART_STEM, paths=paths)
