"""Tests of the worst days of a run in detail (Chart 07)."""

from __future__ import annotations

from pathlib import Path
from typing import List
from unittest import mock

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pytest
from matplotlib.axes import Axes
from matplotlib.collections import PolyCollection
from matplotlib.figure import Figure

from hisim.components.building import Building
from hisim.components.heat_distribution_system import HeatDistribution
from hisim.components.heating_curve import HeatingCurveController
from hisim.components.lpg_household import LpgHousehold
from hisim.components.more_advanced_heat_pump import MoreAdvancedHeatPumpHPLib
from hisim.components.room_thermostat import RoomThermostat
from hisim.components.simple_water_storage import SimpleDHWStorage
from hisim.components.weather import Weather
from hisim.postprocessing.overview_charts import worst_case_zooms
from hisim.postprocessing.overview_charts.common import OverviewChartContext, create_figure
from hisim.postprocessing.overview_charts.runner import generate_overview_charts
from hisim.postprocessing.overview_charts.worst_case_zooms import CHART_ID, ColdestDayZoom, RoomZoom, ZoomWindow, draw_worst_case_zooms, render_worst_case_zooms
from scripts.audit_images_vlm import GroundTruth

pytestmark = pytest.mark.base


class House:
    """Hourly results of 14 days from January 1, in which everything goes wrong once.

    Room: 21 °C, but 15.3 °C on January 6 at 20 o'clock, outside the heating season, which begins on January 8.
    Weather: 5 °C, but -8 °C on January 11.
    Heat pump: 5 kW for the rooms after defrosting has taken 0.5 kW (360 s in each hour), 3 kW for the hot water at 6 o'clock.
    Tank: 55 °C, but 36 °C on January 4 at 12 o'clock, when 60 L are drawn and 120 Wh are missing.
    """

    ROOM = f"Building - {Building.TemperatureIndoorAir} [Temperature - °C]"
    ROOM_SET_OF_STEP = f"Building - {Building.SetHeatingTemperatureOfStepInCelsius} [Temperature - °C]"
    ROOM_SET = f"RoomThermostat - {RoomThermostat.SetHeatingTemperatureInCelsius} [Temperature - °C]"
    SEASON = f"HeatingCurveController - {HeatingCurveController.HeatingSeason} [Any - binary]"
    OUTDOOR = f"Weather - {Weather.TemperatureOutside} [Temperature - °C]"
    SUPPLY = f"HeatDistributionSystem - {HeatDistribution.EffectiveSupplyTemperatureInCelsius} [Temperature - °C]"
    HEAT_ROOMS = f"heating-HeatPump - {MoreAdvancedHeatPumpHPLib.ThermalOutputPowerSH} [Heating - W]"
    HEAT_HOT_WATER = f"heating-HeatPump - {MoreAdvancedHeatPumpHPLib.ThermalOutputPowerDHW} [Heating - W]"
    DEFROSTING = f"heating-HeatPump - {MoreAdvancedHeatPumpHPLib.DefrostHeatFromCircuitInWatt} [Heating - W]"
    COOLING = f"heating-HeatPump - {MoreAdvancedHeatPumpHPLib.ThermalPowerDrawnForCooling} [Cooling - W]"
    DEFROST_TIME = f"heating-HeatPump - {MoreAdvancedHeatPumpHPLib.DefrostTimeInSeconds} [Time - s]"
    TANK = f"dhw-DHWStorage - {SimpleDHWStorage.WaterTemperatureAtEndOfStepInCelsius} [Temperature - °C]"
    UNMET = f"dhw-DHWStorage - {SimpleDHWStorage.ThermalEnergyUnmetDHWInWattHour} [Heating - Wh]"
    DRAWN = f"Household - {LpgHousehold.WaterConsumption} [WarmWater - L]"

    @classmethod
    def results(cls) -> pd.DataFrame:
        """Return the results of the house."""
        index = pd.date_range("2021-01-01", periods=14 * 24, freq="60min")
        results = pd.DataFrame(
            {
                cls.ROOM: 21.0,
                cls.ROOM_SET_OF_STEP: 20.0,
                cls.ROOM_SET: 20.0,
                cls.SEASON: np.where(index < "2021-01-08", 0.0, 1.0),
                cls.OUTDOOR: np.where(index.day == 11, -8.0, 5.0),
                cls.SUPPLY: 34.0,
                cls.HEAT_ROOMS: 5000.0,
                cls.HEAT_HOT_WATER: np.where(index.hour == 6, 3000.0, 0.0),
                cls.DEFROSTING: 500.0,
                cls.COOLING: 0.0,
                cls.DEFROST_TIME: 360.0 * np.arange(1, len(index) + 1),
                cls.TANK: 55.0,
                cls.UNMET: 0.0,
                cls.DRAWN: 0.0,
            },
            index=index,
        )
        results.loc["2021-01-06 20:00", cls.ROOM] = 15.3
        results.loc["2021-01-04 12:00", [cls.TANK, cls.UNMET, cls.DRAWN]] = [36.0, 120.0, 60.0]
        return results

    @classmethod
    def draw(cls, results: pd.DataFrame) -> Figure:
        """Return the figure the chart would write."""
        with mock.patch.object(worst_case_zooms, "save_figure", return_value=(Path("not_written.png"),)) as save_figure:
            render_worst_case_zooms(OverviewChartContext(results=results, output_dir=Path("not_written")))
        figure = save_figure.call_args.args[0]
        assert isinstance(figure, Figure)
        return figure


def _legend(ax: Axes) -> List[str]:
    """Return the names in the legend of a panel."""
    legend = ax.get_legend()
    return [] if legend is None else [text.get_text() for text in legend.get_texts()]


def _coldest_day(results: pd.DataFrame) -> ColdestDayZoom:
    """Return the panel of the coldest day."""
    panel, lacks = ColdestDayZoom.from_results(results)
    assert panel is not None and lacks == ""
    return panel


def test_the_registered_chart_is_written_without_changing_matplotlibs_settings(tmp_path: Path) -> None:
    """The chart pack writes the chart in both formats and leaves every global Matplotlib setting as it was."""
    before = dict(plt.rcParams)
    pack = generate_overview_charts(OverviewChartContext(results=House.results(), output_dir=tmp_path, formats=("png", "pdf"), dpi=60))
    outcome = next(result for result in pack.results if result.chart_id == CHART_ID)
    assert outcome.paths == (tmp_path / "overview_07_worst_case_zooms.png", tmp_path / "overview_07_worst_case_zooms.pdf")
    assert all(path.stat().st_size > 5_000 for path in outcome.paths)
    assert dict(plt.rcParams) == before


def test_the_panels_show_the_days_in_which_something_went_wrong() -> None:
    """Each panel says what was worst and when, and its time axis holds the days around it."""
    axes = [ax for ax in list(House.draw(House.results()).axes) if ax.get_title()]
    assert [ax.get_title() for ax in axes] == [
        "Room: 15.3 °C on Jan 06 20:00, 4.7 K below its heating set temperature (72 h from 2021-01-05 08:00)",
        "Heat pump on the coldest day: Jan 11 with -8.0 °C on average (72 h from 2021-01-10 00:00)",
        "Hot-water tank: 36.0 °C on Jan 04 12:00, its lowest temperature (48 h from 2021-01-03 18:00)",
    ]
    days_since_1970 = [(pd.Timestamp(start) - pd.Timestamp("1970-01-01")) / pd.Timedelta(days=1) for start in ("2021-01-05 08:00", "2021-01-10", "2021-01-03 18:00")]
    np.testing.assert_allclose([ax.get_xlim() for ax in axes], [(start, start + length) for start, length in zip(days_since_1970, (3.0, 3.0, 2.0), strict=True)])
    assert [_legend(ax) for ax in axes] == [
        ["Room", "Worst step", "Outdoor air", "1 K below the heating set temperature", "Outside the heating season"],
        ["For the rooms", "For the hot water", "Taken for defrosting (7.2 h)", "Outdoor air", "Supply of the emitters", "Room"],
        ["Tank at the end of the step", "Worst step", "Too cold for a warm tap below 40 °C", "Water colder than asked for (0.12 kWh missing)", "Warm water drawn"],
    ]


def test_a_window_stays_in_the_run() -> None:
    """A window that would begin before the run or end after it is moved, and a short run is shown whole."""
    index = pd.date_range("2021-01-01 12:00", periods=96, freq="60min")
    length = pd.Timedelta(hours=72)
    for start, expected in (("2020-12-31 00:00", "2021-01-01 12:00"), ("2021-01-02 00:00", "2021-01-02 00:00"), ("2021-01-04 00:00", "2021-01-02 12:00")):
        window = ZoomWindow.from_index(index, pd.Timestamp(start), length)
        assert (window.start, window.end) == (pd.Timestamp(expected), pd.Timestamp(expected) + length)
        assert len(window.cut(pd.Series(0.0, index=index))) == 72
    short = ZoomWindow.from_index(index[:30], pd.Timestamp("2021-01-01"), length)
    assert str(short) == "30 h from 2021-01-01 12:00"
    assert short.cut_if_present(None) is None
    long_steps = pd.date_range("2021-01-01", periods=30, freq="8h")
    assert str(ZoomWindow.from_index(long_steps, pd.Timestamp("2021-01-03 14:00"), length)) == "72 h from 2021-01-03 08:00"


def test_the_areas_cover_whole_steps() -> None:
    """An area has the height of its step from the start to the end of it; only the steps that are True are shaded."""
    index = pd.date_range("2021-01-01", periods=3, freq="8h")
    window = ZoomWindow(index[0], index[0] + pd.Timedelta(days=1))
    ax = create_figure((4.0, 3.0)).subplots()
    window.draw_steps(ax, pd.Series(0.0, index=index), pd.Series([1.0, 2.0, 3.0], index=index), color="blue", label="Power")
    window.shade(ax, pd.Series([False, True, False], index=index), color="red", label="Shaded")
    window.shade(ax, pd.Series([False, False, True], index=index), color="red", label="Shaded to the end")
    window.shade(ax, pd.Series(False, index=index), color="red", label="Never")
    assert ax.get_legend_handles_labels()[1] == ["Power", "Shaded", "Shaded to the end"]
    midnight = (index[0] - pd.Timestamp("1970-01-01")) / pd.Timedelta(days=1)
    areas = [area.get_paths()[0].vertices for area in ax.collections if isinstance(area, PolyCollection)]
    corners = [{(round((time - midnight) * 24.0), value) for time, value in np.asarray(area).tolist()} for area in areas]
    assert corners[0] >= {(0, 1.0), (8, 1.0), (8, 2.0), (16, 2.0), (16, 3.0), (24, 3.0)}
    shaded = [{hour for hour, height in area if height == 1.0} for area in corners[1:]]
    assert [(min(hours), max(hours)) for hours in shaded] == [(8, 16), (16, 24)]


def test_the_lines_and_shades_follow_the_values_and_the_step_length() -> None:
    """The limit lies 1 K below the set temperature; what does not occur has no shade; the water is per step of 15 min."""
    results = House.results().resample("15min").ffill()
    results.loc["2021-01-04 12:15":"2021-01-04 12:45", [House.UNMET, House.DRAWN]] = 0.0  # type: ignore[misc]
    axes = list(House.draw(results).axes)
    limit = next(line for line in axes[0].get_lines() if line.get_label() == "1 K below the heating set temperature")
    assert set(np.asarray(limit.get_ydata()).tolist()) == {19.0}
    assert "Outside the heating season" in _legend(axes[0])
    assert axes[-1].get_ylabel() == "Warm water drawn [L per 15 min]"
    shade = next(area for area in axes[2].collections if str(area.get_label()).startswith("Water colder"))
    corners = np.asarray(shade.get_paths()[0].vertices)
    times = corners[corners[:, 1] == 1.0, 0]
    assert round((times.max() - times.min()) * 24.0 * 60.0) == 15
    axes = list(House.draw(results.assign(**{House.UNMET: 0.0, House.SEASON: 1.0})).axes)
    assert not [name for ax in axes for name in _legend(ax) if name.startswith(("Outside", "Water colder"))]


def test_a_run_that_begins_at_noon_on_its_coldest_day_gets_the_whole_window() -> None:
    """The day begins before the run does, and the panel has its 72 h nevertheless."""
    results = House.results().loc["2021-01-11 12:00":]  # type: ignore[misc]
    assert str(_coldest_day(results).window) == "72 h from 2021-01-11 12:00"
    assert str(_coldest_day(results.tz_localize("UTC")).window) == "72 h from 2021-01-11 12:00"


def test_the_room_is_compared_with_the_set_temperature_of_the_step() -> None:
    """17 °C in a night setback are not the worst step, 18.5 °C by day are; a raise for surplus electricity does not count."""
    results = House.results()
    results[House.ROOM] = 21.0
    results.loc["2021-01-03 02:00", [House.ROOM, House.ROOM_SET_OF_STEP]] = [17.0, 16.0]
    results.loc["2021-01-05 14:00", House.ROOM] = 18.5
    results.loc["2021-01-09 12:00", [House.ROOM, House.ROOM_SET_OF_STEP]] = [20.0, 22.0]
    room, _ = RoomZoom.from_results(results)
    assert room is not None and room.title == "Room: 18.5 °C on Jan 05 14:00, 1.5 K below its heating set temperature"
    without, _ = RoomZoom.from_results(results.drop(columns=[House.ROOM_SET, House.ROOM_SET_OF_STEP]))
    assert without is not None and without.title == "Room: 17.0 °C on Jan 03 02:00, its lowest temperature"
    warm, _ = RoomZoom.from_results(results.assign(**{House.ROOM: 21.0}))
    assert warm is not None and warm.title.endswith("1.0 K above its heating set temperature")


def test_defrosting_and_cooling_are_apart_from_the_heat() -> None:
    """The heat is that before defrosting; a negative output beyond defrosting is cooling, and the axis has room for all of it."""
    results = House.results()
    results.loc["2021-01-11 03:00", [House.HEAT_ROOMS, House.DEFROSTING]] = [-2500.0, 2500.0]
    results.loc["2021-01-11 04:00", [House.HEAT_ROOMS, House.COOLING, House.DEFROSTING]] = [-3500.0, 3000.0, 500.0]
    panel = _coldest_day(results)
    hours = ["2021-01-11 02:00", "2021-01-11 03:00", "2021-01-11 04:00"]
    assert panel.delivered_in_kw["For the rooms"][hours].tolist() == [5.5, 0.0, 0.0]
    assert panel.taken_in_kw["Taken for defrosting"][hours].tolist() == [0.5, 2.5, 0.5]
    assert panel.taken_in_kw["Cooling"][hours].tolist() == [0.0, 0.0, 3.0]
    lowest, highest = list(House.draw(results).axes)[1].get_ylim()
    assert lowest < -3.5 and highest > 8.5
    only_hot_water = _coldest_day(results.drop(columns=[House.HEAT_ROOMS]))
    assert list(only_hot_water.delivered_in_kw) == ["For the hot water"] and "Taken for defrosting" in only_hot_water.taken_in_kw


def test_the_defrosting_time_is_that_of_the_window() -> None:
    """The heat pump counts from the start of the run; what lies before the window is subtracted."""
    index = pd.date_range("2021-01-01", periods=4, freq="60min")
    counted = pd.Series([3600.0, 5400.0, 7200.0, 10800.0], index=index)
    assert ColdestDayZoom.defrost_hours_in(ZoomWindow(index[1], index[3]), counted) == 1.0
    assert ColdestDayZoom.defrost_hours_in(ZoomWindow(index[0], index[2]), counted) == 1.5


@pytest.mark.parametrize(
    "columns, names",
    [
        (["heating-HeatPump - ThermalOutputPowerDHW [Heating - W]"], ["For the hot water"]),
        (["FuelCell - ThermalOutputPower [Heating - W]"], ["For the rooms or the hot water"]),
        (["Boiler - ThermalOutputPowerSh [Heating - W]", "Boiler - ThermalOutputPowerDhw [WarmWater - W]"], ["For the rooms", "For the hot water"]),
    ],
)
def test_no_heat_is_drawn_twice(columns: List[str], names: List[str]) -> None:
    """The heat is named by what the generator publishes, whether it divides it or gives only a total."""
    panel = _coldest_day(House.results()[[House.OUTDOOR]].assign(**dict.fromkeys(columns, 3000.0)))
    assert list(panel.delivered_in_kw) == names and not panel.taken_in_kw and panel.defrost_hours is None
    assert all((power == 3.0).all() for power in panel.delivered_in_kw.values())
    assert _legend(list(draw_worst_case_zooms([panel]).axes)[0]) == [*names, "Outdoor air"]


def test_a_house_gets_the_panels_it_has(monkeypatch: pytest.MonkeyPatch) -> None:
    """A run of two days with only a building has one panel over the whole run, and the log says what the others lack."""
    messages: List[str] = []
    monkeypatch.setattr(worst_case_zooms.log, "information", messages.append)
    figure = House.draw(House.results()[[House.ROOM]].iloc[:48])
    assert [ax.get_title() for ax in list(figure.axes)] == ["Room: 21.0 °C on Jan 01 00:00, its lowest temperature (48 h from 2021-01-01 00:00)"]
    assert messages == [
        "The overview chart 'worst_case_zooms' has 1 of 3 panels. "
        "The run has no outdoor temperature, no heat generator that publishes its output, no hot-water tank that publishes its temperature."
    ]
    assert [ax.get_ylabel() for ax in list(House.draw(House.results()[[House.TANK]]).axes)] == ["Temperature [°C]"]


@pytest.mark.parametrize(
    "columns, reason",
    [
        ([House.SUPPLY], "no outdoor temperature, no heat generator that publishes its output"),
        ([House.OUTDOOR], "no heat generator that publishes its output"),
        ([House.HEAT_ROOMS], "no outdoor temperature"),
    ],
)
def test_the_chart_is_left_out_with_the_reason(tmp_path: Path, columns: List[str], reason: str) -> None:
    """The reason names what the run lacks and nothing it has."""
    pack = generate_overview_charts(OverviewChartContext(results=House.results()[columns], output_dir=tmp_path))
    outcome = next(result for result in pack.results if result.chart_id == CHART_ID)
    assert outcome.skipped_reason == (
        f"The run has no building that publishes its room temperature, {reason}, no hot-water tank that publishes its temperature."
    )


def test_a_single_step_is_left_out(tmp_path: Path) -> None:
    """One step has no length."""
    outcome = render_worst_case_zooms(OverviewChartContext(results=House.results().iloc[:1], output_dir=tmp_path))
    assert outcome.skipped_reason == "Requires at least 2 steps (got 1)."


@pytest.mark.parametrize("column", list(House.results().columns))
def test_a_value_that_is_not_finite_is_an_error(tmp_path: Path, column: str) -> None:
    """One missing value in any column the chart reads is refused, also outside the days shown."""
    results = House.results()
    results.iloc[-1, results.columns.get_loc(column)] = np.nan
    with pytest.raises(ValueError, match="not finite in"):
        render_worst_case_zooms(OverviewChartContext(results=results, output_dir=tmp_path))


def test_the_image_auditor_knows_every_column_of_the_chart() -> None:
    """The auditor gets the numbers of all columns the chart reads, those of the other heat generators included."""
    read = {column.split(" - ")[1].split(" [")[0] for column in House.results().columns}
    assert read | {"ThermalOutputPowerSh", "ThermalOutputPowerDhw", "ThermalOutputPower"} <= set(GroundTruth.OVERVIEW_OUTPUTS)
