"""Tests of how long the temperatures are exceeded and of the weekly heat balance of the rooms (Chart 12)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Optional, Tuple

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pytest
from matplotlib.axes import Axes

from hisim import loadtypes as lt
from hisim.components.building import Building
from hisim.components.building.building import degree_hours_above, degree_hours_below
from hisim.components.heat_distribution_system import HeatDistribution
from hisim.components.simple_water_storage import SimpleDHWStorage
from hisim.contracts.energy_ports import EnergyPort
from hisim.postprocessing.energy_balance.check import BalanceCheck, ComponentBalance
from hisim.postprocessing.energy_balance.ports import Peer, PortSeries
from hisim.postprocessing.overview_charts import runner
from hisim.postprocessing.overview_charts.common import OverviewChartContext, OverviewPackResult
from hisim.postprocessing.overview_charts.ecdf_heat_balance import (
    CHART_ID,
    HeatBalancePanel,
    HeatFlowNames,
    Panel,
    TemperatureCurve,
    TemperatureLimit,
    TemperaturePanel,
    draw_ecdf_heat_balance,
    render_ecdf_heat_balance,
)
from tests.test_energy_balance_generators import run_household

pytestmark = pytest.mark.base


class House:
    """Ten days in steps of six hours from Friday 2021-03-26, in two calendar weeks of 3 and 7 days, or as many as asked.

    The day has four steps: the room is at 18, 20, 22 and 27 °C, water flows through the emitters in the last two.
    """

    ROOM = f"Building - {Building.TemperatureIndoorAir} [Temperature - °C]"
    SET_TEMP = f"Building - {Building.SetHeatingTemperatureOfStepInCelsius} [Temperature - °C]"
    INLET = f"Hds - {HeatDistribution.EffectiveSupplyTemperatureInCelsius} [Temperature - °C]"
    FLOW = f"Hds - {HeatDistribution.WaterMassFlowHDS} [WarmWater - kg/s]"
    TANK = f"dhw-Tank - {SimpleDHWStorage.WaterTemperatureAtEndOfStepInCelsius} [Temperature - °C]"

    DAY: ClassVar[Dict[str, List[float]]] = {
        ROOM: [18.0, 20.0, 22.0, 27.0],
        SET_TEMP: [20.0, 20.0, 20.0, 20.0],
        INLET: [60.0, 20.0, 35.0, 36.0],
        FLOW: [0.0, 0.0, 0.1, 0.2],
        TANK: [39.0, 40.0, 50.0, 60.0],
    }
    #: The heat of each step, in kWh; 3 come in, 2 go out and 1 is stored.
    PORTS: ClassVar[Dict[str, Tuple[lt.EnergyRole, lt.EnergyBalanceCarrier, float]]] = {
        Building.HeatReceivedInWatt: (lt.EnergyRole.CONSUMPTION, lt.EnergyBalanceCarrier.SPACE_HEATING_HEAT, 2.0),
        Building.SolarGainThroughWindows: (lt.EnergyRole.CONSUMPTION, lt.EnergyBalanceCarrier.SOLAR, 1.0),
        Building.VentilationLossInWatt: (lt.EnergyRole.LOSS, lt.EnergyBalanceCarrier.ROOM_HEAT, 1.5),
        Building.AiringLossInWatt: (lt.EnergyRole.LOSS, lt.EnergyBalanceCarrier.ROOM_HEAT, 0.5),
        Building.ThermalMassStoredEnergyIncreaseInWattHour: (lt.EnergyRole.STORED_CHANGE, lt.EnergyBalanceCarrier.ROOM_HEAT, 1.0),
    }

    @classmethod
    def results(cls, days: int = 10, start: str = "2021-03-26") -> pd.DataFrame:
        """Return the results of the house."""
        index = pd.date_range(start, periods=4 * days, freq="6h")
        return pd.DataFrame({name: np.tile(values, days) for name, values in cls.DAY.items()}, index=index)

    @staticmethod
    def port(channel: str, role: lt.EnergyRole, carrier: lt.EnergyBalanceCarrier, kilowatt_hours: np.ndarray) -> PortSeries:
        """Return a port of the building."""
        return PortSeries("Building", channel, lt.Units.WATT, EnergyPort(role, carrier), Peer.unlinked(), kilowatt_hours)

    @classmethod
    def balance(cls, steps: int, **changes: float) -> ComponentBalance:
        """Return the balance of the building, with another heat per step for the ports named."""
        ports = [cls.port(name, role, carrier, np.full(steps, changes.get(name, heat))) for name, (role, carrier, heat) in cls.PORTS.items()]
        return BalanceCheck().balance("Building", "Building", ports)

    @classmethod
    def context(cls, results: pd.DataFrame, balance: Optional[ComponentBalance] = None, output_dir: Path = Path("not_written")) -> OverviewChartContext:
        """Return what the chart gets."""
        balances = () if balance is None else (balance,)
        metadata = {"design_supply_temp_in_celsius": 35.0}
        return OverviewChartContext(results=results, output_dir=output_dir, formats=("png", "pdf"), dpi=60, metadata=metadata, balances=balances)

    @classmethod
    def heat_balance(cls, results: pd.DataFrame, **changes: float) -> HeatBalancePanel:
        """Return the panel of the weekly balance."""
        panel, instead = HeatBalancePanel.from_context(cls.context(results, cls.balance(len(results), **changes)))
        assert panel is not None and not instead
        return panel

    @classmethod
    def curves(cls, results: pd.DataFrame) -> Dict[str, TemperatureCurve]:
        """Return the curves of the temperatures by name."""
        panel, _ = TemperaturePanel.from_context(cls.context(results))
        assert panel is not None
        return {curve.name: curve for curve in panel.curves}


def _share_at(curve: TemperatureCurve, temp_in_celsius: float) -> float:
    """Return what a reader reads off the curve at a temperature, in %."""
    temps, shares = curve.points()
    return float(shares[np.searchsorted(temps, temp_in_celsius - 1e-9)])


def _axes_of(panel: Panel) -> Axes:
    """Return the only axes of a figure with one panel."""
    axes, *others = draw_ecdf_heat_balance([panel]).axes
    assert not others
    return axes


def test_the_registered_chart_is_written_without_changing_matplotlibs_settings(tmp_path: Path) -> None:
    """The chart pack writes the chart in both formats and leaves every global Matplotlib setting as it was."""
    before = dict(plt.rcParams)
    results = House.results()
    pack = runner.generate_overview_charts(House.context(results, House.balance(len(results)), tmp_path))
    outcome = next(result for result in pack.results if result.chart_id == CHART_ID)
    assert outcome.paths == (tmp_path / "overview_12_ecdf_and_heat_balance.png", tmp_path / "overview_12_ecdf_and_heat_balance.pdf")
    assert all(path.stat().st_size > 5_000 for path in outcome.paths)
    assert dict(plt.rcParams) == before


def test_the_curve_is_the_share_of_the_steps_at_or_above_a_temperature() -> None:
    """With four different steps the lowest is reached always, the highest in a quarter of the time and nothing beyond it."""
    curve = TemperatureCurve("Room", "black", np.array([24.0, 21.0, 20.0, 21.0]), 1.0)
    temps, shares = curve.points()
    assert (temps[0], shares[0]) == (20.0, 100.0)
    assert (temps[-2], shares[-2]) == (24.0, 25.0) and (temps[-1], shares[-1]) == (24.0, 0.0)
    assert [_share_at(curve, temp) for temp in (20.5, 22.0)] == [75.0, 25.0]
    assert len(temps) == TemperatureCurve.POINTS + 1


def test_a_temperature_that_never_changes_is_a_vertical_line() -> None:
    """One step, or many equal ones, are reached always and never exceeded."""
    temps, shares = TemperatureCurve("Room", "black", np.array([21.0]), 24.0).points()
    assert set(temps) == {21.0} and set(shares) == {100.0, 0.0}


def test_each_temperature_has_the_limits_of_the_run() -> None:
    """Per day one step of 6 h is cold (1 K below 19 °C), one overheated (1 K above 26 °C), one above the design supply, one tank too cold."""
    labels = {name: [limit.label for limit in curve.limits] for name, curve in House.curves(House.results()).items()}
    assert labels == {
        "Room air": ["Room more than 1 K below the heating set temperature, below 19 °C: 60.0 h, 60.0 K·h", "Room overheated, above 26 °C: 60.0 h, 60.0 K·h"],
        "Water entering the emitters while it flows": ["Emitters above their design supply of 35 °C: 60.0 h"],
        "Hot-water tank": ["Tank too cold for a warm tap, below 40 °C: 60.0 h"],
    }


def test_the_emitters_count_only_while_water_flows() -> None:
    """The 60 °C of the standing water are not on the curve, and 100 % are the hours with flow."""
    curve = House.curves(House.results())["Water entering the emitters while it flows"]
    assert sorted(set(curve.temps_in_celsius)) == [35.0, 36.0]
    assert _axes_of(TemperaturePanel((curve,))).get_legend_handles_labels()[1][0] == "Water entering the emitters while it flows, 100 % = 120 h"


def test_a_limit_the_run_does_not_tell_is_left_out() -> None:
    """Without a set temperature the room has no lower limit, and without a design supply the emitters have none."""
    panel, _ = TemperaturePanel.from_context(OverviewChartContext(results=House.results().drop(columns=House.SET_TEMP), output_dir=Path("not_written")))
    assert panel is not None
    assert [len(curve.limits) for curve in panel.curves] == [1, 0, 1]


def test_a_set_temperature_that_changes_has_no_line() -> None:
    """With a setback to 16 °C in the cold step the room is not cold, and the limit is only in the legend."""
    results = House.results()
    results[House.SET_TEMP] = np.tile([16.0, 20.0, 20.0, 20.0], 10)
    limit = House.curves(results)["Room air"].limits[0]
    assert limit == TemperatureLimit("Room more than 1 K below the heating set temperature, which changes", None, False, 0.0, 0.0)
    labels = _axes_of(TemperaturePanel((House.curves(results)["Room air"],))).get_legend_handles_labels()[1]
    assert limit.label in labels


@pytest.mark.parametrize(
    "start, days, weeks",
    [("2021-03-26", 10, [3, 7]), ("2021-03-22", 14, [7, 7]), ("2024-02-26", 8, [7, 1]), ("2021-01-01", 365, [3] + 51 * [7] + [5])],
)
def test_the_weeks_begin_on_monday_and_those_at_the_edges_have_their_own_length(start: str, days: int, weeks: List[int]) -> None:
    """The change to daylight saving time, 29 February and the turn of the year do not change the length of a week."""
    panel = House.heat_balance(House.results(days, start))
    assert panel.days.tolist() == weeks
    assert panel.starts[0] == pd.Timestamp(start) and all(day.weekday() == 0 for day in panel.starts[1:])
    axes = _axes_of(panel)
    bars = axes.containers[0].patches  # type: ignore[attr-defined]
    assert [round(week_bar.get_width()) for week_bar in bars] == weeks
    assert {round(week_bar.get_height(), 9) for week_bar in bars} == {8.0}, "2 kWh in each of the four steps of a day, also in a short week"


def test_a_step_is_in_the_week_of_its_day() -> None:
    """The last step of a Sunday is in the week before, the first one of Monday in the next, in local time as well."""
    times = pd.DatetimeIndex(["2021-03-26 12:00", "2021-03-28 23:00", "2021-03-29 00:00", "2021-04-05 00:00"])
    assert HeatBalancePanel.week_of_step(times).tolist() == [0, 0, 1, 2]
    assert HeatBalancePanel.week_of_step(times.tz_localize("Europe/Berlin")).tolist() == [0, 0, 1, 2]


def test_gains_are_positive_and_losses_and_stored_heat_negative() -> None:
    """The flows of a week of 28 steps have the signs of the energy balance and add up to nothing."""
    panel = House.heat_balance(House.results())
    assert {name: by_week.tolist() for name, by_week in panel.flows_in_kwh.items()} == {
        "Heating": [24.0, 56.0],
        "Sun through the windows": [12.0, 28.0],
        "Ventilation and open windows": [-24.0, -56.0],
        "Heat stored in the building": [-12.0, -28.0],
    }
    assert panel.closes and panel.remainder_in_kwh.tolist() == [0.0, 0.0]
    assert panel.title == "Heat balance of the rooms by week, 120 kWh gained in the run\nGains and losses agree (remainder 0.0 kWh)"


def test_a_balance_that_does_not_close_shows_what_is_missing() -> None:
    """With 0.1 kWh too much heating in each of the 40 steps the title says so, and a bar of the remainder levels the two sides."""
    panel = House.heat_balance(House.results(), **{Building.HeatReceivedInWatt: 2.1})
    assert not panel.closes and "DO NOT AGREE (remainder 4.0 kWh)" in panel.title
    axes = _axes_of(panel)
    assert f"{HeatFlowNames.REMAINDER}: -4 kWh" in axes.get_legend_handles_labels()[1]
    heights = np.array([[week_bar.get_height() for week_bar in container.patches] for container in axes.containers])  # type: ignore[attr-defined]
    np.testing.assert_allclose(heights.sum(axis=0), 0.0, atol=1e-9)


def test_every_heat_flow_has_a_name_and_a_colour() -> None:
    """The names of the ports are those of the building, the rest is told by role and carrier, and an unknown port is an error."""
    assert set(HeatFlowNames.BY_PORT) <= {value for value in vars(Building).values() if isinstance(value, str)}
    assert set(HeatFlowNames.BY_PORT.values()) <= set(HeatFlowNames.COLORS)
    roles, carriers, nothing = lt.EnergyRole, lt.EnergyBalanceCarrier, np.zeros(1)
    assert HeatFlowNames.of_port(House.port("HeatToHeatedZoneInWattFromBuffer", roles.CONSUMPTION, carriers.ROOM_HEAT, nothing)) == HeatFlowNames.OTHER_DEVICES
    assert HeatFlowNames.of_port(House.port("HeatRemovedByAirConditionerInWatt", roles.PRODUCTION, carriers.COOLING, nothing)) == HeatFlowNames.COOLING
    with pytest.raises(ValueError, match="no name for the port Building.NewLoss"):
        HeatFlowNames.of_port(House.port("NewLoss", roles.LOSS, carriers.ROOM_HEAT, nothing))


@pytest.mark.parametrize(
    "columns, reason",
    [
        (
            [],
            "The run has no building that publishes its room temperature, no heat distribution system that publishes the temperature of its emitters, "
            "no hot-water tank that publishes its temperature, no building whose heat could be balanced.",
        ),
        (None, "The results have no steps."),
    ],
)
def test_the_chart_is_left_out_with_a_reason(tmp_path: Path, columns: Optional[List[str]], reason: str) -> None:
    """Results without a temperature and results without a step give no file but the reason."""
    results = House.results().iloc[:0] if columns is None else House.results()[columns]
    outcome = render_ecdf_heat_balance(House.context(results, output_dir=tmp_path))
    assert outcome.skipped_reason == reason and not list(tmp_path.iterdir())


def test_what_the_run_lacks_is_left_out_of_the_panels() -> None:
    """Emitters without flow have no curve, and a building without an energy balance has no weekly one."""
    results = House.results()
    results[House.FLOW] = 0.0
    panel, instead = TemperaturePanel.from_context(House.context(results))
    assert panel is not None and [curve.name for curve in panel.curves] == ["Room air", "Hot-water tank"]
    assert instead == ["a heat distribution system in which water never flows"]
    assert HeatBalancePanel.from_context(House.context(results)) == (None, ["no energy balance of 'Building'"])


@pytest.mark.parametrize("column", list(House.DAY))
def test_a_temperature_that_is_not_finite_is_an_error(column: str) -> None:
    """One missing value in any column the chart reads is refused."""
    results = House.results()
    results.iloc[5, results.columns.get_loc(column)] = np.nan
    with pytest.raises(ValueError, match="not finite in"):
        render_ecdf_heat_balance(House.context(results))


def test_a_faulty_balance_is_an_error() -> None:
    """A heat flow that is not finite and a balance of another length than the results are refused, as is a system without flow."""
    results = House.results()
    with pytest.raises(ValueError, match="not finite in Building.SolarGainThroughWindows"):
        HeatBalancePanel.from_context(House.context(results, House.balance(len(results), SolarGainThroughWindows=np.inf)))
    with pytest.raises(ValueError, match="has 39 steps, the results have 40"):
        HeatBalancePanel.from_context(House.context(results, House.balance(39)))
    with pytest.raises(ValueError, match="publishes no WaterMassFlowHDS"):
        TemperaturePanel.from_context(House.context(results.drop(columns=House.FLOW)))


class RealRun:
    """What a run of the heat-pump household from Friday 2021-03-26 to Tuesday 2021-04-06 gave the charts and wrote."""

    def __init__(self, directory: Path, context: OverviewChartContext) -> None:
        """Read the reports of the run."""
        self.context = context
        self.report: Dict[str, Any] = json.loads((directory / "balance_report.json").read_text(encoding="utf-8"))
        self.kpis = self.values_by_name(json.loads((directory / "all_kpis.json").read_text(encoding="utf-8")))

    @classmethod
    def values_by_name(cls, tree: Any) -> Dict[str, float]:
        """Return the values of all KPIs in the file by their names."""
        if not isinstance(tree, dict):
            return {}
        if "name" in tree and "value" in tree:
            return {tree["name"]: tree["value"]}
        return {name: value for branch in tree.values() for name, value in cls.values_by_name(branch).items()}


@pytest.fixture(name="real_run", scope="module")
def fixture_real_run(tmp_path_factory: pytest.TempPathFactory) -> RealRun:
    """Run the household once with the charts, the KPIs and the balance report."""
    contexts: List[OverviewChartContext] = []

    def keep(context: OverviewChartContext) -> OverviewPackResult:
        """Keep what the charts get instead of drawing them."""
        contexts.append(context)
        return OverviewPackResult(output_dir=context.output_dir, results=())

    options = ("PLOT_SYSTEM_OVERVIEW", "EXPORT_ENERGY_BALANCE", "COMPUTE_KPIS", "WRITE_KPIS_TO_JSON")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(runner, "generate_overview_charts", keep)
        directory = run_household(
            tmp_path_factory.mktemp("overview"), "household_heatpump_building_sizer", start="2021-03-26", end="2021-04-06", post_processing_options=options
        )
    return RealRun(directory, contexts[0])


def test_the_weeks_of_a_run_add_up_to_the_kpis_and_the_balance_report(real_run: RealRun) -> None:
    """Over the run each flow is the one of the balance report and the KPIs, and a whole week closes within the tolerance."""
    panel, _ = HeatBalancePanel.from_context(real_run.context)
    assert panel is not None and panel.closes and panel.days.tolist() == [3, 7, 1]
    in_run = {name: float(by_week.sum()) for name, by_week in panel.flows_in_kwh.items()}
    building = next(entry for entry in real_run.report["components"] if entry["component"] == "Building")
    in_report = {port["output"]: port["total_kwh"] for port in building["ports"]}
    assert in_run["Heating"] == pytest.approx(in_report[Building.HeatReceivedInWatt]) and in_run["Heating"] > 100.0
    assert in_run["Heating"] == pytest.approx(real_run.kpis["Thermal output energy of heat distribution system"])
    assert in_run["Ventilation and open windows"] == pytest.approx(-in_report[Building.VentilationLossInWatt] - in_report[Building.AiringLossInWatt])
    assert in_run[HeatFlowNames.THERMAL_MASS] == pytest.approx(-in_report[Building.ThermalMassStoredEnergyIncreaseInWattHour])
    kpi_names = Building.ANNUAL_ENERGY_KPIS
    assert in_run["Sun through the windows"] == pytest.approx(real_run.kpis[kpi_names[Building.SolarGainThroughWindows]])
    assert in_run["Sun on walls and roof"] == pytest.approx(real_run.kpis[kpi_names[Building.SolarGainThroughOpaqueElementsInWatt]])
    assert in_run["Residents"] + in_run["Appliances"] == pytest.approx(real_run.kpis[kpi_names[Building.InternalHeatGainsFromOccupancy]])
    assert in_run["Radiation to the sky"] == pytest.approx(-real_run.kpis[kpi_names[Building.SkyRadiationLossInWatt]])
    np.testing.assert_allclose(panel.remainder_in_kwh, 0.0, atol=1e-6)

    whole_week = slice("2021-03-29", "2021-04-04")
    sun = real_run.context.results.loc[whole_week, f"Building - {Building.SolarGainThroughWindows} [Heating - W]"]
    assert panel.flows_in_kwh["Sun through the windows"][1] == pytest.approx(sun.sum() * 0.25 / 1000.0)


def test_the_time_beyond_the_limits_is_that_of_the_kpis_and_the_balance_report(real_run: RealRun) -> None:
    """The degree-hours of the room are the building's KPIs, the hours of the emitters and the tank those of the report."""
    panel, instead = TemperaturePanel.from_context(real_run.context)
    assert panel is not None and not instead
    room, emitters, tank = panel.curves
    cold, overheated = room.limits
    assert cold.degree_hours_in_kelvin_hours == pytest.approx(real_run.kpis[Building.UNDERHEATING_DEGREE_HOURS_KPI])
    assert overheated.degree_hours_in_kelvin_hours == pytest.approx(real_run.kpis[Building.OVERHEATING_DEGREE_HOURS_KPI])
    loops, states = real_run.report["statistics"]["loops"], real_run.report["statistics"]["states"]
    assert [limit.hours for limit in emitters.limits] == [loop["hours_above_design_supply"] for loop in loops.values() if "hours_above_design_supply" in loop]
    assert tank.limits[0].hours == states["dhw-DHWStorage"]["WaterTemperatureAtEndOfStepInCelsius"]["hours_below_40_celsius"]


def test_the_degree_hours_of_the_room_are_counted_like_the_kpis() -> None:
    """Also for a room that is cold and overheated, which the household of the run is not, the numbers are the building's."""
    room = pd.Series([15.0, 18.5, 19.0, 26.0, 26.5, 30.0])
    set_temp = np.array([16.0, 20.0, 20.0, 20.0, 20.0, 20.0])
    cold = TemperatureLimit.of_a_cold_room(room.to_numpy(), set_temp, 0.25)
    overheated = TemperatureLimit.of_an_overheated_room(room.to_numpy(), 0.25)
    assert (cold.hours, cold.degree_hours_in_kelvin_hours) == (0.25, degree_hours_below(room, set_temp - 1.0, 900))
    assert (overheated.hours, overheated.degree_hours_in_kelvin_hours) == (0.5, degree_hours_above(room, 26.0, 900))
