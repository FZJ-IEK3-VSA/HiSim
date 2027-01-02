"""The unit a channel declares fits its values: a difference of two temperatures is in kelvin, a share from 0 to 1 is no percentage.

The unit stands in the headers of the result files and on the axes of the charts. In °C a loss of 0.02 K looks like
water close to freezing, and in % a boiler at full power seems to run at 1 %.
"""

import dataclasses
import re
from typing import ClassVar, FrozenSet, Iterable, NamedTuple, Pattern, Set

import pytest

from hisim import loadtypes as lt
from hisim.component import Component
from hisim.components.more_advanced_heat_pump import MoreAdvancedHeatPumpHPLib, MoreAdvancedHeatPumpHPLibConfig
from hisim.components.simple_water_storage import SimpleDHWStorage, SimpleDHWStorageConfig
from hisim.simulationparameters import SimulationParameters
from tests.component_sweep import ComponentSweep

pytestmark = pytest.mark.base


class Channel(NamedTuple):
    """An input or output: its name as ``Class.Channel``, its load type and its unit."""

    name: str
    load_type: lt.LoadTypes
    unit: lt.Units


class ChannelUnits:
    """Finds the channels whose unit contradicts their name, and those in %."""

    #: What the name of a difference of two temperatures contains.
    DIFFERENCE: ClassVar[Pattern[str]] = re.compile(r"\..*(Delta|Difference|Modifier|TemperatureLoss|InKelvin|Lift|(?<!Without)Raise|Drop|Offset|Spread)")
    #: The energy manager's raise of a storage's set temperature, in °C from the configuration to the heat pump's controllers.
    RAISES_IN_CELSIUS: ClassVar[FrozenSet[str]] = frozenset(
        {
            "L2GenericEnergyManagementSystem.DomesticHotWaterStorageTemperatureModifier",
            "L2GenericEnergyManagementSystem.SpaceHeatingWaterStorageTemperatureModifier",
            "MoreAdvancedHeatPumpHPLibControllerDHW.DHWStorageTemperatureModifier",
            "MoreAdvancedHeatPumpHPLibControllerSpaceHeating.SimpleHotWaterStorageTemperatureModifier",
        }
    )
    #: Every channel in %. Only a value tells a percentage from a share, so before a channel may stand here, a test of its
    #: component has to calculate a step in which it is clearly above 1.
    IN_PERCENT: ClassVar[FrozenSet[str]] = frozenset(
        {
            "AdvancedElectrolyzer.PowerLevel",
            "HydrogenStorage.CurrentHydrogenFillLevelPercent",
            "L1CHPController.HydrogenSOC",
            "MoreAdvancedHeatPumpHPLib.RelativeHumidityOutsideInPercent",
            "SimpleController.FillLevelPercent",
            "SimpleStorage.CurrentFillLevelPercent",
            "Weather.RelativeHumidity",
        }
    )

    @staticmethod
    def channels(components: Iterable[Component]) -> Set[Channel]:
        """Return every input and output of the components."""
        found = set()
        for component in components:
            name = type(component).__name__
            found |= {Channel(f"{name}.{channel.field_name}", channel.loadtype, channel.unit) for channel in component.inputs}
            found |= {Channel(f"{name}.{output.field_name}", output.load_type, output.unit) for output in component.outputs}
        return found

    @classmethod
    def differences_not_in_kelvin(cls, channels: Set[Channel]) -> Set[str]:
        """Return the temperatures that are named a difference and have another unit than K."""
        return {
            channel.name for channel in channels
            if channel.load_type == lt.LoadTypes.TEMPERATURE and cls.DIFFERENCE.search(channel.name) and channel.unit != lt.Units.KELVIN
        }

    @staticmethod
    def percentages_in_another_unit(channels: Set[Channel]) -> Set[str]:
        """Return the channels that are named a percentage and are not in %."""
        return {channel.name for channel in channels if "Percent" in channel.name and channel.unit != lt.Units.PERCENT}

    @staticmethod
    def in_percent(channels: Set[Channel]) -> Set[str]:
        """Return the channels in %."""
        return {channel.name for channel in channels if channel.unit == lt.Units.PERCENT}


def test_temperature_differences_are_in_kelvin_and_shares_are_no_percentages() -> None:
    """Every component class gives its differences in K and its shares as fractions, in each configuration it ships.

    The heat pump is built with a brine source too, because only a brine or water source brings the outputs of its source circuit.
    """
    parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
    brine_source = dataclasses.replace(
        ComponentSweep.configurations(MoreAdvancedHeatPumpHPLibConfig)[0][1],
        group_id=2,
        fluid_primary_side="brine",
        specific_heat_capacity_of_primary_fluid=3800.0,
        electrical_input_power_brine_pump_in_watt=100.0,
    )
    brine_heat_pump = MoreAdvancedHeatPumpHPLib(my_simulation_parameters=parameters, config=brine_source)
    assert MoreAdvancedHeatPumpHPLib.DeltaTHeatpumpPrimarySide in {output.field_name for output in brine_heat_pump.outputs}

    channels = ChannelUnits.channels([brine_heat_pump, *(built.component for built in ComponentSweep.built_components(parameters))])

    assert ChannelUnits.differences_not_in_kelvin(channels) == ChannelUnits.RAISES_IN_CELSIUS
    assert not ChannelUnits.percentages_in_another_unit(channels)
    assert ChannelUnits.in_percent(channels) == ChannelUnits.IN_PERCENT


def test_the_check_finds_each_kind_of_wrong_unit() -> None:
    """Catches a check that no longer sees a difference in °C, a share in % or a percentage in Wh, each put into a tank."""
    config = ComponentSweep.configurations(SimpleDHWStorageConfig)[0][1]
    tank = SimpleDHWStorage(my_simulation_parameters=SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900), config=config)
    tank.temperature_loss_channel.unit = lt.Units.CELSIUS
    tank.thermal_energy_in_storage_channel.unit = lt.Units.PERCENT
    tank.thermal_energy_dhw_channel.field_name = "FillPercent"

    channels = ChannelUnits.channels([tank])

    assert ChannelUnits.differences_not_in_kelvin(channels) == {"SimpleDHWStorage.StandbyTemperatureLoss"}
    assert ChannelUnits.percentages_in_another_unit(channels) == {"SimpleDHWStorage.FillPercent"}
    assert ChannelUnits.in_percent(channels) == {"SimpleDHWStorage.ThermalEnergyInStorage"}
