"""Tests of the command that prepares the next pull request after a merge (``scripts/pr_stack/follow.py``)."""

import dataclasses
import json
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Sequence, Tuple

import pytest

from scripts.pr_stack.__main__ import main
from scripts.pr_stack.checks import CI_WORKFLOWS, PANTS_WORKFLOWS, classify_pr, parse_pr_snapshot, workflows_without_success
from scripts.pr_stack.checkout import Checkout
from scripts.pr_stack.ci_start import CiRule
from scripts.pr_stack.follow import Follower, FollowClient, WrongStack
from scripts.pr_stack.next_up import ReadyRule
from tests.pr_stack_repository import Stack, ci_checks, look_once, ready_to_test

pytestmark = pytest.mark.base


def _replace_pauses(monkeypatch: pytest.MonkeyPatch, pause: Callable[[float], None]) -> None:
    """Let the command call a function instead of pausing; the pauses of ``subprocess`` stay as they are."""
    monkeypatch.setattr("scripts.pr_stack.follow.time", SimpleNamespace(sleep=pause, monotonic=time.monotonic))


@pytest.fixture(name="stack")
def stack_fixture(tmp_path: Path) -> Stack:
    """Provide a stack of three pull requests."""
    return Stack(tmp_path)


def test_after_a_squash_the_next_one_shows_only_its_own_change(stack: Stack) -> None:
    """Catches a false conflict after a squash merge, a needless CI run, and a pull request left on the merged branch."""
    before = stack.head(2)
    stack.merge()

    report = stack.follow()

    assert report["done"] == "main merged in, the CI result before it counts" and report["files_main_brings_in"] == 0
    assert stack.git("rev-list", "--parents", "-n", "1", stack.head(2)).split()[1:] == [before, stack.merge_commits[1]]
    assert stack.git("log", "-1", "--format=%s", stack.head(2)) == "Merge main after #1 [skip ci]"
    assert stack.git("diff", "--unified=0", "main", stack.head(2)).splitlines()[-2:] == ["-line 8", "+changed by 2"]
    assert stack.changed_bases == ["repos/o/r/pulls/2 base=main"]


def test_the_skipped_ci_counts_as_succeeded(stack: Stack) -> None:
    """Catches a pull request that is called untested, and tested again, because its last commit only merged ``main``."""
    stack.merge()
    stack.follow()

    assert classify_pr(FollowClient(repo="o/r", runner=stack.answer).fetch_pr(2)).phase == "GREEN"

    stack.git("switch", "-q", "--detach", stack.head(2))
    stack.git("branch", "-q", "changed")
    stack.commit("changed", 4, "a later change")
    stack.git("push", "-q", "origin", "changed:branch-2")

    assert classify_pr(FollowClient(repo="o/r", runner=stack.answer).fetch_pr(2)).phase == "IDLE"


@pytest.mark.parametrize(
    ("checks", "main_moved", "both"),
    [(ci_checks("FAILURE"), False, []), (ci_checks()[:1], False, []), (ci_checks(), True, ["text"])],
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

    assert report["done"] == "main merged in, the CI result before it counts" and report["files_main_brings_in"] == 1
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

    assert stack.follow() == {"merged": 1, "next": 2, "branch": "branch-2", "conflict": "text"}
    assert stack.follower().once([1, 2]) == (1, 1) and not stack.label_changes
    assert stack.head(2) == before and not stack.changed_bases


def _change_a_test_on_both_sides(stack: Stack, name: str = "test_shared.py") -> None:
    """Merge a pull request whose late commit adds a test that fails on the change of the next one.

    Both change the same module, one its first line and the other its last, so Git merges them without a conflict.
    """
    module = f"tests/{name}"
    (stack.clone / "tests").mkdir()
    stack.git("switch", "-q", "branch-1")
    (stack.clone / module).write_text("# start\n\n\n\n\n# end\n", encoding="utf-8")
    stack.commit("branch-1", 5, "# end", module)
    stack.git("switch", "-q", "branch-2")
    stack.git("merge", "-q", "--no-edit", "branch-1")
    stack.commit("branch-2", 5, "# the end", module)
    test = "import pathlib, pytest\n@pytest.mark.base\ndef test_text():\n    assert 'changed by 2' not in pathlib.Path('text').read_text()"
    stack.commit("branch-1", 0, test, module)
    stack.merge()


def test_a_test_that_fails_after_the_merge_stops_the_push(stack: Stack, capsys: pytest.CaptureFixture[str]) -> None:
    """Neither side has run the test in its merged form. Nothing is pushed, no base or label changes, and no checkout is left."""
    _change_a_test_on_both_sides(stack)
    head = stack.head(2)
    exit_code, _settled = stack.follower().once([1, 2])
    report = json.loads(capsys.readouterr().out)
    assert exit_code == 1
    assert "1 failed" in report["failed_tests"] and report["done"] == "nothing was pushed"
    assert (stack.head(2), stack.changed_bases, stack.label_changes) == (head, [], [])
    assert len(stack.git("worktree", "list").splitlines()) == 1


def test_the_tests_can_be_left_out(stack: Stack) -> None:
    """For a failure that has another cause, for example a profile this computer does not hold."""
    _change_a_test_on_both_sides(stack)
    follower = stack.follower()
    follower.runs_tests = False
    (report,), _settled = follower.step([1, 2])
    assert "failed_tests" not in report and stack.head(2) == report["pushed"]


def test_only_test_modules_are_run(stack: Stack) -> None:
    """A helper both sides changed is no test module; the CI covers it."""
    _change_a_test_on_both_sides(stack, "helper.py")
    assert "tests_changed_on_both_sides" not in stack.follow()


@pytest.mark.parametrize(
    ("body", "seconds", "expected"),
    [
        ("@pytest.mark.base\ndef test_a():\n    pass\n", 60.0, (True, "passed")),
        ("def test_slow_tier():\n    assert False\n", 60.0, (True, "passed")),
        ("@pytest.mark.base\ndef test_a():\n    import time; time.sleep(60)\n", 3.0, (True, "not finished after 3 s, left to the CI")),
    ],
    ids=["a success", "no base test", "too long"],
)
def test_what_does_not_stop_a_push(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, body: str, seconds: float, expected: Tuple[bool, str]
) -> None:
    """Only a failed test does. A file the commit does not hold is passed over."""
    monkeypatch.setattr(Checkout, "SECONDS_FOR_TESTS", seconds)
    (stack.clone / "tests").mkdir()
    (stack.clone / "tests" / "test_a.py").write_text("import pytest\n" + body, encoding="utf-8")
    stack.git("add", "tests/test_a.py")
    stack.git("commit", "-q", "-m", "a test")
    assert Checkout(stack.clone).test(stack.git("rev-parse", "HEAD"), ["tests/test_a.py", "tests/test_deleted.py"]) == expected


def test_the_tests_read_the_merged_code_and_no_key(stack: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    """The tests of a merge must not import another checkout, nor ask the paid profile service."""
    monkeypatch.setenv("RENOVISOR_LPG_KEY", "a key")
    monkeypatch.setenv("PYTHONPATH", "/another/checkout")
    (stack.clone / "tests").mkdir()
    (stack.clone / "tests" / "test_a.py").write_text(
        "import os, pytest\n@pytest.mark.base\ndef test_a():\n"
        "    assert os.environ['PYTHONPATH'] == os.getcwd() and not os.environ['RENOVISOR_LPG_KEY']\n",
        encoding="utf-8",
    )
    stack.git("add", "tests/test_a.py")
    stack.git("commit", "-q", "-m", "a test")
    assert Checkout(stack.clone).test(stack.git("rev-parse", "HEAD"), ["tests/test_a.py"]) == (True, "passed")


def test_the_ci_of_the_next_one_starts_during_the_wait(stack: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    """Without a merge the wait still starts the CI of a pull request above. It looks at the CI and the labels only when due."""
    stack.pull_requests[3].update(labels=[{"name": "reviewed: opus"}], statusCheckRollup=[], baseRefName="main")
    looks: List[str] = []
    pauses: List[float] = []

    def pause(seconds: float) -> None:
        """End the wait after the third look."""
        pauses.append(seconds)
        if len(pauses) == 3:
            for number in (1, 2, 3):
                stack.pull_requests[number]["state"] = "CLOSED"

    _replace_pauses(monkeypatch, pause)
    follower = stack.follower()
    start_next_ci = follower.start_next_ci

    def look() -> None:
        """Note the look and carry it out."""
        looks.append("CI")
        start_next_ci()

    monkeypatch.setattr(follower, "start_next_ci", look)
    monkeypatch.setattr(follower, "renew_labels", lambda: looks.append("labels"))
    with pytest.raises(WrongStack):
        follower.until_all_are_merged([1, 2, 3], 0.0)
    assert "POST 3/labels" in stack.label_changes
    assert (len(pauses), looks) == (3, ["labels", "CI"])


def test_the_next_one_is_tested_before_the_merge_and_not_after_it(stack: Stack) -> None:
    """The one below got a commit that touches the same file. The CI runs on both together, and the merge changes no file."""
    stack.commit("branch-1", 4, "late fix")
    ready_to_test(stack, 1, 2)
    before, below = stack.head(2), stack.head(1)

    result = look_once(stack)

    assert (result["started"], result["merged_in"]) == (2, 1)
    tested = stack.head(2)
    assert stack.git("rev-list", "--parents", "-n", "1", tested).split()[1:] == [before, below]
    assert stack.git("show", f"{tested}:text").splitlines()[4:] == ["late fix", *Stack.LINES[5:8], "changed by 2"]
    assert not stack.label_changes, "the push itself starts the CI"

    stack.heads_before[2] = before
    follower = stack.follower()
    stack.commit("branch-1", 5, "one more")
    assert follower.ci_starter.start_next()["started"] == 2
    tested = stack.head(2)
    assert follower.ci_starter.start_next()["held"][CiRule.NOT_STARTED] == [2] and stack.head(2) == tested
    stack.heads_before.clear()

    stack.pull_requests[2]["statusCheckRollup"] = ci_checks()
    assert look_once(stack)["started"] is None
    stack.merge(1)
    report = stack.follow()
    assert (report["done"], report["files_main_brings_in"]) == ("main merged in, the CI result before it counts", 0)


def test_a_ci_that_still_runs_at_the_merge_goes_on(stack: Stack) -> None:
    """The push says ``[skip ci]``, so no new run cancels it."""
    stack.pull_requests[2]["statusCheckRollup"] = [{**check, "status": "IN_PROGRESS", "conclusion": ""} for check in ci_checks()]
    stack.merge()
    assert stack.follow()["done"] == "main merged in, the CI result before it counts"
    assert stack.git("log", "-1", "--format=%s", stack.head(2)).endswith("[skip ci]")


def test_the_label_comes_after_the_push_when_it_is_missing(stack: Stack) -> None:
    """A stacked pull request without the label gets no CI from a push."""
    stack.commit("branch-1", 4, "late fix")
    ready_to_test(stack, 1, 2)
    stack.pull_requests[2]["labels"] = [{"name": "reviewed: opus"}]
    stack.heads_before[2], stack.late_answers = stack.head(2), 3
    assert look_once(stack)["started"] == 2
    assert stack.label_changes == ["POST 2/labels"]
    assert not stack.late_answers, "the label came before GitHub showed the pushed commit"


def test_a_success_stands_when_the_one_below_changed_other_files(stack: Stack) -> None:
    """Files only one of them changed were tested there, before the merge as well as after it."""
    stack.commit("branch-1", 4, "late", file="other")
    ready_to_test(stack, 1, 2)
    before = stack.head(2)
    assert look_once(stack)["held"][CiRule.SUCCEEDED] == [1, 2]
    assert stack.head(2) == before


def test_a_new_commit_below_is_noticed_during_the_wait(stack: Stack) -> None:
    """The command remembers that #2 needs no run, but only as long as #1 stays as it is."""
    ready_to_test(stack, 1, 2)
    starter = stack.follower().ci_starter
    assert starter.start_next()["started"] is None
    stack.commit("branch-1", 4, "late fix")
    assert starter.start_next()["started"] == 2


def test_a_success_stands_until_the_one_below_is_settled(stack: Stack) -> None:
    """While that one is not reviewed or its CI failed, it will change once more."""
    stack.commit("branch-1", 4, "late fix")
    ready_to_test(stack, 2)
    before = stack.head(2)
    assert look_once(stack)["started"] is None
    ready_to_test(stack, 1)
    stack.pull_requests[1]["statusCheckRollup"] = ci_checks("FAILURE")
    assert look_once(stack)["started"] is None
    assert stack.head(2) == before
    stack.pull_requests[1]["statusCheckRollup"] = ci_checks()
    assert look_once(stack)["started"] == 2


def test_nothing_runs_again_above_one_that_is_not_settled(stack: Stack) -> None:
    """#3 also lacks a commit of #2, but #2 waits for its review and may change once more."""
    stack.commit("branch-2", 4, "late fix")
    ready_to_test(stack, 1, 3)
    before = stack.head(3)
    assert look_once(stack)["started"] is None
    assert stack.head(3) == before
    ready_to_test(stack, 2)
    assert look_once(stack)["started"] == 3


def test_what_a_person_has_to_settle_is_printed_once(stack: Stack, capsys: pytest.CaptureFixture[str]) -> None:
    """Whoever watches the output is woken by it. A repeated CI that fails again is a new problem."""
    def problems(follower: Follower) -> List[int]:
        """Look once and return the pull requests named."""
        follower.start_next_ci()
        lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
        return [line["needs_a_person"] for line in lines if "needs_a_person" in line]

    ready_to_test(stack, 1, 2, 3)
    follower = stack.follower()
    assert problems(follower) == []
    stack.pull_requests[1]["statusCheckRollup"] = ci_checks("FAILURE")
    stack.pull_requests[3]["statusCheckRollup"] = ci_checks("FAILURE")
    follower = stack.follower()
    assert problems(follower) == [1, 3]
    assert problems(follower) == []
    stack.pull_requests[1]["statusCheckRollup"] = ci_checks()
    assert problems(follower) == []
    stack.pull_requests[1]["statusCheckRollup"] = ci_checks("FAILURE")
    assert problems(stack.follower()) == [1, 3]


def test_the_pants_workflows_run_on_the_merge_and_count_after_it(stack: Stack) -> None:
    """#2 was tested before they existed. It gets the files of #1 without another CI run, then only these two run."""
    stack.commit("branch-1", 4, "late", file="other")
    ready_to_test(stack, 1, 2)
    stack.pull_requests[2]["statusCheckRollup"] = ci_checks()[:len(CI_WORKFLOWS)]
    stack.heads_before[2], stack.late_answers = stack.head(2), 4

    result = look_once(stack)

    assert not stack.late_answers, "a run by hand began before GitHub showed the pushed commit"
    stack.heads_before.clear()
    tested = stack.head(2)
    assert (result["started"], result["merged_in"]) == (2, 1)
    assert stack.git("log", "-1", "--format=%s", tested) == "Merge #1 into the pull request above it [skip ci]"
    assert stack.started == [f"tests-pants.yml {tested}", f"golden-year-in-pants.yml {tested}"] and not stack.label_changes

    stack.pull_requests[2]["statusCheckRollup"] = []
    stack.by_hand[tested] = list(PANTS_WORKFLOWS)
    stack.merge(1)
    assert stack.follow()["done"] == "main merged in, the CI result before it counts"
    pull_request, _mergeable = stack.follower().client.with_checks(2)
    assert workflows_without_success(pull_request, PANTS_WORKFLOWS) == []


@pytest.mark.parametrize(("file", "counts"), [("roadmap/notes.md", True), (".beads/issues.jsonl", True), ("notes.json", False), ("system_docs/testing.md", False)])
def test_texts_changed_on_both_sides_need_no_ci(stack: Stack, file: str, counts: bool) -> None:
    """Almost every pull request changes the list of beads, and no test reads it. One does read ``system_docs/testing.md``."""
    for number, line in ((1, 0), (2, 8)):
        stack.git("switch", "-q", f"branch-{number}")
        (stack.clone / file).parent.mkdir(exist_ok=True)
        if number == 2:
            stack.git("merge", "-q", "--no-edit", "branch-1")
        stack.commit(f"branch-{number}", line, f"text of {number}", file)
    stack.commit("branch-1", 1, "one more", file)
    ready_to_test(stack, 1, 2)
    assert (look_once(stack)["started"] is None) is counts


def test_a_conflict_with_the_one_below_is_left_to_a_person(stack: Stack) -> None:
    """Nothing is pushed, and the reason names the file."""
    stack.commit("branch-1", 8, "late fix of the line pull request 2 changes")
    ready_to_test(stack, 1, 2)
    before = stack.head(2)
    assert look_once(stack)["held"]["conflicts with branch-1 in text"] == [2]
    assert stack.head(2) == before


def test_the_reasons_are_printed_once_until_they_change(stack: Stack, capsys: pytest.CaptureFixture[str]) -> None:
    """A silent command looks like a broken one, and one that repeats itself is not read."""
    follower = stack.follower()
    follower.start_next_ci()
    assert json.loads(capsys.readouterr().out)["ci"]["held"] == {"no review": [1, 2, 3]}
    follower.start_next_ci()
    assert not capsys.readouterr().out
    ready_to_test(stack, 1)
    follower.start_next_ci()
    assert json.loads(capsys.readouterr().out)["ci"]["held"] == {CiRule.SUCCEEDED: [1], "no review": [2, 3]}


def test_only_reports_on_the_stack_are_named(stack: Stack, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """Catches a finished report that ``follow`` does not print, and one on a pull request that is no part of the stack."""
    asked: List[int] = []

    def new_reports(pull_requests: Sequence[Any]) -> List[Dict[str, Any]]:
        """Remember what was asked about, and say that the report on the last one is there."""
        asked.extend(item.number for item in pull_requests)
        return [{"pr": asked[-1], "next": "check the findings on the code"}]

    follower = stack.follower()
    follower._followed = {1, 2}  # pylint: disable=protected-access
    monkeypatch.setattr(follower.report_watch, "new_reports", new_reports)
    follower.name_new_reports()
    assert sorted(asked) == [1, 2]
    assert json.loads(capsys.readouterr().out) == {"needs_a_person": asked[-1], "because": "the review panel's report is there: check the findings on the code"}


def test_merges_are_followed_without_the_right_to_see_the_runners(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Only an administrator may ask that question. It is asked once."""
    asked: List[str] = []

    def answer(cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
        """Refuse the question about the runners."""
        asked.append(cmd[-1])
        return subprocess.CompletedProcess(list(cmd), 1, "", "gh: Resource not accessible (HTTP 403)")

    follower = stack.follower()
    monkeypatch.setattr(follower.client, "_run", answer)
    follower.start_next_ci()
    follower.start_next_ci()
    assert len(asked) == 1 and "HTTP 403" in json.loads(capsys.readouterr().out)["no_ci_starts"]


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


def test_a_merge_that_needs_a_ci_run_does_not_keep_the_old_result(stack: Stack) -> None:
    """Catches the checks from before a merge being taken for those of a merge whose CI has to run."""
    stack.commit("main", 4, "from elsewhere")
    stack.merge()
    stack.follow()

    assert classify_pr(FollowClient(repo="o/r", runner=stack.answer).fetch_pr(2)).phase == "IDLE"


@pytest.mark.parametrize("late_answers", [0, 3], ids=["at once", "after a while"])
@pytest.mark.parametrize("both_changed", [False, True], ids=["CI skipped", "CI runs"])
def test_the_label_waits_for_the_pushed_commit(stack: Stack, late_answers: int, both_changed: bool) -> None:
    """Catches ``ready to merge`` on a commit whose CI has to run, because GitHub still showed the commit before it."""
    stack.pull_requests[2]["labels"] = [{"name": "reviewed: opus"}]
    if both_changed:
        stack.commit("main", 4, "from elsewhere")
    stack.merge()
    stack.late_answers = late_answers

    assert stack.follower().once([1, 2]) == (0, 1)

    assert stack.label_changes == ([] if both_changed else ["POST 2/labels"])


def test_no_label_while_github_does_not_show_the_push(stack: Stack, capsys: pytest.CaptureFixture[str]) -> None:
    """Catches a label set by the checks of the commit before the push."""
    stack.pull_requests[2]["labels"] = [{"name": "reviewed: opus"}]
    stack.merge()
    stack.late_answers = 1000

    stack.follower().once([1, 2])

    assert not stack.label_changes and "GitHub does not show the pushed commit yet" in capsys.readouterr().out


def test_the_label_goes_before_a_push_whose_ci_has_to_run(stack: Stack) -> None:
    """Catches a pull request that stays ready to merge while GitHub is slow to show a commit nobody tested."""
    stack.pull_requests[2]["labels"] = [{"name": "reviewed: opus"}, {"name": ReadyRule.LABEL}]
    stack.commit("main", 4, "from elsewhere")
    stack.merge()
    stack.late_answers = 1000

    stack.follower().once([1, 2])

    assert stack.label_changes == ["DELETE 2/labels/ready%20to%20merge"]


def test_a_branch_that_was_moved_meanwhile_is_left_alone(stack: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a push that brings back a commit somebody dropped from the branch after it was read."""
    stack.merge()
    follower = stack.follower()
    update = follower.checkout.update

    def drop_a_commit_first(*args: Any) -> Any:
        stack.git("push", "-q", "--force", "origin", "branch-2~1:refs/heads/branch-2")
        return update(*args)

    monkeypatch.setattr(follower.checkout, "update", drop_a_commit_first)

    with pytest.raises(RuntimeError, match="stale info"):
        follower.once([1, 2])

    assert stack.head(2) == stack.git("rev-parse", "branch-2~1")


def test_nothing_is_pushed_to_main(stack: Stack) -> None:
    """Catches a pull request whose branch is main itself being updated by a push to it."""
    stack.merge()
    client = stack.follower().client
    merged, following = client.fetch_pr(1), dataclasses.replace(client.fetch_pr(2), head_ref="main")

    with pytest.raises(WrongStack, match="from main itself"):
        stack.follower().prepare(merged, following)


def test_a_stalled_git_command_is_a_failure(stack: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a connection that stalls without an error holding up the wait for good."""
    monkeypatch.setattr(Checkout, "SECONDS_PER_COMMAND", 0.0)

    with pytest.raises(RuntimeError, match="did not end within 0 s"):
        Checkout(stack.clone).git("log")


def test_waiting_follows_every_merge_and_survives_a_failing_answer(stack: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches the command ending at one failed answer of GitHub, or losing its place in the stack after a merge."""
    events = [lambda: stack.merge(1), lambda: setattr(stack, "failing_answers", 1), lambda: None, lambda: stack.merge(2), lambda: stack.merge(3)]
    _replace_pauses(monkeypatch, lambda seconds: events.pop(0)() if seconds else None)

    assert stack.follower().until_all_are_merged([1, 2, 3], seconds_between_looks=1.0) == 0

    assert not events and stack.changed_bases == ["repos/o/r/pulls/2 base=main", "repos/o/r/pulls/3 base=main"]
    assert stack.git("show", "main:text").splitlines() == ["changed by 1", "line 1", "changed by 3", *Stack.LINES[3:8], "changed by 2"]


def test_the_first_look_may_fail_as_well(stack: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches ``--wait`` ending at a failed answer to its first question, and a command without it that waits."""
    monkeypatch.setattr("scripts.pr_stack.follow.Follower", lambda _client, _checkout, dry_run, _runs_tests, _maximal_branches: stack.follower(dry_run))
    _replace_pauses(monkeypatch, lambda seconds: None)
    for number in (1, 2, 3):
        stack.merge(number)
    stack.failing_answers = 1

    assert main(["follow", "--prs", "1", "2", "3", "--wait"]) == 0

    stack.failing_answers = 1
    with pytest.raises(RuntimeError, match="HTTP 502"):
        main(["follow", "--prs", "1", "2", "3"])


def test_waiting_outlasts_a_long_outage(stack: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches the command ending in a night without a network, or asking twice a minute all through it."""
    pauses: List[float] = []
    _replace_pauses(monkeypatch, pauses.append)
    for number in (1, 2):
        stack.merge(number)
    stack.failing_answers = 12

    assert stack.follower().until_all_are_merged([1, 2], seconds_between_looks=30.0) == 0

    assert pauses == [30.0, 60.0, 120.0, 240.0, 480.0, *[600.0] * 7]


def test_a_second_outage_is_noticed_as_soon_as_the_first(stack: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches the long pause of one outage being kept after it, so that a merge hours later is seen late."""
    pauses: List[float] = []

    def pause(seconds: float) -> None:
        pauses.append(seconds)
        if len(pauses) == 3:  # GitHub has answered once since the first outage
            stack.merge(1)
            stack.merge(2)
            stack.failing_answers = 1

    _replace_pauses(monkeypatch, pause)
    monkeypatch.setattr(Follower, "renew_labels", lambda _self: None)
    stack.failing_answers = 2

    assert stack.follower().until_all_are_merged([1, 2], seconds_between_looks=30.0) == 0

    assert pauses == [30.0, 60.0, 30.0, 30.0]


def test_waiting_ends_at_an_answer_that_stays(stack: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a command that waits for ever with an expired login."""
    monkeypatch.setattr(stack, "answer", lambda cmd: subprocess.CompletedProcess(list(cmd), 1, "", "HTTP 401: Bad credentials"))

    with pytest.raises(RuntimeError, match="HTTP 401"):
        stack.follower().until_all_are_merged([1, 2], seconds_between_looks=1.0)


def test_waiting_ends_when_a_step_keeps_failing(stack: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a hopeless step repeated for ever, and failures counted together that were not in a row."""
    _replace_pauses(monkeypatch, lambda seconds: None)
    stack.merge()
    follower = stack.follower()
    several = Follower.MAXIMAL_FAILURES - 1
    outcomes = [False] * several + [True] + [False] * 1000

    def once(_numbers: Sequence[int]) -> Tuple[int, int]:
        if outcomes.pop(0):
            return 0, 0
        raise RuntimeError("the push was refused")

    monkeypatch.setattr(follower, "once", once)

    with pytest.raises(RuntimeError, match="the push was refused"):
        follower.until_all_are_merged([1, 2], seconds_between_looks=1.0)

    assert len(outcomes) == 1000 - Follower.MAXIMAL_FAILURES


def test_the_label_is_set_when_the_ci_ends_during_the_wait(stack: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a pull request that never becomes ready, because its CI was still running at the merge before it."""
    stack.pull_requests[1].update(labels=[{"name": "reviewed: opus"}], statusCheckRollup=[])
    events = [lambda: stack.pull_requests[1].update(statusCheckRollup=ci_checks()), lambda: None, lambda: stack.merge(1), lambda: stack.merge(2)]
    monkeypatch.setattr(Follower, "SECONDS_BETWEEN_LABELS", 0.0)
    _replace_pauses(monkeypatch, lambda seconds: events.pop(0)() if seconds else None)

    assert stack.follower().until_all_are_merged([1, 2], seconds_between_looks=1.0) == 0

    assert stack.label_changes[0] == "POST 1/labels"


def test_two_merges_before_the_command_runs(stack: Stack) -> None:
    """Catches the first merged pull request being taken for the one the next was built on."""
    stack.merge(1)
    stack.follow()
    stack.merge(2)

    (report,), settled = stack.follower().step([1, 2, 3])

    assert (report["merged"], report["next"], settled) == (2, 3, 2) and report["files_main_brings_in"] == 0


def test_a_list_that_is_no_stack_is_refused(stack: Stack) -> None:
    """Catches a gap in the list, and a merge into the branch below, moving a foreign change into a pull request to ``main``."""
    stack.merge(1)
    with pytest.raises(WrongStack, match="#3 targets branch-2, not the branch of #1"):
        stack.follower().step([1, 3])

    stack.pull_requests[1]["baseRefName"] = "elsewhere"
    with pytest.raises(WrongStack, match="#1 was merged into elsewhere"):
        stack.follower().step([1, 2])

    assert not stack.changed_bases


def test_a_gap_is_found_after_github_changed_the_base(stack: Stack) -> None:
    """Catches the change of a merged pull request that the list lacks being taken for the next one's own."""
    stack.merge(1)
    stack.merge(2)
    stack.pull_requests[3]["baseRefName"] = "main"
    before = stack.head(3)

    with pytest.raises(WrongStack, match="#3 was built on #2, which is merged and missing in the list"):
        stack.follower().step([1, 3])

    assert stack.head(3) == before


def test_a_foreign_merge_that_came_with_main_is_no_gap(stack: Stack) -> None:
    """Catches a refused stack because somebody merged a ``main`` with another pull request's own commits into it by hand."""
    stack.git("switch", "-q", "-c", "branch-4", "main")
    stack.commit("branch-4", 4, "foreign", file="other")
    stack.pull_requests[4] = {**stack.pull_requests[1], "number": 4, "headRefName": "branch-4"}
    stack.merge(4, squash=False)
    stack.git("switch", "-q", "branch-2")
    stack.git("merge", "-q", "--no-ff", "-m", "main by hand", "main")
    stack.git("push", "-q", "origin", "branch-2")
    stack.merge(1)

    assert stack.follow()["done"].startswith("main merged in")


def test_main_merged_by_hand_into_both_is_no_conflict(stack: Stack) -> None:
    """Catches a false conflict when the two pull requests have more than one common base."""
    stack.commit("main", 5, "from elsewhere", file="other")
    for number in (1, 2):
        stack.git("switch", "-q", f"branch-{number}")
        stack.git("merge", "-q", "--no-ff", "-m", "main by hand", "main")
        stack.git("push", "-q", "origin", f"branch-{number}")
    stack.commit("branch-1", 0, "late fix of its own line")
    stack.merge()

    assert "conflict" not in stack.follow()
    assert "late fix of its own line" in stack.git("show", f"{stack.head(2)}:text")


def test_a_dry_run_changes_nothing(stack: Stack) -> None:
    """Catches a dry run that pushes or changes a base."""
    before = stack.head(2)
    stack.merge()

    assert stack.follow(dry_run=True)["done"].startswith("main merged in")
    stack.pull_requests[2].update(labels=[{"name": "reviewed: opus"}], baseRefName="main")  # as GitHub does when it deletes the branch
    assert stack.follower(dry_run=True).once([1, 2]) == (0, 1)
    assert stack.head(2) == before and not stack.changed_bases and not stack.label_changes


def test_nothing_happens_before_the_merge_and_a_closed_one_stops_it(stack: Stack) -> None:
    """Catches work on a pull request whose predecessor is still open, or was closed without a merge."""
    follower = stack.follower()
    assert follower.step([1, 2]) == ([], 0)

    stack.pull_requests[1]["state"] = "CLOSED"
    with pytest.raises(WrongStack, match="#1 was closed without a merge"):
        follower.step([1, 2])


def test_a_pull_request_without_a_commit_is_left_alone() -> None:
    """Catches a question to GitHub about a commit the listing did not name."""
    client = FollowClient(repo="o/r", runner=lambda cmd: pytest.fail(f"asked {cmd}"))
    raw = {"number": 1, "headRefName": "a", "baseRefName": "main"}
    assert not client.carried_checks.fill_in(parse_pr_snapshot(raw)).checks


@pytest.mark.parametrize("where", ["the look at the lowest one", "a later step"])
def test_after_too_many_questions_it_asks_none_for_ten_minutes(
    stack: Stack, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], where: str
) -> None:
    """Who goes on asking may be shut out by GitHub. However often it refuses, the command does not end."""
    refusals = [RuntimeError("gh: API rate limit exceeded for user (HTTP 403)")] * (Follower.MAXIMAL_FAILURES + 1)
    pauses: List[float] = []
    follower = stack.follower()
    client, name = (follower.client, "fetch_pr") if where == "the look at the lowest one" else (follower, "label_for_the_panel")
    as_before = getattr(client, name)

    def refuse(*arguments: Any) -> Any:
        """Refuse as often as planned, then answer."""
        if refusals:
            raise refusals.pop()
        return as_before(*arguments)

    def pause(seconds: float) -> None:
        """Note the pause and end the wait once GitHub answers again."""
        pauses.append(seconds)
        if not refusals and seconds < Follower.MAXIMAL_SECONDS_BETWEEN_LOOKS:
            raise KeyboardInterrupt

    monkeypatch.setattr(client, name, refuse)
    _replace_pauses(monkeypatch, pause)
    with pytest.raises(KeyboardInterrupt):
        follower.until_all_are_merged([1, 2], 1.0)
    assert pauses == [Follower.MAXIMAL_SECONDS_BETWEEN_LOOKS] * (Follower.MAXIMAL_FAILURES + 1) + [1.0]
    assert capsys.readouterr().out.count("no_answer") == Follower.MAXIMAL_FAILURES + 1
