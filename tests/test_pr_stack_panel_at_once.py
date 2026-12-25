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


@pytest.mark.parametrize("change", [{"isDraft": True}, {"labels": [*REVIEWED, {"name": PanelRule.LABEL}]}], ids=["a draft", "it has the label"])
def test_who_is_passed_over(stack: Stack, asked: List[int], change: Dict[str, Any]) -> None:
    """A draft may still change, and one the panel looks at already needs no second label."""
    stack.pull_requests[2].update({"labels": REVIEWED, **change})
    stack.follower().label_for_the_panel()
    assert not asked and not stack.label_changes


def test_after_a_merge_it_waits_for_the_preparation(stack: Stack, asked: List[int]) -> None:
    """GitHub lets the next one target ``main`` at once and shows the merged lines as its own, which could reach the panel's limit."""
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
