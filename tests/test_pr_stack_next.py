"""Tests of the command that says which pull request can be merged next (``scripts/pr_stack/next_up.py``)."""

import json
import subprocess
from typing import Any, Dict, List, Sequence

import pytest

from scripts.pr_stack.checks import CI_WORKFLOWS, PANTS_WORKFLOWS, parse_pr_snapshot
from scripts.pr_stack.next_up import NextClient, ReadyRule, next_pull_requests

pytestmark = pytest.mark.base


def _check(workflow: str = "tests", conclusion: str = "SUCCESS", status: str = "COMPLETED", run: int = 5) -> Dict[str, Any]:
    """One check of a pull request as ``gh pr view`` lists it."""
    url = f"https://github.com/o/r/actions/runs/{run}/job/2"
    return {"name": f"{workflow} job", "workflowName": workflow, "status": status, "conclusion": conclusion, "detailsUrl": url}


def _green(*without: str) -> List[Dict[str, Any]]:
    """The successful checks of a complete CI, without those of some workflows."""
    return [_check(workflow) for workflow in (*CI_WORKFLOWS, *PANTS_WORKFLOWS) if workflow not in without]


def _pull_request(number: int = 7, **fields: Any) -> Dict[str, Any]:
    """A pull request that can be merged, as ``gh`` describes it, with some fields replaced."""
    return {
        "number": number, "headRefName": f"branch-{number}", "baseRefName": "main", "headRefOid": "a", "state": "OPEN", "isDraft": False,
        "labels": [{"name": "reviewed: opus"}], "statusCheckRollup": _green(), "mergeable": "MERGEABLE", **fields,
    }


class FakeGitHub:
    """Answers the ``gh`` calls of :class:`NextClient` and records the label changes."""

    def __init__(self, *pull_requests: Dict[str, Any]) -> None:
        """Hold the open pull requests."""
        self.pull_requests = {item["number"]: item for item in pull_requests}
        self.changes: List[str] = []
        self.statuses: List[str] = []
        #: What the panel's rule asks about: the changed files and the label events of every pull request, one JSON per line.
        self.files = self.events = ""
        self.client = NextClient(runner=self.answer)
        self.client.SECONDS_BETWEEN_ATTEMPTS = 0.0  # type: ignore[misc]

    def answer(self, cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
        """Answer one command like ``gh``."""
        out = ""
        if cmd[1:3] == ["pr", "list"]:
            out = json.dumps(list(self.pull_requests.values()))
        elif cmd[1:3] == ["pr", "view"]:
            out = json.dumps(self.pull_requests[int(cmd[3])])
        elif "--paginate" in cmd:
            out = self.files if "/files" in cmd[-1] else self.events
        elif "graphql" in cmd:
            out = json.dumps({"data": {"repository": {"object": {"messageHeadline": "x", "parents": {"nodes": []}, "statusCheckRollup": None}}}})
        elif "/statuses/" in " ".join(cmd):
            self.statuses.append(f"{cmd[4]} {cmd[-1]}")
        elif cmd[1] == "api" and "/actions/runs" not in cmd[-1]:
            self.changes.append(f"{cmd[3]} {cmd[4].split('/issues/')[1]}")
        return subprocess.CompletedProcess(list(cmd), 0, out, "")


@pytest.mark.parametrize(
    ("fields", "missing"),
    [
        ({}, []),
        ({"isDraft": True}, ["it is a draft"]),
        ({"labels": [{"name": "run-ci"}]}, ["no review"]),
        ({"labels": [{"name": "reviewed: panel"}]}, ["no review"]),
        ({"labels": [{"name": "reviewed: opus"}, {"name": "review: panel"}]}, ["the review panel is not done, 'review: panel' is still set; run the command findings"]),
        ({"statusCheckRollup": [*_green("quality"), _check("quality", "FAILURE")]}, ["CI failed: quality job"]),
        ({"statusCheckRollup": [*_green("quality"), _check("quality", "", "IN_PROGRESS")]}, ["CI is running"]),
        ({"statusCheckRollup": [_check(conclusion="SKIPPED")]}, ["CI is idle"]),
        ({"statusCheckRollup": [*_green("tests"), _check(conclusion="SKIPPED")]}, ["did not run: tests"]),
        ({"statusCheckRollup": _green("tests (pants)")}, ["did not run: tests (pants)"]),
        ({"statusCheckRollup": [*_green(), _check("nightly-status", "FAILURE")]}, []),
        ({"statusCheckRollup": [*_green(), _check(conclusion="FAILURE", run=4)]}, []),
        ({"statusCheckRollup": [*_green(), _check(conclusion="FAILURE", run=6)]}, ["CI failed: tests job"]),
        ({"statusCheckRollup": [*_green(), _check(conclusion="CANCELLED", run=6), _check(conclusion="SKIPPED", run=7)]}, []),
        ({"statusCheckRollup": [*_green(), {"__typename": "StatusContext", "context": "old", "state": "SUCCESS"}]}, []),
        ({"statusCheckRollup": [*_green(), {"__typename": "StatusContext", "context": "old", "state": "PENDING"}]}, ["CI is running"]),
        ({"statusCheckRollup": [*_green(), {"__typename": "StatusContext", "context": "old", "state": "ERROR"}]}, ["CI failed: old"]),
        ({"mergeable": "CONFLICTING"}, ["conflicts with main"]),
        ({"mergeable": "UNKNOWN"}, ["GitHub has not worked out yet whether it conflicts"]),
    ],
    ids=["ready", "draft", "not reviewed", "only the panel", "panel not done", "failed", "running", "skipped", "tests skipped", "no Pants tests", "nightly failed",
         "older failure", "newer failure", "idle runs after it", "commit status", "waiting commit status", "commit status in error", "conflict", "unknown"],
)
def test_what_a_pull_request_misses(fields: Dict[str, Any], missing: List[str]) -> None:
    """Catches a pull request being called ready although one condition is open, or held up by a fault of main."""
    raw = _pull_request(**fields)
    assert ReadyRule.missing(parse_pr_snapshot(raw), raw["mergeable"]) == missing


def test_the_label_follows_the_state() -> None:
    """Catches a ready pull request without the label, a label that is no longer true, and one on a stacked pull request."""
    label = [{"name": "reviewed: opus"}, {"name": ReadyRule.LABEL}]
    github = FakeGitHub(
        _pull_request(7), _pull_request(8, labels=label, mergeable="CONFLICTING"), _pull_request(9, labels=label, baseRefName="branch-7"),
        _pull_request(10, labels=label),
    )

    result = next_pull_requests(github.client, dry_run=False)

    assert [entry["pr"] for entry in result["ready"]] == [7, 10]
    assert result["ready"][0]["after_it"] == [9]
    assert github.changes == ["POST 7/labels", "DELETE 8/labels/ready%20to%20merge", "DELETE 9/labels/ready%20to%20merge"]
    assert github.statuses == ["repos/FZJ-IEK3-VSA/HiSim/statuses/a target_url=https://github.com/o/r/actions/runs/5/job/2"], "7 shows its CI"


def test_the_label_waits_for_the_review_panel() -> None:
    """Catches a pull request called ready although the panel was asked and has not reviewed it."""
    names = ("reviewed: opus", "review: panel", ReadyRule.LABEL)
    github = FakeGitHub(_pull_request(7, labels=[{"name": name} for name in names]))

    assert not next_pull_requests(github.client, dry_run=False)["ready"]
    assert github.changes == ["DELETE 7/labels/ready%20to%20merge"]


@pytest.mark.parametrize("was_asked", [False, True], ids=["not asked yet", "round is over"])
def test_a_large_change_goes_to_the_panel_first(was_asked: bool) -> None:
    """Catches a pull request the owner can merge in the hour before the panel gets it, or never after the round."""
    github = FakeGitHub(_pull_request())
    github.files = json.dumps({"filename": "hisim/a.py", "status": "modified", "changes": 101})
    if was_asked:
        github.events = json.dumps({"event": "labeled", "label": {"name": "review: panel"}})

    result = next_pull_requests(github.client, dry_run=False)

    assert [entry["missing"] for entry in result["waiting"]] == ([] if was_asked else [[f"{ReadyRule.PANEL_NOT_ASKED}: 101 changed lines of Python in hisim/"]])
    assert github.changes == (["POST 7/labels"] if was_asked else [])


def test_an_unknown_conflict_keeps_no_label_that_is_wrong_anyway() -> None:
    """Catches a failed CI hidden behind GitHub's missing answer about conflicts."""
    label = [{"name": "reviewed: opus"}, {"name": ReadyRule.LABEL}]
    github = FakeGitHub(_pull_request(labels=label, mergeable="UNKNOWN", statusCheckRollup=[_check(conclusion="FAILURE")]))

    next_pull_requests(github.client, dry_run=False)

    assert github.changes == ["DELETE 7/labels/ready%20to%20merge"]


def test_an_unknown_conflict_changes_no_label() -> None:
    """Catches the label flickering while GitHub works out whether a pull request conflicts."""
    github = FakeGitHub(_pull_request(labels=[{"name": "reviewed: opus"}, {"name": ReadyRule.LABEL}], mergeable="UNKNOWN"))

    assert not next_pull_requests(github.client, dry_run=False)["label_changes"] and not github.changes


def test_a_dry_run_changes_no_label() -> None:
    """Catches a dry run that sets the label it only reports."""
    github = FakeGitHub(_pull_request())

    assert next_pull_requests(github.client, dry_run=True)["label_changes"] == ["#7: 'ready to merge' set"] and not github.changes
