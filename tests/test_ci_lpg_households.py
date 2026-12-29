"""Tests for how the CI workflows get their LoadProfileGenerator households: the key, the source, the counts and the cap.

The workflows run on GitHub only, so the rules that keep the key from strangers and the households off the runners are read
from the files (``.github/actions/lpg-households``).
"""

import os
import pathlib
import re
import subprocess
from typing import Any, ClassVar, Dict, Iterator, List, Tuple

import pytest
import yaml

from hisim.caching.checkout import CheckoutCache

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"

pytestmark = pytest.mark.base


class Workflows:
    """The committed workflows, read as data."""

    ROOT: ClassVar[pathlib.Path] = pathlib.Path(__file__).resolve().parents[1]
    ACTION: ClassVar[str] = "./.github/actions/lpg-households"
    #: The secret, its value and the one expression that tells whether it is there.
    KEY: ClassVar[str] = "RENOVISOR_LPG_KEY"
    VALUE: ClassVar[str] = "${{ secrets.RENOVISOR_LPG_KEY }}"
    IS_THERE: ClassVar[str] = "${{ secrets.RENOVISOR_LPG_KEY != '' }}"
    #: What a step runs when it runs simulations, and what must be in its command so that no household is computed there.
    SIMULATING: ClassVar[Dict[str, str]] = {
        r"\bpytest\b.* -m ": "--lpg-counts-out",
        r"\bpants\b.* test .*-- -m ": "--lpg-counts-out",
        r"scripts/golden_check\.py": "--lpg-source PYLPG_SERVICE",
        r"scripts/golden_update\.py (?!--manifest-only)": "--lpg-source PYLPG_SERVICE",
    }

    @classmethod
    def all(cls) -> Dict[str, Dict[Any, Any]]:
        """Return every workflow by the name of its file. Its keys are strings but for ``on``, which YAML 1.1 reads as true."""
        files = sorted((cls.ROOT / ".github" / "workflows").glob("*.yml"))
        return {path.stem: yaml.safe_load(path.read_text(encoding="utf-8")) for path in files}

    @classmethod
    def strings(cls, value: Any, path: Tuple[Any, ...] = ()) -> Iterator[Tuple[Tuple[Any, ...], str]]:
        """Yield every string of a YAML value with the keys that lead to it."""
        if isinstance(value, dict):
            for key, inner in value.items():
                yield from cls.strings(inner, (*path, key))
        elif isinstance(value, list):
            for number, inner in enumerate(value):
                yield from cls.strings(inner, (*path, number))
        elif isinstance(value, str):
            yield path, value

    @staticmethod
    def command(step: Dict[str, Any]) -> str:
        """Return the commands of a step in one line, without the shell's comment lines."""
        return " ".join(line for line in step.get("run", "").splitlines() if not line.lstrip().startswith("#"))

    @classmethod
    def simulates(cls, step: Dict[str, Any]) -> List[str]:
        """Return what a step's command must hold, one entry per kind of simulation it runs; none for any other step."""
        return [needed for pattern, needed in cls.SIMULATING.items() if re.search(pattern, cls.command(step))]

    @classmethod
    def simulating_jobs(cls) -> List[Tuple[str, str]]:
        """Return the workflow and the name of every job that runs simulations."""
        return [
            (name, job_name)
            for name, workflow in cls.all().items()
            for job_name, job in workflow["jobs"].items()
            if any(cls.simulates(step) for step in job.get("steps", []))
        ]


def test_no_workflow_runs_a_strangers_code_with_the_repositorys_secrets() -> None:
    """Catches ``pull_request_target``, or another trigger that hands the secrets to a run a fork's pull request starts.

    ``workflow_run`` and ``issue_comment`` are allowed where no code is checked out and the key is not named, as in
    ``rerun-not-acquired.yml``, which only calls GitHub's API.
    """
    for name, workflow in Workflows.all().items():
        triggers = set(workflow[True])
        assert "pull_request_target" not in triggers, name
        if triggers & {"workflow_run", "issue_comment"}:
            texts = [text for _path, text in Workflows.strings(workflow)]
            assert not [text for text in texts if "actions/checkout" in text or Workflows.KEY in text], name


def test_the_key_is_given_only_to_the_steps_that_simulate() -> None:
    """Catches the key in a whole job's environment, in a command line, or in a step that installs packages or uploads files."""
    for name, workflow in Workflows.all().items():
        for path, text in Workflows.strings(workflow):
            if f"secrets.{Workflows.KEY}" not in text:
                continue
            where = f"{name}: {'.'.join(map(str, path))}"
            if path[-1] == "has-key":
                assert text == Workflows.IS_THERE, where
            elif path[-2] == "secrets":
                assert text == Workflows.VALUE and "uses" in workflow["jobs"][path[1]], where
            else:
                assert path[-2:] == ("env", Workflows.KEY) and path[2] == "steps" and text == Workflows.VALUE, where
                assert Workflows.simulates(workflow["jobs"][path[1]]["steps"][path[3]]), where


def test_every_step_that_simulates_names_the_service_and_has_the_key() -> None:
    """Catches a job, a new one for example, whose households would be computed on the runner."""
    assert len(Workflows.simulating_jobs()) == 7, "a job that simulates was added or lost: check it by the rules of the action"
    for name, job_name in Workflows.simulating_jobs():
        for step in Workflows.all()[name]["jobs"][job_name]["steps"]:
            for needed in Workflows.simulates(step):
                assert needed in Workflows.command(step), f"{name}/{job_name}/{step['name']}"
                assert step["env"][Workflows.KEY] == Workflows.VALUE, f"{name}/{job_name}/{step['name']}"


def test_what_the_key_check_says_reaches_every_pytest() -> None:
    """Catches ``--lpg-key-required`` lost between the action and pytest, so that a missing secret skips tests in a green run."""
    action = yaml.safe_load((Workflows.ROOT / Workflows.ACTION / "action.yml").read_text(encoding="utf-8"))
    [check] = [step for step in action["runs"]["steps"] if "check_key.sh" in step.get("run", "")]
    assert action["outputs"]["pytest-args"]["value"] == f"${{{{ steps.{check['id']}.outputs.pytest_args }}}}", "the name check_key.sh writes"

    pytest_steps = 0
    for name, job_name in Workflows.simulating_jobs():
        steps = Workflows.all()[name]["jobs"][job_name]["steps"]
        [key_check] = [step for step in steps if step.get("uses") == Workflows.ACTION and step["with"]["mode"] == "check-key"]
        for step in steps:
            if "--lpg-counts-out" not in Workflows.simulates(step):
                continue
            pytest_steps += 1
            command = Workflows.command(step)
            for variable, value in step["env"].items():
                command = command.replace(f"${variable}", str(value))
            assert f"${{{{ steps.{key_check.get('id')}.outputs.pytest-args }}}}" in command, f"{name}/{job_name}/{step['name']}"
    assert pytest_steps == 6, "the tests, the same tests and the full years in Pants, the files Pants leaves out, and the two steps of the assemblies' nightly tier"


def test_every_job_that_simulates_checks_the_key_first_and_uploads_its_count_before_the_cache_is_cleared() -> None:
    """Catches a job that finds out about a missing secret after an hour, or whose count never reaches the closing job."""
    scopes = []
    for name, job_name in Workflows.simulating_jobs():
        steps = Workflows.all()[name]["jobs"][job_name]["steps"]
        modes = [step["with"]["mode"] if step.get("uses") == Workflows.ACTION else "" for step in steps]
        first = next(number for number, step in enumerate(steps) if Workflows.simulates(step))
        last = max(number for number, step in enumerate(steps) if Workflows.simulates(step))
        saves = [number for number, step in enumerate(steps) if step.get("uses") == "./.github/actions/hisim-cache" and step["with"]["mode"] == "save"]
        assert modes.index("check-key") < first, job_name
        upload = modes.index("upload-counts")
        assert last < upload and all(upload < save for save in saves), job_name
        assert steps[upload]["if"] == "always()" and "continue-on-error" not in steps[upload], job_name
        scopes.append(steps[upload]["with"]["scope"])
        assert scopes[-1].startswith(name), "the scope names the workflow, as one run may call several"
    assert len(set(scopes)) == len(scopes)


def test_every_workflow_that_simulates_or_calls_one_that_does_ends_with_the_cap() -> None:
    """Catches a workflow without the closing job, a job it does not wait for, one that runs after a cancellation, or another cap than 5, and 10 at night."""
    simulating: Dict[str, List[str]] = {}
    for name, job_name in Workflows.simulating_jobs():
        simulating.setdefault(name, []).append(job_name)
    called = {f"./.github/workflows/{name}.yml" for name in simulating}
    for name, workflow in Workflows.all().items():
        callers = [job_name for job_name, job in workflow["jobs"].items() if job.get("uses") in called]
        if not callers and name not in simulating:
            continue
        cap = workflow["jobs"]["closing-checks" if name == "tests-pants" else "lpg-profile-cap"]
        assert set(simulating.get(name, []) + callers) <= set(cap["needs"]), name
        # After a failed job too, but not after a cancellation: nothing is counted then, and the job would fail for that.
        assert cap["if"].startswith("${{ !cancelled()"), name
        assert cap["steps"][-1].get("if", "${{ !cancelled() }}") == "${{ !cancelled() }}", name
        assert cap["steps"][-1]["with"] == {"mode": "cap", "cap": "10" if "nightly" in name else "5"}, name
        # A called workflow leaves the counting to its caller, whose name github.workflow is then.
        assert ("workflow_call" in workflow[True]) == (f"github.workflow == '{workflow['name']}'" in cap["if"]), name
        for job_name in callers:
            assert workflow["jobs"][job_name]["secrets"] in ("inherit", {Workflows.KEY: Workflows.VALUE}), f"{name}/{job_name}"


class Scripts:
    """Runs the shell scripts of the actions as a runner does."""

    @classmethod
    def run(cls, script: str, folder: pathlib.Path, **environment: str) -> Tuple[int, str, str]:
        """Return the exit code of a script of the households' action, what it printed, and what it wrote as the step's outputs."""
        return cls.bash([str(Workflows.ROOT / ".github" / "actions" / "lpg-households" / script)], folder, **environment)

    @classmethod
    def run_cache_step(cls, step_id: str, folder: pathlib.Path, **environment: str) -> Tuple[int, str, str]:
        """Do the same for the commands of a step of the cache's action, named by its id."""
        action = yaml.safe_load((Workflows.ROOT / ".github" / "actions" / "hisim-cache" / "action.yml").read_text(encoding="utf-8"))
        [commands] = [step["run"] for step in action["runs"]["steps"] if step.get("id") == step_id]
        return cls.bash(["-eo", "pipefail", "-c", commands], folder, **environment)

    @staticmethod
    def bash(arguments: List[str], folder: pathlib.Path, **environment: str) -> Tuple[int, str, str]:
        """Run bash in a folder and return its exit code, what it printed, and what it wrote as the step's outputs."""
        output = folder / "output"
        output.touch()
        completed = subprocess.run(
            ["bash", *arguments],
            cwd=folder, env={"PATH": os.environ["PATH"], "GITHUB_OUTPUT": str(output), **environment}, capture_output=True, text=True, check=False,
        )
        return completed.returncode, completed.stdout + completed.stderr, output.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("has_key", "without_secrets", "exit_code", "printed", "pytest_args"),
    [
        ("true", "false", 0, "The key of the pylpg service is there", "--lpg-key-required"),
        ("false", "true", 0, "::warning title=No key for the pylpg service::GitHub gives this pull request no secrets", ""),
        ("false", "false", 1, "::error title=No key for the pylpg service::The repository secret RENOVISOR_LPG_KEY is missing", None),
    ],
)
def test_a_missing_key_is_a_warning_for_a_stranger_and_an_error_for_us(
    tmp_path: pathlib.Path, has_key: str, without_secrets: str, exit_code: int, printed: str, pytest_args: Any
) -> None:
    """Catches CI that turns green because the secret is gone, or a fork's pull request that cannot pass at all."""
    code, told, outputs = Scripts.run("check_key.sh", tmp_path, HAS_KEY=has_key, WITHOUT_SECRETS=without_secrets)

    assert code == exit_code and printed in told
    assert outputs == ("" if pytest_args is None else f"pytest_args={pytest_args}\n")


def test_the_counts_of_a_job_are_collected_from_the_cache_and_the_session(tmp_path: pathlib.Path) -> None:
    """Catches a count left behind, or a job without one that looks like a job that never ran."""
    folders = (f"{CheckoutCache.DIRECTORY_NAME}/lpg/newly_computed", "results/lpg_newly_computed", "results/p3/cache/lpg/newly_computed")
    for number, folder in enumerate(folders):
        (tmp_path / folder).mkdir(parents=True)
        (tmp_path / folder / "77.jsonl").write_text(f"{number}\n", encoding="utf-8")
    (tmp_path / "results" / "other.jsonl").write_text("not a count\n", encoding="utf-8")

    assert Scripts.run("collect_counts.sh", tmp_path, COUNTS=str(tmp_path / "counts"), SCOPE="tests-base")[0] == 0
    collected = tmp_path / "counts" / "tests-base"
    assert sorted(path.read_text(encoding="utf-8") for path in collected.glob("*.jsonl")) == ["0\n", "1\n", "2\n"]

    (tmp_path / "nothing").mkdir()
    assert Scripts.run("collect_counts.sh", tmp_path / "nothing", COUNTS=str(tmp_path / "counts"), SCOPE="tests-empty")[0] == 0
    assert [path.name for path in (tmp_path / "counts").rglob("*")] == ["tests-empty", "README.txt"]


def test_the_shared_cache_keeps_the_entries_and_neither_lock_files_nor_counts(tmp_path: pathlib.Path) -> None:
    """Catches the lock files or the counts of one run packed for the other runs, or kept when an older cache still holds them."""
    kept = ("pv_series_1.cache", "pv_series_1.cache.meta", "pylpg/11.0/LPG_linux/SimEngine2")
    never_kept = ("locks/pv_series_1.lock", "lpg/locks/1.lock", "lpg/newly_computed/77.jsonl", "pylpg_work/C1/calcspec.json", "pylpg/.11.0.1.partial/a")
    cache = tmp_path / CheckoutCache.DIRECTORY_NAME
    for name in kept + never_kept:
        (cache / name).parent.mkdir(parents=True, exist_ok=True)
        (cache / name).write_text(name, encoding="utf-8")
    work = tmp_path / "work"

    assert Scripts.run_cache_step("additions", tmp_path, WORK=str(work))[0] == 0
    assert (work / "additions.txt").read_text(encoding="utf-8").splitlines() == [f"./{name}" for name in kept]

    code, told, outputs = Scripts.run_cache_step("merged", tmp_path, WORK=str(work), PREFIX="cache-", MATCHED="", FRESH="false", DOWNLOAD="skipped")
    assert code == 0 and "save=true" in outputs, told
    assert sorted(path.relative_to(cache).as_posix() for path in cache.rglob("*") if path.is_file()) == sorted(kept)


def test_a_list_of_new_files_that_cannot_be_made_fails_the_step_and_an_empty_one_does_not(tmp_path: pathlib.Path) -> None:
    """Catches a broken comparison taken for "nothing new", which would leave a job's entries out of the shared cache unseen."""
    lock = tmp_path / CheckoutCache.DIRECTORY_NAME / "locks" / "a.lock"
    lock.parent.mkdir(parents=True)
    lock.touch()
    work = tmp_path / "work"

    code, told, outputs = Scripts.run_cache_step("additions", tmp_path, WORK=str(work))
    assert code == 0 and "has_additions=false" in outputs, told

    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "comm").write_text("#!/bin/sh\nexit 2\n", encoding="utf-8")
    (tools / "comm").chmod(0o755)
    assert Scripts.run_cache_step("additions", tmp_path, WORK=str(work), PATH=f"{tools}{os.pathsep}{os.environ['PATH']}")[0] != 0
