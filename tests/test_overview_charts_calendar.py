"""Unit tests for Chart 05 (GitHub-Style Calendar Heatmaps)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from hisim.postprocessing.overview_charts.calendar_heatmap import CHART_STEM, render_calendar_heatmap
from hisim.postprocessing.overview_charts.common import OverviewChartContext

pytestmark = pytest.mark.base


def test_calendar_heatmap_renders_full_year_and_leap_year(tmp_path: Path) -> None:
    """Full-year (and leap-year) calendar heatmaps render both grid and DHW panels."""
    index = pd.date_range("2024-01-01", periods=366 * 24, freq="60min")
    doy = index.day_of_year.to_numpy(dtype=float)
    exp_wh = np.maximum(0.0, 2000.0 * np.sin((doy - 50.0) * np.pi / 366.0))
    imp_wh = np.maximum(0.0, 1200.0 * (1.0 - np.sin((doy - 50.0) * np.pi / 366.0)))
    dhw_l = np.where((doy >= 70) & (doy <= 80), 0.0, 8.0)  # vacation block
    df = pd.DataFrame(
        {
            "grid-ElectricityMeter - ElectricityToGrid [Electricity - Wh]": exp_wh,
            "grid-ElectricityMeter - ElectricityFromGrid [Electricity - Wh]": imp_wh,
            "Household - WaterConsumption [WarmWater - L]": dhw_l,
        },
        index=index,
    )
    outcome = render_calendar_heatmap(OverviewChartContext(results=df, output_dir=tmp_path, formats=("png", "pdf")))
    assert outcome.rendered
    assert (tmp_path / f"{CHART_STEM}.png").stat().st_size > 10_000
    assert (tmp_path / f"{CHART_STEM}.pdf").stat().st_size > 5_000


def test_calendar_heatmap_skips_short_window(tmp_path: Path) -> None:
    """Windows shorter than 28 days skip cleanly."""
    index = pd.date_range("2021-01-01", periods=7 * 24, freq="60min")
    df = pd.DataFrame({"grid-ElectricityMeter - ElectricityFromGridInWatt [Electricity - W]": np.full(len(index), 500.0)}, index=index)
    outcome = render_calendar_heatmap(OverviewChartContext(results=df, output_dir=tmp_path))
    assert not outcome.rendered
    assert outcome.skipped_reason is not None
