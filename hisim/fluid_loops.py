"""The loop walk: the build finds every fluid loop of a run from the wiring and names it after its pump owner.

A component tags the channels of each fluid loop it is a member of (:class:`hisim.contracts.energy_ports.FluidLoop`); grouped by
loop they are its port sets (:meth:`hisim.component.Component.port_sets`): the flow and the temperature of the fluid
arriving (inputs) and of the fluid leaving (outputs), and the heat the member books, if it tags that output; the walk
does not read the heat. Nothing declares which port sets form one loop: the build follows the wiring (§3.3 of
``roadmap/fluid_loops_spec.md``, D7). From a port set, its ``flow_out`` output is read by the ``flow_in`` input of the
next member; follow it, and on, until the start is reached again. For example, in a house with a gas boiler and a
buffer the boiler's ``space_heating`` set sends its flow to the buffer's ``generator`` set, which sends it
back: one loop of two members, ``CondensingGasBoiler.space_heating``.

:class:`FluidLoopWalk` indexes the wiring and walks it; :meth:`FluidLoopWalk.loops` names the loops. The rules after the
run that compare what the members of a loop published (``hisim/setup_rules/results.py``) find them with the same walk,
from the records of the run. What a wiring that is no loop breaks is judged by the fluid-loop setup rules
(``hisim/setup_rules/fluid_loops.py``, ``FL-01`` to ``FL-08``), which read this walk and refuse such a run after the
components are connected and before the first step
(:meth:`hisim.simulator.Simulator.run_all_timesteps`): a loop tagged by half, a tagged flow read through or fed from an
untagged channel, a flow read by two port sets, a loop that does not close, a port set wired by half, a temperature
wire that does not follow the flow, members that disagree on the carrier or the fluid, and a loop with no or two pump
owners.

A loop's id is ``<pump owner's component name>.<its loop name>``, for example ``hds.distribution``; it is unique in a
run, since component names are unique and a component pumps each of its loops at most once. The number of suppliers
(exactly one per loop) is checked with the energy ports (the setup rule ``EP-01``).

:class:`LoopConnections` is what a component asks about its own loops when it is prepared, before the walk runs: is one
connected by half, and is a heat generator connected at all.
"""

from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Set, Tuple, Union

from hisim.component import Component, ComponentInput, FluidLoopPortSet
from hisim.contracts.energy_ports import FluidLoopChannel, FluidLoopEnd, FluidLoopError, LoopQuantity
from hisim.contracts.run_record import ComponentRunRecord


@dataclass(frozen=True)
class FluidLoopWiring:

    """One fluid loop of a run as the build found it: its id and its members' port sets in the order of the flow.

    For example, the loop ``CondensingGasBoiler.space_heating`` has the port sets ``CondensingGasBoiler.space_heating``
    and ``SimpleHotWaterStorage.generator``: the boiler pumps, the buffer passes the flow back.

    Attributes:
        loop_id: The pump owner's ``component.loop``.
        port_sets: The members' port sets, the pump owner's first, then each one whose ``flow_in`` reads the flow out
            of the one before.
    """

    loop_id: str
    port_sets: Tuple[FluidLoopEnd, ...]

    @property
    def pump_owner(self) -> FluidLoopEnd:
        """The port set of the member that pumps the loop."""
        return self.port_sets[0]


class FluidLoopWalk:

    """The connections of a run's tagged channels, and the walk that finds its fluid loops from them.

    Built from the components after their inputs are connected: every connected input is indexed by the output it
    reads, every channel by the port set it belongs to. :meth:`loops` names the loops; the fluid-loop setup rules
    (``hisim/setup_rules/fluid_loops.py``) read the same index to judge the wiring.
    """

    def __init__(self, components: Sequence[Union[Component, ComponentRunRecord]]) -> None:
        """Group every component's tagged channels into port sets and index the wiring between them.

        Every loop a component declares takes part, also one the energy balance does not book.

        Args:
            components: The components of a build with their inputs connected, or the records of a finished run.

        Raises:
            FluidLoopError: If a component tags a loop by half, which the setup rule ``FL-01`` refuses first.
        """
        self.port_sets: List[FluidLoopEnd] = [
            port_set for component in components for port_set in ComponentRunRecord.port_sets_of(component)
        ]
        #: The fluid-loop tag of every output, ``(component, output) -> tag``; None for an untagged output.
        self.output_tags: Dict[Tuple[str, str], Optional[FluidLoopChannel]] = {}
        #: The output every connected input reads, ``(component, input) -> (component, output)``.
        self.sources: Dict[Tuple[str, str], Tuple[str, str]] = {}
        #: The inputs that read each output, ``(component, output) -> [(component, input, the input's tag)]``.
        self.readers: Dict[Tuple[str, str], List[Tuple[str, str, Optional[FluidLoopChannel]]]] = {}
        #: The port set of every tagged input, ``(component, input) -> port set``.
        self.set_of_input: Dict[Tuple[str, str], FluidLoopEnd] = {}
        for component in components:
            name = component.component_name
            for output in component.outputs:
                self.output_tags[(name, output.field_name)] = output.fluid_loop
            for component_input in component.inputs:
                if component_input.src_object_name is None or component_input.src_field_name is None:
                    continue
                source = (component_input.src_object_name, component_input.src_field_name)
                self.sources[(name, component_input.field_name)] = source
                self.readers.setdefault(source, []).append((name, component_input.field_name, component_input.fluid_loop))
        for port_set in self.port_sets:
            for quantity in (LoopQuantity.FLOW_IN, LoopQuantity.TEMPERATURE_IN):
                self.set_of_input[(port_set.component_name, port_set.channels[quantity].field_name)] = port_set

    def loops(self) -> Tuple[FluidLoopWiring, ...]:
        """Return every closed fluid loop, each named after its pump owner and starting at it.

        The walk reads a wiring the fluid-loop setup rules accepted; a flow that does not close to a loop is not listed.
        For example, a house whose boiler charges a buffer and whose buffer feeds a heat distribution system has the
        loops ``CondensingGasBoiler.space_heating`` and ``HeatDistributionSystem.distribution``.

        Returns:
            The loops, in the order of the run's port sets.

        Raises:
            FluidLoopError: If a loop has no or two pump owners, which the setup rule ``FL-08`` refuses first.
        """
        found: List[FluidLoopWiring] = []
        for members in self.closed_loops():
            pump_owner_fault = self.pump_owner_fault(members)
            if pump_owner_fault is not None:
                raise FluidLoopError(pump_owner_fault)
            first = next(position for position, member in enumerate(members) if member.loop.pumps)
            found.append(FluidLoopWiring(members[first].label, tuple(members[first:] + members[:first])))
        return tuple(found)

    @staticmethod
    def pump_owner_fault(members: Sequence[FluidLoopEnd]) -> Optional[str]:
        """Return why the members of a closed loop have no one pump owner, or None when exactly one of them pumps.

        For example, a boiler and a tank that both pump give ``the loop (Boiler.space_heating, Tank.generator) has 2
        pumping port sets, Boiler.space_heating (Boiler.FlowOut) and Tank.generator (Tank.FlowOut); exactly one member
        of a loop pumps (pumps=True)``.

        Args:
            members: The members of one closed loop.

        Returns:
            The sentence, without a trailing full stop, or None.
        """
        pumping = [member for member in members if member.loop.pumps]
        if len(pumping) == 1:
            return None
        flow_out_of = {member.label: FluidLoopWalk.channel_name(member, LoopQuantity.FLOW_OUT) for member in members}
        named = (
            ", " + " and ".join(f"{member.label} ({flow_out_of[member.label]})" for member in pumping)
            if pumping
            else f" (flows {', '.join(flow_out_of.values())})"
        )
        return (
            f"the loop {FluidLoopWalk.members_label(members)} has {len(pumping)} pumping port sets{named}; exactly one member "
            "of a loop pumps (pumps=True)"
        )

    def complete_port_sets(self) -> List[FluidLoopEnd]:
        """The port sets that can be members of a loop: all four channels connected and the flow out read by one flow in.

        For example, a boiler and a tank linked both ways are complete; a third tank that reads the boiler's flow as
        well makes the boiler's set incomplete (its flow is read twice), and a boiler's hot-water side wired to nothing
        is idle, not complete.
        """
        return [port_set for port_set in self.port_sets if self.is_connected(port_set) and len(self.flow_readers(port_set)) <= 1]

    def closed_loops(self) -> List[List[FluidLoopEnd]]:
        """The members of every closed loop of complete port sets, each in the order of the flow from the first one met.

        Each loop is listed once, starting at its member that comes first among the run's port sets. A walk that
        leaves the complete sets (:meth:`members_from`) is no closed loop and is not listed. For example, a boiler and
        a tank linked both ways give ``[[Boiler.space_heating, Tank.generator]]``.
        """
        port_sets = self.complete_port_sets()
        complete = {port_set.label for port_set in port_sets}
        loops: List[List[FluidLoopEnd]] = []
        assigned: Set[str] = set()
        for start in port_sets:
            if start.label in assigned:
                continue
            members = self.members_from(start, complete)
            if members is None:
                continue
            assigned.update(member.label for member in members)
            loops.append(members)
        return loops

    @staticmethod
    def channel_name(port_set: FluidLoopEnd, quantity: LoopQuantity) -> str:
        """The channel of ``quantity`` as messages name it, ``component.channel``, for example ``"hds.WaterMassFlowHDS"``."""
        return f"{port_set.component_name}.{port_set.channels[quantity].field_name}"

    @staticmethod
    def members_label(members: Sequence[FluidLoopEnd]) -> str:
        """The members of a loop as messages name them, for example ``"(boiler.space_heating, hds.distribution)"``."""
        return f"({', '.join(member.label for member in members)})"

    def flow_readers(self, port_set: FluidLoopEnd) -> List[FluidLoopEnd]:
        """The port sets whose ``flow_in`` input reads the ``flow_out`` output of ``port_set``."""
        key = (port_set.component_name, port_set.channels[LoopQuantity.FLOW_OUT].field_name)
        return [
            self.set_of_input[(reader, field_name)]
            for reader, field_name, tag in self.readers.get(key, [])
            if tag is not None and tag.quantity is LoopQuantity.FLOW_IN
        ]

    def source_of(self, port_set: FluidLoopEnd, quantity: LoopQuantity) -> Optional[Tuple[str, str]]:
        """The output that holds a quantity of ``port_set``, as ``(component, output)``; None for an input that is not connected.

        What leaves the member it publishes itself; what arrives is the output its input reads. For example, the
        ``FLOW_IN`` of a boiler behind a distribution system is the flow the distribution system publishes.

        Args:
            port_set: A component's port set.
            quantity: A quantity the port set has a channel for.

        Returns:
            The output, or None.
        """
        channel = (port_set.component_name, port_set.channels[quantity].field_name)
        return self.sources.get(channel) if quantity.is_input else channel

    def is_read_by_a_member(self, port_set: FluidLoopEnd, quantity: LoopQuantity, reading: LoopQuantity) -> bool:
        """Whether the output of ``quantity`` of ``port_set`` is read by an input tagged with ``reading``."""
        key = (port_set.component_name, port_set.channels[quantity].field_name)
        return any(tag is not None and tag.quantity is reading for _, _, tag in self.readers.get(key, []))

    def connected_channels(self, port_set: FluidLoopEnd) -> Dict[LoopQuantity, bool]:
        """Whether each of the four channels of ``port_set`` is connected to another member of a loop.

        An input is connected when it reads an output; an output when an input of the matching quantity reads it (a
        ``flow_in`` its ``flow_out``, a ``temperature_in`` its ``temperature_out``). A controller that reads a
        temperature does not connect it.
        """
        name = port_set.component_name
        return {
            LoopQuantity.FLOW_IN: (name, port_set.channels[LoopQuantity.FLOW_IN].field_name) in self.sources,
            LoopQuantity.TEMPERATURE_IN: (name, port_set.channels[LoopQuantity.TEMPERATURE_IN].field_name) in self.sources,
            LoopQuantity.FLOW_OUT: self.is_read_by_a_member(port_set, LoopQuantity.FLOW_OUT, LoopQuantity.FLOW_IN),
            LoopQuantity.TEMPERATURE_OUT: self.is_read_by_a_member(
                port_set, LoopQuantity.TEMPERATURE_OUT, LoopQuantity.TEMPERATURE_IN
            ),
        }

    def is_connected(self, port_set: FluidLoopEnd) -> bool:
        """Whether all four channels of ``port_set`` are connected, which makes it a member of a loop."""
        return all(self.connected_channels(port_set).values())

    def chain_through(self, port_set: FluidLoopEnd) -> List[FluidLoopEnd]:
        """The members a broken loop reaches from ``port_set``: back along its flow sources, then on along its readers.

        For example, a boiler whose flow a buffer reads while nobody reads the buffer's flow back gives
        ``[boiler.space_heating, buffer.generator]``.
        """
        flow_out_of = {
            (other.component_name, other.channels[LoopQuantity.FLOW_OUT].field_name): other for other in self.port_sets
        }
        chain = [port_set]
        current = port_set
        while True:
            source = self.source_of(current, LoopQuantity.FLOW_IN)
            previous = flow_out_of.get(source) if source is not None else None
            if previous is None or previous in chain:
                break
            chain.insert(0, previous)
            current = previous
        current = port_set
        while True:
            readers = self.flow_readers(current)
            if len(readers) != 1 or readers[0] in chain:
                break
            chain.append(readers[0])
            current = readers[0]
        return chain

    def members_from(self, start: FluidLoopEnd, complete: Set[str]) -> Optional[List[FluidLoopEnd]]:
        """The members of the loop through ``start``, in the order of the flow; None if the walk leaves the complete sets.

        Every complete set's ``flow_out`` is read by exactly one ``flow_in`` and its ``flow_in`` reads one output, so
        the walk returns to ``start``; a walk that reaches a set wired wrong stops, that set's fault being one the
        fluid-loop setup rules report.

        Args:
            start: The member to start at.
            complete: The labels of the complete port sets (:meth:`complete_port_sets`).
        """
        members = [start]
        labels = {start.label}
        current = start
        while True:
            readers = self.flow_readers(current)
            if len(readers) != 1 or readers[0].label not in complete:
                return None
            following = readers[0]
            if following.label == start.label:
                return members
            if following.label in labels:
                return None
            members.append(following)
            labels.add(following.label)
            current = following


class LoopConnectedByHalfError(ValueError):
    """A component of whose fluid loop only one of the two inputs is connected: the flow or the temperature."""


class NoHeatGeneratorConnectedError(ValueError):
    """A component that hands on the heat of a heat generator and has none connected."""


class LoopConnections:
    """The connections of one component's fluid loops, as they are when the component is prepared.

    A storage and a heat distribution system always offer every connection they can have, and all of them are optional:
    a buffer has a loop for a primary heat generator, one for a secondary one and one for the heat distribution system,
    whatever the house connects. An input that is not connected reads 0, so a connection made by half would run without
    a word: with the temperature connected and the flow not, the generator books heat that nobody receives; with the
    flow connected and the temperature not, water of 0 °C flows in.

    A component builds it in ``i_prepare_simulation`` from its port sets (:meth:`hisim.component.Component.port_sets`).
    The simulator has made the explicit and the default connections by then, so the source an input names
    (``src_object_name``) says whether it is connected; the source output itself is looked up later.
    """

    def __init__(self, port_sets: Sequence[FluidLoopPortSet]) -> None:
        """Hold the port sets.

        Args:
            port_sets: The component's port sets, one per fluid loop it tags.
        """
        self.port_sets: Sequence[FluidLoopPortSet] = port_sets

    @staticmethod
    def inputs_of(port_set: FluidLoopPortSet) -> List[ComponentInput]:
        """Return the two inputs of a loop, its temperature first and then its flow.

        Args:
            port_set: The component's channels of one loop.

        Returns:
            For a buffer's loop ``generator``: ``WaterTemperatureFromHeatGenerator``, ``WaterMassFlowRateFromHeatGenerator``.
        """
        channels = [port_set.channels[quantity] for quantity in (LoopQuantity.TEMPERATURE_IN, LoopQuantity.FLOW_IN)]
        return [channel for channel in channels if isinstance(channel, ComponentInput)]

    def refuse_a_loop_connected_by_half(self) -> None:
        """Refuse a loop of which only the temperature or only the flow is connected.

        Both connected is a loop, neither connected is a loop the house does not use. For example, a buffer whose
        ``WaterTemperatureFromSecondaryHeatGenerator`` reads a stove's supply temperature while
        ``WaterMassFlowRateFromSecondaryHeatGenerator`` reads nothing is refused.

        Raises:
            LoopConnectedByHalfError: For the first loop connected by half, naming both inputs.
        """
        for port_set in self.port_sets:
            inputs = self.inputs_of(port_set)
            connected = [channel for channel in inputs if channel.src_object_name is not None]
            still_open = [channel for channel in inputs if channel.src_object_name is None]
            if connected and still_open:
                raise LoopConnectedByHalfError(
                    f"{port_set.label} is connected by half: {connected[0].field_name} reads "
                    f"{connected[0].src_object_name}.{connected[0].src_field_name}, but {still_open[0].field_name} is not "
                    f"connected. Connect {still_open[0].field_name} to the matching output of {connected[0].src_object_name}, "
                    "or connect neither."
                )

    def refuse_a_missing_heat_generator(self) -> None:
        """Refuse a component of which no loop that receives heat has both inputs connected.

        The loops the component supplies itself do not count. For example, a buffer with only its heat distribution
        system connected is refused; one with a stove on its secondary connection and nothing on its primary one is not.
        A receiving loop with only one of its two inputs connected does not count as connected.

        Raises:
            ValueError: If ``port_sets`` declares no receiving fluid loop at all.
            NoHeatGeneratorConnectedError: If no receiving loop has both inputs connected, naming the inputs of each.
        """
        receiving_sets = [port_set for port_set in self.port_sets if not port_set.loop.supplies]
        if not receiving_sets:
            raise ValueError("LoopConnections.refuse_a_missing_heat_generator requires at least one receiving fluid loop.")
        receiving = [self.inputs_of(port_set) for port_set in receiving_sets]
        if any(inputs and all(channel.src_object_name is not None for channel in inputs) for inputs in receiving):
            return
        choices = ", or ".join(" and ".join(channel.field_name for channel in inputs) for inputs in receiving)
        raise NoHeatGeneratorConnectedError(
            f"{receiving_sets[0].component_name} is connected to no heat generator. Connect {choices} to the supply temperature "
            "and the mass flow of the same heat generator or buffer."
        )

    def refuse_half_or_missing_heat_generator(self) -> None:
        """Refuse any loop connected by half, and refuse a component with no receiving loop connected.

        Runs :meth:`refuse_a_loop_connected_by_half` before :meth:`refuse_a_missing_heat_generator` on the same
        grouped port sets so half-wired loops always raise :class:`LoopConnectedByHalfError` first.

        Raises:
            LoopConnectedByHalfError: If only one of a loop's two inputs is connected.
            NoHeatGeneratorConnectedError: If no receiving loop is connected.
        """
        self.refuse_a_loop_connected_by_half()
        self.refuse_a_missing_heat_generator()
