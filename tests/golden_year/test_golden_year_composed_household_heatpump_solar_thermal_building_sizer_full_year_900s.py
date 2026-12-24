"""Full-year golden KPI check for ``household_heatpump_solar_thermal_building_sizer`` (``full_year_900s``, ``composed`` mode)."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.golden_year.runner_helper import run_golden_year_check

pytestmark = pytest.mark.golden_year

MODE = "composed"
SETUP_ID = "household_heatpump_solar_thermal_building_sizer"
PARAM_ID = "full_year_900s"


def test_golden_year(tmp_path: Path) -> None:
    """Run the full-year golden KPI check for ``household_heatpump_solar_thermal_building_sizer`` at ``full_year_900s`` in ``composed`` mode."""
    run_golden_year_check(SETUP_ID, PARAM_ID, MODE, tmp_path)
