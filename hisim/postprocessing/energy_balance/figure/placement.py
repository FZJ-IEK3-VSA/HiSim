"""Placing the trees of the Sankey figure: the axis, size and position of every trunk, and the repair of collisions.

One *pass* computes, from the drawn graph and the current :class:`Adjustments`, every trunk's frame, every flow's
attachment, every terminal branch and every straight tree connection. The chain's tree is placed first, its root's
tail at the origin; further trees go below the chain (a collector above the tank it feeds) and slide away until
they are clear. Collisions between nodes are repaired by spreading siblings along their parent or lengthening a
tree connection, one slide step per round, and the pass is repeated.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

from hisim.postprocessing.energy_balance.figure.geometry import Box, Direction, Side
from hisim.postprocessing.energy_balance.figure.graph import DrawnGraph, DrawnNode, FlowKind, Role, Tree, TreeEdge
from hisim.postprocessing.energy_balance.figure.layout import (
    Adjustments,
    Attachment,
    Branch,
    Frame,
    LayoutConstants,
    Orientation,
    Sizes,
)


@dataclass(frozen=True)
class PassInputs:
    """What one placement pass needs besides the graph: the scale, the constants and the text sizes.

    Attributes:
        kwh_per_unit: The figure's scale, in kWh per u of band width.
        min_band_kwh: The energy drawn at the minimum band width, in kWh.
        constants: The layout constants.
        title_width: The width of every node's title block, in u.
        link_label_width: The width of every link's label, in u, by link id.
        link_label_height: The height of every link's label, in u, by link id.
    """

    kwh_per_unit: float
    min_band_kwh: float
    constants: LayoutConstants
    title_width: Mapping[str, float]
    link_label_width: Mapping[int, float]
    link_label_height: Mapping[int, float]


@dataclass
class Geometry:
    """The result of one placement pass.

    Attributes:
        frames: Every trunk, by node.
        attachments: Every flow's attachment, by flow id.
        branches: Every terminal flow's branch, by flow id.
        connections: The straight band of every tree connection, from the source's edge to the target's, by link id.
        edge_of: The tree edge by which each placed node hangs, by node (roots are missing).
        tree_of: The root of the tree each node belongs to, by node.
        order: The nodes in placement order.
        tree_direction: The direction each further tree slides in, by root (the chain's tree is missing).
    """

    frames: Dict[str, Frame] = field(default_factory=dict)
    attachments: Dict[str, Attachment] = field(default_factory=dict)
    branches: Dict[str, Branch] = field(default_factory=dict)
    connections: Dict[int, Tuple[Tuple[float, float], Tuple[float, float]]] = field(default_factory=dict)
    edge_of: Dict[str, TreeEdge] = field(default_factory=dict)
    tree_of: Dict[str, str] = field(default_factory=dict)
    order: List[str] = field(default_factory=list)
    tree_direction: Dict[str, Direction] = field(default_factory=dict)

    def boxes_of(self, node: str, constants: LayoutConstants) -> List[Tuple[str, Box]]:
        """Return the footprint of a node: its trunk, its branches and its tree connection, as (owner key, box)."""
        result = [(f"trunk:{node}", self.frames[node].box)]
        result += [(f"branch:{flow_id}", branch.box(constants.shoulder)) for flow_id, branch in self.branches.items() if flow_id.split("|", 1)[0] == node]
        edge = self.edge_of.get(node)
        if edge is not None and edge.link_id in self.connections:
            (x_a, y_a), (x_b, y_b) = self.connections[edge.link_id]
            half = self.link_width(edge.link_id) / 2
            box = Box.around(x_a, y_a, x_b, y_b)
            box = Box(box.x0 - half, box.y0, box.x1 + half, box.y1) if abs(x_a - x_b) < 1e-9 else Box(box.x0, box.y0 - half, box.x1, box.y1 + half)
            result.append((f"link:{edge.link_id}", box))
        return result

    def link_width(self, link_id: int) -> float:
        """Return the drawn width of a link, in u (from either end's attachment)."""
        return next(a.width for a in self.attachments.values() if a.flow_id.rsplit("@", 1)[-1] == str(link_id) and "@" in a.flow_id)

    def bounding_box(self, constants: LayoutConstants, nodes: Optional[Sequence[str]] = None) -> Optional[Box]:
        """Return the box around the footprints of the given nodes (all placed nodes by default), None if none."""
        result: Optional[Box] = None
        for node in nodes if nodes is not None else self.order:
            for _, box in self.boxes_of(node, constants):
                result = box if result is None else result.union(box)
        return result


class Placement:
    """Computes one placement pass over the drawn graph."""

    @staticmethod
    def compute(graph: DrawnGraph, pass_inputs: PassInputs, adjustments: Adjustments) -> Geometry:
        """Return the geometry of every node for the current adjustments.

        Args:
            graph: The drawn graph with its trees.
            pass_inputs: The scale, constants and text sizes.
            adjustments: The extras of the repair rounds so far.
        """
        geometry = Geometry()
        tree_flow = Placement.tree_flows(graph)
        sides = {node.name: Orientation.sides(graph, node, tree_flow.get(node.name)) for node in graph.nodes}
        axes = Placement.axes(graph, sides, tree_flow)
        sizes = {node.name: Placement.node_size(graph, node, sides[node.name], axes[node.name], tree_flow, pass_inputs, adjustments) for node in graph.nodes}
        for node in graph.nodes:
            geometry.attachments.update(sizes[node.name][1])
        for number, tree in enumerate(graph.trees):
            local = Placement.place_tree(graph, tree, axes, sizes, geometry, pass_inputs, adjustments)
            if number == 0:
                Placement.merge(geometry, local, 0.0, 0.0)
                continue
            dx, dy, direction = Placement.further_tree_offset(graph, tree, local, geometry, pass_inputs.constants)
            steps = adjustments.tree_slide.get(tree.root, 0) * pass_inputs.constants.slide
            Placement.merge(geometry, local, dx + direction.vector[0] * steps, dy + direction.vector[1] * steps)
            geometry.tree_direction[tree.root] = direction
        Placement.add_branches(graph, geometry, sides, pass_inputs, adjustments)
        return geometry

    @staticmethod
    def tree_flows(graph: DrawnGraph) -> Dict[str, str]:
        """Return the id of the flow by which each placed node hangs (its end of its tree link), by node."""
        result: Dict[str, str] = {}
        for tree in graph.trees:
            for edge in tree.edges:
                node = graph.node(edge.placed)
                flow = next(f for f in node.flows if f.link_id == edge.link_id)
                result[edge.placed] = flow.flow_id
        return result

    @staticmethod
    def axes(graph: DrawnGraph, sides: Mapping[str, Mapping[str, Side]], tree_flow: Mapping[str, str]) -> Dict[str, Direction]:
        """Return every node's axis: a root takes its role's nominal axis, a placed node the one its tree link gives.

        The band of a tree link runs straight from the anchor's side to the placed node's side, so the placed node's
        axis is the one for which its side faces back along the band. Example: a battery whose tree link enters its
        tail, hanging from the meter's south side, gets the axis S.
        """
        result: Dict[str, Direction] = {}
        for tree in graph.trees:
            result[tree.root] = Orientation.nominal_axis(graph.roles[tree.root])
            for edge in tree.edges:
                anchor_flow = next(f for f in graph.node(edge.anchor).flows if f.link_id == edge.link_id)
                anchor_out = sides[edge.anchor][anchor_flow.flow_id].outward(result[edge.anchor])
                placed_side = sides[edge.placed][tree_flow[edge.placed]]
                result[edge.placed] = Placement.axis_facing(placed_side, anchor_out.opposite())
        return result

    @staticmethod
    def axis_facing(side: Side, compass: Direction) -> Direction:
        """Return the axis for which the given side of a trunk faces the given compass direction.

        Example: for the tail to face north the axis is S; for the right side to face south the axis is E.
        """
        for axis in Direction:
            if side.outward(axis) is compass:
                return axis
        raise ValueError(f"no axis turns side {side.value} towards {compass.value}")  # unreachable: four axes

    @staticmethod
    def node_size(
        graph: DrawnGraph,
        node: DrawnNode,
        sides: Mapping[str, Side],
        axis: Direction,
        tree_flow: Mapping[str, str],
        pass_inputs: PassInputs,
        adjustments: Adjustments,
    ) -> Tuple[Tuple[float, float], Dict[str, Attachment]]:
        """Return a trunk's (length, width) and the attachment of each of its flows.

        The width is the largest of the summed inputs, the summed outputs and the stacks on the tail and the head;
        the length the largest of the title block (for a horizontal trunk), each lateral side's need and the minimum,
        plus the node's extra length.
        """
        constants = pass_inputs.constants
        tree_flows = list(tree_flow.values())
        widths = {f.flow_id: Sizes.drawn_width(f.value_kwh, pass_inputs.kwh_per_unit, pass_inputs.min_band_kwh) for f in node.flows}
        by_side: Dict[Side, List[str]] = {side: [] for side in Side}
        for flow in sorted(node.flows, key=lambda f: Orientation.order_key(f, tree_flows)):
            by_side[sides[flow.flow_id]].append(flow.flow_id)
        input_of = {f.flow_id: f.is_input for f in node.flows}
        sum_in = sum(widths[f][0] for f in widths if input_of[f])
        sum_out = sum(widths[f][0] for f in widths if not input_of[f])
        link_of = {f.flow_id: f.kind is FlowKind.LINK for f in node.flows}
        stack_gap = 2 * constants.shoulder + constants.clearance
        gaps = {side: Sizes.stack_gaps([link_of[f] for f in by_side[side]], stack_gap) for side in (Side.TAIL, Side.HEAD)}
        stacks = [sum(widths[f][0] for f in by_side[side]) + sum(gaps[side]) for side in (Side.TAIL, Side.HEAD)]
        width = max(sum_in, sum_out, *stacks, constants.min_band_px / constants.px_per_unit)
        needs = [constants.min_trunk]
        if axis.is_horizontal:
            needs.append(pass_inputs.title_width.get(node.name, 0.0) + 2 * constants.title_pad)
        for side in (Side.LEFT, Side.RIGHT):
            ids = by_side[side]
            needs.append(Sizes.side_length([widths[f][0] for f in ids], [adjustments.gap_before.get(f, 0.0) for f in ids], constants.gap))
        length = max(needs) + adjustments.length.get(node.name, 0.0)
        attachments: Dict[str, Attachment] = {}
        for side in (Side.TAIL, Side.HEAD):
            ids = by_side[side]
            for flow_id, offset in zip(ids, Sizes.stack_offsets([widths[f][0] for f in ids], gaps[side])):
                attachments[flow_id] = Attachment(Placement.attachment_key(node, flow_id), side, offset, *widths[flow_id])
        for side in (Side.LEFT, Side.RIGHT):
            for is_input in (True, False):
                ids = [f for f in by_side[side] if input_of[f] == is_input]
                offsets = Sizes.lateral_offsets([widths[f][0] for f in ids], [adjustments.gap_before.get(f, 0.0) for f in ids], constants.gap, is_input, length)
                for flow_id, offset in zip(ids, offsets):
                    attachments[flow_id] = Attachment(Placement.attachment_key(node, flow_id), side, offset, *widths[flow_id])
        del graph  # the graph is part of the signature for symmetry with the other steps
        return (length, width), {Placement.attachment_key(node, f): a for f, a in attachments.items()}

    @staticmethod
    def attachment_key(node: DrawnNode, flow_id: str) -> str:
        """Return the key of a flow's attachment: its id, with "@<link id>" appended for a link."""
        flow = next(f for f in node.flows if f.flow_id == flow_id)
        return f"{flow_id}@{flow.link_id}" if flow.link_id is not None else flow_id

    @staticmethod
    def place_tree(
        graph: DrawnGraph,
        tree: Tree,
        axes: Mapping[str, Direction],
        sizes: Mapping[str, Tuple[Tuple[float, float], Dict[str, Attachment]]],
        geometry: Geometry,
        pass_inputs: PassInputs,
        adjustments: Adjustments,
    ) -> Geometry:
        """Place one tree with its root's tail centre at the origin, every node at its tree link's straight band."""
        local = Geometry(attachments=geometry.attachments)
        root_size = sizes[tree.root][0]
        local.frames[tree.root] = Frame(tree.root, axes[tree.root], 0.0, 0.0, root_size[0], root_size[1])
        local.order.append(tree.root)
        for edge in tree.edges:
            anchor = local.frames[edge.anchor]
            anchor_attachment = Placement.link_attachment(graph, sizes, edge.anchor, edge.link_id)
            placed_attachment = Placement.link_attachment(graph, sizes, edge.placed, edge.link_id)
            start = anchor.attach_point(anchor_attachment.side, anchor_attachment.offset)
            outward = anchor_attachment.side.outward(anchor.axis)
            length = Placement.connection_length(edge.link_id, anchor_attachment.width, pass_inputs) + adjustments.connection.get(edge.placed, 0.0)
            end = (start[0] + outward.vector[0] * length, start[1] + outward.vector[1] * length)
            local.frames[edge.placed] = Frame.with_attach(edge.placed, axes[edge.placed], sizes[edge.placed][0], placed_attachment.side, placed_attachment.offset, end)
            local.connections[edge.link_id] = (end, start) if edge.upstream else (start, end)
            local.edge_of[edge.placed] = edge
            local.order.append(edge.placed)
        for node in local.order:
            local.tree_of[node] = tree.root
        return local

    @staticmethod
    def link_attachment(graph: DrawnGraph, sizes: Mapping[str, Tuple[Tuple[float, float], Dict[str, Attachment]]], node: str, link_id: int) -> Attachment:
        """Return the attachment of a node's end of a link."""
        flow = next(f for f in graph.node(node).flows if f.link_id == link_id)
        return sizes[node][1][f"{flow.flow_id}@{link_id}"]

    @staticmethod
    def connection_length(link_id: int, band_width: float, pass_inputs: PassInputs) -> float:
        """Return the length of a straight tree connection: room for its label along the band, at least the minimum.

        The label is written inside a band at least as wide as the label is high, beside a narrower one; either way
        it lies along the band between the two trunks, so the band is as long as the label plus a pad at each end.
        """
        constants = pass_inputs.constants
        del band_width  # inside or beside, the label needs the same length
        return max(constants.min_connection, pass_inputs.link_label_width.get(link_id, 0.0) + 2 * constants.title_pad)

    @staticmethod
    def further_tree_offset(graph: DrawnGraph, tree: Tree, local: Geometry, geometry: Geometry, constants: LayoutConstants) -> Tuple[float, float, Direction]:
        """Return where a further tree goes, as a shift of its local placement, and the direction it slides in.

        A solar collector goes above and left of the node its heat feeds and slides up; any other tree goes below
        everything placed so far, its root's tail at the chain root's x, and slides down.
        """
        placed = geometry.bounding_box(constants)
        own = local.bounding_box(constants)
        if placed is None or own is None:
            return 0.0, 0.0, Direction.S
        if graph.roles[tree.root] is Role.SOLAR_COLLECTOR:
            outputs = graph.node(tree.root).flows_where(is_input=False, kind=FlowKind.LINK)
            target = max(outputs, key=lambda f: (f.magnitude_kwh, f.other_end)).other_end if outputs else None
            if target in geometry.frames:
                box = geometry.frames[target].box
                return box.x0 - 2 * constants.min_connection - own.x1, box.y1 + constants.tree_margin - own.y0, Direction.N
            return placed.x0 - own.x0, placed.y1 + constants.tree_margin - own.y0, Direction.N
        first_root = geometry.order[0]
        x_shift = geometry.frames[first_root].tail_x - local.frames[tree.root].tail_x
        return x_shift, placed.y0 - constants.tree_margin - own.y1, Direction.S

    @staticmethod
    def merge(geometry: Geometry, local: Geometry, dx: float, dy: float) -> None:
        """Add a tree placed in local coordinates to the geometry, shifted by (dx, dy) u."""
        for name in local.order:
            geometry.frames[name] = local.frames[name].moved(dx, dy)
            geometry.order.append(name)
            geometry.tree_of[name] = local.tree_of[name]
        geometry.edge_of.update(local.edge_of)
        for link_id, ((x_a, y_a), (x_b, y_b)) in local.connections.items():
            geometry.connections[link_id] = ((x_a + dx, y_a + dy), (x_b + dx, y_b + dy))

    @staticmethod
    def add_branches(graph: DrawnGraph, geometry: Geometry, sides: Mapping[str, Mapping[str, Side]], pass_inputs: PassInputs, adjustments: Adjustments) -> None:
        """Add the branch of every terminal flow: from its attachment outward, long enough for its arrowhead."""
        constants = pass_inputs.constants
        for node in graph.nodes:
            frame = geometry.frames[node.name]
            for flow in node.flows:
                if flow.kind is FlowKind.LINK:
                    continue
                attachment = geometry.attachments[flow.flow_id]
                side = sides[node.name][flow.flow_id]
                head_length = 0.5 * attachment.width + constants.shoulder
                is_cut = flow.kind is FlowKind.CUT
                length = constants.cut_stub if is_cut else max(constants.stub, head_length + 0.4)
                length += adjustments.stub.get(flow.flow_id, 0.0)
                start = frame.attach_point(side, attachment.offset)
                geometry.branches[flow.flow_id] = Branch(flow.flow_id, start, side.outward(frame.axis), length, attachment.width, flow.is_input, is_cut)


@dataclass(frozen=True)
class Collision:
    """Two footprint boxes of different nodes closer than their clearance: the nodes and the owner keys."""

    first: str
    second: str
    first_key: str
    second_key: str


class Collisions:
    """Finds collisions between the footprints of nodes and repairs them one slide step at a time."""

    @staticmethod
    def find(geometry: Geometry, constants: LayoutConstants) -> List[Collision]:
        """Return every pair of footprint boxes of two nodes that intersect within their clearance.

        Two trunks keep ``node_margin`` apart, everything else ``clearance``; a tree connection may touch its own
        two trunks. Pairs come in placement order, so the repair is deterministic.
        """
        footprints = {node: geometry.boxes_of(node, constants) for node in geometry.order}
        result: List[Collision] = []
        for i, first in enumerate(geometry.order):
            for second in geometry.order[i + 1:]:
                for key_a, box_a in footprints[first]:
                    for key_b, box_b in footprints[second]:
                        if Collisions.exempt(key_a, key_b, first, second, geometry):
                            continue
                        both_trunks = key_a.startswith("trunk:") and key_b.startswith("trunk:")
                        margin = constants.node_margin if both_trunks else constants.clearance
                        if box_a.inflated(margin / 2).intersects(box_b.inflated(margin / 2)):
                            result.append(Collision(first, second, key_a, key_b))
        return result

    @staticmethod
    def exempt(key_a: str, key_b: str, first: str, second: str, geometry: Geometry) -> bool:
        """Return whether two footprint boxes may touch: a tree connection and either trunk it joins."""
        for key, other in ((key_a, key_b), (key_b, key_a)):
            if key.startswith("link:") and other.startswith("trunk:"):
                link_id = int(key.split(":", 1)[1])
                edge = next((e for e in geometry.edge_of.values() if e.link_id == link_id), None)
                if edge is not None and other[len("trunk:"):] in (edge.anchor, edge.placed):
                    return True
        del first, second  # the nodes are implied by the keys
        return False

    @staticmethod
    def repair(graph: DrawnGraph, geometry: Geometry, collisions: Sequence[Collision], adjustments: Adjustments, constants: LayoutConstants) -> None:
        """Apply one slide step for every distinct move the collisions call for.

        For two nodes of one tree: when the two branches below their lowest common ancestor hang from the same
        lateral side, the later one in that side's order gets more space before it (or the ancestor a longer trunk,
        when one is an input and the other an output); otherwise the later node's branch gets a longer tree
        connection. For two trees, the later tree slides one step further away.
        """
        moves = set()
        for collision in collisions:
            moves.add(Collisions.move_for(graph, geometry, collision))
        for kind, key in sorted(moves):
            if kind == "slide":
                adjustments.tree_slide[key] = adjustments.tree_slide.get(key, 0) + 1
            elif kind == "gap":
                Adjustments.add(adjustments.gap_before, key, constants.slide)
            elif kind == "length":
                Adjustments.add(adjustments.length, key, constants.slide)
            else:
                Adjustments.add(adjustments.connection, key, constants.slide)

    @staticmethod
    def move_for(graph: DrawnGraph, geometry: Geometry, collision: Collision) -> Tuple[str, str]:
        """Return the move that separates one collision, as (kind, key): slide, gap, length or connection."""
        first, second = collision.first, collision.second
        if geometry.tree_of[first] != geometry.tree_of[second]:
            later = max(geometry.tree_of[first], geometry.tree_of[second], key=geometry.order.index)
            return "slide", later
        path_a, path_b = Collisions.path_to_root(geometry, first), Collisions.path_to_root(geometry, second)
        common = next(node for node in path_b if node in path_a)
        branch_b = Collisions.child_towards(path_b, common) or second
        branch_a = Collisions.child_towards(path_a, common)
        if branch_a is None:
            return "connection", branch_b
        edge_a, edge_b = geometry.edge_of[branch_a], geometry.edge_of[branch_b]
        key_a = Collisions.anchor_key(graph, common, edge_a.link_id)
        key_b = Collisions.anchor_key(graph, common, edge_b.link_id)
        att_a, att_b = geometry.attachments[key_a], geometry.attachments[key_b]
        if att_a.side is att_b.side and att_a.side in (Side.LEFT, Side.RIGHT):
            flow_a = next(f for f in graph.node(common).flows if f.link_id == edge_a.link_id)
            flow_b = next(f for f in graph.node(common).flows if f.link_id == edge_b.link_id)
            if flow_a.is_input != flow_b.is_input:
                return "length", common
            length = geometry.frames[common].length
            # Inputs are spaced from the tail and outputs from the head: the later of the two is the farther one.
            distance_a = att_a.offset if flow_a.is_input else length - att_a.offset
            distance_b = att_b.offset if flow_b.is_input else length - att_b.offset
            return "gap", (flow_a if distance_a > distance_b else flow_b).flow_id
        return "connection", branch_b

    @staticmethod
    def path_to_root(geometry: Geometry, node: str) -> List[str]:
        """Return the node and its anchors up to its tree's root, nearest first."""
        path = [node]
        while path[-1] in geometry.edge_of:
            path.append(geometry.edge_of[path[-1]].anchor)
        return path

    @staticmethod
    def child_towards(path: Sequence[str], ancestor: str) -> Optional[str]:
        """Return the node just below ``ancestor`` on a path to the root, None when the path starts at the ancestor."""
        index = path.index(ancestor)
        return path[index - 1] if index > 0 else None

    @staticmethod
    def anchor_key(graph: DrawnGraph, node: str, link_id: int) -> str:
        """Return the attachment key of a node's end of a link."""
        flow = next(f for f in graph.node(node).flows if f.link_id == link_id)
        return f"{flow.flow_id}@{link_id}"
