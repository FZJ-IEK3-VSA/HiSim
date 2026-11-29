//! `hisim/energy_system/feed_resolution.py`: resolving an aggregator's feeds into the ports it creates and the
//! wires that fill them.
//!
//! Feeds are grouped by the aggregator they address; the targets are resolved in sorted name order and each
//! target's feeds sorted by `(weight, participant, output)` before anything is grown. Every feed is classified
//! against the aggregator's channels and checked, then the batch is checked, and only then does the aggregator
//! create one input per feed and one output per dispatch block. A refusal of any of them leaves the aggregator
//! untouched. This crate refuses the whole plan with the first of them, as bead 4fhq.49 allows.

use std::collections::BTreeMap;

use hisim_twin::Refusal;

use crate::aggregator_ports::AggregatorPortChecker;
use crate::channel_matching::ChannelMatcher;
use crate::channels::FeedRequest;
use crate::config_channels::{
    DynamicConnectionChannel, ResolvedDispatch, ResolvedDynamicConnection, ResolvedDynamicWire,
};
use crate::constructed_system::{ComponentProxy, Components, DeclaredFeed};
use crate::dispatch_signals::DispatchSignalPlanner;
use crate::dynamic_component;

/// `DynamicConnectionResolver`: resolves the feeds of one system against the aggregators they are addressed at.
#[derive(Debug, Default)]
pub struct DynamicConnectionResolver {
    /// `resolved_by_target`: the resolved feeds per aggregator, in the deterministic order they were applied in.
    pub resolved_by_target: BTreeMap<String, Vec<ResolvedDynamicConnection>>,
    /// `created_ports`: the input and dispatch output names resolution created, per aggregator, in that order.
    pub created_ports: BTreeMap<String, Vec<String>>,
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

    /// `feed_from_declaration`: turn one declared default feed into the same request a written feed produces.
    ///
    /// The declaration keeps the participant's kind and the flow's semantics in one tag list; they are split back
    /// apart here by the tag's enumeration, as Python does by member type.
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
    /// The first refusal recorded by one of the aggregators, in that sorted order.
    pub fn resolve_all(
        &mut self,
        feeds_by_target: &BTreeMap<String, Vec<FeedRequest>>,
        components: &mut Components,
    ) -> Result<Vec<ResolvedDynamicWire>, Refusal> {
        let mut wires = Vec::new();
        for (target_name, feeds) in feeds_by_target {
            let resolved = self.resolve_target(target_name, feeds, components)?;
            wires.extend(Self::wires_for(&resolved));
        }
        Ok(wires)
    }

    /// `resolve_target`: resolve one aggregator's feeds, check the batch and grow its ports.
    ///
    /// # Errors
    /// The first refusal of a feed or of the batch; an aggregator with a refusal creates nothing.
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
            return Err(Refusal::value_error(format!(
                "components.{target_name}.inputs: '{target_name}' ({full_class_name}) is not an aggregator, so the {} feed(s) addressed at it cannot be applied.",
                feeds.len()
            )));
        }
        let mut resolved = Vec::with_capacity(feeds.len());
        for feed in feeds {
            resolved.push(Self::resolve_feed(target_name, &full_class_name, &channels, feed, components)?);
        }
        let mut refusals = AggregatorPortChecker::check_participant_ports_are_unique(target_name, &resolved);
        resolved.sort_by_key(ResolvedDynamicConnection::sort_key);
        refusals.extend(DispatchSignalPlanner::new(target_name, &published).check(&resolved));
        let (port_refusals, created) = {
            let target = components.get(target_name)?;
            AggregatorPortChecker::check_port_names_are_free(target_name, target, &resolved)
        };
        refusals.extend(port_refusals);
        if let Some(first) = refusals.into_iter().next() {
            return Err(Refusal::value_error(first));
        }
        dynamic_component::resolve_dynamic_connections(components.get_mut(target_name)?, &resolved)?;
        let refusals = {
            let target = components.get(target_name)?;
            AggregatorPortChecker::check_ports_were_created(target_name, target, &resolved)
        };
        if let Some(first) = refusals.into_iter().next() {
            return Err(Refusal::value_error(first));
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

    /// `output_name_of`: the feed's own output, else the aggregator's one declaration for the participant.
    ///
    /// # Errors
    /// A `ValueError` refusal when no output is written and zero or several declarations leave it undecidable.
    pub fn output_name_of(
        target: &ComponentProxy,
        source: &ComponentProxy,
        feed: &FeedRequest,
    ) -> Result<String, Refusal> {
        if let Some(output) = &feed.output {
            return Ok(output.clone());
        }
        let declarations = Self::default_feeds_of(target, source);
        if let [only] = declarations.as_slice() {
            return Ok(only.source_component_field_name.clone());
        }
        Err(Refusal::value_error(format!(
            "{}: the {} names no output of '{}', and the aggregator '{}' declares {} default feeds for the class '{}', so which port is meant is undecidable.",
            feed.location(),
            feed.describe(),
            feed.source,
            feed.consumer,
            declarations.len(),
            source.class_name
        )))
    }

    /// `_resolve_feed`: classify and check one feed against the target's channels and its participant's port.
    ///
    /// # Errors
    /// The first refusal of the feed: an unknown output, no matching channel, a port type mismatch or a dispatch
    /// rule violation.
    fn resolve_feed(
        target_name: &str,
        target_full_class: &str,
        channels: &[DynamicConnectionChannel],
        feed: &FeedRequest,
        components: &Components,
    ) -> Result<ResolvedDynamicConnection, Refusal> {
        let source = components.get(&feed.source)?;
        let target = components.get(target_name)?;
        let source_output = Self::output_name_of(target, source, feed)?;
        let Some(port) = source.find_output(&source_output) else {
            return Err(Refusal::value_error(format!(
                "{}: the {} names the output '{}', which '{}' ({}) does not declare.",
                feed.location(),
                feed.describe(),
                source_output,
                feed.source,
                source.full_class_name
            )));
        };
        let description = format!("'{target_name}' ({target_full_class})");
        let channel = ChannelMatcher::match_and_validate(
            feed,
            channels,
            &description,
            Some(port.load_type.as_str()),
            Some(port.unit.as_str()),
        )?;
        let dispatch = if feed.has_dispatch {
            Some(ResolvedDispatch {
                target_input: feed.dispatch_target_input.clone(),
                tags: ChannelMatcher::resolved_dispatch_tags(feed, &channel),
            })
        } else {
            None
        };
        let origin = if feed.origin.is_empty() { feed.describe() } else { feed.origin.clone() };
        Ok(ResolvedDynamicConnection {
            source_name: feed.source.clone(),
            source_output,
            target_name: target_name.to_string(),
            component_type: feed.component_type.clone(),
            flow_tags: feed.flow_tags.clone(),
            weight: feed.weight,
            channel,
            origin,
            dispatch,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::channels::ConnectionTag;
    use crate::constructed_system::{ComponentEntry, OutputPort};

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
                outputs: if aggregator {
                    vec![]
                } else {
                    vec![OutputPort {
                        field_name: String::from("Power"),
                        load_type: String::from("ELECTRICITY"),
                        unit: String::from("WATT"),
                        source_component_class: None,
                    }]
                },
                default_connections: BTreeMap::new(),
                default_feeds: BTreeMap::new(),
                aggregator,
                channels: if aggregator {
                    vec![crate::config_channels::ChannelDeclaration {
                        key: String::from("production"),
                        tags: vec![String::from("InandOutputType.ELECTRICITY_PRODUCTION")],
                        load_type: String::from("ELECTRICITY"),
                        unit: String::from("WATT"),
                        dispatch: String::from("OPTIONAL"),
                        dispatch_tags: vec![],
                    }]
                } else {
                    vec![]
                },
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
        let feeds = BTreeMap::from([(String::from("meter"), vec![feed("b", 2), feed("c", 1), feed("a", 1)])]);
        let mut resolver = DynamicConnectionResolver::new();
        let wires = resolver.resolve_all(&feeds, &mut components).expect("resolved wires");
        let resolved = &resolver.resolved_by_target["meter"];
        let names: Vec<&str> = resolved.iter().map(|connection| connection.source_name.as_str()).collect();
        assert_eq!(names, vec!["a", "c", "b"]);
        assert_eq!(resolver.created_ports["meter"], vec!["PowerFroma", "PowerFromc", "PowerFromb"]);
        assert_eq!(wires.len(), 3);
        assert_eq!(wires[0].target_input, "PowerFroma");
    }
}
