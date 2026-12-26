"""Unit tests for Chart 06 (Monthly Butterfly Electricity Balance & Energy-Weighted SPF)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from hisim.postprocessing.overview_charts.butterfly_spf import CHART_STEM, render_butterfly_spf
from hisim.postprocessing.overview_charts.common import OverviewChartContext

pytestmark = pytest.mark.base


def test_butterfly_spf_renders_full_year_hp_system(tmp_path: Path) -> None:
    """Full-year HP + PV system renders butterfly electricity balance and true SPF curves."""
    index = pd.date_range("2021-01-01", periods=365 * 24, freq="60min")
    doy = index.day_of_year.to_numpy(dtype=float)
    winter = np.clip(np.cos((doy - 15.0) * 2.0 * np.pi / 365.0), 0.0, 1.0)
    sh_q_w = 2500.0 * winter
    sh_e_w = sh_q_w / 3.8
    dhw_q_w = np.full(len(index), 350.0)
    dhw_e_w = dhw_q_w / 2.9
    hh_w = np.full(len(index), 450.0)
    pv_w = 2200.0 * (1.0 - 0.7 * winter)
    net_w = hh_w + sh_e_w + dhw_e_w - pv_w
    df = pd.DataFrame(
        {
            "grid-ElectricityMeter - ElectricityFromGridInWatt [Electricity - W]": np.maximum(net_w, 0.0),
            "grid-ElectricityMeter - ElectricityToGridInWatt [Electricity - W]": np.maximum(-net_w, 0.0),
            "Household - ElectricalPowerConsumption [Electricity - W]": hh_w,
            "heating-HeatPump - ThermalOutputPowerSH [Heating - W]": sh_q_w,
            "heating-HeatPump - ThermalOutputPowerDHW [Heating - W]": dhw_q_w,
            "heating-HeatPump - ElectricalInputPowerSH [Electricity - W]": sh_e_w,
            "heating-HeatPump - ElectricalInputPowerDHW [Electricity - W]": dhw_e_w,
            "heating-HeatPump - ElectricalInputPowerTotalHeatpump [Electricity - W]": sh_e_w + dhw_e_w,
        },
        index=index,
    )
    outcome = render_butterfly_spf(OverviewChartContext(results=df, output_dir=tmp_path, formats=("png", "pdf")))
    assert outcome.rendered
    assert (tmp_path / f"{CHART_STEM}.png").stat().st_size > 10_000
    assert (tmp_path / f"{CHART_STEM}.pdf").stat().st_size > 5_000


def test_butterfly_spf_renders_gas_boiler_without_spf_axis(tmp_path: Path) -> None:
    """Gas boiler system renders monthly thermal bars cleanly without requiring HP electrical columns."""
    index = pd.date_range("2021-01-01", periods=90 * 24, freq="60min")
    df = pd.DataFrame(
        {
            "GasBoiler - ThermalOutputPower [Heating - W]": np.full(len(index), 3000.0),
            "Household - ElectricalPowerConsumption [Electricity - W]": np.full(len(index), 400.0),
            "grid-ElectricityMeter - ElectricityFromGridInWatt [Electricity - W]": np.full(len(index), 400.0),
        },
        index=index,
    )
    outcome = render_butterfly_spf(OverviewChartContext(results=df, output_dir=tmp_path))
    assert outcome.rendered
