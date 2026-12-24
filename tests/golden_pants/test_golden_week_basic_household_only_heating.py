"""Generated Pants golden KPI check (week) for ``basic_household_only_heating``."""

from pathlib import Path

import pytest

from tests.golden_pants._runner import run_golden_setup


@pytest.mark.system_setups
def test_golden_week_basic_household_only_heating(tmp_path: Path) -> None:
    """Verify week golden KPIs for ``basic_household_only_heating``."""
    run_golden_setup(
        tmp_path=tmp_path,
        setup_id="basic_household_only_heating",
        param_ids=("one_week_60s", "one_week_900s"),
        modes=("python", "yaml"),
    )
