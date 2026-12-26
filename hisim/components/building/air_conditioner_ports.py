"""The ports between the building's heated zone and an air conditioner that stands in it.

Part of the ``hisim.components.building`` package: ``BuildingAirConditionerPorts`` is a mixin the ``Building`` inherits, so
``building.py`` keeps the step of the heated zone.
"""

from typing import Any, List

from hisim import component as cp, loadtypes as lt
from hisim.energy_port import EnergyPort


class BuildingAirConditionerPorts:
    """The heat an air conditioner exchanges with the room.

    It is all the building knows of the unit. The unit's controller reads the indoor air temperature, as every device does, and
    learns from it how the room reacts (:class:`hisim.components.air_conditioner.RoomReaction`).
    """

    #: The heat an air conditioner takes out of the building and the heat it gives to it, each in W, >= 0, beside whatever
    #: heats the building through its other inputs. The building computes with both, and both are energy ports.
    HeatRemovedByAirConditionerInWatt = "HeatRemovedByAirConditionerInWatt"
    HeatDeliveredByAirConditionerInWatt = "HeatDeliveredByAirConditionerInWatt"

    heat_removed_by_air_conditioner_channel: cp.ComponentInput
    heat_delivered_by_air_conditioner_channel: cp.ComponentInput

    component_name: str
    add_input: Any
    add_default_connections: Any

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

    def add_air_conditioner_default_connections(self) -> None:
        """Declare the default connections from the air conditioner."""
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

    @classmethod
    def get_default_connections_from_air_conditioner(cls) -> List[cp.ComponentConnection]:
        """Get the air conditioner's default connections: the heat it draws from and the heat it delivers to the room, each >= 0."""
        return [
            cp.ComponentConnection(cls.HeatRemovedByAirConditionerInWatt, "AirConditioner", "HeatDrawnForCoolingInWatt"),
            cp.ComponentConnection(cls.HeatDeliveredByAirConditionerInWatt, "AirConditioner", "HeatDeliveredInWatt"),
        ]
