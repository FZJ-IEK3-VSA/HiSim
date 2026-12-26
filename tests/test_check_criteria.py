"""The criteria check refuses every mismatch between a component record's criteria and the tests carrying their slugs.

``scripts/check_criteria.py`` parses component records and test markers without importing HiSim. Most tests build
a small throwaway repository under ``tmp_path``: one clean tree proves the rule, and one deliberate fault proves
the refusal names the file and line and disappears when the fault is removed. ``TestRepository`` checks the real
repository as the CI step and the base test do.
"""

from __future__ import annotations

import configparser
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Dict, Optional, Sequence, Tuple

import pytest

from scripts.check_criteria import CriteriaCheck

pytestmark = pytest.mark.base

REPO_ROOT: Path = Path(__file__).resolve().parent.parent
SCRIPTS_DIR: Path = REPO_ROOT / "scripts"


def line_of(path: Path, needle: str) -> int:
    """Return the one-based line number of the first line of ``path`` containing ``needle``."""
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if needle in line:
            return number
    raise AssertionError(f"'{needle}' not found in {path}")


class Tree:
    """A throwaway repository with component records, tests and a bead database."""

    def __init__(self, root: Path) -> None:
        """Starts with an empty root and no beads."""
        self.root = root
        self.beads: Dict[str, str] = {}

    def add_bead(self, bead_id: str, status: str = "open") -> "Tree":
        """Add or replace a bead in ``.beads/issues.jsonl`` and return this tree."""
        self.beads[bead_id] = status
        beads_path = self.root / ".beads" / "issues.jsonl"
        beads_path.parent.mkdir(parents=True, exist_ok=True)
        beads_path.write_text(
            "".join(
                json.dumps({"id": bead_id, "status": status}) + "\n"
                for bead_id, status in sorted(self.beads.items())
            ),
            encoding="utf-8",
        )
        return self

    def write_test(self, source: str, relative: str = "tests/test_battery.py") -> Path:
        """Write a test module and return its path."""
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
        return path

    def write_record(
        self,
        *,
        name: str = "Battery",
        key: str = "battery",
        status: str = "draft",
        rows: Sequence[Tuple[str, str]] = (),
        findings: Sequence[str] = (),
    ) -> Path:
        """Write a record with one criterion row per ``(slug, status)`` pair and return its path."""
        path = self.root / f"hisim/components/RECORD_{name}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        criterion_rows = "\n".join(f"| `{slug}` | The rule holds. | {row_status} |" for slug, row_status in rows)
        finding_rows = "\n".join(
            f"| {finding} | `path`, `Class.method` | What was found. | bug | Fix it. | hisim-example-bead |"
            for finding in findings
        )
        text = (
            f"# Component record: {name}\n\n"
            f"Status: {status}. Component key: `{key}` (the prefix of its criteria slugs).\n"
            f"Class: `hisim.components.{name.lower()}.{name}`. Kind: physics.\n"
            f"Tests: `tests/test_{name.lower()}.py`. Epic: hisim-example.\n\n"
            "## 6. Acceptance criteria\n\n"
            "| Slug | Criterion | Status |\n"
            "|---|---|---|\n"
            f"{criterion_rows}\n\n"
            "## 7. Open findings\n\n"
            "| F | Where | What | Kind | Proposal | Bead |\n"
            "|---|---|---|---|---|---|\n"
            f"{finding_rows}\n"
        )
        path.write_text(text, encoding="utf-8")
        return path


def covered_tree(root: Path, slug: str = "battery/never-below-empty") -> Tuple[Tree, Path, Path]:
    """Return a clean tree with one covered criterion, its marked test, and both paths."""
    tree = Tree(root)
    record = tree.write_record(rows=[(slug, "covered")])
    test = tree.write_test(
        "import pytest\n\n\n"
        "@pytest.mark.base\n"
        f'@pytest.mark.criterion("{slug}")\n'
        "def test_the_rule():\n"
        "    pass\n"
    )
    return tree, record, test


class TestRepository:
    """The real repository passes, declares the marker, and the script runs without importing HiSim."""

    def test_the_repository_has_no_criteria_faults(self) -> None:
        """A stale record or a marker without a record would fail the CI step and this base test."""
        assert not CriteriaCheck.check(REPO_ROOT)

    def test_pytest_ini_declares_the_criterion_marker(self) -> None:
        """Without the declaration in pytest.ini, --strict-markers refuses every @pytest.mark.criterion test."""
        ini = configparser.ConfigParser(interpolation=None)
        ini.read(REPO_ROOT / "pytest.ini", encoding="utf-8")
        declared = {line.split(":", 1)[0].split("(", 1)[0].strip() for line in ini["pytest"]["markers"].strip().splitlines()}
        assert "criterion" in declared

    def test_resolve_root_defaults_to_repository_root_regardless_of_cwd(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """Running from an unrelated directory with a tests/ folder still resolves to this script's repository."""
        (tmp_path / "tests").mkdir()
        monkeypatch.chdir(tmp_path)
        assert CriteriaCheck.resolve_root(None) == REPO_ROOT.resolve()

    def test_the_script_runs_without_importing_hisim(self, tmp_path: Path) -> None:
        """Importing HiSim would make the CI check depend on the package and its heavy dependencies."""
        tree, _, _ = covered_tree(tmp_path)
        code = (
            "import sys\n"
            f"sys.path.insert(0, {str(SCRIPTS_DIR)!r})\n"
            "import check_criteria\n"
            f"status = check_criteria.CriteriaCheck.main(['--root', {str(tree.root)!r}])\n"
            "assert status == 0, status\n"
            "assert 'hisim' not in sys.modules, 'hisim was imported by the criteria check'\n"
        )
        environment = {key: value for key, value in os.environ.items() if not key.startswith("PYTEST_")}
        environment.pop("PYTHONPATH", None)
        completed = subprocess.run(
            [sys.executable, "-c", code],
            cwd=tree.root,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )
        assert completed.returncode == 0, completed.stdout + completed.stderr


class TestCleanTrees:
    """A repository without records, a placeholder row, and markers on tests, classes and pytestmark pass."""

    def test_a_repository_without_records_passes(self, tmp_path: Path) -> None:
        """Most tests run before any component record exists; a repository without records passes."""
        (tmp_path / "hisim").mkdir()
        (tmp_path / "tests").mkdir()
        assert not CriteriaCheck.check(tmp_path)

    def test_one_covered_criterion_with_its_test_passes(self, tmp_path: Path) -> None:
        """The clean tree is the counterexample that each fault test removes its fault from."""
        tree, _, _ = covered_tree(tmp_path)

        assert not CriteriaCheck.check(tree.root)

    def test_a_placeholder_criterion_row_is_skipped(self, tmp_path: Path) -> None:
        """A fresh record copies the template's placeholder row, which names no real criterion yet."""
        tree = Tree(tmp_path)
        tree.write_record(rows=[("<key>/<two-to-four-words>", "covered / missing (hisim-<bead>) / disputed (F<n>, hisim-<bead>)")])

        assert not CriteriaCheck.check(tree.root)

    def test_a_marker_on_a_class_counts_for_its_methods(self, tmp_path: Path) -> None:
        """A class-level criterion marker applies to every test method of the class, as pytest defines it."""
        tree = Tree(tmp_path)
        tree.write_record(rows=[("battery/class-rule", "covered")])
        tree.write_test(
            "import pytest\n\n\n"
            "@pytest.mark.base\n"
            '@pytest.mark.criterion("battery/class-rule")\n'
            "class TestBattery:\n"
            "    def test_the_rule(self):\n"
            "        pass\n"
        )

        assert not CriteriaCheck.check(tree.root)
        assert "tests/test_battery.py::TestBattery::test_the_rule" in CriteriaCheck.list_criteria(tree.root, "battery")[0]

    def test_a_module_pytestmark_counts(self, tmp_path: Path) -> None:
        """A module-level ``pytestmark`` applies to every test function of the module."""
        tree = Tree(tmp_path)
        tree.write_record(rows=[("battery/module-rule", "covered")])
        tree.write_test(
            "import pytest\n\n"
            'pytestmark = [pytest.mark.base, pytest.mark.criterion("battery/module-rule")]\n\n\n'
            "def test_the_rule():\n"
            "    pass\n"
        )

        assert not CriteriaCheck.check(tree.root)
        assert "tests/test_battery.py::test_the_rule" in CriteriaCheck.list_criteria(tree.root, "battery")[0]

    def test_one_test_can_prove_two_criteria(self, tmp_path: Path) -> None:
        """A test may carry several criterion markers and counts for each slug."""
        tree = Tree(tmp_path)
        tree.write_record(rows=[("battery/first-rule", "covered"), ("battery/second-rule", "covered")])
        tree.write_test(
            "import pytest\n\n\n"
            "@pytest.mark.base\n"
            '@pytest.mark.criterion("battery/first-rule")\n'
            '@pytest.mark.criterion("battery/second-rule")\n'
            "def test_both_rules():\n"
            "    pass\n"
        )

        assert not CriteriaCheck.check(tree.root)
        lines = CriteriaCheck.list_criteria(tree.root, "battery")
        assert len(lines) == 2
        assert all("tests/test_battery.py::test_both_rules" in line for line in lines)

    def test_list_main_prints_the_criteria_and_their_tests(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """--list names each slug, its status and the test node ids that carry it."""
        tree, _, _ = covered_tree(tmp_path)

        status = CriteriaCheck.main(["--root", str(tree.root), "--list", "battery"])

        output = capsys.readouterr().out
        assert status == 0
        assert "battery/never-below-empty" in output
        assert "[covered]" in output
        assert "tests/test_battery.py::test_the_rule" in output

    @pytest.mark.parametrize(
        "slug",
        [
            "battery/never-empty",
            "battery/never-below-empty",
            "battery/never-below-empty-again",
        ],
    )
    def test_the_slug_pattern_accepts_two_three_and_four_words(self, tmp_path: Path, slug: str) -> None:
        """The slug form is two to four words; refusing any of these would block a valid criterion."""
        tree, _, _ = covered_tree(tmp_path, slug=slug)

        assert CriteriaCheck.is_valid_slug(slug)
        assert not CriteriaCheck.check(tree.root)

    @pytest.mark.parametrize(
        "slug",
        [
            "battery/empty",
            "battery/one-two-three-four-five",
            "Battery/never-empty",
        ],
    )
    def test_the_slug_pattern_refuses_one_five_words_and_bad_case(self, tmp_path: Path, slug: str) -> None:
        """One-word and five-word slugs or an uppercase key are malformed and refused by the check."""
        tree = Tree(tmp_path)
        record = tree.write_record(rows=[(slug, "covered")])

        assert not CriteriaCheck.is_valid_slug(slug)
        faults = CriteriaCheck.check(tree.root)
        assert any(fault.line == line_of(record, slug) and "malformed criterion slug" in fault.message for fault in faults)


class TestTestSideFaults:
    """A marker without a record, a duplicate, or a slug built at run time is refused at the test file and line."""

    def test_a_slug_on_a_test_that_no_record_has_is_refused(self, tmp_path: Path) -> None:
        """A test proving a criterion that no record states would silently test an undocumented rule."""
        tree, _, _ = covered_tree(tmp_path)
        extra = tree.write_test(
            "import pytest\n\n\n"
            "@pytest.mark.base\n"
            '@pytest.mark.criterion("battery/ghost-rule")\n'
            "def test_ghost():\n"
            "    pass\n",
            relative="tests/test_ghost.py",
        )
        expected_line = line_of(extra, "criterion")

        faults = CriteriaCheck.check(tree.root)

        assert any(
            fault.path.resolve() == extra.resolve()
            and fault.line == expected_line
            and "in no component record" in fault.message
            for fault in faults
        )
        extra.unlink()
        assert not CriteriaCheck.check(tree.root)

    def test_a_slug_built_at_run_time_is_refused(self, tmp_path: Path) -> None:
        """A computed slug cannot be checked for its record membership, so the marker must use a literal."""
        tree, _, _ = covered_tree(tmp_path)
        extra = tree.write_test(
            "import pytest\n\n\n"
            'SLUG = "battery/ghost-rule"\n\n\n'
            "@pytest.mark.base\n"
            "@pytest.mark.criterion(SLUG)\n"
            "def test_ghost():\n"
            "    pass\n",
            relative="tests/test_dynamic.py",
        )
        expected_line = line_of(extra, "criterion(SLUG)")

        faults = CriteriaCheck.check(tree.root)

        assert any(
            fault.path.resolve() == extra.resolve()
            and fault.line == expected_line
            and "malformed criterion slug" in fault.message
            for fault in faults
        )
        extra.unlink()
        assert not CriteriaCheck.check(tree.root)

    def test_a_malformed_marker_slug_is_refused(self, tmp_path: Path) -> None:
        """A marker whose slug has one word or an uppercase key is malformed even when a record has it."""
        tree = Tree(tmp_path)
        tree.write_record(rows=[("battery/empty", "covered")])
        test = tree.write_test(
            "import pytest\n\n\n"
            "@pytest.mark.base\n"
            '@pytest.mark.criterion("battery/empty")\n'
            "def test_rule():\n"
            "    pass\n"
        )
        expected_line = line_of(test, "criterion")

        faults = CriteriaCheck.check(tree.root)

        assert any(
            fault.path.resolve() == test.resolve()
            and fault.line == expected_line
            and "malformed criterion slug" in fault.message
            for fault in faults
        )


class TestCriterionSideFaults:
    """Covered, missing and disputed criteria must agree with their tests, beads and findings."""

    def test_a_covered_criterion_without_a_test_is_refused(self, tmp_path: Path) -> None:
        """A covered criterion without a test claims proof that does not exist."""
        tree, record, test = covered_tree(tmp_path)
        clean_source = test.read_text(encoding="utf-8")
        test.write_text("import pytest\n\n\n@pytest.mark.base\ndef test_the_rule():\n    pass\n", encoding="utf-8")
        expected_line = line_of(record, "battery/never-below-empty")

        faults = CriteriaCheck.check(tree.root)

        assert any(
            fault.path.resolve() == record.resolve()
            and fault.line == expected_line
            and "covered but no test" in fault.message
            for fault in faults
        )
        test.write_text(clean_source, encoding="utf-8")
        assert not CriteriaCheck.check(tree.root)

    def test_a_missing_criterion_with_a_test_is_refused(self, tmp_path: Path) -> None:
        """A missing criterion with a test means either the status is stale or the test should not exist."""
        tree = Tree(tmp_path)
        tree.add_bead("hisim-test-bead", "open")
        record = tree.write_record(rows=[("battery/not-covered", "missing (hisim-test-bead)")])
        test = tree.write_test(
            "import pytest\n\n\n"
            "@pytest.mark.base\n"
            '@pytest.mark.criterion("battery/not-covered")\n'
            "def test_rule():\n"
            "    pass\n"
        )
        expected_line = line_of(record, "battery/not-covered")

        faults = CriteriaCheck.check(tree.root)

        assert any(
            fault.path.resolve() == record.resolve()
            and fault.line == expected_line
            and "is missing but tests carry" in fault.message
            for fault in faults
        )
        test.unlink()
        assert not CriteriaCheck.check(tree.root)

    def test_a_disputed_criterion_with_a_test_is_refused(self, tmp_path: Path) -> None:
        """Pinning disputed behaviour with a test would make a suspected bug intended by the back door."""
        tree = Tree(tmp_path)
        tree.add_bead("hisim-test-bead", "open")
        record = tree.write_record(
            rows=[("battery/disputed-rule", "disputed (F1, hisim-test-bead)")],
            findings=["F1"],
        )
        test = tree.write_test(
            "import pytest\n\n\n"
            "@pytest.mark.base\n"
            '@pytest.mark.criterion("battery/disputed-rule")\n'
            "def test_rule():\n"
            "    pass\n"
        )
        expected_line = line_of(record, "battery/disputed-rule")

        faults = CriteriaCheck.check(tree.root)

        assert any(
            fault.path.resolve() == record.resolve()
            and fault.line == expected_line
            and "is disputed but tests carry" in fault.message
            for fault in faults
        )
        test.unlink()
        assert not CriteriaCheck.check(tree.root)

    @pytest.mark.parametrize(
        ("bead_status", "expect_fault"),
        [("open", False), ("closed", True), (None, True)],
    )
    def test_a_missing_status_must_name_an_open_bead(
        self, tmp_path: Path, bead_status: Optional[str], expect_fault: bool
    ) -> None:
        """A missing criterion waits on an open bead; a closed or absent bead leaves the gap unowned."""
        tree = Tree(tmp_path)
        if bead_status is not None:
            tree.add_bead("hisim-test-bead", bead_status)
        record = tree.write_record(rows=[("battery/not-covered", "missing (hisim-test-bead)")])
        expected_line = line_of(record, "battery/not-covered")

        faults = CriteriaCheck.check(tree.root)

        finding_faults = [
            fault
            for fault in faults
            if fault.path.resolve() == record.resolve()
            and fault.line == expected_line
            and "not open" in fault.message
        ]
        assert bool(finding_faults) is expect_fault

    def test_a_status_that_names_no_bead_is_refused(self, tmp_path: Path) -> None:
        """A bare 'missing' status gives no bead to own the unwritten test."""
        tree = Tree(tmp_path)
        record = tree.write_record(rows=[("battery/not-covered", "missing")])
        expected_line = line_of(record, "battery/not-covered")

        faults = CriteriaCheck.check(tree.root)

        assert any(
            fault.path.resolve() == record.resolve()
            and fault.line == expected_line
            and "names no bead" in fault.message
            for fault in faults
        )

    def test_a_disputed_criterion_naming_a_finding_without_a_row_is_refused(self, tmp_path: Path) -> None:
        """A disputed criterion must point to the finding that questions its behaviour in section 7."""
        tree = Tree(tmp_path)
        tree.add_bead("hisim-test-bead", "open")
        record = tree.write_record(rows=[("battery/disputed-rule", "disputed (F1, hisim-test-bead)")])
        expected_line = line_of(record, "battery/disputed-rule")

        faults = CriteriaCheck.check(tree.root)

        assert any(
            fault.path.resolve() == record.resolve()
            and fault.line == expected_line
            and "has no row in section 7" in fault.message
            for fault in faults
        )
        tree.write_record(
            rows=[("battery/disputed-rule", "disputed (F1, hisim-test-bead)")],
            findings=["F1"],
        )
        assert not CriteriaCheck.check(tree.root)


class TestRecordShapeFaults:
    """Malformed and duplicate slugs or keys and a status line that contradicts the criteria are refused."""

    def test_a_duplicate_slug_in_one_record_is_refused(self, tmp_path: Path) -> None:
        """Two rows with one slug would promise two different criteria under one test marker."""
        tree = Tree(tmp_path)
        record = tree.write_record(rows=[("battery/the-rule", "covered"), ("battery/the-rule", "covered")])
        tree.write_test(
            "import pytest\n\n\n"
            "@pytest.mark.base\n"
            '@pytest.mark.criterion("battery/the-rule")\n'
            "def test_rule():\n"
            "    pass\n"
        )
        expected_line = [number for number, line in enumerate(record.read_text(encoding="utf-8").splitlines(), 1) if "battery/the-rule" in line][1]

        faults = CriteriaCheck.check(tree.root)

        assert any(
            fault.path.resolve() == record.resolve()
            and fault.line == expected_line
            and "duplicate criterion slug" in fault.message
            for fault in faults
        )
        tree.write_record(rows=[("battery/the-rule", "covered")])
        assert not CriteriaCheck.check(tree.root)

    def test_a_slug_whose_key_is_not_the_records_key_is_refused(self, tmp_path: Path) -> None:
        """A slug must start with its own record's component key, not another component's."""
        tree = Tree(tmp_path)
        record = tree.write_record(rows=[("heat-pump/the-rule", "covered")])
        test = tree.write_test(
            "import pytest\n\n\n"
            "@pytest.mark.base\n"
            '@pytest.mark.criterion("heat-pump/the-rule")\n'
            "def test_rule():\n"
            "    pass\n"
        )
        expected_line = line_of(record, "heat-pump/the-rule")

        faults = CriteriaCheck.check(tree.root)

        assert any(
            fault.path.resolve() == record.resolve()
            and fault.line == expected_line
            and "has key 'heat-pump'" in fault.message
            for fault in faults
        )
        record.write_text(record.read_text(encoding="utf-8").replace("heat-pump/the-rule", "battery/the-rule"), encoding="utf-8")
        test.write_text(test.read_text(encoding="utf-8").replace("heat-pump/the-rule", "battery/the-rule"), encoding="utf-8")
        assert not CriteriaCheck.check(tree.root)

    def test_a_malformed_component_key_is_refused(self, tmp_path: Path) -> None:
        """A key with uppercase letters or an underscore cannot prefix valid slugs."""
        tree = Tree(tmp_path)
        record = tree.write_record(key="Battery", rows=[])

        faults = CriteriaCheck.check(tree.root)

        assert any(
            fault.path.resolve() == record.resolve()
            and fault.line == line_of(record, "Component key:")
            and "malformed component key" in fault.message
            for fault in faults
        )

    def test_two_records_with_the_same_component_key_are_refused(self, tmp_path: Path) -> None:
        """Two records with one key would make test markers ambiguous between their criteria."""
        tree = Tree(tmp_path)
        first = tree.write_record(name="Battery", key="battery")
        second = tree.write_record(name="BatteryCopy", key="battery")
        expected_line = line_of(second, "Component key:")

        faults = CriteriaCheck.check(tree.root)

        assert any(
            fault.path.resolve() == second.resolve()
            and fault.line == expected_line
            and "already stated by" in fault.message
            and first.name in fault.message
            for fault in faults
        )
        second.unlink()
        assert not CriteriaCheck.check(tree.root)

    def test_an_aligned_record_with_a_missing_criterion_is_refused(self, tmp_path: Path) -> None:
        """'aligned' promises every rule has a test carrying its slug, so a missing criterion contradicts it."""
        tree = Tree(tmp_path)
        tree.add_bead("hisim-test-bead", "open")
        record = tree.write_record(
            status="aligned",
            rows=[("battery/not-covered", "missing (hisim-test-bead)")],
        )
        expected_line = line_of(record, "Status:")

        faults = CriteriaCheck.check(tree.root)

        assert any(
            fault.path.resolve() == record.resolve()
            and fault.line == expected_line
            and "status 'aligned' contradicts" in fault.message
            for fault in faults
        )
        tree.write_record(
            status="draft",
            rows=[("battery/not-covered", "missing (hisim-test-bead)")],
        )
        assert not CriteriaCheck.check(tree.root)

    def test_a_malformed_status_line_is_refused(self, tmp_path: Path) -> None:
        """A status line that is none of draft, reviewed (owner, date) or aligned cannot be trusted."""
        tree = Tree(tmp_path)
        record = tree.write_record(status="done")
        expected_line = line_of(record, "Status:")

        faults = CriteriaCheck.check(tree.root)

        assert any(
            fault.path.resolve() == record.resolve()
            and fault.line == expected_line
            and "malformed status" in fault.message
            for fault in faults
        )
        tree.write_record(status="draft")
        assert not CriteriaCheck.check(tree.root)

    def test_a_reviewed_record_with_a_disputed_criterion_without_a_bead_is_refused(self, tmp_path: Path) -> None:
        """'reviewed' requires every disputed criterion to name the bead the owner decides on."""
        tree = Tree(tmp_path)
        record = tree.write_record(
            status="reviewed (owner, 2026-12-10)",
            rows=[("battery/disputed-rule", "disputed (F1)")],
            findings=["F1"],
        )
        status_line = line_of(record, "Status:")
        row_line = line_of(record, "battery/disputed-rule")

        faults = CriteriaCheck.check(tree.root)

        assert any(
            fault.path.resolve() == record.resolve()
            and fault.line == status_line
            and "requires every disputed criterion to name a bead" in fault.message
            for fault in faults
        )
        assert any(
            fault.path.resolve() == record.resolve()
            and fault.line == row_line
            and "names no bead" in fault.message
            for fault in faults
        )
        tree.add_bead("hisim-test-bead", "open")
        tree.write_record(
            status="reviewed (owner, 2026-12-10)",
            rows=[("battery/disputed-rule", "disputed (F1, hisim-test-bead)")],
            findings=["F1"],
        )
        assert not CriteriaCheck.check(tree.root)


class TestHardeningAndCli:
    """CLI exit codes, root validation, Markdown edge cases, bead errors and pytest collection parity."""

    def test_main_returns_exit_code_one_on_faulty_tree_and_invalid_root(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """The CI gate relies on main() returning 1 when faults exist or --root is wrong."""
        assert CriteriaCheck.main(["--root", str(tmp_path / "does-not-exist")]) == 1
        assert CriteriaCheck.main(["--root", str(tmp_path)]) == 1
        tree = Tree(tmp_path / "repo")
        tree.write_record(rows=[("battery/no-test-yet", "covered")])
        assert CriteriaCheck.main(["--root", str(tree.root)]) == 1
        assert "battery/no-test-yet" in capsys.readouterr().out

    def test_markdown_escaped_pipes_short_rows_angle_slugs_and_calendar_dates(self, tmp_path: Path) -> None:
        """Escaped pipes parse cleanly; short rows, '<' slugs, missing section 6 and bogus dates fail."""
        tree = Tree(tmp_path)
        record = tree.write_record(status="reviewed (owner, 2026-13-45)", rows=[("battery/<bad>", "covered")])
        text = record.read_text(encoding="utf-8").replace(
            "| `battery/<bad>` | The rule holds. | covered |",
            "| `battery/<bad>` | The rule holds. | covered |\n"
            "| `battery/short-row` | Missing status |\n"
            r"| `battery/escaped-pipe` | Accepts A \| B. | covered |",
        )
        record.write_text(text, encoding="utf-8")
        tree.write_test("import pytest\n@pytest.mark.base\n@pytest.mark.criterion('battery/escaped-pipe')\ndef test_ok(): pass\n")
        faults = CriteriaCheck.check(tree.root)
        messages = [fault.message for fault in faults]
        assert any("2026-13-45" in m for m in messages)
        assert any("battery/<bad>" in m for m in messages)
        assert any("short-row" in m and "3 columns" in m for m in messages)
        assert not any("escaped-pipe" in m for m in messages)

    def test_beads_in_progress_closed_disputed_corrupt_jsonl_and_list_faults(self, tmp_path: Path) -> None:
        """Verify in_progress beads pass, closed disputed beads and corrupt issues.jsonl fail, and --list surfaces faults."""
        tree = Tree(tmp_path)
        tree.add_bead("hisim-active", "in_progress").add_bead("hisim-done", "closed")
        tree.write_record(
            status="aligned",
            rows=[("battery/wip-rule", "missing (hisim-active)"), ("battery/disp-rule", "disputed (F1, hisim-done)")],
            findings=["F1"],
        )
        messages = [fault.message for fault in CriteriaCheck.check(tree.root)]
        assert not any("hisim-active" in m and "not open" in m for m in messages)
        assert any("hisim-done" in m and "not open" in m for m in messages)
        assert any("contradicts missing or disputed" in m and "battery/disp-rule" in m for m in messages)
        beads_file = tree.root / ".beads" / "issues.jsonl"
        beads_file.write_text("{not json\n", encoding="utf-8")
        assert any("malformed JSON in bead database" in f.message for f in CriteriaCheck.check(tree.root))
        tree.write_test("def broken(:\n", relative="tests/test_broken.py")
        assert CriteriaCheck.main(["--root", str(tree.root), "--list", "battery"]) == 1

    def test_pytest_collection_parity_and_bare_criterion_marker(self, tmp_path: Path) -> None:
        """Covers pytest.param marks, TestCase, inheritance, conftest exclusion, __init__/__test__ skips and bare markers."""
        tree = Tree(tmp_path)
        tree.write_record(
            rows=[
                ("battery/param-rule", "covered"),
                ("battery/inherited-rule", "covered"),
                ("battery/testcase-rule", "covered"),
                ("battery/uncollected-rule", "covered"),
            ]
        )
        tree.write_test(
            "import pytest\n@pytest.mark.criterion('battery/uncollected-rule')\ndef test_in_conftest(): pass\n",
            relative="tests/conftest.py",
        )
        tree.write_test(
            "import unittest\nimport pytest\n\n"
            "@pytest.mark.parametrize('x', [pytest.param(1, marks=pytest.mark.criterion('battery/param-rule'))])\n"
            "def test_param(x): pass\n\n"
            "@pytest.mark.criterion('battery/inherited-rule')\n"
            "class BaseSuite:\n"
            "    def test_from_base(self): pass\n\n"
            "class TestChild(BaseSuite): pass\n\n"
            "class CaseSuite(unittest.TestCase):\n"
            "    @pytest.mark.criterion('battery/testcase-rule')\n"
            "    def test_case(self): pass\n\n"
            "class TestWithInit:\n"
            "    def __init__(self): pass\n"
            "    @pytest.mark.criterion('battery/uncollected-rule')\n"
            "    def test_ignored(self): pass\n\n"
            "@pytest.mark.criterion\n"
            "def test_bare(): pass\n"
        )
        messages = [fault.message for fault in CriteriaCheck.check(tree.root)]
        assert not any("battery/param-rule" in m for m in messages)
        assert not any("battery/inherited-rule" in m for m in messages)
        assert not any("battery/testcase-rule" in m for m in messages)
        assert any("battery/uncollected-rule" in m and "no test carries" in m for m in messages)
        assert any("bare @pytest.mark.criterion" in m for m in messages)
