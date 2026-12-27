"""Household electricity balance derived from the energy balance's declared ports and meters.

Reads a `LifecycleCostResult.annual_port_energies` record (every declared electricity port, fluid-loop tag and
electricity meter exchange, scaled to kWh per year) and builds the terminals and derived shares of the household
electricity Sankey chart:

- **Sources**: one node per net-producing generator (no ``STORED_CHANGE ELECTRICITY``), grid import from the
  electricity meter's exchange, and one node per pass-through storage's discharge.
- **Sinks**: consumers grouped heat first (:func:`hisim.economics.heat_flows.heat_subjects`) then other (appliances,
  EV batteries, cooling-only devices, electrolyzers, etc.), each labelled by subject; grid export from the meter; and
  one node per pass-through storage's charge.
- **Residual**: any remaining imbalance between sources and sinks (a meter residual) becomes its own
  ``losses / unattributed`` node on the shorter side rather than being hidden.
- **Shares**: self-consumption ``(own_generation - export) / own_generation`` and self-sufficiency
  ``(net_consumption - import) / net_consumption``, where ``net_consumption`` sums every subject's positive electricity
  consumption minus production (including home-battery losses and all consumers with ports).
"""

from __future__ import annotations

import enum
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from hisim import loadtypes as lt
from hisim.contracts.cost_errors import CostDataError
from hisim.contracts.port_energies import PortEnergies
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
    attributed to particular sources or loads, as the simulation does not. `MINIMUM_DEVICE_FLOWS` is the skip
    threshold: the meter's grid import and export alone do not form a household balance.
    """

    MINIMUM_DEVICE_FLOWS = 2
    GRID_IMPORT_LABEL = "grid import"
    GRID_EXPORT_LABEL = "grid export"
    #: The middle node: the house's electricity, labelled with the total both sides sum to.
    HOUSE_ELECTRICITY_LABEL = "house electricity"
    #: Where an imbalance between the two sides is booked (the meter's residual, when ports and meter disagree).
    #: It is a node, not a rounding: hiding a mismatch would make the balance close by construction.
    RESIDUAL_LABEL = "losses / unattributed"
    #: An imbalance below this share of the larger side is float noise rather than a missing flow.
    BALANCE_RELATIVE_EPSILON = 1e-9
    #: Absolute floor and relative tolerance when reconciling the grid nodes against the metered billing quantities.
    RECONCILIATION_EPSILON = 1e-6
    QUANTITY_RELATIVE_EPSILON = 1e-6


@dataclass(frozen=True)
class EnergyBalanceNode:
    """One terminal of the household electricity balance: a quantity in kWh per year, a label and its money annotation.

    `subject` is the component name for per-device nodes (generators, storage, consumers) and None for the meter's
    grid exchange and residual nodes. `annotation_in_euro` is the year-1 cost or revenue, set only on the two nodes
    that cross a billing boundary (grid import and export) and None elsewhere.
    """

    kind: EnergyBalanceNodeKind
    label: str
    quantity_in_kwh: float
    subject: Optional[str] = None
    annotation_in_euro: Optional[float] = None


@dataclass(frozen=True)
class EnergyBalanceFlows:
    """The year-1 household electricity balance: sources, the house's electricity and sinks, in kWh.

    The middle node carries `house_electricity_total_in_kwh`, the total both sides sum to once any `losses /
    unattributed` meter-residual terminal pads the shorter side (the larger of the two sides' sums).
    `self_consumption_share` is ``(own_generation - export) / own_generation`` and `self_sufficiency_share` is
    ``(net_consumption - import) / net_consumption``, where ``net_consumption`` sums every subject's positive
    electricity consumption minus production (heat devices, appliances, EVs, cooling, electrolyzers, and home-battery
    losses); both are None when their denominator is zero. `battery_round_trip_loss_in_kwh` is storage charge minus
    discharge, clamped at zero (more discharge than charge means charge carried over from the previous year).
    """

    sources: List[EnergyBalanceNode]
    sinks: List[EnergyBalanceNode]
    house_electricity_total_in_kwh: float
    self_consumption_share: Optional[float]
    self_sufficiency_share: Optional[float]
    battery_round_trip_loss_in_kwh: Optional[float]


@dataclass(frozen=True)
class _ElectricityPortSummary:
    """Electricity flows extracted from `PortEnergies`, grouped into chart terminals and balance totals, in kWh/a."""

    generators: Tuple[Tuple[str, float], ...]
    storage_discharges: Tuple[Tuple[str, float], ...]
    storage_charges: Tuple[Tuple[str, float], ...]
    heat_consumers: Tuple[Tuple[str, float], ...]
    other_consumers: Tuple[Tuple[str, float], ...]
    grid_import_in_kwh: float
    grid_export_in_kwh: float
    total_net_consumption_in_kwh: float
    total_storage_charge_in_kwh: float
    total_storage_discharge_in_kwh: float


def _extract_electricity_flows(port_energies: PortEnergies) -> _ElectricityPortSummary:
    """Group declared electricity ports and meter exchanges into generators, storage, consumers and grid flows.

    For each subject with ``ELECTRICITY`` ports, its ``CONSUMPTION`` and ``PRODUCTION`` ports are summed. A subject
    that declares both ``STORED_CHANGE ELECTRICITY`` and ``PRODUCTION ELECTRICITY`` is pass-through electricity
    storage (drawn as discharge source and charge sink; its net loss enters ``total_net_consumption_in_kwh``). Every
    other net producer is a generator, and every other net consumer is a consumer grouped into heat consumers
    (:func:`heat_flows.heat_subjects`) and other consumers (appliances, EV batteries, cooling-only devices,
    electrolyzers, etc.).

    Args:
        port_energies: Annualized port, fluid-loop tag and meter record, in kWh/a.

    Returns:
        The grouped electricity flows in kWh/a.
    """
    heat_subject_names = heat_flows.heat_subjects(port_energies)
    by_subject: Dict[str, List[Tuple[lt.EnergyRole, float]]] = {}
    for port in port_energies.ports:
        if port.carrier is lt.EnergyBalanceCarrier.ELECTRICITY:
            by_subject.setdefault(port.subject, []).append((port.role, port.energy_of_simulated_period_in_kwh))

    generators: List[Tuple[str, float]] = []
    storage_discharges: List[Tuple[str, float]] = []
    storage_charges: List[Tuple[str, float]] = []
    heat_consumers: List[Tuple[str, float]] = []
    other_consumers: List[Tuple[str, float]] = []
    total_net_consumption = 0.0
    total_storage_charge = 0.0
    total_storage_discharge = 0.0

    for subject, entries in by_subject.items():
        consumption = sum(value for role, value in entries if role is lt.EnergyRole.CONSUMPTION)
        production = sum(value for role, value in entries if role is lt.EnergyRole.PRODUCTION)
        has_stored_change = any(role is lt.EnergyRole.STORED_CHANGE for role, _ in entries)
        has_production_port = any(role is lt.EnergyRole.PRODUCTION for role, _ in entries)

        net_consumption = consumption - production
        if net_consumption > 0.0:
            total_net_consumption += net_consumption

        if has_stored_change and has_production_port:
            if production > 0.0:
                storage_discharges.append((subject, production))
                total_storage_discharge += production
            if consumption > 0.0:
                storage_charges.append((subject, consumption))
                total_storage_charge += consumption
        elif production > consumption:
            generators.append((subject, production - consumption))
        elif consumption > production:
            target = heat_consumers if subject in heat_subject_names else other_consumers
            target.append((subject, consumption - production))

    grid_import = sum(
        meter.import_of_simulated_period_in_kwh
        for meter in port_energies.meters
        if meter.carrier is lt.EnergyBalanceCarrier.ELECTRICITY
    )
    grid_export = sum(
        meter.export_of_simulated_period_in_kwh
        for meter in port_energies.meters
        if meter.carrier is lt.EnergyBalanceCarrier.ELECTRICITY
    )
    return _ElectricityPortSummary(
        generators=tuple(generators),
        storage_discharges=tuple(storage_discharges),
        storage_charges=tuple(storage_charges),
        heat_consumers=tuple(heat_consumers),
        other_consumers=tuple(other_consumers),
        grid_import_in_kwh=grid_import,
        grid_export_in_kwh=grid_export,
        total_net_consumption_in_kwh=total_net_consumption,
        total_storage_charge_in_kwh=total_storage_charge,
        total_storage_discharge_in_kwh=total_storage_discharge,
    )


def has_energy_balance(result: LifecycleCostResult) -> bool:
    """Return whether the result has enough device electricity flows to draw the household balance.

    Requires `annual_port_energies` with at least `MINIMUM_DEVICE_FLOWS` non-meter device flows (generators, storage
    charge/discharge, and consumers), and at least one source and one sink (where the electricity meter's grid import
    and export count). A balance fed by nothing, or a meter feeding itself, is not drawn.
    """
    if result.annual_port_energies is None:
        return False
    summary = _extract_electricity_flows(result.annual_port_energies)
    device_flows = (
        len(summary.generators)
        + len(summary.storage_discharges)
        + len(summary.heat_consumers)
        + len(summary.other_consumers)
        + len(summary.storage_charges)
    )
    if device_flows < EnergyBalanceLayout.MINIMUM_DEVICE_FLOWS:
        return False
    has_source = bool(summary.generators or summary.storage_discharges or summary.grid_import_in_kwh > 0.0)
    has_sink = bool(
        summary.heat_consumers
        or summary.other_consumers
        or summary.storage_charges
        or summary.grid_export_in_kwh > 0.0
    )
    return has_source and has_sink


def _check_grid_nodes_against_the_meter(
    result: LifecycleCostResult, grid_import_in_kwh: float, grid_export_in_kwh: float
) -> None:
    """Raise unless the balance's two grid nodes equal the metered carrier quantities.

    The import node is annotated with the year-1 electricity bill and the export node with the feed-in revenue, both
    computed from `annual_energy_quantities_by_carrier`; they must price the same quantity. Both figures come from the
    same meter columns and conversion, so the tolerance `QUANTITY_RELATIVE_EPSILON` (one millionth) only allows float
    residue. A record without grid nodes (an off-grid house) returns.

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
                "euro annotation beside each of them would price a quantity nothing checked "
                "(D25)."
            )
        return
    for label, actual, expected, name in (
        (EnergyBalanceLayout.GRID_IMPORT_LABEL, grid_import_in_kwh, metered.bought_in_kwh, "bought"),
        (EnergyBalanceLayout.GRID_EXPORT_LABEL, grid_export_in_kwh, metered.sold_in_kwh, "sold"),
    ):
        tolerance = max(
            EnergyBalanceLayout.RECONCILIATION_EPSILON,
            abs(expected) * EnergyBalanceLayout.QUANTITY_RELATIVE_EPSILON,
        )
        if abs(actual - expected) > tolerance:
            raise CostDataError(
                f"The energy balance's {label} node is {actual:,.1f} kWh but the meter "
                f"{name} {expected:,.1f} kWh of electricity; the euro annotation beside that node "
                "would price a quantity the diagram does not show."
            )


def build_energy_balance_flows(
    result: LifecycleCostResult,
    *,
    import_cost_in_euro: Optional[float],
    export_revenue_in_euro: Optional[float],
) -> EnergyBalanceFlows:
    """Return where the house's electricity came from and where it went, in year-1 kWh, read from declared ports.

    Sources (one node per generator, grid import, one node per storage discharge), the house's electricity, and sinks
    (heat consumers grouped first, then other consumers, each labelled by subject; grid export; one node per storage
    charge). Money appears only as annotations on the two grid nodes. The view checks that the grid nodes equal the
    bought and sold quantities of `annual_energy_quantities_by_carrier`; any remaining meter imbalance becomes a
    `losses / unattributed` terminal on the shorter side.

    Args:
        result: The evaluated perspective; quantities come from `annual_port_energies`.
        import_cost_in_euro: Year-1 electricity bill excluding feed-in revenue, in EUR, or None.
        export_revenue_in_euro: Year-1 feed-in revenue as a positive magnitude, in EUR, or None.

    Returns:
        The terminals, the house's electricity total, and the three derived figures the caption states.

    Raises:
        CostDataError: If the result carries no usable device electricity flows, or if a grid node disagrees with the
            metered quantity.
    """
    if not has_energy_balance(result):
        raise CostDataError(
            "The household energy balance needs at least "
            f"{EnergyBalanceLayout.MINIMUM_DEVICE_FLOWS} device electricity flows in "
            "`LifecycleCostResult.annual_port_energies`, with at least one source and one sink, "
            "which this result does not carry (a run serialized before port energies were recorded, "
            "a meter-only record, or a record with nothing on one side of the electricity balance). "
            "Check `views.has_energy_balance` first."
        )
    assert result.annual_port_energies is not None
    summary = _extract_electricity_flows(result.annual_port_energies)
    _check_grid_nodes_against_the_meter(result, summary.grid_import_in_kwh, summary.grid_export_in_kwh)

    sources: List[EnergyBalanceNode] = [
        EnergyBalanceNode(
            kind=EnergyBalanceNodeKind.GENERATOR,
            label=subject,
            quantity_in_kwh=quantity,
            subject=subject,
        )
        for subject, quantity in summary.generators
    ]
    if summary.grid_import_in_kwh > 0.0:
        sources.append(
            EnergyBalanceNode(
                kind=EnergyBalanceNodeKind.GRID_IMPORT,
                label=EnergyBalanceLayout.GRID_IMPORT_LABEL,
                quantity_in_kwh=summary.grid_import_in_kwh,
                annotation_in_euro=import_cost_in_euro,
            )
        )
    sources.extend(
        EnergyBalanceNode(
            kind=EnergyBalanceNodeKind.STORAGE_DISCHARGE,
            label=f"{subject} (discharge)",
            quantity_in_kwh=quantity,
            subject=subject,
        )
        for subject, quantity in summary.storage_discharges
    )

    sinks: List[EnergyBalanceNode] = [
        EnergyBalanceNode(
            kind=EnergyBalanceNodeKind.HEAT_CONSUMER,
            label=subject,
            quantity_in_kwh=quantity,
            subject=subject,
        )
        for subject, quantity in summary.heat_consumers
    ]
    sinks.extend(
        EnergyBalanceNode(
            kind=EnergyBalanceNodeKind.OTHER_CONSUMER,
            label=subject,
            quantity_in_kwh=quantity,
            subject=subject,
        )
        for subject, quantity in summary.other_consumers
    )
    if summary.grid_export_in_kwh > 0.0:
        sinks.append(
            EnergyBalanceNode(
                kind=EnergyBalanceNodeKind.GRID_EXPORT,
                label=EnergyBalanceLayout.GRID_EXPORT_LABEL,
                quantity_in_kwh=summary.grid_export_in_kwh,
                annotation_in_euro=export_revenue_in_euro,
            )
        )
    sinks.extend(
        EnergyBalanceNode(
            kind=EnergyBalanceNodeKind.STORAGE_CHARGE,
            label=f"{subject} (charge)",
            quantity_in_kwh=quantity,
            subject=subject,
        )
        for subject, quantity in summary.storage_charges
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

    own_generation = sum(quantity for _, quantity in summary.generators)
    net_consumption = summary.total_net_consumption_in_kwh
    charged = summary.total_storage_charge_in_kwh
    discharged = summary.total_storage_discharge_in_kwh
    return EnergyBalanceFlows(
        sources=sources,
        sinks=sinks,
        house_electricity_total_in_kwh=max(source_total, sink_total),
        self_consumption_share=(
            (own_generation - summary.grid_export_in_kwh) / own_generation if own_generation > 0.0 else None
        ),
        self_sufficiency_share=(
            (net_consumption - summary.grid_import_in_kwh) / net_consumption if net_consumption > 0.0 else None
        ),
        battery_round_trip_loss_in_kwh=max(charged - discharged, 0.0) if charged or discharged else None,
    )
