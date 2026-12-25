"""Tests for the list of test files that Pants leaves out and the workflow ``tests (pants)`` runs in a job of its own."""

import re
from pathlib import Path

import pytest
import yaml

from scripts.ci_repository_tests import RepositoryTestError, RepositoryTests

pytestmark = pytest.mark.base


def write_build(root: Path, folder: str, text: str, *files: str) -> Path:
    """Write a BUILD file with *text* and the empty test *files* beside it, and return the path of the BUILD file."""
    directory = root / folder
    directory.mkdir(parents=True)
    for name in files:
        (directory / name).touch()
    build_file = directory / "BUILD"
    build_file.write_text(text, encoding="utf-8")
    return build_file


def test_only_the_files_with_the_tag_are_listed(tmp_path: Path) -> None:
    """Catches a file listed for another tag, and one missed because its entry has more fields than the tags."""
    build_file = write_build(
        tmp_path,
        "tests",
        'python_sources()\npython_tests(name="tests", overrides={\n'
        '    "test_sizes.py": {"dependencies": ["scripts:data"], "tags": ["slow", "repo_lint"]},\n'
        '    "test_other.py": {"tags": ["excluded_from_pr"]},\n'
        '    "test_plain.py": {"dependencies": ["scripts:data"]},\n'
        '    "test_lint.py": {"tags": ["repo_lint"]},\n})\n',
        "test_sizes.py", "test_other.py", "test_plain.py", "test_lint.py",
    )
    assert RepositoryTests.of_build_file(build_file) == [tmp_path / "tests" / "test_sizes.py", tmp_path / "tests" / "test_lint.py"]


@pytest.mark.parametrize(
    "text",
    [
        'python_tests(name="tests", tags=["repo_lint"])\n',
        'python_tests(name="tests", overrides={("test_a.py", "test_b.py"): {"tags": ["repo_lint"]}})\n',
        'TAGS = ["repo_lint"]\npython_tests(name="tests", overrides={"test_a.py": {"tags": TAGS}})\n',
    ],
    ids=["a whole target", "an entry of two files", "a name for the tags"],
)
def test_a_tag_the_script_cannot_read_is_an_error(tmp_path: Path, text: str) -> None:
    """Catches a tag that takes a file out of Pants while the list stays silent, so that the file runs nowhere."""
    with pytest.raises(RepositoryTestError, match="uses the tag repo_lint 1 times, and 0 of them"):
        RepositoryTests.of_build_file(write_build(tmp_path, "tests", text, "test_a.py", "test_b.py"))


def test_a_file_that_does_not_exist_is_an_error(tmp_path: Path) -> None:
    """Catches an entry left behind by a renamed test file."""
    build_file = write_build(tmp_path, "tests", 'python_tests(name="tests", overrides={"test_gone.py": {"tags": ["repo_lint"]}})\n')
    with pytest.raises(RepositoryTestError, match="test_gone.py"):
        RepositoryTests.of_build_file(build_file)


def test_the_files_of_every_folder_are_listed_relative_to_the_repository(tmp_path: Path) -> None:
    """Catches a BUILD file in a folder below ``tests/`` that is not read."""
    text = 'python_tests(name="tests", overrides={"test_a.py": {"tags": ["repo_lint"]}})\n'
    write_build(tmp_path, "tests/rules", text, "test_a.py")
    write_build(tmp_path, "tests/economics", text, "test_a.py")
    assert RepositoryTests.of_repository(tmp_path) == ["tests/economics/test_a.py", "tests/rules/test_a.py"]


def test_a_repository_without_such_a_file_is_an_error(tmp_path: Path) -> None:
    """Catches an empty list, with which pytest would run the whole suite."""
    write_build(tmp_path, "tests", 'python_tests(name="tests")\n')
    with pytest.raises(RepositoryTestError, match="no BUILD file"):
        RepositoryTests.of_repository(tmp_path)


def test_the_workflow_runs_exactly_what_pants_leaves_out_for_the_tag() -> None:
    """Catches a Pants command that leaves out another tag, and a job that no longer takes its files from the script."""
    assert "tests/test_ci_repository_tests.py" in RepositoryTests.of_repository(RepositoryTests.ROOT), "this file reads the repository too"
    workflow = yaml.safe_load((RepositoryTests.ROOT / ".github" / "workflows" / "tests-pants.yml").read_text(encoding="utf-8"))
    commands = {name: "\n".join(step.get("run", "") for step in job["steps"]) for name, job in workflow["jobs"].items()}
    pants_runs = re.findall(r"^ *pants .* test .*$", commands["pants-test"], flags=re.MULTILINE)
    assert pants_runs and all(f"--tag=-{RepositoryTests.TAG} " in command for command in pants_runs)
    assert 'files="$(python scripts/ci_repository_tests.py)"' in commands["repository-tests"]
    assert workflow["jobs"]["repository-tests"]["if"] == workflow["jobs"]["pants-test"]["if"], "both run for the same events"
