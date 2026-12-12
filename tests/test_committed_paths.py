"""No committed file outside ``.beads/`` cites a file on one machine: an agent's working directory or a home path.

A spec or record cites only committed files (AGENTS.md, "Specs and decisions"): nobody else can open
``/home/<user>/...`` or the agents' scratch directory ``agent-tmp/``, so a reader cannot verify what such a
citation claims. A measurement puts its results into the spec and its reproduction material into the spec's git
tag ``measurements/<spec-stem>``, an orphan commit outside main's history.

The test asks ``git grep`` for candidate lines in every tracked text file and checks each candidate with the
exact rule of :meth:`MachineLocalPaths.offences`. Bead texts in ``.beads/`` are history and are not checked,
nor is this file, which has to name the patterns. A few home directories are not one person's machine and
stay allowed, each with its reason in :attr:`MachineLocalPaths.ALLOWED_HOMES`.

A second check, :class:`MeasurementTags`, keeps the citations of those tags honest without fetching them: every
tag a committed file names is ``measurements/<stem>`` with a kebab-case stem of an existing spec, and no committed
file names the retired records directory under ``roadmap/`` (:attr:`MeasurementTags.RETIRED_PREFIX`).

Git's own file list needs no history and no tags, so the tests run on CI's shallow checkout without tags; they skip
only where git or the repository is missing.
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


class MeasurementTags:
    """Every ``measurements/<stem>`` tag a committed file names is well formed, and none names the retired directory.

    A spec's reproduction material lives in its git tag ``measurements/<spec-stem>``, where ``<spec-stem>`` is the
    spec's file name without ``_spec.md`` in kebab case (AGENTS.md, "Specs and decisions"). CI checks out without tags,
    so the check reads only the citation: its form, and that a spec of that stem exists. The rule's own description
    names the stem as the placeholder ``<spec-stem>``, which is allowed.
    """

    #: The retired directory the records lived in; no committed file names it any more. Spelled in parts, so that
    #: ``git grep`` for the directory finds nothing in the repository, this file included.
    RETIRED_PREFIX: ClassVar[str] = "/".join(("roadmap", "measurements", ""))

    #: The loose pattern ``git grep -E`` uses to find candidate lines; :attr:`PATTERN` decides.
    CANDIDATE_PATTERN: ClassVar[str] = "measurements/"

    #: A cited tag: ``measurements/`` not preceded by a path or word character (which leaves the retired directory
    #: and ``refs/tags/measurements/`` to their own rules), then everything up to the next space, quote or closing mark.
    PATTERN: ClassVar[Pattern[str]] = re.compile(r"(?<![\w./-])measurements/(?P<stem>[^\s`'\"),;:]*)")

    #: A well-formed stem: lowercase words of letters and digits joined by single hyphens.
    STEM_PATTERN: ClassVar[Pattern[str]] = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")

    #: The stem's placeholder in the rule's own description.
    PLACEHOLDER: ClassVar[str] = "<spec-stem>"

    @classmethod
    def cited_stems(cls, line: str) -> List[str]:
        """Return the stems of the ``measurements/<stem>`` tags one line names, without a sentence's closing dot.

        Example: ``"see tag `measurements/fluid-loops`, `2026-10-22-x/README.md`."`` gives ``["fluid-loops"]``;
        ``"roadmap/records/measurements/x/"`` gives ``[]``, since a path is not a tag.

        Args:
            line: One line of a committed file.

        Returns:
            Each cited stem, empty where the line names ``measurements/`` with nothing after it.
        """
        return [match.group("stem").rstrip(".") for match in cls.PATTERN.finditer(line)]

    @classmethod
    def spec_file_name(cls, stem: str) -> str:
        """Return the file name of the spec whose tag stem this is, without its suffix.

        Example: ``"emitters-and-room-temperature"`` gives ``"emitters_and_room_temperature_spec"``.

        Args:
            stem: A well-formed stem.

        Returns:
            The spec's file name without ``.md`` or ``.html``.
        """
        return stem.replace("-", "_") + "_spec"

    @classmethod
    def problem(cls, root: Path, stem: str) -> Optional[str]:
        """Return what is wrong with one cited stem, or None when it is the placeholder or names an existing spec.

        Example: ``"fluid-loops"`` is fine in a repository holding ``roadmap/fluid_loops_spec.md``;
        ``"Fluid_Loops"`` is not kebab case, and ``"no-such-thing"`` names no spec.

        Args:
            root: The repository root, whose ``roadmap/`` holds the specs.
            stem: A stem as :meth:`cited_stems` returns it.

        Returns:
            None, or a short reason.
        """
        if stem == cls.PLACEHOLDER:
            return None
        if not cls.STEM_PATTERN.fullmatch(stem):
            return "not measurements/<kebab-case spec stem>"
        name = cls.spec_file_name(stem)
        if not any((root / "roadmap").rglob(f"{name}.md")) and not any((root / "roadmap").rglob(f"{name}.html")):
            return f"no spec roadmap/**/{name}.md or .html"
        return None

    @classmethod
    def grep(cls, root: Path, *pattern_arguments: str) -> List[str]:
        """Return the ``path:line:text`` lines ``git grep`` finds in the tracked files outside ``.beads/``.

        Args:
            root: The root of the git repository.
            pattern_arguments: The pattern and its flags, such as ``"-F", "measurements/"``.

        Returns:
            The matching lines, empty when there are none.

        Raises:
            subprocess.CalledProcessError: When ``git grep`` fails for another reason than finding nothing.
        """
        completed = subprocess.run(
            ["git", "-C", str(root), "grep", "-n", "-I", *pattern_arguments, "--", *MachineLocalPaths.PATHSPECS],
            capture_output=True,
            text=True,
            check=False,
        )
        if completed.returncode == 1:
            return []
        completed.check_returncode()
        return completed.stdout.splitlines()

    @classmethod
    def findings(cls, root: Path) -> List[str]:
        """Return one failure line per malformed tag citation and per line naming :attr:`RETIRED_PREFIX`.

        Args:
            root: The root of the git repository whose tracked files are searched.

        Returns:
            The failure lines ``path:line: <what> (<reason>)``, empty when every citation is well formed.
        """
        result: List[str] = []
        for candidate in cls.grep(root, "-F", cls.CANDIDATE_PATTERN):
            path, line_number, text = candidate.split(":", 2)
            if cls.RETIRED_PREFIX in text:
                result.append(f"{path}:{line_number}: {cls.RETIRED_PREFIX} (the records moved to the tags measurements/<spec-stem>)")
            for stem in cls.cited_stems(text):
                reason = cls.problem(root, stem)
                if reason is not None:
                    result.append(f"{path}:{line_number}: measurements/{stem} ({reason})")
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
            ("tag `measurements/fluid-loops`, `2026-10-22-fluid-loops-dry-run/README.md`", []),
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
            "into the spec's tag measurements/<spec-stem> (AGENTS.md, 'Specs and decisions'):\n" + "\n".join(findings)
        )

    def test_every_cited_measurement_tag_is_well_formed(self) -> None:
        """Every ``measurements/<stem>`` tag a tracked file outside ``.beads/`` names is a spec's, and none names the old directory."""
        if not (MachineLocalPaths.ROOT / ".git").exists():
            pytest.skip("needs the git repository, which this checkout lacks")
        try:
            findings = MeasurementTags.findings(MachineLocalPaths.ROOT)
        except FileNotFoundError:  # pragma: no cover - no git on this machine
            pytest.skip("needs git, which this machine lacks")
        assert not findings, (
            "Committed files cite measurement tags that are not measurements/<spec-stem> of an existing spec, or the retired "
            f"directory {MeasurementTags.RETIRED_PREFIX} (AGENTS.md, 'Specs and decisions'):\n" + "\n".join(findings)
        )


class TestTheTagRule:
    """The tag extraction, the stem check and the scan on their own."""

    @pytest.mark.parametrize(
        ("line", "expected"),
        [
            ("tag `measurements/fluid-loops`, `2026-10-22-fluid-loops-dry-run/README.md`;", ["fluid-loops"]),
            ("see tag measurements/two-mode-buffer.", ["two-mode-buffer"]),
            ("`measurements/a-b` and `measurements/c`", ["a-b", "c"]),
            ("the tag `measurements/<spec-stem>` (an orphan commit)", ["<spec-stem>"]),
            ("``measurements/heat-pump-model-rework``; the fit script", ["heat-pump-model-rework"]),
            (f"the old {MeasurementTags.RETIRED_PREFIX}2026-11-03-x/ path", []),
            ("git push origin :refs/tags/measurements/fluid-loops", []),
            ("no tag here", []),
        ],
    )
    def test_cited_stems_are_the_tag_names_without_closing_punctuation(self, line: str, expected: List[str]) -> None:
        """A tag ends at a space, quote or closing mark, a closing dot is dropped, and a path or ref is not a tag."""
        assert MeasurementTags.cited_stems(line) == expected

    def test_spec_file_name_is_the_stem_in_snake_case_with_the_spec_suffix(self) -> None:
        """The stem's hyphens become underscores and ``_spec`` follows."""
        assert MeasurementTags.spec_file_name("emitters-and-room-temperature") == "emitters_and_room_temperature_spec"
        assert MeasurementTags.spec_file_name("x") == "x_spec"

    def test_a_stem_is_fine_when_it_is_the_placeholder_or_names_an_existing_spec(self, tmp_path: Path) -> None:
        """The placeholder and a kebab stem of a spec pass; another case, a slash and an unknown spec do not."""
        (tmp_path / "roadmap" / "renovisor").mkdir(parents=True)
        (tmp_path / "roadmap" / "fluid_loops_spec.md").write_text("", encoding="utf-8")
        (tmp_path / "roadmap" / "renovisor" / "deep_spec.md").write_text("", encoding="utf-8")
        (tmp_path / "roadmap" / "page_spec.html").write_text("", encoding="utf-8")
        assert MeasurementTags.problem(tmp_path, "<spec-stem>") is None
        assert MeasurementTags.problem(tmp_path, "fluid-loops") is None
        assert MeasurementTags.problem(tmp_path, "deep") is None
        assert MeasurementTags.problem(tmp_path, "page") is None
        assert MeasurementTags.problem(tmp_path, "Fluid-Loops") == "not measurements/<kebab-case spec stem>"
        assert MeasurementTags.problem(tmp_path, "fluid_loops") == "not measurements/<kebab-case spec stem>"
        assert MeasurementTags.problem(tmp_path, "fluid-loops/README.md") == "not measurements/<kebab-case spec stem>"
        assert MeasurementTags.problem(tmp_path, "") == "not measurements/<kebab-case spec stem>"
        assert MeasurementTags.problem(tmp_path, "no-such") == "no spec roadmap/**/no_such_spec.md or .html"

    def test_grep_returns_the_matching_tracked_lines_and_nothing_when_none_match(self, tmp_path: Path) -> None:
        """Only tracked files outside ``.beads/`` are searched, and no match is an empty list, not an error."""
        subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
        (tmp_path / ".beads").mkdir()
        (tmp_path / ".beads" / "issues.jsonl").write_text("measurements/x\n", encoding="utf-8")
        (tmp_path / "a.md").write_text("one\nmeasurements/x\n", encoding="utf-8")
        (tmp_path / "untracked.md").write_text("measurements/x\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(tmp_path), "add", ".beads", "a.md"], check=True)
        assert MeasurementTags.grep(tmp_path, "-F", "measurements/") == ["a.md:2:measurements/x"]
        assert not MeasurementTags.grep(tmp_path, "-F", "nothing-matches-this")

    def test_findings_name_each_malformed_tag_and_each_retired_path_with_its_file_and_line(self, tmp_path: Path) -> None:
        """In a repository with one good citation, one unknown spec and one old record path, the last two are found."""
        subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
        (tmp_path / "roadmap").mkdir()
        (tmp_path / "roadmap" / "fluid_loops_spec.md").write_text(
            "good: tag `measurements/fluid-loops`, `r/README.md`.\n"
            "unknown: tag `measurements/flud-loops`.\n"
            f"old: {MeasurementTags.RETIRED_PREFIX}r/README.md\n",
            encoding="utf-8",
        )
        subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True)
        assert MeasurementTags.findings(tmp_path) == [
            "roadmap/fluid_loops_spec.md:2: measurements/flud-loops (no spec roadmap/**/flud_loops_spec.md or .html)",
            f"roadmap/fluid_loops_spec.md:3: {MeasurementTags.RETIRED_PREFIX} (the records moved to the tags measurements/<spec-stem>)",
        ]
