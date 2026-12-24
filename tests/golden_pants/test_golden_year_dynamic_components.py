"""Generated Pants golden KPI check (year) for ``dynamic_components``."""

from pathlib import Path

import pytest

from tests.golden_pants._runner import run_golden_setup


@pytest.mark.system_setups
def test_golden_year_dynamic_components(tmp_path: Path) -> None:
    """Verify year golden KPIs for ``dynamic_components``."""
    run_golden_setup(
        tmp_path=tmp_path,
        setup_id="dynamic_components",
        param_ids=("full_year_60s", "full_year_900s"),
        modes=("python"),
    )
