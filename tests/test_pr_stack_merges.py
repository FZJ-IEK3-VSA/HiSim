"""Tests of the merges ``scripts/pr_stack`` pushes before a CI run, and of what it does when a run or a push fails."""

import json
import subprocess
from pathlib import Path
from typing import Any, Dict, List

import pytest

from scripts.pr_stack.checkout import Checkout
from scripts.pr_stack.checks import CI_WORKFLOWS, PANTS_WORKFLOWS, ci_result_counts, parse_pr_snapshot
from scripts.pr_stack.ci_start import CiRule, Request
from scripts.pr_stack.follow import Follower
from scripts.pr_stack.next_up import ReadyRule, next_pull_requests
from tests.pr_stack_repository import Stack, cancelled_checks, ci_checks, look_once, ready_to_test, unfinished_checks

pytestmark = pytest.mark.base


@pytest.fixture(name="stack")
def stack_fixture(tmp_path: Path) -> Stack:
    """Provide a stack of three pull requests."""
    return Stack(tmp_path)


@pytest.mark.parametrize(
    ("checks", "counts"),
    [
        (ci_checks(), True), (unfinished_checks("quality"), True), (unfinished_checks(*PANTS_WORKFLOWS), True), (cancelled_checks(*PANTS_WORKFLOWS), True),
        (unfinished_checks(*PANTS_WORKFLOWS)[len(CI_WORKFLOWS):], False),
        ([*cancelled_checks("golden-check"), {**ci_checks()[0], "name": "docs", "workflowName": "docs-build", "status": "QUEUED", "conclusion": ""}], False),
        ([*ci_checks(), {**ci_checks("CANCELLED")[0], "name": "another job"}], False),
        ([*ci_checks(), {**ci_checks("FAILURE")[0], "name": "docs", "workflowName": "docs-build"}], False),
        (ci_checks("FAILURE"), False), ([], False),
    ],
    ids=["over", "runs", "only Pants runs", "Pants cancelled", "Pants without the CI",
         "one cancelled while another runs", "one job cancelled", "another workflow failed", "failed", "none"],
)
def test_when_a_push_may_skip_the_ci(checks: List[Dict[str, Any]], counts: bool) -> None:
    """Only while every required workflow succeeded or runs; the one that is missing would never start after the push."""
    raw = {"number": 1, "headRefName": "a", "baseRefName": "main", "statusCheckRollup": checks}
    assert ci_result_counts(parse_pr_snapshot(raw)) is counts


def test_a_ci_cancelled_after_the_merge_starts_again(stack: Stack) -> None:
    """The last commit says ``[skip ci]``, so the label alone would start nothing. A commit without it is pushed first."""
    stack.pull_requests[2]["statusCheckRollup"] = unfinished_checks("quality")
    stack.merge()
    stack.follow()
    skipping = stack.head(2)
    ready_to_test(stack, 2)
    stack.pull_requests[2]["statusCheckRollup"] = cancelled_checks("quality")
    stack.heads_before.clear()

    result = look_once(stack)

    assert (result["started"], result["merged_in"], result["workflows"]) == (2, None, [])
    assert stack.git("log", "-1", "--format=%P %s", stack.head(2)) == f"{skipping} Run the CI on this content"
    assert stack.git("diff", skipping, stack.head(2)) == ""
    assert not stack.label_changes, "GitHub starts the CI of a pull request to main at a push"


def test_files_main_changed_as_well_are_tested_together(stack: Stack) -> None:
    """#1 targets ``main``, which got another line of the same file. It is not ready until the CI ran on both together."""
    stack.commit("main", 4, "from elsewhere")
    stack.pull_requests[1]["labels"] = [{"name": "reviewed: opus"}]
    before = stack.head(1)
    follower = stack.follower()
    follower.renew_labels()
    assert not stack.label_changes

    result = follower.ci_starter.start_next()

    assert result["started"] == 1
    assert stack.git("rev-list", "--parents", "-n", "1", stack.head(1)).split()[1:] == [before, stack.git("rev-parse", "origin/main")]
    assert stack.git("log", "-1", "--format=%s", stack.head(1)) == "Merge main into the pull request"
    follower.renew_labels()
    assert stack.label_changes == ["POST 1/labels"], "ready: it holds main now, and its CI succeeded; the push alone started it"


def _change_a_build_file_on(stack: Stack, *branches: str) -> None:
    """Give every branch the same ``tests/BUILD`` and then change another line of it on each named one."""
    (stack.clone / "tests").mkdir()
    stack.commit("main", 8, "tests", file="tests/BUILD")
    for number in stack.pull_requests:
        stack.git("switch", "-q", f"branch-{number}")
        stack.git("merge", "-q", "--no-edit", "main")
        stack.git("push", "-q", "origin", f"branch-{number}")
    for line, branch in enumerate(branches):
        stack.commit(branch, 3 * line, f"changed on {branch}", file="tests/BUILD")


def test_a_build_file_main_changed_as_well_starts_only_pants(stack: Stack) -> None:
    """Only Pants reads it. The rest of the CI takes three quarters of an hour and would say the same again."""
    _change_a_build_file_on(stack, "branch-1", "main")
    ready_to_test(stack, 1)

    result = look_once(stack)

    assert (result["started"], sorted(result["workflows"])) == (1, sorted(PANTS_WORKFLOWS.values()))
    assert stack.git("log", "-1", "--format=%s", stack.head(1)) == "Merge main into the pull request, Pants has to run again [skip ci]"


def test_a_build_file_beside_a_source_file_starts_the_whole_ci(stack: Stack) -> None:
    """The CI has to see the source file both sides changed."""
    _change_a_build_file_on(stack, "branch-1", "main")
    stack.commit("main", 4, "from elsewhere")
    ready_to_test(stack, 1)
    assert not look_once(stack)["workflows"]
    assert stack.git("log", "-1", "--format=%s", stack.head(1)) == "Merge main into the pull request"


def test_after_the_merge_of_the_one_below_a_build_file_takes_the_label_off(stack: Stack) -> None:
    """The Pants workflows have yet to succeed on both together, so the next one is not ready to merge."""
    _change_a_build_file_on(stack, "branch-2", "main")
    stack.pull_requests[2]["labels"] = [{"name": "reviewed: opus"}, {"name": "ready to merge"}]
    stack.merge(1)
    report = stack.follow()
    assert report["done"] == "main merged in, the CI result before it counts, but the Pants workflows run again"
    assert any("ready" in change for change in stack.label_changes)


def test_other_files_from_main_bring_no_commit(stack: Stack) -> None:
    """Each merge into ``main`` would otherwise start the CI of every pull request that targets it."""
    stack.commit("main", 4, "from elsewhere", file="other")
    ready_to_test(stack, 1)
    before = stack.head(1)
    assert look_once(stack)["held"][CiRule.SUCCEEDED] == [1] and stack.head(1) == before


def test_a_branch_without_the_workflow_file_gets_it_from_main(stack: Stack) -> None:
    """A workflow can be started by hand only on a branch that holds its file. The CI result still counts."""
    (stack.clone / ".github" / "workflows").mkdir(parents=True)
    stack.git("switch", "-q", "main")
    for file in PANTS_WORKFLOWS.values():
        stack.commit("main", 0, "name: x", f".github/workflows/{file}")
    ready_to_test(stack, 1)
    stack.pull_requests[1]["statusCheckRollup"] = ci_checks()[:len(CI_WORKFLOWS)]

    result = look_once(stack)

    assert (result["started"], result["workflows"]) == (1, list(PANTS_WORKFLOWS.values()))
    assert stack.git("log", "-1", "--format=%s", stack.head(1)) == "Merge main into the pull request [skip ci]"
    assert [line.split()[1] for line in stack.started] == [stack.head(1)] * len(PANTS_WORKFLOWS)


def test_a_correction_below_is_tested_with_the_one_that_failed(stack: Stack) -> None:
    """Both failed by the same fault. #1 is corrected, so #2 gets the correction and one more run, but not a second one."""
    stack.commit("branch-1", 4, "the correction", file="other")
    ready_to_test(stack, 1, 2, 3)
    stack.pull_requests[2]["statusCheckRollup"] = ci_checks("FAILURE")
    assert "after #1 is merged into it" in stack.follower(dry_run=True).ci_starter.plan()
    starter = stack.follower().ci_starter

    result = starter.start_next()

    assert (result["started"], result["merged_in"]) == (2, 1)
    assert stack.git("log", "-1", "--format=%s", stack.head(2)) == "Merge #1 into the pull request above it"
    held = starter.start_next()["held"]
    assert held[f"{CiRule.FAILED}{', '.join(sorted((*CI_WORKFLOWS, *PANTS_WORKFLOWS)))}"] == [2]


def test_a_failure_is_not_tested_again_while_the_one_below_runs(stack: Stack) -> None:
    """Its result may still say that the correction was none."""
    stack.commit("branch-1", 4, "late", file="other")
    ready_to_test(stack, 1, 2)
    stack.pull_requests[1]["statusCheckRollup"] = unfinished_checks("quality")
    stack.pull_requests[2]["statusCheckRollup"] = ci_checks("FAILURE")
    before = stack.head(2)
    assert look_once(stack)["started"] is None and stack.head(2) == before


@pytest.mark.parametrize("way", ["push", "start"])
def test_no_command_pushes_to_main(stack: Stack, way: str) -> None:
    """A reviewed pull request may go from ``main`` itself into a branch of the stack."""
    before = stack.git("rev-parse", "origin/main")
    if way == "push":
        with pytest.raises(RuntimeError, match="Nothing is pushed to main"):
            Checkout(stack.clone).push(stack.head(1), "main", expected=before)
    else:
        ready_to_test(stack, 1, 2)
        stack.commit("branch-1", 4, "late fix")
        stack.pull_requests[2]["headRefName"] = "main"
        assert stack.follower().ci_starter.start_next()["held"][CiRule.NO_OWN_BRANCH] == [2]
    stack.git("fetch", "-q", "origin")
    assert stack.git("rev-parse", "origin/main") == before


def test_a_limit_of_questions_does_not_end_the_starts(stack: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    """It comes with the same code as a missing right, but it passes."""
    follower = stack.follower()
    monkeypatch.setattr(follower.client, "_run", lambda cmd: subprocess.CompletedProcess(list(cmd), 1, "", "API rate limit exceeded (HTTP 403)"))
    with pytest.raises(RuntimeError):
        follower.start_next_ci()
    assert follower.starts_ci


@pytest.mark.parametrize("checks", [ci_checks(), []], ids=["tested before", "never tested"])
def test_a_push_the_server_refuses_is_not_repeated(stack: Stack, checks: List[Dict[str, Any]]) -> None:
    """The branch of #2 is protected. It needs a person, and a new commit on it is a new try."""
    hook = stack.remote / "hooks" / "update"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\n[ \"$1\" != refs/heads/branch-2 ]\n", encoding="utf-8")
    hook.chmod(0o644)
    stack.commit("branch-1", 4, "late fix")
    stack.pull_requests[2]["statusCheckRollup"] = checks
    ready_to_test(stack, 1, 2)
    follower = stack.follower()
    hook.chmod(0o755)

    first, second = (follower.ci_starter.start_next()["held"] for _ in range(2))

    assert first == second
    (reason,) = [reason for reason in first if reason.startswith(CiRule.REFUSED)]
    assert first[reason] == [2] and "rejected]" in reason
    hook.unlink()
    assert follower.ci_starter.start_next()["started"] is None
    stack.commit("branch-2", 6, "a new commit")
    assert follower.ci_starter.start_next()["started"] == 2


def test_beads_changed_by_main_as_well_do_not_hold_a_merge(stack: Stack) -> None:
    """Almost every merge changes the list of beads, and no test reads it."""
    for branch, line in (("main", 0), ("branch-1", 8)):
        stack.git("switch", "-q", branch)
        (stack.clone / ".beads").mkdir(exist_ok=True)
        stack.commit(branch, line, f"bead of {branch}", ".beads/issues.jsonl")
        if branch == "main":
            stack.git("switch", "-q", "branch-1")
            stack.git("merge", "-q", "--no-edit", "main")
    stack.commit("main", 1, "another bead", ".beads/issues.jsonl")
    ready_to_test(stack, 1)
    stack.follower().renew_labels()
    assert "POST 1/labels" in stack.label_changes


def _problems(follower: Follower, capsys: pytest.CaptureFixture[str]) -> List[int]:
    """Look once and return the pull requests a person has to look at, as printed."""
    follower.start_next_ci()
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    return [line["needs_a_person"] for line in lines if "needs_a_person" in line]


@pytest.mark.parametrize("checks", [ci_checks(), ci_checks()[:len(CI_WORKFLOWS)]], ids=["tested", "without Pants"])
def test_one_built_on_a_merged_one_waits_for_its_preparation(stack: Stack, checks: List[Dict[str, Any]]) -> None:
    """#1 adds a line, #2 is built on it, #1 takes the line back and is merged. Any merge but that of ``follow`` keeps the line."""
    stack.commit("branch-1", 5, "a line #1 adds")
    stack.git("switch", "-q", "branch-2")
    stack.git("merge", "-q", "--no-edit", "branch-1")
    stack.git("push", "-q", "origin", "branch-2")
    stack.commit("branch-1", 5, Stack.LINES[5])
    stack.merge()
    stack.pull_requests[2].update(baseRefName="main", statusCheckRollup=checks)
    ready_to_test(stack, 2)
    before = stack.head(2)
    follower = stack.follower()
    waits = ReadyRule.NOT_PREPARED.format(number=1)

    assert look_once(stack)["held"][waits] == [2]
    if len(checks) > len(CI_WORKFLOWS):
        assert next_pull_requests(follower.client, follower.checkout, dry_run=False)["waiting"][0]["missing"] == [waits]
    assert stack.head(2) == before

    assert stack.follow()["done"].startswith("main merged in")
    assert stack.git("show", f"{stack.head(2)}:text").splitlines()[5] == Stack.LINES[5]
    stack.commit("main", 3, "from elsewhere", file="other")
    assert waits not in look_once(stack)["held"], "it still holds the commits of #1, but also their merge"


def test_the_commits_of_a_merged_one_are_fetched(stack: Stack, tmp_path: Path) -> None:
    """Its branch is deleted, so a clone made later holds none of them."""
    stack.commit("branch-1", 4, "late fix")
    stack.merge()
    fresh = tmp_path / "fresh"
    subprocess.run(["git", "clone", "-q", f"file://{stack.remote}", str(fresh)], check=True)
    assert Checkout(fresh).built_on(stack.head(2)) == 1
    assert Checkout(fresh).built_on("origin/main") is None


def _siblings(stack: Stack) -> None:
    """Let #2 and #3 both stand on #1, and merge #1."""
    stack.git("switch", "-q", "-C", "branch-3", "branch-1")
    stack.git("push", "-q", "-f", "origin", "branch-3")
    stack.commit("branch-3", 3, "beside #2")
    stack.merge()


def _prepare(stack: Stack, number: int) -> None:
    """Bring a pull request up to the merge of #1, as ``follow`` does."""
    stack.pull_requests[number]["baseRefName"] = "main"
    (report,), _ = stack.follower().step([1, number])
    assert report["done"].startswith("main merged in"), report
    stack.git("fetch", "-q", "origin")


def test_a_merged_sibling_does_not_hold_the_other_one(stack: Stack) -> None:
    """#2 and #3 share only the commits of #1, whose merge #2 already holds. So #2 was not built on #3."""
    _siblings(stack)
    _prepare(stack, 2)
    _prepare(stack, 3)
    stack.merge(3)
    checkout = Checkout(stack.clone)
    checkout.git("fetch", "-q", "origin")
    assert checkout.built_on(stack.head(2)) is None


def test_the_lowest_missing_one_is_named(stack: Stack) -> None:
    """#3 is prepared and merged while #2 still lacks the merge of #1, the one it was built on."""
    _siblings(stack)
    _prepare(stack, 3)
    stack.merge(3)
    checkout = Checkout(stack.clone)
    checkout.git("fetch", "-q", "origin")
    assert checkout.built_on(stack.head(2)) == 1


def test_which_titles_name_a_merged_pull_request(stack: Stack) -> None:
    """A revert names another one inside its title, and a commit pushed by hand names none."""
    heads = {number: stack.head(number) for number in (1, 2, 3)}
    for number, head in heads.items():
        stack.git("push", "-q", "origin", f"{head}:refs/pull/{number}/head")
    before = stack.git("rev-parse", "main")
    for title in ('Revert "A change (#1)" (#2)', "Merge pull request #3 from o/branch", "By hand, see (#1) for why", "Not known here (#77)"):
        stack.git("switch", "-q", "main")
        stack.git("commit", "-q", "--allow-empty", "-m", title)
    assert Checkout(stack.clone).merged_heads(f"{before}..main") == {2: heads[2], 3: heads[3]}
    assert Checkout(stack.clone).merged_heads(f"{before}..main", since=4102444800) == {}


def test_a_conflict_that_only_the_preparation_solves_wakes_nobody(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """#2 changes a line again that #1 changed. GitHub reports a conflict until ``follow`` has merged ``main``."""
    stack.commit("branch-2", 0, "changed by 1 and then by 2")
    stack.merge()
    stack.pull_requests[2].update(baseRefName="main", mergeable="CONFLICTING", statusCheckRollup=[])
    ready_to_test(stack, 2)
    following = stack.follower()
    monkeypatch.setattr(following, "once", lambda numbers: (0, len(numbers)))
    following.until_all_are_merged([1, 2], 0.0)
    assert _problems(following, capsys) == []
    assert _problems(stack.follower(), capsys) == [2], "a pull request nobody follows would wait for good"
    without_the_merged_one = stack.follower()
    monkeypatch.setattr(without_the_merged_one, "once", lambda numbers: (0, len(numbers)))
    stack.pull_requests[2]["state"] = "MERGED"  # only so that the command ends and knows its list
    without_the_merged_one.until_all_are_merged([2], 0.0)
    stack.pull_requests[2]["state"] = "OPEN"
    assert _problems(without_the_merged_one, capsys) == [2], "the list lacks #1, so nothing prepares #2"


def test_a_text_below_is_no_correction(stack: Stack) -> None:
    """#2 failed, and #1 got only a plan since. Another CI run would fail in the same way."""
    (stack.clone / "roadmap").mkdir()
    stack.commit("branch-1", 4, "a plan", file="roadmap/plan.md")
    ready_to_test(stack, 1, 2)
    stack.pull_requests[2]["statusCheckRollup"] = ci_checks("FAILURE")
    before = stack.head(2)
    assert look_once(stack)["started"] is None and stack.head(2) == before


def test_above_a_correction_the_failure_is_forgotten(stack: Stack) -> None:
    """#2 is tested with the correction in #1. The plan counts on its success, so #3 comes after it."""
    stack.commit("branch-1", 4, "the correction", file="other")
    ready_to_test(stack, 1, 2, 3)
    stack.pull_requests[2]["statusCheckRollup"] = ci_checks("FAILURE")
    stack.pull_requests[3]["statusCheckRollup"] = ci_checks()[:len(CI_WORKFLOWS)]
    plan = stack.follower(dry_run=True).ci_starter.plan()
    assert "#3: start 2: the Pants workflows" in plan and "failed" not in plan


def test_a_problem_is_printed_once_whatever_starts_meanwhile(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A look that starts something lower in the stack, or finds no room, does not get as far as the failure of #3."""
    ready_to_test(stack, 1, 2, 3)
    stack.pull_requests[3]["statusCheckRollup"] = ci_checks("FAILURE")
    monkeypatch.setattr("scripts.pr_stack.ci_start.CiStarter.SECONDS_A_RESULT_IS_REMEMBERED", 0.0)
    follower = stack.follower()
    assert _problems(follower, capsys) == [3]

    stack.pull_requests[1]["statusCheckRollup"] = []
    assert _problems(follower, capsys) == [] and "POST 1/labels" in stack.label_changes
    stack.pull_requests[1]["statusCheckRollup"] = ci_checks()
    assert _problems(follower, capsys) == []

    with monkeypatch.context() as patch:
        patch.setattr(follower.ci_starter, "start_next", lambda: {"started": None, "no_room": "every runner has a job", "held": {}})
        assert _problems(follower, capsys) == []
    assert _problems(follower, capsys) == []


def test_a_base_without_a_pull_request_needs_a_person(stack: Stack) -> None:
    """Nothing below #2 will ever be merged. ``main`` is not merged into it either."""
    ready_to_test(stack, 2, 3)
    stack.pull_requests[2].update(baseRefName="gone", statusCheckRollup=ci_checks()[:len(CI_WORKFLOWS)])
    before = stack.head(2)
    (reason,) = [reason for reason, numbers in look_once(stack)["held"].items() if numbers == [2]]
    assert reason == f"{CiRule.BASE_WITHOUT_PULL_REQUEST}gone" and CiRule.needs_a_person(reason)
    assert stack.head(2) == before


def test_a_base_that_is_missing_for_a_moment_wakes_nobody(stack: Stack, capsys: pytest.CaptureFixture[str]) -> None:
    """After a merge GitHub needs a moment to let the next one target ``main``. Only one that stays that way is printed."""
    ready_to_test(stack, 2)
    stack.pull_requests[2].update(baseRefName="gone", statusCheckRollup=ci_checks()[:len(CI_WORKFLOWS)])
    follower = stack.follower()
    assert _problems(follower, capsys) == []
    assert _problems(follower, capsys) == [2]
    assert _problems(follower, capsys) == []


def test_a_merge_from_below_starts_the_tries_anew(stack: Stack) -> None:
    """The Pants runs of #2 were cancelled twice. Then #1 changes a file of #2, so the whole CI runs on a new commit."""
    ready_to_test(stack, 1, 2)
    stack.pull_requests[2]["statusCheckRollup"] = ci_checks()[:len(CI_WORKFLOWS)]
    starter = stack.follower().ci_starter
    head = stack.head(2)
    starter._asked[2] = Request(head, 0, times=CiRule.MAXIMAL_REQUESTS)  # pylint: disable=protected-access
    stack.commit("branch-1", 4, "late fix")
    assert starter.start_next()["started"] == 2 and stack.head(2) != head


def test_a_late_answer_leads_to_no_second_start(stack: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    """After the push GitHub still names the commit before it for a while. Then it shows the new one, on which the CI was asked for."""
    stack.commit("branch-1", 4, "late fix")
    ready_to_test(stack, 1, 2)
    stack.heads_before[2] = stack.head(2)
    starter = stack.follower().ci_starter
    assert starter.start_next()["started"] == 2
    tested = stack.head(2)
    stack.late_answers = 50
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2030-01-01T00:00:00")  # a merge made in the same second would be the same commit
    assert starter.start_next()["held"][CiRule.MOVED] == [2]
    stack.late_answers = 0
    assert starter.start_next()["held"][CiRule.NOT_STARTED] == [2]
    assert stack.head(2) == tested


@pytest.mark.parametrize(
    ("message", "stops"), [("Texts", False), ("Texts [skip ci]", True), ("Texts\n\nNo run: [Skip CI]", True), ("Texts\n\nskip-checks: true", True)]
)
def test_which_last_commits_stop_the_ci(stack: Stack, message: str, stops: bool) -> None:
    """The whole message counts, whatever its capitals."""
    stack.git("switch", "-q", "branch-2")
    stack.git("commit", "-q", "--allow-empty", "-m", message)
    assert (Checkout(stack.clone).on_a_commit_with_ci("branch-2") is not None) is stops
