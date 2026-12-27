"""The preparation phase: runs the steps of a calculation's configurations and files their results in the store."""

import functools
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from hisim import log
from hisim.caching.keys import CacheKey
from hisim.preparation.disk_cache import PreparedDiskCache
from hisim.preparation.plan import PlannedStep, PreparationPlan
from hisim.preparation.step import CountedResult, FailedRequest, PreparationStep, PreparedKind, UnsizedConfigView
from hisim.preparation.store import PreparedSeriesStore


class PreparationError(Exception):
    """Raised after the first kind with a configuration whose requests could not be made or a request that failed.

    It lists every such configuration of the kind with its message. Example: an occupancy naming a shipped profile that
    does not exist, and the local LoadProfileGenerator failing for another household, are listed together.
    """

    def __init__(self, kind: PreparedKind, failures: Sequence[Tuple[str, str]]) -> None:
        """Builds the error.

        Args:
            kind: the kind whose producer failed.
            failures: one ``(configuration name, message)`` per configuration whose requests failed or failed request.
        """
        self.kind = kind
        self.failures: Tuple[Tuple[str, str], ...] = tuple(failures)
        listed = "; ".join(f"{name}: {message}" for name, message in self.failures)
        super().__init__(f"The preparation phase could not prepare {kind.name} for {len(self.failures)} request(s): {listed}")


class PreparationPhase:
    """Prepares the fixed input series of a calculation before sizing, in one phase, and files them in its store.

    Example::

        store = PreparedSeriesStore()
        PreparationPhase.run(configurations, simulation_parameters, store)
        store.result_for("Occupancy", PreparedKind.HOUSEHOLD_RUN_SERIES)

    Per kind, in the plan's order (:class:`hisim.preparation.plan.PreparationPlan`), the phase collects the requests of
    every configuration not yet prepared, numbers them where the kind's step numbers its requests (the seeds of the LPG
    households), computes their keys, drops duplicates and what the store already holds, and resolves the rest in one
    call: through the shared disk cache (:class:`hisim.preparation.disk_cache.PreparedDiskCache`) when the step declares
    disk caching, or directly via its producer for in-memory-only kinds. Configurations prepared by an earlier run of
    the phase with the same store are left as they are, so a simulator can prepare what a Python setup did not. Where
    requests are numbered, such a configuration is refused if its position among all configurations now gives it other
    numbers.
    """

    @classmethod
    def run(cls, configurations: Sequence[Any], simulation_parameters: Any, store: PreparedSeriesStore) -> None:
        """Run every step of the configurations not yet prepared in the store.

        Args:
            configurations: the calculation's configurations, in the order of the file's entries or the setup's list.
            simulation_parameters: the run's ``SimulationParameters``.
            store: the calculation's store, which receives the results.

        Raises:
            PreparationPlanError: if the steps cannot be planned (:class:`hisim.preparation.plan.PreparationPlan`).
            PreparationError: after the first kind with a failed request, listing every failed request of that kind; or
                for a configuration prepared earlier whose requests now get other numbers.
        """
        plan = PreparationPlan(configurations)
        for kind in plan.kinds:
            cls.prepare_kind(plan, kind, simulation_parameters, store)

    @classmethod
    def prepare_kind(
        cls,
        plan: PreparationPlan,
        kind: PreparedKind,
        simulation_parameters: Any,
        store: PreparedSeriesStore,
    ) -> None:
        """Prepare one kind: the requests, numbered where a step numbers them, the misses in one call per producer, the keys.

        A kind whose steps number their requests (``PreparationStep.number_requests``) collects the requests of every
        step of the kind, also when all were prepared earlier, because a request's number depends on its position among
        all of them. A step prepared earlier must still have the keys it got. Example: two occupancies of one household
        each, prepared in two calls, both got seed 1; handed over together, the second should have seed 2 and is
        refused. Any other kind collects the requests of the steps not yet prepared.

        Args:
            plan: the plan, for the providers of what the steps read.
            kind: the kind.
            simulation_parameters: the run's ``SimulationParameters``.
            store: the calculation's store.

        Raises:
            PreparationError: listing every configuration whose requests could not be made, raised from the first
                such error before anything is produced; listing every step prepared earlier whose keys the numbering
                changed; else listing every request of the kind that failed.
        """
        steps = plan.steps_of_kind(kind)
        numbering = any(planned.step.number_requests is not None for planned in steps)
        considered = [planned for planned in steps if numbering or not store.is_prepared(planned.configuration_name, kind)]
        requested: List[Tuple[PlannedStep, Sequence[Any]]] = []
        refused: List[Tuple[str, str]] = []
        first_refusal: Optional[Exception] = None
        for planned in considered:
            upstream = {
                read: store.prepared_results_for(plan.providers[(planned.configuration_name, read)], read)
                for read in planned.step.reads
            }
            try:
                requested.append((planned, planned.step.requests_of(UnsizedConfigView(planned.configuration, kind), simulation_parameters, upstream)))
            except Exception as error:  # pylint: disable=broad-except  # every refusal is listed, then raised together
                refused.append((planned.configuration_name, f"{type(error).__name__}: {error}"))
                first_refusal = first_refusal or error
        keys_of: List[Tuple[PlannedStep, Tuple[str, ...]]] = []
        # Per producer, by identity (a producer may be any callable, hashable or not): the step and its missing requests.
        steps_by_producer: Dict[int, PreparationStep] = {}
        cache_keys_by_digest: Dict[str, CacheKey] = {}
        missing: Dict[int, Dict[str, Tuple[str, Any]]] = {}
        changed: List[Tuple[str, str]] = []
        for planned, requests in cls.numbered(requested):
            try:
                request_cache_keys = tuple(planned.step.cache_key_of(request) for request in requests)
            except Exception as error:  # pylint: disable=broad-except  # every refusal is listed, then raised together
                refused.append((planned.configuration_name, f"{type(error).__name__}: {error}"))
                first_refusal = first_refusal or error
                continue
            keys = tuple(cache_key.digest for cache_key in request_cache_keys)
            if store.is_prepared(planned.configuration_name, kind):
                if tuple(prepared.key for prepared in store.prepared_results_for(planned.configuration_name, kind)) != keys:
                    changed.append(
                        (
                            planned.configuration_name,
                            "it was prepared earlier with other numbers than its position among all configurations gives it; "
                            "prepare every configuration of the kind in one call, in the order of the calculation",
                        )
                    )
                continue
            keys_of.append((planned, keys))
            for cache_key, request in zip(request_cache_keys, requests, strict=True):
                key = cache_key.digest
                if not store.holds(key):
                    producer_id = id(planned.step.produce_missing)
                    steps_by_producer[producer_id] = planned.step
                    cache_keys_by_digest[key] = cache_key
                    missing.setdefault(producer_id, {}).setdefault(key, (planned.configuration_name, request))
        if refused:
            raise PreparationError(kind, refused) from first_refusal
        if changed:
            raise PreparationError(kind, changed)
        failures: List[Tuple[str, FailedRequest]] = []
        for producer_id, requests_by_key in missing.items():
            step = steps_by_producer[producer_id]
            if step.uses_disk_cache:
                ordered_keys = [cache_keys_by_digest[digest] for digest in requests_by_key]
                runner: Callable[..., Iterable[Any]] = functools.partial(PreparedDiskCache.resolve, step, keys=ordered_keys)
            else:
                runner = step.produce_missing
            failures.extend(cls.produce(kind, runner, requests_by_key, simulation_parameters, store))
        if failures:
            first_error = next((failed.error for _, failed in failures if failed.error is not None), None)
            raise PreparationError(kind, [(name, failed.message) for name, failed in failures]) from first_error
        for planned, keys in keys_of:
            store.assign(planned.configuration_name, kind, keys)

    @staticmethod
    def numbered(requested: Sequence[Tuple[PlannedStep, Sequence[Any]]]) -> List[Tuple[PlannedStep, Sequence[Any]]]:
        """Hand each numbering function the requests of all its steps at once, in plan order, and return them numbered.

        Example: two occupancies of one and two computed households hand ``LpgCalcSpec.numbered`` three calcspecs and
        get them back with the seeds 1, 2 and 3; the first occupancy keeps one of them, the second two. A step without
        ``number_requests`` keeps its requests.

        Args:
            requested: each step with its requests, in plan order.

        Returns:
            Each step with its requests, numbered where its step numbers them, in the same order.

        Raises:
            ValueError: if a numbering function returns a different number of requests than it was handed.
        """
        numbered: List[List[Any]] = [list(requests) for _planned, requests in requested]
        # Per numbering function: the indices of its steps in plan order.
        indices: Dict[Callable[[Sequence[Any]], Sequence[Any]], List[int]] = {}
        for index, (planned, _requests) in enumerate(requested):
            if planned.step.number_requests is not None:
                indices.setdefault(planned.step.number_requests, []).append(index)
        for function, indices_of_the_function in indices.items():
            handed = [request for index in indices_of_the_function for request in numbered[index]]
            answered = list(function(handed))
            if len(answered) != len(handed):
                raise ValueError(f"The numbering function {function!r} returned {len(answered)} requests for the {len(handed)} it was handed.")
            remaining = iter(answered)
            for index in indices_of_the_function:
                numbered[index] = [next(remaining) for _request in numbered[index]]
        return [(planned, numbered[index]) for index, (planned, _requests) in enumerate(requested)]

    @staticmethod
    def produce(
        kind: PreparedKind,
        produce_missing: Callable[..., Iterable[Any]],
        requests_by_key: Dict[str, Tuple[str, Any]],
        simulation_parameters: Any,
        store: PreparedSeriesStore,
    ) -> List[Tuple[str, FailedRequest]]:
        """Hand the misses of one producer over in one call, file what it answers and return what failed.

        A producer answers a request it cannot compute with a ``FailedRequest`` and goes on with the others, so only
        that request's configuration is named. A producer that raises fails every request it was handed: each is listed
        with its configuration and the exception, and the error is raised from that exception.

        Args:
            kind: the kind, for the error.
            produce_missing: the producer.
            requests_by_key: per missing key, the first configuration that asked for it and the request.
            simulation_parameters: the run's ``SimulationParameters``.
            store: the calculation's store, which receives the results.

        Returns:
            One ``(configuration name, failed request)`` per request the producer answered with a ``FailedRequest``.

        Raises:
            PreparationError: if the producer raised, chained to its exception.
            ValueError: if the producer answered a different number of requests than it was handed.
        """
        keys = list(requests_by_key)
        log.information(f"Preparation phase: {kind.name}, {len(keys)} result(s) to produce.")
        try:
            answers = list(produce_missing([requests_by_key[key][1] for key in keys], simulation_parameters))
        except Exception as error:
            raise PreparationError(
                kind, [(requests_by_key[key][0], f"{type(error).__name__}: {error}") for key in keys]
            ) from error
        if len(answers) != len(keys):
            raise ValueError(f"The producer of {kind.name} answered {len(answers)} of {len(keys)} requests.")
        failures: List[Tuple[str, FailedRequest]] = []
        for key, answer in zip(keys, answers, strict=True):
            if isinstance(answer, FailedRequest):
                failures.append((requests_by_key[key][0], answer))
            else:
                store.file(key, answer.result if isinstance(answer, CountedResult) else answer)
        return failures
