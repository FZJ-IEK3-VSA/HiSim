"""Unit tests for Chart 10 (EN 16798-1 Adaptive Thermal Comfort Scatter)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from hisim.postprocessing.overview_charts.common import OverviewChartContext
from hisim.postprocessing.overview_charts.en16798_comfort import (
    CHART_STEM,
    compute_running_mean_outdoor_temp_in_celsius,
    render_en16798_comfort,
)

pytestmark = pytest.mark.base


def test_en16798_running_mean_and_full_render(tmp_path: Path) -> None:
    """Running mean outdoor temperature calculation and full EN 16798-1 comfort chart render cleanly."""
    daily_idx = pd.date_range("2021-01-01", periods=5, freq="D")
    t_rm = compute_running_mean_outdoor_temp_in_celsius(pd.Series([10.0, 20.0, 20.0, 20.0, 20.0], index=daily_idx))
    assert t_rm.iloc[0] == pytest.approx(10.0)
    assert t_rm.iloc[1] == pytest.approx(10.0)
    assert t_rm.iloc[2] == pytest.approx(12.0)

    index = pd.date_range("2021-01-01", periods=365 * 24, freq="60min")
    doy = index.day_of_year.to_numpy(dtype=float)
    t_out = 10.0 - 11.0 * np.cos((doy - 15.0) * 2.0 * np.pi / 365.0)
    t_in = 21.5 + 3.5 * np.sin((doy - 100.0) * np.pi / 365.0) ** 2
    t_in[270 * 24] = 14.5
    hs = np.where((doy < 130) | (doy > 275), 1.0, 0.0)
    df = pd.DataFrame(
        {
            "Weather - TemperatureOutside [Temperature - °C]": t_out,
            "Building - TemperatureIndoorAir [Temperature - °C]": t_in,
            "HeatingCurveController - HeatingSeason [Any - binary]": hs,
        },
        index=index,
    )
    outcome = render_en16798_comfort(OverviewChartContext(results=df, output_dir=tmp_path, formats=("png", "pdf")))
    assert outcome.rendered
    assert (tmp_path / f"{CHART_STEM}.png").stat().st_size > 10_000
    assert (tmp_path / f"{CHART_STEM}.pdf").stat().st_size > 5_000


def test_en16798_comfort_skips_when_temperatures_absent(tmp_path: Path) -> None:
    """Runs without indoor or outdoor temperature skip cleanly."""
    index = pd.date_range("2021-01-01", periods=48, freq="60min")
    df = pd.DataFrame({"Weather - TemperatureOutside [Temperature - °C]": np.full(48, 5.0)}, index=index)
    outcome = render_en16798_comfort(OverviewChartContext(results=df, output_dir=tmp_path))
    assert not outcome.rendered
    assert outcome.skipped_reason is not None
