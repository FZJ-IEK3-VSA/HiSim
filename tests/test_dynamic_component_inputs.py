"""Tests for ``DynamicComponent.add_component_inputs_and_connect`` wiring by field name.

The method used to match the requested name as a substring of each output's display name and return
silently when no output matched, so a typo or an output rename dropped a feed with no error. It now
matches the exact output field name and refuses any listed component that does not publish it.
"""

from typing import Sequence, cast

import pytest

from hisim import loadtypes as lt
from hisim.component import Component, ComponentOutput
from hisim.config import ComponentID, ConfigBase, DisplayConfig
from hisim.dynamic_component import DuplicateComponentFeedError, DynamicComponent
from hisim.simulationparameters import SimulationParameters


class _Source:
    """A minimal source component publishing the named outputs for wiring tests."""

    def __init__(self, name: str, field_names: Sequence[str]) -> None:
        """Build outputs with the given exact field names."""
        self.component_name = name
        self.outputs = [
            ComponentOutput(
                object_name=name,
                field_name=field_name,
                load_type=lt.LoadTypes.ELECTRICITY,
                unit=lt.Units.WATT,
                component_id=ComponentID(name=name),
            )
            for field_name in field_names
        ]


def _empty_dynamic_component() -> DynamicComponent:
    """Build an empty dynamic component to wire feeds into."""
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=60)
    return DynamicComponent(
        my_component_inputs=[],
        my_component_outputs=[],
        name="Aggregator",
        my_simulation_parameters=parameters,
        my_config=ConfigBase(component_id=ComponentID(name="Aggregator")),
        my_display_config=DisplayConfig(),
    )


def _connect(component: DynamicComponent, sources: Sequence[_Source], field_name: str) -> None:
    """Call ``add_component_inputs_and_connect`` with the test's sources and fixed qualifiers."""
    component.add_component_inputs_and_connect(
        source_component_classes=[cast(Component, source) for source in sources],
        source_component_field_name=field_name,
        source_load_type=lt.LoadTypes.ELECTRICITY,
        source_unit=lt.Units.WATT,
        source_tags=[lt.InandOutputType.ELECTRICITY_CONSUMPTION_UNCONTROLLED],
        source_weight=999,
    )


@pytest.mark.base
def test_a_field_name_no_listed_component_publishes_is_refused() -> None:
    """Catches a typo or renamed output silently adding no input, as the old matcher did."""
    component = _empty_dynamic_component()
    source = _Source("Occupancy", ["ElectricalPowerConsumption", "ElectricalEnergyConsumption"])

    with pytest.raises(ValueError) as refusal:
        _connect(component, [source], "ElectricityOutput")

    message = str(refusal.value)
    assert "Occupancy" in message
    assert "ElectricityOutput" in message
    assert "ElectricalPowerConsumption" in message
    assert "ElectricalEnergyConsumption" in message
    assert not component.inputs


@pytest.mark.base
def test_a_substring_of_a_published_field_name_is_not_a_match() -> None:
    """Catches the old substring rule accepting a partial name such as ``Electrical``."""
    component = _empty_dynamic_component()
    source = _Source("Occupancy", ["ElectricalPowerConsumption"])

    with pytest.raises(ValueError):
        _connect(component, [source], "Electrical")

    assert not component.inputs


@pytest.mark.base
def test_an_exact_field_name_connects_only_that_output() -> None:
    """Catches exact matching connecting another output of the source or dropping the feed."""
    component = _empty_dynamic_component()
    source = _Source("Occupancy", ["ElectricalPowerConsumption", "ElectricalEnergyConsumption"])

    _connect(component, [source], "ElectricalPowerConsumption")

    assert [(item.src_object_name, item.src_field_name) for item in component.inputs] == [
        ("Occupancy", "ElectricalPowerConsumption")
    ]
    assert len(component.my_component_inputs) == 1
    assert component.my_component_inputs[0].source_component_field_name == "ElectricalPowerConsumption"


@pytest.mark.base
def test_every_listed_component_must_publish_the_field() -> None:
    """Catches one listed component silently skipped when another publishes the field."""
    component = _empty_dynamic_component()
    matching = _Source("Occupancy", ["ElectricalPowerConsumption"])
    missing = _Source("Other", ["ElectricityOutput"])

    with pytest.raises(ValueError) as refusal:
        _connect(component, [matching, missing], "ElectricalPowerConsumption")

    message = str(refusal.value)
    assert "Other" in message
    assert "ElectricalPowerConsumption" in message
    assert "ElectricityOutput" in message
    assert not component.inputs, "a refused call must not leave the matching component's input behind"


@pytest.mark.base
def test_an_empty_source_list_is_refused() -> None:
    """Catches an empty list returning silently with no feed added."""
    component = _empty_dynamic_component()

    with pytest.raises(ValueError, match="lists no source components"):
        _connect(component, [], "ElectricalPowerConsumption")

    assert not component.inputs


@pytest.mark.base
def test_a_source_listed_twice_is_refused_before_adding_anything() -> None:
    """Catches a duplicated source in the list silently creating two inputs for one output."""
    component = _empty_dynamic_component()
    source = _Source("Occupancy", ["ElectricalPowerConsumption"])

    with pytest.raises(DuplicateComponentFeedError) as refusal:
        _connect(component, [source, source], "ElectricalPowerConsumption")

    assert "Occupancy" in str(refusal.value)
    assert "ElectricalPowerConsumption" in str(refusal.value)
    assert not component.inputs
    assert not component.my_component_inputs


@pytest.mark.base
def test_a_source_already_fed_by_hand_is_refused_by_the_list_helper() -> None:
    """Catches mixing the singular and list helpers creating a second input for one source output."""
    component = _empty_dynamic_component()
    source = _Source("Occupancy", ["ElectricalPowerConsumption"])
    component.add_component_input_and_connect(
        source_object_name="Occupancy",
        source_component_output="ElectricalPowerConsumption",
        source_load_type=lt.LoadTypes.ELECTRICITY,
        source_unit=lt.Units.WATT,
        source_tags=[lt.InandOutputType.ELECTRICITY_CONSUMPTION_UNCONTROLLED],
        source_weight=999,
    )
    inputs_after_first_feed = len(component.inputs)

    with pytest.raises(DuplicateComponentFeedError):
        _connect(component, [source], "ElectricalPowerConsumption")

    assert len(component.inputs) == inputs_after_first_feed
    assert len(component.my_component_inputs) == 1
