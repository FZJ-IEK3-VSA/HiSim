"""The store of LoadProfileGenerator household results: one cache entry per calcspec, the misses computed together.

:meth:`LpgProfileStore.results_of` answers a batch of calcspecs (:class:`hisim.lpg.calcspec.LpgCalcSpec`) with one
minute profile each (:class:`hisim.lpg.household_result.LpgMinuteProfile`). It removes duplicates, reads the cache
hits, hands every miss to the source at once, reads the misses' result files, writes them to the cache and counts
them in ``<cache>/lpg/newly_computed/<process id>.jsonl``.

An entry's key is the producer key of the cache service spec (``roadmap/cache_service_spec.md`` §3): the calcspec's
canonical JSON plus the code fingerprint of the reader, :mod:`hisim.lpg.result_files` and
:mod:`hisim.lpg.household_result` (``roadmap/preparation_phase_spec.md``, D16). An edit to the reader therefore makes
every entry miss once; an edit to the sources or the workspace does not.
"""

import json
import os
from typing import ClassVar, Dict, List, Sequence, Tuple, Union

from hisim import log
from hisim.caching.client import CacheClient, CacheEntry
from hisim.caching.keys import CacheKey
from hisim.caching.locations import CacheLocations
from hisim.lpg import result_files
from hisim.lpg.calcspec import LpgCalcSpec
from hisim.lpg.household_result import LpgMinuteProfile
from hisim.lpg.result_files import LpgResultReader
from hisim.lpg.sources import LocalPylpgSource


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

    #: The environment variable pytest sets to the id of the running test; recorded with every newly computed
    #: profile, so CI can name the test that computed it.
    RUNNING_TEST_VARIABLE: ClassVar[str] = "PYTEST_CURRENT_TEST"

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

        Equal calcspecs are looked up and computed once. The misses go to the source in one call, are read from
        their result files, written to the cache and counted (:meth:`count_newly_computed`). A failure of the source
        is raised unchanged.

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
            log.information(f"LPG data is not in the cache; {len(misses)} profiles are computed by {self.source.NAME}.")
            # The misses' entries all lie in the first writable cache directory, where the source computes too.
            cache_directory = os.path.dirname(entries[misses[0]].path)
            for calcspec, profile in zip(misses, self.computed_profiles_of(misses, cache_directory)):
                self.write_entry(entries[calcspec], profile)
                profiles[calcspec] = profile
            self.count_newly_computed(cache_directory, misses)
        return [profiles[calcspec] for calcspec in calcspecs]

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
        a test). CI collects the files and caps the profiles a workflow run computes
        (``roadmap/preparation_phase_spec.md``, D6 and D18). Example of a line:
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
        test = os.environ.get(self.RUNNING_TEST_VARIABLE)
        with open(path, "a", encoding="utf-8") as count:
            for calcspec in calcspecs:
                line = {"calcspec": json.loads(calcspec.canonical_json()), "source": self.source.NAME, "test": test}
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
