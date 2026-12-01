"""The heat pump's space-heating band never lies below the room setpoint, in either control mode (hisim-q1rm)."""

import pytest

from hisim.components.heat_distribution_system import HeatDistributionSystemType
from hisim.components.more_advanced_heat_pump.controller_space_heating import (
    HeatPumpSpaceHeatingMode,
    MoreAdvancedHeatPumpHPLibControllerSpaceHeating,
    MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig,
)
from hisim.config import AUTO, ConfigSizingError, SizingContext
from hisim.simulationparameters import SimulationParameters

pytestmark = pytest.mark.base

ROOM_SETPOINT = 21.0
OFFSET = 5.0


def context(room_setpoint: float = ROOM_SETPOINT) -> SizingContext:
    """The facts a floor-heated house heated to ``room_setpoint`` contributes."""
    return SizingContext(
        set_heating_temperature_in_celsius=room_setpoint,
        heat_distribution_system_type=HeatDistributionSystemType.FLOORHEATING,
    )


def controller(mode: int = 1, buffer_charge_offset_in_kelvin: float = 0.0) -> MoreAdvancedHeatPumpHPLibControllerSpaceHeating:
    """A floor-heating controller of a house heated to 21 °C, in the given control mode and with the given charge offset."""
    config = MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig.preset_standard("SH").resolve(context())
    config.mode = mode
    config.buffer_charge_offset_above_heating_curve_in_kelvin = buffer_charge_offset_in_kelvin
    component = MoreAdvancedHeatPumpHPLibControllerSpaceHeating(
        config=config, my_simulation_parameters=SimulationParameters.one_day_only(2021, 900)
    )
    return component


def after(water: float, flow: float, state: str = "off", modifier: float = 0.0) -> str:
    """The mode-1 controller's mode after one decision."""
    mode = controller(mode=1).conditions_on_off(
        HeatPumpSpaceHeatingMode[state.upper()],
        water_temperature_input_in_celsius=water,
        set_heating_flow_temperature_in_celsius=flow,
        summer_heating_mode="on",
        storage_temperature_modifier=modifier,
        upper_temperature_offset_for_state_conditions_in_celsius=OFFSET,
        lower_temperature_offset_for_state_conditions_in_celsius=OFFSET,
    )
    return mode.name.lower()


def after_mode_2(water: float, flow: float, state: str = "off") -> str:
    """The mode-2 (heating, cooling, off) controller's mode after one decision, cooling out of season."""
    mode = controller(mode=2).conditions_heating_cooling_off(
        HeatPumpSpaceHeatingMode[state.upper()],
        water_temperature_input_in_celsius=water,
        set_heating_flow_temperature_in_celsius=flow,
        summer_heating_mode="on",
        summer_cooling_mode="off",
        storage_temperature_modifier=0.0,
        upper_temperature_offset_for_state_conditions_in_celsius=OFFSET,
        lower_temperature_offset_for_state_conditions_in_celsius=OFFSET,
    )
    return mode.name.lower()


def test_a_mild_day_s_floor_heating_starts_when_the_buffer_is_below_the_room_setpoint() -> None:
    """The mockup's July case: flow 23.4 °C, buffer 18.6 °C. It used to wait for 18.4 °C."""
    assert after(water=18.6, flow=23.4) == "heating"


def test_the_band_still_decides_where_it_lies_above_the_setpoint() -> None:
    """A winter flow of 35 °C switches on below 30 °C and off above 40 °C, as before."""
    assert after(water=31.0, flow=35.0) == "off"
    assert after(water=29.0, flow=35.0) == "heating"
    assert after(water=39.0, flow=35.0, state="heating") == "heating"
    assert after(water=41.0, flow=35.0, state="heating") == "off"


def test_water_at_the_room_setpoint_does_not_start_a_mild_day() -> None:
    """At or above the setpoint and above flow - 5 K, the idle machine stays idle."""
    assert after(water=21.5, flow=23.4) == "off"


def test_the_switch_off_point_stays_an_offset_above_the_switch_on_point() -> None:
    """A flow request below room setpoint - 5 K no longer inverts the band.

    At a flow of 14 °C the band alone would switch on below 21 °C (the floor) and off above
    19 °C, toggling every step; the switch-off point is now 26 °C.
    """
    component = controller()
    assert component.heating_switch_temperatures_in_celsius(14.0, OFFSET, OFFSET, 0.0) == pytest.approx((21.0, 26.0))
    assert after(water=20.0, flow=14.0) == "heating"
    assert after(water=20.0, flow=14.0, state="heating") == "heating"
    assert after(water=25.0, flow=14.0, state="heating") == "heating"
    assert after(water=26.5, flow=14.0, state="heating") == "off"


def test_the_switch_off_point_is_unchanged_wherever_the_flow_is_at_least_the_room_setpoint() -> None:
    """The heating curve never asks for less than the room setpoint, so the floor leaves it alone."""
    component = controller()
    for flow in (21.0, 23.4, 35.0):
        _, switch_off = component.heating_switch_temperatures_in_celsius(flow, OFFSET, OFFSET, 1.5)
        assert switch_off == flow + OFFSET + 1.5


def test_the_energy_manager_s_raise_moves_both_points_and_the_floor_too() -> None:
    """The storage modifier shifts the whole band, the floors included."""
    component = controller()
    assert component.heating_switch_temperatures_in_celsius(23.4, OFFSET, OFFSET, 2.0) == pytest.approx(
        (ROOM_SETPOINT + 2.0, 28.4 + 2.0)
    )
    assert component.heating_switch_temperatures_in_celsius(35.0, OFFSET, OFFSET, 2.0) == pytest.approx((32.0, 42.0))
    assert component.heating_switch_temperatures_in_celsius(14.0, OFFSET, OFFSET, 2.0) == pytest.approx((23.0, 28.0))


def test_the_buffer_charge_offset_moves_the_band_around_the_curve_plus_the_offset() -> None:
    """A 5 K charge offset moves a 35 °C flow's band from 30..40 °C to 35..45 °C, the raise still on top.

    The room setpoint floors the moved band as it floors the unmoved one: at a 14 °C flow the band around 19 °C
    would switch on below 14 °C, so it switches on below 21 °C and off above 26 °C, as without the offset.
    """
    component = controller(buffer_charge_offset_in_kelvin=5.0)
    assert component.heating_switch_temperatures_in_celsius(35.0, OFFSET, OFFSET, 0.0) == pytest.approx((35.0, 45.0))
    assert component.heating_switch_temperatures_in_celsius(35.0, OFFSET, OFFSET, 2.0) == pytest.approx((37.0, 47.0))
    assert component.heating_switch_temperatures_in_celsius(23.4, OFFSET, OFFSET, 0.0) == pytest.approx((23.4, 33.4))
    assert component.heating_switch_temperatures_in_celsius(14.0, OFFSET, OFFSET, 0.0) == pytest.approx((21.0, 26.0))


def test_the_heat_pump_keeps_its_band_around_the_curve_by_default() -> None:
    """The owner's decision of 2026-12-01: the heat pump's charge offset stays 0 K unless the configuration says otherwise."""
    config = MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig.preset_standard("SH")
    assert config.buffer_charge_offset_above_heating_curve_in_kelvin == 0.0


def test_the_heat_pump_switches_on_at_the_curve_by_default() -> None:
    """The owner's decision of 2026-12-01 (hisim-component-physics-4g9.129): the band's lower offset is 0 K by default."""
    config = MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig.preset_standard("SH")
    assert config.lower_temperature_offset_for_state_conditions_in_celsius == 0.0
    assert config.upper_temperature_offset_for_state_conditions_in_celsius == 5.0


def test_the_default_band_runs_from_the_curve_to_5_k_above_it() -> None:
    """A 35 °C flow: the default controller switches on below 35 °C and off above 40 °C, an idle one starts at 34.9 °C.

    With the former 5 K lower offset it switched on only below 30 °C, while the emitters already delivered less than
    the building needed from water below the curve.
    """
    component = controller()
    assert component.heating_switch_temperatures_in_celsius(
        35.0,
        component.upper_temperature_offset_for_state_conditions_in_celsius,
        component.lower_temperature_offset_for_state_conditions_in_celsius,
        0.0,
    ) == pytest.approx((35.0, 40.0))
    assert (
        component.conditions_on_off(
            HeatPumpSpaceHeatingMode.OFF,
            water_temperature_input_in_celsius=34.9,
            set_heating_flow_temperature_in_celsius=35.0,
            summer_heating_mode="on",
            storage_temperature_modifier=0.0,
            upper_temperature_offset_for_state_conditions_in_celsius=component.upper_temperature_offset_for_state_conditions_in_celsius,
            lower_temperature_offset_for_state_conditions_in_celsius=component.lower_temperature_offset_for_state_conditions_in_celsius,
        )
        == HeatPumpSpaceHeatingMode.HEATING
    )


def test_by_default_mode_2_cooling_ends_at_the_flow_temperature() -> None:
    """Cooling ends the lower offset below the flow temperature, which is 0 K by default: at 35 °C over a 35 °C flow."""
    component = controller(mode=2)

    def after_cooling(water_in_celsius: float) -> HeatPumpSpaceHeatingMode:
        """The mode after one decision of a cooling controller over a 35 °C flow, in the cooling season."""
        return component.conditions_heating_cooling_off(
            HeatPumpSpaceHeatingMode.COOLING,
            water_temperature_input_in_celsius=water_in_celsius,
            set_heating_flow_temperature_in_celsius=35.0,
            summer_heating_mode="off",
            summer_cooling_mode="on",
            storage_temperature_modifier=0.0,
            upper_temperature_offset_for_state_conditions_in_celsius=component.upper_temperature_offset_for_state_conditions_in_celsius,
            lower_temperature_offset_for_state_conditions_in_celsius=component.lower_temperature_offset_for_state_conditions_in_celsius,
        )

    assert after_cooling(35.1) == HeatPumpSpaceHeatingMode.COOLING
    assert after_cooling(35.0) == HeatPumpSpaceHeatingMode.OFF


def test_mode_2_cools_around_the_curve_whatever_the_buffer_charge_offset() -> None:
    """The offset moves heating only: idle out of the heating season, water at 41 °C over a 35 °C flow starts cooling."""
    mode = controller(mode=2, buffer_charge_offset_in_kelvin=5.0).conditions_heating_cooling_off(
        HeatPumpSpaceHeatingMode.OFF,
        water_temperature_input_in_celsius=41.0,
        set_heating_flow_temperature_in_celsius=35.0,
        summer_heating_mode="off",
        summer_cooling_mode="on",
        storage_temperature_modifier=0.0,
        upper_temperature_offset_for_state_conditions_in_celsius=OFFSET,
        lower_temperature_offset_for_state_conditions_in_celsius=OFFSET,
    )
    assert mode == HeatPumpSpaceHeatingMode.COOLING


def test_mode_2_starts_heating_below_the_room_setpoint() -> None:
    """The heating, cooling and off law uses the same floor: 18.6 °C water starts a 23.4 °C flow."""
    assert after_mode_2(water=18.6, flow=23.4) == "heating"
    assert after_mode_2(water=21.5, flow=23.4) == "off"


def test_mode_2_switch_off_point_stays_an_offset_above_the_switch_on_point() -> None:
    """At a 14 °C flow request, mode 2 heats on to 26 °C instead of stopping at 19 °C."""
    assert after_mode_2(water=20.0, flow=14.0) == "heating"
    assert after_mode_2(water=25.0, flow=14.0, state="heating") == "heating"
    assert after_mode_2(water=26.0, flow=14.0, state="heating") == "off"


def test_the_preset_sizes_the_room_setpoint_from_the_building_s_fact() -> None:
    """The preset leaves the setpoint AUTO; resolving copies the building's fact, and the component heats to it."""
    preset = MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig.preset_standard("SH")
    assert preset.set_heating_temperature_for_building_in_celsius is AUTO

    resolved = preset.resolve(context(room_setpoint=19.5))
    assert resolved.set_heating_temperature_for_building_in_celsius == 19.5

    component = MoreAdvancedHeatPumpHPLibControllerSpaceHeating(
        config=resolved, my_simulation_parameters=SimulationParameters.one_day_only(2021, 900)
    )
    assert component.heating_switch_temperatures_in_celsius(20.0, OFFSET, OFFSET, 0.0)[0] == 19.5


def test_the_preset_cannot_resolve_without_the_room_setpoint() -> None:
    """Without the building's setpoint among the facts there is nothing to floor the band with."""
    with pytest.raises(ConfigSizingError):
        MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig.preset_standard("SH").resolve(
            SizingContext(
                heat_distribution_system_type=HeatDistributionSystemType.FLOORHEATING,
            )
        )


@pytest.mark.parametrize(
    ("mode", "emitter", "message"),
    [
        (3, HeatDistributionSystemType.FLOORHEATING, "must be 1 .* or 2 .*, got 3"),
        (0, HeatDistributionSystemType.FLOORHEATING, "must be 1 .* or 2 .*, got 0"),
        (2, HeatDistributionSystemType.RADIATOR, "only floor heating can do"),
    ],
)
def test_a_mode_the_controller_cannot_run_is_refused_when_it_is_built(
    mode: int, emitter: HeatDistributionSystemType, message: str
) -> None:
    """Catches a wrong control law that fails only at the first simulated step instead of at construction."""
    config = MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig.preset_standard("SH").resolve(
        SizingContext(set_heating_temperature_in_celsius=ROOM_SETPOINT, heat_distribution_system_type=emitter)
    )
    config.mode = mode
    with pytest.raises(ValueError, match=message):
        MoreAdvancedHeatPumpHPLibControllerSpaceHeating(
            config=config, my_simulation_parameters=SimulationParameters.one_day_only(2021, 900)
        )


def test_mode_2_with_floor_heating_and_mode_1_with_radiators_are_built() -> None:
    """Catches a guard that refuses a control law the controller can run."""
    assert controller(mode=2).mode == 2
    config = MoreAdvancedHeatPumpHPLibControllerSpaceHeatingConfig.preset_standard("SH").resolve(
        SizingContext(
            set_heating_temperature_in_celsius=ROOM_SETPOINT,
            heat_distribution_system_type=HeatDistributionSystemType.RADIATOR,
        )
    )
    component = MoreAdvancedHeatPumpHPLibControllerSpaceHeating(
        config=config, my_simulation_parameters=SimulationParameters.one_day_only(2021, 900)
    )
    assert component.mode == 1
