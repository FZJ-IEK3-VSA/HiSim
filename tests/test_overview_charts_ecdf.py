"""Unit tests for Chart 12 (Temperature Exceedance ECDF & Weekly Building Heat Balance)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from hisim.postprocessing.overview_charts.common import OverviewChartContext
from hisim.postprocessing.overview_charts.ecdf_heat_balance import CHART_STEM, render_ecdf_heat_balance

pytestmark = pytest.mark.base


def test_ecdf_heat_balance_renders_both_panels(tmp_path: Path) -> None:
    """ECDF exceedance curves and weekly thermal gain stackplot render cleanly to PNG and PDF."""
    index = pd.date_range("2021-01-01", periods=120 * 24, freq="60min")
    n = len(index)
    doy = index.day_of_year.to_numpy(dtype=float)
    df = pd.DataFrame(
        {
            "Building - TemperatureIndoorAir [Temperature - °C]": 21.0 + 2.5 * np.sin(doy * np.pi / 120.0),
            "HeatDistributionSystem - WaterTemperatureInlet [Temperature - °C]": 33.0 + 4.0 * np.cos(doy * np.pi / 120.0),
            "HeatDistributionSystem - WaterMassFlowHDS [WarmWater - kg/s]": np.where(np.arange(n) % 2 == 0, 0.2, 0.0),
            "dhw-DHWStorage - WaterTemperatureAtEndOfStepInCelsius [Temperature - °C]": 55.0 + 5.0 * np.sin(np.arange(n) * 0.1),
            "HeatDistributionSystem - HeatDeliveredInWatt [Heating - W]": np.clip(4000.0 * np.cos(doy * np.pi / 180.0), 0.0, 5000.0),
            "Building - SolarGainThroughWindows [Heating - W]": np.maximum(0.0, 800.0 * np.sin(index.hour.to_numpy() * np.pi / 24.0)),
            "Household - HeatingByDevices [Heating - W]": np.full(n, 320.0),
            "Household - BodyHeatToBuildingInWatt [Heating - W]": np.full(n, 180.0),
        },
        index=index,
    )
    outcome = render_ecdf_heat_balance(OverviewChartContext(results=df, output_dir=tmp_path, formats=("png", "pdf")))
    assert outcome.rendered
    assert (tmp_path / f"{CHART_STEM}.png").stat().st_size > 10_000
    assert (tmp_path / f"{CHART_STEM}.pdf").stat().st_size > 5_000


def test_ecdf_heat_balance_renders_ecdf_only_on_short_run(tmp_path: Path) -> None:
    """Short 5-day run renders the ECDF panel cleanly while skipping the weekly panel."""
    index = pd.date_range("2021-01-01", periods=5 * 24, freq="60min")
    df = pd.DataFrame({"Building - TemperatureIndoorAir [Temperature - °C]": np.linspace(19.0, 23.0, len(index))}, index=index)
    outcome = render_ecdf_heat_balance(OverviewChartContext(results=df, output_dir=tmp_path))
    assert outcome.rendered
