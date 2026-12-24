"""Generated Pants golden KPI check (year) for ``air_conditioned_house``."""

from pathlib import Path

import pytest

from tests.golden_pants._runner import run_golden_setup


@pytest.mark.system_setups
def test_golden_year_air_conditioned_house(tmp_path: Path) -> None:
    """Verify year golden KPIs for ``air_conditioned_house``."""
    run_golden_setup(
        tmp_path=tmp_path,
        setup_id="air_conditioned_house",
        param_ids=("full_year_60s", "full_year_900s"),
        modes=("python"),
    )
