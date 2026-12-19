"""Tests of the file-size ratchet, ``scripts/check_file_size.py``: code-line counting, the allowlist and the scope.

``TestCountCodeLines`` checks the tokenize-and-ast counter on small sources; ``TestFailures`` runs the check on
temporary git trees for every failure mode the ratchet must catch; ``TestScopeAndRepository`` pins the scanned
directories, tracked-only selection, and the committed allowlist of this repository.
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Dict

import pytest

from scripts.check_file_size import (
    ALLOWLIST_PATH,
    MAX_CODE_LINES,
    FileSizeCheck,
    FileSizeCli,
    FileSizeRatchet,
    count_code_lines,
)
from scripts.ratchet import BaselineEntry, BaselineFile

pytestmark = pytest.mark.base


def source_with_code_lines(line_count: int) -> str:
    """Return a valid Python source whose every line is one assignment, so its code-line count is line_count."""
    return "".join(f"value_{number} = {number}\n" for number in range(line_count))


class TestCountCodeLines:
    """The counter ignores blanks, comments and docstrings, and counts every other code token."""

    def test_empty_blank_and_comment_lines_count_zero(self) -> None:
        """A whitespace or comment line that counted would inflate every file with documentation."""
        assert count_code_lines("") == 0
        assert count_code_lines("\n   \n# just a comment\n\t# indented comment\n\n") == 0

    def test_code_with_inline_comment_counts_once(self) -> None:
        """A comment after code must not hide the code line or add a second line."""
        assert count_code_lines("value = 1  # explanation\nother = 2\n") == 2

    def test_hash_inside_a_string_counts_as_code(self) -> None:
        """A regex or string scan would mistake the '#' inside a string for a comment and drop the line."""
        assert count_code_lines('message = "# not a comment"\n') == 1

    def test_module_class_and_function_docstrings_do_not_count(self) -> None:
        """Docstrings are documentation and must not count, while the def/class and body lines still do."""
        source = '''"""Module docstring.

This looks like code: ignored = 1  # and a comment.
"""
# A comment outside the docstring.

class Thing:
    """Class docstring."""
    value = 1

    def method(self) -> int:
        """Return the value.

        More docstring text on another line.
        """
        return self.value
'''
        assert count_code_lines(source) == 4

    def test_non_docstring_multiline_string_counts_on_every_line(self) -> None:
        """Any string that is not a docstring is code, including all the lines of a triple-quoted value."""
        source = 'text = """\nfirst line\n# inside the string, not a comment\nlast line\n"""\n'
        assert count_code_lines(source) == 5

    def test_code_sharing_a_line_with_a_docstring_still_counts(self) -> None:
        """Excluding the docstring token must not drop a line that also carries real code."""
        assert count_code_lines('def function(): "doc"; return 1\n') == 1

    def test_decorators_and_signatures_count(self) -> None:
        """Decorator and def lines carry code tokens, so they belong to the source count."""
        source = "import functools\n\n@functools.cache\ndef cached() -> int:\n    return 1\n"
        assert count_code_lines(source) == 4

    def test_form_feed_does_not_desync_docstring_detection(self) -> None:
        """A form-feed character must not shift line indices between ast and tokenize."""
        source = 'x = 1\n\x0c\ndef f() -> int:\n    """Docstring."""\n    return x\n'
        assert count_code_lines(source) == 3


class Repository:
    """A temporary git repository for exercising the file-size check end to end."""

    def __init__(self, root: Path) -> None:
        """Create the git repository in the given temporary directory."""
        self.root = root
        self._git("init", "-q")

    def _git(self, *arguments: str) -> None:
        """Run one git command in the temporary repository and fail if it exits nonzero."""
        subprocess.run(["git", "-C", str(self.root), *arguments], check=True, capture_output=True, text=True)

    def write(self, relative_path: str, source: str, *, tracked: bool = True) -> Path:
        """Write a file below the root and add it to the git index unless tracked is false."""
        path = self.root / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
        if tracked:
            self._git("add", relative_path)
        return path

    def write_allowlist(self, entries: Dict[str, int]) -> Path:
        """Write a canonical allowlist with the given count per path, each naming a test bead."""
        keyed = {FileSizeRatchet.key(path): BaselineEntry(FileSizeRatchet.key(path), count, "test-bead") for path, count in entries.items()}
        path = self.root / ALLOWLIST_PATH
        path.parent.mkdir(parents=True, exist_ok=True)
        BaselineFile.write(path, keyed, FileSizeRatchet.LAYOUT)
        return path


@pytest.fixture(name="repository")
def fixture_repository(tmp_path: Path) -> Repository:
    """Return a fresh temporary git repository for one test."""
    return Repository(tmp_path)


class TestFailures:
    """Every ratchet failure mode fails the check with a message naming the file and the remedy."""

    def test_a_new_file_over_the_limit_fails(self, repository: Repository) -> None:
        """Without this, a new oversized file could enter the repository unnoticed: the ratchet's main purpose."""
        repository.write("hisim/new_big.py", source_with_code_lines(MAX_CODE_LINES + 1))
        repository.write_allowlist({})
        problems = FileSizeCheck.for_repository(repository.root).problems()
        assert any("NEW" in problem and "hisim/new_big.py" in problem and "split the file" in problem for problem in problems)

    def test_a_file_at_exactly_the_limit_passes(self, repository: Repository) -> None:
        """The limit is inclusive: a 750-code-line file must not fail as over 750."""
        repository.write("hisim/at_limit.py", source_with_code_lines(MAX_CODE_LINES))
        repository.write_allowlist({})
        assert not FileSizeCheck.for_repository(repository.root).problems()

    def test_a_listed_file_that_grew_fails(self, repository: Repository) -> None:
        """A grown offender must fail, so the allowlist cannot silently absorb new code."""
        repository.write("hisim/big.py", source_with_code_lines(760))
        repository.write_allowlist({"hisim/big.py": 755})
        problems = FileSizeCheck.for_repository(repository.root).problems()
        assert any("GREW" in problem and "hisim/big.py" in problem and "allows 755" in problem for problem in problems)

    def test_a_stale_entry_for_a_deleted_file_fails(self, repository: Repository) -> None:
        """A deleted offender left in the allowlist must fail until the entry is removed."""
        repository.write_allowlist({"hisim/deleted.py": 800})
        problems = FileSizeCheck.for_repository(repository.root).problems()
        assert any("STALE" in problem and "hisim/deleted.py" in problem and "delete the entry" in problem for problem in problems)

    def test_a_stale_entry_for_a_file_now_under_the_limit_fails(self, repository: Repository) -> None:
        """A shrunk file that is now <= 750 must leave the allowlist, or the entry would hide a later regression."""
        repository.write("hisim/shrunk.py", source_with_code_lines(MAX_CODE_LINES))
        repository.write_allowlist({"hisim/shrunk.py": 800})
        problems = FileSizeCheck.for_repository(repository.root).problems()
        assert any("STALE" in problem and "hisim/shrunk.py" in problem and "delete the entry" in problem for problem in problems)

    def test_an_entry_higher_than_the_file_count_fails(self, repository: Repository) -> None:
        """An allowlist count above today's measurement must be lowered, so the freed room cannot be reused."""
        repository.write("hisim/big.py", source_with_code_lines(760))
        repository.write_allowlist({"hisim/big.py": 800})
        problems = FileSizeCheck.for_repository(repository.root).problems()
        assert any("STALE" in problem and "hisim/big.py" in problem and "lower the entry to 760" in problem for problem in problems)

    def test_an_exact_allowlist_passes_and_the_cli_exit_code_reflects_problems(self, repository: Repository) -> None:
        """A matching allowlist passes, while a grown or non-canonical/unsorted one returns 1."""
        repository.write("hisim/a.py", source_with_code_lines(760))
        repository.write("hisim/b.py", source_with_code_lines(760))
        allowlist = repository.write_allowlist({"hisim/a.py": 760, "hisim/b.py": 760})
        assert not FileSizeCheck.for_repository(repository.root).problems()
        assert FileSizeCli.main(["--root", str(repository.root), "--allowlist", str(allowlist)]) == 0
        # Unsorted / non-canonical allowlist fails.
        allowlist.write_text(
            "files:\n  - {file: hisim/b.py, count: 760, bead: test-bead}\n  - {file: hisim/a.py, count: 760, bead: test-bead}\n",
            encoding="utf-8",
        )
        assert any("canonical form" in p for p in FileSizeCheck.for_repository(repository.root, allowlist).problems())
        assert FileSizeCli.main(["--root", str(repository.root), "--allowlist", str(allowlist)]) == 1
        # Grown file fails.
        repository.write("hisim/a.py", source_with_code_lines(780))
        assert FileSizeCli.main(["--root", str(repository.root), "--allowlist", str(allowlist)]) == 1

    def test_write_allowlist_deletes_stale_entries_lowers_counts_and_never_raises(self, repository: Repository) -> None:
        """The prune command removes gone files and lowers shrunk ones without raising grown or adding new files."""
        repository.write("hisim/shrunk.py", source_with_code_lines(760))
        repository.write("hisim/grown.py", source_with_code_lines(810))
        repository.write("hisim/brand_new.py", source_with_code_lines(770))
        allowlist = repository.write_allowlist({"hisim/shrunk.py": 800, "hisim/deleted.py": 900, "hisim/grown.py": 790})
        assert FileSizeCli.main(["--root", str(repository.root), "--allowlist", str(allowlist), "--write-allowlist"]) == 1
        entries = BaselineFile.read(allowlist, FileSizeRatchet.LAYOUT)
        assert entries == {
            FileSizeRatchet.key("hisim/shrunk.py"): BaselineEntry(FileSizeRatchet.key("hisim/shrunk.py"), 760, "test-bead"),
            FileSizeRatchet.key("hisim/grown.py"): BaselineEntry(FileSizeRatchet.key("hisim/grown.py"), 790, "test-bead"),
        }

    def test_syntax_error_is_reported_as_a_per_file_fault_and_count_mode_works(
        self, repository: Repository, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A broken file reports a per-file fault without aborting the scan, and --count prints file counts."""
        broken = repository.write("hisim/broken.py", "def broken(:\n    pass\n")
        good = repository.write("hisim/new_big.py", source_with_code_lines(MAX_CODE_LINES + 1))
        repository.write_allowlist({})
        problems = FileSizeCheck.for_repository(repository.root).problems()
        assert any("ERROR: hisim/broken.py" in p for p in problems)
        assert any("NEW: hisim/new_big.py" in p for p in problems)
        assert FileSizeCli.main(["--count", str(good)]) == 0
        assert str(MAX_CODE_LINES + 1) in capsys.readouterr().out
        assert FileSizeCli.main(["--count", str(broken)]) == 1


class TestScopeAndRepository:
    """The check scans only tracked Python files under hisim/, tests/ and scripts/."""

    def test_only_tracked_files_in_the_three_scanned_directories_are_measured(self, repository: Repository) -> None:
        """Untracked files and files under system_setups/ or obsolete/ must not be scanned."""
        repository.write("hisim/tracked_big.py", source_with_code_lines(MAX_CODE_LINES + 1))
        repository.write("tests/tracked_big_test.py", source_with_code_lines(MAX_CODE_LINES + 2))
        repository.write("scripts/tracked_big.py", source_with_code_lines(MAX_CODE_LINES + 3))
        repository.write("hisim/untracked_big.py", source_with_code_lines(MAX_CODE_LINES + 10), tracked=False)
        repository.write("system_setups/setup_big.py", source_with_code_lines(MAX_CODE_LINES + 20))
        repository.write("obsolete/old_big.py", source_with_code_lines(MAX_CODE_LINES + 30))
        repository.write("docs/example_big.py", source_with_code_lines(MAX_CODE_LINES + 40))
        measured = FileSizeCheck.measure(repository.root)
        assert {key.fields[0]: count for key, count in measured.items()} == {
            "hisim/tracked_big.py": MAX_CODE_LINES + 1,
            "tests/tracked_big_test.py": MAX_CODE_LINES + 2,
            "scripts/tracked_big.py": MAX_CODE_LINES + 3,
        }
        assert FileSizeCheck.tracked_python_files(repository.root) == sorted(
            ["hisim/tracked_big.py", "tests/tracked_big_test.py", "scripts/tracked_big.py"]
        )

    def test_the_committed_repository_allowlist_matches_today(self) -> None:
        """A new offender, a grown or stale entry or an unsorted allowlist in this repository must fail here."""
        root = FileSizeCheck.repository_root()
        check = FileSizeCheck.for_repository(root)
        assert not check.problems(), "\n\n".join(check.problems())
        scanned_prefixes = ("hisim/", "tests/", "scripts/")
        assert all(key.fields[0].startswith(scanned_prefixes) for key in check.baseline)
        assert all(key.fields[0].startswith(scanned_prefixes) for key in check.measured)
        assert set(check.baseline) == set(check.measured)
        assert all(count > MAX_CODE_LINES for count in check.measured.values())
        assert all(entry.count > MAX_CODE_LINES for entry in check.baseline.values())
