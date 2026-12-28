"""Observe and actuate: every observer's selection, run by the wiring on the constructed components (§4).

``assemblies_spec.md`` §4.1-§4.3 and the lean v1 of §13.1. HiSim has no bus: a meter and an energy
manager are dynamic components that declare in their constructor which outputs of which classes
they take, with which tags and at which weight (``add_dynamic_default_connections``); the
electricity meter instead takes every electricity port any component declares, by the port's role.
``observes: declared`` is what HiSim's ``connect_automatically`` makes of that declaration over the components
present; a list of selectors filters it. So the selection runs where the observer exists, in the
wiring planner, which plans the returned feeds like written ones; the realized record writes them
into the observer's inputs, and a re-run selects nothing.

**Candidates and order.** Every output of every other present component, in file order (site
entries, then the imports, each instance as written), that the observer declares a feed from, in
the order it declares them (``default_connections_for``: by the component's class, or, for the
electricity meter, by the electricity ports the component declares); an observer never matches its own
outputs, and a declared output the constructed source does not have (a heat pump built without its DHW side) is
no candidate. A selector that matches nothing is refused (``EF-7S``), as is an observer whose class declares no
feeds at all.

**Control** (§4.4, D11, D21, D27). An observer whose class declares a feed at a weight other than
the monitored-only weight (``FeedRequest.MONITORED_ONLY_WEIGHT``, 999) ranks it: a controller, the
energy manager. Its weights are the class's own (its ``DEFAULT_WEIGHTS``, which it declares its
feeds at); the k-th further participant — a source component — of one component type follows the
first in written order at ``default + k``, and every ranked feed of one participant shares its
offset. A feed declared without a component type counts under its source alone, at its declared
weight. A derived weight (``k > 0``) that reaches the base weight of another component type the
class ranks, or the monitored-only weight, is refused (``EF-7V``, D27): the two participants would
tie; the remedy is to pin the weight on a written feed. A ranked feed's dispatch is what the observed output states:
``controllable: {target_input: …}`` becomes ``dispatch.target_input``, and a ``target_component``
becomes the component that input is wired on; anything else becomes an empty dispatch. A ``target_input``
output is ranked by exactly one controller (none only with ``optional: true``); a ``via`` output whose
need is bound to a controller is ranked by that one (``EF-7U``).

The plan records each refusal as a :class:`~hisim.energy_system.errors.WiringRefusal` and goes on with the
next observer, so that a build shows every observer it cannot select for; the wiring hands the refusals
to the assembly rules (``hisim/energy_system/rules/assemblies.py``), which refuse them with the wiring's.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Tuple

from hisim.energy_system.channels import FeedRequest
from hisim.energy_system.errors import EnergySystemErrorId, EnergySystemRecordError, WiringRefusal
from hisim.energy_system.feed_resolution import DynamicConnectionResolver
from hisim.energy_system.imports_model import Selection
from hisim.energy_system.model import AggregatorFeed, ConsumingOutput, DispatchSpec


@dataclass
class Observer:
    """One component observing, with its selection and, once the wiring selected them, its feeds."""

    component: str
    selection: Selection
    owner: str
    #: The selected feeds; ``None`` until the selection plan ran on the constructed components.
    feeds: Optional[List[AggregatorFeed]] = None

    def to_document(self) -> Dict[str, Any]:
        """The observer as the import record writes it: its selection and every feed it selected.

        Raises:
            EnergySystemRecordError: ``EF-60`` for an observer whose feeds were never selected: the
                record of what it observes is written after the wiring, never before.
        """
        if self.feeds is None:
            raise EnergySystemRecordError(
                EnergySystemErrorId.RECORD_NOT_CONCRETE,
                f"metadata.imports.observers.{self.component}",
                f"the observer '{self.component}' ({self.owner}) is written before the wiring selected its feeds; "
                "the import record is serialized after the wiring.",
            )
        return {
            "observer": self.component,
            "owner": self.owner,
            "selection": self.selection.text(),
            "feeds": [
                f"{feed.source}.{feed.output} [{feed.component_type or '-'}; {', '.join(feed.tags)}] weight "
                f"{feed.weight}"
                + (f", dispatch {feed.dispatch.target_input or '{}'}" if feed.dispatch is not None else "")
                + (f" on {feed.dispatch.target_component}" if feed.dispatch is not None and feed.dispatch.target_component else "")
                for feed in self.feeds
            ],
        }


@dataclass(frozen=True)
class Controllable:
    """A provided output a controller may actuate (``controllable:``, §4.4).

    Attributes:
        component: The component whose output it is.
        output: The output.
        target_input: The input a controller actuates directly, or ``None`` for ``via``.
        target_component: The component with that input; ``None`` means the participant itself.
        via_partner: For ``via``, the component its need was bound to, or ``None``.
        optional: Whether a ``target_input`` output may stay without a controller.
        label: How a message names the port.
    """

    component: str
    output: str
    target_input: Optional[str]
    via_partner: Optional[str]
    optional: bool
    label: str
    target_component: Optional[str] = None


@dataclass
class SelectionPlan:
    """Every observer, controllable output and metered consuming output of one expanded system; the wiring calls it.

    A consuming output a carrier need names lands at its provider's meter as the feed the meter's
    class declares for it, written explicitly (D30, §5.1); the declaration exists only on the
    constructed meter, so the landing is planned here, beside the observers' selections, and the
    realized record writes it into the meter's inputs as it writes theirs.
    """

    observers: List[Observer] = field(default_factory=list)
    controllables: List[Controllable] = field(default_factory=list)
    #: The consuming outputs with a meter, in the order the carrier needs named them.
    landings: List[ConsumingOutput] = field(default_factory=list)

    def __bool__(self) -> bool:
        """Whether the wiring has anything to select or land."""
        return bool(self.observers or self.controllables or self.landings)

    @staticmethod
    def refusal(error_id: EnergySystemErrorId, component: str, problem: str) -> WiringRefusal:
        """One refusal, located at the observer, so the source map names where it came from."""
        return WiringRefusal(error_id, f"components.{component}", problem)

    def __call__(self, components: Mapping[str, Any]) -> Tuple[Dict[str, List[AggregatorFeed]], Tuple[WiringRefusal, ...]]:
        """Selects, ranks and checks every observer's feeds among the constructed components.

        An observer's candidates are the outputs in each constructed component's ``outputs`` that the
        observer's class declares a dynamic default connection from. They are read when this runs, after
        construction and before wiring: an output a component adds later, such as an aggregator's dispatch
        output created while its feeds are resolved, is no candidate. Every observer is selected for; one that
        cannot observe, or whose selection is refused, is recorded. The controllable outputs are checked only when
        no observer was refused, since a refused observer ranks nothing and every output it would rank would read as
        actuated by no controller.

        Args:
            components: Every constructed component by its name in the file, in file order.

        Returns:
            Each observer's feeds, in candidate order, then each meter's landed feeds, in the order
            the carrier needs named their outputs; and what was refused: ``EF-7S`` for an observer that cannot
            observe or a selector matching nothing, ``EF-7V`` for a derived weight that ties with another component
            type's, ``EF-7U`` for a controllable output actuated by none or two.
        """
        rankers: Dict[Tuple[str, str], List[str]] = {}
        selected: Dict[str, List[AggregatorFeed]] = {}
        refusals: List[WiringRefusal] = []
        for observer in self.observers:
            observer.feeds = selected[observer.component] = self._select(observer, components, refusals)
            for feed in observer.feeds:
                if feed.weight != FeedRequest.MONITORED_ONLY_WEIGHT:
                    rankers.setdefault((feed.source, feed.output or ""), []).append(observer.component)
        for item in self.controllables if not refusals else ():
            ranked_by = rankers.get((item.component, item.output), [])
            missing = item.target_input is not None and not ranked_by and not item.optional
            wrong = item.via_partner is not None and ranked_by != [item.via_partner]
            if len(ranked_by) > 1 or missing or wrong:
                refusals.append(
                    self.refusal(
                        EnergySystemErrorId.ACTUATION,
                        item.component,
                        f"the controllable output {item.component}.{item.output} ({item.label}) is ranked by "
                        f"{', '.join(ranked_by) or 'no controller'}"
                        + (f", but its need is bound to {item.via_partner}" if item.via_partner else "")
                        + "; a controllable output is actuated by exactly the one controller it binds (D21).",
                    )
                )
        for landing in self.landings:
            assert landing.meter is not None
            declared = DynamicConnectionResolver.declared_feeds_for(
                components[landing.meter], components[landing.consumer], landing.output
            )
            # An output its meter declares no feed or several feeds for lands nowhere; the wiring rule EF-7N refuses it,
            # as the rules EF-21 and EF-7M refuse an output its consumer lacks or that carries another carrier.
            if len(declared) != 1:
                continue
            request = DynamicConnectionResolver.feed_from_declaration(declared[0], landing.meter, landing.consumer)
            selected[request.consumer] = list(selected.get(request.consumer, [])) + [
                self.written(request, request.weight)
            ]
        return selected, tuple(refusals)

    @staticmethod
    def written(request: FeedRequest, weight: int, dispatch: Optional[DispatchSpec] = None) -> AggregatorFeed:
        """One feed request as the feed item a file writes: source, output, component type, tags, weight, dispatch.

        Example: the gas meter's declared feed for ``boiler-Boiler.EnergyDemandSh`` becomes
        ``{from: boiler-Boiler.EnergyDemandSh, tags: [GAS_CONSUMPTION_UNCONTROLLED], weight: 999}``.
        The weight and the dispatch are arguments because a ranked observer feed carries a derived
        weight and its dispatch, while a landed meter feed keeps the declared weight and has none.

        Args:
            request: The feed request, from a declaration of the aggregator's class (an observer's or the meter's).
            weight: The weight the written feed carries.
            dispatch: The dispatch of a ranked feed; ``None`` for a feed that is only measured.

        Returns:
            The feed item, as the realized file writes it.
        """
        return AggregatorFeed(
            source=request.source,
            output=request.output,
            component_type=request.component_type.name if request.component_type is not None else None,
            tags=tuple(tag.name for tag in request.flow_tags),
            weight=weight,
            dispatch=dispatch,
        )

    @staticmethod
    def _allows_empty_channel(target: Any, selector: Any) -> bool:
        """Whether ``selector`` names only flows of ``target`` channels declared ``allow_empty=True`` (D39)."""
        channels = DynamicConnectionResolver.channels_of(target)
        empty_flows = {
            tag.name for channel in channels if getattr(channel, "allow_empty", False) for tag in channel.tags
        }
        if selector is None:
            return bool(channels) and all(getattr(channel, "allow_empty", False) for channel in channels)
        return (
            not selector.component_type
            and not selector.output
            and bool(selector.flow)
            and all(flow in empty_flows for flow in selector.flow)
        )

    def _select(self, observer: Observer, components: Mapping[str, Any], refusals: List[WiringRefusal]) -> List[AggregatorFeed]:
        """One observer's feeds: its candidates, filtered by its selection, ranked; none when it is refused.

        Args:
            observer: The observer.
            components: Every constructed component by its name in the file.
            refusals: Where a refusal of the observer is recorded: ``EF-7S`` for an observer whose class declares no
                feeds, a selector that matches nothing (every such selector) or an empty selection, ``EF-7V`` from
                :meth:`_rank`.

        Returns:
            The feeds; empty when the observer is refused.
        """
        target = components[observer.component]
        declared = getattr(target, DynamicConnectionResolver.DEFAULT_FEEDS_ATTRIBUTE, None) or {}
        declares = getattr(target, "declares_default_connections", None)
        outputs = {name: {output.field_name for output in component.outputs} for name, component in components.items()}
        declarations = [item for items in declared.values() for item in items]
        candidates = []
        for name, component in components.items():
            if name == observer.component:
                continue
            for declaration in DynamicConnectionResolver.default_feeds_of(target, component):
                declarations.append(declaration)
                if declaration.source_component_field_name in outputs[name]:
                    candidates.append(
                        DynamicConnectionResolver.feed_from_declaration(declaration, observer.component, name)
                    )
        declares_feeds = declares() if callable(declares) else any(declared.values())
        if not declares_feeds and not candidates:
            refusals.append(
                self.refusal(
                    EnergySystemErrorId.OBSERVER_SELECTION,
                    observer.component,
                    f"'{observer.component}' ({type(target).__name__}) observes, but its class declares no dynamic "
                    "default connections, so it has nothing to select from.",
                )
            )
            return []
        listed = ", ".join(f"{feed.source}.{feed.output}" for feed in candidates) or "none"

        def matches(selector: Any, feed: Any) -> bool:
            kind = feed.component_type.name if feed.component_type is not None else None
            return bool(selector.matches(kind, tuple(tag.name for tag in feed.flow_tags), feed.output or ""))

        chosen = candidates
        if observer.selection.selectors is not None:
            unmatched = [
                selector
                for selector in observer.selection.selectors
                if not any(matches(selector, feed) for feed in candidates)
                and not self._allows_empty_channel(target, selector)
            ]
            for selector in unmatched:
                refusals.append(
                    self.refusal(
                        EnergySystemErrorId.OBSERVER_SELECTION,
                        observer.component,
                        f"the selector {selector.text()} of '{observer.component}' matches no output its class "
                        f"declares a feed from; candidates: {listed}.",
                    )
                )
            if unmatched:
                return []
            chosen = [feed for feed in candidates if any(matches(item, feed) for item in observer.selection.selectors)]
        if not chosen:
            empty_allowed = (
                self._allows_empty_channel(target, None)
                if observer.selection.selectors is None
                else all(self._allows_empty_channel(target, item) for item in observer.selection.selectors)
            )
            if empty_allowed:
                return []
            refusals.append(
                self.refusal(
                    EnergySystemErrorId.OBSERVER_SELECTION,
                    observer.component,
                    f"'{observer.component}' observes nothing: no present component has an output its class declares a "
                    "feed from.",
                )
            )
            return []
        return self._rank(observer, chosen, declarations, refusals)

    def _rank(
        self, observer: Observer, chosen: List[FeedRequest], declarations: List[Any], refusals: List[WiringRefusal]
    ) -> List[AggregatorFeed]:
        """The chosen feeds as the observer's feeds: each ranked one at its participant's weight, with its dispatch.

        The k-th further participant (source component) of one component type is ranked at
        ``default + k``; a feed without a component type counts under its source alone. A derived weight that
        reaches another component type's base weight or the monitored-only weight is recorded in ``refusals``
        (``EF-7V``, :meth:`collision`), every such feed. The bases are the class's static declarations merged
        with the declarations its hook returns for the present sources.
        """
        measured = FeedRequest.MONITORED_ONLY_WEIGHT
        #: Each weight the class declares a ranked feed at, to the component types declared at it.
        bases: Dict[int, List[str]] = {}
        for declaration in declarations:
            request = DynamicConnectionResolver.feed_from_declaration(declaration, observer.component, "")
            if request.weight != measured and request.component_type is not None:
                kinds = bases.setdefault(request.weight, [])
                if request.component_type.name not in kinds:
                    kinds.append(request.component_type.name)
        participants: Dict[Tuple[str, str], List[str]] = {}
        feeds: List[AggregatorFeed] = []
        for feed in chosen:
            component_type = feed.component_type.name if feed.component_type is not None else None
            weight, dispatch = feed.weight, None
            if weight != measured:
                kind = ("type", component_type) if component_type is not None else ("source", feed.source)
                ranked = participants.setdefault(kind, [])
                if feed.source not in ranked:
                    ranked.append(feed.source)
                offset = ranked.index(feed.source)
                weight += offset
                others = [item for item in bases.get(weight, []) if item != component_type]
                if (offset and others) or weight >= measured:
                    refusals.append(self.collision(observer, feed, offset, weight, others, chosen))
                controllable = next(
                    (
                        item
                        for item in self.controllables
                        if (item.component, item.output) == (feed.source, feed.output)
                    ),
                    None,
                )
                target_input = controllable.target_input if controllable is not None else None
                target_component = controllable.target_component if controllable is not None else None
                dispatch = DispatchSpec(target_input=target_input, target_component=target_component)
            feeds.append(self.written(feed, weight, dispatch))
        return feeds

    @staticmethod
    def collision(
        observer: Observer,
        feed: FeedRequest,
        offset: int,
        weight: int,
        others: List[str],
        chosen: List[FeedRequest],
    ) -> WiringRefusal:
        """The refusal of a derived weight that ties with another component type's base weight (``EF-7V``, D27).

        Example: an energy manager ranking a second battery at 6 + 1 = 7, the base weight its class declares for
        heat pumps, names the heat pumps present and tells the author to pin the battery's weight on a written feed.

        Args:
            observer: The observer that ranks the feed.
            feed: The feed whose derived weight collides.
            offset: The feed's participant index among those of its component type.
            weight: The derived weight.
            others: The other component types the class declares a feed at that weight for; empty for a weight at
                or above the monitored-only weight.
            chosen: Every feed the observer chose, to name the participants of the other types.

        Returns:
            The refusal.
        """
        kind = feed.component_type.name if feed.component_type is not None else feed.source
        if others:
            present = [
                item.source for item in chosen if item.component_type is not None and item.component_type.name in others
            ]
            reached = (
                f"the base weight of {', '.join(others)} ({', '.join(dict.fromkeys(present)) or 'none present'}): "
                "the two would tie"
            )
        else:
            reached = f"at or above the monitored-only weight {FeedRequest.MONITORED_ONLY_WEIGHT}, which is no rank"
        return SelectionPlan.refusal(
            EnergySystemErrorId.WEIGHT_COLLISION,
            observer.component,
            f"'{observer.component}' would rank {feed.source}.{feed.output}, participant {offset + 1} of {kind}, at "
            f"{feed.weight} + {offset} = {weight}, which is {reached}. Pin the weight on the feed: "
            f"write {feed.source}.{feed.output} with its weight among the inputs of '{observer.component}' and leave "
            "it out of the selection.",
        )
