"""Weekly golden KPI check for ``air_conditioned_house`` (``october_week_900s``)."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.golden_week.runner_helper import run_golden_week_check

pytestmark = pytest.mark.golden_week

SETUP_ID = "air_conditioned_house"
PARAM_ID = "october_week_900s"


def test_golden_week(tmp_path: Path) -> None:
    """Run the weekly golden KPI check for ``air_conditioned_house`` at ``october_week_900s``."""
    run_golden_week_check(SETUP_ID, PARAM_ID, tmp_path)
