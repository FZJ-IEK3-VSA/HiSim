//! `hisim/dynamic_component.py` and `hisim/config/channels.py`: a dynamic component's ports as wired, and the
//! channel lookups `GasMeter.sort_inputs_by_channel` makes on them.
//!
//! `DynamicComponent.get_dynamic_inputs` selects the grown inputs carrying every searched tag and stably sorts them
//! by `ResolvedDynamicConnection.order_key` — weight, then the source component's runtime name (an unnamed one as the
//! empty string), then the source output's name. `get_channel_inputs` asks for one of `GasMeter.CHANNELS`' tag sets,
//! sorted by the Python member names. The order is the order a channel's values are summed in, so its bits depend on
//! it. The hand-over's typed `dynamic_inputs`, `dynamic_outputs` and `input_sources`
//! (`hisim_component::Handover::dynamic_ports`) hold everything those lookups read.
//!
//! An input's `ComponentInput.fullname` is built as `hisim/component.py` builds it; the refusal of a unit mismatch
//! names instead the source component and output the wire came from.

use hisim_component::{ComponentInput, DynamicInput, DynamicPorts, Handover, InputSource, Refusal, WireEnum};

use crate::loadtypes::{LoadTypes, Units, GAS_CONSUMPTION_UNCONTROLLED_TAG, GAS_PRODUCTION_TAG, MASS_FLOW_TAG};

/// `GasMeter.PRODUCTION_CHANNEL`: gas a participant makes, as an energy per step in Wh.
pub const PRODUCTION_CHANNEL: &str = "production";
/// `GasMeter.CONSUMPTION_UNCONTROLLED_CHANNEL`: gas a participant burns, as an energy per step in Wh.
pub const CONSUMPTION_UNCONTROLLED_CHANNEL: &str = "consumption_uncontrolled";
/// `GasMeter.CONSUMPTION_MASS_FLOW_CHANNEL`: gas a participant burns, as a mass flow in kg/s.
pub const CONSUMPTION_MASS_FLOW_CHANNEL: &str = "consumption_mass_flow";
/// `GasMeter.PRODUCTION_MASS_FLOW_CHANNEL`: gas a participant makes, as a mass flow in kg/s.
pub const PRODUCTION_MASS_FLOW_CHANNEL: &str = "production_mass_flow";
/// `GasMeter.get_full_classname()`, in the refusal of an undeclared channel.
pub const GAS_METER_FULL_CLASSNAME: &str = "hisim.components.gas_meter.GasMeter";

/// `DispatchRule`: whether a channel sends a signal back to its participants.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DispatchRule {
    /// `FORBIDDEN`: the meter only measures; every one of its four channels uses this rule.
    Forbidden,
}

/// `DynamicConnectionChannel`: one entry of an aggregator's declared vocabulary of flows.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct DynamicConnectionChannel {
    /// The stable key `get_channel_inputs` looks the channel up by.
    pub key: &'static str,
    /// The tags a feed must all carry to belong to the channel, spelled as the hand-over spells them.
    pub tags: &'static [&'static str],
    /// `LoadTypes` member of the channel's inputs: the wildcard, since the gas is the meter's own configuration.
    pub load_type: LoadTypes,
    /// `Units` member of the channel's inputs: Wh for the plain channels, kg/s for the mass-flow ones.
    pub unit: Units,
    /// Whether the channel dispatches a signal back to its participants.
    pub dispatch: DispatchRule,
}

/// `GasMeter.CHANNELS`: production, uncontrolled consumption, then the two mass-flow channels, in Python's order.
///
/// A mass-flow channel's tag set is the wider of the two: its feeds carry the plain consumption or production tag
/// too, so `get_channel_inputs` on a plain channel returns them and `sort_inputs_by_channel` takes them out again.
pub const CHANNELS: [DynamicConnectionChannel; 4] = [
    DynamicConnectionChannel {
        key: PRODUCTION_CHANNEL,
        tags: &[GAS_PRODUCTION_TAG],
        load_type: LoadTypes::Any,
        unit: Units::WattHour,
        dispatch: DispatchRule::Forbidden,
    },
    DynamicConnectionChannel {
        key: CONSUMPTION_UNCONTROLLED_CHANNEL,
        tags: &[GAS_CONSUMPTION_UNCONTROLLED_TAG],
        load_type: LoadTypes::Any,
        unit: Units::WattHour,
        dispatch: DispatchRule::Forbidden,
    },
    DynamicConnectionChannel {
        key: CONSUMPTION_MASS_FLOW_CHANNEL,
        tags: &[GAS_CONSUMPTION_UNCONTROLLED_TAG, MASS_FLOW_TAG],
        load_type: LoadTypes::Any,
        unit: Units::KgPerSec,
        dispatch: DispatchRule::Forbidden,
    },
    DynamicConnectionChannel {
        key: PRODUCTION_MASS_FLOW_CHANNEL,
        tags: &[GAS_PRODUCTION_TAG, MASS_FLOW_TAG],
        load_type: LoadTypes::Any,
        unit: Units::KgPerSec,
        dispatch: DispatchRule::Forbidden,
    },
];

/// One grown input the wiring created, bound to its position in `input_names` and to the output it reads.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct WiredInput<'a> {
    /// The grown input's bookkeeping entry, with its own load type and unit, tags, weight and source names.
    pub input: &'a DynamicInput,
    /// `ComponentInput.fullname`: `"<component name> # <field name>"`.
    pub fullname: ComponentInput,
    /// The input's position in `input_names` and in every call's `inputs`.
    pub position: usize,
    /// The far end of the input's wire, in the order of `input_names`.
    pub source: &'a InputSource,
    /// Whether the wiring connected the input to an output (`source_output is not None`).
    pub connected: bool,
    /// `ComponentInput.unit`: the input's own unit, which `sort_inputs_by_channel` compares with its channel's.
    pub unit: Units,
}

impl<'a> WiredInput<'a> {
    /// `ComponentInput.src_object_name`, or the wiring's source name, or Python's `None` for neither.
    pub fn source_object_name(&self) -> &str {
        self.source.source_object_name.as_deref().or(self.input.source_object_name.as_deref()).unwrap_or("None")
    }

    /// `ComponentInput.src_field_name`, or the wiring's source output name, or Python's `None` for neither.
    pub fn source_field_name(&self) -> &str {
        self.source.source_field_name.as_deref().or(self.input.source_field_name.as_deref()).unwrap_or("None")
    }
}

/// Bind every grown input to its position and to what it reads, in the order the wiring created it.
///
/// `standin.grow_dynamic_inputs` resolves a port's own unit with `lt.Units[entry["unit"]]` before any step; an
/// unknown member name is refused here with Python's `KeyError`.
///
/// # Errors
/// A `ValueError` refusal if a grown input's name is not among `input_names`, or a name has no source or connection
/// flag; a `KeyError` refusal if its unit names no `lt.Units` member.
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
        let unit =
            Units::from_wire(&input.unit).ok_or_else(|| Refusal::new("KeyError", format!("'{}'", input.unit)))?;
        wired.push(WiredInput {
            input,
            fullname: ComponentInput::new(&handover.component_name, &input.field_name),
            position,
            source,
            connected,
            unit,
        });
    }
    Ok(wired)
}

/// `tags_search_and_compare`: whether a grown input carries every tag a lookup searches for.
pub fn tags_search_and_compare(tags_to_search: &[&str], input: &DynamicInput) -> bool {
    tags_to_search.iter().all(|tag| input.has_tag(tag))
}

/// `DynamicComponent.get_dynamic_inputs`: the grown inputs carrying all the tags, in their summation order.
///
/// Python's `list.sort` is stable, and so is Rust's `sort_by`. The key is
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

/// `DynamicComponent.get_channel`: one of `GasMeter.CHANNELS`, by its stable key.
///
/// # Errors
/// A `ChannelDeclarationError` refusal, with Python's message, for a key the class does not declare.
pub fn get_channel(key: &str) -> Result<&'static DynamicConnectionChannel, Refusal> {
    CHANNELS.iter().find(|channel| channel.key == key).ok_or_else(|| {
        let declared: Vec<String> = CHANNELS.iter().map(|channel| format!("'{}'", channel.key)).collect();
        Refusal::new(
            "ChannelDeclarationError",
            format!(
                "{GAS_METER_FULL_CLASSNAME} declares no dynamic-connection channel '{key}'; its channels are [{}].",
                declared.join(", ")
            ),
        )
    })
}

/// `DynamicComponent.get_channel_inputs`: the inputs of one channel, in `get_dynamic_inputs`' summation order.
///
/// `get_channel_inputs` sorts the channel's tags by each Python enum member's name before asking for them.
/// Membership is all the lookup reads, so that sort changes no answer; it is kept because the port is a mirror.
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
