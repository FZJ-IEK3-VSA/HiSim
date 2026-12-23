"""Tests of the check that shows a failed nightly run of main on every pull request (``scripts/nightly_status.py``)."""

import importlib.util
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List

import pytest
import yaml

pytestmark = pytest.mark.base

REPO_ROOT = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location("nightly_status", REPO_ROOT / "scripts" / "nightly_status.py")
assert _SPEC is not None and _SPEC.loader is not None
nightly_status = importlib.util.module_from_spec(_SPEC)
sys.modules["nightly_status"] = nightly_status
_SPEC.loader.exec_module(nightly_status)
NightlyStatus = nightly_status.NightlyStatus


class Runs:
    """Runs and jobs in the shape of the GitHub API."""

    NOW = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)

    @classmethod
    def run(cls, run_id: int, hours_ago: float, conclusion: Any, status: str = "completed") -> Dict[str, Any]:
        """One run that was created ``hours_ago`` hours before :attr:`NOW`."""
        created = (cls.NOW - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")
        return {"id": run_id, "status": status, "conclusion": conclusion, "created_at": created, "html_url": f"https://run/{run_id}"}

    @classmethod
    def report(cls, nightly_runs: List[Dict[str, Any]], jobs: List[Dict[str, Any]]) -> List[str]:
        """The report when ``nightly-main.yml`` has these runs and every other workflow succeeded an hour ago."""

        def read(path: str) -> Dict[str, Any]:
            """Answer like the API."""
            if "/jobs" in path:
                return {"jobs": jobs}
            return {"workflow_runs": nightly_runs if "nightly-main.yml" in path else [cls.run(9, 1, "success")]}

        lines: List[str] = NightlyStatus.report(read, cls.NOW)
        return lines


def test_a_failed_nightly_is_reported_with_its_failed_jobs() -> None:
    """Catches a failed night that no pull request shows; a skipped job did not fail."""
    jobs = [
        {"name": "tests / b", "conclusion": "failure"},
        {"name": "golden-year / a", "conclusion": "failure"},
        {"name": "tests / c", "conclusion": "success"},
        {"name": "tests / d", "conclusion": "skipped"},
    ]
    lines = Runs.report([Runs.run(2, 3, "failure"), Runs.run(1, 27, "success")], jobs)

    assert lines == ["nightly-main.yml: failure on 2026-12-23T09:00:00Z, https://run/2", "  failed: golden-year / a, tests / b"]


def test_a_night_that_hit_a_time_limit_is_reported() -> None:
    """Catches a night passed over because GitHub calls it cancelled: that is how a job over its time limit ends."""
    jobs = [
        {"name": "golden-year / slow", "conclusion": "cancelled", "runner_id": 5},
        {"name": "golden-year / summary", "conclusion": "failure", "runner_id": 6},
        {"name": "tests / a", "conclusion": "success", "runner_id": 7},
    ]
    lines = Runs.report([Runs.run(2, 3, "cancelled"), Runs.run(1, 27, "success")], jobs)

    assert lines == [
        "nightly-main.yml: cancelled on 2026-12-23T09:00:00Z, https://run/2",
        "  failed: golden-year / slow (cancelled: time limit, lost runner or by hand), golden-year / summary",
    ]


def test_a_later_success_clears_the_failure() -> None:
    """Catches a check that stays red after main was repaired and its nightly run started by hand."""
    assert not Runs.report([Runs.run(1, 27, "failure"), Runs.run(2, 3, "success")], [])


@pytest.mark.parametrize("newest", [Runs.run(3, 1, "cancelled"), Runs.run(3, 1, None, status="in_progress")])
def test_a_run_without_a_verdict_does_not_hide_the_failure_before_it(newest: Dict[str, Any]) -> None:
    """Catches a running run, or one cancelled before any job started, being read as the result of the night."""
    lines = Runs.report([newest, Runs.run(2, 25, "failure")], [{"name": "a", "conclusion": "cancelled", "runner_id": 0}])

    assert lines[0].startswith("nightly-main.yml: failure on ")
    assert lines[1] == "  failed: a (cancelled: time limit, lost runner or by hand)"


def test_a_missing_or_overdue_nightly_is_a_problem() -> None:
    """Catches a schedule that silently stopped: its last success would otherwise count for ever."""
    assert Runs.report([], []) == ["nightly-main.yml: no finished run on main"]
    assert "more than 72 hours ago" in Runs.report([Runs.run(1, 73, "success")], [])[0]
    assert not Runs.report([Runs.run(1, 71, "success")], []), "Sunday's run is the last one until Tuesday"


def test_lost_jobs_of_every_scheduled_verification_are_run_again() -> None:
    """Catches a scheduled workflow missing in ``rerun-not-acquired.yml``: a lost runner would turn every pull request red."""
    folder = REPO_ROOT / ".github" / "workflows"
    watched = yaml.safe_load((folder / "rerun-not-acquired.yml").read_text(encoding="utf-8"))[True]["workflow_run"]["workflows"]
    for workflow in NightlyStatus.MAXIMAL_AGE_BY_WORKFLOW:
        assert yaml.safe_load((folder / workflow).read_text(encoding="utf-8"))["name"] in watched, workflow


def test_every_scheduled_verification_exists_and_runs_on_a_schedule() -> None:
    """Catches a workflow that was renamed or lost its schedule while the check still asks for it."""
    for workflow in NightlyStatus.MAXIMAL_AGE_BY_WORKFLOW:
        text = (REPO_ROOT / ".github" / "workflows" / workflow).read_text(encoding="utf-8")
        # YAML reads the key "on" as the boolean True.
        assert "schedule" in yaml.safe_load(text)[True], workflow


@pytest.mark.parametrize(("lines", "exit_code"), [([], 0), (["nightly-main.yml: failure"], 1)])
def test_the_exit_code_follows_the_report(
    lines: List[str], exit_code: int, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Catches a check that prints the problem and still passes."""
    monkeypatch.setattr(NightlyStatus, "report", classmethod(lambda cls, read, now: lines))

    assert nightly_status.main() == exit_code
    assert all(line in capsys.readouterr().out for line in lines)
