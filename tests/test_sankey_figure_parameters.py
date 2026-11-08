"""Direct tests of the Sankey figure's geometry, library parameters, drawing edits and connectors.

The small cases are built by hand; the parameter builder runs on the hand-built heat pump house of
``test_sankey_figure_graph.py``. The four side orders of the library are read back from a sub-diagram it drew.
"""

import numpy as np
import pytest
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure

from hisim.postprocessing.energy_balance.figure.connectors import Bands, GridSearch, Obstacle, Port, RouteRequest, Router
from hisim.postprocessing.energy_balance.figure.drawing import SankeyBuild, SankeyBuildError
from hisim.postprocessing.energy_balance.figure.geometry import Box, Direction, Polygons, Side
from hisim.postprocessing.energy_balance.figure.graph import DrawnGraph, GraphBuilder, Role
from hisim.postprocessing.energy_balance.figure.parameters import (
    Adjustments,
    ConnectorParams,
    DiagramParams,
    FlowParams,
    FrameRule,
    LayoutConstants,
    ParameterBuilder,
    Parameters,
    Scale,
    SideOrder,
    TextSizes,
)
from tests.test_sankey_figure_graph import Views

CONSTANTS = LayoutConstants()


def new_axes() -> object:
    """Return fresh axes on an Agg figure."""
    figure = Figure()
    FigureCanvasAgg(figure)
    return figure.add_subplot()


@pytest.fixture(name="house", scope="module")
def fixture_house() -> DrawnGraph:
    """The drawn graph of the hand-built heat pump house."""
    return GraphBuilder.build(Views.heat_pump_house())


@pytest.fixture(name="parameters", scope="module")
def fixture_parameters(house: DrawnGraph) -> Parameters:
    """The house's parameters without adjustments or text."""
    styles = {node.name: (node.name, "#888888") for node in house.nodes}
    return ParameterBuilder.build(house, TextSizes({}, {}), Adjustments(), CONSTANTS, styles)


def flow(flow_id: str, value: float, orientation: int, side: Side = Side.TAIL) -> FlowParams:
    """Return a flow of the given value and orientation with a 1 u path."""
    return FlowParams(flow_id, value, value, orientation, 1.0, side)


# geometry


@pytest.mark.base
def test_direction_and_side() -> None:
    """Turning left from east gives north; the right side of an eastward trunk faces south; east is a southward trunk's left."""
    assert Direction.E.turned_left() is Direction.N and Direction.E.turned_right() is Direction.S and Direction.N.opposite() is Direction.S
    assert Direction.W.vector == (-1.0, 0.0) and Direction.W.is_horizontal
    assert Side.RIGHT.outward(Direction.E) is Direction.S
    assert Side.facing(Direction.E, Direction.S) is Side.LEFT


@pytest.mark.base
def test_box_operations() -> None:
    """Touching boxes do not intersect; contained, inflated, shifted, united and overlapping boxes as expected."""
    a, b = Box(0, 0, 2, 2), Box(2, 0, 3, 1)
    assert not a.intersects(b) and a.intersects(Box(1, 1, 3, 3))
    assert a.contains(Box(0.5, 0.5, 1, 1)) and a.inflated(1) == Box(-1, -1, 3, 3) and a.shifted(1, 2) == Box(1, 2, 3, 4)
    assert a.union(b) == Box(0, 0, 3, 2) and a.overlap_area(Box(1, 1, 3, 3)) == 1.0 and Box.around(2, 3, 0, 1) == Box(0, 1, 2, 3)
    assert (a.width, a.height, a.centre) == (2, 2, (1.0, 1.0))


@pytest.mark.base
def test_closed_path_keeps_every_corner() -> None:
    """A box's four corners give a closed path through all four (matplotlib would drop the last one)."""
    path = Polygons.closed_path(np.array([(0, 0), (2, 0), (2, 2), (0, 2)]))
    assert np.asarray(path.vertices).shape[0] == 5
    assert path.contains_point((1.9, 1.9)) and path.contains_point((0.1, 1.9))


# parameters


@pytest.mark.base
@pytest.mark.parametrize("widest_kwh, expected", [(26315.0, 4000.0), (600.0, 100.0), (7.0, 1.0), (1400.0, 200.0), (2700.0, 400.0), (0.0, 1.0)])
def test_scale_series(widest_kwh: float, expected: float) -> None:
    """The scale is the smallest of 1, 2, 4, 5 x 10^n that keeps the widest band within 7 u; the full year lands at 4,000."""
    assert Scale.kwh_per_unit(widest_kwh, 7.0) == expected


@pytest.mark.base
def test_scale_limits_and_minimum_band() -> None:
    """A limit of 0 u is refused; 2 px at 30 px/u stand for 267 kWh at 4,000 kWh/u; a small band is drawn at the minimum."""
    with pytest.raises(ValueError):
        Scale.kwh_per_unit(10.0, 0.0)
    assert Scale.min_band_kwh(4000.0, CONSTANTS) == pytest.approx(266.67, abs=0.01)
    assert Scale.drawn_kwh(-5.0, 267.0) == -267.0 and Scale.drawn_kwh(500.0, 267.0) == 500.0


@pytest.mark.base
def test_constants_pitch() -> None:
    """The library's pitch at a 110 degree head angle is tan(35 degrees)."""
    assert CONSTANTS.pitch == pytest.approx(0.7002, abs=1e-4)


@pytest.mark.base
def test_frame_rule() -> None:
    """Sides become orientations; the connecting orientation follows the hand layouts and refuses an opposed axis."""
    assert FrameRule.up(Direction.S) is Direction.E
    assert [FrameRule.orientation(side) for side in (Side.TAIL, Side.HEAD, Side.LEFT, Side.RIGHT)] == [0, 0, 1, -1]
    assert FrameRule.direction(Direction.E, -1) is Direction.S and FrameRule.direction(Direction.S, 1) is Direction.E
    assert FrameRule.connecting_orientation(Direction.S, Direction.S) == 0  # the battery below the meter
    assert FrameRule.connecting_orientation(Direction.E, Direction.S) == 1  # the household below the meter
    assert FrameRule.connecting_orientation(Direction.E, Direction.N) == -1  # the tank above the heat pump
    assert FrameRule.connecting_orientation(Direction.W, Direction.E) is None
    assert FrameRule.root_rotation(Direction.S) == -90


@pytest.mark.base
def test_side_order_emits_the_library_order() -> None:
    """Bottom groups are reversed, top, tail and head groups keep the wanted order."""
    flows = [flow("a", -1.0, -1), flow("b", -1.0, -1), flow("c", 1.0, 1), flow("d", 1.0, 1), flow("e", 1.0, 0), flow("f", -1.0, 0)]
    emitted = SideOrder.emit(flows, ["a", "b", "c", "d", "e", "f"])
    assert [f.flow_id for f in emitted] == ["e", "c", "d", "f", "b", "a"]


@pytest.mark.base
def test_side_order_read_back_from_the_library() -> None:
    """The wanted flow of each of the four groups is drawn nearest the trunk (or topmost) by the library."""
    flows = [flow("top_in_near", 1.0, 1), flow("top_in_far", 0.5, 1), flow("bottom_out_near", -1.0, -1), flow("bottom_out_far", -0.5, -1)]
    flows += [flow("tail_top", 1.0, 0), flow("tail_low", 0.5, 0), flow("head_top", -1.0, 0), flow("head_low", -1.0, 0)]
    wanted = [f.flow_id for f in flows]
    emitted = SideOrder.emit(flows, wanted)
    diagram = DiagramParams("N", None, None, None, Direction.E, 0, None, 4.0, (0.0, 0.0), "#888888", "N", emitted)
    drawn = SankeyBuild.build(Parameters(1.0, 0.0, [diagram], []), CONSTANTS, new_axes())["N"]
    assert abs(drawn.tip("top_in_near")[0]) < abs(drawn.tip("top_in_far")[0])
    assert abs(drawn.tip("bottom_out_near")[0]) < abs(drawn.tip("bottom_out_far")[0])
    assert drawn.tip("tail_top")[1] > drawn.tip("tail_low")[1]
    assert drawn.tip("head_top")[1] > drawn.tip("head_low")[1]


@pytest.mark.base
def test_adjustments() -> None:
    """Adjustments add up, shift trees and change their signature."""
    adjustments = Adjustments()
    before = adjustments.signature()
    Adjustments.add(adjustments.pathlength, "f", 0.5)
    Adjustments.add(adjustments.pathlength, "f", 0.5)
    adjustments.shift("T", 0.0, -1.0)
    adjustments.shift("T", 0.0, -1.0)
    assert adjustments.pathlength == {"f": 1.0} and adjustments.tree_shift == {"T": (0.0, -2.0)}
    assert adjustments.signature() != before


@pytest.mark.base
def test_parameter_containers() -> None:
    """A diagram finds its flows by id and position; parameters find diagrams; an inflated flow says so."""
    inflated = FlowParams("a", 1.0, 5.0, 0, 1.0, Side.TAIL)
    diagram = DiagramParams("N", None, None, None, Direction.E, 0, None, 3.0, (0.0, 0.0), "#888888", "N", [inflated])
    parameters = Parameters(1.0, 5.0, [diagram], [ConnectorParams(0, "l", "N|a", "M|a")])
    assert diagram.flow("a") is inflated and diagram.index("a") == 0 and inflated.inflated
    assert parameters.diagram("N") is diagram and parameters.position("N") == 0


@pytest.mark.base
def test_sub_diagram_order_puts_the_pv_first(house: DrawnGraph) -> None:
    """The PV hung upstream of the meter is the first sub-diagram and the meter hangs from it."""
    order = ParameterBuilder.sub_diagram_order(house)
    assert order[0].placed == "PV" and order[0].anchor == ""
    assert (order[1].anchor, order[1].placed) == ("PV", "Meter")
    assert ParameterBuilder.tree_order(house.trees[0])[0].placed == "PV"


@pytest.mark.base
def test_build_gives_the_hand_layouts_frames(parameters: Parameters) -> None:
    """The battery points south, the household is horizontal fed from the frame's top, the chain continues east."""
    battery, household, heat_pump = parameters.diagram("Battery"), parameters.diagram("Household"), parameters.diagram("HeatPump")
    assert battery.axis is Direction.S and battery.flow(str(battery.connect)).orientation == 0
    assert household.axis is Direction.E and household.flow(str(household.connect)).orientation == 1
    assert heat_pump.prior == "Meter" and heat_pump.axis is Direction.E
    assert [c.label for c in parameters.connectors] == ["Building.HeatingByDevices", "Battery.DischargingPower"]


@pytest.mark.base
def test_build_orders_the_meter_bottom_side(parameters: Parameters) -> None:
    """On the meter's bottom side the battery is nearest the trunk, the household farthest (reversed in the list)."""
    meter = parameters.diagram("Meter")
    bottom_outputs = [f.flow_id for f in meter.flows if f.orientation == -1 and f.value_kwh < 0]
    assert bottom_outputs == ["Meter|Household.ElectricalPowerConsumption", "Meter|Battery.ChargingPower"]


@pytest.mark.base
def test_flow_of_and_axis_and_connection(house: DrawnGraph, parameters: Parameters) -> None:
    """A link's end is found at either node; a root takes its nominal axis, a lateral child its frame-rule orientation."""
    assert ParameterBuilder.flow_of(house, "Meter", 0) == "Meter|PV.ElectricityOutput"
    assert ParameterBuilder.axis_and_connection(house, "PV", None, None, [], {}, None) == (Direction.E, 0)
    axes = {d.component: d.axis for d in parameters.diagrams}
    household_axis = ParameterBuilder.axis_and_connection(house, "Household", "Meter", "Meter|Household.ElectricalPowerConsumption", parameters.diagrams, axes, Side.LEFT)
    assert household_axis == (Direction.E, 1)


@pytest.mark.base
def test_diagram_builds_one_sub_diagram(house: DrawnGraph, parameters: Parameters) -> None:
    """One sub-diagram gets every flow of its node, its trunk at least the minimum."""
    styles = {node.name: (node.name, "#888888") for node in house.nodes}
    axes = {d.component: d.axis for d in parameters.diagrams}
    diagram = ParameterBuilder.diagram(house, house.node("PV"), (None, None, None), [], axes, (TextSizes({}, {}), Adjustments(), CONSTANTS, 1.0, styles))
    assert len(diagram.flows) == len(house.node("PV").flows) and diagram.trunklength >= CONSTANTS.min_trunk


@pytest.mark.base
def test_flow_orientation_moves_impossible_sides() -> None:
    """An output on the tail goes to the bottom, an input on the head to the top; the rest follow the frame."""
    assert ParameterBuilder.flow_orientation(Side.TAIL, False) == -1
    assert ParameterBuilder.flow_orientation(Side.HEAD, True) == 1
    assert ParameterBuilder.flow_orientation(Side.LEFT, True) == 1


@pytest.mark.base
def test_pathlength(house: DrawnGraph) -> None:
    """The cut is short, a tree connection's output as long as its label plus pads, a cross-link a stub, a loss a branch."""
    pv, meter, buffer = house.node("PV"), house.node("Meter"), house.node("Buffer")
    sizes = TextSizes({}, {3: 6.0})
    cut = next(f for f in pv.flows if f.flow_id.endswith("|cut"))
    to_heat_pump = next(f for f in meter.flows if f.other_end == "HeatPump")
    discharge = next(f for f in meter.flows if f.label == "Battery.DischargingPower")
    loss = next(f for f in buffer.flows if f.label == "Buffer.StandbyHeatLoss")
    assert ParameterBuilder.pathlength(house, cut, Side.TAIL, None, sizes, CONSTANTS) == CONSTANTS.cut_stub
    expected = max(CONSTANTS.min_connection, sizes.link_label_width.get(to_heat_pump.link_id or 0, 0.0) + 2 * CONSTANTS.title_pad)
    assert ParameterBuilder.pathlength(house, to_heat_pump, Side.HEAD, None, sizes, CONSTANTS) == expected
    assert ParameterBuilder.pathlength(house, discharge, Side.RIGHT, None, sizes, CONSTANTS) == CONSTANTS.link_stub
    assert ParameterBuilder.pathlength(house, loss, Side.LEFT, None, sizes, CONSTANTS) == CONSTANTS.stub


@pytest.mark.base
def test_wanted_order(house: DrawnGraph, parameters: Parameters) -> None:
    """The connection comes first; links follow their slot rank (battery before household); lateral cross-link inputs go smallest first."""
    meter = parameters.diagram("Meter")
    order = ParameterBuilder.wanted_order(house, house.node("Meter"), meter.flows, meter.connect)
    assert order[0] == "Meter|PV.ElectricityOutput"
    assert order.index("Meter|Battery.ChargingPower") < order.index("Meter|Household.ElectricalPowerConsumption")
    assert ParameterBuilder.SLOT_RANK[Role.ELECTRIC_STORAGE] < ParameterBuilder.SLOT_RANK[Role.HOUSEHOLD]


# drawing


@pytest.mark.base
def test_build_and_direction_of(parameters: Parameters) -> None:
    """Every sub-diagram is drawn; the library's angles become page directions; a refused connection names its node."""
    drawn = SankeyBuild.build(parameters, CONSTANTS, new_axes())
    assert set(drawn) == {d.component for d in parameters.diagrams}
    assert SankeyBuild.direction_of(3) is Direction.S and SankeyBuild.direction_of(0.0) is Direction.E
    battery = drawn["Battery"]
    assert battery.direction("Battery|Battery.ChargingPower") is Direction.S
    broken = Parameters(1.0, 0.0, [DiagramParams("N", None, None, None, Direction.E, 0, None, 3.0, (0.0, 0.0), "#888888", "N", [flow("a", 1.0, 2)])], [])
    with pytest.raises(SankeyBuildError, match="N"):
        SankeyBuild.build(broken, CONSTANTS, new_axes())


@pytest.mark.base
def test_drawn_diagram_moves_with_its_tips() -> None:
    """Moving a drawn sub-diagram shifts its patch, tips, centre and label positions together."""
    diagram = DiagramParams("N", None, None, None, Direction.E, 0, None, 3.0, (0.0, 0.0), "#888888", "N", [flow("a", 1.0, 0), flow("b", -1.0, 0)])
    drawn = SankeyBuild.build(Parameters(1.0, 0.0, [diagram], []), CONSTANTS, new_axes())["N"]
    tip = drawn.tip("b").copy()
    drawn.move(1.0, 2.0)
    assert np.allclose(drawn.tip("b"), tip + np.array([1.0, 2.0])) and drawn.centre == (1.0, 2.0) and drawn.index("b") == 1


@pytest.mark.base
def test_flatten_head_and_notch() -> None:
    """A stub's arrowhead is cut flat behind its tip; an input's notch is filled out to its outer corners."""
    diagram = DiagramParams("N", None, None, None, Direction.E, 0, None, 3.0, (0.0, 0.0), "#888888", "N", [flow("a", 1.0, 0), flow("b", -1.0, 0)])
    drawn = SankeyBuild.build(Parameters(1.0, 0.0, [diagram], []), CONSTANTS, new_axes())["N"]
    tip_b, dip_a = drawn.tip("b"), drawn.tip("a")
    end = SankeyBuild.flatten_output_head(drawn.patch, tip_b, Direction.E, 1.0, CONSTANTS)
    assert end[0] == pytest.approx(tip_b[0] - (CONSTANTS.shoulder + 0.5) * CONSTANTS.pitch)
    assert drawn.patch.get_path().vertices[:, 0].max() <= end[0] + 1e-9
    start = SankeyBuild.flatten_input_notch(drawn.patch, dip_a, Direction.E, 1.0, CONSTANTS.pitch)
    assert start[0] == pytest.approx(dip_a[0] - 0.5 * CONSTANTS.pitch)
    assert np.allclose(SankeyBuild.flatten_input_notch(drawn.patch, np.array([99.0, 99.0]), Direction.E, 1.0, CONSTANTS.pitch), (99.0, 99.0))


@pytest.mark.base
def test_polygons_and_extent() -> None:
    """A drawn patch flattens to closed polygons; an extent spans them."""
    diagram = DiagramParams("N", None, None, None, Direction.E, 0, None, 3.0, (0.0, 0.0), "#888888", "N", [flow("a", 1.0, 0), flow("b", -1.0, 0)])
    drawn = SankeyBuild.build(Parameters(1.0, 0.0, [diagram], []), CONSTANTS, new_axes())["N"]
    polygons = SankeyBuild.polygons(drawn.patch)
    assert polygons and polygons[0].shape[1] == 2
    assert SankeyBuild.extent([np.array([(0, 0), (2, 1)]), np.array([(-1, 3)])]) == (-1.0, 0.0, 2.0, 3.0)


# connectors


def request(start: Port, end: Port, width: float = 0.5, reach: float = 0.0) -> RouteRequest:
    """Return a route request between two ports for the nodes A and B."""
    return RouteRequest(0, start, end, width, ("A", "B"), reach)


@pytest.mark.base
def test_shapes() -> None:
    """Facing ports give a straight line, offset ones a Z, perpendicular ones an L; behind the start gives nothing."""
    assert Router.shapes(Port((0.0, 0.0), Direction.E), Port((5.0, 0.0), Direction.E), 1.0)[0] == ("straight", [(0.0, 0.0), (5.0, 0.0)])
    assert Router.shapes(Port((0.0, 0.0), Direction.E), Port((10.0, 2.0), Direction.E), 1.0)[0] == ("Z", [(0.0, 0.0), (5.0, 0.0), (5.0, 2.0), (10.0, 2.0)])
    assert Router.shapes(Port((0.0, 0.0), Direction.E), Port((5.0, 5.0), Direction.N), 1.0) == [("L", [(0.0, 0.0), (5.0, 0.0), (5.0, 5.0)])]
    assert not Router.shapes(Port((0.0, 0.0), Direction.E), Port((-5.0, 5.0), Direction.N), 1.0)


@pytest.mark.base
def test_segment_boxes() -> None:
    """An L of width 1 gives two boxes reaching into the corner square; trimming shortens both ends."""
    assert Router.segment_boxes([(0, 0), (4, 0), (4, 4)], 1.0) == [Box(0, -0.5, 4.5, 0.5), Box(3.5, -0.5, 4.5, 4)]
    trimmed = Router.segment_boxes([(0, 0), (4, 0)], 1.0, 0.5, 1.0)
    assert trimmed == [Box(1.0, -0.5, 3.5, 0.5)]


@pytest.mark.base
def test_is_clear_and_may_touch() -> None:
    """A route through another node's patch is not clear; beside its own node's patch it is."""
    req = request(Port((0.0, 0.0), Direction.E), Port((10.0, 0.0), Direction.E))
    blocking = Obstacle.of_box("diagram:C", Box(4, -1, 5, 1), ("C",))
    beside = Obstacle.of_box("diagram:A", Box(0, 0.25, 3, 2), ("A",))
    assert not Router.is_clear([(0.0, 0.0), (10.0, 0.0)], req, [blocking], 0.3)
    assert Router.is_clear([(0.0, 0.0), (10.0, 0.0)], req, [beside], 0.3)
    assert Router.may_touch(beside, req) and not Router.may_touch(blocking, req)


@pytest.mark.base
def test_corner_radii_and_small_helpers() -> None:
    """A Z with a 1 u middle allows 0.5 u per corner, too little room gives None; orthogonality, length, simplification."""
    assert Router.corner_radii([(0, 0), (5, 0), (5, 1), (10, 1)], 0.64, 0.24) == (0.5, 0.5)
    assert Router.corner_radii([(0, 0), (5, 0), (5, 0.3), (10, 0.3)], 0.64, 0.24) is None
    assert Router.is_orthogonal([(0, 0), (1, 0), (1, 1)]) and not Router.is_orthogonal([(0, 0), (1, 1)])
    assert Router.distance((0, 0), (3, 0)) == 3
    assert Router.simplify([(0, 0), (1, 0), (2, 0), (2, 0), (2, 1)]) == [(0, 0), (2, 0), (2, 1)]


@pytest.mark.base
def test_route_takes_a_shape_or_searches() -> None:
    """A clear straight line is taken; with a block in the way the route goes around it, clear of it."""
    bounds = Box(-5, -10, 15, 10)
    req = request(Port((0.0, 0.0), Direction.E), Port((10.0, 0.0), Direction.E))
    assert Router.route(req, [], bounds, CONSTANTS).shape == "straight"
    block = Obstacle.of_box("diagram:C", Box(4, -2, 6, 2), ("C",))
    around = Router.route(req, [block], bounds, CONSTANTS)
    assert around.shape in ("routed", "Z") and Router.is_clear(around.points, req, [block], 0.0)


@pytest.mark.base
def test_remove_jogs_and_shift_run() -> None:
    """A one-cell jog is removed when the band stays clear; the run before it moves onto the run after it."""
    points = [(0.0, 0.0), (0.0, 2.0), (5.0, 2.0), (5.0, 2.25), (9.0, 2.25), (9.0, 6.0)]
    req = request(Port((0.0, 0.0), Direction.N), Port((9.0, 6.0), Direction.N), 0.1)
    assert Router.remove_jogs(points, req, [], (0.48, 0.15)) == [(0.0, 0.0), (0.0, 2.25), (9.0, 2.25), (9.0, 6.0)]
    assert Router.shift_run(points, 2, False, before=True)[1:3] == [(0.0, 2.25), (5.0, 2.25)]


@pytest.mark.base
def test_route_points() -> None:
    """Pinned turns give orthogonal corners; turns that leave the stub backwards are refused."""
    assert Router.route_points(Port((0.0, 0.0), Direction.E), Port((5.0, 3.0), Direction.N), []) == [(0.0, 0.0), (5.0, 0.0), (5.0, 3.0)]
    assert Router.route_points(Port((0.0, 0.0), Direction.E), Port((8.0, 3.0), Direction.E), ["+4"]) == [(0.0, 0.0), (4.0, 0.0), (4.0, 3.0), (8.0, 3.0)]
    with pytest.raises(ValueError):
        Router.route_points(Port((0.0, 0.0), Direction.E), Port((5.0, 3.0), Direction.N), [-2.0])


@pytest.mark.base
def test_grid_parts() -> None:
    """A polygon rasters onto the cells inside it and dilates; A* finds the bend-free way; ends attach exactly."""
    mask = GridSearch.raster(np.array([(1.0, -1.0), (2.0, -1.0), (2.0, 1.0), (1.0, 1.0)]), (0.0, -2.0), (20, 20), 0.25)
    assert mask[6, 8] and not mask[0, 8]
    grown = GridSearch.dilate(mask, 1)
    assert grown[3, 8] and not mask[3, 8]
    assert GridSearch.astar(np.zeros((10, 10), dtype=bool), (0, 0), (4, 0), (0, 0), 3.0) == [(0, 0), (1, 0), (2, 0), (3, 0), (4, 0)]
    joined = GridSearch.attach_ends(request(Port((0.0, 0.0), Direction.E), Port((10.0, 2.1), Direction.E)), [(1.0, 0.0), (5.0, 0.0), (5.0, 2.0), (9.0, 2.0)])
    assert joined[-1] == (10.0, 2.1)
    found = GridSearch.search(
        request(Port((0.0, 0.0), Direction.E), Port((10.0, 0.0), Direction.E)), [Obstacle.of_box("x", Box(4, -2, 6, 2), ("C",))], Box(-5, -10, 15, 10), 1.0, CONSTANTS
    )
    assert found is not None and found[0] == (0.0, 0.0) and found[-1] == (10.0, 0.0)


@pytest.mark.base
def test_bands() -> None:
    """[(0, 0), (2, 0), (2, 2)] with radius 1 turns around (1, 1); its outline is the line offset by half the width."""
    line, tangents = Bands.rounded_centre_line([(0, 0), (2, 0), (2, 2)], [1.0])
    assert line[1] == pytest.approx((1.0, 0.0)) and line[-2] == pytest.approx((2.0, 1.0)) and tangents[-1] == pytest.approx((0.0, 1.0))
    outline, left, right = Bands.outline(np.array([(0.0, 0.0), (2.0, 0.0)]), np.array([(1.0, 0.0), (1.0, 0.0)]), 1.0)
    assert left[0] == pytest.approx((0.0, 0.5)) and right[0] == pytest.approx((0.0, -0.5)) and len(outline) == 4
