"""Tests for the store of LoadProfileGenerator household results (hisim/lpg/store.py).

The source is replaced by :class:`RecordingSource`, which serves a constant profile per seed and records every batch
it is asked for, so the tests see what the store computes, what it reads from the cache and what it counts. The tests of
two callers that miss one household run each caller in a daemon thread (:class:`StoreCall`): its lock files are opened
anew, so the threads exclude each other as two processes do, and a caller that waits for ever fails its test after
:attr:`StoreCall.TIME_LIMIT_IN_SECONDS` instead of hanging it.
"""

import contextlib
import json
import math
import multiprocessing
import os
import pathlib
import signal
import sys
import tempfile
import threading
import time
from multiprocessing.synchronize import Event as ProcessEvent
from typing import Any, Callable, ClassVar, Iterator, List, Optional, Sequence, Union

import pytest

from hisim.caching import CacheEntryMetadata, CacheLocations, ImportClosure
from hisim.caching.client import CacheEntry
from hisim.loadtypes import LpgSourceKind
from hisim.lpg import result_files
from hisim.lpg.calcspec import LpgCalcSpec
from hisim.lpg.household_result import LpgCarRecord, LpgFlexibilityEvent, LpgHouseholdResult
from hisim.lpg.result_files import LpgResultFiles, LpgResultReader
from hisim.lpg.sources import LocalPylpgSource, ShippedProfileRequest
from hisim.lpg.store import LpgProfileStore
from hisim.preparation.step import FailedRequest
from hisim.simulationparameters import SimulationParameters
from tests.lpg.test_calcspec import chr01_calcspec

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"


def profile_of_seed(random_seed: int) -> LpgHouseholdResult:
    """Return a two-minute profile whose electricity is the seed, so profiles of different seeds differ.

    Args:
        random_seed: the calcspec's seed.

    Returns:
        LpgHouseholdResult: the profile.
    """
    return LpgHouseholdResult(
        start_time="2021-01-01T00:00:00",
        persons_at_high_activity=[1.0, 1.0],
        persons_at_low_activity=[0.0, 0.0],
        electricity_per_minute_in_kwh=[float(random_seed)] * 2,
        electricity_without_flexible_appliances_per_minute_in_kwh=[random_seed / 2] * 2,
        warm_water_per_minute_in_liter=[0.5, 0.5],
        inner_device_heat_gains_per_minute_in_kwh=[0.0, 0.0],
        cars=[],
        flexibility_events=[],
    )


class RecordingSource(LocalPylpgSource):
    """Stands in for the local LoadProfileGenerator: records every batch and hands over no files at all.

    The store reads the files it hands over with :meth:`LpgResultReader.household_result`, which the tests replace by
    :func:`profile_of_seed` through :meth:`install`.
    """

    def __init__(self) -> None:
        """Start with no batch asked for."""
        super().__init__(base_calculation_index=1)
        self.batches: List[List[int]] = []
        self.cache_directories: List[str] = []

    @contextlib.contextmanager
    def result_files_of(
        self, calcspecs: Sequence[LpgCalcSpec], cache_directory: str
    ) -> Iterator[Iterator[Union[LpgResultFiles, FailedRequest]]]:
        """Record the batch's seeds and yield one set of files per calcspec, each naming its seed."""
        self.batches.append([calcspec.random_seed for calcspec in calcspecs])
        self.cache_directories.append(cache_directory)
        yield (LpgResultFiles(str(calcspec.random_seed), "", "", "", "", "") for calcspec in calcspecs)

    @staticmethod
    def install(monkeypatch: pytest.MonkeyPatch) -> None:
        """Make the reader return :func:`profile_of_seed` of the seed the files name.

        Args:
            monkeypatch: pytest's monkeypatch fixture.
        """
        monkeypatch.setattr(LpgResultReader, "household_result", classmethod(lambda cls, files: profile_of_seed(int(files.electricity))))


class HeldSource(RecordingSource):
    """A source whose computation lasts until the test ends it, with a profile or with a failure.

    ``is_computing`` is set when the store asks the source; the source answers once ``may_finish`` is set.
    """

    def __init__(self, is_computing: Union[threading.Event, ProcessEvent], failure: Optional[Exception] = None) -> None:
        """Start idle.

        Args:
            is_computing: set when the store asks the source; an event of ``multiprocessing`` reaches another process.
            failure: what the computation raises when it ends; ``None`` to answer the batch.
        """
        super().__init__()
        self.is_computing = is_computing
        self.may_finish = threading.Event()
        self.failure = failure

    @contextlib.contextmanager
    def result_files_of(
        self, calcspecs: Sequence[LpgCalcSpec], cache_directory: str
    ) -> Iterator[Iterator[Union[LpgResultFiles, FailedRequest]]]:
        """Report the computation, wait for its end and answer as :class:`RecordingSource`, or raise the failure."""
        self.is_computing.set()
        assert self.may_finish.wait(StoreCall.TIME_LIMIT_IN_SECONDS), "the test never ended the computation"
        if self.failure is not None:
            raise self.failure
        with super().result_files_of(calcspecs, cache_directory) as files:
            yield files


class StoreCall(threading.Thread):
    """One caller of the store: asks it for a batch in a thread of its own and keeps the profiles or the failure.

    Example::

        call = StoreCall(tmp_path, RecordingSource(), [5, 3])
        assert call.has_missed.wait(StoreCall.TIME_LIMIT_IN_SECONDS)  # the cache held neither of them
        call.profiles()
    """

    #: How long a test waits for a caller before it fails, in seconds; every call ends within a fraction of one.
    TIME_LIMIT_IN_SECONDS: ClassVar[float] = 20.0

    #: How long a test watches a caller that has to wait, in seconds; a store without locks computes well within it.
    WATCHED_IN_SECONDS: ClassVar[float] = 0.3

    def __init__(self, cache_directory: pathlib.Path, source: RecordingSource, random_seeds: Sequence[int], after_the_misses: Callable[[], Any] = lambda: None) -> None:
        """Start the call.

        Args:
            cache_directory: the cache directory the callers share.
            source: the caller's own source.
            random_seeds: the seeds of the batch's households.
            after_the_misses: called once the caller has looked every household up and before it does anything else.
        """
        super().__init__(daemon=True)
        self.store = LpgProfileStore(str(cache_directory), source)
        self.calcspecs = [chr01_calcspec(random_seed) for random_seed in random_seeds]
        self.after_the_misses = after_the_misses
        self.has_missed = threading.Event()
        self.answer: Optional[List[Union[LpgHouseholdResult, FailedRequest]]] = None
        self.failure: Optional[Exception] = None
        self.start()

    def run(self) -> None:
        """Ask the store for the batch, reporting when the caller has looked every household up."""
        entry_of = self.store.entry_of
        looked_up: List[LpgCalcSpec] = []

        def reporting_entry_of(calcspec: LpgCalcSpec) -> CacheEntry:
            entry = entry_of(calcspec)
            looked_up.append(calcspec)
            if len(looked_up) == len(self.calcspecs):
                self.has_missed.set()
                self.after_the_misses()
            return entry

        self.store.entry_of = reporting_entry_of  # type: ignore[method-assign]  # one store, wrapped for the test
        try:
            self.answer = self.store.results_of(self.calcspecs)
        except RuntimeError as failure:
            self.failure = failure

    def profiles(self) -> Optional[List[Union[LpgHouseholdResult, FailedRequest]]]:
        """Return the call's profiles once it has ended, ``None`` if it failed; a call that does not end fails the test."""
        self.join(self.TIME_LIMIT_IN_SECONDS)
        assert not self.is_alive(), "the store did not answer: a caller waits for a lock nobody releases"
        return self.answer


def newly_computed_seeds(cache_directory: pathlib.Path) -> List[int]:
    """Return the seed of every household counted as newly computed below a cache directory, sorted, by every process."""
    counts = (cache_directory / "lpg" / "newly_computed").glob("*.jsonl")
    return sorted(json.loads(line)["calcspec"]["random_seed"] for count in counts for line in count.read_text(encoding="utf-8").splitlines())


def compute_until_killed(cache_directory: pathlib.Path, is_computing: ProcessEvent) -> None:
    """Miss household 5 in a process of its own and compute it until the test kills the process."""
    LpgProfileStore(str(cache_directory), HeldSource(is_computing)).results_of([chr01_calcspec(5)])


@pytest.mark.base
def test_the_key_is_the_calcspec_plus_the_fingerprint_of_the_reader_and_nothing_else() -> None:
    """Catches a key that fingerprints the sources or the workspace, so an edit there would recompute every profile.

    The closure is the reader's two modules and the packages above them; ``hisim/lpg/__init__.py`` holds no
    import, or every module of the package would join it.
    """
    closure = ImportClosure.of(result_files)
    key = LpgProfileStore.key_of(chr01_calcspec())

    assert set(closure.package_modules) == {"hisim", "hisim.lpg", "hisim.lpg.result_files", "hisim.lpg.household_result"}
    assert key.artifact_kind == "lpg_household_result"
    assert key.dto_json == chr01_calcspec().canonical_json()
    assert LpgProfileStore.key_of(chr01_calcspec()) == key
    assert LpgProfileStore.key_of(chr01_calcspec(random_seed=1)).digest != key.digest


@pytest.mark.base
def test_misses_are_computed_in_one_batch_and_hits_are_read_without_the_source(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a store that asks the source once per calcspec, computes a duplicate twice, or recomputes a hit."""
    RecordingSource.install(monkeypatch)
    source = RecordingSource()
    store = LpgProfileStore(str(tmp_path), source)
    calcspecs = [chr01_calcspec(5), chr01_calcspec(3), chr01_calcspec(5)]

    cold = store.results_of(calcspecs)
    assert source.batches == [[5, 3]]
    assert source.cache_directories == [str(tmp_path)]
    assert cold == [profile_of_seed(5), profile_of_seed(3), profile_of_seed(5)]
    assert cold[0] is cold[2]

    warm = store.results_of([chr01_calcspec(3), chr01_calcspec(7), chr01_calcspec(5)])
    assert source.batches == [[5, 3], [7]]
    assert warm == [profile_of_seed(3), profile_of_seed(7), profile_of_seed(5)]
    assert store.results_of([chr01_calcspec(7)]) == [profile_of_seed(7)]
    assert source.batches == [[5, 3], [7]]


@pytest.mark.base
def test_each_newly_computed_calcspec_is_counted_once_with_its_source_and_test(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a hit counted as computed, a duplicate counted twice, or a line without the source or the test's id."""
    RecordingSource.install(monkeypatch)
    store = LpgProfileStore(str(tmp_path), RecordingSource())

    store.results_of([chr01_calcspec(5), chr01_calcspec(5)])
    store.results_of([chr01_calcspec(5), chr01_calcspec(6)])

    count = tmp_path / "lpg" / "newly_computed" / f"{os.getpid()}.jsonl"
    lines = [json.loads(line) for line in count.read_text(encoding="utf-8").splitlines()]
    assert [line["calcspec"]["random_seed"] for line in lines] == [5, 6]
    assert lines[0]["calcspec"] == json.loads(chr01_calcspec(5).canonical_json())
    assert {(line["source"], line["newly_computed"]) for line in lines} == {("LOCAL_PYLPG", True)}
    assert all("test_each_newly_computed_calcspec_is_counted_once" in line["test"] for line in lines)


@pytest.mark.base
def test_nothing_is_counted_or_written_when_every_calcspec_is_a_hit(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a count written for a batch the cache answered whole."""
    RecordingSource.install(monkeypatch)
    LpgProfileStore(str(tmp_path / "seed"), RecordingSource()).results_of([chr01_calcspec(5)])
    source = RecordingSource()

    LpgProfileStore([str(tmp_path / "empty"), str(tmp_path / "seed")], source).results_of([chr01_calcspec(5)])

    assert not source.batches
    assert not (tmp_path / "empty" / "lpg").exists()


@pytest.mark.base
def test_an_entry_records_its_key_and_an_entry_that_disagrees_with_it_is_computed_again(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches an entry whose metadata does not name the calcspec it holds, or a tampered entry read as a hit."""
    RecordingSource.install(monkeypatch)
    source = RecordingSource()
    store = LpgProfileStore(str(tmp_path), source)
    store.results_of([chr01_calcspec(5)])
    entry = store.entry_of(chr01_calcspec(5))

    assert entry.exists
    assert os.path.basename(entry.path).startswith("lpg_household_result_")
    metadata = pathlib.Path(CacheEntryMetadata.metadata_filepath(entry.path))
    assert metadata.read_text(encoding="utf-8") == LpgProfileStore.key_of(chr01_calcspec(5)).material

    metadata.write_text("another key", encoding="utf-8")
    store.results_of([chr01_calcspec(5)])
    assert source.batches == [[5], [5]]


@pytest.mark.base
def test_a_profile_written_to_an_entry_reads_back_bit_for_bit(tmp_path: pathlib.Path) -> None:
    """Catches an entry format that changes a value it stores: a last bit, a sign of zero, an int, a car or an event."""
    profile = LpgHouseholdResult(
        start_time="2021-01-01T00:00:00",
        persons_at_high_activity=[2.0, 1.0, 0.0],
        persons_at_low_activity=[0.0, 1.0, 2.0],
        electricity_per_minute_in_kwh=[0.1 + 0.2, 1e-17, 0.0014992736178730055],
        electricity_without_flexible_appliances_per_minute_in_kwh=[0.1, -0.0, 7e-300],
        warm_water_per_minute_in_liter=[0, 3, -0.0],
        inner_device_heat_gains_per_minute_in_kwh=[1 / 3, 2 / 3, 5e-324],
        cars=[
            LpgCarRecord("Car 1", "CHR01", location_code_per_minute=[1, 0, 2], driven_distance_per_minute_in_meter=[0.0, 498.00000000000006, -0.0]),
            LpgCarRecord("Car 2", "CHR01", location_code_per_minute=[1, 1, 1], driven_distance_per_minute_in_meter=[0, 0.0, 0.0]),
        ],
        flexibility_events=[
            LpgFlexibilityEvent(
                device_name="Dryer",
                device_category_name="Dryers",
                earliest_start_in_minutes_after_profile_start=-906,
                latest_start_in_minutes_after_profile_start=534,
                duration_in_minutes=2,
                electricity_per_minute_in_watt=[0.0, 20.8519255737705],
                inner_device_heat_gains_per_minute_in_watt=[0.0, 2.7566245608524604],
                warm_water_per_minute_in_liter=[0.0, 0.0],
            )
        ],
    )
    entry = LpgProfileStore(str(tmp_path), RecordingSource()).entry_of(chr01_calcspec())

    LpgProfileStore.write_entry(entry, profile)
    read_back = LpgProfileStore.read_entry(entry.path)

    assert read_back == profile
    assert isinstance(read_back.cars[1], LpgCarRecord) and isinstance(read_back.flexibility_events[0], LpgFlexibilityEvent)
    assert [type(value) for value in read_back.cars[1].driven_distance_per_minute_in_meter] == [int, float, float]
    assert [type(value) for value in read_back.warm_water_per_minute_in_liter] == [int, int, float]
    assert math.copysign(1.0, read_back.warm_water_per_minute_in_liter[2]) == -1.0
    assert math.copysign(1.0, read_back.electricity_without_flexible_appliances_per_minute_in_kwh[1]) == -1.0
    assert CacheEntryMetadata.describes(entry.path)


@pytest.mark.base
def test_an_entry_of_another_layout_is_refused(tmp_path: pathlib.Path) -> None:
    """Catches an entry of the old layout (a list of profiles) or with other fields read as a profile with series missing."""
    old_layout = tmp_path / "list.cache"
    old_layout.write_text(json.dumps([vars(profile_of_seed(1))]), encoding="utf-8")
    other_fields = tmp_path / "fields.cache"
    other_fields.write_text(json.dumps({"start_time": "2021-01-01T00:00:00", "data": "a,b"}), encoding="utf-8")

    with pytest.raises(TypeError, match="not the fields of one household result"):
        LpgProfileStore.read_entry(str(old_layout))
    with pytest.raises(TypeError):
        LpgProfileStore.read_entry(str(other_fields))


@pytest.mark.base
def test_a_household_two_callers_miss_is_computed_once_and_another_household_does_not_wait(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a caller that computes a household again after waiting for it, or one that waits for a household it does not need."""
    RecordingSource.install(monkeypatch)
    first_source, second_source = HeldSource(threading.Event()), RecordingSource()
    first = StoreCall(tmp_path, first_source, [5])
    assert first_source.is_computing.wait(StoreCall.TIME_LIMIT_IN_SECONDS)

    second = StoreCall(tmp_path, second_source, [5, 3])
    assert second.has_missed.wait(StoreCall.TIME_LIMIT_IN_SECONDS)
    assert StoreCall(tmp_path, RecordingSource(), [7]).profiles() == [profile_of_seed(7)]
    first_source.may_finish.set()

    assert first.profiles() == [profile_of_seed(5)]
    assert second.profiles() == [profile_of_seed(5), profile_of_seed(3)]
    assert second_source.batches == [[3]]
    assert newly_computed_seeds(tmp_path) == [3, 5, 7]


@pytest.mark.base
def test_overlapping_batches_in_opposite_order_both_finish(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches locks taken in the order of the batch: each caller would hold one household and wait for the other's.

    Both callers miss everything before either goes on, and every lock is followed by a pause, so both take their
    first lock before either takes its second.
    """
    import fcntl  # pylint: disable=import-outside-toplevel  # does not exist on Windows

    def lock_and_pause(lock_file: Any, operation: int) -> None:
        flock(lock_file, operation)
        time.sleep(0.05)

    flock = fcntl.flock
    monkeypatch.setattr(fcntl, "flock", lock_and_pause)
    RecordingSource.install(monkeypatch)
    both_missed = threading.Barrier(2, timeout=StoreCall.TIME_LIMIT_IN_SECONDS)

    first = StoreCall(tmp_path, RecordingSource(), [5, 7], both_missed.wait)
    second = StoreCall(tmp_path, RecordingSource(), [7, 5, 9], both_missed.wait)

    assert first.profiles() == [profile_of_seed(5), profile_of_seed(7)]
    assert second.profiles() == [profile_of_seed(7), profile_of_seed(5), profile_of_seed(9)]
    assert newly_computed_seeds(tmp_path) == [5, 7, 9]


@pytest.mark.base
def test_a_caller_waits_for_a_computation_that_fails_and_then_computes_itself(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a failure that keeps the household locked, is swallowed, or is passed on to the caller waiting for it."""
    RecordingSource.install(monkeypatch)
    failure = RuntimeError("the generator died")
    first_source, second_source = HeldSource(threading.Event(), failure), RecordingSource()
    first = StoreCall(tmp_path, first_source, [5])
    assert first_source.is_computing.wait(StoreCall.TIME_LIMIT_IN_SECONDS)

    second = StoreCall(tmp_path, second_source, [5])
    second.join(StoreCall.WATCHED_IN_SECONDS)
    assert not second_source.batches, "the second caller computed the household beside the first"
    first_source.may_finish.set()

    assert first.profiles() is None and first.failure is failure
    assert second.profiles() == [profile_of_seed(5)]
    assert newly_computed_seeds(tmp_path) == [5]


@pytest.mark.base
def test_a_process_killed_while_computing_leaves_its_household_free(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a lock that another process does not see, or one that outlives the process holding it (a marker file)."""
    RecordingSource.install(monkeypatch)
    is_computing = multiprocessing.Event()
    process = multiprocessing.Process(target=compute_until_killed, args=(tmp_path, is_computing), daemon=True)
    process.start()
    assert is_computing.wait(StoreCall.TIME_LIMIT_IN_SECONDS)

    source = RecordingSource()
    call = StoreCall(tmp_path, source, [5])
    call.join(StoreCall.WATCHED_IN_SECONDS)
    assert not source.batches, "the household was computed beside the other process"
    process.kill()
    process.join(StoreCall.TIME_LIMIT_IN_SECONDS)

    assert call.profiles() == [profile_of_seed(5)]
    assert newly_computed_seeds(tmp_path) == [5]


class SourceWithAWorkingDirectory(RecordingSource):
    """A source that computes for ever in a directory of its own, which it deletes at the end."""

    @contextlib.contextmanager
    def result_files_of(
        self, calcspecs: Sequence[LpgCalcSpec], cache_directory: str
    ) -> Iterator[Iterator[Union[LpgResultFiles, FailedRequest]]]:
        """Create the directory, show with a file that the block has begun, and wait in it until the process is ended."""
        with tempfile.TemporaryDirectory(prefix="service_", dir=cache_directory) as folder:
            pathlib.Path(folder, "begun").touch()
            time.sleep(StoreCall.TIME_LIMIT_IN_SECONDS)
            yield iter(())


def compute_in_a_directory(cache_directory: pathlib.Path) -> None:
    """Miss household 5 and compute it until the test ends the process."""
    LpgProfileStore(str(cache_directory), SourceWithAWorkingDirectory()).results_of([chr01_calcspec(5)])


@pytest.mark.base
def test_a_terminated_process_leaves_no_working_directory(tmp_path: pathlib.Path) -> None:
    """Catches the directory of a run a batch system stops left in the cache, where nobody deletes it.

    The signal waits for the file in the directory: Python creates the directory a moment before it remembers to delete it.
    """
    process = multiprocessing.get_context("spawn").Process(target=compute_in_a_directory, args=(tmp_path,))
    process.start()
    give_up = time.monotonic() + StoreCall.TIME_LIMIT_IN_SECONDS
    while not list(tmp_path.glob("service_*/begun")) and time.monotonic() < give_up:
        time.sleep(0.01)
    assert list(tmp_path.glob("service_*/begun")), "the computation never began"
    process.terminate()
    process.join(StoreCall.TIME_LIMIT_IN_SECONDS)

    assert process.exitcode == 143
    assert not list(tmp_path.glob("service_*"))


@pytest.mark.base
def test_the_termination_signal_is_the_callers_again_after_the_block() -> None:
    """Catches the handler left behind for the whole run, or another program's handler replaced."""
    before = signal.getsignal(signal.SIGTERM)
    try:
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        with LpgProfileStore.leaving_on_termination():
            assert signal.getsignal(signal.SIGTERM) is not signal.SIG_DFL
        assert signal.getsignal(signal.SIGTERM) is signal.SIG_DFL

        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        with LpgProfileStore.leaving_on_termination():
            assert signal.getsignal(signal.SIGTERM) is signal.SIG_IGN
    finally:
        signal.signal(signal.SIGTERM, before)


@pytest.mark.base
def test_only_a_batch_with_a_miss_takes_locks_one_per_missing_household(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a lock taken for a cached household, which would make every warm run wait for the cold ones."""
    import fcntl  # pylint: disable=import-outside-toplevel  # does not exist on Windows

    RecordingSource.install(monkeypatch)
    locked: List[str] = []
    monkeypatch.setattr(fcntl, "flock", lambda lock_file, operation: locked.append(os.path.relpath(lock_file.name, tmp_path)))
    store = LpgProfileStore(str(tmp_path), RecordingSource())

    store.results_of([chr01_calcspec(5), chr01_calcspec(5)])
    store.results_of([chr01_calcspec(5)])
    assert locked == [os.path.join("lpg", "locks", f"{LpgProfileStore.key_of(chr01_calcspec(5)).digest}.lock")]
    store.results_of([chr01_calcspec(5), chr01_calcspec(3)])
    assert len(locked) == 2


@pytest.mark.base
def test_the_locks_are_empty_files_beside_no_entry_and_a_platform_without_fcntl_has_none(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches lock files that hold data or lie among the entries, and a store that fails on Windows."""
    calcspecs = [chr01_calcspec(5), chr01_calcspec(3)]
    with LpgProfileStore.exclusive_access_to(calcspecs, str(tmp_path / "linux")):
        lock_files = [path for path in (tmp_path / "linux").rglob("*") if path.is_file()]
    assert {path.name for path in lock_files} == {f"{LpgProfileStore.key_of(calcspec).digest}.lock" for calcspec in calcspecs}
    assert all(path.parent == tmp_path / "linux" / "lpg" / "locks" and path.stat().st_size == 0 for path in lock_files)

    monkeypatch.setitem(sys.modules, "fcntl", None)
    with LpgProfileStore.exclusive_access_to(calcspecs, str(tmp_path / "windows")):
        assert not (tmp_path / "windows").exists()


@pytest.mark.base
def test_the_producer_answers_calcspecs_in_one_batch_and_shipped_profiles_from_their_files_in_request_order(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches the phase's producer asking the store once per household, reading a shipped profile through the store, or reordering.

    The calcspecs of seeds 5 and 9 go to the store on the run's cache directories in one batch; the shipped profile
    between them is read from its files (here naming seed 7), and the answers keep the order of the requests.
    """
    RecordingSource.install(monkeypatch)
    batches: List[List[int]] = []
    cache_directories: List[Sequence[str]] = []

    def results_of(store: LpgProfileStore, calcspecs: Sequence[LpgCalcSpec]) -> List[LpgHouseholdResult]:
        batches.append([calcspec.random_seed for calcspec in calcspecs])
        assert isinstance(store.cache_locations, CacheLocations)
        cache_directories.append(store.cache_locations.directories)
        return [profile_of_seed(calcspec.random_seed) for calcspec in calcspecs]

    monkeypatch.setattr(LpgProfileStore, "results_of", results_of)
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60)
    parameters.cache_directories = [str(tmp_path)]
    shipped = ShippedProfileRequest(profile_name="shipped", result_files=LpgResultFiles("7", "", "", "", "", ""))

    profiles = LpgProfileStore.produce_household_results([chr01_calcspec(5), shipped, chr01_calcspec(9)], parameters)

    assert profiles == [profile_of_seed(5), profile_of_seed(7), profile_of_seed(9)]
    assert batches == [[5, 9]]
    assert cache_directories == [(str(tmp_path),)]
    assert LpgProfileStore.produce_household_results([shipped], parameters) == [profile_of_seed(7)]
    assert batches == [[5, 9]], "no calcspec, no store"


@pytest.mark.base
def test_a_household_that_fails_is_answered_and_the_others_are_computed_and_kept(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches one failed household losing the others of its batch, or its failure swallowed, re-wrapped or cached.

    The generator dies at seed 7 of 5, 7 and 9: 5 and 9 are answered, cached and counted, and only 7 is computed again.
    """
    RecordingSource.install(monkeypatch)
    failure = RuntimeError("the generator died")
    computed: List[int] = []

    def answer_of(source: LocalPylpgSource, calculation_index: int, calcspec: LpgCalcSpec, cache_directory: str) -> Union[LpgResultFiles, FailedRequest]:
        del source, calculation_index
        saved = newly_computed_seeds(pathlib.Path(cache_directory))
        assert saved == sorted({seed for seed in computed if seed != 7}), "a household is saved before the next is computed"
        computed.append(calcspec.random_seed)
        return FailedRequest("CHR01: died", failure) if calcspec.random_seed == 7 else LpgResultFiles(str(calcspec.random_seed), "", "", "", "", "")

    monkeypatch.setattr(LocalPylpgSource, "answer_of", answer_of)
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60)
    parameters.lpg_source = LpgSourceKind.LOCAL_PYLPG
    parameters.cache_directories = [str(tmp_path)]
    batch = [chr01_calcspec(5), chr01_calcspec(7), chr01_calcspec(9)]

    first = LpgProfileStore.produce_household_results(batch, parameters)
    assert first == [profile_of_seed(5), FailedRequest("CHR01: died", failure), profile_of_seed(9)]
    assert newly_computed_seeds(tmp_path) == [5, 9]
    assert LpgProfileStore.produce_household_results(batch, parameters) == first
    assert computed == [5, 7, 9, 7]
