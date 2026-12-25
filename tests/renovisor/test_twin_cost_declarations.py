"""Every twin the translator can select passes the simulator's pre-run cost-declaration check.

A RenoVisor calculation always asks for lifecycle costs, and the setup rules `CB-08` and `CB-09`
(`hisim/setup_rules/components.py`) refuse such a run before its first timestep when a component's class declares no
`cost_relevance`, or declares `PRICED` with nothing that can produce its cost facts. Several
component classes are in the second state today (the list is the bead hisim-cost-data-l07.12), among them
the car pair and the air conditioner. The translator never selects the two twins that wire them
(an electric vehicle and an air conditioner are ``not_implemented_yet``), so no calculation is
refused (decision of 2026-09-23). This test keeps it that way: a twin added to `BaseFiles` with
such a class fails here, not in a user's cost run.

It applies the rules' own statement, `CostDeclarationRule.refusal`, to every class a twin
names -- in its components and in the options of its grouped variants alike -- so the test and the
refusal cannot disagree about which classes are refused. What the check does not cover is whether
the facts a class produces can be priced against the country's cost database; that is checked by
the end-to-end run tests, `tests/renovisor/test_run.py` and `tests/renovisor/test_staged_economics.py`.

The second half asks the question the existing-asset register depends on (renovisorissues #48):
every `PRICED` class a selectable twin wires is something the house already has in the register --
the heat generator, a device of `DeviceAssets`, a part of `TwinEquipment` -- because a priced class
the register does not hold is bought new by the do-nothing reference. A class that is missing fails
here by name rather than being exempted.
"""

import importlib
from pathlib import Path
from typing import Any, Dict, Iterator, List, Set

import pytest

from hisim.component import Component
from hisim.economics.adapter import FactsExtractors
from hisim.economics.facts import CostRelevance
from hisim.energy_system.assemblies.expansion import expand_imports
from hisim.energy_system.loader import load_energy_system
from hisim.renovisor.economics import DeviceAssets, TwinEquipment
from hisim.renovisor.pv_arrays import PvArray
from hisim.renovisor.translate import BaseFiles
from hisim.renovisor.translate_editor import default_assembly_resolver
from hisim.setup_rules.components import CostDeclarationRule

pytestmark = pytest.mark.base

REPOSITORY = Path(__file__).resolve().parents[2]


def class_paths(node: Any) -> Iterator[str]:
    """Every ``class:`` value anywhere in a parsed energy-system file, its variants included."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "class" and isinstance(value, str):
                yield value
            else:
                yield from class_paths(value)
    elif isinstance(node, list):
        for item in node:
            yield from class_paths(item)


def classes_of(file_name: str) -> Set[type]:
    """The component classes one base file wires, expanding its imports when it has any."""
    return set(components_of(file_name).values())


def refused_by_the_check(classes: Set[type]) -> List[str]:
    """The names of the classes the simulator's pre-run cost-declaration check refuses."""
    return sorted(
        component_class.__name__
        for component_class in classes
        if CostDeclarationRule.refusal(component_class) is not None
    )


def test_the_translator_can_select_a_twin() -> None:
    """`BaseFiles` names at least one twin, so the parametrized check below is not vacuous."""
    assert BaseFiles.file_names()


@pytest.mark.parametrize("file_name", BaseFiles.file_names())
def test_every_selectable_twin_passes_the_cost_declaration_check(file_name: str) -> None:
    """No class of a twin the translator can select is refused by the pre-run cost check.

    Every class declares its cost relevance, and every `PRICED` one has a facts source, so the
    simulator's pre-run check lets a cost run through.

    Whether those facts are then priced against the country's cost database is checked by the
    end-to-end run tests, not here.
    """
    assert not refused_by_the_check(classes_of(file_name)), (
        f"{file_name} would be refused by the pre-run cost-declaration check"
    )


@pytest.mark.parametrize(
    "stem, refused",
    [
        ("household_heatpump_car_building_sizer", {"Car", "CarBattery"}),
        ("simple_air_conditioner_household_building_sizer", {"SimpleAirConditioner"}),
    ],
)
def test_the_two_unselected_twins_are_the_ones_the_check_refuses(stem: str, refused: Set[str]) -> None:
    """The check has teeth: the car and air-conditioner twins fail it, and are not selectable.

    It pins exactly the classes the check refuses in each, so when the car pair or the air
    conditioner gains a facts source this test fails and says the exclusion is no longer needed
    for cost reasons, and a further refused class in either twin is noticed too.
    """
    file_name = stem + BaseFiles.SUFFIX
    assert set(refused_by_the_check(classes_of(file_name))) == refused
    assert file_name not in BaseFiles.file_names()


def components_of(file_name: str) -> Dict[str, type]:
    """Component key -> class of one base file (its imports expanded when it has any)."""
    path = REPOSITORY / BaseFiles.DIRECTORY / file_name
    model = load_energy_system(path)
    if model.imports:
        model, _ = expand_imports(model, default_assembly_resolver())
    found: Dict[str, type] = {}
    for entry in model.declared_entries():
        module, _, name = entry.class_path.rpartition(".")
        found[entry.name] = getattr(importlib.import_module(module), name)
    return found


def test_every_equipment_row_is_a_component_class_of_a_twin_and_of_the_adapter() -> None:
    """A renamed class would otherwise drop out of the register without a word.

    Each row's ``component_class`` is the name of a ``Component`` subclass one of the selectable
    twins wires, and a key of the cost adapter's table the register reads its facts through.
    """
    twin_classes = {
        component_class.__name__: component_class
        for file_name in BaseFiles.file_names()
        for component_class in classes_of(file_name)
    }
    for equipment in TwinEquipment.ALL:
        assert equipment.component_class in twin_classes, equipment
        assert issubclass(twin_classes[equipment.component_class], Component), equipment
        assert equipment.component_class in FactsExtractors.BY_CLASS_NAME, equipment


@pytest.mark.parametrize("file_name", BaseFiles.file_names())
def test_every_priced_class_of_a_selectable_twin_is_in_the_register(file_name: str) -> None:
    """The register holds every priced part of the house, so the reference buys none of them.

    Covered are the twin's heat generator (``BaseFiles.generator_component``), the devices of
    ``DeviceAssets`` (by the component key the twin gives them), its solar array and the parts of
    ``TwinEquipment`` (by class). "Priced" is the simulator's own reading of a class's
    ``cost_relevance``.
    """
    components = components_of(file_name)
    covered = {components[BaseFiles.generator_component(file_name)].__name__}
    covered |= {components[device.component].__name__ for device in DeviceAssets.ALL if device.component in components}
    covered |= {components[PvArray.COMPONENT.format(name=PvArray.UNKNOWN_FACE_NAME)].__name__}
    covered |= {equipment.component_class for equipment in TwinEquipment.ALL}
    priced = {
        component_class.__name__
        for component_class in classes_of(file_name)
        if getattr(component_class, "cost_relevance", CostRelevance.UNDECLARED) is CostRelevance.PRICED
    }
    assert priced, file_name
    assert not sorted(priced - covered), f"{file_name}: priced classes the register does not hold"


def test_the_battery_l1_controller_of_a_selectable_twin_has_no_cost() -> None:
    """The new controller coordinates a device; it is not an asset the lifecycle cost engine buys."""
    from hisim.components.controller_l1_battery import BatteryController  # pylint: disable=import-outside-toplevel

    assert BatteryController.cost_relevance is CostRelevance.FREE_OF_COST
    assert any("BatteryController" in name for file_name in BaseFiles.file_names() for name in components_of(file_name))
