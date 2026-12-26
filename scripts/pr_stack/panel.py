"""The command ``panel``: puts the label ``review: panel`` on the pull requests the review panel should look at.

The panel takes one to two hours per round, so it gets the changes most likely to hide a fault, and each only after a first
review whose findings are settled: it need not find again what a quicker review finds. It gets one a second time when much
was changed after its round. The rule is in :class:`PanelRule`. ``follow --wait`` applies it within half a minute after the first
review; ``.github/workflows/panel-labels.yml`` applies it to all open pull requests while no ``follow`` runs.
"""

from __future__ import annotations

import argparse
import json
import re
from dataclasses import dataclass
from typing import Any, List, Optional, Sequence

from scripts.pr_stack.checks import PullRequestSnapshot
from scripts.pr_stack.client import StackClient


@dataclass(frozen=True)
class ChangedFile:
    """One file of a pull request, with the lines added and removed in it."""

    path: str
    status: str
    changed_lines: int


class PanelRule:
    """Decides which pull requests the panel looks at: much changed Python code of the package, or moved results.

    Tests, data, documents and deleted files do not count: what still needs a deleted file fails a test or a check of the
    types. A person can set the label on any other pull request.
    """

    LABEL = "review: panel"
    LABEL_COLOR = "5319e7"
    LABEL_DESCRIPTION = "The review panel looks at this; set by a rule or by hand, removed after the round"
    DONE_LABEL = PullRequestSnapshot.PANEL_DONE_LABEL
    DONE_LABEL_DESCRIPTION = "The review panel's round is over and its findings are settled"
    #: More changed lines of ``hisim/**/*.py`` than this ask for the panel.
    MAXIMAL_LINES_WITHOUT_PANEL = 50
    #: After a round, more changed lines than this ask for another one.
    MAXIMAL_LINES_AFTER_A_ROUND = 100
    #: So many rounds the rule asks for. The second looks at the fixes of the first; what is changed after it are the fixes of
    #: the fixes, and each round would ask for the next. A person can still set the label.
    MAXIMAL_ROUNDS = 2
    #: After a round, up to so many changed lines are a small fix, also when they move a result.
    MAXIMAL_LINES_OF_A_SMALL_FIX = 30
    #: Branches written by a workflow: golden updates and dependency updates.
    GENERATED_BRANCH_PREFIXES = ("bless/", "dependabot/")

    @classmethod
    def reason_for(cls, head_ref: str, files: Sequence[ChangedFile]) -> Optional[str]:
        """Return why the panel should review a pull request, or ``None`` when it need not.

        A golden reference counts when it existed before: a new one pins a result and moves none.

        Args:
            head_ref: The name of the pull request's branch.
            files: The files it changes.
        """
        if head_ref.startswith(cls.GENERATED_BRANCH_PREFIXES):
            return None
        lines = cls._lines_of_code(files)
        if lines > cls.MAXIMAL_LINES_WITHOUT_PANEL:
            return f"{lines} changed lines of Python in hisim/"
        moved = cls._moved_results(files)
        return f"{moved} golden references changed" if moved else None

    @classmethod
    def reason_for_another_round(cls, files: Sequence[ChangedFile]) -> Optional[str]:
        """Return why the panel should look again at a pull request it has reviewed, or ``None`` when it need not.

        Example: 114 lines of the solar calculation were rewritten after the round, so the panel looks again. Fixes of 43
        lines that move no result are not looked at again, nor is an update of the golden references alone.

        Args:
            files: What the pull request's own commits changed after the version the panel saw; a file may be listed twice.
        """
        lines, moved = cls._lines_of_code(files), cls._moved_results(files)
        if lines > cls.MAXIMAL_LINES_AFTER_A_ROUND:
            return f"{lines} lines of Python in hisim/ changed after the panel's round"
        if moved and lines > cls.MAXIMAL_LINES_OF_A_SMALL_FIX:
            return f"{lines} lines of Python in hisim/ and {moved} golden references changed after the panel's round"
        return None

    @staticmethod
    def _lines_of_code(files: Sequence[ChangedFile]) -> int:
        """Count the changed lines of the package's Python files that still exist."""
        return sum(
            file.changed_lines for file in files
            if file.path.startswith("hisim/") and file.path.endswith(".py") and file.status != "removed"
        )

    @staticmethod
    def _moved_results(files: Sequence[ChangedFile]) -> int:
        """Count the golden references that existed before and were changed."""
        return len({
            file.path for file in files
            if re.fullmatch(r"golden_references/[^/]+\.json", file.path)
            and file.path != "golden_references/manifest.json"
            and file.status != "added"
        })


class PanelClient(StackClient):
    """The access to GitHub, with the questions the panel rule asks.

    The version the panel saw carries a commit status named ``STATUS``, so that every computer and the scheduled workflow can
    tell what came after it. The reports themselves are private.
    """

    STATUS = "review panel"
    #: How many commits are looked at for the version the panel saw.
    MAXIMAL_COMMITS = 50

    def _pages(self, path: str) -> List[Any]:
        """Return the items of every page of a listing of this repository."""
        out = self._run_checked(["gh", "api", "--paginate", "--jq", ".[] | @json", f"repos/{self.repo}/{path}?per_page=100"])
        # Not splitlines(): a file's diff may hold U+2028, which JSON leaves as it is and splitlines() breaks at.
        return [json.loads(line) for line in out.split("\n") if line]

    def changed_files(self, pr_number: int) -> List[ChangedFile]:
        """List every file a pull request changes."""
        return [
            self._changed_file(item)
            for item in self._pages(f"pulls/{pr_number}/files")
        ]

    @staticmethod
    def _changed_file(item: Any) -> ChangedFile:
        """Read one file as GitHub lists it."""
        return ChangedFile(path=str(item["filename"]), status=str(item["status"]), changed_lines=int(item["changes"]))

    @staticmethod
    def _mark_of(pr_number: int) -> str:
        """Return how the description of a round's status begins; it tells the rounds of a stack's pull requests apart."""
        return f"#{pr_number}: "

    def record_round(self, pr_number: int, head: str, result: str) -> None:
        """Mark a commit as the version the panel saw.

        Args:
            pr_number: The pull request.
            head: The commit; its first characters are enough.
            result: What the round gave, for example ``30 findings, 11 led to a change``.
        """
        commit = json.loads(self._run_checked(["gh", "api", f"repos/{self.repo}/commits/{head}"]))["sha"]
        self._run_checked(["gh", "api", "-X", "POST", f"repos/{self.repo}/statuses/{commit}",
                           "-f", "state=success", "-f", f"context={self.STATUS}", "-f", f"description={self._mark_of(pr_number)}{result}"])

    def changed_since_round(self, pr_number: int, head: str) -> Optional[List[ChangedFile]]:
        """List what a pull request's own commits changed after the version the panel saw.

        It goes back from the newest commit along the branch. A merge brings what others reviewed, so its files are left out.
        The search ends at the round of another pull request: that one lies below in the stack, and its commits are its own.

        Args:
            pr_number: The pull request.
            head: The newest commit of the pull request.

        Returns:
            The files, one entry per commit that changed it, or ``None`` if none of the last commits was seen by the panel, as
            after a rebase.
        """
        files: List[ChangedFile] = []
        commit = head
        for _ in range(self.MAXIMAL_COMMITS):
            statuses = json.loads(self._run_checked(["gh", "api", f"repos/{self.repo}/commits/{commit}/status"]))["statuses"]
            rounds = [str(status["description"]) for status in statuses if status["context"] == self.STATUS]
            if rounds:  # one recorded without a number counts for whichever pull request finds it first
                is_of_another = all(re.match(r"#\d+: ", text) and not text.startswith(self._mark_of(pr_number)) for text in rounds)
                return None if is_of_another else files
            details = json.loads(self._run_checked(["gh", "api", f"repos/{self.repo}/commits/{commit}"]))
            if len(details["parents"]) == 1:
                files += [self._changed_file(item) for item in details["files"]]
            if not details["parents"]:
                break
            commit = details["parents"][0]["sha"]
        return None

    def times_labelled(self, pr_number: int, label: str) -> int:
        """Return how often a label was put on a pull request, also if it was taken off again."""
        return sum(event["event"] == "labeled" and event["label"]["name"] == label for event in self._pages(f"issues/{pr_number}/events"))

    def reason_for_another_round(self, pull_request: PullRequestSnapshot) -> Optional[str]:
        """Return why the panel should look again at a pull request with the label of a finished round, else ``None``."""
        reason = PanelRule.reason_for_another_round(self.changed_since_round(pull_request.number, pull_request.head_sha) or [])
        if reason is None or self.times_labelled(pull_request.number, PanelRule.DONE_LABEL) >= PanelRule.MAXIMAL_ROUNDS:
            return None
        return reason

    def still_to_be_asked(self, pull_request: PullRequestSnapshot) -> Optional[str]:
        """Return why the panel still has to look at a pull request without its label, or ``None`` when it need not."""
        if PanelRule.DONE_LABEL in pull_request.labels:
            return self.reason_for_another_round(pull_request)
        reason = PanelRule.reason_for(pull_request.head_ref, self.changed_files(pull_request.number))
        return None if reason is None or self.times_labelled(pull_request.number, PanelRule.LABEL) else reason


def label_for_panel(client: PanelClient, pull_requests: Sequence[PullRequestSnapshot], dry_run: bool) -> dict[str, Any]:
    """Put the panel's label on the pull requests the rule selects.

    When a person takes the label off without a round, it stays off. After the first round a pull request gets it once more if
    much was changed since, and loses the label of the finished round. Drafts wait until they are ready, and every pull request
    until it is reviewed. One that goes to the panel loses the label ``ready to merge``.

    Args:
        client: The access to GitHub.
        pull_requests: The pull requests to look at.
        dry_run: Report only, change nothing.

    Returns:
        The pull requests that got the label, each with the reason, those that wait for their first review, and those that
        had the label before and lost it.
    """
    labelled: List[dict[str, Any]] = []
    had_it_before: List[int] = []
    waiting_for_review: List[int] = []
    for pull_request in pull_requests:
        number = pull_request.number
        if pull_request.is_draft or PanelRule.LABEL in pull_request.labels:
            continue
        had_a_round = PanelRule.DONE_LABEL in pull_request.labels
        if had_a_round:
            reason = client.reason_for_another_round(pull_request)
        else:
            reason = PanelRule.reason_for(pull_request.head_ref, client.changed_files(number))
        if reason is None:
            continue
        if not had_a_round and client.times_labelled(number, PanelRule.LABEL):
            had_it_before.append(number)
            continue
        if not pull_request.is_reviewed:
            waiting_for_review.append(number)
            continue
        if not dry_run:
            if not labelled:
                client.ensure_label(PanelRule.LABEL, PanelRule.LABEL_COLOR, PanelRule.LABEL_DESCRIPTION)
            client.add_label(number, PanelRule.LABEL)
            for label in (client.READY_LABEL, PanelRule.DONE_LABEL):
                if label in pull_request.labels:
                    client.remove_label(number, label)
        labelled.append({"pr": number, "reason": reason})
    return {"dry_run": dry_run, "labelled": labelled, "waiting_for_review": waiting_for_review, "had_it_before": had_it_before}


def run(args: argparse.Namespace) -> int:
    """Carry out the command and print its result as JSON."""
    client = PanelClient(repo=args.repo)
    pull_requests = client.open_pull_requests()
    if args.prs:
        not_open = sorted(set(args.prs) - {pull_request.number for pull_request in pull_requests})
        if not_open:
            raise SystemExit(f"Not open: {not_open}")
        pull_requests = [pull_request for pull_request in pull_requests if pull_request.number in args.prs]
    print(json.dumps(label_for_panel(client, pull_requests, args.dry_run), indent=2))
    return 0


def add_command(commands: Any) -> None:
    """Add ``panel`` to the command line of ``python -m scripts.pr_stack``."""
    parser = commands.add_parser("panel", help="Label the pull requests the review panel should look at.")
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--prs", nargs="+", type=int, help="The pull requests to look at.")
    which.add_argument("--all-open", action="store_true", help="Look at every open pull request.")
    parser.add_argument("--dry-run", action="store_true", help="Print which would get the label; change nothing.")
    parser.set_defaults(run=run)
