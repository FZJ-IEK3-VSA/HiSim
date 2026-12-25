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
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Collection, Dict, Iterator, List, Optional, Sequence, Tuple, Union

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
    #: Whether the Pants workflows run again although the rest of the CI does not: both sides changed a BUILD file.
    pants_again: bool = False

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
    #: The number of a pull request in the title of its merge into ``main``.
    MERGED_NUMBER = re.compile(r"\(#(\d+)\)$|^Merge pull request #(\d+) ")
    #: The exit code of pytest when no test of the files carries the marker ``base``.
    NO_TESTS = 5
    #: A page a program writes, so a conflict in it needs nobody to decide, and what runs that program.
    GENERATED_PAGE = "roadmap/renovisor/translation_map.html"
    WRITES_THE_PAGE = ("-m", "hisim.renovisor", "map")
    #: It takes about a minute.
    SECONDS_FOR_THE_PAGE = 600.0

    def __init__(self, root: Path) -> None:
        """Hold the folder of any clone of the repository."""
        self.root = root
        #: What came of a merge with a conflict in the generated page, by its git tree: ``follow`` meets the same one at each look.
        self._written_anew: Dict[str, Union[str, RealConflict]] = {}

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

    def merged_heads(self, revisions: str, since: int = 0) -> Dict[int, str]:
        """Return the last commits of pull requests merged into ``main`` by number, the first merged one first.

        The numbers come from the commits of ``main``: GitHub ends the title of a squash merge with ``(#12)`` and starts that of
        a merge commit with ``Merge pull request #12``. A commit without a number belongs to no pull request. What this clone
        lacks of the commits is fetched.

        Args:
            revisions: Which commits of ``main`` to read. Example: ``abc..origin/main`` for those the commit abc lacks.
            since: Leave out what was merged before this time, in seconds since 1970.
        """
        lines = [line.partition(" ") for line in self.read("log", "--first-parent", "--reverse", "--format=%ct %s", revisions).splitlines()]
        found = [self.MERGED_NUMBER.search(subject) for seconds, _, subject in lines if int(seconds) >= since]
        numbers = [int(match[1] or match[2]) for match in found if match]
        if not numbers:
            return {}
        listed = (line.split() for line in self.read("ls-remote", "origin", "refs/pull/*/head").splitlines())
        all_heads = {int(name.split("/")[2]): commit for commit, name in listed}
        heads = {number: all_heads[number] for number in numbers if number in all_heads}
        unknown = [number for number, commit in heads.items() if self.git("cat-file", "-e", f"{commit}^{{commit}}", allowed=(0, 1, 128)).returncode]
        if unknown:
            self.git("fetch", "--quiet", "origin", *(f"refs/pull/{number}/head" for number in unknown))
        return heads

    def merged_since(self, commits: Collection[str]) -> Dict[int, str]:
        """Return the last commits of the pull requests that can hold one of some commits: those merged after the oldest was made."""
        if not commits:
            return {}
        return self.merged_heads(self.MAIN, min(int(seconds) for seconds in self.read("show", "-s", "--format=%ct", *commits).split()))

    def built_on(self, head: str) -> Optional[int]:
        """Return the merged pull request that another one was built on and whose merge it lacks, or ``None``.

        Example: #1 was merged as one new commit. #2 still holds the commits of #1 as they were. Once #2 holds the merge as well,
        they no longer count. So a pull request #3 beside #2 may be merged: both hold the commits of #1, but #2 has none of #3.

        Args:
            head: The last commit of the pull request in question.
        """
        own = set(self.read("rev-list", head, f"^{self.MAIN}").split())
        lacking = self.merged_heads(f"{head}..{self.MAIN}")
        for number, last in lacking.items():
            shared = own.intersection(self.read("rev-list", last, f"^{self.MAIN}").split())
            prepared = [f"^{commit}" for other, commit in self.merged_since(shared).items() if other not in lacking]
            if shared.intersection(self.read("rev-list", last, f"^{self.MAIN}", *prepared).split()):
                return number
        return None

    def update(self, main: str, merged_head: str, next_head: str, merged_number: int, keeps_ci: bool) -> Update:
        """Merge ``main`` into the next pull request, applying only what that pull request changed.

        The commit skips the CI when there is a result to keep and ``main`` brings in no change to a file the pull
        request changes itself. Files only one side changed were tested on that side. Example: ``main`` also got a new
        test file; the pull request changes a component, and its CI result stays valid. When both changed a BUILD file and
        nothing else the CI tests, only the Pants workflows run again, since nothing else reads those files.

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
        skips_ci, pants_again = self._what_stays_tested(both, keeps_ci)
        message = CarriedChecks.message(merged_number, CarriedChecks.ending(skips_ci, pants_again))
        return Update(self.read("commit-tree", tree, "-p", next_head, "-p", main, "-m", message), brought_in, both, skips_ci, pants_again)

    @classmethod
    def _what_stays_tested(cls, both: Sequence[str], keeps_ci: bool) -> Tuple[bool, bool]:
        """Return whether a merge keeps the CI result, and whether the Pants workflows have to run again all the same.

        Args:
            both: The files both sides of the merge changed.
            keeps_ci: Whether there is a CI result to keep.
        """
        others = [file for file in both if file.rsplit("/", 1)[-1] != "BUILD"]
        skips_ci = keeps_ci and not cls.changes_the_program(others)
        return skips_ci, skips_ci and len(others) < len(both)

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
        skips_ci, pants_again = self._what_stays_tested(both, keeps_ci)
        message = CarriedChecks.message_of_below(below_number, CarriedChecks.ending(skips_ci, pants_again))
        return Update(self.read("commit-tree", tree, "-p", head, "-p", below_head, "-m", message), brought_in, both, skips_ci, pants_again)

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
        skips_ci, pants_again = self._what_stays_tested(both, keeps_ci)
        message = CarriedChecks.message_of_main(CarriedChecks.ending(skips_ci, pants_again))
        return Update(self.read("commit-tree", tree, "-p", head, "-p", self.MAIN, "-m", message), brought_in, both, skips_ci, pants_again)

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
            RealConflict: If both changed the same lines; the message lists the files. The generated page alone is no
                conflict: it is written anew.
        """
        merged = self.git("merge-tree", "--write-tree", "--name-only", "--no-messages", other, head, allowed=(0, 1))
        tree, *conflicting = merged.stdout.split("\n")
        if merged.returncode:
            files = sorted(set(filter(None, conflicting)))
            one_side_deleted_it = not all(self.has_file(commit, self.GENERATED_PAGE) for commit in (other, head))
            if files != [self.GENERATED_PAGE] or one_side_deleted_it:
                raise RealConflict(", ".join(files))
            tree = self._with_the_page_written_anew(tree, head)
        brought_in = self._changed_files(head, tree)
        own = self._changed_files(self.read("merge-base", other, head), head)
        return tree, brought_in, tuple(sorted(set(brought_in) & set(own)))

    def _with_the_page_written_anew(self, tree: str, head: str) -> str:
        """Return the merged files with the generated page as the merged program writes it.

        Example: one pull request changes the note on roofs, the one above it the note on windows. Both notes stand in one
        line of the translation map, so git cannot merge it, but the program that writes the map holds both.

        Args:
            tree: The merged files, with git's marks of the conflict in the page.
            head: Any commit, as the parent of the one that is checked out.

        Raises:
            RealConflict: If the merged program cannot write the page.
        """
        if tree not in self._written_anew:
            self._written_anew[tree] = self._page_anew(tree, head)
        outcome = self._written_anew[tree]
        if isinstance(outcome, RealConflict):
            raise RealConflict(str(outcome))
        return outcome

    def _page_anew(self, tree: str, head: str) -> Union[str, RealConflict]:
        """Write the page in a checkout of the merged files and return them as a git tree, or why it could not be written.

        Raises:
            RealConflict: If the program was stopped from outside, which says nothing about the merged files.
        """
        with self._checked_out(self.read("commit-tree", tree, "-p", head, "-m", "Only to write the generated page")) as folder:
            (folder / self.GENERATED_PAGE).unlink()  # it holds the marks of the conflict
            try:
                done = self._run_python(folder, self.WRITES_THE_PAGE, self.SECONDS_FOR_THE_PAGE)
            except subprocess.TimeoutExpired:
                return RealConflict(f"{self.GENERATED_PAGE}, which was not written anew within {self.SECONDS_FOR_THE_PAGE:g} s")
            if done.returncode < 0:  # stopped from outside, for example because memory ran out: the next look tries again
                raise RealConflict(f"{self.GENERATED_PAGE}; the program that writes it was stopped by signal {-done.returncode}")
            if done.returncode or not (folder / self.GENERATED_PAGE).exists():
                reason = (done.stderr.strip() or "the program wrote no page and gave no message").splitlines()[-1]
                return RealConflict(f"{self.GENERATED_PAGE}, which cannot be written anew: {reason}")
            self.read("-C", str(folder), "add", "--", self.GENERATED_PAGE)
            return self.read("-C", str(folder), "write-tree")

    @contextmanager
    def _checked_out(self, commit: str) -> Iterator[Path]:
        """Check a commit out in a folder of its own, which is removed again."""
        with tempfile.TemporaryDirectory(prefix="pr_stack_") as folder:
            tree = Path(folder) / "tree"
            self.git("worktree", "add", "--quiet", "--detach", str(tree), commit)
            try:
                yield tree
            finally:
                self.git("worktree", "remove", "--force", str(tree))

    @staticmethod
    def _run_python(folder: Path, arguments: Sequence[str], seconds: float) -> subprocess.CompletedProcess[str]:
        """Run Python on the files of a checkout.

        Raises:
            subprocess.TimeoutExpired: If it does not end in time.
        """
        # Without the key nothing asks the paid profile service.
        environment = {**os.environ, "PYTHONPATH": str(folder), "RENOVISOR_LPG_KEY": ""}
        return subprocess.run([sys.executable, *arguments], cwd=folder, env=environment, capture_output=True, text=True, check=False, timeout=seconds)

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
        with self._checked_out(commit) as folder:
            present = [file for file in files if (folder / file).exists()]
            if not present:
                return True, self.PASSED
            try:
                done = self._run_python(folder, ("-m", "pytest", "-q", "-p", "no:cacheprovider", "-m", "base", *present), self.SECONDS_FOR_TESTS)
            except subprocess.TimeoutExpired:
                return True, f"not finished after {self.SECONDS_FOR_TESTS:g} s, left to the CI"
        if done.returncode in (0, self.NO_TESTS):
            return True, self.PASSED
        return False, "\n".join((done.stdout + done.stderr).strip().splitlines()[-self.LINES_OF_A_FAILURE:])

    def commits_between(self, lower: str, upper: str) -> List[str]:
        """Return the commits of a pull request that neither the one below it nor ``main`` as fetched last contains."""
        return self.read("rev-list", upper, f"^{lower}", "^origin/main").split()

    def _changed_files(self, old: str, new: str) -> Tuple[str, ...]:
        """Return the files that differ between two commits or trees; a renamed file counts under both names."""
        return tuple(filter(None, self.read("diff", "--name-only", "--no-renames", "-z", old, new).split("\0")))
