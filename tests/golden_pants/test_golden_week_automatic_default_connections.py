"""Generated Pants golden KPI check (week) for ``automatic_default_connections``."""

from pathlib import Path

import pytest

from tests.golden_pants._runner import run_golden_setup


@pytest.mark.system_setups
def test_golden_week_automatic_default_connections(tmp_path: Path) -> None:
    """Verify week golden KPIs for ``automatic_default_connections``."""
    run_golden_setup(
        tmp_path=tmp_path,
        setup_id="automatic_default_connections",
        param_ids=("one_week_60s", "one_week_900s"),
        modes=("python", "yaml"),
    )
