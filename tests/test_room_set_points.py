"""The room thermostat owns the set points and the L2 signals that shift them."""

import pytest

from hisim import component as cp
from hisim.components.building import Building, BuildingConfig
from hisim.components.controller_l2_energy_management_system import L2GenericEnergyManagementSystem
from hisim.components.heat_distribution_system import HeatDistributionController, HeatDistributionControllerConfig
from hisim.components.night_setback_controller import NightSetbackConfig, NightSetbackController
from hisim.components.room_set_points import RoomSetPointPorts, configured_room_set_points, effective_room_set_points
from hisim.config import ComponentID, SizingContext
from hisim.simulationparameters import SimulationParameters

pytestmark = pytest.mark.base


@pytest.mark.base
def test_the_configured_band_has_no_l2_shift() -> None:
    """A thermostat with no energy manager or night setback publishes its configured band unchanged."""
    assert configured_room_set_points(set_heating_temperature_in_celsius=20.0, set_cooling_temperature_in_celsius=25.0) == (
        20.0,
        25.0,
        20.0,
        25.0,
    )


@pytest.mark.base
@pytest.mark.parametrize(
    ("raise_in_kelvin", "setback_in_kelvin", "expected_heating_in_celsius"),
    [(0.0, 0.0, 20.0), (2.0, 0.0, 22.0), (0.0, -4.0, 16.0), (2.0, -4.0, 18.0)],
)
def test_the_two_l2_shifts_change_only_the_effective_heating_set_point(
    raise_in_kelvin: float, setback_in_kelvin: float, expected_heating_in_celsius: float
) -> None:
    """A raise and a setback add to the heating set point, while the configured band and cooling stay put."""
    values = effective_room_set_points(
        set_heating_temperature_in_celsius=20.0,
        set_cooling_temperature_in_celsius=25.0,
        energy_manager_modifier_in_kelvin=raise_in_kelvin,
        night_setback_modifier_in_kelvin=setback_in_kelvin,
    )

    assert values.set_heating_temperature_in_celsius == 20.0
    assert values.set_cooling_temperature_in_celsius == 25.0
    assert values.effective_set_heating_temperature_in_celsius == expected_heating_in_celsius
    assert values.effective_set_cooling_temperature_in_celsius == 25.0


@pytest.mark.base
def test_the_signals_reach_the_thermostat_and_no_l2_signal_reaches_the_building() -> None:
    """The energy manager and night setback feed the L1 thermostat; the building has no modifier input."""
    parameters = SimulationParameters.one_day_only(2021, 900)
    thermostat = HeatDistributionController(
        my_simulation_parameters=parameters,
        config=HeatDistributionControllerConfig(
            component_id=ComponentID(name="HeatDistributionController"),
            heating_load_of_building_in_watt=8000.0,
            emitter_design_load_in_watt=8800.0,
        ),
    )
    building_config = BuildingConfig.preset_german_single_family_home("Building").resolve(
        SizingContext(heating_reference_temperature_in_celsius=-7.0, weather_identity="test-weather")
    )
    building = Building(config=building_config, my_simulation_parameters=parameters)
    night_setback = NightSetbackController(
        my_simulation_parameters=parameters,
        config=NightSetbackConfig.preset_standard("NightSetbackController"),
    )

    assert L2GenericEnergyManagementSystem.get_classname() in thermostat.default_connections
    assert NightSetbackController.get_classname() in thermostat.default_connections
    assert thermostat.default_connections[L2GenericEnergyManagementSystem.get_classname()][0].target_input_name == (
        RoomSetPointPorts.ENERGY_MANAGER_TEMPERATURE_MODIFIER_IN_KELVIN
    )
    assert thermostat.default_connections[NightSetbackController.get_classname()][0].target_input_name == (
        RoomSetPointPorts.NIGHT_SETBACK_TEMPERATURE_MODIFIER_IN_KELVIN
    )
    assert not hasattr(Building, "BuildingTemperatureModifierInKelvin")
    assert all(input_channel.field_name != "BuildingTemperatureModifierInKelvin" for input_channel in building.inputs)
    assert not night_setback.default_connections
    assert thermostat.room_set_point_signals.read(cp.SingleTimeStepValues(0)) == (0.0, 0.0)
    outputs = thermostat.room_set_point_outputs
    assert not outputs.set_heating_temperature_channel.is_command_to_a_device
    assert not outputs.set_cooling_temperature_channel.is_command_to_a_device
    assert not outputs.effective_set_heating_temperature_channel.is_command_to_a_device
    assert not outputs.effective_set_cooling_temperature_channel.is_command_to_a_device
