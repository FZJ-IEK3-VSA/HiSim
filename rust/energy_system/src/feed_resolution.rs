//! `hisim/energy_system/feed_resolution.py`: resolving an aggregator's feeds into the ports it creates and the
//! wires that fill them.
//!
//! Feeds are grouped by the aggregator they address; the targets are resolved in sorted name order and each
//! target's feeds sorted by `(weight, participant, output)` before anything is grown. Every feed is checked and
//! then the batch, and only then does the aggregator create one input per feed and one output per dispatch block.
//! A refusal of any of them is recorded in [`DynamicConnectionResolver::refusals`] and leaves the aggregator
//! untouched; the rest of the system is still planned.

use std::collections::BTreeMap;

use hisim_component::Refusal;

use crate::aggregator_ports::AggregatorPortChecker;
use crate::channel_matching::{ChannelMatchRequest, ChannelMatcher, SourcePortTypes};
use crate::channels::FeedRequest;
use crate::config_channels::{
    DynamicConnectionChannel, ResolvedDispatch, ResolvedDynamicConnection, ResolvedDynamicWire,
};
use crate::constructed_system::{ComponentProxy, Components, DeclaredFeed};
use crate::dispatch_signals::DispatchSignalPlanner;
use crate::dynamic_component;
use crate::energy_system_errors::{EnergySystemErrorId, WiringRefusal};

/// `_resolve_feed`'s arguments, gathered into one named value so the resolver keeps Python's names together.
struct ResolveFeedContext<'a> {
    /// The aggregator's name in the file.
    target_name: &'a str,
    /// The aggregator's dotted class path, quoted in a refusal.
    target_full_class: &'a str,
    /// The aggregator's declared channels.
    channels: &'a [DynamicConnectionChannel],
    /// The feed being resolved.
    feed: &'a FeedRequest,
    /// Every constructed component, by its name in the file.
    components: &'a Components,
}

/// `DynamicConnectionResolver`: resolves the feeds of one system against the aggregators they are addressed at.
#[derive(Debug, Default)]
pub struct DynamicConnectionResolver {
    /// `resolved_by_target`: the resolved feeds per aggregator, in the deterministic order they were applied in.
    pub resolved_by_target: BTreeMap<String, Vec<ResolvedDynamicConnection>>,
    /// `created_ports`: the input and dispatch output names resolution created, per aggregator, in that order.
    pub created_ports: BTreeMap<String, Vec<String>>,
    /// `refusals`: every wiring fault of a feed or an aggregator's batch, in the order it was found.
    pub refusals: Vec<WiringRefusal>,
}

impl DynamicConnectionResolver {
    /// `DynamicConnectionResolver.__init__`: one resolver serves one system's components.
    pub fn new() -> Self {
        Self::default()
    }

    /// `default_feeds_of`: the default feeds an aggregator declares from one participant, in declaration order.
    pub fn default_feeds_of(target: &ComponentProxy, source: &ComponentProxy) -> Vec<DeclaredFeed> {
        target.default_connections_for(source)
    }

    /// `declared_feeds_for`: the default feeds an aggregator declares from one participant for one output.
    pub fn declared_feeds_for(target: &ComponentProxy, source: &ComponentProxy, output: &str) -> Vec<DeclaredFeed> {
        Self::default_feeds_of(target, source)
            .into_iter()
            .filter(|declaration| declaration.source_component_field_name == output)
            .collect()
    }

    /// `feed_from_declaration`: turn one declared default feed into the same request a written feed produces.
    pub fn feed_from_declaration(declaration: &DeclaredFeed, consumer: &str, source: &str) -> FeedRequest {
        let component_type = declaration.source_tags.iter().find(|tag| tag.is_component_type()).cloned();
        let flow_tags = declaration.source_tags.iter().filter(|tag| !tag.is_component_type()).cloned().collect();
        FeedRequest {
            consumer: consumer.to_string(),
            source: source.to_string(),
            output: Some(declaration.source_component_field_name.clone()),
            component_type,
            flow_tags,
            weight: declaration.source_weight,
            dispatch_target_input: None,
            dispatch_tags: None,
            has_dispatch: false,
            origin: format!("the declared default feed of '{consumer}' for class '{}'", declaration.source_class_name),
        }
    }

    /// `expand_default_item`: one feed request per declaration of a bare item addressed at an aggregator.
    ///
    /// # Errors
    /// A `ValueError` refusal if the consumer or the participant is no component of the system.
    pub fn expand_default_item(
        components: &Components,
        consumer: &str,
        source: &str,
    ) -> Result<Vec<FeedRequest>, Refusal> {
        let target = components.get(consumer)?;
        let participant = components.get(source)?;
        Ok(Self::default_feeds_of(target, participant)
            .iter()
            .map(|declaration| Self::feed_from_declaration(declaration, consumer, source))
            .collect())
    }

    /// `resolve_all`: resolve every aggregator's feeds in sorted name order and return their wires, target by target.
    ///
    /// # Errors
    /// A `ValueError` refusal if a feed names no component of the system.
    pub fn resolve_all(
        &mut self,
        feeds_by_target: &[(String, Vec<FeedRequest>)],
        components: &mut Components,
    ) -> Result<Vec<ResolvedDynamicWire>, Refusal> {
        let mut ordered: Vec<&(String, Vec<FeedRequest>)> = feeds_by_target.iter().collect();
        ordered.sort_by(|left, right| left.0.cmp(&right.0));
        let mut wires = Vec::new();
        for (target_name, feeds) in ordered {
            let resolved = self.resolve_target(target_name, feeds, components)?;
            wires.extend(Self::wires_for(&resolved));
        }
        Ok(wires)
    }

    /// `resolve_target`: resolve one aggregator's feeds, record every refusal of the batch and grow its ports.
    ///
    /// # Errors
    /// A `ValueError` refusal if a feed names no component of the system.
    pub fn resolve_target(
        &mut self,
        target_name: &str,
        feeds: &[FeedRequest],
        components: &mut Components,
    ) -> Result<Vec<ResolvedDynamicConnection>, Refusal> {
        let (is_aggregator, channels, published, full_class_name) = {
            let target = components.get(target_name)?;
            (
                target.is_aggregator(),
                target.channels.clone(),
                target.my_component_outputs.clone(),
                target.full_class_name.clone(),
            )
        };
        if !is_aggregator {
            self.refusals.push(Self::not_an_aggregator(target_name, &full_class_name, feeds.len()));
            return Ok(Vec::new());
        }
        let mut found = Vec::new();
        let mut resolved = Vec::with_capacity(feeds.len());
        for feed in feeds {
            let context = ResolveFeedContext {
                target_name,
                target_full_class: &full_class_name,
                channels: &channels,
                feed,
                components,
            };
            if let Some(connection) = self.resolve_feed(&context, &mut found)? {
                resolved.push(connection);
            }
        }
        AggregatorPortChecker::check_participant_ports_are_unique(target_name, &resolved, &mut found);
        resolved.sort_by_key(ResolvedDynamicConnection::sort_key);
        DispatchSignalPlanner::new(target_name, &published).check(&resolved, &mut found);
        let created = {
            let target = components.get(target_name)?;
            AggregatorPortChecker::check_port_names_are_free(target_name, target, &resolved, &mut found)
        };
        if !found.is_empty() {
            self.refusals.extend(found);
            return Ok(Vec::new());
        }
        if let Err(error) = dynamic_component::resolve_dynamic_connections(components.get_mut(target_name)?, &resolved)
        {
            self.refusals.push(WiringRefusal::new(
                EnergySystemErrorId::PORT_TYPE_MISMATCH,
                format!("components.{target_name}.inputs"),
                error.message,
            ));
            return Ok(Vec::new());
        }
        let mut grown = Vec::new();
        {
            let target = components.get(target_name)?;
            AggregatorPortChecker::check_ports_were_created(target_name, target, &resolved, &mut grown);
        }
        if !grown.is_empty() {
            self.refusals.extend(grown);
            return Ok(Vec::new());
        }
        self.resolved_by_target.insert(target_name.to_string(), resolved.clone());
        self.created_ports.entry(target_name.to_string()).or_default().extend(created);
        Ok(resolved)
    }

    /// `wires_for`: the forward and back wires of one aggregator's resolved connections, forward first per feed.
    pub fn wires_for(resolved: &[ResolvedDynamicConnection]) -> Vec<ResolvedDynamicWire> {
        let mut wires = Vec::new();
        for connection in resolved {
            wires.push(ResolvedDynamicWire {
                source_name: connection.source_name.clone(),
                source_output: connection.source_output.clone(),
                target_name: connection.target_name.clone(),
                target_input: connection.aggregator_input_name(),
                origin: connection.origin.clone(),
            });
            let Some(dispatch) = &connection.dispatch else { continue };
            let Some(target_input) = &dispatch.target_input else { continue };
            let Some(dispatch_name) = connection.dispatch_output_name() else { continue };
            wires.push(ResolvedDynamicWire {
                source_name: connection.target_name.clone(),
                source_output: dispatch_name,
                target_name: connection.source_name.clone(),
                target_input: target_input.clone(),
                origin: connection.origin.clone(),
            });
        }
        wires
    }

    /// `output_name_of`: the feed's own output, else the aggregator's one declaration for the participant; `None`
    /// when zero or several declarations leave it undecidable.
    pub fn output_name_of(target: &ComponentProxy, source: &ComponentProxy, feed: &FeedRequest) -> Option<String> {
        if let Some(output) = &feed.output {
            return Some(output.clone());
        }
        let declarations = Self::default_feeds_of(target, source);
        if let [only] = declarations.as_slice() {
            return Some(only.source_component_field_name.clone());
        }
        None
    }

    /// `_not_an_aggregator`: the `EF-27` refusal of feeds addressed at a component with no channels.
    fn not_an_aggregator(target_name: &str, full_class_name: &str, feed_count: usize) -> WiringRefusal {
        WiringRefusal::new(
            EnergySystemErrorId::NOT_AN_AGGREGATOR,
            format!("components.{target_name}.inputs"),
            format!(
                "'{target_name}' ({full_class_name}) is not an aggregator — it declares no dynamic-connection channels — so the {feed_count} feed(s) addressed at it cannot be applied."
            ),
        )
        .with_remedy("Wire these participants with explicit '{input, from}' items, or address them at a component that aggregates.")
    }

    /// `_underivable_output`: the `EF-21` refusal of a feed that names no output and has no single declared feed.
    fn underivable_output(
        &self,
        target: &ComponentProxy,
        source: &ComponentProxy,
        feed: &FeedRequest,
    ) -> WiringRefusal {
        let declarations = Self::default_feeds_of(target, source);
        WiringRefusal::new(
            EnergySystemErrorId::UNKNOWN_OUTPUT_PORT,
            feed.location(),
            format!(
                "the {} names no output of '{}', and the aggregator '{}' declares {} default feeds for the class '{}', so which port is meant is undecidable.",
                feed.describe(),
                feed.source,
                feed.consumer,
                declarations.len(),
                source.class_name
            ),
        )
        .with_alternatives(
            declarations.iter().map(|declaration| declaration.source_component_field_name.clone()),
            "outputs",
            None,
        )
        .with_remedy(format!("Write the port as the dotted half of 'from', as in 'from: {}.<Output>'.", feed.source))
    }

    /// `_resolve_feed`: classify and check one feed against the target's channels and its participant's port.
    ///
    /// # Errors
    /// A `ValueError` refusal if the feed names no component of the system.
    fn resolve_feed(
        &self,
        context: &ResolveFeedContext<'_>,
        refusals: &mut Vec<WiringRefusal>,
    ) -> Result<Option<ResolvedDynamicConnection>, Refusal> {
        let feed = context.feed;
        let target_name = context.target_name;
        let source = context.components.get(&feed.source)?;
        let target = context.components.get(target_name)?;
        let Some(source_output) = Self::output_name_of(target, source, feed) else {
            refusals.push(self.underivable_output(target, source, feed));
            return Ok(None);
        };
        let Some(port) = source.find_output(&source_output).cloned() else {
            refusals.push(Self::unknown_output(source, feed, &source_output));
            return Ok(None);
        };
        let description = format!("'{target_name}' ({})", context.target_full_class);
        let request = ChannelMatchRequest {
            feed,
            channels: context.channels,
            target: &description,
            source: Some(SourcePortTypes {
                load_type: &port.load_type,
                unit: &port.unit,
                unit_value: &port.unit_value,
            }),
        };
        let Some(channel) = ChannelMatcher::match_and_validate(&request, refusals) else { return Ok(None) };
        let dispatch = if feed.has_dispatch {
            Some(ResolvedDispatch {
                target_input: feed.dispatch_target_input.clone(),
                tags: ChannelMatcher::resolved_dispatch_tags(feed, &channel),
            })
        } else {
            None
        };
        let origin = if feed.origin.is_empty() { feed.describe() } else { feed.origin.clone() };
        Ok(Some(ResolvedDynamicConnection {
            source_name: feed.source.clone(),
            source_output,
            source_port: port,
            target_name: target_name.to_string(),
            component_type: feed.component_type.clone(),
            flow_tags: feed.flow_tags.clone(),
            weight: feed.weight,
            channel,
            origin,
            dispatch,
        }))
    }

    /// `_find_output`'s `EF-21` refusal: a feed names an output its participant does not declare.
    fn unknown_output(source: &ComponentProxy, feed: &FeedRequest, source_output: &str) -> WiringRefusal {
        WiringRefusal::new(
            EnergySystemErrorId::UNKNOWN_OUTPUT_PORT,
            feed.location(),
            format!(
                "the {} names the output '{source_output}', which '{}' ({}) does not declare.",
                feed.describe(),
                feed.source,
                source.full_class_name
            ),
        )
        .with_alternatives(
            source.outputs.iter().map(|port| port.field_name.clone()),
            "outputs",
            Some(source_output),
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::channels::ConnectionTag;
    use crate::config_channels::ChannelDeclaration;
    use crate::constructed_system::{ComponentEntry, OutputPort};

    /// An output port of the constructed system, used by the resolution tests below.
    fn power_output() -> OutputPort {
        OutputPort {
            field_name: String::from("Power"),
            load_type: String::from("ELECTRICITY"),
            unit: String::from("WATT"),
            unit_value: String::from("W"),
            source_component_class: None,
        }
    }

    /// One feed, written with a rank on an optional channel.
    fn feed(source: &str, weight: i64) -> FeedRequest {
        FeedRequest {
            consumer: String::from("meter"),
            source: source.to_string(),
            output: Some(String::from("Power")),
            component_type: None,
            flow_tags: vec![ConnectionTag::flow_tag("ELECTRICITY_PRODUCTION")],
            weight,
            dispatch_target_input: None,
            dispatch_tags: None,
            has_dispatch: false,
            origin: format!("the feed on '{source}' of 'meter'"),
        }
    }

    /// An aggregator with one optional channel and three participants, all publishing `Power`.
    fn system() -> Components {
        let mut entries = Vec::new();
        for name in ["meter", "b", "c", "a"] {
            let aggregator = name == "meter";
            entries.push(ComponentEntry {
                name: name.to_string(),
                runtime_name: format!("{name}Runtime"),
                class_name: String::from("Class"),
                full_class_name: String::from("hisim.Class"),
                kind: String::from("PhysicsComponent"),
                inputs: vec![],
                outputs: if aggregator { vec![] } else { vec![power_output()] },
                default_connections: BTreeMap::new(),
                default_feeds: BTreeMap::new(),
                aggregator,
                channels: if aggregator {
                    vec![ChannelDeclaration {
                        key: String::from("production"),
                        tags: vec![String::from("InandOutputType.ELECTRICITY_PRODUCTION")],
                        load_type: String::from("ELECTRICITY"),
                        unit: String::from("WATT"),
                        unit_value: String::from("W"),
                        dispatch: String::from("OPTIONAL"),
                        dispatch_tags: vec![],
                    }]
                } else {
                    vec![]
                },
                carrier_check: None,
                published_signals: vec![],
                items: vec![],
            });
        }
        Components::of(&entries).expect("proxies")
    }

    /// A target's feeds are sorted by weight, then participant, then output, and their ports grow in that order.
    #[test]
    fn an_aggregators_feeds_are_sorted_by_weight_participant_and_output() {
        let mut components = system();
        let feeds = vec![(String::from("meter"), vec![feed("b", 2), feed("c", 1), feed("a", 1)])];
        let mut resolver = DynamicConnectionResolver::new();
        let wires = resolver.resolve_all(&feeds, &mut components).expect("resolved wires");
        let resolved = &resolver.resolved_by_target["meter"];
        let names: Vec<&str> = resolved.iter().map(|connection| connection.source_name.as_str()).collect();
        assert_eq!(names, vec!["a", "c", "b"]);
        assert_eq!(resolver.created_ports["meter"], vec!["PowerFroma", "PowerFromc", "PowerFromb"]);
        assert_eq!(wires.len(), 3);
        assert_eq!(wires[0].target_input, "PowerFroma");
        assert!(resolver.refusals.is_empty());
    }
}
