"""Contract tests for linters pre-baked into the CI test image and their workflow usage."""

from __future__ import annotations

import re
import shlex
from pathlib import Path
from typing import Any, Dict, List

import pytest
import yaml

pytestmark = pytest.mark.base

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
CI_LINTERS = ("mypy", "pylint", "prospector")
CI_LINTER_VERSIONS = {"mypy": "2.5.0", "pylint": "4.2.0", "prospector": "1.21.0"}
_LINTERS_LOCK = "requirements-ci-linters.txt"
_OPTIONS_WITH_VALUES = (
    "-c",
    "--constraint",
    "-r",
    "--requirement",
    "--index-url",
    "--extra-index-url",
    "-f",
    "--find-links",
    "--python",
    "--target",
    "--prefix",
)


def _load_workflow(name: str) -> Dict[str, Any]:
    """Loads a GitHub Actions workflow from ``.github/workflows``."""
    path = REPOSITORY_ROOT / ".github" / "workflows" / name
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _job_run_commands(job: Dict[str, Any]) -> List[str]:
    """Returns every shell command a workflow job runs."""
    return [step["run"] for step in job.get("steps", []) if "run" in step]


def _normalize_name(name: str) -> str:
    """Normalize a Python distribution name for comparison."""
    return name.lower().replace("-", "_")


def _dockerfile_instructions(text: str) -> List[str]:
    """Joins a Dockerfile's backslash continuations into one string per instruction."""
    instructions: List[str] = []
    current: List[str] = []
    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not current and (not stripped or stripped.startswith("#")):
            continue
        if stripped.startswith("#"):
            continue
        continued = raw_line.rstrip().endswith("\\")
        content = raw_line.rstrip()[:-1].strip() if continued else stripped
        if content:
            current.append(content)
        if not continued:
            instructions.append(" ".join(current))
            current = []
    assert not current, "Dockerfile ends with an unterminated line continuation"
    return instructions


def _uv_pip_install_args(instructions: List[str]) -> List[List[str]]:
    """Returns the argument tokens of every ``RUN uv pip install --system`` instruction."""
    installs: List[List[str]] = []
    for instruction in instructions:
        tokens = shlex.split(instruction)
        if len(tokens) < 5 or tokens[0] != "RUN" or tokens[1:4] != ["uv", "pip", "install"]:
            continue
        args = tokens[4:]
        if "--system" in args:
            installs.append(args)
    return installs


def _direct_pins(args: List[str]) -> Dict[str, str]:
    """Extracts ``name==version`` requirement arguments, ignoring option values."""
    pins: Dict[str, str] = {}
    index = 0
    while index < len(args):
        argument = args[index]
        if argument in _OPTIONS_WITH_VALUES:
            index += 2
            continue
        if argument.startswith("-"):
            index += 1
            continue
        match = re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9_.-]*)==([^\s;]+)", argument)
        if match:
            pins[_normalize_name(match.group(1))] = match.group(2)
        index += 1
    return pins


def _constraint_files(args: List[str]) -> List[str]:
    """Returns files named by ``--constraint``/``-c`` arguments."""
    files: List[str] = []
    index = 0
    while index < len(args):
        argument = args[index]
        if argument in ("-c", "--constraint"):
            assert index + 1 < len(args), "constraint option has no value"
            files.append(args[index + 1])
            index += 2
            continue
        if argument.startswith("--constraint="):
            files.append(argument.split("=", 1)[1])
        index += 1
    return files


def _read_exact_pins(path: Path) -> Dict[str, str]:
    """Reads a requirements file whose non-comment lines must all be exact pins."""
    pins: Dict[str, str] = {}
    for line_number, raw_line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        match = re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9_.-]*)==([^\s=;]+)", line)
        assert match, f"{path}:{line_number}: expected an exact name==version pin, got {line!r}"
        name = _normalize_name(match.group(1))
        assert name not in pins, f"{path}:{line_number}: duplicate pin for {name}"
        pins[name] = match.group(2)
    return pins


def _dockerfile_linter_installs() -> List[List[str]]:
    """Returns the ``uv pip install --system`` arguments from ``Dockerfile.test``."""
    text = (REPOSITORY_ROOT / "Dockerfile.test").read_text(encoding="utf-8")
    return _uv_pip_install_args(_dockerfile_instructions(text))


def test_test_image_pins_all_ci_linters_in_uv_pip_install_instruction() -> None:
    """``Dockerfile.test`` installs the pinned linters through ``uv pip install --system``."""
    installs = _dockerfile_linter_installs()
    assert installs, "Dockerfile.test has no RUN uv pip install --system instruction"
    pins: Dict[str, str] = {}
    for args in installs:
        pins.update(_direct_pins(args))

    assert set(pins) == set(CI_LINTERS)
    for linter in CI_LINTERS:
        assert pins[linter] == CI_LINTER_VERSIONS[linter]


def test_test_image_parser_requires_install_instruction_and_handles_single_line() -> None:
    """Pins echoed in a RUN echo or wrapped on one line are judged as installs, not text."""
    echoed = _dockerfile_instructions(
        "RUN echo \\\n    mypy==2.5.0 \\\n    pylint==4.2.0 \\\n    prospector==1.21.0\n"
    )
    assert not _uv_pip_install_args(echoed)

    single_line = _dockerfile_instructions(
        "RUN uv pip install --system mypy==2.5.0 pylint==4.2.0 prospector==1.21.0\n"
    )
    installs = _uv_pip_install_args(single_line)
    assert len(installs) == 1
    assert _direct_pins(installs[0]) == CI_LINTER_VERSIONS


def test_test_image_pins_full_linter_dependency_closure() -> None:
    """The linter install constrains every transitive dependency to an exact reviewed pin."""
    installs = _dockerfile_linter_installs()
    assert installs, "Dockerfile.test has no RUN uv pip install --system instruction"
    constraint_files = [name for args in installs for name in _constraint_files(args)]
    assert constraint_files == [_LINTERS_LOCK]
    lock_pins = _read_exact_pins(REPOSITORY_ROOT / _LINTERS_LOCK)

    direct_pins: Dict[str, str] = {}
    for args in installs:
        direct_pins.update(_direct_pins(args))
    assert set(direct_pins) == set(CI_LINTERS)
    assert len(lock_pins) > len(CI_LINTERS), "transitive linter dependencies are not pinned"
    for linter in CI_LINTERS:
        assert lock_pins.get(linter) == direct_pins[linter]


def test_quality_jobs_use_baked_linters_with_guarded_transition_installs() -> None:
    """Quality jobs skip installs on the rebuilt image and only guard-install exact pins until then."""
    workflow = _load_workflow("quality.yml")
    for job_name in ("mypy", "pylint", "codequality"):
        linter = "prospector" if job_name == "codequality" else job_name
        version = CI_LINTER_VERSIONS[linter]
        commands = "\n".join(_job_run_commands(workflow["jobs"][job_name]))
        lines = commands.splitlines()
        expected_install = (
            f"uv pip install --system --constraint {_LINTERS_LOCK} {linter}=={version}"
        )
        guarded_install = False
        for index in range(len(lines) - 2):
            if (
                lines[index].startswith("if ! python -c ")
                and lines[index].endswith("; then")
                and f"metadata.version('{linter}') != '{version}'" in lines[index]
                and lines[index + 1].strip() == expected_install
                and lines[index + 2].strip() == "fi"
            ):
                guarded_install = True
                break
        assert guarded_install, job_name
        assert commands.count(f"{linter}==") == 1, job_name


def test_worked_examples_runs_in_the_prebuilt_test_image_without_installs() -> None:
    """The drift check uses the prebuilt test image and its baked converter dependencies."""
    workflow = _load_workflow("worked-examples.yml")
    image_workflow = _load_workflow("docker-test-image.yml")
    test_image = image_workflow["env"]["TEST_IMAGE"]
    job = workflow["jobs"]["drift-check"]

    assert job["container"]["image"] == test_image
    assert workflow["permissions"]["packages"] == "read"
    steps = job["steps"]
    assert not any(str(step.get("uses", "")).startswith("actions/setup-python") for step in steps)
    assert "pip install" not in "\n".join(_job_run_commands(job))
