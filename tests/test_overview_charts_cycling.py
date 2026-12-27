"""Tests of how the heat pump, the emitters and the battery are run (Chart 08)."""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional, Tuple

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pytest
from matplotlib.axes import Axes
from matplotlib.collections import LineCollection, QuadMesh
from matplotlib.figure import Figure

from hisim.components.advanced_battery_bslib import Battery
from hisim.components.heat_distribution_system import HeatDistribution
from hisim.components.more_advanced_heat_pump import MoreAdvancedHeatPumpHPLib
from hisim.postprocessing.overview_charts.common import OverviewChartContext
from hisim.postprocessing.overview_charts.cycling_hydronics import CHART_ID, BatteryPanel, CompressorPanel, EmitterPanel, draw_cycling_hydronics, render_cycling_hydronics
from hisim.postprocessing.overview_charts.runner import generate_overview_charts

pytestmark = pytest.mark.base


class House:
    """Results of 34 days from January 1 in steps of 15 minutes, in which every day is the same.

    Heat pump: for the rooms from 0 to 1 o'clock, then for the hot water until 1:30, which is one run; for the rooms from 6 to
    8 o'clock with a quarter of its minimum output and one start in each step; only for the hot water from 12 to 12:15.
    Emitters: 35 °C in and 28 °C out while the heat pump runs for the rooms, standing water of 20 °C otherwise.
    Battery: between 20 and 80 %, but at 50 % all day in February.
    """

    MODE = f"heating-HeatPump - {MoreAdvancedHeatPumpHPLib.HeatPumpOnOffState} [Any - -]"
    STARTS = f"heating-HeatPump - {MoreAdvancedHeatPumpHPLib.CounterOnOff} [Any - -]"
    HEAT_ROOMS = f"heating-HeatPump - {MoreAdvancedHeatPumpHPLib.ThermalOutputPowerSH} [Heating - W]"
    RATIO_ROOMS = f"heating-HeatPump - {MoreAdvancedHeatPumpHPLib.ActualPartLoadRatioSh} [Any - fraction]"
    RATIO_HOT_WATER = f"heating-HeatPump - {MoreAdvancedHeatPumpHPLib.ActualPartLoadRatioDhw} [Any - fraction]"
    LOWEST_HEAT = f"heating-HeatPump - {MoreAdvancedHeatPumpHPLib.ThermalPowerAtMinimumLoadSpaceHeatingInWatt} [Heating - W]"
    INLET = f"HeatDistributionSystem - {HeatDistribution.EffectiveSupplyTemperatureInCelsius} [Temperature - °C]"
    RETURN = f"HeatDistributionSystem - {HeatDistribution.WaterTemperatureOutput} [Temperature - °C]"
    FLOW = f"HeatDistributionSystem - {HeatDistribution.WaterMassFlowHDS} [WarmWater - kg/s]"
    CHARGE = f"battery-Battery - {Battery.StateOfCharge} [Any - -]"
    CHARGING = f"battery-Battery - {Battery.ChargingPower} [Electricity - W]"

    HEAT_PUMP = (MODE, STARTS, HEAT_ROOMS, RATIO_ROOMS, RATIO_HOT_WATER, LOWEST_HEAT)
    EMITTERS = (INLET, RETURN, FLOW)
    BATTERY = (CHARGE, CHARGING)
    DAYS = 34

    @classmethod
    def results(cls) -> pd.DataFrame:
        """Return the results of the house."""
        index = pd.date_range("2021-01-01", periods=cls.DAYS * 96, freq="15min")
        hour = index.hour.to_numpy() + index.minute.to_numpy() / 60.0
        continuous, cycling = hour < 1.0, (hour >= 6.0) & (hour < 8.0)
        hot_water = ((hour >= 1.0) & (hour < 1.5)) | (hour == 12.0)
        rooms = continuous | cycling
        return pd.DataFrame(
            {
                cls.MODE: np.where(rooms, 1.0, np.where(hot_water, 2.0, 0.0)),
                cls.STARTS: np.cumsum((hour == 0.0) | cycling | (hour == 12.0)).astype(float),
                cls.HEAT_ROOMS: np.where(continuous, 4000.0, np.where(cycling, 500.0, 0.0)),
                cls.RATIO_ROOMS: np.where(continuous, 0.5, np.where(cycling, 0.1, 0.0)),
                cls.RATIO_HOT_WATER: np.where(hot_water, 1.0, 0.0),
                cls.LOWEST_HEAT: 2000.0,
                cls.INLET: np.where(rooms, 35.0, 20.0),
                cls.RETURN: np.where(rooms, 28.0, 20.0),
                cls.FLOW: np.where(rooms, 0.25, 0.0),
                cls.CHARGE: np.where(index.month == 2, 0.5, np.where(hour < 12.0, 0.2, 0.8)),
                cls.CHARGING: 0.0,
            },
            index=index,
        )

    @classmethod
    def context(cls, results: pd.DataFrame, metadata: Optional[Dict[str, float]] = None) -> OverviewChartContext:
        """Return the results as the chart gets them; nothing is written with it."""
        return OverviewChartContext(results=results, output_dir=Path("not_written"), metadata=metadata or {})

    @classmethod
    def draw(cls, results: pd.DataFrame, metadata: Optional[Dict[str, float]] = None) -> Figure:
        """Draw the panels the results have values for, without writing them."""
        found = [kind.from_context(cls.context(results, metadata))[0] for kind in (CompressorPanel, EmitterPanel, BatteryPanel)]
        return draw_cycling_hydronics([panel for panel in found if panel is not None])


def _legend(ax: Axes) -> List[str]:
    """Return the names in the legend of a panel."""
    legend = ax.get_legend()
    return [] if legend is None else [text.get_text() for text in legend.get_texts()]


def _panels(figure: Figure) -> List[Axes]:
    """Return the panels of the chart without the scale of the colours."""
    return [ax for ax in list(figure.axes) if ax.get_title()]


def test_the_registered_chart_is_written_without_changing_matplotlibs_settings(tmp_path: Path) -> None:
    """The chart pack writes the chart in both formats and leaves every global Matplotlib setting as it was."""
    before = dict(plt.rcParams)
    pack = generate_overview_charts(OverviewChartContext(results=House.results(), output_dir=tmp_path, formats=("png", "pdf"), dpi=60))
    outcome = next(result for result in pack.results if result.chart_id == CHART_ID)
    assert outcome.paths == (tmp_path / "overview_08_cycling_hydronics_battery.png", tmp_path / "overview_08_cycling_hydronics_battery.pdf")
    assert all(path.stat().st_size > 5_000 for path in outcome.paths)
    assert dict(plt.rcParams) == before


def test_the_three_panels_say_what_they_show() -> None:
    """The titles, the legends and the names of the months follow from the values of the house."""
    axes = _panels(House.draw(House.results(), {"design_supply_temp_in_celsius": 40.0}))
    assert [ax.get_title() for ax in axes] == [
        "How long the heat pump runs",
        "Water of the emitters: 7.0 K cooler at the return on average",
        "Battery: the charge moves by 55 % of the capacity a day on average",
    ]
    assert [_legend(ax) for ax in axes] == [
        ["For the rooms (306, median 4 min)", "Only for the hot water (34, median 15 min)", "Shortest plausible median for the rooms, 30 min"],
        ["Design supply temperature, 40 °C"],
        ["Median of the days"],
    ]
    assert [label.get_text() for label in axes[2].get_xticklabels()] == ["Jan", "Feb"]


def test_a_run_ends_only_where_the_compressor_stops() -> None:
    """The change to the hot water does not end a run, and each start within a step begins one.

    A day has one run of 90 min, eight of 3.75 min, since 500 W are a quarter of the minimum output, and one of 15 min.
    """
    panel, lacks = CompressorPanel.from_context(House.context(House.results()))
    assert panel is not None and lacks == ""
    for_the_rooms, for_hot_water_only = (panel.runs_in_minutes[use] for use in (CompressorPanel.FOR_THE_ROOMS, CompressorPanel.FOR_HOT_WATER_ONLY))
    np.testing.assert_allclose(for_the_rooms, ([90.0] + 8 * [3.75]) * House.DAYS)
    np.testing.assert_allclose(for_hot_water_only, [15.0] * House.DAYS)


def test_every_run_is_drawn_and_counted_once() -> None:
    """The bars hold all runs, the shortest and the longest too, also at steps shorter than a minute."""
    results = House.results()
    results.index = pd.date_range("2021-01-01", periods=len(results), freq="10s")
    ax = _panels(House.draw(results))[0]
    assert sum(patch.get_height() for container in ax.containers for patch in container) == pytest.approx(10 * House.DAYS)


def test_a_heat_pump_without_hot_water_and_a_second_one_count_too() -> None:
    """A heat pump without hot water publishes no ratio for it, and the runs of two heat pumps are counted together."""
    results = House.results().drop(columns=[House.RATIO_HOT_WATER])
    results[House.MODE] = results[House.MODE].replace(2.0, 0.0)
    second = {column: column.replace("heating-HeatPump", "second-HeatPump") for column in House.HEAT_PUMP if column in results}
    panel, _ = CompressorPanel.from_context(House.context(results.join(results[list(second)].rename(columns=second))))
    assert panel is not None and list(panel.runs_in_minutes) == [CompressorPanel.FOR_THE_ROOMS]
    assert len(panel.runs_in_minutes[CompressorPanel.FOR_THE_ROOMS]) == 2 * 9 * House.DAYS


def test_the_emitters_show_only_flowing_water() -> None:
    """One cell holds all steps with flow, coloured by the water drawn; the standing water of 20 °C is not drawn."""
    ax = _panels(House.draw(House.results()[list(House.EMITTERS)]))[0]
    mesh = next(item for item in ax.collections if isinstance(item, QuadMesh))
    flows = np.ma.filled(np.ma.asarray(mesh.get_array(), dtype=float), np.nan)
    assert flows[np.isfinite(flows)].tolist() == pytest.approx([0.25])
    assert (ax.get_xlim(), ax.get_ylim()) == ((27.0, 29.5), (34.0, 36.5))
    assert [text.get_text() for text in ax.texts] == ["5 K"]
    assert _legend(ax) == [], "without a design supply temperature in the run none is drawn"


def test_the_cells_hold_every_temperature_and_the_mean_flow() -> None:
    """The edges lie at half degrees around all values, and a cell without a step has no value."""
    np.testing.assert_allclose(EmitterPanel.cell_edges(np.array([20.1, 20.5])), [20.0, 20.5, 21.0])
    panel = EmitterPanel(
        inlet_in_celsius=np.array([30.1, 30.2, 31.0]),
        return_in_celsius=np.array([25.0, 25.4, 25.5]),
        drawn_in_kg_per_second=np.array([0.1, 0.3, 0.4]),
        design_supply_in_celsius=None,
    )
    cells = panel.mean_flow_by_cell(np.array([25.0, 25.5, 26.0]), np.array([30.0, 30.5, 31.0, 31.5]))
    np.testing.assert_allclose(cells, [[0.2, np.nan], [np.nan, np.nan], [np.nan, 0.4]])


def test_the_battery_moves_by_the_range_of_each_day() -> None:
    """60 % on each day in January and nothing in February, which is drawn too."""
    panel, lacks = BatteryPanel.from_context(House.context(House.results()))
    assert panel is not None and lacks == ""
    np.testing.assert_allclose(panel.swing_in_percent, [60.0] * 31 + [0.0] * 3, atol=1e-9)
    ax = _panels(draw_cycling_hydronics([panel]))[0]
    medians = next(item for item in ax.collections if item.get_label() == "Median of the days")
    assert isinstance(medians, LineCollection)
    assert [float(np.asarray(segment)[0, 1]) for segment in medians.get_segments()] == pytest.approx([60.0, 0.0], abs=1e-9)


@pytest.mark.parametrize(
    ("columns", "changes", "reason"),
    [
        ((), {}, "The run has no heat pump that publishes its operating mode, no heat distribution system that publishes the temperature of its emitters, no battery."),
        (House.HEAT_PUMP, {House.MODE: -1.0}, "a heat pump that never heats"),
        (House.EMITTERS, {House.FLOW: 0.0}, "a heat distribution system in which water never flows"),
    ],
)
def test_the_reason_says_what_the_run_lacks(tmp_path: Path, columns: Tuple[str, ...], changes: Dict[str, float], reason: str) -> None:
    """A missing component, a heat pump that only cools and still water have different reasons, and nothing is written."""
    results = House.results()[list(columns)].assign(**changes)
    outcome = render_cycling_hydronics(OverviewChartContext(results=results, output_dir=tmp_path))
    assert outcome.skipped_reason is not None and reason in outcome.skipped_reason
    assert not list(tmp_path.iterdir())


def test_a_battery_needs_whole_days_and_the_chart_needs_steps(tmp_path: Path) -> None:
    """Half a day has no range of a day, and empty results are no failure of the chart."""
    battery = House.results()[list(House.BATTERY)]
    for results, reason in ((battery.iloc[48:], "a battery, but not whole days that begin at midnight"), (battery.iloc[:0], "The results have no steps.")):
        outcome = render_cycling_hydronics(OverviewChartContext(results=results, output_dir=tmp_path))
        assert outcome.skipped_reason is not None and reason in outcome.skipped_reason


@pytest.mark.parametrize("column", [House.MODE, House.HEAT_ROOMS, House.RATIO_HOT_WATER, House.INLET, House.RETURN, House.FLOW, House.CHARGE])
def test_a_value_that_is_not_finite_is_an_error(column: str) -> None:
    """A gap would otherwise split a run or drop a step without a word."""
    results = House.results()
    results.loc[results.index[5], column] = np.nan
    with pytest.raises(ValueError, match="not finite"):
        House.draw(results)


@pytest.mark.parametrize(
    ("column", "message"),
    [(House.STARTS, "'heating-HeatPump' publishes no CounterOnOff"), (House.FLOW, "publishes no WaterTemperatureOutput or no WaterMassFlowHDS")],
)
def test_a_component_that_lacks_an_output_is_an_error(column: str, message: str) -> None:
    """The components always publish these outputs, so a missing one is a fault and not a house without them."""
    with pytest.raises(ValueError, match=message):
        House.draw(House.results().drop(columns=[column]))
