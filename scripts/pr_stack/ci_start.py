"""The command ``ci``: starts the CI of the next pull request of a stack when runners have nothing to do.

A pull request that targets ``main`` gets its CI from GitHub. One higher up in a stack gets it from the label ``run-ci``,
which this command sets: lowest pull request first, and only when no job waits for a runner. A pull request has more jobs
than there are runners, so one that starts earlier only delays those below it. The rule is in :class:`CiRule`.

``ci --dry-run`` shows the order in which it would start them, and why it passes the others over.

Before a start the pull request below is merged in, so that the CI tests what ``main`` will hold. The lowest pull requests of
a stack are the next in line. They are tested again although their CI succeeded when that merge changes one of their own
files. Otherwise only the Pants workflows run, if they have not run yet.
"""

from __future__ import annotations

import argparse
import json
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, FrozenSet, Iterator, List, Optional, Sequence, Set, Tuple

from scripts.pr_stack.checkout import Checkout, RealConflict, Update
from scripts.pr_stack.checks import PANTS_WORKFLOWS, PullRequestSnapshot, classify_pr, workflows_without_success
from scripts.pr_stack.next_up import NextClient, ReadyRule
from scripts.pr_stack.panel import ChangedFile, PanelRule, label_for_panel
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


@dataclass(frozen=True)
class Decision:
    """What the command does with one pull request."""

    pull_request: PullRequestSnapshot
    #: Why it gets no CI run now; ``None`` when it gets one.
    reason: Optional[str]
    #: The merge of the pull request below that is pushed before the run, and the number of that pull request.
    merge: Optional[Update] = None
    below: Optional[int] = None
    #: The files of the workflows to start by themselves; empty when the whole CI runs.
    workflows: Tuple[str, ...] = ()


class CiRule:
    """Decides when the CI has room for another pull request, and which pull requests wait for something else."""

    #: A safeguard, should GitHub's numbers about jobs or runners be wrong.
    MAXIMAL_BRANCHES = 6
    #: A new run shows one small job at first and the others only after it, so its jobs cannot be counted yet.
    MINUTES_UNTIL_ALL_JOBS_SHOW = 2
    #: How many pull requests above the one that targets ``main`` are the next in line. A new commit below makes their
    #: tests run again, so it is not the whole stack.
    MAXIMAL_AHEAD = 5
    BELOW_FAILED = "the CI of #{number} below it failed"
    LOCAL_TESTS = "it changes only data, texts or tests; the local tests are enough until it is one of the next in line"
    SUCCEEDED = "its CI succeeded"
    PANTS_LATER = "its CI succeeded, the Pants workflows run when it is one of the next in line"
    RUNNING = "its CI runs"
    #: What a pull request waits for only until it is one of the next in line.
    UNTIL_IT_IS_NEXT = (PANTS_LATER, LOCAL_TESTS)
    PANEL_FIRST = "the review panel has to look at it first"
    NO_ANSWER = "GitHub did not answer about it"
    #: Texts, and data and tests that say nothing about the rest of the program.
    FOLDERS_WITHOUT_CI = ("hisim/", "tests/", "docs/", "roadmap/", "system_docs/", "golden_references/", ".beads/", ".agents/")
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

    @classmethod
    def needs_ci(cls, files: Sequence[ChangedFile]) -> bool:
        """Return whether a pull request changes the program, its inputs, the build or the CI, and not only data, texts or tests.

        Example: a price under ``hisim/`` and a test need none; ``pyproject.toml``, ``tests/BUILD`` and an energy system do.
        """
        def one_does(path: str) -> bool:
            """Decide for one file."""
            if path.endswith((".md", ".rst")):
                return False
            if path.rsplit("/", 1)[-1] == "BUILD" or not path.startswith(cls.FOLDERS_WITHOUT_CI):
                return True
            return path.endswith(".py") and not path.startswith("tests/")

        return any(one_does(file.path) for file in files)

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
    #: GitHub shows a pushed commit on the pull request after a few seconds.
    ATTEMPTS_TO_SEE_A_PUSH = 20
    SECONDS_BETWEEN_LOOKS = 3.0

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

    def start_workflow(self, file: str, branch: str) -> None:
        """Start a Pants workflow on a branch, for the tests its changes since ``main`` can affect."""
        self._run_checked(["gh", "workflow", "run", file, "--repo", self.repo, "--ref", branch, "-f", "scope=changed"])

    def _listing(self, query: str, path: str) -> List[Any]:
        """Return what a ``jq`` query finds on every page of a listing of the repository."""
        out = self._run_checked(["gh", "api", "--paginate", "--jq", f"{query} | @json", f"repos/{self.repo}/{path}"])
        return [json.loads(line) for line in out.splitlines()]

    def shows(self, pr_number: int, commit: str) -> bool:
        """Wait until a pull request ends at a pushed commit; return whether it does in the end.

        Until then GitHub still answers with the commit before and its successful checks.
        """
        for attempt in range(self.ATTEMPTS_TO_SEE_A_PUSH):
            if attempt:
                time.sleep(self.SECONDS_BETWEEN_LOOKS)
            if self.fetch_pr(pr_number).head_sha == commit:
                return True
        return False


class CiStarter:
    """Starts CI runs and remembers between two calls what it has learned about a commit."""

    #: How many pull requests GitHub is asked about at the same time.
    QUESTIONS_AT_ONCE = 5

    def __init__(self, client: CiClient, checkout: Checkout, maximal_branches: int, dry_run: bool) -> None:
        """Hold the access to GitHub and to git, how many branches may be in the CI and whether to report only."""
        self.client = client
        self.checkout = checkout
        self.maximal_branches = maximal_branches
        self.dry_run = dry_run
        #: Why a pull request needs no CI run, with the state this holds for: its commit, the one below, the branch below that.
        self._settled: Dict[int, Tuple[Tuple[str, ...], str]] = {}
        #: The commits asked for a CI run, by pull request.
        self._asked: Dict[int, str] = {}

    def start_next(self) -> dict[str, Any]:
        """Start the CI of the lowest pull request that needs it, if there is room.

        It starts one at a time: how many jobs that one has shows only some minutes later.

        Returns:
            The number of the pull request started or ``None``, the pull request merged into it before or ``None``, why
            there is no room, the branches in the CI, and by reason the pull requests passed over.
        """
        load = self.client.load()
        no_room = CiRule.no_room_because(load, self.maximal_branches, datetime.now(timezone.utc))
        started: Optional[Decision] = None
        held: Dict[str, List[int]] = {}
        for decision in [] if no_room else self.decisions(load.branches):
            if decision.reason is None:
                self._start(decision)
                started = decision
                break
            held.setdefault(decision.reason, []).append(decision.pull_request.number)
        return {
            "started": started.pull_request.number if started else None, "merged_in": started.below if started else None,
            "workflows": list(started.workflows) if started else [], "no_room": no_room, "in_ci": sorted(load.branches), "held": held,
        }

    def plan(self) -> str:
        """Describe stack by stack, in merge order, what happens with every open pull request as things stand now.

        A start carries its place in the order of all starts. Neighbours passed over for the same reason share a line.
        """
        load = self.client.load()
        no_room = CiRule.no_room_because(load, self.maximal_branches, datetime.now(timezone.utc))
        starts = 0
        stacks: Dict[str, List[Tuple[str, List[str]]]] = {}  # the lowest branch of a stack -> what happens, with the numbers
        lowest: Dict[str, str] = {}  # a branch -> the lowest one of its stack
        for decision in self.decisions(load.branches):
            branch, base = decision.pull_request.head_ref, decision.pull_request.base_ref
            lowest[branch] = lowest.get(base, branch)
            lines = stacks.setdefault(lowest[branch], [])
            text = decision.reason
            if text is None:
                starts += 1
                what = "the Pants workflows" if decision.workflows else "the CI"
                merge = f", after #{decision.below} is merged into it" if decision.below else ""
                text = f"start {starts}: {what}{merge}"
            if not lines or lines[-1][0] != text:
                lines.append((text, []))
            lines[-1][1].append(f"#{decision.pull_request.number}")
        output = [f"No CI starts now: {no_room}." if no_room else "There is room for one more CI run now."]
        for lines in sorted(stacks.values(), key=lambda lines: -sum(len(numbers) for _text, numbers in lines)):
            count = sum(len(numbers) for _text, numbers in lines)
            heading = f"Stack of {count}, in merge order:" if count > 1 else "On their own:"
            if heading not in output or count > 1:
                output += ["", heading]
            output += [f"   {' '.join(numbers)}: {text}" for text, numbers in lines]
        return "\n".join(output)

    def decisions(self, branches_in_ci: FrozenSet[str]) -> Iterator[Decision]:
        """Decide about every open pull request, lowest first; the caller stops when it has started one.

        Args:
            branches_in_ci: The branches with an unfinished run.
        """
        pull_requests = CiRule.lowest_first(self.client.open_pull_requests())
        by_branch = {pull_request.head_ref: pull_request for pull_request in pull_requests}
        unknown = [item for item in pull_requests if self._remembered(item, by_branch.get(item.base_ref)) is None]
        with ThreadPoolExecutor(self.QUESTIONS_AT_ONCE) as pool:
            answers = dict(zip([item.number for item in unknown], pool.map(self._ask, unknown)))
        failed_below: Dict[str, int] = {}  # a branch -> the pull request whose fault it holds
        ahead = {ReadyRule.MAIN: -1}  # a branch that is tested, or in the CI -> how far it is above the one that targets main
        for listed in pull_requests:
            if listed.base_ref in failed_below:
                failed_below[listed.head_ref] = failed_below[listed.base_ref]
            below = by_branch.get(listed.base_ref)
            position = ahead.get(listed.base_ref, CiRule.MAXIMAL_AHEAD) + 1
            if position <= CiRule.MAXIMAL_AHEAD and self._settled.get(listed.number, ((), ""))[1] in CiRule.UNTIL_IT_IS_NEXT:
                del self._settled[listed.number]
            remembered = self._remembered(listed, below)
            if remembered:
                decision = Decision(listed, remembered)
            else:
                answer = answers[listed.number] if listed.number in answers else self._ask(listed)
                reason, missing = self._reason_by_checks(listed, answer, failed_below)
                if listed.head_ref in branches_in_ci:
                    decision = Decision(listed, CiRule.RUNNING)
                else:
                    decision = self._decide(listed, below, reason, missing, position <= CiRule.MAXIMAL_AHEAD)
            if decision.reason in (CiRule.SUCCEEDED, CiRule.PANTS_LATER):  # a fault of one below was corrected here
                failed_below.pop(listed.head_ref, None)
            if decision.reason in (None, CiRule.SUCCEEDED, CiRule.RUNNING) and listed.head_ref not in failed_below and not CiRule.waits_for(listed):
                ahead[listed.head_ref] = position
            yield decision

    @staticmethod
    def _state(listed: PullRequestSnapshot, below: Optional[PullRequestSnapshot]) -> Tuple[str, ...]:
        """Return what a remembered reason depends on."""
        return (listed.head_sha, below.head_sha, below.base_ref) if below else (listed.head_sha,)

    def _remembered(self, listed: PullRequestSnapshot, below: Optional[PullRequestSnapshot]) -> Optional[str]:
        """Return why a pull request needs no CI run, if that is known and nothing has changed since."""
        state, reason = self._settled.get(listed.number, ((), ""))
        return reason if state == self._state(listed, below) else None

    def _ask(self, listed: PullRequestSnapshot) -> Optional[Tuple[PullRequestSnapshot, str]]:
        """Return a pull request with its checks and what GitHub says about conflicts, or ``None`` without an answer.

        One failed question must not discard the answers about all the others.
        """
        try:
            return self.client.with_checks(listed.number)
        except RuntimeError:
            return None

    def _reason_by_checks(
        self, listed: PullRequestSnapshot, answer: Optional[Tuple[PullRequestSnapshot, str]], failed_below: Dict[str, int]
    ) -> Tuple[Optional[str], Tuple[str, ...]]:
        """Return why the checks of a pull request speak against a CI run, or ``None``, and the Pants workflows it lacks.

        One whose CI failed is added to ``failed_below``, since every pull request above holds the same fault.
        """
        if answer is None:
            return CiRule.NO_ANSWER, ()
        checked, mergeable = answer
        evaluation = classify_pr(checked)
        missing = tuple(workflows_without_success(checked, PANTS_WORKFLOWS))
        reason: Optional[str] = None
        if evaluation.phase == "FAILED":
            failed_below[listed.head_ref] = listed.number
            reason = "its CI failed: " + ", ".join(sorted({check.name for check in evaluation.failed_checks}))
        elif evaluation.phase == "GREEN" and not workflows_without_success(checked):
            reason = CiRule.SUCCEEDED
        elif evaluation.phase == "RUNNING":
            reason = CiRule.RUNNING
        elif listed.head_ref in failed_below:
            reason = CiRule.BELOW_FAILED.format(number=failed_below[listed.head_ref])
        elif mergeable == "CONFLICTING":  # GitHub starts no workflow for it
            reason = f"conflicts with {listed.base_ref}"
        elif self._asked.get(listed.number) == listed.head_sha:
            reason = CiRule.NOT_STARTED
        return reason, missing

    def _decide(
        self, listed: PullRequestSnapshot, below: Optional[PullRequestSnapshot], reason: Optional[str], missing: Tuple[str, ...], is_next: bool
    ) -> Decision:
        """Decide about a pull request without an unfinished run, whose checks are known.

        One of the next in line is brought up to the one below it. When that changes a file it changes itself, its CI runs
        again although it succeeded: ``follow`` would have to test it after the merge otherwise. When it does not, only the
        Pants workflows run, if they have not. One of the next in line is also tested when it changes only data, texts or
        tests.

        Args:
            listed: The pull request.
            below: The one it targets, or ``None`` when it targets ``main``.
            reason: Why its checks speak against a CI run, if they do.
            missing: The Pants workflows that have not succeeded on it.
            is_next: Whether it is one of the next in line, and those below it are tested or in the CI.
        """
        waits_for = CiRule.waits_for(listed)
        if waits_for or reason not in (None, CiRule.SUCCEEDED):
            return Decision(listed, waits_for or reason)
        if reason is None:
            if not is_next and not CiRule.needs_ci(self.client.changed_files(listed.number)):
                return self._settle(listed, below, CiRule.LOCAL_TESTS)
            if label_for_panel(self.client, [listed], self.dry_run)["labelled"]:
                return Decision(listed, CiRule.PANEL_FIRST)
        elif not is_next:
            return self._settle(listed, below, CiRule.PANTS_LATER)
        try:
            merge = self._merge_below(listed, below, keeps_ci=reason is not None) if below else None
        except RealConflict as conflict:
            return Decision(listed, f"conflicts with {listed.base_ref} in {conflict}")
        lower = below.number if below and merge else None
        if reason is None or (merge and not merge.skips_ci):
            return Decision(listed, None, merge, lower)
        if not missing:  # what the merge brings in was tested below, so it needs no push
            return self._settle(listed, below, reason)
        if self._asked.get(listed.number) == listed.head_sha:
            return Decision(listed, CiRule.NOT_STARTED)
        return Decision(listed, None, merge, lower, tuple(PANTS_WORKFLOWS[workflow] for workflow in missing))

    def _settle(self, listed: PullRequestSnapshot, below: Optional[PullRequestSnapshot], reason: str) -> Decision:
        """Remember why a pull request needs no CI run, so that GitHub is not asked about it again."""
        self._settled[listed.number] = (self._state(listed, below), reason)
        return Decision(listed, reason)

    def _merge_below(self, listed: PullRequestSnapshot, below: PullRequestSnapshot, keeps_ci: bool) -> Optional[Update]:
        """Return the merge of the pull request below into this one, or ``None`` when this one holds it already."""
        self.checkout.git("fetch", "--quiet", "origin", below.head_ref, listed.head_ref)
        return self.checkout.merge_below(below.head_sha, listed.head_sha, below.number, keeps_ci)

    def _start(self, decision: Decision) -> None:
        """Push the merge of the pull request below, if there is one, and make sure the CI starts.

        A push starts the CI of a pull request that carries the label. Without a push a label that is set already is taken
        off first, since only setting it starts a run. Single workflows are started by hand on the branch.
        """
        if self.dry_run:
            return
        pull_request, merge = decision.pull_request, decision.merge
        is_labelled = RUN_CI_LABEL in pull_request.labels
        if merge:
            self.checkout.push(merge.commit, pull_request.head_ref, expected=pull_request.head_sha)
            if not is_labelled or decision.workflows:
                self.client.shows(pull_request.number, merge.commit)  # so that the runs start on the pushed commit
        elif is_labelled and not decision.workflows:
            self.client.remove_label(pull_request.number, RUN_CI_LABEL)
        for workflow in decision.workflows:
            self.client.start_workflow(workflow, pull_request.head_ref)
        if not decision.workflows and not (merge and is_labelled):
            self.client.add_label(pull_request.number, RUN_CI_LABEL)
        self._asked[pull_request.number] = merge.commit if merge else pull_request.head_sha


def run(args: argparse.Namespace) -> int:
    """Carry out the command and print its result as JSON, or with ``--dry-run`` the whole plan as text."""
    starter = CiStarter(CiClient(repo=args.repo), Checkout(Path(__file__).resolve().parents[2]), args.max_branches, args.dry_run)
    print(starter.plan() if args.dry_run else json.dumps(starter.start_next(), indent=2))
    return 0


def add_command(commands: Any) -> None:
    """Add ``ci`` to the command line of ``python -m scripts.pr_stack``."""
    parser = commands.add_parser("ci", help="Start the CI of the lowest reviewed pull request that needs it, when no job waits for a runner.")
    parser.add_argument("--max-branches", type=int, default=CiRule.MAXIMAL_BRANCHES, metavar="N",
                        help=f"Start nothing while so many branches are in the CI (default: {CiRule.MAXIMAL_BRANCHES}).")
    parser.add_argument("--dry-run", action="store_true", help="Show every start in its order and why the others are passed over; change nothing.")
    parser.set_defaults(run=run)
