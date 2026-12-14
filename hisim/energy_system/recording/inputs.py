"""Turning the wires that arrive at one component into the ``inputs`` list its entry carries.

Every connection of an energy-system file is written at its consumer and nowhere else, so the whole
job here is: given the wires arriving at one component, produce the shortest list of items that
recreates exactly those wires and no others. Three shapes are available and they are tried in that
order — a bare source name, an aggregator feed, an explicit wire — because each says less than the
one after it and the shortest true statement is the one a reader can check.

The bare item is the only one that is a *claim* rather than a transcription: writing it asserts that
the consumer's own declared default connections for the source's class produce precisely the wires
observed. So it is written only when that set comparison holds, never because the setup happened to
pass ``connect_automatically`` — a setup may ask for the defaults and then add a wire on top, and a
bare item would silently drop it on the next run.

An aggregator feed is a transcription of what the aggregator's own bookkeeping already says, minus
the port names, which the format derives from the participant and the port being measured. The
back-channel needs one more step, and it is the one place the two directions of the format meet: a
control signal is written *inside* the feed at the aggregator, so the wire it makes must not be
written a second time as an explicit item at the participant that reads it. Pairing the two is
therefore done once for the whole system, before any entry is written.
"""

from __future__ import annotations

from typing import AbstractSet, ClassVar, Dict, List, Optional, Sequence, Set, Tuple

from hisim import loadtypes as lt
from hisim.energy_system.channels import FeedRequest
from hisim.energy_system.errors import EnergySystemErrorId, EnergySystemRecordingError
from hisim.energy_system.model import AggregatorFeed, AnyInputItem, DefaultInputs, DispatchSpec, ExplicitWire
from hisim.energy_system.parity import ResolvedWire
from hisim.energy_system.recording.names import RecordedNames
from hisim.energy_system.recording.observe import ObservedComponent, ObservedDispatch, RecordedSystem


class InputItemWriter:
    """Builds the ``inputs`` list of every component of one observed system.

    Constructed over the observation and asked once per component. It is a pure function of plain
    data — nothing it reads comes from a live component — which is what lets the three-way decision
    be tested against hand-written observations rather than only against a recorded fleet.

    The order of the produced list is bare items first, then feeds and explicit wires in the
    canonical wire order of the snapshot, so two recordings of the same setup produce the same list
    and no set iteration reaches the output.
    """

    #: Weight that marks a participant an aggregator only measures rather than controls. Such a feed
    #: never carries a back-channel, which is why the pairing stops before it looks for one. It is
    #: the resolver's own constant rather than a second copy of the number.
    MEASURED_ONLY_WEIGHT: ClassVar[int] = FeedRequest.MONITORED_ONLY_WEIGHT

    def __init__(self, recorded: RecordedSystem) -> None:
        """Prepares the writer and pairs every aggregator's back-channels with its feeds.

        Args:
            recorded: The observation, whose component index and wiring snapshot are read.

        Raises:
            EnergySystemRecordingError: ``EF-R11`` when an aggregator's control outputs cannot be
                paired with the feeds they belong to.
        """
        self.recorded = recorded
        self.by_name = recorded.by_name()
        self.dispatch_of: Dict[Tuple[str, str], ObservedDispatch] = {}
        self.written_at_source: Set[ResolvedWire] = set()
        self._pair_back_channels()

    def items(self, observed: ObservedComponent) -> Tuple[AnyInputItem, ...]:
        """Builds the whole ``inputs`` list of one component.

        Args:
            observed: The component whose entry is being written.

        Returns:
            Its input items.

        Raises:
            EnergySystemRecordingError: ``EF-R1`` when a source port cannot be referenced by name.
        """
        feed_labels = set(observed.feed_labels())
        wires = [wire for wire in self.recorded.wires_into(observed.name) if wire not in self.written_at_source]
        static_wires = [wire for wire in wires if wire.target_input not in feed_labels]
        bare = self._bare_sources(observed, static_wires)
        transfers = self._bare_transfer_sources(observed, [wire for wire in wires if wire.target_input in feed_labels])
        static_sources = {wire.source_component for wire in static_wires}
        # A source whose feeds are the component's own transfers is written bare when its static wires are bare too,
        # or when it sends none: one bare item states both kinds of default connection.
        transfer_bare = [source for source in transfers if source in bare or source not in static_sources]
        items: List[AnyInputItem] = [DefaultInputs(source=source) for source in bare]
        items.extend(DefaultInputs(source=source) for source in transfer_bare if source not in bare)
        for wire in wires:
            if wire.source_component in transfer_bare:
                continue
            if wire.target_input in feed_labels:
                items.append(self._feed(observed, wire))
            elif wire.source_component not in bare:
                items.append(self._explicit(wire))
        return tuple(items)

    def _pair_back_channels(self) -> None:
        """Decides, once for the whole system, which feed each grown control output belongs to.

        Two matchings are needed, because the two ways a control signal can end up are different. An
        output another component reads names its consumer through the wiring, which supplies the input
        to write and the component that input sits on, and marks that wire as already described —
        writing it again at the consumer would make the aggregator create the port and then find it
        occupied. The consumer may be the participant itself, which settles the pairing outright, or
        another component, such as its L1 controller, which the format spells as
        ``dispatch.target_component`` and which is paired by the feed's weight (:meth:`_back_channel`).
        An output nobody reads names no consumer, so it is matched on the participant *class* it was
        created for, and on the weight when a class has more than one.

        Raises:
            EnergySystemRecordingError: ``EF-R11`` when neither matching settles which of several
                candidate outputs belongs to a feed.
        """
        for aggregator in self.recorded.components:
            if not aggregator.feeds:
                continue
            feed_labels = {entry.port_label for entry in aggregator.feeds}
            participants = frozenset(
                wire.source_component for wire in self.recorded.wires_into(aggregator.name) if wire.target_input in feed_labels
            )
            for wire in self.recorded.wires_into(aggregator.name):
                feed = next((entry for entry in aggregator.feeds if entry.port_label == wire.target_input), None)
                if feed is None:
                    continue
                dispatch = self._back_channel(aggregator, wire.source_component, feed.weight, participants)
                if dispatch is None:
                    continue
                self.dispatch_of[(aggregator.name, feed.port_label)] = dispatch
                if dispatch.consumer is not None and dispatch.target_input is not None:
                    self.written_at_source.add(
                        ResolvedWire(
                            target_component=dispatch.consumer,
                            target_input=dispatch.target_input,
                            source_component=aggregator.name,
                            source_output=dispatch.port_label,
                        )
                    )

    def _back_channel(
        self, aggregator: ObservedComponent, participant: str, weight: int, participants: AbstractSet[str]
    ) -> Optional[ObservedDispatch]:
        """Finds the control output one participant's feed carries, or reports that it has none.

        Three matchings are tried in order. An output the participant reads itself belongs to its feed outright. An
        output another component reads, such as the participant's L1 controller, is matched on the feed's weight,
        but only among outputs whose reader is no participant of this aggregator: an output a participant reads is
        that participant's, so a second participant at the same weight must not take it. For example, a heat pump
        and an electric heater both at weight 2, where the heat pump reads its output and the heater's is read by
        nobody, pair the heater's feed with its own unread output. An output nobody reads is matched last, on the
        participant's class and the weight.

        Args:
            aggregator: The aggregator, carrying its grown outputs.
            participant: Runtime name of the participant the feed comes from.
            weight: The feed's weight, used to tell two outputs of one class apart.
            participants: Runtime names of every component that feeds this aggregator.

        Returns:
            The back-channel, or ``None`` when this participant is one the aggregator only
            measures and no control output was created for it at all.

        Raises:
            EnergySystemRecordingError: ``EF-R11`` when several control outputs are candidates for
                one feed and the weight does not single one of them out.
        """
        # A feed at the measured-only weight carries no dispatch, even from a participant that reads one through
        # another of its feeds (a battery's charging limits beside its steered power).
        if weight == self.MEASURED_ONLY_WEIGHT:
            return None
        read = [entry for entry in aggregator.dispatches if entry.consumer == participant]
        if not read:
            read = [
                entry
                for entry in aggregator.dispatches
                if entry.consumer is not None and entry.consumer not in participants and entry.weight == weight
            ]
        if read:
            return self._narrowed(read, weight, aggregator, participant)
        producer = self.by_name.get(participant)
        participant_class = producer.class_name if producer is not None else None
        unread = [
            entry
            for entry in aggregator.dispatches
            if entry.consumer is None
            and entry.source_component_class in (None, participant_class)
        ]
        return self._narrowed(unread, weight, aggregator, participant)

    @classmethod
    def _narrowed(
        cls,
        candidates: Sequence[ObservedDispatch],
        weight: int,
        aggregator: ObservedComponent,
        participant: str,
    ) -> Optional[ObservedDispatch]:
        """Picks the one candidate of a class, using the weight to break a tie.

        A participant class an aggregator controls in two ways — space heating and hot water on one
        heat pump — has one output per way, and the feed's weight is what tells them apart. Where
        the weight does not single one out either, the recording is refused rather than resolved:
        a wrong pairing would wire a control signal to the wrong participant, and writing no
        back-channel at all would turn a controlled participant into a measured one, so both of the
        quiet answers change the system the twin describes.

        No candidate at all is a different case and stays silent. An aggregator that publishes
        nothing for a participant really does only measure it, whatever the feed's weight says, and
        that is a system the format expresses.

        Args:
            candidates: The outputs still in the running.
            weight: The feed's weight.
            aggregator: The aggregator, named in the refusal.
            participant: Runtime name of the participant, named in the refusal.

        Returns:
            The single match, or ``None`` when there is no candidate.

        Raises:
            EnergySystemRecordingError: ``EF-R11`` naming the aggregator, the participant, the
                candidate outputs and the weight, when more than one candidate remains or the
                weight filter removed all of several.
        """
        if len(candidates) <= 1:
            return candidates[0] if candidates else None
        matching = [entry for entry in candidates if entry.weight == weight]
        if len(matching) == 1:
            return matching[0]
        raise EnergySystemRecordingError(
            EnergySystemErrorId.RECORDED_DISPATCH_AMBIGUOUS,
            f"{aggregator.name}:{participant}",
            f"'{aggregator.name}' has {len(candidates)} control outputs that could belong to the "
            f"feed from '{participant}' — {[entry.port_label for entry in candidates]} — and the "
            f"feed's weight {weight} singles out {len(matching)} of them.",
            remedy=(
                "An arbitrary pairing would wire a control signal to the wrong participant, so "
                "the recording refuses rather than guess. Give the aggregator's feeds distinct "
                "weights, or record a setup in which each participant has one control output."
            ),
        )

    def _bare_sources(self, observed: ObservedComponent, wires: Sequence[ResolvedWire]) -> List[str]:
        """Names the sources whose wires are exactly this component's declared defaults for them.

        The comparison is over the ``(target input, source output)`` pairs, which is what a default
        connection declares and what a wire realises; a source contributing one wire more or one
        wire less than its declaration produces no bare item and every one of its wires is written
        out instead. Sources are answered in the order their first wire appears, so the list is
        deterministic without being sorted.

        Args:
            observed: The consuming component, carrying its declaration table.
            wires: The wires arriving at it that did not land on a grown aggregator port.

        Returns:
            The source names that may be written bare.
        """
        arriving: Dict[str, List[Tuple[str, str]]] = {}
        for wire in wires:
            arriving.setdefault(wire.source_component, []).append((wire.target_input, wire.source_output))
        bare: List[str] = []
        for source, pairs in arriving.items():
            producer = self.by_name.get(source)
            if producer is None:
                continue
            declared = observed.default_connections.get(producer.class_name)
            if declared and len(declared) == len(pairs) and set(declared) == set(pairs):
                bare.append(source)
        return bare

    def _bare_transfer_sources(self, observed: ObservedComponent, feed_wires: Sequence[ResolvedWire]) -> List[str]:
        """Names the sources whose feeds are exactly the transfers this physics component declares from them.

        The comparison is over the source outputs read: the feeds arriving from a source must read exactly the
        outputs :attr:`ObservedComponent.transfer_defaults` names for it, each at the monitored-only weight and
        without a back-channel. For example, a building's feed of ``SimpleHotWaterStorage.HeatToHeatedZoneInWatt``
        is written as the bare item ``SimpleHotWaterStorage``, which a file's loader expands to the same feed.
        Sources are answered in the order their first feed appears.

        Args:
            observed: The consuming component, carrying its transfers.
            feed_wires: The wires arriving at it that landed on a grown port.

        Returns:
            The source names whose feeds may be written as a bare item.
        """
        if not observed.transfer_defaults:
            return []
        arriving: Dict[str, List[str]] = {}
        plain: Dict[str, bool] = {}
        for wire in feed_wires:
            feed = next(entry for entry in observed.feeds if entry.port_label == wire.target_input)
            arriving.setdefault(wire.source_component, []).append(wire.source_output)
            plain[wire.source_component] = plain.get(wire.source_component, True) and (
                feed.weight == self.MEASURED_ONLY_WEIGHT and (observed.name, feed.port_label) not in self.dispatch_of
            )
        return [
            source
            for source, outputs in arriving.items()
            if plain[source] and sorted(outputs) == sorted(observed.transfer_defaults.get(source, ()))
        ]

    def _explicit(self, wire: ResolvedWire) -> ExplicitWire:
        """Writes one wire out in full, naming both of its ports.

        Args:
            wire: The wire to write.

        Returns:
            The explicit item.

        Raises:
            EnergySystemRecordingError: ``EF-R1`` when the source port is not a referenceable name.
        """
        output = RecordedNames.check_source_port(wire.source_component, wire.source_output, self.recorded.setup)
        return ExplicitWire(source=wire.source_component, input=wire.target_input, output=output)

    def _feed(self, observed: ObservedComponent, wire: ResolvedWire) -> AggregatorFeed:
        """Writes one participant of an aggregator, with its back-channel where it has one.

        The tags the aggregator recorded for the feed mix the participant's kind with the flow's
        semantics; the format keeps the two apart, so they are split by member type here. The port
        the aggregator grew is not written at all: the format derives it from the participant and
        the measured output, which is exactly the pair this item states. The back-channel's tags are
        not written either, for the same reason — they are derived from the matched channel plus the
        participant's own kind, and a written set would either repeat that or contradict it.

        Args:
            observed: The aggregator, carrying its feed bookkeeping.
            wire: The wire that fills the grown input.

        Returns:
            The feed item.

        Raises:
            EnergySystemRecordingError: ``EF-R1`` when the measured port is not referenceable.
        """
        feed = next(entry for entry in observed.feeds if entry.port_label == wire.target_input)
        output = RecordedNames.check_source_port(wire.source_component, wire.source_output, self.recorded.setup)
        component_type = next((tag for tag in feed.tags if isinstance(tag, lt.ComponentType)), None)
        dispatch = self.dispatch_of.get((observed.name, feed.port_label))
        return AggregatorFeed(
            source=wire.source_component,
            output=output,
            component_type=component_type.name if component_type is not None else None,
            tags=tuple(tag.name for tag in feed.tags if isinstance(tag, lt.InandOutputType)),
            weight=feed.weight,
            dispatch=None
            if dispatch is None
            else DispatchSpec(
                target_input=dispatch.target_input,
                target_component=(
                    dispatch.consumer if dispatch.consumer is not None and dispatch.consumer != wire.source_component else None
                ),
            ),
        )
