"""Energy carriers priced at the system boundary.

Simulation I/O uses ``loadtypes.LoadTypes`` for what flows anywhere inside the system; an `EnergyCarrier` names what is
bought or sold across the system boundary and therefore has a price entry, an emission factor and a tariff. Billing
only at carrier boundaries is what rules out double counting.
"""

from __future__ import annotations

import enum
from types import MappingProxyType
from typing import ClassVar, Mapping, Tuple

from hisim.loadtypes import EnergyBalanceCarrier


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


class PricedCarriers:
    """What the carriers a meter counts are bought as.

    The energy balance names a carrier by its physics, the price files by the purchase. For example, a gas boiler burns
    ``NATURAL_GAS`` in the balance, which the house buys as natural gas from the network or as LPG in a tank. Every other
    list of these carriers follows from this table: which carriers a meter counts
    (``EnergyPort.METERED_CARRIERS`` in ``hisim/contracts/energy_ports.py``), which load type a priced fuel is
    (``CostDatabase.FUEL_LOAD_TYPES``) and at which ports a priced carrier is taken (``HeatCostAttribution.balance_carriers``).
    """

    #: Every carrier a meter counts -> the carriers it can be bought as, the usual one first (read-only).
    BY_BALANCE_CARRIER: ClassVar[Mapping[EnergyBalanceCarrier, Tuple[EnergyCarrier, ...]]] = MappingProxyType(
        {
            EnergyBalanceCarrier.ELECTRICITY: (EnergyCarrier.ELECTRICITY,),
            EnergyBalanceCarrier.NATURAL_GAS: (EnergyCarrier.NATURAL_GAS, EnergyCarrier.LPG),
            EnergyBalanceCarrier.HEATING_OIL: (EnergyCarrier.HEATING_OIL,),
            EnergyBalanceCarrier.PELLETS: (EnergyCarrier.PELLETS,),
            EnergyBalanceCarrier.WOOD_CHIPS: (EnergyCarrier.WOOD_CHIPS,),
            EnergyBalanceCarrier.HYDROGEN: (EnergyCarrier.HYDROGEN,),
            EnergyBalanceCarrier.DIESEL: (EnergyCarrier.DIESEL,),
            EnergyBalanceCarrier.DISTRICT_HEAT: (EnergyCarrier.DISTRICT_HEATING,),
        }
    )
