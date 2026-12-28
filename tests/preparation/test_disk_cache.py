"""Tests for the disk cache of the prepared series (hisim/preparation/disk_cache.py).

One small step stands for every kind, because all of them go through the same class: its requests are numbers and its
results ten times the number. The tests that need a second process start one; none waits for a fixed time.
"""

import dataclasses
import multiprocessing
import os
import pathlib
import signal
import stat
import sys
import tempfile
import threading
from multiprocessing.synchronize import Event as ProcessEvent
from typing import Any, Callable, ClassVar, Iterator, List, Sequence, Union

import pytest

from hisim import log
from hisim.caching import CacheEntryMetadata
from hisim.caching.client import CacheEntry
from hisim.lpg import household_result
from hisim.preparation.disk_cache import PreparedDiskCache
from hisim.preparation.file_locks import FileLocks
from hisim.preparation.step import FailedRequest, PreparationStep, PreparedKind
from tests.preparation.doubles import NumberRequest, Producer, Steps, TimeLimit, numbers_of, parameters_with_cache
from tests.preparation.test_file_locks import is_locked

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"

pytestmark = pytest.mark.base


@pytest.fixture(name="time_limit", autouse=True)
def fixture_time_limit() -> Iterator[None]:
    """End a test that waits for a lock for ever."""
    with TimeLimit.on_the_block():
        yield


class Numbers:
    """Asks the cache in a directory for numbers, and finds their entries and lock files."""

    #: How long a test waits for another process or thread before it fails, in s. A passing test never waits that long.
    TIME_LIMIT_IN_SECONDS: ClassVar[float] = 30.0

    @staticmethod
    def resolve(cache_directory: pathlib.Path, produce_missing: Any, *numbers: int) -> List[Any]:
        """Return the answers to the numbers, from the cache or from the producer."""
        return PreparedDiskCache.resolve(
            Steps.numbers_on_disk(produce_missing), [NumberRequest(number) for number in numbers], parameters_with_cache(cache_directory)
        )

    @staticmethod
    def entry(cache_directory: pathlib.Path, number: int) -> CacheEntry:
        """Look a number's entry up."""
        return PreparedDiskCache.lookup(Steps.numbers_on_disk(Producer()).cache_key_of(NumberRequest(number)), str(cache_directory))

    @classmethod
    def lock_file(cls, cache_directory: pathlib.Path, number: int) -> pathlib.Path:
        """Return where a number's lock file lies."""
        return cache_directory / "locks" / f"{pathlib.Path(cls.entry(cache_directory, number).path).stem}.lock"

    @staticmethod
    def refuse(requests: Sequence[NumberRequest], _parameters: Any) -> List[int]:
        """A producer that must not be asked."""
        raise AssertionError(f"the producer was asked for {requests}")


def _compute_five_in_a_process(cache_directory: pathlib.Path, is_computing: ProcessEvent, may_finish: ProcessEvent, fails: bool) -> None:
    """Miss the number 5, tell that it is being computed in a working directory, and finish or fail when allowed to."""

    def produce(requests: Sequence[NumberRequest], _parameters: Any) -> Iterator[int]:
        with tempfile.TemporaryDirectory(prefix="work_", dir=str(cache_directory)):
            is_computing.set()
            assert may_finish.wait(Numbers.TIME_LIMIT_IN_SECONDS)
            if fails:
                raise RuntimeError("the producer died")
            for request in requests:
                yield request.number * 10

    Numbers.resolve(cache_directory, produce, 5)


class OtherProcess:
    """A process of its own that is computing the number 5 and holds its lock."""

    def __init__(self, cache_directory: pathlib.Path, fails: bool = False) -> None:
        """Start the process, whose computation may fail in the end, and wait until it computes."""
        context = multiprocessing.get_context("spawn")
        is_computing = context.Event()
        self.may_finish = context.Event()
        self.process = context.Process(target=_compute_five_in_a_process, args=(cache_directory, is_computing, self.may_finish, fails), daemon=True)
        self.process.start()
        assert is_computing.wait(Numbers.TIME_LIMIT_IN_SECONDS), "the other process never began to compute"

    def ended(self) -> Any:
        """Wait for the end of the process and return its exit code."""
        self.process.join(Numbers.TIME_LIMIT_IN_SECONDS)
        return self.process.exitcode


@pytest.mark.parametrize("fails", [False, True], ids=["computed", "failed"])
def test_an_entry_another_process_is_computing_is_waited_for_and_read_or_computed_here(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, fails: bool
) -> None:
    """Catches two processes computing one entry: without a lock this one never waits, without a second look it computes again.

    If the other process fails, this one has to get the lock and compute the entry itself.
    """
    other = OtherProcess(tmp_path, fails)
    assert is_locked(Numbers.lock_file(tmp_path, 5))
    held = FileLocks.held

    def let_the_other_finish(paths: Sequence[str], open_flags: int) -> Any:
        other.may_finish.set()
        return held(paths, open_flags)

    monkeypatch.setattr(FileLocks, "held", let_the_other_finish)

    producer = Producer()
    assert Numbers.resolve(tmp_path, producer, 5) == [50]
    assert producer.calls == ([[5]] if fails else [])
    assert other.ended() == (1 if fails else 0)
    assert Numbers.entry(tmp_path, 5).exists


def test_a_killed_process_releases_its_lock(tmp_path: pathlib.Path) -> None:
    """Catches a lock that outlives its process, for which every later run would wait for ever."""
    other = OtherProcess(tmp_path)
    assert is_locked(Numbers.lock_file(tmp_path, 5))

    other.process.kill()

    assert other.ended() == -signal.SIGKILL
    assert Numbers.resolve(tmp_path, Producer(), 5) == [50]


def test_a_terminated_process_removes_its_working_directory(tmp_path: pathlib.Path) -> None:
    """Catches ``SIGTERM`` ending the process at once, which leaves up to 5 GB in the cache."""
    other = OtherProcess(tmp_path)
    assert list(tmp_path.glob("work_*"))

    other.process.terminate()

    assert other.ended() == 143
    assert not list(tmp_path.glob("work_*"))


def test_only_the_missing_entries_are_locked_while_they_are_computed(tmp_path: pathlib.Path) -> None:
    """Catches a warm run that waits for a cold one, or a caller kept from an entry nobody else needs."""
    assert Numbers.resolve(tmp_path, Producer(), 3) == [30]

    def produce(requests: Sequence[NumberRequest], _parameters: Any) -> Iterator[int]:
        assert requests == [NumberRequest(5)]
        assert is_locked(Numbers.lock_file(tmp_path, 5)) and not is_locked(Numbers.lock_file(tmp_path, 3))
        assert Numbers.resolve(tmp_path, Numbers.refuse, 3) == [30], "a hit needs no lock"
        assert Numbers.resolve(tmp_path, Producer(), 7) == [70], "another entry has another lock"
        yield 50

    assert Numbers.resolve(tmp_path, produce, 3, 5) == [30, 50]
    assert not any(is_locked(path) for path in (tmp_path / "locks").iterdir())


def test_a_hit_takes_no_lock(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a warm run that locks what it reads, even for a moment: it would wait for whoever holds the lock."""
    Numbers.resolve(tmp_path, Producer(), 3)
    taken: List[str] = []
    held = FileLocks.held

    def recorded(paths: Sequence[str], open_flags: int) -> Any:
        taken.extend(paths)
        return held(paths, open_flags)

    monkeypatch.setattr(FileLocks, "held", recorded)
    assert Numbers.resolve(tmp_path, Numbers.refuse, 3) == [30]
    assert not taken
    assert Numbers.resolve(tmp_path, Producer(), 3, 5) == [30, 50]
    assert taken == [str(Numbers.lock_file(tmp_path, 5))]


def test_every_batch_takes_its_locks_in_the_same_order(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches locks taken in the order of the requests: two processes needing 5 and 7, and 7 and 5, would wait for each other for ever."""
    taken: List[List[str]] = []
    held = FileLocks.held

    def recorded(paths: Sequence[str], open_flags: int) -> Any:
        taken.append([os.path.basename(path) for path in paths])
        return held(paths, open_flags)

    monkeypatch.setattr(FileLocks, "held", recorded)
    Numbers.resolve(tmp_path / "one", Producer(), 5, 7, 6)
    Numbers.resolve(tmp_path / "other", Producer(), 6, 7, 5)

    assert len(taken[0]) == 3 and taken[0] == taken[1]


def test_lock_files_are_empty_apart_from_the_entries_and_as_open_to_others_as_the_cache(tmp_path: pathlib.Path) -> None:
    """Catches a lock file only its maker may open: everybody else who may write to a shared cache would fail at that entry."""
    tmp_path.chmod(0o770)  # no usual umask gives a new file or directory these permissions by itself

    Numbers.resolve(tmp_path, Producer(), 5, 7)

    assert stat.S_IMODE((tmp_path / "locks").stat().st_mode) == 0o770
    lock_files = sorted((tmp_path / "locks").iterdir())
    assert lock_files == sorted(Numbers.lock_file(tmp_path, number) for number in (5, 7))
    assert {(stat.S_IMODE(path.stat().st_mode), path.stat().st_size) for path in lock_files} == {(0o660, 0)}
    assert {path.stat().st_gid for path in [tmp_path / "locks", *lock_files]} == {tmp_path.stat().st_gid}


def test_a_lock_file_another_user_made_keeps_its_permissions(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a run that fails, or changes a stranger's file, because the lock file belongs to somebody else."""
    Numbers.resolve(tmp_path, Producer(), 5)
    lock_file = Numbers.lock_file(tmp_path, 5)
    lock_file.chmod(0o666)
    pathlib.Path(Numbers.entry(tmp_path, 5).path).unlink()
    monkeypatch.setattr(os, "geteuid", lambda: lock_file.stat().st_uid + 1)

    assert Numbers.resolve(tmp_path, Producer(), 5) == [50]
    assert stat.S_IMODE(lock_file.stat().st_mode) == 0o666


def test_a_file_system_that_refuses_the_permissions_is_a_warning(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a run that fails on such a file system although it can lock there, or one that says nothing."""
    told: List[str] = []

    def refuse(path: str, _mode: int) -> None:
        raise PermissionError(1, "Operation not permitted", path)

    monkeypatch.setattr(os, "chmod", refuse)
    monkeypatch.setattr(log, "warning", told.append)

    with PreparedDiskCache.exclusive_access_to([Numbers.entry(tmp_path, 5)]):
        assert is_locked(Numbers.lock_file(tmp_path, 5))
    assert len(told) == 2 and "locks" in told[0] and Numbers.lock_file(tmp_path, 5).name in told[1]


def test_a_system_without_fcntl_makes_no_lock_files(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a Windows run that fills its cache with lock files nobody can lock."""
    monkeypatch.setitem(sys.modules, "fcntl", None)

    assert Numbers.resolve(tmp_path, Producer(), 5) == [50]
    assert Numbers.entry(tmp_path, 5).exists and not (tmp_path / "locks").exists()


def test_entries_of_two_cache_directories_are_not_locked_together(tmp_path: pathlib.Path) -> None:
    """Catches lock files in a directory where the other processes do not look for them."""
    entries = [Numbers.entry(tmp_path / name, 5) for name in ("one", "other")]
    with pytest.raises(ValueError, match="must lie in one cache directory"):
        with PreparedDiskCache.exclusive_access_to(entries):
            pytest.fail("the block ran")


def test_each_result_is_saved_before_the_next_is_asked_for_and_a_failure_is_not_saved(tmp_path: pathlib.Path) -> None:
    """Catches results kept back until the end of the batch, which an interrupted run would lose, or a failure cached."""
    on_disk: List[List[int]] = []

    def produce(requests: Sequence[NumberRequest], _parameters: Any) -> Iterator[Union[int, FailedRequest]]:
        for request in requests:
            yield FailedRequest("seven failed") if request.number == 7 else request.number * 10
            on_disk.append([number for number in (5, 7, 9) if Numbers.entry(tmp_path, number).exists])

    assert Numbers.resolve(tmp_path, produce, 5, 7, 9) == [50, FailedRequest("seven failed"), 90]
    assert on_disk == [[5], [5], [5, 9]], "after the last answer the producer is asked for its end, once that answer is saved"


def test_a_result_that_cannot_be_written_ends_the_batch_and_leaves_no_file(tmp_path: pathlib.Path) -> None:
    """Catches a half-written entry read as a hit, the producer told that the result is saved, or its directories left while the error is held."""
    events: List[str] = []

    def produce(requests: Sequence[NumberRequest], _parameters: Any) -> Iterator[int]:
        try:
            for request in requests:
                yield request.number * 10
                events.append("saved")
        finally:
            events.append("tidied up")

    def write_half(path: str, number: int) -> None:
        pathlib.Path(path).write_text(str(number)[:1], encoding="utf-8")
        raise OSError("no space left")

    step = dataclasses.replace(Steps.numbers_on_disk(produce), write_entry=write_half)
    with pytest.raises(OSError, match="no space left") as held:
        PreparedDiskCache.resolve(step, [NumberRequest(5), NumberRequest(7)], parameters_with_cache(tmp_path))

    assert held.value.__traceback__ is not None and events == ["tidied up"]
    assert [path.name for path in tmp_path.iterdir()] == ["locks"]
    assert not is_locked(Numbers.lock_file(tmp_path, 5))


@pytest.mark.parametrize("make_step", [Steps.numbers, Steps.numbers_on_disk], ids=["in memory", "on disk"])
@pytest.mark.parametrize(("given", "said"), [((), "fewer"), ((10,), "fewer"), ((10, 20, 30), "more")])
def test_a_producer_that_does_not_answer_every_request_once_fails_the_batch(
    tmp_path: pathlib.Path, make_step: Callable[[Any], PreparationStep], given: Sequence[int], said: str
) -> None:
    """Catches a request that silently gets no answer, or answers the producer gave to nobody."""
    step = make_step(lambda _requests, _parameters: list(given))
    with pytest.raises(ValueError, match=rf"The producer of LPG_HOUSEHOLD_RESULT gave {said} answers than the 2 request\(s\) it got"):
        PreparedDiskCache.resolve(step, [NumberRequest(1), NumberRequest(2)], parameters_with_cache(tmp_path))


def test_a_producer_with_too_many_answers_is_closed_while_its_error_is_held(tmp_path: pathlib.Path) -> None:
    """Catches the producer's directories left in the cache for as long as somebody keeps the error."""
    tidied_up: List[bool] = []

    def produce(_requests: Sequence[NumberRequest], _parameters: Any) -> Iterator[int]:
        try:
            yield 50
            yield 60
        finally:
            tidied_up.append(True)

    with pytest.raises(ValueError, match="gave more answers") as held:
        Numbers.resolve(tmp_path, produce, 5)

    assert held.value.__traceback__ is not None and tidied_up == [True]


def test_a_mixed_batch_is_answered_in_order_and_only_what_belongs_on_disk_is_filed(tmp_path: pathlib.Path) -> None:
    """Catches a result filed under another request's key, a request computed twice, or one written that must stay off the disk."""
    producer = Producer()
    step = dataclasses.replace(Steps.numbers_on_disk(producer), is_cached=lambda request: request.number != 7)
    requests = [NumberRequest(number) for number in (5, 7, 9, 7, 5)]

    assert PreparedDiskCache.resolve(step, requests, parameters_with_cache(tmp_path)) == [50, 70, 90, 70, 50]
    assert producer.calls == [[7], [5, 9]]
    assert {number: pathlib.Path(Numbers.entry(tmp_path, number).path).read_text(encoding="utf-8") for number in (5, 9)} == {5: "50", 9: "90"}
    assert not Numbers.entry(tmp_path, 7).exists

    assert PreparedDiskCache.resolve(step, requests, parameters_with_cache(tmp_path)) == [50, 70, 90, 70, 50]
    assert producer.calls == [[7], [5, 9], [7]]


def test_a_step_without_an_entry_format_never_asks_for_a_cache_directory() -> None:
    """Catches a step kept in memory that needs a cache directory; without parameters the question for one would fail."""
    assert PreparedDiskCache.resolve(Steps.numbers(Producer()), [NumberRequest(5)], None) == [50]
    assert PreparedDiskCache.resolve(Steps.numbers(Producer()), [], None) == []


def test_an_entry_whose_metadata_names_another_key_is_computed_again(tmp_path: pathlib.Path) -> None:
    """Catches an entry read although nothing shows that it belongs to the request."""
    producer = Producer()
    Numbers.resolve(tmp_path, producer, 5)
    metadata = pathlib.Path(CacheEntryMetadata.metadata_filepath(Numbers.entry(tmp_path, 5).path))
    assert metadata.read_text(encoding="utf-8") == Steps.numbers(producer).cache_key_of(NumberRequest(5)).material

    metadata.write_text("another key", encoding="utf-8")

    assert Numbers.resolve(tmp_path, producer, 5) == [50]
    assert producer.calls == [[5], [5]]


@pytest.mark.parametrize(
    ("half", "said"),
    [
        ({"read_entry": lambda path, request: 0}, "must state both read_entry and write_entry"),
        ({"write_entry": lambda path, result: None}, "must state both read_entry and write_entry"),
        ({"is_cached": lambda request: True}, "states is_cached, but no read_entry"),
    ],
    ids=["read only", "write only", "neither"],
)
def test_a_step_states_all_the_disk_cache_needs_or_nothing(half: Any, said: str) -> None:
    """Catches a step that writes entries nobody can read, or chooses requests for a disk cache it does not use."""
    with pytest.raises(ValueError, match=said):
        PreparationStep(
            kind=PreparedKind.WEATHER_SERIES, requests_of=numbers_of, produce_missing=Producer(), key_module=household_result, **half
        )


@pytest.mark.parametrize("make_step", [Steps.numbers, Steps.numbers_on_disk], ids=["in memory", "on disk"])
def test_every_producer_may_tidy_up_when_the_run_is_told_to_end(tmp_path: pathlib.Path, make_step: Callable[[Any], PreparationStep]) -> None:
    """Catches ``SIGTERM`` ending the process at once while a producer works whose results stay off the disk."""
    handlers: List[Any] = []

    def produce(_requests: Sequence[NumberRequest], _parameters: Any) -> List[int]:
        handlers.append(signal.getsignal(signal.SIGTERM))
        return [50]

    before = signal.signal(signal.SIGTERM, signal.SIG_DFL)
    try:
        assert PreparedDiskCache.resolve(make_step(produce), [NumberRequest(5)], parameters_with_cache(tmp_path)) == [50]
    finally:
        signal.signal(signal.SIGTERM, before)
    assert len(handlers) == 1 and handlers[0] is not signal.SIG_DFL


def test_leaving_on_termination_puts_the_handler_back_and_keeps_a_foreign_one() -> None:
    """Catches a handler left behind after the block, or one somebody else set replaced; in another thread nothing is set."""
    before = signal.getsignal(signal.SIGTERM)
    seen_in_a_thread: List[Any] = []

    def in_a_thread() -> None:
        with PreparedDiskCache.leaving_on_termination():
            seen_in_a_thread.append(signal.getsignal(signal.SIGTERM))

    try:
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        with PreparedDiskCache.leaving_on_termination():
            assert signal.getsignal(signal.SIGTERM) is not signal.SIG_DFL
        assert signal.getsignal(signal.SIGTERM) is signal.SIG_DFL
        thread = threading.Thread(target=in_a_thread)
        thread.start()
        thread.join()
        assert seen_in_a_thread == [signal.SIG_DFL]

        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        with PreparedDiskCache.leaving_on_termination():
            assert signal.getsignal(signal.SIGTERM) is signal.SIG_IGN
    finally:
        signal.signal(signal.SIGTERM, before)
