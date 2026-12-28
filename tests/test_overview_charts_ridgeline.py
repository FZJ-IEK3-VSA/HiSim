"""Tests of the monthly distributions of the room and the hot-water temperature (Chart 04)."""

from __future__ import annotations

from pathlib import Path
from typing import List

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pytest
from matplotlib.figure import Figure

from hisim.postprocessing.overview_charts.common import OverviewChartContext
from hisim.postprocessing.overview_charts.monthly_ridgeline import (
    CHART_ID,
    MonthlyTemperatures,
    distribution_curve,
    draw_monthly_ridgeline,
    lowest_in_celsius,
    render_monthly_ridgeline,
)
from hisim.postprocessing.overview_charts.runner import generate_overview_charts

pytestmark = pytest.mark.base

ROOM = "Building - TemperatureIndoorAir [Temperature - °C]"
ROOM_SET = "Building - SetHeatingTemperatureOfStepInCelsius [Temperature - °C]"
TANK = "dhw-DHWStorage - WaterTemperatureAtEndOfStepInCelsius [Temperature - °C]"
TANK_SET = "heating-ControllerDHW - SupplyTemperatureSetForDHWInCelsius [Temperature - °C]"
BUFFER = "SimpleHotWaterStorage - WaterTemperatureAtEndOfStepInCelsius [Temperature - °C]"


def _make_df(start: str = "2021-01-01", days: int = 365) -> pd.DataFrame:
    """Return hourly results of a house whose room is at 21 °C and whose tank is at 55 °C, with three exceptions.

    The room has 15 °C in the first ten hours of September 23 and 28 °C in the first five hours of July 1. The tank has
    66 °C from 11 to 14 o'clock, while the energy manager raises its set temperature from 60 to 70 °C.
    """
    index = pd.date_range(start, periods=days * 24, freq="60min")
    sun = (index.hour >= 11) & (index.hour < 14)
    room = np.full(len(index), 21.0)
    room[(index.month == 9) & (index.day == 23) & (index.hour < 10)] = 15.0
    room[(index.month == 7) & (index.day == 1) & (index.hour < 5)] = 28.0
    return pd.DataFrame({ROOM: room, ROOM_SET: np.where(sun, 22.0, 20.0), TANK: np.where(sun, 66.0, 55.0), TANK_SET: np.where(sun, 70.0, 60.0)}, index=index)


def _draw(results: pd.DataFrame) -> Figure:
    """Draw the panels of the house without writing them."""
    panels = [MonthlyTemperatures.of_the_room(results), MonthlyTemperatures.of_the_hot_water_tank(results)]
    return draw_monthly_ridgeline([panel for panel in panels if panel is not None], 1.0)


def _titles(figure: Figure) -> List[str]:
    """Return the titles of the panels."""
    return [axis.get_title() for axis in list(figure.axes)]


def test_the_registered_chart_is_written_without_changing_matplotlibs_settings(tmp_path: Path) -> None:
    """The chart pack writes the chart in both formats and leaves every global Matplotlib setting as it was."""
    before = dict(plt.rcParams)
    pack = generate_overview_charts(OverviewChartContext(results=_make_df(days=60), output_dir=tmp_path, formats=("png", "pdf"), dpi=60))
    outcome = next(result for result in pack.results if result.chart_id == CHART_ID)
    assert outcome.paths == (tmp_path / "overview_04_monthly_ridgelines.png", tmp_path / "overview_04_monthly_ridgelines.pdf")
    assert all(path.stat().st_size > 5_000 for path in outcome.paths)
    assert dict(plt.rcParams) == before


def test_every_month_has_its_row_with_the_extremes_and_the_hours_beyond_the_limits() -> None:
    """January is at the top, and the ten cold and the five hot hours of the room stand beside their months."""
    room, tank = list(_draw(_make_df()).axes)
    assert [label.get_text() for label in room.get_yticklabels()] == ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    top, bottom = room.get_ylim()[::-1]
    assert top < 0.0 and bottom > 11.0
    notes = [label.get_text() for label in room.child_axes[0].get_yticklabels()]
    assert (notes[0], notes[6], notes[8]) == ("21.0 to 21.0 °C", "21.0 to 28.0 °C\n5 h > 26 °C", "15.0 to 21.0 °C\n10 h < 19 °C")
    assert tank.child_axes[0].get_yticklabels()[0].get_text() == "55.0 to 66.0 °C\n93 h > 60 °C"
    extremes = [list(np.asarray(line.get_xdata(), dtype=float)) for line in room.get_lines() if line.get_marker() == "o"]
    assert extremes[8] == [15.0, 21.0] and len(extremes) == 12
    assert room.get_legend_handles_labels()[1] == [
        "More than 1 K below the heating set temperature (< 19 °C)",
        "Overheated (> 26 °C)",
        "Lowest and highest value of the month",
    ]


def test_the_limits_come_from_the_run() -> None:
    """A night setback lowers the cold limit of the room, a raise by the energy manager moves neither limit."""
    results = _make_df(days=30)
    room, tank = MonthlyTemperatures.of_the_room(results), MonthlyTemperatures.of_the_hot_water_tank(results)
    assert room is not None and (room.cold_limit_in_celsius, room.warm_limit_in_celsius) == (19.0, 26.0)
    assert tank is not None and (tank.cold_limit_in_celsius, tank.warm_limit_in_celsius) == (40.0, 60.0)
    results.loc[results.index.hour < 6, ROOM_SET] = 16.0
    lowered = MonthlyTemperatures.of_the_room(results)
    assert lowered is not None and lowered.cold_limit_in_celsius == 15.0


def test_a_limit_the_run_does_not_tell_is_not_drawn() -> None:
    """Without set temperatures the room has no cold limit and the tank no warm one."""
    results = _make_df(days=30)[[ROOM, TANK]]
    assert lowest_in_celsius(results, "SetHeatingTemperatureOfStepInCelsius") is None
    room, tank = list(_draw(results).axes)
    assert room.get_legend_handles_labels()[1][0] == "Overheated (> 26 °C)"
    assert tank.get_legend_handles_labels()[1] == ["Too cold for a warm tap (< 40 °C)", "Lowest and highest value of the month"]


def test_months_of_several_years_stay_apart() -> None:
    """A run from December to January shows December first, with the years."""
    room = MonthlyTemperatures.of_the_room(_make_df(start="2021-12-01", days=62))
    assert room is not None
    assert [(name, len(values)) for name, values in room.by_month()] == [("Dec 2021", 744), ("Jan 2022", 744)]


@pytest.mark.parametrize(
    "values, peaks_in_celsius",
    [([21.0] * 700, [21.0]), ([21.0], [21.0]), ([20.0, 24.0], [20.0, 24.0]), ([20.0] * 350 + [24.0] * 350, [20.0, 24.0])],
)
def test_the_curve_peaks_where_the_values_are(values: List[float], peaks_in_celsius: List[float]) -> None:
    """Steady temperatures, single values and two frequent temperatures are shown alike, and nothing between them."""
    x, heights = distribution_curve(np.array(values), 10.0, 30.0)
    assert heights.max() == 1.0
    np.testing.assert_allclose([heights[np.argmin(np.abs(x - peak))] for peak in peaks_in_celsius], 1.0, atol=0.05)
    np.testing.assert_allclose(heights[np.min([np.abs(x - peak) for peak in peaks_in_celsius], axis=0) > 1.0], 0.0, atol=1e-6)


def test_the_curve_shows_how_frequent_a_temperature_is() -> None:
    """A temperature that holds a quarter of the time of another has a quarter of its height."""
    x, heights = distribution_curve(np.array([20.0] * 400 + [24.0] * 100), 10.0, 30.0)
    assert heights[np.argmin(np.abs(x - 24.0))] == pytest.approx(0.25, abs=0.01)


def test_a_house_gets_the_panels_it_has(tmp_path: Path) -> None:
    """The space-heating buffer is no hot-water tank, and a run without both temperatures says why it has no chart."""
    results = _make_df(days=30).rename(columns={TANK: BUFFER})
    assert _titles(_draw(results)) == ["Indoor air, Building"]
    assert _titles(_draw(_make_df(days=30)[[TANK]])) == ["Hot-water tank, dhw-DHWStorage"]
    outcome = render_monthly_ridgeline(OverviewChartContext(results=results[[BUFFER]], output_dir=tmp_path))
    assert outcome.skipped_reason == "The run has neither a building nor a hot-water tank that publishes its temperature."


def test_a_short_run_is_left_out(tmp_path: Path) -> None:
    """Five days are no month."""
    outcome = render_monthly_ridgeline(OverviewChartContext(results=_make_df(days=5), output_dir=tmp_path))
    assert outcome.skipped_reason == "Requires at least 28 days (got 5.0)."


@pytest.mark.parametrize("column", [ROOM, ROOM_SET, TANK, TANK_SET])
def test_a_value_that_is_not_finite_is_an_error(tmp_path: Path, column: str) -> None:
    """One missing value is refused, and the message names the column."""
    results = _make_df(days=30)
    results.iloc[100, results.columns.get_loc(column)] = np.nan
    with pytest.raises(ValueError, match=column.split(" [", maxsplit=1)[0]):
        render_monthly_ridgeline(OverviewChartContext(results=results, output_dir=tmp_path))
