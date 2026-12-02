//! `tests/rust_references/constructed_system.py`: the constructed system's JSON, the proxies' reading of it, and the
//! wired system the plan ends in.
//!
//! The constructed system is what Python hands a run without Python: the step length and every component in file
//! order with its names, class, kind, ports as constructed, static default connections, declared default feeds,
//! channels, published signals and input items. `ComponentProxy` is what the planner reads by duck typing; it also
//! grows ports as `DynamicComponent.resolve_dynamic_connections` does. `wired_system_from` then composes the
//! crate's own [`WiredSystem`] from those grown proxies and the planned wires.
//!
//! Every field of the JSON is required and checked by type: a renamed or mistyped one is refused with its path,
//! rather than reading as a default.

use std::collections::BTreeMap;

use hisim_component::Refusal;
use serde::de::DeserializeOwned;
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};

use crate::config_channels::{
    load_types_agree, ChannelDeclaration, ConnectionTag, DynamicConnectionChannel, ResolvedDynamicConnection,
};
use crate::wired_system::{WiredComponent, WiredInput, WiredOutput, WiredSource, WiredSystem};
use crate::wiring::{PlannedWire, WiringPlan, WiringPlanner};

/// `constructed_system_of`: the step length and every component in file order, before any feed grew a port.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(try_from = "Value")]
pub struct ConstructedSystem {
    /// `model.name`: the energy system's name, quoted by an open-input message.
    pub name: String,
    /// `model.setup_kind.value`: the setup kind that selects the rules and opens a violation.
    pub setup_kind: String,
    /// `seconds_per_timestep`: the run's step length.
    pub seconds_per_timestep: i64,
    /// `components`: every component, in the order the file declares it.
    pub components: Vec<ComponentEntry>,
}

impl TryFrom<Value> for ConstructedSystem {
    type Error = Refusal;

    /// `ConstructedSystem.parse`: read the whole system through the strict reader.
    fn try_from(value: Value) -> Result<Self, Self::Error> {
        Self::from_fields(Fields::object(value, "constructed_system")?)
    }
}

impl ConstructedSystem {
    /// `plan_from_constructed_system`: the plan of this system, by the real planner over proxy components.
    ///
    /// # Errors
    /// A `ValueError` refusal if the JSON lacks a field or holds one of the wrong type, or the planner refuses a
    /// connection: an unknown output, no matching channel, a broken dispatch rule, a taken port name or a signal
    /// claimed twice.
    pub fn parse(json: &str) -> Result<Self, Refusal> {
        let value: Value = serde_json::from_str(json)
            .map_err(|error| Refusal::value_error(format!("The constructed system is not readable: {error}.")))?;
        Self::try_from(value)
    }

    /// `plan_from_constructed_system`: the wires, the created ports and the wired system they make.
    ///
    /// # Errors
    /// The first refusal the planner records, named by its location in the file.
    pub fn plan(&self) -> Result<WiringPlan, Refusal> {
        plan_from_constructed_system(self)
    }

    /// Read one system from a strict JSON object.
    fn from_fields(mut fields: Fields) -> Result<Self, Refusal> {
        let name = fields.string("name")?;
        let setup_kind = fields.string("setup_kind")?;
        let seconds_per_timestep = fields.integer("seconds_per_timestep")?;
        let components = fields.objects("components", ComponentEntry::from_fields)?;
        Ok(Self { name, setup_kind, seconds_per_timestep, components })
    }
}

/// `component_entry`: one component of the constructed system, in the file's spelling of its fields.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ComponentEntry {
    /// The component's name in the file.
    pub name: String,
    /// `component_name`: the runtime name a wire's ends carry.
    pub runtime_name: String,
    /// `get_classname`: the class a static default connection registry is keyed by.
    pub class_name: String,
    /// `get_full_classname`: the dotted class path a refusal names.
    pub full_class_name: String,
    /// `ComponentKinds.of`: the kind base class's name.
    pub kind: String,
    /// The component's inputs, as constructed.
    pub inputs: Vec<InputPort>,
    /// The component's outputs, as constructed.
    pub outputs: Vec<OutputPort>,
    /// The static default connections by source class, each in declaration order.
    pub default_connections: BTreeMap<String, Vec<ComponentConnection>>,
    /// The default feeds declared per participant, by its name in the file.
    pub default_feeds: BTreeMap<String, Vec<DeclaredFeed>>,
    /// Whether the component declares channels and implements the resolution hook.
    pub aggregator: bool,
    /// The declared channels, empty for a component that is not an aggregator.
    pub channels: Vec<ChannelDeclaration>,
    /// The carrier check the gas and fuel meters' resolution hook adds, or `None`.
    pub carrier_check: Option<CarrierCheck>,
    /// The control signals the aggregator already publishes.
    pub published_signals: Vec<PublishedSignalEntry>,
    /// The file's input items, in file order.
    pub items: Vec<InputItem>,
}

impl ComponentEntry {
    /// One component's entry of the constructed system from its declaration (`hisim_component::Declaration`, bead
    /// 4fhq.72), its names, the default feeds its rule gives from each participant (`Declaration::feeds_from`, by the
    /// participant's name in the file) and its input items as the realized record writes them (`item_kind`, ...).
    ///
    /// The entry is written in the constructed system's JSON and read back through the same strict reader as
    /// Python's export, so an entry built from a declaration and one exported by Python are read alike: what a
    /// declaration adds for the run (energy ports, component types, a feed's load type, unit and port) is left out.
    ///
    /// # Errors
    /// A `ValueError` refusal if the entry does not read back, as for Python's export.
    pub fn from_declaration(
        names: (&str, &str),
        declaration: &hisim_component::Declaration,
        default_feeds: &BTreeMap<String, Vec<hisim_component::DeclaredFeed>>,
        items: &[Value],
    ) -> Result<Self, Refusal> {
        let (name, runtime_name) = names;
        let feeds: Map<String, Value> = default_feeds
            .iter()
            .filter(|(_, feeds)| !feeds.is_empty())
            .map(|(participant, feeds)| {
                let entries = feeds
                    .iter()
                    .map(|feed| {
                        serde_json::json!({
                            "source_class_name": feed.source_class_name, "source_output": feed.source_output,
                            "tags": feed.tags, "weight": feed.weight,
                        })
                    })
                    .collect();
                (participant.clone(), Value::Array(entries))
            })
            .collect();
        let outputs: Vec<Value> = declaration
            .outputs
            .iter()
            .map(|output| {
                serde_json::json!({
                    "field_name": output.field_name, "load_type": output.load_type, "unit": output.unit,
                    "unit_value": output.unit_value, "source_component_class": output.source_component_class,
                })
            })
            .collect();
        let entry = serde_json::json!({
            "name": name, "runtime_name": runtime_name, "class_name": declaration.class_name,
            "full_class_name": declaration.full_class_name, "kind": declaration.kind, "inputs": declaration.inputs,
            "outputs": outputs, "default_connections": declaration.default_connections, "default_feeds": feeds,
            "aggregator": declaration.aggregator, "channels": declaration.channels,
            "published_signals": declaration.published_signals, "carrier_check": declaration.carrier_check,
            "items": items,
        });
        Self::from_fields(Fields::object(entry, "component")?)
    }

    /// Read one component from a strict JSON object.
    fn from_fields(mut fields: Fields) -> Result<Self, Refusal> {
        Ok(Self {
            name: fields.string("name")?,
            runtime_name: fields.string("runtime_name")?,
            class_name: fields.string("class_name")?,
            full_class_name: fields.string("full_class_name")?,
            kind: fields.string("kind")?,
            inputs: fields.objects("inputs", InputPort::from_fields)?,
            outputs: fields.objects("outputs", OutputPort::from_fields)?,
            default_connections: fields.object_of_arrays("default_connections", ComponentConnection::from_fields)?,
            default_feeds: fields.object_of_arrays("default_feeds", DeclaredFeed::from_fields)?,
            aggregator: fields.boolean("aggregator")?,
            channels: fields.typed_objects("channels")?,
            carrier_check: match fields.nullable_object("carrier_check")? {
                Some(check) => Some(CarrierCheck::from_fields(check)?),
                None => None,
            },
            published_signals: fields.objects("published_signals", PublishedSignalEntry::from_fields)?,
            items: fields.objects("items", InputItem::from_fields)?,
        })
    }
}

/// `ComponentInput`: one constructed input port, with the types and flags the wiring rules read.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct InputPort {
    /// The input's field name.
    pub field_name: String,
    /// The load type's member name.
    pub load_type: String,
    /// The unit's member name, which compatibility compares.
    pub unit: String,
    /// The unit's symbol, as a mismatch message writes it.
    pub unit_value: String,
    /// `is_mandatory`: whether an open input refuses the file.
    pub mandatory: bool,
    /// `allow_unconnected_mandatory`: whether the component permits this input to stay open.
    pub allow_unconnected_mandatory: bool,
}

impl InputPort {
    /// Read one input port from a strict JSON object.
    fn from_fields(mut fields: Fields) -> Result<Self, Refusal> {
        Ok(Self {
            field_name: fields.string("field_name")?,
            load_type: fields.string("load_type")?,
            unit: fields.string("unit")?,
            unit_value: fields.string("unit_value")?,
            mandatory: fields.boolean("mandatory")?,
            allow_unconnected_mandatory: fields.boolean("allow_unconnected_mandatory")?,
        })
    }
}

/// `ComponentOutput`: one constructed or grown output port.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct OutputPort {
    /// The output's field name.
    pub field_name: String,
    /// The load type's member name.
    pub load_type: String,
    /// The unit's member name, which compatibility compares.
    pub unit: String,
    /// The unit's symbol, as a mismatch message writes it.
    pub unit_value: String,
    /// The class a dynamic output stands for, or `None` for most outputs and for every grown one.
    pub source_component_class: Option<String>,
}

impl OutputPort {
    /// Read one output port from a strict JSON object.
    fn from_fields(mut fields: Fields) -> Result<Self, Refusal> {
        Ok(Self {
            field_name: fields.string("field_name")?,
            load_type: fields.string("load_type")?,
            unit: fields.string("unit")?,
            unit_value: fields.string("unit_value")?,
            source_component_class: fields.nullable_string("source_component_class")?,
        })
    }
}

/// `ComponentConnection`: one static default connection of a target from a source class.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ComponentConnection {
    /// `target_input_name`: the input of the target the connection fills.
    #[serde(rename = "target_input")]
    pub target_input_name: String,
    /// `source_output_name`: the output of the source the connection reads.
    #[serde(rename = "source_output")]
    pub source_output_name: String,
}

impl ComponentConnection {
    /// Read one static default connection from a strict JSON object.
    fn from_fields(mut fields: Fields) -> Result<Self, Refusal> {
        Ok(Self {
            target_input_name: fields.string("target_input")?,
            source_output_name: fields.string("source_output")?,
        })
    }
}

/// `carrier_check_of`: the gas and fuel meters' instance-level check before they grow ports.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct CarrierCheck {
    /// The configuration field the message names, `gas_loadtype` or `fuel_loadtype`.
    pub parameter: String,
    /// The configured load type's member name.
    pub configured: String,
    /// The carriers the fuel meter accepts besides the configured one.
    pub also_accepted: Vec<String>,
}

impl CarrierCheck {
    /// Read one carrier check from a strict JSON object.
    fn from_fields(mut fields: Fields) -> Result<Self, Refusal> {
        Ok(Self {
            parameter: fields.string("parameter")?,
            configured: fields.string("configured")?,
            also_accepted: fields.strings("also_accepted")?,
        })
    }
}

/// `DynamicComponentConnection`: one default feed a target declares from a participant.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct DeclaredFeed {
    /// The class of the participant the declaration is for.
    pub source_class_name: String,
    /// The participant output the declaration measures.
    #[serde(rename = "source_output")]
    pub source_component_field_name: String,
    /// The declaration's tags, a component type first when it has one, then its flow tags.
    #[serde(rename = "tags")]
    pub source_tags: Vec<ConnectionTag>,
    /// The declaration's rank, or the monitored-only weight.
    #[serde(rename = "weight")]
    pub source_weight: i64,
}

impl DeclaredFeed {
    /// Read one declared feed from a strict JSON object, decoding its qualified tags.
    fn from_fields(mut fields: Fields) -> Result<Self, Refusal> {
        let tag_path = fields.path_of("tags");
        let written = fields.strings("tags")?;
        let mut source_tags = Vec::with_capacity(written.len());
        for tag in &written {
            source_tags.push(ConnectionTag::from_written(tag, &tag_path)?);
        }
        Ok(Self {
            source_class_name: fields.string("source_class_name")?,
            source_component_field_name: fields.string("source_output")?,
            source_tags,
            source_weight: fields.integer("weight")?,
        })
    }
}

/// `DynamicConnectionOutput`'s part of a published signal, as `component_entry` writes it.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct PublishedSignalEntry {
    /// `source_output_field_name`: the output's field name.
    #[serde(rename = "name")]
    pub source_output_field_name: String,
    /// `source_tags`: the qualified tags the signal carries.
    #[serde(rename = "tags")]
    pub source_tags: Vec<ConnectionTag>,
    /// `source_weight`: the weight the signal is looked up by.
    #[serde(rename = "weight")]
    pub source_weight: i64,
}

impl PublishedSignalEntry {
    /// Read one published signal from a strict JSON object, decoding its qualified tags.
    fn from_fields(mut fields: Fields) -> Result<Self, Refusal> {
        let tag_path = fields.path_of("tags");
        let written = fields.strings("tags")?;
        let mut source_tags = Vec::with_capacity(written.len());
        for tag in &written {
            source_tags.push(ConnectionTag::from_written(tag, &tag_path)?);
        }
        Ok(Self {
            source_output_field_name: fields.string("name")?,
            source_tags,
            source_weight: fields.integer("weight")?,
        })
    }
}

/// `DynamicConnectionInput`: one input feed resolution grew, with what a whole component's hand-over carries of it
/// (`hisim.rust_engine.twins.dynamic_inputs`).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct GrownInput {
    /// The created input's field name, which is also its label.
    pub field_name: String,
    /// `source_component_field_name`: the participant's output the input reads.
    pub source_output: String,
    /// `source_tags`: the feed's tags, its component type first.
    pub tags: Vec<ConnectionTag>,
    /// `source_weight`: the feed's rank, or the monitored-only weight.
    pub weight: i64,
}

/// `DispatchSpec`: the optional back-channel an aggregator feed asks its aggregator to create.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct DispatchSpec {
    /// The participant input the signal is wired into; `None` for a signal only recorded.
    pub target_input: Option<String>,
    /// Tags the block writes explicitly, which must equal the channel's dispatch tags.
    pub tags: Vec<String>,
}

/// `AnyInputItem`: the three shapes an input item of the file takes, as `model_dump(mode="json")` writes them.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "item_kind", rename_all = "snake_case")]
pub enum InputItem {
    /// `DefaultInputs`: a bare source name, expanded through the target's declared defaults.
    DefaultInputs {
        /// The source's name in the file.
        source: String,
    },
    /// `ExplicitWire`: one named input fed by one named output.
    ExplicitWire {
        /// The source's name in the file.
        source: String,
        /// The target input's field name.
        input: String,
        /// The source output's field name.
        output: String,
    },
    /// `AggregatorFeed`: a participant handed to an aggregator's channels.
    AggregatorFeed {
        /// The participant's name in the file.
        source: String,
        /// The dotted half of `from`, absent when the aggregator's declaration names the output.
        #[serde(default)]
        output: Option<String>,
        /// The participant's kind, as a `ComponentType` member name.
        #[serde(default)]
        component_type: Option<String>,
        /// The flow tags, as `InandOutputType` member names.
        #[serde(default)]
        tags: Vec<String>,
        /// The feed's rank, or the monitored-only weight.
        #[serde(default)]
        weight: i64,
        /// The dispatch block, when the feed carries one.
        #[serde(default)]
        dispatch: Option<DispatchSpec>,
    },
}

impl InputItem {
    /// Read one input item from a strict JSON object; a missing optional field takes the model's default.
    fn from_fields(mut fields: Fields) -> Result<Self, Refusal> {
        let kind = fields.string("item_kind")?;
        match kind.as_str() {
            "default_inputs" => Ok(Self::DefaultInputs { source: fields.string("source")? }),
            "explicit_wire" => Ok(Self::ExplicitWire {
                source: fields.string("source")?,
                input: fields.string("input")?,
                output: fields.string("output")?,
            }),
            "aggregator_feed" => Ok(Self::AggregatorFeed {
                source: fields.string("source")?,
                output: fields.optional_string("output")?,
                component_type: fields.optional_string("component_type")?,
                tags: fields.optional_strings("tags")?,
                weight: fields.optional_integer("weight", 0)?,
                dispatch: match fields.optional_object("dispatch")? {
                    None => None,
                    Some(mut dispatch) => Some(DispatchSpec {
                        target_input: dispatch.optional_string("target_input")?,
                        tags: dispatch.optional_strings("tags")?,
                    }),
                },
            }),
            _ => Err(Refusal::value_error(format!(
                "The constructed system's {} names the input item kind {kind}, which none of the three shapes has.",
                fields.path_of("item_kind")
            ))),
        }
    }
}

/// `ComponentProxy`: one constructed component as the planner reads it, rebuilt from its JSON entry.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ComponentProxy {
    /// The component's name in the file.
    pub file_name: String,
    /// `component_name`: the runtime name the wire's ends carry.
    pub component_name: String,
    /// `get_classname`: the class name, which keys the static default connections.
    pub class_name: String,
    /// `get_full_classname`: the dotted class path a refusal names.
    pub full_class_name: String,
    /// `ComponentKinds.of`: the kind base class's name.
    pub kind: String,
    /// The inputs as constructed, then the ones feed resolution grows.
    pub inputs: Vec<InputPort>,
    /// The outputs as constructed, then the dispatch outputs feed resolution grows.
    pub outputs: Vec<OutputPort>,
    /// The static default connections by source class.
    pub default_connections: BTreeMap<String, Vec<ComponentConnection>>,
    /// `declared_feeds`: the default feeds from each participant, by its file name.
    pub declared_feeds: BTreeMap<String, Vec<DeclaredFeed>>,
    /// `my_component_outputs`: the published signals, then every grown dispatch output.
    pub my_component_outputs: Vec<PublishedSignalEntry>,
    /// `my_component_inputs`: every input feed resolution grew, in the order it grew them.
    pub my_component_inputs: Vec<GrownInput>,
    /// `CHANNELS`: the declared channels; empty for a component accepting no feeds.
    pub channels: Vec<DynamicConnectionChannel>,
    /// `carrier_check`: what the meter's resolution hook checks before growing a port.
    pub carrier_check: Option<CarrierCheck>,
}

impl ComponentProxy {
    /// `ComponentProxy.__init__`: rebuild the ports, declarations and channels the planner duck-types over.
    ///
    /// # Errors
    /// A `ValueError` refusal naming the field if a declared channel's tags or dispatch rule are unreadable.
    pub fn from_entry(entry: &ComponentEntry) -> Result<Self, Refusal> {
        let mut channels = Vec::with_capacity(entry.channels.len());
        for (index, declaration) in entry.channels.iter().enumerate() {
            let path = format!("components.{}.channels[{index}]", entry.name);
            channels.push(DynamicConnectionChannel::from_declaration(declaration, &path)?);
        }
        Ok(Self {
            file_name: entry.name.clone(),
            component_name: entry.runtime_name.clone(),
            class_name: entry.class_name.clone(),
            full_class_name: entry.full_class_name.clone(),
            kind: entry.kind.clone(),
            inputs: entry.inputs.clone(),
            outputs: entry.outputs.clone(),
            default_connections: entry.default_connections.clone(),
            declared_feeds: entry.default_feeds.clone(),
            my_component_outputs: entry.published_signals.clone(),
            my_component_inputs: Vec::new(),
            channels,
            carrier_check: entry.carrier_check.clone(),
        })
    }

    /// `DynamicConnectionResolver.is_aggregator`: the proxy grows ports only when it declares channels.
    pub fn is_aggregator(&self) -> bool {
        !self.channels.is_empty()
    }

    /// `ComponentProxy.get_default_connections`: the static default connections from one source class.
    ///
    /// # Errors
    /// A `ValueError` refusal if the target declares no static defaults for the source's class.
    pub fn get_default_connections(&self, source: &Self) -> Result<Vec<ComponentConnection>, Refusal> {
        self.default_connections.get(&source.class_name).cloned().ok_or_else(|| {
            Refusal::value_error(format!(
                "'{}' declares no static default connections for the class '{}'.",
                self.file_name, source.class_name
            ))
        })
    }

    /// `ComponentProxy.default_connections_for`: the default feeds declared from one participant, in order.
    pub fn default_connections_for(&self, source: &Self) -> Vec<DeclaredFeed> {
        self.declared_feeds.get(&source.file_name).cloned().unwrap_or_default()
    }

    /// `DynamicConnectionResolver._find_output`: one output port by its field name.
    pub fn find_output(&self, field_name: &str) -> Option<&OutputPort> {
        self.outputs.iter().find(|output| output.field_name == field_name)
    }

    /// `ComponentProxy.check_carriers`: the gas and fuel meters' check, refusing the first feed of another carrier.
    ///
    /// # Errors
    /// A `ValueError` refusal with the hook's message, which `resolve_target` records as `EF-30`.
    pub fn check_carriers(&self, connections: &[ResolvedDynamicConnection]) -> Result<(), Refusal> {
        let Some(check) = &self.carrier_check else { return Ok(()) };
        for connection in connections {
            let carrier = connection.source_port.load_type.as_str();
            if load_types_agree(carrier, &check.configured) || check.also_accepted.iter().any(|name| name == carrier) {
                continue;
            }
            return Err(Refusal::value_error(format!(
                "the feed '{}.{}' carries '{}', but this meter is configured to measure and price '{}' ({}); configure the meter for the carrier it meters, or feed it the matching source.",
                connection.source_name,
                connection.source_output,
                carrier,
                check.configured,
                check.parameter
            )));
        }
        Ok(())
    }
}

/// The constructed components as a mutable collection, keyed by their file names as `components_by_name` is.
pub struct Components {
    /// The proxies, in file order.
    proxies: Vec<ComponentProxy>,
    /// The position of each name in the file; a later duplicate wins, as Python's `dict` does.
    by_name: BTreeMap<String, usize>,
}

impl Components {
    /// `plan_from_constructed_system`: rebuild every proxy from the constructed system's entries.
    ///
    /// # Errors
    /// A `ValueError` refusal naming the field if a channel declaration is unreadable.
    pub fn of(entries: &[ComponentEntry]) -> Result<Self, Refusal> {
        let mut proxies = Vec::with_capacity(entries.len());
        for entry in entries {
            proxies.push(ComponentProxy::from_entry(entry)?);
        }
        let mut by_name = BTreeMap::new();
        for (position, proxy) in proxies.iter().enumerate() {
            by_name.insert(proxy.file_name.clone(), position);
        }
        Ok(Self { proxies, by_name })
    }

    /// `components_by_name[name]`: one component by its name in the file.
    ///
    /// # Errors
    /// A `ValueError` refusal if the system holds no component of that name.
    pub fn get(&self, name: &str) -> Result<&ComponentProxy, Refusal> {
        let &position = self
            .by_name
            .get(name)
            .ok_or_else(|| Refusal::value_error(format!("The constructed system has no component named '{name}'.")))?;
        self.proxies
            .get(position)
            .ok_or_else(|| Refusal::value_error(format!("The constructed system has no component named '{name}'.")))
    }

    /// `components_by_name[name]` for the one aggregator whose ports resolution grows.
    ///
    /// # Errors
    /// A `ValueError` refusal if the system holds no component of that name.
    pub fn get_mut(&mut self, name: &str) -> Result<&mut ComponentProxy, Refusal> {
        let &position = self
            .by_name
            .get(name)
            .ok_or_else(|| Refusal::value_error(format!("The constructed system has no component named '{name}'.")))?;
        self.proxies
            .get_mut(position)
            .ok_or_else(|| Refusal::value_error(format!("The constructed system has no component named '{name}'.")))
    }

    /// Every proxy in file order, after resolution has grown their ports.
    pub fn proxies(&self) -> &[ComponentProxy] {
        &self.proxies
    }
}

/// `wired_system_from`: the wired system the planned wires make of the grown components.
pub fn wired_system_from(seconds_per_timestep: i64, proxies: &[ComponentProxy], wires: &[PlannedWire]) -> WiredSystem {
    let mut source_by_input: BTreeMap<(String, String), WiredSource> = BTreeMap::new();
    for wire in wires {
        source_by_input.insert(
            (wire.target_name.clone(), wire.target_input.clone()),
            WiredSource { component: wire.source_runtime_name.clone(), output: wire.source_output.clone() },
        );
    }
    let components = proxies
        .iter()
        .map(|proxy| WiredComponent {
            name: proxy.component_name.clone(),
            class_name: proxy.class_name.clone(),
            kind: proxy.kind.clone(),
            outputs: proxy
                .outputs
                .iter()
                .map(|port| WiredOutput {
                    field_name: port.field_name.clone(),
                    source_component_class: port.source_component_class.clone(),
                })
                .collect(),
            inputs: proxy
                .inputs
                .iter()
                .map(|port| WiredInput {
                    field_name: port.field_name.clone(),
                    source: source_by_input.get(&(proxy.file_name.clone(), port.field_name.clone())).cloned(),
                })
                .collect(),
        })
        .collect();
    WiredSystem { seconds_per_timestep, components }
}

/// `plan_from_constructed_system`: the plan of a constructed system, from its JSON alone.
///
/// # Errors
/// The message of the first refusal the planner records, or a `ValueError` refusal naming a missing or mistyped
/// JSON field.
pub fn plan_from_constructed_system(constructed: &ConstructedSystem) -> Result<WiringPlan, Refusal> {
    let mut planner = WiringPlanner::new(constructed)?;
    let plan = planner.plan(constructed)?;
    if let Some(first) = planner.refusals.first() {
        return Err(Refusal::value_error(first.message()));
    }
    Ok(plan)
}

/// A strict reader for one object of the constructed system's JSON, with the path a refusal names.
struct Fields {
    /// The object's fields, consumed one by one so a parsed value needs no clone.
    object: Map<String, Value>,
    /// The path of this object, such as `components[0].items[1]`.
    path: String,
}

impl Fields {
    /// Read one JSON object at the given path.
    fn object(value: Value, path: &str) -> Result<Self, Refusal> {
        match value {
            Value::Object(object) => Ok(Self { object, path: path.to_string() }),
            other => Err(wrong_type(path, "an object", &other)),
        }
    }

    /// The path of one of this object's fields.
    fn path_of(&self, key: &str) -> String {
        format!("{}.{key}", self.path)
    }

    /// Take one field out of the object; a missing field is a refusal, not a default.
    fn field(&mut self, key: &str) -> Result<Value, Refusal> {
        self.object
            .remove(key)
            .ok_or_else(|| Refusal::value_error(format!("The constructed system's {} has no field {key}.", self.path)))
    }

    /// Take a field that must be a string.
    fn string(&mut self, key: &str) -> Result<String, Refusal> {
        let path = self.path_of(key);
        match self.field(key)? {
            Value::String(text) => Ok(text),
            other => Err(wrong_type(&path, "a string", &other)),
        }
    }

    /// Take a field that must be an integer (a JSON int, or a float with an integral value).
    fn integer(&mut self, key: &str) -> Result<i64, Refusal> {
        let path = self.path_of(key);
        let value = self.field(key)?;
        integral(&value).ok_or_else(|| wrong_type(&path, "an integer", &value))
    }

    /// Take a field that must be a boolean.
    fn boolean(&mut self, key: &str) -> Result<bool, Refusal> {
        let path = self.path_of(key);
        match self.field(key)? {
            Value::Bool(flag) => Ok(flag),
            other => Err(wrong_type(&path, "a boolean", &other)),
        }
    }

    /// Take a field that must be `null` or a string.
    fn nullable_string(&mut self, key: &str) -> Result<Option<String>, Refusal> {
        let path = self.path_of(key);
        match self.field(key)? {
            Value::Null => Ok(None),
            Value::String(text) => Ok(Some(text)),
            other => Err(wrong_type(&path, "a string or null", &other)),
        }
    }

    /// Take an optional field: a missing or `null` one is the model's default `None`.
    fn optional_string(&mut self, key: &str) -> Result<Option<String>, Refusal> {
        let path = self.path_of(key);
        match self.object.remove(key) {
            None | Some(Value::Null) => Ok(None),
            Some(Value::String(text)) => Ok(Some(text)),
            Some(other) => Err(wrong_type(&path, "a string or null", &other)),
        }
    }

    /// Take an optional integer field, using the model's default when it is missing.
    fn optional_integer(&mut self, key: &str, default: i64) -> Result<i64, Refusal> {
        let path = self.path_of(key);
        match self.object.remove(key) {
            None => Ok(default),
            Some(value) => integral(&value).ok_or_else(|| wrong_type(&path, "an integer", &value)),
        }
    }

    /// Take a field that must be `null` or an object; a missing one is a refusal, not a default.
    fn nullable_object(&mut self, key: &str) -> Result<Option<Self>, Refusal> {
        let path = self.path_of(key);
        match self.field(key)? {
            Value::Null => Ok(None),
            Value::Object(object) => Ok(Some(Self { object, path })),
            other => Err(wrong_type(&path, "an object or null", &other)),
        }
    }

    /// Take an optional object field: a missing or `null` one is the model's default `None`.
    fn optional_object(&mut self, key: &str) -> Result<Option<Self>, Refusal> {
        let path = self.path_of(key);
        match self.object.remove(key) {
            None | Some(Value::Null) => Ok(None),
            Some(Value::Object(object)) => Ok(Some(Self { object, path })),
            Some(other) => Err(wrong_type(&path, "an object or null", &other)),
        }
    }

    /// Take a field that must be an array, returning its values.
    fn array(&mut self, key: &str) -> Result<Vec<Value>, Refusal> {
        let path = self.path_of(key);
        match self.field(key)? {
            Value::Array(values) => Ok(values),
            other => Err(wrong_type(&path, "an array", &other)),
        }
    }

    /// Take a field that must be an array of strings.
    fn strings(&mut self, key: &str) -> Result<Vec<String>, Refusal> {
        let values = self.array(key)?;
        let path = self.path_of(key);
        values
            .into_iter()
            .enumerate()
            .map(|(index, value)| match value {
                Value::String(text) => Ok(text),
                other => Err(wrong_type(&format!("{path}[{index}]"), "a string", &other)),
            })
            .collect()
    }

    /// Take an optional array of strings, using the model's empty tuple when it is missing.
    fn optional_strings(&mut self, key: &str) -> Result<Vec<String>, Refusal> {
        if self.object.contains_key(key) {
            self.strings(key)
        } else {
            Ok(Vec::new())
        }
    }

    /// Take an array field and parse each of its objects with `read`, naming the element's path.
    fn objects<T>(&mut self, key: &str, read: fn(Self) -> Result<T, Refusal>) -> Result<Vec<T>, Refusal> {
        let values = self.array(key)?;
        let path = self.path_of(key);
        let mut parsed = Vec::with_capacity(values.len());
        for (index, value) in values.into_iter().enumerate() {
            let element_path = format!("{path}[{index}]");
            parsed.push(read(Self::object(value, &element_path)?)?);
        }
        Ok(parsed)
    }

    /// Take an object field whose every value is an array of objects, keyed by the object's keys.
    fn object_of_arrays<T>(
        &mut self,
        key: &str,
        read: fn(Self) -> Result<T, Refusal>,
    ) -> Result<BTreeMap<String, Vec<T>>, Refusal> {
        let path = self.path_of(key);
        let object = match self.field(key)? {
            Value::Object(object) => object,
            other => return Err(wrong_type(&path, "an object", &other)),
        };
        let mut parsed = BTreeMap::new();
        for (name, value) in object {
            let values = match value {
                Value::Array(values) => values,
                other => return Err(wrong_type(&format!("{path}.{name}"), "an array", &other)),
            };
            let mut entries = Vec::with_capacity(values.len());
            for (index, value) in values.into_iter().enumerate() {
                let element_path = format!("{path}.{name}[{index}]");
                entries.push(read(Self::object(value, &element_path)?)?);
            }
            parsed.insert(name, entries);
        }
        Ok(parsed)
    }

    /// Take an array of objects whose fields serde reads directly, naming the element's path.
    fn typed_objects<T: DeserializeOwned>(&mut self, key: &str) -> Result<Vec<T>, Refusal> {
        let values = self.array(key)?;
        let path = self.path_of(key);
        values
            .into_iter()
            .enumerate()
            .map(|(index, value)| {
                serde_json::from_value(value).map_err(|error| {
                    Refusal::value_error(format!("The constructed system's {path}[{index}] is not readable: {error}."))
                })
            })
            .collect()
    }
}

/// 2^53: the largest integer a JSON float still represents exactly.
const LARGEST_EXACT_INTEGER_IN_F64: f64 = 9_007_199_254_740_992.0;

/// A JSON number's integral value: a Python `int`, or a float whose value is a whole number.
fn integral(value: &Value) -> Option<i64> {
    value.as_i64().or_else(|| {
        value
            .as_f64()
            .filter(|number| number.fract() == 0.0 && number.abs() < LARGEST_EXACT_INTEGER_IN_F64)
            .map(|number| number as i64)
    })
}

/// The refusal for a field of the wrong JSON type, naming its path and the value that was read.
fn wrong_type(path: &str, expected: &str, value: &Value) -> Refusal {
    Refusal::value_error(format!("The constructed system's {path} should be {expected}, got {value}."))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A missing component field names its path instead of reading as a default.
    #[test]
    fn a_missing_field_is_refused_with_its_path() {
        let json =
            r#"{"name": "house", "setup_kind": "demo", "seconds_per_timestep": 60, "components": [{"name": "S"}]}"#;
        let refusal = ConstructedSystem::parse(json).expect_err("a missing field");
        assert_eq!(refusal.class_name, "ValueError");
        assert!(refusal.message.contains("components[0]"), "{}", refusal.message);
    }

    /// A mistyped field names the value that was read.
    #[test]
    fn a_mistyped_field_is_refused_with_the_value() {
        let json = r#"{"name": "house", "setup_kind": "demo", "seconds_per_timestep": "900", "components": []}"#;
        let refusal = ConstructedSystem::parse(json).expect_err("a mistyped field");
        assert!(refusal.message.contains("seconds_per_timestep"), "{}", refusal.message);
        assert!(refusal.message.contains("\"900\""), "{}", refusal.message);
        assert!(ConstructedSystem::parse("not json")
            .expect_err("no JSON")
            .message
            .starts_with("The constructed system is not readable:"));
    }

    /// A Rust caller deserializing the system directly reads it through the same strict reader.
    #[test]
    fn direct_deserialization_is_strict() {
        let empty = r#"{"name": "house", "setup_kind": "demo", "seconds_per_timestep": 900, "components": []}"#;
        let system: ConstructedSystem = serde_json::from_str(empty).expect("a system");
        assert_eq!(system.seconds_per_timestep, 900);
        assert!(system.components.is_empty());
        let broken = r#"{"setup_kind": "demo", "seconds_per_timestep": 60, "components": [{"name": "S"}]}"#;
        let error = serde_json::from_str::<ConstructedSystem>(broken).expect_err("a missing field");
        assert!(error.to_string().contains("no field"), "{error}");
    }

    /// An entry built from a declaration reads exactly as the same entry exported by Python: the declaration's run-only
    /// details (energy ports, component types, a feed's load type, unit and port) leave no trace, and a participant
    /// the component reads nothing of is absent from its feeds.
    #[test]
    fn an_entry_from_a_declaration_reads_as_python_s_export() {
        let exported = serde_json::json!({
            "name": "Meter", "runtime_name": "ElectricityMeter", "class_name": "ElectricityMeter",
            "full_class_name": "hisim.components.electricity_meter.ElectricityMeter", "kind": "MeterComponent",
            "inputs": [{"field_name": "In", "load_type": "ELECTRICITY", "unit": "WATT", "unit_value": "W",
                        "mandatory": false, "allow_unconnected_mandatory": false}],
            "outputs": [{"field_name": "Out", "load_type": "ELECTRICITY", "unit": "WATT", "unit_value": "W",
                         "source_component_class": null}],
            "default_connections": {"PVSystem": [{"source_output": "Power", "target_input": "In"}]},
            "default_feeds": {"PV": [{"source_class_name": "PVSystem", "source_output": "Power",
                                      "tags": ["InandOutputType.ELECTRICITY_PRODUCTION"], "weight": 999}]},
            "aggregator": false, "channels": [], "published_signals": [], "carrier_check": null,
            "items": [{"item_kind": "default_inputs", "source": "PV"}],
        });
        let expected =
            ComponentEntry::from_fields(Fields::object(exported.clone(), "c").expect("an object")).expect("read");
        let declaration: hisim_component::Declaration = serde_json::from_value(serde_json::json!({
            "class_name": "ElectricityMeter", "full_class_name": "hisim.components.electricity_meter.ElectricityMeter",
            "kind": "MeterComponent", "inputs": exported["inputs"],
            "outputs": [{"field_name": "Out", "load_type": "ELECTRICITY", "unit": "WATT", "unit_value": "W",
                         "source_component_class": null,
                         "energy_port": {"role": "PRODUCTION", "carrier": "ELECTRICITY", "environment": null, "negated": false},
                         "postprocessing_flags": ["ComponentType.PV"]}],
            "default_connections": exported["default_connections"], "default_feeds": {},
            "feed_rule": {"rule": "by_class"}, "aggregator": false, "channels": [], "published_signals": [],
            "carrier_check": null,
        }))
        .expect("a declaration");
        let feed = hisim_component::DeclaredFeed {
            source_class_name: "PVSystem".into(),
            source_output: "Power".into(),
            tags: vec!["InandOutputType.ELECTRICITY_PRODUCTION".into()],
            weight: 999,
            load_type: "ELECTRICITY".into(),
            unit: "WATT".into(),
            energy_port: None,
        };
        let feeds = BTreeMap::from([("PV".to_string(), vec![feed]), ("Building".to_string(), Vec::new())]);
        let items = [serde_json::json!({"item_kind": "default_inputs", "source": "PV"})];
        let built = ComponentEntry::from_declaration(("Meter", "ElectricityMeter"), &declaration, &feeds, &items)
            .expect("an entry");
        assert_eq!(built, expected);
    }

    /// An unreadable tag of a declared feed is refused with the path of the tag list.
    #[test]
    fn an_unwritten_tag_enumeration_is_refused() {
        let json = r#"{"name": "house", "setup_kind": "demo", "seconds_per_timestep": 60, "components": []}"#;
        let system = ConstructedSystem::parse(json).expect("a system");
        assert_eq!(system.components.len(), 0);
        let value = serde_json::json!({"source_class_name": "Battery", "source_output": "Power", "tags": ["BATTERY"], "weight": 999});
        let refusal =
            DeclaredFeed::from_fields(Fields::object(value, "a_feed").expect("an object")).expect_err("a tag");
        assert!(refusal.message.contains("a_feed.tags"), "{}", refusal.message);
    }
}
