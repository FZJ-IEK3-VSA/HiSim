"""Tests of the rule that labels pull requests for the review panel (``scripts/pr_stack/panel.py``)."""

import json
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import pytest

from scripts.pr_stack import __main__ as command_line
from scripts.pr_stack.panel import ChangedFile, PanelClient, PanelRule, label_for_panel

pytestmark = pytest.mark.base

GOLDEN = "golden_references/basic_household__one_week_60s.json"


class FakeGitHub:
    """Answers the ``gh`` calls of :class:`PanelClient` and records the labels it is asked to set."""

    def __init__(self, files: Dict[int, List[Dict[str, Any]]], events: Dict[int, List[Dict[str, Any]]], **pull_request: Any) -> None:
        """Hold one open pull request per entry of ``files``; ``pull_request`` overrides fields of all of them."""
        self.files, self.events, self.pull_request = files, events, pull_request
        self.labelled: List[str] = []
        self.unlabelled: List[str] = []
        self.client = PanelClient(runner=self.answer)

    def answer(self, cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
        """Answer one command like ``gh``."""
        path = cmd[-1]
        out = ""
        if cmd[1:3] == ["pr", "list"]:
            out = json.dumps([
                {"number": number, "headRefName": "bot/x", "baseRefName": "main", "headRefOid": "a", "state": "OPEN",
                 "isDraft": False, "labels": [{"name": "reviewed: opus"}], **self.pull_request}
                for number in self.files
            ])
        elif "/files" in path or "/events" in path:
            number = int(path.split("/")[-2])
            items = self.files[number] if "/files" in path else self.events.get(number, [])
            out = "\n".join(json.dumps(item, ensure_ascii=False) for item in items)
        elif "POST" in cmd:
            self.labelled.append(f"{cmd[4].split('/')[-2]} {path}")
        elif "DELETE" in cmd:
            self.unlabelled.append(path)
        return subprocess.CompletedProcess(list(cmd), 0, out, "")

    def label(self, dry_run: bool = False) -> Dict[str, Any]:
        """Apply the rule to every open pull request."""
        return label_for_panel(self.client, self.client.open_pull_requests(), dry_run)


def _large() -> List[Dict[str, Any]]:
    """The files of a pull request the panel should see."""
    return [{"filename": "hisim/components/weather.py", "status": "modified", "changes": 101}]


@pytest.mark.parametrize(
    ("files", "reason"),
    [
        ([ChangedFile("hisim/a.py", "modified", 60), ChangedFile("hisim/b.py", "added", 41)], "101 changed lines of Python in hisim/"),
        ([ChangedFile("hisim/a.py", "modified", 100)], None),
        ([ChangedFile("tests/test_a.py", "modified", 900), ChangedFile("hisim/a.yaml", "modified", 900)], None),
        ([ChangedFile("hisim/a.py", "removed", 2000), ChangedFile("hisim/b.py", "modified", 100)], None),
        ([ChangedFile("hisim/a.py", "removed", 2000), ChangedFile("hisim/b.py", "modified", 101)], "101 changed lines of Python in hisim/"),
        ([ChangedFile(GOLDEN, "modified", 2)], "1 golden references changed"),
        ([ChangedFile(GOLDEN, "added", 900), ChangedFile("golden_references/manifest.json", "modified", 9)], None),
        ([ChangedFile("golden_references/README.md", "modified", 9)], None),
    ],
    ids=["101 lines", "100 lines", "tests and data", "a deleted file", "a deleted file and 101 lines", "a moved result", "a new reference", "the readme"],
)
def test_the_rule_asks_for_much_code_or_moved_results(files: List[ChangedFile], reason: Optional[str]) -> None:
    """Catches a rule that counts tests or data, or that misses a result that moved."""
    assert PanelRule.reason_for("bot/x", files) == reason


@pytest.mark.parametrize("branch", ["bless/golden-1", "dependabot/pip/x"])
def test_generated_pull_requests_are_not_reviewed(branch: str) -> None:
    """Catches a golden update, which always moves results, going to the panel."""
    assert PanelRule.reason_for(branch, [ChangedFile(GOLDEN, "modified", 2)]) is None


def test_only_the_selected_pull_requests_get_the_label() -> None:
    """Catches the label being set on every pull request, or on none."""
    small = [{"filename": "hisim/a.py", "status": "modified", "changes": 3}]
    github = FakeGitHub({7: _large(), 8: small}, {})

    result = github.label()

    assert result["labelled"] == [{"pr": 7, "reason": "101 changed lines of Python in hisim/"}]
    assert github.labelled == ["7 labels[]=review: panel"]


def test_a_line_separator_in_a_diff_is_no_line_end() -> None:
    """Catches one unusual character in one pull request ending the hourly run for all."""
    github = FakeGitHub({7: [{**_large()[0], "patch": "+a\u2028b"}]}, {})

    assert [entry["pr"] for entry in github.label()["labelled"]] == [7]


def test_a_label_that_was_taken_off_stays_off() -> None:
    """Catches the hourly run asking for a second round, or overruling a person who decided against the first."""
    taken_off = [{"event": "labeled", "label": {"name": PanelRule.LABEL}}, {"event": "unlabeled", "label": {"name": PanelRule.LABEL}}]
    github = FakeGitHub({7: _large()}, {7: taken_off})

    assert github.label() == {"dry_run": False, "labelled": [], "waiting_for_review": [], "had_it_before": [7]}
    assert not github.labelled


@pytest.mark.parametrize("fields", [{"isDraft": True}, {"labels": [{"name": PanelRule.LABEL}]}], ids=["draft", "has the label"])
def test_drafts_and_labelled_pull_requests_are_passed_over(fields: Dict[str, Any]) -> None:
    """Catches unfinished work going to the panel, and a label being set again every hour."""
    github = FakeGitHub({7: _large()}, {}, **fields)

    assert not github.label()["labelled"] and not github.labelled


def test_the_panel_waits_for_the_first_review() -> None:
    """Catches the panel spending hours on faults a first review would have found."""
    github = FakeGitHub({7: _large()}, {}, labels=[{"name": "run-ci"}])

    assert github.label() == {"dry_run": False, "labelled": [], "waiting_for_review": [7], "had_it_before": []}
    assert not github.labelled


def test_a_pull_request_for_the_panel_is_not_ready_to_merge() -> None:
    """Catches both labels on one pull request, so that it is merged before the panel has looked."""
    github = FakeGitHub({7: _large()}, {}, labels=[{"name": "reviewed: opus"}, {"name": PanelClient.READY_LABEL}])

    github.label()

    assert github.labelled == ["7 labels[]=review: panel"]
    assert github.unlabelled == ["repos/FZJ-IEK3-VSA/HiSim/issues/7/labels/ready%20to%20merge"]


def test_a_dry_run_changes_nothing() -> None:
    """Catches a dry run that sets the label it only reports."""
    github = FakeGitHub({7: _large()}, {})

    assert github.label(dry_run=True)["labelled"] and not github.labelled


def test_the_command_line_needs_a_choice_and_the_workflow_uses_it() -> None:
    """Catches a call without pull requests labelling them all, and the hourly workflow naming a command that is gone."""
    with pytest.raises(SystemExit):
        command_line.build_parser().parse_args(["panel"])
    workflow = (Path(__file__).resolve().parents[1] / ".github" / "workflows" / "panel-labels.yml").read_text(encoding="utf-8")
    [call] = [line.split("scripts.pr_stack ")[1].split() for line in workflow.splitlines() if "-m scripts.pr_stack " in line]
    assert command_line.build_parser().parse_args(call).all_open
