"""The orientation table of the Sankey figure: on which side of its trunk every flow of a node attaches.

The side of a flow follows from its node's role and from the flow's direction, kind, carrier and the role of its
other end, never from a class or component name. Sides are given relative to the role's *nominal axis* (east for
most roles, south for the batteries): "tail", "head" or a compass letter. A node turned by its tree connection keeps
its arrangement, since the letters are turned into sides relative to the nominal axis.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar, Dict, List, Mapping, Optional, Set, Tuple

from hisim import loadtypes as lt
from hisim.postprocessing.energy_balance.figure.geometry import Direction, Side
from hisim.postprocessing.energy_balance.figure.graph import DrawnGraph, DrawnNode, Flow, FlowKind, Role


@dataclass(frozen=True)
class RoleSides:
    """One row of the orientation table: the side of each kind of flow of a role ("tail", "head" or a compass letter).

    Attributes:
        link_in: A link into the node (other than its tree connection and the chain).
        terminal_in: A boundary input or a residual gain.
        link_out: A link out of the node (other than to the chain's next node).
        boundary_out: An output to a boundary node (the taps, grid export, the ambient sink).
        loss_out: A loss or a residual loss.
        storage: A storage change in either direction: the side stays when the sign flips between runs.
    """

    link_in: str
    terminal_in: str
    link_out: str
    boundary_out: str
    loss_out: str
    storage: str


class Orientation:
    """The orientation table: the side of every flow of a node, from its role, the flow's kind, carrier and peer."""

    #: The axis each role is drawn along when it is a root or when nothing else decides it.
    NOMINAL_AXIS: ClassVar[Mapping[Role, Direction]] = {
        Role.ELECTRIC_STORAGE: Direction.S,
        Role.VEHICLE_STORAGE: Direction.S,
    }
    #: The compass side a role's tree connection enters by, where it is not the tail (relative to the nominal axis).
    TREE_SIDE: ClassVar[Mapping[Role, str]] = {Role.HOT_WATER_TANK: "S", Role.HOUSEHOLD: "N", Role.VEHICLE: "N"}
    #: The compass side the losses of a building take, by rank of their value (largest first), repeating.
    BUILDING_LOSS_SIDES: ClassVar[Tuple[str, ...]] = ("head", "N", "S")
    #: The table's rows; the electricity meter, the building and the battery losses have rules of their own.
    TABLE: ClassVar[Mapping[Role, RoleSides]] = {
        Role.FUEL_METER: RoleSides("tail", "tail", "head", "head", "S", "S"),
        Role.PV: RoleSides("tail", "tail", "head", "head", "S", "S"),
        Role.GENERATOR: RoleSides("tail", "S", "N", "head", "S", "S"),
        Role.BUFFER: RoleSides("S", "S", "head", "head", "N", "S"),
        Role.DISTRIBUTION: RoleSides("S", "S", "head", "head", "N", "S"),
        Role.HOT_WATER_TANK: RoleSides("tail", "N", "head", "head", "N", "N"),
        Role.SOLAR_COLLECTOR: RoleSides("S", "tail", "head", "head", "N", "N"),
        Role.HOUSEHOLD: RoleSides("tail", "S", "head", "head", "S", "S"),
        Role.ELECTRIC_STORAGE: RoleSides("tail", "W", "W", "W", "head", "W"),
        Role.VEHICLE_STORAGE: RoleSides("tail", "W", "head", "head", "E", "W"),
        Role.VEHICLE: RoleSides("tail", "N", "head", "head", "S", "S"),
        Role.COOLER: RoleSides("N", "N", "head", "head", "S", "S"),
        Role.CONVERTER: RoleSides("tail", "N", "head", "head", "S", "S"),
        Role.ELECTRICITY_METER: RoleSides("S", "N", "S", "head", "S", "S"),
        Role.BUILDING: RoleSides("S", "S", "head", "head", "S", "S"),
    }

    #: The side of a link out of a node where it depends on the carrier; every other link out follows the role's row.
    LINK_OUT_SIDES: ClassVar[Mapping[Tuple[Role, Optional[str]], str]] = {
        (Role.GENERATOR, lt.EnergyBalanceCarrier.SPACE_HEATING_HEAT.value): "head",
        (Role.PV, lt.EnergyBalanceCarrier.ROOM_HEAT.value): "S",
        (Role.BUFFER, lt.EnergyBalanceCarrier.ROOM_HEAT.value): "N",
        (Role.HOT_WATER_TANK, lt.EnergyBalanceCarrier.ROOM_HEAT.value): "S",
        (Role.ELECTRIC_STORAGE, lt.EnergyBalanceCarrier.ROOM_HEAT.value): "E",
    }

    @staticmethod
    def nominal_axis(role: Role) -> Direction:
        """Return the axis a role is drawn along unless its tree connection decides otherwise (east for most)."""
        return Orientation.NOMINAL_AXIS.get(role, Direction.E)

    @staticmethod
    def sides(graph: DrawnGraph, node: DrawnNode, tree_flow: Optional[str]) -> Dict[str, Side]:
        """Return the side of every flow of a node, by flow id.

        The node's own tree connection takes the side its role names for it (the tail for most, the south side of a
        hot-water tank); a link to the chain's next node takes the head, one from the previous the tail; every other
        flow follows the role's row of the table. Compass sides are turned into sides relative to the role's
        nominal axis, so a node rotated by its tree connection keeps its arrangement.

        Args:
            graph: The drawn graph (roles and chain).
            node: The node.
            tree_flow: The id of the node's flow by which it hangs from its anchor, None for a root.
        """
        role = graph.roles[node.name]
        axis = Orientation.nominal_axis(role)
        loss_rank = {f.flow_id: rank for rank, f in enumerate(sorted(node.flows_where(is_input=False, kind=FlowKind.LOSS), key=lambda f: (-f.magnitude_kwh, f.flow_id)))}
        result: Dict[str, Side] = {}
        seconds, returns_above = Orientation.parallel_seconds(graph), Orientation.returns_above(graph)
        tree = next((f for f in node.flows if f.flow_id == tree_flow), None)
        tail_taken = tree is not None and tree.is_input and (node.name in graph.chain or Orientation.tree_side(graph, role, tree) == "tail")
        feeds_down = tree is not None and not tree.is_input and Orientation.enters_from_above(graph, tree)
        for flow in node.flows:
            if flow.link_id in seconds:
                # A second link to the same node runs as an arrow of its own beside the first: out of the source's
                # frame bottom, into the target's frame bottom, or both at the top.
                result[flow.flow_id] = Side.LEFT if flow.link_id in returns_above else Side.RIGHT
                continue
            if flow.flow_id == tree_flow:
                # On the chain every node enters at its tail, so the chain stays one row.
                entry = "tail" if node.name in graph.chain else Orientation.tree_side(graph, role, flow)
                where = entry if flow.is_input else "head"
            else:
                where = Orientation.chain_side(graph, node, flow) or Orientation.rule(graph, role, flow, loss_rank.get(flow.flow_id, 0))
                if role is Role.HOT_WATER_TANK and tail_taken and where == "tail" and flow.kind is FlowKind.LINK:
                    # The tree connection holds the tail; a second heat source stacked beside it would be enclosed
                    # by the tree connection's arrow, so it comes in from the north, where the collector sits.
                    where = "N"
            if feeds_down:
                # The band to the node below takes the south side; a loss beside it would point into that node.
                where = "S" if flow.flow_id == tree_flow else {"S": "N"}.get(where, where)
            result[flow.flow_id] = Orientation.to_side(where, axis)
        return result

    @staticmethod
    def tree_side(graph: DrawnGraph, role: Role, flow: Flow) -> str:
        """Return the side a node's tree connection enters by: the role's ``TREE_SIDE``, else the tail.

        A hot-water tank hangs above its generator and takes the generator's heat from the south; when its largest
        heat input is a solar collector (a summer week, the collector covering the hot water), it hangs from the
        collector, which then continues into its tail, and the generator's heat keeps the south side
        (:meth:`tank_rule`). A further consumer of a fuel meter hangs below the meter and is fed from the north
        (:meth:`is_further_consumer`).
        """
        if role is Role.HOT_WATER_TANK and graph.roles.get(flow.other_end) is Role.SOLAR_COLLECTOR:
            return "tail"
        if flow.is_input and Orientation.is_further_consumer(graph, Orientation.other_half(graph, flow)):
            return "N"
        return Orientation.TREE_SIDE.get(role, "tail")

    @staticmethod
    def tank_rule(graph: DrawnGraph, flow: Flow) -> Optional[str]:
        """Return "S" for a hot-water tank's heat from a generator that is not its tree parent, else None.

        Example: in a July week the collector feeds the tank's tail; the heat pump's hot-water heat comes in from
        below, as it does when the heat pump is the tank's parent, instead of joining the collector at the tail.
        """
        if flow.is_input and flow.kind is FlowKind.LINK and graph.roles.get(flow.other_end) is Role.GENERATOR:
            return "S"
        return None

    @staticmethod
    def antiparallel_seconds(graph: DrawnGraph) -> Set[int]:
        """Return links that run opposite a tree connection between two adjacent nodes on the main chain."""
        tree_links = {edge.link_id for tree in graph.trees for edge in tree.edges}
        chain_nodes = set(graph.chain)
        tree_directions = {
            (link.source, link.target)
            for link in graph.links
            if link.link_id in tree_links and link.source in chain_nodes and link.target in chain_nodes
        }
        return {
            link.link_id
            for link in graph.links
            if link.link_id not in tree_links and (link.target, link.source) in tree_directions
        }

    @staticmethod
    def returns_above(graph: DrawnGraph) -> Set[int]:
        """Return the links that run back along the main chain above it, not below: the ones that leave the building.

        A return closes the side of the node it leaves to every band from elsewhere, and the household, the PV system and the
        battery heat the building from below. Example: an air conditioner heats a house in winter and cools it in summer;
        the heat it takes from the building runs back to it above the row.
        """
        return {link_id for link_id in Orientation.antiparallel_seconds(graph) if graph.roles[graph.links[link_id].source] is Role.BUILDING}

    @staticmethod
    def parallel_seconds(graph: DrawnGraph) -> Set[int]:
        """Return the links that run beside a tree connection between the same two nodes.

        Includes both same-direction parallel links (e.g. a gas meter feeding a boiler space-heating fuel on the tree
        connection and hot-water fuel on a second link) and antiparallel return links along the main chain (e.g. a
        heat pump drawing reverse-cycle defrost heat back from the space-heating buffer opposite the heating tree
        connection). Each second is drawn as an arrow of its own below the tree connection with a visible gap,
        instead of attaching to head/tail and blocking unrelated corridors above the chain. A return that leaves the
        building runs above it (:meth:`returns_above`).
        """
        tree_links = {edge.link_id for tree in graph.trees for edge in tree.edges}
        pairs: Dict[Tuple[str, str], List[int]] = {}
        for link in graph.links:
            pairs.setdefault((link.source, link.target), []).append(link.link_id)
        seconds: Set[int] = set()
        for link_ids in pairs.values():
            # Two cross-links between the same nodes are already two routed arrows (the household's heat flows).
            if len(link_ids) > 1 and any(k in tree_links for k in link_ids):
                seconds.update(k for k in link_ids if k not in tree_links)
        seconds.update(Orientation.antiparallel_seconds(graph))
        return seconds

    @staticmethod
    def to_side(where: str, axis: Direction) -> Side:
        """Turn "tail", "head" or a compass letter into a side of a trunk with the given axis."""
        if where in ("tail", "head"):
            return Side(where)
        return Side.facing(Direction(where), axis)

    @staticmethod
    def chain_side(graph: DrawnGraph, node: DrawnNode, flow: Flow) -> Optional[str]:
        """Return "head" for the link to the chain's next node, "tail" for the link from the previous one, else None."""
        if flow.kind is not FlowKind.LINK or node.name not in graph.chain:
            return None
        index = graph.chain.index(node.name)
        if not flow.is_input and index + 1 < len(graph.chain) and flow.other_end == graph.chain[index + 1]:
            return "head"
        if flow.is_input and index > 0 and flow.other_end == graph.chain[index - 1]:
            return "tail"
        return None

    @staticmethod
    def rule(graph: DrawnGraph, role: Role, flow: Flow, loss_rank: int) -> str:
        """Return the side of one flow by its role's row: "tail", "head" or a compass letter (relative to the nominal axis).

        The few context rules come first (the solar cut, a source beside a held tail, the electricity meter, the hot-water
        tank, a further fuel consumer, the space-heating output of a generator, losses ranked by value); everything else is a
        lookup of the role's row by the flow's direction and kind. Example: a buffer's standby loss goes north, its storage
        change south.
        """
        if flow.kind is FlowKind.CUT:
            return "tail"
        if Orientation.is_source_beside(graph, flow):
            special: Optional[str] = "N"
        elif role is Role.ELECTRICITY_METER:
            special = Orientation.meter_rule(graph, flow)
        elif role is Role.HOT_WATER_TANK:
            special = Orientation.tank_rule(graph, flow) or Orientation.context_rule(graph, role, flow, loss_rank)
        elif Orientation.is_further_consumer(graph, flow):
            special = "S"
        else:
            special = Orientation.context_rule(graph, role, flow, loss_rank)
        if special is not None:
            return special
        row = Orientation.TABLE[role]
        if flow.kind is FlowKind.STORAGE:
            return row.storage
        if flow.is_input:
            return row.link_in if flow.kind is FlowKind.LINK else row.terminal_in
        if flow.kind is FlowKind.LINK:
            return row.link_out
        return row.boundary_out if flow.kind is FlowKind.BOUNDARY else row.loss_out

    @staticmethod
    def context_rule(graph: DrawnGraph, role: Role, flow: Flow, loss_rank: int) -> Optional[str]:
        """Return the side of a flow whose side depends on more than its kind, else None.

        A generator sends space heating along the chain (head) and other heat north; a building's sun comes from the
        north, as does the room heat of a hot-water tank or a buffer, its space heating into its tail, and its losses
        go head, north, south by rank; a battery's largest loss goes east, the others to its head. The inverter heat to
        the rooms of a PV system in front of the meter goes south: at the head it would be enclosed between the two. For
        a PV system above the meter ``sides`` turns it north, because the band to the meter takes the south side.
        """
        if flow.kind is FlowKind.LINK and not flow.is_input:
            return Orientation.LINK_OUT_SIDES.get((role, flow.carrier))
        if role is Role.BUILDING:
            return Orientation.building_rule(graph, flow, loss_rank)
        if role is Role.ELECTRIC_STORAGE and flow.kind is FlowKind.LOSS:
            return "E" if loss_rank == 0 else "head"
        return None

    @staticmethod
    def building_rule(graph: DrawnGraph, flow: Flow, loss_rank: int) -> Optional[str]:
        """Return the side of a building's flow whose side depends on its carrier, its rank or its other end, else None.

        Example: the building's sun comes from the north ("N"), its space heating enters at the tail.
        """
        carrier = lt.EnergyBalanceCarrier
        if flow.kind is FlowKind.LOSS:
            return Orientation.BUILDING_LOSS_SIDES[loss_rank % len(Orientation.BUILDING_LOSS_SIDES)]
        if flow.is_input and flow.carrier == carrier.SOLAR.value:
            return "N"
        if flow.is_input and flow.kind is FlowKind.LINK and flow.carrier == carrier.SPACE_HEATING_HEAT.value:
            return "tail"
        if flow.is_input and flow.carrier == carrier.ROOM_HEAT.value and graph.roles.get(flow.other_end) in (Role.HOT_WATER_TANK, Role.BUFFER):
            return "N"
        return None

    @staticmethod
    def other_half(graph: DrawnGraph, flow: Flow) -> Flow:
        """Return the flow at the other end of a link: the source's output for a target's input, and the reverse."""
        return next(f for f in graph.node(flow.other_end).flows if f.link_id == flow.link_id)

    @staticmethod
    def is_further_consumer(graph: DrawnGraph, flow: Flow) -> bool:
        """Return whether a flow is a fuel meter's output to a consumer that does not continue the meter's row.

        One consumer continues the row: the chain's next node, else the one that takes the most fuel. The others hang
        below the meter. Drawn at the head beside the first, their fuel would run across the first one's loss, which
        leaves downwards, and across everything that hangs from the rest of the row. Example: a hydrogen meter
        feeds two CHPs; the one on the chain stays beside the meter, the other one hangs below it.
        """
        if flow.is_input or flow.kind is not FlowKind.LINK or graph.roles[flow.node] is not Role.FUEL_METER:
            return False
        if flow.node in graph.chain[:-1]:
            return flow.other_end != graph.chain[graph.chain.index(flow.node) + 1]
        largest = max(graph.node(flow.node).flows_where(is_input=False, kind=FlowKind.LINK), key=lambda f: (f.magnitude_kwh, f.other_end))
        return flow.other_end != largest.other_end

    @staticmethod
    def has_anchor(graph: DrawnGraph, name: str) -> bool:
        """Return whether a node hangs from another one, whose band then holds its tail.

        Example: an electricity meter fed by a CHP on the chain hangs from the CHP; the meter of a house that only
        has a PV system does not, the PV system hangs from it.
        """
        return any(edge.placed == name and not edge.upstream for tree in graph.trees for edge in tree.edges)

    @staticmethod
    def tail_source(graph: DrawnGraph, name: str) -> Optional[str]:
        """Return the source in front of a node, whose band holds the node's tail, or None.

        Of several sources that hang upstream of the same node the one that delivers most stands in front. Example: of
        two PV systems at a meter with 70 and 30 kWh the first stands in front, the second above the meter. A node
        that hangs from another one has no source in front.
        """
        if Orientation.has_anchor(graph, name):
            return None
        sources = [edge for tree in graph.trees for edge in tree.edges if edge.upstream and edge.anchor == name]
        return max(sources, key=lambda edge: (graph.links[edge.link_id].value_kwh, edge.placed)).placed if sources else None

    @staticmethod
    def enters_from_above(graph: DrawnGraph, output: Flow) -> bool:
        """Return whether a source's output enters the node it feeds from the north (:meth:`is_source_beside`)."""
        return Orientation.is_source_beside(graph, Orientation.other_half(graph, output))

    @staticmethod
    def is_source_beside(graph: DrawnGraph, entry: Flow) -> bool:
        """Return whether an input comes from a source that hangs upstream of its node while another band holds the node's tail.

        Such a source stands above the node: at the tail its trunk would lie in the band that is there already, and no
        longer connection clears it. Example: the household heats the building from the tail; the heat distribution,
        which only gives the rooms the rest of heat in its pipes, stands above the building.

        Args:
            graph: The drawn graph.
            entry: A flow of the node, as that node sees it.
        """
        if not entry.is_input or entry.kind is not FlowKind.LINK:
            return False
        hangs_upstream = any(edge.upstream and edge.placed == entry.other_end and edge.link_id == entry.link_id for tree in graph.trees for edge in tree.edges)
        return hangs_upstream and not Orientation.tail_is_free_for(graph, entry.node, entry.other_end)

    @staticmethod
    def tail_is_free_for(graph: DrawnGraph, name: str, source: str) -> bool:
        """Return whether a node's tail can take the band of a source: no other source stands in front of it and it hangs from no node.

        Example: of two PV systems at a meter the larger one stands in front, so the tail is free for it and not for the other.
        """
        return Orientation.tail_source(graph, name) in (None, source) and not Orientation.has_anchor(graph, name)

    @staticmethod
    def meter_rule(graph: DrawnGraph, flow: Flow) -> Optional[str]:
        """Return the side of an electricity meter's flow where it depends on the system, else None.

        Electricity from a PV or another source without inputs comes into the tail, or from the north when the meter
        hangs from another node or a larger source stands in front of it (:meth:`tail_source`), whose band holds the
        tail: both at the tail, the source would lie under that band. Grid import comes from the north when a PV
        feeds the meter or the meter hangs from another node, else into the tail, there beside another source (a wind
        park's transformer) if there is one; grid export goes north from the chain's root, else to the head;
        electricity to a collector or a cooler (both above the chain) goes north, to a generator or converter on the
        chain to the head.
        """
        other_role = graph.roles.get(flow.other_end)
        is_link = flow.kind is FlowKind.LINK
        if flow.is_input and is_link:
            source = graph.node(flow.other_end)
            feeds_alone = not source.flows_where(is_input=True, kind=FlowKind.LINK) and other_role is not Role.SOLAR_COLLECTOR
            entry = "tail" if Orientation.tail_is_free_for(graph, flow.node, flow.other_end) else "N"
            return entry if other_role is Role.PV or feeds_alone else None
        if flow.is_input and flow.kind is FlowKind.BOUNDARY:
            has_pv = any(f.kind is FlowKind.LINK and graph.roles.get(f.other_end) is Role.PV for f in graph.node(flow.node).flows)
            return "N" if has_pv or Orientation.has_anchor(graph, flow.node) else "tail"
        if not flow.is_input and flow.kind is FlowKind.BOUNDARY:
            return "N" if graph.chain and graph.chain[0] == flow.node else "head"
        if not flow.is_input and is_link and other_role in (Role.SOLAR_COLLECTOR, Role.COOLER):
            return "N"
        if not flow.is_input and is_link and other_role in (Role.GENERATOR, Role.CONVERTER) and flow.other_end in graph.chain:
            return "head"
        return None
