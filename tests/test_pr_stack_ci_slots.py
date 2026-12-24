"""Tests of the command that starts the CI of the next pull requests (``scripts/pr_stack/ci_slots.py``)."""

import json
import subprocess
from typing import Any, Dict, List, Sequence, Set

import pytest

from scripts.pr_stack.__main__ import main
from scripts.pr_stack.checks import CI_WORKFLOWS, parse_pr_snapshot
from scripts.pr_stack.ci_slots import CiClient, CiRule, CiStarter
from scripts.pr_stack.panel import ChangedFile

pytestmark = pytest.mark.base


def _checks(conclusion: str) -> List[Dict[str, Any]]:
    """The checks of a finished CI."""
    return [
        {"name": f"job of {name}", "workflowName": name, "status": "COMPLETED", "conclusion": conclusion,
         "detailsUrl": "https://github.com/o/r/actions/runs/5/job/2"}
        for name in CI_WORKFLOWS
    ]


class Repository:
    """Answers the ``gh`` calls for a stack of reviewed pull requests #1, #2, ... without a CI run, #1 at the bottom."""

    def __init__(self, count: int) -> None:
        """Create the stack; #1 targets ``main`` and every other the branch of the one below."""
        self.pull_requests: Dict[int, Dict[str, Any]] = {
            number: {
                "number": number, "headRefName": f"branch-{number}", "baseRefName": f"branch-{number - 1}" if number > 1 else "main",
                "headRefOid": f"commit-{number}", "state": "OPEN", "isDraft": False, "labels": [{"name": "reviewed: opus"}],
                "statusCheckRollup": [], "mergeable": "MERGEABLE",
            }
            for number in range(1, count + 1)
        }
        self.files: Dict[int, List[str]] = {}
        #: The unfinished runs by their status: the event that started each, and its branch.
        self.runs: Dict[str, List[List[str]]] = {}
        self.label_calls: List[str] = []
        self.looked_at: List[int] = []

    def answer(self, cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
        """Answer one command like ``gh``."""
        path = next((part for part in cmd if part.startswith("repos/")), "")
        out = ""
        if cmd[1:3] == ["pr", "list"]:
            out = json.dumps([{key: value for key, value in item.items() if key != "statusCheckRollup"} for item in self.pull_requests.values()])
        elif cmd[1:3] == ["pr", "view"]:
            self.looked_at.append(int(cmd[3]))
            out = json.dumps(self.pull_requests[int(cmd[3])])
        elif cmd[1:3] == ["api", "graphql"]:  # the commit before a merge of main; there is none here
            out = json.dumps({"data": {"repository": {"object": {"messageHeadline": "x", "parents": {"nodes": []}, "statusCheckRollup": None}}}})
        elif "/actions/runs?status=" in path:
            out = "\n".join(json.dumps(run) for run in self.runs.get(path.split("status=")[1].split("&")[0], []))
        elif "/files" in path:
            names = self.files.get(int(path.split("/")[-2]), ["hisim/a.py"])
            out = "\n".join(json.dumps({"filename": name, "status": "modified", "changes": 1}) for name in names)
        elif "/labels" in path:
            self.label_calls.append(f"{cmd[3]} {path.split('/issues/')[1]}")
        return subprocess.CompletedProcess(list(cmd), 0, out, "")

    def starter(self, slots: int = 3, dry_run: bool = False) -> CiStarter:
        """Return the command, looking at this repository."""
        return CiStarter(CiClient(repo="o/r", runner=self.answer), slots, dry_run)


def test_the_lowest_ones_start_until_every_slot_is_taken() -> None:
    """Catches a command that starts too many, or one from the middle of the stack."""
    repository = Repository(5)
    repository.runs = {"in_progress": [["pull_request", "somebody-elses"]]}
    result = repository.starter().fill()
    assert (result["in_ci"], result["started"]) == (["somebody-elses"], [1, 2])
    assert repository.label_calls == ["POST 1/labels", "POST 2/labels"]


def test_no_free_slot_starts_and_asks_nothing() -> None:
    """With every slot taken it does not even look at the pull requests; two runs of one branch take one slot."""
    repository = Repository(2)
    repository.runs = {"queued": [["pull_request", "a"], ["workflow_dispatch", "b"]], "in_progress": [["pull_request", "a"]]}
    assert repository.starter(slots=2).fill()["started"] == []
    assert repository.looked_at == []
    assert repository.starter(slots=3).fill()["started"] == [1]


def test_runs_on_main_take_no_slot_and_a_push_takes_one() -> None:
    """The nightly run is not counted; a branch pushed a moment ago is, before GitHub lists its run."""
    repository = Repository(3)
    repository.runs = {"queued": [["workflow_dispatch", "main"], ["schedule", "main"], ["push", "x"]]}
    result = repository.starter(slots=2).fill(just_pushed=["branch-1"])
    assert (result["in_ci"], result["started"]) == (["branch-1"], [2])


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"isDraft": True}, "it is a draft"),
        ({"labels": []}, "no review"),
        ({"labels": [{"name": "reviewed: opus"}, {"name": "review: panel"}]}, "the review panel is not done"),
        ({"mergeable": "CONFLICTING"}, "conflicts with branch-1"),
    ],
)
def test_what_is_not_settled_waits_and_the_next_one_starts(change: Dict[str, Any], reason: str) -> None:
    """A CI run before the last change is wasted, and one GitHub does not start would hold the slot."""
    repository = Repository(3)
    repository.pull_requests[2].update(change)
    result = repository.starter().fill()
    assert result["started"] == [1, 3]
    assert result["held"] == {reason: [2]}


def test_a_failure_holds_everything_above_it_but_not_another_stack() -> None:
    """The pull requests above hold the same fault. #4 stands on ``main`` by itself."""
    repository = Repository(4)
    repository.pull_requests[1]["statusCheckRollup"] = _checks("FAILURE")
    repository.pull_requests[4]["baseRefName"] = "main"
    result = repository.starter().fill()
    assert result["started"] == [4]
    assert result["held"]["the CI of #1 below it failed"] == [2, 3]


def test_a_success_is_asked_for_once_and_a_new_commit_again() -> None:
    """A second look costs no question about a commit whose CI succeeded."""
    repository = Repository(1)
    repository.pull_requests[1]["statusCheckRollup"] = _checks("SUCCESS")
    starter = repository.starter()
    assert [starter.fill()["started"], starter.fill()["started"]] == [[], []]
    assert repository.looked_at == [1]
    repository.pull_requests[1].update(headRefOid="new", statusCheckRollup=[])
    assert starter.fill()["started"] == [1]


def test_a_ci_with_a_missing_workflow_runs_again() -> None:
    """Green jobs say nothing when the golden check never ran."""
    repository = Repository(1)
    repository.pull_requests[1]["statusCheckRollup"] = [check for check in _checks("SUCCESS") if check["workflowName"] != "golden-check"]
    assert repository.starter().fill()["started"] == [1]


def test_a_run_that_does_not_start_is_asked_for_once_per_commit() -> None:
    """GitHub ignores the label when the last commit says ``[skip ci]``. The label must not be set again and again."""
    repository = Repository(1)
    starter = repository.starter()
    assert starter.fill()["started"] == [1]
    assert starter.fill()["held"] == {CiRule.NOT_STARTED: [1]}


def test_a_label_that_is_set_is_taken_off_first() -> None:
    """Only setting it starts a run."""
    repository = Repository(1)
    repository.pull_requests[1]["labels"].append({"name": "run-ci"})
    repository.starter().fill()
    assert repository.label_calls == ["DELETE 1/labels/run-ci", "POST 1/labels"]


def test_data_alone_waits_until_it_targets_main() -> None:
    """A price pull request in the stack has its local tests; the one that targets ``main`` gets the CI in any case."""
    repository = Repository(2)
    repository.files = {1: ["hisim/cost_database/a.json"], 2: ["hisim/cost_database/b.json"]}
    result = repository.starter().fill()
    assert (result["started"], result["held"]) == ([1], {CiRule.LOCAL_TESTS: [2]})


@pytest.mark.parametrize(
    ("path", "needed"),
    [("hisim/a.py", True), ("scripts/a.py", True), (".github/workflows/tests.yml", True), ("tests/test_a.py", False), ("hisim/a.json", False), ("README.md", False)],
)
def test_which_files_need_the_ci(path: str, needed: bool) -> None:
    """The program and the CI do; data, texts and tests do not."""
    assert CiRule.needs_ci([ChangedFile("README.md", "modified", 1), ChangedFile(path, "modified", 1)]) is needed


def test_the_order_is_that_of_the_merges() -> None:
    """By the number of pull requests below, then by number; two that target each other end the count."""
    def pull_request(number: int, head: str, base: str) -> Any:
        """One open pull request."""
        return parse_pr_snapshot({"number": number, "headRefName": head, "baseRefName": base})

    listed = [pull_request(3, "c", "e"), pull_request(4, "d", "main"), pull_request(5, "e", "main"), pull_request(1, "x", "y"), pull_request(2, "y", "x")]
    assert [found.number for found in CiRule.lowest_first(listed)] == [4, 5, 1, 2, 3]


def test_a_dry_run_sets_no_label(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """The command line prints what it would start."""
    repository = Repository(2)
    monkeypatch.setattr("scripts.pr_stack.ci_slots.CiClient", lambda repo: CiClient(repo=repo, runner=repository.answer))
    assert main(["ci", "--dry-run", "--slots", "1"]) == 0
    assert json.loads(capsys.readouterr().out)["started"] == [1]
    assert repository.label_calls == []


def test_old_runs_are_not_asked_for() -> None:
    """GitHub keeps some runs queued for good; without a limit of age each would hold a slot."""
    asked: Set[str] = set()

    def answer(cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
        """Note the question and answer that there is no run."""
        asked.add(cmd[-1])
        return subprocess.CompletedProcess(list(cmd), 0, "", "")

    assert CiClient(repo="o/r", runner=answer).branches_in_ci() == set()
    assert len(asked) == len(CiClient.UNFINISHED) and all("created=%3E20" in question for question in asked)
