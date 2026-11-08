"""The layout engine of the Sankey figure: from the run's inputs to a complete layout with its faults.

The engine builds the drawn graph, picks the scale, then repeats: place the trees (repairing collisions between
nodes one slide step at a time), route the cross-links, place the labels and check for overlaps; labels that still
overlap grow their branch, connection or trunk and the layout is computed again, at most ``max_growth_rounds``
times. Nothing is read from a file and nothing depends on set iteration, so the same inputs give the same layout in
every process.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

from hisim.postprocessing.energy_balance.figure.geometry import Box
from hisim.postprocessing.energy_balance.figure.graph import DrawnGraph, Flow, FlowKind, GraphBuilder
from hisim.postprocessing.energy_balance.figure.inputs import SankeyInputs
from hisim.postprocessing.energy_balance.figure.labels import Candidates, LabelPlacer, LabelSpec, Overlap, OverlapCheck, PlacedLabel, TextBlock, TextMeasure
from hisim.postprocessing.energy_balance.figure.layout import Adjustments, LayoutConstants, Scale
from hisim.postprocessing.energy_balance.figure.metrics import Metrics
from hisim.postprocessing.energy_balance.figure.placement import Collisions, Geometry, PassInputs, Placement
from hisim.postprocessing.energy_balance.figure.routing import Obstacle, Port, Route, RouteRequest, Router
from hisim.postprocessing.energy_balance.figure.style import NodeStyle, SankeyStyle


@dataclass(frozen=True)
class Fault:
    """A layout fault: its kind and a sentence that says what failed."""

    kind: str
    message: str


@dataclass
class Layout:
    """A complete layout: everything the renderer draws and the layout file records.

    Attributes:
        title: The figure's title.
        graph: The drawn graph.
        kwh_per_unit: The scale, in kWh per u of band width.
        min_band_kwh: The energy drawn at the minimum band width, in kWh.
        geometry: Trunks, attachments, branches and tree connections.
        routes: The route of every cross-link, by link id.
        labels: Every placed label.
        styles: The title and colour of every node.
        bands: Every band's box, with its owner key, as the overlap check saw them.
        overlaps: The overlaps left after the last growth round.
        faults: The faults (overlaps after the last round included).
        canvas: The box around everything drawn, plus the margin.
        caption: The caption lines.
        rounds: How many growth rounds the layout took.
        inflated: The ids of the flows drawn at the minimum band width.
    """

    title: str
    graph: DrawnGraph
    kwh_per_unit: float
    min_band_kwh: float
    geometry: Geometry
    routes: Dict[int, Route]
    labels: List[PlacedLabel]
    styles: Dict[str, NodeStyle]
    bands: List[Tuple[str, Box]]
    overlaps: List[Overlap]
    faults: List[Fault]
    canvas: Box
    caption: List[str] = field(default_factory=list)
    rounds: int = 0
    inflated: List[str] = field(default_factory=list)

    @property
    def nothing_to_draw(self) -> bool:
        """Whether the view has no drawn node (a run that declares no energy port); such a run gets no figure."""
        return not self.graph.nodes


class LayoutEngine:
    """Computes the layout of one run's ``overall`` view."""

    #: Names are wrapped to lines of this many characters in the second set of label candidates.
    WRAP_CHARACTERS: int = 18
    #: Slide steps a further tree moves away when a route to or from it failed.
    ROUTE_SLIDE_STEPS: int = 2

    @staticmethod
    def run(inputs: SankeyInputs, constants: Optional[LayoutConstants] = None, style: Optional[SankeyStyle] = None) -> Layout:
        """Return the layout of a run, with every fault found.

        Args:
            inputs: The run's inputs.
            constants: The layout constants (the defaults when omitted).
            style: The presentation table (the one beside the module when omitted).
        """
        constants = constants or LayoutConstants()
        style = style or SankeyStyle.load()
        graph = GraphBuilder.build(inputs)
        widest = max((f.magnitude_kwh for node in graph.nodes for f in node.flows), default=1.0)
        kwh_per_unit = Scale.kwh_per_unit(widest, constants.widest_band_in_units)
        min_band_kwh = Scale.min_band_kwh(kwh_per_unit, constants)
        measure = TextMeasure(constants)
        styles = {n.name: style.node_style(n.name, n.class_name, graph.roles[n.name]) for n in graph.nodes}
        titles = LayoutEngine.title_blocks(graph, inputs, styles, constants)
        link_blocks = {
            link.link_id: LayoutEngine.link_block(graph, link.link_id, style, inputs.class_of, (kwh_per_unit, min_band_kwh, constants)) for link in graph.links
        }
        pass_inputs = PassInputs(
            kwh_per_unit=kwh_per_unit,
            min_band_kwh=min_band_kwh,
            constants=constants,
            title_width={name: measure.size(block)[0] for name, block in titles.items()},
            link_label_width={key: measure.size(block)[0] for key, block in link_blocks.items()},
            link_label_height={key: measure.size(block)[1] for key, block in link_blocks.items()},
        )
        adjustments = Adjustments()
        faults: List[Fault] = []
        layout: Optional[Layout] = None
        for growth_round in range(constants.max_growth_rounds + 1):
            geometry, placement_faults = LayoutEngine.place(graph, pass_inputs, adjustments)
            routes = LayoutEngine.route_all(graph, geometry, constants)
            bands, owners = LayoutEngine.bands(graph, geometry, routes, constants)
            specs = LayoutEngine.label_specs(graph, inputs, geometry, routes, titles, link_blocks, style, measure, pass_inputs)
            labels = LabelPlacer.place(specs, bands)
            overlaps = OverlapCheck.labels(labels, bands) + OverlapCheck.bands(bands, owners)
            route_faults = [
                Fault("route", f"no clear route for link {graph.links[k].label!r} from {graph.links[k].source} to {graph.links[k].target}")
                for k, r in routes.items()
                if r.shape == "failed"
            ]
            layout = Layout(
                title=f"{inputs.title}: energy flows over the run",
                graph=graph,
                kwh_per_unit=kwh_per_unit,
                min_band_kwh=min_band_kwh,
                geometry=geometry,
                routes=routes,
                labels=labels,
                styles=styles,
                bands=bands,
                overlaps=overlaps,
                faults=faults + placement_faults + route_faults,
                canvas=LayoutEngine.canvas(bands, labels, constants),
                rounds=growth_round,
                inflated=sorted(a.flow_id.split("@", 1)[0] for a in geometry.attachments.values() if a.inflated),
            )
            if (not overlaps and not route_faults) or growth_round == constants.max_growth_rounds:
                break
            LayoutEngine.grow(labels, overlaps, adjustments, constants)
            LayoutEngine.slide_for_routes(graph, geometry, routes, adjustments)
        assert layout is not None  # the loop runs at least once
        if layout.overlaps:
            layout.faults.append(Fault("overlap", f"{len(layout.overlaps)} overlaps left after {constants.max_growth_rounds} growth rounds"))
        layout.caption = LayoutEngine.caption(layout, inputs)
        return layout

    @staticmethod
    def place(graph: DrawnGraph, pass_inputs: PassInputs, adjustments: Adjustments) -> Tuple[Geometry, List[Fault]]:
        """Place the trees and repair collisions between nodes, one slide step per round, at most ``max_slides`` rounds."""
        constants = pass_inputs.constants
        for _ in range(constants.max_slides):
            geometry = Placement.compute(graph, pass_inputs, adjustments)
            collisions = Collisions.find(geometry, constants)
            if not collisions:
                return geometry, []
            Collisions.repair(graph, geometry, collisions, adjustments, constants)
        geometry = Placement.compute(graph, pass_inputs, adjustments)
        names = sorted({f"{c.first}/{c.second}" for c in Collisions.find(geometry, constants)})
        return geometry, [Fault("placement", f"no clear position after {constants.max_slides} slide rounds: {', '.join(names)}")]

    @staticmethod
    def route_all(graph: DrawnGraph, geometry: Geometry, constants: LayoutConstants) -> Dict[int, Route]:
        """Route every cross-link (every link that is no tree connection), the widest first."""
        tree_links = {edge.link_id for edge in geometry.edge_of.values()}
        obstacles = [Obstacle(key, box, LayoutEngine.owners_of(graph, geometry, key)) for node in geometry.order for key, box in geometry.boxes_of(node, constants)]
        bounds = obstacles[0].box if obstacles else Box(0, 0, 1, 1)
        for obstacle in obstacles:
            bounds = bounds.union(obstacle.box)
        bounds = bounds.inflated(3.0)
        requests = []
        for link in graph.links:
            if link.link_id in tree_links:
                continue
            source = next(f for f in graph.node(link.source).flows if f.link_id == link.link_id)
            target = next(f for f in graph.node(link.target).flows if f.link_id == link.link_id)
            start_att = geometry.attachments[f"{source.flow_id}@{link.link_id}"]
            end_att = geometry.attachments[f"{target.flow_id}@{link.link_id}"]
            source_frame, target_frame = geometry.frames[link.source], geometry.frames[link.target]
            start = Port(source_frame.attach_point(start_att.side, start_att.offset), start_att.side.outward(source_frame.axis))
            end = Port(target_frame.attach_point(end_att.side, end_att.offset), end_att.side.outward(target_frame.axis).opposite())
            requests.append(RouteRequest(link.link_id, start, end, start_att.width, (link.source, link.target)))
        routes: Dict[int, Route] = {}
        for request in sorted(requests, key=lambda r: (-r.width, r.link_id)):
            route = Router.route(request, obstacles, bounds, constants)
            routes[request.link_id] = route
            if route.shape != "failed":
                for k, box in enumerate(Router.segment_boxes(route.points, route.width)):
                    obstacles.append(Obstacle(f"link:{request.link_id}#{k}", box, request.nodes))
        return routes

    @staticmethod
    def owners_of(graph: DrawnGraph, geometry: Geometry, key: str) -> Tuple[str, ...]:
        """Return the nodes a band key belongs to: a trunk's or branch's node, a link's two ends."""
        kind, rest = key.split(":", 1)
        if kind == "link":
            link = graph.links[int(rest.split("#", 1)[0])]
            return link.source, link.target
        if kind == "branch":
            return (rest.split("|", 1)[0],)
        del geometry  # the key names the node itself
        return (rest,)

    @staticmethod
    def bands(graph: DrawnGraph, geometry: Geometry, routes: Dict[int, Route], constants: LayoutConstants) -> Tuple[List[Tuple[str, Box]], Dict[str, Tuple[str, ...]]]:
        """Return every band's box with its owner key, and the nodes of each key, for the label pass and the overlap check."""
        bands: List[Tuple[str, Box]] = []
        for node in geometry.order:
            bands.extend((key if not key.startswith("link:") else key + "#0", box) for key, box in geometry.boxes_of(node, constants))
        for link_id, route in sorted(routes.items()):
            if route.shape == "failed":
                continue
            bands.extend((f"link:{link_id}#{k}", box) for k, box in enumerate(Router.segment_boxes(route.points, route.width)))
        owners = {key: LayoutEngine.owners_of(graph, geometry, key) for key, _ in bands}
        return bands, owners

    @staticmethod
    def title_blocks(graph: DrawnGraph, inputs: SankeyInputs, styles: Dict[str, NodeStyle], constants: LayoutConstants) -> Dict[str, TextBlock]:
        """Return every node's title block: its title lines (bold) and its metric lines."""
        result = {}
        for node in graph.nodes:
            title_lines = tuple(styles[node.name].title.split("\n"))
            metric_lines = tuple(Metrics.node_lines(graph, node, inputs))
            result[node.name] = TextBlock(title_lines + metric_lines, constants.title_pt, len(title_lines))
        return result

    @staticmethod
    def value_text(flow: Flow, kwh_per_unit: float, min_band_kwh: float) -> str:
        """Return a flow's value line, with " †" when its band is drawn at the minimum width."""
        del kwh_per_unit  # the minimum band in kWh already holds the scale
        return Metrics.format_kwh(flow.value_kwh) + (" †" if flow.magnitude_kwh < min_band_kwh else "")

    @staticmethod
    def owner_class(flow: Flow, class_of: Mapping[str, str]) -> str:
        """Return the class of the component that owns a flow's port (named by the label's first part), "" if unknown."""
        return class_of.get(flow.label.split(".", 1)[0], "")

    @staticmethod
    def link_block(graph: DrawnGraph, link_id: int, style: SankeyStyle, class_of: Mapping[str, str], pass_constants: Tuple[float, float, LayoutConstants]) -> TextBlock:
        """Return a link's label: its display name (from the source's end) and its value, white and bold."""
        kwh_per_unit, min_band_kwh, constants = pass_constants
        link = graph.links[link_id]
        flow = next(f for f in graph.node(link.source).flows if f.link_id == link_id)
        lines = tuple(style.flow_name(flow, LayoutEngine.owner_class(flow, class_of)).split("\n"))
        return TextBlock((*lines, LayoutEngine.value_text(flow, kwh_per_unit, min_band_kwh)), constants.font_pt, len(lines) + 1, "white")

    @staticmethod
    def label_specs(
        graph: DrawnGraph,
        inputs: SankeyInputs,
        geometry: Geometry,
        routes: Dict[int, Route],
        titles: Dict[str, TextBlock],
        link_blocks: Dict[int, TextBlock],
        style: SankeyStyle,
        measure: TextMeasure,
        pass_inputs: PassInputs,
    ) -> List[LabelSpec]:
        """Return the label of every node title, terminal flow (but the solar cut) and link, with its candidates."""
        constants = pass_inputs.constants
        gap = constants.label_gap
        specs: List[LabelSpec] = []
        for node in graph.nodes:
            frame = geometry.frames[node.name]
            block = titles[node.name]
            specs.append(
                LabelSpec(
                    f"title:{node.name}", block, tuple(Candidates.title(frame, measure.size(block), gap)), (f"trunk:{node.name}",), 1e9, False, f"length:{node.name}"
                )
            )
            for flow in node.flows:
                if flow.kind in (FlowKind.LINK, FlowKind.CUT):
                    continue
                specs.append(LayoutEngine.terminal_spec(graph, inputs, geometry, flow, style, measure, pass_inputs))
        for link in graph.links:
            block = link_blocks[link.link_id]
            edge = next((e for e in geometry.edge_of.values() if e.link_id == link.link_id), None)
            if edge is not None:
                points: Sequence[Tuple[float, float]] = geometry.connections[link.link_id]
                keys: Tuple[str, ...] = (f"link:{link.link_id}#0",)
                anchor_flow = next(f for f in graph.node(edge.anchor).flows if f.link_id == link.link_id)
                anchor_side = geometry.attachments[f"{anchor_flow.flow_id}@{link.link_id}"].side
                # A connection from a lateral side lies between its siblings: more room comes from spreading them.
                lateral = anchor_side.value in ("left", "right")
                grows = f"gap:{anchor_flow.flow_id}" if lateral else f"connection:{edge.placed}"
            else:
                route = routes[link.link_id]
                points = route.points
                keys = tuple(f"link:{link.link_id}#{k}" for k in range(len(points) - 1))
                grows = f"length:{link.source}"
            width = geometry.link_width(link.link_id)
            candidates = Candidates.link(points, width, measure.size(block), gap, inside_allowed=True)
            inside = (
                bool(candidates)
                and Box.around(points[0][0], points[0][1], points[-1][0], points[-1][1]).inflated(width).contains(candidates[0].box)
                and LayoutEngine.inside_fits(width, measure.size(block), gap)
            )
            exempt = keys + (f"trunk:{link.source}", f"trunk:{link.target}") if inside else ()
            specs.append(LabelSpec(f"link:{link.link_id}", block, tuple(candidates), exempt, width, inside, grows))
        return specs

    @staticmethod
    def inside_fits(width: float, size: Tuple[float, float], gap: float) -> bool:
        """Return whether a label of the given size can be written inside a band of the given width."""
        return width >= size[1] + gap

    @staticmethod
    def terminal_spec(
        graph: DrawnGraph, inputs: SankeyInputs, geometry: Geometry, flow: Flow, style: SankeyStyle, measure: TextMeasure, pass_inputs: PassInputs
    ) -> LabelSpec:
        """Return the label of a terminal flow: name and value, red with a reason for a residual of a faulty node."""
        constants = pass_inputs.constants
        name = style.flow_name(flow, LayoutEngine.owner_class(flow, inputs.class_of))
        value = LayoutEngine.value_text(flow, pass_inputs.kwh_per_unit, pass_inputs.min_band_kwh)
        color = "#1a1a1a"
        lines: Tuple[str, ...] = (*name.split("\n"), value)
        if flow.kind is FlowKind.RESIDUAL:
            reason = LayoutEngine.residual_reason(graph, inputs, flow.node)
            if reason:
                color = "#c62828"
                lines = (*name.split("\n"), reason, value)
        block = TextBlock(lines, constants.font_pt, 0, color)
        wrapped = TextBlock((*Candidates.wrapped(name, LayoutEngine.WRAP_CHARACTERS).split("\n"), *lines[len(name.split("\n")) :]), constants.font_pt, 0, color)
        branch = geometry.branches[flow.flow_id]
        candidates = Candidates.terminal(branch, [(measure.size(block), block.lines), (measure.size(wrapped), wrapped.lines)], constants.label_gap)
        del graph
        return LabelSpec(f"flow:{flow.flow_id}", block, tuple(candidates), (f"branch:{flow.flow_id}",), branch.width, False, f"stub:{flow.flow_id}")

    @staticmethod
    def residual_reason(graph: DrawnGraph, inputs: SankeyInputs, node: str) -> str:
        """Return why a node's residual is an error ("undeclared: no energy ports", "balance does not close"), else ""."""
        if graph.node(node).kind == "undeclared":
            return "undeclared: no energy ports"
        if inputs.verdict_of.get(node) == "does_not_close":
            return "balance does not close"
        return ""

    @staticmethod
    def grow(labels: Sequence[PlacedLabel], overlaps: Sequence[Overlap], adjustments: Adjustments, constants: LayoutConstants) -> None:
        """Lengthen the branch, connection or trunk of every label that overlaps something, by one growth step."""
        overlapping = {o.first for o in overlaps if o.first.startswith(("flow:", "link:", "title:"))}
        overlapping |= {o.second for o in overlaps if o.kind == "label/label"}
        for label in labels:
            if label.key not in overlapping:
                continue
            kind, key = label.grows.split(":", 1)
            if kind == "stub":
                Adjustments.add(adjustments.stub, key, constants.grow)
                Adjustments.add(adjustments.length, key.split("|", 1)[0], constants.grow)
            elif kind == "gap":
                Adjustments.add(adjustments.gap_before, key, constants.grow)
            elif kind == "connection":
                Adjustments.add(adjustments.connection, key, constants.grow)
            else:
                Adjustments.add(adjustments.length, key, constants.grow)

    @staticmethod
    def slide_for_routes(graph: DrawnGraph, geometry: Geometry, routes: Dict[int, Route], adjustments: Adjustments) -> None:
        """Slide the further tree at either end of every failed route two steps further away from the chain.

        A route between two trees most often fails for want of a corridor between them; moving the further tree
        away opens one. A failed route inside the chain's tree moves nothing.
        """
        first_root = geometry.order[0] if geometry.order else ""
        for link_id, route in sorted(routes.items()):
            if route.shape != "failed":
                continue
            link = graph.links[link_id]
            for node in (link.source, link.target):
                root = geometry.tree_of[node]
                if root != first_root:
                    adjustments.tree_slide[root] = adjustments.tree_slide.get(root, 0) + LayoutEngine.ROUTE_SLIDE_STEPS
                    break

    @staticmethod
    def canvas(bands: Sequence[Tuple[str, Box]], labels: Sequence[PlacedLabel], constants: LayoutConstants) -> Box:
        """Return the box around every band and label, grown by the canvas margin."""
        boxes = [box for _, box in bands] + [label.box for label in labels]
        if not boxes:
            return Box(0, 0, 10, 5)
        result = boxes[0]
        for box in boxes[1:]:
            result = result.union(box)
        return result.inflated(constants.canvas_margin)

    @staticmethod
    def caption(layout: Layout, inputs: SankeyInputs) -> List[str]:
        """Return the caption: data source, scale, period, PV note, balance verdict, the † note and the key results."""
        days = inputs.run_hours / 24
        scale = Metrics.format_kwh(layout.kwh_per_unit).replace(" ", " ") if layout.kwh_per_unit >= 10 else f"{layout.kwh_per_unit:g} kWh"
        first = (
            f"Energy over the run ({days:.0f} days at {inputs.seconds_per_timestep} s steps) from the run's energy balance, overall view. "
            f"Band width: 1 unit = {scale}. Arrows show direction; no signs. "
            "A PV system is drawn from its AC output (its sunlight split stays out). "
            f"Balance verdict of the run: {inputs.verdict or 'unknown'}."
        )
        if layout.inflated:
            first += f" † drawn at the minimum width of {LayoutConstants().min_band_px:g} px, not to scale."
        lines = [first]
        results = Metrics.results_line(layout.graph, inputs)
        if results:
            lines.append(results)
        return lines
