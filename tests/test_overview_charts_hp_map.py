"""Tests of the heat pump's operating map (Chart 02)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pytest

from hisim.loadtypes import StatisticRole
from hisim.postprocessing.overview_charts.common import OverviewChartContext, rated_heat_pump_power_in_kw
from hisim.postprocessing.overview_charts.hp_operating_map import (
    CHART_ID,
    HeatPumpMode,
    HeatPumpOperation,
    draw_operating_map,
    one_marker_per_cell,
    render_hp_operating_map,
)
from hisim.postprocessing.overview_charts.runner import generate_overview_charts

pytestmark = pytest.mark.base

HP = "myhp-HeatPump - "


def _make_hp_df(days: int = 30) -> pd.DataFrame:
    """Return hourly results of a heat pump that heats the rooms below 12 °C and the hot water at 6 and 18 o'clock.

    As in the component, the heat contains the backup rod's 2 kW, which run below -5.5 °C, and the electricity of the
    compressor does not contain the rod's. A defrosting hour has 90 s of defrosting.
    """
    index = pd.date_range("2021-01-01", periods=days * 24, freq="60min")
    t_out = -6.0 + 18.0 * np.sin(np.linspace(0.0, np.pi, len(index))) ** 2
    dhw_on = np.isin(index.hour, (6, 18))
    sh_on = (t_out < 12.0) & ~dhw_on
    rod_w = np.where((t_out < -5.5) & sh_on, 2000.0, 0.0)
    compressor_heat_w = np.where(sh_on, 6500.0 - 300.0 * t_out, 0.0)
    defrost_w = np.where((t_out > -4.0) & (t_out < 4.0) & sh_on, 400.0, 0.0)
    return pd.DataFrame(
        {
            "meteo-Weather - TemperatureOutside [Temperature - °C]": t_out,
            f"{HP}ThermalOutputPowerSH [Heating - W]": compressor_heat_w + rod_w,
            f"{HP}ThermalOutputPowerDHW [Heating - W]": np.where(dhw_on, 5200.0, 0.0),
            f"{HP}ElectricalInputPowerSH [Electricity - W]": compressor_heat_w / 4.0,
            f"{HP}ElectricalInputPowerDHW [Electricity - W]": np.where(dhw_on, 2000.0, 0.0),
            f"{HP}ElectricalInputPowerHeatingRod [Electricity - W]": rod_w,
            f"{HP}ElectricalInputPowerBrinePump [Electricity - W]": 0.0,
            f"{HP}ThermalPowerAtMinimumLoadSpaceHeatingInWatt [Heating - W]": 2000.0,
            f"{HP}TemperatureOutputSH [Temperature - °C]": np.where(sh_on, 34.0, 22.0),
            f"{HP}TemperatureOutputDHW [Temperature - °C]": np.where(dhw_on, 58.0, 22.0),
            f"{HP}DefrostHeatFromCircuitInWatt [Heating - W]": defrost_w,
            f"{HP}DefrostTimeInSeconds [Time - s]": np.cumsum(defrost_w > 0.0) * 90.0,
            "hds-Emitter - HeatDeliveredInWatt [Heating - W]": compressor_heat_w * 0.9,
        },
        index=index,
    )


def _operation(results: pd.DataFrame) -> HeatPumpOperation:
    """Return the operation in results that have one."""
    operation, reason = HeatPumpOperation.from_results(results)
    assert operation is not None, reason
    return operation


def _legends(results: pd.DataFrame, tmp_path: Path, **metadata: Any) -> tuple[list[str], list[str]]:
    """Return the legend entries of the two panels."""
    figure = draw_operating_map(_operation(results), OverviewChartContext(results=results, output_dir=tmp_path, metadata=metadata))
    panels = [axis for axis in list(figure.axes) if axis.get_title()]
    panel_a, panel_b = (axis.get_legend_handles_labels()[1] for axis in panels)
    return panel_a, panel_b


def test_the_registered_chart_is_written_without_changing_matplotlibs_settings(tmp_path: Path) -> None:
    """The chart pack writes the operating map in both formats and leaves every global Matplotlib setting as it was."""
    before = dict(plt.rcParams)
    pack = generate_overview_charts(OverviewChartContext(results=_make_hp_df(days=20), output_dir=tmp_path, formats=("png", "pdf"), dpi=60))
    outcome = next(result for result in pack.results if result.chart_id == CHART_ID)
    assert outcome.paths == (tmp_path / "overview_02_hp_operating_map.png", tmp_path / "overview_02_hp_operating_map.pdf")
    assert all(path.stat().st_size > 5_000 for path in outcome.paths)
    assert dict(plt.rcParams) == before


def test_the_cop_counts_the_backup_rods_electricity() -> None:
    """The compressor alone reaches 4; with the rod's 2 kW in heat and electricity the COP is far lower."""
    results = _make_hp_df()
    operation = _operation(results)
    with_rod = operation.space_heating.outdoor_temp_in_celsius < -5.5
    assert with_rod.any() and not with_rod.all()
    np.testing.assert_allclose(operation.space_heating.cop[~with_rod], 4.0)
    heat_w = 6500.0 - 300.0 * operation.space_heating.outdoor_temp_in_celsius[with_rod]
    np.testing.assert_allclose(operation.space_heating.cop[with_rod], (heat_w + 2000.0) / (heat_w / 4.0 + 2000.0))
    np.testing.assert_allclose(operation.hot_water.cop, 2.6)
    assert operation.hot_water.cop.size == 60
    assert set(operation.hot_water.supply_temp_in_celsius) == {58.0}


def test_the_rod_is_divided_like_the_heat_where_both_are_heated_and_rounding_errors_are_no_operation() -> None:
    """Two heat pumps in one step share the rod; a rod of 1e-13 W does not run; negative space heating is defrosting."""
    results = _make_hp_df(days=1).iloc[:3].copy()
    results[f"{HP}ThermalOutputPowerSH [Heating - W]"] = [6000.0, 1e-10, -90.0]
    results[f"{HP}ElectricalInputPowerSH [Electricity - W]"] = [1000.0, 1e-10, 14.0]
    results[f"{HP}ThermalOutputPowerDHW [Heating - W]"] = [2000.0, 0.0, 2600.0]
    results[f"{HP}ElectricalInputPowerDHW [Electricity - W]"] = [500.0, 0.0, 1000.0]
    results[f"{HP}ElectricalInputPowerHeatingRod [Electricity - W]"] = [2000.0, 0.0, 1e-13]
    operation = _operation(results)
    np.testing.assert_allclose(operation.space_heating.cop, [6000.0 / 2500.0])
    np.testing.assert_allclose(operation.hot_water.cop, [2000.0 / 1000.0, 2.6])
    np.testing.assert_allclose(operation.heat_in_kw, [8.0, 0.0, 2.6], atol=1e-9)


def test_the_legends_state_what_the_run_did(tmp_path: Path) -> None:
    """Defrosting is stated in its own hours, not in hours of steps, and the machine's limits are the run's."""
    results = _make_hp_df()
    operation = _operation(results)
    defrosting_hours = int(operation.is_defrosting.sum())
    rod_hours = int((operation.rod_in_kw > 0.0).sum())
    panel_a, panel_b = _legends(results, tmp_path, rated_heating_power_in_kw=8.0)
    assert [text.split(":")[0] for text in panel_a[:4]] == ["Space heating", "Space heating", "Hot water", "Hot water"]
    assert "at 34 °C water" in panel_a[1] and "at 58 °C water" in panel_a[3]
    assert panel_a[4].startswith("Defrosts at -4.0 to 4.0 °C") and panel_a[4].endswith(f"{defrosting_hours * 90 / 3600:.1f} h in total")
    assert panel_b == [
        f"Backup rod helps (steps: {rod_hours}, {2 * rod_hours:.1f} kWh)",
        "Heat to the building, mean of a day",
        "Rated heat output at the design point (8.00 kW)",
        "Lowest output without cycling (2.00 kW)",
    ]


def test_what_the_run_does_not_tell_is_not_drawn(tmp_path: Path) -> None:
    """No rated output, no lowest output, no building heat, no rod and no defrosting leave no line and no made-up value."""
    results = _make_hp_df().drop(columns=[f"{HP}ThermalPowerAtMinimumLoadSpaceHeatingInWatt [Heating - W]", "hds-Emitter - HeatDeliveredInWatt [Heating - W]"])
    results[f"{HP}DefrostHeatFromCircuitInWatt [Heating - W]"] = 0.0
    results[f"{HP}ElectricalInputPowerHeatingRod [Electricity - W]"] = 0.0
    panel_a, panel_b = _legends(results.drop(columns=[f"{HP}ThermalOutputPowerDHW [Heating - W]"]), tmp_path)
    assert len(panel_a) == 2 and panel_a[0] == "Space heating"
    assert panel_b == []


def test_a_ground_source_machine_gets_no_carnot_curve_over_the_outdoor_temperature(tmp_path: Path) -> None:
    """Its source is the ground, so the outdoor temperature gives no Carnot limit."""
    results = _make_hp_df()
    results[f"{HP}ElectricalInputPowerBrinePump [Electricity - W]"] = 100.0
    assert not [text for text in _legends(results, tmp_path)[0] if "Carnot" in text]


def test_the_carnot_cop_and_its_median_share() -> None:
    """35 °C water at 0 °C outdoors allows a COP of 8.8; a step without a lift has no limit."""
    mode = HeatPumpMode(np.array([0.0, 0.0, 40.0]), np.array([4.402, 4.402, 9.0]), np.array([35.0, 35.0, 35.0]))
    np.testing.assert_allclose(HeatPumpMode.carnot_cop(mode.outdoor_temp_in_celsius, mode.supply_temp_in_celsius), [308.15 / 35.0, 308.15 / 35.0, np.nan])
    assert mode.median_carnot_share() == pytest.approx(0.5, abs=1e-4)
    assert HeatPumpMode(np.array([40.0]), np.array([4.0]), np.array([35.0])).median_carnot_share() is None


def test_points_in_one_cell_become_one_marker_with_their_mean_colour() -> None:
    """Two points closer than a cell are one marker, a third one stays."""
    x, y, color_value = one_marker_per_cell(np.array([1.01, 0.99, 5.0]), np.array([3.001, 2.999, 2.0]), np.array([30.0, 40.0, 50.0]), cell_size=(0.1, 0.02))
    np.testing.assert_allclose(x, [1.0, 5.0])
    np.testing.assert_allclose(y, [3.0, 2.0])
    np.testing.assert_allclose(color_value, [35.0, 50.0])


def test_the_chart_is_left_out_with_the_reason(tmp_path: Path) -> None:
    """No heat pump, an output that is missing and a machine that never heats are three different reasons."""
    results = _make_hp_df(days=2)

    def reason(frame: pd.DataFrame) -> str | None:
        outcome = render_hp_operating_map(OverviewChartContext(results=frame, output_dir=tmp_path))
        assert outcome.paths == ()
        return outcome.skipped_reason

    assert reason(results.filter(regex="Weather|Emitter")) == "The run has no heat pump that heats water (no ThermalOutputPowerSH or ThermalOutputPowerDHW)."
    assert reason(results.filter(regex="HeatPump")) == "The results lack TemperatureOutside."
    assert reason(results.drop(columns=[f"{HP}ElectricalInputPowerDHW [Electricity - W]"])) == "The results lack ElectricalInputPowerDHW."
    idle = results.copy()
    idle[[column for column in idle.columns if "ThermalOutputPower" in column]] = 0.0
    assert reason(idle) == "The heat pump never heats in this run."


def test_a_value_that_is_not_finite_is_an_error() -> None:
    """The simulation refuses such values, so one in the results is a fault and not a gap to draw around."""
    results = _make_hp_df(days=2)
    results.iloc[3, 0] = np.nan
    with pytest.raises(ValueError, match="not finite in TemperatureOutside"):
        HeatPumpOperation.from_results(results)


def test_the_rated_output_comes_from_the_heat_pumps_of_the_run() -> None:
    """The ratings of the heat pumps are summed; a boiler's is none of them, and without a heat pump there is none."""

    def component(field_name: str, rated_in_watt: float) -> Any:
        rated = SimpleNamespace(role=StatisticRole.THERMAL_OUTPUT_POWER, rated_in_watt=rated_in_watt)
        return SimpleNamespace(outputs=(SimpleNamespace(field_name=field_name, statistic=None), SimpleNamespace(field_name="Total", statistic=rated)))

    pump, boiler = component("ThermalOutputPowerSH", 8000.0), component("ThermalOutputPowerSh", 15000.0)
    assert rated_heat_pump_power_in_kw([pump, boiler]) == pytest.approx(8.0)
    assert rated_heat_pump_power_in_kw([pump, pump]) == pytest.approx(16.0)
    assert rated_heat_pump_power_in_kw([boiler]) is None
