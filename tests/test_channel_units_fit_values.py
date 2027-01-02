"""The unit a channel declares fits its values: a difference of two temperatures is in kelvin, a share from 0 to 1 is no percentage.

The unit stands in the headers of the result files and on the axes of the charts. In °C a loss of 0.02 K looks like
water close to freezing, and in % a boiler at full power seems to run at 1 %.
"""

import re
from typing import ClassVar, FrozenSet, Iterable, Iterator, List, Pattern, Tuple

import pytest

from hisim import loadtypes as lt
from hisim.component import Component
from hisim.components.controller_l2_energy_management_system import L2GenericEnergyManagementSystem
from hisim.components.more_advanced_heat_pump import MoreAdvancedHeatPumpHPLibControllerDHW, MoreAdvancedHeatPumpHPLibControllerSpaceHeating
from hisim.components.simple_water_storage import SimpleDHWStorage, SimpleDHWStorageConfig
from hisim.simulationparameters import SimulationParameters
from tests.component_sweep import ComponentSweep

pytestmark = pytest.mark.base


class ChannelUnits:
    """Finds the channels whose name and unit contradict each other."""

    #: What the name of a difference of two temperatures contains.
    DIFFERENCE: ClassVar[Pattern[str]] = re.compile(r"Delta|Difference|Modifier|TemperatureLoss|InKelvin")
    #: The energy manager's raise of a storage's set temperature, in °C from the configuration to the heat pump's controllers.
    RAISES_IN_CELSIUS: ClassVar[FrozenSet[str]] = frozenset(
        {
            L2GenericEnergyManagementSystem.DomesticHotWaterStorageTemperatureModifier,
            L2GenericEnergyManagementSystem.SpaceHeatingWaterStorageTemperatureModifier,
            MoreAdvancedHeatPumpHPLibControllerDHW.DHWStorageTemperatureModifier,
            MoreAdvancedHeatPumpHPLibControllerSpaceHeating.SimpleHotWaterStorageTemperatureModifier,
        }
    )
    #: What the name of a channel contains whose values go from 0 to 100.
    PERCENTAGE: ClassVar[Pattern[str]] = re.compile(r"Percent|Humidity|SOC|^PowerLevel$")

    @staticmethod
    def channels(components: Iterable[Component]) -> Iterator[Tuple[str, str, lt.LoadTypes, lt.Units]]:
        """Yield the class name, the channel name, the load type and the unit of every input and output of the components."""
        for component in components:
            for channel in component.inputs:
                yield type(component).__name__, channel.field_name, channel.loadtype, channel.unit
            for output in component.outputs:
                yield type(component).__name__, output.field_name, output.load_type, output.unit

    @classmethod
    def faults(cls, components: Iterable[Component]) -> List[str]:
        """Return the channels that give a difference in another unit than kelvin, or a share from 0 to 1 in percent."""
        found = set()
        for class_name, name, load_type, unit in cls.channels(components):
            is_difference = load_type == lt.LoadTypes.TEMPERATURE and cls.DIFFERENCE.search(name) and name not in cls.RAISES_IN_CELSIUS
            if is_difference and unit != lt.Units.KELVIN:
                found.add(f"{class_name}.{name} is a temperature difference in {unit.value}")
            if unit == lt.Units.PERCENT and not cls.PERCENTAGE.search(name):
                found.add(f"{class_name}.{name} is a share in {unit.value}")
        return sorted(found)


def test_temperature_differences_are_in_kelvin_and_shares_are_no_percentages() -> None:
    """Every component class, built from each configuration it ships, gives its differences in K and its shares as fractions."""
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
    components = [built.component for built in ComponentSweep.built_components(parameters)]
    assert not ChannelUnits.faults(components)


def test_the_check_names_a_loss_in_degrees_celsius_and_a_share_in_percent() -> None:
    """A tank whose outputs get the wrong units is named with both of them."""
    config = ComponentSweep.configurations(SimpleDHWStorageConfig)[0][1]
    tank = SimpleDHWStorage(my_simulation_parameters=SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900), config=config)
    tank.temperature_loss_channel.unit = lt.Units.CELSIUS
    tank.thermal_energy_in_storage_channel.unit = lt.Units.PERCENT
    assert ChannelUnits.faults([tank]) == [
        "SimpleDHWStorage.StandbyTemperatureLoss is a temperature difference in °C",
        "SimpleDHWStorage.ThermalEnergyInStorage is a share in %",
    ]
