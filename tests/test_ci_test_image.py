"""Contract tests for linters pre-baked into the CI test image and their workflow usage."""

from __future__ import annotations

import re
import shlex
from pathlib import Path
from typing import Any, Dict, List, Set

import pytest
import yaml

pytestmark = pytest.mark.base

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
PINNED_LINTER_VERSIONS = {"pylint": "4.2.1", "ruff": "0.17.8", "prospector": "1.21.0"}
UNPINNED_LINTERS = ("mypy",)
_LINTERS_LOCK = "requirements-ci-linters.txt"
_RUNTIME_REQS = "requirements.txt"
_SHARED_RUNTIME_PACKAGES = frozenset(
    {"dill", "mypy_extensions", "packaging", "pyyaml", "snowballstemmer", "typing_extensions"}
)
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


def _positional_requirements(args: List[str]) -> List[str]:
    """Extracts positional requirement arguments, skipping flags and their values."""
    requirements: List[str] = []
    index = 0
    while index < len(args):
        argument = args[index]
        if argument in _OPTIONS_WITH_VALUES:
            index += 2
            continue
        if argument.startswith("-"):
            index += 1
            continue
        requirements.append(argument)
        index += 1
    return requirements


def _direct_pins(args: List[str]) -> Dict[str, str]:
    """Extracts ``name==version`` requirement arguments, ignoring option values."""
    pins: Dict[str, str] = {}
    for argument in _positional_requirements(args):
        match = re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9_.-]*)==([^\s;]+)", argument)
        if match:
            pins[_normalize_name(match.group(1))] = match.group(2)
    return pins


def _unpinned_names(args: List[str]) -> Set[str]:
    """Extracts bare package names without version specifiers."""
    names: Set[str] = set()
    for argument in _positional_requirements(args):
        if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", argument):
            names.add(_normalize_name(argument))
    return names


def _option_files(args: List[str], short_flag: str, long_flag: str) -> List[str]:
    """Returns files named by a ``-x`` / ``--long`` option in ``uv pip install`` arguments."""
    files: List[str] = []
    index = 0
    while index < len(args):
        argument = args[index]
        if argument in (short_flag, long_flag):
            assert index + 1 < len(args), f"{argument} option has no value"
            files.append(args[index + 1])
            index += 2
            continue
        if argument.startswith(f"{long_flag}="):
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


def _dockerfile_test_instructions() -> List[str]:
    """Returns joined instructions from ``Dockerfile.test``."""
    return _dockerfile_instructions((REPOSITORY_ROOT / "Dockerfile.test").read_text(encoding="utf-8"))


def test_test_image_unifies_runtime_and_linter_install_with_unpinned_mypy() -> None:
    """``Dockerfile.test`` resolves ``requirements.txt``, unpinned ``mypy``, and pinned linters in one install."""
    instructions = _dockerfile_test_instructions()
    installs = _uv_pip_install_args(instructions)
    assert len(installs) == 1, "expected one unified RUN uv pip install --system instruction"
    args = installs[0]

    assert _option_files(args, "-r", "--requirement") == [_RUNTIME_REQS]
    assert _option_files(args, "-c", "--constraint") == [_LINTERS_LOCK]
    assert _direct_pins(args) == PINNED_LINTER_VERSIONS
    assert _unpinned_names(args) == set(UNPINNED_LINTERS)

    install_index = next(
        idx for idx, inst in enumerate(instructions) if _uv_pip_install_args([inst])
    )
    for req_file in (_RUNTIME_REQS, _LINTERS_LOCK):
        copy_indices = [
            idx
            for idx, inst in enumerate(instructions)
            if inst.startswith("COPY ") and req_file in shlex.split(inst)
        ]
        assert copy_indices and min(copy_indices) < install_index, (
            f"COPY {req_file} must precede RUN uv pip install"
        )


def test_test_image_parser_requires_install_instruction_and_handles_single_line() -> None:
    """Pins echoed in a RUN echo or wrapped on one line are judged as installs, not text."""
    echoed = _dockerfile_instructions(
        "RUN echo \\\n    mypy \\\n    pylint==4.2.1 \\\n    ruff==0.17.8 \\\n    prospector==1.21.0\n"
    )
    assert not _uv_pip_install_args(echoed)

    single_line = _dockerfile_instructions(
        "RUN uv pip install --system -r requirements.txt mypy pylint==4.2.1 ruff==0.17.8 prospector==1.21.0\n"
    )
    installs = _uv_pip_install_args(single_line)
    assert len(installs) == 1
    assert _direct_pins(installs[0]) == PINNED_LINTER_VERSIONS
    assert _unpinned_names(installs[0]) == set(UNPINNED_LINTERS)


def test_test_image_constraints_pin_only_non_shared_linter_dependencies() -> None:
    """``requirements-ci-linters.txt`` pins the linter-only closure, not mypy or runtime deps."""
    lock_pins = _read_exact_pins(REPOSITORY_ROOT / _LINTERS_LOCK)
    assert len(lock_pins) > len(PINNED_LINTER_VERSIONS), "transitive linter dependencies are not pinned"
    for linter, version in PINNED_LINTER_VERSIONS.items():
        assert lock_pins.get(linter) == version
    for unpinned in UNPINNED_LINTERS:
        assert unpinned not in lock_pins, f"{unpinned} must stay unpinned"
    assert not (_SHARED_RUNTIME_PACKAGES & set(lock_pins)), (
        f"shared runtime packages must not be pinned in {_LINTERS_LOCK}: "
        f"{sorted(_SHARED_RUNTIME_PACKAGES & set(lock_pins))}"
    )


def test_quality_jobs_use_baked_linters_with_clean_guarded_transition_installs() -> None:
    """Quality jobs skip installs on the rebuilt image and guard-install cleanly until then."""
    workflow = _load_workflow("quality.yml")

    mypy_commands = "\n".join(_job_run_commands(workflow["jobs"]["mypy"]))
    assert "importlib.util.find_spec('mypy')" in mypy_commands
    assert "uv pip install --system mypy" in mypy_commands
    assert "mypy==" not in mypy_commands

    for job_name, linter in (("pylint", "pylint"), ("codequality", "ruff"), ("codequality", "prospector")):
        version = PINNED_LINTER_VERSIONS[linter]
        commands = "\n".join(_job_run_commands(workflow["jobs"][job_name]))
        assert "PackageNotFoundError" in commands, job_name
        assert f"m.version('{linter}')" in commands, job_name
        assert f"'{version}'" in commands, job_name  # in quotes only where the version is compared
        expected_install = (
            f"uv pip install --system --constraint {_LINTERS_LOCK} {linter}=={version}"
        )
        assert expected_install in commands, job_name
        assert commands.count(f"{linter}==") == 1, job_name


def test_worked_examples_runs_in_the_prebuilt_test_image_without_installs() -> None:
    """The drift check runs inside quality.yml's prebuilt test image using its baked converter dependencies."""
    workflow = _load_workflow("quality.yml")
    image_workflow = _load_workflow("docker-test-image.yml")
    test_image = image_workflow["env"]["TEST_IMAGE"]
    job = workflow["jobs"]["static-checks"]

    assert job["container"]["image"] == test_image
    assert workflow["permissions"]["packages"] == "read"
    steps = job["steps"]
    assert not any(str(step.get("uses", "")).startswith("actions/setup-python") for step in steps)
    worked_steps = [step for step in steps if "convert_worked_examples.py" in str(step.get("run", ""))]
    assert len(worked_steps) == 1
    assert "pip install" not in str(worked_steps[0].get("run", ""))


def test_every_workflow_with_a_job_in_the_test_image_may_download_it() -> None:
    """Catches a job in the image in a workflow without ``packages: read``, which ends with "Docker pull failed"."""
    workflows = [_load_workflow(path.name) for path in sorted((REPOSITORY_ROOT / ".github" / "workflows").glob("*.yml"))]
    in_the_image = [
        (job.get("permissions", workflow.get("permissions", {})), name)
        for workflow in workflows
        for name, job in workflow["jobs"].items()
        if isinstance(job.get("container"), dict) and "hisim-test" in job["container"]["image"]
    ]
    assert len(in_the_image) > 5, "the jobs in the image are found"
    assert not [name for permissions, name in in_the_image if permissions.get("packages") not in ("read", "write")]
