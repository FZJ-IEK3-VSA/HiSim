"""Where the commit in every stored document comes from, and what it does when nothing says.

:class:`hisim.hisim_commit.HiSimCommit` is the provenance of three documents — the mapping
report, the capability document and ``economics_result.json`` — and it has to work in a container
image, which is not a git checkout. These cases pin the order of its three sources and the one
property none of them may break: a run is never failed, and no document becomes invalid, when no
source can say what commit this is.
"""

import re
import subprocess

import pytest

from hisim.energy_system.metadata import RunMetadata
from hisim.hisim_commit import HiSimCommit
from hisim.renovisor.report import FieldLine, MappingReport
from hisim.renovisor.vocabulary import ReportStatus


class TestHiSimCommit:
    """The three sources, in order, and the ``None`` that is a legitimate fourth answer."""

    #: A full-length hash, to check that the three sources end up spelled the same way.
    FULL_HASH = "0123456789abcdef0123456789abcdef01234567"

    @pytest.fixture(autouse=True)
    def forget_the_git_answer(self):
        """Every case asks git afresh: the lookup is remembered per process, and these cases move it."""
        HiSimCommit.forget()
        yield
        HiSimCommit.forget()

    @pytest.mark.base
    def test_the_baked_file_wins(self, tmp_path, monkeypatch):
        """``hisim/COMMIT`` is what the image was built from, so it answers before anything else."""
        monkeypatch.setattr(HiSimCommit, "ROOT", tmp_path)
        monkeypatch.setenv(HiSimCommit.COMMIT_VARIABLE, "from-the-environment")
        (tmp_path / "hisim").mkdir()
        (tmp_path / HiSimCommit.COMMIT_FILE).write_text(self.FULL_HASH + "\n", encoding="utf-8")
        assert HiSimCommit.of() == self.FULL_HASH[: HiSimCommit.SHORT_LENGTH]

    @pytest.mark.base
    def test_the_environment_is_read_when_the_file_is_absent(self, tmp_path, monkeypatch):
        """An image built without the file can still be told its revision by its orchestrator."""
        monkeypatch.setattr(HiSimCommit, "ROOT", tmp_path)
        monkeypatch.setenv(HiSimCommit.COMMIT_VARIABLE, self.FULL_HASH)
        assert HiSimCommit.of() == self.FULL_HASH[: HiSimCommit.SHORT_LENGTH]

    @pytest.mark.base
    def test_an_empty_file_does_not_shadow_the_environment(self, tmp_path, monkeypatch):
        """A marker file that says nothing is not an answer, and the next source is asked."""
        monkeypatch.setattr(HiSimCommit, "ROOT", tmp_path)
        monkeypatch.setenv(HiSimCommit.COMMIT_VARIABLE, "abc1234")
        (tmp_path / "hisim").mkdir()
        (tmp_path / HiSimCommit.COMMIT_FILE).write_text("   \n", encoding="utf-8")
        assert HiSimCommit.of() == "abc1234"

    @pytest.mark.base
    def test_no_source_at_all_is_none_rather_than_a_failure(self, tmp_path, monkeypatch):
        """Provenance never fails a calculation: an unknown commit is stated as unknown."""
        monkeypatch.setattr(HiSimCommit, "ROOT", tmp_path)
        monkeypatch.delenv(HiSimCommit.COMMIT_VARIABLE, raising=False)
        assert HiSimCommit.of() is None

    @pytest.mark.base
    def test_a_checkout_answers_with_a_short_hexadecimal_hash(self, monkeypatch):
        """In a developer checkout the answer is git's own short hash, and is shaped like one.

        The earlier version of this case asserted ``commit.strip() == commit``, which is true of
        every string, and branched on whether the machine happened to be a checkout — so no
        production mistake could fail it. What is checkable without a clock and without a network
        is the *shape*: seven to twelve hexadecimal digits, which is what ``git rev-parse
        --short`` produces and what :attr:`HiSimCommit.SHORT_LENGTH` trims a full hash to. The
        case skips where there is no checkout to ask, which is stated rather than tolerated.
        """
        monkeypatch.delenv(HiSimCommit.COMMIT_VARIABLE, raising=False)
        monkeypatch.setattr(HiSimCommit, "COMMIT_FILE", "hisim/COMMIT.absent")
        commit = HiSimCommit.of()
        if commit is None:
            pytest.skip("not a git checkout, so there is no hash to check the shape of")
        assert re.fullmatch(r"[0-9a-f]{7,12}", commit), commit

    @pytest.mark.base
    def test_the_file_wins_over_the_environment_and_the_environment_over_git(
        self, tmp_path, monkeypatch
    ):
        """The order of the three sources, decided without depending on the machine at all.

        Each source is put in place by the test, so the answer is the one the order prescribes and
        not the one the environment happens to offer: the baked file first because it travels with
        the image it describes, then the variable an orchestrator sets, then git.
        """
        monkeypatch.setattr(HiSimCommit, "ROOT", tmp_path)
        (tmp_path / "hisim").mkdir()
        (tmp_path / HiSimCommit.COMMIT_FILE).write_text("aaaaaaa", encoding="utf-8")
        monkeypatch.setenv(HiSimCommit.COMMIT_VARIABLE, "bbbbbbb")
        assert HiSimCommit.of() == "aaaaaaa"

        (tmp_path / HiSimCommit.COMMIT_FILE).unlink()
        assert HiSimCommit.of() == "bbbbbbb"

        monkeypatch.delenv(HiSimCommit.COMMIT_VARIABLE)
        assert HiSimCommit.of() is None, "an empty directory is not a checkout"

    @pytest.mark.base
    def test_a_git_that_hangs_is_given_up_on_and_answers_none(self, tmp_path, monkeypatch):
        """The git lookup runs with a timeout, and running out of it is no commit rather than a failure.

        If this fails, either the lookup is started without ``timeout`` and a hanging git would stall every
        translation and staged run, or the timeout is raised to the caller instead of answering ``None``.
        """
        seen = {}

        def hanging_git(arguments, **options):
            """Stand in for a git that never returns: record the options and raise the timeout."""
            seen.update(options)
            raise subprocess.TimeoutExpired(arguments, options["timeout"])

        monkeypatch.setattr(HiSimCommit, "ROOT", tmp_path)
        monkeypatch.delenv(HiSimCommit.COMMIT_VARIABLE, raising=False)
        monkeypatch.setattr(subprocess, "run", hanging_git)
        assert HiSimCommit.of() is None
        assert seen["timeout"] == HiSimCommit.GIT_TIMEOUT_SECONDS

    @pytest.mark.base
    def test_an_enclosing_repository_answers_none_for_both_resolvers(self, tmp_path, monkeypatch):
        """An installed package inside another working tree must not report that tree's commit.

        A virtual environment inside a project checkout is the common case: ``git -C`` on
        ``site-packages`` succeeds and names the enclosing project's HEAD. Both provenance
        resolvers must share one guarded lookup and reject a repository whose top level is not
        the directory holding ``hisim``.
        """
        project = tmp_path / "project"
        package_root = project / ".venv" / "lib" / "python3" / "site-packages"
        package = package_root / "hisim"
        package.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(project)], check=True)
        (project / "README").write_text("unrelated project\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(project), "add", "README"], check=True)
        subprocess.run(
            [
                "git",
                "-C",
                str(project),
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.com",
                "commit",
                "-q",
                "--no-gpg-sign",
                "--no-verify",
                "-m",
                "unrelated project",
            ],
            check=True,
        )
        enclosing_commit = subprocess.run(
            ["git", "-C", str(project), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        assert enclosing_commit

        monkeypatch.delenv(HiSimCommit.COMMIT_VARIABLE, raising=False)
        monkeypatch.setattr(HiSimCommit, "ROOT", project)
        HiSimCommit.forget()
        assert HiSimCommit.of() == enclosing_commit[: HiSimCommit.SHORT_LENGTH]
        HiSimCommit.forget()
        assert RunMetadata.git_commit() == enclosing_commit

        monkeypatch.setattr(HiSimCommit, "ROOT", package_root)
        HiSimCommit.forget()
        assert HiSimCommit.of() is None
        HiSimCommit.forget()
        assert RunMetadata.git_commit() is None

    @pytest.mark.base
    def test_a_full_hash_from_any_source_is_shortened_to_one_spelling(self, tmp_path, monkeypatch):
        """Full 40-char SHA-1 and 64-char SHA-256 hashes become 9 chars across all sources."""
        monkeypatch.setattr(HiSimCommit, "ROOT", tmp_path)
        monkeypatch.setenv(HiSimCommit.COMMIT_VARIABLE, "0" * 39 + "f")
        assert HiSimCommit.of() == "0" * 9
        monkeypatch.setenv(HiSimCommit.COMMIT_VARIABLE, "a" * 63 + "b")
        assert HiSimCommit.of() == "a" * 9


@pytest.mark.base
def test_a_clause_added_to_a_note_keeps_the_rest_of_the_line() -> None:
    """The line keeps its status, target and value; a line without a note gets one, and a path without a line none."""
    report = MappingReport(request_schema_version=2)
    report.used("a.year", target="Boiler.config.year", value=2015, note="dates the boiler")
    report.used("a.kind", target=None, value="gas")
    report.append_note("a.year", "it also picks the row")
    report.append_note("a.kind", "it decides the bill")
    report.append_note("a.other", "nobody stated it")
    assert report.line("a.year") == FieldLine(
        "a.year", ReportStatus.USED, "Boiler.config.year", 2015, "dates the boiler; it also picks the row"
    )
    kind = report.line("a.kind")
    assert kind is not None and kind.note == "it decides the bill"
    assert not report.has("a.other")
