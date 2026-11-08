"""Direct tests of the Sankey figure's labels, texts, placement search, renderer and pin file.

The search and the texts run on the hand-built heat pump house of ``test_sankey_figure_graph.py``, laid out once per
module; the small label and overlap cases are built by hand.
"""

from pathlib import Path
from typing import Any, Dict

import json

import numpy as np
import pytest
import yaml
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure

from hisim.postprocessing.energy_balance.figure import draw_overall
from hisim.postprocessing.energy_balance.figure.connectors import Route
from hisim.postprocessing.energy_balance.figure.geometry import Box, Direction
from hisim.postprocessing.energy_balance.figure.graph import FlowKind
from hisim.postprocessing.energy_balance.figure.labels import (
    Candidate,
    Candidates,
    LabelPlacer,
    LabelSpec,
    Overlap,
    OverlapCheck,
    PlacedLabel,
    Shape,
    TextBlock,
    TextMeasure,
)
from hisim.postprocessing.energy_balance.figure.parameters import Adjustments, LabelPin, LayoutConstants
from hisim.postprocessing.energy_balance.figure.pins import PinError, PinFile
from hisim.postprocessing.energy_balance.figure.render import LayoutFile, SankeyFigure
from hisim.postprocessing.energy_balance.figure.drawing import SankeyBuild
from hisim.postprocessing.energy_balance.figure.search import Connecting, Drawing, Layout, PlacementSearch, Repair, TreePlacement
from hisim.postprocessing.energy_balance.figure.style import SankeyStyle
from hisim.postprocessing.energy_balance.figure.texts import FigureTexts, TextContext
from tests.test_sankey_figure_graph import ParallelViews, Views

CONSTANTS = LayoutConstants()


@pytest.fixture(name="layout", scope="module")
def fixture_layout() -> Layout:
    """The layout of the hand-built heat pump house."""
    return PlacementSearch.run(Views.heat_pump_house())


@pytest.fixture(name="context", scope="module")
def fixture_context(layout: Layout) -> TextContext:
    """The text context of the house."""
    return TextContext(layout.graph, Views.heat_pump_house(), SankeyStyle.load(), TextMeasure(CONSTANTS), CONSTANTS)


def square(x0: float, y0: float, x1: float, y1: float) -> np.ndarray:
    """Return the four corners of a box as a polygon."""
    return np.array([(x0, y0), (x1, y0), (x1, y1), (x0, y1)])


# labels


@pytest.mark.base
def test_text_measure() -> None:
    """A wider text measures wider, two lines are twice as high as one, an empty line has no width."""
    measure = TextMeasure(CONSTANTS)
    one, two = measure.size(TextBlock(("Heat",), 9.0)), measure.size(TextBlock(("Heat pump", "x"), 9.0))
    assert two[0] > one[0] and two[1] == pytest.approx(2 * one[1]) and measure.line_width_pt("", 9.0, False) == 0.0


@pytest.mark.base
def test_shape_hits_and_crosses() -> None:
    """A box over a shape hits it, a box inside counts, a box beside does not; two overlapping shapes cross."""
    shape = Shape.of("diagram:A", square(0, 0, 4, 2), ("A",))
    assert shape.hits(Box(3, 1, 5, 3)) and shape.hits(Box(1, 0.5, 2, 1)) and not shape.hits(Box(5, 0, 6, 1))
    assert shape.crosses(Shape.of("diagram:B", square(3, 1, 6, 3), ("B",))) and not shape.crosses(Shape.of("diagram:C", square(5, 0, 6, 1), ("C",)))


@pytest.mark.base
def test_candidate_helpers() -> None:
    """Anchored boxes follow matplotlib's alignments; a label beside a point is anchored away from it."""
    assert Candidates.anchored((0.0, 0.0), "left", "top", (2.0, 1.0)).box == Box(0.0, -1.0, 2.0, 0.0)
    assert Candidates.away_alignment(Direction.N) == ("center", "bottom")
    assert Candidates.beside_point((0.0, 0.0), Direction.E, (2.0, 1.0), 0.1) == Candidate(Box(0.1, -0.5, 2.1, 0.5), "left")
    assert Candidates.wrapped("Appliance electricity not released indoors", 18) == "Appliance\nelectricity not\nreleased indoors"


@pytest.mark.base
def test_terminal_link_and_title_candidates() -> None:
    """A branch's first candidate lies beyond its outer end; a wide band's first inside; a title's at the centre."""
    terminal = Candidates.terminal(((0.0, 2.0), (0.0, 1.0), 0.5), [((2.0, 1.0), ("a",)), ((1.0, 2.0), ("b", "c"))], 0.1)
    assert terminal[0].box == Box(-1.0, 2.1, 1.0, 3.1) and terminal[0].lines == ("a",) and terminal[-1].lines == ("b", "c")
    link = Candidates.link([(0.0, 0.0), (10.0, 0.0)], 2.0, (3.0, 1.0), 0.1)
    assert link[0].box == Box(3.5, -0.5, 6.5, 0.5)
    title = Candidates.title((3.0, 0.0), Box(0, -1, 6, 1), (2.0, 1.0), 0.1)
    assert title[0].box == Box(2.0, -0.5, 4.0, 0.5) and len(title) == 5


@pytest.mark.base
def test_label_placer() -> None:
    """A label avoids a shape by its second candidate; scores, counts and the exempt rule as expected."""
    spec = LabelSpec("flow:x", TextBlock(("x",), 9.0), (Candidate(Box(0, 0, 1, 1), "left"), Candidate(Box(5, 0, 6, 1), "left")), (), 1.0, False, "path:x")
    shapes = [Shape.of("diagram:A", square(0, 0, 2, 2), ("A",))]
    assert LabelPlacer.score(spec.candidates[0], spec.candidates[0], spec, shapes, []) == 1000.0
    assert LabelPlacer.best(spec, shapes, []).box == Box(5, 0, 6, 1)
    assert LabelPlacer.place([spec], shapes)[0].box == Box(5, 0, 6, 1)
    assert LabelPlacer.count(PlacedLabel("flow:x", spec.block, Box(0, 0, 1, 1), "left", False, "", ()), shapes, []) == 1


@pytest.mark.base
def test_overlap_check() -> None:
    """Labels over labels or shapes, crossing patches (but a prior and its child) and crossing connectors are found."""
    block = TextBlock(("x",), 9.0)
    labels = [PlacedLabel("flow:a", block, Box(0, 0, 2, 1), "left", False, "", ()), PlacedLabel("flow:b", block, Box(1, 0, 3, 1), "left", False, "", ())]
    found = OverlapCheck.labels(labels, [Shape.of("diagram:C", square(2.5, 0, 4, 1), ("C",))])
    assert found == [Overlap("label/label", "flow:a", "flow:b"), Overlap("label/band", "flow:b", "diagram:C")]
    patches = [Shape.of("diagram:A", square(0, 0, 2, 2), ("A",)), Shape.of("diagram:B", square(1, 1, 3, 3), ("B",)), Shape.of("diagram:C", square(1, 0, 3, 1), ("C",))]
    assert OverlapCheck.bands(patches, [("B", "A")]) == [Overlap("band/band", "diagram:A", "diagram:C")]  # B touches C only
    assert OverlapCheck.connectors([Shape.of("connector:0", square(0.5, 0.5, 5, 0.8), ())], patches[:1]) == [Overlap("connector/band", "connector:0", "diagram:A")]


# texts


@pytest.mark.base
def test_title_value_owner_reason(layout: Layout, context: TextContext) -> None:
    """Titles carry metric lines; values carry † when inflated; a residual of a clean node has no reason."""
    block = FigureTexts.title_block(layout.graph, "HeatPump", "Heat pump", context.inputs, CONSTANTS)
    assert block.lines == ("Heat pump", "SPF 4.00 · ambient 75 %") and block.bold_lines == 1
    small = layout.parameters.diagram("Battery").flow("Battery|Battery.Stored")
    assert FigureTexts.value_text(small).endswith(" †")
    flow = next(f for f in layout.graph.node("Battery").flows if f.kind is FlowKind.STORAGE)
    assert FigureTexts.owner_class(flow, {"Battery": "Battery"}) == "Battery"
    assert FigureTexts.residual_reason(layout.graph, context.inputs, "Buffer") == ""
    assert FigureTexts.flow_name(context, flow, small) == "Stored"  # a port without a display name keeps its name


@pytest.mark.base
def test_stub_geometry_and_pinned_candidate(layout: Layout) -> None:
    """A loss branch's outer end is its arrow tip and its middle lies half its path back; a pinned label is shifted."""
    assert layout.drawing is not None
    picture = layout.drawing.drawn["Buffer"]
    params = layout.parameters.diagram("Buffer").flow("Buffer|Buffer.StandbyHeatLoss")
    outer, middle, _, away = FigureTexts.stub_geometry(picture, params, CONSTANTS, layout.parameters.kwh_per_unit)
    assert np.allclose(outer, picture.tip(params.flow_id)) and away is Direction.N
    assert outer[1] - middle[1] == pytest.approx(params.pathlength / 2)
    pinned = params.__class__(params.flow_id, params.value_kwh, params.drawn_kwh, params.orientation, params.pathlength, params.side, LabelPin(shift=(1.0, 0.0)))
    candidate = FigureTexts.pinned_flow_candidate(picture, pinned, (2.0, 1.0), CONSTANTS, layout.parameters.kwh_per_unit)
    assert candidate.box.centre[0] == pytest.approx(picture.label_positions[picture.index(params.flow_id)][0] + 1.0)


@pytest.mark.base
def test_specs(layout: Layout, context: TextContext) -> None:
    """Terminal, connection, connector and title specs carry their keys, growth moves and candidates."""
    assert layout.drawing is not None
    drawn, parameters = layout.drawing.drawn, layout.parameters
    loss = parameters.diagram("Buffer").flow("Buffer|Buffer.StandbyHeatLoss")
    assert FigureTexts.terminal_spec(context, drawn["Buffer"], loss, parameters.kwh_per_unit).grows == "path:Buffer|Buffer.StandbyHeatLoss"
    connection = FigureTexts.connection_spec(context, parameters, parameters.diagram("Buffer"), drawn)
    assert connection is not None and connection.key == "flow:HeatPump|Buffer.loop"
    assert FigureTexts.connection_spec(context, parameters, parameters.diagram("PV"), drawn) is None
    link_id, route = next(iter(sorted(layout.drawing.routes.items())))
    assert FigureTexts.connector_spec(context, parameters, link_id, route, drawn).key == f"link:{link_id}"
    block = FigureTexts.link_block(context, "Meter|Battery.ChargingPower", parameters.diagram("Meter").flow("Meter|Battery.ChargingPower"))
    assert block.lines[0] == "Battery charging"
    title = FigureTexts.title_spec(
        context, parameters.diagram("Meter"), drawn["Meter"], FigureTexts.trunk_box(parameters.diagram("Meter"), drawn["Meter"], parameters.kwh_per_unit), block
    )
    assert title.exempt == ("diagram:Meter",)
    assert len(FigureTexts.label_specs(context, parameters, drawn, layout.drawing.routes)) > 10


@pytest.mark.base
def test_stub_length_with_stubs_and_inside(layout: Layout) -> None:
    """Head outputs are drawn as long as the longest; a connector's label line runs back along its stubs."""
    assert layout.drawing is not None
    meter = layout.parameters.diagram("Meter")
    head = meter.flow("Meter|HeatPump.ElectricalInputPowerSH")
    assert FigureTexts.stub_length(meter, head) == head.pathlength
    connector = layout.parameters.connectors[0]
    route = layout.drawing.routes[connector.link_id]
    points = FigureTexts.with_stubs(layout.parameters, connector, route, layout.drawing.drawn)
    assert len(points) >= len(route.points)
    on_line = Candidate(Box(route.points[0][0] - 0.1, route.points[0][1] - 0.1, route.points[0][0] + 0.1, route.points[0][1] + 0.1), "center")
    assert FigureTexts.inside(on_line, Route(0, ((on_line.box.centre[0] - 1, on_line.box.centre[1]), (on_line.box.centre[0] + 1, on_line.box.centre[1])), 0.1, "L", ()))


@pytest.mark.base
def test_trunk_box_and_caption(layout: Layout, context: TextContext) -> None:
    """A trunk box is centred on its trunk; the caption states the period, the scale, the verdict and the † note."""
    assert layout.drawing is not None
    box = FigureTexts.trunk_box(layout.parameters.diagram("Meter"), layout.drawing.drawn["Meter"], layout.parameters.kwh_per_unit)
    assert box.centre == pytest.approx(layout.drawing.drawn["Meter"].centre)
    caption = FigureTexts.caption(layout.graph, context.inputs, 40.0, True, CONSTANTS)
    assert "365 days" in caption[0] and "1 unit = 40 kWh" in caption[0] and "†" in caption[0]


# search


@pytest.mark.base
def test_search_runs_the_house_cleanly(layout: Layout) -> None:
    """The hand-built house lays out with no fault and no overlap in its first round."""
    assert not layout.faults and not layout.overlaps and layout.rounds == 1 and not layout.nothing_to_draw


@pytest.mark.base
def test_search_with_nothing_to_draw() -> None:
    """A view without drawn nodes gives an empty layout and no figure."""
    layout = PlacementSearch.run(Views.inputs({"sun": "boundary"}, []))
    assert layout.nothing_to_draw and not layout.faults and layout.drawing is None


@pytest.mark.base
def test_tree_placement(layout: Layout) -> None:
    """The house is one tree; boxes span patches; a collector slides up, anything else down."""
    assert layout.drawing is not None
    assert TreePlacement.members(layout.parameters) == [[d.component for d in layout.parameters.diagrams]]
    box = TreePlacement.box_of(layout.drawing.drawn, ["Meter"])
    assert box.width > 0 and box.height > 0
    assert TreePlacement.slide_direction(layout.graph, "Meter") is Direction.S
    assert TreePlacement.quadrant_shift(layout.graph, "Meter", box, None, layout.drawing.drawn, "Meter", CONSTANTS) == (0.0, 0.0)


@pytest.mark.base
def test_tree_placement_moves_a_further_tree(context: TextContext) -> None:
    """In a gas system the electricity meter's tree is moved below the chain, its top a tree margin under it."""
    kinds = {
        "gas": "boundary",
        "G": "meter",
        "B": "component",
        "Bld": "component",
        "E": "meter",
        "H": "component",
        "grid": "boundary",
        "out": "boundary",
        "o2": "boundary",
    }
    edges = [
        ("gas", "G", 10.0, "natural_gas", "meter_boundary", "G.in"),
        ("G", "B", 10.0, "natural_gas", "metered", "B.in"),
        ("B", "Bld", 10.0, "space_heating_heat", "transfer", "Bld.in"),
        ("Bld", "out", 10.0, "room_heat", "boundary", "Bld.out"),
        ("grid", "E", 3.0, "electricity", "meter_boundary", "E.in"),
        ("E", "H", 3.0, "electricity", "metered", "H.in"),
        ("H", "o2", 3.0, "electricity", "boundary", "H.out"),
    ]
    layout = PlacementSearch.run(Views.inputs(kinds, edges))
    assert layout.drawing is not None
    chain = TreePlacement.box_of(layout.drawing.drawn, ["G", "B", "Bld"])
    further = TreePlacement.box_of(layout.drawing.drawn, ["E", "H"])
    assert further.y1 <= chain.y0 - CONSTANTS.tree_margin + 1e-6
    assert layout.parameters.diagram("E").at is not None
    del context


@pytest.mark.base
def test_place_pinned_moves_the_anchor(layout: Layout) -> None:
    """A pinned ``at`` on any member moves its whole tree so that member's centre lands there."""
    assert layout.drawing is not None
    parameters, drawn = layout.parameters, layout.drawing.drawn
    meter = parameters.diagram("Meter")
    keep = meter.at
    meter.at = (100.0, 50.0)
    TreePlacement.place_pinned(parameters, drawn, [d.component for d in parameters.diagrams])
    assert drawn["Meter"].centre == pytest.approx((100.0, 50.0))
    meter.at = keep


@pytest.mark.base
def test_connecting_ports_and_flattening(layout: Layout) -> None:
    """A connector's ports lie behind its stubs' tips; cuts and parallel seams flatten without failing."""
    assert layout.drawing is not None
    connector = layout.parameters.connectors[0]
    start, end, width = Connecting.ports(layout.parameters, layout.drawing.drawn, connector.link_id, CONSTANTS)
    assert width > 0 and start.direction in Direction and end.direction in Direction
    Connecting.flatten_cuts(layout.graph, layout.parameters, layout.drawing.drawn, CONSTANTS)
    Connecting.flatten_parallel(layout.parameters, layout.drawing.drawn, layout.drawing.routes, CONSTANTS)


@pytest.mark.base
def test_connecting_route_all(context: TextContext) -> None:
    """Routing a fresh build gives every connector a route and an outline; a round routes them the same way."""
    parameters = PlacementSearch.run(context.inputs).parameters
    figure = Figure()
    FigureCanvasAgg(figure)
    axes = figure.add_subplot()
    drawing = Drawing(figure, axes, SankeyBuild.build(parameters, CONSTANTS, axes))
    Connecting.route_all(parameters, drawing, [], CONSTANTS)
    assert set(drawing.routes) == {c.link_id for c in parameters.connectors} == set(drawing.connector_outlines)
    round_layout = PlacementSearch.round(context, parameters, Adjustments(), [])
    assert round_layout.drawing is not None and all(r.shape != "failed" for r in round_layout.drawing.routes.values())


@pytest.mark.base
def test_repair_helpers(layout: Layout) -> None:
    """Paths climb to the root; projections and clearing distances are measured along a direction."""
    assert Repair.chain_to_root(layout.parameters, "Battery") == ["Battery", "Meter", "PV"]
    assert Repair.projection(Box(0, 0, 2, 4), Direction.S) == (-4.0, 0.0)
    assert Repair.clearing_distance(Box(0, -1, 1, 1), Box(0, 0, 1, 2), Direction.S, 1.0) == 4.0
    assert Repair.clearing_distance(Box(0, 5, 1, 6), Box(0, 0, 1, 2), Direction.S, 1.0) == 0.0


@pytest.mark.base
def test_repair_moves(layout: Layout) -> None:
    """A band overlap of two siblings lengthens the later one's connection; a label grows its path; a failed route of a tree in the chain's tree slides nothing."""
    assert layout.drawing is not None
    adjustments = Adjustments()
    Repair.band_move(layout.graph, layout.parameters, layout.drawing.drawn, ("Household", "Battery"), adjustments, CONSTANTS)
    assert sum(adjustments.pathlength.values()) >= CONSTANTS.grow
    adjustments = Adjustments()
    Repair.apply(layout.graph, layout.parameters, layout.drawing, [Overlap("label/band", "flow:Buffer|Buffer.StandbyHeatLoss", "diagram:X")], adjustments, CONSTANTS)
    assert "Buffer|Buffer.StandbyHeatLoss" in adjustments.pathlength and not adjustments.tree_shift


@pytest.mark.base
def test_search_signatures_sizes_canvas(layout: Layout, context: TextContext) -> None:
    """Label signatures change with positions; text sizes cover every node and link; the canvas holds every shape."""
    assert layout.drawing is not None
    assert PlacementSearch.label_signature(layout.drawing.labels)
    sizes = PlacementSearch.text_sizes(context, {n.name: (n.name, "#888888") for n in layout.graph.nodes})
    assert set(sizes.title_width) == {n.name for n in layout.graph.nodes} and set(sizes.link_label_width) == {link.link_id for link in layout.graph.links}
    x0, x1, y0, y1 = PlacementSearch.canvas(layout.drawing, layout.parameters, CONSTANTS)
    assert all(x0 <= s.box.x0 and s.box.x1 <= x1 and y0 <= s.box.y0 and s.box.y1 <= y1 for s in layout.drawing.shapes)
    assert len(PlacementSearch.trimmed_connectors(layout.drawing, CONSTANTS)) == len(layout.drawing.connector_outlines)


# render


@pytest.mark.base
def test_residual_box_and_caption_wrap() -> None:
    """A residual box runs from the outer end back by the path length; a long caption wraps to the width."""
    corners = SankeyFigure.residual_box((5.0, 0.0), (1.0, 0.0), 1.0, 2.0)
    assert corners[0] == pytest.approx((5.0, 0.58)) and corners[1] == pytest.approx((3.0, 0.58))
    assert len(SankeyFigure.wrap_caption(["word " * 100], 1500.0)) == 3


@pytest.mark.base
def test_write_and_layout_file(tmp_path: Path) -> None:
    """The figure is written as PNG, PDF, SVG and the layout file, which records chain, diagrams and connectors."""
    layout = PlacementSearch.run(Views.heat_pump_house())
    written = SankeyFigure.write(layout, tmp_path, CONSTANTS)
    assert sorted(path.name for path in written) == ["overall.layout.json", "overall.pdf", "overall.png", "overall.svg"]
    document = json.loads(LayoutFile.dumps(layout))
    assert document["chain"] == ["Meter", "HeatPump", "Buffer", "Building"] and document["diagrams"][0]["component"] == "PV"
    assert LayoutFile.rounded(-0.00001) == 0.0 and LayoutFile.rounded(1.234567) == 1.2346


@pytest.mark.base
def test_finish_and_mark_residuals() -> None:
    """Finishing sizes the figure at 30 px/u; a residual gets its hatched mark."""
    kinds = {"A": "component", "B": "component", "src": "boundary", "out": "boundary"}
    edges = [
        ("src", "A", 100.0, "space_heating_heat", "boundary", "A.in"),
        ("A", "B", 80.0, "space_heating_heat", "transfer", "B.in"),
        ("B", "out", 80.0, "room_heat", "boundary", "B.out"),
    ]
    layout = PlacementSearch.run(Views.inputs(kinds, edges))
    assert layout.drawing is not None
    patches = len(layout.drawing.axes.patches)
    SankeyFigure.mark_residuals(layout, layout.drawing.axes, CONSTANTS)
    assert len(layout.drawing.axes.patches) == patches + 1
    figure = SankeyFigure.finish(layout, CONSTANTS)
    assert figure.get_size_inches()[0] == pytest.approx((layout.canvas[1] - layout.canvas[0]) * CONSTANTS.px_per_unit / CONSTANTS.dpi)


@pytest.mark.base
def test_draw_overall(tmp_path: Path) -> None:
    """``draw_overall`` writes the files for a drawable run and none for a run with nothing to draw."""
    _, written = draw_overall(Views.heat_pump_house(), tmp_path / "a")
    assert len(written) == 4
    layout, nothing = draw_overall(Views.inputs({"sun": "boundary"}, []), tmp_path / "b")
    assert not nothing and layout.nothing_to_draw


# pins


@pytest.mark.base
def test_pin_helpers() -> None:
    """A flow entry's id and label pin are read from the prototype's keys; an entry without a link is refused."""
    assert PinFile.flow_id("N", {"link": "N.x"}) == "N|N.x" and PinFile.flow_id("N", {"residual": True}) == "N|residual"
    with pytest.raises(PinError):
        PinFile.flow_id("N", {"orientation": 0})
    pin = PinFile.label_pin({"label": [1, 2], "inside": True, "on_bands": ["M"]})
    assert pin is not None and pin.shift == (1.0, 2.0) and pin.inside and pin.exempt == ("M",)
    assert PinFile.label_pin({"orientation": 0}) is None


@pytest.mark.base
def test_pin_file_drawn(tmp_path: Path, layout: Layout) -> None:
    """A complete pin file written from the house's own layout draws in one round with its diagrams and connectors."""
    parameters = layout.parameters
    document: Dict[str, Any] = {
        "schema": "hisim.sankey_pins/1",
        "canvas": {"kwh_per_unit": parameters.kwh_per_unit},
        "diagrams": [
            {
                "component": d.component,
                **({"prior": d.prior, "connect": str(d.connect).split("|", 1)[1]} if d.prior else {}),
                "trunklength": d.trunklength,
                **({"cut": True} if any(f.flow_id.endswith("|cut") for f in d.flows) else {}),
                "flows": [
                    {"link": f.flow_id.split("|", 1)[1], "orientation": f.orientation, "pathlength": f.pathlength} for f in d.flows if not f.flow_id.endswith("|cut")
                ],
            }
            for d in parameters.diagrams
        ],
        "connectors": [{"link": c.label, "turns": []} for c in parameters.connectors],
    }
    path = tmp_path / "pins.yaml"
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    pinned = PinFile.draw(Views.heat_pump_house(), path, CONSTANTS)
    assert pinned.rounds == 1 and pinned.parameters.pinned and not [f for f in pinned.faults if f.kind == "library"]
    style = SankeyStyle.load()
    assert PinFile.parameters(document, layout.graph, style, CONSTANTS).diagram("Meter").prior == "PV"
    entry = document["diagrams"][1]
    assert PinFile.diagram(entry, layout.graph, style, (parameters.kwh_per_unit, parameters.min_band_kwh)).component == entry["component"]
    assert PinFile.connector({"link": parameters.connectors[0].label}, layout.graph).link_id == parameters.connectors[0].link_id
    with pytest.raises(PinError):
        PinFile.parameters({**document, "schema": "x"}, layout.graph, style, CONSTANTS)
    with pytest.raises(PinError):
        PinFile.connector({"link": "nope"}, layout.graph)


@pytest.mark.base
def test_parallel_link_is_an_arrow_of_its_own() -> None:
    """A second fuel link to the boiler is drawn as its own connector below the tree connection.

    It is flagged parallel, routed with a gap (not straight beside the first) and enters the boiler's notch with an
    arrowhead; the layout has no fault.
    """
    layout = PlacementSearch.run(ParallelViews.inputs())
    assert layout.drawing is not None and not layout.faults and not layout.overlaps
    connector = next(c for c in layout.parameters.connectors if c.label == "B.EnergyDemandDhw")
    assert connector.parallel and layout.drawing.routes[connector.link_id].shape not in ("straight", "failed")
    meter = layout.parameters.diagram("G")
    assert meter.flow("G|B.EnergyDemandDhw").orientation == -1 and meter.flow("G|B.EnergyDemandSh").orientation == 0
    assert json.loads(LayoutFile.dumps(layout))["connectors"][0]["parallel"]


@pytest.mark.base
def test_arrowhead() -> None:
    """An eastward band 1 u wide ending at (5, 0) gets an arrowhead to (5 + 0.5 pitch, 0), as deep as the target's notch."""
    head = SankeyFigure.arrowhead((5.0, 0.0), 1.0, 0.0, 1.0, CONSTANTS)
    assert head[0] == pytest.approx((5.0, 0.5)) and head[1] == pytest.approx((5.0 + 0.5 * CONSTANTS.pitch, 0.0)) and head[2] == pytest.approx((5.0, -0.5))
