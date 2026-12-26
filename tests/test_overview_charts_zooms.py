"""Unit tests for Chart 07 (Event-Triggered Worst-Case Diagnostic Zooms)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from hisim.postprocessing.overview_charts.common import OverviewChartContext
from hisim.postprocessing.overview_charts.worst_case_zooms import CHART_STEM, render_worst_case_zooms

pytestmark = pytest.mark.base


def test_worst_case_zooms_detects_all_three_events(tmp_path: Path) -> None:
    """All three worst-case events (comfort drop, cold snap, DHW dip) render cleanly."""
    index = pd.date_range("2021-01-01", periods=14 * 96, freq="15min")
    n = len(index)
    t_in = np.full(n, 21.0)
    t_in[500] = 15.3
    t_out = np.linspace(5.0, -9.0, n)
    t_dhw = np.full(n, 55.0)
    t_dhw[900] = 36.2
    df = pd.DataFrame(
        {
            "Building - TemperatureIndoorAir [Temperature - °C]": t_in,
            "Weather - TemperatureOutside [Temperature - °C]": t_out,
            "HeatingCurveController - HeatingSeason [Any - binary]": np.where(np.arange(n) < 550, 0.0, 1.0),
            "heating-HeatPump - ThermalOutputPowerSH [Heating - W]": np.full(n, 5500.0),
            "heating-HeatPump - ThermalOutputPowerDHW [Heating - W]": np.where(np.arange(n) % 24 == 0, 4000.0, 0.0),
            "heating-HeatPump - DefrostHeatFromCircuitInWatt [Heating - W]": np.where(np.arange(n) % 40 == 0, 500.0, 0.0),
            "HeatDistributionSystem - WaterTemperatureInlet [Temperature - °C]": np.full(n, 34.5),
            "dhw-DHWStorage - WaterTemperatureAtEndOfStepInCelsius [Temperature - °C]": t_dhw,
            "Household - WaterConsumption [WarmWater - L]": np.where(np.arange(n) == 899, 60.0, 0.0),
            "dhw-DHWStorage - ThermalEnergyUnmetDHWInWattHour [Heating - Wh]": np.where(np.arange(n) == 900, 120.0, 0.0),
        },
        index=index,
    )
    outcome = render_worst_case_zooms(OverviewChartContext(results=df, output_dir=tmp_path, formats=("png", "pdf")))
    assert outcome.rendered
    assert (tmp_path / f"{CHART_STEM}.png").stat().st_size > 10_000
    assert (tmp_path / f"{CHART_STEM}.pdf").stat().st_size > 5_000


def test_worst_case_zooms_works_on_short_2day_partial_run(tmp_path: Path) -> None:
    """Short 2-day run with only indoor temperature still renders single zoom panel cleanly."""
    index = pd.date_range("2021-01-01", periods=48, freq="60min")
    df = pd.DataFrame({"Building - TemperatureIndoorAir [Temperature - °C]": np.linspace(21.0, 17.0, 48)}, index=index)
    outcome = render_worst_case_zooms(OverviewChartContext(results=df, output_dir=tmp_path))
    assert outcome.rendered
