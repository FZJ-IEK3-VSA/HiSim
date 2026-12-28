"""Tests for the preparation phase (hisim/preparation/phase.py): batches, duplicates, upstream results, failures."""

import dataclasses
import pathlib
from typing import Any, List, Sequence

import pytest

from hisim.preparation.phase import PreparationError, PreparationPhase
from hisim.preparation.plan import PlannedStep
from hisim.preparation.step import FailedRequest, PreparedKind
from hisim.preparation.store import PreparedSeriesStore
from tests.preparation.doubles import Configuration, NumberRequest, Producer, Steps, configuration, numbers_of, parameters_with_cache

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
    requests = {"k1": ("First", NumberRequest(1)), "k2": ("Second", NumberRequest(2))}
    failures = PreparationPhase.produce(Steps.numbers(Producer(failing=(2,))), requests, None, store)
    assert failures == [("Second", FailedRequest("2 failed"))]
    assert store.holds("k1") and not store.holds("k2")

    def unreachable(requests: Sequence[NumberRequest], simulation_parameters: Any) -> List[Any]:
        raise RuntimeError("no generator")

    with pytest.raises(PreparationError, match="First: RuntimeError: no generator; Second: RuntimeError: no generator") as raised:
        PreparationPhase.produce(dataclasses.replace(Steps.numbers(Producer()), produce_missing=unreachable), requests, None, store)
    assert isinstance(raised.value.__cause__, RuntimeError)

    def short(requests: Sequence[NumberRequest], simulation_parameters: Any) -> List[Any]:
        del requests, simulation_parameters
        return []

    with pytest.raises(PreparationError, match=r"First: ValueError: The producer of LPG_HOUSEHOLD_RESULT gave fewer answers than the 2 request\(s\) it got"):
        PreparationPhase.produce(dataclasses.replace(Steps.numbers(Producer()), produce_missing=short), requests, None, store)


@pytest.mark.base
def test_two_steps_that_share_a_producer_each_keep_their_own_declaration(tmp_path: pathlib.Path) -> None:
    """Catches the requests of one configuration class answered with the step of another, here filed on disk by a step that keeps nothing there."""
    producer = Producer()
    in_memory = Steps.numbers(producer)
    on_disk = Steps.numbers_on_disk(producer)
    configurations = [
        configuration(Configuration.with_steps(on_disk), "OnDisk", 1),
        configuration(Configuration.with_steps(in_memory), "InMemory", 2),
    ]
    store = PreparedSeriesStore()
    PreparationPhase.run(configurations, parameters_with_cache(tmp_path), store)

    assert store.results_for("OnDisk", in_memory.kind) == (10,) and store.results_for("InMemory", in_memory.kind) == (20,)
    assert [path.read_text(encoding="utf-8") for path in tmp_path.glob("*.cache")] == ["10"]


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


class Numbering:
    """The numbering functions of the doubles.

    They are class methods like ``LpgCalcSpec.numbered``: every access gives a new bound method, equal to the others but
    not the same object, so two configuration classes naming one function must still be counted through together.
    """

    @classmethod
    def positions(cls, requests: Sequence[NumberRequest]) -> List[NumberRequest]:
        """Return each request with its number raised by 100 times its position, counted from 1."""
        return [NumberRequest(request.number + 100 * position) for position, request in enumerate(requests, start=1)]

    @classmethod
    def dropping(cls, requests: Sequence[NumberRequest]) -> List[NumberRequest]:
        """Return one request fewer than handed: a broken numbering function."""
        return list(requests)[1:]


@pytest.mark.base
def test_a_numbering_step_numbers_the_requests_of_every_configuration_in_plan_order() -> None:
    """Catches the numbering done per configuration, out of plan order, or after the keys were computed."""
    producer = Producer()
    numbered = Configuration.with_steps(dataclasses.replace(Steps.numbers(producer), number_requests=Numbering.positions))
    store = PreparedSeriesStore()

    PreparationPhase.run([configuration(numbered, "First", 1, 2), configuration(numbered, "Second", 3)], None, store)

    assert producer.calls == [[101, 202, 303]]
    assert store.results_for("Second", PreparedKind.LPG_HOUSEHOLD_RESULT) == (3030,)


@pytest.mark.base
def test_a_configuration_prepared_alone_before_refuses_numbers_that_its_position_changes() -> None:
    """Catches a configuration keeping the numbers of an earlier preparation that no longer match its position."""
    numbered = Configuration.with_steps(dataclasses.replace(Steps.numbers(Producer()), number_requests=Numbering.positions))
    first, second = configuration(numbered, "First", 1), configuration(numbered, "Second", 2)
    store = PreparedSeriesStore()
    PreparationPhase.run([second], None, store)
    PreparationPhase.run([second], None, store)

    with pytest.raises(PreparationError, match="Second.*prepared earlier with other numbers"):
        PreparationPhase.run([first, second], None, store)


@pytest.mark.base
def test_configurations_prepared_in_separate_calls_are_refused_when_the_whole_calculation_is_prepared() -> None:
    """Catches two configurations prepared one by one both keeping the number 1, so that two equal households get one profile.

    A Python setup calls ``Simulator.prepare_series`` once per occupancy; the simulator then hands the phase all of
    them before the run, when none is left to prepare.
    """
    numbered = Configuration.with_steps(dataclasses.replace(Steps.numbers(Producer()), number_requests=Numbering.positions))
    first, second = configuration(numbered, "First", 1), configuration(numbered, "Second", 1)
    store = PreparedSeriesStore()
    PreparationPhase.run([first], None, store)
    PreparationPhase.run([second], None, store)

    with pytest.raises(PreparationError, match="Second.*prepared earlier with other numbers"):
        PreparationPhase.run([first, second], None, store)


@pytest.mark.base
def test_numbered_hands_each_function_all_its_requests_and_refuses_a_count_it_changes() -> None:
    """Catches a numbering function called per step, steps without one numbered, or a lost request passing unnoticed."""
    plan_steps = [
        (planned_step(Numbering.positions, "First"), [NumberRequest(1), NumberRequest(2)]),
        (planned_step(None, "Plain"), [NumberRequest(5)]),
        (planned_step(Numbering.positions, "Second"), [NumberRequest(3)]),
    ]

    numbered = PreparationPhase.numbered(plan_steps)

    assert [requests for _planned, requests in numbered] == [[NumberRequest(101), NumberRequest(202)], [NumberRequest(5)], [NumberRequest(303)]]
    with pytest.raises(ValueError, match="returned 0 requests for the 1"):
        PreparationPhase.numbered([(planned_step(Numbering.dropping, "First"), [NumberRequest(1)])])


def planned_step(number_requests: Any, name: str) -> PlannedStep:
    """Return a planned step of the numbers double with a numbering function, or none."""
    step = dataclasses.replace(Steps.numbers(Producer()), number_requests=number_requests)
    return PlannedStep(configuration_name=name, configuration=configuration(Configuration.with_steps(step), name), step=step)
