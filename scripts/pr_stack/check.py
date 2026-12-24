"""The command ``check``: everything a branch has to pass before it is pushed.

It runs the static checks of the CI on what the branch changes, and the rules no CI job knows: the form of the commit
messages and of the pull request's text, the order of the beads, no entry in the release history. It also renders the
translation map again, because a price or a translator change that leaves the committed page behind fails a CI job only
after minutes, and once per pull request above it.

It runs no tests and no simulations; those are the CI's.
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
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from scripts.ci_changes import classify_paths
from scripts.pr_stack.client import StackClient
from scripts.pr_stack.follow import Checkout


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
    FOOTER = "🤖 Generated with [Claude Code](https://claude.com/claude-code)"
    SECTIONS = ("Problem", "Done", "Result")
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
        faults = [f"the section '{name}' is missing" for name in cls.SECTIONS if not re.search(rf"^(?:#+ *|\*\*){name}\b", text, re.MULTILINE)]
        if cls.FOOTER not in text:
            faults.append("the footer that names Claude Code is missing")
        if cls.SESSION_LINK.search(text):
            faults.append("it links to an agent session")
        return faults

    @classmethod
    def beads(cls, lines: Sequence[str]) -> List[str]:
        """Return the beads that are not in the string order of their ids, or that appear twice."""
        ids = [str(json.loads(line)["id"]) for line in lines if line.strip()]
        return [f"the bead {after} stands after {before}" for before, after in zip(ids, ids[1:]) if after <= before]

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
        """Return the folder with pylint and prospector; other pins get another folder."""
        digest = hashlib.sha256(self.pins.read_bytes()).hexdigest()[:12]
        return self._installed(f"linters-{digest}", "--constraint", str(self.pins), "pylint", "prospector")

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
                packages_folder.rename(target)
        return target


class Checks:
    """The checks of one branch: which of them its files call for, and how each runs."""

    TRANSLATION_MAP = "roadmap/renovisor/translation_map.html"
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
        if branch.changed_files and classify_paths(branch.changed_files).run_quality:
            for name in ("check_file_size", "check_config_attrs", "check_criteria"):
                checks[name] = self._python(f"scripts/{name}.py")
            checks["mypy hisim"] = self._python("-m", "mypy", "-p", "hisim", "--config-file", "mypy.ini")
            for folder in ("tests", "system_setups"):
                # Whether an imported package has types depends on its installed version, not on the branch.
                checks[f"mypy {folder}"] = self._python(
                    "-m", "mypy", "--config-file", "mypy_moderate.ini", "--disable-error-code", "import-untyped", f"{folder}/"
                )
        if branch.python_files("scripts/pr_stack/"):
            checks["mypy scripts.pr_stack"] = self._python("-m", "mypy", "-p", "scripts.pr_stack")
        if branch.python_files():
            checks["pylint"] = self._linter("pylint", "--rcfile", "pylintrc-critical-only", *branch.python_files())
        linted = branch.python_files("hisim/", "tests/", "system_setups/", "docs/", "setup.py")
        if linted:
            checks["prospector"] = self._linter("prospector", *linted)
        if branch.python_files("hisim/"):
            checks["semgrep"] = self._semgrep
        shown_on_the_map = [name for name in branch.changed_files if not name.startswith("tests/")]
        if shown_on_the_map and classify_paths(shown_on_the_map).run_renovisor:
            checks["translation map"] = self._translation_map
        return checks

    def run(self) -> Dict[str, List[str]]:
        """Run the selected checks, a few at a time, and return the faults of each."""
        checks = self.selected()
        with ThreadPoolExecutor(self.AT_ONCE) as pool:
            return dict(zip(checks, pool.map(lambda check: check(), checks.values())))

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

    def _linter(self, name: str, *arguments: str) -> Callable[[], List[str]]:
        """Return a check that runs a linter in the version of the CI."""
        return lambda: self.command([sys.executable, "-m", name, *arguments], self.tools.linters())

    def _semgrep(self) -> List[str]:
        """Run the repository's semgrep rules on ``hisim/``."""
        packages = self.tools.semgrep()
        return self.command([str(packages / "bin" / "semgrep"), "--config", ".semgrep/", "--error", "--metrics=off", "hisim/"], packages)

    def _translation_map(self) -> List[str]:
        """Render the translation map; if the committed page differs, the new one stays in the working folder."""
        faults = self.command([sys.executable, "-m", "hisim.renovisor", "map"])
        if faults:
            return faults
        same = Checkout(self.branch.root).git("diff", "--quiet", "HEAD", "--", self.TRANSLATION_MAP, allowed=(0, 1)).returncode == 0
        return [] if same else [f"{self.TRANSLATION_MAP} was out of date; the new page is in the working folder, commit it"]


class CheckClient(StackClient):
    """The access to GitHub, with the base and the text of a pull request."""

    def base_and_text(self, pr_number: int) -> Tuple[str, str]:
        """Return the branch a pull request targets and its description."""
        found = json.loads(self._run_checked(["gh", "pr", "view", str(pr_number), "--repo", self.repo, "--json", "baseRefName,body"]))
        return str(found["baseRefName"]), str(found["body"])


def check_branch(checkout: Checkout, base: str, tools: Tools, pull_request_text: Optional[str] = None) -> Dict[str, List[str]]:
    """Check the branch checked out.

    Args:
        checkout: The working folder. Uncommitted changes are a fault: the checks would judge another state than the push.
        base: The remote branch it is stacked on, for example ``main``.
        tools: The linters.
        pull_request_text: The description of its pull request, if there is one.

    Returns:
        The faults of each check that ran, by its name; an empty list means it passed.
    """
    checkout.git("fetch", "--quiet", "origin", base)
    base_commit = checkout.read("rev-parse", "FETCH_HEAD")
    uncommitted = checkout.read("status", "--porcelain", "--untracked-files=no").splitlines()
    if uncommitted:
        return {"working folder": [f"not committed: {line.strip()}" for line in uncommitted]}
    faults = {"base": [] if checkout.contains("HEAD", base_commit) else [f"the branch does not contain the last commit of {base}"]}
    if pull_request_text is not None:
        faults["pull request text"] = TextRules.pull_request_text(pull_request_text)
    return {**faults, **Checks(Branch.of_checkout(checkout, base_commit), tools).run()}


def run(args: argparse.Namespace) -> int:
    """Carry out the command, print the faults as JSON and return ``1`` if there is one."""
    checkout = Checkout(Path(Checkout(Path.cwd()).read("rev-parse", "--show-toplevel")))
    base, text = (args.base, None) if args.pr is None else CheckClient(repo=args.repo).base_and_text(args.pr)
    results = check_branch(checkout, base, Tools(args.tools, checkout.root), text)
    faults = {name: found for name, found in results.items() if found}
    print(json.dumps({"base": base, "passed": [name for name in results if name not in faults], "faults": faults}, indent=2, ensure_ascii=False))
    return 1 if faults else 0


def add_command(commands: Any) -> None:
    """Add ``check`` to the command line of ``python -m scripts.pr_stack``."""
    parser = commands.add_parser("check", help="Check the branch checked out before it is pushed: linters, texts, beads, translation map.")
    stacked_on = parser.add_mutually_exclusive_group(required=True)
    stacked_on.add_argument("--pr", type=int, help="Its pull request; gives the base, and its text is checked too.")
    stacked_on.add_argument("--base", help="The remote branch it is stacked on, while it has no pull request.")
    parser.add_argument("--tools", type=Path, default=Tools.FOLDER, help=f"Where the CI's linters are installed on first use (default: {Tools.FOLDER}).")
    parser.set_defaults(run=run)
