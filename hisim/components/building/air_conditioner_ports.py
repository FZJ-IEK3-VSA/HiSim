"""The ports between the building's heated zone and an air conditioner that stands in it.

Part of the ``hisim.components.building`` package: ``BuildingAirConditionerPorts`` is a mixin the ``Building`` inherits, so
``building.py`` keeps the step of the heated zone.
"""

from typing import Any, List, Optional

from hisim import component as cp
from hisim import loadtypes as lt
from hisim.energy_port import EnergyPort


class BuildingAirConditionerPorts:
    """The heat an air conditioner exchanges with the room, and what its controller needs to know about the room.

    A room air conditioner changes the air within minutes, so its controller cannot decide on the air of the step before.
    The building tells it two quantities of the current step instead: the temperature the air would end the step at if the
    unit did nothing, and how far one watt of the unit moves it. For example, 26.6 °C without the unit and 0.0008 K/W mean that
    2000 W of cooling end the step at 25.0 °C. They hold for any device that heats or cools the air.

    Neither depends on what the unit does in the pass; a controller that reads them reaches the same decision whether or not
    the unit already runs. With shut windows that holds because the step's air temperature is linear in the heat the air node
    receives. With open windows it is not: a heated room is aired for longer. Both quantities are then those of the airing the
    occupants would do without the unit.

    The two outputs cost a calculation in every pass, so the building makes it only when an input reads one of them, and
    publishes 0 otherwise.
    """

    #: The heat an air conditioner takes out of the building and the heat it gives to it, each in W, >= 0, beside whatever
    #: heats the building through its other inputs. The building computes with both, and both are energy ports.
    HeatRemovedByAirConditionerInWatt = "HeatRemovedByAirConditionerInWatt"
    HeatDeliveredByAirConditionerInWatt = "HeatDeliveredByAirConditionerInWatt"

    TemperatureIndoorAirWithoutAirConditionerInCelsius = "TemperatureIndoorAirWithoutAirConditionerInCelsius"
    IndoorAirResponseToHeatInKelvinPerWatt = "IndoorAirResponseToHeatInKelvinPerWatt"

    heat_removed_by_air_conditioner_channel: cp.ComponentInput
    heat_delivered_by_air_conditioner_channel: cp.ComponentInput
    temperature_without_air_conditioner_channel: cp.ComponentOutput
    indoor_air_response_channel: cp.ComponentOutput

    component_name: str
    add_input: Any
    add_output: Any
    add_default_connections: Any
    indoor_air_response_in_kelvin_per_watt: Any
    window_open_share_of_step: Any
    thermal_conductance_by_ventilation_in_watt_per_kelvin: float
    airing_conductance_in_watt_per_kelvin: float

    def add_air_conditioner_inputs(self) -> None:
        """Add the two inputs of the heat an air conditioner exchanges with the room, each with its energy port.

        Both are optional: a house without an air conditioner leaves them unconnected, one whose unit only cools leaves the
        delivered heat unconnected.
        """
        self.heat_removed_by_air_conditioner_channel = self.add_input(
            self.component_name, self.HeatRemovedByAirConditionerInWatt, lt.LoadTypes.COOLING, lt.Units.WATT, False,
            energy_port=EnergyPort(lt.EnergyRole.PRODUCTION, lt.EnergyBalanceCarrier.COOLING),
        )
        self.heat_delivered_by_air_conditioner_channel = self.add_input(
            self.component_name, self.HeatDeliveredByAirConditionerInWatt, lt.LoadTypes.HEATING, lt.Units.WATT, False,
            energy_port=EnergyPort(lt.EnergyRole.CONSUMPTION, lt.EnergyBalanceCarrier.SPACE_HEATING_HEAT),
        )

    def add_air_conditioner_outputs(self) -> None:
        """Add the two outputs an air conditioner's controller decides on."""
        self.temperature_without_air_conditioner_channel = self.add_output(
            self.component_name,
            self.TemperatureIndoorAirWithoutAirConditionerInCelsius,
            lt.LoadTypes.TEMPERATURE,
            lt.Units.CELSIUS,
            output_description=(
                "The temperature the indoor air would end this step at if the air conditioner exchanged no heat with the room, "
                "in °C. It is calculated only when an input reads it and is 0 otherwise."
            ),
        )
        self.indoor_air_response_channel = self.add_output(
            self.component_name,
            self.IndoorAirResponseToHeatInKelvinPerWatt,
            lt.LoadTypes.ANY,
            lt.Units.KELVIN_PER_WATT,
            output_description=(
                "How far one watt given to the indoor air warms it by the end of this step, in K/W. It is calculated only when "
                "an input reads it and is 0 otherwise."
            ),
        )

    def add_air_conditioner_default_connections(self) -> None:
        """Declare the default connections from the two air conditioners."""
        self.add_default_connections(self.get_default_connections_from_simple_air_conditioner())
        self.add_default_connections(self.get_default_connections_from_air_conditioner())

    def has_air_conditioner(self) -> bool:
        """Return whether an air conditioner that can cool is connected to the building."""
        return self.heat_removed_by_air_conditioner_channel.source_output is not None

    def net_heat_of_air_conditioner_in_watt(self, stsv: cp.SingleTimeStepValues) -> float:
        """Return the heat the connected air conditioner adds to the room in this pass, in W: negative while it cools.

        For example, a unit that removes 1500 W gives -1500 W, and an unconnected input counts as 0 W.

        Args:
            stsv: The values of the pass.
        """
        delivered, removed = self.heat_delivered_by_air_conditioner_channel, self.heat_removed_by_air_conditioner_channel
        delivered_in_watt: float = 0.0 if delivered.source_output is None else stsv.get_input_value(delivered)
        return delivered_in_watt - (0.0 if removed.source_output is None else stsv.get_input_value(removed))

    def publish_what_the_air_does_without_air_conditioner(
        self,
        stsv: cp.SingleTimeStepValues,
        *,
        net_heat_in_watt: float,
        air_temperature_with_shut_windows_in_celsius: float,
        air_temperature_with_open_windows_in_celsius: Optional[float],
        aired_temperature_in_celsius: float,
        outside_temperature_in_celsius: float,
    ) -> None:
        """Publish the air temperature without the air conditioner and the air's response to heat, if an input reads them.

        For example, an air at 25.0 °C from which the unit takes 2000 W, with a response of 0.0008 K/W, would end the step at
        26.6 °C without the unit. In a step with airing the unit's heat is first taken out of the air with shut and with fully
        open windows, and the share of the step the windows are open follows from these two, as it does in the step itself.

        Args:
            stsv: The values of the pass.
            net_heat_in_watt: The heat the unit adds to the room in the pass, in W; negative while it cools.
            air_temperature_with_shut_windows_in_celsius: The air at the end of the pass with shut windows and the unit's
                heat, in °C.
            air_temperature_with_open_windows_in_celsius: The same with windows open for the whole step, in °C; None in a step
                in which the occupants keep them shut.
            aired_temperature_in_celsius: The air temperature the occupants air down to, in °C.
            outside_temperature_in_celsius: The outside temperature, in °C.

        Raises:
            ValueError: If an input reads one of the two outputs and the heat of no air conditioner is connected: the
                building could not tell what the air does without a unit it does not know.
        """
        if not (self.temperature_without_air_conditioner_channel.is_read or self.indoor_air_response_channel.is_read):
            return
        if (
            self.heat_removed_by_air_conditioner_channel.source_output is None
            and self.heat_delivered_by_air_conditioner_channel.source_output is None
        ):
            raise ValueError(
                f"A component reads what the air of {self.component_name!r} does without an air conditioner, but the heat of none "
                f"is connected to {self.HeatRemovedByAirConditionerInWatt} or {self.HeatDeliveredByAirConditionerInWatt}."
            )
        shut_in_watt_per_kelvin = self.thermal_conductance_by_ventilation_in_watt_per_kelvin
        response_in_kelvin_per_watt = self.indoor_air_response_in_kelvin_per_watt(shut_in_watt_per_kelvin)
        air_in_celsius = air_temperature_with_shut_windows_in_celsius - response_in_kelvin_per_watt * net_heat_in_watt
        if air_temperature_with_open_windows_in_celsius is not None:
            open_in_watt_per_kelvin = shut_in_watt_per_kelvin + self.airing_conductance_in_watt_per_kelvin
            fully_aired_in_celsius = (
                air_temperature_with_open_windows_in_celsius
                - self.indoor_air_response_in_kelvin_per_watt(open_in_watt_per_kelvin) * net_heat_in_watt
            )
            open_share = self.window_open_share_of_step(
                air_temperature_with_shut_windows_in_celsius=air_in_celsius,
                air_temperature_with_open_windows_in_celsius=fully_aired_in_celsius,
                window_closing_temperature_in_celsius=aired_temperature_in_celsius,
                outside_temperature_in_celsius=outside_temperature_in_celsius,
            )
            if open_share > 0.0:
                response_in_kelvin_per_watt = self.indoor_air_response_in_kelvin_per_watt(
                    shut_in_watt_per_kelvin + open_share * self.airing_conductance_in_watt_per_kelvin
                )
                # the occupants stop at the aired temperature, which even fully open windows may not reach
                air_in_celsius = max(aired_temperature_in_celsius, fully_aired_in_celsius)
        stsv.set_output_value(self.temperature_without_air_conditioner_channel, air_in_celsius)
        stsv.set_output_value(self.indoor_air_response_channel, response_in_kelvin_per_watt)

    @classmethod
    def get_default_connections_from_simple_air_conditioner(cls) -> List[cp.ComponentConnection]:
        """Get the simple air conditioner's default connection: the heat it draws from the room, >= 0."""
        return [cp.ComponentConnection(cls.HeatRemovedByAirConditionerInWatt, "SimpleAirConditioner", "HeatDrawnForCoolingInWatt")]

    @classmethod
    def get_default_connections_from_air_conditioner(cls) -> List[cp.ComponentConnection]:
        """Get the air conditioner's default connections: the heat it draws from and the heat it delivers to the room, each >= 0."""
        return [
            cp.ComponentConnection(cls.HeatRemovedByAirConditionerInWatt, "AirConditioner", "HeatDrawnForCoolingInWatt"),
            cp.ComponentConnection(cls.HeatDeliveredByAirConditionerInWatt, "AirConditioner", "HeatDeliveredInWatt"),
        ]
