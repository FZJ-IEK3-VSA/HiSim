"""Tests of the command that checks a branch before it is pushed (``scripts/check_branch.py``)."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, ClassVar, Dict, List, Optional, Sequence, Set

import pytest

from scripts import check_branch as module
from scripts.check_branch import Branch, Checkout, Checks, PullRequestText, TextRules, Tools, check_branch, main

pytestmark = pytest.mark.base

GOOD_TEXT = "## Problem\n\nx\n\n## What was done\n\ny\n\n## Result\n\nz\n"


class Repository:
    """A clone with the branch ``feature`` checked out on top of the remote's ``main``."""

    def __init__(self, folder: Path) -> None:
        """Create the remote and the clone; both branches start at the same commit."""
        remote = folder / "remote.git"
        self.root = folder / "clone"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
        subprocess.run(["git", "clone", "-q", str(remote), str(self.root)], check=True, capture_output=True)
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.org")
        self.commit({"kept.md": "a\n", "removed.md": "b\n"}, "start")
        self.git("push", "-q", "origin", "main")
        self.git("switch", "-q", "-c", "feature")

    def git(self, *args: str) -> str:
        """Run git in the clone."""
        return subprocess.run(["git", "-C", str(self.root), *args], check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, files: Dict[str, str], message: str) -> None:
        """Write files and commit them."""
        for name, text in files.items():
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text(text, encoding="utf-8")
            self.git("add", name)
        self.git("commit", "-q", "-m", message)

    def check(self, pull_request: Optional[PullRequestText] = PullRequestText("feature", "main", GOOD_TEXT)) -> Dict[str, List[str]]:
        """Check the branch against ``main``."""
        return check_branch(Checkout(self.root), "main", Tools(self.root / "tools", self.root), pull_request)


@pytest.fixture(name="repository")
def fixture_repository(tmp_path: Path) -> Repository:
    """A clone with an empty branch."""
    return Repository(tmp_path)


def _branch(root: Path, *files: str) -> Branch:
    """A branch that changes these files."""
    return Branch(root, files, files, ())


def _names(root: Path, *files: str) -> List[str]:
    """The checks a branch with these files gets."""
    return list(Checks(_branch(root, *files), Tools(root, root)).selected())


class TestTheTexts:
    """The rules for commit messages, pull request texts, beads and the release history."""

    def test_a_complete_pull_request_text_has_no_fault(self) -> None:
        """Headings may be written as headings or in bold, and the second one in short."""
        for heading in ("## What was done", "## Done", "**Done.**", "**What was done**"):
            assert not TextRules.pull_request_text(GOOD_TEXT.replace("## What was done", heading))

    @pytest.mark.parametrize(
        "old, new, fault",
        [
            ("## Result", "The Result", "the section 'Result' is missing"),
            ("## What was done", "It is done", "the section 'What was done' is missing"),
            ("x", "https://claude.ai/code/session_01", "it links to an agent session"),
        ],
    )
    def test_each_fault_of_a_pull_request_text_is_named(self, old: str, new: str, fault: str) -> None:
        """One fault at a time."""
        assert TextRules.pull_request_text(GOOD_TEXT.replace(old, new, 1)) == [fault]

    def test_a_commit_message_must_not_link_to_a_session(self) -> None:
        """The fault names the commit by its title; the trailer of the author is allowed."""
        messages = ["Good\n\nCo-Authored-By: X <x@example.org>", "Bad\n\nClaude-Session: https://example.org/1"]
        assert TextRules.commit_messages(messages) == ["the commit 'Bad' links to an agent session"]

    def test_beads_stand_in_the_string_order_of_their_ids(self) -> None:
        """``.10`` stands before ``.9``; a bead twice is a fault as well."""
        def faults(*ids: str) -> List[str]:
            return TextRules.beads([json.dumps({"id": bead}) for bead in ids] + [""])

        assert not faults("hisim-a.10", "hisim-a.9", "hisim-b")
        assert faults("hisim-a.9", "hisim-a.10") == ["the bead hisim-a.10 stands after hisim-a.9"]
        assert faults("hisim-a", "hisim-a") == ["the bead hisim-a stands after hisim-a"]

    def test_a_conflict_left_in_the_beads_is_a_fault(self) -> None:
        """Not an abort of the whole command."""
        assert TextRules.beads([json.dumps({"id": "hisim-a"}), "<<<<<<< HEAD"]) == ["line 2 is no bead: <<<<<<< HEAD"]

    def test_the_release_history_is_left_alone(self) -> None:
        """An entry in a pull request is a fault."""
        assert TextRules.release_history(["HISTORY.rst"]) and not TextRules.release_history(["README.md"])


class TestWhichChecksRun:
    """The files a branch changes decide."""

    ALWAYS: ClassVar = ["commit messages", "release history"]

    def test_a_text_change_gets_the_text_rules_only(self, tmp_path: Path) -> None:
        """No linter reads a specification."""
        assert _names(tmp_path, "roadmap/plan.md") == self.ALWAYS

    def test_beads_are_read_when_they_change(self, tmp_path: Path) -> None:
        """They are no Python and concern no linter."""
        assert _names(tmp_path, TextRules.BEADS) == [*self.ALWAYS, "beads"]

    def test_a_change_of_the_model_gets_everything(self, tmp_path: Path) -> None:
        """All linters, all mypy runs, semgrep and the translation map."""
        names = _names(tmp_path, "hisim/building.py")
        assert {"check_file_size", "check_config_attrs", "check_criteria", "component_records", "mypy hisim", "mypy tests", "mypy examples"} <= set(names)
        assert {"pylint", "ruff", "prospector", "semgrep", "translation map", "tests of the whole repository"} <= set(names)

    @pytest.mark.parametrize(
        "file, expected",
        [
            (".semgrep/no_print.yml", {"semgrep"}),
            ("pylintrc-critical-only", {"pylint", "lint rules"}),
            ("pyproject.toml", {"ruff", "lint rules"}),
            (".prospector.yml", {"lint rules", *(f"prospector {path}" for path in Checks.PROSPECTED)}),
            ("scripts/lint_rule_examples.yaml", {"lint rules"}),
            (Tools.PINS, {"pylint", "ruff", "lint rules", *(f"prospector {path}" for path in Checks.PROSPECTED)}),
        ],
    )
    def test_a_changed_rule_runs_its_linter_on_everything(self, tmp_path: Path, file: str, expected: Set[str]) -> None:
        """A new rule can find faults in files the branch does not change; a broken one stops the linter."""
        assert {name for name in _names(tmp_path, file) if name.startswith(("semgrep", "pylint", "ruff", "prospector", "lint"))} == expected

    @pytest.mark.parametrize(
        "file, runs",
        [("hisim/components/heat_pump.py", True), ("energy_systems/assemblies/heating/boiler.assembly.yaml", True), ("roadmap/plan.md", False)],
    )
    def test_the_assemblies_are_tested_when_a_device_or_a_file_of_theirs_changes(self, tmp_path: Path, file: str, runs: bool) -> None:
        """An older branch without assemblies is not asked for their tests."""
        assert "assemblies" not in _names(tmp_path, file)
        (tmp_path / "tests" / "assemblies").mkdir(parents=True)
        assert ("assemblies" in _names(tmp_path, file)) is runs

    @pytest.mark.parametrize("file, runs", [("tests/test_new.py", True), ("scripts/new.py", False), ("hisim/economics/prices.yaml", False)])
    def test_the_tests_of_the_whole_repository_run_for_code_they_read(self, tmp_path: Path, file: str, runs: bool) -> None:
        """They read ``hisim/`` and ``tests/``, no scripts and no data."""
        assert ("tests of the whole repository" in _names(tmp_path, file)) is runs

    @pytest.mark.parametrize("name", Checks.REPOSITORY_TESTS)
    def test_the_tests_of_the_whole_repository_exist(self, name: str) -> None:
        """The check leaves out a file that is missing, so a renamed one would no longer run and nobody would notice."""
        assert (Path(__file__).resolve().parents[1] / name).is_file()

    def test_a_deleted_python_file_calls_for_pylint(self, tmp_path: Path) -> None:
        """Other files may still import it."""
        branch = Branch(tmp_path, (), ("scripts/gone.py",), ())
        assert "pylint" in Checks(branch, Tools(tmp_path, tmp_path)).selected()

    def test_a_price_row_calls_for_the_translation_map_but_no_linter_of_python_files(self, tmp_path: Path) -> None:
        """A price is data, and the map shows it."""
        names = _names(tmp_path, "hisim/economics/prices.yaml")
        assert "translation map" in names and not {"pylint", "ruff", "prospector", "semgrep"} & set(names)

    def test_a_test_changes_nothing_on_the_translation_map(self, tmp_path: Path) -> None:
        """Rendering it takes minutes."""
        names = _names(tmp_path, "tests/renovisor/test_map.py")
        assert "ruff" in names and "translation map" not in names

    def test_editing_component_record_template_runs_component_record_tests(self, tmp_path: Path) -> None:
        """A branch editing the runtime component-record template runs its pytest module locally as CI does."""
        names = _names(tmp_path, "roadmap/templates/component_record_template.md")
        assert "component record tests" in names and "component_records" in names

    def test_the_scripts_are_linted_by_ruff_but_not_by_prospector(self, tmp_path: Path) -> None:
        """The CI does the same."""
        names = _names(tmp_path, "scripts/check_branch.py")
        assert {"pylint", "ruff"} <= set(names) and "prospector" not in names


class TestTheBranch:
    """What is read from git, on a small repository."""

    def test_deleted_files_are_changed_but_not_linted(self, repository: Repository) -> None:
        """A linter would fail on a file that is gone."""
        repository.commit({"new.py": "X = 1\n"}, "add")
        repository.git("rm", "-q", "removed.md")
        repository.git("commit", "-q", "-m", "remove")
        branch = Branch.of_checkout(Checkout(repository.root), "origin/main")
        assert branch.files == ("new.py",) and branch.changed_files == ("new.py", "removed.md")
        assert branch.commit_messages == ("remove", "add")

    def test_a_good_branch_has_no_faults(self, repository: Repository) -> None:
        """Every check that ran is listed."""
        repository.commit({"kept.md": "c\n"}, "change")
        assert repository.check() == {"pull request text": [], "commit messages": [], "release history": []}

    def test_the_faults_of_the_commits_reach_the_result(self, repository: Repository, monkeypatch: pytest.MonkeyPatch) -> None:
        """A session link in one message and an entry in the release history; the linters are left out."""
        monkeypatch.setattr(Checks, "command", lambda *_arguments: [])
        repository.commit({"HISTORY.rst": "new\n"}, "change\n\nClaude-Session: https://example.org/1")
        found = repository.check()
        assert len(found["commit messages"]) == 1 and len(found["release history"]) == 1

    def test_uncommitted_changes_stop_the_check(self, repository: Repository) -> None:
        """The other checks would judge a state that is not pushed."""
        (repository.root / "kept.md").write_text("d\n", encoding="utf-8")
        assert repository.check() == {"working folder": ["not committed: kept.md"]}

    def test_a_forgotten_new_file_stops_the_check(self, repository: Repository) -> None:
        """The linters here would read it, the CI would not have it; a file outside the code is nobody's concern."""
        repository.commit({"kept.md": "c\n"}, "change")
        (repository.root / "notes.txt").write_text("mine\n", encoding="utf-8")
        assert "working folder" not in repository.check()
        (repository.root / "hisim" / "new").mkdir(parents=True)
        (repository.root / "hisim" / "new" / "helper.py").touch()
        assert repository.check() == {"working folder": ["not added to git: hisim/new/helper.py"]}

    def test_another_branch_than_the_pull_requests_stops_the_check(self, repository: Repository) -> None:
        """The text of one pull request says nothing about the code of another."""
        assert repository.check(PullRequestText("other", "main", GOOD_TEXT)) == {
            "working folder": ["'feature' is checked out, not 'other', the branch of the pull request"]
        }

    def test_a_correction_on_top_of_the_pull_request_needs_no_branch(self, repository: Repository) -> None:
        """A worktree without a branch passes on top of the pull request's last commit, and not below it."""
        repository.commit({"kept.md": "c\n"}, "change")
        repository.git("push", "-q", "origin", "feature")
        repository.git("switch", "-q", "--detach")
        repository.commit({"kept.md": "d\n"}, "correction")
        assert "working folder" not in repository.check()
        repository.git("switch", "-q", "--detach", "HEAD~2")
        assert repository.check() == {
            "working folder": ["what is checked out does not contain the last commit of 'feature', the branch of the pull request"]
        }

    def test_a_branch_behind_its_base_is_a_fault_before_it_has_a_pull_request(self, repository: Repository) -> None:
        """The base got a commit the branch does not contain; only the remote knows it. Later Seneschal merges it in."""
        repository.commit({"kept.md": "c\n"}, "change")
        repository.git("switch", "-q", "main")
        repository.commit({"other.md": "e\n"}, "meanwhile")
        repository.git("push", "-q", "origin", "main")
        repository.git("reset", "-q", "--hard", "HEAD~1")
        repository.git("switch", "-q", "feature")
        assert repository.check(None)["base"] == ["the branch does not contain the last commit of main"]
        assert "base" not in repository.check()


class TestRunning:
    """How the programs are run and how the tools get there."""

    def test_a_program_that_fails_shows_its_last_lines(self, tmp_path: Path) -> None:
        """A program that succeeds shows nothing, one that fails silently is a fault too."""
        checks = Checks(_branch(tmp_path), Tools(tmp_path, tmp_path))

        def faults(code: str) -> List[str]:
            return checks.command([sys.executable, "-c", code])

        assert not faults("print('fine')")
        assert faults("print(*range(100), sep='\\n'); raise SystemExit(1)") == [str(number) for number in range(60, 100)]
        for code in (2, 7):  # mypy ends with 2 when it cannot read its configuration, semgrep with 7
            assert faults(f"raise SystemExit({code})") == [f"it ended with {code} and printed nothing"]

    def test_the_packages_and_programs_of_the_tools_folder_come_first(self, tmp_path: Path) -> None:
        """Otherwise the installed versions would lint."""
        checks = Checks(_branch(tmp_path / "repository"), Tools(tmp_path, tmp_path))
        (tmp_path / "repository").mkdir()
        show = "import os; print(os.environ['PYTHONPATH']); print(os.environ['PATH']); raise SystemExit(1)"
        python_path, path = checks.command([sys.executable, "-c", show], tmp_path / "x")
        assert python_path.split(os.pathsep)[:2] == [str(tmp_path / "x"), str(tmp_path / "repository")]
        assert path.split(os.pathsep)[0] == str(tmp_path / "x" / "bin")

    def test_an_outdated_translation_map_is_a_fault_and_the_new_page_stays(self, repository: Repository, monkeypatch: pytest.MonkeyPatch) -> None:
        """A page that renders the same is none."""
        repository.commit({Checks.TRANSLATION_MAP: "old\n"}, "map")
        page = repository.root / Checks.TRANSLATION_MAP
        checks = Checks(_branch(repository.root, Checks.TRANSLATION_MAP), Tools(repository.root, repository.root))
        rendered = ["old\n"]

        def render(_checks: Checks, _arguments: Sequence[str]) -> List[str]:
            page.write_text(rendered[0], encoding="utf-8")
            return []

        monkeypatch.setattr(Checks, "command", render)
        find: Callable[[], List[str]] = checks.selected()["translation map"]
        assert not find()
        rendered[0] = "new\n"
        assert "out of date" in find()[0] and page.read_text(encoding="utf-8") == "new\n"

    def test_the_tools_are_installed_once_and_a_failed_installation_leaves_nothing(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """Other pins get another folder, so an old version never lints."""
        calls: List[Sequence[str]] = []
        exit_codes = [1, 0, 0]

        def pip(command: Sequence[str], **_options: object) -> "subprocess.CompletedProcess[str]":
            calls.append(command)
            Path(command[command.index("--target") + 1]).mkdir()
            return subprocess.CompletedProcess(command, exit_codes.pop(0), "", "no network")

        monkeypatch.setattr(module.subprocess, "run", pip)
        (tmp_path / Tools.PINS).write_text("pylint==1\n", encoding="utf-8")
        tools = Tools(tmp_path / "tools", tmp_path)
        with pytest.raises(RuntimeError, match="no network"):
            tools.linters()
        assert not list((tmp_path / "tools").iterdir())
        first = tools.linters()
        assert first.is_dir() and tools.linters() == first and len(calls) == 2
        (tmp_path / Tools.PINS).write_text("pylint==2\n", encoding="utf-8")
        assert tools.linters() != first

    def test_two_runs_that_install_together_do_not_disturb_each_other(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """The second one to finish uses the folder of the first."""
        (tmp_path / Tools.PINS).write_text("pylint==1\n", encoding="utf-8")
        tools = Tools(tmp_path / "tools", tmp_path)

        def pip(command: Sequence[str], **_options: object) -> "subprocess.CompletedProcess[str]":
            unfinished = Path(command[command.index("--target") + 1])
            unfinished.mkdir()
            shutil.copytree(unfinished, tmp_path / "tools" / unfinished.name)
            (tmp_path / "tools" / unfinished.name / "pylint").touch()
            return subprocess.CompletedProcess(command, 0, "", "")

        monkeypatch.setattr(module.subprocess, "run", pip)
        assert [file.name for file in tools.linters().iterdir()] == ["pylint"]


class TestTheProgramsThatRun:
    """Each check starts what the CI starts; the programs themselves are left out."""

    def test_the_commands_of_a_change_of_the_model(self, repository: Repository, monkeypatch: pytest.MonkeyPatch) -> None:
        """A linter without files, or without the option that lets it fail, would pass everything."""
        repository.commit({"hisim/changed.py": "X = 1\n", "scripts/new.py": "Y = 1\n", "tests/unchanged.py": "",
                           "tests/test_module_graph.py": "", "tests/assemblies/helpers.py": ""}, "all")
        started: List[str] = []

        def note(_checks: Checks, arguments: Sequence[str], _packages: object = None) -> List[str]:
            started.append(" ".join(arguments).replace(f"{sys.executable} ", "").replace("-m ", ""))
            return []

        monkeypatch.setattr(Checks, "command", note)
        monkeypatch.setattr(Tools, "linters", lambda _tools: Path("linters"))
        monkeypatch.setattr(Tools, "semgrep", lambda _tools: Path("sg"))
        Checks(_branch(repository.root, "hisim/changed.py", "scripts/new.py"), Tools(repository.root, repository.root)).run()

        assert sorted(started) == [
            "hisim.cli component-record check",
            "hisim.renovisor map",
            "linters/bin/ruff check hisim/changed.py scripts/new.py",
            "mypy --config-file mypy_moderate.ini --disable-error-code import-untyped tests/",
            "mypy --config-file mypy_moderate.ini examples/",
            "mypy -p hisim --config-file mypy.ini",
            "prospector hisim/changed.py",
            "pylint --jobs 0 --rcfile pylintrc-critical-only hisim/changed.py scripts/new.py "
            "tests/assemblies/helpers.py tests/test_module_graph.py tests/unchanged.py",
            "pytest -q -p no:cacheprovider tests/assemblies -k test_member_contract and s000",
            "pytest -q -p no:cacheprovider tests/test_module_graph.py",
            "scripts/check_config_attrs.py",
            "scripts/check_criteria.py",
            "scripts/check_file_size.py",
            "sg/bin/semgrep --config .semgrep/ --error --metrics=off hisim/",
        ]


class TestTheCommandLine:
    """The whole command, on the small repository."""

    @staticmethod
    def _run(repository: Repository, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], *arguments: str) -> Any:
        """Run it in the repository; return its exit code and what it printed."""
        monkeypatch.chdir(repository.root)
        code = main(arguments)
        return code, json.loads(capsys.readouterr().out)

    def test_the_exit_code_says_whether_there_is_a_fault(
        self, repository: Repository, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A script that pushes only after a good check relies on it."""
        repository.commit({"kept.md": "c\n"}, "change")
        assert self._run(repository, monkeypatch, capsys, "--base", "main") == (
            0, {"base": "main", "passed": ["base", "commit messages", "release history"], "faults": {}}
        )
        (repository.root / "kept.md").write_text("d\n", encoding="utf-8")
        assert self._run(repository, monkeypatch, capsys, "--base", "main") == (
            1, {"base": "main", "passed": [], "faults": {"working folder": ["not committed: kept.md"]}}
        )

    def test_a_pull_request_gives_its_base_and_its_text(
        self, repository: Repository, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Read from GitHub's answer."""
        repository.commit({"kept.md": "c\n"}, "change")
        answer = json.dumps({"headRefName": "feature", "baseRefName": "main", "body": "## Problem\n## Done\n"})
        run = subprocess.run

        def answered(program: Sequence[str], **options: Any) -> "subprocess.CompletedProcess[str]":
            if program[0] != "gh":
                return run(program, **options)
            return subprocess.CompletedProcess(program, 0 if program[3] == "7" else 1, answer, "no such pull request")

        monkeypatch.setattr(module.subprocess, "run", answered)
        code, printed = self._run(repository, monkeypatch, capsys, "--pr", "7")
        assert code == 1 and printed["base"] == "main"
        assert printed["faults"] == {"pull request text": ["the section 'Result' is missing"]}
        with pytest.raises(RuntimeError, match="no such pull request"):
            PullRequestText.of_number(8, PullRequestText.REPOSITORY)
