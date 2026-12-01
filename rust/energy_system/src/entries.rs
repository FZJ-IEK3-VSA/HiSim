//! `hisim/energy_system/entries.py` and `model.py`: `EntryReader` input items and `model_dump(mode="json")`.
//!
//! The three written shapes — a bare source name, an explicit wire and an aggregator feed — become Pydantic models
//! whose JSON carries a discriminant and every declared field, including the optional ones as `null` or `[]`. Item
//! classification depends only on the keys an item carries; references obey `NameRules.split_reference`.

use hisim_component::Refusal;
use serde_json::{json, Value};

use crate::document::{self, YamlValue};
use crate::energy_system_errors::{
    format_refusal_with_alternatives, refusal, EnergySystemErrorId, ENERGY_SYSTEM_FORMAT_ERROR,
};

/// `EntryReader.WIRE_KEYS`: the two keys an explicit wire may carry.
const WIRE_KEYS: &[&str] = &["input", "from"];
/// `EntryReader.FEED_KEYS`: any one of these keys classifies a mapping as an aggregator feed.
const FEED_KEYS: &[&str] = &["tags", "weight", "dispatch", "component_type"];
/// `EntryReader.FEED_ITEM_KEYS`: every key an aggregator feed may carry.
const FEED_ITEM_KEYS: &[&str] = &["from", "component_type", "tags", "weight", "dispatch"];
/// `EntryReader.DISPATCH_KEYS`: the keys of a feed's optional dispatch back-channel.
const DISPATCH_KEYS: &[&str] = &["target_input", "tags"];

/// `EntryReader._inputs`: the entry's input items as the constructed system's `item.model_dump(mode="json")`.
///
/// # Errors
/// An `EnergySystemFormatError` refusal for a wrong-kind list, an unclassifiable item, a malformed reference, or a
/// value that does not fit the shape's fields.
pub fn input_items(value: Option<&YamlValue>, location: &str) -> Result<Vec<Value>, Refusal> {
    let Some(value) = value else {
        return Ok(Vec::new());
    };
    if matches!(value, YamlValue::Null) {
        return Ok(Vec::new());
    }
    let YamlValue::Sequence(items) = value else {
        return Err(document::malformed(location, value, "a list of input items"));
    };
    let mut written = Vec::with_capacity(items.len());
    for (index, item) in items.iter().enumerate() {
        written.push(input_item(item, &format!("{location}[{index}]"))?);
    }
    Ok(written)
}

/// `EntryReader._input_item`: classify one item by its kind and keys, then build its model's JSON.
fn input_item(value: &YamlValue, location: &str) -> Result<Value, Refusal> {
    match value {
        YamlValue::String(text) => default_inputs(text, location),
        YamlValue::Mapping(entries) => {
            if document::get(entries, "input").is_some() {
                explicit_wire(entries, location)
            } else if FEED_KEYS.iter().any(|key| document::get(entries, key).is_some()) {
                aggregator_feed(entries, location)
            } else {
                Err(unclassifiable(location, "the item has neither 'input' nor any aggregator-feed key"))
            }
        }
        _ => Err(unclassifiable(location, "an input item is a component name or a mapping")),
    }
}

/// `DefaultInputs`: a bare source name delegates the port choice to the target's declared defaults.
fn default_inputs(text: &str, location: &str) -> Result<Value, Refusal> {
    let (source, member) = split_reference(Some(&YamlValue::String(text.to_string())), location, false)?;
    if member.is_some() {
        return Err(unclassifiable(location, "a bare input item names a component, not one of its outputs"));
    }
    Ok(json!({"item_kind": "default_inputs", "source": source}))
}

/// `ExplicitWire`: the consumer's `input` is fed by the `member` output of the `from` component.
fn explicit_wire(entries: &[(String, YamlValue)], location: &str) -> Result<Value, Refusal> {
    check_keys(entries, WIRE_KEYS, location)?;
    let Some(input) = document::string(document::get(entries, "input"), &format!("{location}.input"), true)? else {
        return Err(document::malformed(&format!("{location}.input"), &YamlValue::Null, "a non-empty string"));
    };
    let (source, output) = split_reference(document::get(entries, "from"), &format!("{location}.from"), true)?;
    let Some(output) = output else {
        return Err(reference_error(&format!("{location}.from"), "a wire names its source output"));
    };
    Ok(json!({"item_kind": "explicit_wire", "source": source, "input": input, "output": output}))
}

/// `AggregatorFeed`: a participant's source, output, tags, weight and optional dispatch back-channel.
fn aggregator_feed(entries: &[(String, YamlValue)], location: &str) -> Result<Value, Refusal> {
    check_keys(entries, FEED_ITEM_KEYS, location)?;
    let (source, output) = split_reference(document::get(entries, "from"), &format!("{location}.from"), false)?;
    let component_type =
        document::string(document::get(entries, "component_type"), &format!("{location}.component_type"), false)?;
    let tags = document::string_tuple(document::get(entries, "tags"), &format!("{location}.tags"), true)?;
    let weight = document::integer(document::get(entries, "weight"), &format!("{location}.weight"))?;
    let dispatch = if document::get(entries, "dispatch").is_some() {
        dispatch_spec(document::get(entries, "dispatch"), &format!("{location}.dispatch"))?
    } else {
        Value::Null
    };
    Ok(json!({
        "item_kind": "aggregator_feed",
        "source": source,
        "output": output,
        "component_type": component_type,
        "tags": tags,
        "weight": weight,
        "dispatch": dispatch,
    }))
}

/// `EntryReader._dispatch`: an absent `dispatch` is null; a present one is a model with both optional fields.
fn dispatch_spec(value: Option<&YamlValue>, location: &str) -> Result<Value, Refusal> {
    let entries = document::mapping(value, location)?;
    check_keys(entries, DISPATCH_KEYS, location)?;
    let target_input =
        document::string(document::get(entries, "target_input"), &format!("{location}.target_input"), false)?;
    let tags = document::string_tuple(document::get(entries, "tags"), &format!("{location}.tags"), false)?;
    Ok(json!({"target_input": target_input, "tags": tags}))
}

/// `EntryReader._check_item_keys`: a foreign key is refused after classification, with that shape's own keys.
fn check_keys(entries: &[(String, YamlValue)], allowed: &[&str], location: &str) -> Result<(), Refusal> {
    for (key, _) in entries {
        if allowed.contains(&key.as_str()) {
            continue;
        }
        let alternatives: Vec<String> = allowed.iter().map(|name| (*name).to_string()).collect();
        return Err(format_refusal_with_alternatives(
            EnergySystemErrorId::UNCLASSIFIABLE_INPUT_ITEM,
            format!("{location}.{key}"),
            format!("'{key}' does not belong to this kind of input item."),
            &alternatives,
            "keys",
            Some(key),
        ));
    }
    Ok(())
}

/// `NameRules.split_reference`: `<component>` or `<component>.<member>`, both halves identifiers.
pub fn split_reference(
    value: Option<&YamlValue>,
    location: &str,
    require_member: bool,
) -> Result<(String, Option<String>), Refusal> {
    let Some(YamlValue::String(text)) = value else {
        return Err(reference_error(location, "a reference must be a non-empty string"));
    };
    if text.is_empty() {
        return Err(reference_error(location, "a reference must be a non-empty string"));
    }
    let parts: Vec<&str> = text.split('.').collect();
    if parts.len() > 2 || (require_member && parts.len() != 2) {
        let expected =
            if require_member { "'<component>.<Output>'" } else { "'<component>' or '<component>.<Output>'" };
        return Err(reference_error(location, &format!("a reference is written {expected}")));
    }
    if parts.iter().any(|part| !is_identifier(part)) {
        return Err(reference_error(location, &format!("'{text}' has a part that is no usable name")));
    }
    Ok((parts[0].to_string(), parts.get(1).map(|member| (*member).to_string())))
}

/// `NameSyntax.is_identifier`: a letter or underscore, then letters, digits or underscores.
fn is_identifier(text: &str) -> bool {
    let mut characters = text.chars();
    match characters.next() {
        Some(first) if first.is_ascii_alphabetic() || first == '_' => {}
        _ => return false,
    }
    characters.all(|character| character.is_ascii_alphanumeric() || character == '_')
}

/// `NameRules.check_identifier`: the one identifier rule for component, group and option names.
///
/// # Errors
/// An `EnergySystemFormatError: EF-08` refusal when a name does not fit the rule.
pub fn check_identifier(name: &str, location: &str, role: &str) -> Result<(), Refusal> {
    if is_identifier(name) {
        return Ok(());
    }
    Err(refusal(
        ENERGY_SYSTEM_FORMAT_ERROR,
        EnergySystemErrorId::INVALID_NAME,
        location,
        format!("'{name}' is not a usable {role} name."),
    ))
}

/// `NameRules._reference_error`: every malformed reference is `EF-06` at the reference's own location.
fn reference_error(location: &str, problem: &str) -> Refusal {
    refusal(
        ENERGY_SYSTEM_FORMAT_ERROR,
        EnergySystemErrorId::WILDCARD_OR_RELATIVE_REFERENCE,
        location,
        format!("the written value is not a valid reference: {problem}."),
    )
}

/// `EntryReader._unclassifiable`: an item that fits none of the three shapes is `EF-19`.
fn unclassifiable(location: &str, problem: &str) -> Refusal {
    refusal(ENERGY_SYSTEM_FORMAT_ERROR, EnergySystemErrorId::UNCLASSIFIABLE_INPUT_ITEM, location, format!("{problem}."))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A bare name, an explicit wire and a feed each carry the discriminant and the defaults of its model.
    #[test]
    fn every_input_shape_dumps_its_declared_fields() {
        let document = document::parse_text(
            "inputs:\n  - weather\n  - input: WaterTemperatureInput\n    from: boiler.WaterOutputTemperatureSh\n  - from: occupancy\n    tags: [ELECTRICITY]\n    weight: 999\n    dispatch: {}\n",
            "record",
            crate::document::ScalarVocabulary::Strict,
        )
        .expect("valid YAML");
        let items = input_items(document.get("inputs"), "components.meter.inputs").expect("three items");
        assert_eq!(items.len(), 3);
        assert_eq!(items[0], json!({"item_kind": "default_inputs", "source": "weather"}));
        assert_eq!(
            items[1],
            json!({"item_kind": "explicit_wire", "source": "boiler", "input": "WaterTemperatureInput", "output": "WaterOutputTemperatureSh"})
        );
        assert_eq!(items[2].get("dispatch"), Some(&json!({"target_input": null, "tags": []})));
        assert_eq!(items[2].get("component_type"), Some(&Value::Null));
    }

    /// A dotted bare item is unclassifiable, and a wire without its output is a malformed reference.
    #[test]
    fn a_bare_dotted_name_and_a_wire_without_an_output_are_refused() {
        let dotted = input_item(&YamlValue::String(String::from("boiler.Output")), "inputs[0]").expect_err("dotted");
        assert!(dotted.message.starts_with("EF-19 at inputs[0]"), "{}", dotted.message);
        let no_output = input_item(
            &YamlValue::Mapping(vec![
                (String::from("input"), YamlValue::String(String::from("Port"))),
                (String::from("from"), YamlValue::String(String::from("boiler"))),
            ]),
            "inputs[0]",
        )
        .expect_err("no output");
        assert!(no_output.message.starts_with("EF-06 at inputs[0].from"), "{}", no_output.message);
    }
}
