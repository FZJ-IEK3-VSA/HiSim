"""The command ``follow``: after a merge into ``main``, prepare the next pull request of the stack for its own.

After a squash merge ``main`` holds the merged changes as one new commit, while the next pull request still holds them as
the original commits. Git sees them twice and reports conflicts that are none. ``follow`` merges ``main`` into the next
pull request with the merged one's last commit as the common base, so that only what the pull request itself changed is
applied. Nothing is rebased, so the pull requests above keep their base and their CI results.

Before the push it runs the test files both sides changed. While it waits for the next merge, it starts the CI of the pull
requests above when runners have nothing to do (:mod:`scripts.pr_stack.ci_start`).
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from scripts.pr_stack.carried import CarriedChecks
from scripts.pr_stack.checks import PullRequestSnapshot, classify_pr, workflows_without_success
from scripts.pr_stack.ci_start import CiClient, CiRule, CiStarter
from scripts.pr_stack.next_up import ReadyRule, next_pull_requests


class RealConflict(Exception):
    """The next pull request and ``main`` changed the same lines; a person has to decide."""


class WrongStack(Exception):
    """The list of pull requests is not a stack that was merged into ``main`` step by step; going on would mix them up."""


@dataclass(frozen=True)
class Update:
    """The commit that brings a pull request up to ``main``."""

    commit: str
    #: The files that differ from the pull request's last commit: what main holds beyond the merged pull request.
    brought_in: Tuple[str, ...]
    #: Those among them that the pull request changes itself.
    changed_on_both_sides: Tuple[str, ...]
    skips_ci: bool

    @property
    def tests_changed_on_both_sides(self) -> Tuple[str, ...]:
        """The test files neither side has run in their merged form."""
        return tuple(file for file in self.changed_on_both_sides if re.fullmatch(r"tests/(.*/)?test_[^/]+\.py", file))


class Checkout:
    """The git commands ``follow`` needs. They read and write commits only and never touch the files checked out."""

    #: A fetch of the repository's large files takes minutes; a stalled connection never ends by itself.
    SECONDS_PER_COMMAND = 900.0
    #: For all files together. A few take a minute or two; what takes longer is left to the CI.
    SECONDS_FOR_TESTS = 300.0
    LINES_OF_A_FAILURE = 15
    PASSED = "passed"
    #: The exit code of pytest when no test of the files carries the marker ``base``.
    NO_TESTS = 5

    def __init__(self, root: Path) -> None:
        """Hold the folder of any clone of the repository."""
        self.root = root

    def git(self, *args: str, allowed: Sequence[int] = (0,)) -> subprocess.CompletedProcess[str]:
        """Run one git command.

        Raises:
            RuntimeError: If it ends with an exit code that is not allowed, or not in time.
        """
        command = ["git", "-C", str(self.root), *args]
        try:
            done = subprocess.run(command, capture_output=True, text=True, check=False, timeout=self.SECONDS_PER_COMMAND)
        except subprocess.TimeoutExpired as stalled:
            raise RuntimeError(f"git {' '.join(args)} did not end within {self.SECONDS_PER_COMMAND:g} s") from stalled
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
        # main's content as a commit on top of the merged pull request: git then finds the common base, or several, by itself.
        main_on_merged = self.read("commit-tree", f"{main}^{{tree}}", "-p", merged_head, "-m", "main after the merge")
        merged = self.git("merge-tree", "--write-tree", "--name-only", "--no-messages", main_on_merged, next_head, allowed=(0, 1))
        tree, *conflicting = merged.stdout.split("\n")
        if merged.returncode:
            raise RealConflict(", ".join(sorted(set(filter(None, conflicting)))))
        brought_in = self._changed_files(next_head, tree)
        both = tuple(sorted(set(brought_in) & set(self._changed_files(base, next_head))))
        skips_ci = was_green and not both
        message = CarriedChecks.message(merged_number) if skips_ci else f"{CarriedChecks.MERGE_OF_MAIN}{merged_number}"
        return Update(self.read("commit-tree", tree, "-p", next_head, "-p", main, "-m", message), brought_in, both, skips_ci)

    def test(self, commit: str, files: Sequence[str]) -> Tuple[bool, str]:
        """Run the ``base`` tests of some files as they are in a commit, in a checkout of its own that is removed again.

        Example: ``main`` got a test that reads a file, and the pull request deletes that file and changes the same test
        module. Git merges both without a conflict, and only the test shows the fault.

        Args:
            commit: The commit to test.
            files: Test files; one the commit deleted is passed over.

        Returns:
            Whether nothing speaks against a push, and what happened: ``passed``, that it took too long, or the end of
            the output of the failed tests.
        """
        with tempfile.TemporaryDirectory(prefix="pr_stack_") as folder:
            tree = Path(folder) / "tree"
            self.git("worktree", "add", "--quiet", "--detach", str(tree), commit)
            try:
                present = [file for file in files if (tree / file).exists()]
                if not present:
                    return True, self.PASSED
                # Without the key no test asks the paid profile service.
                environment = {**os.environ, "PYTHONPATH": str(tree), "RENOVISOR_LPG_KEY": ""}
                command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-m", "base", *present]
                done = subprocess.run(
                    command, cwd=tree, env=environment, capture_output=True, text=True, check=False, timeout=self.SECONDS_FOR_TESTS
                )
            except subprocess.TimeoutExpired:
                return True, f"not finished after {self.SECONDS_FOR_TESTS:g} s, left to the CI"
            finally:
                self.git("worktree", "remove", "--force", str(tree))
        if done.returncode in (0, self.NO_TESTS):
            return True, self.PASSED
        return False, "\n".join((done.stdout + done.stderr).strip().splitlines()[-self.LINES_OF_A_FAILURE:])

    def commits_between(self, lower: str, upper: str) -> List[str]:
        """Return the commits of a pull request that neither the one below it nor ``main`` as fetched last contains."""
        return self.read("rev-list", upper, f"^{lower}", f"^origin/{ReadyRule.MAIN}").split()

    def _changed_files(self, old: str, new: str) -> Tuple[str, ...]:
        """Return the files that differ between two commits or trees; a renamed file counts under both names."""
        return tuple(filter(None, self.read("diff", "--name-only", "--no-renames", "-z", old, new).split("\0")))


class FollowClient(CiClient):
    """The access to GitHub, with the commit a merge created, the change of a pull request's base and the wait for a push."""

    #: GitHub shows a pushed commit on the pull request after a few seconds.
    ATTEMPTS_TO_SEE_A_PUSH = 20
    SECONDS_BETWEEN_LOOKS = 3.0

    def merge_commit(self, pr_number: int) -> str:
        """Return the commit of ``main`` that merged a pull request."""
        out = self._run_checked(["gh", "pr", "view", str(pr_number), "--repo", self.repo, "--json", "mergeCommit"])
        return str(json.loads(out)["mergeCommit"]["oid"])

    def merged_heads(self) -> Dict[str, int]:
        """Return the last commits of the pull requests merged into ``main`` lately, each with its number."""
        out = self._run_checked(
            ["gh", "pr", "list", "--repo", self.repo, "--state", "merged", "--base", ReadyRule.MAIN, "--limit", "100", "--json", "number,headRefOid"]
        )
        return {str(item["headRefOid"]): int(item["number"]) for item in json.loads(out)}

    def target_main(self, pr_number: int) -> None:
        """Let a pull request target ``main``."""
        self._run_checked(["gh", "api", "-X", "PATCH", f"repos/{self.repo}/pulls/{pr_number}", "-f", f"base={ReadyRule.MAIN}"])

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


class Follower:
    """Goes up a stack and prepares each pull request whose predecessor was merged."""

    #: So often in a row a step may fail while GitHub answers.
    MAXIMAL_FAILURES = 10
    #: While GitHub does not answer, the pause between two looks doubles up to this.
    MAXIMAL_SECONDS_BETWEEN_LOOKS = 600.0
    #: Answers that waiting does not change: the login is refused, or there is no such pull request.
    LASTING_FAILURES = ("HTTP 401", "Could not resolve to a PullRequest")
    #: While waiting for a merge, the labels are looked at so often: a CI that ends makes a pull request ready.
    SECONDS_BETWEEN_LABELS = 300.0
    #: So often it looks whether the CI has room for another pull request; idle runners should not wait long.
    SECONDS_BETWEEN_CI_STARTS = 90.0

    def __init__(self, client: FollowClient, checkout: Checkout, dry_run: bool, runs_tests: bool = True, maximal_branches: int = CiRule.MAXIMAL_BRANCHES) -> None:
        """Hold the access to GitHub and to git, whether to report only, whether to test a merge, and the limit of the CI."""
        self.client = client
        self.checkout = checkout
        self.dry_run = dry_run
        self.runs_tests = runs_tests
        self.ci_starter = CiStarter(client, maximal_branches, dry_run)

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
            What was done, in plain words; the key ``conflict`` lists files a person has to settle, the key
            ``failed_tests`` holds the output of tests that fail after the merge. In both cases nothing is pushed.

        Raises:
            WrongStack: If the first was not merged into ``main``, or the second was not built on it.
        """
        if following.head_ref == ReadyRule.MAIN:
            raise WrongStack(f"#{following.number} is a pull request from {ReadyRule.MAIN} itself; nothing is pushed there.")
        if merged.base_ref != ReadyRule.MAIN:
            raise WrongStack(f"#{merged.number} was merged into {merged.base_ref}, not into {ReadyRule.MAIN}.")
        if following.base_ref not in (ReadyRule.MAIN, merged.head_ref):  # GitHub itself lets it target main when it deletes the branch
            raise WrongStack(f"#{following.number} targets {following.base_ref}, not the branch of #{merged.number}; is one missing in the list?")
        report: dict[str, Any] = {"merged": merged.number, "next": following.number, "branch": following.head_ref}
        main = self.client.merge_commit(merged.number)
        self.checkout.git("fetch", "--quiet", "origin", ReadyRule.MAIN, following.head_ref, f"refs/pull/{merged.number}/head")
        merged_heads = self.client.merged_heads()
        for commit in self.checkout.commits_between(merged.head_sha, following.head_sha):
            if commit in merged_heads:  # GitHub let the next one target main when it deleted that pull request's branch
                raise WrongStack(f"#{following.number} was built on #{merged_heads[commit]}, which is merged and missing in the list.")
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
            if self.runs_tests and update.tests_changed_on_both_sides:
                may_be_pushed, outcome = self.checkout.test(update.commit, update.tests_changed_on_both_sides)
                if not may_be_pushed:
                    return {**report, "done": "nothing was pushed", "commit": update.commit, "failed_tests": outcome}
                report["tests_changed_on_both_sides"] = outcome
        if not self.dry_run:
            if update and not update.skips_ci and ReadyRule.LABEL in following.labels:  # before the push: its CI has yet to succeed
                self.client.remove_label(following.number, ReadyRule.LABEL)
            if following.base_ref != ReadyRule.MAIN:  # first, so that the push starts the CI of a pull request to main
                self.client.target_main(following.number)
            if update:
                branch = f"refs/heads/{following.head_ref}"  # the lease: only if it still ends where it was read
                self.checkout.git("push", "--quiet", f"--force-with-lease={branch}:{following.head_sha}", "origin", f"{update.commit}:{branch}")
                report["pushed"] = update.commit
        return report

    def step(self, numbers: Sequence[int]) -> Tuple[List[dict[str, Any]], int]:
        """Prepare the first open pull request of the stack if the one below it was merged.

        Args:
            numbers: The pull requests that are left, lowest first.

        Returns:
            What was done, and how many pull requests at the start of the list are settled.

        Raises:
            WrongStack: If one was closed without a merge, so that nobody knows what the next one should hold.
        """
        previous: Optional[PullRequestSnapshot] = None
        for position, number in enumerate(numbers):
            current = self.client.fetch_pr(number)
            if current.state == "CLOSED":
                raise WrongStack(f"#{number} was closed without a merge; take it off the list or restack what follows it.")
            if current.state != "MERGED":
                return ([self.prepare(previous, current)] if previous else []), position
            previous = current
        return [], len(numbers)

    def once(self, numbers: Sequence[int]) -> Tuple[int, int]:
        """Carry out one step, print what was done and keep the label ``ready to merge`` true.

        Returns:
            The exit code, 1 for a conflict or a failed test, and how many pull requests at the start of the list are settled.
        """
        reports, settled = self.step(numbers)
        for report in reports:
            print(json.dumps(report), flush=True)
            if "conflict" in report or "failed_tests" in report:
                return 1, settled
            if self.dry_run:
                continue
            if "pushed" in report and not self.client.shows(report["next"], report["pushed"]):
                print(json.dumps({"next": report["next"], "label": "left as it is, GitHub does not show the pushed commit yet"}), flush=True)
                continue
            print(json.dumps(next_pull_requests(self.client, dry_run=False)), flush=True)
        return 0, settled

    def start_next_ci(self) -> None:
        """Start the CI of the next pull request if there is room, and print it when one was started."""
        result = self.ci_starter.start_next()
        if result["started"] is not None:
            print(json.dumps({"ci": result}), flush=True)

    def until_all_are_merged(self, numbers: Sequence[int], seconds_between_looks: float) -> int:
        """Carry out one step after each merge until every pull request of the list was merged.

        Between two merges the label ``ready to merge`` is kept true, and the CI of the pull requests above starts when
        there is room. An outage of the network or of GitHub is waited for, however long it takes. A step that fails although GitHub answers is repeated; when it fails ``MAXIMAL_FAILURES``
        times in a row, the command ends.

        Returns:
            The exit code: 0 when all were merged, 1 at a conflict or a failed test.

        Raises:
            RuntimeError: If a step keeps failing, or GitHub gives an answer that waiting does not change.
        """
        left = list(numbers)
        failures = 0
        pause = seconds_between_looks
        labels_are_due = ci_start_is_due = time.monotonic()
        while left:
            try:
                state = self.client.fetch_pr(left[0]).state
            except RuntimeError as failure:
                if any(lasting in str(failure) for lasting in self.LASTING_FAILURES):
                    raise
                print(json.dumps({"no_answer": str(failure), "next_look_in_seconds": pause}), flush=True)
                time.sleep(pause)
                pause = min(2 * pause, self.MAXIMAL_SECONDS_BETWEEN_LOOKS)
                continue
            pause = seconds_between_looks
            try:
                if state != "OPEN":
                    exit_code, settled = self.once(left)
                    left = left[settled:]
                    if exit_code:
                        return exit_code
                else:
                    if time.monotonic() >= labels_are_due:
                        self.renew_labels()
                        labels_are_due = time.monotonic() + self.SECONDS_BETWEEN_LABELS
                    if time.monotonic() >= ci_start_is_due:
                        self.start_next_ci()
                        ci_start_is_due = time.monotonic() + self.SECONDS_BETWEEN_CI_STARTS
                failures = 0
            except RuntimeError as failure:
                failures += 1
                if failures == self.MAXIMAL_FAILURES:
                    raise
                print(json.dumps({"trying_again_after": str(failure)}), flush=True)
            if left:
                time.sleep(seconds_between_looks)
        return 0

    def renew_labels(self) -> None:
        """Keep the label ``ready to merge`` true and print what can be merged, but only when a label changed."""
        result = next_pull_requests(self.client, self.dry_run)
        if result["label_changes"]:
            print(json.dumps(result), flush=True)


def run(args: argparse.Namespace) -> int:
    """Carry out the command: once, or with ``--wait`` until every pull request of the list was merged."""
    if not args.skip_tests and importlib.util.find_spec("pytest") is None:
        raise SystemExit("This Python has no pytest, so no merge can be tested: start it with HiSim's environment, or give --skip-tests.")
    follower = Follower(FollowClient(repo=args.repo), Checkout(Path(__file__).resolve().parents[2]), args.dry_run, not args.skip_tests, args.max_branches)
    if args.wait:
        return follower.until_all_are_merged(args.prs, args.interval)
    return follower.once(args.prs)[0]


def add_command(commands: Any) -> None:
    """Add ``follow`` to the command line of ``python -m scripts.pr_stack``."""
    parser = commands.add_parser("follow", help="After a merge into main, prepare the next pull request of the stack.")
    parser.add_argument("--prs", type=int, nargs="+", required=True, metavar="N", help="The stack, lowest first, from the merged pull request up.")
    parser.add_argument("--wait", action="store_true", help="Keep going: wait for each merge and prepare the next one.")
    parser.add_argument("--interval", type=float, default=30.0, help="Seconds between two looks at GitHub while waiting (default: 30).")
    parser.add_argument("--max-branches", type=int, default=CiRule.MAXIMAL_BRANCHES, metavar="N",
                        help=f"Start no further CI while so many branches are in it (default: {CiRule.MAXIMAL_BRANCHES}).")
    parser.add_argument("--skip-tests", action="store_true", help="Push without running the test files both sides changed.")
    parser.add_argument("--dry-run", action="store_true", help="Print what would be done; push nothing and change no base.")
    parser.set_defaults(run=run)
