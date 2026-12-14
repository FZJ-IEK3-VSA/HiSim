"""Resolving an aggregator's feeds into the ports it creates and the wires that fill them.

An aggregating component grows its inputs from the participants a file hands it. This module
performs that growth: it classifies every feed against the aggregator's declared channels, asks
the aggregator to create one input per feed and one output per dispatch block, and reports the
field-level wires that have to be made afterwards. Creating the ports and connecting them are
deliberately two steps, so that a wire born from a feed passes through exactly the same final
checks as a wire an author wrote by hand.

The order is deterministic: a target's feeds are sorted by weight, then participant, then output,
so the resulting wires — and with them the column order of a result frame — depend only on what
the file says and never on the order its lines happen to be written in. The derived port names
the sorted feeds produce are defined on the resolved connection itself, next door in
:mod:`hisim.energy_system.resolution`.

Between the sorting and the creation sits one decision this module delegates rather than makes:
which port each dispatch block's control signal comes out of. An aggregator often already publishes
the signal a feed asks for, and growing a second one would leave it unable to tell the two apart, so
:mod:`hisim.energy_system.dispatch_signals` settles that per feed before any port is created.

The module reaches into components by duck typing over two well-known names — a ``CHANNELS``
class attribute and a ``resolve_dynamic_connections`` method — and imports no component module
at all, which is what keeps a component free to import the resolved-connection record without
closing an import cycle.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, AbstractSet, Any, ClassVar, Dict, List, Mapping, Optional, Sequence, Tuple, cast

from hisim import loadtypes as lt
from hisim.energy_system.aggregator_ports import AggregatorPortChecker
from hisim.energy_system.channel_matching import ChannelMatcher
from hisim.energy_system.channels import DynamicConnectionChannel, FeedRequest
from hisim.energy_system.dispatch_signals import DispatchSignalPlanner
from hisim.energy_system.errors import EnergySystemErrorId, WiringRefusal
from hisim.energy_system.resolution import (
    ResolvedDispatch,
    ResolvedDynamicConnection,
    ResolvedDynamicWire,
)

if TYPE_CHECKING:  # pragma: no cover - for type checking only, never imported at runtime
    from hisim.component import Component, ComponentOutput


class DynamicConnectionResolver:
    """Resolves the feeds of one energy system against the aggregators they are addressed at.

    One resolver serves one build. It is constructed with the system's components, is handed the
    feeds grouped by the aggregator they address, and returns the wires that have to be made.
    Along the way it records in :attr:`refusals` every wiring fault that concerns a feed — a target
    that is not an aggregator, a participant port that does not exist, a feed matching no channel,
    two feeds measuring the same port, a derived name colliding with an existing port — and an
    aggregator with any of them is left untouched and gets no wire; the wiring rules of the setup
    rules (``hisim/setup_rules/wiring.py``) refuse them, every one of a build at once. It also
    records which ports it created, so that a rule can refuse an explicit wire reaching into one of
    them.

    Aggregator capability is discovered by duck typing over two well-known names rather than by
    a type test: a component that declares channels and implements the resolution hook is an
    aggregator, whatever it inherits from.
    """

    #: Class attribute through which a component publishes its channels. A component without it
    #: accepts no feeds at all.
    CHANNELS_ATTRIBUTE: ClassVar[str] = "CHANNELS"

    #: Attribute holding a dynamic component's declared default feeds, keyed by the class name
    #: of the participant. It is filled by the component's own constructor.
    DEFAULT_FEEDS_ATTRIBUTE: ClassVar[str] = "dynamic_default_connections"

    #: Method of a dynamic component that states its default feeds from one participant of the system; it reads
    #: the registry above, or, for a component that reads ports by role, the participant's declared ports.
    DEFAULT_FEEDS_HOOK: ClassVar[str] = "default_connections_for"

    #: Method a component implements to create the ports of its resolved feeds.
    RESOLUTION_HOOK: ClassVar[str] = "resolve_dynamic_connections"

    def __init__(self, components_by_name: Mapping[str, "Component"]) -> None:
        """Prepares a resolver for one system's already constructed components.

        Args:
            components_by_name: Every component of the system, keyed by its name in the file.
                The resolver reads participants and targets from here and never adds to it.
        """
        self.components_by_name: Dict[str, "Component"] = dict(components_by_name)
        self.resolved_by_target: Dict[str, List[ResolvedDynamicConnection]] = {}
        self.created_ports: Dict[str, List[str]] = {}
        self.refusals: List[WiringRefusal] = []

    @classmethod
    def channels_of(cls, component: Any) -> Tuple[DynamicConnectionChannel, ...]:
        """Reads a component's declared channels, if it declares any.

        Args:
            component: The component addressed as an aggregator.

        Returns:
            The declared channels, or an empty tuple when the component declares none.
        """
        return tuple(getattr(component, cls.CHANNELS_ATTRIBUTE, ()) or ())

    @classmethod
    def is_aggregator(cls, component: Any) -> bool:
        """Whether a component can accept feeds at all.

        Args:
            component: The component to test.

        Returns:
            ``True`` when it declares channels and implements the resolution hook.
        """
        return bool(cls.channels_of(component)) and callable(
            getattr(component, cls.RESOLUTION_HOOK, None)
        )

    @classmethod
    def default_feeds_of(cls, target: Any, source: Any) -> Tuple[Any, ...]:
        """Reads an aggregator's declared default feeds from one participant of the system.

        The aggregator says what it reads of the participant (``default_connections_for``): usually the
        declarations for the participant's class, exactly like the static default connection registry it
        parallels, and for the electricity meter every electricity port the participant declares. It returns
        several because one bare item can legitimately expand into more than one feed — an energy management
        system declares a space-heating and a hot-water feed for the same heat pump class. A target without that
        method is read through its registry by class name.

        Args:
            target: The aggregator the bare item is addressed at.
            source: The participant, a constructed component.

        Returns:
            The declarations, in declaration order, or an empty tuple.
        """
        reader = getattr(target, cls.DEFAULT_FEEDS_HOOK, None)
        if callable(reader):
            return tuple(reader(source))
        declared = getattr(target, cls.DEFAULT_FEEDS_ATTRIBUTE, None)
        if not isinstance(declared, Mapping):
            return ()
        return tuple(declared.get(source.get_classname(), ()) or ())

    @classmethod
    def declared_feeds_for(cls, target: Any, source: Any, output: str) -> Tuple[Any, ...]:
        """Reads the default feeds an aggregator declares from one participant for one of its outputs.

        Example: a gas meter declares one feed for ``GenericBoiler.EnergyDemandSh``, so the boiler's
        output gives that one declaration; an output it declares nothing for gives ``()``. A carrier
        need's consuming output lands at its meter as the one declaration this returns, and the wiring
        rule ``EF-7N`` refuses an output with none or several.

        Args:
            target: The aggregator, a constructed component.
            source: The participant, a constructed component.
            output: The participant's output.

        Returns:
            The declarations for that output, in declaration order.
        """
        return tuple(
            declaration for declaration in cls.default_feeds_of(target, source) if declaration.source_component_field_name == output
        )

    @classmethod
    def feed_from_declaration(
        cls, declaration: Any, consumer: str, source: str
    ) -> FeedRequest:
        """Turns one declared default feed into the same request a written feed produces.

        Expanding a declaration into a real feed request rather than into some private shortcut
        is what guarantees that a bare item and the feed an author would have written by hand
        behave identically: from here on, channel matching, dispatch validation and the naming
        templates cannot tell the two apart.

        The declaration keeps the participant's kind and the flow's semantics in one tag list,
        so they are split back apart here by member type.

        Args:
            declaration: The component's own default-feed record.
            consumer: Name of the aggregator in the file.
            source: Name of the participant in the file.

        Returns:
            The equivalent feed request.
        """
        tags = list(getattr(declaration, "source_tags", ()) or ())
        component_type = next((tag for tag in tags if isinstance(tag, lt.ComponentType)), None)
        flow_tags = tuple(tag for tag in tags if isinstance(tag, lt.InandOutputType))
        return FeedRequest(
            consumer=consumer,
            source=source,
            output=declaration.source_component_field_name,
            component_type=component_type,
            flow_tags=flow_tags,
            weight=declaration.source_weight,
            origin=f"the declared default feed of '{consumer}' for class "
            f"'{declaration.source_class_name}'",
        )

    def expand_default_item(self, consumer: str, source: str) -> List[FeedRequest]:
        """Expands a bare input item addressed at an aggregator into its declared feeds.

        Args:
            consumer: Name of the aggregator.
            source: Name of the participant the bare item names.

        Returns:
            One feed request per declaration, in declaration order.
        """
        target = self.components_by_name[consumer]
        participant = self.components_by_name[source]
        return [
            self.feed_from_declaration(declaration, consumer, source)
            for declaration in self.default_feeds_of(target, participant)
        ]

    def resolve_all(
        self,
        feeds_by_target: Mapping[str, Sequence[FeedRequest]],
        commands: AbstractSet[Tuple[str, str]] = frozenset(),
    ) -> List[ResolvedDynamicWire]:
        """Resolves every aggregator's feeds and returns the wires that have to be made.

        Targets are processed in sorted name order and their feeds in the deterministic order
        described in the module docstring, so the resulting wire list depends only on the
        system's content. An aggregator whose feeds were refused contributes no wire; its
        refusals are in :attr:`refusals`.

        Args:
            feeds_by_target: The feeds of the system, grouped by the aggregator addressed.
            commands: The ``(source, target)`` name pairs of every wire the file writes or expands from a
                default, which tell whether a dispatch's target component commands the feed's participant.

        Returns:
            The forward and dispatch wires of every resolved feed, target by target.
        """
        wires: List[ResolvedDynamicWire] = []
        for target_name in sorted(feeds_by_target):
            resolved = self.resolve_target(target_name, feeds_by_target[target_name], commands)
            wires.extend(self.wires_for(resolved))
        return wires

    def resolve_target(
        self,
        target_name: str,
        feeds: Sequence[FeedRequest],
        commands: AbstractSet[Tuple[str, str]] = frozenset(),
    ) -> List[ResolvedDynamicConnection]:
        """Resolves the feeds addressed at one aggregator and creates its ports.

        Every feed is checked, and then the batch, before anything is created: a refusal of any
        of them is recorded in :attr:`refusals` and the aggregator is left untouched, with no port
        created and no connection returned. A component's resolution hook may refuse the batch it
        is handed by raising a ``ValueError``. That is the escape hatch for an instance-level
        condition only the component itself can decide — the fuel and gas meters cross-check the
        carrier of every feed against the one their configuration prices, which no class-level
        channel declaration could express. Such a refusal is recorded as the located refusal the
        rest of the catalogue uses (``EF-30``), so the author reads it in the terms of the file
        they wrote rather than as a traceback out of a component.

        Args:
            target_name: Name of the aggregator in the file.
            feeds: The feeds addressed at it.
            commands: See :meth:`resolve_all`.

        Returns:
            The resolved connections in deterministic order; empty when a refusal was recorded.
        """
        target = self.components_by_name[target_name]
        if not self.is_aggregator(target):
            self.refusals.append(self._not_an_aggregator(target_name, target, len(feeds)))
            return []
        channels = self.channels_of(target)
        found: List[WiringRefusal] = []
        resolved = [
            connection
            for connection in (self._resolve_feed(target_name, target, channels, feed, found) for feed in feeds)
            if connection is not None
        ]
        found.extend(refusal for refusal in (self._dispatch_target_refusal(feed, commands) for feed in feeds) if refusal is not None)
        AggregatorPortChecker.check_participant_ports_are_unique(target_name, resolved, found)
        resolved.sort(key=lambda connection: connection.sort_key())
        DispatchSignalPlanner(target_name, target).check(resolved, found)
        created = AggregatorPortChecker.check_port_names_are_free(target_name, target, resolved, found)
        if found:
            self.refusals.extend(found)
            return []
        try:
            getattr(target, self.RESOLUTION_HOOK)(list(resolved))
        except ValueError as error:
            self.refusals.append(
                WiringRefusal(EnergySystemErrorId.PORT_TYPE_MISMATCH, f"components.{target_name}.inputs", str(error), cause=error)
            )
            return []
        AggregatorPortChecker.check_ports_were_created(target_name, target, resolved, found)
        if found:
            self.refusals.extend(found)
            return []
        self.resolved_by_target[target_name] = resolved
        self.created_ports.setdefault(target_name, []).extend(created)
        return resolved

    @classmethod
    def wires_for(
        cls, resolved: Sequence[ResolvedDynamicConnection]
    ) -> List[ResolvedDynamicWire]:
        """Builds the forward and back wires of one aggregator's resolved connections.

        Every connection contributes the forward wire from the participant's measured output
        into the created aggregator input. A dispatch block naming a target input contributes
        the back wire as well; one without a target input contributes no wire, because its
        output is read by postprocessing rather than by another component. The back wire feeds
        the participant itself unless the dispatch names a target component, such as the L1
        controller of a device the aggregator measures.

        Args:
            resolved: The resolved connections of one aggregator, in deterministic order.

        Returns:
            The wires, forward before back per connection.
        """
        wires: List[ResolvedDynamicWire] = []
        for connection in resolved:
            wires.append(
                ResolvedDynamicWire(
                    source_name=connection.source_name,
                    source_output=connection.source_output,
                    target_name=connection.target_name,
                    target_input=connection.aggregator_input_name,
                    origin=connection.origin,
                )
            )
            dispatch_name = connection.dispatch_output_name
            if connection.dispatch is None or connection.dispatch.target_input is None:
                continue
            assert dispatch_name is not None  # nosec - a dispatch block always derives a name
            wires.append(
                ResolvedDynamicWire(
                    source_name=connection.target_name,
                    source_output=dispatch_name,
                    target_name=connection.dispatch.target_component or connection.source_name,
                    target_input=connection.dispatch.target_input,
                    origin=connection.origin,
                )
            )
        return wires

    @staticmethod
    def _not_an_aggregator(target_name: str, target: Any, feed_count: int) -> WiringRefusal:
        """Builds the refusal of feeds addressed at a component that is not an aggregator.

        A component with no channel declaration cannot classify a single participant, so
        addressing a feed at it is the same authoring mistake as addressing one at a component
        that never implements the resolution hook, and it produces the same refusal rather than a
        confusing "no matching channel" message.

        Args:
            target_name: Name of the target in the file.
            target: The target component.
            feed_count: How many feeds are addressed at it, for the message.

        Returns:
            ``EF-27`` naming the target and its class.
        """
        return WiringRefusal(
            EnergySystemErrorId.NOT_AN_AGGREGATOR,
            f"components.{target_name}.inputs",
            f"'{target_name}' ({target.get_full_classname()}) is not an aggregator — it "
            f"declares no dynamic-connection channels — so the {feed_count} feed(s) "
            "addressed at it cannot be applied.",
            remedy=(
                "Wire these participants with explicit '{input, from}' items, or address "
                "them at a component that aggregates."
            ),
        )

    def _dispatch_target_refusal(self, feed: FeedRequest, commands: AbstractSet[Tuple[str, str]]) -> Optional[WiringRefusal]:
        """Refuses a ``dispatch.target_component`` that is not in the file or does not command the feed's participant.

        A dispatch may wire its control signal into another component than the participant it ranks, such as the
        battery's L1 controller beside the battery the feed measures. The name is the author's, so two mistakes
        build otherwise: a name the file does not declare, and a swap in a file with two batteries, where each
        controller would read the offer meant for the other battery while the manager books the power of the one it
        ranked. A target commands the participant when the file wires one of its outputs into the participant;
        the participant itself is always its own target. For example, the feed ``Battery.AcBatteryPowerUsed`` with
        ``target_component: BatteryController`` passes when the battery's inputs read ``BatteryController``.

        Args:
            feed: The feed to check.
            commands: The ``(source, target)`` name pairs of the file's written and default wires.

        Returns:
            ``EF-29`` naming the feed and the target, or ``None`` when the feed names no target component or the
            target commands its participant.
        """
        target = feed.dispatch_target_component
        if target is None or target == feed.source:
            return None
        if target not in self.components_by_name:
            return WiringRefusal(
                EnergySystemErrorId.DISPATCH_RULE_VIOLATED,
                feed.location,
                f"the {feed.describe()} sends its control signal to '{target}', which is not a component of this energy system.",
                alternatives=tuple(sorted(self.components_by_name)),
                alternatives_label="components",
                offending_value=target,
                remedy="Name the component that commands the participant, such as its L1 controller.",
            )
        if (target, feed.source) not in commands:
            commanding = tuple(sorted(source for source, consumer in commands if consumer == feed.source))
            return WiringRefusal(
                EnergySystemErrorId.DISPATCH_RULE_VIOLATED,
                feed.location,
                f"the {feed.describe()} sends its control signal to '{target}', which commands no input of "
                f"'{feed.source}': none of its outputs is wired into the participant the feed measures.",
                alternatives=commanding,
                alternatives_label="components wired into the participant",
                offending_value=target,
                remedy="Name the component whose output the participant reads, or wire that component into the participant.",
            )
        return None

    def _resolve_feed(
        self,
        target_name: str,
        target: Any,
        channels: Tuple[DynamicConnectionChannel, ...],
        feed: FeedRequest,
        refusals: List[WiringRefusal],
    ) -> Optional[ResolvedDynamicConnection]:
        """Classifies and checks one feed against the target's channels.

        Args:
            target_name: Name of the aggregator in the file.
            target: The aggregator component.
            channels: Its declared channels.
            feed: The feed to resolve.
            refusals: Where every fault of the feed is recorded: ``EF-21`` if the participant
                does not declare the named output, plus any channel or dispatch violation.

        Returns:
            The resolved connection, with its channel, tags, weight and dispatch settled, or
            ``None`` when the feed was refused.
        """
        source = self.components_by_name[feed.source]
        source_output = self.output_name_of(target, source, feed)
        if source_output is None:
            refusals.append(self._underivable_output(target, source, feed))
            return None
        port = self._find_output(source, source_output)
        if port is None:
            refusals.append(
                WiringRefusal(
                    EnergySystemErrorId.UNKNOWN_OUTPUT_PORT,
                    feed.location,
                    f"the {feed.describe()} names the output '{source_output}', which "
                    f"'{feed.source}' ({source.get_full_classname()}) does not declare.",
                    alternatives=tuple(existing.field_name for existing in source.outputs),
                    alternatives_label="outputs",
                    offending_value=source_output,
                )
            )
            return None
        description = f"'{target_name}' ({target.get_full_classname()})"
        channel = ChannelMatcher.match_and_validate(
            feed=feed,
            channels=channels,
            target=description,
            refusals=refusals,
            source_load_type=port.load_type,
            source_unit=port.unit,
        )
        if channel is None:
            return None
        dispatch: Optional[ResolvedDispatch] = None
        if feed.has_dispatch:
            dispatch = ResolvedDispatch(
                target_input=feed.dispatch_target_input,
                tags=ChannelMatcher.resolved_dispatch_tags(feed, channel),
                target_component=feed.dispatch_target_component,
            )
        return ResolvedDynamicConnection(
            source_name=feed.source,
            source_component=source,
            source_output=source_output,
            source_port=port,
            target_name=target_name,
            component_type=feed.component_type,
            flow_tags=feed.flow_tags,
            weight=feed.weight,
            channel=channel,
            origin=feed.origin or feed.describe(),
            dispatch=dispatch,
        )

    @classmethod
    def output_name_of(cls, target: Any, source: Any, feed: FeedRequest) -> Optional[str]:
        """Determines which participant output a feed measures: its own, else its aggregator's one declaration.

        A feed may omit the dotted half of its ``from`` when the aggregator's declared default
        for the participant's class already names the port unambiguously. Example: a feed
        ``from: battery`` into an energy management system that declares one feed for the
        battery's class measures the output that declaration names; with two declarations, or
        none, the output is undecidable and the result is ``None``.

        Args:
            target: The aggregator component.
            source: The participant component.
            feed: The feed whose participant port is wanted.

        Returns:
            The name of the participant output, or ``None`` when it cannot be derived.
        """
        if feed.output is not None:
            return feed.output
        declarations = cls.default_feeds_of(target, source)
        if len(declarations) == 1:
            return str(declarations[0].source_component_field_name)
        return None

    def _underivable_output(self, target: Any, source: Any, feed: FeedRequest) -> WiringRefusal:
        """Builds the refusal of a feed whose participant output cannot be derived, naming the candidates.

        Args:
            target: The aggregator component.
            source: The participant component.
            feed: The feed that names no output.

        Returns:
            ``EF-21`` listing the outputs the aggregator declares feeds for.
        """
        declarations = self.default_feeds_of(target, source)
        return WiringRefusal(
            EnergySystemErrorId.UNKNOWN_OUTPUT_PORT,
            feed.location,
            f"the {feed.describe()} names no output of '{feed.source}', and the aggregator "
            f"'{feed.consumer}' declares {len(declarations)} default feeds for the class "
            f"'{source.get_classname()}', so which port is meant is undecidable.",
            alternatives=tuple(str(declaration.source_component_field_name) for declaration in declarations),
            alternatives_label="outputs",
            remedy=(
                "Write the port as the dotted half of 'from', as in "
                f"'from: {feed.source}.<Output>'."
            ),
        )

    @classmethod
    def _find_output(cls, component: Any, field_name: str) -> Optional["ComponentOutput"]:
        """Looks one component output up by its port name.

        Args:
            component: The component to search.
            field_name: The port name as written in the file or in a declaration.

        Returns:
            The matching output, or ``None``.
        """
        for output in component.outputs:
            if output.field_name == field_name:
                return cast("ComponentOutput", output)
        return None
