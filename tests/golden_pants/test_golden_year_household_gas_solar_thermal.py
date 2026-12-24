"""Generated Pants golden KPI check (year) for ``household_gas_solar_thermal``."""

from pathlib import Path

import pytest

from tests.golden_pants._runner import run_golden_setup


@pytest.mark.system_setups
def test_golden_year_household_gas_solar_thermal(tmp_path: Path) -> None:
    """Verify year golden KPIs for ``household_gas_solar_thermal``."""
    run_golden_setup(
        tmp_path=tmp_path,
        setup_id="household_gas_solar_thermal",
        param_ids=("full_year_60s", "full_year_900s"),
        modes=("python"),
    )
