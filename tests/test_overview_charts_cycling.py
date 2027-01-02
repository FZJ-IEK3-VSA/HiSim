"""Tests of how the heat pump, the emitters and the battery are run (Chart 08)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pytest
from matplotlib.axes import Axes
from matplotlib.collections import LineCollection, QuadMesh
from matplotlib.figure import Figure

from hisim import log
from hisim.components.advanced_battery_bslib import Battery
from hisim.components.heat_distribution_system import HeatDistribution
from hisim.components.more_advanced_heat_pump import MoreAdvancedHeatPumpHPLib
from hisim.contracts.compressor_running_time import HeatingRuns
from hisim.postprocessing.overview_charts import cycling_hydronics, runner
from hisim.postprocessing.overview_charts.common import OverviewChartContext, OverviewPackResult, save_figure
from hisim.postprocessing.overview_charts.cycling_hydronics import CHART_ID, BatteryPanel, CompressorPanel, EmitterPanel, draw_cycling_hydronics, render_cycling_hydronics
from hisim.postprocessing.overview_charts.runner import generate_overview_charts
from tests.test_energy_balance_generators import run_household

pytestmark = pytest.mark.base


class House:
    """Results of 34 days from January 1 in steps of 15 minutes; heat pump and emitters do the same every day.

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


def test_the_registered_chart_is_written_without_changing_matplotlibs_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The chart pack writes the chart with its three panels in both formats and leaves every global Matplotlib setting as it was."""
    before = dict(plt.rcParams)
    titles: List[str] = []

    def save(figure: Figure, *arguments: Any, **options: Any) -> Tuple[Path, ...]:
        """Note the titles of the panels and save the chart."""
        titles.extend(ax.get_title() for ax in _panels(figure))
        return save_figure(figure, *arguments, **options)

    monkeypatch.setattr(cycling_hydronics, "save_figure", save)
    pack = generate_overview_charts(OverviewChartContext(results=House.results(), output_dir=tmp_path, formats=("png", "pdf"), dpi=60))
    outcome = next(result for result in pack.results if result.chart_id == CHART_ID)
    assert outcome.paths == (tmp_path / "overview_08_cycling_hydronics_battery.png", tmp_path / "overview_08_cycling_hydronics_battery.pdf")
    assert all(path.stat().st_size > 5_000 for path in outcome.paths)
    assert dict(plt.rcParams) == before
    assert [title.split(":")[0] for title in titles] == ["How long the heat pump runs", "Emitters", "Battery"]


def test_the_chart_of_a_real_household_has_a_run_for_each_start_of_the_kpi(tmp_path: Path) -> None:
    """The columns of a real heat pump, its emitters and its battery are found, and the runs are the starts the KPIs count."""
    contexts: List[OverviewChartContext] = []

    def keep(context: OverviewChartContext) -> OverviewPackResult:
        """Keep what the charts get instead of drawing them."""
        contexts.append(context)
        return OverviewPackResult(output_dir=context.output_dir, results=())

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(runner, "generate_overview_charts", keep)
        run_household(tmp_path, "household_heatpump_building_sizer", start="2021-03-26", end="2021-03-29", post_processing_options=("PLOT_SYSTEM_OVERVIEW",))
    panels = [kind.from_context(contexts[0])[0] for kind in (CompressorPanel, EmitterPanel, BatteryPanel)]
    assert isinstance(panels[0], CompressorPanel) and None not in panels
    results = contexts[0].results
    mode, starts = (next(results[column] for column in results if f" - {field} [" in column) for field in ("OnOffStateHeatpump", "CounterOnOff"))
    counted = MoreAdvancedHeatPumpHPLib.heat_pump_starts(starts.to_numpy()) + int(mode.iloc[0] > 0.0)
    assert len(panels[0].runs.for_the_rooms_in_minutes) + len(panels[0].runs.for_hot_water_only_in_minutes) == counted > 1


def test_the_three_panels_say_what_they_show() -> None:
    """The titles, the legends and the names of the months follow from the values of the house."""
    axes = _panels(House.draw(House.results(), {"design_supply_temp_in_celsius": 40.0}))
    assert [ax.get_title() for ax in axes] == [
        "How long the heat pump runs",
        "Emitters: circuit return 7.0 K cooler, mean of the steps with flow",
        "Battery: the charge moves by 56 % of the capacity a day on average",
    ]
    assert [_legend(ax) for ax in axes] == [
        ["For the rooms (306, median 4 min)", "Only for the hot water (34, median 15 min)", "Shortest plausible median for the rooms, 30 min (estimate)"],
        ["Design supply temperature, 40 °C"],
        ["Median of the days"],
    ]
    assert [label.get_text() for label in axes[2].get_xticklabels()] == ["Jan", "Feb"]
    assert axes[1].get_ylim() == (34.0, 41.0), "the line of the design supply temperature lies within the panel"


def test_a_run_ends_only_where_the_compressor_stops() -> None:
    """The change to the hot water does not end a run, and each start within a step begins one.

    A day has one run of 90 min, eight of 3.75 min, since 500 W are a quarter of the minimum output, and one of 15 min.
    """
    panel, lacks = CompressorPanel.from_context(House.context(House.results()))
    assert panel is not None and lacks == ""
    np.testing.assert_allclose(panel.runs.for_the_rooms_in_minutes, ([90.0] + 8 * [3.75]) * House.DAYS)
    np.testing.assert_allclose(panel.runs.for_hot_water_only_in_minutes, [15.0] * House.DAYS)


@pytest.mark.parametrize("step", ["15min", "10s"])
def test_every_run_is_drawn_and_counted_once(step: str) -> None:
    """The bars hold all runs, the shortest and the longest too: 90 min with steps of 15 min, and less than a minute with 10 s."""
    results = House.results()
    results.index = pd.date_range("2021-01-01", periods=len(results), freq=step)
    ax = _panels(House.draw(results))[0]
    assert sum(patch.get_height() for container in ax.containers for patch in container) == pytest.approx(10 * House.DAYS)


def test_a_heat_pump_only_for_hot_water_has_no_limit_and_a_named_time_axis() -> None:
    """The limit is one for the rooms, and an axis that begins and ends near 30 min still has a mark."""
    results = House.results()[list(House.HEAT_PUMP)]
    results[House.MODE] = results[House.MODE].replace(1.0, 0.0)
    ax = _panels(House.draw(results))[0]
    # The 30 min from 1 o'clock have no counted start here and belong to the run of 15 min at noon.
    assert _legend(ax) == ["Only for the hot water (34, median 45 min)"] and not ax.lines
    axis = _panels(draw_cycling_hydronics([CompressorPanel(HeatingRuns(for_the_rooms_in_minutes=(25.0,), for_hot_water_only_in_minutes=()))]))[0].xaxis
    assert [label.get_text() for label in axis.get_ticklabels()] == ["30 min"]


def test_hot_water_without_running_time_is_no_run() -> None:
    """A charge at a part-load ratio of 0 can count a start, and a heat pump with nothing else never heats."""
    results = House.results().assign(**{House.RATIO_HOT_WATER: 0.0})
    panel, _ = CompressorPanel.from_context(House.context(results))
    assert panel is not None and not panel.runs.for_hot_water_only_in_minutes
    results[House.MODE] = results[House.MODE].replace(1.0, 0.0)
    assert CompressorPanel.from_context(House.context(results)) == (None, "a heat pump that never heats")


def test_a_heat_pump_without_hot_water_and_a_second_one_count_too() -> None:
    """A heat pump without hot water publishes no ratio for it, and the runs of two heat pumps are counted together."""
    results = House.results().drop(columns=[House.RATIO_HOT_WATER])
    results[House.MODE] = results[House.MODE].replace(2.0, 0.0)
    second = {column: column.replace("heating-HeatPump", "second-HeatPump") for column in House.HEAT_PUMP if column in results}
    panel, _ = CompressorPanel.from_context(House.context(results.join(results[list(second)].rename(columns=second))))
    assert panel is not None and not panel.runs.for_hot_water_only_in_minutes
    assert len(panel.runs.for_the_rooms_in_minutes) == 2 * 9 * House.DAYS


def test_the_emitters_show_only_flowing_water() -> None:
    """One cell holds all steps with flow, coloured by the water drawn; the standing water of 20 °C is not drawn."""
    ax = _panels(House.draw(House.results()[list(House.EMITTERS)]))[0]
    mesh = next(item for item in ax.collections if isinstance(item, QuadMesh))
    flows = np.ma.filled(np.ma.asarray(mesh.get_array(), dtype=float), np.nan)
    assert flows[np.isfinite(flows)].tolist() == pytest.approx([0.25])
    assert (ax.get_xlim(), ax.get_ylim()) == ((27.0, 29.5), (34.0, 36.5))
    assert [text.get_text() for text in ax.texts] == ["5 K"]
    assert "return" in ax.get_xlabel().lower() and "°C" in ax.get_xlabel()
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
    cooling = replace(panel, inlet_in_celsius=np.array([20.0, 20.0, 20.0]), return_in_celsius=np.array([24.0, 25.0, 26.0]))
    assert cooling.title == "Emitters: circuit return 5.0 K warmer, mean of the steps with flow"


def test_the_battery_moves_by_the_range_of_each_day() -> None:
    """60 % on each day in January and nothing in February, which is drawn too.

    A day begins with the charge at the end of the day before: February 1 falls from 80 to 50 %.
    """
    panel, lacks = BatteryPanel.from_context(House.context(House.results()))
    assert panel is not None and lacks == ""
    np.testing.assert_allclose(panel.swing_in_percent, [60.0] * 31 + [30.0] + [0.0] * 2, atol=1e-9)
    ax = _panels(draw_cycling_hydronics([panel]))[0]
    medians = next(item for item in ax.collections if item.get_label() == "Median of the days")
    assert isinstance(medians, LineCollection)
    assert [float(np.asarray(segment)[0, 1]) for segment in medians.get_segments()] == pytest.approx([60.0, 0.0], abs=1e-9)


@pytest.mark.parametrize(
    ("columns", "changes", "reason"),
    [
        (
            (),
            {},
            "The run has no heat pump that publishes its operating mode, no heat distribution system that publishes the temperature of its emitters, "
            "no battery that publishes its state of charge.",
        ),
        (House.HEAT_PUMP, {House.MODE: -1.0}, "a heat pump that never heats"),
        (House.EMITTERS, {House.FLOW: 0.0}, "a heat distribution system in which water never flows"),
    ],
    ids=["no component", "only cooling", "standing water"],
)
def test_the_reason_says_what_the_run_lacks(tmp_path: Path, columns: Tuple[str, ...], changes: Dict[str, float], reason: str) -> None:
    """A missing component, a heat pump that only cools and still water have different reasons, and nothing is written."""
    results = House.results()[list(columns)].assign(**changes)
    outcome = render_cycling_hydronics(OverviewChartContext(results=results, output_dir=tmp_path))
    assert outcome.skipped_reason is not None and reason in outcome.skipped_reason
    assert not list(tmp_path.iterdir())


def test_a_panel_that_is_left_out_is_named_in_the_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The chart of the other panels is written, so its result cannot say what is missing."""
    messages: List[str] = []
    monkeypatch.setattr(log, "information", messages.append)
    assert render_cycling_hydronics(OverviewChartContext(results=House.results().iloc[:-1], output_dir=tmp_path, dpi=40)).rendered
    assert messages == ["A panel of the overview chart 'cycling_hydronics' is left out: the run has a battery, but not whole days that begin at midnight."]


def test_a_battery_needs_whole_days_and_the_chart_needs_steps(tmp_path: Path) -> None:
    """Half a day has no range of a day, whole days from noon are not the days of the calendar, and empty results are no failure of the chart."""
    battery = House.results()[list(House.BATTERY)]
    no_days = "a battery, but not whole days that begin at midnight"
    for results, reason in ((battery.iloc[48:], no_days), (battery.iloc[48:-48], no_days), (battery.iloc[:0], "The results have no steps.")):
        outcome = render_cycling_hydronics(OverviewChartContext(results=results, output_dir=tmp_path))
        assert outcome.skipped_reason is not None and reason in outcome.skipped_reason


@pytest.mark.parametrize("column", [*House.HEAT_PUMP, *House.EMITTERS, House.CHARGE])
def test_a_value_that_is_not_finite_is_an_error(column: str) -> None:
    """A gap would otherwise split a run or drop a step without a word."""
    results = House.results()
    results.loc[results.index[5], column] = np.nan
    with pytest.raises(ValueError, match="not finite"):
        House.draw(results)


@pytest.mark.parametrize(
    ("column", "message"),
    [
        (House.STARTS, "'heating-HeatPump' publishes no CounterOnOff"),
        (House.HEAT_ROOMS, "'heating-HeatPump' publishes no ThermalOutputPowerSH"),
        (House.RATIO_ROOMS, "'heating-HeatPump' publishes no ActualPartLoadRatioSh"),
        (House.LOWEST_HEAT, "'heating-HeatPump' publishes no ThermalPowerAtMinimumLoadSpaceHeatingInWatt"),
        (House.RATIO_HOT_WATER, "heats hot water, but its part-load ratio for it is missing"),
        (House.RETURN, "publishes no WaterTemperatureOutput in °C or no WaterMassFlowHDS in kg/s"),
        (House.FLOW, "publishes no WaterTemperatureOutput in °C or no WaterMassFlowHDS in kg/s"),
    ],
)
def test_a_component_that_lacks_an_output_is_an_error(column: str, message: str) -> None:
    """The components always publish these outputs, so a missing one is a fault and not a house without them."""
    with pytest.raises(ValueError, match=message):
        House.draw(House.results().drop(columns=[column]))


def test_a_chart_without_a_panel_is_refused() -> None:
    """The chart is left out before it is drawn, so drawing nothing is a fault."""
    with pytest.raises(ValueError, match="positive integer"):
        draw_cycling_hydronics([])
