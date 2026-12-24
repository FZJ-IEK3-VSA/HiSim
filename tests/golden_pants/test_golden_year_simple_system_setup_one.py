"""Generated Pants golden KPI check (year) for ``simple_system_setup_one``."""

from pathlib import Path

import pytest

from tests.golden_pants._runner import run_golden_setup


@pytest.mark.system_setups
def test_golden_year_simple_system_setup_one(tmp_path: Path) -> None:
    """Verify year golden KPIs for ``simple_system_setup_one``."""
    run_golden_setup(
        tmp_path=tmp_path,
        setup_id="simple_system_setup_one",
        param_ids=("full_year_60s", "full_year_900s"),
        modes=("python"),
    )
