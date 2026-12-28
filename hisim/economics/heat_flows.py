"""The heat a run delivered, read as queries over the energy balance's port record.

The levelized cost of heat divides by the heat the house received, not by what a generator produced. That is the
space heat the rooms' heating inputs received plus the domestic hot water the taps drew. Both are read from the
declared ports the energy balance computed: no component is named here, so a new heat generator or hot-water vessel
counts as soon as it declares its ports.
"""

from __future__ import annotations

from typing import Dict, FrozenSet, Mapping, Optional, Tuple, Union

from hisim import loadtypes as lt
from hisim.contracts.port_energies import AnnualPortEnergies, PortEnergies, PortEnergy


class HeatFlowRules:
    """Carriers and roles that identify heat subjects and delivered house heat."""

    #: The carriers whose ports are heat a component produces or stores for space heating or hot water.
    ROOM_HEAT_CARRIER: lt.EnergyBalanceCarrier = lt.EnergyBalanceCarrier.SPACE_HEATING_HEAT
    HOT_WATER_CARRIER: lt.EnergyBalanceCarrier = lt.EnergyBalanceCarrier.DOMESTIC_HOT_WATER_HEAT
    HEAT_CARRIERS: Tuple[lt.EnergyBalanceCarrier, ...] = (ROOM_HEAT_CARRIER, HOT_WATER_CARRIER)

    #: The roles a port has when its component makes or stores heat, rather than consuming it.
    HEAT_PRODUCING_ROLES: Tuple[lt.EnergyRole, ...] = (lt.EnergyRole.PRODUCTION, lt.EnergyRole.STORED_CHANGE)


def heat_subjects(port_energies: Union[PortEnergies, AnnualPortEnergies]) -> FrozenSet[str]:
    """Return the names of the components that make, store or supply heat in the run.

    A component is a heat subject when it declares a port that produces or stores a heat carrier, or when it tags
    a fluid loop that carries heat. The declarations count, not the energy: a heat pump that never ran is still a
    heat subject, and a distribution system outside ``PARALLEL`` counts through its loop tag although the balance
    books no heat on it.

    Args:
        port_energies: The run's port, loop-tag and meter record, over the simulated period or per year.

    Returns:
        The heat subjects' component names.
    """
    subjects = {
        port.subject
        for port in port_energies.ports
        if port.carrier in HeatFlowRules.HEAT_CARRIERS and port.role in HeatFlowRules.HEAT_PRODUCING_ROLES
    }
    subjects.update(tag.subject for tag in port_energies.loop_tags if tag.carrier in HeatFlowRules.HEAT_CARRIERS)
    return frozenset(subjects)


def _is_delivered_room_heat(port: PortEnergy, subjects: FrozenSet[str]) -> bool:
    """Whether ``port`` is heat a component that is no heat subject received for the rooms."""
    return (
        port.role is lt.EnergyRole.CONSUMPTION
        and port.carrier is HeatFlowRules.ROOM_HEAT_CARRIER
        and port.subject not in subjects
    )


def _is_delivered_hot_water(port: PortEnergy, subjects: FrozenSet[str]) -> bool:
    """Whether ``port`` is hot water a heat subject gave to a peer that is no heat subject, such as the taps."""
    return (
        port.role is lt.EnergyRole.PRODUCTION
        and port.carrier is HeatFlowRules.HOT_WATER_CARRIER
        and port.subject in subjects
        and port.peer not in subjects
    )


def delivered_heat_by_carrier_in_kwh(port_energies: PortEnergies) -> Dict[str, float]:
    """Return the heat delivered to the house over the simulated period, split by its carrier's member name.

    Room heat is the ``CONSUMPTION SPACE_HEATING_HEAT`` ports of components that are no heat subject, so heat moving
    between heat subjects (a boiler charging a tank, a distribution system feeding a building) is not counted twice
    and an emitter that is itself a heat subject does not count as the house's receipt. Hot water is the
    ``PRODUCTION DOMESTIC_HOT_WATER_HEAT`` ports of heat subjects whose peer is no heat subject, the heat drawn at
    the taps. Every matching port contributes its port total; several buildings or apartments are summed.

    Only carriers with a matching port appear, so a run with no room-heating input or no tap draw omits that key.

    Args:
        port_energies: The run's port, loop-tag and meter record.

    Returns:
        Carrier member name -> delivered heat in kWh over the simulated period.
    """
    subjects = heat_subjects(port_energies)
    totals: Dict[str, float] = {}
    for port in port_energies.ports:
        if _is_delivered_room_heat(port, subjects):
            key = HeatFlowRules.ROOM_HEAT_CARRIER.name
        elif _is_delivered_hot_water(port, subjects):
            key = HeatFlowRules.HOT_WATER_CARRIER.name
        else:
            continue
        totals[key] = totals.get(key, 0.0) + port.energy_of_simulated_period_in_kwh
    return totals


def delivered_room_heat_in_kwh(port_energies: PortEnergies) -> float:
    """Return the heat delivered to the rooms over the simulated period, in kWh.

    Args:
        port_energies: The run's port, loop-tag and meter record.

    Returns:
        The delivered room heat in kWh, summed over every building in the run.
    """
    subjects = heat_subjects(port_energies)
    return sum(
        port.energy_of_simulated_period_in_kwh
        for port in port_energies.ports
        if _is_delivered_room_heat(port, subjects)
    )


def delivered_hot_water_in_kwh(port_energies: PortEnergies) -> float:
    """Return the hot water delivered to the taps over the simulated period, in kWh.

    Args:
        port_energies: The run's port, loop-tag and meter record.

    Returns:
        The delivered hot water in kWh.
    """
    subjects = heat_subjects(port_energies)
    return sum(
        port.energy_of_simulated_period_in_kwh
        for port in port_energies.ports
        if _is_delivered_hot_water(port, subjects)
    )


def delivered_heat_in_kwh(port_energies: PortEnergies) -> float:
    """Return all heat delivered to the house over the simulated period, rooms plus hot water, in kWh.

    Args:
        port_energies: The run's port, loop-tag and meter record.

    Returns:
        The delivered room heat plus the delivered hot water in kWh.
    """
    return sum(delivered_heat_by_carrier_in_kwh(port_energies).values())


def omits_hot_water(port_energies: Optional[PortEnergies], by_carrier: Mapping[str, float]) -> bool:
    """Return True when delivered heat covers the rooms (> 0) with no hot water delivered at the taps."""
    if port_energies is not None:
        room_heat = delivered_room_heat_in_kwh(port_energies)
        hot_water = delivered_hot_water_in_kwh(port_energies)
    else:
        room_heat = by_carrier.get(HeatFlowRules.ROOM_HEAT_CARRIER.name, 0.0)
        hot_water = by_carrier.get(HeatFlowRules.HOT_WATER_CARRIER.name, 0.0)
    return hot_water <= 0.0 < room_heat
