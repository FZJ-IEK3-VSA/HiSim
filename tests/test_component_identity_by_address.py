"""Two instances of one class under different imports keep apart everything a run keys by component.

An assembly imported twice gives two members one plain name: ``pv-east-PVSystem`` and ``pv-west-PVSystem`` are
both ``PVSystem`` (``assemblies_spec.md`` §2.4). Whatever a run keys per component -- the name a channel is declared
under, the lookup of a component's own result column -- has to use the runtime name, the address, or the two
instances' values meet under one key (bead hisim-assemblies-lt0b.10).
"""

from __future__ import annotations

import dataclasses
from typing import Any, Callable, ClassVar, Dict, List, Tuple, Union

import pandas as pd
import pytest

from hisim import loadtypes as lt
from hisim.component import Component, ComponentNameMismatchError
from hisim.components import example_component, example_storage, example_template, example_transformer, generic_fuel_cell, generic_pv_system
from hisim.config import AddressStep, ComponentID, ConfigBase
from hisim.simulationparameters import SimulationParameters


def member_id(name: str, instance: str) -> ComponentID:
    """The identity of member ``name`` of the import ``first`` with the instance ``instance``."""
    return ComponentID(name, path=(AddressStep("first", instance),))


def pv_member(instance: str, power_in_watt: float) -> generic_pv_system.PVSystemConfig:
    """A rooftop PV system named ``PVSystem``, imported as ``pv``/``instance``."""
    return dataclasses.replace(
        generic_pv_system.PVSystemConfig.preset_rooftop("PVSystem"),
        component_id=ComponentID("PVSystem", path=(AddressStep("pv", instance),)),
        power_in_watt=power_in_watt,
        installation_location=lt.InstallationLocation.OUTDOORS,
        source_weight=1 if instance == "east" else 2,
    )


def build(config_class: Any, preset: str, component_class: Any, **sized: Any) -> Callable[[SimulationParameters, ComponentID], Component]:
    """A factory that builds ``component_class`` from ``config_class``'s preset under a given identity."""

    def factory(parameters: SimulationParameters, component_id: ComponentID) -> Component:
        config: ConfigBase = dataclasses.replace(getattr(config_class, preset)(component_id.name), component_id=component_id, **sized)
        component: Component = component_class(my_simulation_parameters=parameters, config=config)
        return component

    return factory


class Members:
    """The classes whose members the tests import twice, and how a PV system is wired to the weather."""

    #: Each class that declared its channels under ``component_id.name`` before, with a factory for one member.
    FACTORIES: ClassVar[List[Tuple[str, Callable[[SimulationParameters, ComponentID], Component]]]] = [
        ("FuelCell", build(generic_fuel_cell.FuelCellConfig, "preset_pem", generic_fuel_cell.FuelCell)),
        ("SimpleStorage", build(example_storage.SimpleStorageConfig, "preset_thermal", example_storage.SimpleStorage)),
        (
            "ExampleTransformer",
            build(example_transformer.ExampleTransformerConfig, "preset_standard", example_transformer.ExampleTransformer),
        ),
        (
            "ComponentName",
            build(example_template.ComponentNameConfig, "preset_standard", example_template.ComponentName, rated_power_in_watt=1000.0),
        ),
        (
            "ExampleComponent",
            build(example_component.ExampleComponentConfig, "preset_standard", example_component.ExampleComponent, capacity=1.0e7),
        ),
    ]

    #: The PV system's weather input channels, each with the weather output that feeds it.
    WEATHER_CHANNELS: ClassVar[Dict[str, str]] = {
        "t_out_channel": "air_temperature_output",
        "azimuth_channel": "azimuth_output",
        "dni_channel": "dni_output",
        "dni_extra_channel": "dni_extra_output",
        "dhi_channel": "dhi_output",
        "ghi_channel": "ghi_output",
        "apparent_zenith_channel": "apparent_zenith_output",
        "wind_speed_channel": "wind_speed_output",
    }


@pytest.mark.base
@pytest.mark.parametrize("name, factory", Members.FACTORIES, ids=[name for name, _ in Members.FACTORIES])
def test_two_members_of_one_name_declare_their_channels_under_their_own_addresses(
    name: str, factory: Callable[[SimulationParameters, ComponentID], Component]
) -> None:
    """Catches a component that declares its channels under its plain name, which two imports of it share."""
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
    east = factory(parameters, member_id(name, "east"))
    west = factory(parameters, member_id(name, "west"))
    channels: List[Any] = [*east.inputs, *east.outputs, *west.inputs, *west.outputs]
    assert channels
    assert {channel.component_name for channel in channels} == {f"first-east-{name}", f"first-west-{name}"}
    for component in (east, west):
        own_channels: List[Any] = [*component.inputs, *component.outputs]
        assert all(channel.component_name == component.component_name for channel in own_channels)


@pytest.mark.base
@pytest.mark.parametrize("declare", ["add_input", "add_output"])
def test_a_channel_declared_under_the_plain_name_of_a_member_is_refused(declare: str) -> None:
    """Catches a new component that keys its channels by ``component_id.name`` instead of its runtime name."""
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
    transformer = build(example_transformer.ExampleTransformerConfig, "preset_standard", example_transformer.ExampleTransformer)(
        parameters, member_id("ExampleTransformer", "east")
    )
    arguments: Dict[str, Union[str, lt.LoadTypes, lt.Units, bool]] = {
        "field_name": "Extra", "load_type": lt.LoadTypes.ANY, "unit": lt.Units.ANY
    }
    if declare == "add_input":
        arguments["mandatory"] = False
    else:
        arguments["output_description"] = "An extra channel"
    with pytest.raises(ComponentNameMismatchError, match="declares its channel 'Extra' under the name 'ExampleTransformer'"):
        getattr(transformer, declare)(object_name="ExampleTransformer", **arguments)
    channel = getattr(transformer, declare)(object_name="first-east-ExampleTransformer", **arguments)
    assert channel.component_name == transformer.component_name


@pytest.mark.base
def test_two_gas_meter_members_each_find_their_own_consumption_for_their_kpis() -> None:
    """Catches a component looking up its own result column by its plain name, which finds no column or a sibling's."""
    from hisim.components import gas_meter

    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
    east_cfg = dataclasses.replace(
        gas_meter.GasMeterConfig.preset_standard("GasMeter"),
        component_id=ComponentID("GasMeter", path=(AddressStep("gas", "east"),)),
        gas_loadtype=lt.LoadTypes.GAS,
    )
    west_cfg = dataclasses.replace(
        gas_meter.GasMeterConfig.preset_standard("GasMeter"),
        component_id=ComponentID("GasMeter", path=(AddressStep("gas", "west"),)),
        gas_loadtype=lt.LoadTypes.GAS,
    )
    east = gas_meter.GasMeter(my_simulation_parameters=parameters, config=east_cfg)
    west = gas_meter.GasMeter(my_simulation_parameters=parameters, config=west_cfg)
    all_outputs = [*east.outputs, *west.outputs]
    energy_in_watt_hour = {east.component_name: 2000.0, west.component_name: 7000.0}
    results = pd.DataFrame(
        {
            index: [
                energy_in_watt_hour[output.component_name]
                if output.field_name in (east.GasFromGrid, east.GasConsumption)
                else 0.0
            ]
            for index, output in enumerate(all_outputs)
        }
    )
    east_kpis = {e.name: e.value for e in east.get_component_kpi_entries(all_outputs, results)}
    west_kpis = {e.name: e.value for e in west.get_component_kpi_entries(all_outputs, results)}
    assert east_kpis["Total gas demand from grid"] == pytest.approx(2.0)
    assert west_kpis["Total gas demand from grid"] == pytest.approx(7.0)
