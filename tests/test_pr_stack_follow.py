"""Tests of the command that prepares the next pull request after a merge (``scripts/pr_stack/follow.py``)."""

import json
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Sequence

import pytest

from scripts.pr_stack.checks import CI_WORKFLOWS, classify_pr, parse_pr_snapshot
from scripts.pr_stack.follow import Checkout, Follower, FollowClient

pytestmark = pytest.mark.base


def _checks(conclusion: str = "SUCCESS") -> List[Dict[str, Any]]:
    """The checks of a complete CI as ``gh pr view`` lists them."""
    return [
        {"name": name, "workflowName": name, "status": "COMPLETED", "conclusion": conclusion, "detailsUrl": "https://github.com/o/r/actions/runs/5/job/2"}
        for name in CI_WORKFLOWS
    ]


class Stack:
    """A repository with ``main`` and two pull requests on top of each other, and the GitHub that serves it.

    Pull request 1 changes the first line of ``text``, pull request 2, on top of it, the last one.
    """

    LINES = [f"line {number}" for number in range(9)]

    def __init__(self, folder: Path) -> None:
        """Create the repository, its clone and both branches."""
        self.remote = folder / "remote.git"
        self.clone = folder / "clone"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.remote)], check=True)
        subprocess.run(["git", "clone", "-q", str(self.remote), str(self.clone)], check=True, capture_output=True)
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.org")
        self.git("commit", "-q", "--allow-empty", "-m", "start")
        self.commit("main", 0, "line 0")
        self.pull_requests: Dict[int, Dict[str, Any]] = {}
        self.merge_commits: Dict[int, str] = {}
        self.changed_bases: List[str] = []
        for number, base in ((1, "main"), (2, "branch-1")):
            self.git("switch", "-q", "-c", f"branch-{number}", base)
            self.commit(f"branch-{number}", (number - 1) * 8, f"changed by {number}")
            self.pull_requests[number] = {
                "number": number, "headRefName": f"branch-{number}", "baseRefName": base, "state": "OPEN", "isDraft": False,
                "labels": [], "statusCheckRollup": _checks(), "mergeable": "MERGEABLE",
            }

    def git(self, *args: str) -> str:
        """Run git in the clone."""
        return subprocess.run(["git", "-C", str(self.clone), *args], check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, branch: str, line: int, text: str, file: str = "text") -> None:
        """Replace one line of a file on a branch and push it."""
        self.git("switch", "-q", branch)
        path = self.clone / file
        lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else list(self.LINES)
        lines[line] = text
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.git("add", file)
        self.git("commit", "-q", "--allow-empty", "-m", text)
        self.git("push", "-q", "origin", branch)

    def merge(self, squash: bool = True) -> None:
        """Merge pull request 1 into ``main`` the way GitHub does."""
        self.git("push", "-q", "origin", "branch-1:refs/pull/1/head")
        self.git("switch", "-q", "main")
        if squash:
            self.git("merge", "-q", "--squash", "branch-1")
            self.git("commit", "-q", "-m", "squashed")
        else:
            self.git("merge", "-q", "--no-ff", "-m", "merged", "branch-1")
        self.git("push", "-q", "origin", "main")
        self.pull_requests[1]["state"] = "MERGED"
        self.merge_commits[1] = self.git("rev-parse", "main")

    def head(self, number: int) -> str:
        """Return the last commit of a pull request on the remote."""
        return self.git("ls-remote", "origin", f"refs/heads/branch-{number}").split()[0]

    def _answer_about_commit(self, commit: str) -> Dict[str, Any]:
        """Answer the question of :class:`CarriedChecks` about a commit; only the first commit of branch 2 was tested."""
        self.git("fetch", "-q", "origin")
        nodes = [{**check, "checkSuite": {"workflowRun": {"workflow": {"name": check["workflowName"]}}}} for check in _checks()]
        tested = commit == self.git("rev-parse", "branch-2")
        return {
            "messageHeadline": self.git("log", "-1", "--format=%s", commit),
            "parents": {"nodes": [{"oid": self.git("rev-parse", f"{commit}^1")}]},
            "statusCheckRollup": {"contexts": {"pageInfo": {"hasNextPage": False}, "nodes": nodes}} if tested else None,
        }

    def answer(self, cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
        """Answer one command like ``gh``."""
        out: Any = ""
        if cmd[1:3] == ["pr", "view"]:
            number = int(cmd[3])
            out = {"mergeCommit": {"oid": self.merge_commits.get(number)}, "headRefOid": self.head(number), **self.pull_requests[number]}
        elif cmd[1:3] == ["api", "graphql"]:
            fields = dict(item.split("=", 1) for item in cmd if "=" in item)
            out = {"data": {"repository": {"object": self._answer_about_commit(fields["commit"])}}}
        elif cmd[1:4] == ["api", "-X", "PATCH"]:
            self.changed_bases.append(f"{cmd[4]} {cmd[6]}")
        return subprocess.CompletedProcess(list(cmd), 0, json.dumps(out), "")

    def follow(self, dry_run: bool = False) -> Dict[str, Any]:
        """Run the command once and return its only report."""
        client = FollowClient(repo="o/r", runner=self.answer)
        (report,), settled = Follower(client, Checkout(self.clone), dry_run).step([1, 2])
        assert settled == 1
        return report


@pytest.fixture(name="stack")
def stack_fixture(tmp_path: Path) -> Stack:
    """Provide a stack of two pull requests."""
    return Stack(tmp_path)


def test_after_a_squash_the_next_one_shows_only_its_own_change(stack: Stack) -> None:
    """Catches a false conflict after a squash merge, a needless CI run, and a pull request left on the merged branch."""
    before = stack.head(2)
    stack.merge()

    report = stack.follow()

    assert report["done"] == "main merged in, CI skipped because it had succeeded" and report["files_main_brings_in"] == 0
    assert stack.git("rev-list", "--parents", "-n", "1", stack.head(2)).split()[1:] == [before, stack.merge_commits[1]]
    assert stack.git("log", "-1", "--format=%s", stack.head(2)) == "Merge main after #1 [skip ci]"
    assert stack.git("diff", "--unified=0", "main", stack.head(2)).splitlines()[-2:] == ["-line 8", "+changed by 2"]
    assert stack.changed_bases == ["repos/o/r/pulls/2 base=main"]


def test_the_skipped_ci_counts_as_succeeded(stack: Stack) -> None:
    """Catches a pull request that is called untested, and tested again, because its last commit only merged ``main``."""
    stack.merge()
    stack.follow()
    stack.pull_requests[2]["statusCheckRollup"] = []

    assert classify_pr(FollowClient(repo="o/r", runner=stack.answer).fetch_pr(2)).phase == "GREEN"

    stack.git("switch", "-q", "--detach", stack.head(2))
    stack.git("branch", "-q", "changed")
    stack.commit("changed", 4, "a later change")
    stack.git("push", "-q", "origin", "changed:branch-2")

    assert classify_pr(FollowClient(repo="o/r", runner=stack.answer).fetch_pr(2)).phase == "IDLE"


@pytest.mark.parametrize(
    ("checks", "main_moved", "both"),
    [(_checks("FAILURE"), False, []), (_checks()[:1], False, []), (_checks(), True, ["text"])],
    ids=["CI failed", "CI incomplete", "main changed the same file"],
)
def test_the_ci_runs_when_it_has_something_to_say(stack: Stack, checks: List[Dict[str, Any]], main_moved: bool, both: List[str]) -> None:
    """Catches a skipped CI on a pull request that was not green, or one of whose files the merge changed."""
    stack.pull_requests[2]["statusCheckRollup"] = checks
    if main_moved:
        stack.commit("main", 4, "from elsewhere")
    stack.merge()

    report = stack.follow()

    assert report["done"] == "main merged in, CI runs" and report["changed_on_both_sides"] == both
    assert stack.git("log", "-1", "--format=%s", stack.head(2)) == "Merge main after #1"


def test_another_file_from_main_needs_no_new_ci(stack: Stack) -> None:
    """Catches a full CI for every pull request of the stack because ``main`` got one unrelated file."""
    stack.commit("main", 4, "from elsewhere", file="other")
    stack.merge()

    report = stack.follow()

    assert report["done"] == "main merged in, CI skipped because it had succeeded" and report["files_main_brings_in"] == 1
    assert "from elsewhere" in stack.git("show", f"{stack.head(2)}:other")


def test_a_late_fix_of_the_merged_one_comes_along(stack: Stack) -> None:
    """Catches losing a commit the merged pull request got after the next one had been built on it."""
    stack.commit("branch-1", 4, "late fix")
    stack.merge()

    assert stack.follow()["done"] == "main merged in, CI runs"
    assert "late fix" in stack.git("show", f"{stack.head(2)}:text")


def test_a_real_conflict_is_left_to_a_person(stack: Stack) -> None:
    """Catches a pull request being pushed or moved although both sides changed the same line."""
    before = stack.head(2)
    stack.commit("branch-1", 8, "late fix of the line pull request 2 changes")
    stack.merge()

    assert stack.follow() == {"merged": 1, "next": 2, "conflict": "text"}
    assert stack.head(2) == before and not stack.changed_bases


def test_a_merge_commit_needs_no_update(stack: Stack) -> None:
    """Catches a needless commit after a merge that kept the original commits; the base still changes."""
    before = stack.head(2)
    stack.merge(squash=False)

    assert stack.follow()["done"] == "nothing to update, it was not a squash merge"
    assert stack.head(2) == before and stack.changed_bases == ["repos/o/r/pulls/2 base=main"]


def test_a_second_run_changes_nothing(stack: Stack) -> None:
    """Catches one more commit each time the command runs."""
    stack.merge()
    stack.follow()
    after_first = stack.head(2)

    assert stack.follow()["done"] == "it already holds the merge" and stack.head(2) == after_first


def test_a_dry_run_changes_nothing(stack: Stack) -> None:
    """Catches a dry run that pushes or changes a base."""
    before = stack.head(2)
    stack.merge()

    assert stack.follow(dry_run=True)["done"].startswith("main merged in")
    assert stack.head(2) == before and not stack.changed_bases


def test_nothing_happens_before_the_merge_and_a_closed_one_stops_it(stack: Stack) -> None:
    """Catches work on a pull request whose predecessor is still open, or was closed without a merge."""
    follower = Follower(FollowClient(repo="o/r", runner=stack.answer), Checkout(stack.clone), dry_run=False)
    assert follower.step([1, 2]) == ([], 0)

    stack.pull_requests[1]["state"] = "CLOSED"
    with pytest.raises(RuntimeError, match="#1 was closed without a merge"):
        follower.step([1, 2])


def test_a_pull_request_without_a_commit_is_left_alone() -> None:
    """Catches a question to GitHub about a commit the listing did not name."""
    client = FollowClient(repo="o/r", runner=lambda cmd: pytest.fail(f"asked {cmd}"))
    raw = {"number": 1, "headRefName": "a", "baseRefName": "main"}
    assert not client.carried_checks.fill_in(parse_pr_snapshot(raw)).checks
