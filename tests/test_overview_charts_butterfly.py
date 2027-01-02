"""Tests of the monthly electricity balance and the heat pump's performance factor (Chart 06)."""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pytest
from matplotlib.axes import Axes
from matplotlib.container import BarContainer

from hisim.postprocessing.overview_charts.butterfly_spf import (
    CHART_ID,
    HeatPumpUse,
    MonthlyElectricity,
    MonthlyHeat,
    MonthlySums,
    draw_butterfly_spf,
    render_butterfly_spf,
)
from hisim.postprocessing.overview_charts.common import OverviewChartContext, months_of_run
from hisim.postprocessing.overview_charts.runner import generate_overview_charts

pytestmark = pytest.mark.base


class House:
    """Results with the same day over and over: a heat pump, PV, a battery and a car, in steps of an hour.

    Heat pump: 6 kW for the rooms from 0 to 12 o'clock with 1.5 kW for the compressor, but at 3 o'clock defrosting takes
    1 kW back; cooling with 2 kW at 15; 3 kW for the hot water at 18 with 0.8 kW for the compressor and 1 kW for the
    backup rod. The source pump runs with 0.1 kW all day.
    """

    METER = "grid-ElectricityMeter - "
    HEAT_PUMP = "heating-HeatPump - "

    @classmethod
    def results(cls, start: str = "2021-01-01", days: int = 59) -> pd.DataFrame:
        """Return the result columns."""
        index = pd.date_range(start, periods=days * 24, freq="60min")
        hour = index.hour.to_numpy()
        household = np.full(len(index), 500.0)
        car = np.where(hour == 20, 2400.0, 0.0)
        compressor_rooms = np.where(hour < 12, 1500.0, 0.0)
        compressor_hot_water = np.where(hour == 18, 800.0, 0.0)
        rod = np.where(hour == 18, 1000.0, 0.0)
        cooling = np.where(hour == 15, 500.0, 0.0)
        heat_pump = compressor_rooms + compressor_hot_water + rod + cooling + 100.0
        pv = np.where((hour >= 12) & (hour < 16), 5000.0, 0.0)
        standby = np.where((hour < 12), 10.0, 0.0)
        charging = np.where(hour == 12, 3000.0, standby)
        discharging = np.where(hour == 21, 600.0, 0.0)
        consumption, production = household + car + heat_pump + charging, pv + discharging
        return pd.DataFrame(
            {
                "Household - ElectricalPowerConsumption [Electricity - W]": household,
                "pv-PVSystem - ElectricityOutput [Electricity - W]": pv,
                "home-Battery - ChargingPower [Electricity - W]": charging,
                "home-Battery - DischargingPower [Electricity - W]": -discharging,
                "home-Battery - StandbyPowerInWatt [Electricity - W]": standby,
                "home-Battery - StoredEnergyIncreaseInWattHour [Electricity - Wh]": np.select([hour == 12, hour == 21], [2800.0, -700.0], 0.0),
                f"{cls.METER}ElectricityConsumptionInWatt [Electricity - W]": consumption,
                f"{cls.METER}ElectricityProductionInWatt [Electricity - W]": production,
                f"{cls.METER}ElectricityFromGridInWatt [Electricity - W]": np.maximum(consumption - production, 0.0),
                f"{cls.METER}ElectricityToGridInWatt [Electricity - W]": np.maximum(production - consumption, 0.0),
                f"{cls.HEAT_PUMP}ThermalOutputPowerSH [Heating - W]": np.select([hour == 3, hour < 12, hour == 15], [-1000.0, 6000.0, -2000.0], 0.0),
                f"{cls.HEAT_PUMP}ThermalOutputPowerDHW [Heating - W]": np.where(hour == 18, 3000.0, 0.0),
                f"{cls.HEAT_PUMP}ThermalPowerDrawnForCooling [Cooling - W]": np.where(hour == 15, 2000.0, 0.0),
                f"{cls.HEAT_PUMP}ElectricalInputPowerSH [Electricity - W]": compressor_rooms,
                f"{cls.HEAT_PUMP}ElectricalInputPowerDHW [Electricity - W]": compressor_hot_water,
                f"{cls.HEAT_PUMP}ElectricalInputPowerHeatingRod [Electricity - W]": rod,
                f"{cls.HEAT_PUMP}ElectricalInputPowerTotalHeatpump [Electricity - W]": heat_pump,
            },
            index=index,
        )

    @staticmethod
    def draw(results: pd.DataFrame) -> List[Axes]:
        """Draw the chart without writing it and return its axes."""
        heat_pump, reason = HeatPumpUse.from_results(results)
        assert reason == ""
        electricity, heat = MonthlyElectricity.from_results(results, 1.0, heat_pump), MonthlyHeat.from_results(results, 1.0, heat_pump)
        return list(draw_butterfly_spf(months_of_run(pd.DatetimeIndex(results.index))[1], electricity, heat).axes)


def _bars(ax: Axes) -> Dict[str, List[float]]:
    """Return the heights of the bars by their name in the legend."""
    return {str(bars.get_label()): [float(patch.get_height()) for patch in bars.patches] for bars in ax.containers if isinstance(bars, BarContainer)}


def test_the_registered_chart_is_written_without_changing_matplotlibs_settings(tmp_path: Path) -> None:
    """The chart pack writes the chart in both formats and leaves every global Matplotlib setting as it was."""
    before = dict(plt.rcParams)
    pack = generate_overview_charts(OverviewChartContext(results=House.results(), output_dir=tmp_path, formats=("png", "pdf"), dpi=60))
    outcome = next(result for result in pack.results if result.chart_id == CHART_ID)
    assert outcome.paths == (tmp_path / "overview_06_monthly_butterfly_spf.png", tmp_path / "overview_06_monthly_butterfly_spf.pdf")
    assert all(path.stat().st_size > 5_000 for path in outcome.paths)
    assert dict(plt.rcParams) == before


def test_the_electricity_balance_closes_and_names_every_use() -> None:
    """Sources and uses of a month are equally high, and each bar is the energy of 31 or 28 equal days."""
    panel = House.draw(House.results())[0]
    days = np.array([31.0, 28.0])
    expected_per_day = {
        "PV and other generation": 20.0,
        "Battery, discharging": 0.6,
        # 0 to 12 o'clock, 18, 20, and the 0.6 kW of household and source pump in 16, 17, 19, 22 and 23; at 21 the battery covers them.
        "Import from the grid": 12 * 2.11 + 2.4 + 3.0 + 5 * 0.6,
        "Household": -12.0,
        "Heat pump, rooms": -18.0,
        "Heat pump, hot water": -1.8,
        "Heat pump, cooling and source pump": -2.9,
        "Other devices": -2.52,
        "Battery, charging": -3.0,
        "Export to the grid": -(1.4 + 2 * 4.4 + 3.9),
    }
    bars = _bars(panel)
    assert list(bars) == list(expected_per_day)
    for name, per_day in expected_per_day.items():
        np.testing.assert_allclose(bars[name], per_day * days, err_msg=name)
    np.testing.assert_allclose(np.sum(list(bars.values()), axis=0), 0.0, atol=1e-9)
    # The devices use 37.22 kWh a day and the battery loses 0.3 kWh; 33.72 kWh are bought.
    assert [text.get_text() for text in panel.texts] == ["10 %", "10 %"]
    assert "10.1 % over the run" in panel.get_title()


def test_the_performance_factor_has_the_rod_and_not_the_cooling() -> None:
    """The heat of a day, net of the defrosting, is divided by the electricity of the compressor and the rod."""
    _, heat, factors_axis = House.draw(House.results())
    assert _bars(heat) == {"Rooms": pytest.approx([65.0 * 31, 65.0 * 28]), "Hot water": pytest.approx([3.0 * 31, 3.0 * 28])}
    lines = {str(line.get_label()): np.asarray(line.get_ydata(), dtype=float) for line in factors_axis.get_lines()}
    assert list(lines) == ["Performance factor, rooms", "Performance factor, hot water", "Performance factor, both"]
    for factors, expected in zip(lines.values(), (65.0 / 18.0, 3.0 / 1.8, 68.0 / 19.8), strict=True):
        np.testing.assert_allclose(factors, expected)
    assert factors_axis.get_ylim()[0] == 0.0


def test_the_performance_factor_weights_the_hours_by_energy() -> None:
    """An hour with 9 kW from 3 kW and one with 1 kW from 0.2 kW give 10 / 3.2, not the mean of 3 and 5; an idle month has none."""
    results = House.results()
    january_1 = (results.index < "2021-01-01 02:00").astype(float)
    second_hour = results.index == "2021-01-01 01:00"
    results[f"{House.HEAT_PUMP}ThermalOutputPowerSH [Heating - W]"] = np.where(second_hour, 1000.0, 9000.0) * january_1
    results[f"{House.HEAT_PUMP}ElectricalInputPowerSH [Electricity - W]"] = np.where(second_hour, 200.0, 3000.0) * january_1
    results[f"{House.HEAT_PUMP}ThermalPowerDrawnForCooling [Cooling - W]"] = 0.0
    heat = MonthlyHeat.from_results(results, 1.0, HeatPumpUse.from_results(results)[0])
    assert heat is not None
    np.testing.assert_allclose(heat.performance_factors["Rooms"], [10.0 / 3.2, np.nan])


def test_a_month_of_mere_defrosts_has_no_performance_factor() -> None:
    """A heat pump that gives the rooms no heat but defrosts with heat from their circuit gets a gap in the line, not a point below 0."""
    results = House.results()
    february = results.index >= "2021-02-01"
    results.loc[february, f"{House.HEAT_PUMP}ThermalOutputPowerSH [Heating - W]"] = -500.0
    results.loc[february, f"{House.HEAT_PUMP}ThermalPowerDrawnForCooling [Cooling - W]"] = 0.0
    heat = MonthlyHeat.from_results(results, 1.0, HeatPumpUse.from_results(results)[0])
    assert heat is not None
    np.testing.assert_allclose(heat.performance_factors["Rooms"], [65.0 / 18.0, np.nan])


def test_only_what_the_house_has_is_drawn() -> None:
    """A boiler has no performance factor, a missing meter is no import of 0, and no bar is drawn for what is not there."""
    results = House.results()
    boiler = pd.DataFrame(
        {
            "heating-GasBoiler - ThermalOutputPowerSh [Heating - W]": 6000.0,
            "heating-GasBoiler - ThermalOutputPowerDhw [Heating - W]": 1000.0,
            "chp-FuelCell - ThermalOutputPower [Heating - W]": 500.0,
            "Household - ElectricalPowerConsumption [Electricity - W]": 400.0,
        },
        index=results.index,
    )
    (heat,) = House.draw(boiler)
    assert heat.get_title() == "Heat of the heat generator"
    assert _bars(heat) == {"Rooms": pytest.approx([4464.0, 4032.0]), "Hot water": pytest.approx([744.0, 672.0]), "Not divided": pytest.approx([372.0, 336.0])}

    for name, power in (("Consumption", 400.0), ("Production", 0.0), ("FromGrid", 400.0), ("ToGrid", 0.0)):
        boiler[f"{House.METER}Electricity{name}InWatt [Electricity - W]"] = power
    electricity, heat = House.draw(boiler)
    assert list(_bars(electricity)) == ["Import from the grid", "Household"]
    assert [text.get_text() for text in electricity.texts] == ["0 %", "0 %"]
    (electricity,) = House.draw(boiler.filter(regex="Meter"))
    assert list(_bars(electricity)) == ["Import from the grid", "Other devices"]


def test_the_months_of_several_years_have_the_year() -> None:
    """The names have the year only if the run touches more than one, and each step belongs to its month."""
    month_of_step, names = months_of_run(pd.date_range("2021-11-30", periods=60, freq="1D"))
    assert names == ["Nov 2021", "Dec 2021", "Jan 2022"]
    assert np.bincount(month_of_step).tolist() == [1, 31, 28]
    assert months_of_run(pd.date_range("2021-03-31", periods=2, freq="1D"))[1] == ["Mar", "Apr"]
    assert [label.get_text() for label in House.draw(House.results("2021-12-01"))[0].get_xticklabels()] == ["Dec 2021", "Jan 2022"]


def test_the_sums_of_the_months() -> None:
    """2 kW give 1488 kWh in January; no ratio is made with a rounding error."""
    power = pd.Series(2.0, index=pd.date_range("2021-01-01", periods=59 * 96, freq="15min"))
    np.testing.assert_allclose(MonthlySums.in_kwh(power, 0.25), [1488.0, 1344.0])
    np.testing.assert_allclose(MonthlySums.ratio(np.array([3.0, 1.0]), np.array([1.5, 0.0005])), [2.0, np.nan])


def test_the_chart_is_left_out_with_the_reason(tmp_path: Path) -> None:
    """A short run, a house without meter and heat generator, and a heat pump that lacks a column each have their reason."""
    results = House.results()

    def reason(frame: pd.DataFrame) -> str | None:
        outcome = render_butterfly_spf(OverviewChartContext(results=frame, output_dir=tmp_path))
        assert outcome.paths == ()
        return outcome.skipped_reason

    assert reason(results.iloc[: 27 * 24]) == "Requires at least 28 days (got 27.0)."
    assert reason(results.iloc[:0]) == "Requires at least 28 days (got 0.0)."
    assert reason(results.filter(regex="Household|PVSystem")) == "The run has neither an electricity meter nor a heat generator."
    assert reason(results.drop(columns=results.filter(regex="HeatingRod|DrawnForCooling").columns)) == (
        "The results lack ElectricalInputPowerHeatingRod, ThermalPowerDrawnForCooling."
    )


@pytest.mark.parametrize("column", ["ElectricityFromGridInWatt", "ElectricalInputPowerSH", "ElectricalPowerConsumption"])
def test_a_gap_in_the_results_is_an_error(tmp_path: Path, column: str) -> None:
    """A value that is not finite is a fault of the results and no energy of 0."""
    results = House.results()
    results.loc[results.index[5], results.filter(regex=f"- {column} ").columns] = np.nan
    with pytest.raises(ValueError, match="not finite in"):
        render_butterfly_spf(OverviewChartContext(results=results, output_dir=tmp_path))


def test_devices_the_meter_does_not_count_are_an_error(tmp_path: Path) -> None:
    """A household that uses more than the whole house cannot be drawn as a balance."""
    results = House.results()
    results["Household - ElectricalPowerConsumption [Electricity - W]"] *= 3.0
    with pytest.raises(ValueError, match="more than the electricity meter counts"):
        render_butterfly_spf(OverviewChartContext(results=results, output_dir=tmp_path))
