//! `hisim/config/channels.py`: the channels an aggregator declares, and what one accepted feed resolved to.
//!
//! A channel is a class-level declaration of the flows an aggregator understands: the tags that identify them, the
//! load type and unit they carry, and whether a signal is sent back. A resolved connection is the other end of the
//! conversation: one participant, classified, with the derived port names the wiring stage creates. Python's
//! `ConnectionTag` is a union of two enumerations; here a tag is its qualified written form
//! (`ComponentType.BATTERY`, `InandOutputType.ELECTRICITY_TARGET`), which tells the two apart and whose member name
//! is the `name` Python sorts and keys signals by.

use std::collections::BTreeSet;

use hisim_component::Refusal;
use serde::{Deserialize, Serialize};

use crate::constructed_system::OutputPort;
use crate::names::port_name_part;

/// `DynamicConnectionChannel.MONITORED_ONLY_WEIGHT`: the weight of a participant only measured, never controlled.
pub const MONITORED_ONLY_WEIGHT: i64 = 999;

/// `PortTypeCompatibility.WILDCARD_LOAD_TYPES` / `WILDCARD_UNITS`: the member name that accepts every counterpart.
pub const WILDCARD: &str = "ANY";

/// `ResolvedDynamicConnection.AGGREGATOR_INPUT_TEMPLATE`, split into its fixed parts for Rust's `format!`.
pub const AGGREGATOR_INPUT_SUFFIX: &str = "From";

/// `ConnectionTag`: one tag of a channel or a feed, in the qualified form the constructed system writes it.
///
/// Python's two tag enumerations are distinct types, so `ComponentType.BATTERY` and a flow tag of the same name
/// would not be equal; the qualified string keeps that distinction.
#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
#[serde(transparent)]
pub struct ConnectionTag(pub String);

impl ConnectionTag {
    /// `tag.name`: the member's name, without the enumeration, as Python uses it when it sorts tags or keys signals.
    pub fn name(&self) -> &str {
        self.0.split_once('.').map_or(self.0.as_str(), |(_, member)| member)
    }

    /// Whether this tag is a `ComponentType` member, as `isinstance(tag, lt.ComponentType)` asks.
    pub fn is_component_type(&self) -> bool {
        self.0.starts_with("ComponentType.")
    }

    /// `constructed_system.tag_of`: read a tag written `ComponentType.<NAME>` or `InandOutputType.<NAME>`.
    ///
    /// # Errors
    /// A `ValueError` refusal naming the field if the enumeration is neither of the two, or no member is written.
    pub fn from_written(written: &str, path: &str) -> Result<Self, Refusal> {
        let (enumeration, member) = written.split_once('.').ok_or_else(|| {
            Refusal::value_error(format!(
                "The constructed system's {path} holds the tag {written}, which names no tag enumeration."
            ))
        })?;
        if !matches!(enumeration, "ComponentType" | "InandOutputType") || member.is_empty() {
            return Err(Refusal::value_error(format!(
                "The constructed system's {path} holds the tag {written}, which names no tag enumeration."
            )));
        }
        Ok(Self(written.to_string()))
    }

    /// Build the tag a written feed's `component_type` names, after `TagDecoder` has checked the name.
    pub fn component_type(name: &str) -> Self {
        Self(format!("ComponentType.{name}"))
    }

    /// Build the tag a written feed's flow tag names, after `TagDecoder` has checked the name.
    pub fn flow_tag(name: &str) -> Self {
        Self(format!("InandOutputType.{name}"))
    }

    /// `sorted(..., key=lambda tag: tag.name)`: the member names, in order.
    pub fn names(tags: &[Self]) -> Vec<String> {
        let mut names: Vec<String> = tags.iter().map(|tag| tag.name().to_string()).collect();
        names.sort();
        names
    }
}

/// `DispatchRule`: whether a channel's participants may, must, or must not receive a dispatch signal.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "UPPERCASE")]
pub enum DispatchRule {
    /// `DispatchRule.FORBIDDEN`: the channel never sends a signal back.
    Forbidden,
    /// `DispatchRule.OPTIONAL`: a feed on the channel may or may not carry a dispatch block.
    Optional,
    /// `DispatchRule.REQUIRED`: every feed on the channel carries a dispatch block and a real rank.
    Required,
}

impl DispatchRule {
    /// `DispatchRule[name]`, reading the member name `constructed_system.channel_entry` writes.
    ///
    /// # Errors
    /// A `ValueError` refusal naming the field if no member of the rule has that name.
    pub fn from_name(name: &str, path: &str) -> Result<Self, Refusal> {
        match name {
            "FORBIDDEN" => Ok(Self::Forbidden),
            "OPTIONAL" => Ok(Self::Optional),
            "REQUIRED" => Ok(Self::Required),
            _ => Err(Refusal::value_error(format!(
                "The constructed system's {path} names the dispatch rule {name}, which no DispatchRule has."
            ))),
        }
    }
}

/// `PortTypeCompatibility.load_types_agree`: equality, or the wildcard on either side.
pub fn load_types_agree(first: &str, second: &str) -> bool {
    first == second || first == WILDCARD || second == WILDCARD
}

/// `PortTypeCompatibility.units_agree`: equality, or the wildcard on either side.
pub fn units_agree(first: &str, second: &str) -> bool {
    load_types_agree(first, second)
}

/// `constructed_system.channel_entry`: one channel of the constructed system, still in its JSON form.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ChannelDeclaration {
    /// The stable key of the channel.
    pub key: String,
    /// The qualified tags of the flows it accepts, sorted by qualified name as `channel_entry` writes them.
    pub tags: Vec<String>,
    /// The load type's member name.
    pub load_type: String,
    /// The unit's member name.
    pub unit: String,
    /// The unit's symbol, as a mismatch message writes it.
    pub unit_value: String,
    /// The dispatch rule's member name.
    pub dispatch: String,
    /// The qualified tags its dispatch signal carries.
    pub dispatch_tags: Vec<String>,
}

/// `DynamicConnectionChannel`: one entry of an aggregator's declared vocabulary of accepted flows.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct DynamicConnectionChannel {
    /// The stable channel identifier the aggregator's simulation code queries by.
    pub key: String,
    /// The tags a feed must carry, as a set: `matches` asks for a subset.
    pub tags: BTreeSet<ConnectionTag>,
    /// The load type the channel's inputs carry.
    pub load_type: String,
    /// The unit the channel's inputs carry.
    pub unit: String,
    /// The unit's symbol, as a mismatch message writes it.
    pub unit_value: String,
    /// Whether and when the channel dispatches to its participants.
    pub dispatch: DispatchRule,
    /// The tags a dispatch output of this channel carries.
    pub dispatch_tags: BTreeSet<ConnectionTag>,
}

impl DynamicConnectionChannel {
    /// `DynamicConnectionChannel(...)`, rebuilding a channel from the constructed system's declaration.
    ///
    /// # Errors
    /// A `ValueError` refusal naming the field if a tag or the dispatch rule is unreadable, the channel declares no
    /// tags, or a channel forbidding dispatch declares dispatch tags.
    pub fn from_declaration(declaration: &ChannelDeclaration, path: &str) -> Result<Self, Refusal> {
        let mut tags = BTreeSet::new();
        for written in &declaration.tags {
            tags.insert(ConnectionTag::from_written(written, &format!("{path}.tags"))?);
        }
        let mut dispatch_tags = BTreeSet::new();
        for written in &declaration.dispatch_tags {
            dispatch_tags.insert(ConnectionTag::from_written(written, &format!("{path}.dispatch_tags"))?);
        }
        let dispatch = DispatchRule::from_name(&declaration.dispatch, &format!("{path}.dispatch"))?;
        if tags.is_empty() {
            return Err(Refusal::value_error(format!(
                "The constructed system's {path} declares a channel with no tags, so most-specific matching is meaningless."
            )));
        }
        if dispatch == DispatchRule::Forbidden && !dispatch_tags.is_empty() {
            return Err(Refusal::value_error(format!(
                "The constructed system's {path} declares a channel that forbids dispatch but declares dispatch tags."
            )));
        }
        Ok(Self {
            key: declaration.key.clone(),
            tags,
            load_type: declaration.load_type.clone(),
            unit: declaration.unit.clone(),
            unit_value: declaration.unit_value.clone(),
            dispatch,
            dispatch_tags,
        })
    }

    /// `DynamicConnectionChannel.matches`: whether every tag of the channel is one of the feed's effective tags.
    pub fn matches(&self, feed_tags: &BTreeSet<ConnectionTag>) -> bool {
        self.tags.is_subset(feed_tags)
    }

    /// `DynamicConnectionChannel.accepts_load_type`: the channel's and the port's load types agree.
    pub fn accepts_load_type(&self, load_type: &str) -> bool {
        load_types_agree(load_type, &self.load_type)
    }

    /// `DynamicConnectionChannel.accepts_unit`: the channel's and the port's units agree.
    pub fn accepts_unit(&self, unit: &str) -> bool {
        units_agree(unit, &self.unit)
    }

    /// `DynamicConnectionChannel.describe`: the compact rendering of the channel a refusal lists.
    pub fn describe(&self) -> String {
        let listed = ConnectionTag::names(&self.tags.iter().cloned().collect::<Vec<_>>()).join(", ");
        format!("'{}' (tags {listed})", self.key)
    }
}

/// `ResolvedDispatch`: the back-channel half of a resolved feed.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ResolvedDispatch {
    /// The participant input the signal is wired into, or `None` for a signal only recorded.
    pub target_input: Option<String>,
    /// The fully resolved tags the created dispatch output carries, ordered by member name.
    pub tags: Vec<ConnectionTag>,
}

/// `ResolvedDynamicConnection`: one fully classified feed, ready for an aggregator to create its ports from.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ResolvedDynamicConnection {
    /// The participant's name in the file, which the derived port names are built from.
    pub source_name: String,
    /// The participant's measured output.
    pub source_output: String,
    /// `source_port`: the participant's constructed output, whose carrier the meters check.
    pub source_port: OutputPort,
    /// The aggregator's name in the file.
    pub target_name: String,
    /// The participant's kind, when the feed carries one.
    pub component_type: Option<ConnectionTag>,
    /// The flow tags of the feed, in the order the file or declaration lists them.
    pub flow_tags: Vec<ConnectionTag>,
    /// The feed's rank, or the monitored-only weight.
    pub weight: i64,
    /// The channel the tags selected, which supplies the created ports' load type and unit.
    pub channel: DynamicConnectionChannel,
    /// The description of the item the feed came from, carried onto both wires.
    pub origin: String,
    /// The dispatch block, when the feed has one.
    pub dispatch: Option<ResolvedDispatch>,
}

impl ResolvedDynamicConnection {
    /// `ResolvedDynamicConnection.tags`: the combined tag list stored on the created port, component type first.
    pub fn tags(&self) -> Vec<ConnectionTag> {
        let mut combined = Vec::new();
        if let Some(component_type) = &self.component_type {
            combined.push(component_type.clone());
        }
        combined.extend(self.flow_tags.iter().cloned());
        combined
    }

    /// `ResolvedDynamicConnection.aggregator_input_name`: `{source_output}From{source_name}`.
    pub fn aggregator_input_name(&self) -> String {
        format!("{}{}{}", self.source_output, AGGREGATOR_INPUT_SUFFIX, port_name_part(&self.source_name))
    }

    /// `ResolvedDynamicConnection.dispatch_output_name`: the port the control signal is published on, or `None`.
    pub fn dispatch_output_name(&self) -> Option<String> {
        let dispatch = self.dispatch.as_ref()?;
        let participant = port_name_part(&self.source_name);
        match &dispatch.target_input {
            Some(target_input) => Some(format!("DispatchTo{participant}_{target_input}")),
            None => Some(format!("DispatchFor{participant}_{}", self.source_output)),
        }
    }

    /// `ResolvedDynamicConnection.order_key`: weight, then participant name, then participant output.
    pub fn order_key(weight: i64, source_name: &str, source_output: &str) -> (i64, String, String) {
        (weight, source_name.to_string(), source_output.to_string())
    }

    /// `ResolvedDynamicConnection.sort_key`: the deterministic ordering key of a target's connections.
    pub fn sort_key(&self) -> (i64, String, String) {
        Self::order_key(self.weight, &self.source_name, &self.source_output)
    }

    /// `ResolvedDynamicConnection.describe`: the one-line rendering of the connection a refusal names.
    pub fn describe(&self) -> String {
        format!(
            "'{}.{}' -> '{}' (weight {}, from {})",
            self.source_name, self.source_output, self.target_name, self.weight, self.origin
        )
    }
}

/// `ResolvedDynamicWire`: one field-level wire feed resolution asks the wiring stage to make.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ResolvedDynamicWire {
    /// The producing component's name in the file.
    pub source_name: String,
    /// The producing port's field name.
    pub source_output: String,
    /// The consuming component's name in the file.
    pub target_name: String,
    /// The consuming port's field name.
    pub target_input: String,
    /// The description of the item the wire came from.
    pub origin: String,
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A participant's name in the file with an address separator still yields an identifier in both templates.
    #[test]
    fn derived_port_names_normalize_the_file_name() {
        let connection = ResolvedDynamicConnection {
            source_name: String::from("pv-east-PVSystem"),
            source_output: String::from("ElectricityOutput"),
            source_port: OutputPort {
                field_name: String::from("ElectricityOutput"),
                load_type: String::from("ELECTRICITY"),
                unit: String::from("WATT"),
                unit_value: String::from("W"),
                source_component_class: None,
            },
            target_name: String::from("meter"),
            component_type: None,
            flow_tags: vec![],
            weight: 999,
            channel: DynamicConnectionChannel {
                key: String::from("production"),
                tags: BTreeSet::new(),
                load_type: String::from("ELECTRICITY"),
                unit: String::from("WATT"),
                unit_value: String::from("W"),
                dispatch: DispatchRule::Forbidden,
                dispatch_tags: BTreeSet::new(),
            },
            origin: String::from("the feed"),
            dispatch: Some(ResolvedDispatch { target_input: Some(String::from("Set")), tags: vec![] }),
        };
        assert_eq!(connection.aggregator_input_name(), "ElectricityOutputFrompv_east_PVSystem");
        assert_eq!(connection.dispatch_output_name().as_deref(), Some("DispatchTopv_east_PVSystem_Set"));
    }

    /// A dispatch block without a target input takes the recorded-signal template.
    #[test]
    fn a_recorded_dispatch_uses_the_output_in_its_name() {
        let mut connection = ResolvedDynamicConnection {
            source_name: String::from("Battery"),
            source_output: String::from("AcBatteryPowerUsed"),
            source_port: OutputPort {
                field_name: String::from("AcBatteryPowerUsed"),
                load_type: String::from("ELECTRICITY"),
                unit: String::from("WATT"),
                unit_value: String::from("W"),
                source_component_class: None,
            },
            target_name: String::from("ems"),
            component_type: None,
            flow_tags: vec![],
            weight: 6,
            channel: DynamicConnectionChannel {
                key: String::from("storage"),
                tags: BTreeSet::new(),
                load_type: String::from("ELECTRICITY"),
                unit: String::from("WATT"),
                unit_value: String::from("W"),
                dispatch: DispatchRule::Required,
                dispatch_tags: BTreeSet::new(),
            },
            origin: String::from("the feed"),
            dispatch: Some(ResolvedDispatch { target_input: None, tags: vec![] }),
        };
        assert_eq!(connection.dispatch_output_name().as_deref(), Some("DispatchForBattery_AcBatteryPowerUsed"));
        connection.dispatch = None;
        assert_eq!(connection.dispatch_output_name(), None);
    }
}
