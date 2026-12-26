"""Unit tests for the overview charts core infrastructure and Chart 01 (Synchronized Carpets)."""

from __future__ import annotations

from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pytest

from hisim.postprocessing.overview_charts.common import (
    OverviewChartContext,
    get_pv_output_in_kw,
    humanize_component_name,
)
from hisim.postprocessing.overview_charts.runner import generate_overview_charts
from hisim.postprocessing.overview_charts.sync_carpets import CHART_STEM, render_sync_carpets
from hisim.postprocessingoptions import PostProcessingOptions

pytestmark = pytest.mark.base


def _make_synthetic_df(days: int = 365, freq: str = "60min") -> pd.DataFrame:
    """Build a synthetic multi-component result DataFrame for unit tests."""
    index = pd.date_range("2021-01-01", periods=days * 24 if freq == "60min" else days * 96, freq=freq)
    n = len(index)
    hour = index.hour.to_numpy(dtype=float)
    doy = index.dayofyear.to_numpy(dtype=float)
    solar = np.maximum(0.0, np.sin((hour - 6.0) * np.pi / 12.0)) * (0.3 + 0.7 * np.sin((doy - 80.0) * np.pi / 365.0) ** 2)
    pv_east_w = 5000.0 * solar
    pv_west_w = 4000.0 * np.roll(solar, 1)
    hh_w = 400.0 + 300.0 * np.sin(hour * np.pi / 12.0) ** 2
    net_export_w = np.maximum(pv_east_w + pv_west_w - hh_w, 0.0)
    net_import_w = np.maximum(hh_w - (pv_east_w + pv_west_w), 0.0)
    soc = np.clip(0.25 + 0.65 * solar, 0.05, 0.98)
    ems_sh = np.where(net_export_w > 1000.0, 8.0, 0.0)
    ems_dhw = np.where(net_export_w > 500.0, 10.0, 0.0)
    emitter_in = 28.0 + 9.0 * (1.0 - np.sin((doy - 30.0) * np.pi / 365.0) ** 2) + 0.5 * ems_sh
    t_in = 21.0 + 4.0 * np.sin((doy - 100.0) * np.pi / 365.0) ** 2
    t_in[min(n - 1, 270 * 24)] = 15.2  # trigger cold-snap callout
    return pd.DataFrame(
        {
            "custom-meter - ElectricityToGridInWatt [Electricity - W]": net_export_w,
            "custom-meter - ElectricityFromGridInWatt [Electricity - W]": net_import_w,
            "roof_east-PVSystem - ElectricityOutput [Electricity - W]": pv_east_w,
            "roof_west-PVSystem - ElectricityOutput [Electricity - W]": pv_west_w,
            "home-Battery - StateOfCharge [Any - -]": soc,
            "my-EMS - SpaceHeatingWaterStorageTemperatureModifier [Temperature - °C]": ems_sh,
            "my-EMS - DomesticHotWaterStorageTemperatureModifier [Temperature - °C]": ems_dhw,
            "hds-FloorLoop - WaterTemperatureInlet [Temperature - °C]": emitter_in,
            "bldg_1-Building - TemperatureIndoorAir [Temperature - °C]": t_in,
        },
        index=index,
    )


def test_plot_system_overview_enum_value() -> None:
    """PostProcessingOptions.PLOT_SYSTEM_OVERVIEW takes wire value 32."""
    assert PostProcessingOptions.PLOT_SYSTEM_OVERVIEW == 32


def test_sync_carpets_renders_png_and_pdf_without_mutating_rcparams(tmp_path: Path) -> None:
    """Full 5-track synchronized carpet renders PNG + PDF and leaves global rcParams untouched."""
    before_dpi = plt.rcParams["savefig.dpi"]
    before_font = plt.rcParams["font.size"]
    ctx = OverviewChartContext(results=_make_synthetic_df(days=60, freq="60min"), output_dir=tmp_path, formats=("png", "pdf"))
    outcome = render_sync_carpets(ctx)
    assert outcome.rendered
    assert outcome.stem == CHART_STEM
    assert (tmp_path / f"{CHART_STEM}.png").stat().st_size > 10_000
    assert (tmp_path / f"{CHART_STEM}.pdf").stat().st_size > 5_000
    assert plt.rcParams["savefig.dpi"] == before_dpi
    assert plt.rcParams["font.size"] == before_font


def test_sync_carpets_handles_partial_system_and_short_window(tmp_path: Path) -> None:
    """Partial systems omit absent tracks cleanly, and windows < 28 days skip gracefully."""
    full_df = _make_synthetic_df(days=35, freq="60min")
    partial_df = full_df[["custom-meter - ElectricityFromGridInWatt [Electricity - W]", "bldg_1-Building - TemperatureIndoorAir [Temperature - °C]"]]
    partial_res = render_sync_carpets(OverviewChartContext(results=partial_df, output_dir=tmp_path))
    assert partial_res.rendered
    assert len(partial_res.paths) == 1

    short_df = _make_synthetic_df(days=10, freq="60min")
    short_res = render_sync_carpets(OverviewChartContext(results=short_df, output_dir=tmp_path / "short"))
    assert not short_res.rendered
    assert short_res.skipped_reason is not None


def test_column_discovery_sums_multiple_pv_arrays_and_humanizes_names(tmp_path: Path) -> None:
    """Multiple PV arrays are summed automatically and raw component IDs humanize cleanly."""
    df = _make_synthetic_df(days=3, freq="60min")
    pv_kw = get_pv_output_in_kw(df)
    assert pv_kw is not None
    expected_kw = (
        df["roof_east-PVSystem - ElectricityOutput [Electricity - W]"]
        + df["roof_west-PVSystem - ElectricityOutput [Electricity - W]"]
    ) / 1000.0
    np.testing.assert_allclose(pv_kw.to_numpy(), expected_kw.to_numpy())
    assert humanize_component_name("pv-pv_system-PVSystem") == "PV System"
    assert humanize_component_name("heating-HeatPump", {"kpi_tag": "Heat Pump For SH and DHW"}) == "Heat Pump"

    empty_pack = generate_overview_charts(OverviewChartContext(results=pd.DataFrame(), output_dir=tmp_path / "empty"))
    assert not empty_pack.rendered_paths
    assert len(empty_pack.skipped) >= 1
