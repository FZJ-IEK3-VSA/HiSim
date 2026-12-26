"""Energy carriers priced at the system boundary.

Simulation I/O uses ``loadtypes.LoadTypes`` for what flows anywhere inside the system; an `EnergyCarrier` names what is
bought or sold across the system boundary and therefore has a price entry, an emission factor and a tariff. Billing
only at carrier boundaries is what rules out double counting.
"""

from __future__ import annotations

import enum


@enum.unique
class EnergyCarrier(str, enum.Enum):
    """Carriers priced at the system boundary, one per key of the country price files.

    Adding a carrier means adding price entries for every shipped country; ``LPG`` has one only where a price was found,
    and a run that bills it elsewhere fails. Members are `str`-valued, so they serialize
    to their names and work directly as data-file keys. ``ELECTRICITY_FEED_IN`` is not a purchased commodity: its
    "working price" is the feed-in remuneration, so exported electricity is priced by the same lookup as imported
    electricity with its own rate. Every carrier is billed per kWh; a price entry quoted per liter or per ton (its
    ``quantity_unit``) is divided by the carrier's heating value when the database resolves it.
    """

    ELECTRICITY = "ELECTRICITY"
    ELECTRICITY_FEED_IN = "ELECTRICITY_FEED_IN"
    NATURAL_GAS = "NATURAL_GAS"
    HEATING_OIL = "HEATING_OIL"
    PELLETS = "PELLETS"
    WOOD_CHIPS = "WOOD_CHIPS"
    DISTRICT_HEATING = "DISTRICT_HEATING"
    HYDROGEN = "HYDROGEN"
    LPG = "LPG"
    DIESEL = "DIESEL"
