"""Guard keeping per-run files under ``tests/golden_year/`` in sync with ``golden-year.yml``.

When a setup, full-year parameter set, or composed twin is added to or removed from
``scripts/golden_config.json`` or ``energy_systems/``, this ``base`` test fails immediately unless
the matching per-run test file under ``tests/golden_year/`` is updated alongside it.
"""

from __future__ import annotations

import json
from typing import List, Set, Tuple

import pytest

from scripts import golden_matrix
from tests.golden_year.runner_helper import (
    COVERAGE_MODULE_NAME,
    GOLDEN_YEAR_DIR,
    REPO_ROOT,
    expected_golden_year_runs,
    golden_year_filename,
    parse_golden_year_module,
)

pytestmark = pytest.mark.base


def _runs_from_workflow_matrix() -> List[Tuple[str, str, str]]:
    """Expand ``golden_matrix.build_runs(..., horizon='year', composed=...)`` into individual runs.

    ``golden-year.yml`` runs ``golden_matrix.py --horizon year --runs --with-composed``, which emits
    solo cells for ``full_year_60s`` and packed shard cells for ``full_year_900s`` (where
    ``golden_check.py`` skips ``composed`` for setups without a composed twin). Expanding every cell
    here proves the per-file decomposition covers the exact same runs as the workflow.
    """
    raw_config = json.loads((REPO_ROOT / "scripts" / "golden_config.json").read_text(encoding="utf-8"))
    composed = golden_matrix.composed_setups(raw_config, REPO_ROOT)
    matrix = golden_matrix.build_runs(raw_config, horizon="year", composed=composed)
    runs: List[Tuple[str, str, str]] = []
    for cell in matrix["include"]:
        cell_modes = str(cell["modes"]).split()
        for token in str(cell["pairs"]).split():
            setup_id, param_id = token.split(":", 1)
            for mode in cell_modes:
                if mode == "composed" and setup_id not in composed:
                    continue
                runs.append((mode, setup_id, param_id))
    return sorted(runs)


def test_every_golden_year_run_has_its_own_module() -> None:
    """Every ``golden-year.yml`` run has exactly one matching module under ``tests/golden_year/``."""
    expected = expected_golden_year_runs(REPO_ROOT)
    assert expected == _runs_from_workflow_matrix(), (
        "expected_golden_year_runs() diverged from golden_matrix.build_runs(--horizon year --runs --with-composed)"
    )

    module_paths = sorted(
        path for path in GOLDEN_YEAR_DIR.glob("test_golden_year_*.py") if path.name != COVERAGE_MODULE_NAME
    )
    seen: Set[Tuple[str, str, str]] = set()
    duplicates: List[Tuple[str, str, str]] = []
    wrong_names: List[str] = []
    wrong_markers: List[str] = []

    for path in module_paths:
        mode, setup_id, param_id, has_marker = parse_golden_year_module(path)
        run = (mode, setup_id, param_id)
        if run in seen:
            duplicates.append(run)
        seen.add(run)
        expected_name = golden_year_filename(mode, setup_id, param_id)
        if path.name != expected_name:
            wrong_names.append(f"{path.name} (expected {expected_name})")
        if not has_marker:
            wrong_markers.append(path.name)

    assert not duplicates, f"Duplicate golden-year test modules: {sorted(duplicates)}"
    assert not wrong_names, f"Golden-year test modules with mismatched filenames: {wrong_names}"
    assert not wrong_markers, f"Golden-year test modules missing pytestmark = pytest.mark.golden_year: {wrong_markers}"

    expected_set = set(expected)
    missing = sorted(expected_set - seen)
    stale = sorted(seen - expected_set)
    assert not missing and not stale, (
        f"tests/golden_year/ modules out of sync with golden_config.json / composed twins: "
        f"missing={missing}, stale={stale}"
    )
