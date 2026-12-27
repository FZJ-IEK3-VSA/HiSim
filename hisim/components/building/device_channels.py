"""The heat other components give to the heated zone or take from it: the building's channels, and what lands on each.

The building reads this heat without knowing what a device is. A device marks an output, and the building grows one input
for every marked output it finds, so a house may have any number of devices of any kind.
"""

from typing import ClassVar, Collection, Dict, List, NamedTuple, Optional, Tuple

from hisim import component as cp, loadtypes as lt
from hisim.config.channels import DispatchRule, DynamicConnectionChannel
from hisim.contracts.energy_ports import EnergyPort
from hisim.dynamic_component import DynamicComponent, DynamicComponentConnection


class DeviceHeatInputs(NamedTuple):
    """The inputs the wiring has grown on the building's channels, in the order their values are added up."""

    #: Heat released into the heated zone beside a device's purpose, such as the standing loss of a tank.
    released: Tuple[cp.ComponentInput, ...] = ()
    #: Heat given to the room air to warm it.
    heating_room_air: Tuple[cp.ComponentInput, ...] = ()
    #: Heat taken from the room air to cool it.
    cooling_room_air: Tuple[cp.ComponentInput, ...] = ()

    @staticmethod
    def sum_in_watt(inputs: Tuple[cp.ComponentInput, ...], stsv: cp.SingleTimeStepValues) -> float:
        """Return the sum of what some inputs read in this pass, in W; 0 for none.

        Args:
            inputs: The inputs of one channel.
            stsv: The values of the pass.
        """
        total_in_watt = 0.0
        for item in inputs:
            total_in_watt += stsv.get_input_value(item)
        return total_in_watt

    def net_heat_to_room_air_in_watt(self, stsv: cp.SingleTimeStepValues) -> float:
        """Return the heat all devices together give to the room air in this pass, in W: negative while they cool more than they heat.

        For example, one device that takes 1500 W from the room and another that gives it 400 W make -1100 W.

        Args:
            stsv: The values of the pass.
        """
        return self.sum_in_watt(self.heating_room_air, stsv) - self.sum_in_watt(self.cooling_room_air, stsv)


class DeviceHeatChannels:
    """The three channels on which a device's heat reaches the heated zone or leaves it.

    ============== ======================================== =========================== ===============================
    Channel        What lands on it                         How a device marks it       Where the building puts it
    ============== ======================================== =========================== ===============================
    ``RELEASED``   heat a device loses into the zone        port PRODUCTION, ROOM_HEAT  the internal gains
    ``HEATING``    heat a device warms the room air with    tag HEATING_OF_ROOM_AIR     the heat delivered to the zone
    ``COOLING``    heat a device cools the room air by      tag COOLING_OF_ROOM_AIR     the same, subtracted
    ============== ======================================== =========================== ===============================

    Every flow is in W and never negative; a device that heats and cools has an output for each. An output for the room air
    also carries the port of its half of the transfer: PRODUCTION of SPACE_HEATING_HEAT, or CONSUMPTION of COOLING. A device
    belongs to the zone whose building it is wired to. The building sends nothing back.
    """

    RELEASED: ClassVar[str] = "device_heat"
    HEATING: ClassVar[str] = "heating_of_room_air"
    COOLING: ClassVar[str] = "cooling_of_room_air"

    #: The channels in the order the building grows its inputs for one device. Each input carries the building's half of the
    #: transfer, so device and building book the same column. The load type of the first is the wildcard, because the port and
    #: not the load type says what the flow is: a battery publishes its losses as electricity.
    ALL: ClassVar[Tuple[DynamicConnectionChannel, ...]] = (
        DynamicConnectionChannel(
            key=RELEASED,
            tags=frozenset({lt.InandOutputType.HEAT_TO_BUILDING}),
            load_type=lt.LoadTypes.ANY,
            unit=lt.Units.WATT,
            dispatch=DispatchRule.FORBIDDEN, allow_empty=True,
            energy_port=EnergyPort(lt.EnergyRole.CONSUMPTION, lt.EnergyBalanceCarrier.ROOM_HEAT),
        ),
        DynamicConnectionChannel(
            key=HEATING,
            tags=frozenset({lt.InandOutputType.HEATING_OF_ROOM_AIR}),
            load_type=lt.LoadTypes.HEATING,
            unit=lt.Units.WATT,
            dispatch=DispatchRule.FORBIDDEN, allow_empty=True,
            energy_port=EnergyPort(lt.EnergyRole.CONSUMPTION, lt.EnergyBalanceCarrier.SPACE_HEATING_HEAT),
        ),
        DynamicConnectionChannel(
            key=COOLING,
            tags=frozenset({lt.InandOutputType.COOLING_OF_ROOM_AIR}),
            load_type=lt.LoadTypes.COOLING,
            unit=lt.Units.WATT,
            dispatch=DispatchRule.FORBIDDEN, allow_empty=True,
            energy_port=EnergyPort(lt.EnergyRole.PRODUCTION, lt.EnergyBalanceCarrier.COOLING),
        ),
    )

    @classmethod
    def key_of(cls, output: cp.ComponentOutput) -> Optional[str]:
        """Return the channel an output lands on, or ``None`` for an output that is no heat for the heated zone.

        Heat released into the zone is found by its port alone. Heat for the room air needs the tag, because the port does not
        tell: a boiler produces space heating too, but gives it to a water circuit.

        Args:
            output: An output of any component.
        """
        if output.energy_port == EnergyPort.HEAT_RELEASED_INTO_THE_HEATED_ZONE:
            return cls.RELEASED
        flows = output.postprocessing_flag or ()
        return next((channel.key for channel in cls.ALL if channel.key != cls.RELEASED and channel.tags.issubset(flows)), None)

    @classmethod
    def connections_from(cls, source_component: cp.Component, read_by_name: Collection[str]) -> List[DynamicComponentConnection]:
        """Return what the building reads of one component on its channels, in the order of the component's outputs.

        Nothing depends on the component's class, so a new device needs no new input on the building. For example, a tank's
        ``HeatToHeatedZoneInWatt`` is read wherever the tank stands; it is 0 outside the heated zone.

        Args:
            source_component: A component of the run other than the building.
            read_by_name: The outputs of it that a named input of the building reads already. They are left out: reading the
                occupants' heat twice would count it twice.
        """
        channels: Dict[str, DynamicConnectionChannel] = {channel.key: channel for channel in cls.ALL}
        connections = []
        for output in source_component.outputs:
            key = cls.key_of(output)
            if key is None or output.field_name in read_by_name:
                continue
            channel = channels[key]
            connections.append(
                DynamicComponentConnection(
                    source_class_name=source_component.get_classname(),
                    source_component_field_name=output.field_name,
                    source_load_type=output.load_type,
                    source_unit=output.unit,
                    source_tags=sorted(channel.tags, key=lambda tag: tag.name),
                    source_weight=DynamicConnectionChannel.MONITORED_ONLY_WEIGHT,
                    energy_port=DynamicComponent.channel_energy_port(channel),
                )
            )
        return connections

    @classmethod
    def inputs_of(cls, building: DynamicComponent) -> DeviceHeatInputs:
        """Return the inputs the wiring has grown on the three channels of a building.

        Args:
            building: The building, once every component of the run is wired.
        """
        return DeviceHeatInputs(*(tuple(building.get_channel_inputs(channel.key)) for channel in cls.ALL))
