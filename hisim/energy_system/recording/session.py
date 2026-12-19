"""One recording, end to end: run a Python setup, observe it, write it down, prove it works.

The recorder's promise is not that it produces a file but that it produces a file that reproduces
the setup, so the last step of every recording is to load the file back through the executor, build
the system it describes and prepare that system for a run. A recorded file that does not get that
far is a failure of the recording, not a file somebody has to fix afterwards, and it is reported as
one. Preparing rather than merely building is what lets the check reach the configurations
themselves, since a component first reads what it was configured with when it prepares.

Since A-P3.1 that step also answers a second question. A twin leaves out every field a law
computed and this system declares a provider for, so the preset's own ``AUTO`` answers it — which
is a claim: that the laws and the declared contributions reproduce the context the setup built by
hand. The claim is checked, not trusted — every such field of the rebuilt system is compared with
the value the Python run produced, and a difference fails the recording naming the setup, the
component, the field, both numbers and the law. Pinning the number instead would hide exactly what
a twin exists to prove.

Everything before that step is the pipeline the other modules of this package implement — import
the setup, let it construct its components, let the simulator resolve the declared defaults,
observe, build — and this module is the order they run in. The one thing it owns itself is the
comment header: the schema reference an editor binds to, and the line saying which setup and which
parameters produced the file, so that a reader of a twenty-file directory never has to guess.

Each recording is meant to happen in its own process, because a setup mutates module state,
singletons and the local LPG calculation index, and two setups in one interpreter would record each
other's leftovers. The driver that records the whole fleet is what enforces that; a single call
here does not, so that a test can record without paying for a subprocess.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar, Mapping, Optional, Sequence, Tuple

from hisim.energy_system.comments import render_record
from hisim.energy_system.errors import EnergySystemErrorId, EnergySystemRecordingError
from hisim.energy_system.model import EnergySystemFile
from hisim.energy_system.record import ConfigBlockWriter
from hisim.energy_system.recording.builder import EnergySystemBuilder
from hisim.energy_system.recording.configs import SizedFieldDecision
from hisim.energy_system.recording.observe import RecordedSystem, observe
from hisim.energy_system.recording.parameters import ParameterFileLibrary, ParameterReference
from hisim.energy_system.repository import RepositoryLayout
from hisim.energy_system.schema_export import default_schema_path
from hisim.setup_rules.registry import SetupRuleRegistry
from hisim.setup_rules.rule import RuleStage
from hisim.simulationparameters import SimulationParameters


@dataclass(frozen=True)
class RecordingResult:
    """What one recording produced: the file, its text and the observation behind it.

    The observation is handed back rather than dropped because every check worth making about a
    recording compares the file with the run it came from — component count, wire set, the claim
    that a bare item really matches the declared defaults — and a caller that had to run the setup a
    second time to make those comparisons would be comparing two runs rather than one.

    ``text`` is the exact bytes written, header comments included, so a freshness check compares
    strings instead of re-reading what it just wrote, and ``parameters`` names the parameters file
    the header points at, which is not always the one the caller supplied: the recording follows
    the parameters the setup ended up with, and those may already be described by another file or
    by none at all.

    ``decisions`` is what the recorder concluded about the law-computed fields that reached the
    file: which was left to its preset, which stayed a number and for which of the two reasons. It
    does not cover every field a law computed — a field the setup assigned again after resolving is
    a plain override and no decision is made about it, and a field the preset already states never
    reaches the deviation block. It is the flip count a re-record is reviewed by, and the reason a
    caller can answer "why is this line still a number" without reading the file.
    """

    setup: str
    path: Path
    model: EnergySystemFile
    text: str
    observed: RecordedSystem
    parameters: ParameterReference
    decisions: Tuple[SizedFieldDecision, ...] = ()


class RecordedFileWriter:
    """The two comment lines a recorded file carries, and how they are told from its body.

    A recorded file is canonical YAML with a short header above it: the schema reference that makes
    an editor check the file while it is being read, and one line naming what produced it. Both are
    comments, so the reader ignores them and the canonical writer never emits them — which is
    exactly why the split has to be defined in one place. The round-trip rule of the format is that
    re-emitting a file reproduces it, and for a recorded file that rule holds of the body.

    Nothing in the header may change between two recordings of the same setup on two machines. That
    rules out a timestamp, a user name and a commit hash, and it is why the recorder states a
    version of its own rather than the version of the repository it happens to sit in.
    """

    #: Version of the recorder itself, stated in the header. It changes when the *shape* of what a
    #: recording produces changes, never per commit: a freshness check re-records every setup and
    #: fails on any diff, so a header that moved with the repository would fail it constantly.
    RECORDER_VERSION: ClassVar[str] = "1"

    #: The editor binding, written relative to the file so that it survives a checkout anywhere.
    SCHEMA_LINE: ClassVar[str] = "# yaml-language-server: $schema={schema}"

    #: How the origin line opens. It is the recorder's signature on a file: a file whose header
    #: carries it was written by this class and may be rewritten, and a file whose header does not
    #: was written by somebody and must not be. Kept separate from the line itself so that the
    #: writer and the overwrite guard cannot come to disagree about the spelling.
    MARKER: ClassVar[str] = "# Recorded from "

    #: The one line saying what produced the file, naming both inputs and the recorder version.
    ORIGIN_LINE: ClassVar[str] = (
        MARKER + "{setup} with {parameters} by the HiSim energy-system recorder v{version}."
    )

    #: The extra line a probe recording carries, naming the module configuration it was recorded
    #: under. The baseline probe never carries it: it is recorded with no module configuration at
    #: all, so its file has to be the very twin the plain recorder writes, header included.
    PROBE_LINE: ClassVar[str] = "# Probe configuration '{probe}' of {probes}."

    #: What every comment line of the header starts with, which is how the body is found again.
    COMMENT_PREFIX: ClassVar[str] = "#"

    #: The suffix a recorded energy-system file carries, appended to the setup's own stem.
    SUFFIX: ClassVar[str] = ".energy_system.yaml"

    @classmethod
    def header(
        cls,
        setup: str,
        parameters: str,
        out_dir: Path,
        probe: str = "",
        probes: str = "",
    ) -> str:
        """Builds the comment header of one recorded file.

        Args:
            setup: The setup module, spelled as the file should name it.
            parameters: The simulation-parameters file, likewise.
            out_dir: Where the file is written, which is what the schema reference is relative to.
            probe: The probe column this recording is one of, empty for an ordinary recording and
                for the baseline probe, whose file is the ordinary recording.
            probes: The probe list the column comes from, named beside it.

        Returns:
            The header, ending in a newline.
        """
        schema = Path(os.path.relpath(default_schema_path(), out_dir)).as_posix()
        lines = [
            cls.SCHEMA_LINE.format(schema=schema),
            cls.ORIGIN_LINE.format(setup=setup, parameters=parameters, version=cls.RECORDER_VERSION),
        ]
        if probe:
            lines.append(cls.PROBE_LINE.format(probe=probe, probes=probes))
        return "\n".join(lines) + "\n"

    @classmethod
    def split(cls, text: str) -> Tuple[str, str]:
        """Separates a recorded file's comment header from its canonical body.

        Args:
            text: The whole file.

        Returns:
            The header and the body; the header is empty for a file that carries none.
        """
        lines = text.splitlines(keepends=True)
        end = 0
        while end < len(lines) and lines[end].startswith(cls.COMMENT_PREFIX):
            end += 1
        return "".join(lines[:end]), "".join(lines[end:])

    @classmethod
    def was_recorded(cls, text: str) -> bool:
        """Whether a file's text carries this writer's signature in its comment header.

        Only the header is inspected, because that is the only part of the file the recorder
        writes itself; a body that happens to contain the marker inside a description would
        otherwise pass a file off as regenerable.

        Args:
            text: The whole content of an existing file.

        Returns:
            ``True`` when one of the leading comment lines opens with :attr:`MARKER`.
        """
        header, _ = cls.split(text)
        return any(line.startswith(cls.MARKER) for line in header.splitlines())


class RecordingSession:
    """Runs one setup and writes the energy-system file that describes what it built.

    A session is a small object over the two paths a recording needs — the setup and the output
    directory — because both appear in more than one step and threading them through as arguments
    made every step's signature about bookkeeping rather than about what it does. The parameters
    file is not one of them: the header names the file the library resolved the run's parameters
    to, which the recording finds for itself.

    The setup is spelled relative to the repository wherever it lies inside it, and so is that
    parameters file, because those two strings go into the file's header and a header carrying an
    absolute path would differ between two machines recording the same setup.
    """

    #: Files that mark the repository root, used to spell the two input paths relatively and to
    #: find the directory recorded files belong in. Taken from the shared layout so that the
    #: recorder, the probe list and the command line all find the same checkout.
    ROOT_MARKERS: ClassVar[Tuple[str, ...]] = RepositoryLayout.ROOT_MARKERS

    #: Where recorded files go unless a caller says otherwise: beside the hand-written exemplar,
    #: which is where every energy-system file of this repository lives.
    DEFAULT_OUTPUT_DIRECTORY: ClassVar[str] = RepositoryLayout.ENERGY_SYSTEMS_DIRECTORY

    #: Where the shared simulation-parameters files live. They are a library of their own rather
    #: than neighbours of the twins: a recording references one, a hand-started run picks one, and
    #: which system a parameter set is used with is nobody's business but the caller's.
    PARAMETERS_DIRECTORY: ClassVar[str] = RepositoryLayout.PARAMETERS_DIRECTORY

    def __init__(
        self,
        module_path: Path,
        out_dir: Path,
        library: Optional[ParameterFileLibrary] = None,
        *,
        module_config: Optional[Path] = None,
        probe: str = "",
        probes: str = "",
    ) -> None:
        """Prepares one recording.

        The parameters file the run was started from is deliberately not among the arguments. The
        header names the file the recording *resolved* to, which the library answers from the
        parameters the setup ended up with, and that is not always the file the caller opened.

        Args:
            module_path: The ``system_setups/*.py`` module to record.
            out_dir: Directory the recorded file is written to; created when it does not exist.
            library: The parameter files this recording may reference, and where a new one goes.
                One library shared across a fleet-wide run is what lets two setups needing the
                same new parameters share a single file; the default library searches both the
                repository's own directory and the output directory.
            module_config: A module-configuration file handed to the setup, which is how one probe
                of a grouping pass differs from another. Omitted for an ordinary recording and for
                the baseline probe, both of which record the setup's own class defaults.
            probe: The probe column this recording fills, which becomes part of the file's name and
                of its header so that several probes can live in one directory and be told apart.
                Empty for an ordinary recording and for the baseline, whose file is that recording.
            probes: The probe list the column comes from, named in the header beside the column.
        """
        self.module_path = Path(module_path).resolve()
        self.out_dir = Path(out_dir)
        self.stem = self.module_path.stem
        self.library = library if library is not None else self.default_library(self.module_path, self.out_dir)
        self.module_config = Path(module_config) if module_config is not None else None
        self.probe = probe
        self.probes = probes

    @classmethod
    def default_library(cls, near: Path, out_dir: Path) -> ParameterFileLibrary:
        """Builds the parameter-file library a single recording uses when a caller supplies none.

        It searches the repository's own parameter library first and the output directory second,
        so that a caller recording into a temporary place still references the committed parameter
        files instead of writing private copies of them.

        Where a genuinely new parameter set lands follows the same reasoning: a recording into the
        repository adds it to the library, where the next recording and any hand-started run will
        find it, while a recording into a temporary directory keeps everything it writes there --
        which is what lets the freshness check record the whole fleet without touching the tree.

        Args:
            near: The setup being recorded, from which the repository is found.
            out_dir: Where the recording is written.

        Returns:
            The library.
        """
        library = cls.parameters_directory(near)
        into_the_repository = Path(out_dir).resolve() == cls.default_output_directory(near).resolve()
        return ParameterFileLibrary(
            search=(library, Path(out_dir)),
            write_to=library if into_the_repository else Path(out_dir),
        )

    @classmethod
    def parameters_directory(cls, near: Path) -> Path:
        """The repository's library of shared simulation-parameters files.

        Args:
            near: The setup module being recorded, from which the repository is found.

        Returns:
            The ``simulation_parameters/`` directory of the checkout the setup belongs to.
        """
        return RepositoryLayout.root(near) / cls.PARAMETERS_DIRECTORY

    @classmethod
    def default_output_directory(cls, near: Path) -> Path:
        """The directory a recording is written to when the caller names none.

        Recorded files belong beside the hand-written exemplar and the shared parameter files, so
        the default is the repository's own ``energy_systems/``. The repository is found by walking
        up from the setup being recorded rather than from this module, so an editable checkout and
        an installed package answer the same thing; a setup outside any checkout falls back to the
        plain relative name, which is what a caller running from the repository root would type.

        Args:
            near: The setup module being recorded.

        Returns:
            The output directory.
        """
        return RepositoryLayout.root(near) / cls.DEFAULT_OUTPUT_DIRECTORY

    @classmethod
    def relative(cls, path: Path) -> str:
        """Spells one path relative to the repository root, or by its name when it lies outside.

        Args:
            path: The path to spell.

        Returns:
            A forward-slash path that is the same string on every machine.
        """
        return RepositoryLayout.relative(path)

    def record(self, parameters: SimulationParameters) -> RecordingResult:
        """Runs the setup, writes the file and proves that the file builds.

        Args:
            parameters: The parameters handed to the setup; a setup may still replace fields of it,
                and what the simulator ends up with is what the observation records.

        Returns:
            The recording.

        Raises:
            EnergySystemRecordingError: ``EF-R1`` … ``EF-R4`` when the observed system cannot be
                written down, ``EF-R5`` when the written file does not load, validate or build,
                ``EF-R11`` when an aggregator's control outputs cannot be paired with the feeds
                they belong to, ``EF-R12`` when a file the recorder did not write is already at the
                output path, ``EF-R13`` when a field the file leaves to a law does not come back as
                the number the run produced, and ``EF-R14`` when the rebuilt system has no such
                component or the component no such field. Every one of these leaves the output path
                as it was: the text is verified from a staging file beside it and only then renamed
                into place.
            SetupRuleViolation: When the build rules a run checks before its first step refuse the
                system (``hisim/setup_rules/``), on the components as added or connected; nothing
                is written.
            UndeclaredSetupKindError: When the setup declares no kind.
        """
        from hisim.hisim_main import get_description_from_py, initialize_from_python  # noqa: PLC0415

        setup_name = self.relative(self.module_path)
        configuration = str(self.module_config) if self.module_config is not None else None
        simulator = initialize_from_python(str(self.module_path), parameters, configuration)
        # The build rules of a run judge the system before it is recorded: a system a run would refuse is never
        # written down as a twin.
        registry = SetupRuleRegistry.collect()
        registry.run(RuleStage.BUILD, simulator.added_system(), simulator.setup_kind)
        simulator.prepare_calculation()
        simulator.connect_all_components()
        registry.run(RuleStage.BUILD, simulator.built_system(), simulator.setup_kind)
        observed = observe(simulator, setup=setup_name)
        reference = self.library.reference(simulator.get_simulation_parameters())
        builder = EnergySystemBuilder(observed)
        model = builder.build(self.stem, get_description_from_py(self.module_path) or None)
        text = self.render(model, setup_name, reference.path, builder.notes)
        self.write(text, simulator.get_simulation_parameters().result_directory, reference.path, builder.checks)
        return RecordingResult(
            setup=setup_name,
            path=self.path,
            model=model,
            text=text,
            observed=observed,
            parameters=reference,
            decisions=tuple(builder.decisions),
        )

    @property
    def path(self) -> Path:
        """Where this recording's file goes.

        Returns:
            ``<out dir>/<setup stem>.energy_system.yaml``, with the probe column inserted before
            the suffix when this recording is one probe of several sharing a directory.
        """
        label = f".{self.probe}" if self.probe else ""
        return self.out_dir / f"{self.stem}{label}{RecordedFileWriter.SUFFIX}"

    #: Suffix of the file a recording is verified from before it is renamed onto :attr:`path`. It
    #: sits in the output directory rather than a temporary one, because a rename is only atomic
    #: within a filesystem and the schema reference a header carries is written relative to that
    #: directory. It ends in ``.yaml`` because the loader refuses anything else, and it deliberately
    #: does *not* end in ``.energy_system.yaml``, so that the globs which enumerate a directory of
    #: twins cannot see a recording that is still being checked.
    STAGING_SUFFIX: ClassVar[str] = ".recording-check.yaml"

    @property
    def staging_path(self) -> Path:
        """Where the text sits while it is being verified.

        Returns:
            The output directory's ``<setup stem><probe label>.recording-check.yaml``, beside
            :attr:`path` and never equal to it.
        """
        label = f".{self.probe}" if self.probe else ""
        return self.out_dir / f"{self.stem}{label}{self.STAGING_SUFFIX}"

    def render(
        self,
        model: EnergySystemFile,
        setup_name: str,
        parameters_path: Path,
        notes: Optional[Mapping[str, Mapping[str, str]]] = None,
    ) -> str:
        """Builds the text of one recorded file: its header and its canonical body.

        Nothing is written here. Rendering and writing are separate because the text has to be
        verified before it may land at the path a reader trusts, and the verification needs the
        text.

        Args:
            model: The model to emit.
            setup_name: The setup as the header names it.
            parameters_path: The parameters file the header names, which is the one describing
                what the setup ended up with rather than the one it was started from.
            notes: The trailing comment each pinned configuration line carries, by component and
                field. Without them the body is exactly what the canonical writer produces.

        Returns:
            The complete text, header included.
        """
        header = RecordedFileWriter.header(
            setup_name, self.relative(parameters_path), self.out_dir, self.probe, self.probes
        )
        return header + render_record(model, notes=notes)

    def write(
        self,
        text: str,
        result_directory: str,
        parameters_path: Path,
        checks: Sequence[SizedFieldDecision] = (),
    ) -> None:
        """Verifies one rendered recording and only then lets it land at :attr:`path`.

        The order is the point. A file that does not build, or whose sized fields come back as
        other numbers, used to be written first and refused afterwards, which left a loadable and
        wrong twin on disk for the next reader — or for the next ``--check``, which would then
        compare against it. Now the text goes to a staging file beside the target, the whole
        verification runs against *that* path, and only a verification that passed renames it into
        place. A failure removes the staging file, so the output path is exactly what it was before
        the recording started, whether that is the previous twin or nothing at all.

        A file already at the target is overwritten only when the recorder wrote it: refreshing the
        fleet re-records every twin over its predecessor, and that has to keep working. A file
        without the recorder's header line is somebody's own energy system that happens to share
        the setup's stem, and writing over it would destroy work no re-recording can bring back, so
        it is refused before anything is staged.

        Args:
            text: The rendered file, as :meth:`render` produced it.
            result_directory: Where the verification build may put anything it writes.
            parameters_path: The parameters file the recording references, read fresh for the
                verification build.
            checks: The fields the file leaves to a law, each carrying the value the run produced.

        Raises:
            EnergySystemRecordingError: ``EF-R12`` when a file the recorder did not produce sits
                where this recording would go, ``EF-R5`` when the staged file does not build, and
                ``EF-R13``/``EF-R14`` when a field it left to a law does not come back as the
                number the run produced.
        """
        self.refuse_to_overwrite_a_hand_authored_file()
        self.out_dir.mkdir(parents=True, exist_ok=True)
        staged = self.staging_path
        staged.write_text(text, encoding="utf-8")
        try:
            self.verify(len(text), staged, parameters_path, result_directory, checks)
        except BaseException:
            staged.unlink(missing_ok=True)
            raise
        os.replace(staged, self.path)

    def refuse_to_overwrite_a_hand_authored_file(self) -> None:
        """Stops the recording when the target path holds a file the recorder did not write.

        Undecodable bytes are read as replacement characters rather than raised on, so a file that
        is not text at all is refused as a file the recorder did not write, which is what it is.

        Raises:
            EnergySystemRecordingError: ``EF-R12`` naming the path, when the file exists and its
                comment header does not carry the recorder's own origin line.
        """
        if not self.path.exists():
            return
        if RecordedFileWriter.was_recorded(self.path.read_text(encoding="utf-8", errors="replace")):
            return
        raise EnergySystemRecordingError(
            EnergySystemErrorId.RECORDED_WOULD_OVERWRITE,
            f"{self.setup_label}:{self.path}",
            f"'{self.path}' already exists and was not produced by the recorder: its header "
            f"carries no '{RecordedFileWriter.MARKER.strip()}' line, so it is a hand-authored "
            "energy system that recording would silently destroy.",
            remedy=(
                "Delete or move the hand-authored file if it is really meant to become a recorded "
                "twin, or record with '--out' pointing somewhere else."
            ),
        )

    def verify(
        self,
        written: int,
        staged: Path,
        parameters_path: Path,
        result_directory: str,
        checks: Sequence[SizedFieldDecision] = (),
    ) -> None:
        """Loads the file back through the executor, builds it and prepares it for a run.

        This is the recorder's whole claim, so it is checked on every recording rather than in a
        test: a file that cannot be loaded, validated, configured, wired or prepared does not
        describe the setup it was recorded from, whatever it looks like.

        Preparing is the step past building, and it is here because building alone stops before
        any component has looked at the configuration it was handed. ``i_prepare_simulation`` is
        where a weather source becomes a directory to read, where a photovoltaic array runs its
        year and where a cache key is computed, so a configuration that is wrong in a way only its
        own component can tell is wrong is refused here rather than in somebody's simulation. The
        step costs one more pass over the components with every cache already warm — the run that
        was just recorded filled them, in this same process — so it is measurably free.

        What it does not reach is worth stating, because the defect that prompted it lived there:
        a component that only reads a configuration field inside ``i_simulate`` still gets away
        with a wrong value, and a solar-thermal collector reading its tilt and its azimuth per
        timestep is exactly that case — its coordinates are read while it prepares, which this
        step does reach, but the two angles it points at the sun with are not.
        Closing that would mean simulating, which the recorder deliberately
        does not do: it verifies that the file describes a system that can start, not that the
        system produces the same numbers, and the second question is the parity rig's and needs
        two runs to answer.

        Args:
            written: Length of the rendered file, quoted in the message so that a failure says
                whether anything was produced at all.
            staged: Where that text currently sits — a file beside the target, not the target
                itself, so that a refusal leaves the output path untouched.
            parameters_path: The parameters file the recording references, read fresh so that the
                verification proves the *pair* builds rather than inheriting the Python run's
                mutations.
            result_directory: Where the verification build may put anything it writes, taken from
                the run that was just recorded so that a caller's temporary directory is honoured.
            checks: The fields the file leaves to a law, each carrying the value the Python run
                produced; every one of them is compared against what the rebuilt system holds.

        Raises:
            EnergySystemRecordingError: ``EF-R5`` carrying the refusal verbatim, whether it came
                from the executor or from a component preparing itself, ``EF-R13`` when a field the
                file leaves to a law resolves to something else, and ``EF-R14`` when the rebuilt
                system has no such component or the component no such field.
        """
        from hisim.energy_system.executor import build_energy_system  # noqa: PLC0415

        parameters = self.read_parameters(parameters_path)
        parameters.result_directory = result_directory
        try:
            built = build_energy_system(staged, parameters)
            built.simulator.prepare_calculation()
        except Exception as refusal:  # pylint: disable=broad-except
            raise EnergySystemRecordingError(
                EnergySystemErrorId.RECORDED_FILE_REJECTED,
                f"{self.setup_label}:{self.path}",
                f"the {written}-byte file recorded from '{self.setup_label}' does not build: {refusal}",
                remedy=(
                    "Nothing was written to the twin's path; the text is in the recording's own "
                    "message. A recording that does not build means the setup uses something the "
                    "format cannot yet express."
                ),
            ) from refusal
        self.check_resizing(built, checks)

    def check_resizing(self, built: Any, checks: Sequence[SizedFieldDecision]) -> None:
        """Holds every field the written file left to its preset to the number the run produced.

        This is the second half of A-P3.1 and the only place the twin's central claim is tested.
        Leaving a field out says that the laws, plus the facts the recorded components declare,
        reproduce the context the setup assembled by hand; a difference means they do not, and the
        difference is the finding — a fact bound to the wrong provider, a law reading something the
        setup computed differently, an archetype value that never reached the component that
        contributes it. Pinning the number on a mismatch would make the twin agree with the setup
        by refusing to say anything, which is the opposite of what it is for.

        A missing component and a missing field are their own failure, not a mismatch against
        ``None``. Both lookups used to fall back to ``None``, which let a decision whose run value
        happened to be ``None`` — an optional sized field that computed nothing — pass while the
        rebuilt system contained neither the component nor the field, and made every other such
        case report "resolves it to None" as though a law had produced it. They are refused as
        ``EF-R14`` instead, a separate code rather than a reused ``EF-R13`` because the finding is
        different in kind: not "the laws compute another number" but "the file does not describe
        what the recorder thought it wrote".

        Args:
            built: The system the written file produced, whose resolved configurations are read.
            checks: The fields the block omitted, each with the value the run produced.

        Raises:
            EnergySystemRecordingError: ``EF-R13`` naming the setup, the component, the field, both
                values and the law; ``EF-R14`` when the rebuilt system holds no component of that
                name, or that component's configuration no such field.
        """
        for decision in checks:
            config = self.rebuilt_config(built, decision)
            if not hasattr(config, decision.field):
                raise EnergySystemRecordingError(
                    EnergySystemErrorId.RECORDED_FIELD_MISSING,
                    f"{self.setup_label}:components.{decision.component}.config.{decision.field}",
                    f"'{decision.component}' was rebuilt as {type(config).__name__}, which has no "
                    f"field '{decision.field}' — the field '{decision.law}' computed in the Python "
                    "run, and which the twin therefore left to a law.",
                    remedy=(
                        "The recorded class and the class the run used disagree about their "
                        "fields. Re-record after the rename, or fix the class the file names."
                    ),
                )
            actual = ConfigBlockWriter.plain(
                getattr(config, decision.field), decision.component, decision.field
            )
            if actual == decision.value:
                continue
            raise EnergySystemRecordingError(
                EnergySystemErrorId.RECORDED_AUTO_DIFFERS,
                f"{self.setup_label}:components.{decision.component}.config.{decision.field}",
                f"'{decision.component}.{decision.field}' was left to its preset because "
                f"'{decision.law}' computed {decision.value!r} in the Python run, but the "
                f"recorded file resolves it to {actual!r}.",
                remedy=(
                    "The laws and the declared sizing contributions do not reproduce the context "
                    "the setup built by hand. Fix the law, the contribution or the setup; the twin "
                    "is not pinned to the run's number, because that would hide the difference."
                ),
            )

    def rebuilt_config(self, built: Any, decision: SizedFieldDecision) -> Any:
        """Finds one decided component's configuration in the rebuilt system, or refuses.

        The lookup raises rather than answering ``None`` because ``None`` is a value a field may
        legitimately hold, and a comparison against it would turn a component that is not in the
        file at all into a silent pass.

        Args:
            built: The system the staged file produced.
            decision: The decision naming the component to find.

        Returns:
            That component's resolved configuration.

        Raises:
            EnergySystemRecordingError: ``EF-R14`` naming the setup, the component and the names
                the rebuilt system does hold.
        """
        try:
            return built.configured.config_of(decision.component)
        except KeyError as missing:
            raise EnergySystemRecordingError(
                EnergySystemErrorId.RECORDED_FIELD_MISSING,
                f"{self.setup_label}:components.{decision.component}",
                f"the recorded file does not rebuild a component named '{decision.component}', "
                f"whose '{decision.field}' the twin left to '{decision.law}'.",
                alternatives=[name for name, _config in built.configured.configs],
                alternatives_label="components",
                offending_value=decision.component,
                remedy=(
                    "A component the recorder decided about has to be in the file it wrote. This "
                    "is a defect in the recorder, not in the setup."
                ),
            ) from missing

    @property
    def setup_label(self) -> str:
        """The setup as messages name it.

        Returns:
            The repository-relative spelling of the setup module.
        """
        return self.relative(self.module_path)

    @classmethod
    def read_parameters(cls, parameters_path: Path) -> SimulationParameters:
        """Reads a fresh parameters object for the verification build.

        A fresh read rather than the object the setup was handed, because a setup routinely mutates
        the parameters it is given — post-processing options, logging level, the year — and the
        verification is meant to prove the *file* builds, not to inherit whatever the Python path
        left behind.

        Args:
            parameters_path: The parameters file the recording references.

        Returns:
            The parameters as the file on disk states them.
        """
        from hisim.energy_system.executor import SimulationParametersReader  # noqa: PLC0415

        return SimulationParametersReader.read(parameters_path)


def record_setup(
    module_path: Path,
    parameters: SimulationParameters,
    out_dir: Path,
    *,
    library: Optional[ParameterFileLibrary] = None,
    module_config: Optional[Path] = None,
    probe: str = "",
    probes: str = "",
) -> RecordingResult:
    """Records one Python setup as an energy-system file and proves the file builds.

    The public entry point of the recorder: one setup, one parameters object, one directory, and a
    file that describes what the setup built. Nothing about the setup is changed and nothing about
    the file is guessed — every value comes from the objects the setup constructed.

    The header's second input is not this call's ``parameters`` argument but the parameters *file*
    the library resolved the run to: a setup may change the parameters it was handed, and what the
    header has to name is the file describing what the setup ended up with, which may be a file
    beside the recording, a file the recording had to write, or neither of the caller's choosing.

    Args:
        module_path: The ``system_setups/*.py`` module to record.
        parameters: The parameters handed to the setup.
        out_dir: Where the recorded file goes.
        library: The parameter files this recording may reference; the default searches the
            repository's own directory and the output directory. A caller recording several setups
            passes one library to all of them so that they can share a newly written file.
        module_config: A module-configuration file handed to the setup; ``None`` records the
            setup's own class defaults, which is what an ordinary recording does.
        probe: The probe column this recording fills, empty for an ordinary recording.
        probes: The probe list the column comes from.

    Returns:
        The recording, carrying the file, its text and the observation it was built from.

    Raises:
        EnergySystemRecordingError: For any of the ``EF-Rx`` conditions.
    """
    session = RecordingSession(
        Path(module_path),
        Path(out_dir),
        library,
        module_config=module_config,
        probe=probe,
        probes=probes,
    )
    return session.record(parameters)
