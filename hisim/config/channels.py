"""What an aggregating component accepts, and what one accepted feed resolved to.

Most components are wired port to port: a named output of one goes into a named input of another.
An *aggregator* — an electricity meter, an energy management system — is different. It has no
input per participant; it has **channels**, described by sets of tags, and it grows one input per
participant it accepts, ranking them by a weight. Which channel a participant lands on decides how
the aggregator interprets its flow, so getting it wrong produces a plausible-looking but wrong
energy balance rather than a crash.

This module holds the two halves of that vocabulary a *component class* touches. A channel is a
class-level declaration, written in the component's own body next to its ports, exactly as a
preset is written in a configuration's body: it says which flows this aggregator understands, what
load type and unit they carry, and whether it sends a signal back. A resolved connection is the
other end of the same conversation — one participant, fully classified, handed back to the
aggregator so it can create the ports the participant needs — and it carries the derived port
names that end up in result files.

Beside the two sits the small predicate both of them and the port-to-port wire checks consult
about whether two load types or two units agree, :class:`PortTypeCompatibility`. It lives here
because the wire checks may import this layer while this layer may not import theirs, and putting
it anywhere else would mean writing the wildcard rule down twice.

Neither half knows anything about files. The pure selection rule that *picks* the most specific
channel for a tag set (:meth:`DynamicConnectionChannel.most_specific_matches`) and the
instance-carrier value object (:class:`ConfiguredCarrier`) live here too so both the declarative
matcher and imperative Python wiring share them without a reverse import. The decoding of the tag
names a document spells, the file-level application of matching and validation, and every check
that can reject a document live in :mod:`hisim.energy_system`, which imports this module rather
than the other way round. That direction is the whole point of putting the declarations here: an
aggregator declaring its channels, and a dynamic component creating the ports a resolved feed asks
for, must not drag the file format's reader — and its YAML and validation dependencies — into
every component import.

**Errors.** The three refusals raised here are defects of a *component class*, never of a file: a
channel with no tags, a channel that forbids dispatch and then names dispatch tags, and a lookup
of a channel key the class never declared. They are raised as :class:`ChannelDeclarationError`,
which is deliberately not part of the file-format error catalogue — no author can cause one, and
no message about a document could help. Everything a document *can* get wrong about channels is
decided by the matcher and reported with its own catalogue identifier.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, field
from typing import ClassVar, FrozenSet, Iterable, List, Optional, Protocol, Sequence, Tuple, Union

from hisim import loadtypes as lt
from hisim.config.names import NameSyntax


class ChannelEnergyPort(Protocol):
    """Structural view of an energy port declared on a dynamic connection channel.

    Keeps :mod:`hisim.config.channels` independent of :mod:`hisim.contracts.energy_ports`; every
    :class:`~hisim.contracts.energy_ports.EnergyPort` satisfies this protocol structurally.
    """

    @property
    def role(self) -> lt.EnergyRole:
        """Role of the port in the component's energy balance."""

    @property
    def carrier(self) -> lt.EnergyBalanceCarrier:
        """Energy carrier the port books."""


class FeedSourceComponent(Protocol):
    """Structural view of the participant component a resolved dynamic feed measures.

    Keeps :mod:`hisim.config.channels` independent of :mod:`hisim.component`; every
    :class:`~hisim.component.Component` satisfies this protocol structurally.
    """

    @property
    def component_name(self) -> str:
        """Runtime name of the participant component."""


class FeedSourcePort(Protocol):
    """Structural view of the participant output port a resolved dynamic feed reads.

    Exposes the port metadata consumers inspect during feed resolution and meter validation without
    importing :mod:`hisim.component`; every :class:`~hisim.component.ComponentOutput` satisfies
    this protocol structurally.
    """

    @property
    def component_name(self) -> str:
        """Runtime name of the owning component."""

    @property
    def field_name(self) -> str:
        """Name of the output port on the owning component."""

    @property
    def load_type(self) -> lt.LoadTypes:
        """Physical load type carried by the output port."""

    @property
    def unit(self) -> lt.Units:
        """Physical unit of the output port."""


class ChannelDeclarationError(Exception):
    """A component class declared a channel that cannot mean anything, or asked for one it has not.

    Separate from the energy-system file's error catalogue on purpose. Every condition raised
    through this class is a defect in a component's own class body — an empty tag set, a
    contradiction between a dispatch rule and its tags, a lookup of a key nothing declares, an output
    marked for a channel it does not fit — which no energy-system file can cause and no author can
    repair. A declaration is refused the moment the class is imported, so such a defect surfaces in
    the failing component's own test rather than in the first file that happens to name it; an
    output's marks are read when an aggregator looks for its participants.
    """


#: Either half of a dynamic connection's tag set: the participant's kind (a
#: :class:`~hisim.loadtypes.ComponentType`) or the semantics of the flow it carries (an
#: :class:`~hisim.loadtypes.InandOutputType`). The two live in separate fields of a written
#: feed and are recombined into one set for matching, which is what keeps the combined list
#: component-type-first by construction rather than by author discipline.
ConnectionTag = Union[lt.ComponentType, lt.InandOutputType]


class PortTypeCompatibility:
    """The one spelling of "these two port types agree", shared by every path that asks.

    Two places decide whether a load type or a unit on one end of a connection is compatible with
    the one on the other end: the port-to-port wire checks of :mod:`hisim.energy_system` and the
    channel matcher that classifies an aggregator feed. Both ask the same question, so both ask
    it here, and the two cannot drift apart into a wire that is legal by hand but refused as a
    feed — or the reverse.

    The answer is equality, widened by one wildcard per vocabulary. A port declared as the
    wildcard says "this carries whatever the other end carries", which is how HiSim expresses a
    generic signal — a control percentage, a state flag — that has no physical type of its own.
    A *channel* declared as the wildcard says the same thing for the same reason: a fuel meter is
    the case that needs it, because the boiler types its energy-demand outputs by carrier, so the
    same channel sees oil, pellets or wood chips depending on the household, and district heating
    feeds the same channel space-heating and hot-water energy in one system. Units get the same
    treatment, for symmetry rather than because an aggregator needs it.
    """

    #: Load types that are compatible with any counterpart, on a port and on a channel alike.
    WILDCARD_LOAD_TYPES: ClassVar[Tuple[lt.LoadTypes, ...]] = (lt.LoadTypes.ANY,)

    #: Units that are compatible with any counterpart, for the same reason.
    WILDCARD_UNITS: ClassVar[Tuple[lt.Units, ...]] = (lt.Units.ANY,)

    @classmethod
    def load_types_agree(cls, first: lt.LoadTypes, second: lt.LoadTypes) -> bool:
        """Reports whether two load types may sit on the two ends of one connection.

        The rule is deliberately symmetric: it does not matter which of the two is the port and
        which is the channel or the counterpart port, because a wildcard on either side means the
        other side decides. Two *differing concrete* values are the mismatch this predicate is
        written to catch.

        Args:
            first: One of the two load types.
            second: The other.

        Returns:
            ``True`` when the two are equal or either one is the wildcard.
        """
        return (
            first == second
            or first in cls.WILDCARD_LOAD_TYPES
            or second in cls.WILDCARD_LOAD_TYPES
        )

    @classmethod
    def units_agree(cls, first: lt.Units, second: lt.Units) -> bool:
        """Reports whether two units may sit on the two ends of one connection.

        Symmetric in the same way and for the same reason as :meth:`load_types_agree`, and kept
        separate from it only because the two vocabularies are separate enumerations with their
        own wildcard member.

        Args:
            first: One of the two units.
            second: The other.

        Returns:
            ``True`` when the two are equal or either one is the wildcard.
        """
        return first == second or first in cls.WILDCARD_UNITS or second in cls.WILDCARD_UNITS


@dataclass(frozen=True)
class ConfiguredCarrier:
    """The carrier an aggregator instance restricts a wildcard-load-type channel to.

    A class-level channel with ``LoadTypes.ANY`` cannot know which fuel or gas one meter instance was
    configured to price, so the instance returns this value object for its wildcard channels. Both
    declarative resolution and imperative wiring check feeds with :meth:`accepts` and render refusals
    with :meth:`refusal_reason`, keeping the acceptance rule and wording in one place across meters.
    """

    load_type: lt.LoadTypes
    config_field: str
    also_accepted: Tuple[lt.LoadTypes, ...] = ()

    def accepts(self, candidate: lt.LoadTypes) -> bool:
        """Return whether a feed carrying ``candidate`` fits this instance's configured carrier."""
        return PortTypeCompatibility.load_types_agree(candidate, self.load_type) or candidate in self.also_accepted

    def refusal_reason(self, candidate: lt.LoadTypes) -> str:
        """Explain why a feed carrying ``candidate`` is refused by this configured carrier."""
        return (
            f"carries '{candidate.name}', but this meter is configured to measure and price '{self.load_type.name}' "
            f"({self.config_field}); configure the meter for the carrier it meters, or feed it the matching source."
        )


@enum.unique
class DispatchRule(str, enum.Enum):
    """Whether a channel's participants may, must, or must not receive a dispatch signal.

    The rule belongs to the channel rather than to the feed because it is a property of what
    the aggregator does with the flow: an energy management system can never dispatch to a
    photovoltaic production feed, must be able to dispatch to a battery it controls, and may or
    may not dispatch to a generic controllable consumer. Declaring it turns "dispatch block
    missing on a controllable participant" into an error raised while the file is being read,
    instead of a runtime surprise in the middle of a simulated year.
    """

    FORBIDDEN = "forbidden"
    OPTIONAL = "optional"
    REQUIRED = "required"


@dataclass(frozen=True)
class DynamicConnectionChannel:
    """One entry of an aggregator's declared vocabulary of accepted flows.

    A channel says: flows tagged like this are something I understand; they carry this load
    type in this unit; and this is whether I send a signal back to them. The aggregator's own
    simulation code then queries its participants by the channel :attr:`key` instead of by a
    raw tag list, which makes the declaration the single source of truth for validation and for
    simulation alike, so the two cannot drift apart.

    The class is frozen because channels are class-level declarations shared by every instance
    of an aggregator. The constructor normalizes the tag collections to frozen sets so a
    declaration may be written with plain set or list literals.
    """

    #: The weight of a participant an aggregator only measures and never controls; every other
    #: weight is a rank. The one spelling of it: a component declaring a feed, the file format
    #: (``FeedRequest.MONITORED_ONLY_WEIGHT``) and the observers' selection all read this.
    MONITORED_ONLY_WEIGHT: ClassVar[int] = 999

    key: str
    tags: FrozenSet[ConnectionTag]
    load_type: lt.LoadTypes
    unit: lt.Units
    dispatch: DispatchRule
    dispatch_tags: FrozenSet[lt.InandOutputType] = field(default_factory=frozenset)
    #: The energy port every input this channel grows carries, or None for a channel whose inputs book nothing. A
    #: physics component that receives energy from its participants states it here, so that both ways of growing an
    #: input, the imperative add-API and a declarative file's feeds, give the input the same port. For example, the
    #: building's channel of the heat devices release into its heated zone carries
    #: ``EnergyPort(CONSUMPTION, ROOM_HEAT)``. A meter's channels carry none: a meter reads, it moves no energy.
    energy_port: Optional[ChannelEnergyPort] = None
    #: Whether an observer selecting this channel through ``observes:`` may legitimately match zero sources (0..N, D39).
    allow_empty: bool = False

    def __post_init__(self) -> None:
        """Freezes the tag collections and rejects a declaration that cannot mean anything.

        A channel with no tags would be a subset of every feed and therefore match everything,
        which makes the most-specific rule meaningless; a channel that forbids dispatch but
        names dispatch tags contradicts itself. Both are defects of the component class rather
        than of any file, so they are caught the moment the class is imported.

        Raises:
            ChannelDeclarationError: For a channel without tags, and for dispatch tags on a
                channel that forbids dispatch.
        """
        object.__setattr__(self, "tags", frozenset(self.tags))
        object.__setattr__(self, "dispatch_tags", frozenset(self.dispatch_tags))
        if not self.tags:
            raise ChannelDeclarationError(
                f"channel '{self.key}' declares no tags, so it would match every feed and make "
                "most-specific matching meaningless."
            )
        if self.dispatch is DispatchRule.FORBIDDEN and self.dispatch_tags:
            raise ChannelDeclarationError(
                f"channel '{self.key}' forbids dispatch but declares the dispatch tags "
                f"{sorted(tag.name for tag in self.dispatch_tags)}; drop the tags, or make the "
                "rule OPTIONAL or REQUIRED."
            )

    def accepts_load_type(self, load_type: lt.LoadTypes) -> bool:
        """Reports whether a participant's port may carry this load type into the channel.

        A channel naming a concrete load type accepts that one, and additionally any port that
        itself carries the wildcard — which mirrors exactly what a hand-written wire between the
        same two ports already allows. A channel naming the wildcard accepts every carrier,
        because the flows it aggregates are the same quantity under different names and the
        aggregator's own configuration, not the channel, decides which. The strictness that
        catches a temperature summed into an energy balance is therefore the one between two
        concrete, differing values.

        Args:
            load_type: Load type of the participant's output port.

        Returns:
            ``True`` when the two agree or either side is the wildcard.
        """
        return PortTypeCompatibility.load_types_agree(load_type, self.load_type)

    def accepts_unit(self, unit: lt.Units) -> bool:
        """Reports whether a participant's port may carry this unit into the channel.

        The unit is the half of the port description that stays strict in practice: a channel
        summing watt-hours means watt-hours whatever the carrier is, so the wildcard exists here
        for symmetry with the load type rather than because an aggregator needs it.

        Args:
            unit: Unit of the participant's output port.

        Returns:
            ``True`` when the two agree or either side is the wildcard.
        """
        return PortTypeCompatibility.units_agree(unit, self.unit)

    def matches(self, feed_tags: Iterable[ConnectionTag]) -> bool:
        """Reports whether this channel's tags are a subset of a feed's effective tags.

        Subset rather than equality is what allows a participant to carry extra descriptive
        tags that no channel consumes and that survive as metadata for postprocessing and for
        key-performance-indicator filtering.

        Args:
            feed_tags: The effective tags of one feed.

        Returns:
            ``True`` when every tag of this channel appears in the feed.
        """
        return self.tags.issubset(frozenset(feed_tags))

    @staticmethod
    def most_specific_matches(
        channels: Sequence["DynamicConnectionChannel"],
        feed_tags: Iterable[ConnectionTag],
    ) -> Tuple["DynamicConnectionChannel", ...]:
        """Return the most specific channels whose tags are all carried by ``feed_tags``.

        Every channel whose tag set is a subset of ``feed_tags`` is a candidate, and only the
        candidates with the largest tag set are returned. Both the declarative channel matcher
        and the imperative aggregator wiring call this method so channel selection is spelled
        once and cannot drift between the two build paths.

        Args:
            channels: The aggregator's declared channels.
            feed_tags: The effective tags of one feed.

        Returns:
            Empty when no channel matches; a 1-tuple for the unique winning channel; more than
            one entry when equally specific channels tie.
        """
        tag_set = frozenset(feed_tags)
        candidates = [channel for channel in channels if channel.matches(tag_set)]
        if not candidates:
            return ()
        widest = max(len(channel.tags) for channel in candidates)
        return tuple(channel for channel in candidates if len(channel.tags) == widest)

    def describe(self) -> str:
        """Builds the compact rendering of the channel that error messages list.

        Returns:
            A string such as ``'storage' (tags BATTERY, ELECTRICITY_CONSUMPTION_EMS_CONTROLLED)``.
        """
        listed = ", ".join(sorted(tag.name for tag in self.tags))
        return f"'{self.key}' (tags {listed})"


@dataclass(frozen=True)
class ResolvedDispatch:
    """The back-channel half of a resolved feed: the signal an aggregator sends a participant.

    A participant an aggregator merely measures needs no back-channel; one the aggregator
    controls does, because the aggregator has to publish the power it wants that participant to
    draw. The target input is optional on purpose: an energy management system ranks several
    participants whose dispatch output nothing reads back — it is recorded for postprocessing
    while the participant's controller receives its signal over an ordinary wire — and making
    the input optional expresses that without inventing a fake port.

    The tags are the fully resolved ones the created output will carry: the channel's dispatch
    tags plus the participant's own component type. The target component is optional: without
    it the back-channel feeds an input of the participant itself, with it an input of another
    component, such as the participant's L1 controller.
    """

    target_input: Optional[str]
    tags: Tuple[ConnectionTag, ...]
    target_component: Optional[str] = None


@dataclass(frozen=True)
class ResolvedDynamicConnection:
    """One fully classified feed, ready for an aggregator to create its ports from.

    Everything an aggregator needs is present and already checked: the participant and the port
    of it that is measured, the tags and the weight verbatim as the file declared them, the
    channel the tags selected — which supplies the load type and the unit — and the optional
    back-channel. The derived port names are properties rather than stored fields, so that they
    can never drift from the templates.

    Every port this record names is named by a template, without exception: a dispatch block's
    signal comes out of a port resolution creates for it, never out of one the aggregator brought
    along. An aggregator used to arrive at the wiring stage already publishing a control output
    per participant class it declares a default feed for, and a dispatch block then took that port
    over rather than grow a second one no tag-and-weight lookup could tell from the first; those
    constructor-published ports are gone (F-1), and a claim on a signal an aggregator somehow
    still publishes is refused by the dispatch planner instead.

    The participant's kind and the flow's semantics are stored in the two separate fields the
    file uses, and the combined :attr:`tags` list an aggregator stores on the created port is
    rebuilt from them as the component type followed by the flow tags. That makes the list
    component-type-first by construction, which is what the existing tag-based runtime lookups
    rely on, without any author having to remember the order.
    """

    #: Template for the aggregator input created per feed.
    AGGREGATOR_INPUT_TEMPLATE: ClassVar[str] = "{source_output}From{source_name}"

    #: Template for the dispatch output of a feed that names a target input.
    DISPATCH_OUTPUT_TEMPLATE: ClassVar[str] = "DispatchTo{source_name}_{target_input}"

    #: Template for the dispatch output of a feed without a target input, whose signal is
    #: recorded for postprocessing rather than read by another component.
    RECORDED_DISPATCH_OUTPUT_TEMPLATE: ClassVar[str] = "DispatchFor{source_name}_{source_output}"

    source_name: str
    source_component: FeedSourceComponent
    source_output: str
    source_port: FeedSourcePort
    target_name: str
    component_type: Optional[lt.ComponentType]
    flow_tags: Tuple[lt.InandOutputType, ...]
    weight: int
    channel: DynamicConnectionChannel
    origin: str
    dispatch: Optional[ResolvedDispatch] = None

    @property
    def tags(self) -> Tuple[ConnectionTag, ...]:
        """The combined tag list stored on the created port, component type first.

        Returns:
            The participant's component type, when it has one, followed by the flow tags.
        """
        combined: List[ConnectionTag] = []
        if self.component_type is not None:
            combined.append(self.component_type)
        combined.extend(self.flow_tags)
        return tuple(combined)

    @property
    def aggregator_input_name(self) -> str:
        """Name of the aggregator input this connection creates.

        Returns:
            The derived name, for example ``ElectricityOutputFromBoiler``.
        """
        return self.AGGREGATOR_INPUT_TEMPLATE.format(
            source_output=self.source_output, source_name=NameSyntax.port_name_part(self.source_name)
        )

    @property
    def dispatch_output_name(self) -> Optional[str]:
        """Name of the port this connection's control signal is published on.

        The port the signal comes out of and the port resolution creates are one and the same,
        so this is also what the aggregator and the port checks ask for when they ask which port
        they are responsible for bringing into existence. Two templates are in play: a dispatch
        block naming a target input produces ``DispatchTo{source}_{input}``; one without a target
        input — the recorded but unread signal — produces ``DispatchFor{source}_{output}``, which
        stays collision-free for the same reason the input names do.

        Returns:
            The output name, or ``None`` when there is no back-channel.
        """
        if self.dispatch is None:
            return None
        participant = NameSyntax.port_name_part(self.source_name)
        if self.dispatch.target_input is not None:
            return self.DISPATCH_OUTPUT_TEMPLATE.format(
                source_name=participant, target_input=self.dispatch.target_input
            )
        return self.RECORDED_DISPATCH_OUTPUT_TEMPLATE.format(source_name=participant, source_output=self.source_output)

    @staticmethod
    def order_key(weight: int, source_name: str, source_output: str) -> Tuple[int, str, str]:
        """The one definition of the order an aggregator's participants are handled in.

        Both build paths order participants by this tuple: feed resolution sorts a target's
        resolved connections through :meth:`sort_key`, and ``DynamicComponent`` orders the ports
        it hands out for summation through its ``_summation_sort_key``. The tuple is defined here,
        once, so that a change to the ordering — a tiebreaker, a normalisation — reaches both
        paths together instead of leaving one behind and re-opening the path-dependent summation
        of F-35.

        Args:
            weight: The participant's declared weight.
            source_name: The name of the participant component.
            source_output: The name of the participant's measured output.

        Returns:
            Weight, participant name and participant output, in that priority.
        """
        return (weight, source_name, source_output)

    def sort_key(self) -> Tuple[int, str, str]:
        """The deterministic ordering key of a target's connections.

        Returns:
            :meth:`order_key` over this connection's weight, participant name and output.
        """
        return self.order_key(self.weight, self.source_name, self.source_output)

    def describe(self) -> str:
        """Builds the one-line rendering error messages and the wire log name it by.

        Returns:
            A string such as ``'boiler.ElectricityOutput' -> 'meter' (weight 999)``.
        """
        return (
            f"'{self.source_name}.{self.source_output}' -> '{self.target_name}' "
            f"(weight {self.weight}, from {self.origin})"
        )


@dataclass(frozen=True)
class ResolvedDynamicWire:
    """One field-level wire that feed resolution asks the wiring stage to make.

    Resolution creates ports; it does not connect them, so that a wire born from a feed passes
    through the same port-existence, type-agreement and duplicate-feed checks as every wire an
    author wrote. This small record is the hand-over, which is why it carries names rather than
    component objects.
    """

    source_name: str
    source_output: str
    target_name: str
    target_input: str
    origin: str
