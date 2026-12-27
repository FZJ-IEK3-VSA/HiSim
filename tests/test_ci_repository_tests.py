"""Tests for the list of test files that Pants leaves out and the workflow ``tests (pants)`` runs in a job of its own."""

import re
from pathlib import Path
from typing import Dict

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
        '    "test_other.py": {"tags": ["golden_year"]},\n'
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
        '__defaults__({python_tests: dict(tags=["repo_lint"])})\n',
        'python_tests(name="tests", overrides={"test_a.py": {"dependencies": ["repo_lint"]}})\n',
    ],
    ids=["a whole target", "an entry of two files", "a name for the tags", "a default for a folder", "another field"],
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
    """Catches a BUILD file Pants reads and the script does not: deep in ``tests/``, outside it, or called ``BUILD.pants``."""
    text = 'python_tests(name="tests", overrides={"test_a.py": {"tags": ["repo_lint"]}})\n'
    write_build(tmp_path, "tests/rules/deep", text, "test_a.py")
    write_build(tmp_path, "tools", text, "test_a.py")
    build_file = write_build(tmp_path, "tests/economics", text, "test_a.py")
    build_file.rename(build_file.with_name("BUILD.pants"))
    assert RepositoryTests.of_repository(tmp_path) == ["tests/economics/test_a.py", "tests/rules/deep/test_a.py", "tools/test_a.py"]


def test_a_repository_without_such_a_file_is_an_error(tmp_path: Path) -> None:
    """Catches an empty list, with which pytest would run the whole suite."""
    write_build(tmp_path, "tests", 'python_tests(name="tests")\n')
    with pytest.raises(RepositoryTestError, match="no BUILD file"):
        RepositoryTests.of_repository(tmp_path)


class TestTheWorkflow:
    """The jobs of ``tests-pants.yml`` together run every test, and nothing in them can hide that one did not."""

    @staticmethod
    def jobs() -> Dict[str, dict]:
        """Return the jobs of the workflow."""
        jobs: Dict[str, dict] = yaml.safe_load((RepositoryTests.ROOT / ".github" / "workflows" / "tests-pants.yml").read_text(encoding="utf-8"))["jobs"]
        return jobs

    @classmethod
    def lines(cls, job: str) -> str:
        """Return the shell lines of a job, a continued line as one."""
        return "\n".join(step.get("run", "") for step in cls.jobs()[job]["steps"]).replace("\\\n", " ")

    def test_the_two_pants_commands_together_run_every_target_but_the_tagged_files(self) -> None:
        """Catches a tag both commands leave out, a command for a part of the targets, and one whose reports are missing."""
        tests, years = re.findall(r"^ *pants .* test .*$", self.lines("pants-test"), flags=re.MULTILINE)
        assert set(re.findall(r"--tag=(\S+)", tests)) == {f"-{RepositoryTests.TAG}", "-golden_year"}
        assert re.findall(r"--tag=(\S+)", years) == ["golden_year"]
        assert '-m "$MARKER_EXPR" ' in tests and "--process-execution-local-parallelism=1 " in years, "two years at once need too much memory"
        for command in (tests, years):
            assert re.search(r" :: +-- ", command) and "--changed" not in command
            assert ' --shard="${{ matrix.shard }}/16" ' in command and " --report " in command
        assert self.jobs()["pants-test"]["strategy"]["matrix"]["shard"] == list(range(16))

    def test_the_tagged_files_run_with_the_same_markers(self) -> None:
        """Catches a job that runs other files than the script names, or drops some of their tests by their marker."""
        [listing, run] = re.findall(r"^ *pytest .*$", self.lines("repository-tests"), flags=re.MULTILINE)
        assert '-m "$MARKER_EXPR" ' in listing and "--collect-only" in listing
        assert '-m "$MARKER_EXPR" ' in run and run.endswith(" $files")
        assert re.search(r'^ *files="\$\(python scripts/ci_repository_tests\.py\)"$', self.lines("repository-tests"), flags=re.MULTILINE)
        assert "tests/test_ci_repository_tests.py" in RepositoryTests.of_repository(RepositoryTests.ROOT), "this file reads the repository too"

    def test_a_failure_cannot_be_hidden(self) -> None:
        """Catches ``|| true``, ``continue-on-error`` and a closing job that does not wait for all reports."""
        jobs = self.jobs()
        for name in ("pants-test", "repository-tests", "closing-checks"):
            assert "||" not in self.lines(name), name
            assert "continue-on-error" not in jobs[name] and not [step for step in jobs[name]["steps"] if "continue-on-error" in step], name
        assert set(jobs["closing-checks"]["needs"]) == {"pants-test", "repository-tests"}
        after_a_failure_too = ("always()", "!cancelled()")
        conditions = {
            step.get("name"): step["if"]
            for name in jobs
            for step in jobs[name]["steps"]
            if "if" in step and not any(word in step["if"] for word in after_a_failure_too)
        }
        all_passed = "needs.pants-test.result == 'success' && needs.repository-tests.result == 'success'"
        assert conditions == {
            "Check BUILD files are up to date": "matrix.shard == 0",
            "Download the reports": all_passed,
            "Compare what ran with the list of all tests": all_passed,
        }, "a step left out for another reason would leave the run green"
        assert jobs["repository-tests"]["if"] == jobs["pants-test"]["if"], "both run for the same events"

    def test_a_pull_request_runs_the_tests_once(self) -> None:
        """A pull request from a fork runs them without Pants, every other one in Pants alone."""
        old = yaml.safe_load((RepositoryTests.ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8"))["jobs"]
        assert " ".join(old["changes"]["if"].split()).startswith("github.event_name != 'pull_request' || ( github.event.pull_request.head.repo.fork && (")
        assert all("changes" in job["needs"] for name, job in old.items() if name != "changes")
        assert "github.event.pull_request.head.repo.full_name == github.repository && (" in self.jobs()["pants-test"]["if"]
