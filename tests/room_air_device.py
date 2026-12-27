"""A stand-in for a device that warms and cools the room air, wired to a building the way the simulator wires a real one."""

from typing import Any, ClassVar, List

from hisim import component as cp, loadtypes as lt
from hisim.components.building import Building
from hisim.config import ComponentID
from hisim.contracts.energy_ports import EnergyPort


class RoomAirDevice:
    """A device of no kind HiSim has: two outputs, marked as heating and as cooling of the room air, both in W and >= 0.

    A test writes the two values itself. For example, ``RoomAirDevice("FanCoil")`` beside a building whose heating gives 2000 W
    and with 500 W on :attr:`HeatTakenInWatt` leaves the room 1500 W.
    """

    HeatGivenInWatt: ClassVar[str] = "HeatGivenInWatt"
    HeatTakenInWatt: ClassVar[str] = "HeatTakenInWatt"

    def __init__(self, name: str) -> None:
        """Declare the two outputs of a device with this name."""
        self.component_name = name

        def output(field_name: str, load_type: lt.LoadTypes, tag: lt.InandOutputType, port: EnergyPort) -> cp.ComponentOutput:
            """Return one output in W with its tag and its port."""
            return cp.ComponentOutput(
                name, field_name, load_type, lt.Units.WATT, postprocessing_flag=[tag], component_id=ComponentID(name=name), energy_port=port
            )

        self.heat_given = output(
            self.HeatGivenInWatt, lt.LoadTypes.HEATING, lt.InandOutputType.HEATING_OF_ROOM_AIR,
            EnergyPort(lt.EnergyRole.PRODUCTION, lt.EnergyBalanceCarrier.SPACE_HEATING_HEAT),
        )
        self.heat_taken = output(
            self.HeatTakenInWatt, lt.LoadTypes.COOLING, lt.InandOutputType.COOLING_OF_ROOM_AIR,
            EnergyPort(lt.EnergyRole.CONSUMPTION, lt.EnergyBalanceCarrier.COOLING),
        )
        self.outputs: List[cp.ComponentOutput] = [self.heat_given, self.heat_taken]

    @classmethod
    def get_classname(cls) -> str:
        """Return the class name, by which a building looks for connections it declares by name."""
        return cls.__name__

    @staticmethod
    def wire(building: Building, device: Any) -> List[cp.ComponentInput]:
        """Let the building find what a device gives to its room air and takes from it, and return the inputs it grew.

        Args:
            building: The building.
            device: This stand-in, or a real component such as an air conditioner.
        """
        before = len(building.inputs)
        building.connect_with_dynamic_connections_list(building.get_dynamic_default_connections(device))
        grown = building.inputs[before:]
        outputs = {output.field_name: output for output in device.outputs}
        for item in grown:
            item.source_output = outputs[item.src_field_name]
        return grown
