"""Unit tests for Chart 08 (HP Cycling, Hydronic Iso-dT Map & Battery DOD Violins)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from hisim.postprocessing.overview_charts.common import OverviewChartContext
from hisim.postprocessing.overview_charts.cycling_hydronics import CHART_STEM, render_cycling_hydronics

pytestmark = pytest.mark.base


def test_cycling_hydronics_renders_all_three_panels(tmp_path: Path) -> None:
    """All three engineering diagnostic panels render cleanly to PNG and PDF."""
    index = pd.date_range("2021-01-01", periods=65 * 96, freq="15min")
    n = len(index)
    rng = np.random.default_rng(7)
    sh_on = (np.arange(n) % 12) < 5
    dhw_on = (np.arange(n) % 48) < 2
    t_ret = 25.0 + 3.0 * rng.random(n)
    t_sup = t_ret + 6.5 + 2.0 * rng.random(n)
    soc = np.clip(0.3 + 0.45 * np.sin(np.arange(n) * 2.0 * np.pi / 96.0) + 0.1 * rng.random(n), 0.05, 0.99)
    df = pd.DataFrame(
        {
            "heating-HeatPump - ThermalOutputPowerSH [Heating - W]": np.where(sh_on, 5000.0, 0.0),
            "heating-HeatPump - ThermalOutputPowerDHW [Heating - W]": np.where(dhw_on, 4200.0, 0.0),
            "HeatDistributionSystem - EffectiveSupplyTemperatureInCelsius [Temperature - °C]": t_sup,
            "HeatDistributionSystem - WaterTemperatureOutput [Temperature - °C]": t_ret,
            "HeatDistributionSystem - WaterMassFlowHDS [WarmWater - kg/s]": np.where(sh_on, 0.25, 0.0),
            "battery-Battery - StateOfCharge [Any - -]": soc,
            "battery-Battery - ChargingPower [Electricity - W]": np.zeros(n),
        },
        index=index,
    )
    outcome = render_cycling_hydronics(OverviewChartContext(results=df, output_dir=tmp_path, formats=("png", "pdf")))
    assert outcome.rendered
    assert (tmp_path / f"{CHART_STEM}.png").stat().st_size > 10_000
    assert (tmp_path / f"{CHART_STEM}.pdf").stat().st_size > 5_000


def test_cycling_hydronics_handles_constant_battery_without_hp(tmp_path: Path) -> None:
    """Battery-only run with constant SOC renders safely without violinplot LinAlgError."""
    index = pd.date_range("2021-01-01", periods=35 * 24, freq="60min")
    df = pd.DataFrame({"battery-Battery - StateOfCharge [Any - -]": 0.5, "battery-Battery - ChargingPower [Electricity - W]": 0.0}, index=index)
    outcome = render_cycling_hydronics(OverviewChartContext(results=df, output_dir=tmp_path))
    assert outcome.rendered
