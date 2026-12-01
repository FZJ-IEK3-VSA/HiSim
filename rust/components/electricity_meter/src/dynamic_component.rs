//! `hisim/dynamic_component.py`, `hisim/config/channels.py` and `ElectricityMeter`'s class constants as the
//! electricity meter's whole hand-over carries them: the grown ports, what each input reads and the lookups that order
//! them. Every load type, unit, tag and dispatch rule is named by a member of the shared crate's generated enums,
//! never spelled here; [`FLOW_TAG_OF_ROLE`] is the class's own mapping of a port's role to its flow tag.
//!
//! `DynamicComponent.get_dynamic_inputs` selects the grown inputs carrying every searched tag and sorts them by
//! `(weight, source component name, source output name)`, stably, in that order. `get_channel_inputs` asks for the
//! tags of one declared channel, sorted by their Python member names. `get_all_dynamic_outputs` selects grown
//! outputs by the same weight and tag subset, in creation order. The hand-over's typed `dynamic_inputs`,
//! `dynamic_outputs` and `input_sources` (`hisim_component::Handover::dynamic_ports`) hold everything those lookups read.
//!
//! The meter's two channels forbid dispatch: it is a pure aggregator, and no other component reads its outputs. An
//! input's `ComponentInput.fullname` is built as `hisim/component.py` builds it; a refusal instead names the source
//! component and output the wire came from.

use hisim_component::channels::DispatchRule;
use hisim_component::loadtypes::{ComponentType, EnergyRole, LoadTypes, Units};
use hisim_component::{
    ComponentInput, DynamicInput, DynamicOutput, DynamicPorts, EnergyPort, Handover, InputSource, Refusal,
};

/// `ElectricityMeter.get_full_classname()`, in the refusal of an undeclared channel.
pub use crate::declaration::FULL_CLASS_NAME as ELECTRICITY_METER_FULL_CLASSNAME;
/// `DynamicConnectionChannel.MONITORED_ONLY_WEIGHT`, the shared crate's one spelling of it.
pub use hisim_component::declaration::MONITORED_ONLY_WEIGHT;
/// `InandOutputType`, the Python enum of the two flow tags `ElectricityMeter.FLOW_TAG_OF_ROLE` maps roles to.
pub use hisim_component::loadtypes::InandOutputType as FlowTag;

/// `ElectricityMeter.PRODUCTION_CHANNEL`: the stable key of the production channel.
pub const PRODUCTION_CHANNEL: &str = "production";
/// `ElectricityMeter.CONSUMPTION_UNCONTROLLED_CHANNEL`: the stable key of the consumption channel.
pub const CONSUMPTION_UNCONTROLLED_CHANNEL: &str = "consumption_uncontrolled";
/// `InandOutputType.ELECTRICITY_PRODUCTION`, spelled as a wiring tag.
pub const ELECTRICITY_PRODUCTION_TAG: &str = FlowTag::ElectricityProduction.qualified_name();
/// `InandOutputType.ELECTRICITY_CONSUMPTION_UNCONTROLLED`, spelled as a wiring tag.
pub const ELECTRICITY_CONSUMPTION_UNCONTROLLED_TAG: &str = FlowTag::ElectricityConsumptionUncontrolled.qualified_name();
/// `ComponentType.BUILDINGS`, spelled as a wiring tag.
pub const BUILDINGS_TAG: &str = ComponentType::Buildings.qualified_name();

/// `ElectricityMeter.FLOW_TAG_OF_ROLE`: the flow tag of the two roles a meter reads, in the Python mapping's order.
pub const FLOW_TAG_OF_ROLE: [(EnergyRole, FlowTag); 2] = [
    (EnergyRole::Consumption, FlowTag::ElectricityConsumptionUncontrolled),
    (EnergyRole::Production, FlowTag::ElectricityProduction),
];

/// The flow tag [`FLOW_TAG_OF_ROLE`] gives a role, `None` for a loss or a stored change.
pub fn flow_tag_of_role(role: EnergyRole) -> Option<FlowTag> {
    FLOW_TAG_OF_ROLE.iter().find(|(known, _)| *known == role).map(|(_, tag)| *tag)
}

/// `EnergyRole.flow_tag()`: the meter's own lookup of a port's role through [`FLOW_TAG_OF_ROLE`].
pub trait FlowTagOfRole {
    /// The flow tag this role's electricity port is read with, or `None` if the meter never reads the role.
    fn flow_tag(self) -> Option<FlowTag>;
}

impl FlowTagOfRole for EnergyRole {
    fn flow_tag(self) -> Option<FlowTag> {
        flow_tag_of_role(self)
    }
}

/// `DynamicConnectionChannel`: one entry of an aggregator's declared vocabulary of flows.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct DynamicConnectionChannel {
    /// The stable key `get_channel_inputs` looks the channel up by.
    pub key: &'static str,
    /// The tags a feed must all carry to belong to the channel, spelled as the hand-over spells them.
    pub tags: &'static [&'static str],
    /// `LoadTypes` member of the channel's inputs.
    pub load_type: LoadTypes,
    /// `Units` member of the channel's inputs.
    pub unit: Units,
    /// Whether the channel dispatches a signal back to its participants.
    pub dispatch: DispatchRule,
    /// The tags a dispatch signal carries; empty for a channel forbidden to dispatch.
    pub dispatch_tags: &'static [&'static str],
}

/// `ElectricityMeter.CHANNELS`: production first, then uncontrolled consumption, both forbidden to dispatch.
pub const CHANNELS: [DynamicConnectionChannel; 2] = [
    DynamicConnectionChannel {
        key: PRODUCTION_CHANNEL,
        tags: &[ELECTRICITY_PRODUCTION_TAG],
        load_type: LoadTypes::Electricity,
        unit: Units::Watt,
        dispatch: DispatchRule::Forbidden,
        dispatch_tags: &[],
    },
    DynamicConnectionChannel {
        key: CONSUMPTION_UNCONTROLLED_CHANNEL,
        tags: &[ELECTRICITY_CONSUMPTION_UNCONTROLLED_TAG],
        load_type: LoadTypes::Electricity,
        unit: Units::Watt,
        dispatch: DispatchRule::Forbidden,
        dispatch_tags: &[],
    },
];

/// One grown input the wiring created, bound to its position in `input_names` and to the output it reads.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct WiredInput<'a> {
    /// The grown input's bookkeeping entry, with its tags, weight and source names.
    pub input: &'a DynamicInput,
    /// `ComponentInput.fullname`: `"<component name> # <field name>"`.
    pub fullname: ComponentInput,
    /// The input's position in `input_names` and in every call's `inputs`.
    pub position: usize,
    /// The far end of the input's wire, in the order of `input_names`.
    pub source: &'a InputSource,
    /// Whether the wiring connected the input to an output (`source_output is not None`).
    pub connected: bool,
}

impl<'a> WiredInput<'a> {
    /// The energy port of the output this input reads, or `None` for an unconnected input or a port it does not declare.
    ///
    /// `hisim.rust_engine.standin.connect_recorded_sources` leaves `source_output` unset when the hand-over records
    /// no `load_type`, and a whole component's replay leaves it unset for an input `connected_inputs` marks false.
    pub fn source_energy_port(&self) -> Option<&'a EnergyPort> {
        if self.connected && self.source.load_type.is_some() {
            self.source.energy_port.as_ref()
        } else {
            None
        }
    }

    /// `"<source component>.<source output>"`, as a meter's refusal names a feed; Python writes `None` for a missing name.
    pub fn source_description(&self) -> String {
        let source_object_name = self.input.source_object_name.as_deref().unwrap_or("None");
        let source_field_name = self.input.source_field_name.as_deref().unwrap_or("None");
        format!("{source_object_name}.{source_field_name}")
    }
}

/// Bind every grown input to its position and to what it reads, in the order the wiring created it.
///
/// # Errors
/// A `ValueError` refusal if a grown input's name is not among `input_names`, or a name has no source or connection
/// flag: the hand-over then does not describe the ports a step will receive.
pub fn wired_inputs<'a>(handover: &Handover, ports: DynamicPorts<'a>) -> Result<Vec<WiredInput<'a>>, Refusal> {
    let mut wired = Vec::with_capacity(ports.inputs.len());
    for input in ports.inputs {
        let position = handover.input_names.iter().position(|name| name == &input.field_name).ok_or_else(|| {
            Refusal::value_error(format!(
                "The hand-over of {} grows the dynamic input {} but does not name it among its inputs.",
                handover.component_name, input.field_name
            ))
        })?;
        let source = ports.sources.get(position).ok_or_else(|| {
            Refusal::value_error(format!(
                "The hand-over of {} names {} inputs but no source for {}.",
                handover.component_name,
                handover.input_names.len(),
                input.field_name
            ))
        })?;
        let connected = *handover.connected_inputs.get(position).ok_or_else(|| {
            Refusal::value_error(format!(
                "The hand-over of {} names {} inputs but no connection flag for {}.",
                handover.component_name,
                handover.input_names.len(),
                input.field_name
            ))
        })?;
        wired.push(WiredInput {
            input,
            fullname: ComponentInput::new(&handover.component_name, &input.field_name),
            position,
            source,
            connected,
        });
    }
    Ok(wired)
}

/// `tags_search_and_compare`: whether a port carries every tag a lookup searches for.
pub fn tags_search_and_compare(tags_to_search: &[&str], input: &DynamicInput) -> bool {
    tags_to_search.iter().all(|tag| input.has_tag(tag))
}

/// `search_and_compare`: whether an output's weight and tags agree with a dispatch lookup's query.
pub fn search_and_compare(
    weight_to_search: i64,
    weight_of_component: i64,
    tags_to_search: &[&str],
    output: &DynamicOutput,
) -> bool {
    if weight_to_search != weight_of_component {
        return false;
    }
    tags_to_search.iter().all(|tag| output.has_tag(tag))
}

/// `DynamicComponent.get_dynamic_inputs`: the grown inputs carrying all the tags, in their summation order.
///
/// Python's `list.sort` is stable, and so is Rust's `sort_by`. The key follows
/// `ResolvedDynamicConnection.order_key`: weight, the runtime source component name, then the source output name.
/// An input without a source name sorts as the empty string, as Python's `src_object_name or ""` does.
pub fn get_dynamic_inputs<'a>(inputs: &[WiredInput<'a>], tags: &[&str]) -> Vec<WiredInput<'a>> {
    let mut matches: Vec<WiredInput<'a>> =
        inputs.iter().filter(|element| tags_search_and_compare(tags, element.input)).cloned().collect();
    matches.sort_by(|left, right| summation_sort_key(left).cmp(&summation_sort_key(right)));
    matches
}

/// `ResolvedDynamicConnection.order_key` through `DynamicComponent._summation_sort_key`: weight, source, output.
fn summation_sort_key<'a>(element: &WiredInput<'a>) -> (i64, &'a str, &'a str) {
    (
        element.input.weight,
        element.input.source_object_name.as_deref().unwrap_or(""),
        element.input.source_field_name.as_deref().unwrap_or(""),
    )
}

/// `DynamicComponent.get_channel`: one of `ElectricityMeter.CHANNELS`, by its stable key.
///
/// # Errors
/// A `ChannelDeclarationError` refusal, with Python's message, for a key the class does not declare.
pub fn get_channel(key: &str) -> Result<&'static DynamicConnectionChannel, Refusal> {
    CHANNELS.iter().find(|channel| channel.key == key).ok_or_else(|| {
        let declared: Vec<String> = CHANNELS.iter().map(|channel| format!("'{}'", channel.key)).collect();
        Refusal::new(
            "ChannelDeclarationError",
            format!(
                "{ELECTRICITY_METER_FULL_CLASSNAME} declares no dynamic-connection channel '{key}'; its channels are \
                 [{}].",
                declared.join(", ")
            ),
        )
    })
}

/// `DynamicComponent.get_channel_inputs`: the inputs of one channel, in `get_dynamic_inputs`' summation order.
///
/// `get_channel_inputs` sorts the channel's tags by each Python enum member's name before asking for them. Both of
/// the meter's channels declare one tag, so that sort leaves their one query unchanged.
///
/// # Errors
/// A `ChannelDeclarationError` refusal for a key the class does not declare.
pub fn get_channel_inputs<'a>(inputs: &[WiredInput<'a>], key: &str) -> Result<Vec<WiredInput<'a>>, Refusal> {
    let channel = get_channel(key)?;
    let mut tags: Vec<&str> = channel.tags.to_vec();
    tags.sort_by_key(|tag| python_tag_name(tag));
    Ok(get_dynamic_inputs(inputs, &tags))
}

/// A wiring tag's Python enum member name, the part after `"<enum class>."`.
fn python_tag_name(tag: &str) -> &str {
    tag.rsplit_once('.').map_or(tag, |(_, member)| member)
}

/// `DynamicComponent.get_first_dynamic_output`: the first grown output of a weight and tag subset, or `None`.
pub fn get_first_dynamic_output<'a>(
    outputs: &'a [DynamicOutput],
    tags: &[&str],
    weight_counter: i64,
) -> Option<&'a DynamicOutput> {
    outputs.iter().find(|output| search_and_compare(weight_counter, output.weight, tags, output))
}

/// `DynamicComponent.get_all_dynamic_outputs`: every grown output of a weight and tag subset, in creation order.
pub fn get_all_dynamic_outputs<'a>(
    outputs: &'a [DynamicOutput],
    tags: &[&str],
    weight_counter: i64,
) -> Vec<&'a DynamicOutput> {
    outputs.iter().filter(|output| search_and_compare(weight_counter, output.weight, tags, output)).collect()
}
