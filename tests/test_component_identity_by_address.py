"""Two instances of one class under different imports keep apart everything a run keys by component.

An assembly imported twice gives two members one plain name: ``pv-east-PVSystem`` and ``pv-west-PVSystem`` are
both ``PVSystem`` (``assemblies_spec.md`` §2.4). Whatever a run keys per component -- the name a channel is declared
under, the lookup of a component's own result column, the entries it writes into the simulation repository -- has to
use the runtime name, the address, or the two instances' values meet under one key (bead hisim-assemblies-lt0b.10).
"""

from __future__ import annotations

import dataclasses
from typing import Any, Callable, ClassVar, Dict, List, Set, Tuple, Union

import pandas as pd
import pytest

from hisim import loadtypes as lt
from hisim.component import Component, ComponentNameMismatchError, SingleTimeStepValues
from hisim.components import example_component, example_storage, example_template, example_transformer, generic_fuel_cell
from hisim.components import generic_pv_system, weather
from hisim.config import AddressStep, ComponentID, ConfigBase
from hisim.sim_repository import SimRepository
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft


class RecordingRepository(SimRepository):
    """One component's view of a shared simulation repository that records which component wrote which key.

    Every view reads and writes the same two dictionaries as the shared repository, so the components see one
    repository as in a run; each write is also noted under the key it went to, with the writing component's name.
    For example, two PV systems writing their forecasts under one source weight leave the key
    ``(ComponentType.PV, 0)`` with both names.
    """

    def __init__(self, shared: SimRepository, writer: str, writers_by_key: Dict[Any, Set[str]]) -> None:
        """Share ``shared``'s entries and note this view's writes as ``writer`` in ``writers_by_key``."""
        super().__init__()
        self.entries = shared.entries
        self.dynamic_entries = shared.dynamic_entries
        self.writer = writer
        self.writers_by_key = writers_by_key

    def set_entry(self, key: str, entry: Any) -> None:
        """Note the write, then store the entry."""
        self.writers_by_key.setdefault(key, set()).add(self.writer)
        super().set_entry(key, entry)

    def set_dynamic_entry(self, component_type: lt.ComponentType, source_weight: int, entry: Any) -> None:
        """Note the write under its type and weight, then store the entry."""
        self.writers_by_key.setdefault((component_type, source_weight), set()).add(self.writer)
        super().set_dynamic_entry(component_type, source_weight, entry)


def member_id(name: str, instance: str) -> ComponentID:
    """The identity of member ``name`` of the import ``first`` with the instance ``instance``."""
    return ComponentID(name, path=(AddressStep("first", instance),))


def pv_member(instance: str, power_in_watt: float, weather_config: weather.WeatherConfig) -> generic_pv_system.PVSystemConfig:
    """A rooftop PV system named ``PVSystem``, imported as ``pv``/``instance``, that publishes its 24 h forecast."""
    return dataclasses.replace(
        generic_pv_system.PVSystemConfig.preset_rooftop("PVSystem"),
        component_id=ComponentID("PVSystem", path=(AddressStep("pv", instance),)),
        power_in_watt=power_in_watt,
        installation_location=lt.InstallationLocation.OUTDOORS,
        weather_identity=weather_config.identity(),
        predictive_control=True,
        prediction_horizon=3600,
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
def test_two_pv_members_each_find_their_own_production_for_their_opex() -> None:
    """Catches a component looking up its own result column by its plain name, which finds no column or a sibling's."""
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
    weather_config = weather.WeatherConfig.preset_aachen("Weather")
    east = generic_pv_system.PVSystem(my_simulation_parameters=parameters, config=pv_member("east", 5000.0, weather_config))
    west = generic_pv_system.PVSystem(my_simulation_parameters=parameters, config=pv_member("west", 3000.0, weather_config))
    all_outputs = [*east.outputs, *west.outputs]
    energy_in_watt_hour = {east.component_name: 2000.0, west.component_name: 7000.0}
    results = pd.DataFrame(
        {
            index: [energy_in_watt_hour[output.component_name] if output.field_name == east.ElectricityEnergyOutput else 0.0]
            for index, output in enumerate(all_outputs)
        }
    )
    assert east.get_cost_opex(all_outputs, results).total_consumption_in_kwh == pytest.approx(-2.0)
    assert west.get_cost_opex(all_outputs, results).total_consumption_in_kwh == pytest.approx(-7.0)


@pytest.mark.base
def test_two_pv_members_under_different_imports_never_share_a_repository_key() -> None:
    """Catches two instances of one class writing their per-instance values under one simulation repository key."""
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
    weather_config = weather.WeatherConfig.preset_aachen("Weather")
    the_weather = weather.Weather(config=weather_config, my_simulation_parameters=parameters)
    members = [
        generic_pv_system.PVSystem(my_simulation_parameters=parameters, config=pv_member(instance, power, weather_config))
        for instance, power in (("east", 5000.0), ("west", 3000.0))
    ]
    shared = SimRepository()
    writers_by_key: Dict[Any, Set[str]] = {}
    for component in (the_weather, *members):
        component.set_sim_repo(RecordingRepository(shared, component.component_name, writers_by_key))
        if component is the_weather:
            fft.prepare_components(the_weather)
        component.i_prepare_simulation()
    for member in members:
        for channel_name, output_name in Members.WEATHER_CHANNELS.items():
            getattr(member, channel_name).source_output = getattr(the_weather, output_name)
    fft.add_global_index_of_components([the_weather, *members])
    stsv = SingleTimeStepValues(fft.get_number_of_outputs([the_weather, *members]))
    for timestep in range(4):
        for component in (the_weather, *members):
            component.i_simulate(timestep, stsv, False)

    member_names = {member.component_name for member in members}
    written_by_members = {key: writers & member_names for key, writers in writers_by_key.items() if writers & member_names}
    assert {name for writers in written_by_members.values() for name in writers} == member_names
    assert all(len(writers) == 1 for writers in written_by_members.values()), written_by_members
