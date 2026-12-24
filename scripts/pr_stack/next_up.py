"""The command ``next``: which pull request can be merged now, and what the others that target main still miss.

It also keeps the label ``ready to merge`` true: a pull request that misses nothing gets it, one that misses something
loses it. The rule is in :class:`ReadyRule`.
"""

from __future__ import annotations

import argparse
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, List, Optional, Sequence, Tuple

from scripts.pr_stack.checkout import Checkout, RealConflict
from scripts.pr_stack.checks import CI_WORKFLOWS, PANTS_WORKFLOWS, PullRequestSnapshot, classify_pr, newest_checks, parse_pr_snapshot, workflows_without_success
from scripts.pr_stack.client import StackClient
from scripts.pr_stack.panel import PanelClient, PanelRule


class ReadyRule:
    """Decides whether a pull request can be merged by hand now.

    It needs a review whose findings are settled, a green CI on its newest commit and no conflict, and the review panel must
    be done with it if it was asked: its label comes off after the round. The approval ``main`` asks for is not counted: the
    owner overrides it when merging by hand.
    """

    LABEL = StackClient.READY_LABEL
    LABEL_COLOR = "0e8a16"
    LABEL_DESCRIPTION = "Reviewed, no open question, CI green on this content, targets main without conflicts"
    MAIN = PullRequestSnapshot.MAIN
    #: What GitHub says about conflicts until it has worked them out.
    UNKNOWN = "UNKNOWN"
    CONFLICTS_UNKNOWN = "GitHub has not worked out yet whether it conflicts"
    PANEL_NOT_ASKED = "the review panel has to look at it first, run the command panel"
    TEXT_STOPS_CI = "its title or text holds a marker like '[skip ci]', which would keep the CI of main from starting after the merge"
    NOT_PREPARED = "it was built on #{number}, which is merged; the command follow has to prepare it first"
    MAIN_CHANGED = "main changed the same files, and they were not tested together: "

    @classmethod
    def missing(cls, pull_request: PullRequestSnapshot, mergeable: str) -> List[str]:
        """Return what a pull request that targets main still misses, in plain words; empty when it can be merged.

        Args:
            pull_request: The pull request with its checks.
            mergeable: What GitHub says about conflicts: ``MERGEABLE``, ``CONFLICTING`` or ``UNKNOWN``.
        """
        missing = []
        if pull_request.is_draft:
            missing.append("it is a draft")
        if not pull_request.is_reviewed:
            missing.append("no review")
        if PanelRule.LABEL in pull_request.labels:
            missing.append(f"the review panel is not done, '{PanelRule.LABEL}' is still set; run the command findings")
        not_run = workflows_without_success(pull_request, (*CI_WORKFLOWS, *PANTS_WORKFLOWS))
        evaluation = classify_pr(pull_request)
        if evaluation.phase == "FAILED":
            missing.append("CI failed: " + ", ".join(sorted({check.name for check in evaluation.failed_checks})))
        elif evaluation.phase != "GREEN":
            missing.append(f"CI is {evaluation.phase.lower()}")
        elif not_run:
            missing.append("did not run: " + ", ".join(not_run))
        if pull_request.text_stops_ci:
            missing.append(cls.TEXT_STOPS_CI)
        if mergeable == "CONFLICTING":
            missing.append("conflicts with main")
        elif mergeable == cls.UNKNOWN:
            missing.append(cls.CONFLICTS_UNKNOWN)
        return missing


@dataclass(frozen=True)
class Merged:
    """A pull request that was merged into ``main``."""

    number: int
    #: Its last commit, and the commit of ``main`` the merge created.
    head: str
    merge_commit: str


class NextClient(PanelClient):
    """The access to GitHub, with the checks and the conflicts of one pull request."""

    #: GitHub works out conflicts only when asked, and answers a few seconds later.
    ATTEMPTS = 4
    SECONDS_BETWEEN_ATTEMPTS = 2.0

    def merged_into_main(self) -> List[Merged]:
        """Return the pull requests merged into ``main`` lately, the newest first."""
        out = self._run_checked(
            ["gh", "pr", "list", "--repo", self.repo, "--state", "merged", "--base", ReadyRule.MAIN, "--limit", "100", "--json", "number,headRefOid,mergeCommit"]
        )
        return [Merged(int(item["number"]), str(item["headRefOid"]), str(item["mergeCommit"]["oid"])) for item in json.loads(out)]

    def with_checks(self, pr_number: int) -> Tuple[PullRequestSnapshot, str]:
        """Return a pull request with its checks and what GitHub says about conflicts, asked again while unknown."""
        fields = "number,headRefName,baseRefName,headRefOid,state,isDraft,labels,statusCheckRollup,mergeable,isCrossRepository,title,body"
        raw: dict[str, Any] = {}
        for attempt in range(self.ATTEMPTS):
            if attempt:
                time.sleep(self.SECONDS_BETWEEN_ATTEMPTS)
            raw = json.loads(self._run_checked(["gh", "pr", "view", str(pr_number), "--repo", self.repo, "--json", fields]))
            if raw["mergeable"] != ReadyRule.UNKNOWN:
                break
        return self.carried_checks.fill_in(parse_pr_snapshot(raw)), str(raw["mergeable"])


def _followers(pull_request: PullRequestSnapshot, all_open: Sequence[PullRequestSnapshot]) -> List[int]:
    """Return the pull requests that target this one's branch: what comes after it in the stack."""
    return [other.number for other in all_open if pull_request.has_own_branch and other.base_ref == pull_request.head_ref]


def merged_and_not_prepared(client: NextClient, checkout: Checkout, head: str) -> Optional[int]:
    """Return the merged pull request that one to ``main`` was built on, if ``follow`` has not prepared it since; else ``None``.

    GitHub lets the next pull request target ``main`` as soon as the branch below it is deleted. It then holds the merged
    changes as they once were. Example: #1 added a line, #2 was built on it, #1 took the line back and was merged. ``main``
    does not hold the line, #2 does. Only a merge with the last commit of #1 as the common base (:mod:`scripts.pr_stack.follow`)
    leaves it out; any other merge brings it back.

    Args:
        client: The access to GitHub.
        checkout: A clone with ``main`` and the pull request as they are now.
        head: The last commit of the pull request.
    """
    if checkout.contains(head, checkout.MAIN):
        return None
    merged = {item.number: item.head for item in client.merged_into_main() if not checkout.contains(head, item.merge_commit)}
    return checkout.built_on(head, merged)


def _missing_together_with_main(client: NextClient, checkout: Checkout, pull_request: PullRequestSnapshot) -> List[str]:
    """Return what a pull request misses because of what ``main`` got since: its preparation after a merge, a test of the files both changed, or nothing."""
    checkout.git("fetch", "--quiet", "origin", ReadyRule.MAIN, f"refs/pull/{pull_request.number}/head")
    merged = merged_and_not_prepared(client, checkout, pull_request.head_sha)
    if merged is not None:
        return [ReadyRule.NOT_PREPARED.format(number=merged)]
    try:
        both = checkout.changed_by_main_too(pull_request.head_sha)
    except RealConflict:
        return ["conflicts with main"]
    return [ReadyRule.MAIN_CHANGED + ", ".join(both)] if both else []


def next_pull_requests(client: NextClient, checkout: Checkout, dry_run: bool) -> dict[str, Any]:
    """Report every open pull request that targets main and set or remove its label ``ready to merge``.

    A pull request that carries the label but targets another branch loses it as well. When all it misses is GitHub's
    answer about conflicts, the label stays as it is.

    Args:
        client: The access to GitHub.
        checkout: A clone, to compare the changes of ``main`` with those of a pull request.
        dry_run: Report only, change nothing.

    Returns:
        The pull requests that can be merged now, those that cannot with what they miss, and the changed labels.
    """
    all_open = client.open_pull_requests()
    ready: List[dict[str, Any]] = []
    waiting: List[dict[str, Any]] = []
    changes: List[str] = []
    for listed in all_open:
        labelled = ReadyRule.LABEL in listed.labels
        if listed.base_ref != ReadyRule.MAIN:
            missing = [f"targets {listed.base_ref}"]
            if not labelled:
                continue
        else:
            checked, mergeable = client.with_checks(listed.number)
            missing = ReadyRule.missing(checked, mergeable) or _missing_together_with_main(client, checkout, checked)
            reason = None if missing else client.still_to_be_asked(checked)  # asked last, it takes more questions to GitHub
            if reason is not None:
                missing = [f"{ReadyRule.PANEL_NOT_ASKED}: {reason}"]
        entry: dict[str, Any] = {"pr": listed.number, "branch": listed.head_ref, "after_it": _followers(listed, all_open)}
        if missing:
            waiting.append({**entry, "missing": missing})
        else:
            ready.append(entry)
            if not checked.shows_ci_result and not dry_run:  # before the label, so that a failed try is repeated
                client.show_ci_result(listed.head_sha, next(check.details_url for check in newest_checks(checked.checks) if check.workflow == CI_WORKFLOWS[0]))
        if labelled == (not missing) or missing == [ReadyRule.CONFLICTS_UNKNOWN]:
            continue
        changes.append(f"#{listed.number}: '{ReadyRule.LABEL}' {'removed' if missing else 'set'}")
        if dry_run:
            continue
        if missing:
            client.remove_label(listed.number, ReadyRule.LABEL)
        else:
            client.ensure_label(ReadyRule.LABEL, ReadyRule.LABEL_COLOR, ReadyRule.LABEL_DESCRIPTION)
            client.add_label(listed.number, ReadyRule.LABEL)
    return {"dry_run": dry_run, "ready": ready, "waiting": waiting, "label_changes": changes}


def run(args: argparse.Namespace) -> int:
    """Carry out the command and print its result as JSON."""
    print(json.dumps(next_pull_requests(NextClient(repo=args.repo), Checkout(Path(__file__).resolve().parents[2]), args.dry_run), indent=2))
    return 0


def add_command(commands: Any) -> None:
    """Add ``next`` to the command line of ``python -m scripts.pr_stack``."""
    parser = commands.add_parser("next", help="Show which pull request can be merged now and what the others miss; keep the label true.")
    parser.add_argument("--dry-run", action="store_true", help="Print the result; change no label.")
    parser.set_defaults(run=run)
