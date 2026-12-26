"""Tests for recording the whole fleet: the parameter files, the defaults, and the driver.

The recorder itself is tested next door in ``test_energy_system_recording.py``, one setup at a
time. What this module tests is what happens when twenty-two of them are recorded in one run: that
a setup whose parameters are already described by a shipped file adds nothing, that two setups
needing the same new parameters share one file rather than getting a twin each, that recording is
reproducible to the byte, and that the driver covers every setup with no way to leave one out.

Almost everything here is fast, because almost everything here is a decision about data rather
than a simulation. The two exceptions are the reproducibility test, which really records the same
setup twice, and it uses the cheapest setup in the repository for that reason.

Each test states the failure mode it catches.
"""

from __future__ import annotations

import datetime
import os
import subprocess
import sys
from pathlib import Path
from typing import ClassVar, List, Sequence, Tuple

import pytest

import hisim
from hisim.cli import build_parser
from hisim.energy_system.executor import SimulationParametersReader
from hisim.energy_system.recording.child_recorder import ChildRecorder
from hisim.energy_system.recording.parameters import (
    ParameterFileLibrary,
    ParameterFileName,
    ParameterNormalisation,
    normalise_parameters,
)
from hisim.energy_system.recording.session import RecordedFileWriter, RecordingSession
from hisim.postprocessingoptions import PostProcessingOptions
from hisim.simulationparameters import SimulationParameters
from scripts.record_all_setups import (
    CheckReport,
    FreshnessCheck,
    Paths,
    Recorder,
    Recording,
    Report,
    SetupDiscovery,
    SetupOutcome,
    main,
)


class Fleet:
    """Where the fleet lives, and the parameter sets these tests build their comparisons from.

    The paths are read from the repository rather than reconstructed, so that a test asserting
    "the driver covers every setup" keeps meaning that as setups come and go. The parameter sets
    are built here rather than in each test because most of the tests differ from the baseline in
    exactly one field, and stating the baseline once is what makes that difference visible.
    """

    #: The repository root, from which every other path here is derived.
    ROOT: ClassVar[Path] = Path(__file__).resolve().parents[1]

    #: Where the committed energy-system files live.
    ENERGY_SYSTEMS: ClassVar[Path] = ROOT / "energy_systems"

    #: Where the shared simulation-parameters files live.
    SIMULATION_PARAMETERS: ClassVar[Path] = ROOT / "simulation_parameters"

    #: The shipped one-day file every recording is started from.
    ONE_DAY: ClassVar[Path] = SIMULATION_PARAMETERS / "one_day_15min_export.simulation.yaml"

    #: Stem of the minimal synthetic setup used for reproducibility and CLI tests.
    SIMPLE_STEM: ClassVar[str] = "simple_synthetic_setup"

    #: Stems of the synthetic fleet created for driver and freshness-check tests.
    SYNTHETIC_STEMS: ClassVar[Tuple[str, ...]] = ("alpha_setup", "beta_setup", "gamma_setup", "delta_setup")

    #: Minimal valid Python setup source: three toy components, no weather and no load profile.
    SIMPLE_SETUP_SOURCE: ClassVar[str] = (
        '"""Minimal synthetic setup for fleet recording tests."""\n'
        "from hisim.components.random_numbers import RandomNumbers, RandomNumbersConfig\n"
        "from hisim.components.sumbuilder import SumBuilderConfig, SumBuilderForTwoInputs\n"
        "from hisim.config import ComponentID\n"
        "from hisim.setup_rules.kinds import SetupKind\n\n"
        "def setup_function(my_sim, my_simulation_parameters=None):\n"
        "    my_sim.declare_setup_kind(SetupKind.DEMO)\n"
        "    my_sim.set_simulation_parameters(my_simulation_parameters)\n"
        "    first = RandomNumbers(\n"
        "        config=RandomNumbersConfig(ComponentID(name='Random1'), minimum=10.0, maximum=20.0, seed=1),\n"
        "        my_simulation_parameters=my_simulation_parameters,\n"
        "    )\n"
        "    second = RandomNumbers(\n"
        "        config=RandomNumbersConfig(ComponentID(name='Random2'), minimum=100.0, maximum=200.0, seed=2),\n"
        "        my_simulation_parameters=my_simulation_parameters,\n"
        "    )\n"
        "    adder = SumBuilderForTwoInputs(\n"
        "        config=SumBuilderConfig.preset_standard('Sum'),\n"
        "        my_simulation_parameters=my_simulation_parameters,\n"
        "    )\n"
        "    adder.connect_input(adder.SumInput1, first.component_name, first.RandomOutput)\n"
        "    adder.connect_input(adder.SumInput2, second.component_name, second.RandomOutput)\n"
        "    for component in (first, second, adder):\n"
        "        my_sim.add_component(component)\n"
    )

    @classmethod
    def write_simple_setup(cls, directory: Path) -> Path:
        """Writes a minimal executable synthetic setup module into ``directory``.

        Args:
            directory: Target directory (created if missing).

        Returns:
            Path to the written setup module.
        """
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{cls.SIMPLE_STEM}.py"
        path.write_text(cls.SIMPLE_SETUP_SOURCE, encoding="utf-8")
        return path

    @classmethod
    def make_synthetic_fleet(
        cls, tmp_path: Path, stems: Sequence[str] = SYNTHETIC_STEMS
    ) -> Tuple[Path, Path]:
        """Creates synthetic setup modules and matching committed twin files under ``tmp_path``.

        Includes an ``__init__.py`` in the setups directory so discovery tests verify it is ignored.

        Args:
            tmp_path: The test's temporary directory.
            stems: Setup stems to populate.

        Returns:
            ``(setups_dir, energy_systems_dir)``.
        """
        setups_dir = tmp_path / "system_setups"
        twins_dir = tmp_path / "energy_systems"
        setups_dir.mkdir(parents=True, exist_ok=True)
        twins_dir.mkdir(parents=True, exist_ok=True)
        (setups_dir / Paths.NOT_A_SETUP).write_text("", encoding="utf-8")
        for stem in stems:
            (setups_dir / f"{stem}.py").write_text(cls.SIMPLE_SETUP_SOURCE, encoding="utf-8")
            (twins_dir / f"{stem}{Paths.RECORDED_SUFFIX}").write_text(
                f"# synthetic twin for {stem}\nschema_version: 3\nname: {stem}\n",
                encoding="utf-8",
            )
        return setups_dir, twins_dir

    @classmethod
    def shipped(cls) -> SimulationParameters:
        """The parameters the shipped one-day file describes.

        Returns:
            A fresh parameters object; the caller may change it.
        """
        return SimulationParametersReader.read(cls.ONE_DAY)

    @classmethod
    def unshipped(cls) -> SimulationParameters:
        """A parameter set no committed file describes.

        A July week at a minute's resolution asking for key performance indicators: deliberately
        unlike both shipped files, so that a test about writing a new file is not at the mercy of
        somebody adding a third one.

        Returns:
            A fresh parameters object.
        """
        return SimulationParameters(
            start_date=datetime.datetime(2021, 7, 5),
            end_date=datetime.datetime(2021, 7, 12),
            seconds_per_timestep=60,
            post_processing_options=[
                PostProcessingOptions.COMPUTE_KPIS,
                PostProcessingOptions.WRITE_KPIS_TO_JSON,
            ],
        )

    @classmethod
    def library(cls, tmp_path: Path) -> ParameterFileLibrary:
        """A library that may reference the committed ones and writes new ones into a test's own directory.

        Args:
            tmp_path: The test's temporary directory.

        Returns:
            The library.
        """
        return ParameterFileLibrary(search=(cls.SIMULATION_PARAMETERS, tmp_path), write_to=tmp_path)

    @classmethod
    def written(cls, tmp_path: Path) -> List[str]:
        """The parameter files a test's directory holds, by name.

        Args:
            tmp_path: The test's temporary directory.

        Returns:
            The file names, sorted.
        """
        return sorted(path.name for path in tmp_path.glob(ParameterFileLibrary.PATTERN))


class StubRecorder:
    """Stands in for the subprocess recorder so the driver's own rules can be tested in a second.

    The driver's contract is about which setups it covers and what it does with a failure, and
    neither needs a real recording to check: a stub that remembers what it was asked for answers
    the coverage question exactly, and one that refuses a named setup answers the failure question
    without waiting minutes for a setup that genuinely cannot be recorded.
    """

    def __init__(self, failing: Sequence[str] = ()) -> None:
        """Prepares a stub.

        Args:
            failing: Stems the stub refuses, as a real unrecordable setup would.
        """
        self.failing = set(failing)
        self.asked: List[str] = []

    def record(self, setup: Path, parameters: Path, out_dir: Path, python: str) -> SetupOutcome:
        """Pretends to record one setup, remembering that it was asked.

        Args:
            setup: The setup module.
            parameters: Ignored.
            out_dir: Ignored.
            python: Ignored.

        Returns:
            A successful outcome, or a failure for a stem this stub refuses.
        """
        del parameters, out_dir, python  # a stub records nothing, it only remembers being asked
        stem = Recording(setup).stem
        self.asked.append(stem)
        if stem in self.failing:
            return SetupOutcome(stem=stem, ok=False, message="stub refusal", log="EF-R5")
        return SetupOutcome(stem=stem, ok=True)


@pytest.mark.base
def test_normalisation_ignores_the_machine() -> None:
    """Catches a comparison that would make one run look different on two machines.

    ``cache_dir_path`` is the field a caller may point at a machine-specific directory. If it took
    part in the comparison, the same setup would need a different parameter file on another machine,
    and no recording would ever be reproducible.
    """
    here = Fleet.shipped()
    elsewhere = Fleet.shipped()
    elsewhere.cache_dir_path = "/another-machine/hisim_inputs_cache/"
    elsewhere.result_directory = "/somewhere/else"

    assert normalise_parameters(here) == normalise_parameters(elsewhere)
    assert "cache_dir_path" not in normalise_parameters(here)


@pytest.mark.base
def test_options_compare_as_a_sorted_set() -> None:
    """Catches a comparison that would write a second file for the same post-processing.

    Two setups enabling the same options in a different order, or one of them twice, are asking
    for the same thing; a list comparison would call them different and duplicate the file.
    """
    one = Fleet.shipped()
    one.post_processing_options = [
        PostProcessingOptions.COMPUTE_KPIS,
        PostProcessingOptions.EXPORT_TO_CSV,
    ]
    other = Fleet.shipped()
    other.post_processing_options = [
        PostProcessingOptions.EXPORT_TO_CSV,
        PostProcessingOptions.COMPUTE_KPIS,
        PostProcessingOptions.EXPORT_TO_CSV,
    ]

    assert normalise_parameters(one) == normalise_parameters(other)


@pytest.mark.base
def test_shipped_parameters_emit_nothing_and_one_change_emits_one_file(tmp_path: Path) -> None:
    """T-11: catches a recorder that would write a parameter file describing a shipped one.

    The first half is the common case — twenty-two setups all running the shipped one-day pair —
    and a regression there would add twenty-two near-identical files. The second half proves the
    comparison is not simply answering yes: one added option and exactly one file appears.
    """
    library = Fleet.library(tmp_path)

    matched = library.reference(Fleet.shipped())
    assert matched.written is False
    assert matched.path == Fleet.ONE_DAY
    assert not Fleet.written(tmp_path)

    changed = Fleet.shipped()
    changed.post_processing_options.append(PostProcessingOptions.COMPUTE_KPIS)
    fresh = library.reference(changed)
    assert fresh.written is True
    assert Fleet.written(tmp_path) == [fresh.path.name]


@pytest.mark.base
def test_two_setups_needing_the_same_new_parameters_share_one_file(tmp_path: Path) -> None:
    """T-12: catches a run that would give each setup its own copy of one parameter set.

    Both halves of R8.3 are here. Two setups asking for the same unshipped parameters must land on
    one file, and two that differ only in the machine-specific cache directory must land on that
    same file as well, because that difference is not a difference in the run.
    """
    library = Fleet.library(tmp_path)

    first = library.reference(Fleet.unshipped())
    second = library.reference(Fleet.unshipped())
    on_another_machine = Fleet.unshipped()
    on_another_machine.cache_dir_path = "/another-machine/hisim_inputs_cache/"
    third = library.reference(on_another_machine)

    assert first.written is True
    assert second.written is False and second.path == first.path
    assert third.written is False and third.path == first.path
    assert Fleet.written(tmp_path) == [first.path.name]


@pytest.mark.base
def test_a_written_parameter_file_is_named_for_its_content_and_reads_back_equal(tmp_path: Path) -> None:
    """Catches a written file named after a setup, or one that does not describe what it was written for.

    R8.5 forbids the setup's name because the file is shared the moment a second setup matches it,
    and the whole scheme collapses if reading the file back does not normalise to what was asked
    for: the next run would write it again.
    """
    library = Fleet.library(tmp_path)
    wanted = Fleet.unshipped()

    reference = library.reference(wanted)

    assert reference.path.name == f"one_week_minutely_kpis{ParameterFileName.SUFFIX}"
    assert ParameterFileLibrary.read(reference.path) == normalise_parameters(wanted)
    assert ParameterNormalisation.IGNORED_FIELDS[0] not in reference.path.read_text(encoding="utf-8")


@pytest.mark.base
def test_no_two_committed_parameter_files_describe_the_same_run() -> None:
    """R8.6: catches a duplicate parameter file added by hand rather than by the recorder.

    Two files describing the same run would make two recordings of the same thing point at
    different files, and a reader comparing them would hunt for a difference that is not there.
    """
    assert not ParameterFileLibrary.duplicates(Fleet.ENERGY_SYSTEMS)


@pytest.mark.base
def test_the_command_line_writes_into_energy_systems_by_default() -> None:
    """T-13: catches a default output directory that is not the one every file of this format lives in.

    A recorder defaulting to the working directory would scatter twins wherever the contributor
    happened to stand, and the freshness job would never see them.
    """
    setup = Fleet.ROOT / "system_setups" / f"{Fleet.SIMPLE_STEM}.py"
    parsed = build_parser().parse_args(
        ["energy-system", "record", str(setup), str(Fleet.ONE_DAY)]
    )

    assert parsed.out is None, "--out must fall through to the recorder's own default"
    assert RecordingSession.default_output_directory(setup) == Fleet.ENERGY_SYSTEMS
    assert Paths.ENERGY_SYSTEMS == Fleet.ENERGY_SYSTEMS


@pytest.mark.base
def test_the_driver_records_every_setup_and_has_no_skip_list(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """T-14, first half: catches a driver that quietly leaves a setup out.

    R5.4 is the rule this protects: the set of setups covered is the set of setups that exist, so a
    new one is covered the day it is added and the only way to leave one out is to delete it.
    """
    setups_dir, twins_dir = Fleet.make_synthetic_fleet(tmp_path)
    monkeypatch.setattr(Paths, "SETUPS", setups_dir)
    monkeypatch.setattr(Paths, "ENERGY_SYSTEMS", twins_dir)
    stub = StubRecorder()
    monkeypatch.setattr(Recorder, "record", stub.record)

    assert main([]) == 0
    twins = sorted(Fleet.SYNTHETIC_STEMS)
    assert sorted(stub.asked) == twins
    assert [path.stem for path in SetupDiscovery.all_setups()] == twins


@pytest.mark.base
def test_the_driver_keeps_going_and_fails_naming_every_setup_it_could_not_record(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """T-14, second half: catches a driver that stops at the first failure or hides it.

    One broken setup must not mask the next, and the run must not pass: an unrecordable setup is a
    defect, so every one of them is named and the exit code says so.
    """
    setups_dir, twins_dir = Fleet.make_synthetic_fleet(tmp_path)
    monkeypatch.setattr(Paths, "SETUPS", setups_dir)
    monkeypatch.setattr(Paths, "ENERGY_SYSTEMS", twins_dir)
    refused = ["alpha_setup", "beta_setup"]
    stub = StubRecorder(failing=refused)
    monkeypatch.setattr(Recorder, "record", stub.record)

    exit_code = main([])
    printed = capsys.readouterr().out

    assert exit_code == 1
    assert sorted(stub.asked) == sorted(recording.stem for recording in SetupDiscovery.recordings(
        SetupDiscovery.all_setups()
    ))
    for stem in refused:
        assert f"{stem}: stub refusal" in printed


@pytest.mark.base
def test_a_failure_summary_names_the_setup_and_quotes_the_recorder(capsys: pytest.CaptureFixture[str]) -> None:
    """Catches a summary that reports a count without saying which setup or why.

    The driver's failure output is the only thing a contributor sees when a fleet-wide run goes
    wrong, so it has to carry the setup, the reason and the recorder's own last words.
    """
    Report.outcomes(
        [
            SetupOutcome(stem="ok_one", ok=True),
            SetupOutcome(stem="broken_one", ok=False, message="the recorder exited with 1", log="EF-R5 at ..."),
        ]
    )
    printed = capsys.readouterr().out

    assert "broken_one: the recorder exited with 1" in printed
    assert "EF-R5 at ..." in printed
    assert "ok_one" not in printed


@pytest.mark.base
def test_recording_the_same_setup_twice_is_byte_identical(tmp_path: Path) -> None:
    """T-10: catches any non-determinism that would make the freshness job fail at random.

    R4 turns reproducibility into a requirement rather than an aesthetic: a timestamp, an absolute
    path or an iteration over a set anywhere in the recorder would make every run of the freshness
    job report every setup as changed. The two recordings go into directories at the same depth
    because the schema comment a recorded file opens with is written relative to the file.
    """
    setup = Fleet.write_simple_setup(tmp_path / "setups")
    first_dir = tmp_path / "first"
    second_dir = tmp_path / "second"

    texts: List[str] = []
    for directory in (first_dir, second_dir):
        directory.mkdir()
        parameters = SimulationParametersReader.read(Fleet.ONE_DAY)
        parameters.result_directory = str(directory / "results")
        session = RecordingSession(
            setup,
            directory,
            ParameterFileLibrary(search=(Fleet.SIMULATION_PARAMETERS, directory), write_to=directory),
        )
        texts.append(session.record(parameters).text)

    assert texts[0] == texts[1]
    assert texts[0].startswith(RecordedFileWriter.COMMENT_PREFIX)
    assert not Fleet.written(first_dir) and not Fleet.written(second_dir)


@pytest.mark.base
@pytest.mark.parametrize(
    "start, end, seconds, options, expected",
    [
        ("2021-01-01T00:00:00", "2021-01-02T00:00:00", 900, ("EXPORT_TO_CSV",), "one_day_15min_export"),
        ("2021-01-01T00:00:00", "2022-01-01T00:00:00", 60, ("PLOT_LINE",), "2021_minutely_plots"),
        ("2021-01-01T00:00:00", "2021-01-08T00:00:00", 3600, (), "one_week_hourly_plain"),
        (
            "2021-03-01T00:00:00",
            "2021-03-04T12:00:00",
            120,
            ("COMPUTE_OPEX",),
            "20210301T0000to20210304T1200_120s_costs",
        ),
    ],
)
def test_a_generated_name_describes_horizon_resolution_and_purpose(
    start: str, end: str, seconds: int, options: Tuple[str, ...], expected: str
) -> None:
    """Catches a naming scheme that would rename files between two runs of the recorder.

    The name has to be a function of the content and of nothing else, or the freshness job would
    see a rename every time somebody recorded the fleet. The last case is the awkward-period
    fallback — no table word covers three and a half days — and its expected name is pinned as a
    literal like the others, so a broken fallback cannot hide behind a vacuous self-comparison.
    """
    normalised = {
        "start_date": start,
        "end_date": end,
        "seconds_per_timestep": seconds,
        ParameterNormalisation.OPTIONS_KEY: options,
    }

    assert ParameterFileName.stem(normalised) == expected


class RecordedChildEnvironment:
    """Replaces :func:`subprocess.run` and keeps the environment each child was given.

    The driver's only channel to its children is that environment, so capturing it is enough; nothing
    is simulated.
    """

    def __init__(self) -> None:
        """Start with no recorded environments."""
        self.environments: List[dict] = []

    def __call__(self, *args, **kwargs) -> subprocess.CompletedProcess:
        """Record the environment and return a successful, silent process.

        Args:
            *args: the argument vector; ignored.
            **kwargs: the keyword arguments; ``env`` is recorded.

        Returns:
            A completed process with return code zero.
        """
        self.environments.append(dict(kwargs["env"]))
        return subprocess.CompletedProcess(args=args[0] if args else [], returncode=0, stdout="", stderr="")


@pytest.mark.base
def test_a_recording_child_picks_its_own_profile_directory(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The recorder does not set ``HISIM_LOCAL_LPG_CALC_INDEX`` for its children, and clears an inherited value.

    With the variable unset, each child derives its index from its own process id and cannot collide with
    another run on the same machine. A fixed index would put an hour-long recording in the same
    ``pylpg/C<index>`` directory as anything else using local profiles.
    """
    recorded = RecordedChildEnvironment()
    monkeypatch.setattr("hisim.energy_system.recording.child_recorder.subprocess.run", recorded)
    monkeypatch.setenv(ChildRecorder.LPG_INDEX_VARIABLE, "1")

    Recorder.record(
        setup=tmp_path / f"{Fleet.SIMPLE_STEM}.py",
        parameters=Fleet.ONE_DAY,
        out_dir=tmp_path,
        python=sys.executable,
    )

    assert len(recorded.environments) == 1
    assert ChildRecorder.LPG_INDEX_VARIABLE not in recorded.environments[0], (
        "the recorder pinned or passed on a local-LPG calculation index; cleared, the child derives "
        "its own from its process and cannot collide with another run"
    )


@pytest.mark.base
def test_a_recording_child_records_the_code_its_parent_is_running(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The child's ``PYTHONPATH`` starts at the parent's own package root, whatever the operator set.

    Failure mode caught: a recording made in one worktree that describes another checkout's code,
    because the child resolved ``hisim`` to whichever copy happens to be installed. It reports
    every twin fresh and is a false all-clear on exactly the files this script exists to keep
    honest -- P3's F-2, seen twice on the scenario-JSON regenerator before that script was retired.
    """
    recorded = RecordedChildEnvironment()
    monkeypatch.setattr("hisim.energy_system.recording.child_recorder.subprocess.run", recorded)
    monkeypatch.setenv(ChildRecorder.PATH_VARIABLE, os.pathsep.join(["/somewhere/else", ChildRecorder.package_root()]))

    Recorder.record(
        setup=tmp_path / f"{Fleet.SIMPLE_STEM}.py",
        parameters=Fleet.ONE_DAY,
        out_dir=tmp_path,
        python=sys.executable,
    )

    path = recorded.environments[0][ChildRecorder.PATH_VARIABLE].split(os.pathsep)
    assert path[0] == ChildRecorder.package_root() == str(Path(hisim.__file__).resolve().parent.parent)
    # What the operator set is kept behind it, and the root does not appear twice.
    assert path == [ChildRecorder.package_root(), "/somewhere/else"]


class CopyingStubRecorder:
    """A stand-in for the subprocess recorder that copies the committed twin as its recording.

    The freshness check's own rules — what counts as changed, missing, vanished or clean, and
    what the exit code says — are decisions about files, not about simulations, so a stub that
    produces a file per setup exercises all of them in under a second. What the stub writes is
    configurable per stem, and a stem it is told to refuse fails the way a real unrecordable
    setup would.
    """

    def __init__(self, failing: Sequence[str] = (), altered: Sequence[str] = (), silent: Sequence[str] = ()) -> None:
        """Prepares a stub.

        Args:
            failing: Stems the stub refuses outright.
            altered: Stems whose fresh recording differs from the committed twin.
            silent: Stems the stub reports as recorded without writing any file.
        """
        self.failing = set(failing)
        self.altered = set(altered)
        self.silent = set(silent)
        self.asked: List[str] = []

    def record(self, setup: Path, parameters: Path, out_dir: Path, python: str) -> SetupOutcome:
        """Pretends to record one setup by copying (or perturbing) its committed twin.

        Args:
            setup: The setup module.
            parameters: Ignored.
            out_dir: Where the pretended recording goes.
            python: Ignored.

        Returns:
            The outcome a real child with this behavior would produce.
        """
        del parameters, python
        stem = Recording(setup).stem
        self.asked.append(stem)
        if stem in self.failing:
            return SetupOutcome(stem=stem, ok=False, message="stub refusal", log="EF-R5")
        if stem not in self.silent:
            committed = Paths.ENERGY_SYSTEMS / f"{stem}{Paths.RECORDED_SUFFIX}"
            content = committed.read_text(encoding="utf-8")
            if stem in self.altered:
                content += "# moved\n"
            (out_dir / committed.name).write_text(content, encoding="utf-8")
        return SetupOutcome(stem=stem, ok=True)


@pytest.mark.base
def test_the_freshness_compare_classifies_every_kind_of_drift(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Catches a freshness comparison that lets one kind of drift through as clean.

    The gate is only as strong as this classification: a changed twin, a setup with no committed
    twin, a recording that succeeded without leaving a file, and a failed recording must land in
    exactly the buckets the report prints and the exit code reads. The failed one lands in *no*
    bucket on purpose — it is already a failure of the run — and the vanished one must never be
    skipped the way it once was.
    """
    _, twins_dir = Fleet.make_synthetic_fleet(tmp_path, stems=(Fleet.SIMPLE_STEM,))
    monkeypatch.setattr(Paths, "ENERGY_SYSTEMS", twins_dir)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    committed_stem = Fleet.SIMPLE_STEM
    (scratch / f"{committed_stem}{Paths.RECORDED_SUFFIX}").write_text(
        (twins_dir / f"{committed_stem}{Paths.RECORDED_SUFFIX}").read_text(encoding="utf-8")
        + "# moved\n",
        encoding="utf-8",
    )
    (scratch / f"not_a_committed_setup{Paths.RECORDED_SUFFIX}").write_text("anything", encoding="utf-8")
    outcomes = [
        SetupOutcome(stem=committed_stem, ok=True),
        SetupOutcome(stem="not_a_committed_setup", ok=True),
        SetupOutcome(stem="vanished_setup", ok=True),
        SetupOutcome(stem="broken_setup", ok=False, message="stub refusal"),
    ]

    report = FreshnessCheck.compare(outcomes, scratch)

    assert [stem for stem, _ in report.changed] == [committed_stem]
    assert report.missing == ["not_a_committed_setup"]
    assert report.vanished == ["vanished_setup"]
    assert not report.clean
    assert CheckReport().clean, "an empty report is the clean baseline the buckets are judged against"


@pytest.mark.base
def test_a_check_run_with_a_failed_recording_prints_no_all_clear(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """Catches the all-clear line contradicting the failure listing above it.

    A setup that fails to record is excluded from the comparison, so the report alone is clean;
    printing "every committed twin is exactly what recording produces" under a traceback naming a
    setup that never recorded misleads exactly the contributor the output exists for. The exit
    code was always right — this pins the words to it.
    """
    setups_dir, twins_dir = Fleet.make_synthetic_fleet(tmp_path)
    monkeypatch.setattr(Paths, "SETUPS", setups_dir)
    monkeypatch.setattr(Paths, "ENERGY_SYSTEMS", twins_dir)
    stub = CopyingStubRecorder(failing=["alpha_setup"])
    monkeypatch.setattr(Recorder, "record", stub.record)

    exit_code = main(["--check"])
    printed = capsys.readouterr().out

    assert exit_code == 1
    assert "alpha_setup: stub refusal" in printed
    assert "Every committed twin is exactly what recording produces." not in printed


@pytest.mark.base
def test_a_clean_check_run_passes_and_says_so(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """Catches the --check path itself: exit code zero and the all-clear, only when both are earned.

    This is the code the CI gate runs verbatim, and until now nothing drove it: a compare that
    always answered clean, or an exit code ignoring the report, would have shipped unnoticed.
    """
    setups_dir, twins_dir = Fleet.make_synthetic_fleet(tmp_path)
    monkeypatch.setattr(Paths, "SETUPS", setups_dir)
    monkeypatch.setattr(Paths, "ENERGY_SYSTEMS", twins_dir)
    stub = CopyingStubRecorder()
    monkeypatch.setattr(Recorder, "record", stub.record)

    exit_code = main(["--check"])
    printed = capsys.readouterr().out

    assert exit_code == 0
    assert sorted(stub.asked) == sorted(Fleet.SYNTHETIC_STEMS)
    assert "Every committed twin is exactly what recording produces." in printed


@pytest.mark.base
def test_a_check_run_with_a_moved_twin_fails_and_names_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """Catches a --check that finds a twin out of date and still ends with exit code zero.

    Every recording succeeds here and one of them differs from the committed file, the case the check exists for.
    """
    setups_dir, twins_dir = Fleet.make_synthetic_fleet(tmp_path)
    monkeypatch.setattr(Paths, "SETUPS", setups_dir)
    monkeypatch.setattr(Paths, "ENERGY_SYSTEMS", twins_dir)
    monkeypatch.setattr(Recorder, "record", CopyingStubRecorder(altered=["alpha_setup"]).record)

    exit_code = main(["--check"])
    printed = capsys.readouterr().out

    assert exit_code == 1
    assert "The committed twin of alpha_setup is out of date:" in printed and "+# moved" in printed
    assert "Every committed twin is exactly what recording produces." not in printed


@pytest.mark.base
def test_two_parallel_writers_of_the_same_new_parameters_converge_on_one_file(tmp_path: Path) -> None:
    """Catches the race the parallel fleet run would otherwise hit on a new parameter file.

    Two libraries that both read the directory before either wrote — exactly the state of two
    recorder children starting together — must both end up referencing one file: the name is a
    function of the content and creation is exclusive, so the loser adopts the winner's file
    instead of writing a discriminated duplicate that would fail the duplicate check and make
    the recorded twins depend on scheduling.
    """
    first_library = Fleet.library(tmp_path)
    second_library = Fleet.library(tmp_path)

    first = first_library.reference(Fleet.unshipped())
    second = second_library.reference(Fleet.unshipped())

    assert first.path == second.path
    assert Fleet.written(tmp_path) == [first.path.name]


@pytest.mark.base
def test_a_parallel_fleet_run_reports_outcomes_in_the_setups_order(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Catches a parallel run whose summary order depends on scheduling.

    Verdict lines print as children finish, but the outcome list feeds the summary and the
    comparison, and both have to read the same on every run: the list keeps the setups' own
    order however the pool interleaved them.
    """
    setups_dir, twins_dir = Fleet.make_synthetic_fleet(tmp_path)
    monkeypatch.setattr(Paths, "SETUPS", setups_dir)
    stub = StubRecorder()
    monkeypatch.setattr(Recorder, "record", stub.record)
    setups = SetupDiscovery.all_setups()

    outcomes = Recorder.record_all(setups, Fleet.ONE_DAY, twins_dir, sys.executable, jobs=4)

    assert len(setups) == len(Fleet.SYNTHETIC_STEMS)
    assert [outcome.stem for outcome in outcomes] == [
        recording.stem for recording in SetupDiscovery.recordings(setups)
    ]
