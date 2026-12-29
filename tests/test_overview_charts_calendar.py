"""Tests of the calendar of the daily grid exchange and warm water use (Chart 05)."""

from __future__ import annotations

from pathlib import Path
from typing import List

import numpy as np
import pandas as pd
import pytest
from matplotlib.axes import Axes
from matplotlib.figure import Figure

from hisim.postprocessing.overview_charts.calendar_heatmap import CHART_ID, CalendarPanel, daily_sums, draw_calendar, draw_calendar_heatmap, render_calendar_heatmap
from hisim.postprocessing.overview_charts.common import OverviewChartContext, create_figure
from hisim.postprocessing.overview_charts.runner import generate_overview_charts

pytestmark = pytest.mark.base

EXPORT = "grid-ElectricityMeter - ElectricityToGridInWatt [Electricity - W]"
IMPORT = "grid-ElectricityMeter - ElectricityFromGridInWatt [Electricity - W]"
WATER = "Household - WaterConsumption [WarmWater - L]"
TITLES = [
    "Exchange with the grid. Days with net export: 184, the first 2021-04-01, the last 2021-10-01",
    "Warm water drawn, 67,968 L in total. Days without any: 11",
]


def _make_df(start: str = "2021-01-01", days: int = 365, steps_per_hour: int = 1) -> pd.DataFrame:
    """Return the results of a house that takes 24 kWh a day from the grid and draws 192 L of warm water.

    From April to October 1 it also exports 2 kW, a net export of 24 kWh a day. From March 11 to 21 nobody is at home.
    """
    index = pd.date_range(start, periods=days * 24 * steps_per_hour, freq=f"{60 // steps_per_hour}min")
    sunny = ((index.month >= 4) & (index.month <= 9)) | ((index.month == 10) & (index.day == 1))
    away = (index.month == 3) & (index.day >= 11) & (index.day <= 21)
    return pd.DataFrame({EXPORT: np.where(sunny, 2000.0, 0.0), IMPORT: 1000.0, WATER: np.where(away, 0.0, 8.0 / steps_per_hour)}, index=index)


def _panels(results: pd.DataFrame) -> List[CalendarPanel]:
    """Read the panels the results have values for."""
    context = OverviewChartContext(results=results, output_dir=Path("unused"))
    return [panel for panel in (CalendarPanel.of_the_grid(context), CalendarPanel.of_the_warm_water(context)) if panel is not None]


def _calendars(figure: Figure) -> List[Axes]:
    """Return the axes with a calendar."""
    return list(figure.axes)


def _draw(per_day: pd.Series) -> Axes:
    """Draw a calendar of the values and return its axes."""
    axis = create_figure((8.0, 3.0)).subplots()
    draw_calendar(axis, CalendarPanel(title="Days", scale_label="kWh", colour_map="RdBu_r", per_day=per_day, has_sign=True))
    return axis


def _cells(axis: Axes) -> np.ndarray:
    """Return the values of the cells, not a number where the calendar has no day."""
    return np.ma.filled(np.ma.asarray(axis.images[0].get_array(), dtype=float), np.nan)


def test_the_registered_chart_is_written(tmp_path: Path) -> None:
    """The chart pack writes the chart in both formats under its registered name."""
    pack = generate_overview_charts(OverviewChartContext(results=_make_df(days=60), output_dir=tmp_path, formats=("png", "pdf"), dpi=60))
    outcome = next(result for result in pack.results if result.chart_id == CHART_ID)
    assert outcome.paths == (tmp_path / "overview_05_calendar_heatmaps.png", tmp_path / "overview_05_calendar_heatmaps.pdf")
    assert all(path.stat().st_size > 5_000 for path in outcome.paths)


@pytest.mark.parametrize("steps_per_hour", [1, 4])
def test_the_days_are_added_up_whatever_the_step_length(steps_per_hour: int) -> None:
    """1 kW from the grid is -24 kWh a day, 2 kW more to the grid turns it into +24 kWh; the water is 192 L a day."""
    grid, water = _panels(_make_df(steps_per_hour=steps_per_hour))
    assert len(grid.per_day) == len(water.per_day) == 365
    np.testing.assert_allclose(grid.per_day[["2021-03-31", "2021-04-01", "2021-10-01", "2021-10-02"]], [-24.0, 24.0, 24.0, -24.0])
    np.testing.assert_allclose(water.per_day[["2021-03-10", "2021-03-11", "2021-03-21", "2021-03-22"]], [192.0, 0.0, 0.0, 192.0])
    assert [grid.title, water.title] == TITLES
    assert (grid.scale, water.scale) == ((-24.0, 24.0), (0.0, 192.0))


def test_daily_sums_adds_the_steps_of_each_day() -> None:
    """Two days of two steps give two sums at the days' beginnings."""
    index = pd.date_range("2021-01-01", periods=4, freq="12h")
    sums = daily_sums(pd.Series([1.0, 2.0, 3.0, 4.0], index=index), 2, "the test")
    assert sums.to_dict() == {pd.Timestamp("2021-01-01"): 3.0, pd.Timestamp("2021-01-02"): 7.0}


def test_the_whole_year_has_both_calendars_with_their_scales() -> None:
    """Export is red and import blue on equally long sides; twelve months stand below each calendar."""
    figure = draw_calendar_heatmap(_panels(_make_df()))
    grid, water = _calendars(figure)
    assert [grid.get_title(loc="left"), water.get_title(loc="left")] == TITLES
    assert [(axis.images[0].get_cmap().name, axis.images[0].get_clim()) for axis in (grid, water)] == [("RdBu_r", (-24.0, 24.0)), ("YlGnBu", (0.0, 192.0))]
    assert [axis.child_axes[0].get_ylabel() for axis in (grid, water)] == ["Net export [kWh/day]\n(import negative)", "Warm water [L/day]"]
    assert [label.get_text() for label in grid.get_xticklabels()] == ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    assert _cells(grid).shape == (7, 53)


@pytest.mark.parametrize("start, days, weeks", [("2021-01-01", 365, 53), ("2024-01-01", 366, 53), ("2024-01-31", 28, 5), ("2024-01-28", 28, 5)])
def test_every_day_is_in_the_row_of_its_weekday_and_the_column_of_its_week(start: str, days: int, weeks: int) -> None:
    """The calendar of the day numbers holds each number once, where the date puts it, and nothing else."""
    dates = pd.date_range(start, periods=days, freq="D")
    axis = _draw(pd.Series(np.arange(days, dtype=float), index=dates))
    cells = _cells(axis)
    assert cells.shape == (7, weeks) and np.count_nonzero(np.isfinite(cells)) == days
    first_monday = dates[0] - pd.Timedelta(days=dates[0].weekday())
    for number, date in enumerate(dates):
        assert cells[date.weekday(), (date - first_monday).days // 7] == number
    assert [label.get_text() for label in axis.get_yticklabels()] == ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    assert (axis.get_xlim(), axis.get_ylim()) == ((-0.5, weeks - 0.5), (6.5, -0.5))


def test_the_name_of_a_month_stands_below_its_middle() -> None:
    """January 2024 fills the weeks 0 to 4 and its middle, the 16th, is in week 2; January 31 to February 27 has two names."""
    year = _draw(pd.Series(1.0, index=pd.date_range("2024-01-01", periods=366, freq="D")))
    assert year.get_xticks()[0] == pytest.approx(15.5 / 7.0 - 0.5)
    short = _draw(pd.Series(1.0, index=pd.date_range("2024-01-31", periods=28, freq="D")))
    assert [label.get_text() for label in short.get_xticklabels()] == ["Jan", "Feb"]
    np.testing.assert_allclose(short.get_xticks(), [2.5 / 7.0 - 0.5, 16.5 / 7.0 - 0.5])


def test_a_calendar_with_a_missing_day_is_refused() -> None:
    """The days after a gap would stand below the wrong weekday."""
    with pytest.raises(ValueError, match="one value for each day"):
        _draw(pd.Series(1.0, index=pd.to_datetime(["2021-01-04", "2021-01-08"])))


def test_a_house_gets_the_panels_it_has() -> None:
    """A house without a meter shows the water, one without published water the grid."""
    results = _make_df()
    assert [axis.get_title(loc="left") for axis in _calendars(draw_calendar_heatmap(_panels(results[[WATER]])))] == TITLES[1:]
    assert [axis.get_title(loc="left") for axis in _calendars(draw_calendar_heatmap(_panels(results[[EXPORT, IMPORT]])))] == TITLES[:1]


def test_values_that_are_all_zero_are_drawn_and_named() -> None:
    """A run without any exchange and any warm water keeps both panels, whose titles say so."""
    panels = _panels(_make_df(days=30) * 0.0)
    assert [panel.title for panel in panels] == [
        "Exchange with the grid. Days with net export: 0",
        "Warm water drawn, 0 L in total. Days without any: 30",
    ]
    assert [panel.scale for panel in panels] == [(-1.0, 1.0), (0.0, 1.0)]
    assert len(_calendars(draw_calendar_heatmap(panels))) == 2


@pytest.mark.parametrize(
    "results, reason",
    [
        (_make_df(days=27), "Requires at least 28 days (got 27.0)."),
        (_make_df(start="2021-01-01 12:00", days=28), "The results are not whole days that begin at midnight."),
        (_make_df(days=29).iloc[:-1], "The results are not whole days that begin at midnight."),
        (_make_df(days=28)[[]], "The run has neither an electricity meter nor a component that publishes the warm water drawn."),
    ],
)
def test_a_run_without_a_calendar_says_why(tmp_path: Path, results: pd.DataFrame, reason: str) -> None:
    """A short run, one of broken days and one without both quantities write nothing and name the reason."""
    outcome = render_calendar_heatmap(OverviewChartContext(results=results, output_dir=tmp_path))
    assert outcome.skipped_reason == reason
    assert not list(tmp_path.iterdir())


def test_four_weeks_are_enough(tmp_path: Path) -> None:
    """The shortest run with a calendar has 28 days."""
    assert render_calendar_heatmap(OverviewChartContext(results=_make_df(days=28), output_dir=tmp_path, dpi=60)).rendered


@pytest.mark.parametrize("column, source", [(EXPORT, "exchange with the grid"), (IMPORT, "exchange with the grid"), (WATER, "WaterConsumption")])
@pytest.mark.parametrize("value", [np.nan, np.inf])
def test_a_value_that_is_not_finite_is_an_error(tmp_path: Path, column: str, source: str, value: float) -> None:
    """One missing or infinite step is refused, and the message names the quantity."""
    results = _make_df(days=30)
    results.iloc[100, results.columns.get_loc(column)] = value
    with pytest.raises(ValueError, match=source):
        render_calendar_heatmap(OverviewChartContext(results=results, output_dir=tmp_path))
