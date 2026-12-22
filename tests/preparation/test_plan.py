"""Tests for the plan of the preparation phase (hisim/preparation/plan.py): order, binding, refusals."""

import dataclasses

import pytest

from hisim.preparation.plan import PlannedStep, PreparationPlan, PreparationPlanError
from hisim.preparation.step import PreparedKind
from tests.preparation.doubles import Configuration, Producer, Steps, configuration

__authors__ = "Noah Pflugradt"
__copyright__ = "Copyright 2021-2026, FZJ-IEK-3 "
__license__ = "MIT"
__version__ = "1"
__maintainer__ = "Noah Pflugradt"
__status__ = "development"


@pytest.mark.base
def test_a_kind_comes_after_the_kinds_it_reads_whatever_the_order_of_declaration() -> None:
    """Catches the order of declaration taken for the order of execution."""
    series_first = Configuration.with_steps(Steps.sums(Producer()), Steps.numbers(Producer()))
    plan = PreparationPlan([configuration(series_first, "Occupancy", 1)])
    assert plan.kinds == (PreparedKind.LPG_HOUSEHOLD_RESULT, PreparedKind.HOUSEHOLD_RUN_SERIES)


@pytest.mark.base
def test_order_of_keeps_independent_kinds_in_their_first_appearance_and_refuses_a_cycle() -> None:
    """Catches a reordering of kinds that do not depend on each other, and a cycle passed as an order."""
    lpg_first = Configuration.with_steps(Steps.numbers(Producer()), Steps.sums(Producer(), reads=()))
    series_first = Configuration.with_steps(Steps.sums(Producer(), reads=()), Steps.numbers(Producer()))
    assert PreparationPlan.order_of(PreparationPlan([configuration(lpg_first, "A")]).steps) == (PreparedKind.LPG_HOUSEHOLD_RESULT, PreparedKind.HOUSEHOLD_RUN_SERIES)
    assert PreparationPlan.order_of(PreparationPlan([configuration(series_first, "A")]).steps) == (PreparedKind.HOUSEHOLD_RUN_SERIES, PreparedKind.LPG_HOUSEHOLD_RESULT)
    cycle = Configuration.with_steps(Steps.numbers(Producer(), reads=(PreparedKind.HOUSEHOLD_RUN_SERIES,)), Steps.sums(Producer()))
    steps = [PlannedStep("A", None, step) for step in cycle.PREPARATION_STEPS]
    with pytest.raises(PreparationPlanError, match="cycle: LPG_HOUSEHOLD_RESULT, HOUSEHOLD_RUN_SERIES"):
        PreparationPlan.order_of(steps)


@pytest.mark.base
def test_a_step_reads_its_own_configuration_before_another_provider() -> None:
    """Catches two occupancies' run series bound to one occupancy's households."""
    occupancy = Configuration.with_steps(Steps.numbers(Producer()), Steps.sums(Producer()))
    plan = PreparationPlan([configuration(occupancy, "First", 1), configuration(occupancy, "Second", 2)])
    assert plan.providers == {("First", PreparedKind.LPG_HOUSEHOLD_RESULT): "First", ("Second", PreparedKind.LPG_HOUSEHOLD_RESULT): "Second"}


@pytest.mark.base
def test_provider_of_binds_the_one_other_provider_and_refuses_none_or_several() -> None:
    """Catches a reader bound to a guessed provider, or one with no provider passing silently."""
    provider = Configuration.with_steps(Steps.numbers(Producer()))
    reader = Configuration.with_steps(Steps.sums(Producer()))
    one = PreparationPlan([configuration(provider, "Household"), configuration(reader, "Car")])
    assert one.providers == {("Car", PreparedKind.LPG_HOUSEHOLD_RESULT): "Household"}
    [reading] = [planned for planned in one.steps if planned.configuration_name == "Car"]
    with pytest.raises(PreparationPlanError, match="HOUSEHOLD_RUN_SERIES of Car reads LPG_HOUSEHOLD_RESULT, which no configuration provides"):
        PreparationPlan.provider_of(reading, PreparedKind.LPG_HOUSEHOLD_RESULT, [reading])
    with pytest.raises(PreparationPlanError, match="several configurations provide: First, Second"):
        PreparationPlan([configuration(provider, "First"), configuration(provider, "Second"), configuration(reader, "Car")])


@pytest.mark.base
def test_a_reader_that_names_its_provider_is_bound_to_it_among_several_and_refused_without_it() -> None:
    """Catches a car beside one occupancy per flat bound to the first occupancy, or to its own configuration instead of the one it names."""
    provider = Configuration.with_steps(Steps.numbers(Producer()))
    naming = dataclasses.replace(Steps.sums(Producer()), provider_name_of=lambda config: f"Flat{config.numbers[0]}")
    reader = Configuration.with_steps(naming)
    flats = [configuration(provider, "Flat1"), configuration(provider, "Flat2")]
    plan = PreparationPlan([*flats, configuration(reader, "CarA", 2), configuration(reader, "CarB", 1)])
    assert plan.providers == {("CarA", PreparedKind.LPG_HOUSEHOLD_RESULT): "Flat2", ("CarB", PreparedKind.LPG_HOUSEHOLD_RESULT): "Flat1"}

    with pytest.raises(PreparationPlanError, match="of CarC reads LPG_HOUSEHOLD_RESULT of 'Flat3', which no .* provide it: Flat1, Flat2"):
        PreparationPlan([*flats, configuration(reader, "CarC", 3)])


@pytest.mark.base
def test_refuse_names_given_twice_refuses_two_configurations_of_one_name_only() -> None:
    """Catches two configurations of one name mixing their results, and one configuration of two steps refused."""
    occupancy = Configuration.with_steps(Steps.numbers(Producer()), Steps.sums(Producer()))
    PreparationPlan.refuse_names_given_twice(PreparationPlan([configuration(occupancy, "Occupancy")]).steps)
    with pytest.raises(PreparationPlanError, match=r"named \['Occupancy'\]"):
        PreparationPlan([configuration(occupancy, "Occupancy"), configuration(occupancy, "Occupancy")])


@pytest.mark.base
def test_configurations_without_steps_are_left_out_and_steps_keep_the_order_given() -> None:
    """Catches a configuration without preparation work planned, or the configurations reordered within a kind."""
    numbers = Configuration.with_steps(Steps.numbers(Producer()))
    plan = PreparationPlan([configuration(numbers, "B"), configuration(Configuration, "Battery"), configuration(numbers, "A")])
    assert [planned.configuration_name for planned in plan.steps_of_kind(PreparedKind.LPG_HOUSEHOLD_RESULT)] == ["B", "A"]
    assert plan.steps_of_kind(PreparedKind.HOUSEHOLD_RUN_SERIES) == ()
