"""The disk cache every prepared series goes through: look up, lock, look up again, compute, save.

The preparation phase hands every step's requests to :meth:`PreparedDiskCache.resolve`. A step states its producer and,
if its results are kept across runs, how one entry is read and written
(:class:`hisim.preparation.step.PreparationStep`); this module does the rest:

1. It looks every request up in the cache directories, in their order, and reads what is there without a lock.
2. It locks every missing entry, so that no two processes compute the same one, and looks them up again: another
   process may have computed an entry in the meantime.
3. It has the producer compute what is still missing, and saves each result before it asks for the next one.

A request its step does not keep on disk goes straight to the producer.
"""

import contextlib
import itertools
import os
import pathlib
import signal
import stat
import threading
from typing import Any, ClassVar, Collection, Dict, Generator, Iterator, List, Mapping, Sequence, Tuple, Union

from hisim import log
from hisim.caching.client import CacheClient, CacheEntry
from hisim.caching.keys import CacheKey
from hisim.caching.locations import CacheLocations
from hisim.preparation.file_locks import FileLocks
from hisim.preparation.step import FailedRequest, PreparationStep


class PreparedDiskCache:
    """Answers the requests of a preparation step, from the disk cache where it can.

    Example::

        [weather] = PreparedDiskCache.resolve(WeatherConfig.PREPARATION_STEPS[0], [request], simulation_parameters)
    """

    #: Where below a cache directory the lock files of the entries are kept (:meth:`exclusive_access_to`).
    LOCK_DIRECTORY: ClassVar[str] = "locks"
    #: Stands where the shorter of the requests and the answers has ended (:meth:`_produced`).
    _ENDED: ClassVar[Any] = object()

    @staticmethod
    def lookup(key: CacheKey, cache_locations: Union[CacheLocations, str, Sequence[str]]) -> CacheEntry:
        """Look one entry up in the cache directories, in their order.

        Args:
            key: the request's key (:meth:`PreparationStep.cache_key_of`).
            cache_locations: the cache directories, normally ``SimulationParameters.cache_locations()``.

        Returns:
            CacheEntry: where the entry is, or where a miss will be written, and whether it is there.
        """
        return CacheClient.from_environment().lookup_producer(key, cache_locations)

    @classmethod
    def resolve(cls, step: PreparationStep, requests: Sequence[Any], simulation_parameters: Any) -> List[Any]:
        """Return one answer per request, in their order: read from the disk cache, or computed and saved there.

        Equal requests are looked up and computed once. The producer gets the requests its step does not keep on disk in
        one call, and everything still missing on disk in another. Example: two processes need the same weather and the
        cache is empty; the first computes it, the second waits and reads the first one's entry.

        Args:
            step: the step the requests belong to.
            requests: the requests, in any order, duplicates allowed.
            simulation_parameters: the run's ``SimulationParameters``, whose ``cache_locations()`` are the directories
                read and written; the producer gets them too.

        Returns:
            List[Any]: per request its result, or the :class:`FailedRequest` the producer answered it with.

        Raises:
            ValueError: if the producer gives more or fewer answers than it got requests.
            OSError: if an entry cannot be read, locked or written, for example in a full cache directory.
            SystemExit: if the run is told to end (:meth:`leaving_on_termination`).

        Whatever else the producer, ``read_entry`` or ``write_entry`` raises is passed on as it is.
        """
        keys = [step.cache_key_of(request) for request in requests]
        request_of = dict(zip(keys, requests, strict=True))
        on_disk = {key: request for key, request in request_of.items() if step.keeps_on_disk(request)}
        off_disk = {key: request for key, request in request_of.items() if key not in on_disk}
        with cls.leaving_on_termination():
            answers: Dict[CacheKey, Any] = dict(cls._produced(step, off_disk, simulation_parameters))
            if on_disk:
                locations = simulation_parameters.cache_locations()
                missing = cls._read_hits(step, on_disk, locations, answers)
                if missing:
                    with cls.exclusive_access_to(missing.values()):
                        missing = cls._read_hits(step, {key: on_disk[key] for key in missing}, locations, answers)
                        cls._compute_and_save(step, {key: on_disk[key] for key in missing}, missing, simulation_parameters, answers)
        return [answers[key] for key in keys]

    @classmethod
    def _read_hits(
        cls, step: PreparationStep, requests: Mapping[CacheKey, Any], locations: CacheLocations, answers: Dict[CacheKey, Any]
    ) -> Dict[CacheKey, CacheEntry]:
        """Read every entry that is there into ``answers`` and return where the others are to be written."""
        assert step.read_entry is not None
        missing: Dict[CacheKey, CacheEntry] = {}
        for key, request in requests.items():
            entry = cls.lookup(key, locations)
            if entry.exists:
                log.information(f"{step.kind.name} cache hit: {entry.path}")
                answers[key] = step.read_entry(entry.path, request)
            else:
                missing[key] = entry
        return missing

    @classmethod
    def _compute_and_save(
        cls,
        step: PreparationStep,
        requests: Mapping[CacheKey, Any],
        entries: Mapping[CacheKey, CacheEntry],
        simulation_parameters: Any,
        answers: Dict[CacheKey, Any],
    ) -> None:
        """Have the producer compute the requests and save each result as soon as it is there; a failed request is not saved."""
        assert step.write_entry is not None
        # Closed here and not left to the garbage collector: a held exception would keep the producer's directories.
        with contextlib.closing(cls._produced(step, requests, simulation_parameters)) as produced:
            for key, answer in produced:
                if not isinstance(answer, FailedRequest):
                    with entries[key].writing() as temporary_path:
                        step.write_entry(temporary_path, answer)
                    log.information(f"{step.kind.name} cache miss: computed and filed at {entries[key].path}")
                answers[key] = answer

    @classmethod
    def _produced(
        cls, step: PreparationStep, requests: Mapping[CacheKey, Any], simulation_parameters: Any
    ) -> Generator[Tuple[CacheKey, Any], None, None]:
        """Hand the requests to the step's producer in one call and yield each key with its answer.

        The producer is asked for its next answer, or for its end, only once the caller is done with the last one.

        Raises:
            ValueError: if the producer gives more or fewer answers than it got requests.
        """
        if not requests:
            return
        produced = step.produce_missing(list(requests.values()), simulation_parameters)
        try:
            for key, answer in itertools.zip_longest(requests, produced, fillvalue=cls._ENDED):
                if key is cls._ENDED or answer is cls._ENDED:
                    raise ValueError(
                        f"The producer of {step.kind.name} gave {'more' if key is cls._ENDED else 'fewer'} answers than "
                        f"the {len(requests)} request(s) it got."
                    )
                yield key, answer
        finally:
            if hasattr(produced, "close"):  # a generator; a producer may also return a list
                produced.close()

    @classmethod
    @contextlib.contextmanager
    def exclusive_access_to(cls, entries: Collection[CacheEntry]) -> Iterator[None]:
        """Hold the locks of the missing entries, so that no other process computes one of them during the block.

        Each entry has a lock file of its own, ``<cache>/locks/<kind>_<digest>.lock``, so two batches without a common
        entry are computed side by side. A batch keeps all its locks until it is done, because its producer gets it in one
        call (the LoadProfileGenerator's households are submitted together): another batch that shares one entry with it
        waits for all of it. Every process takes its locks in the order of the file names: without one order, a process
        holding A and waiting for B and one holding B and waiting for A would wait for ever. A batch keeps one file open
        per missing entry, 50 for 50 households; a process may usually open 1024.

        The lock files are empty and are never deleted: a process could lock a file another one has just deleted, while
        a third locks its successor of the same name, and both would compute. They get the cache directory's group and
        permissions, less the right to execute, so whoever may write entries there may also lock them. A process that dies
        between making a lock file and sharing it, a few microseconds, leaves one other users cannot open: their runs fail
        with an error naming the file, until its user locks the entry again or somebody deletes the file. The CI cache does
        not keep lock files. On Windows none are made and nothing is locked
        (:meth:`hisim.preparation.file_locks.FileLocks.are_available`): two processes may then compute one entry twice, and
        both write the same one.

        Args:
            entries: the entries to lock, at least one, each stated once and all in the same cache directory, as misses are.

        Raises:
            ValueError: if the entries do not lie in one directory, or one is stated twice.
            OSError: if a lock file cannot be made, opened or locked.
        """
        cache_directories = {os.path.dirname(entry.path) for entry in entries}
        if len(cache_directories) != 1:
            raise ValueError(f"The entries to lock must lie in one cache directory, not in {sorted(cache_directories)}.")
        [cache_directory] = cache_directories
        directory = os.path.join(cache_directory, cls.LOCK_DIRECTORY)
        paths = sorted(os.path.join(directory, f"{pathlib.Path(entry.path).stem}.lock") for entry in entries)
        if FileLocks.are_available():
            shared = os.stat(cache_directory)
            permissions = stat.S_IMODE(shared.st_mode)
            os.makedirs(directory, exist_ok=True)
            cls._share(directory, permissions, shared.st_gid)
            for path in paths:
                with open(path, "a", encoding="utf-8"):
                    pass
                cls._share(path, permissions & 0o666, shared.st_gid)
        with FileLocks.held(paths, os.O_RDWR):
            yield

    @staticmethod
    def _share(path: str, permissions: int, group: int) -> None:
        """Give the lock directory or a lock file of this user the group and permissions of the cache directory.

        Example: in a cache directory a group may write to, its other members can lock the entry too. What another user
        made is left alone, a link as well: that user gave it these permissions. A file system that refuses them is a
        warning and no error, because this process can lock all the same.
        """
        if os.lstat(path).st_uid != os.geteuid():
            return
        with contextlib.suppress(PermissionError):  # only a member of the group may hand a file to it
            os.chown(path, -1, group)
        try:
            os.chmod(path, permissions)
        except PermissionError as error:
            log.warning(f"Other users of the cache may be unable to lock its entries: {error}")

    @staticmethod
    @contextlib.contextmanager
    def leaving_on_termination() -> Iterator[None]:
        """Turn a termination signal during the block into an ordinary end of the process, so that the producer tidies up.

        ``SIGTERM``, which a batch system or a container sends to stop a run, ends Python at once and would leave the
        LoadProfileGenerator's working directory, up to 5 GB, or a half-written file in the cache. In the block it raises
        ``SystemExit`` with the exit code 143, the shell's code for this signal (128 + 15), which runs every ``finally``
        on the way out. A handler somebody else set stays, and outside the main thread, where Python sets no handlers,
        nothing changes.

        Raises:
            SystemExit: when the signal arrives.
        """
        if threading.current_thread() is not threading.main_thread() or signal.getsignal(signal.SIGTERM) is not signal.SIG_DFL:
            yield
            return

        def leave(signal_number: int, _frame: Any) -> None:
            raise SystemExit(128 + signal_number)

        signal.signal(signal.SIGTERM, leave)
        try:
            yield
        finally:
            signal.signal(signal.SIGTERM, signal.SIG_DFL)
