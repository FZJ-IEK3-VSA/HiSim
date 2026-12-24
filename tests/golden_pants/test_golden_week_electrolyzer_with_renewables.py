"""Generated Pants golden KPI check (week) for ``electrolyzer_with_renewables``."""

from pathlib import Path

import pytest

from tests.golden_pants._runner import run_golden_setup


@pytest.mark.system_setups
def test_golden_week_electrolyzer_with_renewables(tmp_path: Path) -> None:
    """Verify week golden KPIs for ``electrolyzer_with_renewables``."""
    run_golden_setup(
        tmp_path=tmp_path,
        setup_id="electrolyzer_with_renewables",
        param_ids=("one_week_60s", "one_week_900s"),
        modes=("python", "yaml"),
    )
