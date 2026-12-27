"""The Sankey figure of a week in which the pipes give the rooms a trace of heat and the household gives them the rest.

The heat distribution then has no input from any generator. A layout that builds its main row on that trace of heat puts
the building away from the household, whose two heat flows find no way to it.
"""

import pytest

from hisim.postprocessing.energy_balance.figure.graph import Chains, Flow, FlowKind, GraphBuilder
from hisim.postprocessing.energy_balance.figure.orientation import Orientation
from hisim.postprocessing.energy_balance.figure.parameters import Adjustments, ConnectorParams
from hisim.postprocessing.energy_balance.figure.search import PlacementSearch, Repair
from tests.sankey_test_systems import SankeySystems
from tests.sankey_waste_heat_systems import summer_house_with_heat_from_the_pipes

pytestmark = pytest.mark.base


@pytest.mark.parametrize("pipe_heat_kwh, row", [(0.1, ("Meter", "Household", "Building")), (4.0, ("HDS", "Building"))])
def test_a_trace_of_heat_does_not_lead_the_main_row(pipe_heat_kwh: float, row: tuple[str, ...]) -> None:
    """The row to the building starts at the electricity meter when the pipes give 0.2 % of the household's larger flow, not when they give 7 %."""
    graph = GraphBuilder.build(summer_house_with_heat_from_the_pipes(SankeySystems.inputs, pipe_heat_kwh))
    assert graph.chain == row


def test_deciding_inputs_leaves_the_negligible_link_out() -> None:
    """Of the building's three heat inputs the household's two decide; without the household the trace is the largest and decides."""
    graph = GraphBuilder.build(summer_house_with_heat_from_the_pipes(SankeySystems.inputs, 0.1))
    inputs = graph.node("Building").flows_where(is_input=True, kind=FlowKind.LINK)
    assert [f.other_end for f in Chains.deciding_inputs(inputs)] == ["Household", "Household"]
    assert [f.other_end for f in Chains.deciding_inputs([f for f in inputs if f.other_end == "HDS"])] == ["HDS"]
    assert Chains.deciding_inputs([]) == []


@pytest.mark.parametrize("values_kwh, deciding_kwh", [((100.0, 5.1, 5.0, 4.9), (100.0, 5.1, 5.0)), ((0.0, 0.0), (0.0, 0.0))])
def test_an_input_of_five_percent_still_decides(values_kwh: tuple[float, ...], deciding_kwh: tuple[float, ...]) -> None:
    """The share of 5 % itself is not negligible; of inputs that all carry nothing none is left out."""
    inputs = [Flow(f"Building|{k}", "Building", str(k), value_kwh, None, FlowKind.LINK, "") for k, value_kwh in enumerate(values_kwh)]
    assert tuple(flow.magnitude_kwh for flow in Chains.deciding_inputs(inputs)) == deciding_kwh


def test_a_source_beside_a_held_tail_comes_from_above() -> None:
    """The heat distribution enters the building from the north, because the household's band holds the tail."""
    graph = GraphBuilder.build(summer_house_with_heat_from_the_pipes(SankeySystems.inputs, 0.1))
    entries = {f.label: f for f in graph.node("Building").flows if f.kind is FlowKind.LINK}
    assert Orientation.is_source_beside(graph, entries["Building.HeatReceivedInWatt"])
    assert not Orientation.is_source_beside(graph, entries["Building.HeatingByDevices"])
    assert not Orientation.tail_is_free_for(graph, "Building", "HDS") and Orientation.tail_is_free_for(graph, "Meter", "PV")
    front = next(f for f in graph.node("Meter").flows if f.other_end == "PV")
    assert not Orientation.is_source_beside(graph, front)
    layout = PlacementSearch.run(summer_house_with_heat_from_the_pipes(SankeySystems.inputs, 0.1))
    assert layout.drawing is not None
    assert layout.drawing.drawn["HDS"].centre[1] > layout.drawing.drawn["Building"].centre[1]


@pytest.mark.parametrize("pipe_heat_kwh", [0.1, 4.0, 30.0])
def test_every_line_finds_a_way(pipe_heat_kwh: float) -> None:
    """The figure has no fault with a trace of heat, with 7 % of the household's larger flow, or with as much as its smaller one."""
    layout = PlacementSearch.run(summer_house_with_heat_from_the_pipes(SankeySystems.inputs, pipe_heat_kwh))
    assert not layout.faults and not layout.overlaps


def test_a_connector_that_fails_after_a_slide_is_turned() -> None:
    """Between two trees the slide comes first, then the turns, then slides again; inside the first tree only the turn helps."""
    trees = [["HDS", "Building"], ["Meter", "Household"]]
    between = ConnectorParams(0, "Building.heat", "Household|Building.heat", "Building|Building.heat")
    inside = ConnectorParams(1, "Building.other", "HDS|Building.other", "Building|Building.other")
    adjustments = Adjustments()
    assert Repair.sliding_root(trees, between) == "Meter" and Repair.sliding_root(trees, inside) is None
    assert Repair.is_turned(trees, inside, adjustments) and Repair.has_turn_left(between, adjustments)
    assert not Repair.is_turned(trees, between, adjustments)
    adjustments.shift("Meter", 0.0, -2.0)
    assert Repair.is_turned(trees, between, adjustments)
    adjustments.turns = {between.source_flow: Repair.MAXIMAL_TURNS, between.target_flow: Repair.MAXIMAL_TURNS}
    assert not Repair.is_turned(trees, between, adjustments)
    assert not Repair.has_turn_left(between, adjustments)
