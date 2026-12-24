"""Generated Pants golden KPI check (week) for ``air_conditioned_house``."""

from pathlib import Path

import pytest

from tests.golden_pants._runner import run_golden_setup


@pytest.mark.system_setups
def test_golden_week_air_conditioned_house(tmp_path: Path) -> None:
    """Verify week golden KPIs for ``air_conditioned_house``."""
    run_golden_setup(
        tmp_path=tmp_path,
        setup_id="air_conditioned_house",
        param_ids=("one_week_60s", "one_week_900s"),
        modes=("python", "yaml"),
    )
