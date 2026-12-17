#!/usr/bin/env python3
"""Check that Python files parse, compiling each file on its own.

Run after a mechanical call-site or import-rewriting sweep, before reading its diff::

    python scripts/check_syntax.py $(git diff --name-only -- '*.py')
    python scripts/check_syntax.py system_setups hisim
    python scripts/check_syntax.py                  # the repository's source trees

A file with a syntax error is reported by path and line while the remaining files are still checked, so one
badly rewritten file cannot hide behind a tree-wide result. The check compiles in memory and writes no bytecode.
"""
from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Sequence

#: The repository root, found from this file so the no-argument default works from any directory.
REPO_ROOT = Path(__file__).resolve().parent.parent

#: The source trees checked when no path is named on the command line.
DEFAULT_PATHS = ("hisim", "system_setups", "tests", "scripts")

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
    """One file that failed to compile, with the location and message the compiler reported."""

    path: Path
    line: int
    column: int
    message: str

    def render(self) -> str:
        """Return the problem as a compiler-style ``path:line:column: SyntaxError: message`` line."""
        return f"{self.path}:{self.line}:{self.column}: SyntaxError: {self.message}"


def python_files(paths: Sequence[Path]) -> List[Path]:
    """Return the Python files named by the paths, recursing into directories and sorting the result.

    An explicitly named file is checked whatever its suffix; a directory contributes its ``*.py`` files
    below it, skipping cache and build directories.

    Args:
        paths: Files and directories to check.

    Returns:
        The unique files to check, sorted by their printed path.

    Raises:
        FileNotFoundError: If a named path does not exist.
    """
    files: List[Path] = []
    for path in paths:
        if path.is_dir():
            files.extend(
                candidate
                for candidate in sorted(path.rglob("*.py"))
                if not SKIPPED_DIRECTORIES.intersection(candidate.relative_to(path).parts)
            )
        elif path.is_file():
            files.append(path)
        else:
            raise FileNotFoundError(f"{path}: no such file or directory")
    return sorted(set(files), key=str)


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
        return SyntaxProblem(path, 0, 0, str(error))
    try:
        compile(source, str(path), "exec")
    except SyntaxError as error:
        return SyntaxProblem(path, error.lineno or 0, error.offset or 0, error.msg or str(error))
    except ValueError as error:
        return SyntaxProblem(path, 0, 0, str(error))
    return None


def check_paths(paths: Sequence[Path]) -> List[SyntaxProblem]:
    """Return every syntax problem in the named files and directories, one per broken file.

    Args:
        paths: Files and directories to check.

    Returns:
        The problems, in sorted path order; empty when every file compiles.

    Raises:
        FileNotFoundError: If a named path does not exist.
    """
    problems: List[SyntaxProblem] = []
    for path in python_files(paths):
        problem = check_file(path)
        if problem is not None:
            problems.append(problem)
    return problems


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Compile the named paths file by file and return 0 when all parse, 1 otherwise.

    Args:
        argv: The command-line arguments; ``sys.argv[1:]`` when None.

    Returns:
        The process exit code: 0 when every file compiles, 1 when any file fails or a path is missing.
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "paths",
        nargs="*",
        help="Python files or directories to check (default: the repository's source trees)",
    )
    arguments = parser.parse_args(argv)
    if arguments.paths:
        paths = [Path(path) for path in arguments.paths]
    else:
        paths = [REPO_ROOT / name for name in DEFAULT_PATHS if (REPO_ROOT / name).exists()]
    try:
        files = python_files(paths)
        problems = [problem for path in files if (problem := check_file(path)) is not None]
    except FileNotFoundError as error:
        print(str(error), file=sys.stderr)
        return 1
    for problem in problems:
        print(problem.render())
    if problems:
        print(f"\n{len(problems)} Python file(s) failed the syntax gate.", file=sys.stderr)
        return 1
    print(f"OK: {len(files)} Python file(s) parse.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
