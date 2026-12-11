"""No committed file outside ``.beads/`` cites a file on one machine: an agent's working directory or a home path.

A spec or record cites only committed files (AGENTS.md, "Specs and decisions"): nobody else can open
``/home/<user>/...`` or the agents' scratch directory ``agent-tmp/``, so a reader cannot verify what such a
citation claims. A measurement puts its results into the spec and its reproduction material under
``roadmap/measurements/`` instead.

The test asks ``git grep`` for candidate lines in every tracked text file and checks each candidate with the
exact rule of :meth:`MachineLocalPaths.offences`. Bead texts in ``.beads/`` are history and are not checked,
nor is this file, which has to name the patterns. A few home directories are not one person's machine and
stay allowed, each with its reason in :attr:`MachineLocalPaths.ALLOWED_HOMES`.

A second check, :class:`MeasurementCitations`, keeps those records honest: every ``roadmap/measurements/...``
path a committed file names exists, so a record trimmed to what cannot be regenerated leaves no citation
pointing at a deleted file.

Git's own file list needs no history, so the tests run on CI's shallow checkout; they skip only where git or
the repository is missing.
"""

import re
import subprocess
from pathlib import Path
from typing import ClassVar, Dict, List, Optional, Pattern

import pytest

pytestmark = pytest.mark.base


class MachineLocalPaths:
    """The rule's constants and the scan that applies it to the tracked files."""

    #: The repository root.
    ROOT: ClassVar[Path] = Path(__file__).resolve().parents[1]

    #: The pathspecs ``git grep`` searches: everything tracked except the bead texts and this file.
    PATHSPECS: ClassVar[List[str]] = [".", ":!.beads", ":!tests/test_committed_paths.py"]

    #: The loose pattern ``git grep -E`` uses to find candidate lines; :attr:`PATTERN` decides.
    CANDIDATE_PATTERN: ClassVar[str] = "agent-tmp/|/home/"

    #: The exact rule: the agents' scratch directory, or ``/home/<name>`` not preceded by a word character, a dot
    #: or a slash (which leaves URLs such as ``https://example.ie/home/help`` alone). The name starts with a letter
    #: or digit, so the ellipsis of ``/home/...`` in prose is not a name.
    PATTERN: ClassVar[Pattern[str]] = re.compile(r"agent-tmp/|(?<![\w./])/home/(?P<name>[A-Za-z0-9][A-Za-z0-9_.-]*)")

    #: Home directories that are not one person's machine, with the reason each is allowed.
    ALLOWED_HOMES: ClassVar[Dict[str, str]] = {
        "me": "a made-up absolute path in tests and docstrings of the path checks that reject it",
        "somebody": "a made-up absolute path in tests of the path checks that reject it",
        "someone": "a made-up absolute path in tests of the path checks that reject it",
        "runner": "the home of GitHub Actions' runner, the CI path a cache-key test uses",
        "renovisorissues": "the RenoVisor specs checkout on the agents' shared machine, the refresh tool's default",
        "contract-proposals": "the contract proposals directory on the agents' shared machine, named by old briefs",
    }

    @classmethod
    def offences(cls, line: str) -> List[str]:
        """Return the machine-local paths one line names, in order; an empty list when it names none.

        Example: ``"see /home/alice/notes.md and agent-tmp/x/README.md"`` gives ``["/home/alice", "agent-tmp/"]``,
        while ``"https://example.ie/home/help"`` and ``"/home/me/weather.csv"`` (an allowed name) give ``[]``.

        Args:
            line: One line of a committed file.

        Returns:
            Each offending match: ``"agent-tmp/"`` or ``"/home/<name>"``.
        """
        found: List[str] = []
        for match in cls.PATTERN.finditer(line):
            name: Optional[str] = match.group("name")
            if name is None:
                found.append(match.group(0))
            elif name not in cls.ALLOWED_HOMES:
                found.append(f"/home/{name}")
        return found

    @classmethod
    def candidate_lines(cls) -> List[str]:
        """Return the ``path:line:text`` lines of the tracked text files that may name a machine-local path.

        Raises:
            subprocess.CalledProcessError: When ``git grep`` fails for another reason than finding nothing.
        """
        completed = subprocess.run(
            ["git", "-C", str(cls.ROOT), "grep", "-n", "-I", "-E", cls.CANDIDATE_PATTERN, "--", *cls.PATHSPECS],
            capture_output=True,
            text=True,
            check=False,
        )
        if completed.returncode == 1:
            return []
        completed.check_returncode()
        return completed.stdout.splitlines()

    @classmethod
    def findings(cls) -> List[str]:
        """Return one failure line per offending line of the tracked files: ``path:line: <paths> in <text>``."""
        result: List[str] = []
        for candidate in cls.candidate_lines():
            path, line_number, text = candidate.split(":", 2)
            offences = cls.offences(text)
            if offences:
                result.append(f"{path}:{line_number}: {', '.join(offences)} in {text.strip()[:160]}")
        return result


class MeasurementCitations:
    """Every ``roadmap/measurements/...`` path a committed file names exists in the repository.

    A record is trimmed to what cannot be regenerated, so a file a spec once cited may be gone; the citation then
    has to point to the record's README or to the generator that writes the file again.
    """

    #: The prefix every cited record path starts with.
    PREFIX: ClassVar[str] = "roadmap/measurements/"

    #: A cited path: the prefix, then path characters; a ``*`` makes it a glob of the shell commands in the READMEs.
    PATTERN: ClassVar[Pattern[str]] = re.compile(r"roadmap/measurements/[\w./*-]*")

    @classmethod
    def cited_paths(cls, line: str) -> List[str]:
        """Return the record paths one line names, without a sentence's closing dots or commas.

        Example: ``"see roadmap/measurements/2026-11-03-x/README.md."`` gives
        ``["roadmap/measurements/2026-11-03-x/README.md"]``, and a line without the prefix gives ``[]``. A trailing
        ``.*`` or ``*`` (the ignore pattern of ``pylintrc-critical-only``, a glob of a whole directory) is dropped too,
        leaving the directory.

        Args:
            line: One line of a committed file.

        Returns:
            Each cited path, a glob where it holds a ``*``.
        """
        return [match.group(0).rstrip(".,*") for match in cls.PATTERN.finditer(line)]

    @classmethod
    def exists(cls, root: Path, cited: str) -> bool:
        """Return whether a cited path is a file or directory under root, or a glob that matches at least one.

        Example: ``"roadmap/measurements/"`` exists in this repository; ``"roadmap/measurements/x/*.patch"`` exists
        only when ``x`` holds a patch.

        Args:
            root: The repository root.
            cited: A path as :meth:`cited_paths` returns it.

        Returns:
            True when the path or at least one match of the glob exists.
        """
        if "*" in cited:
            return any(root.glob(cited))
        return (root / cited).exists()

    @classmethod
    def findings(cls, root: Path) -> List[str]:
        """Return one failure line per cited record path that does not exist: ``path:line: <cited>``.

        Args:
            root: The root of the git repository whose tracked files are searched.

        Returns:
            The failure lines, empty when every citation exists.

        Raises:
            subprocess.CalledProcessError: When ``git grep`` fails for another reason than finding nothing.
        """
        completed = subprocess.run(
            ["git", "-C", str(root), "grep", "-n", "-I", "-F", cls.PREFIX, "--", *MachineLocalPaths.PATHSPECS],
            capture_output=True,
            text=True,
            check=False,
        )
        if completed.returncode == 1:
            return []
        completed.check_returncode()
        result: List[str] = []
        for candidate in completed.stdout.splitlines():
            path, line_number, text = candidate.split(":", 2)
            result.extend(f"{path}:{line_number}: {cited}" for cited in cls.cited_paths(text) if not cls.exists(root, cited))
        return result


class TestTheRule:
    """The exact rule on single lines."""

    @pytest.mark.parametrize(
        ("line", "expected"),
        [
            ("Results in `/home/noah/hisim/agent-tmp/emitter-pr2/RESULTS.md`.", ["/home/noah", "agent-tmp/"]),
            ("measured by agent-tmp/seams/import_graph.py", ["agent-tmp/"]),
            ("cd /home/alice/HiSim", ["/home/alice"]),
            ("Repo: FZJ-IEK3-VSA/HiSim", []),
            ("https://www.sseairtricity.com/ie/home/help-centre/microgeneration", []),
            ("https://www.bordgaisenergy.ie/home/microgeneration", []),
            ("cache at /fast/home/someone-else/data", []),
            ("source_path: /home/me/weather.csv", []),
            ("result_dir_path=\"/home/runner/work/HiSim/HiSim/hisim/results\"", []),
            ("Rejecting `${inputs}/...` alongside `/home/...` leaves no way", []),
            ("the record roadmap/measurements/2026-11-03-emitter-prototype/", []),
        ],
    )
    def test_a_line_offends_exactly_when_it_names_a_scratch_directory_or_a_personal_home(
        self, line: str, expected: List[str]
    ) -> None:
        """A personal home and the scratch directory offend; URLs, allowed names and repository paths do not."""
        assert MachineLocalPaths.offences(line) == expected


class TestTheRepository:
    """The committed files themselves."""

    def test_no_committed_file_cites_a_machine_local_path(self) -> None:
        """Every tracked text file outside ``.beads/`` cites only paths a reader of the repository can open."""
        if not (MachineLocalPaths.ROOT / ".git").exists():
            pytest.skip("needs the git repository, which this checkout lacks")
        try:
            findings = MachineLocalPaths.findings()
        except FileNotFoundError:  # pragma: no cover - no git on this machine
            pytest.skip("needs git, which this machine lacks")
        assert not findings, (
            "Committed files cite machine-local paths; put the results into the spec and the reproduction material "
            "under roadmap/measurements/ (AGENTS.md, 'Specs and decisions'):\n" + "\n".join(findings)
        )

    def test_every_cited_measurement_path_exists(self) -> None:
        """Every ``roadmap/measurements/...`` path a tracked file outside ``.beads/`` names is in the repository."""
        if not (MachineLocalPaths.ROOT / ".git").exists():
            pytest.skip("needs the git repository, which this checkout lacks")
        try:
            findings = MeasurementCitations.findings(MachineLocalPaths.ROOT)
        except FileNotFoundError:  # pragma: no cover - no git on this machine
            pytest.skip("needs git, which this machine lacks")
        assert not findings, (
            "Committed files cite measurement files that do not exist; point them to the record's README or to the "
            "generator that writes the file:\n" + "\n".join(findings)
        )


class TestTheCitationRule:
    """The cited-path extraction and the existence check on their own."""

    @pytest.mark.parametrize(
        ("line", "expected"),
        [
            ("the record `roadmap/measurements/2026-11-03-x/`.", ["roadmap/measurements/2026-11-03-x/"]),
            ("see roadmap/measurements/2026-11-03-x/README.md.", ["roadmap/measurements/2026-11-03-x/README.md"]),
            ("a, roadmap/measurements/a/b.py, and roadmap/measurements/c/", ["roadmap/measurements/a/b.py", "roadmap/measurements/c/"]),
            ("git am roadmap/measurements/r/patches/m2_*.patch", ["roadmap/measurements/r/patches/m2_*.patch"]),
            ("ignore-paths=^roadmap/measurements/.*", ["roadmap/measurements/"]),
            ("no record here", []),
        ],
    )
    def test_cited_paths_are_the_record_paths_without_closing_punctuation(self, line: str, expected: List[str]) -> None:
        """A citation ends at the first character that is not part of a path, and a closing dot or comma is dropped."""
        assert MeasurementCitations.cited_paths(line) == expected

    def test_a_cited_path_exists_as_a_file_a_directory_or_a_matching_glob(self, tmp_path: Path) -> None:
        """A file, a directory and a glob with a match exist; a missing file and a glob without a match do not."""
        record = tmp_path / "roadmap" / "measurements" / "2026-01-01-x"
        record.mkdir(parents=True)
        (record / "a.patch").write_text("", encoding="utf-8")
        assert MeasurementCitations.exists(tmp_path, "roadmap/measurements/2026-01-01-x/")
        assert MeasurementCitations.exists(tmp_path, "roadmap/measurements/2026-01-01-x/a.patch")
        assert MeasurementCitations.exists(tmp_path, "roadmap/measurements/2026-01-01-x/*.patch")
        assert not MeasurementCitations.exists(tmp_path, "roadmap/measurements/2026-01-01-x/b.patch")
        assert not MeasurementCitations.exists(tmp_path, "roadmap/measurements/2026-01-01-x/*.diff")

    def test_findings_name_each_missing_citation_with_its_file_and_line(self, tmp_path: Path) -> None:
        """In a repository whose spec cites one existing and one missing record file, only the missing one is found."""
        subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
        record = tmp_path / "roadmap" / "measurements" / "r"
        record.mkdir(parents=True)
        (record / "README.md").write_text("# r\n", encoding="utf-8")
        (tmp_path / "spec.md").write_text(
            "kept: roadmap/measurements/r/README.md\ngone: roadmap/measurements/r/systems/a.yaml.\n", encoding="utf-8"
        )
        subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True)
        assert MeasurementCitations.findings(tmp_path) == ["spec.md:2: roadmap/measurements/r/systems/a.yaml"]
