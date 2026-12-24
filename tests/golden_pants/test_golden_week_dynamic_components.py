"""Generated Pants golden KPI check (week) for ``dynamic_components``."""

from pathlib import Path

import pytest

from tests.golden_pants._runner import run_golden_setup


@pytest.mark.system_setups
def test_golden_week_dynamic_components(tmp_path: Path) -> None:
    """Verify week golden KPIs for ``dynamic_components``."""
    run_golden_setup(
        tmp_path=tmp_path,
        setup_id="dynamic_components",
        param_ids=("one_week_60s", "one_week_900s"),
        modes=("python", "yaml"),
    )
