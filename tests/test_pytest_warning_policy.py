"""The pytest warning policy fails tests on HiSim's own DeprecationWarnings and ignores others."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import ClassVar

import pytest

pytestmark = pytest.mark.base


class SyntheticPackage:
    """The text of the files the policy is tried on, written into a directory of the test's own."""

    #: Two tests that call a deprecated function: one of a package called ``hisim``, one of another package.
    TEST_MODULE: ClassVar[str] = """from hisim import synthetic as hisim_synthetic
from other_synthetic import synthetic as other_synthetic


def test_hisim_deprecation_warning():
    hisim_synthetic.emit_deprecated_warning()


def test_other_deprecation_warning():
    other_synthetic.emit_deprecated_warning()
"""

    #: The module of both packages, whose function emits the warning.
    DEPRECATED_MODULE: ClassVar[str] = '''"""Emit a deprecation warning attributed to the package containing this module."""

import warnings


def emit_deprecated_warning() -> None:
    """Emit a DeprecationWarning attributed to this module."""
    warnings.warn("synthetic deprecation", DeprecationWarning)
'''


@pytest.mark.base
def test_the_filterwarnings_policy_fails_hisim_deprecations_only(tmp_path: Path) -> None:
    """The repository pytest.ini turns hisim deprecations into errors but leaves other packages ignored."""
    project_root = Path(__file__).resolve().parent.parent
    (tmp_path / "pytest.ini").write_text(
        (project_root / "pytest.ini").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    for package in ("hisim", "other_synthetic"):
        package_directory = tmp_path / package
        package_directory.mkdir()
        (package_directory / "__init__.py").write_text("", encoding="utf-8")
        (package_directory / "synthetic.py").write_text(SyntheticPackage.DEPRECATED_MODULE, encoding="utf-8")
    tests_directory = tmp_path / "tests"
    tests_directory.mkdir()
    (tests_directory / "test_warning_policy.py").write_text(SyntheticPackage.TEST_MODULE, encoding="utf-8")
    environment = {key: value for key, value in os.environ.items() if not key.startswith("PYTEST_")}
    environment.pop("PYTHONPATH", None)

    completed = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )

    output = completed.stdout + completed.stderr
    assert completed.returncode == pytest.ExitCode.TESTS_FAILED, output
    assert "FAILED tests/test_warning_policy.py::test_hisim_deprecation_warning" in output, output
    assert "1 failed, 1 passed" in output, output
