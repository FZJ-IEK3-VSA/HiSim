"""Tests for the closing check of the workflow ``tests (pants)``: every test of the repository ran somewhere."""

import subprocess
import sys
from pathlib import Path
from typing import ClassVar, Dict, Tuple

import pytest

from scripts.ci_all_tests_ran import Comparison, Exceptions, IncompleteListError, TestName, main

pytestmark = pytest.mark.base


class SmallRepository:
    """A throwaway repository whose tests are listed and run by a real pytest."""

    #: Names that are hard to read back: brackets, colons, dots, slashes, spaces and letters outside ASCII in the parameters.
    TESTS: ClassVar[str] = '''
import pytest

@pytest.mark.parametrize("value", ["a::b", "c[d]", "e.py::f", "g/h i", "\\u00e4", "", "x\\ny", 1.5])
def test_values(value):
    pass

class TestOuter:
    class TestInner:
        def test_deep(self):
            pass

@pytest.mark.xfail(reason="known")
def test_known_fault():
    assert False

def test_without_git():
    pytest.skip("needs git")
'''

    @classmethod
    def lists(cls, root: Path) -> Tuple[Path, Path]:
        """Create the repository in *root* and return the file with pytest's list and the folder with its report."""
        folder = root / "tests" / "deep"
        folder.mkdir(parents=True)
        (folder / "test_small.py").write_text(cls.TESTS, encoding="utf-8")
        (root / "pytest.ini").write_text("[pytest]\naddopts = -rfEs\n", encoding="utf-8")
        collected = root / "collected.txt"
        collected.write_text(cls._pytest(root, "--collect-only", "-q"), encoding="utf-8")
        cls._pytest(root, "--junitxml=reports/shard/report.xml")
        return collected, root / "reports"

    @staticmethod
    def _pytest(root: Path, *arguments: str) -> str:
        """Run pytest in *root* and return what it prints."""
        command = [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", *arguments, "tests"]
        return subprocess.run(command, cwd=root, capture_output=True, text=True, check=True).stdout


def test_every_name_pytest_lists_is_found_in_its_report(tmp_path: Path) -> None:
    """Catches a test that ran and is called missing because the list and the report spell its name differently."""
    collected, reports = SmallRepository.lists(tmp_path)
    comparison = Comparison(Comparison.read_collected(collected.read_text(encoding="utf-8")))
    comparison.add_report(reports / "shard" / "report.xml")
    assert len(comparison.expected) == 11
    assert comparison.faults() == {"tests/deep/test_small.py": ["test_without_git: skipped, needs git"]}


def test_the_command_fails_for_a_skip_nobody_allowed(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a check that prints the missing tests and still leaves the job green."""
    collected, reports = SmallRepository.lists(tmp_path)
    arguments = ["--collected", str(collected), "--reports", str(reports)]
    assert main(arguments) == 1
    assert "test_without_git: skipped, needs git" in capsys.readouterr().out
    monkeypatch.setattr(Exceptions, "SKIPS", {"tests/deep/test_small.py": "needs git"})
    assert main(arguments) == 0
    assert "11 tests should run, 10 ran in 1 reports, 0 are missing." in capsys.readouterr().out


def test_a_node_id_is_taken_apart_before_its_parameters() -> None:
    """Catches parameters with ``::`` read as classes."""
    assert TestName.of_node_id("tests/a/test_b.py::TestC::test_d[e::f]") == TestName("tests.a.test_b.TestC", "test_d[e::f]")


@pytest.mark.parametrize(
    ("ran", "skipped", "expected"),
    [
        ({"test_a"}, {}, []),
        (set(), {}, ["test_a: not run by any job"]),
        ({"test_a"}, {"test_a": "needs git"}, []),
        (set(), {"test_a": "root writes into read-only directories"}, []),
        (set(), {"test_a": "needs git"}, ["test_a: skipped, needs git"]),
    ],
    ids=["ran", "in no report", "skipped in one job and run in another", "an allowed skip", "another skip in a file with an allowed one"],
)
def test_what_counts_as_a_fault(ran: set, skipped: Dict[str, str], expected: list) -> None:
    """Catches a missing test that passes, and an allowed skip that lets every other skip of its file pass."""
    file, place = "tests/test_write_guard.py", "tests.test_write_guard"
    comparison = Comparison({TestName(place, "test_a"): file}, {TestName(place, name) for name in ran}, {TestName(place, name): why for name, why in skipped.items()})
    assert comparison.faults() == ({file: expected} if expected else {})


def test_a_list_that_was_cut_off_is_an_error() -> None:
    """Catches a list that lost lines, with which fewer tests would seem to be expected."""
    with pytest.raises(IncompleteListError, match="1 tests were read"):
        Comparison.read_collected("tests/test_a.py::test_b\n\n2/7 tests collected (5 deselected) in 1.00s\n")
    with pytest.raises(IncompleteListError, match="nothing about their number"):
        Comparison.read_collected("tests/test_a.py::test_b\n")


def test_no_report_is_an_error(tmp_path: Path) -> None:
    """Catches reports that were never uploaded."""
    collected = tmp_path / "collected.txt"
    collected.write_text("tests/test_a.py::test_b\n\n1 test collected in 0.01s\n", encoding="utf-8")
    with pytest.raises(IncompleteListError, match="no report"):
        main(["--collected", str(collected), "--reports", str(tmp_path)])


def test_the_exceptions_name_files_that_exist() -> None:
    """Catches an exception left behind by a renamed test file."""
    root = Path(__file__).resolve().parent.parent
    assert not [name for name in (*Exceptions.FILES, *Exceptions.SKIPS) if not (root / name).is_file()]
