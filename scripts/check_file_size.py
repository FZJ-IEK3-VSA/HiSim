#!/usr/bin/env python3
"""Check that no tracked Python file under hisim/, tests/ or scripts/ exceeds 750 lines of code.

A line counts when it carries a code token: blank lines, comment-only lines and docstrings do not count. The count
uses ``tokenize`` for the tokens (so a ``#`` inside a string still counts as code) and ``ast`` for the docstring
ranges of modules, classes and functions. Every other string counts, including a multi-line string that is not a
docstring.

Today's offenders are listed with their counts in ``.github/file_size_allowlist.txt``, each with the owning bead
or epic. The ratchet core of ``scripts/ratchet.py`` fails on a new file over the limit, an allowlisted file that
grew, a stale entry (the file is gone or now at most 750 code lines), or an entry higher than the file's count.

Usage::

    python scripts/check_file_size.py                    # check the repository
    python scripts/check_file_size.py --write-allowlist  # delete stale entries and lower counts; never add or raise
    python scripts/check_file_size.py --count FILE...    # print the code-line count of each given file
"""
from __future__ import annotations

import argparse
import ast
import dataclasses
import io
import subprocess
import sys
import tokenize
from collections import defaultdict
from pathlib import Path
from typing import ClassVar, Dict, FrozenSet, List, Mapping, Optional, Sequence, Set, Tuple

try:
    from scripts.ratchet import BaselineEntry, BaselineFile, BaselineLayout, BeadIds, EntryKey, Finding, FindingKind, Ratchet
except ImportError:  # pragma: no cover - only when run as a plain script
    from ratchet import (  # type: ignore[no-redef, import-not-found]  # the same module under its script-mode name
        BaselineEntry,
        BaselineFile,
        BaselineLayout,
        BeadIds,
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


def _split_python_lines(source: str) -> List[str]:
    """Split source on newline boundaries matching Python's ``tokenize``/``ast`` (not ``\\x0c``/Unicode breaks)."""
    return [line.rstrip("\r") for line in source.replace("\r\n", "\n").replace("\r", "\n").split("\n")]


def _docstring_spans(source: str, filename: str = "<unknown>") -> Dict[int, List[Tuple[int, int, int, int]]]:
    """Return docstring ``(start_line, start_byte, end_line, end_byte)`` spans indexed by start line."""
    tree = ast.parse(source, filename=filename)
    spans_by_line: Dict[int, List[Tuple[int, int, int, int]]] = defaultdict(list)
    definition_nodes = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
    for node in ast.walk(tree):
        if not isinstance(node, definition_nodes) or not node.body:
            continue
        first = node.body[0]
        if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
            value = first.value
            if value.end_lineno is None or value.end_col_offset is None:
                continue
            span = (value.lineno, value.col_offset, value.end_lineno, value.end_col_offset)
            for line_num in range(value.lineno, value.end_lineno + 1):
                spans_by_line[line_num].append(span)
    return spans_by_line


def _is_docstring_token(
    token: tokenize.TokenInfo,
    lines: Sequence[str],
    spans_by_line: Mapping[int, Sequence[Tuple[int, int, int, int]]],
) -> bool:
    """Return whether a string token lies inside one of the docstring spans of its module."""
    candidate_spans = spans_by_line.get(token.start[0])
    if not candidate_spans:
        return False
    start = (token.start[0], _byte_column(lines[token.start[0] - 1], token.start[1]))
    end = (token.end[0], _byte_column(lines[token.end[0] - 1], token.end[1]))
    return any(
        (span_start_line, span_start_col) <= start and end <= (span_end_line, span_end_col)
        for span_start_line, span_start_col, span_end_line, span_end_col in candidate_spans
    )


def count_code_lines(source: str, *, filename: str = "<unknown>") -> int:
    """Return the number of source lines that carry code, excluding blank lines, comments and docstrings.

    A line counts when it carries any token other than a comment, whitespace/newline, indentation or end marker.
    A multi-line string that is not a docstring counts on every line it spans, and a ``#`` inside any string still
    counts because the token is a string, not a comment. A line shared by a docstring and other code counts as code.

    Args:
        source: The Python source text.
        filename: Optional file name attached to ``SyntaxError`` messages.

    Returns:
        The number of lines of code.

    Raises:
        SyntaxError: If the source is not valid Python.
        tokenize.TokenError: If the source has an unclosed string or bracket.
    """
    normalised = source.replace("\r\n", "\n").replace("\r", "\n")
    lines = _split_python_lines(normalised)
    spans_by_line = _docstring_spans(normalised, filename=filename)
    code_lines: Set[int] = set()
    for token in tokenize.generate_tokens(io.StringIO(normalised).readline):
        if token.type in _IGNORED_TOKEN_TYPES:
            continue
        if token.type == tokenize.STRING and _is_docstring_token(token, lines, spans_by_line):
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
            "Today's Python files over 750 lines of code under hisim/, tests/ and scripts/, each with the owning bead or epic.",
            "Checked by tests/test_file_size.py and the config-attrs job of .github/workflows/quality.yml: a new file over the",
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
    def describe(finding: Finding, allowlist_label: str = ALLOWLIST_PATH) -> str:
        """Return the failure message of one finding: what was measured, what was allowed, and the remedy."""
        path = finding.key.fields[0]
        if finding.kind == FindingKind.NEW:
            return (
                f"NEW: {path} has {finding.measured_count} lines of code, over the limit of {MAX_CODE_LINES}.\n"
                f"  Remedy: split the file into smaller modules or a package; do not add it to {allowlist_label} without the owner's approval in review."
            )
        if finding.kind == FindingKind.GREW:
            return (
                f"GREW: {path} has {finding.measured_count} lines of code, but {allowlist_label} allows {finding.baseline_count} "
                f"(bead {finding.bead}).\n"
                "  Remedy: split the file instead of raising the allowlisted count."
            )
        if finding.kind == FindingKind.GONE:
            return (
                f"STALE: the entry for {path} in {allowlist_label} allows {finding.baseline_count} lines (bead {finding.bead}), "
                f"but the file is missing or has at most {MAX_CODE_LINES} lines of code.\n"
                f"  Remedy: delete the entry with python scripts/check_file_size.py --write-allowlist."
            )
        return (
            f"STALE: {path} has {finding.measured_count} lines of code, but {allowlist_label} allows {finding.baseline_count} "
            f"(bead {finding.bead}).\n"
            f"  Remedy: lower the entry to {finding.measured_count} with python scripts/check_file_size.py --write-allowlist."
        )


@dataclasses.dataclass(frozen=True)
class FileSizeCheck:
    """One run of the file-size check over a repository: the measured offenders, faults and parsed allowlist."""

    measured: Mapping[EntryKey, int]
    baseline: Mapping[EntryKey, BaselineEntry]
    baseline_text: str
    root: Optional[Path] = None
    allowlist_label: str = ALLOWLIST_PATH
    read_errors: Tuple[str, ...] = ()

    @staticmethod
    def repository_root() -> Path:
        """Return the repository root, found from this file, so the check works from any working directory."""
        return Path(__file__).resolve().parent.parent

    @staticmethod
    def tracked_python_files(root: Path) -> List[str]:
        """Return the tracked ``.py`` files under the scanned directories, relative to ``root`` and sorted.

        Uses ``git ls-files -z`` so non-ASCII paths are never C-quoted or skipped.

        Args:
            root: The repository root.

        Returns:
            The repository-relative paths with forward slashes.

        Raises:
            RuntimeError: If ``git ls-files`` fails (including its stderr in the message).
        """
        result = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z", "--", *SCANNED_DIRECTORIES],
            check=False,
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            detail = result.stderr.strip() or f"exit code {result.returncode}"
            raise RuntimeError(f"git ls-files failed in {root}: {detail}")
        return sorted(path for path in result.stdout.split("\x00") if path.endswith(".py"))

    @staticmethod
    def measure_with_errors(root: Path) -> Tuple[Dict[EntryKey, int], List[str]]:
        """Measure tracked Python files, reporting unreadable or syntactically invalid files as faults."""
        measured: Dict[EntryKey, int] = {}
        errors: List[str] = []
        for relative_path in FileSizeCheck.tracked_python_files(root):
            file_path = root / relative_path
            try:
                source = file_path.read_text(encoding="utf-8")
                count = count_code_lines(source, filename=relative_path)
            except (SyntaxError, tokenize.TokenError, UnicodeDecodeError, OSError) as error:
                errors.append(f"ERROR: {relative_path}: could not count code lines ({type(error).__name__}: {error})")
                continue
            if count > MAX_CODE_LINES:
                measured[FileSizeRatchet.key(relative_path)] = count
        return measured, errors

    @staticmethod
    def measure(root: Path) -> Dict[EntryKey, int]:
        """Return the code-line count of every tracked Python file over the limit, by baseline key."""
        measured, errors = FileSizeCheck.measure_with_errors(root)
        if errors:
            raise ValueError("\n".join(errors))
        return measured

    @staticmethod
    def resolve_allowlist_path(root: Path, allowlist_path: Optional[Path]) -> Path:
        """Resolve an explicit allowlist path relative to ``root`` when not absolute."""
        if allowlist_path is None:
            return root / ALLOWLIST_PATH
        return allowlist_path if allowlist_path.is_absolute() else root / allowlist_path

    @staticmethod
    def for_repository(root: Path, allowlist_path: Optional[Path] = None) -> "FileSizeCheck":
        """Read and measure one repository."""
        path = FileSizeCheck.resolve_allowlist_path(root, allowlist_path)
        try:
            label = path.relative_to(root).as_posix()
        except ValueError:
            label = str(path)
        baseline_text = path.read_text(encoding="utf-8")
        measured, read_errors = FileSizeCheck.measure_with_errors(root)
        return FileSizeCheck(
            measured=measured,
            baseline=BaselineFile.parse(baseline_text, FileSizeRatchet.LAYOUT),
            baseline_text=baseline_text,
            root=root,
            allowlist_label=label,
            read_errors=tuple(read_errors),
        )

    def problems(self) -> List[str]:
        """Return every failure message of the check; an empty list when the files and the allowlist agree."""
        problems: List[str] = list(self.read_errors)
        if BaselineFile.render(self.baseline, FileSizeRatchet.LAYOUT) != self.baseline_text:
            problems.append(
                f"{self.allowlist_label} is not in its canonical form (sorted, one entry per line); "
                "rewrite it with python scripts/check_file_size.py --write-allowlist."
            )
        if self.root is not None:
            beads_file = self.root / ".beads" / "issues.jsonl"
            if beads_file.is_file():
                for unknown_bead in Ratchet.unknown_beads(self.baseline, BeadIds.read(beads_file)):
                    problems.append(
                        f"UNKNOWN BEAD: {self.allowlist_label} references bead '{unknown_bead}', "
                        "which is not in .beads/issues.jsonl."
                    )
        problems += [
            FileSizeRatchet.describe(finding, self.allowlist_label)
            for finding in Ratchet.compare(self.measured, self.baseline)
        ]
        return problems


class FileSizeCli:
    """The command line: check the repository, prune the allowlist, or count given files."""

    @staticmethod
    def _run_count(paths: Sequence[Path]) -> int:
        """Print the code-line count of each given Python file; return 1 if any file fails."""
        exit_code = 0
        for path in paths:
            try:
                source = path.read_text(encoding="utf-8")
                count = count_code_lines(source, filename=str(path))
            except (SyntaxError, tokenize.TokenError, UnicodeDecodeError, OSError) as error:
                sys.stderr.write(f"ERROR: {path}: {type(error).__name__}: {error}\n")
                exit_code = 1
                continue
            sys.stdout.write(f"{count:5d} {path}\n")
        return exit_code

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
        parser.add_argument(
            "--count",
            nargs="+",
            type=Path,
            metavar="FILE",
            default=None,
            help="print the code-line count of one or more Python files and exit",
        )
        arguments = parser.parse_args(argv)
        if arguments.count is not None:
            return FileSizeCli._run_count(arguments.count)
        root: Path = arguments.root
        allowlist_path = FileSizeCheck.resolve_allowlist_path(root, arguments.allowlist)
        check = FileSizeCheck.for_repository(root, allowlist_path)
        if arguments.write_allowlist:
            pruned = Ratchet.pruned(check.baseline, check.measured)
            BaselineFile.write(allowlist_path, pruned, FileSizeRatchet.LAYOUT)
            removed = len(check.baseline) - len(pruned)
            lowered = sum(1 for key, entry in pruned.items() if entry.count < check.baseline[key].count)
            sys.stdout.write(f"{allowlist_path}: {removed} entries deleted, {lowered} lowered, {len(pruned)} left.\n")
            remaining = [
                FileSizeRatchet.describe(finding, check.allowlist_label)
                for finding in Ratchet.compare(check.measured, pruned)
                if finding.kind in (FindingKind.NEW, FindingKind.GREW)
            ]
            for problem in (*check.read_errors, *remaining):
                sys.stdout.write(problem + "\n\n")
            return 1 if (remaining or check.read_errors) else 0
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
