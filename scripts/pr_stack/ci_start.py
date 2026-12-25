"""The command ``ci``: starts the CI of the next pull request of a stack when runners have nothing to do.

A pull request that targets ``main`` gets its CI from GitHub. One higher up in a stack gets it from the label ``run-ci``,
which this command sets: lowest pull request first, and only when no job waits for a runner. A pull request has more jobs
than there are runners, so one that starts earlier only delays those below it. The rule is in :class:`CiRule`.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, FrozenSet, List, Optional, Sequence, Set, Tuple

from scripts.pr_stack.checks import PullRequestSnapshot, classify_pr, workflows_without_success
from scripts.pr_stack.next_up import NextClient, ReadyRule
from scripts.pr_stack.panel import ChangedFile, PanelRule
from scripts.pr_stack_roller import RUN_CI_LABEL


@dataclass(frozen=True)
class CiLoad:
    """What the CI of the whole repository is doing, whoever started it."""

    #: The branches with an unfinished run of a pull request or one started by hand, but not ``main``.
    branches: FrozenSet[str]
    #: When the newest unfinished run was created, on any branch.
    newest_run: Optional[datetime]
    #: The jobs that wait for one of our runners, on any branch. GitHub lists a job only once the jobs it needs are done.
    waiting_jobs: int
    #: The runners that are online and have no job.
    free_runners: int


class CiRule:
    """Decides when the CI has room for another pull request, and which pull requests wait for something else."""

    #: A safeguard, should GitHub's numbers about jobs or runners be wrong.
    MAXIMAL_BRANCHES = 6
    #: A new run shows one small job at first and the others only after it, so its jobs cannot be counted yet.
    MINUTES_UNTIL_ALL_JOBS_SHOW = 5
    BELOW_FAILED = "the CI of #{number} below it failed"
    LOCAL_TESTS = "it changes only data, texts or tests; the local tests are enough until it targets main"
    NOT_STARTED = "it was asked for a CI run on this commit and none has started"

    @classmethod
    def no_room_because(cls, load: CiLoad, maximal_branches: int, now: datetime) -> Optional[str]:
        """Return why no further CI run may start now, or ``None`` when one may.

        Example: 48 runners, 45 of them free, and three branches with their full-year run left. No job waits, so the next
        pull request starts.
        """
        if not load.free_runners:
            return "every runner has a job"
        if load.waiting_jobs:
            return f"{load.waiting_jobs} jobs wait for a runner"
        if load.newest_run and now - load.newest_run < timedelta(minutes=cls.MINUTES_UNTIL_ALL_JOBS_SHOW):
            return f"a run began less than {cls.MINUTES_UNTIL_ALL_JOBS_SHOW} minutes ago and may not show all its jobs yet"
        if len(load.branches) >= maximal_branches:
            return f"{len(load.branches)} branches are in the CI"
        return None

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
    """The access to GitHub, with what the CI is doing."""

    UNFINISHED = ("queued", "in_progress", "pending", "waiting", "requested")
    EVENTS = ("pull_request", "workflow_dispatch")
    #: GitHub keeps some runs queued forever, for example those of a workflow that was deleted. They are not counted.
    MAXIMAL_AGE = timedelta(days=1)
    #: The label of our own runners; a job for one of GitHub's does not take their time.
    RUNNER_LABEL = "self-hosted"

    def load(self) -> CiLoad:
        """Ask what the CI is doing; when every runner has a job, the rest is not asked for."""
        free_runners = len(self._listing('.runners[] | select(.status == "online" and (.busy | not)) | .id', "actions/runners?per_page=100"))
        if not free_runners:
            return CiLoad(frozenset(), None, 0, 0)
        since = (datetime.now(timezone.utc) - self.MAXIMAL_AGE).strftime("%Y-%m-%dT%H:%M:%SZ")
        runs: Dict[int, Tuple[str, str, str]] = {}  # by number, since a run may move on to another status between two questions
        for status in self.UNFINISHED:
            for number, event, branch, created in self._listing(
                ".workflow_runs[] | [.id, .event, .head_branch, .created_at]", f"actions/runs?status={status}&created=%3E{since}&per_page=100"
            ):
                runs[number] = (event, branch, created)
        waiting = sum(
            len(self._listing(f'.jobs[] | select(.status == "queued" and (.labels | index("{self.RUNNER_LABEL}"))) | .id', f"actions/runs/{number}/jobs?per_page=100"))
            for number in runs
        )
        return CiLoad(
            branches=frozenset(branch for event, branch, _created in runs.values() if event in self.EVENTS and branch != ReadyRule.MAIN),
            newest_run=max((datetime.fromisoformat(created) for _event, _branch, created in runs.values()), default=None),
            waiting_jobs=waiting,
            free_runners=free_runners,
        )

    def _listing(self, query: str, path: str) -> List[Any]:
        """Return what a ``jq`` query finds on every page of a listing of the repository."""
        out = self._run_checked(["gh", "api", "--paginate", "--jq", f"{query} | @json", f"repos/{self.repo}/{path}"])
        return [json.loads(line) for line in out.splitlines()]


class CiStarter:
    """Starts CI runs and remembers between two calls what it has learned about a commit."""

    def __init__(self, client: CiClient, maximal_branches: int, dry_run: bool) -> None:
        """Hold the access to GitHub, how many branches may be in the CI and whether to report only."""
        self.client = client
        self.maximal_branches = maximal_branches
        self.dry_run = dry_run
        #: The commits that need no CI run, and those asked for one, by pull request.
        self._settled: Dict[int, str] = {}
        self._asked: Dict[int, str] = {}

    def start_next(self) -> dict[str, Any]:
        """Start the CI of the lowest pull request that needs it, if there is room.

        It starts one at a time: how many jobs that one has shows only some minutes later.

        Returns:
            The number of the pull request started or ``None``, why there is no room, the branches in the CI, and by
            reason the pull requests passed over.
        """
        load = self.client.load()
        no_room = CiRule.no_room_because(load, self.maximal_branches, datetime.now(timezone.utc))
        started: Optional[int] = None
        held: Dict[str, List[int]] = {}
        failed_below: Dict[str, int] = {}  # a branch -> the pull request whose fault it holds
        for listed in [] if no_room else CiRule.lowest_first(self.client.open_pull_requests()):
            if listed.base_ref in failed_below:
                failed_below[listed.head_ref] = failed_below[listed.base_ref]
            if listed.head_ref in load.branches or self._settled.get(listed.number) == listed.head_sha:
                continue
            reason = CiRule.waits_for(listed) or self._look_closer(listed, failed_below)
            if reason:
                held.setdefault(reason, []).append(listed.number)
            elif self._settled.get(listed.number) != listed.head_sha:
                self._start(listed)
                started = listed.number
                break
        return {"dry_run": self.dry_run, "started": started, "no_room": no_room, "in_ci": sorted(load.branches), "held": held}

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
    print(json.dumps(CiStarter(CiClient(repo=args.repo), args.max_branches, args.dry_run).start_next(), indent=2))
    return 0


def add_command(commands: Any) -> None:
    """Add ``ci`` to the command line of ``python -m scripts.pr_stack``."""
    parser = commands.add_parser("ci", help="Start the CI of the lowest reviewed pull request that needs it, when no job waits for a runner.")
    parser.add_argument("--max-branches", type=int, default=CiRule.MAXIMAL_BRANCHES, metavar="N",
                        help=f"Start nothing while so many branches are in the CI (default: {CiRule.MAXIMAL_BRANCHES}).")
    parser.add_argument("--dry-run", action="store_true", help="Print what would be started; set no label.")
    parser.set_defaults(run=run)
