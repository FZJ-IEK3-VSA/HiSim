"""Tests for ``scripts/check_syntax.py``: each broken file is reported by path, without hiding the others."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import List

import pytest

pytestmark = pytest.mark.base


def _load() -> ModuleType:
    """Import the script by path; ``scripts/`` is not a package."""
    name = "check_syntax"
    if name in sys.modules:
        return sys.modules[name]
    path = Path(__file__).resolve().parent.parent / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


check_syntax_script = _load()


def test_a_syntax_error_does_not_hide_the_other_broken_files(tmp_path: Path) -> None:
    """Reporting only the first broken file would leave a second corruption in a sweep unnoticed."""
    good = tmp_path / "good.py"
    first_broken = tmp_path / "first_broken.py"
    second_broken = tmp_path / "second_broken.py"
    good.write_text("value = 1\n", encoding="utf-8")
    first_broken.write_text("def broken(:\n    pass\n", encoding="utf-8")
    second_broken.write_text("value = 1\nother = (\n", encoding="utf-8")

    problems = check_syntax_script.check_paths([good, first_broken, second_broken])

    assert [problem.path for problem in problems] == [first_broken, second_broken]
    assert problems[0].line == 1
    assert "invalid syntax" in problems[0].message


def test_a_directory_check_reports_the_broken_file_by_path(tmp_path: Path) -> None:
    """A tree-wide pass that only said 'failed' would not tell a sweep author which file to inspect."""
    package = tmp_path / "package"
    package.mkdir()
    (package / "ok.py").write_text("value = 1\n", encoding="utf-8")
    broken = package / "broken.py"
    broken.write_text("from x import y,\n", encoding="utf-8")

    problems = check_syntax_script.check_paths([package])

    assert [problem.path for problem in problems] == [broken]


def test_the_command_line_passes_valid_files_and_fails_a_broken_one(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A corrupted setup must make the gate exit non-zero and name the offending file."""
    good = tmp_path / "good.py"
    good.write_text("value = 1\n", encoding="utf-8")
    assert check_syntax_script.main([str(good)]) == 0

    broken = tmp_path / "broken.py"
    broken.write_text("value = 1\nother = (\n", encoding="utf-8")
    assert check_syntax_script.main([str(good), str(broken)]) == 1
    output: List[str] = capsys.readouterr().out.splitlines()
    assert any(str(broken) in line and "SyntaxError" in line for line in output)
