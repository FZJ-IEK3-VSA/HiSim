"""Sizing the air conditioner to a building's heating load with :meth:`AirConditionerConfig.for_building_load`."""

from typing import List

import pytest

from hisim import utils
from hisim.components.air_conditioner import AirConditioner, AirConditionerConfig


class HeatingCapacity:
    """The heating capacity of a configured unit, read off as the component reads it."""

    @staticmethod
    def in_watt(config: AirConditionerConfig, outdoor_temperature_in_celsius: float) -> float:
        """Return the heat the unit delivers at full power at an outdoor temperature, in W."""
        return AirConditioner.value_at_temperature(
            outdoor_temperature_in_celsius=outdoor_temperature_in_celsius,
            point_temperatures_in_celsius=[point.outdoor_temperature_in_celsius for point in config.heating_points],
            point_values=[point.capacity_in_watt for point in config.heating_points],
        )


@pytest.mark.base
@pytest.mark.parametrize("heating_load_in_watt", [4000.0, 6000.0, 9779.9, 12000.0, 16000.0])
@pytest.mark.parametrize("heating_reference_temperature_in_celsius", [-7.0, 5.7])
def test_the_unit_delivers_the_share_of_the_load(heating_load_in_watt: float, heating_reference_temperature_in_celsius: float) -> None:
    """At the reference temperature the simulated unit heats with exactly share times load, whichever unit is selected."""
    config = AirConditionerConfig.for_building_load("AirConditioner", heating_load_in_watt, heating_reference_temperature_in_celsius)
    assert HeatingCapacity.in_watt(config, heating_reference_temperature_in_celsius) == pytest.approx(
        AirConditionerConfig.CAPACITY_SHARE_FOR_BUILDING_LOAD * heating_load_in_watt
    )


@pytest.mark.base
def test_the_unit_nearest_the_needed_capacity_is_selected() -> None:
    """For every catalogue unit, a load whose share is that unit's own capacity selects it unscaled.

    Catches a selection by the whole load, which would pick a larger unit and scale it down.
    """
    for entry in utils.load_smart_appliance(AirConditionerConfig.CATALOGUE_NAME):
        unscaled = AirConditionerConfig.for_device("AirConditioner", entry["Manufacturer"], entry["Model"])
        load_in_watt = HeatingCapacity.in_watt(unscaled, 5.7) / AirConditionerConfig.CAPACITY_SHARE_FOR_BUILDING_LOAD
        selected = AirConditionerConfig.for_building_load("AirConditioner", load_in_watt, 5.7)
        assert [point.efficiency for point in selected.cooling_points] == [point.efficiency for point in unscaled.cooling_points]
        assert [point.capacity_in_watt for point in selected.cooling_points] == pytest.approx(
            [point.capacity_in_watt for point in unscaled.cooling_points]
        )


@pytest.mark.base
def test_a_larger_heating_load_gets_a_larger_unit_of_the_same_minimum_share() -> None:
    """Between loads that select the same unit the capacity rises in proportion, and the minimum share stays the unit's own."""
    heating_loads_in_watt = [4000.0, 4500.0, 5000.0]
    configs = [AirConditionerConfig.for_building_load("AirConditioner", load, 5.7) for load in heating_loads_in_watt]
    capacities_in_watt: List[float] = [HeatingCapacity.in_watt(config, 5.7) for config in configs]
    assert capacities_in_watt[-1] / capacities_in_watt[0] == pytest.approx(5000.0 / 4000.0)
    assert {config.minimum_power_share for config in configs} == {1300.0 / 3500.0}
