"""The merges the commands of this package make, as commits in any clone of the repository.

They are made without touching the files checked out: a merge of ``main`` after a squash merge, and one of the pull request
below into the one above it.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import List, Mapping, Optional, Sequence, Tuple

from scripts.ci_changes import classify_paths
from scripts.pr_stack.carried import CarriedChecks
from scripts.pr_stack.checks import PullRequestSnapshot


class RealConflict(Exception):
    """Both sides of a merge changed the same lines; a person has to decide."""


@dataclass(frozen=True)
class Update:
    """The commit that brings a pull request up to ``main`` or to the pull request below it."""

    commit: str
    #: The files that differ from the pull request's last commit: what the other side holds beyond it.
    brought_in: Tuple[str, ...]
    #: Those among them that the pull request changes itself.
    changed_on_both_sides: Tuple[str, ...]
    skips_ci: bool

    @property
    def tests_changed_on_both_sides(self) -> Tuple[str, ...]:
        """The test files neither side has run in their merged form."""
        return tuple(file for file in self.changed_on_both_sides if re.fullmatch(r"tests/(.*/)?test_[^/]+\.py", file))


class Checkout:
    """The git commands the merges need. They read and write commits only and never touch the files checked out."""

    #: A fetch of the repository's large files takes minutes; a stalled connection never ends by itself.
    SECONDS_PER_COMMAND = 900.0
    #: For all files together. A few take a minute or two; what takes longer is left to the CI.
    SECONDS_FOR_TESTS = 300.0
    LINES_OF_A_FAILURE = 15
    PASSED = "passed"
    #: ``main`` as fetched last.
    MAIN = f"origin/{PullRequestSnapshot.MAIN}"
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

    def built_on(self, head: str, others: Mapping[int, str]) -> Optional[int]:
        """Return the first of some merged pull requests of which another one holds commits that ``main`` lacks.

        Example: #1 was merged as one new commit. #2 still holds the commits of #1 as they were, and #3 has none of them.

        Args:
            head: The last commit of the pull request in question.
            others: The last commits of the merged ones by number. What this clone lacks of them is fetched.
        """
        unknown = [number for number, commit in others.items() if self.git("cat-file", "-e", f"{commit}^{{commit}}", allowed=(0, 1, 128)).returncode]
        if unknown:
            self.git("fetch", "--quiet", "origin", *(f"refs/pull/{number}/head" for number in unknown))
        own = set(self.read("rev-list", head, f"^{self.MAIN}").split())
        return next((number for number, commit in others.items() if not own.isdisjoint(self.read("rev-list", commit, f"^{self.MAIN}").split())), None)

    def update(self, main: str, merged_head: str, next_head: str, merged_number: int, keeps_ci: bool) -> Update:
        """Merge ``main`` into the next pull request, applying only what that pull request changed.

        The commit skips the CI when there is a result to keep and ``main`` brings in no change to a file the pull
        request changes itself. Files only one side changed were tested on that side. Example: ``main`` also got a new
        test file; the pull request changes a component, and its CI result stays valid.

        Args:
            main: The commit of ``main`` the merge created.
            merged_head: The last commit of the merged pull request.
            next_head: The last commit of the next pull request.
            merged_number: The number of the merged pull request, for the commit message.
            keeps_ci: Whether the CI succeeded on the next pull request or is still running on it.

        Raises:
            RealConflict: If both changed the same lines; the message lists the files.
        """
        # main's content as a commit on top of the merged pull request: git then finds the common base, or several, by itself.
        main_on_merged = self.read("commit-tree", f"{main}^{{tree}}", "-p", merged_head, "-m", "main after the merge")
        tree, brought_in, both = self._merge(main_on_merged, next_head)
        skips_ci = keeps_ci and not self.changes_the_program(both)
        message = CarriedChecks.message(merged_number, skips_ci)
        return Update(self.read("commit-tree", tree, "-p", next_head, "-p", main, "-m", message), brought_in, both, skips_ci)

    @staticmethod
    def changes_the_program(files: Sequence[str]) -> bool:
        """Return whether the CI tests anything when some files change, by its own rule (:mod:`scripts.ci_changes`).

        Example: beads and plans under ``roadmap/`` need no run, ``system_docs/testing.md`` does: a test reads it.
        """
        return bool(files) and any(vars(classify_paths(files)).values())

    def merge_below(self, below_head: str, head: str, below_number: int, keeps_ci: bool) -> Optional[Update]:
        """Merge the pull request below into the one above it, as it will be once the lower one is merged into ``main``.

        Args:
            below_head: The last commit of the pull request below.
            head: The last commit of the pull request above it.
            below_number: The number of the pull request below, for the commit message.
            keeps_ci: Whether the CI succeeded on the upper pull request. As in :meth:`update`, the merge then skips the CI
                unless the lower one changes a file the upper one changes itself.

        Returns:
            The merge, or ``None`` when the upper one already holds the lower one.

        Raises:
            RealConflict: If both changed the same lines; the message lists the files.
        """
        if self.contains(head, below_head):
            return None
        tree, brought_in, both = self._merge(below_head, head)
        skips_ci = keeps_ci and not self.changes_the_program(both)
        message = CarriedChecks.message_of_below(below_number, skips_ci)
        return Update(self.read("commit-tree", tree, "-p", head, "-p", below_head, "-m", message), brought_in, both, skips_ci)

    def changed_by_main_too(self, head: str) -> Tuple[str, ...]:
        """Return the files a pull request to ``main`` and ``main`` itself changed since they parted, if the CI tests any of them.

        Their merged form was never tested. Empty when the pull request holds ``main``.

        Raises:
            RealConflict: If both changed the same lines; the message lists the files.
        """
        if self.contains(head, self.MAIN):
            return ()
        _tree, _brought_in, both = self._merge(self.MAIN, head)
        return both if self.changes_the_program(both) else ()

    def merge_main(self, head: str, keeps_ci: bool) -> Update:
        """Merge ``main`` into a pull request that targets it.

        Args:
            head: The last commit of the pull request.
            keeps_ci: Whether the CI succeeded on it. As in :meth:`update`, the merge then skips the CI unless both changed
                the same file.

        Raises:
            RealConflict: If both changed the same lines; the message lists the files.
        """
        tree, brought_in, both = self._merge(self.MAIN, head)
        skips_ci = keeps_ci and not self.changes_the_program(both)
        message = CarriedChecks.message_of_main(skips_ci)
        return Update(self.read("commit-tree", tree, "-p", head, "-p", self.MAIN, "-m", message), brought_in, both, skips_ci)

    def on_a_commit_with_ci(self, head: str) -> Optional[Update]:
        """Return an empty commit on top of one that tells GitHub to start no CI, or ``None`` if the last one does not say so."""
        message = self.read("log", "-1", "--format=%B", head).lower()
        if not any(stopper in message for stopper in PullRequestSnapshot.CI_STOPPERS):
            return None
        return Update(self.read("commit-tree", f"{head}^{{tree}}", "-p", head, "-m", "Run the CI on this content"), (), (), False)

    def has_file(self, commit: str, file: str) -> bool:
        """Return whether a commit holds a file."""
        return bool(self.read("ls-tree", "--name-only", commit, "--", file))

    def push(self, commit: str, branch: str, expected: str) -> None:
        """Push a commit to a branch, but only if the branch still ends at the expected commit.

        Raises:
            RuntimeError: If the branch is ``main``: a pull request from ``main`` itself has no branch of its own.
        """
        if branch == PullRequestSnapshot.MAIN:
            raise RuntimeError("Nothing is pushed to main.")
        reference = f"refs/heads/{branch}"
        self.git("push", "--quiet", f"--force-with-lease={reference}:{expected}", "origin", f"{commit}:{reference}")

    def _merge(self, other: str, head: str) -> Tuple[str, Tuple[str, ...], Tuple[str, ...]]:
        """Merge a commit into the head of a pull request.

        Returns:
            The merged files as a git tree, the files that differ from the head, and those of them the pull request
            changed itself since the common base.

        Raises:
            RealConflict: If both changed the same lines; the message lists the files.
        """
        merged = self.git("merge-tree", "--write-tree", "--name-only", "--no-messages", other, head, allowed=(0, 1))
        tree, *conflicting = merged.stdout.split("\n")
        if merged.returncode:
            raise RealConflict(", ".join(sorted(set(filter(None, conflicting)))))
        brought_in = self._changed_files(head, tree)
        own = self._changed_files(self.read("merge-base", other, head), head)
        return tree, brought_in, tuple(sorted(set(brought_in) & set(own)))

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
        return self.read("rev-list", upper, f"^{lower}", "^origin/main").split()

    def _changed_files(self, old: str, new: str) -> Tuple[str, ...]:
        """Return the files that differ between two commits or trees; a renamed file counts under both names."""
        return tuple(filter(None, self.read("diff", "--name-only", "--no-renames", "-z", old, new).split("\0")))
