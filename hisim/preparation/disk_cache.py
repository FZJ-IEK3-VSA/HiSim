"""One shared disk cache for every prepared series kind: look up, lock, look up again, compute, save, count.

Every disk-cached :class:`hisim.preparation.step.PreparationStep` (LoadProfileGenerator households, weather, PV power
ratios, building solar gains, car driving) runs through :meth:`PreparedDiskCache.resolve` instead of calling
:class:`hisim.caching.client.CacheClient` itself. Each kind states only its producer and how one entry is read and
written; this module owns the shared lifecycle:

1. Look up every cacheable request across the configured cache directories, in order, and read hits without locking.
2. For misses, acquire one ``flock`` lock file per missing entry under ``<cache>/locks/<kind>_<digest>.lock`` in
   sorted order, so concurrent processes never deadlock and never compute the same entry twice.
3. Look up the locked misses again so any entry another process computed while waiting is read from disk.
4. Call the step's producer for what is still missing under a ``SIGTERM`` handler that lets cleanup run, save each
   yielded result atomically as soon as it arrives, and invoke its counting callback before taking the next item.
"""

import contextlib
import os
import signal
import threading
from typing import Any, Callable, ClassVar, Dict, Iterator, List, Optional, Sequence, Tuple, Union

from hisim import log
from hisim.caching.client import CacheClient, CacheEntry
from hisim.caching.keys import CacheKey
from hisim.caching.locations import CacheLocations
from hisim.preparation.step import CountedResult, FailedRequest, PreparationStep


class PreparedDiskCache:
    """Shared disk-cache lifecycle for all prepared series kinds.

    Example::

        results = PreparedDiskCache.resolve(WeatherConfig.PREPARATION_STEPS[0], [request], simulation_parameters)
    """

    #: Subdirectory below the writable cache directory where per-entry lock files live (:meth:`exclusive_access_to`).
    LOCK_DIRECTORY: ClassVar[Tuple[str, ...]] = ("locks",)

    @staticmethod
    def lookup(key: CacheKey, cache_locations: Union[CacheLocations, str, Sequence[str]]) -> CacheEntry:
        """Look one producer entry up across the cache directories, in their priority order.

        Args:
            key: the producer cache key (:meth:`PreparationStep.cache_key_of`).
            cache_locations: the cache directories, normally ``SimulationParameters.cache_locations()``.

        Returns:
            CacheEntry: where the entry lives (or will be written on a miss) and whether a validated entry exists.
        """
        return CacheClient.from_environment().lookup_producer(key, cache_locations)

    @classmethod
    @contextlib.contextmanager
    def exclusive_access_to(cls, lock_names: Sequence[str], cache_directory: str) -> Iterator[None]:
        """Hold exclusive locks for the named entries so no two processes compute the same cache entry at once.

        Each entry gets an empty lock file ``<cache>/locks/<lock_name>.lock``, so disjoint entries are computed side
        by side. Locks are acquired in sorted order of unique names to prevent deadlocks when two processes miss
        overlapping batches in opposite orders. The operating system releases the locks automatically when a process
        exits or is killed.

        Lock files are empty and never deleted: deleting a lock file while another process waits on its inode would
        let a third process lock a newly created file of the same name and compute in parallel. On platforms without
        ``fcntl`` (Windows) locking is a no-op and atomic renames still keep entries intact.

        Args:
            lock_names: unique identifiers of the entries to lock (duplicates are deduplicated before locking).
            cache_directory: the writable cache directory where the entries will be written.
        """
        try:
            import fcntl  # pylint: disable=import-outside-toplevel  # does not exist on Windows
        except ImportError:
            yield
            return
        directory = os.path.join(cache_directory, *cls.LOCK_DIRECTORY)
        os.makedirs(directory, exist_ok=True)
        with contextlib.ExitStack() as lock_files:
            for name in sorted(set(lock_names)):
                lock_file = lock_files.enter_context(open(os.path.join(directory, f"{name}.lock"), "a", encoding="utf-8"))
                fcntl.flock(lock_file, fcntl.LOCK_EX)  # released when the file is closed
            yield

    @staticmethod
    @contextlib.contextmanager
    def leaving_on_termination() -> Iterator[None]:
        """Turn ``SIGTERM`` during the block into ``SystemExit(143)`` so producer cleanup runs on termination.

        Batch systems and containers send ``SIGTERM`` to stop a run; Python's default handler exits immediately without
        running ``finally`` blocks, which would leak multi-gigabyte LoadProfileGenerator working directories or partial
        files in the cache. Existing custom handlers and non-main threads are left untouched.

        Raises:
            SystemExit: with exit code 143 when ``SIGTERM`` arrives in the main thread.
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

    @classmethod
    def resolve(
        cls,
        step: PreparationStep,
        requests: Sequence[Any],
        simulation_parameters: Any,
        *,
        keys: Optional[Sequence[CacheKey]] = None,
        cache_locations: Optional[Union[CacheLocations, str, Sequence[str]]] = None,
    ) -> List[Any]:
        """Return one answer per request: read from disk on a hit, or locked, computed, saved and counted on a miss.

        Requests for which ``step.is_cached(request)`` is ``False`` (for example shipped LPG profiles) bypass the disk
        cache completely and go straight to ``step.produce_missing``. Duplicate cacheable requests in ``requests`` are
        resolved once and share their result.

        Args:
            step: the step declaring ``kind``, ``key_module``, ``produce_missing``, ``read_entry`` and ``write_entry``.
            requests: the requests to answer, in order.
            simulation_parameters: the run's ``SimulationParameters`` (used for cache locations unless overridden, and
                forwarded to ``step.produce_missing``).
            keys: optional precomputed :class:`CacheKey` per request, in the same order as ``requests``.
            cache_locations: optional override for ``simulation_parameters.cache_locations()``.

        Returns:
            List[Any]: one result or :class:`FailedRequest` per request, in the order of ``requests``.

        Raises:
            ValueError: if ``step.produce_missing`` returns a different number of answers than the requests handed to it.
        """
        if not requests:
            return []
        if not step.uses_disk_cache:
            return cls._produce_uncached(step, requests, simulation_parameters)

        assert step.read_entry is not None and step.write_entry is not None
        answers: Dict[int, Any] = {}
        cached_indices: List[int] = []
        uncached_indices: List[int] = []
        for index, request in enumerate(requests):
            if step.is_cached(request):
                cached_indices.append(index)
            else:
                uncached_indices.append(index)

        if uncached_indices:
            uncached_answers = cls._produce_uncached(step, [requests[index] for index in uncached_indices], simulation_parameters)
            for index, answer in zip(uncached_indices, uncached_answers, strict=True):
                answers[index] = answer

        if cached_indices:
            locations = simulation_parameters.cache_locations() if cache_locations is None else cache_locations
            cls._resolve_cached(
                step=step,
                requests=requests,
                cached_indices=cached_indices,
                keys=keys,
                locations=locations,
                simulation_parameters=simulation_parameters,
                read_entry=step.read_entry,
                write_entry=step.write_entry,
                answers=answers,
            )

        return [answers[index] for index in range(len(requests))]

    @staticmethod
    def _produce_uncached(step: PreparationStep, requests: Sequence[Any], simulation_parameters: Any) -> List[Any]:
        """Run ``step.produce_missing`` directly without touching the disk cache."""
        produced = step.produce_missing(requests, simulation_parameters)
        with contextlib.ExitStack() as cleanup:
            if hasattr(produced, "close"):
                cleanup.callback(produced.close)
            raw_answers = list(produced)
        if len(raw_answers) != len(requests):
            raise ValueError(f"The producer of {step.kind.name} answered {len(raw_answers)} of {len(requests)} requests.")
        return [answer.result if isinstance(answer, CountedResult) else answer for answer in raw_answers]

    @classmethod
    def _resolve_cached(
        cls,
        *,
        step: PreparationStep,
        requests: Sequence[Any],
        cached_indices: Sequence[int],
        keys: Optional[Sequence[CacheKey]],
        locations: Union[CacheLocations, str, Sequence[str]],
        simulation_parameters: Any,
        read_entry: Callable[[str, Any], Any],
        write_entry: Callable[[str, Any], None],
        answers: Dict[int, Any],
    ) -> None:
        """Resolve all disk-cached indices: deduplicate by key, look up, lock misses, re-check, compute, save, count."""
        unique_keys: Dict[str, CacheKey] = {}
        unique_requests: Dict[str, Any] = {}
        indices_by_digest: Dict[str, List[int]] = {}
        for index in cached_indices:
            key = keys[index] if keys is not None else step.cache_key_of(requests[index])
            digest = key.digest
            if digest not in unique_keys:
                unique_keys[digest] = key
                unique_requests[digest] = requests[index]
            indices_by_digest.setdefault(digest, []).append(index)

        entries: Dict[str, CacheEntry] = {}
        resolved: Dict[str, Any] = {}
        misses: List[str] = []
        for digest, key in unique_keys.items():
            entry = cls.lookup(key, locations)
            entries[digest] = entry
            if entry.exists:
                log.information(f"{step.kind.name} cache hit: {entry.path}")
                resolved[digest] = read_entry(entry.path, unique_requests[digest])
            else:
                misses.append(digest)

        if misses:
            cache_directory = os.path.dirname(entries[misses[0]].path)
            lock_names = [f"{unique_keys[digest].artifact_kind}_{digest}" for digest in misses]
            with cls.exclusive_access_to(lock_names, cache_directory):
                still_missing: List[str] = []
                for digest in misses:
                    entry = cls.lookup(unique_keys[digest], locations)
                    entries[digest] = entry
                    if entry.exists:
                        log.information(f"{step.kind.name} was computed by another process in the meantime: {entry.path}")
                        resolved[digest] = read_entry(entry.path, unique_requests[digest])
                    else:
                        still_missing.append(digest)
                if still_missing:
                    log.information(f"{step.kind.name} cache miss: computing {len(still_missing)} result(s) into {cache_directory}.")
                    with cls.leaving_on_termination():
                        cls._compute_and_save(
                            step=step,
                            still_missing=still_missing,
                            unique_requests=unique_requests,
                            entries=entries,
                            write_entry=write_entry,
                            simulation_parameters=simulation_parameters,
                            cache_directory=cache_directory,
                            resolved=resolved,
                        )

        for digest, indices in indices_by_digest.items():
            answer = resolved[digest]
            for index in indices:
                answers[index] = answer

    @staticmethod
    def _compute_and_save(
        *,
        step: PreparationStep,
        still_missing: Sequence[str],
        unique_requests: Dict[str, Any],
        entries: Dict[str, CacheEntry],
        write_entry: Callable[[str, Any], None],
        simulation_parameters: Any,
        cache_directory: str,
        resolved: Dict[str, Any],
    ) -> None:
        """Compute still-missing entries via the producer and atomically save and count each result as it arrives."""
        missing_requests = [unique_requests[digest] for digest in still_missing]
        produced = step.produce_missing(missing_requests, simulation_parameters)
        produced_iter = iter(produced)
        answered = 0
        with contextlib.ExitStack() as cleanup:
            if hasattr(produced, "close"):
                cleanup.callback(produced.close)
            for digest, answer in zip(still_missing, produced_iter, strict=False):
                answered += 1
                if isinstance(answer, FailedRequest):
                    resolved[digest] = answer
                    continue
                if isinstance(answer, CountedResult):
                    result = answer.result
                    on_saved: Optional[Callable[[str], object]] = answer.on_saved
                else:
                    result = answer
                    on_saved = None
                entry = entries[digest]
                with entry.writing() as temporary_path:
                    write_entry(temporary_path, result)
                log.information(f"{step.kind.name} cached at {entry.path}.")
                if on_saved is not None:
                    on_saved(cache_directory)
                resolved[digest] = result
            extra = sum(1 for _ in produced_iter)
            if answered != len(still_missing) or extra:
                raise ValueError(
                    f"The producer of {step.kind.name} answered {answered + extra} of {len(still_missing)} requests."
                )
