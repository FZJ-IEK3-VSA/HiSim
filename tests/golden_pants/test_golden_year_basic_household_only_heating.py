"""Generated Pants golden KPI check (year) for ``basic_household_only_heating``."""

from pathlib import Path

import pytest

from tests.golden_pants._runner import run_golden_setup


@pytest.mark.system_setups
def test_golden_year_basic_household_only_heating(tmp_path: Path) -> None:
    """Verify year golden KPIs for ``basic_household_only_heating``."""
    run_golden_setup(
        tmp_path=tmp_path,
        setup_id="basic_household_only_heating",
        param_ids=("full_year_60s", "full_year_900s"),
        modes=("python"),
    )
