//! `hisim/dynamic_component.py` and `hisim/config/channels.py`: the device-heat channel of a whole building.
//!
//! `DynamicComponent.get_dynamic_inputs` selects the grown inputs carrying every searched tag and sorts them by
//! `(weight, source component name, source output name)`, stably. `get_channel_inputs` asks for the tags of one
//! declared channel, sorted by their Python member names. The hand-over's typed `dynamic_inputs`,
//! `dynamic_outputs` and `input_sources` (`hisim_component::Handover::dynamic_ports`) hold everything those lookups
//! read; no name list of Python's internals travels with the hand-over.

use hisim_component::channels::DispatchRule;
use hisim_component::loadtypes::{InandOutputType, LoadTypes, Units};
use hisim_component::{DynamicInput, DynamicPorts, Handover, InputPort, Refusal};

use crate::energy_ports::{EnergyPortSpec, CHANNEL_ENERGY_PORT};

/// `Building.DEVICE_HEAT_CHANNEL`: the stable key of the heat devices' channel.
pub const DEVICE_HEAT_CHANNEL: &str = "device_heat";
/// `InandOutputType.HEAT_TO_BUILDING`: the one wiring tag of the channel, as the shared enum member.
pub const DEVICE_HEAT_TAG: InandOutputType = InandOutputType::HeatToBuilding;

/// `DynamicConnectionChannel`: one entry of an aggregator's declared vocabulary of flows, as `Building.CHANNELS`
/// states it: what a feed is, what an input of it carries, and whether the aggregator sends anything back.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct DynamicConnectionChannel {
    /// The stable key `get_channel_inputs` looks the channel up by.
    pub key: &'static str,
    /// The tags an input must all carry to belong to the channel.
    pub tags: &'static [&'static str],
    /// The channel's `LoadTypes` member.
    pub load_type: LoadTypes,
    /// The channel's `Units` member.
    pub unit: Units,
    /// Whether the channel's participants receive a dispatch signal.
    pub dispatch: DispatchRule,
    /// The tags a dispatch signal of the channel carries.
    pub dispatch_tags: &'static [&'static str],
    /// The energy port every input the channel grows carries.
    pub energy_port: Option<EnergyPortSpec>,
}

/// `Building.CHANNELS`: the one flow the building grows inputs for; it reads heat and sends nothing back.
pub const CHANNELS: [DynamicConnectionChannel; 1] = [DynamicConnectionChannel {
    key: DEVICE_HEAT_CHANNEL,
    tags: &[DEVICE_HEAT_TAG.qualified_name()],
    load_type: LoadTypes::Any,
    unit: Units::Watt,
    dispatch: DispatchRule::Forbidden,
    dispatch_tags: &[],
    energy_port: Some(CHANNEL_ENERGY_PORT),
}];

/// `sorted(channel.tags, key=lambda tag: tag.name)`, as a declaration writes a channel's tags.
pub fn channel_tag_names(channel: &DynamicConnectionChannel) -> Vec<String> {
    sorted_tag_names(channel.tags)
}

/// `sorted(channel.dispatch_tags, key=lambda tag: tag.name)`, as `channel_entry` writes them.
pub fn dispatch_tag_names(channel: &DynamicConnectionChannel) -> Vec<String> {
    sorted_tag_names(channel.dispatch_tags)
}

/// Wiring tags sorted by their Python enum member name, the part after `"<enum class>."`.
fn sorted_tag_names(tags: &[&'static str]) -> Vec<String> {
    let mut sorted = tags.to_vec();
    sorted.sort_by(|left, right| python_tag_name(left).cmp(python_tag_name(right)));
    sorted.into_iter().map(str::to_string).collect()
}

/// `tags_search_and_compare`: whether an input carries every tag a lookup searches for.
pub fn tags_search_and_compare(tags_to_search: &[&str], input: &DynamicInput) -> bool {
    tags_to_search.iter().all(|tag| input.has_tag(tag))
}

/// `DynamicComponent.get_dynamic_inputs`: the grown inputs carrying all the tags, in their summation order.
///
/// Python's `list.sort` is stable, and so is Rust's `sort_by`. `ResolvedDynamicConnection.order_key` is weight,
/// the runtime source component name, then the source output name; a missing name sorts as the empty string, as
/// Python's `src_object_name or ""` does.
pub fn get_dynamic_inputs<'a>(inputs: &'a [DynamicInput], tags: &[&str]) -> Vec<&'a DynamicInput> {
    let mut matches: Vec<&DynamicInput> = inputs.iter().filter(|input| tags_search_and_compare(tags, input)).collect();
    matches.sort_by(|left, right| summation_sort_key(left).cmp(&summation_sort_key(right)));
    matches
}

/// `ResolvedDynamicConnection.order_key` through `DynamicComponent._summation_sort_key`.
fn summation_sort_key(input: &DynamicInput) -> (i64, &str, &str) {
    (input.weight, input.source_object_name.as_deref().unwrap_or(""), input.source_field_name.as_deref().unwrap_or(""))
}

/// `DynamicComponent.get_channel`: one of `Building.CHANNELS`, by its stable key.
///
/// # Errors
/// A `ChannelDeclarationError` refusal, with Python's message, for a key the class does not declare.
pub fn get_channel(key: &str) -> Result<&'static DynamicConnectionChannel, Refusal> {
    CHANNELS.iter().find(|channel| channel.key == key).ok_or_else(|| {
        let declared: Vec<String> = CHANNELS.iter().map(|channel| format!("'{}'", channel.key)).collect();
        Refusal::new(
            "ChannelDeclarationError",
            format!(
                "hisim.components.building.building.Building declares no dynamic-connection channel '{key}'; its \
                 channels are [{}].",
                declared.join(", ")
            ),
        )
    })
}

/// `DynamicComponent.get_channel_inputs`: the inputs of one channel, in `get_dynamic_inputs`' summation order.
///
/// `get_channel_inputs` sorts the channel's tags by each Python enum member's name before asking for them. The
/// building's channel declares one tag, so that sort leaves the one query unchanged.
///
/// # Errors
/// A `ChannelDeclarationError` refusal for a key the class does not declare.
pub fn get_channel_inputs<'a>(ports: &DynamicPorts<'a>, key: &str) -> Result<Vec<&'a DynamicInput>, Refusal> {
    let channel = get_channel(key)?;
    let mut tags: Vec<&str> = channel.tags.to_vec();
    tags.sort_by_key(|tag| python_tag_name(tag));
    Ok(get_dynamic_inputs(ports.inputs, &tags))
}

/// A wiring tag's Python enum member name, the part after `"<enum class>."`.
fn python_tag_name(tag: &str) -> &str {
    tag.rsplit_once('.').map_or(tag, |(_, member)| member)
}

/// Bind the device-heat channel's inputs to their positions, in the channel's summation order.
///
/// `InputPort::bind` takes a `'static` name, while a dynamic input's name reaches the component only in the
/// hand-over; the handful of names is therefore held for the lifetime of the run, as Python holds the ports
/// themselves.
///
/// # Errors
/// A `ChannelDeclarationError` refusal for an undeclared key, or a `ValueError` if the hand-over declares no input
/// of one of the channel's names.
pub fn channel_inputs(handover: &Handover, ports: &DynamicPorts<'_>) -> Result<Vec<InputPort>, Refusal> {
    let inputs = get_channel_inputs(ports, DEVICE_HEAT_CHANNEL)?;
    inputs
        .iter()
        .map(|input| {
            let held: &'static str = Box::leak(input.field_name.clone().into_boxed_str());
            InputPort::bind(handover, held)
        })
        .collect()
}
