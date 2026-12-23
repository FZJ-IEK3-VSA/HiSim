"""The command ``panel``: puts the label ``review: panel`` on the pull requests the review panel should look at.

The panel takes one to two hours per round, so it gets the changes most likely to hide a fault. The rule is in
:class:`PanelRule`; ``.github/workflows/panel-labels.yml`` applies it every hour to all open pull requests.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import re
from typing import Any, List, Optional, Sequence

from scripts.pr_stack_roller import GitHubClient, PullRequestSnapshot, parse_pr_snapshot


@dataclass(frozen=True)
class ChangedFile:
    """One file of a pull request, with the lines added and removed in it."""

    path: str
    status: str
    changed_lines: int


class PanelRule:
    """Decides which pull requests the panel looks at: much changed Python code of the package, or moved results.

    Tests, data and documents do not count. A person can set the label on any other pull request.
    """

    LABEL = "review: panel"
    LABEL_COLOR = "5319e7"
    LABEL_DESCRIPTION = "The review panel looks at this; set by a rule or by hand, removed after the round"
    #: More changed lines of ``hisim/**/*.py`` than this ask for the panel.
    MAXIMAL_LINES_WITHOUT_PANEL = 100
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
        lines = sum(file.changed_lines for file in files if file.path.startswith("hisim/") and file.path.endswith(".py"))
        if lines > cls.MAXIMAL_LINES_WITHOUT_PANEL:
            return f"{lines} changed lines of Python in hisim/"
        moved = [
            file for file in files
            if re.fullmatch(r"golden_references/[^/]+\.json", file.path)
            and file.path != "golden_references/manifest.json"
            and file.status != "added"
        ]
        return f"{len(moved)} golden references changed" if moved else None


class PanelClient(GitHubClient):
    """The roller's access to GitHub, with the questions the panel rule asks."""

    def _pages(self, path: str) -> List[Any]:
        """Return the items of every page of a listing of this repository."""
        out = self._run_checked(["gh", "api", "--paginate", "--jq", ".[] | @json", f"repos/{self.repo}/{path}?per_page=100"])
        # Not splitlines(): a file's diff may hold U+2028, which JSON leaves as it is and splitlines() breaks at.
        return [json.loads(line) for line in out.split("\n") if line]

    def open_pull_requests(self) -> List[PullRequestSnapshot]:
        """List every open pull request in ascending order, without its checks."""
        out = self._run_checked(
            ["gh", "pr", "list", "--repo", self.repo, "--state", "open", "--limit", "1000",
             "--json", "number,headRefName,baseRefName,headRefOid,state,isDraft,labels"]
        )
        return sorted((parse_pr_snapshot(item) for item in json.loads(out)), key=lambda pull_request: pull_request.number)

    def changed_files(self, pr_number: int) -> List[ChangedFile]:
        """List every file a pull request changes."""
        return [
            ChangedFile(path=str(item["filename"]), status=str(item["status"]), changed_lines=int(item["changes"]))
            for item in self._pages(f"pulls/{pr_number}/files")
        ]

    def was_ever_labelled(self, pr_number: int, label: str) -> bool:
        """Return whether a label was ever put on a pull request, also if it was taken off again."""
        return any(
            event["event"] == "labeled" and event["label"]["name"] == label
            for event in self._pages(f"issues/{pr_number}/events")
        )


def label_for_panel(client: PanelClient, pull_requests: Sequence[PullRequestSnapshot], dry_run: bool) -> dict[str, Any]:
    """Put the panel's label on the pull requests the rule selects.

    Each pull request gets the label from here at most once. After a round, or when a person decides against one, the
    label is taken off and stays off; a second round is asked for by hand. Drafts wait until they are ready.

    Args:
        client: The access to GitHub.
        pull_requests: The pull requests to look at.
        dry_run: Report only, change nothing.

    Returns:
        The pull requests that got the label, each with the reason, and those that had it before and lost it.
    """
    labelled: List[dict[str, Any]] = []
    had_it_before: List[int] = []
    for pull_request in pull_requests:
        number = pull_request.number
        if pull_request.is_draft or PanelRule.LABEL in pull_request.labels:
            continue
        reason = PanelRule.reason_for(pull_request.head_ref, client.changed_files(number))
        if reason is None:
            continue
        if client.was_ever_labelled(number, PanelRule.LABEL):
            had_it_before.append(number)
            continue
        if not dry_run:
            if not labelled:
                client.ensure_label(PanelRule.LABEL, PanelRule.LABEL_COLOR, PanelRule.LABEL_DESCRIPTION)
            client.add_label(number, PanelRule.LABEL)
        labelled.append({"pr": number, "reason": reason})
    return {"dry_run": dry_run, "labelled": labelled, "had_it_before": had_it_before}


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
