"""Unit tests for Chart 09 (Lifecycle Economics NPV Waterfall Bridge & Cost-Driver Bubbles)."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from hisim.postprocessing.overview_charts.common import OverviewChartContext
from hisim.postprocessing.overview_charts.econ_waterfall import CHART_STEM, render_econ_waterfall

pytestmark = pytest.mark.base


def test_econ_waterfall_renders_bridge_and_bubbles(tmp_path: Path) -> None:
    """Lifecycle NPV waterfall bridge and component bubble chart render cleanly to PNG and PDF."""
    lifecycle_costs = {
        "greenfield_gross": {
            "parameters": {"horizon_in_years": 20},
            "total_npv_in_euro": 79700.0,
            "npv_by_category": {
                "INVESTMENT": 62200.0,
                "REPLACEMENT": 11500.0,
                "MAINTENANCE": 14800.0,
                "FIXED_OPERATION": 3200.0,
                "ENERGY_WORKING": 8300.0,
                "FEED_IN_REVENUE": -16900.0,
                "RESIDUAL_VALUE": -3400.0,
            },
        }
    }
    component_costs = {
        "greenfield_gross": {
            "pv-pv_system-PVSystem": {
                "subject_kind": "COMPONENT",
                "kpi_tag": "Rooftop PV",
                "total_npv_in_euro": 18870.0,
                "npv_by_category": {"INVESTMENT": 17500.0, "MAINTENANCE": 2200.0, "RESIDUAL_VALUE": -830.0},
            },
            "heating-HeatPump": {
                "subject_kind": "COMPONENT",
                "kpi_tag": "Heat Pump For SH and DHW",
                "total_npv_in_euro": 18500.0,
                "npv_by_category": {"INVESTMENT": 16000.0, "MAINTENANCE": 3500.0, "RESIDUAL_VALUE": -1000.0},
            },
            "battery-battery-Battery": {
                "subject_kind": "COMPONENT",
                "kpi_tag": "Battery",
                "total_npv_in_euro": 22300.0,
                "npv_by_category": {"INVESTMENT": 10000.0, "REPLACEMENT": 8500.0, "MAINTENANCE": 4200.0, "RESIDUAL_VALUE": -400.0},
            },
            "ELECTRICITY": {
                "subject_kind": "CARRIER",
                "total_npv_in_euro": 8300.0,
                "npv_by_category": {"ENERGY_WORKING": 8300.0},
            },
        }
    }
    ctx = OverviewChartContext(
        results=pd.DataFrame(),
        output_dir=tmp_path,
        formats=("png", "pdf"),
        lifecycle_costs=lifecycle_costs,
        component_costs=component_costs,
    )
    outcome = render_econ_waterfall(ctx)
    assert outcome.rendered
    assert (tmp_path / f"{CHART_STEM}.png").stat().st_size > 10_000
    assert (tmp_path / f"{CHART_STEM}.pdf").stat().st_size > 5_000


def test_econ_waterfall_skips_when_lifecycle_data_absent_or_zero(tmp_path: Path) -> None:
    """Missing or all-zero lifecycle cost payloads skip cleanly without raising."""
    missing = render_econ_waterfall(OverviewChartContext(results=pd.DataFrame(), output_dir=tmp_path))
    assert not missing.rendered
    assert missing.skipped_reason is not None

    zero_lc = {"greenfield_gross": {"total_npv_in_euro": 0.0, "npv_by_category": {}}}
    zero_res = render_econ_waterfall(OverviewChartContext(results=pd.DataFrame(), output_dir=tmp_path, lifecycle_costs=zero_lc))
    assert not zero_res.rendered
