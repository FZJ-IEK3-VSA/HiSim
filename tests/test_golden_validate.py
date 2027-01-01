"""Unit tests for ``scripts/golden_validate.py``.

``main`` is config-driven and runs each setup twice through an injected fake
``run_one``; no HiSim simulation runs.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts import golden_validate
from scripts.runner import RunResult

pytestmark = pytest.mark.base


def _config_dict() -> dict:
    return {
        "check_subdir": "golden-ref-check",
        "setups": [
            {"id": "setup_a", "path": "system_setups/simple_system_setup_one.py"},
            {"id": "setup_b", "path": "system_setups/simple_system_setup_two.py"},
        ],
        "parameter_sets": [
            {
                "id": "one_day_60s",
                "factory": "one_day_only",
                "year": 2021,
                "seconds_per_timestep": 60,
                "post_processing_options": ["COMPUTE_KPIS", "WRITE_KPIS_TO_JSON"],
            }
        ],
    }


def test_setup_flag_validates_only_the_selected_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``--config`` plus ``--setup`` runs only that listed setup twice and reports PASS."""
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps(_config_dict()))
    calls: list[tuple[str, str]] = []

    def fake_run_one(setup, _param, result_directory, _repo_root):
        calls.append((setup.id, result_directory))
        return RunResult(setup.id, "one_day_60s", result_directory, kpis={"value": 1.0})

    monkeypatch.setattr(golden_validate, "run_one", fake_run_one)

    rc = golden_validate.main(
        [
            "--config", str(config_path),
            "--repo-root", str(tmp_path),
            "--setup", "setup_b",
        ]
    )

    assert rc == 0
    assert [setup_id for setup_id, _ in calls] == ["setup_b", "setup_b"]
    assert calls[0][1] != calls[1][1]


def test_removed_scan_all_flag_is_refused(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """The retired ``--scan-all`` flag is an unrecognized CLI argument (exit code 2)."""
    with pytest.raises(SystemExit) as excinfo:
        golden_validate.main(["--scan-all", "--repo-root", str(tmp_path)])

    assert excinfo.value.code == 2
    assert "--scan-all" in capsys.readouterr().err
    assert not hasattr(golden_validate, "_scan_all_setups")


def test_bare_invocation_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    """Without ``--setup`` the validator refuses instead of probing all setups in one session."""
    with pytest.raises(SystemExit) as excinfo:
        golden_validate.main([])

    assert excinfo.value.code == 2
    assert "--setup" in capsys.readouterr().err
