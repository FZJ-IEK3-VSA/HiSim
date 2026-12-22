"""Pure target-capping and hysteresis mode rules for the space-heating heat-pump controller."""

import math
from enum import Enum, unique
from typing import NamedTuple, Optional, Tuple

from hisim.part_load import PartLoadRule


@unique
class HeatPumpSpaceHeatingMode(int, Enum):
    """The modes of the heat pump's space-heating controller, with the ``State_SH`` values it publishes.

    The heat pump reads the value as its space-heating switch: 1 heats, -1 cools (control mode 2 with floor heating
    only), 0 does neither.
    """

    #: Cooling through the floor.
    COOLING = -1
    #: Neither heating nor cooling.
    OFF = 0
    #: Heating.
    HEATING = 1


class AccumulatedStarts(NamedTuple):
    """The compressor starts the cycle estimate publishes in one step, and the fraction of a start it carries on."""

    #: The whole starts published in the step, 0 or more.
    whole_starts: int
    #: The fraction of a start carried to the next step, from 0 to 1.
    remainder: float


class HeatPumpSpaceHeatingControllerState(NamedTuple):
    """The whole memory of the heat pump's space-heating controller: its mode and the part-load outputs it publishes."""

    #: Heating, cooling or off: the hysteresis decision, which the next step starts from.
    mode: HeatPumpSpaceHeatingMode
    #: The fraction of the step the space-heating charge is to run, from 0 to 1.
    requested_part_load_ratio_sh: float
    #: The buffer temperature the space-heating charge aims at, in °C, with the energy manager's raise.
    target_temperature_sh_in_celsius: float
    #: The buffer temperature the charge would aim at without the energy manager's raise, in °C.
    target_temperature_without_raise_in_celsius: float
    #: The hysteresis decision at the switch points without the energy manager's raise.
    mode_without_raise: HeatPumpSpaceHeatingMode
    #: The ratio that would end the buffer at the target without the raise, from this pass's readings.
    part_load_ratio_without_raise_sh: float
    #: The space-heating electricity of the own need in this step, in W.
    own_need_electrical_power_in_watt: float
    #: The whole compressor starts the cycle estimate crossed in this step, 0 or more.
    compressor_starts_in_step: int
    #: The fraction of a start the cycle estimate has accumulated and not yet published, from 0 to 1.
    cycle_starts_accumulated: float
    #: The heating curve's condensation floor as this pass read it, in °C.
    cooling_supply_temperature_floor_in_celsius: float


def cooling_target_temperature_in_celsius(
    *,
    cooling_set_temperature_in_celsius: float,
    lower_temperature_offset_in_kelvin: float,
    condensation_floor_in_celsius: float,
) -> float:
    """Return the buffer temperature at which control mode 2 stops cooling, in °C.

    Args:
        cooling_set_temperature_in_celsius: The flow temperature the circuit asks for, in °C.
        lower_temperature_offset_in_kelvin: How far below that temperature the controller would end cooling, in K.
        condensation_floor_in_celsius: The lowest supply temperature of a cooling circuit, in °C.

    Returns:
        The cooling target, in °C, at or above the condensation floor.
    """
    return max(cooling_set_temperature_in_celsius - lower_temperature_offset_in_kelvin, condensation_floor_in_celsius)


def capped_heating_target_in_celsius(
    *,
    set_heating_flow_temperature_in_celsius: float,
    storage_temperature_modifier: float,
    maximal_supply_temperature_in_celsius: float,
    upper_temperature_offset_in_celsius: float,
    share_of_upper_offset_in_target: float,
) -> Tuple[float, float, float]:
    """Return the capped target, its effective modifier and the maximal switch-off point, in °C.

    Args:
        set_heating_flow_temperature_in_celsius: The flow temperature the circuit asks for, in °C.
        storage_temperature_modifier: The energy manager's raise, in K; 0 for the own need.
        maximal_supply_temperature_in_celsius: The configured maximal space-heating supply, in °C.
        upper_temperature_offset_in_celsius: The upper half of the hysteresis band, in K.
        share_of_upper_offset_in_target: The share of the upper offset placed into the unraised target.

    Returns:
        The target with the raise, the modifier after capping and the maximal switch-off point, in °C.
    """
    share_in_kelvin = share_of_upper_offset_in_target * upper_temperature_offset_in_celsius
    target_without_raise_in_celsius = set_heating_flow_temperature_in_celsius + share_in_kelvin
    if set_heating_flow_temperature_in_celsius <= maximal_supply_temperature_in_celsius:
        target_without_raise_in_celsius = min(
            target_without_raise_in_celsius, maximal_supply_temperature_in_celsius
        )
    maximal_target_in_celsius = max(maximal_supply_temperature_in_celsius, target_without_raise_in_celsius)
    effective_modifier_in_kelvin = min(
        storage_temperature_modifier,
        maximal_target_in_celsius - target_without_raise_in_celsius,
    )
    return (
        target_without_raise_in_celsius + effective_modifier_in_kelvin,
        effective_modifier_in_kelvin,
        maximal_target_in_celsius,
    )


def heating_switch_temperatures_in_celsius(
    set_heating_flow_temperature_in_celsius: float,
    upper_temperature_offset_for_state_conditions_in_celsius: float,
    lower_temperature_offset_for_state_conditions_in_celsius: float,
    storage_temperature_modifier: float,
    *,
    set_heating_temperature_for_building_in_celsius: float,
    maximal_switch_off_temperature_in_celsius: Optional[float] = None,
) -> Tuple[float, float]:
    """Return the water temperatures at which the machine starts and stops heating, in °C.

    Args:
        set_heating_flow_temperature_in_celsius: The flow temperature the circuit asks for, in °C.
        upper_temperature_offset_for_state_conditions_in_celsius: The upper half of the band, in K.
        lower_temperature_offset_for_state_conditions_in_celsius: The lower half of the band, in K.
        storage_temperature_modifier: The energy management system's raise of the target, in K.
        set_heating_temperature_for_building_in_celsius: The building's heating set temperature, in °C.
        maximal_switch_off_temperature_in_celsius: The highest reachable switch-off point, in °C, or None.

    Returns:
        The switch-on and switch-off temperatures, in °C.
    """
    switch_on_without_modifier_in_celsius = max(
        set_heating_flow_temperature_in_celsius - lower_temperature_offset_for_state_conditions_in_celsius,
        set_heating_temperature_for_building_in_celsius,
    )
    switch_off_without_modifier_in_celsius = (
        max(set_heating_flow_temperature_in_celsius, switch_on_without_modifier_in_celsius)
        + upper_temperature_offset_for_state_conditions_in_celsius
    )
    switch_off_in_celsius = switch_off_without_modifier_in_celsius + storage_temperature_modifier
    if maximal_switch_off_temperature_in_celsius is not None:
        switch_off_in_celsius = min(switch_off_in_celsius, maximal_switch_off_temperature_in_celsius)
    return (
        switch_on_without_modifier_in_celsius + storage_temperature_modifier,
        switch_off_in_celsius,
    )


def decide_heating_cooling_off_mode(
    mode: HeatPumpSpaceHeatingMode,
    *,
    water_temperature_input_in_celsius: float,
    set_heating_flow_temperature_in_celsius: float,
    summer_heating_mode: str,
    summer_cooling_mode: str,
    storage_temperature_modifier: float,
    upper_temperature_offset_for_state_conditions_in_celsius: float,
    lower_temperature_offset_for_state_conditions_in_celsius: float,
    condensation_floor_in_celsius: float,
    set_heating_temperature_for_building_in_celsius: float,
    maximal_switch_off_temperature_in_celsius: Optional[float] = None,
) -> HeatPumpSpaceHeatingMode:
    """Return the mode of control mode 2 (heating, cooling, off) after one decision on the buffer's start temperature.

    Args:
        mode: The mode at the start of the step.
        water_temperature_input_in_celsius: The buffer's start-of-step temperature, in °C.
        set_heating_flow_temperature_in_celsius: The flow temperature the circuit asks for, in °C.
        summer_heating_mode: "on" in the heating season, "off" outside it.
        summer_cooling_mode: "on" when it is warm enough for cooling.
        storage_temperature_modifier: The energy manager's raise of the heating band, in K.
        upper_temperature_offset_for_state_conditions_in_celsius: The upper half of the band, in K.
        lower_temperature_offset_for_state_conditions_in_celsius: The lower half of the band, in K.
        condensation_floor_in_celsius: The heating curve's condensation floor, in °C.
        set_heating_temperature_for_building_in_celsius: The building's heating set temperature, in °C.
        maximal_switch_off_temperature_in_celsius: The highest reachable switch-off point, in °C, or None.

    Returns:
        The mode after the decision.
    """
    cooling_set_temperature = set_heating_flow_temperature_in_celsius
    cooling_target_in_celsius = cooling_target_temperature_in_celsius(
        cooling_set_temperature_in_celsius=cooling_set_temperature,
        lower_temperature_offset_in_kelvin=lower_temperature_offset_for_state_conditions_in_celsius,
        condensation_floor_in_celsius=condensation_floor_in_celsius,
    )
    switch_on_in_celsius, switch_off_in_celsius = heating_switch_temperatures_in_celsius(
        set_heating_flow_temperature_in_celsius,
        upper_temperature_offset_for_state_conditions_in_celsius,
        lower_temperature_offset_for_state_conditions_in_celsius,
        storage_temperature_modifier,
        set_heating_temperature_for_building_in_celsius=set_heating_temperature_for_building_in_celsius,
        maximal_switch_off_temperature_in_celsius=maximal_switch_off_temperature_in_celsius,
    )
    if mode == HeatPumpSpaceHeatingMode.HEATING:
        heating_ends = water_temperature_input_in_celsius >= switch_off_in_celsius or summer_heating_mode == "off"
        return HeatPumpSpaceHeatingMode.OFF if heating_ends else mode
    if mode == HeatPumpSpaceHeatingMode.COOLING:
        cooling_ends = water_temperature_input_in_celsius <= cooling_target_in_celsius or summer_cooling_mode == "off"
        return HeatPumpSpaceHeatingMode.OFF if cooling_ends else mode
    if water_temperature_input_in_celsius < switch_on_in_celsius and summer_heating_mode == "on":
        return HeatPumpSpaceHeatingMode.HEATING
    cooling_is_due = (
        water_temperature_input_in_celsius
        > max(
            cooling_set_temperature + upper_temperature_offset_for_state_conditions_in_celsius,
            cooling_target_in_celsius,
        )
        and summer_cooling_mode == "on"
    )
    return HeatPumpSpaceHeatingMode.COOLING if cooling_is_due else mode


def decide_on_off_mode(
    mode: HeatPumpSpaceHeatingMode,
    *,
    component_name: str,
    water_temperature_input_in_celsius: float,
    set_heating_flow_temperature_in_celsius: float,
    summer_heating_mode: str,
    storage_temperature_modifier: float,
    upper_temperature_offset_for_state_conditions_in_celsius: float,
    lower_temperature_offset_for_state_conditions_in_celsius: float,
    set_heating_temperature_for_building_in_celsius: float,
    maximal_switch_off_temperature_in_celsius: Optional[float] = None,
) -> HeatPumpSpaceHeatingMode:
    """Return the mode of control mode 1 (heating or off) after one decision on the buffer's start temperature.

    Args:
        mode: The mode at the start of the step.
        component_name: The controller's component name for error messages.
        water_temperature_input_in_celsius: The buffer's start-of-step temperature, in °C.
        set_heating_flow_temperature_in_celsius: The flow temperature the circuit asks for, in °C.
        summer_heating_mode: "on" in the heating season, "off" outside it.
        storage_temperature_modifier: The energy manager's raise of the band, in K.
        upper_temperature_offset_for_state_conditions_in_celsius: The upper half of the band, in K.
        lower_temperature_offset_for_state_conditions_in_celsius: The lower half of the band, in K.
        set_heating_temperature_for_building_in_celsius: The building's heating set temperature, in °C.
        maximal_switch_off_temperature_in_celsius: The highest reachable switch-off point, in °C, or None.

    Returns:
        The mode after the decision.

    Raises:
        ValueError: If ``mode`` is cooling, which control mode 1 never decides.
    """
    switch_on_in_celsius, switch_off_in_celsius = heating_switch_temperatures_in_celsius(
        set_heating_flow_temperature_in_celsius,
        upper_temperature_offset_for_state_conditions_in_celsius,
        lower_temperature_offset_for_state_conditions_in_celsius,
        storage_temperature_modifier,
        set_heating_temperature_for_building_in_celsius=set_heating_temperature_for_building_in_celsius,
        maximal_switch_off_temperature_in_celsius=maximal_switch_off_temperature_in_celsius,
    )
    if mode == HeatPumpSpaceHeatingMode.HEATING:
        heating_ends = water_temperature_input_in_celsius > switch_off_in_celsius or summer_heating_mode == "off"
        return HeatPumpSpaceHeatingMode.OFF if heating_ends else mode
    if mode == HeatPumpSpaceHeatingMode.OFF:
        heating_starts = water_temperature_input_in_celsius < switch_on_in_celsius and summer_heating_mode == "on"
        return HeatPumpSpaceHeatingMode.HEATING if heating_starts else mode
    raise ValueError(f"{component_name}: control mode 1 has no mode {mode!r}.")


def compute_pv_mode_part_load_ratio(
    *,
    own_part_load_ratio: float,
    electrical_power_target_in_watt: float,
    full_load_electrical_power_in_watt: float,
    raised_part_load_ratio: float,
) -> float:
    """Return the requested space-heating ratio in PV mode, from the energy manager's power target."""
    PartLoadRule.validated_ratio(own_part_load_ratio, "The own need's part-load ratio")
    PartLoadRule.validated_ratio(raised_part_load_ratio, "The raised part-load ratio")
    if electrical_power_target_in_watt < 0.0:
        raise ValueError(
            f"The energy manager's power target must not be negative, got {electrical_power_target_in_watt} W."
        )
    if electrical_power_target_in_watt == 0.0:
        return raised_part_load_ratio
    if full_load_electrical_power_in_watt <= 0.0:
        raise ValueError(
            f"A power target of {electrical_power_target_in_watt} W needs a full-load electricity above 0 W to turn "
            f"into a ratio, got {full_load_electrical_power_in_watt} W."
        )
    target_ratio = electrical_power_target_in_watt / full_load_electrical_power_in_watt
    return max(own_part_load_ratio, min(target_ratio, raised_part_load_ratio))


def compute_starts_per_step_of_hysteresis_cycle(
    *,
    delivered_thermal_power_in_watt: float,
    minimum_thermal_power_in_watt: float,
    band_heat_in_joule: float,
    minimum_running_time_in_seconds: float,
    minimum_idle_time_in_seconds: float,
    seconds_per_timestep: float,
) -> float:
    """Return the compressor starts of a step whose delivered mean power lies below the minimum output, a fraction."""
    if band_heat_in_joule <= 0.0:
        raise ValueError(f"The buffer's band heat is a heat above 0 J, got {band_heat_in_joule!r} J.")
    if minimum_running_time_in_seconds < 0.0 or minimum_idle_time_in_seconds < 0.0 or minimum_thermal_power_in_watt < 0.0:
        raise ValueError(
            "The heat pump's minimum running time, minimum idle time and minimum output are 0 or more, got "
            f"{minimum_running_time_in_seconds!r} s, {minimum_idle_time_in_seconds!r} s and "
            f"{minimum_thermal_power_in_watt!r} W."
        )
    if delivered_thermal_power_in_watt <= 0.0 or delivered_thermal_power_in_watt >= minimum_thermal_power_in_watt:
        return 0.0
    on_phase_in_seconds = max(
        band_heat_in_joule / (minimum_thermal_power_in_watt - delivered_thermal_power_in_watt),
        minimum_running_time_in_seconds,
    )
    off_phase_in_seconds = max(band_heat_in_joule / delivered_thermal_power_in_watt, minimum_idle_time_in_seconds)
    return seconds_per_timestep / (on_phase_in_seconds + off_phase_in_seconds)


def compute_whole_starts_of(
    *, accumulated_starts: float, starts_in_step: float, rounding_tolerance: float
) -> AccumulatedStarts:
    """Return the whole starts a carried fraction and a step's starts cross together, and the fraction left over."""
    if accumulated_starts < 0.0 or starts_in_step < 0.0:
        raise ValueError(f"Carried and estimated starts are 0 or more, got {accumulated_starts!r} and {starts_in_step!r}.")
    total = accumulated_starts + starts_in_step
    whole_starts = math.floor(total + rounding_tolerance)
    return AccumulatedStarts(whole_starts=whole_starts, remainder=max(total - whole_starts, 0.0))


def compute_summer_cooling_condition(
    daily_average_outside_temperature_in_celsius: float,
    set_cooling_threshold_temperature_in_celsius: Optional[float],
) -> str:
    """Return ``'on'`` or ``'off'`` for summer cooling from the daily average outside temperature."""
    if set_cooling_threshold_temperature_in_celsius is None:
        return "on"
    if daily_average_outside_temperature_in_celsius > set_cooling_threshold_temperature_in_celsius:
        return "on"
    if daily_average_outside_temperature_in_celsius < set_cooling_threshold_temperature_in_celsius:
        return "off"
    raise ValueError(
        f"daily average temperature {daily_average_outside_temperature_in_celsius}°C"
        f"or cooling threshold temperature {set_cooling_threshold_temperature_in_celsius}°C is not acceptable."
    )
