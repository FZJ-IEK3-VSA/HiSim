"""Generated Pants golden KPI check (week) for ``simple_system_setup_one``."""

from pathlib import Path

import pytest

from tests.golden_pants._runner import run_golden_setup


@pytest.mark.system_setups
def test_golden_week_simple_system_setup_one(tmp_path: Path) -> None:
    """Verify week golden KPIs for ``simple_system_setup_one``."""
    run_golden_setup(
        tmp_path=tmp_path,
        setup_id="simple_system_setup_one",
        param_ids=("one_week_60s", "one_week_900s"),
        modes=("python", "yaml"),
    )
