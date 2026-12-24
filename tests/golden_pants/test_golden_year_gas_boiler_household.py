"""Generated Pants golden KPI check (year) for ``gas_boiler_household``."""

from pathlib import Path

import pytest

from tests.golden_pants._runner import run_golden_setup


@pytest.mark.system_setups
def test_golden_year_gas_boiler_household(tmp_path: Path) -> None:
    """Verify year golden KPIs for ``gas_boiler_household``."""
    run_golden_setup(
        tmp_path=tmp_path,
        setup_id="gas_boiler_household",
        param_ids=("full_year_60s", "full_year_900s"),
        modes=("yaml"),
    )
