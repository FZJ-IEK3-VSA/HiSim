"""The storages always offer every connection and refuse one made by half, and the hot-water generators read no flow of the tank.

A storage books each fluid loop from two inputs, the loop's mass flow (kg/s) and its supply temperature (°C); an input
that is not wired reads 0. With the temperature wired and the flow not, the generator books heat the storage never
receives. These tests check, through the ``ComponentWrapper`` the ``Simulator`` uses (declare the wires, prepare,
resolve the wires):

* the mixed and the layered buffer offer the connections of two heat generators and of a heat distribution system, all
  optional, and run on a generator on either connection;
* every storage refuses a loop with only its flow or only its temperature wired, and accepts it with both or with
  neither; a buffer without any heat generator is refused;
* the district-heating substation and the electric heater no longer declare the tank-flow input they never read, and
  their default connections from the tank bring only the tank's return temperature.
"""

import dataclasses
from typing import List, Sequence, Tuple, Union

import pytest

from hisim import component as cp, loadtypes as lt
from hisim.component_system import BuiltSystem
from hisim.component_wrapper import ComponentWrapper
from hisim.components.generic_district_heating import DistrictHeating, DistrictHeatingConfig
from hisim.components.generic_electric_heating import ElectricHeating, ElectricHeatingConfig
from hisim.components.simple_water_storage import SimpleDHWStorage, SimpleDHWStorageConfig, SimpleHotWaterStorage, SimpleHotWaterStorageConfig
from hisim.components.stratified_dhw_storage import StratifiedDHWStorage, StratifiedDHWStorageConfig
from hisim.components.stratified_hot_water_storage import StratifiedHotWaterStorage, StratifiedHotWaterStorageConfig
from hisim.config import ComponentID
from hisim.contracts.setup_kind import SetupKind
from hisim.fluid_loops import LoopConnectedByHalfError, NoHeatGeneratorConnectedError
from hisim.setup_rules.components import MandatoryInputConnected
from hisim.setup_rules.rule import RuleStage
from hisim.simulationparameters import SimulationParameters
from tests import functions_for_testing as fft
from tests.part_load_rigs import AllInputsRig


class StorageWiring:
    """Builds a buffer or a tank, wires the inputs a test names to a fake source and runs the simulator's build order."""

    #: The name of the fake component every wired input reads from.
    SOURCE_NAME: str = "FakeSource"

    #: The tank-flow input the district-heating substation and the electric heater declared and never read.
    REMOVED_TANK_FLOW_INPUT: str = "WaterInputMassFlowRateFromWarmWaterStorage"

    @staticmethod
    def parameters() -> SimulationParameters:
        """Return one day of 2021 at 60 s steps, a resolution every storage accepts.

        Returns:
            The simulation parameters.
        """
        return SimulationParameters.one_day_only(2021, 60)

    @classmethod
    def buffer(cls) -> SimpleHotWaterStorage:
        """Return a 200 l space-heating buffer with nothing wired.

        Returns:
            The buffer.
        """
        config = dataclasses.replace(
            SimpleHotWaterStorageConfig.preset_buffer("Buffer"), volume_heating_water_storage_in_liter=200.0, installation_location=lt.InstallationLocation.UNHEATED_SPACE
        )
        # The constructor is wrapped by a timing decorator that mypy reads as returning Any.
        buffer: SimpleHotWaterStorage = SimpleHotWaterStorage(cls.parameters(), config)
        return buffer

    @classmethod
    def layered_buffer(cls) -> StratifiedHotWaterStorage:
        """Return a 200 l space-heating buffer of ten layers with nothing wired; its inputs are those of :meth:`buffer`.

        Returns:
            The buffer.
        """
        config = dataclasses.replace(
            StratifiedHotWaterStorageConfig.preset_buffer("Buffer"),
            volume_heating_water_storage_in_liter=200.0,
            installation_location=lt.InstallationLocation.UNHEATED_SPACE,
        )
        buffer: StratifiedHotWaterStorage = StratifiedHotWaterStorage(cls.parameters(), config)
        return buffer

    @classmethod
    def tank(cls) -> SimpleDHWStorage:
        """Return a 250 l hot-water tank with nothing wired.

        Returns:
            The tank.
        """
        config = SimpleDHWStorageConfig(
            component_id=ComponentID(name="DHWStorage"), volume_heating_water_storage_in_liter=250.0, installation_location=lt.InstallationLocation.UNHEATED_SPACE
        )
        tank: SimpleDHWStorage = SimpleDHWStorage(my_simulation_parameters=cls.parameters(), config=config)
        return tank

    @classmethod
    def layered_tank(cls) -> StratifiedDHWStorage:
        """Return a 250 l hot-water tank of ten layers with nothing wired; its inputs are those of :meth:`tank`.

        Returns:
            The tank.
        """
        config = StratifiedDHWStorageConfig(
            component_id=ComponentID(name="DHWStorage"), volume_heating_water_storage_in_liter=250.0, installation_location=lt.InstallationLocation.UNHEATED_SPACE
        )
        tank: StratifiedDHWStorage = StratifiedDHWStorage(my_simulation_parameters=cls.parameters(), config=config)
        return tank

    @classmethod
    def build(cls, component: cp.Component, wired_field_names: Sequence[str]) -> None:
        """Wire the named inputs to a fake source, then prepare the component and resolve its inputs.

        Each named input is declared with ``connect_input``, as a system setup or the energy-system loader declares
        it, and the fake source publishes one output per named input with the input's own load type and unit. The
        component is then prepared and its inputs resolved in the order ``Simulator.run_all_timesteps`` uses, so a
        refusal of either step reaches the test as it would reach a run.

        Args:
            component: The storage under test, not yet wired.
            wired_field_names: The field names of the inputs to wire.

        Raises:
            LoopConnectedByHalfError: If the component refuses a loop wired by half while it is prepared.
            NoHeatGeneratorConnectedError: If a buffer without a heat generator is refused while it is prepared.
            ValueError: If a mandatory input is left unwired when the inputs are resolved (the setup rule CB-06).
        """
        inputs_by_name = {component_input.field_name: component_input for component_input in component.inputs}
        outputs: List[cp.ComponentOutput] = []
        for field_name in wired_field_names:
            component_input = inputs_by_name[field_name]
            outputs.append(
                cp.ComponentOutput(
                    cls.SOURCE_NAME, field_name, component_input.loadtype, component_input.unit, component_id=ComponentID(cls.SOURCE_NAME)
                )
            )
            component.connect_input(field_name, cls.SOURCE_NAME, field_name)
        wrapper = ComponentWrapper(component, is_cachable=False, connect_automatically=False)
        wrapper.prepare_calculation()
        wrapper.connect_inputs(outputs)
        # The connection judges nothing; the build rule of mandatory inputs does, as in a run.
        fft.ComponentRules.registry([MandatoryInputConnected]).run(
            RuleStage.BUILD, BuiltSystem(components=(component,), outputs=tuple(outputs)), SetupKind.RESIDENTIAL
        )

    @staticmethod
    def buffer_primary_inputs() -> List[str]:
        """Return the buffer's inputs a complete build wires: both primary circuits and its surrounding temperature.

        Returns:
            The field names.
        """
        return [
            SimpleHotWaterStorage.WaterTemperatureFromHeatDistribution,
            SimpleHotWaterStorage.WaterMassFlowRateFromHeatDistributionSystem,
            SimpleHotWaterStorage.WaterTemperatureFromHeatGenerator,
            SimpleHotWaterStorage.WaterMassFlowRateFromHeatGenerator,
            SimpleHotWaterStorage.IndoorAirTemperatureInCelsius,
            SimpleHotWaterStorage.UnheatedCellarTemperatureInCelsius,
            SimpleHotWaterStorage.OutsideAirTemperatureInCelsius,
        ]

    @staticmethod
    def tank_primary_inputs() -> List[str]:
        """Return the tank's inputs a complete build wires: the tap demand, the primary coil and its surroundings.

        Returns:
            The field names.
        """
        return [
            SimpleDHWStorage.WaterConsumption,
            SimpleDHWStorage.WaterTemperatureFromHeatGenerator,
            SimpleDHWStorage.WaterMassFlowRateFromHeatGenerator,
            SimpleDHWStorage.IndoorAirTemperatureInCelsius,
            SimpleDHWStorage.UnheatedCellarTemperatureInCelsius,
            SimpleDHWStorage.OutsideAirTemperatureInCelsius,
        ]


class StorageLoops:
    """The two inputs of every fluid loop of the storages, the temperature first, and the inputs that are no loop's."""

    #: The loops of a buffer; those of a hot-water tank are the first two.
    PRIMARY: Tuple[str, str] = ("WaterTemperatureFromHeatGenerator", "WaterMassFlowRateFromHeatGenerator")
    SECONDARY: Tuple[str, str] = ("WaterTemperatureFromSecondaryHeatGenerator", "WaterMassFlowRateFromSecondaryHeatGenerator")
    DISTRIBUTION: Tuple[str, str] = ("WaterTemperatureFromHeatDistribution", "WaterMassFlowRateFromHeatDistributionSystem")

    @classmethod
    def of_every_storage(cls) -> List[Tuple[str, Tuple[str, str]]]:
        """Return each loop's inputs beside the kind of storage that has it, the name of a method of :class:`StorageWiring`."""
        buffers = [(kind, loop) for kind in ("buffer", "layered_buffer") for loop in (cls.PRIMARY, cls.SECONDARY, cls.DISTRIBUTION)]
        return buffers + [(kind, loop) for kind in ("tank", "layered_tank") for loop in (cls.PRIMARY, cls.SECONDARY)]

    @staticmethod
    def other_inputs(storage_kind: str) -> List[str]:
        """Return the inputs of a storage that belong to no loop: its surrounding temperatures and a tank's tap demand."""
        inputs = StorageWiring.tank_primary_inputs() if "tank" in storage_kind else StorageWiring.buffer_primary_inputs()
        loops = (*StorageLoops.PRIMARY, *StorageLoops.SECONDARY, *StorageLoops.DISTRIBUTION)
        return [name for name in inputs if name not in loops]


@pytest.mark.base
@pytest.mark.parametrize("storage_kind", ["buffer", "layered_buffer"])
def test_a_buffer_always_offers_every_connection(storage_kind: str) -> None:
    """Catches a connection of a buffer that depends on its configuration, or that a house without it could not leave open."""
    inputs = {channel.field_name: channel for channel in getattr(StorageWiring, storage_kind)().inputs}
    for name in (*StorageLoops.PRIMARY, *StorageLoops.SECONDARY, *StorageLoops.DISTRIBUTION):
        assert not inputs[name].is_mandatory


@pytest.mark.base
@pytest.mark.parametrize("wired", [0, 1])
@pytest.mark.parametrize(("storage_kind", "loop"), StorageLoops.of_every_storage())
def test_a_loop_connected_by_half_is_refused(storage_kind: str, loop: Tuple[str, str], wired: int) -> None:
    """Catches a storage that runs on half a connection: heat booked into no storage, or water of 0 °C mixed in.

    Every other loop is connected whole, so nothing else is wrong. The message names the storage, both inputs and what
    to connect.
    """
    storage = getattr(StorageWiring, storage_kind)()
    others = [name for kind, other in StorageLoops.of_every_storage() if kind == storage_kind and other != loop for name in other]
    with pytest.raises(LoopConnectedByHalfError) as refusal:
        StorageWiring.build(storage, [*StorageLoops.other_inputs(storage_kind), *others, loop[wired]])
    message = str(refusal.value)
    assert message.startswith(f"{storage.component_name}.")
    assert f"{loop[wired]} reads {StorageWiring.SOURCE_NAME}.{loop[wired]}, but {loop[1 - wired]} is not connected" in message


@pytest.mark.base
@pytest.mark.parametrize("storage_kind", ["buffer", "layered_buffer", "tank", "layered_tank"])
@pytest.mark.parametrize("loops", [(StorageLoops.PRIMARY,), (StorageLoops.SECONDARY,), (StorageLoops.PRIMARY, StorageLoops.SECONDARY)])
def test_a_storage_builds_with_a_heat_generator_on_either_connection_or_on_both(storage_kind: str, loops: Sequence[Tuple[str, str]]) -> None:
    """Catches a storage that asks for a primary heat generator where only the secondary connection is used, or the reverse."""
    StorageWiring.build(getattr(StorageWiring, storage_kind)(), [*StorageLoops.other_inputs(storage_kind), *(name for loop in loops for name in loop)])


@pytest.mark.base
@pytest.mark.parametrize("storage_kind", ["buffer", "layered_buffer"])
def test_a_buffer_without_a_heat_generator_is_refused(storage_kind: str) -> None:
    """Catches a buffer that only cools down, because both connections of a heat generator were forgotten."""
    with pytest.raises(NoHeatGeneratorConnectedError, match="Buffer is connected to no heat generator") as refusal:
        StorageWiring.build(getattr(StorageWiring, storage_kind)(), [*StorageLoops.other_inputs(storage_kind), *StorageLoops.DISTRIBUTION])
    assert all(name in str(refusal.value) for name in (*StorageLoops.PRIMARY, *StorageLoops.SECONDARY))
    assert "HeatDistribution" not in str(refusal.value)


@pytest.mark.base
@pytest.mark.parametrize("storage_kind", ["buffer", "layered_buffer"])
def test_a_heat_generator_heats_the_buffer_alike_on_either_connection(storage_kind: str) -> None:
    """Catches a buffer that takes in less heat, or none, from a generator on its secondary connection."""
    ends_in_celsius = []
    for temperature, flow in (StorageLoops.PRIMARY, StorageLoops.SECONDARY):
        outputs = AllInputsRig.step_once(getattr(StorageWiring, storage_kind)(), {temperature: 60.0, flow: 0.3})
        ends_in_celsius.append(outputs[SimpleHotWaterStorage.WaterTemperatureAtEndOfStepInCelsius])
    assert ends_in_celsius[0] == ends_in_celsius[1] > SimpleHotWaterStorage.INITIAL_TEMPERATURE_IN_CELSIUS


@pytest.mark.base
@pytest.mark.parametrize("generator_kind", ["district_heating", "electric_heating"])
def test_the_hot_water_generators_read_no_flow_of_the_tank(generator_kind: str) -> None:
    """The district-heating substation and the electric heater read their own flow back from the tank, not its tap flow.

    Both pump their hot-water circuit themselves and book its heat from their own flow; the tank's tap flow they used
    to declare as a mandatory input was never read. Their hot-water loop's fourth wire is their own flow, passed back by
    the tank's primary coil (stage 1b of ``roadmap/fluid_loops_spec.md``). Fails if the tap-flow input or its default
    connection comes back, or if the flow back is read from anything but the coil.
    """
    generator: Union[DistrictHeating, ElectricHeating]
    if generator_kind == "district_heating":
        district_heating_config = DistrictHeatingConfig.preset_standard("DistrictHeating")
        district_heating_config.with_domestic_hot_water_preparation = True
        district_heating_config.connected_load_in_w = 20000.0
        generator = DistrictHeating(StorageWiring.parameters(), district_heating_config)
    else:
        electric_heating_config = ElectricHeatingConfig.preset_resistive("ElectricHeating")
        electric_heating_config.with_domestic_hot_water_preparation = True
        electric_heating_config.maximum_electric_power_w = 40000.0
        generator = ElectricHeating(my_simulation_parameters=StorageWiring.parameters(), config=electric_heating_config)
    assert StorageWiring.REMOVED_TANK_FLOW_INPUT not in [component_input.field_name for component_input in generator.inputs]
    assert not hasattr(type(generator), StorageWiring.REMOVED_TANK_FLOW_INPUT)
    connections = generator.get_default_connections_from_simple_dhw_storage()
    assert [(connection.target_input_name, connection.source_output_name) for connection in connections] == [
        ("WaterInputTemperatureDhw", SimpleDHWStorage.StepMeanWaterTemperatureToHeatGeneratorInCelsius),
        ("WaterInputMassFlowRateReturningDhw", SimpleDHWStorage.WaterMassFlowRateToHeatGenerator),
    ]


@pytest.mark.base
@pytest.mark.parametrize("storage_kind", ["buffer", "tank"])
def test_the_storages_pass_every_loop_s_flow_back_unchanged(storage_kind: str) -> None:
    """Catches a storage that publishes a flow of its own on a loop it does not pump, or none.

    A storage moves no water: on each of its loops it publishes the flow it reads as the flow leaving, which the pump
    owner reads back (the fourth wire of stage 1b of ``roadmap/fluid_loops_spec.md``). Every loop is tagged whole and
    none is pumped by the storage.
    """
    storage: Union[SimpleHotWaterStorage, SimpleDHWStorage]
    if storage_kind == "buffer":
        storage = StorageWiring.buffer()
        flows = {
            (SimpleHotWaterStorage.WaterMassFlowRateFromHeatGenerator, SimpleHotWaterStorage.WaterMassFlowRateToHeatGenerator): 0.36,
            (
                SimpleHotWaterStorage.WaterMassFlowRateFromSecondaryHeatGenerator,
                SimpleHotWaterStorage.WaterMassFlowRateToSecondaryHeatGenerator,
            ): 0.1,
            (
                SimpleHotWaterStorage.WaterMassFlowRateFromHeatDistributionSystem,
                SimpleHotWaterStorage.WaterMassFlowRateToHeatDistributionSystem,
            ): 0.27,
        }
        temperatures = {
            SimpleHotWaterStorage.WaterTemperatureFromHeatGenerator: 55.0,
            SimpleHotWaterStorage.WaterTemperatureFromSecondaryHeatGenerator: 50.0,
            SimpleHotWaterStorage.WaterTemperatureFromHeatDistribution: 35.0,
        }
    else:
        storage = StorageWiring.tank()
        flows = {
            (SimpleDHWStorage.WaterMassFlowRateFromHeatGenerator, SimpleDHWStorage.WaterMassFlowRateToHeatGenerator): 0.12,
            (
                SimpleDHWStorage.WaterMassFlowRateFromSecondaryHeatGenerator,
                SimpleDHWStorage.WaterMassFlowRateToSecondaryHeatGenerator,
            ): 0.006,
        }
        temperatures = {
            SimpleDHWStorage.WaterTemperatureFromHeatGenerator: 65.0,
            SimpleDHWStorage.WaterTemperatureFromSecondaryHeatGenerator: 60.0,
        }
    assert all(len(port_set.channels) == 4 and not port_set.loop.pumps for port_set in storage.port_sets())
    outputs = AllInputsRig.step_once(storage, {**{arriving: flow for (arriving, _), flow in flows.items()}, **temperatures})
    assert {leaving: outputs[leaving] for (_, leaving) in flows} == {leaving: flow for (_, leaving), flow in flows.items()}
