"""The commands ``findings``, ``settle`` and ``lenses``: what the review panel found, and which of its lenses are worth their time.

The panel posts on jugit, so nobody sees on GitHub that a round is over. ``findings`` fetches the reports and says for each
pull request with the label ``review: panel`` what comes next. ``settle`` ends a round: it puts ``reviewed: panel`` in the place
of that label, but only with a verdict on every finding, which it adds to a table. ``lenses`` sums that table up per lens. So the table fills by itself, and
no pull request gets past the panel without an entry. How a finding is judged is ``system_docs/pull_request_reviews.md``.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import subprocess
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, fields
from enum import Enum, unique
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Sequence, Set, Tuple

from scripts.pr_stack.checks import PullRequestSnapshot
from scripts.pr_stack.client import StackClient
from scripts.pr_stack.panel import PanelClient, PanelRule


@unique
class Verdict(str, Enum):
    """Whether a finding holds on the code."""

    VALID = "valid"
    PARTLY = "partly"
    INVALID = "invalid"
    #: A question, and the code answers it.
    ANSWERED = "answered"


@unique
class Value(str, Enum):
    """What a finding is worth to its pull request."""

    BEFORE_MERGE = "before-merge"
    SMALL_FIX = "small-fix"
    #: It led to a question for the owner.
    DECISION = "decision"
    NONE = "none"


@dataclass(frozen=True)
class Judgement:
    """The verdict on one finding, numbered in the order of the report from 1."""

    finding: int
    verdict: Verdict
    value: Value
    reason: str


@dataclass(frozen=True)
class LensRow:
    """One line of the table: what one lens said in one round, or, with finding 0, that it took part."""

    pull_request: int
    head: str
    lens: str
    model: str
    finding: int
    #: How many lenses made the same claim, this one included.
    raised_by: int = 0
    verdict: str = ""
    value: str = ""
    #: Whether it led to a change.
    acted_on: str = ""
    reason: str = ""


class Incomplete(Exception):
    """A round cannot be settled yet; the message says what is missing."""


@dataclass(frozen=True)
class Report:
    """The panel's report on one version of a pull request."""

    head: str
    #: Every lens that took part, with its model, also those that found nothing.
    models: Dict[str, str]
    #: The lenses that made each claim, in the order of the report.
    findings: Tuple[Tuple[str, ...], ...]

    @classmethod
    def parse(cls, text: str) -> Report:
        """Read a report as ``pull_pr_review.py`` writes it.

        A finding starts with ``- **[defect·high]**`` and names its lens at the end of that line as ``_(dsh-hunter:wiring)_``.
        A lens whose same claim was folded into it follows below as ``_dsh-hunter:bug-fix said:_``. Behind the name of a lens
        may stand a mark, such as "⚠️stale" for a note about an older version. The list "raised by" on the first line does not
        count: it also names lenses with another claim about the same line of code.

        Raises:
            ValueError: If the text has no reviewed version, or a finding without a lens.
        """
        head = re.search(r"\*\*Reviewed head:\*\* `([0-9a-f]+)`", text)
        if head is None:
            raise ValueError("The report does not say which version was reviewed.")
        models = dict(re.findall(r"^\| `dsh-hunter:([\w-]+)`[^|]* \| \d+ \| [^|]* \| `([^`]*)`", text, re.MULTILINE))
        findings: List[Tuple[str, ...]] = []
        for block in re.split(r"^(?=- \*\*\[)", text, flags=re.MULTILINE)[1:]:
            first_line = block.split("\n", 1)[0]
            lenses = re.findall(r"_\(dsh-hunter:([\w-]+)[^)]*\)_", first_line)[:1] + re.findall(r"_dsh-hunter:([\w-]+)[^_]* said:_", block)
            if not lenses or not set(lenses) <= set(models):
                raise ValueError(f"Finding {len(findings) + 1} names no lens that took part: {first_line[:120]}")
            findings.append(tuple(dict.fromkeys(lenses)))
        return cls(head.group(1), models, tuple(findings))


class ReviewFolder:
    """The folder with the reports, the verdicts and the table, outside the repository, since the panel's project is private."""

    DEFAULT: ClassVar[Path] = Path.home() / "hisim-reviews"
    #: The script of the ``hisim-workflow`` repository that fetches a report.
    FETCH_SCRIPT: ClassVar[Path] = Path.home() / "hisim-workflow" / "tools" / "pull_pr_review.py"
    #: Its exit code while a round is not over.
    NOT_OVER: ClassVar[int] = 3
    SECONDS_PER_FETCH: ClassVar[float] = 300.0
    TABLE: ClassVar[str] = "lenses.csv"
    VERDICT_COLUMNS: ClassVar[Tuple[str, ...]] = ("finding", "verdict", "value", "reason")

    def __init__(self, folder: Path) -> None:
        """Hold the folder; it is created when something is written to it."""
        self.folder = folder

    def report_file(self, pr_number: int) -> Path:
        """Return where the report on a pull request lies."""
        return self.folder / f"review-{pr_number}.md"

    def verdict_file(self, pr_number: int, head: str) -> Path:
        """Return where the verdicts on a report are expected: a CSV file with the columns of ``VERDICT_COLUMNS``.

        The reviewed version is part of the name, so that the verdicts of an earlier round never count for a later one.
        """
        return self.folder / f"{pr_number}-{head}-verdicts.csv"

    def fetch(self, pr_number: int) -> bool:
        """Fetch the newest report on a pull request; return whether there is one.

        Raises:
            RuntimeError: If the script fails. The message leaves out its lines about the access token.
        """
        self.folder.mkdir(parents=True, exist_ok=True)
        command = [sys.executable, "-I", str(self.FETCH_SCRIPT), "--pr", str(pr_number), "--no-panel", "--out", str(self.report_file(pr_number))]
        done = subprocess.run(command, capture_output=True, text=True, check=False, timeout=self.SECONDS_PER_FETCH)
        if done.returncode == self.NOT_OVER:
            return False
        if done.returncode:
            told = [line for line in done.stderr.splitlines() if "token" not in line.lower()]
            raise RuntimeError(f"{self.FETCH_SCRIPT.name} ended with {done.returncode} for #{pr_number}: {' '.join(told) or 'see its own output'}")
        return True

    def report(self, pr_number: int) -> Report:
        """Read the fetched report on a pull request."""
        return Report.parse(self.report_file(pr_number).read_text(encoding="utf-8"))

    def judgements(self, pr_number: int, report: Report) -> List[Judgement]:
        """Read the verdicts on the findings of a report; ``R3`` and ``3`` both name the third.

        Raises:
            Incomplete: If the file is missing, a finding has none or two, or one holds an unknown word.
        """
        path = self.verdict_file(pr_number, report.head)
        if not path.exists():
            raise Incomplete(f"no verdicts yet: write {path} with the columns {','.join(self.VERDICT_COLUMNS)}")
        with path.open(encoding="utf-8", newline="") as file:
            rows = list(csv.DictReader(file))
        try:
            judgements = [Judgement(int(row["finding"].lstrip("R")), Verdict(row["verdict"]), Value(row["value"]), row["reason"]) for row in rows]
        except (KeyError, ValueError) as error:
            raise Incomplete(f"{path} cannot be read: {error!r}") from error
        numbers = sorted(judgement.finding for judgement in judgements)
        if numbers != list(range(1, len(report.findings) + 1)):
            raise Incomplete(f"{path} has verdicts on {numbers}, but the report has the findings 1 to {len(report.findings)}")
        return sorted(judgements, key=lambda judgement: judgement.finding)

    def table(self) -> List[LensRow]:
        """Read the table of all settled rounds."""
        path = self.folder / self.TABLE
        if not path.exists():
            return []
        with path.open(encoding="utf-8", newline="") as file:
            return [
                LensRow(**{**row, **{name: int(row[name]) for name in ("pull_request", "finding", "raised_by")}})  # type: ignore[arg-type]
                for row in csv.DictReader(file)
            ]

    def is_settled(self, pr_number: int, report: Report) -> bool:
        """Return whether the round of a report is in the table."""
        return any((row.pull_request, row.head) == (pr_number, report.head) for row in self.table())

    def add(self, rows: Sequence[LensRow]) -> None:
        """Add a round to the table; rows of the same version of the same pull request are replaced."""
        rounds = {(row.pull_request, row.head) for row in rows}
        kept = [row for row in self.table() if (row.pull_request, row.head) not in rounds]
        with (self.folder / self.TABLE).open("w", encoding="utf-8", newline="") as file:
            writer = csv.DictWriter(file, [field.name for field in fields(LensRow)])
            writer.writeheader()
            writer.writerows(asdict(row) for row in [*kept, *rows])


def rows_of_round(pr_number: int, report: Report, judgements: Sequence[Judgement], acted_on: Sequence[int]) -> List[LensRow]:
    """Return a round's lines for the table: one per lens that took part, and one per finding and lens that raised it.

    Raises:
        Incomplete: If ``acted_on`` names a finding the report does not have.
    """
    unknown = set(acted_on) - {judgement.finding for judgement in judgements}
    if unknown:
        raise Incomplete(f"the report has no finding {sorted(unknown)}")
    rows = [LensRow(pr_number, report.head, lens, model, 0) for lens, model in report.models.items()]
    for judgement, lenses in zip(judgements, report.findings, strict=True):
        acted = "yes" if judgement.finding in acted_on else "no"
        rows += [
            LensRow(
                pr_number, report.head, lens, report.models[lens], judgement.finding, len(lenses), judgement.verdict.value, judgement.value.value,
                acted, judgement.reason,
            )
            for lens in lenses
        ]
    return rows


def lens_summary(rows: Sequence[LensRow]) -> List[Dict[str, Any]]:
    """Sum the table up per lens, the one with the most useful findings first.

    ``useful`` counts the findings whose value is not ``none``, and ``useful_alone`` those of them no other lens raised: what
    would be missing without this lens.
    """
    summary = []
    for lens in sorted({row.lens for row in rows}):
        rounds = [row for row in rows if row.lens == lens and row.finding == 0]
        findings = [row for row in rows if row.lens == lens and row.finding > 0]
        useful = [row for row in findings if row.value != Value.NONE.value]
        verdicts = Counter(row.verdict for row in findings)
        summary.append({
            "lens": lens, "rounds": len(rounds), "findings": len(findings), **{verdict.value: verdicts[verdict.value] for verdict in Verdict},
            "useful": len(useful), "useful_alone": sum(row.raised_by == 1 for row in useful), "acted_on": sum(row.acted_on == "yes" for row in findings),
        })
    return sorted(summary, key=lambda line: (-int(line["useful"]), str(line["lens"])))


@unique
class Step(str, Enum):
    """What comes next for a pull request that is with the panel."""

    WAIT = "wait, the panel's round is not over"
    LOOK_AGAIN = "look again, its report could not be fetched"
    UNREADABLE = "read the report yourself, its form has changed"
    CHECK = "check the findings on the code"
    SETTLE = "discuss and fix, then: python -m scripts.pr_stack settle"

    @property
    def ends_the_wait(self) -> bool:
        """Return whether a person has to look at a report nobody has judged."""
        return self in (Step.CHECK, Step.UNREADABLE)


def state_of(pull_request: PullRequestSnapshot, reviews: ReviewFolder) -> Dict[str, Any]:
    """Fetch the report on a pull request that is with the panel and say what comes next.

    While the panel looks a second time, the newest report is still that of the first round, which is settled. A report
    that cannot be fetched or read is named and does not keep the others from being shown.
    """
    number = pull_request.number
    try:
        is_over = reviews.fetch(number)
        report = reviews.report(number) if is_over else None
    except (RuntimeError, subprocess.TimeoutExpired) as failure:
        return {"pr": number, "next": Step.LOOK_AGAIN.value, "because": str(failure)}
    except ValueError as failure:
        return {"pr": number, "next": Step.UNREADABLE.value, "because": str(failure)}
    if report is None or reviews.is_settled(number, report):
        return {"pr": number, "next": Step.WAIT.value}
    state: Dict[str, Any] = {"pr": number, "report": str(reviews.report_file(number)), "findings": len(report.findings)}
    if not pull_request.head_sha.startswith(report.head):
        state["reviewed_an_older_version"] = report.head
    try:
        reviews.judgements(number, report)
    except Incomplete as missing:
        return {**state, "next": Step.CHECK.value, "because": str(missing)}
    return {**state, "next": Step.SETTLE.value}


class ReportWatch:
    """Finds the reports of the panel that nobody has judged, and names each once.

    ``follow`` asks it while it waits for a merge. Otherwise a finished report is noticed only when somebody runs
    ``findings``, and until then its pull request gets no CI.
    """

    #: How many reports are fetched at the same time.
    FETCHES_AT_ONCE: ClassVar[int] = 5

    def __init__(self, reviews: ReviewFolder) -> None:
        """Hold the folder with the reports; nothing is named yet."""
        self.reviews = reviews
        self._named: Set[int] = set()

    def new_reports(self, pull_requests: Sequence[PullRequestSnapshot]) -> List[Dict[str, Any]]:
        """Return the state of every pull request whose report waits for verdicts and was not named before.

        One that was named is not fetched again while it carries the panel's label. When the label goes and comes back,
        the panel looks a second time, and the new report is named too.

        Args:
            pull_requests: The pull requests to look at; those without the panel's label are passed over.
        """
        with_panel = [item for item in pull_requests if PanelRule.LABEL in item.labels]
        self._named &= {item.number for item in with_panel}
        with ThreadPoolExecutor(self.FETCHES_AT_ONCE) as pool:
            states = list(pool.map(lambda item: state_of(item, self.reviews), [item for item in with_panel if item.number not in self._named]))
        found = [state for state in states if Step(state["next"]).ends_the_wait]
        self._named |= {state["pr"] for state in found}
        return found


def run_findings(args: argparse.Namespace) -> int:
    """Print the state of every pull request that is with the panel; with ``--wait``, only once a report nobody has judged is there.

    While it waits, it looks again after an outage of the network or of GitHub, and prints the states when they change.
    """
    client, reviews = StackClient(repo=args.repo), ReviewFolder(args.folder)
    printed: List[Dict[str, Any]] = []
    while True:
        try:
            pull_requests = client.open_pull_requests()
        except RuntimeError as failure:
            if not args.wait:
                raise
            print(json.dumps({"no_answer": str(failure), "next_look_in_seconds": args.interval}), file=sys.stderr, flush=True)
            time.sleep(args.interval)
            continue
        with_panel = [item for item in pull_requests if PanelRule.LABEL in item.labels and args.pr in (None, item.number)]
        states = [state_of(pull_request, reviews) for pull_request in with_panel]
        if not args.wait or not with_panel or any(Step(state["next"]).ends_the_wait for state in states):
            print(json.dumps(states, indent=2))
            return 0
        if states != printed:
            print(json.dumps({"waiting_for": states}), file=sys.stderr, flush=True)
            printed = states
        time.sleep(args.interval)


def run_settle(args: argparse.Namespace) -> int:
    """End a pull request's round: mark the version the panel saw, change the labels and add the round to the table.

    The table comes last. If GitHub fails before, the command can be repeated.
    """
    reviews, client = ReviewFolder(args.folder), PanelClient(repo=args.repo)
    try:
        report = reviews.report(args.pr)
        rows = rows_of_round(args.pr, report, reviews.judgements(args.pr, report), args.acted)
        with_panel = [item.number for item in client.open_pull_requests() if PanelRule.LABEL in item.labels]
        if reviews.is_settled(args.pr, report) and args.pr in with_panel:
            raise Incomplete(f"the report on {report.head} is settled, and the panel was asked again since; wait for the new report")
    except (Incomplete, FileNotFoundError) as missing:
        raise SystemExit(f"#{args.pr} stays with the panel: {missing}") from missing
    client.record_round(args.pr, report.head, f"{len(report.findings)} findings, {len(args.acted)} led to a change")
    client.ensure_label(PanelRule.DONE_LABEL, PanelRule.LABEL_COLOR, PanelRule.DONE_LABEL_DESCRIPTION)
    client.add_label(args.pr, PanelRule.DONE_LABEL)
    client.remove_label(args.pr, PanelRule.LABEL)
    reviews.add(rows)
    print(json.dumps({"pr": args.pr, "findings": len(report.findings), "led_to_a_change": len(args.acted), "label": PanelRule.DONE_LABEL}))
    return 0


def run_lenses(args: argparse.Namespace) -> int:
    """Print the sums per lens as a table."""
    summary = lens_summary(ReviewFolder(args.folder).table())
    if not summary:
        print("No round is settled yet.")
        return 0
    print("| " + " | ".join(summary[0]) + " |\n" + "|---" * len(summary[0]) + "|")
    for line in summary:
        print("| " + " | ".join(str(value) for value in line.values()) + " |")
    return 0


def add_command(commands: Any) -> None:
    """Add ``findings``, ``settle`` and ``lenses`` to the command line of ``python -m scripts.pr_stack``."""
    findings = commands.add_parser("findings", help="Fetch the review panel's reports and show what comes next for each pull request.")
    findings.add_argument("--pr", type=int, help="Only this one (default: every one with the panel's label).")
    findings.add_argument("--wait", action="store_true", help="Wait until there is a report nobody has judged.")
    findings.add_argument("--interval", type=float, default=300.0, help="Seconds between two looks while waiting (default: 300).")
    findings.set_defaults(run=run_findings)
    settle = commands.add_parser("settle", help="End a pull request's round: record the verdicts and set 'reviewed: panel'.")
    settle.add_argument("--pr", type=int, required=True)
    settle.add_argument("--acted", type=int, nargs="*", required=True, metavar="N", help="The findings that led to a change; none if none did.")
    settle.set_defaults(run=run_settle)
    lenses = commands.add_parser("lenses", help="Show how useful each lens of the panel was over all settled rounds.")
    lenses.set_defaults(run=run_lenses)
    for command in (findings, settle, lenses):
        command.add_argument("--folder", type=Path, default=ReviewFolder.DEFAULT, help="The folder with reports, verdicts and table (default: %(default)s).")
