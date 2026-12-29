"""Tests of the duration curves and the typical days of the seasons (Chart 03)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, List

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pytest
from matplotlib.figure import Figure

from hisim.postprocessing.overview_charts.columns import (
    get_battery_charging_in_kw,
    get_battery_loss_in_kw,
    get_battery_powers_in_kw,
    get_house_load_in_kw,
    house_batteries,
)
from hisim.postprocessing.overview_charts.common import OverviewChartContext
from hisim.postprocessing.overview_charts.duration_duck import CHART_ID, LoadCurves, Seasons, draw_duration_duck, duration_curve, render_duration_duck
from hisim.postprocessing.overview_charts.runner import generate_overview_charts

pytestmark = pytest.mark.base

METER = "grid-ElectricityMeter - "


def _make_df(start: str = "2021-01-01", days: int = 365, freq: str = "15min") -> pd.DataFrame:
    """Return results of a house with heat pump, PV and battery.

    PV gives 6 kW from 10 to 14 o'clock. The house takes 1 kW all day and 2 kW in every tenth step of the run; the
    battery is charged with 2 kW while the sun shines.
    """
    index = pd.date_range(start, periods=int(days * pd.Timedelta("1D") / pd.Timedelta(freq)), freq=freq)
    sun = (index.hour >= 10) & (index.hour < 14)
    pv_w = np.where(sun, 6000.0, 0.0)
    charging_w = np.where(sun, 2000.0, 0.0)
    load_w = np.where(np.arange(len(index)) % 10 == 0, 2000.0, 1000.0)
    net_w = load_w + charging_w - pv_w
    return pd.DataFrame(
        {
            "heating-HeatPump - ThermalOutputPowerSH [Heating - W]": np.where(index.hour < 12, 5000.0, 0.0),
            "heating-HeatPump - ThermalOutputPowerDHW [Heating - W]": np.where(index.hour == 18, 7000.0, 0.0),
            "HeatDistributionSystem - HeatDeliveredInWatt [Heating - W]": 2000.0,
            "pv-PVSystem - ElectricityOutput [Electricity - W]": pv_w,
            "home-Battery - ChargingPower [Electricity - W]": charging_w,
            f"{METER}ElectricityConsumptionInWatt [Electricity - W]": load_w + charging_w,
            f"{METER}ElectricityFromGridInWatt [Electricity - W]": np.maximum(net_w, 0.0),
            f"{METER}ElectricityToGridInWatt [Electricity - W]": np.maximum(-net_w, 0.0),
        },
        index=index,
    )


def _draw(results: pd.DataFrame, tmp_path: Path, **metadata: Any) -> Figure:
    """Draw the chart without writing it."""
    context = OverviewChartContext(results=results, output_dir=tmp_path, metadata=metadata)
    return draw_duration_duck(LoadCurves.from_results(results, context.timestep_in_hours), context)


def _titles(figure: Figure) -> List[str]:
    """Return the titles of the panels that are shown."""
    return [axis.get_title() for axis in list(figure.axes) if axis.get_visible()]


def test_the_registered_chart_is_written_without_changing_matplotlibs_settings(tmp_path: Path) -> None:
    """The chart pack writes the chart in both formats and leaves every global Matplotlib setting as it was."""
    before = dict(plt.rcParams)
    pack = generate_overview_charts(OverviewChartContext(results=_make_df(days=100), output_dir=tmp_path, formats=("png", "pdf"), dpi=60))
    outcome = next(result for result in pack.results if result.chart_id == CHART_ID)
    assert outcome.paths == (tmp_path / "overview_03_duration_and_duck_curves.png", tmp_path / "overview_03_duration_and_duck_curves.pdf")
    assert all(path.stat().st_size > 5_000 for path in outcome.paths)
    assert dict(plt.rcParams) == before


@pytest.mark.parametrize("freq", ["15min", "60min", "120min"])
def test_the_curves_hold_the_powers_of_the_run(tmp_path: Path, freq: str) -> None:
    """Every power is in kW, the battery is no load, and the full year is on the axis for each step length."""
    results = _make_df(freq=freq)
    curves = LoadCurves.from_results(results, pd.Timedelta(freq) / pd.Timedelta("1h"))
    assert curves.house_load_in_kw is not None and set(curves.house_load_in_kw) == {1.0, 2.0}
    assert curves.net_import_in_kw is not None and set(curves.net_import_in_kw) == {1.0, 2.0, -3.0, -2.0}
    heat, electricity = list(_draw(results, tmp_path, rated_heating_power_in_kw=8.0).axes)[:2]
    assert heat.get_legend_handles_labels()[1] == ["Heat Pump output (peak 7.0 kW)", "Heat to the building (peak 2.0 kW)", "Rated output of the heat pump (8.00 kW)"]
    assert [label.split(" (")[0] for label in electricity.get_legend_handles_labels()[1]] == ["PV output", "Export to the grid", "House load", "Import from the grid"]
    assert heat.get_xlim() == electricity.get_xlim() == (0.0, 8760.0)


def test_a_duration_curve_keeps_the_peak_and_the_hours() -> None:
    """The highest step is the left end, and each value ends at the hours the power is reached for."""
    hours, in_kw = duration_curve(pd.Series([1.0, 4.0, 2.0]), 0.25)
    np.testing.assert_allclose(hours, [0.0, 0.25, 0.5, 0.75])
    np.testing.assert_allclose(in_kw, [4.0, 4.0, 2.0, 1.0])
    hours, in_kw = duration_curve(pd.Series(np.arange(10_000.0)), 0.25, max_points=100)
    assert len(hours) == 101 and hours[-1] == 2500.0
    assert (in_kw[0], in_kw[1], in_kw[-1]) == (9999.0, 9999.0, 0.0)


def test_the_typical_day_is_taken_by_time_of_day_from_the_days_of_the_season() -> None:
    """Eleven winter days with 0 to 10 kW at noon give 1, 5 and 9 kW there, and a March day is no winter day."""
    index = pd.date_range("2021-02-18", periods=12 * 24, freq="60min")
    noon_in_kw = np.where(index.hour == 12, (index.normalize() - index[0]).days, 0.0)
    profiles = Seasons.daily_profiles(pd.Series(noon_in_kw, index=index), 24)
    assert list(profiles) == ["Winter (Dec to Feb)", "Spring (Mar to May)"]
    winter = profiles["Winter (Dec to Feb)"]
    np.testing.assert_allclose([winter.p10_in_kw[12], winter.median_in_kw[12], winter.p90_in_kw[12]], [1.0, 5.0, 9.0])
    assert winter.p90_in_kw[11] == winter.p90_in_kw[13] == 0.0
    assert profiles["Spring (Mar to May)"].median_in_kw[12] == 11.0
    assert Seasons.daily_profiles(pd.Series(noon_in_kw, index=index).iloc[1:], 24) == {}


@pytest.mark.parametrize("freq, steps_per_day", [("15min", 96), ("1D", 1)])
def test_the_typical_day_covers_24_hours_for_every_step_length(tmp_path: Path, freq: str, steps_per_day: int) -> None:
    """The last value holds to the end of the day, also if a step is a whole day."""
    figure = _draw(_make_df(days=40, freq=freq), tmp_path)
    winter = next(axis for axis in list(figure.axes) if axis.get_title() == "Winter (Dec to Feb)")
    median = winter.get_lines()[0]
    hours = np.asarray(median.get_xdata(), dtype=float)
    assert len(hours) == steps_per_day + 1 and (hours[0], hours[-1]) == (0.0, 24.0)


def test_only_what_the_run_has_is_drawn(tmp_path: Path) -> None:
    """Seasons without a day, heat curves without heat and typical days of a run that begins at noon are left out."""
    seasons = ["Winter (Dec to Feb)", "Spring (Mar to May)", "Summer (Jun to Aug)", "Autumn (Sep to Nov)"]
    year = _make_df(freq="60min")
    assert _titles(_draw(year, tmp_path)) == ["Heat", "Electricity", *seasons]
    assert _titles(_draw(year.iloc[: 270 * 24], tmp_path)) == ["Heat", "Electricity", *seasons]
    assert _titles(_draw(year.iloc[: 200 * 24], tmp_path)) == ["Heat", "Electricity", *seasons[:3]]
    assert _titles(_draw(year.iloc[12:-12], tmp_path)) == ["Heat", "Electricity"]
    assert _titles(_draw(year.filter(regex="Meter").iloc[:240], tmp_path)) == ["Electricity", seasons[0]]
    assert _titles(_draw(year.filter(regex="Heat"), tmp_path)) == ["Heat"]


def test_a_gas_boilers_house_without_pv(tmp_path: Path) -> None:
    """The boiler's hot water is part of its output, and no curve is drawn for the PV system it does not have."""
    index = pd.date_range("2021-01-01", periods=240, freq="60min")
    results = pd.DataFrame(
        {
            "heating-GasBoiler - ThermalOutputPowerSh [Heating - W]": 6000.0,
            "heating-GasBoiler - ThermalOutputPowerDhw [Heating - W]": 1000.0,
            f"{METER}ElectricityConsumptionInWatt [Electricity - W]": 500.0,
            f"{METER}ElectricityFromGridInWatt [Electricity - W]": 500.0,
            f"{METER}ElectricityToGridInWatt [Electricity - W]": 0.0,
        },
        index=index,
    )
    heat, electricity = list(_draw(results, tmp_path).axes)[:2]
    assert heat.get_legend_handles_labels()[1] == ["Heat Generator output (peak 7.0 kW)"]
    assert electricity.get_legend_handles_labels()[1] == ["House load (peak 0.5 kW)", "Import from the grid (peak 0.5 kW)"]


def test_the_house_load_counts_the_car_and_not_the_battery() -> None:
    """The meter, whatever its name, counts 5 kW with 2 kW into the battery; without a meter there is no load."""
    frame = pd.DataFrame(
        {
            "grid-Main - ElectricityConsumptionInWatt [Electricity - W]": [5000.0],
            "grid-Main - ElectricityFromGridInWatt [Electricity - W]": [5000.0],
            "heating-IdealizedElectricHeater - ElectricityConsumptionInWatt [Electricity - W]": [1000.0],
            "home-Battery - ChargingPower [Electricity - W]": [2000.0],
            "car-CarBattery - AcBatteryChargingPower [Electricity - W]": [1500.0],
        }
    )
    load_in_kw = get_house_load_in_kw(frame)
    assert load_in_kw is not None and load_in_kw.iloc[0] == pytest.approx(3.0)
    assert get_house_load_in_kw(frame.filter(regex="Battery|Heater")) is None


def test_what_an_idle_battery_draws_is_a_load() -> None:
    """The battery charges with 2 kW in the first step and draws 10 W while it idles in the second."""
    frame = pd.DataFrame(
        {
            f"{METER}ElectricityConsumptionInWatt [Electricity - W]": [3000.0, 1010.0],
            f"{METER}ElectricityFromGridInWatt [Electricity - W]": [3000.0, 1010.0],
            "home-Battery - ChargingPower [Electricity - W]": [2000.0, 10.0],
            "home-Battery - StandbyPowerInWatt [Electricity - W]": [0.0, 10.0],
        }
    )
    load_in_kw, charging_in_kw = get_house_load_in_kw(frame), get_battery_charging_in_kw(frame)
    assert load_in_kw is not None and list(load_in_kw) == pytest.approx([1.0, 1.01])
    assert charging_in_kw is not None and list(charging_in_kw) == pytest.approx([2.0, 0.0])
    assert get_battery_charging_in_kw(frame.filter(regex="Meter")) is None


def test_the_loss_of_the_battery_is_what_it_neither_stores_nor_gives_back() -> None:
    """In half-hour steps: 2 kW stored as 0.9 kWh lose 0.2 kW, 1 kW from 0.6 kWh loses 0.2 kW; the car's battery, whose name holds the other's, does not count."""
    frame = pd.DataFrame(
        {
            "Battery - ChargingPower [Electricity - W]": [2000.0, 0.0, 10.0],
            "Battery - StandbyPowerInWatt [Electricity - W]": [0.0, 0.0, 10.0],
            "Battery - DischargingPower [Electricity - W]": [0.0, -1000.0, 0.0],
            "Battery - StoredEnergyIncreaseInWattHour [Electricity - Wh]": [900.0, -600.0, 0.0],
            "CarBattery - StoredEnergyIncreaseInWattHour [Electricity - Wh]": [500.0, 500.0, 500.0],
        }
    )
    loss_in_kw = get_battery_loss_in_kw(frame, 0.5)
    assert loss_in_kw is not None
    np.testing.assert_allclose(loss_in_kw, [0.2, 0.2, 0.0], atol=1e-12)
    assert get_battery_loss_in_kw(frame.filter(regex="CarBattery"), 0.5) is None
    with pytest.raises(ValueError, match="Battery publishes no DischargingPower or no StoredEnergyIncreaseInWattHour"):
        get_battery_loss_in_kw(frame.filter(regex="Power"), 0.5)


def test_the_powers_of_two_batteries_are_added_and_no_wrong_value_is_hidden() -> None:
    """A gives back 1 kW and then charges with 2 kW, B idles with 10 W: 0 and 2 kW in, 1 and 0 kW out. A standby above the power is refused."""
    frame = pd.DataFrame(
        {
            "A - ChargingPower [Electricity - W]": [0.0, 2000.0],
            "A - DischargingPower [Electricity - W]": [-1000.0, 0.0],
            "B - ChargingPower [Electricity - W]": [10.0, 10.0],
            "B - DischargingPower [Electricity - W]": [0.0, 0.0],
            "B - StandbyPowerInWatt [Electricity - W]": [10.0, 10.0],
            "A - StoredEnergyIncreaseInWattHour [Electricity - Wh]": [-600.0, 900.0],
        }
    )
    assert house_batteries(frame) == ("A", "B")
    powers_in_kw = get_battery_powers_in_kw(frame)
    assert powers_in_kw is not None
    np.testing.assert_allclose(powers_in_kw, [[0.0, 2.0], [1.0, 0.0]], atol=1e-12)
    assert get_battery_powers_in_kw(frame.filter(regex="Stored")) is None
    with pytest.raises(ValueError, match="The battery B publishes no"):
        get_battery_loss_in_kw(frame, 0.5)
    with pytest.raises(ValueError, match="in step 1 it is 3000.0 W of 2010.0 W"):
        get_battery_powers_in_kw(frame.assign(**{"B - StandbyPowerInWatt [Electricity - W]": [10.0, 3000.0]}))


def test_the_chart_is_left_out_with_the_reason_and_a_gap_is_an_error(tmp_path: Path) -> None:
    """Less than a day and no usable output are reasons; a value that is not finite is a fault of the results."""
    results = _make_df(days=2)

    def reason(frame: pd.DataFrame) -> str | None:
        outcome = render_duration_duck(OverviewChartContext(results=frame, output_dir=tmp_path))
        assert outcome.paths == ()
        return outcome.skipped_reason

    assert reason(results.iloc[:48]) == "Requires at least one day (got 0.50)."
    assert reason(results.filter(regex="PVSystem")) == "The run has neither a heat generator or heat distribution system nor an electricity meter."
    results.iloc[3, 3] = np.nan
    with pytest.raises(ValueError, match="not finite in pv_in_kw"):
        render_duration_duck(OverviewChartContext(results=results, output_dir=tmp_path))
