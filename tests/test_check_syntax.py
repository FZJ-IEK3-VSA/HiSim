"""Tests for ``scripts/check_syntax.py``: each broken file is reported by path, without hiding the others."""

from __future__ import annotations

import importlib.util
import subprocess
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


def test_a_syntax_error_or_missing_path_does_not_hide_the_other_broken_files(tmp_path: Path) -> None:
    """Reporting only the first broken or deleted file would leave another corruption in a sweep unnoticed."""
    good = tmp_path / "good.py"
    first_broken = tmp_path / "first_broken.py"
    second_broken = tmp_path / "second_broken.py"
    missing = tmp_path / "deleted.py"
    good.write_text("value = 1\n", encoding="utf-8")
    first_broken.write_text("def broken(:\n    pass\n", encoding="utf-8")
    second_broken.write_text("value = 1\nother = (\n", encoding="utf-8")

    # Pass reversed & duplicate inputs to verify deterministic sorted deduplication.
    problems = check_syntax_script.check_paths([second_broken, missing, good, first_broken, second_broken])

    assert [problem.path for problem in problems] == [missing, first_broken, second_broken]
    assert problems[0].error_type == "FileNotFoundError"
    assert problems[1].line == 1
    assert problems[1].error_type == "SyntaxError"
    assert "invalid syntax" in problems[1].message


def test_a_directory_check_recurses_skips_ignored_dirs_and_ignores_dot_py_directories(tmp_path: Path) -> None:
    """Directory walks must recurse into subpackages, ignore SKIPPED_DIRECTORIES, and skip directories ending in .py."""
    package = tmp_path / "package"
    sub = package / "sub"
    venv_dir = package / ".venv"
    dot_py_dir = package / "not_a_file.py"
    sub.mkdir(parents=True)
    venv_dir.mkdir()
    dot_py_dir.mkdir()
    (package / "ok.py").write_text("value = 1\n", encoding="utf-8")
    broken = sub / "broken.py"
    broken.write_text("from x import y,\n", encoding="utf-8")
    (venv_dir / "ignored_broken.py").write_text("def (\n", encoding="utf-8")

    problems = check_syntax_script.check_paths([package])

    assert [problem.path for problem in problems] == [broken]


def test_null_bytes_oserror_and_bogus_encoding_preserve_error_type_and_non_negative_column(tmp_path: Path) -> None:
    """Non-SyntaxError compile/read failures keep their real exception type and negative offsets clamp to 0."""
    null_file = tmp_path / "null_byte.py"
    null_file.write_bytes(b"value = 1\x00\n")
    bad_encoding = tmp_path / "bad_encoding.py"
    bad_encoding.write_bytes(b"# -*- coding: bogus-encoding-name -*-\nvalue = 1\n")

    problems = check_syntax_script.check_paths([null_file, bad_encoding])

    by_path = {problem.path: problem for problem in problems}
    assert by_path[null_file].error_type in ("ValueError", "SyntaxError")
    assert f"{by_path[null_file].error_type}:" in by_path[null_file].render()
    assert by_path[bad_encoding].column == 0
    assert ":-1:" not in by_path[bad_encoding].render()

    missing_problem = check_syntax_script.check_file(tmp_path / "does_not_exist.py")
    assert missing_problem is not None
    assert missing_problem.error_type == "FileNotFoundError"
    assert "FileNotFoundError:" in missing_problem.render()


def test_the_command_line_reports_exact_locations_fails_on_empty_dir_and_works_under_python_oo(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """CLI exits 0 on valid trees, 1 on empty trees or broken files, and runs cleanly under python -OO."""
    good = tmp_path / "good.py"
    good.write_text("value = 1\n", encoding="utf-8")
    assert check_syntax_script.main([str(good)]) == 0
    assert "OK: 1 Python file(s) parse." in capsys.readouterr().out

    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    assert check_syntax_script.main([str(empty_dir)]) == 1
    assert "No Python files found" in capsys.readouterr().err

    broken = tmp_path / "broken.py"
    broken.write_text("value = 1\nother = (\n", encoding="utf-8")
    assert check_syntax_script.main([str(good), str(broken)]) == 1
    output: List[str] = capsys.readouterr().out.splitlines()
    assert any(line.startswith(f"{broken}:2:") and ": SyntaxError:" in line for line in output)

    # Default no-arg scan uses REPO_ROOT and DEFAULT_PATHS.
    fake_root = tmp_path / "repo"
    for name in ("hisim", "system_setups", "tests", "scripts", "tools"):
        (fake_root / name).mkdir(parents=True)
        (fake_root / name / "ok.py").write_text("x = 1\n", encoding="utf-8")
    (fake_root / "setup.py").write_text("x = 1\n", encoding="utf-8")
    (fake_root / "docs").mkdir()
    (fake_root / "docs" / "conf.py").write_text("x = 1\n", encoding="utf-8")
    monkeypatch.setattr(check_syntax_script, "REPO_ROOT", fake_root)
    assert check_syntax_script.main([]) == 0
    assert "OK: 7 Python file(s) parse." in capsys.readouterr().out

    # Subprocess invocation with -OO verifies __doc__=None safety and exit code propagation.
    script_path = Path(__file__).resolve().parent.parent / "scripts" / "check_syntax.py"
    result = subprocess.run(
        [sys.executable, "-OO", str(script_path), str(broken)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert f"{broken}:2:" in result.stdout
