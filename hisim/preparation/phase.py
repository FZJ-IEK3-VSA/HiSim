"""The preparation phase: runs the steps of a calculation's configurations and files their results in the store."""

from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from hisim import log
from hisim.preparation.plan import PlannedStep, PreparationPlan
from hisim.preparation.step import FailedRequest, PreparedKind, UnsizedConfigView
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
    every configuration not yet prepared, computes their keys, drops duplicates and what the store already holds, and
    hands the rest to the kind's producer in one call. A producer caches what it computes itself, the LPG store for one
    (``hisim.lpg.store``); the phase keeps the results in memory. Configurations prepared by an earlier run of the
    phase with the same store are left as they are, so a simulator can prepare what a Python setup did not.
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
            PreparationError: after the first kind with a failed request, listing every failed request of that kind.
        """
        plan = PreparationPlan(configurations)
        for kind in plan.kinds:
            pending = [planned for planned in plan.steps_of_kind(kind) if not store.is_prepared(planned.configuration_name, kind)]
            if pending:
                cls.prepare_kind(plan, kind, pending, simulation_parameters, store)

    @classmethod
    def prepare_kind(
        cls,
        plan: PreparationPlan,
        kind: PreparedKind,
        pending: Sequence[PlannedStep],
        simulation_parameters: Any,
        store: PreparedSeriesStore,
    ) -> None:
        """Prepare one kind for the configurations given: their requests, the misses in one call per producer, the keys.

        Args:
            plan: the plan, for the providers of what the steps read.
            kind: the kind.
            pending: the steps of the kind not yet prepared, in the order of their configurations.
            simulation_parameters: the run's ``SimulationParameters``.
            store: the calculation's store.

        Raises:
            PreparationError: listing every configuration whose requests could not be made, raised from the first
                such error before anything is produced; else listing every request of the kind that failed.
        """
        keys_of: List[Tuple[PlannedStep, Tuple[str, ...]]] = []
        refused: List[Tuple[str, str]] = []
        first_refusal: Optional[Exception] = None
        # Per producer, by identity (a producer may be any callable, hashable or not): the missing keys and requests.
        producers: Dict[int, Callable[..., Sequence[Any]]] = {}
        missing: Dict[int, Dict[str, Tuple[str, Any]]] = {}
        for planned in pending:
            upstream = {
                read: store.prepared_results_for(plan.providers[(planned.configuration_name, read)], read)
                for read in planned.step.reads
            }
            try:
                requests = planned.step.requests_of(UnsizedConfigView(planned.configuration, kind), simulation_parameters, upstream)
                keys = tuple(planned.step.key_of(request) for request in requests)
            except Exception as error:  # pylint: disable=broad-except  # every refusal is listed, then raised together
                refused.append((planned.configuration_name, f"{type(error).__name__}: {error}"))
                first_refusal = first_refusal or error
                continue
            keys_of.append((planned, keys))
            for key, request in zip(keys, requests):
                if not store.holds(key):
                    producers[id(planned.step.produce_missing)] = planned.step.produce_missing
                    missing.setdefault(id(planned.step.produce_missing), {}).setdefault(key, (planned.configuration_name, request))
        if refused:
            raise PreparationError(kind, refused) from first_refusal
        failures: List[Tuple[str, FailedRequest]] = []
        for producer_id, requests_by_key in missing.items():
            failures.extend(cls.produce(kind, producers[producer_id], requests_by_key, simulation_parameters, store))
        if failures:
            first_error = next((failed.error for _, failed in failures if failed.error is not None), None)
            raise PreparationError(kind, [(name, failed.message) for name, failed in failures]) from first_error
        for planned, keys in keys_of:
            store.assign(planned.configuration_name, kind, keys)

    @staticmethod
    def produce(
        kind: PreparedKind,
        produce_missing: Callable[..., Sequence[Any]],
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
        for key, answer in zip(keys, answers):
            if isinstance(answer, FailedRequest):
                failures.append((requests_by_key[key][0], answer))
            else:
                store.file(key, answer)
        return failures
