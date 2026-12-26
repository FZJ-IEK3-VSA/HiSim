"""The store of LoadProfileGenerator household results: one cache entry per calcspec, the misses computed and saved one by one.

:meth:`LpgProfileStore.results_of` answers a batch of calcspecs (:class:`hisim.lpg.calcspec.LpgCalcSpec`) with one
household result each (:class:`hisim.lpg.household_result.LpgHouseholdResult`). It removes duplicates, reads the cache
hits and hands every miss to the source at once. Each computed household is written to the cache and counted in
``<cache>/lpg/newly_computed/<process id>.jsonl`` before the next one is taken; one that could not be computed is answered
with its failure. Processes that share a cache directory compute a household once: whoever misses it holds the
household's lock file in ``<cache>/lpg/locks`` while it computes and writes the entry.

An entry's key is a producer key (:class:`hisim.caching.keys.CacheKey`): the calcspec's canonical JSON plus the code
fingerprint of the reader, :mod:`hisim.lpg.result_files` and :mod:`hisim.lpg.household_result`. An edit to the reader
therefore makes every entry miss once; an edit to the sources or the workspace does not.

:meth:`LpgProfileStore.produce_household_results` is the producer of the preparation phase's
``LPG_HOUSEHOLD_RESULT``: it answers the computed households through the store and reads the shipped profiles from
their files.
"""

import contextlib
import dataclasses
import json
import os
import signal
import threading
from typing import Any, ClassVar, Dict, Iterator, List, Sequence, Tuple, Union

from hisim import log
from hisim.caching.client import CacheClient, CacheEntry
from hisim.caching.keys import CacheKey
from hisim.caching.locations import CacheLocations
from hisim.loadtypes import LpgSourceKind
from hisim.lpg import result_files
from hisim.lpg.calcspec import LpgCalcSpec
from hisim.lpg.household_result import LpgCarRecord, LpgFlexibilityEvent, LpgHouseholdResult
from hisim.lpg.result_files import LpgResultReader
from hisim.lpg.service import LpgServiceClient, PylpgServiceSource
from hisim.lpg.sources import LocalPylpgSource, LpgSource, ShippedProfileRequest
from hisim.lpg.workspace import PylpgWorkspace
from hisim.preparation.step import FailedRequest


class LpgProfileStore:
    """Answers calcspecs with minute profiles: from the cache, or computed by the source and cached.

    Example::

        store = LpgProfileStore(parameters.cache_locations(), LocalPylpgSource(base_calculation_index=1))
        [chr01] = store.results_of([calcspec_of_chr01])
    """

    #: The artifact kind of an entry's key, and the prefix of its file name.
    ARTIFACT_KIND: ClassVar[str] = "lpg_household_result"

    #: Where below a cache directory the count of newly computed profiles is kept.
    NEWLY_COMPUTED_DIRECTORY: ClassVar[Tuple[str, ...]] = ("lpg", "newly_computed")

    #: Where below a cache directory the lock files of the households are kept (:meth:`exclusive_access_to`).
    LOCK_DIRECTORY: ClassVar[Tuple[str, ...]] = ("lpg", "locks")

    #: The environment variable pytest sets to the id of the running test; recorded with every newly computed
    #: profile, so CI can name the test that computed it.
    RUNNING_TEST_VARIABLE: ClassVar[str] = "PYTEST_CURRENT_TEST"

    def __init__(self, cache_locations: Union[CacheLocations, str, Sequence[str]], source: LpgSource) -> None:
        """Bind the store to the cache it reads and writes and to the source that computes its misses.

        Args:
            cache_locations: the cache directories, normally ``SimulationParameters.cache_locations()``.
            source: the source of the profiles the cache does not hold.
        """
        self.cache_locations = cache_locations
        self.source = source

    @classmethod
    def key_of(cls, calcspec: LpgCalcSpec) -> CacheKey:
        """Return the cache key of a calcspec's result: its canonical JSON plus the reader's code fingerprint.

        Example: two runs of CHR01 in 2021, a week at 900 s and the whole year at 60 s, have one calcspec and so
        one key; the same calcspec with another seed or another LoadProfileGenerator release has another.

        Args:
            calcspec: the household.

        Returns:
            CacheKey: the key (:meth:`hisim.caching.keys.CacheKey.for_producer` over :mod:`hisim.lpg.result_files`).
        """
        return CacheKey.for_producer(cls.ARTIFACT_KIND, result_files, calcspec)

    def entry_of(self, calcspec: LpgCalcSpec) -> CacheEntry:
        """Look a calcspec's result up in the cache directories, in their order.

        Args:
            calcspec: the household.

        Returns:
            CacheEntry: where the entry is, or where a miss will be written, and whether it is there.
        """
        return CacheClient.from_environment().lookup_producer(self.key_of(calcspec), self.cache_locations)

    def results_of(self, calcspecs: Sequence[LpgCalcSpec]) -> List[Union[LpgHouseholdResult, FailedRequest]]:
        """Return the minute profile of every calcspec, in their order: cached ones read, the others computed.

        Equal calcspecs are looked up and computed once. For the misses the store waits until no other process
        computes them (:meth:`exclusive_access_to`) and looks them up again. What is still missing goes to the source
        in one call, and each household is saved as soon as its answer is there (:meth:`compute`). Example: two
        processes need CHR01 and the cache is empty; the first computes it, the second waits and reads the first
        one's entry.

        Args:
            calcspecs: the households, in any order, duplicates allowed.

        Returns:
            List[Union[LpgHouseholdResult, FailedRequest]]: per calcspec, in the order given, its profile or the failure
            of its computation.
        """
        entries: Dict[LpgCalcSpec, CacheEntry] = {calcspec: self.entry_of(calcspec) for calcspec in calcspecs}
        answers: Dict[LpgCalcSpec, Union[LpgHouseholdResult, FailedRequest]] = {}
        for calcspec, entry in entries.items():
            if entry.exists:
                log.information(f"LPG data taken from cache. Lpg cache filepath {entry.path}")
                answers[calcspec] = self.read_entry(entry.path)
        misses = [calcspec for calcspec, entry in entries.items() if not entry.exists]
        if misses:
            # The misses' entries all lie in the first writable cache directory, where the source computes too.
            cache_directory = os.path.dirname(entries[misses[0]].path)
            with self.exclusive_access_to(misses, cache_directory):
                for calcspec in misses:
                    entries[calcspec] = self.entry_of(calcspec)
                    if entries[calcspec].exists:
                        log.information(f"LPG data was computed by another process in the meantime. Lpg cache filepath {entries[calcspec].path}")
                        answers[calcspec] = self.read_entry(entries[calcspec].path)
                still_missing = {calcspec: entries[calcspec] for calcspec in misses if calcspec not in answers}
                if still_missing:
                    answers.update(self.compute(still_missing, cache_directory))
        return [answers[calcspec] for calcspec in calcspecs]

    @classmethod
    @contextlib.contextmanager
    def exclusive_access_to(cls, calcspecs: Sequence[LpgCalcSpec], cache_directory: str) -> Iterator[None]:
        """Hold the locks of the calcspecs, so that no other process computes one of them during the block.

        Each calcspec has a lock file of its own, ``<cache>/lpg/locks/<key digest>.lock``, so households no two
        processes share are computed side by side. Every process takes its locks in the order of the digests:
        without one order, a process holding A and waiting for B and one holding B and waiting for A would wait for
        ever. The operating system releases the locks of a process that ends, however it ends.

        The lock files are empty and are never deleted: a process could lock a file another one has just deleted,
        while a third locks its successor of the same name, and both would compute. They lie in a directory of their
        own, away from the entries, and the CI cache does not keep them. On a platform without ``fcntl`` (Windows)
        nothing is locked, as in :meth:`hisim.lpg.workspace.PylpgWorkspace.exclusive_generator_access`: two processes
        may then compute one household twice, and both write the same entry.

        Args:
            calcspecs: the households to lock, each stated once: a second lock on one of them would wait for the first.
            cache_directory: the cache directory the households' entries are written to.
        """
        try:
            import fcntl  # pylint: disable=import-outside-toplevel  # does not exist on Windows
        except ImportError:
            yield
            return
        directory = os.path.join(cache_directory, *cls.LOCK_DIRECTORY)
        os.makedirs(directory, exist_ok=True)
        with contextlib.ExitStack() as lock_files:
            for digest in sorted(cls.key_of(calcspec).digest for calcspec in calcspecs):
                lock_file = lock_files.enter_context(open(os.path.join(directory, f"{digest}.lock"), "a", encoding="utf-8"))
                fcntl.flock(lock_file, fcntl.LOCK_EX)  # released when the file is closed
            yield

    @classmethod
    def produce_household_results(
        cls, requests: Sequence[Union[LpgCalcSpec, ShippedProfileRequest]], simulation_parameters: Any
    ) -> List[Union[LpgHouseholdResult, FailedRequest]]:
        """Return the minute profile of every request, in their order: the preparation phase's producer of household results.

        The calcspecs are answered together by a store on the run's cache directories (:meth:`results_of`), whose
        misses the source of the run's parameters computes (:meth:`source_for`). A shipped profile is read from its files.
        A household that could not be computed is answered with its failure, and the source's ``FAILURE_GUIDANCE`` is
        logged; no other source steps in.

        Example: ``produce_household_results([calcspec_of_chr01, ShippedProfileRequest(...)], parameters)`` gives the
        computed CHR01 and the shipped profile, in that order.

        Args:
            requests: the households, calcspecs and shipped profiles in any order.
            simulation_parameters: the run's ``SimulationParameters``, for its cache directories and its source.

        Returns:
            List[Union[LpgHouseholdResult, FailedRequest]]: per request, in the order given, its profile or its failure.
        """
        calcspecs = [request for request in requests if isinstance(request, LpgCalcSpec)]
        computed: Iterator[Union[LpgHouseholdResult, FailedRequest]] = iter(())
        if calcspecs:
            store = cls(simulation_parameters.cache_locations(), cls.source_for(simulation_parameters))
            answers = store.results_of(calcspecs)
            if any(isinstance(answer, FailedRequest) for answer in answers):
                log.error(store.source.FAILURE_GUIDANCE)
            computed = iter(answers)
        return [
            next(computed) if isinstance(request, LpgCalcSpec) else LpgResultReader.household_result(request.result_files)
            for request in requests
        ]

    @staticmethod
    def source_for(simulation_parameters: Any) -> LpgSource:
        """Return the source that computes a run's households, as ``SimulationParameters.lpg_source`` says.

        Example: with ``LOCAL_PYLPG``, the default, it is the local LoadProfileGenerator, in working directories numbered
        from :meth:`hisim.lpg.workspace.PylpgWorkspace.default_base_index`; with ``PYLPG_SERVICE`` the backend's service at
        ``lpg_service_address``. Nothing is computed or sent yet, so a run whose households are all cached needs no key.

        Args:
            simulation_parameters: the run's ``SimulationParameters``.

        Returns:
            LpgSource: the source.
        """
        if simulation_parameters.lpg_source is LpgSourceKind.PYLPG_SERVICE:
            return PylpgServiceSource(LpgServiceClient(simulation_parameters.lpg_service_address))
        return LocalPylpgSource(PylpgWorkspace.default_base_index())

    def compute(self, missing: Dict[LpgCalcSpec, CacheEntry], cache_directory: str) -> Dict[LpgCalcSpec, Union[LpgHouseholdResult, FailedRequest]]:
        """Have the source compute the missing households and save each one as soon as its answer is there.

        A household is read, written to the cache and counted before the source is asked for the next answer, so a
        household that fails, or a run that is stopped, loses none of the households computed before it.

        Args:
            missing: the households the cache does not hold, with the entry each is written to.
            cache_directory: the cache directory the source computes below.

        Returns:
            Dict[LpgCalcSpec, Union[LpgHouseholdResult, FailedRequest]]: each household's profile or its failure.
        """
        log.information(f"LPG data is not in the cache; {len(missing)} profiles are asked of {self.source.NAME}.")
        answers: Dict[LpgCalcSpec, Union[LpgHouseholdResult, FailedRequest]] = {}
        with self.leaving_on_termination(), self.source.result_files_of(list(missing), cache_directory) as answers_of_the_source:
            for (calcspec, entry), answer in zip(missing.items(), answers_of_the_source, strict=True):
                if isinstance(answer, FailedRequest):
                    answers[calcspec] = answer
                    continue
                profile = LpgResultReader.household_result(answer)
                self.write_entry(entry, profile)
                self.count_household(cache_directory, calcspec)
                answers[calcspec] = profile
        return answers

    @staticmethod
    @contextlib.contextmanager
    def leaving_on_termination() -> Iterator[None]:
        """Turn a termination signal during the block into an ordinary end of the process, so that the source tidies up.

        ``SIGTERM``, which a batch system or a container sends to stop a run, ends Python at once and would leave the source's
        working directory in the cache, up to 5 GB. In the block it raises ``SystemExit`` with the exit code 143, the shell's
        code for this signal, which runs every ``finally`` on the way out. A handler somebody else set stays, and outside
        the main thread, where Python sets no handlers, nothing changes.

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

    def count_household(self, cache_directory: str, calcspec: LpgCalcSpec) -> str:
        """Append one line for a calcspec the source delivered to this process's count below the cache directory.

        The line is a JSON object with the calcspec, the source's name, whether the source computed the calcspec or had
        its result already, and the running test's id (``null`` outside a test), so that a workflow run of CI can list
        the profiles it computed or fetched. Example of a line: ``{"calcspec": {"household": {"name": "CHR01 Couple both
        at Work", ...}, ...}, "source": "LOCAL_PYLPG", "newly_computed": true, "test": "tests/lpg/test_store.py::test_x
        (call)"}``.

        Args:
            cache_directory: the cache directory the profile was computed for.
            calcspec: the household.

        Returns:
            str: the path of the count, ``<cache>/lpg/newly_computed/<process id>.jsonl``.
        """
        directory = os.path.join(cache_directory, *self.NEWLY_COMPUTED_DIRECTORY)
        os.makedirs(directory, exist_ok=True)
        path = os.path.join(directory, f"{os.getpid()}.jsonl")
        line = {
            "calcspec": json.loads(calcspec.canonical_json()),
            "source": self.source.NAME,
            "newly_computed": self.source.has_computed(calcspec),
            "test": os.environ.get(self.RUNNING_TEST_VARIABLE),
        }
        with open(path, "a", encoding="utf-8") as count:
            count.write(json.dumps(line) + "\n")
        return path

    @staticmethod
    def write_entry(entry: CacheEntry, profile: LpgHouseholdResult) -> None:
        """Write one household's result into its cache entry, as a JSON object of its fields, each record in it as another one.

        The entry lands atomically, with its ``.meta`` file recording the key it was looked up under
        (:meth:`hisim.caching.CacheEntry.writing`). JSON keeps every float exact, so :meth:`read_entry` gives back the
        same values bit for bit.

        Args:
            entry: the calcspec's entry, from :meth:`entry_of`.
            profile: the calcspec's profile.
        """
        with entry.writing() as temporary_path:
            with open(temporary_path, "w", encoding="utf-8") as file:
                json.dump(profile, file, default=vars)
        log.information(f"Caching of LoadProfileGenerator results finished. Cache filepath is {entry.path}.")

    @staticmethod
    def read_entry(path: str) -> LpgHouseholdResult:
        """Read one household's result from its cache entry, as :meth:`write_entry` wrote it.

        Args:
            path: the path of a validated entry.

        Returns:
            LpgHouseholdResult: the result.

        Raises:
            TypeError: if the entry's fields are not those of :class:`LpgHouseholdResult` and its records, or it holds no JSON
                object.
        """
        with open(path, encoding="utf-8") as file:
            fields = json.load(file)
        if not isinstance(fields, dict):
            raise TypeError(f"The cache entry {path} holds a {type(fields).__name__}, not the fields of one household result.")
        result = LpgHouseholdResult(**fields)
        return dataclasses.replace(
            result,
            cars=[LpgCarRecord(**car) for car in fields["cars"]],
            flexibility_events=[LpgFlexibilityEvent(**event) for event in fields["flexibility_events"]],
        )
