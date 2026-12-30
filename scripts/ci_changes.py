"""Classify changed paths of a pull request into CI workflow gates.

Each heavy workflow runs a fast, container-free ``changes`` job that calls this script on the pull
request's synthetic merge commit (``git diff --name-only HEAD^1 HEAD``). The script is stdlib-only
and fails open: any non-``pull_request`` event (``push``, ``workflow_dispatch``, ``workflow_call``,
``schedule``), any git error, an empty diff, or any unrecognized path enables every gate.

Keeping the path decision inside a lightweight job rather than in top-level ``on.pull_request.paths``
ensures GitHub always registers every workflow and its summary/gate jobs as completed (passing), so
branch-protection required checks never stall in ``Expected``. Those always-on ``changes`` and
``discover`` jobs plus the golden summaries are about ten lightweight gate jobs on a pull request;
a metadata-only pull request (for example root or roadmap Markdown other than the runtime component-record
template ``roadmap/templates/component_record_template.md``, ``.github`` Markdown, or beads) runs only those
~10 gate jobs and no simulations or linters. Edits to ``roadmap/templates/component_record_template.md`` or
``hisim/**/RECORD_*.md`` run tests and static quality checks without goldens, RenoVisor or Sphinx docs.
``docs/**`` still starts the Sphinx docs build.
The workflow ``tests (pants)`` does not ask this script: it runs on every pull request and takes from its
cache what a change cannot affect. ``run_tests`` decides about ``tests.yml``, which runs only for a pull
request from a fork; there ``system_docs/**`` starts the tests, because some of them read those documents.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from dataclasses import dataclass
from fnmatch import fnmatch
from pathlib import Path
from typing import ClassVar, Dict, Iterable, List, Optional, Tuple


@dataclass(frozen=True)
class GateSelection:
    """Boolean gates computed from the paths a pull request modifies."""

    #: Runtime template read by ``ComponentRecord.skeleton``; edits to it must run tests and quality checks.
    COMPONENT_RECORD_TEMPLATE: ClassVar[str] = "roadmap/templates/component_record_template.md"

    run_tests: bool
    run_goldens: bool
    run_renovisor: bool
    run_docs: bool
    run_worked_examples: bool
    run_quality: bool

    @classmethod
    def all_enabled(cls) -> "GateSelection":
        """Return a fail-open selection with every gate turned on."""
        return cls(
            run_tests=True,
            run_goldens=True,
            run_renovisor=True,
            run_docs=True,
            run_worked_examples=True,
            run_quality=True,
        )

    def as_outputs(self) -> Dict[str, str]:
        """Format every gate as a lowercase GitHub Actions output value."""
        return {
            "run_tests": _bool_str(self.run_tests),
            "run_goldens": _bool_str(self.run_goldens),
            "run_renovisor": _bool_str(self.run_renovisor),
            "run_docs": _bool_str(self.run_docs),
            "run_worked_examples": _bool_str(self.run_worked_examples),
            "run_quality": _bool_str(self.run_quality),
        }


#: Files that cannot affect Python execution, tests, or simulation outputs.
METADATA_ONLY_PATTERNS: Tuple[str, ...] = (
    ".agents/*",
    ".agents/**",
    ".beads/*",
    ".beads/**",
    "roadmap/*.md",
    "roadmap/**/*.md",
    "*.md",
    "LICENSE",
    "LICENSE.*",
    ".gitignore",
    ".gitattributes",
    ".github/*.md",
    ".github/**/*.md",
    ".github/ISSUE_TEMPLATE/*",
    ".github/ISSUE_TEMPLATE/**",
    ".github/PULL_REQUEST_TEMPLATE*",
)

#: Paths under ``scripts/`` that DO affect golden runs.
GOLDEN_SCRIPT_PATTERNS: Tuple[str, ...] = (
    "scripts/ci_changes.py",
    "scripts/golden*.py",
    "scripts/run_golden*.py",
    "scripts/runner.py",
)

#: Paths that cannot affect simulation outputs, golden KPIs, or recorded energy-system twins.
NON_GOLDEN_PATTERNS: Tuple[str, ...] = (
    *METADATA_ONLY_PATTERNS,
    "hisim/RECORD_*.md",
    "hisim/**/RECORD_*.md",
    "roadmap/*",
    "roadmap/**",
    "docs/*",
    "docs/**",
    "system_docs/*",
    "system_docs/**",
    "tests/*",
    "tests/**",
    "tools/*",
    "tools/**",
    ".semgrep/*",
    ".semgrep/**",
    "pylintrc*",
    "mypy*.ini",
    ".prospector.yml",
    ".bandit.yml",
    ".readthedocs.yaml",
    "pytest.ini",
    ".github/workflows/quality.yml",
    ".github/workflows/ci-usage.yml",
    ".github/workflows/assemblies-nightly.yml",
    ".github/workflows/rerun-not-acquired.yml",
    ".github/workflows/tests.yml",
    ".github/workflows/nightly-main.yml",
    ".github/workflows/nightly-status.yml",
)

#: Paths that cannot affect RenoVisor capability probes or path verification.
NON_RENOVISOR_PATTERNS: Tuple[str, ...] = (
    *METADATA_ONLY_PATTERNS,
    "hisim/RECORD_*.md",
    "hisim/**/RECORD_*.md",
    "docs/*",
    "docs/**",
    "system_docs/*",
    "system_docs/**",
    "tools/*",
    "tools/**",
    "scripts/*",
    "scripts/**",
    "golden_references/*",
    "golden_references/**",
    ".semgrep/*",
    ".semgrep/**",
    "pylintrc*",
    "mypy*.ini",
    ".prospector.yml",
    ".bandit.yml",
    ".readthedocs.yaml",
    "pytest.ini",
    ".github/workflows/quality.yml",
    ".github/workflows/ci-usage.yml",
    ".github/workflows/assemblies-nightly.yml",
    ".github/workflows/golden-check.yml",
    ".github/workflows/golden-year.yml",
    ".github/workflows/golden-update.yml",
    ".github/workflows/rerun-not-acquired.yml",
    ".github/workflows/nightly-main.yml",
    ".github/workflows/nightly-status.yml",
)

#: Paths that cannot affect the Sphinx documentation build.
NON_DOCS_PATTERNS: Tuple[str, ...] = (
    *METADATA_ONLY_PATTERNS,
    "hisim/RECORD_*.md",
    "hisim/**/RECORD_*.md",
    "roadmap/*",
    "roadmap/**",
    "system_docs/*",
    "system_docs/**",
    "tests/*",
    "tests/**",
    "tools/*",
    "tools/**",
    "scripts/*",
    "scripts/**",
    "golden_references/*",
    "golden_references/**",
    "energy_systems/*",
    "energy_systems/**",
    "examples/*",
    "examples/**",
    "simulation_parameters/*",
    "simulation_parameters/**",
    ".semgrep/*",
    ".semgrep/**",
    "pylintrc*",
    "mypy*.ini",
    ".prospector.yml",
    ".bandit.yml",
    "pytest.ini",
    ".github/workflows/ci-usage.yml",
    ".github/workflows/assemblies-nightly.yml",
    ".github/workflows/golden-check.yml",
    ".github/workflows/golden-year.yml",
    ".github/workflows/golden-update.yml",
    ".github/workflows/rerun-not-acquired.yml",
    ".github/workflows/tests.yml",
    ".github/workflows/nightly-main.yml",
    ".github/workflows/nightly-status.yml",
)

#: Paths that affect the worked-example workbook-to-YAML drift check.
WORKED_EXAMPLE_PATTERNS: Tuple[str, ...] = (
    "scripts/ci_changes.py",
    "tests/worked_examples/*",
    "tests/worked_examples/**",
    "tools/convert_worked_examples.py",
    "requirements*.txt",
    "Dockerfile.test",
    ".github/workflows/docker-test-image.yml",
    ".github/workflows/quality.yml",
)

#: Paths that cannot affect Python static analysis (mypy, pylint, ruff, prospector, static-checks).
NON_QUALITY_PATTERNS: Tuple[str, ...] = (
    *METADATA_ONLY_PATTERNS,
    "roadmap/*",
    "roadmap/**",
    "golden_references/*",
    "golden_references/**",
    "energy_systems/*",
    "energy_systems/**",
    "simulation_parameters/*",
    "simulation_parameters/**",
    "system_docs/*",
    "system_docs/**",
    "docs/*.md",
    "docs/**/*.md",
    "docs/*.rst",
    "docs/**/*.rst",
)


def _bool_str(value: bool) -> str:
    """Return ``"true"`` or ``"false"`` for GitHub Actions step outputs."""
    return "true" if value else "false"


def _normalize(path: str) -> str:
    """Return a repository-relative POSIX path without a leading ``./``."""
    return path.replace("\\", "/").removeprefix("./")


def _matches_any(path: str, patterns: Iterable[str]) -> bool:
    """Return whether a repository-relative POSIX path matches any glob pattern."""
    normalized = _normalize(path)
    for pattern in patterns:
        if "**" in pattern:
            prefix, _, suffix = pattern.partition("/**")
            if suffix == "":
                if normalized == prefix or normalized.startswith(prefix + "/"):
                    return True
            else:
                tail = suffix.lstrip("/")
                if normalized.startswith(prefix + "/") and fnmatch(normalized.rsplit("/", 1)[-1], tail):
                    return True
        elif fnmatch(normalized, pattern):
            # Keep top-level ``*.md`` from matching nested markdown files unless explicitly patterned.
            if "/" not in pattern and "/" in normalized:
                continue
            return True
    return False


def _is_non_golden(path: str) -> bool:
    """Return whether changing ``path`` cannot change simulation outputs or recorded twins."""
    normalized = _normalize(path)
    if normalized.startswith("scripts/"):
        return not _matches_any(normalized, GOLDEN_SCRIPT_PATTERNS)
    return _matches_any(normalized, NON_GOLDEN_PATTERNS)


def _is_non_renovisor(path: str) -> bool:
    """Return whether changing ``path`` cannot affect RenoVisor capability probes or verification."""
    normalized = _normalize(path)
    if normalized == "scripts/ci_changes.py":
        return False
    if normalized.startswith("roadmap/"):
        return not normalized.startswith("roadmap/renovisor/")
    if normalized.startswith("tests/"):
        if normalized.startswith("tests/renovisor/"):
            return False
        if normalized in ("tests/conftest.py", "tests/job_markers.py"):
            return False
        return True
    return _matches_any(normalized, NON_RENOVISOR_PATTERNS)


def _is_skipped_by_patterns(path: str, patterns: Tuple[str, ...], *, skip_non_python_docs: bool = False) -> bool:
    """Return whether ``path`` matches ``patterns``, always keeping the runtime component-record template gated."""
    normalized = _normalize(path)
    if normalized == GateSelection.COMPONENT_RECORD_TEMPLATE:
        return False
    if skip_non_python_docs and normalized.startswith("docs/") and not normalized.endswith(".py"):
        return True
    return _matches_any(normalized, patterns)


def _is_non_test(path: str) -> bool:
    """Return whether changing ``path`` cannot affect any pytest test."""
    return _is_skipped_by_patterns(path, METADATA_ONLY_PATTERNS, skip_non_python_docs=True)


def _is_non_quality(path: str) -> bool:
    """Return whether changing ``path`` is exempt from the static quality workflow.

    ``roadmap/templates/component_record_template.md`` is kept gated by policy alongside ``hisim/**/RECORD_*.md`` so
    component-record template and record edits run the static quality checks as well as pytest.
    """
    return _is_skipped_by_patterns(path, NON_QUALITY_PATTERNS)


def classify_paths(paths: Iterable[str]) -> GateSelection:
    """Classify a pull request's changed paths into workflow gates (fail-open on empty input)."""
    path_list = [path.strip() for path in paths if path.strip()]
    if not path_list:
        return GateSelection.all_enabled()

    return GateSelection(
        run_tests=any(not _is_non_test(path) for path in path_list),
        run_goldens=any(not _is_non_golden(path) for path in path_list),
        run_renovisor=any(not _is_non_renovisor(path) for path in path_list),
        run_docs=any(
            path.replace("\\", "/").removeprefix("./") == "scripts/ci_changes.py"
            or not _matches_any(path, NON_DOCS_PATTERNS)
            for path in path_list
        ),
        run_worked_examples=any(_matches_any(path, WORKED_EXAMPLE_PATTERNS) for path in path_list),
        run_quality=any(not _is_non_quality(path) for path in path_list),
    )


def changed_paths_from_git(repo_root: Path) -> Optional[List[str]]:
    """Read the changed files of a pull request merge commit (``HEAD^1..HEAD``).

    Returns ``None`` when ``HEAD`` is not a two-parent merge commit or git fails, so callers fail
    open and run every gate.
    """
    parents = subprocess.run(
        ["git", "-C", str(repo_root), "rev-list", "--parents", "-n", "1", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    if parents.returncode != 0:
        return None
    parts = parents.stdout.strip().split()
    if len(parts) < 3:
        return None
    diff = subprocess.run(
        ["git", "-C", str(repo_root), "diff", "--name-only", "HEAD^1", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    if diff.returncode != 0:
        return None
    return [line.strip() for line in diff.stdout.splitlines() if line.strip()]


def main(argv: Optional[List[str]] = None) -> int:
    """Evaluate gates for the current CI event and write GitHub Actions outputs if requested."""
    parser = argparse.ArgumentParser(description="Classify PR changed paths into CI workflow gates.")
    parser.add_argument("--event", required=True, help="GitHub Actions event name (e.g. pull_request).")
    parser.add_argument("--repo", default=".", help="Path to the checked-out repository root.")
    parser.add_argument("--github-output", default="", help="Path to $GITHUB_OUTPUT to append key=value lines.")
    args = parser.parse_args(argv)

    if args.event != "pull_request":
        selection = GateSelection.all_enabled()
        changed: Optional[List[str]] = None
    else:
        changed = changed_paths_from_git(Path(args.repo))
        selection = GateSelection.all_enabled() if changed is None else classify_paths(changed)

    outputs = selection.as_outputs()
    if changed is None:
        print(f"ci_changes: event={args.event} -> fail-open (all gates enabled)")
    else:
        print(f"ci_changes: {len(changed)} changed file(s) -> {outputs}")
    for key, value in outputs.items():
        print(f"{key}={value}")
    if args.github_output:
        with open(args.github_output, "a", encoding="utf-8") as handle:
            for key, value in outputs.items():
                handle.write(f"{key}={value}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
