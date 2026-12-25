"""Direct tests of where the Sankey figure puts several sources, consumers and batteries at one meter.

The overlap check skips a sub-diagram and its parent, so a source drawn across the band of its neighbour, which belongs to
the meter, would count as faultless. These tests read the positions from the drawing instead.
"""

import dataclasses
from typing import Sequence

import pytest

from hisim.postprocessing.energy_balance.figure import SankeyInputs
from hisim.postprocessing.energy_balance.figure.graph import DrawnGraph, Flow, FlowKind, GraphBuilder
from hisim.postprocessing.energy_balance.figure.inputs import ViewLink, ViewNode
from hisim.postprocessing.energy_balance.figure.orientation import Orientation
from hisim.postprocessing.energy_balance.figure.search import Layout, PlacementSearch, TreePlacement
from tests.sankey_test_systems import SankeySystems

pytestmark = pytest.mark.base


def with_pv_systems(inputs: SankeyInputs, meter: str, energies_in_kwh: Sequence[float]) -> SankeyInputs:
    """Return the system with further PV systems at a meter, named ``PV+0``, ``PV+1`` and so on."""
    names = [f"PV+{k}" for k in range(len(energies_in_kwh))]
    links = [ViewLink("sun", name, kwh, "solar", "boundary", f"{name}.in") for name, kwh in zip(names, energies_in_kwh, strict=True)]
    links += [ViewLink(name, meter, kwh, "electricity", "metered", f"{name}.out") for name, kwh in zip(names, energies_in_kwh, strict=True)]
    return dataclasses.replace(inputs, nodes=inputs.nodes + tuple(ViewNode(name, "component") for name in names), links=inputs.links + tuple(links))


def input_from(graph: DrawnGraph, node: str, source: str) -> Flow:
    """Return a node's input from another node."""
    return next(f for f in graph.node(node).flows if f.is_input and f.other_end == source)


def assert_sources_are_clear(layout: Layout, meter: str) -> int:
    """Check that no source above a meter lies on the band of another one; return how many sit above it.

    The bands of the sources end side by side at the meter. A source stretches west from its own band, so it has to sit
    higher than the end of every band west of it.
    """
    assert layout.drawing is not None and not layout.faults and not layout.overlaps
    drawn = layout.drawing.drawn
    above = [d for d in layout.parameters.diagrams if d.prior == meter and layout.parameters.diagram(meter).flow(str(d.prior_flow)).value_kwh > 0]
    for diagram in above:
        tip = drawn[meter].tip(str(diagram.prior_flow))
        for other in above:
            other_tip = drawn[meter].tip(str(other.prior_flow))
            if other_tip[0] < tip[0]:
                assert TreePlacement.box_of(drawn, [diagram.component]).y0 > other_tip[1], f"{diagram.component} lies on the band of {other.component}"
    return len(above)


@pytest.mark.parametrize(
    "inputs, meter, number_above",
    [
        (SankeySystems.three_pv_systems(), "Meter", 2),
        (with_pv_systems(SankeySystems.heat_pump_house(), "Meter", [30.0, 25.0, 20.0, 15.0]), "Meter", 4),
        (with_pv_systems(SankeySystems.two_chps_and_two_batteries(), "M", [20.0]), "M", 2),
    ],
    ids=["three", "five", "two and a CHP"],
)
def test_no_source_lies_on_the_band_of_another(inputs: SankeyInputs, meter: str, number_above: int) -> None:
    """Several PV systems above a meter are staggered so that the one nearest the trunk sits highest."""
    assert assert_sources_are_clear(PlacementSearch.run(inputs), meter) == number_above


def test_grid_import_comes_from_above_when_a_chp_holds_the_tail() -> None:
    """Without a PV system the import still leaves the meter's tail to the CHP the meter hangs from."""
    inputs = SankeySystems.two_chps_and_two_batteries()
    links = tuple(link for link in inputs.links if "PV" not in (link.source, link.target))
    graph = GraphBuilder.build(dataclasses.replace(inputs, nodes=tuple(n for n in inputs.nodes if n.name != "PV"), links=links))
    imports = [f for f in graph.node("M").flows if f.is_input and f.kind is FlowKind.BOUNDARY]
    assert [Orientation.meter_rule(graph, f) for f in imports] == ["N"]


def test_the_chain_goes_before_the_largest_consumer() -> None:
    """A CHP that takes more gas than the boiler still hangs below the meter: the boiler is on the way to the building."""
    inputs = SankeySystems.boiler_house_with_waste_heat()
    links = inputs.links + (
        ViewLink("GM", "CHP", 5000.0, "natural_gas", "metered", "CHP.fuel"),
        ViewLink("CHP", "M", 1500.0, "electricity", "metered", "CHP.out"),
    )
    graph = GraphBuilder.build(dataclasses.replace(inputs, nodes=inputs.nodes + (ViewNode("CHP", "component"),), links=links))
    consumers = {f.other_end: Orientation.is_further_consumer(graph, f) for f in graph.node("GM").flows if f.kind is FlowKind.LINK}
    assert consumers == {"Boiler": False, "CHP": True}


def test_of_equal_sources_the_name_decides() -> None:
    """Two PV systems of the same energy give the same figure whatever order the run lists them in."""
    house = SankeySystems.heat_pump_house()
    own = next(link.value_kwh for link in house.links if (link.source, link.target) == ("PV", "Meter"))
    inputs = with_pv_systems(house, "Meter", [own])
    turned = dataclasses.replace(inputs, nodes=tuple(reversed(inputs.nodes)))
    assert {Orientation.tail_source(GraphBuilder.build(i), "Meter") for i in (inputs, turned)} == {"PV+0"}
    assert_sources_are_clear(PlacementSearch.run(inputs), "Meter")


def test_two_equal_batteries_do_not_cross() -> None:
    """Charge and discharge of two equal batteries are stacked in the same order, also when their port names sort differently."""
    inputs = SankeySystems.two_chps_and_two_batteries()
    links = [link for link in inputs.links if "Bat1" not in (link.source, link.target) and link.source != "Bat1 · S"]
    for link in inputs.links:
        if "Bat2" in (link.source, link.target):
            source, target = (end.replace("Bat2", "Bat1") for end in (link.source, link.target))
            label = f"A.{link.label}" if link.label.endswith("discharge") else f"Z.{link.label}"
            links.append(ViewLink(source, target, link.value_kwh, link.carrier, link.kind, label))
    layout = PlacementSearch.run(dataclasses.replace(inputs, links=tuple(links)))
    assert layout.drawing is not None and not layout.faults and not layout.overlaps
    drawn, flows = layout.drawing.drawn["M"], layout.graph.node("M").flows
    positions = {(f.other_end, f.is_input): drawn.tip(f.flow_id)[0] for f in flows if f.other_end in ("Bat1", "Bat2")}
    is_west_when_charged = positions["Bat1", False] < positions["Bat2", False]
    is_west_when_discharged = positions["Bat1", True] < positions["Bat2", True]
    assert is_west_when_charged is not is_west_when_discharged
