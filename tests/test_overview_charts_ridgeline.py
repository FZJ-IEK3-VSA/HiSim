"""Unit tests for Chart 04 (Monthly Ridgeline Distribution Plots)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from hisim.postprocessing.overview_charts.common import OverviewChartContext
from hisim.postprocessing.overview_charts.monthly_ridgeline import CHART_STEM, render_monthly_ridgeline

pytestmark = pytest.mark.base


def _make_temp_df(days: int = 365) -> pd.DataFrame:
    """Build synthetic indoor air and DHW cylinder temperatures across a year."""
    index = pd.date_range("2021-01-01", periods=days * 24, freq="60min")
    rng = np.random.default_rng(42)
    doy = index.dayofyear.to_numpy(dtype=float)
    t_in = 21.0 + 3.5 * np.sin((doy - 95.0) * np.pi / 365.0) ** 2 + rng.normal(0.0, 0.5, size=len(index))
    t_in[min(len(t_in) - 1, 265 * 24)] = 15.1
    t_dhw = np.where((index.hour >= 11) & (index.hour <= 15) & (doy > 90) & (doy < 280), 66.0, 56.0) + rng.normal(0.0, 1.5, size=len(index))
    return pd.DataFrame(
        {
            "Building - TemperatureIndoorAir [Temperature - °C]": t_in,
            "dhw-DHWStorage - WaterTemperatureAtEndOfStepInCelsius [Temperature - °C]": t_dhw,
        },
        index=index,
    )


def test_monthly_ridgeline_renders_both_panels_and_pdf(tmp_path: Path) -> None:
    """Both indoor air and DHW ridgelines render cleanly to PNG and PDF."""
    ctx = OverviewChartContext(results=_make_temp_df(days=120), output_dir=tmp_path, formats=("png", "pdf"))
    outcome = render_monthly_ridgeline(ctx)
    assert outcome.rendered
    assert (tmp_path / f"{CHART_STEM}.png").stat().st_size > 10_000
    assert (tmp_path / f"{CHART_STEM}.pdf").stat().st_size > 5_000


def test_monthly_ridgeline_handles_single_constant_series_and_short_window(tmp_path: Path) -> None:
    """Constant temperature series renders safely without KDE LinAlgError; short window skips."""
    index = pd.date_range("2021-01-01", periods=45 * 24, freq="60min")
    const_df = pd.DataFrame({"Building - TemperatureIndoorAir [Temperature - °C]": np.full(len(index), 21.0)}, index=index)
    res = render_monthly_ridgeline(OverviewChartContext(results=const_df, output_dir=tmp_path))
    assert res.rendered

    short_res = render_monthly_ridgeline(OverviewChartContext(results=const_df.iloc[: 5 * 24], output_dir=tmp_path / "short"))
    assert not short_res.rendered
    assert short_res.skipped_reason is not None
