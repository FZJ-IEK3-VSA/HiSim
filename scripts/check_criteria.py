#!/usr/bin/env python3
"""Check that acceptance criteria of component records and their tests name each other.

A component record (``RECORD_<ClassName>.md`` beside a component module) lists its acceptance criteria in
section 6. Each criterion has a slug ``<component key>/<two-to-four-words>``; a test carries
``@pytest.mark.criterion("<key>/<words>")`` to prove it. This script checks both directions without importing
HiSim or running pytest, parsing records and tests as text and AST only::

    python scripts/check_criteria.py                         # check every record and test
    python scripts/check_criteria.py --root .                # the same on another repository root
    python scripts/check_criteria.py --list battery          # print a record's criteria and their tests

It fails with exit status 1, listing every fault with its file and line, when a marker names a slug that no record
declares, a covered criterion has no test, a missing or disputed criterion has a test, a missing or disputed
status names no open bead, a slug or key is malformed or repeated, a record's status line contradicts its
criteria, or a disputed criterion names a finding that has no row in section 7. Beads are read directly from
``.beads/issues.jsonl``; ``br`` is not needed.
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Set, Tuple

#: A criterion slug: a component key, a slash and two to four lowercase hyphenated words.
SLUG_PATTERN = re.compile(r"^[a-z][a-z0-9]*(-[a-z0-9]+)*/[a-z0-9]+(-[a-z0-9]+){1,3}$")
#: A component key as it stands in a record header and before the slash of every criterion slug.
KEY_PATTERN = re.compile(r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$")
#: A bead id, as the statuses of missing and disputed criteria name it.
BEAD_PATTERN = re.compile(r"hisim-[A-Za-z0-9][A-Za-z0-9._-]*")
#: A finding id of section 7.
FINDING_PATTERN = re.compile(r"\bF\d+\b")
#: A missing criterion status, naming its open bead.
MISSING_STATUS_PATTERN = re.compile(r"^missing\s*\(\s*(hisim-[A-Za-z0-9][A-Za-z0-9._-]*)\s*\)$")
#: A disputed criterion status, naming its finding and its open bead.
DISPUTED_STATUS_PATTERN = re.compile(
    r"^disputed\s*\(\s*(F\d+)\s*,\s*(hisim-[A-Za-z0-9][A-Za-z0-9._-]*)\s*\)$"
)
#: The one-line status of a component record.
STATUS_LINE_PATTERN = re.compile(r"^(draft|aligned|reviewed \(owner, \d{4}-\d{2}-\d{2}\))$")
#: The component key in the record's header line.
COMPONENT_KEY_PATTERN = re.compile(r"Component key:\s*`([^`]*)`")
#: The status value of a record's header line, also when the component key follows on the same line.
STATUS_VALUE_PATTERN = re.compile(r"Status:\s*(.*?)(?:\.\s*Component key:|$)")
#: Bead states that count as open for a missing or disputed criterion.
OPEN_BEAD_STATUSES = frozenset({"open", "in_progress"})


@dataclass(frozen=True)
class Fault:
    """One rule violation, at a file and line of the repository."""

    path: Path
    line: int
    message: str

    def render(self, root: Path) -> str:
        """Return the fault as ``<relative path>:<line>: <message>``."""
        try:
            location = self.path.relative_to(root).as_posix()
        except ValueError:
            location = str(self.path)
        return f"{location}:{self.line}: {self.message}"


@dataclass(frozen=True)
class Criterion:
    """One row of section 6 of a component record."""

    slug: str
    line: int
    status: str
    raw_status: str
    bead: Optional[str] = None
    finding: Optional[str] = None


@dataclass
class Record:
    """A parsed component record, reduced to its header, criteria and findings."""

    path: Path
    key: Optional[str]
    key_line: int
    status: Optional[str]
    status_line: int
    criteria: List[Criterion] = field(default_factory=list)
    findings: Set[str] = field(default_factory=set)


@dataclass(frozen=True)
class MarkerOccurrence:
    """A criterion marker call in a test file."""

    path: Path
    line: int
    slug: str


@dataclass
class MarkerScan:
    """The criterion markers found in the test files and the tests that carry each slug."""

    occurrences: List[MarkerOccurrence] = field(default_factory=list)
    tests_by_slug: Dict[str, Set[str]] = field(default_factory=dict)


class CriteriaCheck:
    """Checks component record criteria against test markers both ways, and lists a record's criteria."""

    #: The directory below the repository root that holds test files.
    TESTS_DIRECTORY = "tests"
    #: The file below the repository root that holds the bead database.
    BEADS_FILE = Path(".beads") / "issues.jsonl"

    @staticmethod
    def is_valid_slug(slug: str) -> bool:
        """Return whether a slug is a component key, a slash and two to four lowercase hyphenated words."""
        return SLUG_PATTERN.fullmatch(slug) is not None

    @staticmethod
    def resolve_root(root: Optional[Path]) -> Path:
        """Return the repository root to check: the argument, the current repository, or the script's repository."""
        if root is not None:
            return root.resolve()
        current = Path.cwd()
        if any((current / name).exists() for name in ("tests", "hisim", ".beads")):
            return current.resolve()
        return Path(__file__).resolve().parent.parent

    @staticmethod
    def _relative(path: Path, root: Path) -> str:
        """Return a path relative to the repository root in POSIX form, or the absolute path if it lies outside."""
        try:
            return path.relative_to(root).as_posix()
        except ValueError:
            return str(path)

    @staticmethod
    def _table_cells(line: str) -> List[str]:
        """Return the stripped cells of one Markdown table row, or an empty list for a non-row."""
        stripped = line.strip()
        if not stripped.startswith("|"):
            return []
        return [cell.strip() for cell in stripped.strip("|").split("|")]

    @staticmethod
    def _section_lines(lines: List[str], number: int) -> List[Tuple[int, str]]:
        """Return the numbered lines of section ``<number>`` up to the next level-two heading."""
        start_index: Optional[int] = None
        heading = re.compile(rf"^##\s+{number}\.\s")
        for index, line in enumerate(lines):
            if heading.match(line):
                start_index = index + 1
                break
        if start_index is None:
            return []
        section: List[Tuple[int, str]] = []
        for index in range(start_index, len(lines)):
            line = lines[index]
            if line.startswith("## "):
                break
            section.append((index + 1, line))
        return section

    @classmethod
    def _parse_findings(cls, lines: List[str]) -> Set[str]:
        """Return the finding ids (``F1``, ...) of the first column of section 7's table."""
        findings: Set[str] = set()
        for _, line in cls._section_lines(lines, 7):
            cells = cls._table_cells(line)
            if not cells:
                continue
            match = FINDING_PATTERN.search(cells[0])
            if match:
                findings.add(match.group(0))
        return findings

    @staticmethod
    def _parse_status(
        path: Path,
        line: int,
        slug: str,
        raw_status: str,
        faults: List[Fault],
    ) -> Optional[Tuple[str, Optional[str], Optional[str]]]:
        """Parse one criterion's status cell into kind, bead and finding, recording malformed statuses."""
        if raw_status == "covered":
            return ("covered", None, None)
        missing = MISSING_STATUS_PATTERN.fullmatch(raw_status)
        if missing:
            return ("missing", missing.group(1), None)
        disputed = DISPUTED_STATUS_PATTERN.fullmatch(raw_status)
        if disputed:
            return ("disputed", disputed.group(2), disputed.group(1))
        kind = raw_status.split(None, 1)[0].split("(", 1)[0].strip().lower() if raw_status else ""
        if kind == "missing":
            bead_match = BEAD_PATTERN.search(raw_status)
            if bead_match is None:
                faults.append(
                    Fault(path, line, f"criterion '{slug}' has status '{raw_status}' that names no bead")
                )
            else:
                faults.append(
                    Fault(
                        path,
                        line,
                        f"malformed status '{raw_status}' for criterion '{slug}'; expected 'missing (hisim-<bead>)'",
                    )
                )
            return ("missing", bead_match.group(0) if bead_match else None, None)
        if kind == "disputed":
            bead_match = BEAD_PATTERN.search(raw_status)
            finding_match = FINDING_PATTERN.search(raw_status)
            if bead_match is None:
                faults.append(
                    Fault(path, line, f"criterion '{slug}' has status '{raw_status}' that names no bead")
                )
            if finding_match is None:
                faults.append(
                    Fault(
                        path,
                        line,
                        f"malformed status '{raw_status}' for criterion '{slug}'; "
                        "expected 'disputed (F<n>, hisim-<bead>)'",
                    )
                )
            elif bead_match is not None:
                faults.append(
                    Fault(
                        path,
                        line,
                        f"malformed status '{raw_status}' for criterion '{slug}'; "
                        "expected 'disputed (F<n>, hisim-<bead>)'",
                    )
                )
            return (
                "disputed",
                bead_match.group(0) if bead_match else None,
                finding_match.group(0) if finding_match else None,
            )
        faults.append(
            Fault(
                path,
                line,
                f"malformed status '{raw_status}' for criterion '{slug}'; expected 'covered', "
                "'missing (hisim-<bead>)' or 'disputed (F<n>, hisim-<bead>)'",
            )
        )
        return None

    @classmethod
    def _parse_criteria(
        cls,
        path: Path,
        lines: List[str],
        record_key: Optional[str],
        faults: List[Fault],
    ) -> List[Criterion]:
        """Parse the criterion table of section 6, skipping its header, separator and placeholder row."""
        criteria: List[Criterion] = []
        seen_slugs: Dict[str, int] = {}
        for line_number, line in cls._section_lines(lines, 6):
            cells = cls._table_cells(line)
            if len(cells) < 3:
                continue
            slug_cell = cells[0]
            if not slug_cell or slug_cell.lower() == "slug":
                continue
            if set(slug_cell.replace(" ", "")) <= set("-:"):
                continue
            if "<" in slug_cell:
                continue
            slug = slug_cell.strip("`").strip()
            if not cls.is_valid_slug(slug):
                faults.append(
                    Fault(
                        path,
                        line_number,
                        f"malformed criterion slug '{slug}'; expected <key>/<two-to-four-lowercase-words>",
                    )
                )
                continue
            if record_key is not None and slug.split("/", 1)[0] != record_key:
                faults.append(
                    Fault(
                        path,
                        line_number,
                        f"criterion slug '{slug}' has key '{slug.split('/', 1)[0]}', "
                        f"but the record's component key is '{record_key}'",
                    )
                )
            if slug in seen_slugs:
                faults.append(
                    Fault(
                        path,
                        line_number,
                        f"duplicate criterion slug '{slug}' in this record (first on line {seen_slugs[slug]})",
                    )
                )
                continue
            seen_slugs[slug] = line_number
            raw_status = cells[2].strip().strip("`").strip()
            parsed = cls._parse_status(path, line_number, slug, raw_status, faults)
            if parsed is None:
                continue
            status_kind, bead, finding = parsed
            criteria.append(Criterion(slug, line_number, status_kind, raw_status, bead, finding))
        return criteria

    @classmethod
    def _parse_record(cls, path: Path, faults: List[Fault]) -> Record:
        """Parse one record's header, section 6 criteria and section 7 findings."""
        lines = path.read_text(encoding="utf-8").splitlines()
        header: List[Tuple[int, str]] = []
        for index, line in enumerate(lines, start=1):
            if line.startswith("## "):
                break
            header.append((index, line))

        key: Optional[str] = None
        key_line = 1
        for line_number, line in header:
            key_match = COMPONENT_KEY_PATTERN.search(line)
            if key_match is None:
                continue
            key_line = line_number
            raw_key = key_match.group(1)
            if KEY_PATTERN.fullmatch(raw_key):
                key = raw_key
            else:
                faults.append(
                    Fault(
                        path,
                        line_number,
                        f"malformed component key '{raw_key}'; expected lowercase words joined by hyphens",
                    )
                )
            break
        else:
            faults.append(Fault(path, 1, "missing 'Component key: `<key>`' in the record header"))

        status: Optional[str] = None
        status_line = 1
        for line_number, line in header:
            status_match = STATUS_VALUE_PATTERN.search(line)
            if status_match is None:
                continue
            status_line = line_number
            raw_status = status_match.group(1).strip().rstrip(".").strip()
            if STATUS_LINE_PATTERN.fullmatch(raw_status):
                status = raw_status
            else:
                faults.append(
                    Fault(
                        path,
                        line_number,
                        f"malformed status 'Status: {raw_status}'; expected 'draft', "
                        "'reviewed (owner, YYYY-MM-DD)' or 'aligned'",
                    )
                )
            break
        else:
            faults.append(Fault(path, 1, "missing 'Status:' line in the record header"))

        return Record(
            path=path,
            key=key,
            key_line=key_line,
            status=status,
            status_line=status_line,
            criteria=cls._parse_criteria(path, lines, key, faults),
            findings=cls._parse_findings(lines),
        )

    @classmethod
    def _load_records(cls, root: Path, faults: List[Fault]) -> List[Record]:
        """Return every ``hisim/**/RECORD_*.md`` record under the root, sorted by path."""
        hisim_directory = root / "hisim"
        if not hisim_directory.is_dir():
            return []
        records: List[Record] = []
        for path in sorted(hisim_directory.glob("**/RECORD_*.md")):
            if not path.is_file():
                continue
            records.append(cls._parse_record(path, faults))
        return records

    @classmethod
    def _load_open_beads(cls, root: Path) -> Set[str]:
        """Return the ids of beads whose status is open (or in progress) in ``.beads/issues.jsonl``."""
        path = root / cls.BEADS_FILE
        if not path.is_file():
            return set()
        open_ids: Set[str] = set()
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(row, dict):
                continue
            bead_id = row.get("id")
            if isinstance(bead_id, str) and row.get("status") in OPEN_BEAD_STATUSES:
                open_ids.add(bead_id)
        return open_ids

    @staticmethod
    def _is_criterion_call(call: ast.Call) -> bool:
        """Return whether a call is ``pytest.mark.criterion(...)`` or ``mark.criterion(...)``."""
        function = call.func
        if not isinstance(function, ast.Attribute) or function.attr != "criterion":
            return False
        owner = function.value
        if isinstance(owner, ast.Name):
            return owner.id == "mark"
        return isinstance(owner, ast.Attribute) and owner.attr == "mark"

    @classmethod
    def _criterion_calls(cls, expression: ast.AST) -> List[ast.Call]:
        """Return the criterion marker calls in an expression, including a list or tuple of markers."""
        if isinstance(expression, ast.Call) and cls._is_criterion_call(expression):
            return [expression]
        if isinstance(expression, (ast.List, ast.Tuple, ast.Set)):
            calls: List[ast.Call] = []
            for element in expression.elts:
                calls.extend(cls._criterion_calls(element))
            return calls
        return []

    @classmethod
    def _marker_slug(cls, call: ast.Call, path: Path, faults: List[Fault]) -> Optional[str]:
        """Return the string-literal slug of a criterion marker call, recording a malformed call."""
        if call.keywords or len(call.args) != 1:
            faults.append(
                Fault(
                    path,
                    call.lineno,
                    "malformed criterion marker: expected one string-literal slug argument",
                )
            )
            return None
        argument = call.args[0]
        if not (isinstance(argument, ast.Constant) and isinstance(argument.value, str)):
            faults.append(
                Fault(
                    path,
                    call.lineno,
                    "malformed criterion slug: the marker argument must be a string literal, not built at run time",
                )
            )
            return None
        slug = argument.value
        if not SLUG_PATTERN.fullmatch(slug):
            faults.append(
                Fault(
                    path,
                    call.lineno,
                    f"malformed criterion slug '{slug}'; expected <key>/<two-to-four-lowercase-words>",
                )
            )
            return None
        return slug

    @classmethod
    def _resolve_marker_expressions(
        cls,
        expressions: Sequence[ast.AST],
        path: Path,
        faults: List[Fault],
    ) -> List[Tuple[int, str]]:
        """Return the line and slug of each valid criterion marker in the given expressions."""
        marks: List[Tuple[int, str]] = []
        for expression in expressions:
            for call in cls._criterion_calls(expression):
                slug = cls._marker_slug(call, path, faults)
                if slug is not None:
                    marks.append((call.lineno, slug))
        return marks

    @staticmethod
    def _pytestmark_values(statements: Sequence[ast.stmt]) -> List[ast.AST]:
        """Return the values assigned to ``pytestmark`` at the given scope."""
        values: List[ast.AST] = []
        for statement in statements:
            if isinstance(statement, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id == "pytestmark" for target in statement.targets
            ):
                values.append(statement.value)
            elif (
                isinstance(statement, ast.AnnAssign)
                and isinstance(statement.target, ast.Name)
                and statement.target.id == "pytestmark"
                and statement.value is not None
            ):
                values.append(statement.value)
        return values

    @staticmethod
    def _add_test_markers(
        node_id: str,
        marks: Sequence[Tuple[int, str]],
        tests_by_slug: Dict[str, Set[str]],
    ) -> None:
        """Record a test against every slug it carries, ignoring duplicate slugs on one test."""
        for slug in dict.fromkeys(slug for _, slug in marks):
            tests_by_slug.setdefault(slug, set()).add(node_id)

    @classmethod
    def _scan_test_file(
        cls,
        path: Path,
        root: Path,
        faults: List[Fault],
        scan: MarkerScan,
    ) -> None:
        """Scan one test file for criterion markers on tests, classes and module-level ``pytestmark``."""
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except (SyntaxError, UnicodeDecodeError, OSError) as error:
            line = int(getattr(error, "lineno", 1) or 1)
            faults.append(Fault(path, line, f"cannot parse test file: {error}"))
            return
        relative = cls._relative(path, root)
        module_marks = cls._resolve_marker_expressions(cls._pytestmark_values(tree.body), path, faults)
        for line, slug in module_marks:
            scan.occurrences.append(MarkerOccurrence(path, line, slug))
        for statement in tree.body:
            if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)) and statement.name.startswith("test"):
                own_marks = cls._resolve_marker_expressions(statement.decorator_list, path, faults)
                for line, slug in own_marks:
                    scan.occurrences.append(MarkerOccurrence(path, line, slug))
                node_id = f"{relative}::{statement.name}"
                cls._add_test_markers(node_id, [*module_marks, *own_marks], scan.tests_by_slug)
            elif isinstance(statement, ast.ClassDef) and statement.name.startswith("Test"):
                class_marks = cls._resolve_marker_expressions(statement.decorator_list, path, faults)
                class_marks += cls._resolve_marker_expressions(cls._pytestmark_values(statement.body), path, faults)
                for line, slug in class_marks:
                    scan.occurrences.append(MarkerOccurrence(path, line, slug))
                for member in statement.body:
                    if not (
                        isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)) and member.name.startswith("test")
                    ):
                        continue
                    method_marks = cls._resolve_marker_expressions(member.decorator_list, path, faults)
                    for line, slug in method_marks:
                        scan.occurrences.append(MarkerOccurrence(path, line, slug))
                    node_id = f"{relative}::{statement.name}::{member.name}"
                    cls._add_test_markers(
                        node_id,
                        [*module_marks, *class_marks, *method_marks],
                        scan.tests_by_slug,
                    )

    @classmethod
    def _scan_tests(cls, root: Path, faults: List[Fault]) -> MarkerScan:
        """Scan every Python file under ``tests/`` for criterion markers, without importing HiSim."""
        scan = MarkerScan()
        tests_directory = root / cls.TESTS_DIRECTORY
        if not tests_directory.is_dir():
            return scan
        for path in sorted(tests_directory.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            cls._scan_test_file(path, root, faults, scan)
        return scan

    @classmethod
    def check(cls, root: Path) -> List[Fault]:
        """Return every fault of the component records and criterion markers under ``root``, sorted by location."""
        root = root.resolve()
        faults: List[Fault] = []
        records = cls._load_records(root, faults)

        seen_keys: Dict[str, Tuple[Path, int]] = {}
        for record in records:
            if record.key is None:
                continue
            if record.key in seen_keys:
                first_path, first_line = seen_keys[record.key]
                faults.append(
                    Fault(
                        record.path,
                        record.key_line,
                        f"component key '{record.key}' is already stated by "
                        f"{cls._relative(first_path, root)}:{first_line}",
                    )
                )
            else:
                seen_keys[record.key] = (record.path, record.key_line)

        scan = cls._scan_tests(root, faults)
        criterion_by_slug: Dict[str, Criterion] = {}
        for record in records:
            for criterion in record.criteria:
                criterion_by_slug.setdefault(criterion.slug, criterion)

        for occurrence in scan.occurrences:
            if occurrence.slug not in criterion_by_slug:
                faults.append(
                    Fault(
                        occurrence.path,
                        occurrence.line,
                        f"criterion slug '{occurrence.slug}' on a test is in no component record",
                    )
                )

        open_beads = cls._load_open_beads(root)
        for record in records:
            for criterion in record.criteria:
                tests = sorted(scan.tests_by_slug.get(criterion.slug, set()))
                if criterion.status == "covered" and not tests:
                    faults.append(
                        Fault(
                            record.path,
                            criterion.line,
                            f"criterion '{criterion.slug}' is covered but no test carries its slug",
                        )
                    )
                if criterion.status in ("missing", "disputed") and tests:
                    faults.append(
                        Fault(
                            record.path,
                            criterion.line,
                            f"criterion '{criterion.slug}' is {criterion.status} "
                            f"but tests carry its slug: {', '.join(tests)}",
                        )
                    )
                if (
                    criterion.status in ("missing", "disputed")
                    and criterion.bead is not None
                    and criterion.bead not in open_beads
                ):
                    faults.append(
                        Fault(
                            record.path,
                            criterion.line,
                            f"criterion '{criterion.slug}' names bead '{criterion.bead}', "
                            "which is not open in .beads/issues.jsonl",
                        )
                    )
                if (
                    criterion.status == "disputed"
                    and criterion.finding is not None
                    and criterion.finding not in record.findings
                ):
                    faults.append(
                        Fault(
                            record.path,
                            criterion.line,
                            f"criterion '{criterion.slug}' names finding '{criterion.finding}', "
                            "which has no row in section 7",
                        )
                    )

            if record.status == "aligned":
                contradicted = [
                    criterion.slug
                    for criterion in record.criteria
                    if criterion.status in ("missing", "disputed")
                ]
                if contradicted:
                    faults.append(
                        Fault(
                            record.path,
                            record.status_line,
                            "status 'aligned' contradicts missing or disputed criteria: " + ", ".join(contradicted),
                        )
                    )
            if record.status is not None and record.status.startswith("reviewed"):
                without_bead = [
                    criterion.slug
                    for criterion in record.criteria
                    if criterion.status == "disputed" and criterion.bead is None
                ]
                if without_bead:
                    faults.append(
                        Fault(
                            record.path,
                            record.status_line,
                            f"status '{record.status}' requires every disputed criterion to name a bead: "
                            + ", ".join(without_bead),
                        )
                    )

        faults.sort(key=lambda fault: (cls._relative(fault.path, root), fault.line, fault.message))
        return faults

    @classmethod
    def list_criteria(cls, root: Path, key: str) -> List[str]:
        """Return one line per criterion of the record with ``key``, with its status and the tests carrying its slug."""
        root = root.resolve()
        faults: List[Fault] = []
        records = cls._load_records(root, faults)
        scan = cls._scan_tests(root, faults)
        lines: List[str] = []
        for record in records:
            if record.key != key:
                continue
            for criterion in record.criteria:
                tests = sorted(scan.tests_by_slug.get(criterion.slug, set()))
                tests_text = ", ".join(tests) if tests else "(no tests)"
                lines.append(f"{criterion.slug}  [{criterion.raw_status}]  {tests_text}")
        return lines

    @classmethod
    def main(cls, argv: Optional[Sequence[str]] = None) -> int:
        """Run the checker or the ``--list`` mode from command-line arguments and return the exit status."""
        parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
        parser.add_argument(
            "--root",
            type=Path,
            default=None,
            help="repository root to check (default: current repository, else this script's repository)",
        )
        parser.add_argument(
            "--list",
            dest="list_key",
            metavar="KEY",
            default=None,
            help="print a record's criteria, statuses and the tests carrying each slug",
        )
        args = parser.parse_args(argv)
        root = cls.resolve_root(args.root)
        if args.list_key is not None:
            lines = cls.list_criteria(root, args.list_key)
            if not lines:
                print(f"No criteria found for component key '{args.list_key}' under {root}.", file=sys.stderr)
                return 1
            for line in lines:
                print(line)
            return 0
        faults = cls.check(root)
        if faults:
            for fault in faults:
                print(fault.render(root))
            print(
                f"\n{len(faults)} component-criteria fault(s) found. "
                "See roadmap/templates/component_record_template.md for the rules.",
                file=sys.stderr,
            )
            return 1
        print("OK: every criterion slug matches its tests and record.")
        return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Run the component-criteria check and return the process exit status."""
    return CriteriaCheck.main(argv)


if __name__ == "__main__":
    sys.exit(main())
