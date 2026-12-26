"""Unit tests for Chart 02 (Heat Pump Operating Map & Bivalence Diagram)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from hisim.postprocessing.overview_charts.common import OverviewChartContext
from hisim.postprocessing.overview_charts.hp_operating_map import CHART_STEM, render_hp_operating_map

pytestmark = pytest.mark.base


def _make_hp_df(days: int = 30) -> pd.DataFrame:
    """Build a synthetic heat-pump simulation DataFrame with SH, DHW, defrost, and rod."""
    index = pd.date_range("2021-01-01", periods=days * 24, freq="60min")
    n = len(index)
    t_out = -6.0 + 18.0 * np.sin(np.linspace(0.0, np.pi, n)) ** 2
    sh_on = t_out < 12.0
    p_sh_w = np.where(sh_on, np.clip(6500.0 - 300.0 * t_out, 2000.0, 9000.0), 0.0)
    cop_sh = np.clip(3.2 + 0.12 * t_out, 1.8, 6.2)
    e_sh_w = np.where(sh_on, p_sh_w / cop_sh, 0.0)
    dhw_on = (index.hour == 6) | (index.hour == 18)
    p_dhw_w = np.where(dhw_on, 4500.0, 0.0)
    e_dhw_w = np.where(dhw_on, p_dhw_w / 2.6, 0.0)
    defrost_w = np.where((t_out > -4.0) & (t_out < 4.0) & sh_on, 400.0, 0.0)
    rod_w = np.where(t_out < -5.5, 2500.0, 0.0)
    return pd.DataFrame(
        {
            "meteo-Weather - TemperatureOutside [Temperature - °C]": t_out,
            "myhp-HeatPump - ThermalOutputPowerSH [Heating - W]": p_sh_w,
            "myhp-HeatPump - ThermalOutputPowerDHW [Heating - W]": p_dhw_w,
            "myhp-HeatPump - ElectricalInputPowerSH [Electricity - W]": e_sh_w,
            "myhp-HeatPump - ElectricalInputPowerDHW [Electricity - W]": e_dhw_w,
            "myhp-HeatPump - ElectricalInputPowerHeatingRod [Electricity - W]": rod_w,
            "myhp-HeatPump - TemperatureOutputSH [Temperature - °C]": np.where(sh_on, 34.0, 22.0),
            "myhp-HeatPump - TemperatureOutputDHW [Temperature - °C]": np.where(dhw_on, 58.0, 22.0),
            "myhp-HeatPump - DefrostHeatFromCircuitInWatt [Heating - W]": defrost_w,
            "hds-Emitter - HeatDeliveredInWatt [Heating - W]": p_sh_w * 0.9,
        },
        index=index,
    )


def test_hp_operating_map_renders_full_dataset(tmp_path: Path) -> None:
    """Heat pump operating map renders PNG and PDF cleanly with SH, DHW, defrost, and rod."""
    ctx = OverviewChartContext(results=_make_hp_df(days=20), output_dir=tmp_path, formats=("png", "pdf"))
    outcome = render_hp_operating_map(ctx)
    assert outcome.rendered
    assert (tmp_path / f"{CHART_STEM}.png").stat().st_size > 10_000
    assert (tmp_path / f"{CHART_STEM}.pdf").stat().st_size > 5_000


def test_hp_operating_map_skips_non_hp_system(tmp_path: Path) -> None:
    """Non-HP systems (e.g. gas boiler) skip cleanly without raising."""
    index = pd.date_range("2021-01-01", periods=48, freq="60min")
    df = pd.DataFrame(
        {
            "Weather - TemperatureOutside [Temperature - °C]": np.linspace(-2.0, 8.0, 48),
            "GasBoiler - ThermalOutputPower [Heating - W]": np.full(48, 5000.0),
        },
        index=index,
    )
    outcome = render_hp_operating_map(OverviewChartContext(results=df, output_dir=tmp_path))
    assert not outcome.rendered
    assert outcome.skipped_reason is not None
