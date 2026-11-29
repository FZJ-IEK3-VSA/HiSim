//! `hisim/energy_system/wiring.py`: the wires an energy-system file plans to, from its constructed system.
//!
//! `WiringPlanner.plan` walks the entries in file order: an explicit wire is one connection, a bare item expands
//! through the target's static default connections or its declared default feeds, and a feed is filed under the
//! aggregator it addresses. The written and expanded wires come first; only once every feed is known does feed
//! resolution grow the aggregators' ports and report the wires derived from them. The result is a [`WiringPlan`]
//! holding those wires, the ports resolution created, and the crate's own [`WiredSystem`] the loop plan reads.

use std::collections::BTreeMap;

use hisim_twin::Refusal;
use serde::{Deserialize, Serialize};

use crate::channels::{FeedRequest, TagDecoder};
use crate::config_channels::ResolvedDynamicWire;
use crate::constructed_system::{plan_from_constructed_system, Components, ConstructedSystem, DispatchSpec, InputItem};
use crate::feed_resolution::DynamicConnectionResolver;
use crate::wired_system::WiredSystem;

/// `PlannedWire`: one field-level connection the wiring stage intends to make, before anything is mutated.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct PlannedWire {
    /// The producing component's name in the file.
    pub source_name: String,
    /// `component_name` of the producing component, which a connection is actually matched on.
    pub source_runtime_name: String,
    /// The producing port's field name.
    pub source_output: String,
    /// The consuming component's name in the file.
    pub target_name: String,
    /// `component_name` of the consuming component.
    pub target_runtime_name: String,
    /// The consuming port's field name.
    pub target_input: String,
    /// The description of the item that produced the wire.
    pub origin: String,
}

impl PlannedWire {
    /// `PlannedWire.describe`: the one-line rendering of the wire messages and the log name it by.
    pub fn describe(&self) -> String {
        format!(
            "'{}.{}' -> '{}.{}' (from {})",
            self.source_name, self.source_output, self.target_name, self.target_input, self.origin
        )
    }
}

/// `plan_from_constructed_system`: the plan of a constructed system, typed and directly usable from Rust.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct WiringPlan {
    /// The wires to apply, written and default-expanded first, then the ones feed resolution derived.
    pub wires: Vec<PlannedWire>,
    /// `written_wire_count`: how many of those wires an author wrote or a bare item expanded.
    pub written_wire_count: usize,
    /// `created_ports`: the ports resolution created per aggregator, by its name in the file.
    pub created_ports: BTreeMap<String, Vec<String>>,
    /// `wired_system_from`: the wired system the loop plan is computed from.
    pub wired_system: WiredSystem,
}

impl WiringPlan {
    /// `wiring_plan_json`: write the plan as the JSON the Python module and the harness read.
    ///
    /// # Errors
    /// A `ValueError` refusal if the plan cannot be serialized.
    pub fn to_json(&self) -> Result<String, Refusal> {
        serde_json::to_string(self)
            .map_err(|error| Refusal::value_error(format!("The wiring plan is not writable: {error}.")))
    }
}

/// `hisim.rust_engine.constructed_system.plan_from_constructed_system`: the plan of a constructed system, both as
/// JSON text.
///
/// # Errors
/// A `ValueError` refusal if the JSON lacks a field or holds one of the wrong type, or the planner refuses a
/// connection (an unknown output, no matching channel, a dispatch rule broken, a port name taken, or a signal
/// claimed twice).
pub fn wiring_plan_json(constructed_system_json: &str) -> Result<String, Refusal> {
    let system = ConstructedSystem::parse(constructed_system_json)?;
    plan_from_constructed_system(&system)?.to_json()
}

/// The `AggregatorFeed` fields `WiringPlanner._feed_from` decodes, gathered into one argument.
struct FeedItem<'a> {
    /// The participant's name in the file.
    source: &'a str,
    /// The dotted half of `from`, when written.
    output: Option<&'a str>,
    /// The participant's kind, when written.
    component_type: Option<&'a str>,
    /// The flow tags, as member names.
    tags: &'a [String],
    /// The feed's rank.
    weight: i64,
    /// The dispatch block, when written.
    dispatch: Option<&'a DispatchSpec>,
}

/// `WiringPlanner`: turns every `inputs` item of a file into the concrete wires that realize it.
pub struct WiringPlanner {
    /// `components_by_name`: the constructed components, whose aggregators' ports resolution grows.
    components: Components,
    /// `resolver`: resolves the feeds and reports the wires they derive.
    resolver: DynamicConnectionResolver,
    /// `wires`: the wires planned so far, in plan order.
    wires: Vec<PlannedWire>,
    /// `feeds_by_target`: the feeds of the system, grouped by the aggregator addressed.
    feeds_by_target: BTreeMap<String, Vec<FeedRequest>>,
    /// `written_wire_count`: the number of wires before feed resolution adds its own.
    written_wire_count: usize,
}

impl WiringPlanner {
    /// `WiringPlanner.__init__`: prepare a planner for one file's already constructed components.
    ///
    /// # Errors
    /// A `ValueError` refusal if a channel declaration of a component is unreadable.
    pub fn new(system: &ConstructedSystem) -> Result<Self, Refusal> {
        Ok(Self {
            components: Components::of(&system.components)?,
            resolver: DynamicConnectionResolver::new(),
            wires: Vec::new(),
            feeds_by_target: BTreeMap::new(),
            written_wire_count: 0,
        })
    }

    /// `WiringPlanner.plan`: plan every connection of the file and create the aggregators' derived ports.
    ///
    /// # Errors
    /// The first refusal an item, a feed or an aggregator records, named by its location in the file.
    pub fn plan(&mut self, system: &ConstructedSystem) -> Result<WiringPlan, Refusal> {
        for entry in &system.components {
            for item in &entry.items {
                match item {
                    InputItem::ExplicitWire { source, input, output } => {
                        let origin = format!("the explicit wire '{input}' of '{}'", entry.name);
                        let wire = Self::planned(&self.components, source, output, &entry.name, input, &origin)?;
                        self.wires.push(wire);
                    }
                    InputItem::AggregatorFeed { source, output, component_type, tags, weight, dispatch } => {
                        let feed_item = FeedItem {
                            source,
                            output: output.as_deref(),
                            component_type: component_type.as_deref(),
                            tags,
                            weight: *weight,
                            dispatch: dispatch.as_ref(),
                        };
                        self.feed_from(&entry.name, &feed_item)?;
                    }
                    InputItem::DefaultInputs { source } => self.expand_default_item(&entry.name, source)?,
                }
            }
        }
        self.written_wire_count = self.wires.len();
        let resolved_wires = self.resolver.resolve_all(&self.feeds_by_target, &mut self.components)?;
        let mut derived = Vec::with_capacity(resolved_wires.len());
        for wire in &resolved_wires {
            derived.push(Self::wire_from_resolution(&self.components, wire)?);
        }
        self.wires.extend(derived);
        let wired_system = crate::constructed_system::wired_system_from(
            system.seconds_per_timestep,
            self.components.proxies(),
            &self.wires,
        );
        Ok(WiringPlan {
            wires: self.wires.clone(),
            written_wire_count: self.written_wire_count,
            created_ports: self.resolver.created_ports.clone(),
            wired_system,
        })
    }

    /// `_collect_feed`: file one feed under the aggregator it addresses.
    pub fn collect_feed(&mut self, consumer: &str, feed: FeedRequest) {
        self.feeds_by_target.entry(consumer.to_string()).or_default().push(feed);
    }

    /// `_feed_from`: decode one written feed item into the request the channel machinery works on.
    ///
    /// # Errors
    /// A `ValueError` refusal at the feed's location if one of its tag names belongs to no tag enumeration.
    fn feed_from(&mut self, consumer: &str, item: &FeedItem<'_>) -> Result<(), Refusal> {
        let location = format!("components.{consumer}.inputs");
        let component_type = TagDecoder::component_type(item.component_type, &location)?;
        let flow_tags = TagDecoder::flow_tags(item.tags, &location)?;
        let dispatch_tags = match item.dispatch {
            Some(dispatch) if !dispatch.tags.is_empty() => Some(TagDecoder::flow_tags(&dispatch.tags, &location)?),
            _ => None,
        };
        let feed = FeedRequest {
            consumer: consumer.to_string(),
            source: item.source.to_string(),
            output: item.output.map(str::to_string),
            component_type,
            flow_tags,
            weight: item.weight,
            dispatch_target_input: item.dispatch.and_then(|dispatch| dispatch.target_input.clone()),
            dispatch_tags,
            has_dispatch: item.dispatch.is_some(),
            origin: format!("the feed on '{}' of '{consumer}'", item.source),
        };
        self.collect_feed(consumer, feed);
        Ok(())
    }

    /// `_expand_default_item`: expand a bare item through the target's declared defaults for the source's class.
    ///
    /// # Errors
    /// A `ValueError` refusal if the target declares both kinds of default for the class, neither of them, or a
    /// component the item names is not in the system.
    pub fn expand_default_item(&mut self, consumer: &str, source: &str) -> Result<(), Refusal> {
        let source_class = self.components.get(source)?.class_name.clone();
        let static_connections =
            self.components.get(consumer)?.default_connections.get(&source_class).cloned().unwrap_or_default();
        let dynamic =
            DynamicConnectionResolver::default_feeds_of(self.components.get(consumer)?, self.components.get(source)?);
        let origin = format!("the bare item '{source}' of '{consumer}'");
        if !static_connections.is_empty() && !dynamic.is_empty() {
            return Err(Refusal::value_error(format!(
                "components.{consumer}.inputs: {origin} is ambiguous: '{consumer}' declares both static default connections and default feeds for the class '{source_class}'."
            )));
        }
        if !dynamic.is_empty() {
            for feed in DynamicConnectionResolver::expand_default_item(&self.components, consumer, source)? {
                self.collect_feed(consumer, feed);
            }
            return Ok(());
        }
        if static_connections.is_empty() {
            return Err(Refusal::value_error(format!(
                "components.{consumer}.inputs: {origin} cannot be expanded: '{consumer}' declares no default connections for the class '{source_class}'."
            )));
        }
        let connections = self.components.get(consumer)?.get_default_connections(self.components.get(source)?)?;
        for connection in connections {
            let wire = Self::planned(
                &self.components,
                source,
                &connection.source_output_name,
                consumer,
                &connection.target_input_name,
                &origin,
            )?;
            self.wires.push(wire);
        }
        Ok(())
    }

    /// `_wire_from_resolution`: turn one wire reported by feed resolution into a planned wire.
    ///
    /// # Errors
    /// A `ValueError` refusal if one of its ends names no component of the system.
    pub fn wire_from_resolution(components: &Components, wire: &ResolvedDynamicWire) -> Result<PlannedWire, Refusal> {
        Self::planned(
            components,
            &wire.source_name,
            &wire.source_output,
            &wire.target_name,
            &wire.target_input,
            &wire.origin,
        )
    }

    /// `_planned`: build a planned wire, resolving both ends to their runtime component names.
    ///
    /// # Errors
    /// A `ValueError` refusal if either end names no component of the system.
    pub fn planned(
        components: &Components,
        source_name: &str,
        source_output: &str,
        target_name: &str,
        target_input: &str,
        origin: &str,
    ) -> Result<PlannedWire, Refusal> {
        let source_runtime_name = components.get(source_name)?.component_name.clone();
        let target_runtime_name = components.get(target_name)?.component_name.clone();
        Ok(PlannedWire {
            source_name: source_name.to_string(),
            source_runtime_name,
            source_output: source_output.to_string(),
            target_name: target_name.to_string(),
            target_runtime_name,
            target_input: target_input.to_string(),
            origin: origin.to_string(),
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::{json, Value};

    /// A component of a hand-made constructed system, with the fields the planner needs.
    fn entry(name: &str, runtime_name: &str, items: Vec<Value>) -> Value {
        json!({
            "name": name,
            "runtime_name": runtime_name,
            "class_name": format!("{name}Class"),
            "full_class_name": format!("hisim.{name}Class"),
            "kind": "PhysicsComponent",
            "inputs": [],
            "outputs": [],
            "default_connections": {},
            "default_feeds": {},
            "aggregator": false,
            "channels": [],
            "published_signals": [],
            "items": items,
        })
    }

    /// An explicit wire and a bare item with static defaults give the written wires, in file order.
    #[test]
    fn written_wires_keep_the_items_file_order() {
        let mut components = vec![
            entry("source", "SourceRuntime", vec![]),
            entry(
                "target",
                "TargetRuntime",
                vec![
                    json!({"item_kind": "explicit_wire", "source": "source", "input": "In", "output": "Out"}),
                    json!({"item_kind": "default_inputs", "source": "source"}),
                ],
            ),
        ];
        components[1]["default_connections"] =
            json!({"sourceClass": [{"source_output": "Second", "target_input": "Other"}]});
        components[1]["class_name"] = json!("sourceClass");
        components[0]["class_name"] = json!("sourceClass");
        components[0]["outputs"] = json!([
            {"field_name": "Out", "load_type": "ANY", "unit": "ANY", "source_component_class": null},
            {"field_name": "Second", "load_type": "ANY", "unit": "ANY", "source_component_class": null},
        ]);
        let system = json!({"seconds_per_timestep": 60, "components": components}).to_string();
        let plan = wiring_plan_json(&system).expect("a plan");
        let plan: Value = serde_json::from_str(&plan).expect("JSON");
        assert_eq!(plan["written_wire_count"], 2);
        let wires = plan["wires"].as_array().expect("wires");
        assert_eq!(wires.len(), 2);
        assert_eq!(wires[0]["source_runtime_name"], "SourceRuntime");
        assert_eq!(wires[0]["origin"], "the explicit wire 'In' of 'target'");
        assert_eq!(wires[1]["source_output"], "Second");
        assert_eq!(wires[1]["origin"], "the bare item 'source' of 'target'");
        assert!(plan["created_ports"].as_object().expect("ports").is_empty());
    }

    /// A participant whose file name carries an address separator grows ports with underscores, wired by runtime name.
    #[test]
    fn a_separator_in_a_participants_name_becomes_an_underscore_in_its_derived_ports() {
        let mut components = vec![
            entry("pv-east-PVSystem", "east-PVSystem-runtime", vec![]),
            entry(
                "meter",
                "MeterRuntime",
                vec![json!({
                    "item_kind": "aggregator_feed",
                    "source": "pv-east-PVSystem",
                    "output": "ElectricityOutput",
                    "component_type": null,
                    "tags": ["ELECTRICITY_PRODUCTION"],
                    "weight": 999,
                    "dispatch": null,
                })],
            ),
        ];
        components[0]["outputs"] = json!([
            {"field_name": "ElectricityOutput", "load_type": "ELECTRICITY", "unit": "WATT", "source_component_class": null},
        ]);
        components[1]["aggregator"] = json!(true);
        components[1]["channels"] = json!([{
            "key": "production",
            "tags": ["InandOutputType.ELECTRICITY_PRODUCTION"],
            "load_type": "ELECTRICITY",
            "unit": "WATT",
            "dispatch": "FORBIDDEN",
            "dispatch_tags": [],
        }]);
        let system = json!({"seconds_per_timestep": 900, "components": components}).to_string();
        let text = wiring_plan_json(&system).expect("a plan");
        let plan: Value = serde_json::from_str(&text).expect("JSON");
        assert_eq!(plan["created_ports"]["meter"], json!(["ElectricityOutputFrompv_east_PVSystem"]));
        let wires = plan["wires"].as_array().expect("wires");
        assert_eq!(wires.len(), 1);
        assert_eq!(wires[0]["source_name"], "pv-east-PVSystem");
        assert_eq!(wires[0]["source_runtime_name"], "east-PVSystem-runtime");
        assert_eq!(wires[0]["target_input"], "ElectricityOutputFrompv_east_PVSystem");
        assert_eq!(plan["written_wire_count"], 0);
        let components = plan["wired_system"]["components"].as_array().expect("components");
        assert_eq!(components[1]["name"], "MeterRuntime");
        assert_eq!(components[1]["inputs"][0]["source"]["component"], "east-PVSystem-runtime");
    }

    /// A missing field of the JSON is refused with the path of the component that lacks it.
    #[test]
    fn a_missing_field_is_refused() {
        let mut components = vec![entry("source", "S", vec![])];
        components[0].as_object_mut().expect("an object").remove("default_feeds");
        let system = json!({"seconds_per_timestep": 60, "components": components}).to_string();
        let refusal = wiring_plan_json(&system).expect_err("a missing field");
        assert_eq!(refusal.class_name, "ValueError");
        assert!(refusal.message.contains("components[0]"), "{}", refusal.message);
    }
}
