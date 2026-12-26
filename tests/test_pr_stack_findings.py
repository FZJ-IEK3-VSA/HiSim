"""Tests of the commands that fetch and settle the review panel's findings (``scripts/pr_stack/findings.py``)."""

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Sequence

import pytest

from scripts.pr_stack import __main__ as command_line, findings
from scripts.pr_stack.findings import Incomplete, Judgement, LensRow, Report, ReportWatch, ReviewFolder, Step, Value, Verdict, lens_summary, rows_of_round

pytestmark = pytest.mark.base

HEAD = "7990539cace7"
#: Three lenses; the first finding was made by two of them, and "raised by" also names the third for another claim.
REPORT = f"""# Review
**Reviewed head:** `{HEAD}`

| reviewer | findings | verdict | model | what it says |
|---|---|---|---|---|
| `dsh-hunter:wiring` | 1 | changes | `model-a` | one |
| `dsh-hunter:bug-fix` | 2 | changes | `model-b` | two |
| `dsh-hunter:performance` | 0 | fine | `model-a` | none |

## Findings by file (deduplicated) (2)

- **[defect·high]** `hisim/a.py:1` — the offset is not checked.  _(dsh-hunter:wiring)_  **[raised by 3 arms: dsh-hunter:performance]**
  - _dsh-hunter:bug-fix said:_ the offset may be 15.
- **[question·low]** `hisim/b.py:2` — is this used?  _(dsh-hunter:bug-fix)_
"""
VERDICTS = 'finding,verdict,value,reason\nR2,answered,none,"used in c.py"\nR1,valid,small-fix,"shown, with an input of 15"\n'


@pytest.fixture(name="reviews")
def fixture_reviews(tmp_path: Path) -> ReviewFolder:
    """A folder with the report on #7 and the verdicts on it."""
    reviews = ReviewFolder(tmp_path)
    reviews.report_file(7).write_text(REPORT, encoding="utf-8")
    reviews.verdict_file(7, HEAD).write_text(VERDICTS, encoding="utf-8")
    return reviews


@pytest.fixture(name="removed")
def fixture_removed(monkeypatch: pytest.MonkeyPatch) -> List[str]:
    """Stand in for GitHub, with #7 at the panel and #8 not; collects what is changed there, the labels taken off as paths."""
    removed: List[str] = []

    def answer(cmd: Sequence[str], **_: Any) -> subprocess.CompletedProcess[str]:
        """Answer one command like ``gh``."""
        listed = [
            {"number": number, "headRefName": "x", "baseRefName": "main", "headRefOid": HEAD + "0" * 28, "state": "OPEN", "isDraft": False,
             "labels": [{"name": label}]}
            for number, label in ((7, "reviewed: panel" if removed else "review: panel"), (8, "reviewed: opus"))
        ]
        if "DELETE" in cmd:
            removed.append(cmd[-1])
        elif "POST" in cmd:
            removed.append(" ".join(cmd[4:]))
        return subprocess.CompletedProcess(list(cmd), 0, json.dumps(listed if "list" in cmd else {"sha": HEAD + "0" * 28}), "")

    for name in ("StackClient", "PanelClient"):
        client = getattr(findings, name)
        monkeypatch.setattr(findings, name, lambda repo, client=client: client(repo=repo, runner=answer))
    return removed


def _fetching(monkeypatch: pytest.MonkeyPatch, exit_code: int, told: str = "") -> None:
    """Let the script that fetches a report end with an exit code and a message."""
    monkeypatch.setattr(findings.subprocess, "run", lambda command, **_: subprocess.CompletedProcess(command, exit_code, "", told))


def test_a_claim_counts_for_the_lenses_that_made_it() -> None:
    """The list "raised by" does not count, and a lens that found nothing is still known to have taken part."""
    report = Report.parse(REPORT)
    assert report.head == HEAD
    assert report.models == {"wiring": "model-a", "bug-fix": "model-b", "performance": "model-a"}
    assert report.findings == (("wiring", "bug-fix"), ("bug-fix",))


def test_a_lens_with_a_mark_behind_its_name_is_read_like_the_others() -> None:
    """Catches a report that cannot be settled because one of its lenses wrote about an older version."""
    marked = REPORT.replace("`dsh-hunter:bug-fix` |", "`dsh-hunter:bug-fix` ⚠️stale |").replace("(dsh-hunter:bug-fix)", "(dsh-hunter:bug-fix ⚠️stale)")
    marked = marked.replace("_dsh-hunter:bug-fix said:_", "_dsh-hunter:bug-fix ⚠️stale said:_")
    assert "stale" in marked
    assert Report.parse(marked) == Report.parse(REPORT)


@pytest.mark.parametrize("wrong", [REPORT.replace("**Reviewed head:**", "Head:"), REPORT.replace("_(dsh-hunter:bug-fix)_", ""),
                                   REPORT.replace("_(dsh-hunter:bug-fix)_", "_(dsh-hunter:unknown)_")], ids=["no version", "no lens", "unknown lens"])
def test_a_report_in_another_form_is_refused(wrong: str) -> None:
    """A changed form must not end in a table with wrong counts."""
    with pytest.raises(ValueError):
        Report.parse(wrong)


def test_the_verdicts_are_read_in_the_order_of_the_report(reviews: ReviewFolder) -> None:
    """The file may list them in any order."""
    assert reviews.judgements(7, reviews.report(7)) == [
        Judgement(1, Verdict.VALID, Value.SMALL_FIX, "shown, with an input of 15"),
        Judgement(2, Verdict.ANSWERED, Value.NONE, "used in c.py"),
    ]


@pytest.mark.parametrize("text", [None, VERDICTS.replace("R2", "R3"), VERDICTS.replace("R2", "R1"), VERDICTS.replace("answered", "maybe"), "finding\n1\n"],
                         ids=["no file", "one missing", "one twice", "unknown word", "missing column"])
def test_a_round_without_all_verdicts_stays_open(reviews: ReviewFolder, removed: List[str], text: Any) -> None:
    """Neither the table nor the label changes."""
    path = reviews.verdict_file(7, HEAD)
    path.unlink()
    if text is not None:
        path.write_text(text, encoding="utf-8")
    with pytest.raises(SystemExit, match="#7 stays with the panel"):
        command_line.main(["settle", "--pr", "7", "--acted", "--folder", str(reviews.folder)])
    assert not removed and not reviews.table()


def test_verdicts_of_an_earlier_round_do_not_count(reviews: ReviewFolder) -> None:
    """A new report on another version needs verdicts of its own, also with the same number of findings."""
    reviews.report_file(7).write_text(REPORT.replace(HEAD, "bb5114d1a6d1"), encoding="utf-8")
    with pytest.raises(Incomplete, match="bb5114d1a6d1-verdicts.csv"):
        reviews.judgements(7, reviews.report(7))


def test_settling_fills_the_table_and_takes_the_label_off(reviews: ReviewFolder, removed: List[str]) -> None:
    """Settling the same round again replaces its rows instead of counting them twice."""
    for _ in range(2):
        assert command_line.main(["settle", "--pr", "7", "--acted", "1", "--folder", str(reviews.folder)]) == 0
    table = reviews.table()
    assert [(row.lens, row.finding, row.raised_by, row.verdict, row.acted_on) for row in table] == [
        ("wiring", 0, 0, "", ""), ("bug-fix", 0, 0, "", ""), ("performance", 0, 0, "", ""),
        ("wiring", 1, 2, "valid", "yes"), ("bug-fix", 1, 2, "valid", "yes"), ("bug-fix", 2, 1, "answered", "no"),
    ]
    assert table[3] == LensRow(7, HEAD, "wiring", "model-a", 1, 2, "valid", "small-fix", "yes", "shown, with an input of 15")
    assert len(removed) == 6 and removed[:3] == removed[3:]
    marked, added, taken_off = removed[:3]
    assert f"statuses/{HEAD}{'0' * 28} " in marked and "description=#7: 2 findings, 1 led to a change" in marked
    assert added.endswith("issues/7/labels -f labels[]=reviewed: panel") and taken_off.endswith("issues/7/labels/review%3A%20panel")


def test_an_old_report_does_not_end_a_second_round(reviews: ReviewFolder, removed: List[str], monkeypatch: pytest.MonkeyPatch) -> None:
    """Until the new report is there, the newest one is that of the first round, whose verdicts are complete."""
    _fetching(monkeypatch, 0)
    report = reviews.report(7)
    reviews.add(rows_of_round(7, report, reviews.judgements(7, report), [1]))

    with pytest.raises(SystemExit, match="asked again since"):
        command_line.main(["settle", "--pr", "7", "--acted", "1", "--folder", str(reviews.folder)])
    [pull_request] = [item for item in findings.StackClient(repo="a/b").open_pull_requests() if item.number == 7]
    assert not removed and "not over" in findings.state_of(pull_request, reviews)["next"]


def test_a_finding_the_report_does_not_have_cannot_have_led_to_a_change(reviews: ReviewFolder) -> None:
    """A mistyped number is refused."""
    report = reviews.report(7)
    with pytest.raises(Incomplete, match="no finding"):
        rows_of_round(7, report, reviews.judgements(7, report), [3])


def test_the_sums_put_the_most_useful_lens_first(reviews: ReviewFolder) -> None:
    """A useful finding that two lenses made counts for both, but for neither alone."""
    report = reviews.report(7)
    rows = rows_of_round(7, report, reviews.judgements(7, report), [1]) + [
        LensRow(9, "c", "wiring", "model-a", 0), LensRow(9, "c", "wiring", "model-a", 1, 1, "partly", "decision", "no", "x")
    ]
    lines: Dict[str, Dict[str, Any]] = {line["lens"]: line for line in lens_summary(rows)}
    assert list(lines) == ["wiring", "bug-fix", "performance"]
    assert lines["wiring"] == {"lens": "wiring", "rounds": 2, "findings": 2, "valid": 1, "partly": 1, "invalid": 0, "answered": 0,
                               "useful": 2, "useful_alone": 1, "acted_on": 1}
    assert (lines["bug-fix"]["useful"], lines["bug-fix"]["useful_alone"]) == (1, 0)
    assert (lines["performance"]["rounds"], lines["performance"]["findings"]) == (1, 0)


def test_lenses_prints_the_table(reviews: ReviewFolder, capsys: pytest.CaptureFixture[str]) -> None:
    """Before the first settled round it says so."""
    command_line.main(["lenses", "--folder", str(reviews.folder)])
    assert "No round is settled yet." in capsys.readouterr().out
    report = reviews.report(7)
    reviews.add(rows_of_round(7, report, reviews.judgements(7, report), []))
    command_line.main(["lenses", "--folder", str(reviews.folder)])
    assert "| wiring | 1 | 1 | 1 | 0 | 0 | 0 | 1 | 0 | 0 |" in capsys.readouterr().out


@pytest.mark.parametrize(("exit_code", "judged", "expected"), [(3, True, "wait"), (0, False, "check the findings"), (0, True, "discuss and fix")],
                         ids=["round runs", "report is new", "report is judged"])
def test_findings_says_what_comes_next(
    reviews: ReviewFolder, removed: List[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    exit_code: int, judged: bool, expected: str,
) -> None:
    """Only the pull request with the panel's label is looked at, and nothing on GitHub changes."""
    if not judged:
        reviews.verdict_file(7, HEAD).unlink()
    _fetching(monkeypatch, exit_code)
    assert command_line.main(["findings", "--folder", str(reviews.folder)]) == 0
    states = json.loads(capsys.readouterr().out)
    assert [state["pr"] for state in states] == [7]
    assert states[0]["next"].startswith(expected)
    assert "reviewed_an_older_version" not in states[0]
    assert not removed


def test_findings_waits_for_a_report_nobody_has_judged(
    reviews: ReviewFolder, removed: List[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """With ``--wait`` it looks again until the round is over."""
    reviews.verdict_file(7, HEAD).unlink()
    monkeypatch.setattr(ReviewFolder, "fetch", lambda self, number, answers=iter([False, False, True]): next(answers))
    waited: List[float] = []
    monkeypatch.setattr(findings.time, "sleep", waited.append)
    command_line.main(["findings", "--wait", "--interval", "9", "--folder", str(reviews.folder)])
    assert waited == [9.0, 9.0]
    assert json.loads(capsys.readouterr().out)[0]["findings"] == 2
    assert not removed


def test_a_report_is_named_once_per_round(reviews: ReviewFolder, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a report that is named at every look, one that is never named, and a second round that stays silent."""
    fetched: List[int] = []
    is_over = {7: False, 9: False}

    def fetch(_reviews: ReviewFolder, number: int) -> bool:
        """Remember the question and say whether the round is over."""
        fetched.append(number)
        return is_over[number]

    monkeypatch.setattr(ReviewFolder, "fetch", fetch)
    for number in (7, 9):
        reviews.report_file(number).write_text(REPORT, encoding="utf-8")
    reviews.verdict_file(7, HEAD).unlink()
    watch = ReportWatch(reviews)

    def named(**labels: str) -> List[int]:
        """Return which of #7, #8 and #9 are named at a look, with one label each."""
        numbers = {"seven": 7, "eight": 8, "nine": 9}
        pull_requests = [SimpleNamespace(number=numbers[name], labels=[label], head_sha=HEAD + "0" * 28) for name, label in labels.items()]
        return [state["pr"] for state in watch.new_reports(pull_requests)]  # type: ignore[arg-type]

    at_the_panel = {"seven": "review: panel", "eight": "reviewed: opus", "nine": "review: panel"}
    assert named(**at_the_panel) == []
    is_over[7] = True
    assert named(**at_the_panel) == [7]
    fetched.clear()
    assert named(**at_the_panel) == [] and fetched == [9], "a report that was named is not fetched again"
    assert named(seven="reviewed: panel") == []
    assert named(**at_the_panel) == [7], "the panel looked a second time"


def test_the_wait_outlasts_an_outage(
    reviews: ReviewFolder, removed: List[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """GitHub, and after it the script that fetches the report, fail once each. Without ``--wait`` the first ends the command."""
    reviews.verdict_file(7, HEAD).unlink()
    listing = findings.StackClient(repo="a/b").open_pull_requests()
    outcomes: List[Any] = [RuntimeError("no connection"), RuntimeError("no connection"), listing, listing]

    def answer(*_: Any) -> Any:
        """Give the next outcome of a question to GitHub or of a fetch."""
        outcome = outcomes.pop(0)
        if isinstance(outcome, RuntimeError):
            raise outcome
        return outcome

    fetches = iter([RuntimeError("jugit is away"), None])

    def fetch(*_: Any) -> bool:
        """Fail the first time."""
        failure = next(fetches)
        if failure:
            raise failure
        return True

    monkeypatch.setattr(findings, "StackClient", lambda repo: SimpleNamespace(open_pull_requests=answer))
    monkeypatch.setattr(ReviewFolder, "fetch", fetch)
    waited: List[float] = []
    monkeypatch.setattr(findings.time, "sleep", waited.append)
    with pytest.raises(RuntimeError, match="no connection"):
        command_line.main(["findings", "--folder", str(reviews.folder)])
    command_line.main(["findings", "--wait", "--interval", "9", "--folder", str(reviews.folder)])
    assert waited == [9.0, 9.0] and not outcomes and not removed
    assert json.loads(capsys.readouterr().out)[0]["findings"] == 2


def test_a_report_in_another_form_ends_the_wait_and_is_named(
    reviews: ReviewFolder, removed: List[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A person has to read it; the command would wait for ever."""
    reviews.report_file(7).write_text("# Another form", encoding="utf-8")
    _fetching(monkeypatch, 0)
    assert command_line.main(["findings", "--wait", "--folder", str(reviews.folder)]) == 0
    assert json.loads(capsys.readouterr().out)[0]["next"] == Step.UNREADABLE.value
    assert not removed


def test_a_report_on_an_older_version_is_named(
    reviews: ReviewFolder, removed: List[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Some of its findings may no longer apply."""
    reviews.report_file(7).write_text(REPORT.replace(HEAD, "bb5114d1a6d1"), encoding="utf-8")
    _fetching(monkeypatch, 0)
    command_line.main(["findings", "--folder", str(reviews.folder)])
    assert json.loads(capsys.readouterr().out)[0]["reviewed_an_older_version"] == "bb5114d1a6d1"
    assert not removed


def test_a_failed_fetch_never_repeats_what_was_said_about_the_token(reviews: ReviewFolder, monkeypatch: pytest.MonkeyPatch) -> None:
    """The script prints a part of the token with its connection facts."""
    _fetching(monkeypatch, 1, "reading jugit · token: abcd…\nrefused: 404\n")
    with pytest.raises(RuntimeError) as failure:
        reviews.fetch(7)
    assert "refused: 404" in str(failure.value) and "abcd" not in str(failure.value)


def test_the_wait_names_a_report_that_cannot_be_fetched(
    reviews: ReviewFolder, removed: List[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Otherwise the command stays silent for hours. The same state is printed once. A script that hangs counts as a failure."""
    stalled = subprocess.TimeoutExpired("pull_pr_review.py", 600)
    outcomes: List[Any] = [stalled, stalled, RuntimeError("jugit is away"), None]
    reviews.verdict_file(7, HEAD).unlink()

    def fetch(*_: Any) -> bool:
        """Give the next outcome."""
        outcome = outcomes.pop(0)
        if outcome:
            raise outcome
        return True

    monkeypatch.setattr(ReviewFolder, "fetch", fetch)
    monkeypatch.setattr(findings.time, "sleep", lambda _seconds: None)
    command_line.main(["findings", "--wait", "--folder", str(reviews.folder)])
    states = [json.loads(line)["waiting_for"][0] for line in capsys.readouterr().err.splitlines()]
    assert [state["next"] for state in states] == [Step.LOOK_AGAIN.value] * 2
    assert "timed out" in states[0]["because"] and states[1]["because"] == "jugit is away"
    assert not outcomes and not removed
