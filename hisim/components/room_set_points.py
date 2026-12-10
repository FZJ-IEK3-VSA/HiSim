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
    """The names of the four set-point ports every room thermostat publishes and the building reads."""

    SET_HEATING_TEMPERATURE_IN_CELSIUS: ClassVar[str] = "SetHeatingTemperatureInCelsius"
    SET_COOLING_TEMPERATURE_IN_CELSIUS: ClassVar[str] = "SetCoolingTemperatureInCelsius"
    EFFECTIVE_SET_HEATING_TEMPERATURE_IN_CELSIUS: ClassVar[str] = "EffectiveSetHeatingTemperatureInCelsius"
    EFFECTIVE_SET_COOLING_TEMPERATURE_IN_CELSIUS: ClassVar[str] = "EffectiveSetCoolingTemperatureInCelsius"


class RoomSetPointValues(NamedTuple):
    """The configured room band and the band effective in one step, all in °C."""

    set_heating_temperature_in_celsius: float
    set_cooling_temperature_in_celsius: float
    effective_set_heating_temperature_in_celsius: float
    effective_set_cooling_temperature_in_celsius: float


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
        )
        self.set_cooling_temperature_channel = component.add_output(
            component.component_name,
            RoomSetPointPorts.SET_COOLING_TEMPERATURE_IN_CELSIUS,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description="The cooling set temperature the thermostat owns, in °C.",
        )
        self.effective_set_heating_temperature_channel = component.add_output(
            component.component_name,
            RoomSetPointPorts.EFFECTIVE_SET_HEATING_TEMPERATURE_IN_CELSIUS,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description="The heating set temperature effective in this step, in °C.",
        )
        self.effective_set_cooling_temperature_channel = component.add_output(
            component.component_name,
            RoomSetPointPorts.EFFECTIVE_SET_COOLING_TEMPERATURE_IN_CELSIUS,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description="The cooling set temperature effective in this step, in °C.",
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
