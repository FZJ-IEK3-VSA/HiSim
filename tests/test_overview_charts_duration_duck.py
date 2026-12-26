"""Unit tests for Chart 03 (Sorted Load-Duration Curves & 4-Season Duck Curves)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from hisim.postprocessing.overview_charts.common import OverviewChartContext
from hisim.postprocessing.overview_charts.duration_duck import CHART_STEM, render_duration_duck

pytestmark = pytest.mark.base


def _make_annual_df() -> pd.DataFrame:
    """Build a synthetic 365-day hourly dataset with thermal, PV, and grid flows."""
    index = pd.date_range("2021-01-01", periods=365 * 24, freq="60min")
    hour = index.hour.to_numpy(dtype=float)
    doy = index.dayofyear.to_numpy(dtype=float)
    solar = np.maximum(0.0, np.sin((hour - 6.0) * np.pi / 12.0)) * (0.25 + 0.75 * np.sin((doy - 80.0) * np.pi / 365.0) ** 2)
    pv_w = 10000.0 * solar
    heat_w = np.where((doy < 120) | (doy > 280), 4500.0 * (0.5 + 0.5 * np.cos(hour * np.pi / 12.0) ** 2), 300.0)
    hp_el_w = heat_w / 3.5
    hh_w = 450.0 + 350.0 * np.sin((hour - 14.0) * np.pi / 12.0) ** 2
    net_w = hh_w + hp_el_w - pv_w
    return pd.DataFrame(
        {
            "heating-HeatPump - ThermalOutputPowerSH [Heating - W]": heat_w,
            "heating-HeatPump - ElectricalInputPowerTotalHeatpump [Electricity - W]": hp_el_w,
            "HeatDistributionSystem - HeatDeliveredInWatt [Heating - W]": heat_w * 0.92,
            "pv-PVSystem - ElectricityOutput [Electricity - W]": pv_w,
            "Household - ElectricalPowerConsumption [Electricity - W]": hh_w,
            "grid-ElectricityMeter - ElectricityFromGridInWatt [Electricity - W]": np.maximum(net_w, 0.0),
            "grid-ElectricityMeter - ElectricityToGridInWatt [Electricity - W]": np.maximum(-net_w, 0.0),
        },
        index=index,
    )


def test_duration_duck_renders_full_year(tmp_path: Path) -> None:
    """Full-year run renders load-duration curves and all 4 seasonal duck curves."""
    ctx = OverviewChartContext(results=_make_annual_df(), output_dir=tmp_path, formats=("png", "pdf"))
    outcome = render_duration_duck(ctx)
    assert outcome.rendered
    assert (tmp_path / f"{CHART_STEM}.png").stat().st_size > 10_000
    assert (tmp_path / f"{CHART_STEM}.pdf").stat().st_size > 5_000


def test_duration_duck_handles_single_season_gas_boiler_without_pv(tmp_path: Path) -> None:
    """Gas-boiler winter-only run without PV renders cleanly without crashing on empty seasons."""
    index = pd.date_range("2021-01-01", periods=10 * 24, freq="60min")
    df = pd.DataFrame(
        {
            "GasBoiler - ThermalOutputPower [Heating - W]": np.full(len(index), 6000.0),
            "Household - ElectricalPowerConsumption [Electricity - W]": np.full(len(index), 500.0),
            "grid-ElectricityMeter - ElectricityFromGridInWatt [Electricity - W]": np.full(len(index), 500.0),
        },
        index=index,
    )
    outcome = render_duration_duck(OverviewChartContext(results=df, output_dir=tmp_path))
    assert outcome.rendered
