"""Check the branch checked out before it is pushed: ``python -m scripts.check_branch --pr 1640``.

It runs the static checks of the CI on what the branch changes, and the rules no CI job knows: the form of the commit
messages and of the pull request's text, the order of the beads, no entry in the release history. It also generates again
the translation map, a generated file of the repository, because a change that leaves it behind fails a CI job only after
minutes, and once per pull request above it.

Of the tests it runs only the few that judge the whole repository (:attr:`Checks.REPOSITORY_TESTS`) and one per assembly
(:attr:`Checks.ASSEMBLY_TESTS`); the others are the CI's.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, ClassVar, Dict, List, Optional, Sequence, Tuple

from scripts.ci_changes import GateSelection, classify_paths


class Checkout:
    """The git commands the checks need, in one working folder."""

    #: A fetch of the repository's large files takes minutes; a stalled connection never ends by itself.
    SECONDS_PER_COMMAND = 900.0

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


@dataclass(frozen=True)
class Branch:
    """What the checked-out branch adds to the one it is stacked on."""

    root: Path
    #: The changed files that still exist, and all changed files including the deleted ones.
    files: Tuple[str, ...]
    changed_files: Tuple[str, ...]
    commit_messages: Tuple[str, ...]

    @classmethod
    def of_checkout(cls, checkout: Checkout, base: str) -> Branch:
        """Read the branch checked out.

        Args:
            checkout: The working folder.
            base: The branch or commit it is stacked on, for example ``origin/main``.
        """
        def names(*options: str) -> Tuple[str, ...]:
            return tuple(filter(None, checkout.read("diff", "--name-only", "-z", *options, f"{base}...HEAD").split("\0")))

        messages = checkout.read("log", "--format=%B%x00", f"{base}..HEAD").split("\0")
        return cls(checkout.root, names("--diff-filter=d"), names("--no-renames"), tuple(filter(None, (text.strip() for text in messages))))

    def python_files(self, *folders: str) -> List[str]:
        """Return the changed Python files, of all folders or of the given ones."""
        return [name for name in self.files if name.endswith(".py") and (not folders or name.startswith(folders))]


class TextRules:
    """The rules for texts and lists that no CI job checks. Each returns its faults, one sentence each."""

    BEADS = ".beads/issues.jsonl"
    HISTORY = "HISTORY.rst"
    #: The sections of a pull request's text (``system_docs/coding_style.md``, section 10) and how their headings may read.
    SECTIONS: ClassVar = {"Problem": "Problem", "What was done": "(?:What was )?[Dd]one", "Result": "Result"}
    SESSION_LINK = re.compile(r"Claude-Session:|claude\.ai/(?:code/)?session", re.IGNORECASE)

    @classmethod
    def commit_messages(cls, messages: Sequence[str]) -> List[str]:
        """Return the commits whose message links to an agent session."""
        return [f"the commit '{text.splitlines()[0]}' links to an agent session" for text in messages if cls.SESSION_LINK.search(text)]

    @classmethod
    def pull_request_text(cls, text: str) -> List[str]:
        """Return what the description of a pull request lacks or must not hold.

        Example: a text without the heading ``## Result`` gives ``["the section 'Result' is missing"]``.
        """
        faults = [
            f"the section '{name}' is missing" for name, heading in cls.SECTIONS.items()
            if not re.search(rf"^(?:#+ *|\*\*){heading}\b", text, re.MULTILINE)
        ]
        if cls.SESSION_LINK.search(text):
            faults.append("it links to an agent session")
        return faults

    @classmethod
    def beads(cls, lines: Sequence[str]) -> List[str]:
        """Return the beads that are not in the string order of their ids, or that appear twice, or the first broken line."""
        ids = []
        for number, line in enumerate(lines, start=1):
            if not line.strip():
                continue
            try:
                ids.append(str(json.loads(line)["id"]))
            except (ValueError, KeyError, TypeError):
                return [f"line {number} is no bead: {line[:60]}"]
        return [f"the bead {after} stands after {before}" for before, after in zip(ids, ids[1:], strict=False) if after <= before]

    @classmethod
    def release_history(cls, files: Sequence[str]) -> List[str]:
        """Return a fault if the branch changes the release history, which is assembled at the release."""
        return [f"{cls.HISTORY} is changed; it is assembled at the release"] if cls.HISTORY in files else []


class Tools:
    """The linters in the versions of the CI, installed once into a folder of their own.

    The Python environment HiSim runs in often holds other versions, whose findings differ from the CI's.
    """

    FOLDER = Path.home() / ".cache" / "hisim-pr-stack"
    PINS = "requirements-ci-linters.txt"

    def __init__(self, folder: Path, root: Path) -> None:
        """Hold the folder to install into and the repository whose pins count."""
        self.folder = folder
        self.pins = root / self.PINS
        self._one_installation_at_a_time = threading.Lock()

    def linters(self) -> Path:
        """Return the folder with pylint, ruff and prospector; other pins get another folder."""
        digest = hashlib.sha256(self.pins.read_bytes()).hexdigest()[:12]
        return self._installed(f"linters-{digest}", "--constraint", str(self.pins), "pylint", "ruff", "prospector")

    def semgrep(self) -> Path:
        """Return the folder with semgrep, which the CI installs unpinned."""
        return self._installed("semgrep", "semgrep")

    def _installed(self, name: str, *packages: str) -> Path:
        """Install packages into a folder unless it is there.

        The folder gets its name only when the installation is complete, so an interrupted one is not taken for it.

        Raises:
            RuntimeError: If pip fails.
        """
        target = self.folder / name
        with self._one_installation_at_a_time:
            if target.exists():
                return target
            self.folder.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=self.folder) as unfinished:
                packages_folder = Path(unfinished) / name
                command = [sys.executable, "-m", "pip", "install", "--quiet", "--target", str(packages_folder), *packages]
                done = subprocess.run(command, capture_output=True, text=True, check=False)
                if done.returncode:
                    raise RuntimeError(f"pip could not install {name}:\n{done.stderr.strip()}")
                try:
                    packages_folder.rename(target)
                except OSError:
                    if not target.exists():  # it does when another run has installed the same in the meantime
                        raise
        return target


class Checks:
    """The checks of one branch: which of them its files call for, and how each runs."""

    TRANSLATION_MAP = "roadmap/renovisor/translation_map.html"
    #: Files that change what the linters find in any Python file.
    RUFF_RULES = ("pyproject.toml", Tools.PINS)
    PROSPECTOR_RULES = (".prospector.yml", Tools.PINS)
    #: What the CI runs prospector on, one at a time: given several paths, prospector takes only files.
    PROSPECTED = ("hisim/", "tests/", "examples/", "docs/", "setup.py")
    #: The planted mistakes, and the script that runs the linters on them.
    LINT_RULE_CHECK = ("scripts/check_lint_rules.py", "scripts/lint_rule_examples.yaml")
    PYLINT_RULES = ("pylintrc-critical-only", Tools.PINS)
    SEMGREP_RULES = ".semgrep/"
    #: The tests that read the source of all of HiSim and compare it with a rule or a list. New code can break one that no
    #: file it touches points to. Example: a class that keeps a table in memory has to be listed in ``hisim/calculation_state.py``.
    REPOSITORY_TESTS = (
        "tests/rules/test_direct_tests.py",
        "tests/test_calculation_state.py",
        "tests/test_component_kinds.py",
        "tests/test_economics_import_lint.py",
        "tests/test_energy_port_coverage.py",
        "tests/test_module_graph.py",
        "tests/test_no_per_step_finite_checks.py",
        "tests/test_renovisor_import_lint.py",
        "tests/test_subcomponent_import_lint.py",
        "tests/test_time_resolution_tolerances.py",
    )
    #: The tests that compare what the devices of an assembly report with what its file states, on the defaults of each
    #: assembly, about a minute in all. Example: a new temperature output of the heat pump needs its permitted range in
    #: the two heat pump assemblies.
    ASSEMBLY_TESTS = ("tests/assemblies", "-k", "test_member_contract and s000")
    LINES_SHOWN = 40
    AT_ONCE = 4

    def __init__(self, branch: Branch, tools: Tools) -> None:
        """Hold the branch and the linters."""
        self.branch = branch
        self.tools = tools

    def selected(self) -> Dict[str, Callable[[], List[str]]]:
        """Return the checks the changed files call for, by name; each returns its faults."""
        branch = self.branch
        checks: Dict[str, Callable[[], List[str]]] = {
            "commit messages": lambda: TextRules.commit_messages(branch.commit_messages),
            "release history": lambda: TextRules.release_history(branch.changed_files),
        }
        if TextRules.BEADS in branch.files:
            checks["beads"] = lambda: TextRules.beads((branch.root / TextRules.BEADS).read_text(encoding="utf-8").splitlines())
        changed = set(branch.changed_files)
        gates = classify_paths(changed) if changed else None
        if gates and gates.run_quality:
            for name in ("check_file_size", "check_config_attrs", "check_criteria"):
                checks[name] = self._python(f"scripts/{name}.py")
            checks["component_records"] = self._python("-m", "hisim.cli", "component-record", "check")
            checks["mypy hisim"] = self._python("-m", "mypy", "-p", "hisim", "--config-file", "mypy.ini")
            checks["mypy examples"] = self._python("-m", "mypy", "--config-file", "mypy_moderate.ini", "examples/")
            # Whether an imported package has types depends on its installed version, not on the branch.
            checks["mypy tests"] = self._python("-m", "mypy", "--config-file", "mypy_moderate.ini", "--disable-error-code", "import-untyped", "tests/")
        if any(name.endswith(".py") and name.startswith(("hisim/", "tests/")) for name in changed):
            checks["tests of the whole repository"] = self._repository_tests
        if GateSelection.COMPONENT_RECORD_TEMPLATE in changed:
            checks["component record tests"] = self._python("-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/test_component_record.py")
        if any(name.endswith(".py") for name in changed) or changed & set(self.PYLINT_RULES):
            checks["pylint"] = self._pylint
        if changed & set(self.RUFF_RULES):
            checks["ruff"] = self._ruff(".")
        elif branch.python_files():
            checks["ruff"] = self._ruff(*branch.python_files())
        if changed & set(self.PROSPECTOR_RULES):
            for path in self.PROSPECTED:
                checks[f"prospector {path}"] = self._linter("prospector", path)
        elif branch.python_files(*self.PROSPECTED):
            checks["prospector"] = self._linter("prospector", *branch.python_files(*self.PROSPECTED))
        if changed & {*self.RUFF_RULES, *self.PYLINT_RULES, *self.PROSPECTOR_RULES, *self.LINT_RULE_CHECK}:
            checks["lint rules"] = lambda: self.command([sys.executable, self.LINT_RULE_CHECK[0]], self.tools.linters())
        if branch.python_files("hisim/") or any(name.startswith(self.SEMGREP_RULES) for name in changed):
            checks["semgrep"] = self._semgrep
        if gates and gates.run_goldens:
            if (branch.root / self.ASSEMBLY_TESTS[0]).exists():
                checks["assemblies"] = self._python("-m", "pytest", "-q", "-p", "no:cacheprovider", *self.ASSEMBLY_TESTS)
        shown_on_the_map = [name for name in branch.changed_files if not name.startswith("tests/")]
        if shown_on_the_map and classify_paths(shown_on_the_map).run_renovisor:
            checks["translation map"] = self._translation_map
        return checks

    def run(self) -> Dict[str, List[str]]:
        """Run the selected checks, a few at a time, and return the faults of each."""
        checks = self.selected()
        with ThreadPoolExecutor(self.AT_ONCE) as pool:
            return dict(zip(checks, pool.map(lambda check: check(), checks.values()), strict=True))

    def command(self, arguments: Sequence[str], packages: Optional[Path] = None) -> List[str]:
        """Run a program in the repository; return nothing if it succeeds, else the last lines it prints.

        Args:
            arguments: The program and its arguments.
            packages: A folder whose Python packages and programs come before the installed ones.
        """
        folders = [str(folder) for folder in (packages, self.branch.root, self.branch.root / "scripts") if folder]
        environment = {**os.environ, "PYTHONPATH": os.pathsep.join([*folders, os.environ.get("PYTHONPATH", "")]).rstrip(os.pathsep)}
        if packages:  # semgrep starts a second program from there
            environment["PATH"] = os.pathsep.join([str(packages / "bin"), os.environ.get("PATH", "")])
        done = subprocess.run(arguments, cwd=self.branch.root, env=environment, capture_output=True, text=True, check=False)
        if done.returncode == 0:
            return []
        lines = [line for line in (done.stdout + done.stderr).splitlines() if line.strip()]
        return lines[-self.LINES_SHOWN:] or [f"it ended with {done.returncode} and printed nothing"]

    def _python(self, *arguments: str) -> Callable[[], List[str]]:
        """Return a check that runs Python with these arguments."""
        return lambda: self.command([sys.executable, *arguments])

    def _repository_tests(self) -> List[str]:
        """Run the tests that judge the whole repository; one an older branch does not have yet is left out."""
        present = [name for name in self.REPOSITORY_TESTS if (self.branch.root / name).exists()]
        return self.command([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *present]) if present else []

    def _pylint(self) -> List[str]:
        """Run pylint on every Python file of the repository: a name removed in one breaks those that import it."""
        files = Checkout(self.branch.root).read("ls-files", "*.py").splitlines()
        return self._linter("pylint", "--jobs", "0", "--rcfile", "pylintrc-critical-only", *files)()

    def _ruff(self, *paths: str) -> Callable[[], List[str]]:
        """Run ruff on the given paths in the version of the CI."""
        def _run() -> List[str]:
            packages = self.tools.linters()
            return self.command([str(packages / "bin" / "ruff"), "check", *paths], packages)
        return _run

    def _linter(self, name: str, *arguments: str) -> Callable[[], List[str]]:
        """Return a check that runs a linter in the version of the CI."""
        return lambda: self.command([sys.executable, "-m", name, *arguments], self.tools.linters())

    def _semgrep(self) -> List[str]:
        """Run the repository's semgrep rules on ``hisim/``."""
        packages = self.tools.semgrep()
        return self.command([str(packages / "bin" / "semgrep"), "--config", self.SEMGREP_RULES, "--error", "--metrics=off", "hisim/"], packages)

    def _translation_map(self) -> List[str]:
        """Render the translation map; if the committed page differs, the new one stays in the working folder."""
        faults = self.command([sys.executable, "-m", "hisim.renovisor", "map"])
        if faults:
            return faults
        same = Checkout(self.branch.root).git("diff", "--quiet", "HEAD", "--", self.TRANSLATION_MAP, allowed=(0, 1)).returncode == 0
        return [] if same else [f"{self.TRANSLATION_MAP} was out of date; the new page is in the working folder, commit it"]


@dataclass(frozen=True)
class PullRequestText:
    """What the check needs of a pull request on GitHub."""

    branch: str
    base: str
    text: str

    #: The repository the pull requests are in.
    REPOSITORY: ClassVar[str] = "FZJ-IEK3-VSA/HiSim"
    SECONDS_FOR_GITHUB: ClassVar[float] = 300.0

    @classmethod
    def of_number(cls, number: int, repository: str) -> PullRequestText:
        """Ask GitHub for the branch of a pull request, the branch it targets and its description.

        Raises:
            RuntimeError: If GitHub refuses or does not answer in time.
        """
        command = ["gh", "pr", "view", str(number), "--repo", repository, "--json", "headRefName,baseRefName,body"]
        try:
            done = subprocess.run(command, capture_output=True, text=True, check=False, timeout=cls.SECONDS_FOR_GITHUB)
        except subprocess.TimeoutExpired as stalled:
            raise RuntimeError(f"GitHub gave no answer about #{number} within {cls.SECONDS_FOR_GITHUB:g} s") from stalled
        if done.returncode != 0:
            raise RuntimeError(f"GitHub gave no answer about #{number}:\n{done.stderr.strip()}")
        found = json.loads(done.stdout)
        return cls(str(found["headRefName"]), str(found["baseRefName"]), str(found["body"]))


class WorkingFolder:
    """Whether the files the checks read are those a push would bring."""

    #: Where a file git does not know is a fault: the CI does not get it, while the linters here still read it.
    CODE = ("hisim/", "tests/", "scripts/", "examples/", "energy_systems/", "simulation_parameters/", "docs/")

    @classmethod
    def faults(cls, checkout: Checkout, branch: Optional[str]) -> List[str]:
        """Return the changed files that are not committed, the new code files not added, and a wrong branch.

        A worktree without a branch is fine when it stands on top of the pull request's last commit, as a correction does
        that Seneschal carries up the stack.

        Args:
            checkout: The working folder.
            branch: The branch of the pull request, if there is one.
        """
        faults = []
        for line in checkout.git("status", "--porcelain", "--untracked-files=all").stdout.splitlines():
            kind, name = line[:2], line[3:]
            if kind != "??":
                faults.append(f"not committed: {name}")
            elif name.startswith(cls.CODE):
                faults.append(f"not added to git: {name}")
        checked_out = checkout.read("branch", "--show-current")
        if branch is None or checked_out == branch:
            return faults
        if checked_out:
            return [*faults, f"'{checked_out}' is checked out, not '{branch}', the branch of the pull request"]
        checkout.git("fetch", "--quiet", "origin", branch)
        if not checkout.contains("HEAD", checkout.read("rev-parse", "FETCH_HEAD")):
            faults.append(f"what is checked out does not contain the last commit of '{branch}', the branch of the pull request")
        return faults


def check_branch(checkout: Checkout, base: str, tools: Tools, pull_request: Optional[PullRequestText] = None) -> Dict[str, List[str]]:
    """Check the branch checked out.

    Whether it contains the last commit of its base is asked only before it has a pull request; afterwards Seneschal
    merges the base in.

    Args:
        checkout: The working folder. Changes that are not committed are a fault: the checks would judge another state than the push.
        base: The remote branch it is stacked on, for example ``main``.
        tools: The linters.
        pull_request: Its pull request, if there is one.

    Returns:
        The faults of each check that ran, by its name; an empty list means it passed.
    """
    checkout.git("fetch", "--quiet", "origin", base)
    base_commit = checkout.read("rev-parse", "FETCH_HEAD")
    other_state = WorkingFolder.faults(checkout, pull_request.branch if pull_request else None)
    if other_state:
        return {"working folder": other_state}
    if pull_request is not None:
        faults = {"pull request text": TextRules.pull_request_text(pull_request.text)}
    else:
        faults = {"base": [] if checkout.contains("HEAD", base_commit) else [f"the branch does not contain the last commit of {base}"]}
    return {**faults, **Checks(Branch.of_checkout(checkout, base_commit), tools).run()}


def build_parser() -> argparse.ArgumentParser:
    """Build the command line."""
    parser = argparse.ArgumentParser(
        prog="python -m scripts.check_branch", description="Check the branch checked out before it is pushed: linters, texts, beads, translation map."
    )
    stacked_on = parser.add_mutually_exclusive_group(required=True)
    stacked_on.add_argument("--pr", type=int, help="Its pull request; gives the base, and its text is checked too.")
    stacked_on.add_argument("--base", help="The remote branch it is stacked on, while it has no pull request.")
    parser.add_argument("--repo", default=PullRequestText.REPOSITORY, help=f"GitHub owner/repo (default: {PullRequestText.REPOSITORY}).")
    parser.add_argument("--tools", type=Path, default=Tools.FOLDER, help=f"Where the CI's linters are installed on first use (default: {Tools.FOLDER}).")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Check the branch, print the faults as JSON and return ``1`` if there is one."""
    args = build_parser().parse_args(argv)
    checkout = Checkout(Path(Checkout(Path.cwd()).read("rev-parse", "--show-toplevel")))
    pull_request = None if args.pr is None else PullRequestText.of_number(args.pr, args.repo)
    base = pull_request.base if pull_request else args.base
    results = check_branch(checkout, base, Tools(args.tools, checkout.root), pull_request)
    faults = {name: found for name, found in results.items() if found}
    print(json.dumps({"base": base, "passed": [name for name in results if name not in faults], "faults": faults}, indent=2, ensure_ascii=False))
    return 1 if faults else 0


if __name__ == "__main__":
    sys.exit(main())
