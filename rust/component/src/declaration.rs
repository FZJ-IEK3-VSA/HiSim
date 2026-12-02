//! What a component's Python `__init__` declares that a run without Python needs, stated from its realized
//! configuration alone (`roadmap/rust_ideas/renovisor_rust_engine_spec.md` §4.10, bead 4fhq.72).
//!
//! [`Declaration`] is the JSON of `tests/rust_references/declarations.py`'s `declaration_of`: the component's entry of
//! the constructed system (its class, kind, ports, static default connections, channels, published signals, carrier
//! check) without what belongs to the file, plus what the run needs beyond planning: every output's energy port and
//! component types, and the default feeds by participant class with the [`FeedRule`] that says how the component
//! reads a participant beyond its class. [`Declaration::feeds_from`] applies the rule to a participant's declaration;
//! Python's harness shows it equals `DynamicConnectionResolver.default_feeds_of` for every target and participant of
//! every golden setup. A component states its declaration with `Component::declare`.

use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};

use crate::loadtypes::{
    ComponentType, EnergyBalanceCarrier, EnergyRole, EnvironmentNode, InandOutputType, LoadTypes,
    OutputPostprocessingRules, Units,
};

/// `DynamicConnectionChannel.MONITORED_ONLY_WEIGHT`: a feed that is read but never dispatched to.
pub const MONITORED_ONLY_WEIGHT: i64 = 999;

/// `lt.EnergyBalanceCarrier.ELECTRICITY`, by its member name.
const ELECTRICITY: &str = EnergyBalanceCarrier::Electricity.name();

/// `EnergyPort`: what an output's quantity is in the energy balance, as a whole hand-over's `input_sources` writes it.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct EnergyPortDeclaration {
    /// `EnergyRole` member name: `CONSUMPTION`, `PRODUCTION`, ...
    pub role: String,
    /// `EnergyBalanceCarrier` member name: `ELECTRICITY`, `ROOM_HEAT`, ...
    pub carrier: String,
    /// The environment's member name, or `None`.
    pub environment: Option<String>,
    /// Whether the port publishes with the opposite sign of its role.
    pub negated: bool,
}

/// `ComponentInput`: one declared input.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct DeclaredInput {
    /// The input's field name.
    pub field_name: String,
    /// `LoadTypes` member name.
    pub load_type: String,
    /// `Units` member name.
    pub unit: String,
    /// The unit's symbol, as a message writes it.
    pub unit_value: String,
    /// Whether the input must be wired.
    pub mandatory: bool,
    /// Whether a mandatory input may stay unwired all the same.
    pub allow_unconnected_mandatory: bool,
}

/// `ComponentOutput`: one declared output.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct DeclaredOutput {
    /// The output's field name.
    pub field_name: String,
    /// `LoadTypes` member name.
    pub load_type: String,
    /// `Units` member name.
    pub unit: String,
    /// The unit's symbol, as a message writes it.
    pub unit_value: String,
    /// The class a dynamic output stands for, or `None`.
    pub source_component_class: Option<String>,
    /// The output's energy port, or `None` when it declares none.
    pub energy_port: Option<EnergyPortDeclaration>,
    /// The output's `postprocessing_flag` list in Python's order, each member written `<Enumeration>.<NAME>`
    /// (`ComponentType.BATTERY`, `InandOutputType.CHARGE_DISCHARGE`, `OutputPostprocessingRules.DISPLAY_IN_WEBTOOL`).
    pub postprocessing_flags: Vec<String>,
}

/// One member of an output's `postprocessing_flag` list, which mixes three enumerations of `hisim/loadtypes.py`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum PostprocessingFlag {
    /// A `ComponentType` member: which kind of component the output stands for.
    ComponentType(ComponentType),
    /// An `InandOutputType` member: what the post-processing counts the output as.
    InandOutputType(InandOutputType),
    /// An `OutputPostprocessingRules` member: how the reports show the output.
    OutputPostprocessingRules(OutputPostprocessingRules),
}

impl PostprocessingFlag {
    /// The member written `<Enumeration>.<NAME>`, as the declaration keeps it.
    #[must_use]
    pub fn qualified_name(self) -> &'static str {
        match self {
            Self::ComponentType(member) => member.qualified_name(),
            Self::InandOutputType(member) => member.qualified_name(),
            Self::OutputPostprocessingRules(member) => member.qualified_name(),
        }
    }
}

/// The prefix of a `ComponentType` member among an output's qualified flags.
const COMPONENT_TYPE_PREFIX: &str = "ComponentType.";

impl EnergyPortDeclaration {
    /// `EnergyPort(role, carrier)`: a port with no environment peer that publishes with its role's sign.
    #[must_use]
    pub fn new(role: EnergyRole, carrier: EnergyBalanceCarrier) -> Self {
        Self { role: role.name().to_string(), carrier: carrier.name().to_string(), environment: None, negated: false }
    }

    /// The same port linked to an environment node (`environment=`).
    #[must_use]
    pub fn with_environment(mut self, environment: EnvironmentNode) -> Self {
        self.environment = Some(environment.name().to_string());
        self
    }

    /// The same port publishing with the opposite sign of its role (`negated=True`).
    #[must_use]
    pub fn negated(mut self) -> Self {
        self.negated = true;
        self
    }
}

impl DeclaredInput {
    /// `add_input(field_name, load_type, unit, mandatory)`: an input a missing wire leaves unconnected only when it
    /// is not mandatory.
    #[must_use]
    pub fn new(field_name: &str, load_type: LoadTypes, unit: Units, mandatory: bool) -> Self {
        Self {
            field_name: field_name.to_string(),
            load_type: load_type.name().to_string(),
            unit: unit.name().to_string(),
            unit_value: unit.value().to_string(),
            mandatory,
            allow_unconnected_mandatory: false,
        }
    }

    /// The same mandatory input allowed to stay unwired all the same (`allow_unconnected_mandatory=True`).
    #[must_use]
    pub fn allowing_unconnected(mut self) -> Self {
        self.allow_unconnected_mandatory = true;
        self
    }
}

impl DeclaredOutput {
    /// `add_output(field_name, load_type, unit)`: an output with no energy port and no component types.
    #[must_use]
    pub fn new(field_name: &str, load_type: LoadTypes, unit: Units) -> Self {
        Self {
            field_name: field_name.to_string(),
            load_type: load_type.name().to_string(),
            unit: unit.name().to_string(),
            unit_value: unit.value().to_string(),
            source_component_class: None,
            energy_port: None,
            postprocessing_flags: Vec::new(),
        }
    }

    /// The same output with its energy port (`energy_port=`).
    #[must_use]
    pub fn with_energy_port(mut self, energy_port: EnergyPortDeclaration) -> Self {
        self.energy_port = Some(energy_port);
        self
    }

    /// The same output with its `postprocessing_flag` list, in Python's order.
    #[must_use]
    pub fn with_postprocessing_flags(mut self, flags: &[PostprocessingFlag]) -> Self {
        self.postprocessing_flags = flags.iter().map(|flag| flag.qualified_name().to_string()).collect();
        self
    }

    /// The same output flagged with these `ComponentType` members alone, in Python's order.
    #[must_use]
    pub fn with_component_types(self, component_types: &[ComponentType]) -> Self {
        let flags: Vec<PostprocessingFlag> =
            component_types.iter().copied().map(PostprocessingFlag::ComponentType).collect();
        self.with_postprocessing_flags(&flags)
    }

    /// The same output with `OutputPostprocessingRules.DISPLAY_IN_WEBTOOL` appended to its flags, as Python lists it
    /// last.
    #[must_use]
    pub fn displayed_in_webtool(mut self) -> Self {
        let flag = PostprocessingFlag::OutputPostprocessingRules(OutputPostprocessingRules::DisplayInWebtool);
        self.postprocessing_flags.push(flag.qualified_name().to_string());
        self
    }

    /// The `ComponentType` members among the output's flags, in their order:
    /// `[tag for tag in output.postprocessing_flag or [] if isinstance(tag, lt.ComponentType)]`.
    #[must_use]
    pub fn component_types(&self) -> Vec<String> {
        self.postprocessing_flags.iter().filter(|flag| flag.starts_with(COMPONENT_TYPE_PREFIX)).cloned().collect()
    }

    /// The same output standing for a dynamic participant of class `class_name` (`source_component_class`).
    #[must_use]
    pub fn standing_for(mut self, class_name: &str) -> Self {
        self.source_component_class = Some(class_name.to_string());
        self
    }
}

/// `ComponentConnection`: one static default connection of the component from a source class.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct DefaultConnection {
    /// The output of the source the connection reads.
    pub source_output: String,
    /// The input of the component the connection fills.
    pub target_input: String,
}

/// One `Component.add_default_connections` call as a component's `__init__` writes it: the source class and each
/// `ComponentConnection`'s `(source_output, target_input)`, in declaration order.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct DefaultConnectionGroup {
    /// `get_classname()` of the source class, which keys `default_connections`.
    pub source_class: &'static str,
    /// Each connection's source output and target input.
    pub connections: &'static [(&'static str, &'static str)],
}

/// `component.default_connections` after `__init__`'s `add_default_connections` calls, in their order: each call
/// assigns its whole list to its source class, so a later call for the same class replaces the earlier one.
pub fn default_connections(
    groups: impl IntoIterator<Item = DefaultConnectionGroup>,
) -> BTreeMap<String, Vec<DefaultConnection>> {
    groups
        .into_iter()
        .map(|group| {
            let connections = group
                .connections
                .iter()
                .map(|&(source_output, target_input)| DefaultConnection {
                    source_output: source_output.to_owned(),
                    target_input: target_input.to_owned(),
                })
                .collect();
            (group.source_class.to_owned(), connections)
        })
        .collect()
}

/// `DynamicComponentConnection`: one default feed the component declares from a participant.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct DeclaredFeed {
    /// The participant's class.
    pub source_class_name: String,
    /// The participant output the feed reads.
    pub source_output: String,
    /// The feed's tags, written `ComponentType.<NAME>` or `InandOutputType.<NAME>`.
    pub tags: Vec<String>,
    /// The feed's rank, or [`MONITORED_ONLY_WEIGHT`].
    pub weight: i64,
    /// `LoadTypes` member name of the read output.
    pub load_type: String,
    /// `Units` member name of the read output.
    pub unit: String,
    /// The energy port the grown input carries, or `None`.
    pub energy_port: Option<EnergyPortDeclaration>,
}

/// `DynamicConnectionChannel`, as the constructed system's `channel_entry` writes it.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct DeclaredChannel {
    /// The channel's stable key.
    pub key: String,
    /// The tags a feed must carry, sorted by qualified name.
    pub tags: Vec<String>,
    /// `LoadTypes` member name.
    pub load_type: String,
    /// `Units` member name.
    pub unit: String,
    /// The unit's symbol.
    pub unit_value: String,
    /// `DispatchRule` member name.
    pub dispatch: String,
    /// The tags its dispatch signal carries, sorted by qualified name.
    pub dispatch_tags: Vec<String>,
}

/// A control signal an aggregator publishes.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct PublishedSignal {
    /// The output's field name.
    pub name: String,
    /// The tags it is looked up by.
    pub tags: Vec<String>,
    /// The weight it is looked up by.
    pub weight: i64,
}

/// The carrier check the gas and fuel meters' resolution hook adds before it grows ports.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct CarrierCheck {
    /// The configuration field the message names.
    pub parameter: String,
    /// The configured load type's member name.
    pub configured: String,
    /// The load types accepted besides it.
    pub also_accepted: Vec<String>,
}

/// How a component reads a participant beyond its class: Python's `default_connections_for`.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "rule", rename_all = "snake_case")]
pub enum FeedRule {
    /// `DynamicComponent.default_connections_for`: the feeds registered for the participant's class.
    ByClass,
    /// `ElectricityMeter.default_connections_for`: the feeds by class, then every participant output whose energy
    /// port has the electricity carrier and a role of the map, tagged with the output's component types and the
    /// role's flow tag, at [`MONITORED_ONLY_WEIGHT`]; never from the component itself.
    ElectricityPorts {
        /// `FLOW_TAG_OF_ROLE`: the flow tag of each role read, by the role's member name.
        flow_tag_of_role: BTreeMap<String, String>,
    },
    /// `Building.default_connections_for`: instead of the feeds by class, every participant output whose energy port
    /// equals `energy_port` and that no static default connection of the component from that class reads, tagged
    /// with `tags`, at [`MONITORED_ONLY_WEIGHT`], carrying `channel_energy_port`; never from the component itself.
    HeatReleasedIntoTheHeatedZone {
        /// The port a read output declares: heat released into the heated zone.
        energy_port: EnergyPortDeclaration,
        /// The channel's tags, sorted by member name.
        tags: Vec<String>,
        /// The port the grown input carries: the channel's.
        channel_energy_port: Option<EnergyPortDeclaration>,
    },
}

/// What a component declares, from its realized configuration and the simulation parameters (module docstring).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Declaration {
    /// `get_classname`.
    pub class_name: String,
    /// `get_full_classname`.
    pub full_class_name: String,
    /// The kind base class's name.
    pub kind: String,
    /// The inputs as constructed, before any feed grows one.
    pub inputs: Vec<DeclaredInput>,
    /// The outputs as constructed.
    pub outputs: Vec<DeclaredOutput>,
    /// The static default connections by source class, each in declaration order.
    pub default_connections: BTreeMap<String, Vec<DefaultConnection>>,
    /// The default feeds registered by participant class (`dynamic_default_connections`).
    pub default_feeds: BTreeMap<String, Vec<DeclaredFeed>>,
    /// How the component reads a participant beyond its class.
    pub feed_rule: FeedRule,
    /// Whether the component declares channels and implements the resolution hook.
    pub aggregator: bool,
    /// The declared channels, empty when not an aggregator.
    pub channels: Vec<DeclaredChannel>,
    /// The control signals the aggregator publishes, empty when not an aggregator.
    pub published_signals: Vec<PublishedSignal>,
    /// The gas and fuel meters' carrier check, `None` otherwise.
    pub carrier_check: Option<CarrierCheck>,
}

impl Declaration {
    /// `default_connections_for`: the default feeds this component declares from one participant, in Python's order.
    ///
    /// `source_is_self` says whether the participant is this component: the two port-reading rules never read the
    /// component itself, while the by-class rule reads what its registry holds for the class, as Python does.
    #[must_use]
    pub fn feeds_from(&self, source: &Declaration, source_is_self: bool) -> Vec<DeclaredFeed> {
        let by_class = || self.default_feeds.get(&source.class_name).cloned().unwrap_or_default();
        match &self.feed_rule {
            FeedRule::ByClass => by_class(),
            _ if source_is_self => Vec::new(),
            FeedRule::ElectricityPorts { flow_tag_of_role } => {
                let mut feeds = by_class();
                feeds.extend(electricity_port_feeds(source, flow_tag_of_role));
                feeds
            }
            FeedRule::HeatReleasedIntoTheHeatedZone { energy_port, tags, channel_energy_port } => {
                let read_by_name: Vec<&str> = self
                    .default_connections
                    .get(&source.class_name)
                    .map(|connections| connections.iter().map(|connection| connection.source_output.as_str()).collect())
                    .unwrap_or_default();
                source
                    .outputs
                    .iter()
                    .filter(|output| output.energy_port.as_ref() == Some(energy_port))
                    .filter(|output| !read_by_name.contains(&output.field_name.as_str()))
                    .map(|output| DeclaredFeed {
                        source_class_name: source.class_name.clone(),
                        source_output: output.field_name.clone(),
                        tags: tags.clone(),
                        weight: MONITORED_ONLY_WEIGHT,
                        load_type: output.load_type.clone(),
                        unit: output.unit.clone(),
                        energy_port: channel_energy_port.clone(),
                    })
                    .collect()
            }
        }
    }
}

/// `ElectricityMeter.default_connections_for`'s loop: every electricity port of a role the meter reads.
fn electricity_port_feeds(source: &Declaration, flow_tag_of_role: &BTreeMap<String, String>) -> Vec<DeclaredFeed> {
    source
        .outputs
        .iter()
        .filter_map(|output| {
            let port = output.energy_port.as_ref()?;
            if port.carrier != ELECTRICITY {
                return None;
            }
            let flow_tag = flow_tag_of_role.get(&port.role)?;
            let mut tags = output.component_types();
            tags.push(flow_tag.clone());
            Some(DeclaredFeed {
                source_class_name: source.class_name.clone(),
                source_output: output.field_name.clone(),
                tags,
                weight: MONITORED_ONLY_WEIGHT,
                load_type: output.load_type.clone(),
                unit: output.unit.clone(),
                energy_port: None,
            })
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn port(role: &str, carrier: &str) -> Option<EnergyPortDeclaration> {
        Some(EnergyPortDeclaration { role: role.into(), carrier: carrier.into(), environment: None, negated: false })
    }

    fn output(name: &str, energy_port: Option<EnergyPortDeclaration>, flags: &[&str]) -> DeclaredOutput {
        DeclaredOutput {
            field_name: name.into(),
            load_type: "ELECTRICITY".into(),
            unit: "WATT".into(),
            unit_value: "W".into(),
            source_component_class: None,
            energy_port,
            postprocessing_flags: flags.iter().map(|tag| (*tag).to_string()).collect(),
        }
    }

    fn declaration(class_name: &str, outputs: Vec<DeclaredOutput>, feed_rule: FeedRule) -> Declaration {
        Declaration {
            class_name: class_name.into(),
            full_class_name: format!("hisim.components.{class_name}"),
            kind: "PhysicsComponent".into(),
            inputs: Vec::new(),
            outputs,
            default_connections: BTreeMap::new(),
            default_feeds: BTreeMap::new(),
            feed_rule,
            aggregator: false,
            channels: Vec::new(),
            published_signals: Vec::new(),
            carrier_check: None,
        }
    }

    fn feed(class_name: &str, output: &str) -> DeclaredFeed {
        DeclaredFeed {
            source_class_name: class_name.into(),
            source_output: output.into(),
            tags: vec!["InandOutputType.ELECTRICITY_CONSUMPTION_UNCONTROLLED".into()],
            weight: 1,
            load_type: "ELECTRICITY".into(),
            unit: "WATT".into(),
            energy_port: None,
        }
    }

    fn meter() -> Declaration {
        let flow_tag_of_role = BTreeMap::from([
            ("CONSUMPTION".to_string(), "InandOutputType.ELECTRICITY_CONSUMPTION_UNCONTROLLED".to_string()),
            ("PRODUCTION".to_string(), "InandOutputType.ELECTRICITY_PRODUCTION".to_string()),
        ]);
        declaration("ElectricityMeter", Vec::new(), FeedRule::ElectricityPorts { flow_tag_of_role })
    }

    /// The by-class rule reads the registry for the participant's class only, and from the component itself too.
    #[test]
    fn by_class_reads_the_registry_of_the_participant_s_class() {
        let mut target = declaration("Ems", Vec::new(), FeedRule::ByClass);
        target.default_feeds.insert("PVSystem".into(), vec![feed("PVSystem", "ElectricityOutput")]);
        let pv = declaration("PVSystem", Vec::new(), FeedRule::ByClass);
        let other = declaration("Building", Vec::new(), FeedRule::ByClass);
        assert_eq!(target.feeds_from(&pv, false), vec![feed("PVSystem", "ElectricityOutput")]);
        assert!(target.feeds_from(&other, false).is_empty());
        let mut reads_itself = target.clone();
        reads_itself.default_feeds.insert("Ems".into(), vec![feed("Ems", "Signal")]);
        assert_eq!(reads_itself.feeds_from(&reads_itself.clone(), true).len(), 1);
    }

    /// The meter reads every electricity port of a role it knows, after the registry, with the output's component
    /// types before the flow tag, at the monitored-only weight; another carrier, a role it does not read, no port and
    /// the meter itself give nothing.
    #[test]
    fn the_meter_reads_every_electricity_port_of_a_known_role() {
        let mut target = meter();
        target.default_feeds.insert("HeatPump".into(), vec![feed("HeatPump", "Registered")]);
        let source = declaration(
            "HeatPump",
            vec![
                output("Consumed", port("CONSUMPTION", ELECTRICITY), &["ComponentType.HEAT_PUMP"]),
                output("Heat", port("PRODUCTION", "SPACE_HEAT"), &[]),
                output("Lost", port("LOSS", ELECTRICITY), &[]),
                output("Plain", None, &[]),
                output("Produced", port("PRODUCTION", ELECTRICITY), &[]),
            ],
            FeedRule::ByClass,
        );
        let feeds = target.feeds_from(&source, false);
        let names: Vec<&str> = feeds.iter().map(|feed| feed.source_output.as_str()).collect();
        assert_eq!(names, ["Registered", "Consumed", "Produced"]);
        assert_eq!(feeds[1].tags, ["ComponentType.HEAT_PUMP", "InandOutputType.ELECTRICITY_CONSUMPTION_UNCONTROLLED"]);
        assert_eq!(feeds[2].tags, ["InandOutputType.ELECTRICITY_PRODUCTION"]);
        assert!(feeds[1..].iter().all(|feed| feed.weight == MONITORED_ONLY_WEIGHT && feed.energy_port.is_none()));
        assert!(target.feeds_from(&source, true).is_empty(), "the meter never reads itself");
    }

    /// The building reads every output that releases heat into the heated zone, except one its static default
    /// connections from that class already read, carrying its channel's port; never itself, and never the registry.
    #[test]
    fn the_building_reads_heat_released_into_the_zone_once() {
        let released = port("PRODUCTION", "ROOM_HEAT").expect("a port");
        let mut target = declaration(
            "Building",
            Vec::new(),
            FeedRule::HeatReleasedIntoTheHeatedZone {
                energy_port: released.clone(),
                tags: vec!["InandOutputType.HEAT_TO_BUILDING".into()],
                channel_energy_port: port("CONSUMPTION", "ROOM_HEAT"),
            },
        );
        target.default_connections.insert(
            "Occupancy".into(),
            vec![DefaultConnection {
                source_output: "HeatingByResidents".into(),
                target_input: "HeatingByResidents".into(),
            }],
        );
        target.default_feeds.insert("Occupancy".into(), vec![feed("Occupancy", "Registered")]);
        let occupancy = declaration(
            "Occupancy",
            vec![
                output("HeatingByResidents", Some(released.clone()), &[]),
                output("HeatingByDevices", Some(released), &[]),
                output("Electricity", port("CONSUMPTION", ELECTRICITY), &[]),
            ],
            FeedRule::ByClass,
        );
        let feeds = target.feeds_from(&occupancy, false);
        assert_eq!(feeds.len(), 1, "the residents' heat is read by name already; the registry is not read");
        assert_eq!(feeds[0].source_output, "HeatingByDevices");
        assert_eq!(feeds[0].energy_port, port("CONSUMPTION", "ROOM_HEAT"));
        assert_eq!(feeds[0].weight, MONITORED_ONLY_WEIGHT);
        assert!(target.feeds_from(&occupancy, true).is_empty());
    }

    /// The JSON of the Python reference reads back unchanged, the rule by its `rule` tag.
    #[test]
    fn a_declaration_round_trips_through_the_reference_s_json() {
        let json = serde_json::json!({
            "class_name": "ElectricityMeter", "full_class_name": "hisim.components.electricity_meter.ElectricityMeter",
            "kind": "MeterComponent", "inputs": [], "outputs": [], "default_connections": {}, "default_feeds": {},
            "feed_rule": {"rule": "electricity_ports", "flow_tag_of_role": {"CONSUMPTION": "InandOutputType.X"}},
            "aggregator": true, "channels": [], "published_signals": [], "carrier_check": null
        });
        let declaration: Declaration = serde_json::from_value(json.clone()).expect("a declaration");
        assert!(matches!(declaration.feed_rule, FeedRule::ElectricityPorts { .. }));
        assert_eq!(serde_json::to_value(&declaration).expect("json"), json);
        let by_class: FeedRule = serde_json::from_value(serde_json::json!({"rule": "by_class"})).expect("a rule");
        assert_eq!(by_class, FeedRule::ByClass);
    }
}
