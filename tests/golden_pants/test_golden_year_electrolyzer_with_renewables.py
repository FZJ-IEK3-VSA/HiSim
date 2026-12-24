"""Generated Pants golden KPI check (year) for ``electrolyzer_with_renewables``."""

from pathlib import Path

import pytest

from tests.golden_pants._runner import run_golden_setup


@pytest.mark.system_setups
def test_golden_year_electrolyzer_with_renewables(tmp_path: Path) -> None:
    """Verify year golden KPIs for ``electrolyzer_with_renewables``."""
    run_golden_setup(
        tmp_path=tmp_path,
        setup_id="electrolyzer_with_renewables",
        param_ids=("full_year_60s", "full_year_900s"),
        modes=("python"),
    )
