"""Tests of ``follow`` sending a pull request to the review panel as soon as its first review is done."""

from pathlib import Path
from typing import Any, Dict, List

import pytest

from scripts.pr_stack.follow import Follower
from scripts.pr_stack.panel import ChangedFile, PanelRule
from tests.pr_stack_repository import Stack

pytestmark = pytest.mark.base

REVIEWED: List[Dict[str, Any]] = [{"name": "reviewed: opus"}]


@pytest.fixture(name="stack")
def stack_fixture(tmp_path: Path) -> Stack:
    """Provide a stack of three pull requests."""
    return Stack(tmp_path)


@pytest.fixture(name="asked")
def asked_fixture(monkeypatch: pytest.MonkeyPatch) -> List[int]:
    """Let every pull request change 101 lines of the package, and list those GitHub is asked about."""
    asked: List[int] = []

    def changed_files(_self: Any, pr_number: int) -> List[ChangedFile]:
        """Note the question and answer it."""
        asked.append(pr_number)
        return [ChangedFile("hisim/simulator.py", "modified", 101)]

    monkeypatch.setattr("scripts.pr_stack.panel.PanelClient.changed_files", changed_files)
    return asked


def test_the_first_review_sends_it_to_the_panel_at_the_next_look(stack: Stack, asked: List[int], capsys: pytest.CaptureFixture[str]) -> None:
    """Before the review nothing happens, and afterwards the label is set once, whether it targets ``main`` or another one."""
    follower = stack.follower()
    follower.label_for_the_panel()
    assert not asked and not stack.label_changes

    stack.pull_requests[1]["labels"] = stack.pull_requests[2]["labels"] = REVIEWED
    follower.label_for_the_panel()

    assert [change for change in stack.label_changes if change.startswith("POST")] == ["POST 1/labels", "POST 2/labels"]
    assert capsys.readouterr().out.count("to_the_panel") == 2


def test_github_is_asked_again_only_after_a_change(stack: Stack, asked: List[int]) -> None:
    """The script looks twice a minute at dozens of pull requests, and GitHub limits the questions of an hour."""
    stack.pull_requests[2]["labels"] = REVIEWED
    follower = stack.follower()
    follower.label_for_the_panel()
    follower.label_for_the_panel()
    assert asked == [2]
    stack.commit("branch-2", 5, "one more line")
    follower.label_for_the_panel()
    assert asked == [2, 2]
    stack.pull_requests[2]["baseRefName"] = "branch-3"
    follower.label_for_the_panel()
    assert asked == [2, 2, 2], "against another target it changes other lines"


def test_a_reviewed_draft_goes_to_the_panel_once_it_is_ready(stack: Stack, asked: List[int]) -> None:
    """Marking it ready changes neither its commit nor its labels."""
    stack.pull_requests[2].update({"labels": REVIEWED, "isDraft": True})
    follower = stack.follower()
    follower.label_for_the_panel()
    assert not asked
    stack.pull_requests[2]["isDraft"] = False
    follower.label_for_the_panel()
    assert asked == [2]


def test_one_without_an_answer_holds_up_no_other(stack: Stack, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """At first GitHub cannot list the files of the lowest one, later it can."""
    answers = {1: False}

    def changed_files(_self: Any, pr_number: int) -> List[ChangedFile]:
        """Fail for a pull request without an answer."""
        if not answers.get(pr_number, True):
            raise RuntimeError("HTTP 500")
        return [ChangedFile("hisim/simulator.py", "modified", 101)]

    monkeypatch.setattr("scripts.pr_stack.panel.PanelClient.changed_files", changed_files)
    stack.pull_requests[1]["labels"] = stack.pull_requests[2]["labels"] = REVIEWED
    follower = stack.follower()
    follower.label_for_the_panel()
    assert [change for change in stack.label_changes if change.startswith("POST")] == ["POST 2/labels"]
    assert '"no_answer_about": 1' in capsys.readouterr().out
    answers[1] = True
    follower.label_for_the_panel()
    assert "POST 1/labels" in stack.label_changes


def test_too_many_questions_end_the_look_at_once(stack: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    """GitHub would refuse the next question too, for the panel's rule as for the CI."""
    asked: List[int] = []

    def refuse(_self: Any, pr_number: int) -> Any:
        """Note the question and refuse it."""
        asked.append(pr_number)
        raise RuntimeError("gh: API rate limit exceeded for user (HTTP 403)")

    monkeypatch.setattr("scripts.pr_stack.panel.PanelClient.changed_files", refuse)
    monkeypatch.setattr("scripts.pr_stack.next_up.NextClient.with_checks", refuse)
    stack.pull_requests[1]["labels"] = stack.pull_requests[2]["labels"] = REVIEWED
    follower = stack.follower()
    with pytest.raises(RuntimeError, match="rate limit"):
        follower.label_for_the_panel()
    assert asked == [1]
    with pytest.raises(RuntimeError, match="rate limit"):
        follower.start_next_ci()


def test_the_repeated_look_leaves_out_the_checks_of_the_unreviewed(stack: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a look that asks GitHub about the checks of every open pull request twice a minute."""
    stack.pull_requests[1]["labels"] = []
    monkeypatch.setattr("scripts.pr_stack.next_up.NextClient.with_checks", lambda _self, number: pytest.fail(f"asked for the checks of {number}"))
    stack.follower().renew_labels()


@pytest.mark.parametrize("change", [{"isDraft": True}, {"labels": [*REVIEWED, {"name": PanelRule.LABEL}]}], ids=["a draft", "it has the label"])
def test_who_is_passed_over(stack: Stack, asked: List[int], change: Dict[str, Any]) -> None:
    """A draft may still change, and one the panel looks at already needs no second label."""
    stack.pull_requests[2].update({"labels": REVIEWED, **change})
    stack.follower().label_for_the_panel()
    assert not asked and not stack.label_changes


def test_after_a_merge_it_waits_for_the_preparation(stack: Stack, asked: List[int]) -> None:
    """The next one targets ``main`` at once, and GitHub shows the merged lines as its own, which could reach the panel's limit."""
    stack.merge()
    stack.pull_requests[2].update({"labels": REVIEWED, "baseRefName": "main"})
    follower = stack.follower()
    follower.label_for_the_panel()
    assert not asked

    stack.follow()
    follower.label_for_the_panel()
    assert asked == [2]


def test_a_dry_run_sets_no_label(stack: Stack, asked: List[int], capsys: pytest.CaptureFixture[str]) -> None:
    """It only names the pull request."""
    stack.pull_requests[2]["labels"] = REVIEWED
    stack.follower(dry_run=True).label_for_the_panel()
    assert asked == [2] and not stack.label_changes and '"pr": 2' in capsys.readouterr().out


def test_the_waiting_command_applies_the_rule(stack: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a rule nobody calls. It comes before ``ready to merge``, which the panel's label rules out."""
    calls: List[str] = []

    def stop(_seconds: float) -> None:
        """End the wait after the first look."""
        raise KeyboardInterrupt

    for name in ("label_for_the_panel", "renew_labels", "start_next_ci", "name_new_reports"):
        monkeypatch.setattr(Follower, name, lambda _self, name=name: calls.append(name))
    monkeypatch.setattr("scripts.pr_stack.follow.time.sleep", stop)
    with pytest.raises(KeyboardInterrupt):
        stack.follower().until_all_are_merged([1, 2], 0.0)
    assert calls == ["label_for_the_panel", "renew_labels", "start_next_ci", "name_new_reports"]
