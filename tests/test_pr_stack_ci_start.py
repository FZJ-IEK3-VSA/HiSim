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
        self.fetches = 0

    def git(self, *args: str, allowed: Sequence[int] = (0,)) -> subprocess.CompletedProcess[str]:
        """Answer the fetch."""
        assert args[0] == "fetch"
        self.fetches += 1
        return subprocess.CompletedProcess(list(args), 0, "", "")

    def merge_below(self, below_head: str, head: str, below_number: int, keeps_ci: bool) -> Optional[Update]:
        """Find nothing to merge."""
        return None

    def contains(self, commit: str, ancestor: str) -> bool:
        """Find that every pull request to ``main`` holds it."""
        return True

    def changed_by_main_too(self, head: str) -> Tuple[str, ...]:
        """Find nothing ``main`` changed as well."""
        return ()

    def has_file(self, commit: str, file: str) -> bool:
        """Find every workflow."""
        return True

    def on_a_commit_with_ci(self, head: str) -> Optional[Update]:
        """Find that the last commit lets the CI start."""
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
        #: What GitHub answers when it refuses to start a workflow, by branch.
        self.refusals: Dict[str, str] = {}
        #: The number of the runs started by hand.
        self.number_by_hand = 9

    def answer(self, cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
        """Answer one command like ``gh``."""
        path = next((part for part in cmd if part.startswith("repos/")), "")
        out = ""
        if any(part in " ".join(cmd) for part in self.failing):
            return subprocess.CompletedProcess(list(cmd), 1, "", "error connecting to api.github.com")
        if cmd[1:3] == ["pr", "list"]:
            fields = cmd[cmd.index("--json") + 1].split(",")
            out = json.dumps([{key: value for key, value in item.items() if key in fields} for item in self.pull_requests.values()])
        elif cmd[1:3] == ["pr", "view"]:
            self.looked_at.append(int(cmd[3]))
            out = json.dumps(self.pull_requests[int(cmd[3])])
        elif cmd[1:3] == ["workflow", "run"]:
            assert cmd[-1] == "scope=changed"
            branch = cmd[cmd.index("--ref") + 1]
            if branch in self.refusals:
                return subprocess.CompletedProcess(list(cmd), 1, "", self.refusals[branch])
            self.started.append(f"{cmd[3]} {branch}")
        elif cmd[1:3] == ["api", "graphql"]:  # the commit before a merge of main; there is none here
            out = json.dumps({"data": {"repository": {"object": {"messageHeadline": "x", "parents": {"nodes": []}, "statusCheckRollup": None}}}})
        elif "/actions/runs?head_sha=" in path:
            assert "event=workflow_dispatch" in path
            out = json.dumps([
                {"id": self.number_by_hand, "name": name, "status": "completed" if conclusion else "in_progress", "conclusion": conclusion, "html_url": "https://x"}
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


def test_data_alone_waits_until_everything_below_it_is_tested() -> None:
    """A price pull request above unsettled ones has its local tests; the next in line get the CI in any case."""
    repository = Repository(4)
    repository.pull_requests[2]["labels"] = []
    repository.files = {number: ["hisim/cost_database/a.json"] for number in repository.pull_requests}
    starter = repository.starter()
    assert starter.start_next()["started"] == 1
    repository.runs = {"in_progress": [(7, "pull_request", "branch-1", 60)]}
    result = starter.start_next()
    assert (result["started"], result["held"]) == (None, {CiRule.RUNNING: [1], "no review": [2], CiRule.LOCAL_TESTS: [3, 4]})
    looks = len(repository.looked_at)
    starter.start_next()
    assert repository.looked_at[looks:] == [1, 2], "#3 and #4 have not changed"
    repository.pull_requests[2].update(labels=[{"name": "reviewed: opus"}], statusCheckRollup=_checks("SUCCESS"))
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


def test_how_far_up_the_pants_workflows_run() -> None:
    """Up the whole stack, but not above one that is not settled."""
    repository = Repository(9)
    for item in repository.pull_requests.values():
        item["statusCheckRollup"] = [check for check in _checks("SUCCESS") if check["workflowName"] in CI_WORKFLOWS]
    assert repository.starter(dry_run=True).plan().splitlines()[3:] == [f"   #{number}: start {number}: the Pants workflows" for number in range(1, 10)]
    repository.pull_requests[3]["labels"] = []
    result = repository.starter(dry_run=True).plan()
    assert f"   #3: no review\n   #4 #5 #6 #7 #8 #9: {CiRule.PANTS_LATER}" in result


def test_one_above_an_unsettled_one_gets_its_run_later() -> None:
    """The command remembers why it passed over #7, but only until #6 is reviewed."""
    repository = Repository(7)
    for item in repository.pull_requests.values():
        item["statusCheckRollup"] = _checks("SUCCESS")
    repository.pull_requests[7]["statusCheckRollup"] = _checks("SUCCESS")[:len(CI_WORKFLOWS)]
    repository.pull_requests[6]["labels"] = []
    starter = repository.starter()
    assert starter.start_next()["held"][CiRule.PANTS_LATER] == [7]
    repository.pull_requests[6]["labels"] = [{"name": "reviewed: opus"}]
    assert starter.start_next()["started"] == 7


WITHOUT_PANTS = _checks("SUCCESS")[:len(CI_WORKFLOWS)]


def test_a_refused_start_holds_only_this_pull_request() -> None:
    """#1 lacks the workflow file. It is not asked for again on this commit, #2 beside it starts, and #3 above #1 waits."""
    repository = Repository(3)
    repository.pull_requests[2]["baseRefName"] = "main"
    repository.pull_requests[3]["baseRefName"] = "branch-1"
    for item in repository.pull_requests.values():
        item["statusCheckRollup"] = WITHOUT_PANTS
    repository.refusals = {"branch-1": "could not create workflow dispatch event: HTTP 422: Workflow does not exist"}
    starter = repository.starter()

    result = starter.start_next()

    refused = CiRule.REFUSED + repository.refusals["branch-1"]
    assert (result["started"], result["held"]) == (2, {refused: [1]})
    repository.pull_requests[2]["statusCheckRollup"] = _checks("SUCCESS")
    repository.refusals = {}
    assert starter.start_next()["held"] == {refused: [1], CiRule.SUCCEEDED: [2], CiRule.PANTS_LATER: [3]}
    assert CiRule.needs_a_person(refused)
    names: List[Tuple[str, Optional[str]]] = [(name, "success") for name in PANTS_WORKFLOWS]
    repository.by_hand = {"commit-1": names, "commit-3": names}
    assert starter.start_next()["held"] == {CiRule.SUCCEEDED: [1, 2, 3]}, "somebody started them by hand"


@pytest.mark.parametrize(
    ("failure", "reason"),
    [("a\nHTTP 404: Not Found\n", CiRule.REFUSED + "HTTP 404: Not Found"), (" ! [rejected] a -> b (stale info)", CiRule.MOVED),
     (" ! [remote rejected] a -> b (protected)", CiRule.REFUSED + "! [remote rejected] a -> b (protected)"), ("HTTP 502", None), ("HTTP 403: rate limit", None)],
)
def test_which_failures_concern_one_pull_request(failure: str, reason: Optional[str]) -> None:
    """An outage concerns all of them, and trying the next one would change nothing."""
    assert CiRule.refusal(failure) == reason


@pytest.mark.parametrize("branch", ["main", "patch"])
def test_nothing_starts_for_a_fork_and_nothing_stands_above_it(branch: str) -> None:
    """Its branch may be called ``main``; the others target the ``main`` of this repository. Its failed CI is not theirs."""
    repository = Repository(3)
    repository.pull_requests[1].update(headRefName=branch, isCrossRepository=True, statusCheckRollup=_checks("FAILURE"))
    repository.pull_requests[2]["baseRefName"] = "main"
    repository.pull_requests[3].update(headRefName="main", baseRefName="branch-2")
    result = repository.starter().start_next()
    assert (result["started"], repository.looked_at) == (2, [2])
    assert repository.starter(dry_run=True).plan().count(CiRule.NO_OWN_BRANCH) == 2


def test_a_cancelled_pants_run_is_started_once_more_and_then_left_to_a_person() -> None:
    """A runner may lose a job, which GitHub ends as cancelled. Somebody who cancels it twice means it. The CI itself stands."""
    repository = Repository(1)
    repository.pull_requests[1]["statusCheckRollup"] = WITHOUT_PANTS
    starter = repository.starter()
    assert starter.start_next()["started"] == 1
    assert starter.start_next()["held"] == {CiRule.NOT_STARTED: [1]}

    repository.by_hand = {"commit-1": [("tests (pants)", "cancelled"), ("golden-year-in-pants", "success")]}
    result = starter.start_next()
    assert (result["started"], result["workflows"]) == (1, ["tests-pants.yml"])
    assert starter.start_next()["held"] == {CiRule.NOT_STARTED: [1]}, "the run it saw before does not count"

    repository.number_by_hand = 10
    assert starter.start_next()["held"] == {CiRule.CANCELLED_AGAIN: [1]} and CiRule.needs_a_person(CiRule.CANCELLED_AGAIN)
    assert not repository.label_calls
    assert repository.starter().start_next()["workflows"] == ["tests-pants.yml"], "a new process starts only what is missing"


def test_a_remembered_success_is_looked_at_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """Somebody may repeat the CI on the same commit, and it may fail."""
    repository = Repository(1)
    repository.pull_requests[1]["statusCheckRollup"] = _checks("SUCCESS")
    starter = repository.starter()
    starter.start_next()
    repository.pull_requests[1]["statusCheckRollup"] = _checks("FAILURE")
    assert starter.start_next()["held"] == {CiRule.SUCCEEDED: [1]}
    monkeypatch.setattr(CiStarter, "SECONDS_A_RESULT_IS_REMEMBERED", 0.0)
    assert list(starter.start_next()["held"])[0].startswith(CiRule.FAILED)


def test_a_dry_run_does_not_ask_the_panel() -> None:
    """It only says that the panel has to look first."""
    repository = Repository(1)
    repository.changed_lines = 500
    assert CiRule.PANEL_FIRST in repository.starter(dry_run=True).plan() and not repository.label_calls


def test_above_an_unsettled_one_a_success_is_not_called_final() -> None:
    """#1 is not reviewed, #2 has its CI but not Pants, and nothing starts for either."""
    repository = Repository(2)
    repository.pull_requests[1]["labels"] = []
    repository.pull_requests[2]["statusCheckRollup"] = WITHOUT_PANTS
    assert repository.starter().start_next()["held"] == {"no review": [1], CiRule.PANTS_LATER: [2]}


def test_each_look_fetches_what_was_pushed_meanwhile() -> None:
    """Somebody else's commit is merged into the pull request above it only if this clone holds it."""
    checkout = UpToDate()
    starter = CiStarter(CiClient(repo="o/r", runner=Repository(2).answer), checkout, CiRule.MAXIMAL_BRANCHES, dry_run=True)
    starter.start_next()
    starter.start_next()
    assert checkout.fetches == 2


def test_the_label_stays_when_only_pants_starts() -> None:
    """Taking it off would only write two more lines on the page of the pull request."""
    repository = Repository(1)
    repository.pull_requests[1].update(labels=[{"name": "reviewed: opus"}, {"name": "run-ci"}], statusCheckRollup=WITHOUT_PANTS)
    assert repository.starter().start_next()["workflows"] and not repository.label_calls


@pytest.mark.parametrize(
    "change", [{"labels": []}, {"statusCheckRollup": [*_checks("SUCCESS")[1:], *_checks("FAILURE")[:1]]}], ids=["not reviewed", "a job failed already"]
)
def test_a_run_below_that_leads_to_a_change_starts_nothing_above(change: Dict[str, Any]) -> None:
    """The CI of #1 still runs, but #1 will get another commit in any case."""
    repository = Repository(2)
    repository.pull_requests[1].update(change)
    repository.pull_requests[2]["statusCheckRollup"] = WITHOUT_PANTS
    repository.runs = {"in_progress": [(7, "pull_request", "branch-1", 60)]}
    assert repository.starter().start_next()["held"] == {CiRule.RUNNING: [1], CiRule.PANTS_LATER: [2]}


def test_a_fork_does_not_count_as_the_one_below() -> None:
    """The branch of #5 is called ``main``, and #4 targets the ``main`` of this repository."""
    fork = parse_pr_snapshot({"number": 5, "headRefName": "main", "baseRefName": "main", "isCrossRepository": True})
    assert [found.number for found in CiRule.lowest_first([fork, parse_pr_snapshot({"number": 4, "headRefName": "d", "baseRefName": "main"})])] == [4, 5]


def test_a_cancelled_run_of_another_workflow_needs_the_whole_ci() -> None:
    """Only the Pants workflows can be started by themselves, and with a cancelled run nothing is ready."""
    repository = Repository(1)
    documents = {**_checks("CANCELLED")[0], "name": "docs", "workflowName": "docs-build"}
    repository.pull_requests[1]["statusCheckRollup"] = [*_checks("SUCCESS"), documents]
    result = repository.starter().start_next()
    assert (result["started"], result["workflows"], repository.label_calls) == (1, [], ["POST 1/labels"])


def test_a_look_asks_only_about_the_next_ones() -> None:
    """The start is found at #1, so nobody needs to know about the other 29. A look at the whole plan asks once about each."""
    repository = Repository(30)
    assert repository.starter().start_next()["started"] == 1
    assert sorted(repository.looked_at) == list(range(1, CiStarter.ASKED_TOGETHER + 1))
    repository.looked_at.clear()
    repository.starter(dry_run=True).plan()
    assert sorted(repository.looked_at) == list(range(1, 31))


def test_a_run_above_an_unsettled_one_does_not_settle_it() -> None:
    """#2 is in the CI, but #1 is not reviewed, so #3 would be tested in vain."""
    repository = Repository(3)
    repository.pull_requests[1]["labels"] = []
    repository.pull_requests[3]["statusCheckRollup"] = WITHOUT_PANTS
    repository.runs = {"in_progress": [(7, "pull_request", "branch-2", 60)]}
    assert repository.starter().start_next()["held"] == {"no review": [1], CiRule.RUNNING: [2], CiRule.PANTS_LATER: [3]}


def test_each_commit_has_its_own_two_tries() -> None:
    """The run was cancelled twice on the commit before, but only once on this one."""
    repository = Repository(1)
    repository.pull_requests[1]["statusCheckRollup"] = WITHOUT_PANTS
    starter = repository.starter()
    for number, commit in enumerate(("commit-1", "commit-1", "another", "another"), start=20):
        repository.pull_requests[1]["headRefOid"] = commit
        assert starter.start_next()["started"] == 1
        repository.number_by_hand = number
        repository.by_hand = {commit: [("tests (pants)", "cancelled")]}
    assert starter.start_next()["held"] == {CiRule.CANCELLED_AGAIN: [1]}
