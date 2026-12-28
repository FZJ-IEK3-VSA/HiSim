"""Tests of what the heat pump or the boiler does over the run, and how often it switches (Chart 11)."""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pytest
from matplotlib.axes import Axes
from matplotlib.colors import to_hex, to_rgb

from hisim import log
from hisim.components.controller_l2_energy_management_system import L2GenericEnergyManagementSystem
from hisim.components.generic_boiler import GenericBoiler
from hisim.components.heating_curve import HeatingCurveController
from hisim.components.more_advanced_heat_pump import MoreAdvancedHeatPumpHPLib
from hisim.components.more_advanced_heat_pump.controller_dhw import HeatPumpDhwState
from hisim.components.more_advanced_heat_pump.controller_space_heating import HeatPumpSpaceHeatingMode
from hisim.contracts.compressor_running_time import CompressorRunningTime
from hisim.postprocessing.overview_charts.common import OverviewChartContext, create_figure
from hisim.postprocessing.overview_charts.cycling_hydronics import CompressorPanel
from hisim.postprocessing.overview_charts.runner import generate_overview_charts
from hisim.postprocessing.overview_charts.state_timeline import (
    CHART_ID,
    Activity,
    BusiestDaysPanel,
    CarpetPanel,
    DeviceTimeline,
    EnergyManagerRaises,
    Marker,
    Mode,
    Switch,
    draw_state_timeline,
    render_state_timeline,
    rows_of,
    style_months,
)

pytestmark = pytest.mark.base


class House:
    """Results of 34 days from January 1 in steps of 15 minutes, in which the heat pump does the same every day.

    - 2 to 4 o'clock: for the rooms, continuously, with 90 s of defrosting in each step and the backup rod in the first one,
    - 4 to 4:30: for the hot water, without a stop in between,
    - 6 to 8 o'clock: for the rooms with a quarter of its minimum output and one start in each step, the rooms' set temperature raised,
    - 12 to 12:15: 40 % of the step for the hot water, the storage's set temperature raised, and 60 % cooling.

    The heating season ends with January. The boiler burns 10 minutes of the step at 6 o'clock, twice as long for the hot
    water as for the rooms, and 5 minutes for the rooms at 7 o'clock, with a start and a half each time.
    """

    HP = "heating-HeatPump"
    MODE = f"{HP} - {MoreAdvancedHeatPumpHPLib.HeatPumpOnOffState} [Any - -]"
    STARTS = f"{HP} - {MoreAdvancedHeatPumpHPLib.CounterOnOff} [Any - -]"
    HEAT_ROOMS = f"{HP} - {MoreAdvancedHeatPumpHPLib.ThermalOutputPowerSH} [Heating - W]"
    RATIO_ROOMS = f"{HP} - {MoreAdvancedHeatPumpHPLib.ActualPartLoadRatioSh} [Any - fraction]"
    RATIO_HOT_WATER = f"{HP} - {MoreAdvancedHeatPumpHPLib.ActualPartLoadRatioDhw} [Any - fraction]"
    LOWEST_HEAT = f"{HP} - {MoreAdvancedHeatPumpHPLib.ThermalPowerAtMinimumLoadSpaceHeatingInWatt} [Heating - W]"
    ROD = f"{HP} - {MoreAdvancedHeatPumpHPLib.ElectricalInputPowerHeatingRod} [Electricity - W]"
    DEFROST_TIME = f"{HP} - {MoreAdvancedHeatPumpHPLib.DefrostTimeInSeconds} [Time - s]"
    DEFROST_EVENTS = f"{HP} - {MoreAdvancedHeatPumpHPLib.DefrostEvents} [Any - -]"
    TO_ROOMS = f"{HP} - {MoreAdvancedHeatPumpHPLib.CounterSwitchToSH} [Any - -]"
    TO_HOT_WATER = f"{HP} - {MoreAdvancedHeatPumpHPLib.CounterSwitchToDHW} [Any - -]"
    RAISE_ROOMS = f"control-EMS - {L2GenericEnergyManagementSystem.BuildingTemperatureModifierInKelvin} [Temperature - K]"
    RAISE_BUFFER = f"control-EMS - {L2GenericEnergyManagementSystem.SpaceHeatingWaterStorageTemperatureModifier} [Temperature - °C]"
    RAISE_HOT_WATER = f"control-EMS - {L2GenericEnergyManagementSystem.DomesticHotWaterStorageTemperatureModifier} [Temperature - °C]"
    SEASON = f"HeatingCurveController - {HeatingCurveController.HeatingSeason} [Any - binary]"

    BURNING_TIME = f"heating-Boiler - {GenericBoiler.OperatingTimeInSeconds} [Time - s]"
    BOILER_STARTS = f"heating-Boiler - {GenericBoiler.NumberOfStarts} [Any - -]"
    BOILER_ROOMS = f"heating-Boiler - {GenericBoiler.ActualPartLoadRatioSh} [Any - fraction]"
    BOILER_HOT_WATER = f"heating-Boiler - {GenericBoiler.ActualPartLoadRatioDhw} [Any - fraction]"
    BOILER_SIGNAL = f"heating-Boiler - {GenericBoiler.ActualControlSignalShAsFraction} [Any - fraction]"
    BOILER = (BURNING_TIME, BOILER_STARTS, BOILER_ROOMS, BOILER_HOT_WATER, BOILER_SIGNAL)

    DAYS = 34
    LABEL = f"Heat pump ({HP})"

    @classmethod
    def results(cls) -> pd.DataFrame:
        """Return the results of the house with the heat pump."""
        index = pd.date_range("2021-01-01", periods=cls.DAYS * 96, freq="15min")
        hour = index.hour.to_numpy() + index.minute.to_numpy() / 60.0
        continuous, cycling = (hour >= 2.0) & (hour < 4.0), (hour >= 6.0) & (hour < 8.0)
        charge, noon = (hour >= 4.0) & (hour < 4.5), hour == 12.0
        rooms = continuous | cycling
        return pd.DataFrame(
            {
                cls.MODE: np.where(rooms, 1.0, np.where(charge | noon, 2.0, 0.0)),
                cls.STARTS: np.cumsum((hour == 2.0) | cycling | noon).astype(float),
                cls.HEAT_ROOMS: np.where(continuous, 4000.0, np.where(cycling, 500.0, 0.0)),
                cls.RATIO_ROOMS: np.where(continuous, 0.5, np.where(cycling, 0.1, np.where(noon, 0.6, 0.0))),
                cls.RATIO_HOT_WATER: np.where(charge, 1.0, np.where(noon, 0.4, 0.0)),
                cls.LOWEST_HEAT: 2000.0,
                cls.ROD: np.where(hour == 2.0, 1500.0, 1e-9),
                cls.DEFROST_TIME: np.cumsum(np.where(continuous, 90.0, 0.0)),
                cls.DEFROST_EVENTS: 0.0,
                cls.TO_ROOMS: np.cumsum((hour == 2.0) | cycling).astype(float),
                cls.TO_HOT_WATER: np.cumsum((hour == 4.0) | noon).astype(float),
                cls.RAISE_ROOMS: np.where(cycling, 2.0, 0.0),
                cls.RAISE_BUFFER: 0.0,
                cls.RAISE_HOT_WATER: np.where(noon, 10.0, 0.0),
                cls.SEASON: np.where(index.month == 1, 1.0, 0.0),
            },
            index=index,
        )

    @classmethod
    def results_with_boiler(cls) -> pd.DataFrame:
        """Return the results of the house with the boiler instead."""
        index = pd.date_range("2021-01-01", periods=cls.DAYS * 96, freq="15min")
        hour = index.hour.to_numpy() + index.minute.to_numpy() / 60.0
        both, rooms = hour == 6.0, hour == 7.0
        return pd.DataFrame(
            {
                cls.BURNING_TIME: np.where(both, 600.0, np.where(rooms, 300.0, 0.0)),
                cls.BOILER_STARTS: np.where(both | rooms, 1.5, 0.0),
                cls.BOILER_ROOMS: np.where(both, 0.2, np.where(rooms, 0.3, 0.0)),
                cls.BOILER_HOT_WATER: np.where(both, 0.4, 0.0),
                cls.BOILER_SIGNAL: np.where(both | rooms, 1.0, 0.0),
            },
            index=index,
        )

    @classmethod
    def context(cls, results: pd.DataFrame) -> OverviewChartContext:
        """Return the results as the chart gets them; nothing is written with it."""
        return OverviewChartContext(results=results, output_dir=Path("not_written"))

    @classmethod
    def device(cls, results: pd.DataFrame) -> DeviceTimeline:
        """Return the only device of the results."""
        devices, _ = DeviceTimeline.all_of_run(cls.context(results))
        assert len(devices) == 1
        return devices[0]

    @classmethod
    def draw(cls, results: pd.DataFrame) -> List[Axes]:
        """Draw all panels without writing them and return them from the top left to the bottom right."""
        context = cls.context(results)
        devices, _ = DeviceTimeline.all_of_run(context)
        return list(draw_state_timeline([row for device in devices for row in rows_of(device, context)]).axes)


def _title(ax: Axes) -> str:
    """Return the title of a panel."""
    return str(ax.get_title(loc="left"))


def _legend(ax: Axes) -> List[str]:
    """Return the names in the legend of a panel."""
    legend = ax.get_legend()
    return [] if legend is None else [text.get_text() for text in legend.get_texts()]


def _lanes(ax: Axes) -> List[str]:
    """Return the names of the lanes from the bottom to the top."""
    return [label.get_text() for label in ax.get_yticklabels()]


def test_the_registered_chart_is_written_without_changing_matplotlibs_settings(tmp_path: Path) -> None:
    """The chart pack writes the chart in both formats and leaves every global Matplotlib setting as it was."""
    before = dict(plt.rcParams)
    pack = generate_overview_charts(OverviewChartContext(results=House.results(), output_dir=tmp_path, formats=("png", "pdf"), dpi=60))
    outcome = next(result for result in pack.results if result.chart_id == CHART_ID)
    assert outcome.paths == (tmp_path / "overview_11_controller_state_timeline.png", tmp_path / "overview_11_controller_state_timeline.pdf")
    assert all(path.stat().st_size > 5_000 for path in outcome.paths)
    assert dict(plt.rcParams) == before


def test_the_four_panels_say_what_they_show() -> None:
    """A day has 2 h + 8 x 0.25 x 15 min for the rooms, 36 min for the hot water, 9 min of cooling, 12 min of defrosting and 10 starts."""
    axes = House.draw(House.results())
    assert [_title(ax) for ax in axes] == [
        f"{House.LABEL}: its operating mode in every step",
        f"{House.LABEL}: 20 starts in 48 h from 2021-01-01 00:00, the most of any two days (height of a bar: share of the step)",
        f"{House.LABEL}: runs 110 h, 14 % of the time",
        f"{House.LABEL}: 340 starts, 10.0 a day",
    ]
    assert _legend(axes[0]) == [mode.label for mode in Mode if mode not in (Mode.COOLING, Mode.HOT_WATER_RAISED)] + [Mode.HOT_WATER_RAISED.label]
    assert sorted(_legend(axes[2])) == ["Cooling (5 h)", "Defrosting (7 h)", "For the hot water (20 h)", "For the rooms (85 h)"]
    assert _legend(axes[3]) == ["Starts (340)", "Changes to the rooms, with starts for them (306)", "Changes to the hot water (68)"]
    assert [label.get_text() for label in axes[3].get_xticklabels()] == ["Jan", "Feb"]


def test_the_starts_are_those_of_the_kpi_and_of_the_chart_of_the_runs() -> None:
    """The published counter tells the starts, also where one step holds a start and its neighbours have the same mode."""
    results = House.results()
    starts = House.device(results).switches[Switch.STARTS]
    runs = CompressorPanel.runs_of(House.context(results), House.HP)
    assert starts.sum() == 340
    assert starts.sum() == MoreAdvancedHeatPumpHPLib.heat_pump_starts(results[House.STARTS].to_numpy())
    assert starts.sum() == len(runs.for_the_rooms_in_minutes) + len(runs.for_hot_water_only_in_minutes)
    bars = House.draw(results)[3].containers[0]
    assert [patch.get_height() for patch in bars] == [310.0, 30.0]


def test_a_start_in_the_first_step_is_not_counted_as_in_the_kpi() -> None:
    """Nothing is known of the time before the first step."""
    results = House.results().iloc[8:]
    assert results[House.STARTS].iloc[0] == 1.0
    assert House.device(results).switches[Switch.STARTS].sum() == 339 == MoreAdvancedHeatPumpHPLib.heat_pump_starts(results[House.STARTS].to_numpy())


def test_the_times_are_those_of_the_kpi() -> None:
    """The hours for the rooms and the hot water add up to the heating time the heat pump reports."""
    results = House.results()
    device = House.device(results)
    heating_time_in_hours = CompressorRunningTime.heating_time_in_hours(
        on_off_state=results[House.MODE].to_numpy(),
        space_heating_thermal_power_in_watt=results[House.HEAT_ROOMS].to_numpy(),
        space_heating_ratio=results[House.RATIO_ROOMS].to_numpy(),
        hot_water_ratio=results[House.RATIO_HOT_WATER].to_numpy(),
        minimum_output_in_watt=2000.0,
        seconds_per_timestep=900,
    )
    assert device.hours_of(Activity.ROOMS).sum() + device.hours_of(Activity.HOT_WATER).sum() == pytest.approx(heating_time_in_hours)
    assert device.hours_of(Activity.ROOMS).sum() == pytest.approx(2.5 * House.DAYS)
    assert device.hours_of(Activity.COOLING).sum() == pytest.approx(0.15 * House.DAYS)
    assert device.hours_of(Activity.DEFROSTING).sum() == pytest.approx(0.2 * House.DAYS)


@pytest.mark.parametrize(
    ("time", "mode"),
    [
        ("2021-01-05 01:00", Mode.OFF),
        ("2021-01-05 03:00", Mode.ROOMS),
        ("2021-01-05 04:15", Mode.HOT_WATER),
        ("2021-01-05 07:00", Mode.ROOMS_RAISED),
        ("2021-01-05 12:00", Mode.HOT_WATER_RAISED),
        ("2021-02-02 01:00", Mode.OFF_OUTSIDE_SEASON),
        ("2021-02-02 03:00", Mode.ROOMS),
    ],
)
def test_the_carpet_has_the_colour_of_the_mode_of_each_step(time: str, mode: Mode) -> None:
    """The colour drawn at a day and a time is the one the legend has for the mode."""
    image = House.draw(House.results())[0].images[0]
    step = pd.Timestamp(time)
    assert to_hex(np.asarray(image.get_array())[step.hour * 4 + step.minute // 15, step.dayofyear - 1]) == mode.color


def test_the_carpet_mixes_steps_it_cannot_show_one_by_one() -> None:
    """Three steps of a minute share a row and no two days a column; a number of steps without such a divisor gets fewer rows."""
    positions = np.full((1440, 2), list(Mode).index(Mode.OFF))
    positions[1, 0] = list(Mode).index(Mode.HOT_WATER)
    picture = CarpetPanel.picture(positions)
    off, hot_water = np.array(to_rgb(Mode.OFF.color)), np.array(to_rgb(Mode.HOT_WATER.color))
    assert picture.shape == (480, 2, 3)
    np.testing.assert_allclose(picture[0, 0], (2.0 * off + hot_water) / 3.0)
    np.testing.assert_allclose(picture[0, 1], off)
    assert CarpetPanel.picture(positions[:675]).shape == (225, 2, 3)


def test_cooling_has_a_mode_of_its_own_and_no_season_leaves_one_kind_of_off() -> None:
    """A step that only cools is no idle step; a run that publishes no heating season has plain off steps."""
    results = House.results().drop(columns=[House.SEASON])
    results[House.MODE] = results[House.MODE].replace(1.0, -1.0)
    assert set(House.device(results).modes) == {Mode.OFF, Mode.COOLING, Mode.HOT_WATER, Mode.HOT_WATER_RAISED}
    only_cooling = results.assign(**{House.MODE: -1.0})
    assert list(House.device(only_cooling).shares) == [Activity.COOLING, Activity.DEFROSTING]


def test_the_names_of_the_modes_are_those_the_controllers_command() -> None:
    """The heat pump publishes the value of the controller it follows."""
    assert CompressorRunningTime.COOLING_STATE == HeatPumpSpaceHeatingMode.COOLING
    assert CompressorRunningTime.SPACE_HEATING_STATE == HeatPumpSpaceHeatingMode.HEATING
    assert CompressorRunningTime.HOT_WATER_STATE == HeatPumpDhwState.ON
    assert CompressorRunningTime.OFF_STATE == HeatPumpSpaceHeatingMode.OFF == HeatPumpDhwState.OFF


@pytest.mark.parametrize(
    ("column", "for_the_rooms", "for_the_hot_water"),
    [(House.RAISE_ROOMS, True, False), (House.RAISE_BUFFER, True, False), (House.RAISE_HOT_WATER, False, True)],
)
def test_each_raise_of_the_energy_manager_counts(column: str, for_the_rooms: bool, for_the_hot_water: bool) -> None:
    """The energy manager can raise only one of the three, by any amount."""
    results = House.results().assign(**{House.RAISE_ROOMS: 0.0, House.RAISE_BUFFER: 0.0, House.RAISE_HOT_WATER: 0.0})
    raises = EnergyManagerRaises.from_context(House.context(results.assign(**{column: 0.05})))
    assert (raises.for_the_rooms.all(), raises.for_the_hot_water.all()) == (for_the_rooms, for_the_hot_water)
    assert (raises.for_the_rooms.any(), raises.for_the_hot_water.any()) == (for_the_rooms, for_the_hot_water)


def test_the_two_days_with_the_most_starts_are_shown() -> None:
    """More starts in the last half day of the run move the window to its last 48 h."""
    results = House.results().iloc[:-48]
    more = np.zeros(len(results))
    more[-4:] = 5.0
    results[House.STARTS] += np.cumsum(more)
    panel = BusiestDaysPanel.from_device(House.device(results))
    assert (panel.window.start, panel.window.end) == (pd.Timestamp("2021-02-01 12:00"), pd.Timestamp("2021-02-03 12:00"))
    assert BusiestDaysPanel.number_of_starts(panel.device, panel.window) == 40.0
    assert panel.title == f"{House.LABEL}: 40 starts in 48 h from 2021-02-01 12:00, the most of any two days"


def test_the_lanes_show_everything_a_step_holds() -> None:
    """A step with hot water and cooling fills a part of both lanes, and what does not occur has no lane."""
    ax = House.draw(House.results())[1]
    assert _lanes(ax) == [
        Activity.ROOMS.label,
        Activity.HOT_WATER.label,
        Activity.COOLING.label,
        Activity.DEFROSTING.label,
        Marker.ROD.label,
        Marker.ROOMS_RAISED.label,
        Marker.HOT_WATER_RAISED.label,
        Marker.STARTS.label,
    ]
    heights = {collection.get_label(): np.ptp(np.asarray(collection.get_paths()[0].vertices)[:, 1]) for collection in ax.collections}
    assert heights[Activity.ROOMS.label] == pytest.approx(BusiestDaysPanel.LANE_HEIGHT)
    assert heights[Activity.COOLING.label] == pytest.approx(0.6 * BusiestDaysPanel.LANE_HEIGHT)
    assert heights[Activity.DEFROSTING.label] == pytest.approx(0.1 * BusiestDaysPanel.LANE_HEIGHT)
    markers = next(line for line in ax.lines if line.get_marker() == "|")
    assert len(np.asarray(markers.get_xdata())) == 20
    without_rod = House.results().assign(**{House.ROD: 1e-9})
    assert Marker.ROD.label not in _lanes(House.draw(without_rod)[1]), "a rounding error is no rod that heats"


@pytest.mark.parametrize("steps", [slice(0, 3 * 96), slice(2, 2 + 30 * 96)])
def test_a_short_run_and_one_without_whole_days_have_no_carpet(steps: slice, monkeypatch: pytest.MonkeyPatch) -> None:
    """The other panels are drawn, and the log says why one is missing."""
    messages: List[str] = []
    monkeypatch.setattr(log, "information", messages.append)
    titles = [_title(ax) for ax in House.draw(House.results().iloc[steps])]
    assert len(titles) == 3 and "starts in 48 h" in titles[0]
    assert messages == [
        "Overview chart 'state_timeline': the modes of every step are left out, "
        "since the run is not at least 28 whole days that begin at midnight."
    ]


def test_a_run_shorter_than_two_days_is_shown_whole() -> None:
    """The title tells the real length of the window."""
    ax = House.draw(House.results().iloc[:32])[0]
    assert _title(ax) == f"{House.LABEL}: 9 starts in 8 h from 2021-01-01 00:00, the whole run (height of a bar: share of the step)"


def test_a_boiler_divides_its_time_like_its_ratios() -> None:
    """10 min with twice the ratio for the hot water are 400 s and 200 s; the starts are the sum of the published ones, as in the KPI."""
    device = House.device(House.results_with_boiler())
    assert device.label == "Boiler (heating-Boiler)"
    assert device.hours_of(Activity.HOT_WATER).sum() * 3600.0 == pytest.approx(400.0 * House.DAYS)
    assert device.hours_of(Activity.ROOMS).sum() * 3600.0 == pytest.approx((200.0 + 300.0) * House.DAYS)
    assert device.switches[Switch.STARTS].sum() == pytest.approx(3.0 * House.DAYS)
    assert [device.modes[step] for step in (0, 24, 28)] == [Mode.OFF, Mode.HOT_WATER, Mode.ROOMS]


def test_every_device_gets_its_own_panels() -> None:
    """Two heat pumps and a boiler are drawn below each other; a heat pump without hot water lacks the outputs for it."""
    results = House.results()
    rooms_only = results.drop(columns=[House.RATIO_HOT_WATER, House.TO_ROOMS, House.TO_HOT_WATER])
    rooms_only[House.MODE] = rooms_only[House.MODE].replace(2.0, 0.0)
    second = {column: column.replace(House.HP, "second-HeatPump") for column in rooms_only if str(column).startswith(House.HP)}
    axes = House.draw(results.join(rooms_only[list(second)].rename(columns=second)).join(House.results_with_boiler()))
    assert [_title(ax).split(":", maxsplit=1)[0] for ax in axes] == [House.LABEL] * 4 + ["Heat pump (second-HeatPump)"] * 4 + ["Boiler (heating-Boiler)"] * 4
    assert _legend(axes[7]) == ["Starts (340)"]


def test_the_values_of_a_month_are_added_up_and_named() -> None:
    """Each step counts for the month it is in, and a long run has names that are turned."""
    device = House.device(House.results())
    np.testing.assert_allclose(device.by_month(np.ones(len(device.times))), [31 * 96, 3 * 96])
    ax = create_figure((4.0, 3.0)).add_subplot()
    ax.bar(range(13), range(13), label="Number")
    style_months(ax, [str(month) for month in range(13)])
    assert ax.get_ylim()[0] == 0.0 and ax.get_ylim()[1] > 13.0
    assert {label.get_rotation() for label in ax.get_xticklabels()} == {45.0}


@pytest.mark.parametrize(
    ("columns", "changes", "reason"),
    [
        ([House.SEASON], {}, "The run has no heat pump and no boiler that publishes what it does in each step."),
        (
            list(House.results().columns),
            {House.MODE: 0.0, House.DEFROST_TIME: 0.0},
            f"The run has only devices that never run: {House.LABEL}.",
        ),
    ],
)
def test_the_reason_says_what_the_run_lacks(tmp_path: Path, columns: List[str], changes: Dict[str, float], reason: str) -> None:
    """A house without such a device and one in which it never runs have different reasons, and nothing is written."""
    outcome = render_state_timeline(OverviewChartContext(results=House.results()[columns].assign(**changes), output_dir=tmp_path))
    assert outcome.skipped_reason == reason
    assert not list(tmp_path.iterdir())


def test_the_chart_needs_two_steps(tmp_path: Path) -> None:
    """A single step has no time over which something changes."""
    outcome = render_state_timeline(OverviewChartContext(results=House.results().iloc[:1], output_dir=tmp_path))
    assert outcome.skipped_reason == "Requires at least 2 steps (got 1)."


@pytest.mark.parametrize("column", [House.MODE, House.RATIO_HOT_WATER, House.ROD, House.DEFROST_TIME, House.TO_ROOMS, House.RAISE_ROOMS, House.SEASON])
def test_a_value_that_is_not_finite_is_an_error(column: str) -> None:
    """A gap would otherwise look like a step in which nothing happens."""
    results = House.results()
    results.loc[results.index[5], column] = np.nan
    with pytest.raises(ValueError, match="not finite"):
        House.device(results)


@pytest.mark.parametrize(
    ("results", "column", "message"),
    [
        (House.results(), House.STARTS, "'heating-HeatPump' publishes no CounterOnOff"),
        (House.results(), House.DEFROST_TIME, "'heating-HeatPump' publishes no DefrostTimeInSeconds"),
        (House.results_with_boiler(), House.BURNING_TIME, "'heating-Boiler' publishes no OperatingTimeInSeconds"),
    ],
)
def test_a_device_that_lacks_an_output_is_an_error(results: pd.DataFrame, column: str, message: str) -> None:
    """The devices always publish these outputs, so a missing one is a fault and not a house without them."""
    with pytest.raises(ValueError, match=message):
        House.device(results.drop(columns=[column]))


def test_a_mode_without_a_name_is_an_error() -> None:
    """A new value of the operating mode must not be drawn as off."""
    results = House.results()
    results.loc[results.index[5], House.MODE] = 3.0
    with pytest.raises(ValueError, match="an operating mode without a name"):
        House.device(results)
