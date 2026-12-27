"""Tests of the chart of what the lifecycle costs consist of (Chart 09)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Tuple
from unittest import mock

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pytest
from matplotlib.axes import Axes
from matplotlib.figure import Figure

from hisim.contracts.cost_overview import CostOverview, CostPart, DeviceCosts
from hisim.contracts.uncertainty import UncertainValue
from hisim.postprocessing.overview_charts.common import OverviewChartContext, OverviewChartResult
from hisim.postprocessing.overview_charts.econ_waterfall import CHART_STEM, DevicePanel, draw_costs
from hisim.postprocessing.overview_charts.runner import COST_CHART, draw_chart

pytestmark = pytest.mark.base


class House:
    """A house with an investment of 30 k€, 12 k€ from feed-in, 25 k€ subsidies and 9 k€ for energy."""

    COSTS = CostOverview(
        perspective="greenfield_net",
        price_basis_year=2026,
        observation_period_in_years=25,
        parts=(
            CostPart("Investment & financing", "#2a78d6", 30000.0),
            CostPart("Feed-in revenue", "#1baf7a", -12000.0),
            CostPart("Subsidies", "#008300", -25000.0),
            CostPart("Energy", "#e34948", 9000.0),
        ),
        npv_in_euro=UncertainValue(2000.0, -1000.0, 6000.0),
        investment_name="Investment & financing",
        devices=(DeviceCosts("Rooftop PV", 20000.0, 4000.0), DeviceCosts("Battery", 10000.0, 2000.0), DeviceCosts("Insulation", 0.0, -6000.0)),
    )


def draw(costs: CostOverview, directory: Path) -> OverviewChartResult:
    """Draw the chart of the costs the way a run does."""
    return draw_chart(COST_CHART, OverviewChartContext(results=pd.DataFrame(), output_dir=directory, costs=costs))


def panels_of(figure: Figure) -> Tuple[Axes, ...]:
    """Return the panels after the figure was laid out."""
    figure.canvas.draw()
    return tuple(figure.axes)


def test_each_bar_starts_where_the_one_before_it_ends() -> None:
    """Catches a wrong sign or start of a bar, a colour of the chart's own, and a total without its range."""
    waterfall, _ = panels_of(draw_costs(House.COSTS))
    spans = [(patch.get_y(), patch.get_y() + patch.get_height()) for patch in waterfall.patches]  # type: ignore[attr-defined]
    assert np.allclose(spans, [(0.0, 30.0), (30.0, 18.0), (18.0, -7.0), (-7.0, 2.0), (0.0, 2.0)])
    assert [plt.matplotlib.colors.to_hex(patch.get_facecolor()) for patch in waterfall.patches[:4]] == [part.color for part in House.COSTS.parts]  # type: ignore[attr-defined]
    assert [text.get_text() for text in waterfall.texts] == ["+30.0", "-12.0", "-25.0", "+9.0", "2.0"]
    assert [label.get_text().replace("\n", " ") for label in waterfall.get_xticklabels()] == [*(part.name for part in House.COSTS.parts), "Total"]
    assert waterfall.get_title() == "The costs add up to 2.0 k€ (-1.0 to 6.0 k€)"
    low, high = waterfall.get_ylim()
    assert low < -7.0 and high > 30.0


def test_the_figure_names_perspective_price_basis_and_period() -> None:
    """Catches amounts nobody can compare, because the figure does not say how they are counted."""
    title = draw_costs(House.COSTS).get_suptitle()
    assert title == "Lifecycle costs over 25 years, price basis 2026, perspective greenfield_net"


def test_the_bubbles_show_investment_further_costs_and_their_sum() -> None:
    """Catches swapped axes, an area that does not follow the total, and an income drawn like a cost."""
    _, devices = panels_of(draw_costs(House.COSTS))
    costly, earning = devices.collections[:2]
    assert np.allclose(costly.get_offsets(), [(20.0, 4.0), (10.0, 2.0)]) and np.allclose(earning.get_offsets(), [(0.0, -6.0)])
    areas = [*costly.get_sizes(), *earning.get_sizes()]  # type: ignore[attr-defined]
    assert np.allclose(areas, DevicePanel.LARGEST_AREA_IN_SQUARE_POINTS * np.array([1.0, 0.5, 0.25]))
    assert len(costly.get_facecolor()) == 1 and len(earning.get_facecolor()) == 0
    assert {text.get_text() for text in devices.texts} == {"Rooftop PV: 24.0 k€", "Battery: 12.0 k€", "Insulation: -6.0 k€"}
    assert devices.get_title() == "Devices and building parts: 30.0 k€ together, without energy"
    assert "Investment & financing" in devices.get_xlabel()


def test_names_of_equal_devices_do_not_cover_each_other() -> None:
    """Catches labels on top of each other in a house of many devices with the same costs."""
    figure = draw_costs(replace(House.COSTS, devices=tuple(DeviceCosts(f"Device {number}", 1000.0, 100.0) for number in range(15))))
    _, devices = panels_of(figure)
    boxes = sorted((plt.Text.get_window_extent(text) for text in devices.texts), key=lambda box: box.y0)
    assert len(boxes) == 15 and all(lower.y1 <= upper.y0 for lower, upper in zip(boxes, boxes[1:], strict=False))


@pytest.mark.parametrize(
    ("values", "places"),
    [([5.0, 1.0, 1.1], [5.0, 1.0, 1.5]), ([9.9, 9.8], [10.0, 9.5]), ([3.0], [3.0])],
)
def test_places_are_moved_apart_only_as_far_as_needed(values: list, places: list) -> None:
    """The order stays, no place is above the highest one, and a lone value stays where it is."""
    assert DevicePanel.spread(values, gap=0.5, highest=10.0) == pytest.approx(places)


def test_a_house_without_devices_gets_one_panel(tmp_path: Path) -> None:
    """A house whose devices cost nothing gets the chart without the second panel, and without a word about it."""
    costs = replace(House.COSTS, devices=(), npv_in_euro=UncertainValue.exact(2000.0))
    (waterfall,) = panels_of(draw_costs(costs))
    assert waterfall.get_title() == "The costs add up to 2.0 k€"
    assert draw(costs, tmp_path).rendered


def test_the_chart_is_written(tmp_path: Path) -> None:
    """The chart is a file of its own in the directory of the overview charts."""
    outcome = draw(House.COSTS, tmp_path)
    assert outcome.paths == (tmp_path / f"{CHART_STEM}.png",)
    assert plt.imread(outcome.paths[0]).std() > 0.05


def test_parts_that_miss_the_total_are_an_error(tmp_path: Path) -> None:
    """Catches bars that end beside the total: the chart is not drawn, and the log has an error."""
    parts = House.COSTS.parts
    not_a_number = replace(parts[3], npv_in_euro=float("nan"))
    for costs in (replace(House.COSTS, parts=wrong) for wrong in (parts[:3], (), (*parts[:3], not_a_number))):
        with mock.patch("hisim.log.error") as logged:
            outcome = draw(costs, tmp_path)
        assert not outcome.rendered and "but the total is 2000.00 €" in str(outcome.skipped_reason)
        logged.assert_called_once()
    assert not list(tmp_path.iterdir())


def test_the_reason_for_leaving_the_chart_out_is_stated(tmp_path: Path) -> None:
    """A run without costs and one whose costs are all 0 get no chart, and each its own reason."""
    without = draw_chart(COST_CHART, OverviewChartContext(results=pd.DataFrame(), output_dir=tmp_path))
    assert not without.rendered and "no lifecycle costs" in str(without.skipped_reason)
    free = draw(replace(House.COSTS, parts=(), devices=(), npv_in_euro=UncertainValue.exact(0.0)), tmp_path)
    assert free.skipped_reason == "Every kind of cost is 0 €."
