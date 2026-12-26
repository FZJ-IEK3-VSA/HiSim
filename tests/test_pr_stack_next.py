"""Tests of the command that says which pull request can be merged next (``scripts/pr_stack/next_up.py``)."""

import json
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple

import pytest

from scripts.pr_stack.checkout import Checkout, RealConflict
from scripts.pr_stack.checks import CI_WORKFLOWS, PANTS_WORKFLOWS, parse_pr_snapshot
from scripts.pr_stack.next_up import NextClient, ReadyRule, next_pull_requests

pytestmark = pytest.mark.base


def _check(workflow: str = "quality", conclusion: str = "SUCCESS", status: str = "COMPLETED", run: int = 5) -> Dict[str, Any]:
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


def _only_what_is_asked_for(cmd: Sequence[str], item: Dict[str, Any]) -> Dict[str, Any]:
    """Return the fields a ``gh`` command names after ``--json``."""
    fields = cmd[cmd.index("--json") + 1].split(",")
    return {name: value for name, value in item.items() if name in fields}


class Clone(Checkout):
    """A clone in which ``main`` changed some files of every pull request since, or none."""

    def __init__(self, *both: str) -> None:
        """Hold these files; git is never called."""
        super().__init__(Path())
        self.both = both

    def git(self, *args: str, allowed: Sequence[int] = (0,)) -> subprocess.CompletedProcess[str]:
        """Answer the fetch."""
        assert args[0] == "fetch"
        return subprocess.CompletedProcess(list(args), 0, "", "")

    def contains(self, commit: str, ancestor: str) -> bool:
        """Find that no pull request was merged that this one was built on."""
        return True

    def changed_by_main_too(self, head: str) -> Tuple[str, ...]:
        """Return the files, or the conflict in them."""
        if self.both == ("conflict",):
            raise RealConflict("a.py")
        return self.both


class FakeGitHub:
    """Answers the ``gh`` calls of :class:`NextClient` and records the label changes."""

    def __init__(self, *pull_requests: Dict[str, Any]) -> None:
        """Hold the open pull requests."""
        self.pull_requests = {item["number"]: item for item in pull_requests}
        self.changes: List[str] = []
        self.statuses: List[str] = []
        #: The Pants workflows started by hand: name, conclusion and number.
        self.by_hand: List[Tuple[str, str, int]] = []
        #: What the panel's rule asks about: the changed files and the label events of every pull request, one JSON per line.
        self.files = self.events = ""
        self.client = NextClient(runner=self.answer)
        self.client.SECONDS_BETWEEN_ATTEMPTS = 0.0  # type: ignore[misc]

    def answer(self, cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
        """Answer one command like ``gh``."""
        out = ""
        if cmd[1:3] == ["pr", "list"]:
            out = json.dumps([_only_what_is_asked_for(cmd, item) for item in self.pull_requests.values()])
        elif cmd[1:3] == ["pr", "view"]:
            out = json.dumps(_only_what_is_asked_for(cmd, self.pull_requests[int(cmd[3])]))
        elif "--paginate" in cmd:
            out = self.files if "/files" in cmd[-1] else self.events
        elif "graphql" in cmd:
            out = json.dumps({"data": {"repository": {"object": {"messageHeadline": "x", "parents": {"nodes": []}, "statusCheckRollup": None}}}})
        elif "/statuses/" in " ".join(cmd):
            self.statuses.append(f"{cmd[4]} {cmd[6]} {cmd[-1]}")
        elif "/actions/runs?" in cmd[-1]:
            out = json.dumps([
                {"id": number, "name": name, "status": "completed", "conclusion": result, "html_url": "https://x"} for name, result, number in self.by_hand
            ])
        elif cmd[1] == "api":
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
        ({"statusCheckRollup": [*_green("quality"), _check(conclusion="SKIPPED")]}, ["did not run: quality"]),
        ({"statusCheckRollup": _green("tests (pants)")}, ["did not run: tests (pants)"]),
        ({"statusCheckRollup": [*_green(), _check("tests", "SKIPPED")]}, []),
        ({"statusCheckRollup": [*_green(), _check("tests", "FAILURE")]}, ["CI failed: tests job"]),
        ({"statusCheckRollup": [*_green(), _check("tests", "", "IN_PROGRESS")]}, ["CI is running"]),
        ({"statusCheckRollup": [*_green(), _check("nightly-status", "FAILURE")]}, []),
        ({"statusCheckRollup": [*_green(), _check(conclusion="FAILURE", run=4)]}, []),
        ({"statusCheckRollup": [*_green(), _check(conclusion="FAILURE", run=6)]}, ["CI failed: quality job"]),
        ({"statusCheckRollup": [*_green(), _check(conclusion="CANCELLED", run=6), _check(conclusion="SKIPPED", run=7)]}, []),
        ({"statusCheckRollup": [*_green(), {"__typename": "StatusContext", "context": "old", "state": "SUCCESS"}]}, []),
        ({"statusCheckRollup": [*_green(), {"__typename": "StatusContext", "context": "old", "state": "PENDING"}]}, ["CI is running"]),
        ({"statusCheckRollup": [*_green(), {"__typename": "StatusContext", "context": "old", "state": "ERROR"}]}, ["CI failed: old"]),
        ({"mergeable": "CONFLICTING"}, ["conflicts with main"]),
        ({"body": "The message ends in `[Skip CI]`."}, [ReadyRule.TEXT_STOPS_CI]),
        ({"title": "Texts [ci skip]"}, [ReadyRule.TEXT_STOPS_CI]),
        ({"mergeable": "UNKNOWN"}, ["GitHub has not worked out yet whether it conflicts"]),
    ],
    ids=["ready", "draft", "not reviewed", "only the panel", "panel not done", "failed", "running", "skipped", "quality skipped", "no Pants tests",
         "without the old tests", "old tests failed", "old tests run",
         "nightly failed",
         "older failure", "newer failure", "idle runs after it", "commit status", "waiting commit status", "commit status in error", "conflict",
         "marker in the text", "marker in the title", "unknown"],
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

    result = next_pull_requests(github.client, Clone(), dry_run=False)

    assert [entry["pr"] for entry in result["ready"]] == [7, 10]
    assert result["ready"][0]["after_it"] == [9]
    assert github.changes == ["POST 7/labels", "DELETE 8/labels/ready%20to%20merge", "DELETE 9/labels/ready%20to%20merge"]
    assert len(github.statuses) == 2, "the two that are ready show their CI result"


def test_the_label_waits_for_the_review_panel() -> None:
    """Catches a pull request called ready although the panel was asked and has not reviewed it."""
    names = ("reviewed: opus", "review: panel", ReadyRule.LABEL)
    github = FakeGitHub(_pull_request(7, labels=[{"name": name} for name in names]))

    assert not next_pull_requests(github.client, Clone(), dry_run=False)["ready"]
    assert github.changes == ["DELETE 7/labels/ready%20to%20merge"]


@pytest.mark.parametrize("was_asked", [False, True], ids=["not asked yet", "round is over"])
def test_a_large_change_goes_to_the_panel_first(was_asked: bool) -> None:
    """Catches a pull request the owner can merge in the hour before the panel gets it, or never after the round."""
    github = FakeGitHub(_pull_request())
    github.files = json.dumps({"filename": "hisim/a.py", "status": "modified", "changes": 101})
    if was_asked:
        github.events = json.dumps({"event": "labeled", "label": {"name": "review: panel"}})

    result = next_pull_requests(github.client, Clone(), dry_run=False)

    assert [entry["missing"] for entry in result["waiting"]] == ([] if was_asked else [[f"{ReadyRule.PANEL_NOT_ASKED}: 101 changed lines of Python in hisim/"]])
    assert github.changes == (["POST 7/labels"] if was_asked else [])


def test_an_unknown_conflict_keeps_no_label_that_is_wrong_anyway() -> None:
    """Catches a failed CI hidden behind GitHub's missing answer about conflicts."""
    label = [{"name": "reviewed: opus"}, {"name": ReadyRule.LABEL}]
    github = FakeGitHub(_pull_request(labels=label, mergeable="UNKNOWN", statusCheckRollup=[_check(conclusion="FAILURE")]))

    next_pull_requests(github.client, Clone(), dry_run=False)

    assert github.changes == ["DELETE 7/labels/ready%20to%20merge"]


def test_an_unknown_conflict_changes_no_label() -> None:
    """Catches the label flickering while GitHub works out whether a pull request conflicts."""
    github = FakeGitHub(_pull_request(labels=[{"name": "reviewed: opus"}, {"name": ReadyRule.LABEL}], mergeable="UNKNOWN"))

    assert not next_pull_requests(github.client, Clone(), dry_run=False)["label_changes"] and not github.changes


def test_a_dry_run_changes_no_label() -> None:
    """Catches a dry run that sets the label it only reports."""
    github = FakeGitHub(_pull_request())

    assert next_pull_requests(github.client, Clone(), dry_run=True)["label_changes"] == ["#7: 'ready to merge' set"] and not github.changes


@pytest.mark.parametrize(
    ("both", "missing"), [(("hisim/a.py",), f"{ReadyRule.MAIN_CHANGED}hisim/a.py"), (("conflict",), "conflicts with main")], ids=["the same file", "the same lines"]
)
def test_what_main_changed_too_has_to_be_tested(both: Tuple[str, ...], missing: str) -> None:
    """Catches a merge whose files nobody tested together, although the CI of the pull request succeeded."""
    github = FakeGitHub(_pull_request())

    assert next_pull_requests(github.client, Clone(*both), dry_run=False)["waiting"][0]["missing"] == [missing]
    assert not github.changes


def test_the_ci_result_is_shown_where_github_does_not_list_it() -> None:
    """The Pants tests of #7 were started by hand, and the link leads to them. It carries the label already, since an earlier try to show the result failed."""
    label = [{"name": "reviewed: opus"}, {"name": ReadyRule.LABEL}]
    github = FakeGitHub(_pull_request(7, labels=label, statusCheckRollup=_green("tests (pants)")))
    github.by_hand = [("tests (pants)", "success", 9)]

    next_pull_requests(github.client, Clone(), dry_run=True)
    assert not github.statuses
    next_pull_requests(github.client, Clone(), dry_run=False)
    assert github.statuses == ["repos/FZJ-IEK3-VSA/HiSim/statuses/a state=success target_url=https://x"]

    github.pull_requests[7]["statusCheckRollup"].append({"__typename": "StatusContext", "context": "CI of this content", "state": "SUCCESS"})
    next_pull_requests(github.client, Clone(), dry_run=False)
    assert len(github.statuses) == 1 and not github.changes


def test_the_ci_result_is_shown_before_the_label_hides_it() -> None:
    """Every successful run of #7 is listed now. The label starts each workflow again, and its skipped jobs take their place."""
    github = FakeGitHub(_pull_request(7, labels=[{"name": "reviewed: opus"}]))
    result = next_pull_requests(github.client, Clone(), dry_run=False)
    assert result["label_changes"] and len(github.statuses) == 1


def test_a_later_failure_by_hand_counts() -> None:
    """The pull request's own Pants run had succeeded; a newer one on the same commit did not."""
    github = FakeGitHub(_pull_request())
    github.by_hand = [("tests (pants)", "failure", 9)]
    assert next_pull_requests(github.client, Clone(), dry_run=False)["waiting"][0]["missing"] == ["CI failed: tests (pants)"]
    github.by_hand = [("tests (pants)", "failure", 4)]
    assert next_pull_requests(github.client, Clone(), dry_run=False)["ready"]


def test_nothing_comes_after_a_pull_request_of_a_fork() -> None:
    """Its branch may be called ``main`` like the one the others target."""
    github = FakeGitHub(_pull_request(7, headRefName="main", isCrossRepository=True), _pull_request(8))
    assert [entry["after_it"] for entry in next_pull_requests(github.client, Clone(), dry_run=True)["ready"]] == [[], []]


def test_a_text_that_stops_the_ci_of_main_takes_the_label_off() -> None:
    """The owner may write it after the label was set."""
    label = [{"name": "reviewed: opus"}, {"name": ReadyRule.LABEL}]
    github = FakeGitHub(_pull_request(labels=label, title="Texts", body="It ends in `[skip ci]`."))
    assert next_pull_requests(github.client, Clone(), dry_run=False)["waiting"][0]["missing"] == [ReadyRule.TEXT_STOPS_CI]
    assert github.changes == ["DELETE 7/labels/ready%20to%20merge"]


@pytest.mark.parametrize(
    "fields", [{"isDraft": True}, {"labels": []}, {"labels": [{"name": "reviewed: opus"}, {"name": "review: panel"}]}], ids=["draft", "not reviewed", "with the panel"]
)
def test_the_checks_of_one_that_waits_for_a_review_are_not_asked_for(fields: Dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    """``follow`` looks twice a minute. A label set too early is taken off all the same."""
    raw = _pull_request(**fields)
    raw["labels"] = [*raw["labels"], {"name": ReadyRule.LABEL}]
    github = FakeGitHub(raw)
    monkeypatch.setattr(github.client, "with_checks", lambda _number: pytest.fail("GitHub was asked for the checks"))
    result = next_pull_requests(github.client, Clone(), dry_run=False, in_detail=False)
    assert not result["ready"] and result["waiting"][0]["missing"] == ReadyRule.missing_reviews(parse_pr_snapshot(raw))
    assert github.changes == ["DELETE 7/labels/ready%20to%20merge"]
