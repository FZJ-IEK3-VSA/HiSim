"""The store of LoadProfileGenerator household results: one cache entry per calcspec, the misses computed together.

:meth:`LpgProfileStore.results_of` answers a batch of calcspecs (:class:`hisim.lpg.calcspec.LpgCalcSpec`) with one
household result each (:class:`hisim.lpg.household_result.LpgHouseholdResult`). It removes duplicates, reads the cache
hits, hands every miss to the source at once, reads the misses' result files, writes them to the cache and counts
them in ``<cache>/lpg/newly_computed/<process id>.jsonl``.

An entry's key is the producer key of the cache service spec (``roadmap/cache_service_spec.md`` §3): the calcspec's
canonical JSON plus the code fingerprint of the reader, :mod:`hisim.lpg.result_files` and
:mod:`hisim.lpg.household_result` (``roadmap/preparation_phase_spec.md``, D16). An edit to the reader therefore makes
every entry miss once; an edit to the sources or the workspace does not.

:meth:`LpgProfileStore.produce_household_results` is the producer of the preparation phase's
``LPG_HOUSEHOLD_RESULT`` (``roadmap/preparation_phase_spec.md`` §4.7): it answers the computed households through the
store and reads the shipped profiles from their files.
"""

import dataclasses
import json
import os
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

    def results_of(self, calcspecs: Sequence[LpgCalcSpec]) -> List[LpgHouseholdResult]:
        """Return the minute profile of every calcspec, in their order: cached ones read, the others computed together.

        Equal calcspecs are looked up and computed once. The misses go to the source in one call, are read from
        their result files and written to the cache; those the source newly computed are counted
        (:meth:`count_newly_computed`). A failure of the source is raised unchanged.

        Args:
            calcspecs: the households, in any order, duplicates allowed.

        Returns:
            List[LpgHouseholdResult]: one profile per calcspec, in the order given.
        """
        entries: Dict[LpgCalcSpec, CacheEntry] = {calcspec: self.entry_of(calcspec) for calcspec in calcspecs}
        profiles: Dict[LpgCalcSpec, LpgHouseholdResult] = {}
        for calcspec, entry in entries.items():
            if entry.exists:
                log.information(f"LPG data taken from cache. Lpg cache filepath {entry.path}")
                profiles[calcspec] = self.read_entry(entry.path)
        misses = [calcspec for calcspec, entry in entries.items() if not entry.exists]
        if misses:
            log.information(f"LPG data is not in the cache; {len(misses)} profiles are computed by {self.source.NAME}.")
            # The misses' entries all lie in the first writable cache directory, where the source computes too.
            cache_directory = os.path.dirname(entries[misses[0]].path)
            try:
                computed = self.computed_profiles_of(misses, cache_directory)
            finally:
                # Also when the batch failed: what was computed for it was computed.
                self.count_newly_computed(cache_directory, self.source.newly_computed)
            for calcspec, profile in zip(misses, computed):
                self.write_entry(entries[calcspec], profile)
                profiles[calcspec] = profile
        return [profiles[calcspec] for calcspec in calcspecs]

    @classmethod
    def produce_household_results(
        cls, requests: Sequence[Union[LpgCalcSpec, ShippedProfileRequest]], simulation_parameters: Any
    ) -> List[LpgHouseholdResult]:
        """Return the minute profile of every request, in their order: the preparation phase's producer of household results.

        The calcspecs are answered together by a store on the run's cache directories (:meth:`results_of`), whose
        misses the source of the run's parameters computes (:meth:`source_for`). A shipped profile is read from its files.
        A failure of the source is raised unchanged, after its ``FAILURE_GUIDANCE`` was logged; no other source steps in.

        Example: ``produce_household_results([calcspec_of_chr01, ShippedProfileRequest(...)], parameters)`` gives the
        computed CHR01 and the shipped profile, in that order.

        Args:
            requests: the households, calcspecs and shipped profiles in any order.
            simulation_parameters: the run's ``SimulationParameters``, for its cache directories and its source.

        Returns:
            List[LpgHouseholdResult]: one profile per request, in the order given.
        """
        calcspecs = [request for request in requests if isinstance(request, LpgCalcSpec)]
        computed: Iterator[LpgHouseholdResult] = iter(())
        if calcspecs:
            store = cls(simulation_parameters.cache_locations(), cls.source_for(simulation_parameters))
            try:
                computed = iter(store.results_of(calcspecs))
            except Exception:
                # Unwrapped on purpose: the original exception and its traceback reach the caller untouched, with the
                # guidance printed beside it rather than instead of it.
                log.error(store.source.FAILURE_GUIDANCE)
                raise
        return [
            next(computed) if isinstance(request, LpgCalcSpec) else LpgResultReader.household_result(request.result_files)
            for request in requests
        ]

    @staticmethod
    def source_for(simulation_parameters: Any) -> LpgSource:
        """Return the source that computes a run's households, as ``SimulationParameters.lpg_source`` says (D9).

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

    def computed_profiles_of(self, calcspecs: Sequence[LpgCalcSpec], cache_directory: str) -> List[LpgHouseholdResult]:
        """Have the source compute the calcspecs, reading each one's minute profile before the source goes on to the next.

        Args:
            calcspecs: the households the cache does not hold.
            cache_directory: the cache directory the source computes below.

        Returns:
            List[LpgHouseholdResult]: one profile per calcspec, in their order.
        """
        with self.source.result_files_of(calcspecs, cache_directory) as files_of_the_calcspecs:
            return [LpgResultReader.household_result(files) for files in files_of_the_calcspecs]

    def count_newly_computed(self, cache_directory: str, calcspecs: Sequence[LpgCalcSpec]) -> str:
        """Append one line per newly computed calcspec to this process's count below the cache directory.

        Each line is a JSON object with the calcspec and the source's name. CI collects the files per job and caps
        the profiles a workflow run computes (``roadmap/preparation_phase_spec.md``, D6 and D18). Example of a line:
        ``{"calcspec": {"household": {"name": "CHR01 Couple both at Work", ...}, ...}, "source": "LOCAL_PYLPG"}``.

        Args:
            cache_directory: the cache directory the profiles were computed for.
            calcspecs: the newly computed households; without any, nothing is written.

        Returns:
            str: the path of the count, ``<cache>/lpg/newly_computed/<process id>.jsonl``.
        """
        directory = os.path.join(cache_directory, *self.NEWLY_COMPUTED_DIRECTORY)
        path = os.path.join(directory, f"{os.getpid()}.jsonl")
        if not calcspecs:
            return path
        os.makedirs(directory, exist_ok=True)
        with open(path, "a", encoding="utf-8") as count:
            for calcspec in calcspecs:
                line = {"calcspec": json.loads(calcspec.canonical_json()), "source": self.source.NAME}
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
