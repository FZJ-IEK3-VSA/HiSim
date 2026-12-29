"""Two calculated quantities are the same up to a rounding error, and one is larger only beyond it."""

import pytest

from hisim.economics.quantities import Quantities

pytestmark = pytest.mark.base


@pytest.mark.parametrize(
    "first, second, are_equal",
    [(5.0, 4.999999999999999, True), (8050.0, 8050.000000000001, True), (5.0, 5.0001, False), (0.0, 0.0, True), (0.0, 1e-6, False)],
    ids=["a faded capacity read back", "a power from a capacity", "half a Wh more", "nothing twice", "something after nothing"],
)
def test_two_quantities_are_equal_up_to_a_rounding_error(first: float, second: float, are_equal: bool) -> None:
    """A billionth of the larger value is a rounding error, and what any two devices differ by is not."""
    assert Quantities.are_equal(first, second) is are_equal
    assert Quantities.are_equal(second, first) is are_equal


@pytest.mark.parametrize(
    "larger, smaller, exceeds", [(10.0, 5.0, True), (5.0, 10.0, False), (5.0, 4.999999999999999, False), (5.0, 5.0, False), (5.0, 0.0, True)],
)
def test_a_quantity_exceeds_another_only_beyond_a_rounding_error(larger: float, smaller: float, exceeds: bool) -> None:
    """5 kWh are no larger battery than 4.999999999999999 kWh."""
    assert Quantities.exceeds(larger=larger, smaller=smaller) is exceeds
