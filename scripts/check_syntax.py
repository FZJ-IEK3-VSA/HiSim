#!/usr/bin/env python3
"""Check that Python files parse, compiling each file on its own.

Run after a mechanical call-site or import-rewriting sweep, before reading its diff::

    git diff -z --relative --name-only --diff-filter=ACMR -- '*.py' | xargs -r -0 python scripts/check_syntax.py
    python scripts/check_syntax.py system_setups hisim
    python scripts/check_syntax.py                  # the repository's active Python trees

A file with a syntax error or missing path is reported by path and line while the remaining files are still checked,
so one badly rewritten or deleted file cannot hide behind a tree-wide result. The check compiles in memory and writes
no bytecode.
"""
from __future__ import annotations

import argparse
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

#: The repository root, found from this file so the no-argument default works from any directory.
REPO_ROOT = Path(__file__).resolve().parent.parent

#: Active Python source trees and top-level scripts checked when no path is named on the command line.
DEFAULT_PATHS = ("hisim", "system_setups", "tests", "scripts", "tools", "setup.py", "docs/conf.py")

#: Directory names never descended into during a recursive check.
SKIPPED_DIRECTORIES = frozenset(
    {
        ".git",
        ".mypy_cache",
        ".pytest_cache",
        ".venv",
        "__pycache__",
        "build",
        "dist",
        "node_modules",
        "results",
        "venv",
    }
)


@dataclass(frozen=True)
class SyntaxProblem:
    """One file or path that failed to compile, with the location, error type, and message reported."""

    path: Path
    line: int
    column: int
    message: str
    error_type: str = "SyntaxError"

    def render(self) -> str:
        """Return the problem as a compiler-style ``path:line:column: ErrorType: message`` line."""
        return f"{self.path}:{self.line}:{self.column}: {self.error_type}: {self.message}"


def _collect_paths(paths: Sequence[Path]) -> Tuple[List[Path], List[SyntaxProblem]]:
    """Expand files and directories into sorted unique Python files plus any path/traversal problems."""
    files: List[Path] = []
    problems: List[SyntaxProblem] = []

    def _on_walk_error(error: OSError) -> None:
        failed_path = Path(error.filename) if error.filename else Path(".")
        problems.append(SyntaxProblem(failed_path, 0, 0, str(error), type(error).__name__))

    for path in paths:
        if path.is_dir():
            for root, dirnames, filenames in os.walk(path, onerror=_on_walk_error):
                dirnames[:] = sorted(name for name in dirnames if name not in SKIPPED_DIRECTORIES)
                root_path = Path(root)
                for filename in filenames:
                    if filename.endswith(".py"):
                        candidate = root_path / filename
                        if candidate.is_file():
                            files.append(candidate)
        elif path.is_file():
            files.append(path)
        else:
            problems.append(
                SyntaxProblem(path, 0, 0, f"{path}: no such file or directory", "FileNotFoundError")
            )
    return sorted(set(files), key=str), sorted(problems, key=lambda problem: str(problem.path))


def python_files(paths: Sequence[Path]) -> List[Path]:
    """Return the Python files named by the paths, recursing into directories and sorting the result.

    An explicitly named file is checked whatever its suffix; a directory contributes its ``*.py`` files
    below it, never descending into cache or build directories.

    Args:
        paths: Files and directories to check.

    Returns:
        The unique files to check, sorted by their printed path.

    Raises:
        FileNotFoundError: If a named path does not exist.
    """
    files, problems = _collect_paths(paths)
    for problem in problems:
        if problem.error_type == "FileNotFoundError":
            raise FileNotFoundError(problem.message)
    return files


def check_file(path: Path) -> Optional[SyntaxProblem]:
    """Return the syntax problem of one Python file, or None when it compiles.

    Args:
        path: The file to compile in memory.

    Returns:
        The compiler's first syntax problem for this file, or None on success.
    """
    try:
        source = path.read_bytes()
    except OSError as error:
        return SyntaxProblem(path, 0, 0, str(error), type(error).__name__)
    try:
        compile(source, str(path), "exec")
    except SyntaxError as error:
        return SyntaxProblem(
            path,
            max(error.lineno or 0, 0),
            max(error.offset or 0, 0),
            error.msg or str(error),
            type(error).__name__,
        )
    except (ValueError, RecursionError, MemoryError) as error:
        return SyntaxProblem(path, 0, 0, str(error), type(error).__name__)
    return None


def _check_paths_with_count(paths: Sequence[Path]) -> Tuple[int, List[SyntaxProblem]]:
    """Compile every Python file under ``paths`` and return ``(checked_file_count, problems)``."""
    files, problems = _collect_paths(paths)
    for path in files:
        problem = check_file(path)
        if problem is not None:
            problems.append(problem)
    problems.sort(key=lambda problem: str(problem.path))
    return len(files), problems


def check_paths(paths: Sequence[Path]) -> List[SyntaxProblem]:
    """Return every syntax or missing-path problem in the named files and directories, one per broken path.

    Args:
        paths: Files and directories to check.

    Returns:
        The problems, in sorted path order; empty when every path exists and every file compiles.
    """
    _, problems = _check_paths_with_count(paths)
    return problems


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Compile the named paths file by file and return 0 when all parse, 1 otherwise.

    Args:
        argv: The command-line arguments; ``sys.argv[1:]`` when None.

    Returns:
        The process exit code: 0 when at least one file is checked and every file compiles, 1 otherwise.
    """
    parser = argparse.ArgumentParser(description="Check that Python files parse, compiling each file on its own.")
    parser.add_argument(
        "paths",
        nargs="*",
        help=f"Python files or directories to check (default: {', '.join(DEFAULT_PATHS)})",
    )
    arguments = parser.parse_args(argv)
    if arguments.paths:
        paths = [Path(path) for path in arguments.paths]
    else:
        paths = [REPO_ROOT / name for name in DEFAULT_PATHS]
    checked_count, problems = _check_paths_with_count(paths)
    for problem in problems:
        print(problem.render())
    if problems:
        print(f"\n{len(problems)} Python path(s) failed the syntax gate.", file=sys.stderr)
        return 1
    if checked_count == 0:
        print("No Python files found to check.", file=sys.stderr)
        return 1
    print(f"OK: {checked_count} Python file(s) parse.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
