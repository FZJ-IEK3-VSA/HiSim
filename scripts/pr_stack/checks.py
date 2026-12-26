"""The CI state of a pull request: its checks as GitHub lists them, and what they say together."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, ClassVar, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

#: The workflows whose success shows that the CI ran on a pull request. Each reports one also when the pull request
#: changes nothing it tests, so both must have succeeded before a merge. The workflow ``tests`` is not among them: it runs
#: only for a pull request from a fork, but where it did run and failed, the pull request counts as failed all the same.
CI_WORKFLOWS = ("quality", "golden-check")
#: The workflow that runs the tests of a pull request.
TESTS_WORKFLOW = "tests (pants)"
#: The workflows that run the tests in Pants, with their files. They must have succeeded before a merge as well. Many stacked
#: pull requests were tested before these existed, so they can also be started by themselves.
PANTS_WORKFLOWS = {TESTS_WORKFLOW: "tests-pants.yml", "golden-year-in-pants": "golden-year-in-pants.yml"}
#: The workflow that reports the nightly run on main: a fault of main, not of the pull request.
NIGHTLY_WORKFLOW = "nightly-status"
FAIL_CONCLUSIONS: frozenset[str] = frozenset(
    {"FAILURE", "TIMED_OUT", "ACTION_REQUIRED", "STARTUP_FAILURE", "ERROR"}
)
CANCELLED_CONCLUSIONS: frozenset[str] = frozenset({"CANCELLED"})
SUCCESS = "SUCCESS"
RUNNING = "RUNNING"
_RUN_JOB_URL_RE = re.compile(r"/actions/runs/(\d+)/job/(\d+)")


@dataclass(frozen=True)
class CheckItem:
    """One status check entry from ``gh pr view --json statusCheckRollup``."""

    name: str
    workflow: str
    status: str
    conclusion: str
    details_url: str
    run_id: Optional[int]
    job_id: Optional[int]


@dataclass(frozen=True)
class PullRequestSnapshot:
    """Immutable snapshot of a GitHub pull request's metadata and check rollup."""

    number: int
    head_ref: str
    base_ref: str
    head_sha: str
    state: str
    is_draft: bool
    labels: Tuple[str, ...]
    checks: Tuple[CheckItem, ...]
    mergeable: str = "UNKNOWN"  # what GitHub says about conflicts: "MERGEABLE" | "CONFLICTING" | "UNKNOWN"
    is_from_fork: bool = False
    #: Whether its title or text holds a marker that keeps GitHub from starting a workflow.
    text_stops_ci: bool = False
    #: Whether the last commit carries the status that says that every required workflow succeeded.
    shows_ci_result: bool = False

    #: The reviewer sets one of these once every finding is settled, and takes it off when the content changes.
    REVIEWED_LABEL_PREFIX: ClassVar[str] = "reviewed:"
    #: The panel's round is over. It comes after the first review and does not replace it.
    PANEL_DONE_LABEL: ClassVar[str] = "reviewed: panel"
    MAIN: ClassVar[str] = "main"
    #: The commit status that shows the CI result on a commit for which GitHub does not list every run.
    CI_STATUS: ClassVar[str] = "CI of this content"
    #: GitHub starts no workflow for a push whose last commit says one of these. A squash merge takes title and text over.
    CI_STOPPERS: ClassVar[Tuple[str, ...]] = ("[skip ci]", "[ci skip]", "[no ci]", "[skip actions]", "[actions skip]", "skip-checks: true", "skip-checks:true")

    @property
    def has_own_branch(self) -> bool:
        """Whether its branch is one of this repository and not ``main``, so that something may be pushed there.

        A fork's branch lies elsewhere and may have the name of one of ours, even ``main``.
        """
        return not self.is_from_fork and self.head_ref != self.MAIN

    @property
    def is_reviewed(self) -> bool:
        """Whether somebody has reviewed it and settled the findings, for example with the label ``reviewed: opus``."""
        return any(label.startswith(self.REVIEWED_LABEL_PREFIX) and label != self.PANEL_DONE_LABEL for label in self.labels)


@dataclass(frozen=True)
class PrEvaluation:
    """Classified CI state of a single pull request."""

    phase: str  # "MERGED" | "CLOSED" | "GREEN" | "RUNNING" | "FAILED" | "CANCELLED" | "IDLE"
    total_checks: int
    passed_checks: int
    skipped_checks: int
    pending_checks: int
    failed_checks: Tuple[CheckItem, ...]
    cancelled_checks: Tuple[CheckItem, ...]


def parse_run_and_job_ids(details_url: str) -> Tuple[Optional[int], Optional[int]]:
    """Extract ``(run_id, job_id)`` from a GitHub Actions job URL, or ``(None, None)``."""
    match = _RUN_JOB_URL_RE.search(details_url or "")
    if not match:
        return None, None
    return int(match.group(1)), int(match.group(2))


def parse_checks(rollup: Sequence[Any]) -> Tuple[CheckItem, ...]:
    """Parse the list ``statusCheckRollup`` of ``gh pr view --json``; entries that are no objects are passed over."""
    checks: List[CheckItem] = []
    for entry in rollup:
        if not isinstance(entry, Mapping):
            continue
        url = str(entry.get("detailsUrl") or "")
        run_id, job_id = parse_run_and_job_ids(url)
        normalized = entry
        if entry.get("__typename") == "StatusContext":  # a commit status: one state instead of status and conclusion
            state = str(entry.get("state") or "")
            waiting = state in ("PENDING", "EXPECTED")
            normalized = {"name": entry.get("context"), "status": state if waiting else "COMPLETED", "conclusion": "" if waiting else state}
        checks.append(
            CheckItem(
                name=str(normalized.get("name") or ""),
                workflow=str(normalized.get("workflowName") or ""),
                status=str(normalized.get("status") or ""),
                conclusion=str(normalized.get("conclusion") or ""),
                details_url=url,
                run_id=run_id,
                job_id=job_id,
            )
        )
    return tuple(checks)


def parse_pr_snapshot(raw: Mapping[str, Any]) -> PullRequestSnapshot:
    """Parse ``gh pr view --json ...`` JSON into a :class:`PullRequestSnapshot`."""
    labels = tuple(
        str(item.get("name", ""))
        for item in (raw.get("labels") or [])
        if isinstance(item, Mapping) and item.get("name")
    )
    checks = parse_checks(raw.get("statusCheckRollup") or [])
    text = f"{raw.get('title') or ''}\n{raw.get('body') or ''}".lower()
    return PullRequestSnapshot(
        number=int(raw["number"]),
        head_ref=str(raw["headRefName"]),
        base_ref=str(raw["baseRefName"]),
        head_sha=str(raw.get("headRefOid") or ""),
        state=str(raw.get("state") or "OPEN"),
        is_draft=bool(raw.get("isDraft", False)),
        labels=labels,
        checks=checks,
        mergeable=str(raw.get("mergeable") or "UNKNOWN"),
        is_from_fork=bool(raw.get("isCrossRepository", False)),
        text_stops_ci=any(stopper in text for stopper in PullRequestSnapshot.CI_STOPPERS),
        shows_ci_result=any(check.name == PullRequestSnapshot.CI_STATUS for check in checks),
    )


def newest_checks(checks: Sequence[CheckItem]) -> Tuple[CheckItem, ...]:
    """Return the checks that count: those of each workflow's newest run that did something.

    GitHub lists the checks of every run on a commit. When the CI ran again on the same commit, the older run's failures
    are out of date, and a run a label started and the next label cancelled says nothing. A workflow without a run that
    did something keeps all its checks. The state of the nightly run on main is left out. Example: ``tests`` failed in run 1, succeeded in run 2 and was skipped in run 3,
    so its checks of run 2 count.

    Args:
        checks: Every check of the pull request's newest commit.
    """
    newest: Dict[str, int] = {}
    for check in checks:
        if check.run_id is not None and check.conclusion not in CANCELLED_CONCLUSIONS | {"SKIPPED"}:
            newest[check.workflow] = max(newest.get(check.workflow, 0), check.run_id)
    return tuple(
        check for check in checks
        if check.workflow != NIGHTLY_WORKFLOW and (check.run_id is None or check.run_id == newest.get(check.workflow, check.run_id))
    )


def workflow_states(checks: Sequence[CheckItem], workflows: Iterable[str]) -> Dict[str, str]:
    """Return what the newest run of each workflow came to: ``FAILED``, ``RUNNING``, ``CANCELLED``, ``SUCCESS`` or ``MISSING``.

    One failed job decides, then one that is not done, then a cancelled one. Example: of ``tests`` 30 jobs succeeded and one
    was cancelled, so its state is ``CANCELLED``.
    """
    newest = newest_checks(checks)
    states = {}
    for workflow in workflows:
        own = [check for check in newest if check.workflow == workflow]
        if any(check.conclusion in FAIL_CONCLUSIONS for check in own):
            states[workflow] = "FAILED"
        elif any(check.status != "COMPLETED" for check in own):
            states[workflow] = RUNNING
        elif any(is_cancelled_job(check) for check in own):
            states[workflow] = "CANCELLED"
        else:
            states[workflow] = SUCCESS if any(check.conclusion == SUCCESS for check in own) else "MISSING"
    return states


def is_cancelled_job(check: CheckItem) -> bool:
    """Return whether a job was cancelled; one cancelled before its matrix was known keeps the placeholder in its name and never was a job."""
    return check.conclusion in CANCELLED_CONCLUSIONS and "${{" not in check.name


def workflows_without_success(pull_request: PullRequestSnapshot, workflows: Iterable[str] = CI_WORKFLOWS) -> List[str]:
    """Return those of some workflows that did not succeed on a pull request."""
    return [workflow for workflow, state in workflow_states(pull_request.checks, workflows).items() if state != SUCCESS]


def ci_result_counts(pull_request: PullRequestSnapshot) -> bool:
    """Return whether every workflow of the CI succeeded or is still running, and nothing else failed.

    Only then may a push tell GitHub to start no CI: a running one goes on, and its result counts for the pushed commit as
    well. The Pants workflows can follow by themselves.
    """
    states = workflow_states(pull_request.checks, CI_WORKFLOWS).values()
    return classify_pr(pull_request).phase != "FAILED" and all(state in (SUCCESS, RUNNING) for state in states)


def classify_pr(pr: PullRequestSnapshot) -> PrEvaluation:
    """Classify a pull request's current CI status into a single roller phase.

    Only the newest run of each workflow counts (:func:`newest_checks`). A pull request is green only when one of the
    ``CI_WORKFLOWS`` succeeded: GitHub's own checks, such as the one of ``dependabot.yml``, also run where the CI did not.
    """
    if pr.state == "MERGED":
        return PrEvaluation("MERGED", 0, 0, 0, 0, (), ())
    if pr.state == "CLOSED":
        return PrEvaluation("CLOSED", 0, 0, 0, 0, (), ())

    checks = newest_checks(pr.checks)
    failed = tuple(c for c in checks if c.conclusion in FAIL_CONCLUSIONS)
    cancelled = tuple(c for c in checks if is_cancelled_job(c))
    pending = sum(1 for c in checks if c.status != "COMPLETED")
    passed = sum(1 for c in checks if c.conclusion == "SUCCESS")
    skipped = sum(1 for c in checks if c.conclusion == "SKIPPED")
    total = len(checks)
    ci_ran = any(c.conclusion == "SUCCESS" and c.workflow in CI_WORKFLOWS for c in checks)

    if failed:
        phase = "FAILED"
    elif pending > 0:
        phase = "RUNNING"
    elif cancelled:
        phase = "CANCELLED"
    elif not ci_ran:
        # An unlabeled stacked PR either has 0 checks or only skipped/ghost-cancelled entries.
        phase = "IDLE"
    else:
        phase = "GREEN"

    return PrEvaluation(
        phase=phase,
        total_checks=total,
        passed_checks=passed,
        skipped_checks=skipped,
        pending_checks=pending,
        failed_checks=failed,
        cancelled_checks=cancelled,
    )
