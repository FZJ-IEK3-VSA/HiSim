"""Comparing two quantities that were calculated: when they are the same one, and when one is really larger."""

from __future__ import annotations

import math
from typing import ClassVar


class Quantities:
    """Compares sizes and powers that arithmetic may have moved in their last digit.

    A battery of 5 kWh whose capacity has faded to 82 % is simulated with 4.1 kWh, and 4.1 * 100 / 82 is 4.999999999999999
    in floating-point numbers. It is still the battery of 5 kWh: no other one is bought, and none that is larger.
    """

    #: How far two values may lie apart, as a share of the larger one, and still be the same quantity. Rounding errors are
    #: about 1e-16; two devices anybody tells apart differ by far more than a billionth.
    RELATIVE_TOLERANCE: ClassVar[float] = 1e-9

    @classmethod
    def are_equal(cls, first: float, second: float) -> bool:
        """Return whether two values are the same quantity, e.g. 8050 W and 8050.000000000001 W."""
        return math.isclose(first, second, rel_tol=cls.RELATIVE_TOLERANCE)

    @classmethod
    def exceeds(cls, *, larger: float, smaller: float) -> bool:
        """Return whether `larger` lies above `smaller` by more than a rounding error, e.g. 10 kWh above 5 kWh."""
        return larger > smaller and not cls.are_equal(larger, smaller)
