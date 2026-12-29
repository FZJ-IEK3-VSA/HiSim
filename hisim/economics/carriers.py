"""Energy carriers priced at the system boundary, and the subjects their bills and revenues are booked under.

Simulation I/O uses ``loadtypes.LoadTypes`` for what flows anywhere inside the system; an `EnergyCarrier` names what is
bought or sold across the system boundary and therefore has a price entry, an emission factor and a tariff. Billing
only at carrier boundaries is what rules out double counting. `EnergyCarrier` itself is defined in
``hisim.contracts.carriers``.
"""

from __future__ import annotations

from typing import Dict, FrozenSet

# Temporary re-export for economics/test callers until hisim-economics-ports-25a0.6
# replaces EnergyCarrier with hisim.loadtypes.EnergyBalanceCarrier and deletes this module's re-export.
from hisim.contracts.carriers import EnergyCarrier

#: The carriers whose sold kilowatt hours are booked under a subject other than their own: the
#: electricity fed into the grid is priced by the ``ELECTRICITY_FEED_IN`` row and booked under that
#: subject. Every other carrier books a feed-in credit, if its contract grants one, under itself.
_REVENUE_SUBJECT_BY_CARRIER: Dict[str, str] = {
    EnergyCarrier.ELECTRICITY.value: EnergyCarrier.ELECTRICITY_FEED_IN.value,
}


def revenue_subject(carrier: str) -> str:
    """Return the timeline subject a carrier's ``FEED_IN_REVENUE`` entries are booked under.

    A subject is the name a timeline entry is booked under (a device, a carrier, or a synthetic label). The energy
    calculator books under this subject and the views read it back through `bill_subjects`, so the two cannot drift
    apart.

    Args:
        carrier: An `EnergyCarrier` or its value.

    Returns:
        The revenue subject; the carrier's own value for every carrier without a separate one.
    """
    key = carrier.value if isinstance(carrier, EnergyCarrier) else carrier
    return _REVENUE_SUBJECT_BY_CARRIER.get(key, key)


def bill_subjects(carrier: str) -> FrozenSet[str]:
    """Return every timeline subject a carrier's bill is booked under: its own and its revenue's.

    Args:
        carrier: An `EnergyCarrier` or its value.

    Returns:
        The carrier's own value and `revenue_subject` of it (one element when they coincide).
    """
    key = carrier.value if isinstance(carrier, EnergyCarrier) else carrier
    return frozenset((key, revenue_subject(key)))
