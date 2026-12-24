"""Shared hermetic runner for Pants-driven golden KPI regression tests."""

from __future__ import annotations

from pathlib import Path
from typing import Sequence

from scripts.golden_check import check_modes, expand_modes


def run_golden_setup(
    tmp_path: Path,
    setup_id: str,
    param_ids: Sequence[str],
    modes: Sequence[str],
) -> None:
    """Run ``scripts.golden_check.check_modes`` in-process for one setup and assert exit code 0."""
    exit_code = check_modes(
        expand_modes(modes),
        results_root=tmp_path / "results",
        pairs=[(setup_id, param_id) for param_id in param_ids],
        jobs=1,
    )
    assert exit_code == 0, f"Golden check failed for {setup_id} ({list(param_ids)}, modes={list(modes)})"
