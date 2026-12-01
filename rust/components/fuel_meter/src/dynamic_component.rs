//! `hisim/dynamic_component.py` and `hisim/config/channels.py`: a dynamic component's grown ports and the three
//! lookups the fuel meter's first step makes on them, in the order Python returns them.
//!
//! `FuelMeter.i_simulate` asks `get_channel_inputs("consumption_uncontrolled")` for the inputs of its one declared
//! channel. A whole component's hand-over carries the ports as wired (`hisim.rust_engine.twins.ports_as_wired`): the
//! grown inputs and outputs in the order they were created, each with its tags and weight, and for every input the
//! far end of its wire. [`wired_inputs`] binds those names to their positions in the step's value lists once. From
//! there [`get_channel_inputs`] looks the channel up in [`CHANNELS`] and [`get_dynamic_inputs`] returns the inputs
//! carrying all of its tags, stably sorted by `ResolvedDynamicConnection.order_key`: weight, source component name,
//! then source output name. Python sums exactly that list, so its order decides the bits of every step.
//!
//! The channel's load type, unit and dispatch rule belong to the wiring layer, which already grew the ports; the
//! lookups read tags alone. An input with other tags is grown but never counted.

use hisim_component::{ComponentInput, DynamicInput, DynamicPorts, Handover, InputSource, Refusal};

use crate::loadtypes::{HEAT_CONSUMPTION_TAG, WATT_HOUR_UNIT};
use crate::ports::NamedInput;

/// `FuelMeter.CONSUMPTION_UNCONTROLLED_CHANNEL`: the stable key of the meter's one channel.
pub const CONSUMPTION_UNCONTROLLED_CHANNEL: &str = "consumption_uncontrolled";

/// `DynamicConnectionChannel.MONITORED_ONLY_WEIGHT`: a feed that is read but never dispatched to.
pub const MONITORED_ONLY_WEIGHT: i64 = 999;

/// `FuelMeter.get_full_classname()`, in the refusal of an undeclared channel.
pub const FUEL_METER_FULL_CLASSNAME: &str = "hisim.components.fuel_meter.FuelMeter";

/// `DispatchRule`: whether a channel sends a signal back to its participants.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DispatchRule {
    /// `FORBIDDEN`: a meter measures and never controls; its one channel uses this rule.
    Forbidden,
}

/// `DynamicConnectionChannel`: one entry of an aggregator's declared vocabulary of flows.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct DynamicConnectionChannel {
    /// The stable key `get_channel_inputs` looks the channel up by.
    pub key: &'static str,
    /// The tags a feed must all carry to belong to the channel, spelled as the hand-over spells them.
    pub tags: &'static [&'static str],
    /// `LoadTypes` member name of the channel's inputs.
    pub load_type: &'static str,
    /// `Units` member name of the channel's inputs.
    pub unit: &'static str,
    /// Whether the channel dispatches a signal back to its participants.
    pub dispatch: DispatchRule,
}

/// `FuelMeter.CHANNELS`: the one flow this meter understands, tagged `HEAT_CONSUMPTION`, in watt-hours.
pub const CHANNELS: [DynamicConnectionChannel; 1] = [DynamicConnectionChannel {
    key: CONSUMPTION_UNCONTROLLED_CHANNEL,
    tags: &[HEAT_CONSUMPTION_TAG],
    load_type: "ANY",
    unit: WATT_HOUR_UNIT,
    dispatch: DispatchRule::Forbidden,
}];

/// One grown input the wiring created, bound to its position in `input_names` and to the output it reads.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct WiredInput<'a> {
    /// The grown input's bookkeeping entry, with its tags, weight and source names.
    pub input: &'a DynamicInput,
    /// `ComponentInput.fullname`: `"<component name> # <field name>"`.
    pub fullname: ComponentInput,
    /// The input's position in the step's `inputs`, and whether its wire was connected.
    pub port: NamedInput,
    /// The far end of the input's wire, in the order of `input_names`.
    pub source: &'a InputSource,
}

impl WiredInput<'_> {
    /// `"<source component>.<source output>"`, as a wiring description names a feed; Python writes `None` for a
    /// missing name.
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
            port: NamedInput::at(position, connected),
            source,
        });
    }
    Ok(wired)
}

/// `tags_search_and_compare`: whether a port carries every tag a lookup searches for.
pub fn tags_search_and_compare(tags_to_search: &[&str], input: &DynamicInput) -> bool {
    tags_to_search.iter().all(|tag| input.has_tag(tag))
}

/// `DynamicComponent.get_dynamic_inputs`: the grown inputs carrying all of the tags, in their summation order.
///
/// Python's `list.sort` is stable, and so is Rust's `sort_by`. The key follows
/// `ResolvedDynamicConnection.order_key`: weight, the runtime source component name, then the source output name.
/// An input without a source name or output name sorts as the empty string, as Python's `src_object_name or ""` does
/// for an unconnected feed.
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

/// `DynamicComponent.get_channel`: one of `FuelMeter.CHANNELS`, by its stable key.
///
/// # Errors
/// A `ChannelDeclarationError` refusal, with Python's message, for a key the class does not declare.
pub fn get_channel(key: &str) -> Result<&'static DynamicConnectionChannel, Refusal> {
    CHANNELS.iter().find(|channel| channel.key == key).ok_or_else(|| {
        let declared: Vec<String> = CHANNELS.iter().map(|channel| format!("'{}'", channel.key)).collect();
        Refusal::new(
            "ChannelDeclarationError",
            format!(
                "{FUEL_METER_FULL_CLASSNAME} declares no dynamic-connection channel '{key}'; its channels are [{}].",
                declared.join(", ")
            ),
        )
    })
}

/// `DynamicComponent.get_channel_inputs`: the inputs of one channel, in `get_dynamic_inputs`' summation order.
///
/// `get_channel_inputs` sorts the channel's tags by each Python enum member's name before asking for them. The fuel
/// meter's one channel declares one tag, so that sort leaves its one query unchanged.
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

#[cfg(test)]
mod tests {
    use hisim_component::{DynamicInput, InputSource};

    use super::*;

    /// Four grown inputs whose creation order differs from the shared summation order; one carries a foreign tag.
    fn entries() -> Vec<DynamicInput> {
        let input = |field_name: &str, source: &str, field: &str, weight: i64, tags: &[&str]| DynamicInput {
            field_name: field_name.to_string(),
            load_type: "ANY".to_string(),
            unit: WATT_HOUR_UNIT.to_string(),
            source_object_name: Some(source.to_string()),
            source_field_name: Some(field.to_string()),
            weight,
            tags: tags.iter().map(|tag| (*tag).to_string()).collect(),
        };
        vec![
            input("Z", "ZBoiler", "Sh", 999, &[HEAT_CONSUMPTION_TAG]),
            input("A", "ABoiler", "Dhw", 2, &[HEAT_CONSUMPTION_TAG]),
            input("B", "BBoiler", "Dhw", 2, &[HEAT_CONSUMPTION_TAG]),
            input("Foreign", "PV", "ElectricityOutput", 999, &["InandOutputType.ELECTRICITY_PRODUCTION"]),
        ]
    }

    /// A source record every input reads, standing in for the hand-over's `input_sources`.
    fn sources_of(count: usize) -> Vec<InputSource> {
        (0..count)
            .map(|_| InputSource {
                source_object_name: None,
                source_field_name: None,
                load_type: None,
                unit: None,
                energy_port: None,
            })
            .collect()
    }

    /// Bind grown inputs to their positions and sources, as a hand-over's wiring does.
    fn wired<'a>(entries: &'a [DynamicInput], sources: &'a [InputSource]) -> Vec<WiredInput<'a>> {
        entries
            .iter()
            .enumerate()
            .map(|(position, input)| WiredInput {
                input,
                fullname: ComponentInput::new("FuelMeter", &input.field_name),
                port: NamedInput::at(position, true),
                source: &sources[position],
            })
            .collect()
    }

    /// Catches a channel that ranks source names before weights, keeps the wiring's creation order, or reads a feed
    /// carrying another channel's tag: the shared summation key is (weight, source name, output name).
    #[test]
    fn channel_inputs_follow_the_shared_summation_order() {
        let entries = entries();
        let sources = sources_of(entries.len());
        let wired_inputs = wired(&entries, &sources);
        let channel =
            get_channel_inputs(&wired_inputs, CONSUMPTION_UNCONTROLLED_CHANNEL).expect("the declared channel");
        let names: Vec<&str> = channel.iter().map(|element| element.input.field_name.as_str()).collect();
        assert_eq!(names, ["A", "B", "Z"], "weight, then source name; a foreign tag is never read");
        assert_eq!(channel[0].fullname.fullname, "FuelMeter # A");
        assert_eq!(channel[0].source_description(), "ABoiler.Dhw");
        assert_eq!(get_channel(CONSUMPTION_UNCONTROLLED_CHANNEL).expect("declared").unit, WATT_HOUR_UNIT);
        assert_eq!(get_channel(CONSUMPTION_UNCONTROLLED_CHANNEL).expect("declared").dispatch, DispatchRule::Forbidden);
        assert_eq!(CHANNELS[0].load_type, "ANY");
    }

    /// Catches a lookup that accepts an undeclared channel, or refuses it without Python's class and the declared
    /// channels a caller can use instead.
    #[test]
    fn an_undeclared_channel_is_refused_with_python_class() {
        let refusal = get_channel("unknown").expect_err("an undeclared channel");
        assert_eq!(refusal.class_name, "ChannelDeclarationError");
        assert!(refusal.python_message().starts_with("ChannelDeclarationError: "));
        assert_eq!(
            refusal.message,
            "hisim.components.fuel_meter.FuelMeter declares no dynamic-connection channel 'unknown'; its channels \
             are ['consumption_uncontrolled']."
        );
        let wired: Vec<WiredInput<'_>> = Vec::new();
        assert_eq!(
            get_channel_inputs(&wired, "unknown").expect_err("unknown key").class_name,
            "ChannelDeclarationError"
        );
    }

    /// Catches a tag lookup that accepts a feed missing one of the searched tags, or that gives the order of the
    /// searched tags a meaning: a channel query requires every tag, in any order.
    #[test]
    fn a_tag_subset_requires_every_tag() {
        let mut entry = DynamicInput {
            field_name: "A".to_string(),
            load_type: "ANY".to_string(),
            unit: WATT_HOUR_UNIT.to_string(),
            source_object_name: None,
            source_field_name: None,
            weight: MONITORED_ONLY_WEIGHT,
            tags: vec![HEAT_CONSUMPTION_TAG.to_string(), "ComponentType.BOILER".to_string()],
        };
        assert!(tags_search_and_compare(&[HEAT_CONSUMPTION_TAG], &entry));
        assert!(tags_search_and_compare(&["ComponentType.BOILER", HEAT_CONSUMPTION_TAG], &entry));
        assert!(!tags_search_and_compare(&["ComponentType.PV"], &entry));
        entry.tags = vec!["InandOutputType.ELECTRICITY_PRODUCTION".to_string()];
        assert!(!tags_search_and_compare(&[HEAT_CONSUMPTION_TAG], &entry));
    }

    /// Catches a summation key that ignores the source output name, keeps creation order on a tie, or treats a
    /// missing source name as anything but Python's empty string: the key is (weight, source, output).
    #[test]
    fn ties_break_by_source_then_output_and_an_unnamed_source_sorts_first() {
        let input = |field_name: &str, source: Option<&str>, field: &str, weight: i64| DynamicInput {
            field_name: field_name.to_string(),
            load_type: "ANY".to_string(),
            unit: WATT_HOUR_UNIT.to_string(),
            source_object_name: source.map(str::to_string),
            source_field_name: Some(field.to_string()),
            weight,
            tags: vec![HEAT_CONSUMPTION_TAG.to_string()],
        };
        let mut unnamed = input("Unnamed", None, "Sh", 2);
        unnamed.source_field_name = None;
        // Creation order: the weight-999 feed first, then three weight-2 feeds out of order, then BBoiler.
        // The key must give weight 2 to the front, with "" < "ABoiler" < "BBoiler" and "Dhw" < "Sh".
        let entries = vec![
            input("Z", Some("ZBoiler"), "Sh", 999),
            input("A_Sh", Some("ABoiler"), "Sh", 2),
            unnamed,
            input("A_Dhw", Some("ABoiler"), "Dhw", 2),
            input("B", Some("BBoiler"), "Dhw", 2),
        ];
        let sources = sources_of(entries.len());
        let wired_inputs = wired(&entries, &sources);
        let channel =
            get_channel_inputs(&wired_inputs, CONSUMPTION_UNCONTROLLED_CHANNEL).expect("the declared channel");
        let names: Vec<&str> = channel.iter().map(|element| element.input.field_name.as_str()).collect();
        assert_eq!(names, ["Unnamed", "A_Dhw", "A_Sh", "B", "Z"]);
        // A source with neither name is Python's `src_object_name or ""`, and describes itself as "None.None".
        assert_eq!(channel[0].source_description(), "None.None");
    }
}
