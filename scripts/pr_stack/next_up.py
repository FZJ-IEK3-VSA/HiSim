"""The command ``next``: which pull request can be merged now, and what the others that target main still miss.

It also keeps the label ``ready to merge`` true: a pull request that misses nothing gets it, one that misses something
loses it. The rule is in :class:`ReadyRule`.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import time
from typing import Any, Dict, List, Sequence, Tuple

from scripts.pr_stack.client import StackClient
from scripts.pr_stack_roller import CheckItem, PullRequestSnapshot, classify_pr, parse_pr_snapshot


class ReadyRule:
    """Decides whether a pull request can be merged by hand now.

    It needs a review whose findings are settled, a green CI on its newest commit and no conflict. The approval ``main``
    asks for is not counted: the owner overrides it when merging by hand.
    """

    LABEL = "ready to merge"
    LABEL_COLOR = "0e8a16"
    LABEL_DESCRIPTION = "Reviewed, no open question, CI green on this content, targets main without conflicts"
    #: The reviewer sets one of these once every finding is settled, and takes it off when the content changes.
    REVIEWED_LABEL_PREFIX = "reviewed:"
    MAIN = "main"
    #: The workflows that must have succeeded. Each reports a success also when the pull request changes nothing it tests.
    REQUIRED_WORKFLOWS = ("tests", "quality", "golden-check")
    #: The conclusions of the jobs of a run that did nothing, such as one a label started and the next label cancelled.
    CONCLUSIONS_OF_AN_IDLE_JOB = frozenset({"SKIPPED", "CANCELLED"})
    #: The workflow that reports the nightly run on main: a fault of main, not of the pull request.
    NIGHTLY_WORKFLOW = "nightly-status"
    #: What GitHub says about conflicts until it has worked them out.
    UNKNOWN = "UNKNOWN"

    @classmethod
    def current_checks(cls, checks: Sequence[CheckItem]) -> Tuple[CheckItem, ...]:
        """Return the checks that count: those of each workflow's newest run that did something.

        GitHub lists the checks of every run on a commit. When the CI ran again on the same commit, the older run's
        failures are out of date. The nightly run's state is left out. Example: ``tests`` failed in run 1, succeeded in
        run 2 and was skipped in run 3, so its checks of run 2 count.

        Args:
            checks: Every check of the pull request's newest commit.
        """
        newest: Dict[str, int] = {}
        for check in checks:
            if check.run_id is not None and check.conclusion not in cls.CONCLUSIONS_OF_AN_IDLE_JOB:
                newest[check.workflow] = max(newest.get(check.workflow, 0), check.run_id)
        return tuple(
            check for check in checks
            if check.workflow != cls.NIGHTLY_WORKFLOW and (check.run_id is None or check.run_id == newest.get(check.workflow))
        )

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
        if not any(label.startswith(cls.REVIEWED_LABEL_PREFIX) for label in pull_request.labels):
            missing.append("no review")
        own_checks = cls.current_checks(pull_request.checks)
        succeeded = {check.workflow for check in own_checks if check.conclusion == "SUCCESS"}
        not_run = [workflow for workflow in cls.REQUIRED_WORKFLOWS if workflow not in succeeded]
        evaluation = classify_pr(dataclasses.replace(pull_request, checks=own_checks))
        if evaluation.phase == "FAILED":
            missing.append("CI failed: " + ", ".join(sorted({check.name for check in evaluation.failed_checks})))
        elif evaluation.phase != "GREEN":
            missing.append(f"CI is {evaluation.phase.lower()}")
        elif not_run:
            missing.append("did not run: " + ", ".join(not_run))
        if mergeable == "CONFLICTING":
            missing.append("conflicts with main")
        elif mergeable == cls.UNKNOWN:
            missing.append("GitHub has not worked out yet whether it conflicts")
        return missing


class NextClient(StackClient):
    """The access to GitHub, with the checks and the conflicts of one pull request."""

    #: GitHub works out conflicts only when asked, and answers a few seconds later.
    ATTEMPTS = 4
    SECONDS_BETWEEN_ATTEMPTS = 2.0

    def with_checks(self, pr_number: int) -> Tuple[PullRequestSnapshot, str]:
        """Return a pull request with its checks and what GitHub says about conflicts, asked again while unknown."""
        fields = "number,headRefName,baseRefName,headRefOid,state,isDraft,labels,statusCheckRollup,mergeable"
        raw: dict[str, Any] = {}
        for attempt in range(self.ATTEMPTS):
            if attempt:
                time.sleep(self.SECONDS_BETWEEN_ATTEMPTS)
            raw = json.loads(self._run_checked(["gh", "pr", "view", str(pr_number), "--repo", self.repo, "--json", fields]))
            if raw["mergeable"] != ReadyRule.UNKNOWN:
                break
        return parse_pr_snapshot(raw), str(raw["mergeable"])


def _followers(pull_request: PullRequestSnapshot, all_open: Sequence[PullRequestSnapshot]) -> List[int]:
    """Return the pull requests that target this one's branch: what comes after it in the stack."""
    return [other.number for other in all_open if other.base_ref == pull_request.head_ref]


def next_pull_requests(client: NextClient, dry_run: bool) -> dict[str, Any]:
    """Report every open pull request that targets main and set or remove its label ``ready to merge``.

    A pull request that carries the label but targets another branch loses it as well. While GitHub has not worked out
    the conflicts, the label stays as it is.

    Args:
        client: The access to GitHub.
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
        mergeable = ""
        if listed.base_ref != ReadyRule.MAIN:
            missing = [f"targets {listed.base_ref}"]
            if not labelled:
                continue
        else:
            checked, mergeable = client.with_checks(listed.number)
            missing = ReadyRule.missing(checked, mergeable)
        entry: dict[str, Any] = {"pr": listed.number, "branch": listed.head_ref, "after_it": _followers(listed, all_open)}
        if missing:
            waiting.append({**entry, "missing": missing})
        else:
            ready.append(entry)
        if labelled == (not missing) or mergeable == ReadyRule.UNKNOWN:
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
    print(json.dumps(next_pull_requests(NextClient(repo=args.repo), args.dry_run), indent=2))
    return 0


def add_command(commands: Any) -> None:
    """Add ``next`` to the command line of ``python -m scripts.pr_stack``."""
    parser = commands.add_parser("next", help="Show which pull request can be merged now and what the others miss; keep the label true.")
    parser.add_argument("--dry-run", action="store_true", help="Print the result; change no label.")
    parser.set_defaults(run=run)
