"""Shared runner and discovery helpers for per-run full-year golden tests.

Each full-year run from ``.github/workflows/golden-year.yml`` (every ``full_year`` parameter set in
``scripts/golden_config.json`` in ``python`` mode, plus ``composed`` mode for every setup with a
``.composed.energy_system.yaml`` twin) lives in its own module under ``tests/golden_year/``. Keeping
one run per file lets Pants shard them across runners, track each setup's exact transitive
dependencies, and cache unchanged runs in ``bazel-remote``.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Dict, List, Tuple

from scripts import golden_check, golden_matrix

#: Repository root, resolved from ``tests/golden_year/runner_helper.py``.
REPO_ROOT: Path = Path(__file__).resolve().parents[2]
#: Directory holding the per-run golden-year test modules.
GOLDEN_YEAR_DIR: Path = Path(__file__).resolve().parent
#: Filename of the coverage-guard module that sits beside the per-run modules.
COVERAGE_MODULE_NAME: str = "test_golden_year_coverage.py"


def expected_golden_year_runs(repo_root: Path = REPO_ROOT) -> List[Tuple[str, str, str]]:
    """Return every ``(mode, setup_id, param_id)`` run that ``golden-year.yml`` executes, sorted.

    Reads ``scripts/golden_config.json`` and expands the ``year`` horizon through
    :func:`scripts.golden_matrix.build_matrix` and :func:`scripts.golden_matrix.composed_setups`,
    matching ``scripts/golden_matrix.py --horizon year --runs --with-composed``.

    Args:
        repo_root: Repository root holding ``scripts/golden_config.json`` and ``energy_systems/``.

    Returns:
        Sorted list of ``(mode, setup_id, param_id)`` triples.
    """
    config_path = repo_root / "scripts" / "golden_config.json"
    raw_config = json.loads(config_path.read_text(encoding="utf-8"))
    composed = golden_matrix.composed_setups(raw_config, repo_root)
    pairs = golden_matrix.build_matrix(raw_config, horizon="year")["include"]
    runs: List[Tuple[str, str, str]] = []
    for pair in pairs:
        setup_id = str(pair["setup"])
        param_id = str(pair["param"])
        runs.append(("python", setup_id, param_id))
        if setup_id in composed:
            runs.append(("composed", setup_id, param_id))
    return sorted(runs)


def golden_year_filename(mode: str, setup_id: str, param_id: str) -> str:
    """Return the canonical test module filename for one full-year golden run.

    Args:
        mode: Execution mode (``"python"`` or ``"composed"``).
        setup_id: Setup identifier from ``scripts/golden_config.json``.
        param_id: Full-year parameter-set identifier (e.g. ``"full_year_60s"``).

    Returns:
        Filename of the form ``test_golden_year_<mode>_<setup_id>_<param_id>.py``.
    """
    return f"test_golden_year_{mode}_{setup_id}_{param_id}.py"


def parse_golden_year_module(path: Path) -> Tuple[str, str, str, bool]:
    """Extract ``(MODE, SETUP_ID, PARAM_ID, has_golden_year_marker)`` from a test file via AST.

    Reading the module's AST rather than importing it keeps the coverage guard independent of every
    per-run module's simulation dependencies in a Pants sandbox.

    Args:
        path: Path to a ``test_golden_year_*.py`` file.

    Returns:
        Tuple of ``(mode, setup_id, param_id, has_golden_year_marker)``.

    Raises:
        ValueError: If any of ``MODE``, ``SETUP_ID``, or ``PARAM_ID`` is missing or not a string.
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
        if target.id in ("MODE", "SETUP_ID", "PARAM_ID") and isinstance(node.value, ast.Constant):
            if isinstance(node.value.value, str):
                constants[target.id] = node.value.value
        elif target.id == "pytestmark" and isinstance(node.value, ast.Attribute):
            has_marker = node.value.attr == "golden_year"
    missing = [name for name in ("MODE", "SETUP_ID", "PARAM_ID") if name not in constants]
    if missing:
        raise ValueError(f"{path.name} is missing string constant(s): {', '.join(missing)}")
    return constants["MODE"], constants["SETUP_ID"], constants["PARAM_ID"], has_marker


def run_golden_year_check(setup_id: str, param_id: str, mode: str, results_root: Path) -> None:
    """Run one full-year golden KPI regression check in-process and assert that it passes.

    Writes simulation outputs and reports strictly under ``results_root`` (``tmp_path``) so the
    repository checkout stays clean, and includes the generated ``report.txt`` in any failure
    message so KPI divergences or tracebacks appear directly in pytest output.

    Args:
        setup_id: Setup identifier from ``scripts/golden_config.json``.
        param_id: Parameter-set identifier from ``scripts/golden_config.json``.
        mode: Execution mode (``"python"`` or ``"composed"``).
        results_root: Temporary directory for simulation outputs and comparison reports.

    Raises:
        AssertionError: If :func:`scripts.golden_check.check_modes` returns a non-zero exit code.
    """
    config_path = REPO_ROOT / "scripts" / "golden_config.json"
    golden_dir = REPO_ROOT / "golden_references"
    exit_code = golden_check.check_modes(
        modes=[mode],
        config_path=config_path,
        golden_dir=golden_dir,
        results_root=results_root,
        repo_root=REPO_ROOT,
        pairs=[(setup_id, param_id)],
        jobs=1,
    )
    if exit_code != 0:
        check_subdir = golden_check.load_config(config_path).check_subdir
        report_path = results_root / f"{check_subdir}{golden_check.MODE_SUFFIX[mode]}" / "report.txt"
        details = report_path.read_text(encoding="utf-8") if report_path.is_file() else "(no report.txt written)"
        raise AssertionError(
            f"Golden-year check failed for {mode} {setup_id}:{param_id} (exit {exit_code}):\n{details}"
        )
