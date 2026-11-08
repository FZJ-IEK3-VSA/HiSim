"""Direct tests of the Sankey figure's geometry, sizes, placement, routing, labels, layout engine and renderer.

The small cases are built by hand; the engine's glue functions run on the hand-built heat pump house of
``test_sankey_figure_graph.py``, whose layout is computed once per module.
"""

from pathlib import Path
import json

import pytest

from hisim.postprocessing.energy_balance.figure import draw_overall
from hisim.postprocessing.energy_balance.figure.engine import Layout, LayoutEngine
from hisim.postprocessing.energy_balance.figure.geometry import Box, Direction, Side
from hisim.postprocessing.energy_balance.figure.graph import FlowKind
from hisim.postprocessing.energy_balance.figure.labels import Candidate, Candidates, LabelPlacer, LabelSpec, Overlap, OverlapCheck, PlacedLabel, TextBlock, TextMeasure
from hisim.postprocessing.energy_balance.figure.layout import Adjustments, Branch, Frame, LayoutConstants, Scale, Sizes
from hisim.postprocessing.energy_balance.figure.orientation import Orientation
from hisim.postprocessing.energy_balance.figure.placement import Collision, Collisions, PassInputs, Placement
from hisim.postprocessing.energy_balance.figure.render import LayoutFile, SankeyFigure
from hisim.postprocessing.energy_balance.figure.routing import GridSearch, Obstacle, Port, Route, RouteRequest, Router
from hisim.postprocessing.energy_balance.figure.style import SankeyStyle
from tests.test_sankey_figure_graph import Views

CONSTANTS = LayoutConstants()


@pytest.fixture(name="layout", scope="module")
def fixture_layout() -> Layout:
    """The layout of the hand-built heat pump house."""
    return LayoutEngine.run(Views.heat_pump_house())


def pass_inputs_of(layout: Layout) -> PassInputs:
    """Return pass inputs for the house without text, at the layout's scale."""
    return PassInputs(layout.kwh_per_unit, layout.min_band_kwh, CONSTANTS, {}, {}, {})


# geometry


@pytest.mark.base
def test_direction_turns_and_vectors() -> None:
    """Turning left from east gives north, right gives south, half a turn west; east runs along +x."""
    assert Direction.E.turned_left() is Direction.N
    assert Direction.E.turned_right() is Direction.S
    assert Direction.N.opposite() is Direction.S
    assert Direction.W.vector == (-1.0, 0.0)
    assert Direction.W.is_horizontal and not Direction.S.is_horizontal


@pytest.mark.base
def test_side_outward_and_facing() -> None:
    """The right side of an eastward trunk faces south; for a southward trunk east is its left side."""
    assert Side.RIGHT.outward(Direction.E) is Direction.S
    assert Side.TAIL.outward(Direction.S) is Direction.N
    assert Side.facing(Direction.E, Direction.S) is Side.LEFT


@pytest.mark.base
def test_box_operations() -> None:
    """Boxes that touch do not intersect; contained, inflated, shifted, united and overlapping boxes as expected."""
    a, b = Box(0, 0, 2, 2), Box(2, 0, 3, 1)
    assert not a.intersects(b)
    assert a.intersects(Box(1, 1, 3, 3))
    assert a.contains(Box(0.5, 0.5, 1, 1))
    assert a.inflated(1) == Box(-1, -1, 3, 3)
    assert a.shifted(1, 2) == Box(1, 2, 3, 4)
    assert a.union(b) == Box(0, 0, 3, 2)
    assert a.overlap_area(Box(1, 1, 3, 3)) == 1.0
    assert Box.around(2, 3, 0, 1) == Box(0, 1, 2, 3)
    assert (a.width, a.height, a.centre) == (2, 2, (1.0, 1.0))


# layout


@pytest.mark.base
@pytest.mark.parametrize("widest_kwh, expected", [(26315.0, 5000.0), (600.0, 100.0), (7.0, 1.0), (1400.0, 200.0), (0.0, 1.0)])
def test_scale_series(widest_kwh: float, expected: float) -> None:
    """The scale is the smallest of 1, 2, 5 x 10^n that keeps the widest band within 7 u."""
    assert Scale.kwh_per_unit(widest_kwh, 7.0) == expected


@pytest.mark.base
def test_scale_refuses_a_zero_limit_and_gives_the_minimum_band() -> None:
    """A limit of 0 u is refused; 2 px at 30 px/u and 100 kWh/u stand for 6.7 kWh."""
    with pytest.raises(ValueError):
        Scale.kwh_per_unit(10.0, 0.0)
    assert Scale.min_band_kwh(100.0, CONSTANTS) == pytest.approx(6.667, abs=1e-3)


@pytest.mark.base
def test_drawn_width_inflates_small_bands() -> None:
    """6,000 kWh at 4,000 kWh/u is 1.5 u; 5 kWh below a 260 kWh minimum is drawn at the minimum and flagged."""
    assert Sizes.drawn_width(-6000.0, 4000.0, 260.0) == (1.5, False)
    assert Sizes.drawn_width(5.0, 4000.0, 260.0) == (0.065, True)


@pytest.mark.base
def test_stack_offsets_and_gaps() -> None:
    """A stack is centred, first band leftmost; two links get no gap, a branch next to anything does."""
    assert Sizes.stack_offsets([2.0, 1.0], [0.0]) == [0.5, -1.0]
    assert Sizes.stack_offsets([2.0, 1.0], [1.0]) == [1.0, -1.5]
    assert Sizes.stack_gaps([True, True, False], 0.3) == [0.0, 0.3]


@pytest.mark.base
def test_lateral_offsets_and_side_length() -> None:
    """Inputs are spaced from the tail, outputs from the head; a side needs a gap before, between and after its bands."""
    assert Sizes.lateral_offsets([1.0, 2.0], [0.0, 0.0], 0.5, True, 10.0) == [1.0, 3.0]
    assert Sizes.lateral_offsets([1.0, 2.0], [0.0, 1.0], 0.5, False, 10.0) == [9.0, 6.0]
    assert Sizes.side_length([1.0, 2.0], [0.0, 1.0], 0.5) == 5.5


@pytest.mark.base
def test_adjustments_add() -> None:
    """Adding to a missing entry starts from zero."""
    table: dict = {}
    Adjustments.add(table, "a", 0.5)
    Adjustments.add(table, "a", 0.5)
    assert table == {"a": 1.0}


@pytest.mark.base
def test_frame_points_and_attachments() -> None:
    """A southward trunk's left side faces east; a frame placed by a side point puts that point where asked."""
    frame = Frame("B", Direction.S, 0.0, 0.0, 4.0, 2.0)
    assert frame.point(1.0, 1.0) == (1.0, -1.0)
    assert frame.box == Box(-1.0, -4.0, 1.0, 0.0)
    assert frame.attach_point(Side.LEFT, 2.0) == (1.0, -2.0)
    placed = Frame.with_attach("B", Direction.E, (4.0, 2.0), Side.RIGHT, 1.0, (5.0, 5.0))
    assert placed.attach_point(Side.RIGHT, 1.0) == pytest.approx((5.0, 5.0))
    assert placed.moved(1.0, 0.0).tail_x == placed.tail_x + 1.0


@pytest.mark.base
def test_branch_tip_and_box() -> None:
    """An eastward output of width 1, 2 u long, ends at x = 2 and covers its arrowhead's shoulders."""
    branch = Branch("f", (0.0, 0.0), Direction.E, 2.0, 1.0, False, False)
    assert branch.tip == (2.0, 0.0)
    assert branch.box(0.1) == Box(0.0, -0.6, 2.0, 0.6)
    assert Branch("f", (0.0, 0.0), Direction.S, 2.0, 1.0, True, False).box(0.1) == Box(-0.5, -2.0, 0.5, 0.0)


# placement


@pytest.mark.base
def test_axis_facing() -> None:
    """For the tail to face north the axis is S; for the right side to face south the axis is E."""
    assert Placement.axis_facing(Side.TAIL, Direction.N) is Direction.S
    assert Placement.axis_facing(Side.RIGHT, Direction.S) is Direction.E


@pytest.mark.base
def test_tree_flows_and_axes(layout: Layout) -> None:
    """Every placed node knows the flow it hangs by; the battery hangs below the meter and points south."""
    graph = layout.graph
    flows = Placement.tree_flows(graph)
    assert flows["Battery"] == "Battery|Battery.ChargingPower"
    assert "Meter" not in flows
    sides = {node.name: Orientation.sides(graph, node, flows.get(node.name)) for node in graph.nodes}
    axes = Placement.axes(graph, sides, flows)
    assert axes["Battery"] is Direction.S
    assert axes["HeatPump"] is Direction.E


@pytest.mark.base
def test_node_size_and_attachment_key(layout: Layout) -> None:
    """The meter's width is its larger side sum; every flow of it gets an attachment, a link keyed with its id."""
    graph = layout.graph
    meter = graph.node("Meter")
    sides = {f.flow_id: layout.geometry.attachments[Placement.attachment_key(meter, f.flow_id)].side for f in meter.flows}
    (length, width), attachments = Placement.node_size(graph, meter, sides, Direction.E, Placement.tree_flows(graph), pass_inputs_of(layout), Adjustments())
    assert width == pytest.approx(max(175.0, 175.0) / layout.kwh_per_unit)
    assert length >= CONSTANTS.min_trunk
    assert len(attachments) == len(meter.flows)
    assert Placement.attachment_key(meter, "Meter|PV.ElectricityOutput") == "Meter|PV.ElectricityOutput@0"


@pytest.mark.base
def test_link_attachment_and_connection_length(layout: Layout) -> None:
    """A link's end is found at either node; a connection is long enough for its label, at least the minimum."""
    graph = layout.graph
    sizes = {n.name: ((1.0, 1.0), {k: a for k, a in layout.geometry.attachments.items() if k.split("|", 1)[0] == n.name}) for n in graph.nodes}
    assert Placement.link_attachment(graph, sizes, "Meter", 0).side is Side.TAIL
    short = PassInputs(1.0, 0.1, CONSTANTS, {}, {0: 0.5}, {0: 0.5})
    long = PassInputs(1.0, 0.1, CONSTANTS, {}, {0: 5.0}, {0: 0.5})
    assert Placement.connection_length(0, 1.0, short) == CONSTANTS.min_connection
    assert Placement.connection_length(0, 1.0, long) == 5.0 + 2 * CONSTANTS.title_pad


@pytest.mark.base
def test_compute_place_tree_and_merge(layout: Layout) -> None:
    """A pass places every node; a tree placed locally and merged with a shift moves as a whole."""
    graph = layout.graph
    geometry = Placement.compute(graph, pass_inputs_of(layout), Adjustments())
    assert set(geometry.frames) == {node.name for node in graph.nodes}
    assert geometry.order[0] == "Meter"
    shifted = type(geometry)()
    Placement.merge(shifted, geometry, 1.0, 2.0)
    assert shifted.frames["Meter"].tail_x == geometry.frames["Meter"].tail_x + 1.0
    local = Placement.place_tree(
        graph,
        graph.trees[0],
        {n: f.axis for n, f in geometry.frames.items()},
        {n: ((f.length, f.width), geometry.attachments) for n, f in geometry.frames.items()},
        geometry,
        pass_inputs_of(layout),
        Adjustments(),
    )
    assert local.frames["Meter"].tail_x == 0.0


@pytest.mark.base
def test_add_branches_and_further_tree_offset(layout: Layout) -> None:
    """Every terminal flow gets a branch long enough for its arrowhead; a further tree goes below and slides down."""
    graph = layout.graph
    geometry = layout.geometry
    for node in graph.nodes:
        for flow in node.flows:
            if flow.kind not in (FlowKind.LINK,):
                branch = geometry.branches[flow.flow_id]
                assert branch.length >= (CONSTANTS.cut_stub if flow.kind is FlowKind.CUT else CONSTANTS.stub)
    dx, dy, direction = Placement.further_tree_offset(graph, graph.trees[0], geometry, geometry, CONSTANTS)
    assert direction is Direction.S and dy < 0 and dx == 0.0
    fresh = type(geometry)(frames=dict(geometry.frames), attachments=geometry.attachments)
    Placement.add_branches(
        graph,
        fresh,
        {n.name: {f.flow_id: geometry.attachments[Placement.attachment_key(n, f.flow_id)].side for f in n.flows} for n in graph.nodes},
        pass_inputs_of(layout),
        Adjustments(),
    )
    assert set(fresh.branches) == set(geometry.branches)


@pytest.mark.base
def test_collisions_find_nothing_in_a_clean_layout(layout: Layout) -> None:
    """The finished layout has no collision; a tree connection may touch its own two trunks."""
    assert not Collisions.find(layout.geometry, CONSTANTS)
    link_id = layout.geometry.edge_of["Battery"].link_id
    assert Collisions.exempt(f"link:{link_id}", "trunk:Meter", "Meter", "Battery", layout.geometry)
    assert not Collisions.exempt(f"link:{link_id}", "trunk:Building", "Building", "Battery", layout.geometry)


@pytest.mark.base
def test_collision_moves(layout: Layout) -> None:
    """Two children on one side of the meter are spread (or the meter lengthened); a parent and its child are separated by a longer connection."""
    graph, geometry = layout.graph, layout.geometry
    move = Collisions.move_for(graph, geometry, Collision("Household", "Battery", "trunk:Household", "trunk:Battery"))
    assert move[0] in ("gap", "length")
    assert Collisions.move_for(graph, geometry, Collision("Meter", "Battery", "trunk:Meter", "trunk:Battery")) == ("connection", "Battery")
    adjustments = Adjustments()
    Collisions.repair(graph, geometry, [Collision("Meter", "Battery", "trunk:Meter", "trunk:Battery")], adjustments, CONSTANTS)
    assert adjustments.connection == {"Battery": CONSTANTS.slide}


@pytest.mark.base
def test_paths_and_anchor_keys(layout: Layout) -> None:
    """The battery's path climbs to the meter; the child below an ancestor is found; an anchor key names the link."""
    path = Collisions.path_to_root(layout.geometry, "Battery")
    assert path == ["Battery", "Meter"]
    assert Collisions.child_towards(path, "Meter") == "Battery"
    assert Collisions.child_towards(path, "Battery") is None
    link_id = layout.geometry.edge_of["Battery"].link_id
    assert Collisions.anchor_key(layout.graph, "Meter", link_id) == f"Meter|Battery.ChargingPower@{link_id}"


@pytest.mark.base
def test_geometry_boxes_and_bounding_box(layout: Layout) -> None:
    """A node's footprint holds its trunk, its branches and its tree connection; the bounding box holds them all."""
    keys = [key for key, _ in layout.geometry.boxes_of("Battery", CONSTANTS)]
    assert keys[0] == "trunk:Battery" and any(key.startswith("link:") for key in keys)
    box = layout.geometry.bounding_box(CONSTANTS)
    assert box is not None and box.contains(layout.geometry.frames["Building"].box)
    assert layout.geometry.link_width(0) == pytest.approx(100.0 / layout.kwh_per_unit)


# routing


def request(start: Port, end: Port, width: float = 0.5) -> RouteRequest:
    """Return a route request between two ports for the nodes A and B."""
    return RouteRequest(0, start, end, width, ("A", "B"))


@pytest.mark.base
def test_shapes() -> None:
    """Facing ports give a straight line, offset ones a Z, perpendicular ones an L."""
    straight = Router.shapes(Port((0.0, 0.0), Direction.E), Port((5.0, 0.0), Direction.E), 1.0)
    assert straight[0] == ("straight", [(0.0, 0.0), (5.0, 0.0)])
    zed = Router.shapes(Port((0.0, 0.0), Direction.E), Port((10.0, 2.0), Direction.E), 1.0)
    assert zed[0] == ("Z", [(0.0, 0.0), (5.0, 0.0), (5.0, 2.0), (10.0, 2.0)])
    ell = Router.shapes(Port((0, 0), Direction.E), Port((5, 5), Direction.N), 1.0)
    assert ell == [("L", [(0, 0), (5, 0), (5, 5)])]
    assert not Router.shapes(Port((0, 0), Direction.E), Port((-5, 5), Direction.N), 1.0)


@pytest.mark.base
def test_segment_boxes_cover_corners() -> None:
    """An L of width 1 gives two boxes that both reach into the corner square."""
    boxes = Router.segment_boxes([(0, 0), (4, 0), (4, 4)], 1.0)
    assert boxes == [Box(0, -0.5, 4.5, 0.5), Box(3.5, -0.5, 4.5, 4)]


@pytest.mark.base
def test_is_clear_and_may_touch() -> None:
    """A route through another node's trunk is not clear; it may run beside its own node's trunk but not its branch."""
    req = request(Port((0, 0), Direction.E), Port((10, 0), Direction.E))
    blocking = Obstacle("trunk:C", Box(4, -1, 5, 1), ("C",))
    beside = Obstacle("trunk:A", Box(0, 0.25, 3, 2), ("A",))
    branch = Obstacle("branch:A|x", Box(0, 0.25, 3, 2), ("A",))
    assert not Router.is_clear([(0, 0), (10, 0)], req, [blocking], 0.3)
    assert Router.is_clear([(0, 0), (10, 0)], req, [beside], 0.3)
    assert Router.may_touch(beside, req) and not Router.may_touch(branch, req)


@pytest.mark.base
def test_corner_radii() -> None:
    """A Z with a 1 u middle allows 0.5 u per corner; less room than the minimum radius gives None."""
    assert Router.corner_radii([(0, 0), (5, 0), (5, 1), (10, 1)], 0.64, 0.24) == (0.5, 0.5)
    assert Router.corner_radii([(0, 0), (5, 0), (5, 0.3), (10, 0.3)], 0.64, 0.24) is None


@pytest.mark.base
def test_small_routing_helpers() -> None:
    """Orthogonality, segment length and simplification of polylines."""
    assert Router.is_orthogonal([(0, 0), (1, 0), (1, 1)])
    assert not Router.is_orthogonal([(0, 0), (1, 1)])
    assert Router.distance((0, 0), (3, 0)) == 3
    assert Router.simplify([(0, 0), (1, 0), (2, 0), (2, 0), (2, 1)]) == [(0, 0), (2, 0), (2, 1)]


@pytest.mark.base
def test_route_takes_a_shape_or_searches_the_grid() -> None:
    """A clear straight line is taken; with a block in the way the grid search goes around it."""
    bounds = Box(-5, -10, 15, 10)
    clear = Router.route(request(Port((0, 0), Direction.E), Port((10, 0), Direction.E)), [], bounds, CONSTANTS)
    assert clear.shape == "straight"
    block = Obstacle("trunk:C", Box(4, -2, 6, 2), ("C",))
    around = Router.route(request(Port((0, 0), Direction.E), Port((10, 0), Direction.E)), [block], bounds, CONSTANTS)
    assert around.shape in ("routed", "Z")
    assert Router.is_clear(around.points, request(Port((0, 0), Direction.E), Port((10, 0), Direction.E)), [block], 0.0)


@pytest.mark.base
def test_grid_search_parts() -> None:
    """Blocked cells cover an obstacle grown by half the band; A* finds the bend-free way; ends attach exactly."""
    req = request(Port((0, 0), Direction.E), Port((10, 0), Direction.E))
    blocked = GridSearch.blocked_cells(req, [Obstacle("trunk:C", Box(1, -1, 2, 1), ("C",))], (0.0, 0.0), (20, 20), CONSTANTS)
    assert blocked.get((6, 0)) and not blocked.get((20, 0))
    path = GridSearch.astar({}, (0, 0), (4, 0), 0, 0, 3.0)
    assert path == [(0, 0), (1, 0), (2, 0), (3, 0), (4, 0)]
    joined = GridSearch.attach_ends(request(Port((0.0, 0.0), Direction.E), Port((10.0, 2.1), Direction.E)), [(1.0, 0.0), (5.0, 0.0), (5.0, 2.0), (9.0, 2.0)])
    assert joined[-1] == (10.0, 2.1)
    assert Router.is_orthogonal(joined)
    found = GridSearch.search(req, [Obstacle("trunk:C", Box(4, -2, 6, 2), ("C",))], Box(-5, -10, 15, 10), 1.0, CONSTANTS)
    assert found is not None
    assert found[0] == (0.0, 0.0)
    assert found[-1] == (10.0, 0.0)


# labels


@pytest.mark.base
def test_text_measure() -> None:
    """A wider text measures wider, two lines are twice as high as one, an empty line has no width."""
    measure = TextMeasure(CONSTANTS)
    one = measure.size(TextBlock(("Heat",), 9.0))
    two = measure.size(TextBlock(("Heat pump", "x"), 9.0))
    assert two[0] > one[0] and two[1] == pytest.approx(2 * one[1])
    assert measure.line_width_pt("", 9.0, False) == 0.0


@pytest.mark.base
def test_candidates() -> None:
    """A label beside a point is anchored away from it; branches, links and titles give their candidates in order."""
    east = Candidates.beside_point((0, 0), Direction.E, (2.0, 1.0), 0.1)
    assert east == Candidate(Box(0.1, -0.5, 2.1, 0.5), "left")
    branch = Branch("f", (0, 0), Direction.N, 2.0, 0.5, False, False)
    terminal = Candidates.terminal(branch, [((2.0, 1.0), ("a",)), ((1.0, 2.0), ("b", "c"))], 0.1)
    assert terminal[0].box == Box(-1.0, 2.1, 1.0, 3.1) and terminal[0].lines == ("a",)
    assert terminal[-1].lines == ("b", "c")
    link = Candidates.link([(0, 0), (10, 0)], 2.0, (3.0, 1.0), 0.1, inside_allowed=True)
    assert link[0].box == Box(3.5, -0.5, 6.5, 0.5)
    title = Candidates.title(Frame("N", Direction.E, 0, 0, 6, 2), (2.0, 1.0), 0.1)
    assert title[0].box == Box(2.0, -0.5, 4.0, 0.5)
    assert Candidates.wrapped("Appliance electricity not released indoors", 18) == "Appliance\nelectricity not\nreleased indoors"


@pytest.mark.base
def test_label_placer() -> None:
    """A label avoids a band by its second candidate; the repair pass and the counts see every overlap."""
    spec = LabelSpec("flow:x", TextBlock(("x",), 9.0), (Candidate(Box(0, 0, 1, 1), "left"), Candidate(Box(5, 0, 6, 1), "left")), (), 1.0, False, "stub:x")
    bands = [("trunk:A", Box(0, 0, 2, 2))]
    first = spec.candidates[0]
    assert LabelPlacer.score(first, first, spec, bands, []) == 1000.0
    placed = LabelPlacer.best(spec, bands, [])
    assert placed.box == Box(5, 0, 6, 1)
    assert LabelPlacer.place([spec], bands)[0].box == Box(5, 0, 6, 1)
    assert LabelPlacer.count(PlacedLabel("flow:x", spec.block, Box(0, 0, 1, 1), "left", False, "stub:x", ()), bands, []) == 1
    title = LabelSpec("title:A", spec.block, spec.candidates, ("trunk:A",), 1.0, False, "length:A")
    assert LabelPlacer.outside_exempt(title) == ("trunk:A",)
    assert not LabelPlacer.outside_exempt(spec)


@pytest.mark.base
def test_overlap_check() -> None:
    """Two labels over each other and a label over a band are found; a band touching its own trunk is not."""
    block = TextBlock(("x",), 9.0)
    labels = [PlacedLabel("flow:a", block, Box(0, 0, 2, 1), "left", False, "", ()), PlacedLabel("flow:b", block, Box(1, 0, 3, 1), "left", False, "", ())]
    found = OverlapCheck.labels(labels, [("trunk:C", Box(2.5, 0, 4, 1))])
    assert found == [Overlap("label/label", "flow:a", "flow:b"), Overlap("label/band", "flow:b", "trunk:C")]
    bands = [("trunk:A", Box(0, 0, 2, 2)), ("link:0#0", Box(1, 0, 5, 1)), ("trunk:C", Box(4, 0, 6, 2))]
    assert OverlapCheck.bands(bands, {"trunk:A": ("A",), "link:0#0": ("A", "B"), "trunk:C": ("C",)}) == [Overlap("band/band", "link:0#0", "trunk:C")]
    assert OverlapCheck.same_node_bands("link:3#0", "link:3#2")


# engine


@pytest.mark.base
def test_engine_runs_the_house_without_faults(layout: Layout) -> None:
    """The hand-built house lays out with no fault and no overlap, every flow attached once."""
    assert not layout.faults and not layout.overlaps
    flow_count = sum(len(node.flows) for node in layout.graph.nodes)
    assert len(layout.geometry.attachments) == flow_count
    assert not layout.nothing_to_draw


@pytest.mark.base
def test_engine_place_and_route_all(layout: Layout) -> None:
    """Placement repairs to no collision; every cross-link gets a route that is not failed."""
    geometry, faults = LayoutEngine.place(layout.graph, pass_inputs_of(layout), Adjustments())
    assert not faults and set(geometry.frames) == set(layout.geometry.frames)
    routes = LayoutEngine.route_all(layout.graph, layout.geometry, CONSTANTS)
    tree_links = {edge.link_id for edge in layout.geometry.edge_of.values()}
    assert set(routes) == {link.link_id for link in layout.graph.links} - tree_links
    assert all(route.shape != "failed" for route in routes.values())


@pytest.mark.base
def test_engine_owners_bands_and_canvas(layout: Layout) -> None:
    """Band keys name their nodes; the canvas holds every band and label plus the margin."""
    assert LayoutEngine.owners_of(layout.graph, layout.geometry, "branch:Battery|x") == ("Battery",)
    assert LayoutEngine.owners_of(layout.graph, layout.geometry, "link:0#1") == ("PV", "Meter")
    bands, owners = LayoutEngine.bands(layout.graph, layout.geometry, layout.routes, CONSTANTS)
    assert ("trunk:Meter", layout.geometry.frames["Meter"].box) in bands and owners["trunk:Meter"] == ("Meter",)
    canvas = LayoutEngine.canvas(bands, layout.labels, CONSTANTS)
    assert all(canvas.contains(box) for _, box in bands)
    assert LayoutEngine.canvas([], [], CONSTANTS) == Box(0, 0, 10, 5)


@pytest.mark.base
def test_engine_texts(layout: Layout) -> None:
    """Titles carry the metric lines; values carry † below the minimum band; a link's label names its port."""
    inputs = Views.heat_pump_house()
    style = SankeyStyle.load()
    titles = LayoutEngine.title_blocks(layout.graph, inputs, layout.styles, CONSTANTS)
    assert titles["HeatPump"].lines == ("HeatPump", "SPF 4.00 · ambient 75 %") and titles["HeatPump"].bold_lines == 1
    small = next(f for f in layout.graph.node("Battery").flows if f.kind is FlowKind.STORAGE)
    assert LayoutEngine.value_text(small, layout.kwh_per_unit, 5.0).endswith(" †")
    block = LayoutEngine.link_block(layout.graph, 0, style, {"PV": "PVSystem"}, (layout.kwh_per_unit, layout.min_band_kwh, CONSTANTS))
    assert block.lines == ("PV electricity (AC)", "100 kWh")
    assert LayoutEngine.owner_class(small, {"Battery": "Battery"}) == "Battery"
    assert LayoutEngine.inside_fits(2.0, (3.0, 1.0), 0.1) and not LayoutEngine.inside_fits(0.5, (3.0, 1.0), 0.1)


@pytest.mark.base
def test_engine_label_specs_and_terminal_spec(layout: Layout) -> None:
    """Every title, terminal flow but the cut, and link gets a label spec; a residual of an undeclared node is red."""
    inputs = Views.heat_pump_house()
    style = SankeyStyle.load()
    measure = TextMeasure(CONSTANTS)
    titles = LayoutEngine.title_blocks(layout.graph, inputs, layout.styles, CONSTANTS)
    blocks = {link.link_id: TextBlock(("x", "y"), 9.0) for link in layout.graph.links}
    specs = LayoutEngine.label_specs(layout.graph, inputs, layout.geometry, layout.routes, titles, blocks, style, measure, pass_inputs_of(layout))
    keys = {spec.key for spec in specs}
    assert "title:Meter" in keys and "flow:PV|cut" not in keys and "link:0" in keys
    flow = next(f for f in layout.graph.node("Buffer").flows if f.kind is FlowKind.LOSS)
    spec = LayoutEngine.terminal_spec(layout.graph, inputs, layout.geometry, flow, style, measure, pass_inputs_of(layout))
    assert spec.grows == f"stub:{flow.flow_id}" and spec.block.color == "#1a1a1a"


@pytest.mark.base
def test_engine_residual_reason_grow_and_slide(layout: Layout) -> None:
    """An undeclared node's residual says why; growth lengthens the stub of an overlapping label; a failed route in the chain's tree slides nothing."""
    inputs = Views.heat_pump_house()
    assert LayoutEngine.residual_reason(layout.graph, inputs, "Buffer") == ""
    adjustments = Adjustments()
    label = PlacedLabel("flow:Buffer|x", TextBlock(("x",), 9.0), Box(0, 0, 1, 1), "left", False, "stub:Buffer|x", ())
    LayoutEngine.grow([label], [Overlap("label/band", "flow:Buffer|x", "trunk:A")], adjustments, CONSTANTS)
    assert adjustments.stub == {"Buffer|x": CONSTANTS.grow} and adjustments.length == {"Buffer": CONSTANTS.grow}
    failed = {0: Route(0, ((0, 0), (1, 1)), 0.1, "failed", ())}
    LayoutEngine.slide_for_routes(layout.graph, layout.geometry, failed, adjustments)
    assert adjustments.tree_slide == {}


@pytest.mark.base
def test_engine_caption(layout: Layout) -> None:
    """The caption states the period, the scale and the verdict, and the † note when a band is inflated."""
    caption = LayoutEngine.caption(layout, Views.heat_pump_house())
    assert "365 days at 900 s steps" in caption[0] and "closes" in caption[0]
    assert ("†" in caption[0]) == bool(layout.inflated)


@pytest.mark.base
def test_engine_with_nothing_to_draw() -> None:
    """A view without drawn nodes gives an empty layout and no figure, not a crash."""
    layout = LayoutEngine.run(Views.inputs({"sun": "boundary"}, []))
    assert layout.nothing_to_draw and not layout.faults


# render


@pytest.mark.base
def test_branch_outline() -> None:
    """An eastward output of width 1, 2 u long, has its tip at (2, 0) and its shoulders at x = 1.4; an input has a notch, a cut is flat."""
    output = SankeyFigure.branch_outline(Branch("f", (0, 0), Direction.E, 2.0, 1.0, False, False), 0.1)
    assert (2.0, 0.0) in output and (1.4, 0.6) in output
    notch = SankeyFigure.branch_outline(Branch("f", (0, 0), Direction.E, 2.0, 1.0, True, False), 0.1)
    assert (1.5, 0.0) in notch
    assert len(SankeyFigure.branch_outline(Branch("f", (0, 0), Direction.E, 2.0, 1.0, True, True), 0.1)) == 4


@pytest.mark.base
def test_rounded_centre_line() -> None:
    """[(0, 0), (2, 0), (2, 2)] with radius 1 runs to (1, 0), turns around (1, 1) and ends at (2, 2)."""
    line, tangents = SankeyFigure.rounded_centre_line([(0, 0), (2, 0), (2, 2)], [1.0])
    assert line[1] == pytest.approx((1.0, 0.0))
    assert line[-2] == pytest.approx((2.0, 1.0))
    assert tangents[-1] == pytest.approx((0.0, 1.0))


@pytest.mark.base
def test_wrap_caption_and_rounding() -> None:
    """A long caption line wraps to the figure's width; coordinates round to 4 digits without a negative zero."""
    assert len(SankeyFigure.wrap_caption(["word " * 100], 1500.0)) == 3
    assert LayoutFile.rounded(-0.00001) == 0.0 and LayoutFile.rounded(1.234567) == 1.2346


@pytest.mark.base
def test_draw_write_and_layout_file(layout: Layout, tmp_path: Path) -> None:
    """The figure is drawn and written as PNG, PDF, SVG and the layout file, which records chain and nodes."""
    figure = SankeyFigure.draw(layout, CONSTANTS)
    assert figure.get_size_inches()[0] == pytest.approx(layout.canvas.width * CONSTANTS.px_per_unit / CONSTANTS.dpi)
    written = SankeyFigure.write(layout, tmp_path, CONSTANTS)
    assert sorted(path.name for path in written) == ["overall.layout.json", "overall.pdf", "overall.png", "overall.svg"]
    document = json.loads(LayoutFile.dumps(layout))
    assert document["chain"] == ["Meter", "HeatPump", "Buffer", "Building"] and document["faults"] == []
    assert SankeyFigure.link_width(layout, 0) == layout.geometry.link_width(0)


@pytest.mark.base
def test_draw_overall_writes_nothing_for_an_empty_view(tmp_path: Path) -> None:
    """``draw_overall`` writes the files for a drawable run and none for a run with nothing to draw."""
    _, written = draw_overall(Views.heat_pump_house(), tmp_path / "a")
    assert len(written) == 4
    layout, nothing = draw_overall(Views.inputs({"sun": "boundary"}, []), tmp_path / "b")
    assert not nothing and layout.nothing_to_draw


@pytest.mark.base
def test_draw_branch_band_and_route(layout: Layout) -> None:
    """Branches, bands and routes add patches to the axes, a failed route its two dashed stubs."""
    figure = SankeyFigure.draw(layout, CONSTANTS)
    axes = figure.get_axes()[0]
    before = len(axes.patches)
    flow_id = next(iter(layout.geometry.branches))
    SankeyFigure.draw_branch(axes, layout, flow_id, layout.geometry.branches[flow_id], CONSTANTS)
    SankeyFigure.draw_band(axes, [(0, 0), (2, 0), (2, 2)], [0.5], 0.4, "#000000")
    assert len(axes.patches) == before + 2
    lines = len(axes.lines)
    link_id = next(iter(layout.routes))
    SankeyFigure.draw_route(axes, layout, link_id, Route(link_id, ((0, 0), (3, 0)), 0.2, "failed", ()), CONSTANTS)
    assert len(axes.lines) == lines + 2
