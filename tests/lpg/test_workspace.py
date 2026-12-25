"""The index scheme that keeps two local-LPG runs out of each other's working directory.

``pylpg`` computes inside its own installed package, in a directory named after the calculation
index, so the index is the only isolation available. HiSim defaulted it to ``1`` and the
multi-household request restarted its own counter at ``1``, which put every concurrent run in
``pylpg/C1``: sqlite files corrupted each other and a finishing run deleted the folder a running one
was still using. These tests pin the replacement rule -- distinct base indices give disjoint blocks
of directories, an occupied directory stops the run by name, and a run releases what it claimed
whether it succeeded or failed -- and the pool a parallel driver hands those base indices out from.

None of them start a calculation or download anything; they exercise arithmetic, filesystem checks
and -- with the download replaced by a fake -- where the binaries are installed, which is why they
are ``base`` rather than ``local_lpg``.
"""

import ast
import inspect
import pathlib
import re
import sys
from typing import Any, ClassVar, List, Optional

import pytest
from pylpg import lpg_execution

from hisim.calculation_scope import CalculationScope
from hisim.lpg.workspace import (
    GeneratorRun,
    LocalLpgCalculationFailedError,
    LpgBaseIndexPool,
    PylpgWorkingDirectoryInUseError,
    PylpgWorkspace,
)
from hisim.result_path_provider import ResultPathProvider
from hisim.write_guard import CalculationDirectories, GuardMode, WriteGuard

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__email__ = "n.pflugradt@fz-juelich.de"
__status__ = "development"


@pytest.mark.base
def test_the_default_base_index_is_the_process_when_nothing_is_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With no override the base index is the process id, which no two live runs share.

    The point of the change is that the default is no longer a constant. Any process-derived value
    would do; the process id is chosen because the kernel already guarantees it is unique among
    running processes, so concurrent runs separate without coordinating.
    """
    monkeypatch.delenv(PylpgWorkspace.INDEX_ENVIRONMENT_VARIABLE, raising=False)
    assert PylpgWorkspace.default_base_index() > 0


@pytest.mark.base
def test_an_explicit_base_index_overrides_the_process(monkeypatch: pytest.MonkeyPatch) -> None:
    """A caller that allocates indices itself keeps control of them.

    The parallel scenario regenerator hands each of its workers a small index of its own, which is
    the one place in the repository that got the working-directory problem right. That has to keep
    working, so the environment variable still wins over the derivation.
    """
    monkeypatch.setenv(PylpgWorkspace.INDEX_ENVIRONMENT_VARIABLE, "17")
    assert PylpgWorkspace.default_base_index() == 17


@pytest.mark.base
def test_two_base_indices_never_derive_the_same_calculation_index() -> None:
    """Blocks derived from different base indices are disjoint, which is the whole guarantee.

    Numbering a multi-household request consecutively from the base would collide immediately with a
    process-derived base, because process ids are handed out in sequence and two runs started back
    to back would differ by one. The stride is what prevents that, so the disjointness is asserted
    across the full width of a block rather than on a couple of examples.
    """
    first_block = {
        PylpgWorkspace.calculation_index(4242, ordinal) for ordinal in range(PylpgWorkspace.HOUSEHOLDS_PER_BASE_INDEX)
    }
    second_block = {
        PylpgWorkspace.calculation_index(4243, ordinal) for ordinal in range(PylpgWorkspace.HOUSEHOLDS_PER_BASE_INDEX)
    }
    assert len(first_block) == PylpgWorkspace.HOUSEHOLDS_PER_BASE_INDEX
    assert first_block.isdisjoint(second_block)


@pytest.mark.base
def test_a_request_wider_than_the_stride_is_refused() -> None:
    """A request that would spill out of its block fails rather than quietly overlapping the next.

    The stride bounds how many households one request can hold. Exceeding it silently would restore
    exactly the defect the stride exists to prevent, so the arithmetic refuses instead.
    """
    with pytest.raises(ValueError):
        PylpgWorkspace.calculation_index(1, PylpgWorkspace.HOUSEHOLDS_PER_BASE_INDEX)


@pytest.mark.base
def test_claiming_a_free_directory_returns_a_path_that_does_not_exist_yet(tmp_path: Any) -> None:
    """A claim on a free index yields the path pylpg will create, and creates nothing itself.

    The claim is a check, not a reservation: ``pylpg`` makes the directory when it starts, and
    creating it here would make the very next claim of the same index fail.
    """
    directory = PylpgWorkspace.claim(PylpgWorkspace.calculation_index(987654321, 0), pathlib.Path(tmp_path))
    assert not directory.exists()
    assert directory.name.startswith("C")


@pytest.mark.base
def test_claiming_an_occupied_directory_fails_and_names_the_index(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    """An occupied directory stops the run immediately with a message a reader can act on.

    Letting the calculation start would either destroy a run that is still going -- ``LPGExecutor``
    clears whatever it finds -- or fail much later with ``Directory not empty``, which is how a
    development box degraded over a session. The message therefore has to say which index collided
    and what the two possible causes are.
    """
    occupied_index = PylpgWorkspace.calculation_index(555, 0)

    def working_directory_in_tmp(calculation_index: int, root: Any = None) -> pathlib.Path:
        del root
        return pathlib.Path(tmp_path) / f"C{calculation_index}"

    monkeypatch.setattr(PylpgWorkspace, "working_directory", staticmethod(working_directory_in_tmp))
    working_directory_in_tmp(occupied_index).mkdir()

    with pytest.raises(PylpgWorkingDirectoryInUseError) as failure:
        PylpgWorkspace.claim(occupied_index, pathlib.Path(tmp_path))

    assert str(occupied_index) in str(failure.value)
    assert PylpgWorkspace.INDEX_ENVIRONMENT_VARIABLE in str(failure.value)


@pytest.mark.base
def test_release_removes_the_directories_a_run_claimed(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    """Cleanup is driven by the claimed indices, so it works for a run that never got a result folder.

    The old cleanup deleted the parent of the result folder the calculation returned, and skipped
    itself entirely when the run failed before producing one. That left the directory on disk and the
    next run failed on ``Directory not empty`` before it started, which is how one failure poisoned
    the next. Indices are known before the attempt begins, so releasing by index covers both
    outcomes; an index whose directory is already gone is skipped rather than raising, because this
    runs in a ``finally`` where an exception would mask the real failure.
    """

    def working_directory_in_tmp(calculation_index: int, root: Any = None) -> pathlib.Path:
        del root
        return pathlib.Path(tmp_path) / f"C{calculation_index}"

    monkeypatch.setattr(PylpgWorkspace, "working_directory", staticmethod(working_directory_in_tmp))
    claimed = [PylpgWorkspace.calculation_index(31, ordinal) for ordinal in range(2)]
    working_directory_in_tmp(claimed[0]).mkdir()
    (working_directory_in_tmp(claimed[0]) / "results").mkdir()

    PylpgWorkspace.release(claimed, pathlib.Path(tmp_path))

    assert not working_directory_in_tmp(claimed[0]).exists()
    assert not working_directory_in_tmp(claimed[1]).exists()


@pytest.mark.base
def test_a_calculation_that_left_no_results_is_reported_as_a_calculation_failure(tmp_path: Any) -> None:
    """A missing result directory names the calculation, not an arbitrary json file.

    ``pylpg`` runs the LoadProfileGenerator with ``subprocess.run`` and neither passes
    ``check=True`` nor reads the return code, so a calculation that died returns looking like one
    that worked. Reading its outputs then fails on whichever file is opened first, which is how a
    dead calculation used to be reported as ``FileNotFoundError`` on
    ``.../BodilyActivityLevel.High.HH1.json`` with no mention of the generator.
    """
    with pytest.raises(LocalLpgCalculationFailedError) as failure:
        PylpgWorkspace.verify_results_were_produced(200, str(tmp_path / "never_created"))

    assert "200" in str(failure.value), "the message must name the calculation index"
    assert "produced no results" in str(failure.value)


@pytest.mark.base
def test_the_generators_own_log_is_quoted_into_the_failure(tmp_path: Any) -> None:
    """The reason a calculation failed is in the generator's log, so the error carries it.

    The log is deleted moments later by :meth:`PylpgWorkspace.release`, and on a CI runner the whole
    directory goes with the workspace, so a message that merely names the file is a message that
    tells a later reader nothing.
    """
    results = tmp_path / "results" / "Results"
    results.mkdir(parents=True)
    (results.parent / PylpgWorkspace.LOG_FILE_NAME).write_text(
        "Error: database is locked\n", encoding="utf-8"
    )

    with pytest.raises(LocalLpgCalculationFailedError) as failure:
        PylpgWorkspace.verify_results_were_produced(300, str(results))

    assert "database is locked" in str(failure.value), "the generator's own reason must be quoted"


@pytest.mark.base
def test_results_that_are_present_pass_silently(tmp_path: Any) -> None:
    """The check has to be invisible when the calculation worked, which is nearly always."""
    results = tmp_path / "results" / "Results"
    results.mkdir(parents=True)
    (results / "SumProfiles.HH1.Electricity.csv").write_text("x", encoding="utf-8")

    PylpgWorkspace.verify_results_were_produced(400, str(results))


@pytest.mark.base
def test_the_generator_lock_admits_one_process_at_a_time() -> None:
    """Concurrent installs are what write an executable another process is running.

    ``LPGExecutor.__init__`` checks whether the binaries are on disk and extracts them if not, and
    those two steps are not atomic with respect to each other. Several processes starting together
    in a fresh environment all see them missing and all extract into the same directory; the first
    to finish executes the file the others are still writing, and the kernel refuses that with
    ``ETXTBSY``. The lock is what makes check-and-install atomic, so this asserts the only property
    that matters: two holders are never inside it at once.
    """
    import multiprocessing  # pylint: disable=import-outside-toplevel
    import os  # pylint: disable=import-outside-toplevel
    import time  # pylint: disable=import-outside-toplevel

    def hold(events: Any) -> None:
        with PylpgWorkspace.exclusive_generator_access():
            events.append(("enter", os.getpid()))
            time.sleep(0.4)
            events.append(("leave", os.getpid()))

    with multiprocessing.Manager() as manager:
        events = manager.list()
        processes = [multiprocessing.Process(target=hold, args=(events,)) for _ in range(3)]
        for process in processes:
            process.start()
        for process in processes:
            process.join()
        recorded = list(events)

    assert len(recorded) == 6, f"every process must record an enter and a leave, got {recorded}"
    for first, second in zip(recorded, recorded[1:], strict=False):
        assert not (first[0] == "enter" and second[0] == "enter"), (
            f"two processes were inside the install lock at once: {recorded}"
        )


@pytest.mark.base
def test_a_partial_result_set_is_a_calculation_failure(tmp_path: Any) -> None:
    """Some of the outputs is not enough, and the first version of this check thought it was.

    A calculation can die partway and leave part of its work behind. The directory then exists and
    holds files, which satisfied the emptiness test, and the absence surfaced much later as
    ``FileNotFoundError`` on whichever file the reader opened first -- three layers from the cause
    and naming neither the calculation nor the generator. This is the case that got past it: eleven
    files present, one missing, reported as a missing CSV rather than as a dead calculation.
    """
    results = tmp_path / "results" / "Results"
    results.mkdir(parents=True)
    (results / "SumProfiles.HH1.Electricity.csv").write_text("x", encoding="utf-8")

    with pytest.raises(LocalLpgCalculationFailedError) as failure:
        PylpgWorkspace.verify_results_were_produced(
            500,
            str(results),
            required_files=["SumProfiles.HH1.Electricity.csv", "SumProfiles.HH1.Warm Water.csv"],
        )

    message = str(failure.value)
    assert "Warm Water" in message, "the message must name the file that is missing"
    assert "SumProfiles.HH1.Electricity.csv" not in message.rsplit("needs:", maxsplit=1)[-1], (
        "only the missing files belong in the list, not the ones that are there"
    )


@pytest.mark.base
def test_a_complete_result_set_passes(tmp_path: Any) -> None:
    """Every required file present is the ordinary case and must stay silent."""
    results = tmp_path / "results" / "Results"
    results.mkdir(parents=True)
    for name in ("a.csv", "b.csv"):
        (results / name).write_text("x", encoding="utf-8")

    PylpgWorkspace.verify_results_were_produced(600, str(results), required_files=["a.csv", "b.csv"])


@pytest.mark.base
def test_optional_files_are_not_required(tmp_path: Any) -> None:
    """Only the files the run declared indispensable are checked.

    The generator emits flexibility events and per-car series only for systems that have them, and
    the connector marks those OPTIONAL. Treating them as required would turn every household
    without a car into a failed calculation.
    """
    results = tmp_path / "results" / "Results"
    results.mkdir(parents=True)
    (results / "required.csv").write_text("x", encoding="utf-8")

    PylpgWorkspace.verify_results_were_produced(700, str(results), required_files=["required.csv"])


class ScriptedGenerator:
    """Replaces the executor and the result check with a scripted sequence of outcomes.

    Each entry of ``outcomes`` is what one attempt's check does: ``None`` for success, or the message of the
    ``LocalLpgCalculationFailedError`` to raise. The class counts binary runs, records requested pauses instead
    of sleeping, and records which folders were discarded instead of deleting them. Nothing touches the
    filesystem or the generator.
    """

    def __init__(self, outcomes: List[Optional[str]]) -> None:
        """Prepares the script.

        Args:
            outcomes: one entry per attempt, in order.
        """
        self.outcomes = list(outcomes)
        self.runs = 0
        self.sleeps: List[float] = []
        self.discarded: List[str] = []

    def run(self, executor: Any) -> GeneratorRun:
        """Count one run of the binary. The outcome is decided by :meth:`verify`, as in the real flow.

        Args:
            executor: ignored.

        Returns:
            GeneratorRun: a clean exit with no output, so only the scripted message can ask for a retry.
        """
        del executor
        self.runs += 1
        return GeneratorRun(return_code=0, output="")

    def verify(
        self, calculation_index: int, result_folder: str, required_files: Any = None, run: Any = None
    ) -> None:
        """Plays back the next scripted outcome.

        Args:
            calculation_index: ignored.
            result_folder: ignored.
            required_files: ignored.
            run: ignored.

        Raises:
            LocalLpgCalculationFailedError: when the next scripted outcome is a message.
        """
        del calculation_index, result_folder, required_files, run
        outcome = self.outcomes.pop(0)
        if outcome is not None:
            raise LocalLpgCalculationFailedError(outcome)

    def sleep(self, seconds: float) -> None:
        """Records a pause instead of taking it."""
        self.sleeps.append(seconds)

    def discard(self, path: str, ignore_errors: bool = False) -> None:
        """Records a results folder being discarded instead of deleting it."""
        del ignore_errors
        self.discarded.append(path)

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Points the workspace's binary run, check, pause and folder removal at this script.

        Args:
            monkeypatch: the test's monkeypatch.
        """
        monkeypatch.setattr(PylpgWorkspace, "run_generator", self.run)
        monkeypatch.setattr(PylpgWorkspace, "verify_results_were_produced", self.verify)
        monkeypatch.setattr("hisim.lpg.workspace.time.sleep", self.sleep)
        monkeypatch.setattr("hisim.lpg.workspace.shutil.rmtree", self.discard)


class LockedLog:
    """The generator log line that marks a locked database, spelled as the generator writes it.

    ``STACK_TRACE`` is what the binary printed to stderr on a CI runner when it died in its
    post-processing before it wrote its log: the error line and the .NET stack trace below it, longer
    than :attr:`PylpgWorkspace.OUTPUT_LINES_TO_QUOTE`, so that the error line is not in the quoted tail.
    """

    TEXT: ClassVar[str] = (
        "Unhandled exception. code = Busy (5), message = SQLiteException (0x87AF00AA): database is locked"
    )
    STACK_TRACE: ClassVar[str] = "\n".join(
        [TEXT]
        + [
            f"   at CalcPostProcessor.Postprocessor.RunPostProcessing() frame {frame}"
            for frame in range(PylpgWorkspace.OUTPUT_LINES_TO_QUOTE + 5)
        ]
    )


@pytest.mark.base
def test_a_calculation_that_died_on_a_locked_database_is_run_again_after_a_pause(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A locked-database failure followed by success: two runs, the results discarded in between, one 5 s pause.

    The delays are written as literals here and below, so that a change to the policy has to be made in the
    tests too.
    """
    script = ScriptedGenerator([LockedLog.TEXT, None])
    script.install(monkeypatch)

    PylpgWorkspace.execute_and_verify(script, 7, "/results", required_files=["a.json"])  # type: ignore[arg-type]

    assert script.runs == 2
    assert script.discarded == ["/results"]
    assert script.sleeps == [5.0]


@pytest.mark.base
def test_a_database_that_stays_locked_is_given_up_on_after_the_configured_retries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A database locked on every attempt: three runs, two pauses of 5 s and 15 s, then an error naming the count."""
    script = ScriptedGenerator([LockedLog.TEXT] * 3)
    script.install(monkeypatch)

    with pytest.raises(LocalLpgCalculationFailedError) as raised:
        PylpgWorkspace.execute_and_verify(script, 7, "/results", required_files=["a.json"])  # type: ignore[arg-type]

    assert script.runs == 3
    assert script.discarded == ["/results", "/results"]
    assert script.sleeps == [5.0, 15.0]
    assert "attempted 3 times" in str(raised.value)
    assert "database is locked" in str(raised.value), "the generator's own message must survive"


@pytest.mark.base
def test_any_other_failure_is_raised_at_once_without_a_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    """A failure that is not a locked database is raised after one run, with no pause."""
    script = ScriptedGenerator(["the results directory is missing 2 of the 9 files the run needs"])
    script.install(monkeypatch)

    with pytest.raises(LocalLpgCalculationFailedError, match="missing 2 of the 9"):
        PylpgWorkspace.execute_and_verify(script, 7, "/results", required_files=["a.json"])  # type: ignore[arg-type]

    assert script.runs == 1
    assert not script.sleeps
    assert not script.discarded


class GeneratorOnDisk:
    """Stands in for the binary only: it writes files where the real one would, and the real check reads them.

    The first run leaves one of the two required files, the way a run that died partway does, and reports a
    locked database in one of two places: by default in the generator's log, ending in the locked-database
    line; with ``dies_before_its_log`` in no log at all, only in the printed stack trace
    (:attr:`LockedLog.STACK_TRACE`), the way the binary failed on the CI runners. The second run writes both
    files. What the folder held when each run started is recorded, so a test can see whether the first
    attempt's leftovers were still there.
    """

    def __init__(
        self, calculation_directory: pathlib.Path, result_folder: pathlib.Path, dies_before_its_log: bool = False
    ) -> None:
        """Prepares the stand-in.

        Args:
            calculation_directory: where the generator writes its log.
            result_folder: where it writes its results.
            dies_before_its_log: whether the first run reports the locked database only in its output.
        """
        self.calculation_directory = calculation_directory
        self.result_folder = result_folder
        self.dies_before_its_log = dies_before_its_log
        self.runs = 0
        self.files_present_at_start: List[List[str]] = []

    def run(self, executor: Any) -> GeneratorRun:
        """Writes what the scripted run of the binary would have left behind.

        Args:
            executor: ignored.

        Returns:
            GeneratorRun: what the scripted run printed and its exit code.
        """
        del executor
        self.runs += 1
        self.files_present_at_start.append(
            sorted(path.name for path in self.result_folder.iterdir()) if self.result_folder.is_dir() else []
        )
        self.result_folder.mkdir(parents=True, exist_ok=True)
        (self.result_folder / "a.json").write_text("{}", encoding="utf-8")
        if self.runs == 1 and self.dies_before_its_log:
            return GeneratorRun(return_code=134, output=LockedLog.STACK_TRACE + "\n")
        if self.runs == 1:
            (self.calculation_directory / PylpgWorkspace.LOG_FILE_NAME).write_text(
                "Calculating...\n" + LockedLog.TEXT + "\n", encoding="utf-8"
            )
            return GeneratorRun(return_code=0, output="")
        (self.result_folder / "b.json").write_text("{}", encoding="utf-8")
        (self.calculation_directory / PylpgWorkspace.LOG_FILE_NAME).write_text("Finished.\n", encoding="utf-8")
        return GeneratorRun(return_code=0, output="Finished.\n")


@pytest.mark.base
def test_the_real_check_recognises_the_locked_database_in_the_log_and_the_retry_starts_clean(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The retry decision runs on the real result check, reading a real log, and the rerun finds no leftovers.

    Catches: the check no longer quoting the log tail into its message, which would turn every locked
    database into an immediate failure; and a retry that inherits the failed attempt's partial results.
    """
    calculation_directory = tmp_path / "C7"
    result_folder = calculation_directory / "results"
    calculation_directory.mkdir()
    generator = GeneratorOnDisk(calculation_directory, result_folder)
    monkeypatch.setattr(PylpgWorkspace, "run_generator", generator.run)
    monkeypatch.setattr("hisim.lpg.workspace.time.sleep", lambda seconds: None)

    PylpgWorkspace.execute_and_verify(
        generator, 7, str(result_folder), required_files=["a.json", "b.json"]  # type: ignore[arg-type]
    )

    assert generator.runs == 2
    assert generator.files_present_at_start == [[], []], "the second run must start without the first one's a.json"
    assert (result_folder / "b.json").is_file()


@pytest.mark.base
def test_a_locked_database_reported_only_in_the_binarys_output_is_retried(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run that died before writing its log, with the locked database only in its stack trace, is run again.

    This is the failure of the CI runners on 2026-10-16: the binary died in its post-processing, wrote no
    log, left part of the results and printed the locked-database error followed by a long stack trace. The
    error text then reaches neither the log tail nor the quoted output tail, so the retry has to look at
    everything the binary printed.
    """
    calculation_directory = tmp_path / "C7"
    result_folder = calculation_directory / "results"
    calculation_directory.mkdir()
    generator = GeneratorOnDisk(calculation_directory, result_folder, dies_before_its_log=True)
    monkeypatch.setattr(PylpgWorkspace, "run_generator", generator.run)
    monkeypatch.setattr("hisim.lpg.workspace.time.sleep", lambda seconds: None)

    PylpgWorkspace.execute_and_verify(
        generator, 7, str(result_folder), required_files=["a.json", "b.json"]  # type: ignore[arg-type]
    )

    assert generator.runs == 2
    assert generator.files_present_at_start == [[], []], "the second run must start without the first one's a.json"
    assert (result_folder / "b.json").is_file()


class ExecutorOfAScript:
    """Stands in for a pylpg executor whose binary is a small shell script, for :meth:`PylpgWorkspace.run_generator`.

    It exposes only the two members ``run_generator`` reads: ``lpg_simengine_filepath()`` and
    ``calculation_directory``.
    """

    def __init__(self, script: pathlib.Path, calculation_directory: pathlib.Path) -> None:
        """Prepares the stand-in.

        Args:
            script: the executable that plays the binary.
            calculation_directory: the directory the binary is to run in.
        """
        self.script = script
        self.calculation_directory = calculation_directory

    def lpg_simengine_filepath(self) -> str:
        """Returns the script's path, as the executor returns the binary's."""
        return str(self.script)


@pytest.mark.base
@pytest.mark.skipif(sys.platform.startswith("win"), reason="the stand-in binary is a POSIX shell script")
def test_running_the_binary_captures_both_streams_and_the_exit_code(tmp_path: pathlib.Path) -> None:
    """The real ``run_generator`` runs pylpg's command in the calculation directory and keeps what it printed.

    The script prints its arguments and working directory to stdout and an error to stderr and exits 3.
    Catches: stderr not captured (the trace of a binary that dies before its log would be lost again), a
    command or working directory that differ from pylpg's, and a non-zero exit raising instead of being
    reported.
    """
    calculation_directory = tmp_path / "C7"
    calculation_directory.mkdir()
    script = tmp_path / "SimEngine2"
    script.write_text(
        '#!/bin/sh\necho "arguments: $*"\necho "directory: $(pwd)"\necho "error: database is locked" >&2\nexit 3\n',
        encoding="utf-8",
    )
    script.chmod(0o755)

    run = PylpgWorkspace.run_generator(ExecutorOfAScript(script, calculation_directory))  # type: ignore[arg-type]

    assert run.return_code == 3
    assert "arguments: processhousejob -j calcspec.json" in run.output
    assert f"directory: {calculation_directory}" in run.output
    assert "error: database is locked" in run.output, "stderr must be captured with stdout"


@pytest.mark.base
def test_the_failure_quotes_the_exit_code_and_the_output_when_there_is_no_log(tmp_path: pathlib.Path) -> None:
    """A run that wrote no log is explained by its exit code and the end of its output, not called an early failure.

    Catches: the message claiming the binary "failed early" although it printed a stack trace, and the
    output tail or the exit code missing from the message.
    """
    results = tmp_path / "C7" / "results"
    results.mkdir(parents=True)
    run = GeneratorRun(return_code=134, output=LockedLog.STACK_TRACE + "\nthe last line printed\n")

    with pytest.raises(LocalLpgCalculationFailedError) as failure:
        PylpgWorkspace.verify_results_were_produced(7, str(results), required_files=["a.json"], run=run)

    message = str(failure.value)
    assert "exited with code 134" in message
    assert "the last line printed" in message
    assert "failed early" not in message
    assert "printed nothing" not in message


@pytest.mark.base
def test_a_run_that_left_neither_log_nor_output_says_so(tmp_path: pathlib.Path) -> None:
    """With no log and no output, the message says that nothing explains the failure, and gives the exit code."""
    results = tmp_path / "C7" / "results"

    with pytest.raises(LocalLpgCalculationFailedError) as failure:
        PylpgWorkspace.verify_results_were_produced(7, str(results), run=GeneratorRun(return_code=-9, output=""))

    message = str(failure.value)
    assert "exited with code -9" in message
    assert "printed nothing" in message


@pytest.mark.base
def test_two_borrows_held_at_the_same_time_get_different_base_indices() -> None:
    """Two borrows held at the same time never share an index.

    If they did, two HiSim processes would compute in the same ``pylpg/C<index>`` directory. Both
    borrows happen on this one thread; that a second *thread* borrowing sees the same distinctness
    is the standard library's ``queue.Queue`` guarantee, which a test here could not add to.
    """
    pool = LpgBaseIndexPool(slots=2)

    with pool.borrowed() as first, pool.borrowed() as second:
        assert first != second
        assert {first, second} == {1, 2}


@pytest.mark.base
def test_an_index_is_lent_again_once_its_slot_is_free() -> None:
    """A returned index can be borrowed again.

    A script runs more subprocesses than it has workers, so each index is used many times.
    """
    pool = LpgBaseIndexPool(slots=1)

    with pool.borrowed() as first:
        assert first == 1
    with pool.borrowed() as second:
        assert second == 1


@pytest.mark.base
def test_a_borrower_that_raises_still_returns_its_index() -> None:
    """An exception inside the ``with`` block does not lose the index.

    Otherwise every failed subprocess would shrink the pool, and after ``slots`` failures the script
    would block forever.
    """
    pool = LpgBaseIndexPool(slots=1)

    with pytest.raises(RuntimeError):
        with pool.borrowed():
            raise RuntimeError("the child failed")

    with pool.borrowed() as reused:
        assert reused == 1


@pytest.mark.base
def test_a_pool_with_no_slots_is_refused() -> None:
    """``slots=0`` is rejected at construction instead of blocking on the first borrow."""
    with pytest.raises(ValueError, match="at least one slot"):
        LpgBaseIndexPool(slots=0)


@pytest.mark.base
def test_the_child_environment_is_read_back_as_the_default_base_index(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The variable the pool writes is the one the child reads.

    Checked as a round trip through ``PylpgWorkspace.default_base_index`` rather than against the
    variable's literal name, so the two sides cannot drift apart unnoticed.
    """
    child = LpgBaseIndexPool.child_environment(7, {"UNRELATED": "kept"})

    assert child["UNRELATED"] == "kept"
    for name, value in child.items():
        monkeypatch.setenv(name, value)
    assert PylpgWorkspace.default_base_index() == 7


@pytest.mark.base
def test_the_child_environment_is_a_copy() -> None:
    """The environment passed in is not modified."""
    original = {"HOME": "/somewhere"}

    LpgBaseIndexPool.child_environment(3, original)

    assert original == {"HOME": "/somewhere"}


class _FakeDownload:
    """Stands in for ``LPGExecutor.retrieve_lpg_binaries``: records where it was asked to extract.

    It lays out what the real download extracts -- ``<path>/LPG_linux/SimEngine2`` beside a database --
    so the rest of the install runs against the real filesystem without reaching the network.
    """

    def __init__(self) -> None:
        self.paths: List[pathlib.Path] = []

    def __call__(self, path: Any) -> None:
        self.paths.append(pathlib.Path(path))
        folder = pathlib.Path(path) / PylpgWorkspace.binary_folder_name()
        folder.mkdir(parents=True)
        (folder / PylpgWorkspace.binary_path("/").name).write_bytes(b"#!/bin/sh\n")
        (folder / "profilegenerator.db3").write_bytes(b"db")


@pytest.fixture(autouse=True)
def fixture_no_preinstalled_binaries(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run every test as on a machine without preinstalled binaries, unless the test sets the variable itself.

    The CI test image sets ``HISIM_LPG_BINARY_ROOT``; without this, the tests of the install into the
    cache directory would find the image's installation instead and test nothing.
    """
    monkeypatch.delenv(PylpgWorkspace.PREINSTALLED_ROOT_ENVIRONMENT_VARIABLE, raising=False)


@pytest.fixture(name="fake_download")
def fixture_fake_download(monkeypatch: pytest.MonkeyPatch) -> _FakeDownload:
    """Replace the download with :class:`_FakeDownload`."""
    # The release is read from the real method's source, so it is learnt before the method is replaced.
    PylpgWorkspace.lpg_release()
    download = _FakeDownload()
    monkeypatch.setattr(lpg_execution.LPGExecutor, "retrieve_lpg_binaries", staticmethod(download))
    return download


@pytest.mark.base
def test_the_release_is_read_from_the_url_pylpg_downloads() -> None:
    """The directory is versioned by the release pylpg's download URL names, e.g. ``LPG11.0.0``."""
    release = PylpgWorkspace.lpg_release()
    assert re.fullmatch(r"LPG\d+(\.\d+)+", release), release
    source = inspect.getsource(lpg_execution.LPGExecutor.retrieve_lpg_binaries)
    assert f"/{release}_" in source


@pytest.mark.base
def test_the_test_image_preinstalls_the_release_pylpg_downloads() -> None:
    """Catches a pylpg upgrade that leaves ``Dockerfile.test`` on the old release.

    The image build refuses that too, but it runs only after the merge, and until it succeeds every job without a
    cached installation downloads the binaries.
    """
    dockerfile = (pathlib.Path(__file__).resolve().parents[2] / "Dockerfile.test").read_text(encoding="utf-8")
    assert re.findall(r"^ARG LPG_RELEASE=(\S+)$", dockerfile, flags=re.MULTILINE) == [PylpgWorkspace.lpg_release()]
    assert PylpgWorkspace.RELEASE_IN_DOWNLOAD_URL.pattern in dockerfile, "the image build reads the release with another pattern"


@pytest.mark.base
@pytest.mark.parametrize(
    ("file_name", "release"),
    [("LPG11.0.0_linux_simengine.zip", "LPG11.0.0"), ("LPG11.0.0_windows_simengine.zip", "LPG11.0.0"), ("LPG10.10.0_linux.zip", "LPG10.10.0")],
)
def test_the_release_pattern_reads_both_forms_of_the_file_name(file_name: str, release: str) -> None:
    """Catches a pattern that misses the second word pylpg 0.2.0 has in its download's name."""
    assert PylpgWorkspace.RELEASE_IN_DOWNLOAD_URL.findall(f"https://example.org/download/{file_name}") == [release]


@pytest.mark.base
def test_the_binaries_live_below_the_cache_directory_not_in_the_package(tmp_path: Any) -> None:
    """``binary_path`` is ``<cache>/pylpg/<release>/LPG_linux/SimEngine2``, nowhere near site-packages."""
    executable = PylpgWorkspace.binary_path(str(tmp_path))
    package_directory = pathlib.Path(lpg_execution.__file__).parent.absolute()
    assert executable.is_relative_to(tmp_path / "pylpg" / PylpgWorkspace.lpg_release())
    assert executable.parent.name in ("LPG_linux", "LPG_win")
    assert not executable.is_relative_to(package_directory)


@pytest.mark.base
def test_the_install_writes_only_below_the_cache_and_happens_once(
    tmp_path: Any, fake_download: _FakeDownload
) -> None:
    """The download extracts into a staging directory below the cache, which is renamed into place and gone."""
    cache = tmp_path / "cache"

    executable = PylpgWorkspace.install_binaries_if_missing(str(cache))
    again = PylpgWorkspace.install_binaries_if_missing(str(cache))

    assert executable == again == PylpgWorkspace.binary_path(str(cache))
    assert executable.is_file()
    assert len(fake_download.paths) == 1, "an installed executable must not be downloaded again"
    assert fake_download.paths[0].is_relative_to(cache / "pylpg")
    assert sorted(path.name for path in (cache / "pylpg").iterdir()) == [PylpgWorkspace.lpg_release()], (
        "the staging directory must be gone"
    )
    assert [path.name for path in tmp_path.iterdir()] == ["cache"]


@pytest.mark.base
def test_a_download_that_leaves_no_executable_installs_nothing(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """A broken download fails by name and leaves neither an installation nor a staging directory."""
    PylpgWorkspace.lpg_release()
    monkeypatch.setattr(lpg_execution.LPGExecutor, "retrieve_lpg_binaries", staticmethod(lambda path: None))
    with pytest.raises(RuntimeError, match="left no executable"):
        PylpgWorkspace.install_binaries_if_missing(str(tmp_path))
    assert not PylpgWorkspace.binary_path(str(tmp_path)).exists()
    assert not list((tmp_path / "pylpg").iterdir())


@pytest.mark.base
def test_installing_and_starting_under_the_write_guard_is_no_stray_write(
    tmp_path: Any, fake_download: _FakeDownload
) -> None:
    """A fresh environment installs the binaries during its first calculation; the guard must admit it.

    CI failed every local-LPG run on a fresh runner with ``StrayWriteError: os.mkdir of
    '.../site-packages/pylpg/LPG_linux'``, because the install went into the package. Below the
    calculation's cache directory, the install and the executor's copy of the toolchain are both
    allowed writes.
    """
    del fake_download
    cache = tmp_path / "cache"
    ResultPathProvider.reset_ambient()
    try:
        with CalculationScope.open(
            "lpg", run_directory=tmp_path / "run", cache_directories=[str(cache)], mode=GuardMode.ENFORCE
        ) as guard:
            PylpgWorkspace.install_binaries_if_missing(str(cache))
            index = PylpgWorkspace.calculation_index(424242, 0)
            PylpgWorkspace.claim(index, PylpgWorkspace.work_root(str(cache)))
            executor = PylpgWorkspace.start_executor(index, str(cache))
            PylpgWorkspace.release([index], PylpgWorkspace.work_root(str(cache)))
            assert not guard.stray_writes
    finally:
        ResultPathProvider.reset_ambient()
    assert pathlib.Path(executor.calculation_src_directory).is_relative_to(PylpgWorkspace.work_root(str(cache)))
    assert pathlib.Path(executor.working_directory).is_relative_to(cache)


def _attributes_the_constructor_sets(constructor: Any) -> set:
    """The ``self.<name>`` targets assigned anywhere in *constructor*, read from its source."""
    tree = ast.parse(inspect.cleandoc("\n" + inspect.getsource(constructor)))
    names = set()
    for node in ast.walk(tree):
        targets: List[ast.expr] = []
        if isinstance(node, ast.Assign):
            targets = list(node.targets)
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
            targets = [node.target]
        for target in targets:
            if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id == "self":
                names.add(target.attr)
    return names


@pytest.mark.base
def test_the_executor_carries_every_attribute_pylpgs_constructor_sets(
    tmp_path: Any, fake_download: _FakeDownload
) -> None:
    """``start_executor`` bypasses ``LPGExecutor.__init__``; a pylpg that adds constructor state must fail here.

    The constructor's assignments are read from pylpg's own source (nothing is constructed, installed
    or written into the package), so an upgrade whose ``__init__`` sets an attribute the hand-built
    executor lacks -- which a later method would then miss with an ``AttributeError`` mid-run -- is
    caught by name.
    """
    del fake_download
    cache = str(tmp_path / "cache")
    PylpgWorkspace.install_binaries_if_missing(cache)
    index = PylpgWorkspace.calculation_index(434343, 0)
    executor = PylpgWorkspace.start_executor(index, cache)
    expected = _attributes_the_constructor_sets(lpg_execution.LPGExecutor.__init__)
    assert expected, "pylpg's constructor sets no attribute at all: the source reader is broken"
    assert expected == set(vars(executor)), (
        f"LPGExecutor.__init__ sets {sorted(expected)}, the executor start_executor builds carries "
        f"{sorted(vars(executor))}; update PylpgWorkspace.start_executor"
    )


class _PreinstalledTree:
    """A fake preinstalled LoadProfileGenerator installation, the layout the test image has.

    ``<root>/<release>/LPG_linux/SimEngine2`` beside a database, as ``Dockerfile.test`` lays it out
    below ``/opt/hisim/pylpg``. :meth:`snapshot` lists every file with its content, so a test can
    show that nothing was written into the installation.
    """

    def __init__(self, root: pathlib.Path, release: str) -> None:
        """Lay out the installation of *release* below *root*.

        Args:
            root: what ``HISIM_LPG_BINARY_ROOT`` will name.
            release: the release directory to create, e.g. ``LPG11.0.0``.
        """
        self.root = root
        folder = root / release / PylpgWorkspace.binary_folder_name()
        folder.mkdir(parents=True)
        self.executable = folder / PylpgWorkspace.executable_name()
        self.executable.write_bytes(b"#!/bin/sh\n")
        self.executable.chmod(0o755)
        (folder / "profilegenerator.db3").write_bytes(b"db")

    def snapshot(self) -> List[Any]:
        """Every path below the root with its bytes (``None`` for a directory), sorted."""
        return sorted(
            (str(path), path.read_bytes() if path.is_file() else None) for path in self.root.rglob("*")
        )


def _no_download(path: Any) -> None:
    """Stands in for ``LPGExecutor.retrieve_lpg_binaries`` where nothing may be downloaded."""
    raise AssertionError(f"the LoadProfileGenerator binaries were downloaded into '{path}'")


@pytest.mark.base
def test_preinstalled_binaries_are_copied_from_and_nothing_is_downloaded(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With ``HISIM_LPG_BINARY_ROOT`` naming the release pylpg downloads, the calculation copies from there.

    The test image ships the binaries so that a job whose cache missed no longer downloads them from
    GitHub. The installation is read only: under the enforcing write guard, with
    only the cache directory admitted, the executor's copy is made and nothing in the installation
    changes. The download is replaced by a function that fails the test.
    """
    tree = _PreinstalledTree(tmp_path / "opt" / "pylpg", PylpgWorkspace.lpg_release())
    monkeypatch.setattr(lpg_execution.LPGExecutor, "retrieve_lpg_binaries", staticmethod(_no_download))
    monkeypatch.setenv(PylpgWorkspace.PREINSTALLED_ROOT_ENVIRONMENT_VARIABLE, str(tree.root))
    cache = tmp_path / "cache"
    before = tree.snapshot()
    ResultPathProvider.reset_ambient()
    try:
        with CalculationScope.open(
            "lpg", run_directory=tmp_path / "run", cache_directories=[str(cache)], mode=GuardMode.ENFORCE
        ) as guard:
            executable = PylpgWorkspace.install_binaries_if_missing(str(cache))
            index = PylpgWorkspace.calculation_index(454545, 0)
            PylpgWorkspace.claim(index, PylpgWorkspace.work_root(str(cache)))
            executor = PylpgWorkspace.start_executor(index, str(cache))
            copied = pathlib.Path(executor.lpg_simengine_filepath())
            copied_is_file = copied.is_file()
            PylpgWorkspace.release([index], PylpgWorkspace.work_root(str(cache)))
            assert not guard.stray_writes
    finally:
        ResultPathProvider.reset_ambient()
    assert executable == tree.executable
    assert copied_is_file and copied.is_relative_to(PylpgWorkspace.work_root(str(cache)))
    assert tree.snapshot() == before, "the preinstalled installation must only be read"
    assert not (cache / PylpgWorkspace.BINARY_DIRECTORY_NAME).exists(), "nothing may be installed into the cache"


@pytest.mark.base
def test_preinstalled_binaries_of_another_release_fall_back_to_the_cache(
    tmp_path: pathlib.Path, fake_download: _FakeDownload, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An image built for another pylpg is not used: the binaries are installed into the cache as without it.

    The release in the path is what keeps two releases apart, so an installation of ``LPG0.0.1`` must
    not be run for a pylpg that downloads another. The reason is logged once per calculation.
    """
    tree = _PreinstalledTree(tmp_path / "opt" / "pylpg", "LPG0.0.1")
    monkeypatch.setenv(PylpgWorkspace.PREINSTALLED_ROOT_ENVIRONMENT_VARIABLE, str(tree.root))
    warnings: List[str] = []
    monkeypatch.setattr("hisim.write_guard.log.warning", warnings.append)
    cache = tmp_path / "cache"
    directories = CalculationDirectories()
    directories.add_cache_directories([str(cache)])

    with WriteGuard.calculation("test-preinstalled-mismatch", directories):
        assert PylpgWorkspace.preinstalled_binary_root() is None
        executable = PylpgWorkspace.install_binaries_if_missing(str(cache))

    assert executable == cache / "pylpg" / PylpgWorkspace.lpg_release() / tree.executable.parent.name / (
        tree.executable.name
    )
    assert executable.is_file()
    assert len(fake_download.paths) == 1
    assert len(warnings) == 1
    assert "LPG0.0.1" in warnings[0] and PylpgWorkspace.lpg_release() in warnings[0]


@pytest.mark.base
@pytest.mark.parametrize("value", [None, "", "  "])
def test_without_the_variable_the_binaries_come_from_the_cache(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, value: Optional[str]
) -> None:
    """Unset or empty, ``HISIM_LPG_BINARY_ROOT`` changes nothing: the binaries are below the cache directory."""
    if value is not None:
        monkeypatch.setenv(PylpgWorkspace.PREINSTALLED_ROOT_ENVIRONMENT_VARIABLE, value)

    assert PylpgWorkspace.preinstalled_binary_root() is None
    assert PylpgWorkspace.binary_root(str(tmp_path)) == tmp_path / "pylpg" / PylpgWorkspace.lpg_release()


@pytest.mark.base
def test_the_test_image_installs_the_release_pylpg_downloads() -> None:
    """``Dockerfile.test`` pins the release this pylpg downloads, and names the variable HiSim reads.

    The image build checks the pin against the pylpg it installs and fails if they differ; this
    test fails the pull request that upgrades pylpg already, before the image is rebuilt on main.
    Without it, CI would quietly fall back to downloading the binaries on every cache miss.
    """
    dockerfile = (pathlib.Path(__file__).resolve().parents[2] / "Dockerfile.test").read_text(encoding="utf-8")

    pins = re.findall(r"^ARG LPG_RELEASE=(\S+)$", dockerfile, flags=re.MULTILINE)
    variable = PylpgWorkspace.PREINSTALLED_ROOT_ENVIRONMENT_VARIABLE
    roots = re.findall(rf"^ENV {variable}=(\S+)$", dockerfile, flags=re.MULTILINE)

    assert pins == [PylpgWorkspace.lpg_release()]
    assert len(roots) == 1
