"""Tests of the rule that labels pull requests for the review panel (``scripts/pr_stack/panel.py``)."""

import json
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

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
        #: The branch of every pull request, newest commit first: name, number of parents, files. The panel saw ``seen``.
        self.commits: List[Tuple[str, int, List[Dict[str, Any]]]] = []
        self.seen, self.result = "", "61 findings, 24 led to a change"
        self.marked: List[str] = []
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
        elif "/statuses/" in " ".join(cmd):
            self.marked.append(" ".join(cmd[4:]))
        elif path.endswith("/status"):
            context = "review panel" if path.split("/")[-2] == self.seen else "another check"
            out = json.dumps({"statuses": [{"context": context, "description": self.result}]})
        elif "/commits/" in path:
            names = [name for name, _, _ in self.commits]
            at = next(index for index, name in enumerate(names) if name.startswith(path.split("/")[-1]))
            before = [{"sha": sha} for sha in [*names[at + 1:at + 2], "merged"][:self.commits[at][1]]]
            out = json.dumps({"sha": names[at], "parents": before, "files": self.commits[at][2]})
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


@pytest.mark.parametrize(
    ("lines", "moved", "reason"),
    [
        (114, 81, "114 lines of Python in hisim/ changed after the panel's round"),
        (101, 0, "101 lines of Python in hisim/ changed after the panel's round"),
        (43, 0, None),
        (100, 0, None),
        (31, 2, "31 lines of Python in hisim/ and 2 golden references changed after the panel's round"),
        (30, 2, None),
        (0, 81, None),
    ],
)
def test_another_round_takes_more_than_small_fixes(lines: int, moved: int, reason: Optional[str]) -> None:
    """Catches a second round for small fixes or for an update of the golden references, and none for a rewritten calculation."""
    files = [ChangedFile("hisim/a.py", "modified", lines), ChangedFile("tests/test_a.py", "modified", 500)]
    files += [ChangedFile(f"golden_references/{number}.json", "modified", 2) for number in range(moved)]
    assert PanelRule.reason_for_another_round(files) == reason


def _after_a_round(lines: int, seen: str = "c1", **fields: Any) -> FakeGitHub:
    """A pull request the panel saw at ``seen``, changed in ``c2``, then merged with ``main``, which brought 900 lines."""
    def code(number: int) -> List[Dict[str, Any]]:
        return [{"filename": "hisim/a.py", "status": "modified", "changes": number}]

    labels = [{"name": "reviewed: opus"}, {"name": PanelRule.DONE_LABEL}, {"name": PanelClient.READY_LABEL}]
    github = FakeGitHub({7: _large()}, {7: [{"event": "labeled", "label": {"name": PanelRule.LABEL}}]}, **{"headRefOid": "c3", "labels": labels, **fields})
    github.commits, github.seen = [("c3", 2, code(900)), ("c2", 1, code(lines)), ("c1", 1, code(800)), ("c0", 0, [])], seen
    return github


def test_much_new_code_after_a_round_goes_to_the_panel_again() -> None:
    """Catches a pull request the owner merges although the panel never saw the calculation it now holds."""
    github = _after_a_round(lines=114)

    assert github.label()["labelled"] == [{"pr": 7, "reason": "114 lines of Python in hisim/ changed after the panel's round"}]
    assert github.labelled == ["7 labels[]=review: panel"]
    assert [path.split("/")[-1] for path in github.unlabelled] == ["ready%20to%20merge", "reviewed%3A%20panel"]


@pytest.mark.parametrize(("rounds", "is_asked"), [(1, True), (2, False), (3, False)])
def test_the_fixes_of_the_second_round_need_no_third(rounds: int, is_asked: bool) -> None:
    """Catches a pull request that never gets out of the panel because each round's fixes ask for the next."""
    github = _after_a_round(lines=114)
    github.events[7] += [{"event": "labeled", "label": {"name": PanelRule.DONE_LABEL}}] * rounds

    assert bool(github.label()["labelled"]) is is_asked


@pytest.mark.parametrize(("lines", "seen"), [(43, "c1"), (114, "c3"), (114, "rebased away")])
def test_small_fixes_merges_and_a_rebase_need_no_other_round(lines: int, seen: str) -> None:
    """Catches the lines of a merge being counted, those the panel saw, or all of them when its version is gone."""
    github = _after_a_round(lines, seen)

    assert not github.label()["labelled"] and not github.labelled and not github.unlabelled


@pytest.mark.parametrize(
    ("result", "is_asked"),
    [("#7: 61 findings", True), ("#6: 61 findings", False), ("#70: 61 findings", False), ("61 findings", True)],
    ids=["its own", "of the one below", "of one whose number begins alike", "from before the numbers"],
)
def test_the_round_of_the_one_below_is_not_its_own(result: str, is_asked: bool) -> None:
    """After a rebase its own mark is gone, and the search along the branch reaches the pull request below."""
    github = _after_a_round(lines=114)
    github.result = result
    assert bool(github.label()["labelled"]) is is_asked


def test_the_reason_for_another_round_reaches_the_command_next() -> None:
    """Catches ``ready to merge`` on a pull request between the change and the hourly run of the rule."""
    github = _after_a_round(lines=114)

    [pull_request] = github.client.open_pull_requests()

    assert "114 lines" in (github.client.still_to_be_asked(pull_request) or "")


def test_the_version_the_panel_saw_is_marked_by_its_full_name() -> None:
    """Catches the short name of the report, which GitHub refuses for a status."""
    github = _after_a_round(lines=1)
    github.commits = [("c1" + "0" * 38, 0, [])]

    github.client.record_round(7, "c1", "30 findings, 11 led to a change")

    assert len(github.marked) == 1
    marked = github.marked[0]
    assert f"statuses/c1{'0' * 38} " in marked and "context=review panel" in marked
    assert "description=#7: 30 findings, 11 led to a change" in marked and "state=success" in marked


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
