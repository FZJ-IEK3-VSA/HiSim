"""The command ``ci``: starts the CI of the next pull requests of a stack while there is room for them.

A pull request that targets ``main`` gets its CI from GitHub. One higher up in a stack gets it from the label ``run-ci``,
which this command sets: lowest pull request first, and only while few others are in the CI. The rule is in :class:`CiRule`.
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence, Set

from scripts.pr_stack.checks import PullRequestSnapshot, classify_pr, workflows_without_success
from scripts.pr_stack.next_up import NextClient, ReadyRule
from scripts.pr_stack.panel import ChangedFile, PanelRule
from scripts.pr_stack_roller import RUN_CI_LABEL


class CiRule:
    """Decides which pull requests wait for something else before they get a CI run."""

    #: So many branches may be in the CI at once, over the whole repository, whoever started them.
    SLOTS = 3
    BELOW_FAILED = "the CI of #{number} below it failed"
    LOCAL_TESTS = "it changes only data, texts or tests; the local tests are enough until it targets main"
    NOT_STARTED = "it was asked for a CI run on this commit and none has started"

    @staticmethod
    def waits_for(pull_request: PullRequestSnapshot) -> Optional[str]:
        """Return what a pull request still waits for, or ``None`` when its content is settled.

        A CI run before the review panel is done is wasted: its findings lead to changes, and these need another run.
        """
        if pull_request.is_draft:
            return "it is a draft"
        if not pull_request.is_reviewed:
            return "no review"
        if PanelRule.LABEL in pull_request.labels:
            return "the review panel is not done"
        return None

    @staticmethod
    def needs_ci(files: Sequence[ChangedFile]) -> bool:
        """Return whether a pull request changes the program or the CI, and not only data, texts or tests."""
        return any(file.path.startswith(".github/") or (file.path.endswith(".py") and not file.path.startswith("tests/")) for file in files)

    @staticmethod
    def lowest_first(pull_requests: Sequence[PullRequestSnapshot]) -> List[PullRequestSnapshot]:
        """Return the pull requests in the order they can be merged: by how many lie below them, then by number.

        Example: #5 targets ``main``, #3 targets the branch of #5, #4 targets ``main``. The order is #4, #5, #3.
        """
        by_branch = {pull_request.head_ref: pull_request for pull_request in pull_requests}

        def number_below(pull_request: PullRequestSnapshot) -> int:
            """Count the open pull requests below one; a ring of them, which no stack is, ends the count."""
            seen: Set[str] = {pull_request.head_ref}
            branch = pull_request.base_ref
            while branch in by_branch and branch not in seen:
                seen.add(branch)
                branch = by_branch[branch].base_ref
            return len(seen) - 1

        return sorted(pull_requests, key=lambda pull_request: (number_below(pull_request), pull_request.number))


class CiClient(NextClient):
    """The access to GitHub, with the branches that are in the CI."""

    UNFINISHED = ("queued", "in_progress", "pending", "waiting", "requested")
    EVENTS = ("pull_request", "workflow_dispatch")
    #: GitHub keeps some runs queued forever, for example those of a workflow that was deleted. They hold no slot.
    MAXIMAL_AGE = timedelta(days=1)

    def branches_in_ci(self) -> Set[str]:
        """Return the branches with an unfinished run of a pull request or one started by hand, but not ``main``."""
        since = (datetime.now(timezone.utc) - self.MAXIMAL_AGE).strftime("%Y-%m-%dT%H:%M:%SZ")
        branches: Set[str] = set()
        for status in self.UNFINISHED:
            out = self._run_checked(
                ["gh", "api", "--paginate", "--jq", ".workflow_runs[] | [.event, .head_branch] | @json",
                 f"repos/{self.repo}/actions/runs?status={status}&created=%3E{since}&per_page=100"]
            )
            branches.update(branch for event, branch in map(json.loads, out.splitlines()) if event in self.EVENTS)
        return branches - {ReadyRule.MAIN}


class CiStarter:
    """Starts CI runs and remembers between two calls what it has learned about a commit."""

    def __init__(self, client: CiClient, slots: int, dry_run: bool) -> None:
        """Hold the access to GitHub, how many branches may be in the CI and whether to report only."""
        self.client = client
        self.slots = slots
        self.dry_run = dry_run
        #: The commits that need no CI run, and those asked for one, by pull request.
        self._settled: Dict[int, str] = {}
        self._asked: Dict[int, str] = {}

    def fill(self, just_pushed: Sequence[str] = ()) -> dict[str, Any]:
        """Start the CI of the lowest pull requests that need it, until every slot is taken.

        Args:
            just_pushed: Branches pushed a moment ago; their CI starts by itself, but GitHub may not list it yet.

        Returns:
            The branches in the CI before, the pull requests started, and by reason those passed over.
        """
        in_ci = self.client.branches_in_ci() | set(just_pushed)
        free = self.slots - len(in_ci)
        started: List[int] = []
        held: Dict[str, List[int]] = {}
        failed_below: Dict[str, int] = {}  # a branch -> the pull request whose fault it holds
        for listed in CiRule.lowest_first(self.client.open_pull_requests()) if free > 0 else []:
            if listed.base_ref in failed_below:
                failed_below[listed.head_ref] = failed_below[listed.base_ref]
            if listed.head_ref in in_ci or self._settled.get(listed.number) == listed.head_sha:
                continue
            reason = CiRule.waits_for(listed) or self._look_closer(listed, failed_below)
            if reason:
                held.setdefault(reason, []).append(listed.number)
            elif self._settled.get(listed.number) != listed.head_sha:
                self._start(listed)
                started.append(listed.number)
                if len(started) == free:
                    break
        return {"dry_run": self.dry_run, "in_ci": sorted(in_ci), "slots": self.slots, "started": started, "held": held}

    def _look_closer(self, listed: PullRequestSnapshot, failed_below: Dict[str, int]) -> Optional[str]:
        """Ask GitHub for the checks and files of one pull request and return why it gets no CI run now.

        A commit that needs none, because its CI succeeded, is noted as settled and has no reason. One whose CI failed is
        added to ``failed_below``, since every pull request above holds the same fault.
        """
        checked, mergeable = self.client.with_checks(listed.number)
        evaluation = classify_pr(checked)
        if evaluation.phase == "FAILED":
            failed_below[listed.head_ref] = listed.number
            return "its CI failed: " + ", ".join(sorted({check.name for check in evaluation.failed_checks}))
        if evaluation.phase == "GREEN" and not workflows_without_success(checked):
            self._settled[listed.number] = listed.head_sha
            return None
        if listed.head_ref in failed_below:
            return CiRule.BELOW_FAILED.format(number=failed_below[listed.head_ref])
        if mergeable == "CONFLICTING":  # GitHub starts no workflow for it
            return f"conflicts with {listed.base_ref}"
        if listed.base_ref != ReadyRule.MAIN and not CiRule.needs_ci(self.client.changed_files(listed.number)):
            return CiRule.LOCAL_TESTS
        if self._asked.get(listed.number) == listed.head_sha:
            return CiRule.NOT_STARTED
        return None

    def _start(self, pull_request: PullRequestSnapshot) -> None:
        """Set the label that starts the CI; one that is set already is taken off first, since only setting it starts a run."""
        self._asked[pull_request.number] = pull_request.head_sha
        if self.dry_run:
            return
        if RUN_CI_LABEL in pull_request.labels:
            self.client.remove_label(pull_request.number, RUN_CI_LABEL)
        self.client.add_label(pull_request.number, RUN_CI_LABEL)


def run(args: argparse.Namespace) -> int:
    """Carry out the command and print its result as JSON."""
    print(json.dumps(CiStarter(CiClient(repo=args.repo), args.slots, args.dry_run).fill(), indent=2))
    return 0


def add_command(commands: Any) -> None:
    """Add ``ci`` to the command line of ``python -m scripts.pr_stack``."""
    parser = commands.add_parser("ci", help="Start the CI of the next reviewed pull requests, lowest first, while there is room.")
    parser.add_argument("--slots", type=int, default=CiRule.SLOTS, help=f"How many branches may be in the CI at once (default: {CiRule.SLOTS}).")
    parser.add_argument("--dry-run", action="store_true", help="Print what would be started; set no label.")
    parser.set_defaults(run=run)
