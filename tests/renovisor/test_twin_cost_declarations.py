"""Every base file the translator can select passes the simulator's pre-run cost-declaration check.

A RenoVisor calculation always asks for lifecycle costs, and the setup rules `CB-08` and `CB-09`
(`hisim/setup_rules/components.py`) refuse such a run before its first timestep when a component's class declares no
`cost_relevance`, or declares `PRICED` with nothing that can produce its cost facts. Several
component classes are in the second state today (the list is the bead hisim-cost-data-l07.12), among them
the car pair and the air conditioner. The translator never selects the two files that wire them
(an electric vehicle and an air conditioner are ``not_implemented_yet``), so no calculation is
refused (decision of 2026-09-23). This test keeps it that way: a file added to `BaseFiles` with
such a class fails here, not in a user's cost run.

It applies the rules' own statement, `CostDeclarationRule.refusal`, to every class a file
names, those of its imports included, so the test and the refusal cannot disagree about which
classes are refused. What the check does not cover is whether
the facts a class produces can be priced against the country's cost database; that is checked by
the end-to-end run tests, `tests/renovisor/test_run.py` and `tests/renovisor/test_staged_economics.py`.

The second half asks the question the existing-asset register depends on (renovisorissues #48):
every `PRICED` class a selectable file wires is something the house already has in the register --
the heat generator, a device of `DeviceAssets`, a part of `TwinEquipment` -- because a priced class
the register does not hold is bought new by the do-nothing reference. A class that is missing fails
here by name rather than being exempted.
"""

import importlib
from pathlib import Path
from typing import Dict, List, Set

import pytest

from hisim.component import Component
from hisim.economics.adapter import FactsExtractors
from hisim.contracts.cost_facts import CostRelevance
from hisim.energy_system.assemblies.expansion import expand_imports
from hisim.energy_system.loader import load_energy_system
from hisim.energy_system.schema_classes import ComponentClassScan
from hisim.renovisor.economics import DeviceAssets, TwinEquipment
from hisim.renovisor.pv_arrays import PvArray
from hisim.renovisor.translate import BaseFiles
from hisim.renovisor.translate_editor import default_assembly_resolver
from hisim.setup_rules.components import CostDeclarationRule

pytestmark = pytest.mark.base

REPOSITORY = Path(__file__).resolve().parents[2]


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
    "file_name, refused",
    [
        ("household_heatpump_car_building_sizer.composed.energy_system.yaml", {"Car", "CarBattery"}),
        ("simple_air_conditioner_household_building_sizer.composed.energy_system.yaml", {"SimpleAirConditioner"}),
    ],
)
def test_the_two_unselected_houses_are_the_ones_the_check_refuses(file_name: str, refused: Set[str]) -> None:
    """The check has teeth: the car and air-conditioner houses fail it, and are not selectable.

    It pins exactly the classes the check refuses in each, so when the car pair or the air
    conditioner gains a facts source this test fails and says the exclusion is no longer needed
    for cost reasons, and a further refused class in either house is noticed too.
    """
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

    Each row's primary ``component_class`` is the name of a ``Component`` subclass one of the
    selectable twins wires, and a key of the cost adapter's table the register reads its facts
    through. Any ``additional_component_classes`` (such as opt-in stratified storage variants
    replacing a simple storage class) must likewise resolve to a declared ``Component`` subclass
    and a key of the cost adapter's table.
    """
    twin_classes = {
        component_class.__name__: component_class
        for file_name in BaseFiles.file_names()
        for component_class in classes_of(file_name)
    }
    known_component_classes = {
        component_class.__name__: component_class for component_class in ComponentClassScan.collect()
    }
    for equipment in TwinEquipment.ALL:
        primary = equipment.component_class
        assert primary in twin_classes, (equipment, primary)
        assert issubclass(twin_classes[primary], Component), (equipment, primary)
        assert primary in FactsExtractors.BY_CLASS_NAME, (equipment, primary)
        for class_name in equipment.additional_component_classes:
            assert class_name in known_component_classes, (equipment, class_name)
            assert issubclass(known_component_classes[class_name], Component), (equipment, class_name)
            assert class_name in FactsExtractors.BY_CLASS_NAME, (equipment, class_name)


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
    covered |= {class_name for equipment in TwinEquipment.ALL for class_name in equipment.all_component_classes()}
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
