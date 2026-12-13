"""The energy manager signals controllers only, and the grid meter sums the devices' ports.

Bead hisim-component-physics-4g9.38. An L2 controller sends incentive signals to L1 controllers, never a command to
physics, and nothing in the simulation reads a meter, except the listed exceptions of bead hisim-repo-cleanup-o6a.22.
These tests walk every recorded twin and every assembly of the library, so a battery wired straight to the manager or
a meter fed the manager's balance fails in this test rather than as a wrong grid bill. Two exceptions are named: the
building's set-temperature modifier, until bead hisim-component-physics-4g9.37 moves that signal off the building, and
the two CHPs of the dynamic_components demo, until bead hisim-chp-dispatch-l1-a0a8 gives the CHP an L1 controller.
"""

from __future__ import annotations

import importlib
from functools import lru_cache
from pathlib import Path
from typing import Any, ClassVar, Dict, Iterator, List, Mapping, Tuple, Type, cast

import pytest
import yaml

from hisim.component import ComponentKinds, L1ControllerComponent, L2ControllerComponent, MeterComponent
from hisim.components.building.building import Building
from hisim.components.controller_l2_energy_management_system import L2GenericEnergyManagementSystem

pytestmark = pytest.mark.base


class Fleet:
    """Where the recorded twins and the assembly library live, and the classes and exceptions the walks name."""

    ROOT: ClassVar[Path] = Path(__file__).resolve().parents[1]
    ENERGY_SYSTEMS: ClassVar[Path] = ROOT / "energy_systems"
    ASSEMBLIES: ClassVar[Path] = ENERGY_SYSTEMS / "assemblies"
    RENOVISOR_TWINS: ClassVar[Path] = ROOT / "tests" / "renovisor"
    TEST_TWINS: ClassVar[Path] = ROOT / "tests" / "energy_systems"

    #: The kinds an L2 signal may reach: its own level and the L1 controllers it coordinates.
    CONTROLLER_KINDS: ClassVar[Tuple[Type[Any], ...]] = (L1ControllerComponent, L2ControllerComponent)

    #: One of the two outputs of the manager that still reach physics; bead hisim-component-physics-4g9.37 moves it.
    BUILDING_MODIFIER_EXCEPTION: ClassVar[Tuple[Type[Any], str]] = (
        Building,
        L2GenericEnergyManagementSystem.BuildingTemperatureModifierInKelvin,
    )

    #: The other: the demo twin's two CHPs take the manager's dispatch straight into a device input, until bead
    #: hisim-chp-dispatch-l1-a0a8 gives the CHP an L1 controller as the battery has.
    CHP_DISPATCH_EXCEPTION: ClassVar[Tuple[str, Tuple[str, ...]]] = ("dynamic_components.energy_system.yaml", ("CHP1", "CHP2"))

    BATTERY_CLASS: ClassVar[str] = "hisim.components.advanced_battery_bslib.Battery"
    BATTERY_CONTROLLER_CLASS: ClassVar[str] = "hisim.components.controller_l1_battery.BatteryController"
    MANAGER_CLASS: ClassVar[str] = "hisim.components.controller_l2_energy_management_system.L2GenericEnergyManagementSystem"


@lru_cache(maxsize=None)
def kind_of(class_path: str) -> Type[Any]:
    """Return the one kind base class of a component class named by its dotted path."""
    module_name, _, class_name = class_path.rpartition(".")
    component_class = getattr(importlib.import_module(module_name), class_name)
    return ComponentKinds.of(component_class)


def component_scopes(node: Any, inherited: Mapping[str, Any] | None = None) -> Iterator[Dict[str, Any]]:
    """Yield every ``components`` mapping of a document, with the entries it inherits from outer scopes."""
    if isinstance(node, dict):
        components = node.get("components")
        if isinstance(components, dict):
            merged: Dict[str, Any] = {**(inherited or {}), **components}
            yield merged
            for value in components.values():
                yield from component_scopes(value, merged)
        for key, value in node.items():
            if key != "components":
                yield from component_scopes(value, merged if isinstance(components, dict) else inherited)
    elif isinstance(node, list):
        for item in node:
            yield from component_scopes(item, inherited)


def classes_of(scope: Mapping[str, Any]) -> Dict[str, str]:
    """Return the class path of every declared component in one scope."""
    return {
        name: entry["class"]
        for name, entry in scope.items()
        if isinstance(entry, dict) and isinstance(entry.get("class"), str)
    }


def source_of(item: Any) -> Tuple[str, str | None]:
    """Return the component and output one input item names, or an empty pair for a placeholder."""
    if isinstance(item, str):
        return item, None
    if isinstance(item, dict) and isinstance(item.get("from"), str):
        component, separator, output = item["from"].partition(".")
        return component, output if separator else None
    return "", None


def twin_files() -> List[Path]:
    """Return every recorded twin, grouped variant, composed file and RenoVisor fixture twin."""
    files = sorted(Fleet.ENERGY_SYSTEMS.glob("*.energy_system.yaml"))
    files += sorted(Fleet.RENOVISOR_TWINS.rglob("*.energy_system.yaml"))
    files += sorted(Fleet.TEST_TWINS.glob("*.energy_system.yaml"))
    return files


def test_no_manager_output_reaches_physics_or_a_meter_in_any_recorded_twin() -> None:
    """Catches an L2 signal wired to a device or a meter anywhere in the recorded fleet.

    The manager's building modifier is the named exception here; the test also checks that Building's own default
    connection from the manager names exactly that output, so a second signal to physics cannot hide behind it.
    """
    building_defaults = Building.get_default_connections_from_energy_management_system(cast(Any, None))
    assert [connection.source_output_name for connection in building_defaults] == [Fleet.BUILDING_MODIFIER_EXCEPTION[1]]

    faults: List[str] = []
    for path in twin_files():
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        for scope in component_scopes(document):
            classes = classes_of(scope)
            kinds = {name: kind_of(class_path) for name, class_path in classes.items()}
            for target_name, entry in scope.items():
                if not isinstance(entry, dict):
                    continue
                target_kind = kinds.get(target_name)
                for item in entry.get("inputs", []):
                    source_name, output = source_of(item)
                    if classes.get(source_name) != Fleet.MANAGER_CLASS:
                        continue
                    if target_kind in Fleet.CONTROLLER_KINDS:
                        continue
                    if (
                        classes.get(target_name) == f"{Building.__module__}.{Building.__name__}"
                        and (output is None or output == Fleet.BUILDING_MODIFIER_EXCEPTION[1])
                    ):
                        continue
                    faults.append(
                        f"{path.name}: {source_name}.{output or 'default'} -> {target_name} "
                        f"({getattr(target_kind, '__name__', 'unknown')})"
                    )
    assert not faults, "manager outputs reaching physics or a meter:\n" + "\n".join(sorted(set(faults)))


def test_every_dispatch_that_commands_an_input_targets_a_controller() -> None:
    """Catches a dispatch back-channel wired into a device input instead of an L1 controller's offer input."""
    faults: List[str] = []
    for path in twin_files():
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        for scope in component_scopes(document):
            kinds = {name: kind_of(class_path) for name, class_path in classes_of(scope).items()}
            for target_name, entry in scope.items():
                if not isinstance(entry, dict):
                    continue
                for item in entry.get("inputs", []):
                    if not isinstance(item, dict) or not isinstance(item.get("dispatch"), dict):
                        continue
                    dispatch = item["dispatch"]
                    if dispatch.get("target_input") is None:
                        continue
                    source_name, _ = source_of(item)
                    component = dispatch.get("target_component") or source_name
                    if path.name == Fleet.CHP_DISPATCH_EXCEPTION[0] and source_name in Fleet.CHP_DISPATCH_EXCEPTION[1]:
                        continue
                    if kinds.get(component) not in Fleet.CONTROLLER_KINDS:
                        faults.append(f"{path.name}: {target_name} dispatch of {item.get('from')} targets {component}")
    assert not faults, "dispatch back-channels into devices:\n" + "\n".join(sorted(set(faults)))


def test_every_battery_of_a_recorded_twin_has_its_l1_controller() -> None:
    """Catches a battery whose mandatory power input is again wired straight to the energy manager."""
    faults: List[str] = []
    for path in twin_files():
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        for scope in component_scopes(document):
            classes = classes_of(scope)
            batteries = [name for name, class_path in classes.items() if class_path == Fleet.BATTERY_CLASS]
            if not batteries:
                continue
            controllers = {name for name, class_path in classes.items() if class_path == Fleet.BATTERY_CONTROLLER_CLASS}
            for battery in batteries:
                inputs = scope[battery].get("inputs", [])
                if not any(isinstance(item, str) and item in controllers for item in inputs):
                    faults.append(f"{path.name}: {battery} has no {Fleet.BATTERY_CONTROLLER_CLASS}")
    assert not faults, "batteries without their L1 controller:\n" + "\n".join(sorted(set(faults)))


def test_every_controllable_assembly_output_names_a_controller_component() -> None:
    """Catches the assembly library offering a device input as the target of an L2 dispatch signal."""
    faults: List[str] = []
    for path in sorted(Fleet.ASSEMBLIES.rglob("*.assembly.yaml")):
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        components = document.get("components", {})
        kinds = {name: kind_of(entry["class"]) for name, entry in components.items() if isinstance(entry, dict) and "class" in entry}
        for port_name, port in (document.get("interface", {}).get("provides", {}) or {}).items():
            if not isinstance(port, dict) or not isinstance(port.get("controllable"), dict):
                continue
            controllable = port["controllable"]
            if "target_input" not in controllable:
                continue
            target = controllable.get("target_component")
            if target is None or kinds.get(target) not in Fleet.CONTROLLER_KINDS:
                faults.append(f"{path.name}: {port_name} targets {target!r}")
    assert not faults, "assembly dispatch targets that are not controllers:\n" + "\n".join(sorted(set(faults)))


def test_the_manager_s_counterfactual_heat_pump_inputs_come_from_l1_controllers() -> None:
    """The own-need and own-charge signals are L1 state, not model internals of a physics device.

    ``component_design_principles.md`` §A lets an L2 read anything except a meter, and §B.2 allows port quantities
    and state signals but not another component's model coefficients. These two counterfactual signals are published
    by the heat pump's L1 controllers, so the manager's PV-mode power target stays within the principles.
    """
    counterfactual_tags = {"OWN_NEED_ELECTRICITY", "OWN_NEED_CHARGE"}
    found = 0
    for path in twin_files():
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        for scope in component_scopes(document):
            kinds = {name: kind_of(class_path) for name, class_path in classes_of(scope).items()}
            for entry in scope.values():
                if not isinstance(entry, dict):
                    continue
                for item in entry.get("inputs", []):
                    if not isinstance(item, dict) or not counterfactual_tags.intersection(item.get("tags", [])):
                        continue
                    source_name, _ = source_of(item)
                    assert kinds.get(source_name) is L1ControllerComponent, f"{path.name}: {item}"
                    found += 1
    assert found, "no counterfactual heat-pump feed was found in the recorded twins"


def test_the_meter_of_every_recorded_twin_reads_no_controller_output() -> None:
    """Catches the grid meter taking the manager's balance as its truth instead of the devices' ports."""
    faults: List[str] = []
    for path in twin_files():
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        for scope in component_scopes(document):
            classes = classes_of(scope)
            kinds = {name: kind_of(class_path) for name, class_path in classes.items()}
            for name, entry in scope.items():
                if not isinstance(entry, dict) or kinds.get(name) is not MeterComponent:
                    continue
                for item in entry.get("inputs", []):
                    source_name, _ = source_of(item)
                    if classes.get(source_name) == Fleet.MANAGER_CLASS:
                        faults.append(f"{path.name}: {name} reads {source_name}")
    assert not faults, "meters reading a controller:\n" + "\n".join(sorted(set(faults)))
