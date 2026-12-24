"""Tests of the command that starts the CI of the next pull requests (``scripts/pr_stack/ci_start.py``)."""

import json
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import pytest

from scripts.pr_stack.__main__ import main
from scripts.pr_stack.checks import CI_WORKFLOWS, PANTS_WORKFLOWS, parse_pr_snapshot
from scripts.pr_stack.checkout import Checkout, Update
from scripts.pr_stack.ci_start import CiClient, CiLoad, CiRule, CiStarter
from scripts.pr_stack.panel import ChangedFile

pytestmark = pytest.mark.base


def _checks(conclusion: str) -> List[Dict[str, Any]]:
    """The checks of a finished CI."""
    return [
        {"name": f"job of {name}", "workflowName": name, "status": "COMPLETED", "conclusion": conclusion,
         "detailsUrl": "https://github.com/o/r/actions/runs/5/job/2"}
        for name in (*CI_WORKFLOWS, *PANTS_WORKFLOWS)
    ]


class UpToDate(Checkout):
    """A clone in which every pull request holds the one below it, so that nothing is merged or pushed."""

    def __init__(self) -> None:
        """Take any folder; git is never called."""
        super().__init__(Path())

    def git(self, *args: str, allowed: Sequence[int] = (0,)) -> subprocess.CompletedProcess[str]:
        """Answer the fetch."""
        assert args[0] == "fetch"
        return subprocess.CompletedProcess(list(args), 0, "", "")

    def merge_below(self, below_head: str, head: str, below_number: int, keeps_ci: bool) -> Optional[Update]:
        """Find nothing to merge."""
        return None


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
        #: The workflows started by hand, as file and branch.
        self.started: List[str] = []
        #: The Pants workflows started by hand that GitHub knows of, by commit: name and conclusion, ``None`` while one runs.
        self.by_hand: Dict[str, List[Tuple[str, Optional[str]]]] = {}
        #: The questions that fail: the first word of the path or command that differs from the others.
        self.failing: List[str] = []
        self.changed_lines = 1

    def answer(self, cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
        """Answer one command like ``gh``."""
        path = next((part for part in cmd if part.startswith("repos/")), "")
        out = ""
        if any(part in " ".join(cmd) for part in self.failing):
            return subprocess.CompletedProcess(list(cmd), 1, "", "error connecting to api.github.com")
        if cmd[1:3] == ["pr", "list"]:
            out = json.dumps([{key: value for key, value in item.items() if key != "statusCheckRollup"} for item in self.pull_requests.values()])
        elif cmd[1:3] == ["pr", "view"]:
            self.looked_at.append(int(cmd[3]))
            out = json.dumps(self.pull_requests[int(cmd[3])])
        elif cmd[1:3] == ["workflow", "run"]:
            assert cmd[-1] == "scope=changed"
            self.started.append(f"{cmd[3]} {cmd[cmd.index('--ref') + 1]}")
        elif cmd[1:3] == ["api", "graphql"]:  # the commit before a merge of main; there is none here
            out = json.dumps({"data": {"repository": {"object": {"messageHeadline": "x", "parents": {"nodes": []}, "statusCheckRollup": None}}}})
        elif "/actions/runs?head_sha=" in path:
            assert "event=workflow_dispatch" in path
            out = json.dumps([
                {"id": 9, "name": name, "status": "completed" if conclusion else "in_progress", "conclusion": conclusion, "html_url": "https://x"}
                for name, conclusion in self.by_hand.get(path.split("head_sha=")[1].split("&")[0], [])
            ])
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
            out = "\n".join(json.dumps({"filename": name, "status": "modified", "changes": self.changed_lines}) for name in names)
        elif "/labels" in path:
            self.label_calls.append(f"{cmd[3]} {path.split('/issues/')[1]}")
        return subprocess.CompletedProcess(list(cmd), 0, out, "")

    def starter(self, dry_run: bool = False) -> CiStarter:
        """Return the command, looking at this repository."""
        return CiStarter(CiClient(repo="o/r", runner=self.answer), UpToDate(), CiRule.MAXIMAL_BRANCHES, dry_run)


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
        (CiLoad(frozenset("ab"), NOW - timedelta(minutes=2), 0, 1), None),
        (CiLoad(frozenset(), None, 0, 48), None),
        (CiLoad(frozenset(), None, 0, 0), "every runner has a job"),
        (CiLoad(frozenset("a"), NOW - timedelta(minutes=60), 1, 9), "1 jobs wait for a runner"),
        (CiLoad(frozenset("a"), NOW - timedelta(minutes=1), 0, 9), "a run began less than 2 minutes ago and may not show all its jobs yet"),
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

    result = CiStarter(CiClient(repo="o/r", runner=answer), UpToDate(), 6, dry_run=False).start_next()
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
    assert result["held"] == {CiRule.RUNNING: [1], reason: [2]}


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
    repository.pull_requests[1]["statusCheckRollup"] = _checks("SKIPPED")
    assert starter.start_next()["held"] == {CiRule.NOT_STARTED: [1]}


def test_a_label_that_is_set_is_taken_off_first() -> None:
    """Only setting it starts a run."""
    repository = Repository(1)
    repository.pull_requests[1]["labels"].append({"name": "run-ci"})
    repository.starter().start_next()
    assert repository.label_calls == ["DELETE 1/labels/run-ci", "POST 1/labels"]


def test_data_alone_waits_until_it_is_one_of_the_next_in_line(monkeypatch: pytest.MonkeyPatch) -> None:
    """A price pull request in the stack has its local tests; the lowest ones get the CI in any case."""
    monkeypatch.setattr(CiRule, "MAXIMAL_AHEAD", 1)
    repository = Repository(4)
    repository.files = {number: ["hisim/cost_database/a.json"] for number in repository.pull_requests}
    starter = repository.starter()
    assert starter.start_next()["started"] == 1
    repository.runs = {"in_progress": [(7, "pull_request", "branch-1", 60)]}
    assert starter.start_next()["started"] == 2
    repository.runs["in_progress"].append((8, "pull_request", "branch-2", 60))
    result = starter.start_next()
    assert (result["started"], result["held"]) == (None, {CiRule.RUNNING: [1, 2], CiRule.LOCAL_TESTS: [3, 4]})
    looks = len(repository.looked_at)
    starter.start_next()
    assert repository.looked_at[looks:] == [1, 2], "#3 and #4 have not changed"
    del repository.pull_requests[1]
    repository.pull_requests[2]["baseRefName"] = "main"
    assert starter.start_next()["started"] == 3, "it is the next in line now"


@pytest.mark.parametrize(
    ("path", "needed"),
    [("hisim/a.py", True), ("scripts/a.py", True), (".github/workflows/tests.yml", True), ("tests/test_a.py", False), ("hisim/a.json", False), ("README.md", False),
     ("pyproject.toml", True), ("Dockerfile.test", True), ("tests/BUILD", True), ("energy_systems/a.yaml", True), (".github/notes.md", False)],
)
def test_which_files_need_the_ci(path: str, needed: bool) -> None:
    """The program, its inputs, the build and the CI do; data, texts and tests do not."""
    assert CiRule.needs_ci([ChangedFile("README.md", "modified", 1), ChangedFile(path, "modified", 1)]) is needed


def test_the_order_is_that_of_the_merges() -> None:
    """By the number of pull requests below, then by number; two that target each other end the count."""
    def pull_request(number: int, head: str, base: str) -> Any:
        """One open pull request."""
        return parse_pr_snapshot({"number": number, "headRefName": head, "baseRefName": base})

    listed = [pull_request(3, "c", "e"), pull_request(4, "d", "main"), pull_request(5, "e", "main"), pull_request(1, "x", "y"), pull_request(2, "y", "x")]
    assert [found.number for found in CiRule.lowest_first(listed)] == [4, 5, 1, 2, 3]


def test_a_dry_run_shows_every_start_and_sets_no_label(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """The command line prints the whole order, not only the first one, also while there is no room."""
    repository = Repository(6)
    for number in (2, 3, 6):
        repository.pull_requests[number]["labels"] = []
    for number in (5, 6):
        repository.pull_requests[number]["baseRefName"] = "main"
    repository.free_runners = 0
    monkeypatch.setattr("scripts.pr_stack.ci_start.CiClient", lambda repo: CiClient(repo=repo, runner=repository.answer))
    monkeypatch.setattr("scripts.pr_stack.ci_start.Checkout", lambda _root: UpToDate())
    assert main(["ci", "--dry-run"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "No CI starts now: every runner has a job.", "",
        "Stack of 4, in merge order:", "   #1: start 1: the CI", "   #2 #3: no review", "   #4: start 3: the CI", "",
        "On their own:", "   #5: start 2: the CI", "   #6: no review",
    ]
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


def test_a_running_ci_is_not_started_again() -> None:
    """The listing of runs leaves out a run that was repeated a day after it was created; its checks still show it."""
    repository = Repository(1)
    repository.pull_requests[1]["statusCheckRollup"] = [{**check, "status": "IN_PROGRESS", "conclusion": ""} for check in _checks("")]
    result = repository.starter().start_next()
    assert (result["started"], result["held"], repository.label_calls) == (None, {CiRule.RUNNING: [1]}, [])


def test_the_review_panel_is_asked_before_the_ci() -> None:
    """Its findings lead to changes, and these need another run. The command asks the panel itself."""
    repository = Repository(1)
    repository.changed_lines = 500
    result = repository.starter().start_next()
    assert (result["started"], result["held"], repository.label_calls) == (None, {CiRule.PANEL_FIRST: [1]}, ["POST 1/labels"])


def test_a_label_that_could_not_be_set_is_tried_again() -> None:
    """After a dropped connection the commit must not count as one whose CI was asked for."""
    repository = Repository(1)
    starter = repository.starter()
    repository.failing = ["-X POST"]
    with pytest.raises(RuntimeError):
        starter.start_next()
    repository.failing = []
    assert starter.start_next()["started"] == 1


def test_one_failed_question_does_not_discard_the_others() -> None:
    """A look asks about a hundred pull requests; the one without an answer waits for the next look."""
    repository = Repository(3)
    repository.failing = ["pr view 1 "]
    result = repository.starter().start_next()
    assert (result["started"], result["held"]) == (2, {CiRule.NO_ANSWER: [1]})


@pytest.mark.parametrize(
    "change", [{"labels": [{"name": "reviewed: opus"}, {"name": "review: panel"}]}, {"isDraft": True}], ids=["with the panel", "a draft"]
)
def test_a_failure_counts_whatever_else_the_pull_request_waits_for(change: Dict[str, Any]) -> None:
    """The one above holds the fault in any case."""
    repository = Repository(2)
    repository.pull_requests[1].update(change, statusCheckRollup=_checks("FAILURE"))
    result = repository.starter().start_next()
    assert result["started"] is None and result["held"][CiRule.BELOW_FAILED.format(number=1)] == [2]


def test_a_success_above_a_failure_lifts_the_hold() -> None:
    """The fault of #1 is corrected in #2, so #3 does not hold it."""
    repository = Repository(3)
    repository.pull_requests[1]["statusCheckRollup"] = _checks("FAILURE")
    repository.pull_requests[2]["statusCheckRollup"] = _checks("SUCCESS")
    assert repository.starter().start_next()["started"] == 3


def test_a_pull_request_from_before_pants_gets_only_the_pants_workflows() -> None:
    """Its CI succeeded, so nothing else runs again. The checks of a run by hand are found by the commit."""
    repository = Repository(2)
    repository.pull_requests[1]["statusCheckRollup"] = _checks("SUCCESS")
    repository.pull_requests[2]["statusCheckRollup"] = [check for check in _checks("SUCCESS") if check["workflowName"] in CI_WORKFLOWS]
    starter = repository.starter()

    result = starter.start_next()

    assert (result["started"], result["workflows"]) == (2, ["tests-pants.yml", "golden-year-in-pants.yml"])
    assert repository.started == ["tests-pants.yml branch-2", "golden-year-in-pants.yml branch-2"] and not repository.label_calls
    assert starter.start_next()["held"] == {CiRule.SUCCEEDED: [1], CiRule.NOT_STARTED: [2]}

    repository.by_hand = {"commit-2": [("tests (pants)", "success"), ("golden-year-in-pants", None)]}
    assert starter.start_next()["held"] == {CiRule.SUCCEEDED: [1], CiRule.RUNNING: [2]}
    repository.by_hand = {"commit-2": [("tests (pants)", "success"), ("golden-year-in-pants", "failure")]}
    assert starter.start_next()["held"]["its CI failed: golden-year-in-pants"] == [2]
    repository.by_hand = {"commit-2": [("tests (pants)", "success"), ("golden-year-in-pants", "success")]}
    assert starter.start_next()["held"] == {CiRule.SUCCEEDED: [1, 2]}


def test_how_far_ahead_the_pants_workflows_run() -> None:
    """The next five do. Those above wait, and nothing runs above one that is not settled."""
    repository = Repository(9)
    for item in repository.pull_requests.values():
        item["statusCheckRollup"] = [check for check in _checks("SUCCESS") if check["workflowName"] in CI_WORKFLOWS]
    assert repository.starter(dry_run=True).plan().splitlines()[3:] == [
        *(f"   #{number}: start {number}: the Pants workflows" for number in range(1, 7)), f"   #7 #8 #9: {CiRule.PANTS_LATER}",
    ]
    repository.pull_requests[3]["labels"] = []
    result = repository.starter(dry_run=True).plan()
    assert f"   #3: no review\n   #4 #5 #6 #7 #8 #9: {CiRule.PANTS_LATER}" in result


def test_one_that_moves_up_gets_its_run() -> None:
    """The command remembers why it passed over #7, but only until #1 is merged."""
    repository = Repository(7)
    for item in repository.pull_requests.values():
        item["statusCheckRollup"] = _checks("SUCCESS")
    repository.pull_requests[7]["statusCheckRollup"] = _checks("SUCCESS")[:len(CI_WORKFLOWS)]
    starter = repository.starter()
    assert starter.start_next()["held"][CiRule.PANTS_LATER] == [7]
    del repository.pull_requests[1]
    repository.pull_requests[2]["baseRefName"] = "main"
    assert starter.start_next()["started"] == 7
