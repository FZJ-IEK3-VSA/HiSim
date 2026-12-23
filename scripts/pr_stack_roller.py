#!/usr/bin/env python3
"""Autonomous 2-slot CI stack roller and golden-bless orchestrator for HiSim PR stacks.

Keeps up to ``--max-slots`` pull requests in CI at once in topological stack order, auto-retries
known transient self-hosted infrastructure flakes (DNS/cache blips, cold-LPG 600 s timeouts,
Podman container startup errors), and exits immediately with structured JSON on actionable events
so an agent only spends reasoning turns when a real failure or completed golden bless needs
attention:

* Exit code ``0``: ``ALL_GREEN`` (or ``STATUS`` in ``status`` subcommand).
* Exit code ``1``: ``REAL_FAILURE`` (failing job metadata + extracted log tails).
* Exit code ``10``: ``BLESS_READY`` (``golden-update.yml`` succeeded and opened a bless PR).

Stacked pull requests targeting ``bot/**`` stay silent until this script adds the ``run-ci`` label
(matched by the workflows' ``pull_request`` ``labeled`` trigger), so every PR keeps a clean
single-PR diff until its parent merges.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import re
import subprocess
import sys
import threading
import urllib.parse
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple

DEFAULT_REPO = "FZJ-IEK3-VSA/HiSim"
RUN_CI_LABEL = "run-ci"
LOCALREVIEW_READY_LABEL = "localreview-ready"
LOCALREVIEW_FINALFAIL_LABEL = "localreview-finalfail"
GOLDEN_UPDATE_WORKFLOW = "golden-update.yml"

EXIT_ALL_GREEN = 0
EXIT_REAL_FAILURE = 1
EXIT_BLESS_READY = 10

FAIL_CONCLUSIONS: frozenset[str] = frozenset(
    {"FAILURE", "TIMED_OUT", "ACTION_REQUIRED", "STARTUP_FAILURE"}
)
CANCELLED_CONCLUSIONS: frozenset[str] = frozenset({"CANCELLED"})

#: Patterns matching known transient self-hosted runner / cache / LPG infrastructure flakes.
TRANSIENT_FLAKE_PATTERNS: Tuple[re.Pattern[str], ...] = (
    re.compile(r"EAI_AGAIN", re.IGNORECASE),
    re.compile(r"ECONNRESET|ETIMEDOUT|socket hang up", re.IGNORECASE),
    re.compile(r"container not known", re.IGNORECASE),
    re.compile(r"The runner has received a shutdown signal", re.IGNORECASE),
    re.compile(r"The job was not acquired by Runner", re.IGNORECASE),
    re.compile(r"remote:\s*Internal Server Error", re.IGNORECASE),
    re.compile(r"timed out after\s+600(?:\.0+)?\s*s", re.IGNORECASE),
    re.compile(r"ran longer than its timeout of\s+\d+\s*s", re.IGNORECASE),
    re.compile(r"killed after\s+\d+(?:\.\d+)?\s*s.*(?:lpg|full_year)", re.IGNORECASE),
)

_RUN_JOB_URL_RE = re.compile(r"/actions/runs/(\d+)/job/(\d+)")
_LOCALREVIEW_MARKER_RE = re.compile(r"<!--\s*localreview:\s*([^>]+?)\s*-->")


def parse_localreview_marker(text: str) -> Optional[Dict[str, str]]:
    """Extract the ``key=value`` fields of the first ``<!-- localreview: ... -->`` marker in a PR comment.

    For example ``<!-- localreview: sha=abc verdict=ready -->`` gives ``{"sha": "abc", "verdict": "ready"}``.
    Returns ``None`` if the comment has no marker or the marker has no fields.
    """
    match = _LOCALREVIEW_MARKER_RE.search(text or "")
    if not match:
        return None
    fields: Dict[str, str] = {}
    for token in match.group(1).split():
        if "=" in token:
            key, value = token.split("=", 1)
            fields[key.strip()] = value.strip()
    return fields or None


def is_localreview_ready(pr: "PullRequestSnapshot", comments: Sequence[str]) -> bool:
    """Return True if a local reviewer signed off the current head commit of ``pr``.

    That needs the label ``localreview-ready``, no label ``localreview-finalfail``, and the verdict ``ready`` in the
    newest marker for the head commit. For example, ``verdict=ready`` followed by ``verdict=changes`` for the same
    commit is not ready. A PR whose head commit is unknown is never ready.

    Args:
        pr: The pull request to judge.
        comments: The bodies of its comments, oldest first.
    """
    if not pr.head_sha or LOCALREVIEW_READY_LABEL not in pr.labels or LOCALREVIEW_FINALFAIL_LABEL in pr.labels:
        return False
    verdict: Optional[str] = None
    for body in comments:
        marker = parse_localreview_marker(body)
        if marker and marker.get("sha") == pr.head_sha:
            verdict = marker.get("verdict")
    return verdict == "ready"


CommandRunner = Callable[[Sequence[str]], subprocess.CompletedProcess[str]]


def _default_runner(cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
    """Execute a subprocess command and capture UTF-8 output."""
    return subprocess.run(list(cmd), capture_output=True, text=True, check=False)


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


def parse_pr_snapshot(raw: Mapping[str, Any]) -> PullRequestSnapshot:
    """Parse ``gh pr view --json ...`` JSON into a :class:`PullRequestSnapshot`."""
    labels = tuple(
        str(item.get("name", ""))
        for item in (raw.get("labels") or [])
        if isinstance(item, Mapping) and item.get("name")
    )
    checks: List[CheckItem] = []
    for entry in raw.get("statusCheckRollup") or []:
        if not isinstance(entry, Mapping):
            continue
        url = str(entry.get("detailsUrl") or "")
        run_id, job_id = parse_run_and_job_ids(url)
        if entry.get("__typename") == "StatusContext":  # a commit status: one state instead of status and conclusion
            state = str(entry.get("state") or "")
            waiting = state in ("PENDING", "EXPECTED")
            entry = {"name": entry.get("context"), "status": state if waiting else "COMPLETED", "conclusion": "" if waiting else state}
        checks.append(
            CheckItem(
                name=str(entry.get("name") or ""),
                workflow=str(entry.get("workflowName") or ""),
                status=str(entry.get("status") or ""),
                conclusion=str(entry.get("conclusion") or ""),
                details_url=url,
                run_id=run_id,
                job_id=job_id,
            )
        )
    return PullRequestSnapshot(
        number=int(raw["number"]),
        head_ref=str(raw["headRefName"]),
        base_ref=str(raw["baseRefName"]),
        head_sha=str(raw.get("headRefOid") or ""),
        state=str(raw.get("state") or "OPEN"),
        is_draft=bool(raw.get("isDraft", False)),
        labels=labels,
        checks=tuple(checks),
    )


def order_stack(prs: Sequence[PullRequestSnapshot]) -> List[PullRequestSnapshot]:
    """Order pull requests bottom-up by ``base_ref -> head_ref`` dependency, breaking ties by PR number."""
    by_number: Dict[int, PullRequestSnapshot] = {pr.number: pr for pr in prs}
    by_head: Dict[str, int] = {pr.head_ref: pr.number for pr in prs}
    remaining: Set[int] = set(by_number)
    ordered: List[PullRequestSnapshot] = []

    while remaining:
        ready = sorted(
            num
            for num in remaining
            if by_head.get(by_number[num].base_ref) not in remaining
        )
        if not ready:
            # Cycle fallback: emit remaining PRs in ascending number order.
            ready = sorted(remaining)
        for num in ready:
            ordered.append(by_number[num])
            remaining.remove(num)
    return ordered


def _is_superseded_cancelled_check(
    check: CheckItem,
    latest_success_run_by_workflow: Mapping[str, int],
) -> bool:
    """Return True if a ``CANCELLED`` check is a stale ghost entry superseded by a newer run."""
    if "${{" in check.name:
        return True
    if check.workflow and check.run_id is not None:
        latest_ok = latest_success_run_by_workflow.get(check.workflow)
        if latest_ok is not None and check.run_id < latest_ok:
            return True
    return False


def classify_pr(pr: PullRequestSnapshot) -> PrEvaluation:
    """Classify a pull request's current CI status into a single roller phase."""
    if pr.state == "MERGED":
        return PrEvaluation("MERGED", 0, 0, 0, 0, (), ())
    if pr.state == "CLOSED":
        return PrEvaluation("CLOSED", 0, 0, 0, 0, (), ())

    latest_success_run: Dict[str, int] = {}
    for check in pr.checks:
        if check.conclusion == "SUCCESS" and check.workflow and check.run_id is not None:
            prev = latest_success_run.get(check.workflow)
            if prev is None or check.run_id > prev:
                latest_success_run[check.workflow] = check.run_id

    failed = tuple(c for c in pr.checks if c.conclusion in FAIL_CONCLUSIONS)
    all_cancelled = tuple(c for c in pr.checks if c.conclusion in CANCELLED_CONCLUSIONS)
    cancelled = tuple(
        c for c in all_cancelled if not _is_superseded_cancelled_check(c, latest_success_run)
    )
    ignored_cancelled = len(all_cancelled) - len(cancelled)
    pending = sum(1 for c in pr.checks if c.status != "COMPLETED")
    passed = sum(1 for c in pr.checks if c.conclusion == "SUCCESS")
    skipped = sum(1 for c in pr.checks if c.conclusion == "SKIPPED")
    total = len(pr.checks)

    if failed:
        phase = "FAILED"
    elif pending > 0:
        phase = "RUNNING"
    elif cancelled:
        phase = "CANCELLED"
    elif total == 0 or (passed == 0 and skipped + ignored_cancelled == total):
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


def is_transient_infra_flake(log_text: str) -> Optional[str]:
    """Return the matched flake pattern string if ``log_text`` shows a known runner/infra flake."""
    for pattern in TRANSIENT_FLAKE_PATTERNS:
        match = pattern.search(log_text)
        if match:
            return match.group(0)
    return None


def extract_log_tail(log_text: str, max_lines: int = 45) -> str:
    """Return the most relevant tail lines of a failed Actions job log."""
    lines = [line.rstrip() for line in log_text.splitlines() if line.strip()]
    error_indices = [
        idx
        for idx, line in enumerate(lines)
        if any(token in line for token in ("FAILED ", "AssertionError", "##[error]", "KPI DIVERGENCE", "Error:"))
    ]
    if error_indices:
        start = max(0, error_indices[0] - 5)
        snippet = lines[start : start + max_lines]
        return "\n".join(snippet)
    return "\n".join(lines[-max_lines:])


class GitHubClient:
    """Thin, testable wrapper over ``gh`` CLI calls."""

    def __init__(self, repo: str = DEFAULT_REPO, runner: CommandRunner = _default_runner) -> None:
        """Initialize the GitHub CLI wrapper for ``repo``."""
        self.repo = repo
        self._run = runner

    def _run_checked(self, cmd: Sequence[str]) -> str:
        proc = self._run(cmd)
        if proc.returncode != 0:
            raise RuntimeError(f"Command failed ({proc.returncode}): {' '.join(cmd)}\n{proc.stderr.strip()}")
        return proc.stdout

    def fetch_pr(self, pr_number: int) -> PullRequestSnapshot:
        """Fetch metadata and check rollup for one pull request."""
        out = self._run_checked(
            [
                "gh",
                "pr",
                "view",
                str(pr_number),
                "--repo",
                self.repo,
                "--json",
                "number,headRefName,baseRefName,headRefOid,state,isDraft,labels,statusCheckRollup",
            ]
        )
        return parse_pr_snapshot(json.loads(out))

    def list_open_prs_by_prefix(self, head_prefix: str) -> List[int]:
        """List open PR numbers whose head branch starts with ``head_prefix``."""
        out = self._run_checked(
            [
                "gh",
                "pr",
                "list",
                "--repo",
                self.repo,
                "--state",
                "open",
                "--limit",
                "1000",
                "--json",
                "number,headRefName",
            ]
        )
        items = json.loads(out)
        return sorted(int(item["number"]) for item in items if str(item.get("headRefName", "")).startswith(head_prefix))

    def ensure_label(
        self,
        name: str = RUN_CI_LABEL,
        color: str = "0e8a16",
        description: str = "Trigger CI workflows on a stacked pull request",
    ) -> None:
        """Create a label if absent (idempotent); by default ``run-ci``."""
        proc = self._run(
            [
                "gh",
                "label",
                "create",
                name,
                "--repo",
                self.repo,
                "--color",
                color,
                "--description",
                description,
            ]
        )
        if proc.returncode != 0 and "already exists" not in proc.stderr.lower():
            raise RuntimeError(f"Could not ensure label '{name}': {proc.stderr.strip()}")

    def add_label(self, pr_number: int, label: str = RUN_CI_LABEL) -> None:
        """Add a label to a PR via the Issues REST endpoint."""
        self._run_checked(
            [
                "gh",
                "api",
                "-X",
                "POST",
                f"repos/{self.repo}/issues/{pr_number}/labels",
                "-f",
                f"labels[]={label}",
            ]
        )

    def remove_label(self, pr_number: int, label: str = RUN_CI_LABEL) -> None:
        """Remove a label from a PR if present (ignores 404)."""
        self._run(
            [
                "gh",
                "api",
                "-X",
                "DELETE",
                f"repos/{self.repo}/issues/{pr_number}/labels/{urllib.parse.quote(label)}",
            ]
        )

    def mark_ready(self, pr_number: int) -> None:
        """Convert a draft PR to ready for review."""
        self._run_checked(["gh", "pr", "ready", str(pr_number), "--repo", self.repo])

    def job_log(self, job_id: int) -> str:
        """Fetch raw text logs for one GitHub Actions job."""
        proc = self._run(["gh", "api", f"repos/{self.repo}/actions/jobs/{job_id}/logs"])
        return proc.stdout if proc.returncode == 0 else proc.stderr

    def rerun_failed_jobs(self, run_id: int) -> None:
        """Trigger ``gh run rerun --failed`` for a workflow run."""
        self._run_checked(["gh", "run", "rerun", str(run_id), "--failed", "--repo", self.repo])

    def dispatch_golden_update(self, branch: str, reason: str, force_rewrite: bool) -> None:
        """Dispatch ``golden-update.yml`` on ``branch``."""
        self._run_checked(
            [
                "gh",
                "workflow",
                "run",
                GOLDEN_UPDATE_WORKFLOW,
                "--repo",
                self.repo,
                "--ref",
                branch,
                "-f",
                f"reason={reason}",
                "-f",
                f"force_rewrite={'true' if force_rewrite else 'false'}",
            ]
        )

    def latest_workflow_run(self, workflow: str, branch: str) -> Optional[Dict[str, Any]]:
        """Return the latest workflow run record for ``workflow`` on ``branch``."""
        proc = self._run(
            [
                "gh",
                "run",
                "list",
                "--repo",
                self.repo,
                "--workflow",
                workflow,
                "--branch",
                branch,
                "--limit",
                "1",
                "--json",
                "databaseId,status,conclusion,headSha,url",
            ]
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return None
        runs = json.loads(proc.stdout)
        return runs[0] if runs else None

    def find_bless_pr(self, run_id: int) -> Optional[Dict[str, Any]]:
        """Find the PR opened by ``golden-update.yml`` for ``run_id``."""
        bless_branch = f"bless/golden-{run_id}"
        proc = self._run(
            [
                "gh",
                "pr",
                "list",
                "--repo",
                self.repo,
                "--head",
                bless_branch,
                "--json",
                "number,title,url,headRefName",
            ]
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return None
        items = json.loads(proc.stdout)
        return items[0] if items else None

    def pr_comment_bodies(self, pr_number: int) -> List[str]:
        """Return the bodies of all comments on ``pr_number``, oldest first.

        Raises:
            RuntimeError: If ``gh`` fails, so that an unreadable PR is not mistaken for one without comments.
        """
        out = self._run_checked(
            [
                "gh",
                "api",
                "--paginate",
                f"repos/{self.repo}/issues/{pr_number}/comments?per_page=100",
                "--jq",
                '.[] | .body // "" | tojson',
            ]
        )
        # One JSON string per line: gh versions differ in how they join the arrays of several pages. Not
        # splitlines(), which also splits at characters such as U+2028 that JSON leaves unescaped.
        return [json.loads(line) for line in out.split("\n") if line]

    def run_failed_jobs(self, run_id: int) -> List[Dict[str, Any]]:
        """Return failed job records for a workflow run."""
        proc = self._run(
            [
                "gh",
                "api",
                f"repos/{self.repo}/actions/runs/{run_id}/jobs?per_page=100",
            ]
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return []
        jobs = json.loads(proc.stdout).get("jobs", [])
        return [j for j in jobs if str(j.get("conclusion") or "").upper() in FAIL_CONCLUSIONS]


@dataclass
class RollerConfig:
    """Configuration for one ``roll`` invocation."""

    pr_numbers: Tuple[int, ...]
    max_slots: int = 2
    interval_seconds: int = 30
    max_flake_retries: int = 1
    bless_prs: frozenset[int] = frozenset()
    bless_force_prs: frozenset[int] = frozenset()
    require_localreview: bool = False
    dry_run: bool = False


def _trigger_ci_for_pr(client: GitHubClient, pr: PullRequestSnapshot, dry_run: bool) -> str:
    """Activate CI on an idle PR by applying the ``run-ci`` label (re-applying if already present)."""
    if dry_run:
        return f"DRY_RUN: would trigger CI on #{pr.number} ({pr.head_ref}, base={pr.base_ref})"
    if pr.is_draft:
        client.mark_ready(pr.number)
    if RUN_CI_LABEL in pr.labels:
        client.remove_label(pr.number, RUN_CI_LABEL)
    client.add_label(pr.number, RUN_CI_LABEL)
    return f"Triggered CI on #{pr.number} ({pr.head_ref}, base={pr.base_ref}) via label '{RUN_CI_LABEL}'"


def _try_retry_flakes(
    client: GitHubClient,
    pr: PullRequestSnapshot,
    failed_checks: Sequence[CheckItem],
    retries_used: Dict[Tuple[int, int], int],
    max_retries: int,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Retry failed runs that match known infra flakes; return remaining real failures and retry notes."""
    real_failures: List[Dict[str, Any]] = []
    retry_notes: List[str] = []
    retried_runs: Set[int] = set()

    for check in failed_checks:
        if check.run_id is not None and check.run_id in retried_runs:
            continue
        log_text = client.job_log(check.job_id) if check.job_id is not None else ""
        flake_match = is_transient_infra_flake(log_text)
        run_key = (pr.number, check.run_id or 0)
        if flake_match and check.run_id is not None and retries_used.get(run_key, 0) < max_retries:
            if check.run_id not in retried_runs:
                client.rerun_failed_jobs(check.run_id)
                retries_used[run_key] = retries_used.get(run_key, 0) + 1
                retried_runs.add(check.run_id)
                retry_notes.append(
                    f"Auto-retried PR #{pr.number} run {check.run_id} ({check.name}) after infra flake '{flake_match}'"
                )
            continue
        real_failures.append(
            {
                "workflow": check.workflow,
                "name": check.name,
                "conclusion": check.conclusion,
                "run_id": check.run_id,
                "job_id": check.job_id,
                "url": check.details_url,
                "flake_match": flake_match,
                "log_tail": extract_log_tail(log_text),
            }
        )
    return real_failures, retry_notes


def roll_once(
    client: GitHubClient,
    config: RollerConfig,
    retries_used: Dict[Tuple[int, int], int],
    blessing_dispatched: Dict[int, str],
    triggered_shas: Optional[Dict[int, str]] = None,
) -> Tuple[Optional[int], Dict[str, Any], List[str]]:
    """Run one scheduling & inspection tick across the stack.

    Returns ``(exit_code_or_none, payload, actions)``. When ``exit_code_or_none`` is ``None``, the
    roller keeps polling.
    """
    snapshots = order_stack([client.fetch_pr(num) for num in config.pr_numbers])
    evals: Dict[int, PrEvaluation] = {pr.number: classify_pr(pr) for pr in snapshots}
    triggered: Dict[int, str] = triggered_shas if triggered_shas is not None else {}
    actions: List[str] = []

    # 1. Inspect any in-flight golden-update dispatches first.
    active_blessing: Set[int] = set()
    for pr in snapshots:
        if pr.number not in blessing_dispatched:
            continue
        expected_sha = blessing_dispatched[pr.number]
        run = client.latest_workflow_run(GOLDEN_UPDATE_WORKFLOW, pr.head_ref)
        if not run or (run.get("headSha") and run.get("headSha") != expected_sha):
            active_blessing.add(pr.number)
            continue
        if run.get("status") != "completed":
            active_blessing.add(pr.number)
            continue
        run_id = int(run["databaseId"])
        if run.get("conclusion") == "success":
            bless_pr = client.find_bless_pr(run_id)
            return (
                EXIT_BLESS_READY,
                {
                    "event": "BLESS_READY",
                    "pr": pr.number,
                    "branch": pr.head_ref,
                    "run_id": run_id,
                    "run_url": run.get("url"),
                    "bless_pr": bless_pr.get("number") if bless_pr else None,
                    "bless_branch": f"bless/golden-{run_id}",
                    "bless_url": bless_pr.get("url") if bless_pr else None,
                },
                actions,
            )
        # Check failed golden-update jobs for transient infra flakes.
        failed_jobs = client.run_failed_jobs(run_id)
        checks = [
            CheckItem(
                name=str(j.get("name") or ""),
                workflow="golden-update",
                status="COMPLETED",
                conclusion=str(j.get("conclusion") or "FAILURE").upper(),
                details_url=str(j.get("html_url") or ""),
                run_id=run_id,
                job_id=int(j["id"]),
            )
            for j in failed_jobs
        ]
        real_failures, retry_notes = _try_retry_flakes(
            client, pr, checks, retries_used, config.max_flake_retries
        )
        actions.extend(retry_notes)
        if not real_failures and retry_notes:
            active_blessing.add(pr.number)
            continue
        return (
            EXIT_REAL_FAILURE,
            {
                "event": "REAL_FAILURE",
                "pr": pr.number,
                "branch": pr.head_ref,
                "base": pr.base_ref,
                "kind": "golden-update",
                "failures": real_failures or [{"workflow": "golden-update", "run_id": run_id, "url": run.get("url")}],
            },
            actions,
        )

    # 2. Inspect PR check failures across the stack (auto-retrying known infra flakes).
    for pr in snapshots:
        ev = evals[pr.number]
        if ev.phase != "FAILED":
            continue
        real_failures, retry_notes = _try_retry_flakes(
            client, pr, ev.failed_checks, retries_used, config.max_flake_retries
        )
        actions.extend(retry_notes)
        if not real_failures and retry_notes:
            evals[pr.number] = PrEvaluation(
                "RUNNING", ev.total_checks, ev.passed_checks, ev.skipped_checks, 1, (), ()
            )
            continue
        other_active = [
            other.number
            for other in snapshots
            if other.number != pr.number and (evals[other.number].phase == "RUNNING" or other.number in active_blessing)
        ]
        return (
            EXIT_REAL_FAILURE,
            {
                "event": "REAL_FAILURE",
                "pr": pr.number,
                "branch": pr.head_ref,
                "base": pr.base_ref,
                "kind": "pr-ci",
                "failures": real_failures,
                "other_active_prs": other_active,
            },
            actions,
        )

    # 2b. Loop-breaker for PRs already triggered at their current head SHA.
    for pr in snapshots:
        if not pr.head_sha or triggered.get(pr.number) != pr.head_sha:
            continue
        ev = evals[pr.number]
        if ev.phase == "IDLE":
            # Checks have not materialized yet after labeling; keep slot reserved instead of double-triggering.
            evals[pr.number] = PrEvaluation(
                "RUNNING", ev.total_checks, ev.passed_checks, ev.skipped_checks, 1, (), ()
            )
            continue
        if ev.phase == "CANCELLED":
            other_active = [
                other.number
                for other in snapshots
                if other.number != pr.number
                and (evals[other.number].phase == "RUNNING" or other.number in active_blessing)
            ]
            return (
                EXIT_REAL_FAILURE,
                {
                    "event": "REAL_FAILURE",
                    "pr": pr.number,
                    "branch": pr.head_ref,
                    "base": pr.base_ref,
                    "kind": "pr-ci-cancelled",
                    "failures": [
                        {
                            "workflow": c.workflow,
                            "name": c.name,
                            "conclusion": c.conclusion,
                            "run_id": c.run_id,
                            "job_id": c.job_id,
                            "url": c.details_url,
                        }
                        for c in ev.cancelled_checks
                    ],
                    "other_active_prs": other_active,
                },
                actions,
            )

    # 3. Fill free CI / golden-bless slots up to config.max_slots.
    active_count = len(active_blessing) + sum(1 for pr in snapshots if evals[pr.number].phase == "RUNNING")
    all_bless = config.bless_prs | config.bless_force_prs
    awaiting_localreview: Set[int] = set()
    for pr in snapshots:
        if active_count >= config.max_slots:
            break
        ev = evals[pr.number]
        if pr.number in active_blessing or ev.phase not in ("IDLE", "CANCELLED"):
            continue
        if config.require_localreview:
            try:
                # Without the label the PR cannot be ready, which saves a request per waiting PR and round.
                comments = client.pr_comment_bodies(pr.number) if LOCALREVIEW_READY_LABEL in pr.labels else []
            except RuntimeError as exc:
                # Only this PR is held back; the other PRs of this round go on.
                actions.append(f"Could not read the comments of #{pr.number}, trying again next round: {exc}")
                continue
            if not is_localreview_ready(pr, comments):
                awaiting_localreview.add(pr.number)
                actions.append(
                    f"Waiting on '{LOCALREVIEW_READY_LABEL}' @ {pr.head_sha[:10] or '?'} for #{pr.number} ({pr.head_ref})"
                )
                continue
        if pr.number in all_bless and pr.number not in blessing_dispatched:
            force = pr.number in config.bless_force_prs
            if config.dry_run:
                actions.append(
                    f"DRY_RUN: would dispatch {GOLDEN_UPDATE_WORKFLOW} on #{pr.number} ({pr.head_ref}, force={force})"
                )
            else:
                client.dispatch_golden_update(
                    pr.head_ref,
                    reason=f"PR #{pr.number}: automated golden bless via pr_stack_roller",
                    force_rewrite=force,
                )
                blessing_dispatched[pr.number] = pr.head_sha
                actions.append(f"Dispatched {GOLDEN_UPDATE_WORKFLOW} on #{pr.number} ({pr.head_ref}, force={force})")
            active_blessing.add(pr.number)
            active_count += 1
            continue
        note = _trigger_ci_for_pr(client, pr, config.dry_run)
        actions.append(note)
        if not config.dry_run and pr.head_sha:
            triggered[pr.number] = pr.head_sha
        evals[pr.number] = PrEvaluation("RUNNING", ev.total_checks, ev.passed_checks, ev.skipped_checks, 1, (), ())
        active_count += 1

    # 4. Check terminal ALL_GREEN condition.
    summary_rows = [
        {
            "pr": pr.number,
            "branch": pr.head_ref,
            "base": pr.base_ref,
            "phase": (
                "BLESSING"
                if pr.number in active_blessing
                else ("AWAITING_LOCALREVIEW" if pr.number in awaiting_localreview else evals[pr.number].phase)
            ),
            "labels": list(pr.labels),
            "passed": evals[pr.number].passed_checks,
            "pending": evals[pr.number].pending_checks,
            "total": evals[pr.number].total_checks,
        }
        for pr in snapshots
    ]
    if all(row["phase"] in ("GREEN", "MERGED", "CLOSED") for row in summary_rows):
        return (EXIT_ALL_GREEN, {"event": "ALL_GREEN", "stack": summary_rows}, actions)

    return (None, {"event": "IN_PROGRESS", "stack": summary_rows, "actions": actions}, actions)


def cmd_status(client: GitHubClient, pr_numbers: Sequence[int]) -> int:
    """Print topological status of the PR stack as JSON."""
    snapshots = order_stack([client.fetch_pr(num) for num in pr_numbers])
    rows = []
    for pr in snapshots:
        ev = classify_pr(pr)
        rows.append(
            {
                "pr": pr.number,
                "branch": pr.head_ref,
                "base": pr.base_ref,
                "state": pr.state,
                "draft": pr.is_draft,
                "labels": list(pr.labels),
                "phase": ev.phase,
                "passed": ev.passed_checks,
                "skipped": ev.skipped_checks,
                "pending": ev.pending_checks,
                "failed": len(ev.failed_checks),
                "cancelled": len(ev.cancelled_checks),
                "total": ev.total_checks,
            }
        )
    print(json.dumps({"event": "STATUS", "stack": rows}, indent=2))
    return EXIT_ALL_GREEN


def cmd_roll(client: GitHubClient, config: RollerConfig) -> int:
    """Run the 2-slot rolling loop until ALL_GREEN, BLESS_READY, or REAL_FAILURE."""
    if not config.dry_run:
        client.ensure_label(RUN_CI_LABEL)
    retries_used: Dict[Tuple[int, int], int] = {}
    blessing_dispatched: Dict[int, str] = {}
    triggered_shas: Dict[int, str] = {}
    stop = threading.Event()

    while True:
        try:
            code, payload, actions = roll_once(
                client, config, retries_used, blessing_dispatched, triggered_shas
            )
        except RuntimeError as exc:
            print(f"Transient gh error (will retry): {exc}", file=sys.stderr, flush=True)
            stop.wait(config.interval_seconds)
            continue

        for action in actions:
            print(action, file=sys.stderr, flush=True)

        if config.dry_run:
            print(json.dumps(payload, indent=2))
            return EXIT_ALL_GREEN if code is None else code
        if code is not None:
            print(json.dumps(payload, indent=2))
            return code
        stop.wait(config.interval_seconds)


def _resolve_pr_numbers(client: GitHubClient, prs: Optional[Sequence[int]], prefix: Optional[str]) -> Tuple[int, ...]:
    if prs:
        return tuple(prs)
    if prefix:
        found = client.list_open_prs_by_prefix(prefix)
        if not found:
            raise SystemExit(f"No open PRs found matching head prefix '{prefix}'")
        return tuple(found)
    raise SystemExit("Provide either --prs <N...> or --prefix <branch-prefix>")


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser."""
    parser = argparse.ArgumentParser(description="Autonomous 2-slot CI stack roller for HiSim PRs.")
    parser.add_argument("--repo", default=DEFAULT_REPO, help="GitHub owner/repo (default: FZJ-IEK3-VSA/HiSim).")
    sub = parser.add_subparsers(dest="command", required=True)

    for name in ("status", "roll"):
        sp = sub.add_parser(name)
        sp.add_argument("--prs", nargs="+", type=int, help="Explicit PR numbers in the stack.")
        sp.add_argument("--prefix", help="Discover all open PRs whose head branch starts with this prefix (e.g. bot/).")
        if name == "roll":
            sp.add_argument("--max-slots", type=int, default=2, help="Max concurrent PRs in CI / golden-update.")
            sp.add_argument("--interval", type=int, default=30, help="Polling interval in seconds.")
            sp.add_argument("--max-flake-retries", type=int, default=1, help="Auto-retries per run for infra flakes.")
            sp.add_argument("--bless", nargs="*", type=int, default=[], help="PRs needing golden-update (force=false).")
            sp.add_argument(
                "--bless-force", nargs="*", type=int, default=[], help="PRs needing golden-update (force=true)."
            )
            sp.add_argument(
                "--require-localreview",
                action="store_true",
                help="Only trigger CI / bless on PRs carrying 'localreview-ready' with a matching head-SHA comment.",
            )
            sp.add_argument("--dry-run", action="store_true", help="Inspect stack and print planned actions once.")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI entry point."""
    args = build_parser().parse_args(argv)
    client = GitHubClient(repo=args.repo)
    pr_numbers = _resolve_pr_numbers(client, args.prs, args.prefix)
    if args.command == "status":
        return cmd_status(client, pr_numbers)
    config = RollerConfig(
        pr_numbers=pr_numbers,
        max_slots=args.max_slots,
        interval_seconds=args.interval,
        max_flake_retries=args.max_flake_retries,
        bless_prs=frozenset(args.bless or ()),
        bless_force_prs=frozenset(args.bless_force or ()),
        require_localreview=bool(args.require_localreview),
        dry_run=bool(args.dry_run),
    )
    return cmd_roll(client, config)


if __name__ == "__main__":
    sys.exit(main())
