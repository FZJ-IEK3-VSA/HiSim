"""Generated Pants golden KPI check (year) for ``household_heatpump_solar_thermal_building_sizer``."""

from pathlib import Path

import pytest

from tests.golden_pants._runner import run_golden_setup


@pytest.mark.system_setups
def test_golden_year_household_heatpump_solar_thermal_building_sizer(tmp_path: Path) -> None:
    """Verify year golden KPIs for ``household_heatpump_solar_thermal_building_sizer``."""
    run_golden_setup(
        tmp_path=tmp_path,
        setup_id="household_heatpump_solar_thermal_building_sizer",
        param_ids=("full_year_60s", "full_year_900s"),
        modes=("python", "composed"),
    )
