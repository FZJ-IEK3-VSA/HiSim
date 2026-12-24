"""The command ``follow``: after a merge into ``main``, prepare the next pull request of the stack for its own.

After a squash merge ``main`` holds the merged changes as one new commit, while the next pull request still holds them as
the original commits. Git sees them twice and reports conflicts that are none. ``follow`` merges ``main`` into the next
pull request with the merged one's last commit as the common base, so that only what the pull request itself changed is
applied. Nothing is rebased, so the pull requests above keep their base and their CI results.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, List, Optional, Sequence, Tuple

from scripts.pr_stack.carried import CarriedChecks
from scripts.pr_stack.checks import PullRequestSnapshot, classify_pr, workflows_without_success
from scripts.pr_stack.next_up import NextClient, ReadyRule, next_pull_requests


class RealConflict(Exception):
    """The next pull request and ``main`` changed the same lines; a person has to decide."""


@dataclass(frozen=True)
class Update:
    """The commit that brings a pull request up to ``main``."""

    commit: str
    #: The files that differ from the pull request's last commit: what main holds beyond the merged pull request.
    brought_in: Tuple[str, ...]
    #: Those among them that the pull request changes itself.
    changed_on_both_sides: Tuple[str, ...]
    skips_ci: bool


class Checkout:
    """The git commands ``follow`` needs. They read and write commits only and never touch the files checked out."""

    def __init__(self, root: Path) -> None:
        """Hold the folder of any clone of the repository."""
        self.root = root

    def git(self, *args: str, allowed: Sequence[int] = (0,)) -> subprocess.CompletedProcess[str]:
        """Run one git command.

        Raises:
            RuntimeError: If it ends with an exit code that is not allowed.
        """
        done = subprocess.run(["git", "-C", str(self.root), *args], capture_output=True, text=True, check=False)
        if done.returncode not in allowed:
            raise RuntimeError(f"git {' '.join(args)} ended with {done.returncode}:\n{done.stderr.strip()}")
        return done

    def read(self, *args: str) -> str:
        """Run one git command and return what it prints."""
        return self.git(*args).stdout.strip()

    def contains(self, commit: str, ancestor: str) -> bool:
        """Return whether a commit's history contains another commit."""
        return self.git("merge-base", "--is-ancestor", ancestor, commit, allowed=(0, 1)).returncode == 0

    def update(self, main: str, merged_head: str, next_head: str, merged_number: int, was_green: bool) -> Update:
        """Merge ``main`` into the next pull request, applying only what that pull request changed.

        The commit skips the CI when the CI had succeeded before and ``main`` brings in no change to a file the pull
        request changes itself. Files only one side changed were tested on that side. Example: ``main`` also got a new
        test file; the pull request changes a component, and its CI result stays valid.

        Args:
            main: The commit of ``main`` the merge created.
            merged_head: The last commit of the merged pull request.
            next_head: The last commit of the next pull request.
            merged_number: The number of the merged pull request, for the commit message.
            was_green: Whether the CI succeeded on the next pull request.

        Raises:
            RealConflict: If both changed the same lines; the message lists the files.
        """
        base = self.read("merge-base", merged_head, next_head)
        # main's content as a commit on that base: git then finds the base by itself, also in versions without --merge-base.
        main_on_base = self.read("commit-tree", f"{main}^{{tree}}", "-p", base, "-m", "main on the common base")
        merged = self.git("merge-tree", "--write-tree", "--name-only", "--no-messages", main_on_base, next_head, allowed=(0, 1))
        tree, *conflicting = merged.stdout.split("\n")
        if merged.returncode:
            raise RealConflict(", ".join(sorted(set(filter(None, conflicting)))))
        brought_in = self._changed_files(next_head, tree)
        both = tuple(sorted(set(brought_in) & set(self._changed_files(base, next_head))))
        skips_ci = was_green and not both
        message = CarriedChecks.message(merged_number) if skips_ci else f"{CarriedChecks.MERGE_OF_MAIN}{merged_number}"
        return Update(self.read("commit-tree", tree, "-p", next_head, "-p", main, "-m", message), brought_in, both, skips_ci)

    def _changed_files(self, old: str, new: str) -> Tuple[str, ...]:
        """Return the files that differ between two commits or trees; a renamed file counts under both names."""
        return tuple(filter(None, self.read("diff", "--name-only", "--no-renames", "-z", old, new).split("\0")))


class FollowClient(NextClient):
    """The access to GitHub, with the commit a merge created and the change of a pull request's base."""

    def merge_commit(self, pr_number: int) -> str:
        """Return the commit of ``main`` that merged a pull request."""
        out = self._run_checked(["gh", "pr", "view", str(pr_number), "--repo", self.repo, "--json", "mergeCommit"])
        return str(json.loads(out)["mergeCommit"]["oid"])

    def target_main(self, pr_number: int) -> None:
        """Let a pull request target ``main``."""
        self._run_checked(["gh", "api", "-X", "PATCH", f"repos/{self.repo}/pulls/{pr_number}", "-f", f"base={ReadyRule.MAIN}"])


class Follower:
    """Goes up a stack and prepares each pull request whose predecessor was merged."""

    def __init__(self, client: FollowClient, checkout: Checkout, dry_run: bool) -> None:
        """Hold the access to GitHub and to git, and whether to report only."""
        self.client = client
        self.checkout = checkout
        self.dry_run = dry_run

    @staticmethod
    def ci_succeeded(pull_request: PullRequestSnapshot) -> bool:
        """Return whether every workflow a merge needs succeeded on the pull request."""
        return classify_pr(pull_request).phase == "GREEN" and not workflows_without_success(pull_request)

    def prepare(self, merged: PullRequestSnapshot, following: PullRequestSnapshot) -> dict[str, Any]:
        """Bring the next pull request up to ``main`` and let it target ``main``.

        Args:
            merged: The pull request that was merged.
            following: The open pull request above it.

        Returns:
            What was done, in plain words; the key ``conflict`` lists files a person has to settle.
        """
        report: dict[str, Any] = {"merged": merged.number, "next": following.number}
        main = self.client.merge_commit(merged.number)
        self.checkout.git("fetch", "--quiet", "origin", ReadyRule.MAIN, following.head_ref, f"refs/pull/{merged.number}/head")
        update: Optional[Update] = None
        if self.checkout.contains(following.head_sha, main):
            report["done"] = "it already holds the merge"
        elif self.checkout.contains(main, merged.head_sha):
            report["done"] = "nothing to update, it was not a squash merge"
        else:
            try:
                update = self.checkout.update(main, merged.head_sha, following.head_sha, merged.number, self.ci_succeeded(following))
            except RealConflict as conflict:
                return {**report, "conflict": str(conflict)}
            report["done"] = f"main merged in, CI {'skipped because it had succeeded' if update.skips_ci else 'runs'}"
            report["files_main_brings_in"] = len(update.brought_in)
            report["changed_on_both_sides"] = list(update.changed_on_both_sides)
        if not self.dry_run:
            if following.base_ref != ReadyRule.MAIN:  # first, so that the push starts the CI of a pull request to main
                self.client.target_main(following.number)
            if update:
                self.checkout.git("push", "--quiet", "origin", f"{update.commit}:refs/heads/{following.head_ref}")
        return report

    def step(self, numbers: Sequence[int]) -> Tuple[List[dict[str, Any]], int]:
        """Prepare the first open pull request of the stack if the one below it was merged.

        Args:
            numbers: The pull requests that are left, lowest first.

        Returns:
            What was done, and how many pull requests at the start of the list are settled.

        Raises:
            RuntimeError: If one was closed without a merge, so that nobody knows what the next one should hold.
        """
        previous: Optional[PullRequestSnapshot] = None
        for position, number in enumerate(numbers):
            current = self.client.fetch_pr(number)
            if current.state == "CLOSED":
                raise RuntimeError(f"#{number} was closed without a merge; take it off the list or restack what follows it.")
            if current.state != "MERGED":
                return ([self.prepare(previous, current)] if previous else []), position
            previous = current
        return [], len(numbers)


def run(args: argparse.Namespace) -> int:
    """Carry out the command: once, or with ``--wait`` until every pull request of the list was merged."""
    client = FollowClient(repo=args.repo)
    follower = Follower(client, Checkout(Path(__file__).resolve().parents[2]), args.dry_run)
    left: List[int] = list(args.prs)
    while True:
        reports, settled = follower.step(left)
        left = left[settled:]
        for report in reports:
            print(json.dumps(report), flush=True)
            if "conflict" in report:
                return 1
        if reports and not args.dry_run:
            print(json.dumps(next_pull_requests(client, dry_run=False)), flush=True)
        if not args.wait or not left:
            return 0
        while client.fetch_pr(left[0]).state == "OPEN":
            time.sleep(args.interval)


def add_command(commands: Any) -> None:
    """Add ``follow`` to the command line of ``python -m scripts.pr_stack``."""
    parser = commands.add_parser("follow", help="After a merge into main, prepare the next pull request of the stack.")
    parser.add_argument("--prs", type=int, nargs="+", required=True, metavar="N", help="The stack, lowest first, from the merged pull request up.")
    parser.add_argument("--wait", action="store_true", help="Keep going: wait for each merge and prepare the next one.")
    parser.add_argument("--interval", type=float, default=30.0, help="Seconds between two looks at GitHub while waiting (default: 30).")
    parser.add_argument("--dry-run", action="store_true", help="Print what would be done; push nothing and change no base.")
    parser.set_defaults(run=run)
