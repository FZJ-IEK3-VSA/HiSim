"""The room set points their L1 thermostat publishes and the building reads.

A room set point belongs to the L1 controller of the device that heats or cools the room. That controller publishes
the configured band and, once the energy manager and night setback signal it, the band effective in the step. The
building reads both through its ports: the configured band for its report and comfort KPIs, and the effective band
for its theoretical demand. The strings and channels live here because several thermostats and the building share
them; this module holds no component and decides nothing.
"""

from typing import ClassVar, List, NamedTuple

import hisim.component as cp
from hisim import loadtypes as lt


class RoomSetPointDefaults:
    """The room temperatures every thermostat starts from, in °C.

    The 20 °C heating and 25 °C cooling band is the German single-family reference house's comfort band and the
    recorded twins' default. A request, setup or preset that states another band writes it on the controller.
    """

    SET_HEATING_TEMPERATURE_IN_CELSIUS: ClassVar[float] = 20.0
    SET_COOLING_TEMPERATURE_IN_CELSIUS: ClassVar[float] = 25.0


class RoomSetPointPorts:
    """The set-point ports and the two L2 modifier inputs of every room thermostat."""

    SET_HEATING_TEMPERATURE_IN_CELSIUS: ClassVar[str] = "SetHeatingTemperatureInCelsius"
    SET_COOLING_TEMPERATURE_IN_CELSIUS: ClassVar[str] = "SetCoolingTemperatureInCelsius"
    EFFECTIVE_SET_HEATING_TEMPERATURE_IN_CELSIUS: ClassVar[str] = "EffectiveSetHeatingTemperatureInCelsius"
    EFFECTIVE_SET_COOLING_TEMPERATURE_IN_CELSIUS: ClassVar[str] = "EffectiveSetCoolingTemperatureInCelsius"
    ENERGY_MANAGER_TEMPERATURE_MODIFIER_IN_KELVIN: ClassVar[str] = "EnergyManagerTemperatureModifierInKelvin"
    NIGHT_SETBACK_TEMPERATURE_MODIFIER_IN_KELVIN: ClassVar[str] = "NightSetbackTemperatureModifierInKelvin"


class RoomSetPointValues(NamedTuple):
    """The configured room band and the band effective in one step, all in °C."""

    set_heating_temperature_in_celsius: float
    set_cooling_temperature_in_celsius: float
    effective_set_heating_temperature_in_celsius: float
    effective_set_cooling_temperature_in_celsius: float


class RoomSetPointModifiers(NamedTuple):
    """The two L2 shifts of the heating set point in one step, in K."""

    energy_manager_modifier_in_kelvin: float
    night_setback_modifier_in_kelvin: float


def configured_room_set_points(
    *, set_heating_temperature_in_celsius: float, set_cooling_temperature_in_celsius: float
) -> RoomSetPointValues:
    """Return the four set-point values of a thermostat with no modifier, all in °C.

    Args:
        set_heating_temperature_in_celsius: The configured heating set point, in °C.
        set_cooling_temperature_in_celsius: The configured cooling set point, in °C.

    Returns:
        The configured band and the same band effective in the step.
    """
    return RoomSetPointValues(
        set_heating_temperature_in_celsius=set_heating_temperature_in_celsius,
        set_cooling_temperature_in_celsius=set_cooling_temperature_in_celsius,
        effective_set_heating_temperature_in_celsius=set_heating_temperature_in_celsius,
        effective_set_cooling_temperature_in_celsius=set_cooling_temperature_in_celsius,
    )


def effective_room_set_points(
    *,
    set_heating_temperature_in_celsius: float,
    set_cooling_temperature_in_celsius: float,
    energy_manager_modifier_in_kelvin: float,
    night_setback_modifier_in_kelvin: float,
) -> RoomSetPointValues:
    """Return the configured band and the band after the two L2 heating shifts, all in °C.

    Both shifts change the heating set point only: the energy manager raises it on a PV surplus and the night setback
    lowers it while its window is open. The cooling set point has no L2 signal in this model. For example, a 20 °C
    heating set point with a +2 K raise and a -4 K setback gives an effective heating set point of 18 °C.

    Args:
        set_heating_temperature_in_celsius: The configured heating set point, in °C.
        set_cooling_temperature_in_celsius: The configured cooling set point, in °C.
        energy_manager_modifier_in_kelvin: The energy manager's raise, in K; 0 K when it sends none.
        night_setback_modifier_in_kelvin: The night setback's lowering, in K; 0 K outside its window.

    Returns:
        The configured band and the same band with both shifts applied to its heating set point.
    """
    return RoomSetPointValues(
        set_heating_temperature_in_celsius=set_heating_temperature_in_celsius,
        set_cooling_temperature_in_celsius=set_cooling_temperature_in_celsius,
        effective_set_heating_temperature_in_celsius=(
            set_heating_temperature_in_celsius + energy_manager_modifier_in_kelvin + night_setback_modifier_in_kelvin
        ),
        effective_set_cooling_temperature_in_celsius=set_cooling_temperature_in_celsius,
    )


class RoomSetPointSignals:
    """The two optional L2 modifier inputs of one L1 room thermostat and their default connections."""

    def __init__(self, component: cp.Component) -> None:
        """Declare the energy manager's and night setback's shifts and connect their default sources.

        The classes are imported here because both signal sources live beside the thermostat in the component package
        and the night setback imports the building; a module-level import would close that cycle.

        Args:
            component: The thermostat that owns the set points.
        """
        from hisim.components.controller_l2_energy_management_system import (  # pylint: disable=import-outside-toplevel
            L2GenericEnergyManagementSystem,
        )
        from hisim.components.night_setback_controller import NightSetbackController  # pylint: disable=import-outside-toplevel

        self.energy_manager_modifier_channel = component.add_input(
            component.component_name,
            RoomSetPointPorts.ENERGY_MANAGER_TEMPERATURE_MODIFIER_IN_KELVIN,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.KELVIN,
            False,
        )
        self.night_setback_modifier_channel = component.add_input(
            component.component_name,
            RoomSetPointPorts.NIGHT_SETBACK_TEMPERATURE_MODIFIER_IN_KELVIN,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.KELVIN,
            False,
        )
        component.add_default_connections(
            [
                cp.ComponentConnection(
                    RoomSetPointPorts.ENERGY_MANAGER_TEMPERATURE_MODIFIER_IN_KELVIN,
                    L2GenericEnergyManagementSystem.get_classname(),
                    L2GenericEnergyManagementSystem.BuildingTemperatureModifierInKelvin,
                )
            ]
        )
        component.add_default_connections(
            [
                cp.ComponentConnection(
                    RoomSetPointPorts.NIGHT_SETBACK_TEMPERATURE_MODIFIER_IN_KELVIN,
                    NightSetbackController.get_classname(),
                    NightSetbackController.BuildingTemperatureModifierInKelvin,
                )
            ]
        )

    def read(self, stsv: cp.SingleTimeStepValues) -> RoomSetPointModifiers:
        """Return the energy manager's and night setback's shifts of one pass, in K.

        Args:
            stsv: The step's values.

        Returns:
            The two shifts; an unwired signal is 0 K.
        """
        return RoomSetPointModifiers(
            energy_manager_modifier_in_kelvin=stsv.get_input_value(self.energy_manager_modifier_channel),
            night_setback_modifier_in_kelvin=stsv.get_input_value(self.night_setback_modifier_channel),
        )

    def effective_values(
        self,
        stsv: cp.SingleTimeStepValues,
        *,
        set_heating_temperature_in_celsius: float,
        set_cooling_temperature_in_celsius: float,
    ) -> RoomSetPointValues:
        """Return the thermostat's four set-point values of one pass, in °C.

        Args:
            stsv: The step's values.
            set_heating_temperature_in_celsius: The configured heating set point, in °C.
            set_cooling_temperature_in_celsius: The configured cooling set point, in °C.

        Returns:
            The configured band and the band after the two L2 heating shifts.
        """
        modifiers = self.read(stsv)
        return effective_room_set_points(
            set_heating_temperature_in_celsius=set_heating_temperature_in_celsius,
            set_cooling_temperature_in_celsius=set_cooling_temperature_in_celsius,
            energy_manager_modifier_in_kelvin=modifiers.energy_manager_modifier_in_kelvin,
            night_setback_modifier_in_kelvin=modifiers.night_setback_modifier_in_kelvin,
        )


class RoomSetPointOutputs:
    """The four set-point outputs of one L1 room thermostat, declared and published once."""

    def __init__(self, component: cp.Component) -> None:
        """Declare the configured and effective room set points as one channel group.

        Args:
            component: The thermostat that owns the set points.
        """
        self.set_heating_temperature_channel = component.add_output(
            component.component_name,
            RoomSetPointPorts.SET_HEATING_TEMPERATURE_IN_CELSIUS,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description="The heating set temperature the thermostat owns, in °C.",
            is_command_to_a_device=False,
        )
        self.set_cooling_temperature_channel = component.add_output(
            component.component_name,
            RoomSetPointPorts.SET_COOLING_TEMPERATURE_IN_CELSIUS,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description="The cooling set temperature the thermostat owns, in °C.",
            is_command_to_a_device=False,
        )
        self.effective_set_heating_temperature_channel = component.add_output(
            component.component_name,
            RoomSetPointPorts.EFFECTIVE_SET_HEATING_TEMPERATURE_IN_CELSIUS,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description="The heating set temperature effective in this step, in °C.",
            is_command_to_a_device=False,
        )
        self.effective_set_cooling_temperature_channel = component.add_output(
            component.component_name,
            RoomSetPointPorts.EFFECTIVE_SET_COOLING_TEMPERATURE_IN_CELSIUS,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description="The cooling set temperature effective in this step, in °C.",
            is_command_to_a_device=False,
        )

    def publish(self, stsv: cp.SingleTimeStepValues, values: RoomSetPointValues) -> None:
        """Write the configured and effective room set points of one pass, in °C.

        Args:
            stsv: The step's values.
            values: The four temperatures the thermostat publishes.
        """
        stsv.set_output_value(self.set_heating_temperature_channel, values.set_heating_temperature_in_celsius)
        stsv.set_output_value(self.set_cooling_temperature_channel, values.set_cooling_temperature_in_celsius)
        stsv.set_output_value(
            self.effective_set_heating_temperature_channel, values.effective_set_heating_temperature_in_celsius
        )
        stsv.set_output_value(
            self.effective_set_cooling_temperature_channel, values.effective_set_cooling_temperature_in_celsius
        )


class RoomSetPointInputs:
    """The four set-point inputs of a building, declared and read once."""

    def __init__(self, component: cp.Component) -> None:
        """Declare the configured and effective room set points as one optional channel group.

        A building with no room thermostat has no set-point owner to read from. It uses the shared reference band:
        such a system cannot express another band and stays a physics-only test or demonstration.

        Args:
            component: The building that reads the thermostat's outputs.
        """
        self.set_heating_temperature_channel = component.add_input(
            component.component_name,
            RoomSetPointPorts.SET_HEATING_TEMPERATURE_IN_CELSIUS,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            False,
        )
        self.set_cooling_temperature_channel = component.add_input(
            component.component_name,
            RoomSetPointPorts.SET_COOLING_TEMPERATURE_IN_CELSIUS,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            False,
        )
        self.effective_set_heating_temperature_channel = component.add_input(
            component.component_name,
            RoomSetPointPorts.EFFECTIVE_SET_HEATING_TEMPERATURE_IN_CELSIUS,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            False,
        )
        self.effective_set_cooling_temperature_channel = component.add_input(
            component.component_name,
            RoomSetPointPorts.EFFECTIVE_SET_COOLING_TEMPERATURE_IN_CELSIUS,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            False,
        )

    def read(self, stsv: cp.SingleTimeStepValues) -> RoomSetPointValues:
        """Return the configured and effective room set points of one pass, in °C.

        Args:
            stsv: The step's values.

        Returns:
            The four temperatures the thermostat published, or the shared reference band without a thermostat.
        """
        reference = configured_room_set_points(
            set_heating_temperature_in_celsius=RoomSetPointDefaults.SET_HEATING_TEMPERATURE_IN_CELSIUS,
            set_cooling_temperature_in_celsius=RoomSetPointDefaults.SET_COOLING_TEMPERATURE_IN_CELSIUS,
        )
        heating_in_celsius = (
            stsv.get_input_value(self.set_heating_temperature_channel)
            if self.set_heating_temperature_channel.source_output is not None
            else reference.set_heating_temperature_in_celsius
        )
        cooling_in_celsius = (
            stsv.get_input_value(self.set_cooling_temperature_channel)
            if self.set_cooling_temperature_channel.source_output is not None
            else reference.set_cooling_temperature_in_celsius
        )
        effective_heating_in_celsius = (
            stsv.get_input_value(self.effective_set_heating_temperature_channel)
            if self.effective_set_heating_temperature_channel.source_output is not None
            else heating_in_celsius
        )
        effective_cooling_in_celsius = (
            stsv.get_input_value(self.effective_set_cooling_temperature_channel)
            if self.effective_set_cooling_temperature_channel.source_output is not None
            else cooling_in_celsius
        )
        return RoomSetPointValues(
            set_heating_temperature_in_celsius=heating_in_celsius,
            set_cooling_temperature_in_celsius=cooling_in_celsius,
            effective_set_heating_temperature_in_celsius=effective_heating_in_celsius,
            effective_set_cooling_temperature_in_celsius=effective_cooling_in_celsius,
        )

    @staticmethod
    def connections_from(source_class_name: str) -> List[cp.ComponentConnection]:
        """Return the four connections from one thermostat class to a building's set-point inputs.

        Args:
            source_class_name: The thermostat's class name, the key of a default-connection group.

        Returns:
            One connection per set-point port, in declaration order.
        """
        return [
            cp.ComponentConnection(name, source_class_name, name)
            for name in (
                RoomSetPointPorts.SET_HEATING_TEMPERATURE_IN_CELSIUS,
                RoomSetPointPorts.SET_COOLING_TEMPERATURE_IN_CELSIUS,
                RoomSetPointPorts.EFFECTIVE_SET_HEATING_TEMPERATURE_IN_CELSIUS,
                RoomSetPointPorts.EFFECTIVE_SET_COOLING_TEMPERATURE_IN_CELSIUS,
            )
        ]
