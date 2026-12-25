"""Build-only gates for the metered_directly shape of every composed family that has an energy manager.

Each row of :data:`~hisim.energy_system.assemblies.twins.COMPOSED_TWINS` is derived from its composed file by
:func:`~hisim.energy_system.assemblies.twins.metered_directly_shape` — the battery and control imports and the
optional bindings naming them dropped — built without a simulation, and compared with the flat twin minus its
battery and energy manager. Every component and the evaluation order match the flat twin's; the electricity meter
gets the feeds written out in :class:`HouseWithoutManager`, one per electricity output of the house.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Any, ClassVar, Dict, FrozenSet, List, Tuple

import pytest
import yaml

from hisim.energy_system.assemblies.testing.isolation import SIMULATION_PARAMETERS
from hisim.energy_system.assemblies.twins import COMPOSED_TWINS, ComposedTwin, metered_directly_shape
from hisim.energy_system.executor import SimulationParametersReader, build_energy_system
from hisim.energy_system.loader import dump_energy_system, load_energy_system
from tests.assemblies.test_twin_gates import gate, has_battery
from tests.assemblies.twin_gate import ENERGY_SYSTEMS, Run, TwinGate, check_components, check_sequence


class HouseWithoutManager:
    """The flat twin of a composed file, without its battery and energy manager, as a person would write it."""

    #: The flat twin's components that go with the energy manager.
    DROPPED: ClassVar[FrozenSet[str]] = frozenset({"Battery", "BatteryController", "L2EMSElectricityController"})

    #: The outputs whose electricity the meter counts in every house beside the generator's own, sorted.
    IN_EVERY_HOUSE: ClassVar[Tuple[str, ...]] = ("Household.ElectricalPowerConsumption", "PVSystem.ElectricityOutput")

    #: The electricity outputs of the components only some houses have. A component not named here uses no electricity
    #: a meter counts, so a house with a gas boiler has the two feeds of every house.
    OF_COMPONENT: ClassVar[Mapping[str, Tuple[str, ...]]] = MappingProxyType(
        {
            "MoreAdvancedHeatPumpHPLib": (
                "ElectricalInputPowerBrinePump",
                "ElectricalInputPowerDHW",
                "ElectricalInputPowerForCooling",
                "ElectricalInputPowerHeatingRod",
                "ElectricalInputPowerSH",
            ),
            "ElectricHeating": ("ElectricOutputDhwPower", "ElectricOutputShPower"),
            "SolarThermalSystem": ("ElectricityConsumptionOutput",),
            "CarBattery_1": ("AcBatteryChargingPower",),
        }
    )

    #: The feeds that name the kind of component they come from.
    COMPONENT_TYPES: ClassVar[Mapping[str, str]] = MappingProxyType(
        {"PVSystem.ElectricityOutput": "PV", "CarBattery_1.AcBatteryChargingPower": "CAR_BATTERY"}
    )

    @classmethod
    def meter_feeds(cls, components: Iterable[str]) -> List[Dict[str, Any]]:
        """The feeds of the electricity meter that measures every output itself: weight 999, no dispatch."""
        outputs = [*cls.IN_EVERY_HOUSE, *(f"{name}.{output}" for name in components for output in cls.OF_COMPONENT.get(name, ()))]
        feeds: List[Dict[str, Any]] = [
            {"from": output, "tags": ["ELECTRICITY_CONSUMPTION_UNCONTROLLED"], "weight": 999} for output in sorted(outputs)
        ]
        for feed in feeds:
            if feed["from"] in cls.COMPONENT_TYPES:
                feed["component_type"] = cls.COMPONENT_TYPES[feed["from"]]
            if feed["from"] == "PVSystem.ElectricityOutput":
                feed["tags"] = ["ELECTRICITY_PRODUCTION"]
        return feeds

    @classmethod
    def document(cls, entry: ComposedTwin) -> Dict[str, Any]:
        """The flat twin without the dropped components and the inputs that name them, its meter fed by the outputs themselves."""
        document: Dict[str, Any] = yaml.safe_load((ENERGY_SYSTEMS / entry.twin).read_text(encoding="utf-8"))
        components = {name: dict(component) for name, component in document["components"].items() if name not in cls.DROPPED}
        for component in components.values():
            kept = [item for item in component.pop("inputs", []) if not (isinstance(item, str) and item in cls.DROPPED)]
            if kept:
                component["inputs"] = kept
        components["ElectricityMeter"]["inputs"] = cls.meter_feeds(components)
        return {**document, "components": components}


def metered_directly_gate(stem: str) -> TwinGate:
    """The build-only gate of the composed twin ``stem`` in its metered_directly shape."""
    base = gate(stem)
    return TwinGate(
        base.entry,
        neutral_swaps=base.neutral_swaps,
        g7_component=None,
        g7_line=None,
        twin_document=HouseWithoutManager.document(base.entry),
    )


def build_metered_directly(entry: ComposedTwin, directory: Path) -> Dict[str, Any]:
    """Build the derived metered_directly composed file in ``directory`` and return its document as built."""
    derived = metered_directly_shape(load_energy_system(ENERGY_SYSTEMS / entry.composed))
    path = directory / entry.composed
    path.write_text(dump_energy_system(derived), encoding="utf-8")
    parameters = SimulationParametersReader.build(dict(SIMULATION_PARAMETERS), str(directory / "parameters"))
    built = build_energy_system(path, parameters)
    document: Dict[str, Any] = yaml.safe_load(dump_energy_system(built.model))
    return document


@pytest.fixture(
    scope="module",
    name="metered_directly_built",
    params=[stem for stem in sorted(COMPOSED_TWINS) if has_battery(stem)],
)
def fixture_metered_directly_built(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> Tuple[TwinGate, Run]:
    """The metered_directly gate and its built composed document, once per family."""
    build_gate = metered_directly_gate(request.param)
    document = build_metered_directly(build_gate.entry, tmp_path_factory.mktemp(f"{request.param}_metered_directly"))
    return build_gate, Run(document=document)


@pytest.mark.assemblies
def test_the_metered_directly_shape_is_the_twin_without_its_manager(metered_directly_built: Tuple[TwinGate, Run]) -> None:
    """Catches a composed import, optional binding or meter feed that differs from the twin's without its energy manager."""
    metered_gate, composed = metered_directly_built
    check_components(metered_gate, {"composed": composed})


@pytest.mark.assemblies
def test_the_metered_directly_sequence_is_the_twins_up_to_the_neutral_swap(
    metered_directly_built: Tuple[TwinGate, Run]
) -> None:
    """Catches an evaluation order other than the metered_directly twin's up to its neutral buffer-cylinder swap."""
    metered_gate, composed = metered_directly_built
    check_sequence(metered_gate, {"composed": composed})
