"""Tests for the SimpleControllerConfig preset and classname classmethods, and for the controller's switching."""

import dataclasses
from typing import Optional

import pytest

from hisim.component_system import BuiltSystem
from hisim.components.controller_l1_example_controller import SimpleController, SimpleControllerConfig
from hisim.components.example_storage import SimpleStorage, SimpleStorageConfig
from hisim.config import ComponentID
from hisim.setup_rules.components import LoadTypeAgrees, UnitAgrees
from hisim.simulationparameters import SimulationParameters
from tests.part_load_rigs import AllInputsRig


def _assert_defaults(config: SimpleControllerConfig, expected_building: Optional[str]) -> None:
    """Assert ``config`` carries the documented default values.

    Only the component identity is allowed to vary; the class has no other field.
    """
    assert isinstance(config, SimpleControllerConfig)
    assert config.component_id.name == "SimpleController"
    assert config.component_id.building == expected_building


@pytest.mark.base
def test_preset_standard_defaults() -> None:
    """``preset_standard`` returns the documented defaults under the name it is given."""
    config = SimpleControllerConfig.preset_standard("SimpleController")
    _assert_defaults(config, None)


@pytest.mark.base
def test_a_preset_config_takes_a_building_by_replacement() -> None:
    """A preset takes only a name, so an identity carrying a building is substituted afterwards."""
    config = dataclasses.replace(
        SimpleControllerConfig.preset_standard("SimpleController"),
        component_id=ComponentID(name="SimpleController", building="BUI2"),
    )
    _assert_defaults(config, "BUI2")


@pytest.mark.base
def test_an_empty_building_label_is_refused() -> None:
    """An empty building label is refused at the identity, naming the field.

    Passed through, it would silently join into a key with a leading underscore — a component
    nobody addressed that way — so the identity layer refuses it where it is written.
    """
    with pytest.raises(ValueError, match="building label"):
        ComponentID(name="SimpleController", building="")


@pytest.mark.base
def test_any_identifier_is_accepted_as_the_building() -> None:
    """Any identifier serves as the building of a preset-built configuration."""
    config = dataclasses.replace(
        SimpleControllerConfig.preset_standard("SimpleController"),
        component_id=ComponentID(name="SimpleController", building="haus42"),
    )
    _assert_defaults(config, "haus42")


@pytest.mark.base
def test_get_main_classname() -> None:
    """``get_main_classname`` returns the fully-qualified ``SimpleController`` path."""
    classname = SimpleControllerConfig.get_main_classname()
    assert isinstance(classname, str)
    assert "SimpleController" in classname
    assert classname == SimpleController.get_full_classname()
    assert SimpleControllerConfig.MAIN_CLASS == classname


@pytest.mark.base
def test_config_is_pure_and_does_not_mutate() -> None:
    """Two calls with different buildings produce independent configs."""
    first = SimpleControllerConfig.preset_standard("SimpleController")
    second = dataclasses.replace(
        SimpleControllerConfig.preset_standard("SimpleController"),
        component_id=ComponentID(name="SimpleController", building="BUI2"),
    )
    assert first.component_id.building is None
    assert second.component_id.building == "BUI2"


@pytest.mark.base
def test_the_heater_switches_at_the_two_levels_and_stays_in_between() -> None:
    """Catches a switch at the wrong level and a heater that forgets between the levels whether it runs."""
    controller = SimpleController(
        SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60), SimpleControllerConfig.preset_standard("SimpleController")
    )
    stsv, fakes = AllInputsRig.build(controller)
    published = []
    for timestep, fill_level_in_percent in enumerate((50.0, 39.0, 50.0, 98.0, 100.0, 50.0)):
        controller.i_save_state()
        controller.i_restore_state()
        outputs = AllInputsRig.step(controller, stsv, fakes, {SimpleController.StorageFillLevel: fill_level_in_percent}, timestep=timestep)
        published.append(outputs[SimpleController.GasHeaterPowerLevel])

    assert published == [0.0, 1.0, 1.0, 1.0, 0.0, 0.0]


@pytest.mark.base
def test_the_controller_reads_the_fill_level_of_the_example_storage() -> None:
    """Catches an input in another unit than the storage's fill level, or for the load type of one kind of storage only."""
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60)
    controller = SimpleController(parameters, SimpleControllerConfig.preset_standard("SimpleController"))
    storage = SimpleStorage(parameters, SimpleStorageConfig.preset_thermal("SimpleStorage"))
    controller.storage_fill_level_channel.source_output = storage.current_fill_percent
    wired = BuiltSystem(components=(controller,))
    assert not [*LoadTypeAgrees().check(wired), *UnitAgrees().check(wired)]
