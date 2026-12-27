"""Runs the LoadProfileGenerator source for missing calcspecs, reads its files, and serialises its cache entries.

Disk-cache lookup, inter-process locking, atomic writes, duplicate removal and termination handling live once in
:class:`hisim.preparation.disk_cache.PreparedDiskCache`. :class:`LpgProfileStore` owns only what is specific to
LoadProfileGenerator households: selecting the source, running it for missing calcspecs, reading the generator's files
into :class:`hisim.lpg.household_result.LpgHouseholdResult`, reading and writing one JSON cache entry, and recording
each delivered calcspec in ``<cache>/lpg/newly_computed/<process id>.jsonl``.

An entry's key is a producer key (:class:`hisim.caching.keys.CacheKey`): the calcspec's canonical JSON plus the code
fingerprint of the reader, :mod:`hisim.lpg.result_files` and :mod:`hisim.lpg.household_result`. An edit to the reader
therefore makes every entry miss once; an edit to the sources or the workspace does not.
"""

import contextlib
import dataclasses
import functools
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
from hisim.preparation.step import CountedResult, FailedRequest


class LpgProfileStore:
    """Runs the LoadProfileGenerator source for missing calcspecs, reads its result files, and serialises entries.

    Example::

        store = LpgProfileStore(LocalPylpgSource(base_calculation_index=1))
        answers = list(store.results_of([calcspec_of_chr01], cache_directory))
    """

    #: Sentinel used to advance the computed-calcspec iterator without raising ``StopIteration`` inside a generator.
    _EXHAUSTED: ClassVar[object] = object()

    #: The artifact kind of an entry's key, and the prefix of its file name.
    ARTIFACT_KIND: ClassVar[str] = "lpg_household_result"

    #: Where below a cache directory the count of newly computed profiles is kept.
    NEWLY_COMPUTED_DIRECTORY: ClassVar[Tuple[str, ...]] = ("lpg", "newly_computed")

    #: The environment variable pytest sets to the id of the running test; recorded with every newly computed
    #: profile, so CI can name the test that computed it.
    RUNNING_TEST_VARIABLE: ClassVar[str] = "PYTEST_CURRENT_TEST"

    def __init__(self, source: LpgSource) -> None:
        """Bind the store to the source that computes missing households.

        Args:
            source: the source of the profiles not held in the cache.
        """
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

    @staticmethod
    def is_cached(request: Union[LpgCalcSpec, ShippedProfileRequest]) -> bool:
        """Return whether a request is shared through the disk cache: computed calcspecs are, shipped profiles are not.

        Args:
            request: one request of the ``LPG_HOUSEHOLD_RESULT`` step.

        Returns:
            bool: ``True`` for a :class:`LpgCalcSpec`, ``False`` for a :class:`ShippedProfileRequest`.
        """
        return isinstance(request, LpgCalcSpec)

    def results_of(self, calcspecs: Sequence[LpgCalcSpec], cache_directory: str) -> Iterator[Union[CountedResult, FailedRequest]]:
        """Have the source compute the missing calcspecs and yield each read profile with its counting callback.

        Each household is yielded as soon as its result files are read so the shared disk cache saves it atomically
        and invokes its counting callback before asking the source for the next calcspec. Duplicate removal, lookup,
        locking and atomic writes are performed by :class:`hisim.preparation.disk_cache.PreparedDiskCache`.

        Args:
            calcspecs: the distinct calcspecs missing from the disk cache.
            cache_directory: the writable cache directory the source computes below.

        Yields:
            Union[CountedResult, FailedRequest]: each household's profile paired with its counting callback, or its
            failure.
        """
        log.information(f"LPG data is not in the cache; {len(calcspecs)} profiles are asked of {self.source.NAME}.")
        failed = False
        with self.source.result_files_of(list(calcspecs), cache_directory) as answers_of_the_source:
            for calcspec, answer in zip(calcspecs, answers_of_the_source, strict=True):
                if isinstance(answer, FailedRequest):
                    failed = True
                    yield answer
                    continue
                profile = LpgResultReader.household_result(answer)
                yield CountedResult(result=profile, on_saved=functools.partial(self.count_household, calcspec=calcspec))
        if failed:
            log.error(self.source.FAILURE_GUIDANCE)

    @classmethod
    def produce_household_results(
        cls, requests: Sequence[Union[LpgCalcSpec, ShippedProfileRequest]], simulation_parameters: Any
    ) -> Iterator[Union[LpgHouseholdResult, CountedResult, FailedRequest]]:
        """Yield the minute profile of every request not in the cache, in request order.

        Calcspecs are computed together by the source selected by ``simulation_parameters`` (:meth:`source_for`) and
        yielded one by one as :class:`CountedResult` or :class:`FailedRequest`. Shipped profiles are read directly
        from their files without touching the disk cache.

        Args:
            requests: the missing households, calcspecs and/or shipped profiles in any order.
            simulation_parameters: the run's ``SimulationParameters``, for its writable cache directory and source.

        Yields:
            Union[LpgHouseholdResult, CountedResult, FailedRequest]: per request, in the order given, its profile (with
            its counting callback for a computed calcspec) or its failure.
        """
        calcspecs = [request for request in requests if isinstance(request, LpgCalcSpec)]
        if calcspecs:
            cache_directory = simulation_parameters.cache_locations().write_directory()
            store = cls(cls.source_for(simulation_parameters))
            computed = store.results_of(calcspecs, cache_directory)
            with contextlib.ExitStack() as cleanup:
                if hasattr(computed, "close"):
                    cleanup.callback(computed.close)
                for request in requests:
                    if isinstance(request, LpgCalcSpec):
                        answer = next(computed, cls._EXHAUSTED)
                        if answer is cls._EXHAUSTED:
                            return
                        assert isinstance(answer, (LpgHouseholdResult, CountedResult, FailedRequest))
                        yield answer
                    else:
                        yield LpgResultReader.household_result(request.result_files)
                # Exhaust the generator so its post-loop failure guidance runs after the last calcspec.
                for _ in computed:
                    pass
            return
        for request in requests:
            assert isinstance(request, ShippedProfileRequest)
            yield LpgResultReader.household_result(request.result_files)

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

        JSON keeps every float exact, so :meth:`read_entry` gives back the same values bit for bit. The shared disk
        cache (:class:`hisim.preparation.disk_cache.PreparedDiskCache`) supplies the temporary path and lands the entry
        and its ``.meta`` file atomically.

        Args:
            path: the temporary file path to write into.
            profile: the calcspec's profile.
        """
        with open(path, "w", encoding="utf-8") as file:
            json.dump(profile, file, default=vars)

    @staticmethod
    def read_entry(path: str, request: Any = None) -> LpgHouseholdResult:
        """Read one household's result from its cache entry, as :meth:`write_entry` wrote it.

        Args:
            path: the path of a validated entry.
            request: unused; accepted to match the shared disk cache's reader signature.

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
