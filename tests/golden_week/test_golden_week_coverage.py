"""Guard keeping per-run files under ``tests/golden_week/`` in sync with ``golden-check.yml``.

When a setup or weekly parameter set is added to or removed from ``scripts/golden_config.json``,
this ``base`` test fails immediately unless the matching per-run test file under
``tests/golden_week/`` is updated alongside it.
"""

from __future__ import annotations

import json
from typing import List, Set, Tuple

import pytest

from scripts import golden_matrix
from tests.golden_week.runner_helper import (
    COVERAGE_MODULE_NAME,
    GOLDEN_WEEK_DIR,
    REPO_ROOT,
    WEEKLY_HORIZONS,
    expected_golden_week_runs,
    golden_week_filename,
    parse_golden_week_module,
)

pytestmark = pytest.mark.base


def _runs_from_workflow_matrix() -> List[Tuple[str, str]]:
    """Expand ``golden_matrix.build_shards(..., horizons=WEEKLY_HORIZONS)`` into individual runs.

    ``golden-check.yml`` runs ``golden_matrix.py --horizon week july_week october_week --shards 4``.
    Expanding every shard cell here proves the per-file decomposition covers the exact same runs as
    the workflow.
    """
    raw_config = json.loads((REPO_ROOT / "scripts" / "golden_config.json").read_text(encoding="utf-8"))
    runs: List[Tuple[str, str]] = []
    for horizon in WEEKLY_HORIZONS:
        matrix = golden_matrix.build_shards(raw_config, shards=4, horizon=horizon)
        for cell in matrix["include"]:
            for token in str(cell["pairs"]).split():
                setup_id, param_id = token.split(":", 1)
                runs.append((setup_id, param_id))
    return sorted(runs)


def test_every_golden_week_run_has_its_own_module() -> None:
    """Every ``golden-check.yml`` weekly run has exactly one matching module under ``tests/golden_week/``."""
    expected = expected_golden_week_runs(REPO_ROOT)
    assert expected == _runs_from_workflow_matrix(), (
        "expected_golden_week_runs() diverged from golden_matrix.build_shards(week july_week october_week)"
    )

    module_paths = sorted(
        path for path in GOLDEN_WEEK_DIR.glob("test_golden_week_*.py") if path.name != COVERAGE_MODULE_NAME
    )
    seen: Set[Tuple[str, str]] = set()
    duplicates: List[Tuple[str, str]] = []
    wrong_names: List[str] = []
    wrong_markers: List[str] = []

    for path in module_paths:
        setup_id, param_id, has_marker = parse_golden_week_module(path)
        run = (setup_id, param_id)
        if run in seen:
            duplicates.append(run)
        seen.add(run)
        expected_name = golden_week_filename(setup_id, param_id)
        if path.name != expected_name:
            wrong_names.append(f"{path.name} (expected {expected_name})")
        if not has_marker:
            wrong_markers.append(path.name)

    assert not duplicates, f"Duplicate golden-week test modules: {sorted(duplicates)}"
    assert not wrong_names, f"Golden-week test modules with mismatched filenames: {wrong_names}"
    assert not wrong_markers, f"Golden-week test modules missing pytestmark = pytest.mark.golden_week: {wrong_markers}"

    expected_set = set(expected)
    missing = sorted(expected_set - seen)
    stale = sorted(seen - expected_set)
    assert not missing and not stale, (
        f"tests/golden_week/ modules out of sync with golden_config.json: missing={missing}, stale={stale}"
    )
