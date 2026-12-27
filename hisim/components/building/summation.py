"""Adding floats in the order they come, so that a sum does not depend on the version of Python."""

from typing import Iterable


def left_associated_float_sum(values: Iterable[float]) -> float:
    """Add floats strictly left to right, like a chain of ``+`` operators does.

    The built-in ``sum`` is not the same: since Python 3.12 it uses Neumaier's compensated summation (CPython
    gh-100425), which can differ from plain addition in the last bit. For example, TABULA's wall areas
    255.95 + 38.48 + 52.92 give 347.35 as a chain, but 347.34999999999997 with ``sum``. The reference files, such as
    ``tests/goldens/building_model_parameters.json``, hold the exact values, so whatever they hold is added with this function.

    Args:
        values: The numbers, in the order they are added.

    Returns:
        Their sum; 0.0 for none.
    """
    total = 0.0
    for value in values:
        total = total + value
    return total
