"""Every energy port of every component has a plain name in the style table of the Sankey figure.

A port without an entry is drawn with the name of the port the energy comes from or, at the edge of the figure, with that of
its boundary node; without either it is drawn with its field name, such as ``DefrostHeatToAmbientInWatt``. The test looks up
each port as a flow without either. The ports come from two places:
from every component the sweep builds, and from the source text, because a component can declare a port only in some
configurations (the heat distribution stores heat in its pipes only without a buffer in front of it).
"""

import ast
import re
from pathlib import Path
from typing import Dict, Iterator, List, Set, Tuple, Union

import pytest

from hisim.component import ComponentInput, ComponentOutput
from hisim.postprocessing.energy_balance.figure.graph import Flow, FlowKind
from hisim.postprocessing.energy_balance.figure.style import SankeyStyle
from hisim.simulationparameters import SimulationParameters
from tests.component_sweep import ComponentSweep

pytestmark = pytest.mark.base

#: A component class and the field name of one of its energy ports.
Port = Tuple[str, str]


def ports_of_the_sweep() -> Iterator[Port]:
    """Yield the energy ports and the mass flows of the fluid loops of every component the sweep builds."""
    for entry in ComponentSweep.built_components(SimulationParameters.one_day_only(year=2021, seconds_per_timestep=3600)):
        class_name = entry.component_class.__name__
        channels: List[Union[ComponentInput, ComponentOutput]] = [*entry.component.outputs, *entry.component.inputs]
        yield from ((class_name, channel.field_name) for channel in channels if channel.energy_port is not None)
        for port_set in entry.component.port_sets_in_the_energy_balance():
            flow = port_set.channels.get(port_set.pumped_flow_quantity)
            if port_set.loop.pumps and isinstance(flow, ComponentOutput):
                yield class_name, flow.field_name  # the view names a loop's heat after the output that publishes its flow


def ports_of_a_source(source: str) -> Iterator[Port]:
    """Yield the port of every call with an ``energy_port=``: its field name as a string, or as a constant (``self.HeatLossInWatt``).

    A constant that the class itself does not assign, such as an inherited one, stands for its own name. A field name in a
    variable, as in the building's loop over its heat flows, cannot be read here; the sweep has to build such a port.
    """
    for definition in (node for node in ast.walk(ast.parse(source)) if isinstance(node, ast.ClassDef)):
        constants: Dict[str, str] = {}
        for statement in definition.body:
            targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target] if isinstance(statement, ast.AnnAssign) else []
            value = getattr(statement, "value", None)
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                constants.update({target.id: value.value for target in targets if isinstance(target, ast.Name)})
        for call in (node for node in ast.walk(definition) if isinstance(node, ast.Call)):
            keywords = {keyword.arg: keyword.value for keyword in call.keywords}
            name = keywords.get("field_name") or (call.args[1] if len(call.args) > 1 else None)
            if "energy_port" in keywords and isinstance(name, ast.Attribute):
                yield definition.name, constants.get(name.attr, name.attr)
            elif "energy_port" in keywords and isinstance(name, ast.Constant):
                yield definition.name, str(name.value)


def is_raw(name: str) -> bool:
    """Return whether a name reads like a field name: a small letter directly before a capital one (``HeatLossInWatt``)."""
    return re.search(r"[a-z][A-Z]", name) is not None


def test_ports_of_a_source_reads_every_way_to_name_a_port() -> None:
    """Catches a scan that skips a port: it reads constants and strings and ignores calls without an energy port or with a variable."""
    source = (
        "class A:\n"
        "    LOSS = 'HeatLossInWatt'\n"
        "    def __init__(self):\n"
        "        self.add_output(self.name, self.LOSS, energy_port=port)\n"
        "        self.add_output(field_name=self.Other, energy_port=port)\n"
        "        self.add_output(self.name, 'PumpHeatInWatt', energy_port=port)\n"
        "        self.add_output(self.name, name, energy_port=port)\n"
        "        self.add_output(self.name, self.State)\n"
    )
    assert list(ports_of_a_source(source)) == [("A", "HeatLossInWatt"), ("A", "Other"), ("A", "PumpHeatInWatt")]


def test_no_energy_port_is_drawn_with_its_field_name() -> None:
    """Catches a new energy port without an entry in ``port_names`` of ``sankey_style.yaml``, and an entry that is a field name itself."""
    style = SankeyStyle.load()
    ports: Set[Port] = set(ports_of_the_sweep())
    for path in (Path(__file__).resolve().parents[1] / "hisim" / "components").rglob("*.py"):
        ports.update(ports_of_a_source(path.read_text(encoding="utf-8")))
    assert ("HeatDistribution", "ThermalEnergyIncreaseInPipeWater") in ports and ("GenericBoiler", "WaterOutputMassFlowSh") in ports
    raw = []
    for class_name, port in sorted(ports):
        flows = [Flow("N|p", "N", f"N.{port}", value_kwh, None, FlowKind.LOSS, "") for value_kwh in (1.0, -1.0)]
        names = [style.flow_name(flow, class_name) for flow in flows]
        if port in names or any(is_raw(name) for name in names):
            raw.append(f"{class_name}.{port}")
    assert not raw, f"give these ports a name under port_names in sankey_style.yaml: {raw}"


@pytest.mark.parametrize("tank", ["SimpleHotWaterStorage", "StratifiedHotWaterStorage", "SimpleDHWStorage", "StratifiedDHWStorage"])
def test_every_tank_calls_its_heat_loss_a_standby_loss(tank: str) -> None:
    """Catches a tank class without its own entry: its loss would be drawn with the general name of any heat loss."""
    flow = Flow("N|p", "N", "N.HeatLossInWatt", 1.0, None, FlowKind.LOSS, "")
    assert SankeyStyle.load().flow_name(flow, tank) == "Standby loss"
