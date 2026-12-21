"""The store of LoadProfileGenerator household results: one cache entry per calcspec, the misses computed together.

:meth:`LpgProfileStore.results_of` answers a batch of calcspecs (:class:`hisim.lpg.calcspec.LpgCalcSpec`) with one
minute profile each (:class:`hisim.lpg.household_result.LpgMinuteProfile`). It removes duplicates, reads the cache
hits, hands every miss to the source at once, reads the misses' result files, writes them to the cache and counts
them in ``<cache>/lpg/newly_computed/<process id>.jsonl``. Processes that share a cache directory compute a household
once: whoever misses it holds the household's lock file in ``<cache>/lpg/locks`` while it computes and writes the entry.

An entry's key is a producer key (:class:`hisim.caching.keys.CacheKey`): the calcspec's canonical JSON plus the code
fingerprint of the reader, :mod:`hisim.lpg.result_files` and :mod:`hisim.lpg.household_result`. An edit to the reader
therefore makes every entry miss once; an edit to the sources or the workspace does not.

:meth:`LpgProfileStore.produce_household_results` is the producer of the preparation phase's
``LPG_HOUSEHOLD_RESULT``: it answers the computed households through the store and reads the shipped profiles from
their files.
"""

import contextlib
import json
import os
from typing import Any, ClassVar, Dict, Iterator, List, Sequence, Tuple, Union

from hisim import log
from hisim.caching.client import CacheClient, CacheEntry
from hisim.caching.keys import CacheKey
from hisim.caching.locations import CacheLocations
from hisim.lpg import result_files
from hisim.lpg.calcspec import LpgCalcSpec
from hisim.lpg.household_result import LpgMinuteProfile
from hisim.lpg.result_files import LpgResultReader
from hisim.lpg.sources import LocalPylpgSource, ShippedProfileRequest
from hisim.lpg.workspace import PylpgWorkspace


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

    #: Logged beside a failure of the local LoadProfileGenerator, never in place of its traceback. The predefined
    #: profile is not a degraded version of the requested household but a different one, so whoever switches to it
    #: has to know that the numbers stop being comparable (roadmap/pylpg_flakiness.md F1).
    UNREACHABLE_SOURCE_GUIDANCE: ClassVar[str] = (
        "Occupancy profile could not be obtained in USE_LOCAL_LPG mode; the underlying error follows this message.\n"
        "\n"
        "USE_LOCAL_LPG generates the profile locally with pylpg. If it cannot run here, set\n"
        "data_acquisition_mode on UtspLpgConnectorConfig to\n"
        "  USE_PREDEFINED_PROFILE - use a shipped profile; NOTE this is a DIFFERENT household\n"
        "                           and results are not comparable with computed ones."
    )

    def __init__(self, cache_locations: Union[CacheLocations, str, Sequence[str]], source: LocalPylpgSource) -> None:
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

    def results_of(self, calcspecs: Sequence[LpgCalcSpec]) -> List[LpgMinuteProfile]:
        """Return the minute profile of every calcspec, in their order: cached ones read, the others computed together.

        Equal calcspecs are looked up and computed once. For the misses the store waits until no other process
        computes them (:meth:`exclusive_access_to`) and looks them up again. What is still missing goes to the source
        in one call, is read from its result files, written to the cache and counted (:meth:`count_newly_computed`).
        Example: two processes need CHR01 and the cache is empty; the first computes it, the second waits and reads
        the first one's entry. A failure of the source is raised unchanged.

        Args:
            calcspecs: the households, in any order, duplicates allowed.

        Returns:
            List[LpgMinuteProfile]: one profile per calcspec, in the order given.
        """
        entries: Dict[LpgCalcSpec, CacheEntry] = {calcspec: self.entry_of(calcspec) for calcspec in calcspecs}
        profiles: Dict[LpgCalcSpec, LpgMinuteProfile] = {}
        for calcspec, entry in entries.items():
            if entry.exists:
                log.information(f"LPG data taken from cache. Lpg cache filepath {entry.path}")
                profiles[calcspec] = self.read_entry(entry.path)
        misses = [calcspec for calcspec, entry in entries.items() if not entry.exists]
        if misses:
            # The misses' entries all lie in the first writable cache directory, where the source computes too.
            cache_directory = os.path.dirname(entries[misses[0]].path)
            with self.exclusive_access_to(misses, cache_directory):
                for calcspec in misses:
                    entries[calcspec] = self.entry_of(calcspec)
                    if entries[calcspec].exists:
                        log.information(f"LPG data was computed by another process in the meantime. Lpg cache filepath {entries[calcspec].path}")
                        profiles[calcspec] = self.read_entry(entries[calcspec].path)
                still_missing = [calcspec for calcspec in misses if calcspec not in profiles]
                if still_missing:
                    log.information(f"LPG data is not in the cache; {len(still_missing)} profiles are computed by {self.source.NAME}.")
                    for calcspec, profile in zip(still_missing, self.computed_profiles_of(still_missing, cache_directory)):
                        self.write_entry(entries[calcspec], profile)
                        profiles[calcspec] = profile
                    self.count_newly_computed(cache_directory, still_missing)
        return [profiles[calcspec] for calcspec in calcspecs]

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

    def produce_household_results(
        cls, requests: Sequence[Union[LpgCalcSpec, ShippedProfileRequest]], simulation_parameters: Any
    ) -> List[LpgMinuteProfile]:
        """Return the minute profile of every request, in their order: the preparation phase's producer of household results.

        The calcspecs are answered together by a store on the run's cache directories (:meth:`results_of`), whose
        misses the local LoadProfileGenerator computes in working directories numbered from
        :meth:`hisim.lpg.workspace.PylpgWorkspace.default_base_index`. A shipped profile is read from its files. A
        failure of the source is raised unchanged, after :attr:`UNREACHABLE_SOURCE_GUIDANCE` was logged.

        Example: ``produce_household_results([calcspec_of_chr01, ShippedProfileRequest(...)], parameters)`` gives the
        computed CHR01 and the shipped profile, in that order.

        Args:
            requests: the households, calcspecs and shipped profiles in any order.
            simulation_parameters: the run's ``SimulationParameters``, for its cache directories.

        Returns:
            List[LpgMinuteProfile]: one profile per request, in the order given.
        """
        calcspecs = [request for request in requests if isinstance(request, LpgCalcSpec)]
        computed: Iterator[LpgMinuteProfile] = iter(())
        if calcspecs:
            store = cls(simulation_parameters.cache_locations(), LocalPylpgSource(PylpgWorkspace.default_base_index()))
            try:
                computed = iter(store.results_of(calcspecs))
            except Exception:
                # Unwrapped on purpose: the original exception and its traceback reach the caller untouched, with the
                # guidance printed beside it rather than instead of it.
                log.error(cls.UNREACHABLE_SOURCE_GUIDANCE)
                raise
        return [
            next(computed) if isinstance(request, LpgCalcSpec) else LpgResultReader.minute_profile(request.result_files)
            for request in requests
        ]

    def computed_profiles_of(self, calcspecs: Sequence[LpgCalcSpec], cache_directory: str) -> List[LpgMinuteProfile]:
        """Have the source compute the calcspecs and read their minute profiles before its working directories go.

        Args:
            calcspecs: the households the cache does not hold.
            cache_directory: the cache directory the source computes below.

        Returns:
            List[LpgMinuteProfile]: one profile per calcspec, in their order.
        """
        with self.source.result_files_of(calcspecs, cache_directory) as files_of_the_calcspecs:
            return [LpgResultReader.minute_profile(files) for files in files_of_the_calcspecs]

    def count_newly_computed(self, cache_directory: str, calcspecs: Sequence[LpgCalcSpec]) -> str:
        """Append one line per newly computed calcspec to this process's count below the cache directory.

        Each line is a JSON object with the calcspec, the source's name and the running test's id (``null`` outside
        a test), so that a workflow run of CI can list the profiles it computed. Example of a line:
        ``{"calcspec": {"household": {"name": "CHR01 Couple both at Work", ...}, ...}, "source": "LOCAL_PYLPG",
        "test": "tests/lpg/test_store.py::test_x (call)"}``.

        Args:
            cache_directory: the cache directory the profiles were computed for.
            calcspecs: the newly computed households.

        Returns:
            str: the path of the count, ``<cache>/lpg/newly_computed/<process id>.jsonl``.
        """
        directory = os.path.join(cache_directory, *self.NEWLY_COMPUTED_DIRECTORY)
        os.makedirs(directory, exist_ok=True)
        path = os.path.join(directory, f"{os.getpid()}.jsonl")
        with open(path, "a", encoding="utf-8") as count:
            for calcspec in calcspecs:
                line = {"calcspec": json.loads(calcspec.canonical_json()), "source": self.source.NAME}
                count.write(json.dumps(line) + "\n")
        return path

    @staticmethod
    def write_entry(entry: CacheEntry, profile: LpgMinuteProfile) -> None:
        """Write one minute profile into its cache entry, as a JSON object of its fields.

        The entry lands atomically, with its ``.meta`` file recording the key it was looked up under
        (:meth:`hisim.caching.CacheEntry.writing`). JSON keeps every float exact, so :meth:`read_entry` gives back the
        same values bit for bit.

        Args:
            entry: the calcspec's entry, from :meth:`entry_of`.
            profile: the calcspec's profile.
        """
        with entry.writing() as temporary_path:
            with open(temporary_path, "w", encoding="utf-8") as file:
                json.dump(vars(profile), file)
        log.information(f"Caching of LoadProfileGenerator results finished. Cache filepath is {entry.path}.")

    @staticmethod
    def read_entry(path: str) -> LpgMinuteProfile:
        """Read one minute profile from its cache entry, as :meth:`write_entry` wrote it.

        Args:
            path: the path of a validated entry.

        Returns:
            LpgMinuteProfile: the profile.

        Raises:
            TypeError: if the entry's fields are not those of :class:`LpgMinuteProfile`, or it holds no JSON object.
        """
        with open(path, encoding="utf-8") as file:
            fields = json.load(file)
        if not isinstance(fields, dict):
            raise TypeError(f"The cache entry {path} holds a {type(fields).__name__}, not the fields of one minute profile.")
        return LpgMinuteProfile(**fields)
