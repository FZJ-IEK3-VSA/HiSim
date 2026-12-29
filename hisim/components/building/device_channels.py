"""The heat other components give to the heated zone or take from it: the building's channels, and what lands on each.

The building reads this heat without knowing what a device is. A device marks an output, and the building grows one input
for every marked output it finds, so a house may have any number of devices of any kind.
"""

from typing import ClassVar, Collection, List, NamedTuple, Optional, Tuple

from hisim import component as cp, loadtypes as lt
from hisim.config.channels import ChannelDeclarationError, DispatchRule, DynamicConnectionChannel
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

        The values are added one after the other. Python's ``sum`` corrects the rounding of floats, which gives other last digits.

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

        Raises:
            ValueError: If a device publishes a negative value, which would heat by cooling or cool by heating.
        """
        if not self.heating_room_air and not self.cooling_room_air:
            return 0.0
        given_in_watt = 0.0
        for item in self.heating_room_air:
            value_in_watt = stsv.get_input_value(item)
            if not value_in_watt >= 0.0:
                raise self.negative_flow(item, value_in_watt)
            given_in_watt += value_in_watt
        taken_in_watt = 0.0
        for item in self.cooling_room_air:
            value_in_watt = stsv.get_input_value(item)
            if not value_in_watt >= 0.0:
                raise self.negative_flow(item, value_in_watt)
            taken_in_watt += value_in_watt
        return given_in_watt - taken_in_watt

    @staticmethod
    def negative_flow(item: cp.ComponentInput, value_in_watt: float) -> ValueError:
        """Return the error for a flow to or from the room air that is negative or no number.

        Args:
            item: The building's input that read the value.
            value_in_watt: What the device published, in W.
        """
        return ValueError(
            f"{item.src_object_name}.{item.src_field_name} publishes {value_in_watt} W for the room air of {item.component_name}. Heat given "
            "to the room air and heat taken from it are never negative: a device that heats and cools has an output for each."
        )


class DeviceHeatChannels:
    """The three channels on which a device's heat reaches the heated zone or leaves it.

    ============== ======================================== =========================== ===============================
    Channel        What lands on it                         How a device marks it       Where the building puts it
    ============== ======================================== =========================== ===============================
    ``RELEASED``   heat a device loses into the zone        port PRODUCTION, ROOM_HEAT  the internal gains
    ``HEATING``    heat a device warms the room air with    tag HEATING_OF_ROOM_AIR     the heat delivered to the zone
    ``COOLING``    heat a device cools the room air by      tag COOLING_OF_ROOM_AIR     the same, subtracted
    ============== ======================================== =========================== ===============================

    Every flow is in W. The two for the room air are never negative; a device that heats and cools has an output for each.
    Released heat may be negative: a tank whose water is colder than the room takes heat from it. An output for the room air
    also carries the port of its half of the transfer: PRODUCTION of SPACE_HEATING_HEAT, or CONSUMPTION of COOLING. A device
    belongs to the zone whose building it is wired to. The building sends nothing back.
    """

    RELEASED: ClassVar[str] = "device_heat"
    HEATING: ClassVar[str] = "heating_of_room_air"
    COOLING: ClassVar[str] = "cooling_of_room_air"

    #: The channels in the order the building grows its inputs for one device. Each input carries the building's half of the
    #: transfer, so device and building book the same column. The load type of the first is the wildcard, because the port and
    #: not the load type says that a flow is heat released into the zone.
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
    def channel_of(cls, output: cp.ComponentOutput) -> Optional[DynamicConnectionChannel]:
        """Return the channel an output lands on, or ``None`` for an output that is no heat for the heated zone.

        Heat released into the zone is found by its port alone. Heat for the room air needs the tag, because the port does not
        tell: a boiler produces space heating too, but gives it to a water circuit.

        Args:
            output: An output of any component.

        Raises:
            ChannelDeclarationError: If the output is marked for two channels, or does not carry what its channel takes: the
                load type, the unit and the port of the device's half of the transfer. For example, an output in kW is
                refused, since the building would add its number up as W.
        """
        port = output.energy_port
        flows = output.postprocessing_flag or ()
        channels = [
            channel
            for channel in cls.ALL
            if (port is not None and port.releases_into_the_heated_zone() if channel.key == cls.RELEASED else channel.matches(flows))
        ]
        if not channels:
            return None
        place = f"The output {output.component_name}.{output.field_name}"
        if len(channels) > 1:
            listed = ", ".join(channel.describe() for channel in channels)
            raise ChannelDeclarationError(f"{place} is marked for several channels of a building: {listed}. Give each flow an output of its own.")
        channel = channels[0]
        taken = DynamicComponent.channel_energy_port(channel)
        assert taken is not None  # every channel of ALL states its port
        port_fits = port is not None and port.pairs_with(taken) and port.environment is None and not port.negated
        if not (port_fits and channel.accepts_load_type(output.load_type) and channel.accepts_unit(output.unit)):
            raise ChannelDeclarationError(
                f"{place} is marked for the channel {channel.describe()} of a building but does not fit it. The channel takes "
                f"{channel.load_type.name} in {channel.unit.value} from the other half of {taken}; the output carries "
                f"{output.load_type.name} in {output.unit.value} with the energy port {port}."
            )
        return channel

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
        connections = []
        for output in source_component.outputs:
            channel = cls.channel_of(output)
            if channel is None or output.field_name in read_by_name:
                continue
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
        return DeviceHeatInputs(
            released=tuple(building.get_channel_inputs(cls.RELEASED)),
            heating_room_air=tuple(building.get_channel_inputs(cls.HEATING)),
            cooling_room_air=tuple(building.get_channel_inputs(cls.COOLING)),
        )
