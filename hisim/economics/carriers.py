"""Energy carriers priced at the system boundary, and the vocabularies of measured flows.

Simulation I/O uses ``loadtypes.LoadTypes`` for what flows anywhere inside the system; an `EnergyCarrier` names what is
bought or sold across the system boundary and therefore has a price entry, an emission factor and a tariff. Billing
only at carrier boundaries is what rules out double counting. `EnergyCarrier` itself is defined in
``hisim.contracts.carriers``.
"""

from __future__ import annotations

import enum
from typing import Dict, FrozenSet

# Temporary re-export for economics/test callers until hisim-economics-ports-25a0.6
# replaces EnergyCarrier with hisim.loadtypes.EnergyBalanceCarrier and deletes this module's re-export.
from hisim.contracts.carriers import EnergyCarrier


@enum.unique
class EnergyFlowRole(str, enum.Enum):
    """The role of a measured device flow in the household electricity balance.

    Example: a battery has two roles, one for charging and one for discharging. Roles carry positive magnitudes; the
    direction is the role, not the sign. `GRID_IMPORT` and `GRID_EXPORT` are the meter's flows and the only roles that
    sit at a priced carrier boundary; the others are internal device flows no bill is computed from. A flow without a
    role is not recorded.
    """

    PV_GENERATION = "PV_GENERATION"
    BATTERY_CHARGE = "BATTERY_CHARGE"
    BATTERY_DISCHARGE = "BATTERY_DISCHARGE"
    HEAT_PUMP_ELECTRICITY = "HEAT_PUMP_ELECTRICITY"
    HOUSEHOLD_ELECTRICITY = "HOUSEHOLD_ELECTRICITY"
    GRID_IMPORT = "GRID_IMPORT"
    GRID_EXPORT = "GRID_EXPORT"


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


def validate_energy_attribution(attribution: Dict[str, Dict[str, float]], context: str) -> None:
    """Refuse a per-subject energy record that carries a negative quantity.

    Every value is a magnitude whose direction is its `EnergyFlowRole`, so a negative number would silently shift the
    balance. The check runs where a record enters the system: the extraction, the annualization and the deserializer.

    Args:
        attribution: Subject -> `EnergyFlowRole` value -> kWh.
        context: What is being validated (a field or function name), for the message.

    Raises:
        ValueError: If any quantity is negative; the message names every one of them.
    """
    negative = [
        f"{subject}.{role}={value!r}"
        for subject, by_role in attribution.items()
        for role, value in by_role.items()
        if value < 0
    ]
    if negative:
        raise ValueError(
            f"{context} carries negative energy: {', '.join(sorted(negative))}. Attribution "
            "values are magnitudes and the direction is the role (a battery charges under one "
            "role and discharges under another), so a negative quantity would be drawn on the "
            "wrong side of the household balance."
        )
