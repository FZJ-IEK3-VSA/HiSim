#!/usr/bin/env python3
"""Fails when the last nightly verification of main failed or is missing.

Pull requests run only a part of what the scheduled workflows run on main, for example no full year. This script
is their check ``nightly-status``: it asks GitHub for the last finished run of each scheduled workflow and exits
with 1 when one of them did not succeed, naming its failed jobs, or is older than its schedule allows. Example::

    nightly-main.yml: failure on 2026-12-23T09:32:03Z, https://github.com/...
      failed: tests / pytest (extendedbase-1)

It uses the standard library alone, so the job needs no installation. It reads ``GITHUB_REPOSITORY`` and
``GITHUB_TOKEN``, which GitHub Actions provides.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, ClassVar, Mapping, Optional


class NightlyStatus:
    """The verdict on the scheduled workflows of main, read from the GitHub API."""

    #: The scheduled workflows and how old their last finished run may be. ``nightly-main.yml`` pauses on Mondays, so
    #: two of its runs lie up to 48 hours apart, and a busy day delays the start by up to seven hours.
    #: ``weekly-cold-cache.yml`` also runs on some pushes to main, which count like its scheduled runs.
    MAXIMAL_AGE_BY_WORKFLOW: ClassVar[Mapping[str, timedelta]] = {
        "nightly-main.yml": timedelta(hours=72),
        "assemblies-nightly.yml": timedelta(hours=72),
        "weekly-cold-cache.yml": timedelta(days=9),
    }
    #: The conclusions of a job that did its work or had none. ``cancelled`` is not one: GitHub ends a job that way when
    #: it exceeds its ``timeout-minutes`` or when no runner took it.
    CONCLUSIONS_OF_A_GOOD_JOB: ClassVar[frozenset[str]] = frozenset({"success", "skipped", "neutral"})

    @classmethod
    def last_run_with_a_verdict(
        cls, runs: list[dict[str, Any]], jobs_of: Callable[[dict[str, Any]], list[dict[str, Any]]]
    ) -> Optional[dict[str, Any]]:
        """Return the newest finished run that says something about main.

        A skipped run does not, and neither does a run cancelled before a runner took any of its jobs, as one is that a
        newer run replaced in the queue. A run cancelled later does: one job that exceeds its time limit makes GitHub
        call the whole run cancelled, even when another job failed.

        Args:
            runs: The runs of one workflow as the GitHub API lists them, in any order.
            jobs_of: Returns the jobs of a run.

        Returns:
            The run, or ``None`` when no run has a verdict.
        """
        for run in sorted(runs, key=lambda run: str(run["created_at"]), reverse=True):
            if run["status"] != "completed" or run["conclusion"] == "skipped":
                continue
            if run["conclusion"] != "cancelled" or any(job["runner_id"] for job in jobs_of(run)):
                return run
        return None

    @classmethod
    def problem_of(cls, workflow: str, run: Optional[dict[str, Any]], now: datetime) -> Optional[str]:
        """Return what is wrong with a scheduled workflow, or ``None`` when its last run succeeded in time.

        Args:
            workflow: The file name of the workflow, a key of :attr:`MAXIMAL_AGE_BY_WORKFLOW`.
            run: Its last run on main with a verdict, if there is one.
            now: The present time, with its time zone.

        Returns:
            One line naming the workflow and the problem, or ``None``.
        """
        if run is None:
            return f"{workflow}: no finished run on main"
        if run["conclusion"] != "success":
            return f"{workflow}: {run['conclusion']} on {run['created_at']}, {run['html_url']}"
        maximal_age = cls.MAXIMAL_AGE_BY_WORKFLOW[workflow]
        if now - datetime.fromisoformat(run["created_at"].replace("Z", "+00:00")) > maximal_age:
            hours = round(maximal_age.total_seconds() / 3600)
            return f"{workflow}: the last finished run is of {run['created_at']}, more than {hours} hours ago, {run['html_url']}"
        return None

    @classmethod
    def failed_jobs(cls, jobs: list[dict[str, Any]]) -> list[str]:
        """Return the sorted names of the jobs that failed or were cancelled, each cancelled one marked as such."""
        return sorted(
            job["name"] + (" (cancelled: time limit, lost runner or by hand)" if job["conclusion"] == "cancelled" else "")
            for job in jobs if job["conclusion"] not in cls.CONCLUSIONS_OF_A_GOOD_JOB
        )

    @classmethod
    def report(cls, read: Callable[[str], dict[str, Any]], now: datetime) -> list[str]:
        """Return the lines that describe every problem of the scheduled workflows, none when all is well.

        Args:
            read: Reads a path of the repository's API, such as ``actions/runs/5/jobs``, and returns its JSON.
            now: The present time, with its time zone.

        Returns:
            One line per workflow with a problem, each followed by a line naming its failed jobs if it has any.
        """

        def jobs_of(run: dict[str, Any]) -> list[dict[str, Any]]:
            """Return the jobs of a run."""
            jobs: list[dict[str, Any]] = read(f"actions/runs/{run['id']}/jobs?per_page=100")["jobs"]
            return jobs

        lines = []
        for workflow in cls.MAXIMAL_AGE_BY_WORKFLOW:
            runs = read(f"actions/workflows/{workflow}/runs?branch=main&per_page=30")["workflow_runs"]
            run = cls.last_run_with_a_verdict(runs, jobs_of)
            problem = cls.problem_of(workflow, run, now)
            if problem is None:
                continue
            lines.append(problem)
            if run is not None and run["conclusion"] != "success":
                failed = cls.failed_jobs(jobs_of(run))
                lines.append("  failed: " + (", ".join(failed) or "no job; see the run"))
        return lines


def read_from_github(path: str) -> dict[str, Any]:
    """Read one path of this repository's GitHub API and return its JSON; a refused request raises."""
    request = urllib.request.Request(
        f"https://api.github.com/repos/{os.environ['GITHUB_REPOSITORY']}/{path}",
        headers={"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}", "Accept": "application/vnd.github+json"},
    )
    with urllib.request.urlopen(request, timeout=60) as response:  # nosec B310 - the address is fixed to https
        answer: dict[str, Any] = json.load(response)
    return answer


def main() -> int:
    """Print the state of the scheduled workflows; return 1 when one of them has a problem."""
    lines = NightlyStatus.report(read_from_github, datetime.now(timezone.utc))
    if not lines:
        print("The last scheduled runs on main succeeded.")
        return 0
    print("The scheduled verification of main has a problem. It is not caused by this pull request:")
    print("\n".join(lines))
    print("After the fix is on main, start the workflow there by hand and re-run this check.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
