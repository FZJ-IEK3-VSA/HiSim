"""Household electricity balance derived from the energy balance's declared ports and meters.

Reads `LifecycleCostResult.annual_port_energies` (every declared port, fluid-loop tag and meter exchange, in kWh per
year) and builds the terminals and derived shares of the household electricity Sankey chart:

- **Sources**: one node per component that gives more electricity than it takes, grid import from the electricity
  meter, and one node per home battery's discharge.
- **Sinks**: one node per component that takes more electricity than it gives, those that heat first
  (:func:`hisim.economics.heat_flows.heat_subjects`), then the others (appliances, EV batteries, electrolyzers); grid
  export from the meter; and one node per home battery's charge.
- **Residual**: any remaining imbalance between sources and sinks (a meter residual) becomes its own
  ``losses / unattributed`` node on the shorter side rather than being hidden.
- **Shares**: self-consumption ``(own generation - export) / own generation`` and self-sufficiency
  ``(net consumption - import) / net consumption``. The net consumption is the sum of what each component takes minus
  what it gives, over the components that take more than they give. A home battery counts with its losses alone: energy
  it still holds at the end of the run is not used, and energy it held at the start was not bought in it.

A share is below zero when a battery moved electricity the house neither generated nor used: it exported what it had
taken from the grid or held before the run, or it still holds what it took from the grid. The share is stated as it is,
not cut off at zero, and the report says what the sign means.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass
from typing import ClassVar, Dict, FrozenSet, List, Optional, Tuple

from hisim import loadtypes as lt
from hisim.contracts.cost_errors import CostDataError
from hisim.contracts.port_energies import AnnualPortEnergies
from hisim.economics import heat_flows
from hisim.economics.carriers import EnergyCarrier
from hisim.economics.results import LifecycleCostResult


@enum.unique
class EnergyBalanceNodeKind(str, enum.Enum):
    """Which kind of terminal a node represents in the household electricity balance chart."""

    GENERATOR = "generator"
    GRID_IMPORT = "grid_import"
    STORAGE_DISCHARGE = "storage_discharge"
    HEAT_CONSUMER = "heat_consumer"
    OTHER_CONSUMER = "other_consumer"
    GRID_EXPORT = "grid_export"
    STORAGE_CHARGE = "storage_charge"
    RESIDUAL = "residual"


class EnergyBalanceLayout:
    """Node labels and tolerances of the household electricity balance.

    Sources on the left (generators, grid import, storage discharge), the house's electricity in the middle (one node,
    the total both sides sum to), sinks on the right (heat consumers, other consumers, grid export, storage charge).
    Storage is drawn on both sides (discharging into the house, charging from it); charge and discharge are not
    attributed to particular sources or loads, as the simulation does not. `MINIMUM_DEVICES` is the skip threshold:
    the meter's grid import and export with one device alone, such as a lone battery, do not form a household balance.
    """

    MINIMUM_DEVICES = 2
    GRID_IMPORT_LABEL = "grid import"
    GRID_EXPORT_LABEL = "grid export"
    #: The middle node: the house's electricity, labelled with the total both sides sum to.
    HOUSE_ELECTRICITY_LABEL = "house electricity"
    #: Where an imbalance between the two sides is booked (the meter's residual, when ports and meter disagree).
    #: It is a node, not a rounding: hiding a mismatch would make the balance close by construction.
    RESIDUAL_LABEL = "losses / unattributed"
    #: An imbalance below this share of the larger side is float noise rather than a missing flow.
    BALANCE_RELATIVE_EPSILON = 1e-9
    #: How far a grid node may differ from the billed quantity: the larger of 0.005 kWh per year and one millionth of it.
    #: The meter publishes the balance's power columns and the bill's energy columns separately, so they differ by rounding.
    GRID_TOLERANCE_IN_KWH_PER_YEAR = 0.005
    GRID_RELATIVE_TOLERANCE = 1e-6


@dataclass(frozen=True)
class EnergyBalanceNode:
    """One terminal of the household electricity balance: a quantity in kWh per year, a label and its money annotation.

    `subject` is the component name for per-device nodes (generators, storage, consumers) and None for the meter's
    grid exchange and residual nodes. `annotation_in_euro` is the year-1 cost or revenue, set only on the two nodes
    that cross a billing boundary (grid import and export) and None elsewhere.

    Raises:
        ValueError: If the quantity is negative or NaN, a device node names no component or another node names one, or
            a node that crosses no billing boundary carries money.
    """

    #: The nodes that cross a billing boundary, and with the residual the ones that belong to no component.
    GRID_KINDS: ClassVar[FrozenSet[EnergyBalanceNodeKind]] = frozenset({EnergyBalanceNodeKind.GRID_IMPORT, EnergyBalanceNodeKind.GRID_EXPORT})

    kind: EnergyBalanceNodeKind
    label: str
    quantity_in_kwh: float
    subject: Optional[str] = None
    annotation_in_euro: Optional[float] = None

    def __post_init__(self) -> None:
        """Refuse a node whose fields contradict its kind."""
        crosses_the_bill = self.kind in self.GRID_KINDS
        is_device = not crosses_the_bill and self.kind is not EnergyBalanceNodeKind.RESIDUAL
        if (
            not self.quantity_in_kwh >= 0.0
            or is_device is (self.subject is None)
            or (self.annotation_in_euro is not None and not crosses_the_bill)
        ):
            raise ValueError(f"{self!r} is no terminal of the electricity balance: its fields contradict its kind.")


@dataclass(frozen=True)
class EnergyBalanceFlows:
    """The year-1 household electricity balance: sources, the house's electricity and sinks, in kWh.

    A ``losses / unattributed`` terminal pads the shorter side, so both sides sum to the same total.
    `self_consumption_share` is ``(own generation - export) / own generation`` and `self_sufficiency_share` is
    ``(net consumption - import) / net consumption``, as the module describes them; each is None when its denominator
    is zero, and may be below zero with a battery.
    `battery_round_trip_loss_in_kwh` is what the home batteries took minus what they gave and minus what they hold
    more at the end than at the start; None without a battery.
    """

    sources: Tuple[EnergyBalanceNode, ...]
    sinks: Tuple[EnergyBalanceNode, ...]
    self_consumption_share: Optional[float]
    self_sufficiency_share: Optional[float]
    battery_round_trip_loss_in_kwh: Optional[float]

    @property
    def house_electricity_total_in_kwh(self) -> float:
        """The middle node: the total of the sources, which is the total of the sinks."""
        return sum(node.quantity_in_kwh for node in self.sources)


@dataclass(frozen=True)
class SubjectElectricity:
    """The electricity of one component in kWh per year: what it took, what it gave and what it holds more at the end.

    `stored_in_kwh` is None for a component that is no home battery. A home battery stores electricity and gives
    electricity back; an EV battery stores it and gives it to the car, so all its charge is consumption.
    """

    subject: str
    taken_in_kwh: float
    given_in_kwh: float
    stored_in_kwh: Optional[float]

    @property
    def net_consumption_in_kwh(self) -> float:
        """What the component used: taken minus given, and for a home battery minus what it holds more, its losses."""
        return self.taken_in_kwh - self.given_in_kwh - (self.stored_in_kwh or 0.0)


@dataclass(frozen=True)
class HouseholdElectricity:
    """The electricity of a house in kWh per year, sorted into the terminals of the chart.

    A generator's `net_consumption_in_kwh` is negative: what it gave the house.
    """

    generators: Tuple[SubjectElectricity, ...]
    batteries: Tuple[SubjectElectricity, ...]
    heat_consumers: Tuple[SubjectElectricity, ...]
    other_consumers: Tuple[SubjectElectricity, ...]
    grid_import_in_kwh: float
    grid_export_in_kwh: float

    @property
    def can_be_drawn(self) -> bool:
        """Whether there are enough devices, and a source and a sink; a balance fed by nothing is not drawn."""
        consumers = self.heat_consumers + self.other_consumers
        has_source = self.generators or any(battery.given_in_kwh for battery in self.batteries) or self.grid_import_in_kwh
        has_sink = consumers or any(battery.taken_in_kwh for battery in self.batteries) or self.grid_export_in_kwh
        devices = len(self.generators) + len(consumers) + sum(1 for battery in self.batteries if battery.taken_in_kwh or battery.given_in_kwh)
        return devices >= EnergyBalanceLayout.MINIMUM_DEVICES and bool(has_source) and bool(has_sink)


def _electricity_by_subject(port_energies: AnnualPortEnergies) -> Tuple[SubjectElectricity, ...]:
    """Return what every component with an electricity port took, gave and stored, in the order of the ports.

    A negative port ran against its role and counts on the other side: a PV inverter whose standby draw exceeded its
    output by 5 kWh has a ``PRODUCTION`` of -5 kWh and took 5 kWh. ``LOSS`` ports are left out: a component's loss is
    part of what it took and did not give, so adding it would count it twice.

    Args:
        port_energies: The run's ports, in kWh per year.

    Returns:
        One entry per component; one with no flow at all has zeros.
    """
    by_subject: Dict[str, List[Tuple[lt.EnergyRole, float]]] = {}
    for port in port_energies.ports:
        if port.carrier is lt.EnergyBalanceCarrier.ELECTRICITY:
            by_subject.setdefault(port.subject, []).append((port.role, port.energy_in_kwh_per_year))
    electricity = []
    for subject, energies in by_subject.items():
        roles = {role for role, _ in energies}
        taken = [energy for role, energy in energies if role is lt.EnergyRole.CONSUMPTION]
        given = [energy for role, energy in energies if role is lt.EnergyRole.PRODUCTION]
        is_home_battery = {lt.EnergyRole.STORED_CHANGE, lt.EnergyRole.PRODUCTION} <= roles
        electricity.append(
            SubjectElectricity(
                subject=subject,
                taken_in_kwh=sum(max(energy, 0.0) for energy in taken) + sum(max(-energy, 0.0) for energy in given),
                given_in_kwh=sum(max(energy, 0.0) for energy in given) + sum(max(-energy, 0.0) for energy in taken),
                stored_in_kwh=sum(energy for role, energy in energies if role is lt.EnergyRole.STORED_CHANGE) if is_home_battery else None,
            )
        )
    return tuple(electricity)


def household_electricity(port_energies: AnnualPortEnergies) -> HouseholdElectricity:
    """Sort the components into generators, home batteries, heat consumers and other consumers, and read the grid.

    A component that took more than it gave is a consumer, one that gave more a generator; one that did neither has no
    node. Whether a consumer heats follows from the ports it declares, not from the energy on them, so an air
    conditioner that can heat stands with the heat consumers also in a run in which it only cools.

    Args:
        port_energies: The run's ports, loop tags and meters, in kWh per year.

    Returns:
        The house's electricity in kWh per year.
    """
    heat_subjects = heat_flows.heat_subjects(port_energies)
    components = _electricity_by_subject(port_energies)
    devices = [component for component in components if component.stored_in_kwh is None]
    consumers = [device for device in devices if device.net_consumption_in_kwh > 0.0]
    meters = [meter for meter in port_energies.meters if meter.carrier is lt.EnergyBalanceCarrier.ELECTRICITY]
    return HouseholdElectricity(
        generators=tuple(device for device in devices if device.net_consumption_in_kwh < 0.0),
        batteries=tuple(component for component in components if component.stored_in_kwh is not None),
        heat_consumers=tuple(device for device in consumers if device.subject in heat_subjects),
        other_consumers=tuple(device for device in consumers if device.subject not in heat_subjects),
        grid_import_in_kwh=sum(meter.import_in_kwh_per_year for meter in meters),
        grid_export_in_kwh=sum(meter.export_in_kwh_per_year for meter in meters),
    )


def _drawable_electricity(result: LifecycleCostResult) -> Optional[HouseholdElectricity]:
    """Return the house's electricity, or None when the result carries no port record or too little to draw."""
    if result.annual_port_energies is None:
        return None
    electricity = household_electricity(result.annual_port_energies)
    return electricity if electricity.can_be_drawn else None


def has_energy_balance(result: LifecycleCostResult) -> bool:
    """Return whether the result has enough electricity flows to draw the household balance.

    It needs `annual_port_energies` with at least `MINIMUM_DEVICES` components that took or gave electricity, and at
    least one source and one sink, where the meter's grid import and export count.
    """
    return _drawable_electricity(result) is not None


def _check_grid_nodes_against_the_meter(
    result: LifecycleCostResult, grid_import_in_kwh: float, grid_export_in_kwh: float
) -> None:
    """Raise unless the balance's two grid nodes equal the billed quantities.

    The nodes show the meter's exchange of the port record, annotated with the year-1 bill and the feed-in revenue. The
    bill prices the quantities of `annual_energy_quantities_by_carrier`, so the two must agree, within the tolerance of
    `EnergyBalanceLayout`. A record without grid nodes (an off-grid house) returns.

    Raises:
        CostDataError: If a grid node disagrees with the meter, or if grid nodes would be drawn for a result with no
            ELECTRICITY quantities.
    """
    metered = result.annual_energy_quantities_by_carrier.get(EnergyCarrier.ELECTRICITY.value)
    if metered is None:
        drawn = [
            (label, value)
            for label, value in (
                (EnergyBalanceLayout.GRID_IMPORT_LABEL, grid_import_in_kwh),
                (EnergyBalanceLayout.GRID_EXPORT_LABEL, grid_export_in_kwh),
            )
            if value > 0.0
        ]
        if drawn:
            raise CostDataError(
                "The energy balance would draw "
                + ", ".join(f"{label} ({value:,.1f} kWh)" for label, value in drawn)
                + f", but the result carries no {EnergyCarrier.ELECTRICITY.value} entry in "
                "`annual_energy_quantities_by_carrier` to reconcile those nodes against, so the "
                "euro annotation beside each of them would price a quantity nothing checked."
            )
        return
    for label, actual, expected, name in (
        (EnergyBalanceLayout.GRID_IMPORT_LABEL, grid_import_in_kwh, metered.bought_in_kwh, "bought"),
        (EnergyBalanceLayout.GRID_EXPORT_LABEL, grid_export_in_kwh, metered.sold_in_kwh, "sold"),
    ):
        tolerance = max(
            EnergyBalanceLayout.GRID_TOLERANCE_IN_KWH_PER_YEAR,
            abs(expected) * EnergyBalanceLayout.GRID_RELATIVE_TOLERANCE,
        )
        if abs(actual - expected) > tolerance:
            raise CostDataError(
                f"The energy balance's {label} node is {actual:,.3f} kWh but the meter "
                f"{name} {expected:,.3f} kWh of electricity; the euro annotation beside that node "
                "would price a quantity the diagram does not show."
            )


def _device_nodes(kind: EnergyBalanceNodeKind, quantities_in_kwh: Dict[str, float], suffix: str = "") -> List[EnergyBalanceNode]:
    """Return one node per component with a quantity above zero, labelled with its name and `suffix`."""
    return [
        EnergyBalanceNode(kind=kind, label=f"{subject}{suffix}", quantity_in_kwh=quantity, subject=subject)
        for subject, quantity in quantities_in_kwh.items()
        if quantity > 0.0
    ]


def _grid_nodes(kind: EnergyBalanceNodeKind, label: str, quantity_in_kwh: float, annotation_in_euro: Optional[float]) -> List[EnergyBalanceNode]:
    """Return the node of one direction of the grid exchange, or none when nothing flowed that way."""
    if quantity_in_kwh <= 0.0:
        return []
    return [EnergyBalanceNode(kind=kind, label=label, quantity_in_kwh=quantity_in_kwh, annotation_in_euro=annotation_in_euro)]


def build_energy_balance_flows(
    result: LifecycleCostResult,
    *,
    import_cost_in_euro: Optional[float],
    export_revenue_in_euro: Optional[float],
) -> EnergyBalanceFlows:
    """Return where the house's electricity came from and where it went, in year-1 kWh, read from declared ports.

    Callers use :func:`hisim.economics.views.energy_balance_flows`, which reads the two euro figures from the result's
    year-1 bill. Money appears only as annotations on the two grid nodes. The grid nodes have to equal the bought and
    sold quantities of `annual_energy_quantities_by_carrier`; any remaining imbalance becomes a `losses / unattributed`
    terminal on the shorter side.

    Args:
        result: The evaluated perspective; quantities come from `annual_port_energies`.
        import_cost_in_euro: Year-1 electricity bill excluding feed-in revenue, in EUR, or None.
        export_revenue_in_euro: Year-1 feed-in revenue as a positive magnitude, in EUR, or None.

    Returns:
        The terminals and the three derived figures the caption states.

    Raises:
        CostDataError: If the result carries too little electricity to draw, or if a grid node disagrees with the
            metered quantity.
    """
    house = _drawable_electricity(result)
    if house is None:
        raise CostDataError(
            "The household energy balance needs at least "
            f"{EnergyBalanceLayout.MINIMUM_DEVICES} devices with electricity flows in "
            "`LifecycleCostResult.annual_port_energies`, with at least one source and one sink, "
            "which this result does not carry (a run serialized before port energies were recorded, "
            "a meter-only record, or a record with nothing on one side of the electricity balance). "
            "Check `has_energy_balance` first."
        )
    _check_grid_nodes_against_the_meter(result, house.grid_import_in_kwh, house.grid_export_in_kwh)

    sources = (
        _device_nodes(EnergyBalanceNodeKind.GENERATOR, {device.subject: -device.net_consumption_in_kwh for device in house.generators})
        + _grid_nodes(EnergyBalanceNodeKind.GRID_IMPORT, EnergyBalanceLayout.GRID_IMPORT_LABEL, house.grid_import_in_kwh, import_cost_in_euro)
        + _device_nodes(
            EnergyBalanceNodeKind.STORAGE_DISCHARGE, {battery.subject: battery.given_in_kwh for battery in house.batteries}, " (discharge)"
        )
    )
    sinks = (
        _device_nodes(EnergyBalanceNodeKind.HEAT_CONSUMER, {device.subject: device.net_consumption_in_kwh for device in house.heat_consumers})
        + _device_nodes(EnergyBalanceNodeKind.OTHER_CONSUMER, {device.subject: device.net_consumption_in_kwh for device in house.other_consumers})
        + _grid_nodes(EnergyBalanceNodeKind.GRID_EXPORT, EnergyBalanceLayout.GRID_EXPORT_LABEL, house.grid_export_in_kwh, export_revenue_in_euro)
        + _device_nodes(EnergyBalanceNodeKind.STORAGE_CHARGE, {battery.subject: battery.taken_in_kwh for battery in house.batteries}, " (charge)")
    )
    source_total = sum(node.quantity_in_kwh for node in sources)
    sink_total = sum(node.quantity_in_kwh for node in sinks)
    residual = source_total - sink_total
    if abs(residual) > max(source_total, sink_total) * EnergyBalanceLayout.BALANCE_RELATIVE_EPSILON:
        node = EnergyBalanceNode(
            kind=EnergyBalanceNodeKind.RESIDUAL,
            label=EnergyBalanceLayout.RESIDUAL_LABEL,
            quantity_in_kwh=abs(residual),
        )
        (sinks if residual > 0 else sources).append(node)

    own_generation = -sum(device.net_consumption_in_kwh for device in house.generators)
    battery_loss = sum(battery.net_consumption_in_kwh for battery in house.batteries)
    net_consumption = sum(device.net_consumption_in_kwh for device in house.heat_consumers + house.other_consumers) + battery_loss
    return EnergyBalanceFlows(
        sources=tuple(sources),
        sinks=tuple(sinks),
        self_consumption_share=(own_generation - house.grid_export_in_kwh) / own_generation if own_generation > 0.0 else None,
        self_sufficiency_share=(net_consumption - house.grid_import_in_kwh) / net_consumption if net_consumption > 0.0 else None,
        battery_round_trip_loss_in_kwh=battery_loss if house.batteries else None,
    )
