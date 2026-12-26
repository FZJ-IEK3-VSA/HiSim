"""The project's packaging, container and tooling metadata target Python 3.12.

Bead hisim-python-312-7294 moves CI, both container images and local tooling from Python 3.11 to 3.12.
These checks fail while any of those pins still targets the old interpreter.
"""

from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.base
def test_packaging_metadata_requires_python_312() -> None:
    """``setup.py`` requires Python 3.12 and declares no Python 3.11 classifier."""
    setup_py = (REPO_ROOT / "setup.py").read_text(encoding="utf-8")
    assert 'python_requires=">=3.12"' in setup_py
    assert '"Programming Language :: Python :: 3.12"' in setup_py
    assert '"Programming Language :: Python :: 3.11"' not in setup_py


@pytest.mark.base
def test_containers_and_tooling_target_python_312() -> None:
    """The CI image, its tag and the Black, Ruff, mypy and pylint configs name Python 3.12."""
    expected_pins = {
        "Dockerfile.test": "FROM python:3.12-slim-bookworm\n",
        "pyproject.toml": 'target-version = ["py312"]',
        "mypy.ini": "python_version = 3.12",
        "mypy_moderate.ini": "python_version = 3.12",
        "pylintrc-critical-only": "py-version=3.12",
        ".gitlab-ci.yml": "image: ghcr.io/astral-sh/uv:python3.12-bookworm",
        ".github/workflows/docker-test-image.yml": "TEST_IMAGE: ghcr.io/fzj-iek3-vsa/hisim-test:py312",
    }
    assert expected_pins
    for relative_path, expected_pin in expected_pins.items():
        text = (REPO_ROOT / relative_path).read_text(encoding="utf-8")
        assert expected_pin in text, relative_path
    assert 'target-version = "py312"' in (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
