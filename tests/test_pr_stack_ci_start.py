"""Tests of the command that starts the CI of the next pull requests (``scripts/pr_stack/ci_start.py``)."""

import json
import subprocess
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

import pytest

from scripts.pr_stack.__main__ import main
from scripts.pr_stack.checks import CI_WORKFLOWS, parse_pr_snapshot
from scripts.pr_stack.ci_start import CiClient, CiLoad, CiRule, CiStarter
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
        #: The unfinished runs by their status: number, the event that started each, branch and minutes since then.
        self.runs: Dict[str, List[Tuple[int, str, str, int]]] = {}
        #: The number of jobs that wait for a runner, by run, and the number of free runners.
        self.waiting_jobs: Dict[int, int] = {}
        self.free_runners = 5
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
            now = datetime.now(timezone.utc)
            out = "\n".join(
                json.dumps([number, event, branch, (now - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")])
                for number, event, branch, minutes in self.runs.get(path.split("status=")[1].split("&")[0], [])
            )
        elif "/jobs" in path:
            out = "\n".join("1" for _ in range(self.waiting_jobs.get(int(path.split("/")[-2]), 0)))
        elif "/actions/runners" in path:
            out = "\n".join("1" for _ in range(self.free_runners))
        elif "/files" in path:
            names = self.files.get(int(path.split("/")[-2]), ["hisim/a.py"])
            out = "\n".join(json.dumps({"filename": name, "status": "modified", "changes": 1}) for name in names)
        elif "/labels" in path:
            self.label_calls.append(f"{cmd[3]} {path.split('/issues/')[1]}")
        return subprocess.CompletedProcess(list(cmd), 0, out, "")

    def starter(self, dry_run: bool = False) -> CiStarter:
        """Return the command, looking at this repository."""
        return CiStarter(CiClient(repo="o/r", runner=self.answer), CiRule.MAXIMAL_BRANCHES, dry_run)


def test_the_lowest_one_starts_and_only_that_one() -> None:
    """Its jobs show only later, so nobody knows yet whether there is room for another."""
    repository = Repository(3)
    assert repository.starter().start_next()["started"] == 1
    assert repository.label_calls == ["POST 1/labels"]


def test_one_that_is_in_the_ci_is_passed_over() -> None:
    """Its last job may run for an hour while the other runners are free."""
    repository = Repository(3)
    repository.runs = {"in_progress": [(7, "pull_request", "branch-1", 60)]}
    result = repository.starter().start_next()
    assert (result["in_ci"], result["started"]) == (["branch-1"], 2)


NOW = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    ("load", "reason"),
    [
        (CiLoad(frozenset("ab"), NOW - timedelta(minutes=5), 0, 1), None),
        (CiLoad(frozenset(), None, 0, 48), None),
        (CiLoad(frozenset(), None, 0, 0), "every runner has a job"),
        (CiLoad(frozenset("a"), NOW - timedelta(minutes=60), 1, 9), "1 jobs wait for a runner"),
        (CiLoad(frozenset("a"), NOW - timedelta(minutes=4), 0, 9), "a run began less than 5 minutes ago and may not show all its jobs yet"),
        (CiLoad(frozenset("abc"), NOW - timedelta(minutes=60), 0, 9), "3 branches are in the CI"),
    ],
    ids=["room", "an idle CI", "no runner", "a waiting job", "a new run", "too many branches"],
)
def test_when_there_is_room(load: CiLoad, reason: Optional[str]) -> None:
    """Free runners alone are not enough, nor is an empty queue."""
    assert CiRule.no_room_because(load, maximal_branches=3, now=NOW) == reason


def test_the_load_is_that_of_the_whole_repository() -> None:
    """Jobs on ``main`` take runners as well, but ``main`` is no pull request; a run that changes its status meanwhile counts once."""
    repository = Repository(1)
    moving = (13, "workflow_dispatch", "b", 30)
    repository.runs = {
        "queued": [(11, "push", "main", 20), (12, "pull_request", "a", 40), moving], "in_progress": [moving],
        "pending": [(14, "schedule", "c", 50), (15, "workflow_dispatch", "main", 60)],
    }
    repository.waiting_jobs = {11: 2, 13: 4}
    load = CiClient(repo="o/r", runner=repository.answer).load()
    assert (load.branches, load.waiting_jobs, load.free_runners) == (frozenset("ab"), 6, 5)
    assert load.newest_run is not None
    assert timedelta(minutes=19) < datetime.now(timezone.utc) - load.newest_run < timedelta(minutes=22)


def test_without_room_no_pull_request_is_asked_for() -> None:
    """The look every 90 seconds costs one question while all runners are busy."""
    asked: List[str] = []

    def answer(cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
        """Note the question and answer that there is nothing."""
        asked.append(cmd[-1])
        return subprocess.CompletedProcess(list(cmd), 0, "", "")

    result = CiStarter(CiClient(repo="o/r", runner=answer), 6, dry_run=False).start_next()
    assert (result["started"], result["no_room"], len(asked)) == (None, "every runner has a job", 1)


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
    repository.runs = {"in_progress": [(7, "pull_request", "branch-1", 60)]}
    result = repository.starter().start_next()
    assert result["started"] == 3
    assert result["held"] == {reason: [2]}


def test_a_failure_holds_everything_above_it_but_not_another_stack() -> None:
    """The pull requests above hold the same fault. #4 stands on ``main`` by itself."""
    repository = Repository(4)
    repository.pull_requests[1]["statusCheckRollup"] = _checks("FAILURE")
    repository.pull_requests[4]["baseRefName"] = "main"
    starter = repository.starter()
    assert starter.start_next()["started"] == 4
    repository.runs = {"in_progress": [(7, "pull_request", "branch-4", 60)]}
    result = starter.start_next()
    assert result["started"] is None
    assert result["held"]["the CI of #1 below it failed"] == [2, 3]


def test_a_success_is_asked_for_once_and_a_new_commit_again() -> None:
    """A second look costs no question about a commit whose CI succeeded."""
    repository = Repository(1)
    repository.pull_requests[1]["statusCheckRollup"] = _checks("SUCCESS")
    starter = repository.starter()
    assert [starter.start_next()["started"], starter.start_next()["started"]] == [None, None]
    assert repository.looked_at == [1]
    repository.pull_requests[1].update(headRefOid="new", statusCheckRollup=[])
    assert starter.start_next()["started"] == 1


def test_a_ci_with_a_missing_workflow_runs_again() -> None:
    """Green jobs say nothing when the golden check never ran."""
    repository = Repository(1)
    repository.pull_requests[1]["statusCheckRollup"] = [check for check in _checks("SUCCESS") if check["workflowName"] != "golden-check"]
    assert repository.starter().start_next()["started"] == 1


def test_a_run_that_does_not_start_is_asked_for_once_per_commit() -> None:
    """The label does nothing when the last commit says ``[skip ci]``. The label must not be set again and again."""
    repository = Repository(1)
    starter = repository.starter()
    assert starter.start_next()["started"] == 1
    assert starter.start_next()["held"] == {CiRule.NOT_STARTED: [1]}


def test_a_label_that_is_set_is_taken_off_first() -> None:
    """Only setting it starts a run."""
    repository = Repository(1)
    repository.pull_requests[1]["labels"].append({"name": "run-ci"})
    repository.starter().start_next()
    assert repository.label_calls == ["DELETE 1/labels/run-ci", "POST 1/labels"]


def test_data_alone_waits_until_it_targets_main() -> None:
    """A price pull request in the stack has its local tests; the one that targets ``main`` gets the CI in any case."""
    repository = Repository(2)
    repository.files = {1: ["hisim/cost_database/a.json"], 2: ["hisim/cost_database/b.json"]}
    starter = repository.starter()
    assert starter.start_next()["started"] == 1
    repository.runs = {"in_progress": [(7, "pull_request", "branch-1", 60)]}
    result = starter.start_next()
    assert (result["started"], result["held"]) == (None, {CiRule.LOCAL_TESTS: [2]})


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
    monkeypatch.setattr("scripts.pr_stack.ci_start.CiClient", lambda repo: CiClient(repo=repo, runner=repository.answer))
    assert main(["ci", "--dry-run"]) == 0
    assert json.loads(capsys.readouterr().out)["started"] == 1
    assert not repository.label_calls


def test_old_runs_are_not_asked_for() -> None:
    """Some runs stay queued for good; without a limit of age they would stop every start."""
    asked: List[str] = []
    repository = Repository(1)

    def answer(cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
        """Note the question and answer it."""
        asked.append(cmd[-1])
        return repository.answer(cmd)

    CiClient(repo="o/r", runner=answer).load()
    about_runs = [question for question in asked if "/actions/runs?" in question]
    assert len(about_runs) == len(CiClient.UNFINISHED) and all("created=%3E20" in question for question in about_runs)
