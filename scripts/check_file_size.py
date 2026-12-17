#!/usr/bin/env python3
"""Check that no tracked Python file under hisim/, tests/ or scripts/ exceeds 750 lines of code.

A line counts when it carries a code token: blank lines, comment-only lines and docstrings do not count. The count
uses ``tokenize`` for the tokens (so a ``#`` inside a string still counts as code) and ``ast`` for the docstring
ranges of modules, classes and functions. Every other string counts, including a multi-line string that is not a
docstring.

Today's offenders are listed with their counts in ``.github/file_size_allowlist.txt``, each with the bead that will
split it. The ratchet core of ``scripts/ratchet.py`` fails on a new file over the limit, an allowlisted file that
grew, a stale entry (the file is gone or now at most 750 code lines), or an entry higher than the file's count.

Usage::

    python scripts/check_file_size.py                    # check the repository
    python scripts/check_file_size.py --write-allowlist  # delete stale entries and lower counts; never add or raise
"""
from __future__ import annotations

import argparse
import ast
import dataclasses
import io
import subprocess
import sys
import tokenize
from pathlib import Path
from typing import ClassVar, Dict, FrozenSet, List, Mapping, Optional, Sequence, Tuple

try:
    from scripts.ratchet import BaselineEntry, BaselineFile, BaselineLayout, EntryKey, Finding, FindingKind, Ratchet
except ImportError:  # pragma: no cover - only when run as a plain script
    from ratchet import (  # type: ignore[no-redef, import-not-found]  # the same module under its script-mode name
        BaselineEntry,
        BaselineFile,
        BaselineLayout,
        EntryKey,
        Finding,
        FindingKind,
        Ratchet,
    )

# The owner's hard limit for one Python file, in lines of code (system_docs/coding_style.md, code rule 1).
MAX_CODE_LINES = 750

# The directories scanned, relative to the repository root. system_setups/ and obsolete/ are deliberately out.
SCANNED_DIRECTORIES: Tuple[str, ...] = ("hisim", "tests", "scripts")

# The allowlist of files over the limit. The .txt suffix is historical; its content is the YAML baseline of LAYOUT.
ALLOWLIST_PATH = ".github/file_size_allowlist.txt"

# Tokens that do not make a line a line of code. A multi-line string is a token and does count.
_IGNORED_TOKEN_TYPES: FrozenSet[int] = frozenset(
    {
        tokenize.COMMENT,
        tokenize.NL,
        tokenize.NEWLINE,
        tokenize.INDENT,
        tokenize.DEDENT,
        tokenize.ENDMARKER,
        tokenize.ENCODING,
    }
)


def _byte_column(line: str, character_column: int) -> int:
    """Return the UTF-8 byte offset of a character column, to compare with ``ast`` col_offset values."""
    return len(line[:character_column].encode("utf-8"))


def _docstring_spans(source: str) -> Tuple[Tuple[int, int, int, int], ...]:
    """Return the ``(start_line, start_byte, end_line, end_byte)`` spans of every docstring in a source text."""
    tree = ast.parse(source)
    spans: List[Tuple[int, int, int, int]] = []
    definition_nodes = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
    for node in ast.walk(tree):
        if not isinstance(node, definition_nodes) or not node.body:
            continue
        first = node.body[0]
        if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
            value = first.value
            if value.end_lineno is None or value.end_col_offset is None:
                continue
            spans.append((value.lineno, value.col_offset, value.end_lineno, value.end_col_offset))
    return tuple(spans)


def _is_docstring_token(
    token: tokenize.TokenInfo,
    lines: Sequence[str],
    spans: Sequence[Tuple[int, int, int, int]],
) -> bool:
    """Return whether a string token lies inside one of the docstring spans of its module."""
    if token.type != tokenize.STRING:
        return False
    start = (token.start[0], _byte_column(lines[token.start[0] - 1], token.start[1]))
    end = (token.end[0], _byte_column(lines[token.end[0] - 1], token.end[1]))
    return any(
        (span_start_line, span_start_col) <= start and end <= (span_end_line, span_end_col)
        for span_start_line, span_start_col, span_end_line, span_end_col in spans
    )


def count_code_lines(source: str) -> int:
    """Return the number of source lines that carry code, excluding blank lines, comments and docstrings.

    A line counts when it carries any token other than a comment, whitespace/newline, indentation or end marker.
    A multi-line string that is not a docstring counts on every line it spans, and a ``#`` inside any string still
    counts because the token is a string, not a comment. A line shared by a docstring and other code counts as code.

    Args:
        source: The Python source text.

    Returns:
        The number of lines of code.

    Raises:
        SyntaxError: If the source is not valid Python.
    """
    lines = source.splitlines()
    spans = _docstring_spans(source)
    code_lines = set()
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type in _IGNORED_TOKEN_TYPES:
            continue
        if _is_docstring_token(token, lines, spans):
            continue
        code_lines.update(range(token.start[0], token.end[0] + 1))
    return len(code_lines)


class FileSizeRatchet:
    """The file-size side of the ratchet: the baseline layout and the findings' explanations."""

    #: The baseline section for files over the line limit.
    FILES: str = "files"

    LAYOUT: ClassVar[BaselineLayout] = BaselineLayout(
        sections=(FILES,),
        key_fields=("file",),
        header=(
            "Today's Python files over 750 lines of code under hisim/, tests/ and scripts/, each with the bead that will split it.",
            "Checked by tests/test_file_size.py and the file-size job of .github/workflows/quality.yml: a new file over the",
            "limit, a listed file that grew, a stale entry and an entry higher than the file's count all fail.",
            "A line counts when it carries a code token; blank lines, comments and docstrings do not (any other string does).",
            "Update stale entries with `python scripts/check_file_size.py --write-allowlist` (it deletes or lowers, never adds).",
        ),
    )

    @staticmethod
    def key(file_path: str) -> EntryKey:
        """Return the baseline key of a repository-relative Python file path."""
        return EntryKey(FileSizeRatchet.FILES, (file_path,))

    @staticmethod
    def describe(finding: Finding) -> str:
        """Return the failure message of one finding: what was measured, what was allowed, and the remedy."""
        path = finding.key.fields[0]
        if finding.kind == FindingKind.NEW:
            return (
                f"NEW: {path} has {finding.measured_count} lines of code, over the limit of {MAX_CODE_LINES}.\n"
                f"  Remedy: split the file into smaller modules or a package; do not add it to {ALLOWLIST_PATH} without the owner's approval in review."
            )
        if finding.kind == FindingKind.GREW:
            return (
                f"GREW: {path} has {finding.measured_count} lines of code, but {ALLOWLIST_PATH} allows {finding.baseline_count} "
                f"(bead {finding.bead}).\n"
                "  Remedy: split the file instead of raising the allowlisted count."
            )
        if finding.kind == FindingKind.GONE:
            return (
                f"STALE: the entry for {path} in {ALLOWLIST_PATH} allows {finding.baseline_count} lines (bead {finding.bead}), "
                f"but the file is missing or has at most {MAX_CODE_LINES} lines of code.\n"
                f"  Remedy: delete the entry with python scripts/check_file_size.py --write-allowlist."
            )
        return (
            f"STALE: {path} has {finding.measured_count} lines of code, but {ALLOWLIST_PATH} allows {finding.baseline_count} "
            f"(bead {finding.bead}).\n"
            f"  Remedy: lower the entry to {finding.measured_count} with python scripts/check_file_size.py --write-allowlist."
        )


@dataclasses.dataclass(frozen=True)
class FileSizeCheck:
    """One run of the file-size check over a repository: the measured offenders and the parsed allowlist."""

    measured: Mapping[EntryKey, int]
    baseline: Mapping[EntryKey, BaselineEntry]
    baseline_text: str

    @staticmethod
    def repository_root() -> Path:
        """Return the repository root, found from this file, so the check works from any working directory."""
        return Path(__file__).resolve().parent.parent

    @staticmethod
    def tracked_python_files(root: Path) -> List[str]:
        """Return the tracked ``.py`` files under the scanned directories, relative to ``root`` and sorted.

        Only files known to git are returned, so an untracked scratch file never enters the check.

        Args:
            root: The repository root.

        Returns:
            The repository-relative paths with forward slashes.

        Raises:
            subprocess.CalledProcessError: If ``root`` is not a git work tree.
        """
        result = subprocess.run(
            ["git", "-C", str(root), "ls-files", "--", *SCANNED_DIRECTORIES],
            check=True,
            capture_output=True,
            text=True,
        )
        return sorted(path for path in result.stdout.splitlines() if path.endswith(".py"))

    @staticmethod
    def measure(root: Path) -> Dict[EntryKey, int]:
        """Return the code-line count of every tracked Python file over the limit, by baseline key.

        Args:
            root: The repository root.

        Returns:
            The files over :data:`MAX_CODE_LINES`, each mapped to its code-line count.
        """
        measured: Dict[EntryKey, int] = {}
        for relative_path in FileSizeCheck.tracked_python_files(root):
            source = (root / relative_path).read_text(encoding="utf-8")
            count = count_code_lines(source)
            if count > MAX_CODE_LINES:
                measured[FileSizeRatchet.key(relative_path)] = count
        return measured

    @staticmethod
    def for_repository(root: Path, allowlist_path: Optional[Path] = None) -> "FileSizeCheck":
        """Read and measure one repository.

        Args:
            root: The repository root.
            allowlist_path: The allowlist to compare against; the committed one when None.

        Returns:
            The check, ready for :meth:`problems` or to write a pruned allowlist.
        """
        path = allowlist_path or root / ALLOWLIST_PATH
        baseline_text = path.read_text(encoding="utf-8")
        return FileSizeCheck(
            measured=FileSizeCheck.measure(root),
            baseline=BaselineFile.parse(baseline_text, FileSizeRatchet.LAYOUT),
            baseline_text=baseline_text,
        )

    def problems(self) -> List[str]:
        """Return every failure message of the check; an empty list when the files and the allowlist agree."""
        problems: List[str] = []
        if BaselineFile.render(self.baseline, FileSizeRatchet.LAYOUT) != self.baseline_text:
            problems.append(
                f"{ALLOWLIST_PATH} is not in its canonical form (sorted, one entry per line); "
                "rewrite it with python scripts/check_file_size.py --write-allowlist."
            )
        problems += [FileSizeRatchet.describe(finding) for finding in Ratchet.compare(self.measured, self.baseline)]
        return problems


class FileSizeCli:
    """The command line: check the repository, or prune the allowlist to today's measured counts."""

    @staticmethod
    def main(argv: Optional[Sequence[str]] = None) -> int:
        """Run one command and return its exit code: 0 passed or done, 1 the check found problems."""
        parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
        parser.add_argument("--root", type=Path, default=FileSizeCheck.repository_root(), help="the repository root (default: this checkout)")
        parser.add_argument("--allowlist", type=Path, default=None, help=f"the allowlist file (default: <root>/{ALLOWLIST_PATH})")
        parser.add_argument(
            "--write-allowlist",
            action="store_true",
            help="delete stale entries and lower counts to the measured values; never adds or raises an entry",
        )
        arguments = parser.parse_args(argv)
        root: Path = arguments.root
        allowlist_path: Path = arguments.allowlist or root / ALLOWLIST_PATH
        check = FileSizeCheck.for_repository(root, allowlist_path)
        if arguments.write_allowlist:
            pruned = Ratchet.pruned(check.baseline, check.measured)
            BaselineFile.write(allowlist_path, pruned, FileSizeRatchet.LAYOUT)
            removed = len(check.baseline) - len(pruned)
            lowered = sum(1 for key, entry in pruned.items() if entry.count < check.baseline[key].count)
            sys.stdout.write(f"{allowlist_path}: {removed} entries deleted, {lowered} lowered, {len(pruned)} left.\n")
            return 0
        problems = check.problems()
        for problem in problems:
            sys.stdout.write(problem + "\n\n")
        sys.stdout.write(
            f"file size: {len(problems)} problems, {len(check.baseline)} allowlist entries, "
            f"{len(check.measured)} files over {MAX_CODE_LINES} code lines.\n"
        )
        return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(FileSizeCli.main())
