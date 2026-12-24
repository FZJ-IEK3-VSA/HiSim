"""Generated Pants golden KPI check (week) for ``simple_air_conditioner_household_building_sizer``."""

from pathlib import Path

import pytest

from tests.golden_pants._runner import run_golden_setup


@pytest.mark.system_setups
def test_golden_week_simple_air_conditioner_household_building_sizer(tmp_path: Path) -> None:
    """Verify week golden KPIs for ``simple_air_conditioner_household_building_sizer``."""
    run_golden_setup(
        tmp_path=tmp_path,
        setup_id="simple_air_conditioner_household_building_sizer",
        param_ids=("one_week_60s", "one_week_900s"),
        modes=("python", "yaml"),
    )
