"""Tests for the preparation phase (hisim/preparation/phase.py): batches, duplicates, upstream results, failures."""

import dataclasses
from typing import Any, List, Sequence

import pytest

from hisim.preparation.phase import PreparationError, PreparationPhase
from hisim.preparation.step import FailedRequest, PreparedKind
from hisim.preparation.store import PreparedSeriesStore
from tests.preparation.doubles import Configuration, NumberRequest, Producer, Steps, configuration, numbers_of

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"


@pytest.mark.base
def test_the_misses_of_a_kind_are_produced_in_one_call_and_equal_requests_once() -> None:
    """Catches one producer call per configuration, which would make the PreparedKind.LPG_HOUSEHOLD_RESULT wait per household, or a duplicate computed twice."""
    numbers = Producer()
    sums = Producer()
    occupancy = Configuration.with_steps(Steps.numbers(numbers), Steps.sums(sums))
    store = PreparedSeriesStore()
    PreparationPhase.run([configuration(occupancy, "First", 1, 2), configuration(occupancy, "Second", 2)], None, store)
    assert numbers.calls == [[1, 2]]
    assert store.results_for("First", PreparedKind.LPG_HOUSEHOLD_RESULT) == (10, 20)
    assert store.results_for("Second", PreparedKind.LPG_HOUSEHOLD_RESULT) == (20,)
    assert sums.calls == [[30, 20]], "each run series reads its own configuration's results"
    assert store.result_for("First", PreparedKind.HOUSEHOLD_RUN_SERIES) == 300 and store.result_for("Second", PreparedKind.HOUSEHOLD_RUN_SERIES) == 200


@pytest.mark.base
def test_a_second_run_prepares_only_what_is_not_prepared_yet() -> None:
    """Catches a simulator that recomputes what a Python setup prepared, or skips what it did not."""
    numbers = Producer()
    occupancy = Configuration.with_steps(Steps.numbers(numbers))
    store = PreparedSeriesStore()
    first = configuration(occupancy, "First", 1)
    PreparationPhase.run([first], None, store)
    PreparationPhase.run([first, configuration(occupancy, "Second", 1, 3)], None, store)
    assert numbers.calls == [[1], [3]], "the key of 1 is held already; only 3 is new"
    assert store.results_for("Second", PreparedKind.LPG_HOUSEHOLD_RESULT) == (10, 30)


@pytest.mark.base
def test_every_failed_request_of_a_kind_is_listed_in_one_error_and_nothing_is_assigned() -> None:
    """Catches the phase stopping at the first failure, a later kind run after a failure, or a failed kind half assigned."""
    failure = RuntimeError("no generator")
    sums = Producer()
    occupancy = Configuration.with_steps(Steps.numbers(Producer(failing=(2, 3), error=failure)), Steps.sums(sums))
    store = PreparedSeriesStore()
    with pytest.raises(PreparationError) as raised:
        PreparationPhase.run([configuration(occupancy, "First", 1, 2), configuration(occupancy, "Second", 3)], None, store)
    assert raised.value.kind is PreparedKind.LPG_HOUSEHOLD_RESULT
    assert raised.value.failures == (("First", "2 failed"), ("Second", "3 failed"))
    assert raised.value.__cause__ is failure
    assert not store.is_prepared("First", PreparedKind.LPG_HOUSEHOLD_RESULT) and sums.calls == []


@pytest.mark.base
def test_produce_files_the_answers_and_lists_the_failures_and_a_raising_producer_fails_every_request() -> None:
    """Catches a producer's exception escaping without naming the configurations, or answers filed under the wrong key."""
    store = PreparedSeriesStore()
    failures = PreparationPhase.produce(
        PreparedKind.LPG_HOUSEHOLD_RESULT, Producer(failing=(2,)), {"k1": ("First", NumberRequest(1)), "k2": ("Second", NumberRequest(2))}, None, store
    )
    assert failures == [("Second", FailedRequest("2 failed"))]
    assert store.holds("k1") and not store.holds("k2")

    def unreachable(requests: Sequence[NumberRequest], simulation_parameters: Any) -> List[Any]:
        raise RuntimeError("no generator")

    with pytest.raises(PreparationError, match="First: RuntimeError: no generator; Second: RuntimeError: no generator") as raised:
        PreparationPhase.produce(PreparedKind.LPG_HOUSEHOLD_RESULT, unreachable, {"k1": ("First", NumberRequest(1)), "k2": ("Second", NumberRequest(2))}, None, store)
    assert isinstance(raised.value.__cause__, RuntimeError)

    def short(requests: Sequence[NumberRequest], simulation_parameters: Any) -> List[Any]:
        del requests, simulation_parameters
        return []

    with pytest.raises(ValueError, match="answered 0 of 1 requests"):
        PreparationPhase.produce(PreparedKind.LPG_HOUSEHOLD_RESULT, short, {"k1": ("First", NumberRequest(1))}, None, store)


@pytest.mark.base
def test_every_configuration_whose_requests_fail_is_listed_before_anything_is_produced() -> None:
    """Catches the phase stopping at the first configuration it cannot ask, or producing the others' requests meanwhile.

    Example: an occupancy naming a shipped profile that does not exist raises in its request; a second such
    occupancy is listed with it, and the producer is not called.
    """

    def refuse_three(config: Any, simulation_parameters: Any, upstream: Any) -> List[NumberRequest]:
        if 3 in config.numbers:
            raise KeyError(f"no profile {config.component_id.name}")
        return numbers_of(config, simulation_parameters, upstream)

    producer = Producer()
    step = dataclasses.replace(Steps.numbers(producer), requests_of=refuse_three)
    occupancy = Configuration.with_steps(step)
    configurations = [configuration(occupancy, "First", 3), configuration(occupancy, "Second", 1), configuration(occupancy, "Third", 3)]
    with pytest.raises(PreparationError) as raised:
        PreparationPhase.run(configurations, None, PreparedSeriesStore())
    assert raised.value.failures == (("First", "KeyError: 'no profile First'"), ("Third", "KeyError: 'no profile Third'"))
    assert isinstance(raised.value.__cause__, KeyError) and "First" in str(raised.value.__cause__)
    assert producer.calls == []
