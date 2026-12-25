"""The ports between the building's heated zone and an air conditioner that stands in it.

Part of the ``hisim.components.building`` package: ``BuildingAirConditionerPorts`` is a mixin the ``Building`` inherits, so
``building.py`` keeps the step of the heated zone.
"""

from typing import Any, List, NamedTuple

from hisim import component as cp
from hisim import loadtypes as lt
from hisim.energy_port import EnergyPort


class HeatOfAirConditioner(NamedTuple):
    """The heat an air conditioner exchanges with the room in one pass, each direction at least 0 W."""

    #: The heat the unit gives to the room while it heats, in W.
    delivered_in_watt: float
    #: The heat the unit takes from the room while it cools, in W.
    removed_in_watt: float

    @property
    def net_in_watt(self) -> float:
        """Return the heat the unit adds to the room, in W: negative while it cools."""
        return self.delivered_in_watt - self.removed_in_watt


class BuildingAirConditionerPorts:
    """The heat an air conditioner exchanges with the room, and what its controller needs to know about the room.

    A room air conditioner changes the air within minutes, so its controller cannot decide on the air of the step before.
    The building tells it two quantities of the current step instead: the temperature the air would end the step at if the
    unit did nothing, and how far one watt of the unit moves it. Both are independent of what the unit does in the pass,
    because the step's air temperature is linear in the heat the air node receives. For example, 26.6 °C without the unit and
    0.0008 K/W mean that 2000 W of cooling end the step at 25.0 °C. They hold for any device that heats or cools the air.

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

    def heat_of_air_conditioner(self, stsv: cp.SingleTimeStepValues) -> HeatOfAirConditioner:
        """Return the heat the connected air conditioner exchanges with the room in this pass; 0 W for an unconnected input.

        Args:
            stsv: The values of the pass.
        """
        delivered, removed = self.heat_delivered_by_air_conditioner_channel, self.heat_removed_by_air_conditioner_channel
        return HeatOfAirConditioner(
            delivered_in_watt=0.0 if delivered.source_output is None else stsv.get_input_value(delivered),
            removed_in_watt=0.0 if removed.source_output is None else stsv.get_input_value(removed),
        )

    def publish_what_the_air_does_without_air_conditioner(
        self,
        stsv: cp.SingleTimeStepValues,
        *,
        indoor_air_temperature_in_celsius: float,
        heat_of_air_conditioner: HeatOfAirConditioner,
        ventilation_conductance_in_watt_per_kelvin: float,
    ) -> None:
        """Publish the air temperature without the air conditioner and the air's response to heat, if an input reads them.

        For example, an air at 25.0 °C from which the unit takes 2000 W, with a response of 0.0008 K/W, would end the step at
        26.6 °C without the unit.

        Args:
            stsv: The values of the pass.
            indoor_air_temperature_in_celsius: The indoor air temperature of the pass, with the unit's heat, in °C.
            heat_of_air_conditioner: The heat the unit exchanges with the room in the pass.
            ventilation_conductance_in_watt_per_kelvin: The conductance of the pass's ventilation, open windows included, in W/K.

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
        response_in_kelvin_per_watt = self.indoor_air_response_in_kelvin_per_watt(ventilation_conductance_in_watt_per_kelvin)
        stsv.set_output_value(
            self.temperature_without_air_conditioner_channel,
            indoor_air_temperature_in_celsius - response_in_kelvin_per_watt * heat_of_air_conditioner.net_in_watt,
        )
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
