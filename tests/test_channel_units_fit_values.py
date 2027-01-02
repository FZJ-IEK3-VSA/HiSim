"""The unit a channel declares fits its values: a difference of two temperatures is in kelvin, a share from 0 to 1 is no percentage.

The unit stands in the headers of the result files and on the axes of the charts. In °C a loss of 0.02 K looks like
water close to freezing, and in % a boiler at full power seems to run at 1 %.
"""

import dataclasses
import re
from typing import ClassVar, FrozenSet, Iterable, Iterator, List, Mapping, Pattern, Tuple

import pytest

from hisim import loadtypes as lt
from hisim.component import Component
from hisim.components.controller_l1_example_controller import SimpleController
from hisim.components.controller_l2_energy_management_system import L2GenericEnergyManagementSystem
from hisim.components.example_storage import SimpleStorage
from hisim.components.generic_chp import L1CHPController
from hisim.components.generic_electrolyzer_and_h2_storage import AdvancedElectrolyzer, HydrogenStorage
from hisim.components.more_advanced_heat_pump import (
    MoreAdvancedHeatPumpHPLib,
    MoreAdvancedHeatPumpHPLibConfig,
    MoreAdvancedHeatPumpHPLibControllerDHW,
    MoreAdvancedHeatPumpHPLibControllerSpaceHeating,
)
from hisim.components.simple_water_storage import SimpleDHWStorage, SimpleDHWStorageConfig
from hisim.components.weather import Weather
from hisim.simulationparameters import SimulationParameters
from tests.component_sweep import ComponentSweep
from tests.functions_for_testing import prepare_together
from tests.part_load_rigs import AllInputsRig

pytestmark = pytest.mark.base


class ChannelUnits:
    """Finds the channels whose name and unit contradict each other."""

    #: What the name of a difference of two temperatures contains.
    DIFFERENCE: ClassVar[Pattern[str]] = re.compile(r"Delta|Difference|Modifier|TemperatureLoss|InKelvin|Lift|(?<!Without)Raise|Drop|Offset|Spread")
    #: The energy manager's raise of a storage's set temperature, in °C from the configuration to the heat pump's controllers.
    RAISES_IN_CELSIUS: ClassVar[FrozenSet[str]] = frozenset(
        {
            L2GenericEnergyManagementSystem.DomesticHotWaterStorageTemperatureModifier,
            L2GenericEnergyManagementSystem.SpaceHeatingWaterStorageTemperatureModifier,
            MoreAdvancedHeatPumpHPLibControllerDHW.DHWStorageTemperatureModifier,
            MoreAdvancedHeatPumpHPLibControllerSpaceHeating.SimpleHotWaterStorageTemperatureModifier,
        }
    )
    #: The inputs in %: each reads a value from 0 to 100. Outputs in % are in :attr:`PercentageOutputs.STEPS`.
    INPUTS_IN_PERCENT: ClassVar[FrozenSet[str]] = frozenset(
        {
            f"{L1CHPController.__name__}.{L1CHPController.HydrogenSOC}",
            f"{MoreAdvancedHeatPumpHPLib.__name__}.{MoreAdvancedHeatPumpHPLib.RelativeHumidityOutsideInPercent}",
            f"{SimpleController.__name__}.{SimpleController.StorageFillLevel}",
        }
    )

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
        """Return the differences in another unit than K, the channels in % nobody has checked, and the percentages in another unit."""
        found = set()
        for class_name, name, load_type, unit in cls.channels(components):
            is_difference = load_type == lt.LoadTypes.TEMPERATURE and cls.DIFFERENCE.search(name) and name not in cls.RAISES_IN_CELSIUS
            if is_difference and unit != lt.Units.KELVIN:
                found.add(f"{class_name}.{name} is a temperature difference in {unit.value}")
            if unit == lt.Units.PERCENT and f"{class_name}.{name}" not in cls.INPUTS_IN_PERCENT | PercentageOutputs.STEPS.keys():
                found.add(f"{class_name}.{name} is in % and no test holds that it goes from 0 to 100")
            if "Percent" in name and unit != lt.Units.PERCENT:
                found.add(f"{class_name}.{name} is named a percentage and is in {unit.value}")
        return sorted(found)


class PercentageOutputs:
    """Calculates one step of every component with an output in %, because only the value tells a percentage from a share."""

    #: Each output in %, with the inputs of the step and the value it has to publish.
    STEPS: ClassVar[Mapping[str, Tuple[Mapping[str, float], float]]] = {
        # The preset tank holds 250 kg of 500 kg and loses a little in the step; the example storage holds 25 kWh of 50 kWh.
        f"{HydrogenStorage.__name__}.{HydrogenStorage.CurrentHydrogenFillLevelPercent}": ({}, 50.0),
        f"{SimpleStorage.__name__}.{SimpleStorage.CurrentFillLevelPercent}": ({}, 50.0),
        # More power than the electrolyzer takes.
        f"{AdvancedElectrolyzer.__name__}.{AdvancedElectrolyzer.PowerLevel}": ({AdvancedElectrolyzer.ElectricityInput: 1e9}, 100.0),
        # Aachen in the first quarter of an hour of the year, from the weather file.
        f"{Weather.__name__}.{Weather.RelativeHumidity}": ({}, 88.0),
    }

    @classmethod
    def value_after_a_step(cls, output: str) -> float:
        """Return what the output publishes in the first step, for example 50.0 for ``SimpleStorage.CurrentFillLevelPercent``."""
        class_name, field_name = output.split(".")
        parameters = SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900)
        component = next(built.component for built in ComponentSweep.built_components(parameters) if built.component_class.__name__ == class_name)
        if isinstance(component, Weather):  # it reads its series from the preparation
            prepare_together(component)
        return AllInputsRig.step_once(component, dict(cls.STEPS[output][0]))[field_name]


@pytest.mark.parametrize("output", PercentageOutputs.STEPS)
def test_an_output_in_percent_goes_from_0_to_100(output: str) -> None:
    """Catches a share from 0 to 1 that is declared in %, also under a name with Percent: a half-full tank gives 50, not 0.5."""
    assert PercentageOutputs.value_after_a_step(output) == pytest.approx(PercentageOutputs.STEPS[output][1], rel=1e-3)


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
    assert not ChannelUnits.faults([brine_heat_pump, *(built.component for built in ComponentSweep.built_components(parameters))])


def test_the_check_names_each_kind_of_wrong_unit() -> None:
    """A tank whose outputs get wrong units is named with each of them, sorted by the output's name."""
    config = ComponentSweep.configurations(SimpleDHWStorageConfig)[0][1]
    tank = SimpleDHWStorage(my_simulation_parameters=SimulationParameters.one_day_only(year=2021, seconds_per_timestep=900), config=config)
    tank.temperature_loss_channel.unit = lt.Units.CELSIUS
    tank.thermal_energy_in_storage_channel.unit = lt.Units.PERCENT
    tank.thermal_energy_dhw_channel.field_name = "FillPercent"
    assert ChannelUnits.faults([tank]) == [
        "SimpleDHWStorage.FillPercent is named a percentage and is in Wh",
        "SimpleDHWStorage.StandbyTemperatureLoss is a temperature difference in °C",
        "SimpleDHWStorage.ThermalEnergyInStorage is in % and no test holds that it goes from 0 to 100",
    ]
