"""The sums of the building package do not depend on the version of Python."""

import pytest

from hisim.components.building.summation import left_associated_float_sum


@pytest.mark.base
def test_floats_are_added_left_to_right() -> None:
    """Fails if the sum is compensated: the three areas differ in the last bit from the built-in sum of Python 3.12."""
    areas_in_m2 = [255.95, 38.48, 52.92]
    assert left_associated_float_sum(areas_in_m2) == (255.95 + 38.48) + 52.92 == 347.35


@pytest.mark.base
def test_small_floats_beside_a_large_one_are_lost() -> None:
    """Fails if a lost part is carried along: 1e16 + 1 is 1e16 in floats, so nothing is left after subtracting 1e16."""
    assert left_associated_float_sum([1e16, 1.0, -1e16]) == 0.0


@pytest.mark.base
def test_the_sum_of_nothing_is_a_float() -> None:
    """Fails if an empty sum is the integer 0, which a record writes differently from 0.0."""
    total = left_associated_float_sum(iter(()))
    assert total == 0.0 and isinstance(total, float)
