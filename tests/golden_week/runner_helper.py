"""Shared runner and discovery helpers for per-run weekly golden tests.

Each weekly run from ``.github/workflows/golden-check.yml`` (every ``week``, ``july_week``, and
``october_week`` parameter set in ``scripts/golden_config.json``) lives in its own module under
``tests/golden_week/``. Keeping one run per file lets Pants shard them across runners, track each
setup's exact transitive dependencies, and cache unchanged runs in ``bazel-remote``.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Dict, List, Tuple

from scripts import golden_check, golden_matrix

#: Repository root, resolved from ``tests/golden_week/runner_helper.py``.
REPO_ROOT: Path = Path(__file__).resolve().parents[2]
#: Directory holding the per-run golden-week test modules.
GOLDEN_WEEK_DIR: Path = Path(__file__).resolve().parent
#: Filename of the coverage-guard module that sits beside the per-run modules.
COVERAGE_MODULE_NAME: str = "test_golden_week_coverage.py"
#: Horizons checked by ``golden-check.yml`` on pull requests.
WEEKLY_HORIZONS: Tuple[str, ...] = ("week", "july_week", "october_week")
#: Canonical execution mode for energy-system entries in ``scripts/golden_config.json``.
MODE: str = "python"


def expected_golden_week_runs(repo_root: Path = REPO_ROOT) -> List[Tuple[str, str]]:
    """Return every ``(setup_id, param_id)`` weekly run that ``golden-check.yml`` executes, sorted.

    Reads ``scripts/golden_config.json`` and expands the three weekly horizons (``week``,
    ``july_week``, ``october_week``) through :func:`scripts.golden_matrix.build_matrix`.

    Args:
        repo_root: Repository root holding ``scripts/golden_config.json``.

    Returns:
        Sorted list of ``(setup_id, param_id)`` pairs.
    """
    config_path = repo_root / "scripts" / "golden_config.json"
    raw_config = json.loads(config_path.read_text(encoding="utf-8"))
    runs: List[Tuple[str, str]] = []
    for horizon in WEEKLY_HORIZONS:
        pairs = golden_matrix.build_matrix(raw_config, horizon=horizon)["include"]
        for pair in pairs:
            runs.append((str(pair["setup"]), str(pair["param"])))
    return sorted(runs)


def golden_week_filename(setup_id: str, param_id: str) -> str:
    """Return the canonical test module filename for one weekly golden run.

    Args:
        setup_id: Setup identifier from ``scripts/golden_config.json``.
        param_id: Weekly parameter-set identifier (e.g. ``"one_week_60s"``).

    Returns:
        Filename of the form ``test_golden_week_<setup_id>_<param_id>.py``.
    """
    return f"test_golden_week_{setup_id}_{param_id}.py"


def parse_golden_week_module(path: Path) -> Tuple[str, str, bool]:
    """Extract ``(SETUP_ID, PARAM_ID, has_golden_week_marker)`` from a test file via AST.

    Reading the module's AST rather than importing it keeps the coverage guard independent of every
    per-run module's simulation dependencies in a Pants sandbox.

    Args:
        path: Path to a ``test_golden_week_*.py`` file.

    Returns:
        Tuple of ``(setup_id, param_id, has_golden_week_marker)``.

    Raises:
        ValueError: If ``SETUP_ID`` or ``PARAM_ID`` is missing or not a string.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    constants: Dict[str, str] = {}
    has_marker = False
    for node in tree.body:
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        target = node.targets[0]
        if not isinstance(target, ast.Name):
            continue
        if target.id in ("SETUP_ID", "PARAM_ID") and isinstance(node.value, ast.Constant):
            if isinstance(node.value.value, str):
                constants[target.id] = node.value.value
        elif target.id == "pytestmark" and isinstance(node.value, ast.Attribute):
            has_marker = node.value.attr == "golden_week"
    missing = [name for name in ("SETUP_ID", "PARAM_ID") if name not in constants]
    if missing:
        raise ValueError(f"{path.name} is missing string constant(s): {', '.join(missing)}")
    return constants["SETUP_ID"], constants["PARAM_ID"], has_marker


def run_golden_week_check(setup_id: str, param_id: str, results_root: Path) -> None:
    """Run one weekly golden KPI regression check in-process and assert that it passes.

    Writes simulation outputs and reports strictly under ``results_root`` (``tmp_path``) so the
    repository checkout stays clean, and includes the generated ``report.txt`` in any failure
    message so KPI divergences or tracebacks appear directly in pytest output.

    Args:
        setup_id: Setup identifier from ``scripts/golden_config.json``.
        param_id: Weekly parameter-set identifier from ``scripts/golden_config.json``.
        results_root: Temporary directory for simulation outputs and comparison reports.

    Raises:
        AssertionError: If :func:`scripts.golden_check.check_modes` returns a non-zero exit code.
    """
    config_path = REPO_ROOT / "scripts" / "golden_config.json"
    golden_dir = REPO_ROOT / "golden_references"
    exit_code = golden_check.check_modes(
        modes=[MODE],
        config_path=config_path,
        golden_dir=golden_dir,
        results_root=results_root,
        repo_root=REPO_ROOT,
        pairs=[(setup_id, param_id)],
        jobs=1,
    )
    if exit_code != 0:
        check_subdir = golden_check.load_config(config_path).check_subdir
        report_path = results_root / f"{check_subdir}{golden_check.MODE_SUFFIX[MODE]}" / "report.txt"
        details = report_path.read_text(encoding="utf-8") if report_path.is_file() else "(no report.txt written)"
        raise AssertionError(
            f"Golden-week check failed for {setup_id}:{param_id} (exit {exit_code}):\n{details}"
        )
