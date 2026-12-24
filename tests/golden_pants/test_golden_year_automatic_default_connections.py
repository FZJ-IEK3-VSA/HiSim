"""Generated Pants golden KPI check (year) for ``automatic_default_connections``."""

from pathlib import Path

import pytest

from tests.golden_pants._runner import run_golden_setup


@pytest.mark.system_setups
def test_golden_year_automatic_default_connections(tmp_path: Path) -> None:
    """Verify year golden KPIs for ``automatic_default_connections``."""
    run_golden_setup(
        tmp_path=tmp_path,
        setup_id="automatic_default_connections",
        param_ids=("full_year_60s", "full_year_900s"),
        modes=("python"),
    )
