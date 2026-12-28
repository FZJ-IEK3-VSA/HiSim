"""Computes the households the disk cache does not hold, reads their files, and reads and writes their cache entries.

:class:`LpgProfileStore` holds what is particular to the LoadProfileGenerator's households: which source computes them,
how its files become an :class:`hisim.lpg.household_result.LpgHouseholdResult`, how a cache entry looks, and the count
of the households the source delivered in ``<cache>/lpg/newly_computed/<process id>.jsonl``. Looking an entry up, locking
it and saving it is the same for every prepared series
(:class:`hisim.preparation.disk_cache.PreparedDiskCache`).

An entry's key is a producer key (:class:`hisim.caching.keys.CacheKey`): the calcspec's canonical JSON plus the code
fingerprint of the reader, :mod:`hisim.lpg.result_files` and :mod:`hisim.lpg.household_result`. An edit to the reader
therefore makes every entry miss once; an edit to the sources or the workspace does not.
"""

import dataclasses
import json
import os
from typing import Any, ClassVar, Iterator, Sequence, Tuple, Union

from hisim import log
from hisim.caching.keys import CacheKey
from hisim.loadtypes import LpgSourceKind
from hisim.lpg import result_files
from hisim.lpg.calcspec import LpgCalcSpec
from hisim.lpg.household_result import LpgCarRecord, LpgFlexibilityEvent, LpgHouseholdResult
from hisim.lpg.result_files import LpgResultReader
from hisim.lpg.service import LpgServiceClient, PylpgServiceSource
from hisim.lpg.sources import LocalPylpgSource, LpgSource, ShippedProfileRequest
from hisim.lpg.workspace import PylpgWorkspace
from hisim.preparation.step import FailedRequest, PreparedKind


class LpgProfileStore:
    """Has a source compute households, reads their result files, and reads and writes their cache entries.

    Example::

        store = LpgProfileStore(LocalPylpgSource(base_calculation_index=1))
        [chr01] = store.results_of([calcspec_of_chr01], cache_directory)

    That computes the household and saves nothing: the disk cache saves what it is given
    (:meth:`hisim.preparation.disk_cache.PreparedDiskCache.resolve`).
    """

    #: Where below a cache directory the count of newly computed profiles is kept.
    NEWLY_COMPUTED_DIRECTORY: ClassVar[Tuple[str, ...]] = ("lpg", "newly_computed")

    #: The environment variable pytest sets to the id of the running test; recorded with every newly computed
    #: profile, so CI can name the test that computed it.
    RUNNING_TEST_VARIABLE: ClassVar[str] = "PYTEST_CURRENT_TEST"

    def __init__(self, source: LpgSource) -> None:
        """Bind the store to the source of the households.

        Args:
            source: the source of the profiles the cache does not hold.
        """
        self.source = source

    @staticmethod
    def key_of(calcspec: LpgCalcSpec) -> CacheKey:
        """Return the cache key of a calcspec's result: its canonical JSON plus the reader's code fingerprint.

        Example: two runs of CHR01 in 2021, a week at 900 s and the whole year at 60 s, have one calcspec and so
        one key; the same calcspec with another seed or another LoadProfileGenerator release has another.

        Args:
            calcspec: the household.

        Returns:
            CacheKey: the key (:meth:`hisim.caching.keys.CacheKey.for_producer` over :mod:`hisim.lpg.result_files`).
        """
        return CacheKey.for_producer(PreparedKind.LPG_HOUSEHOLD_RESULT.value, result_files, calcspec)

    @staticmethod
    def is_cached(request: Union[LpgCalcSpec, ShippedProfileRequest]) -> bool:
        """Return whether a request's result is kept in the disk cache: a computed household's is, a shipped profile's is not.

        Args:
            request: one request of the ``LPG_HOUSEHOLD_RESULT`` step.

        Returns:
            bool: ``True`` for a :class:`LpgCalcSpec`, ``False`` for a :class:`ShippedProfileRequest`.
        """
        return isinstance(request, LpgCalcSpec)

    def results_of(self, calcspecs: Sequence[LpgCalcSpec], cache_directory: str) -> Iterator[Union[LpgHouseholdResult, FailedRequest]]:
        """Have the source compute households, and yield each one's profile as soon as its files are read.

        The caller saves a profile before it asks for the next answer, so a household that fails, or a run that is
        stopped, loses none of the households computed before it. A household is counted (:meth:`count_household`) when
        the next answer is asked for, so one that could not be saved is not counted. If the count itself cannot be
        written, the run fails; the saved household stays in the cache and is never counted.

        Args:
            calcspecs: the households, each stated once.
            cache_directory: the cache directory the source computes below and the count is kept in.

        Yields:
            Union[LpgHouseholdResult, FailedRequest]: per calcspec, in the order given, its profile or its failure. A
            failure is logged at once, the first one with the source's guidance.
        """
        log.information(f"LPG data is not in the cache; {len(calcspecs)} profiles are asked of {self.source.NAME}.")
        guidance = f" {self.source.FAILURE_GUIDANCE}"
        with self.source.result_files_of(list(calcspecs), cache_directory) as answers_of_the_source:
            for calcspec, answer in zip(calcspecs, answers_of_the_source, strict=True):
                if isinstance(answer, FailedRequest):
                    log.error(f"{answer.message}{guidance}")
                    guidance = ""
                    yield answer
                else:
                    yield LpgResultReader.household_result(answer)
                    self.count_household(cache_directory, calcspec)

    @classmethod
    def produce_household_results(
        cls, requests: Sequence[Union[LpgCalcSpec, ShippedProfileRequest]], simulation_parameters: Any
    ) -> Iterator[Union[LpgHouseholdResult, FailedRequest]]:
        """Yield the minute profile of every request: the preparation phase's producer of household results.

        Households are computed together by the source of the run's parameters (:meth:`source_for`), below the cache
        directory their entries are written to; no other source steps in for a household that fails. Shipped profiles are
        read from their files.

        Args:
            requests: either households to compute or shipped profiles, never both: the disk cache holds the first and
                not the second (:meth:`is_cached`), so they come in calls of their own.
            simulation_parameters: the run's ``SimulationParameters``, for its cache directories and its source.

        Yields:
            Union[LpgHouseholdResult, FailedRequest]: per request, in the order given, its profile or its failure.

        Raises:
            ValueError: if the requests hold both.
        """
        calcspecs = [request for request in requests if isinstance(request, LpgCalcSpec)]
        shipped = [request for request in requests if isinstance(request, ShippedProfileRequest)]
        if calcspecs and shipped:
            raise ValueError("Households to compute and shipped profiles come in calls of their own.")
        for request in shipped:
            yield LpgResultReader.household_result(request.result_files)
        if calcspecs:
            store = cls(cls.source_for(simulation_parameters))
            yield from store.results_of(calcspecs, simulation_parameters.cache_locations().write_directory())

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
    def write_entry(path: str, profile: LpgHouseholdResult) -> None:
        """Write one household's result to ``path`` as a JSON object of its fields, each record in it as another one.

        JSON keeps every float exact, so :meth:`read_entry` gives back the same values bit for bit.

        Args:
            path: the temporary file the disk cache then moves into place.
            profile: the calcspec's profile.
        """
        with open(path, "w", encoding="utf-8") as file:
            json.dump(profile, file, default=vars)

    @staticmethod
    def read_entry(path: str, request: Any = None) -> LpgHouseholdResult:
        """Read one household's result from its cache entry, as :meth:`write_entry` wrote it.

        Args:
            path: the path of a validated entry.
            request: the calcspec, which the disk cache hands to every reader; not needed here.

        Returns:
            LpgHouseholdResult: the result.

        Raises:
            TypeError: if the entry's fields are not those of :class:`LpgHouseholdResult` and its records, or it holds no JSON
                object.
        """
        del request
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
