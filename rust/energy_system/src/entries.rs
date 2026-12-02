//! `hisim/energy_system/entries.py` and `model.py`: `EntryReader.entry`, input items and `model_dump(mode="json")`.
//!
//! One component entry carries its class, its optional preset, its `config` block, its input items and its sizing
//! sources; an authored entry's block is a sparse set of overrides, a record's is a complete configuration. The three
//! written input shapes — a bare source name, an explicit wire and an aggregator feed — become Pydantic models whose
//! JSON carries a discriminant and every declared field, including the optional ones as `null` or `[]`. Item
//! classification depends only on the keys an item carries; references obey `NameRules.split_reference`. A sizing
//! source keeps the scalar and the many spelling apart, as `sizing_sources_bridge` hands it to the sizing kernel.

use hisim_component::Refusal;
use serde_json::{json, Value};

use crate::document::{self, YamlValue};
use crate::energy_system_errors::{
    format_refusal_with_alternatives, refusal, EnergySystemErrorId, ENERGY_SYSTEM_FORMAT_ERROR,
};
use crate::loader::{self, ComponentEntry, DocumentKind};

/// `ComponentEntry.ENTRY_KEYS`: the keys a component entry may carry, in canonical order.
const ENTRY_KEYS: &[&str] = &["class", "preset", "constructor", "config", "inputs", "sizing_sources"];
/// `ComponentEntry.SITE_KEYS`: the keys only a version-4 assembly site may carry; expansion consumes them.
const SITE_KEYS: &[&str] = &["ports", "bind", "optional-bind", "none", "observes", "order"];
/// `Group.GROUP_KEYS`: a component entry carrying one of these is an attempted nested group.
const GROUP_KEYS: &[&str] = &["enabled", "components"];
/// `EntryReader.WIRE_KEYS`: the two keys an explicit wire may carry.
const WIRE_KEYS: &[&str] = &["input", "from"];
/// `EntryReader.FEED_KEYS`: any one of these keys classifies a mapping as an aggregator feed.
const FEED_KEYS: &[&str] = &["tags", "weight", "dispatch", "component_type"];
/// `EntryReader.FEED_ITEM_KEYS`: every key an aggregator feed may carry.
const FEED_ITEM_KEYS: &[&str] = &["from", "component_type", "tags", "weight", "dispatch"];
/// `EntryReader.DISPATCH_KEYS`: the keys of a feed's optional dispatch back-channel.
const DISPATCH_KEYS: &[&str] = &["target_input", "tags"];

/// `EntryReader.entry`: one component's class, preset, `config` block and input items as the file wrote them.
///
/// # Errors
/// An `EnergySystemFormatError: EF-07` for a wrong-kind value, `EF-18` for an unknown key, `EF-50` for a nested
/// group, `EF-73` for a cut construct, or a `NotImplementedError` naming bead 4fhq.36.1 for an out-of-scope
/// construct that Python's reader accepts.
pub fn entry(name: &str, raw: &YamlValue, location: &str, kind: DocumentKind) -> Result<ComponentEntry, Refusal> {
    let body = document::mapping(Some(raw), location)?;
    check_entry_keys(body, location, name, kind)?;
    let class_path =
        loader::required_string(document::get(body, "class"), &format!("{location}.class"), "a non-empty string")?;
    let preset = document::string(document::get(body, "preset"), &format!("{location}.preset"), false)?;
    let config = document::mapping(document::get(body, "config"), &format!("{location}.config"))?.to_vec();
    if kind == DocumentKind::RealizedRecord && document::get(&config, "component_id").is_some() {
        return Err(document::not_implemented(
            format!("{location}.config.component_id"),
            "a realized record's config block carries no identity; imported assemblies' identities are not implemented",
        ));
    }
    let items = input_items(document::get(body, "inputs"), &format!("{location}.inputs"))?;
    let sizing_sources = if kind == DocumentKind::Authored {
        sizing_sources(document::get(body, "sizing_sources"), &format!("{location}.sizing_sources"))?
    } else {
        Vec::new()
    };
    Ok(ComponentEntry { name: name.to_string(), class_path, preset, config, items, sizing_sources })
}

/// `EntryReader.entry`'s closed set of keys, with the cut constructs a version-3 file refuses by name.
fn check_entry_keys(
    body: &[(String, YamlValue)],
    location: &str,
    name: &str,
    kind: DocumentKind,
) -> Result<(), Refusal> {
    let alternatives: Vec<String> = ENTRY_KEYS.iter().map(|key| (*key).to_string()).collect();
    if let Some(key) = body.iter().map(|(key, _)| key).find(|key| GROUP_KEYS.contains(&key.as_str())) {
        return Err(format_refusal_with_alternatives(
            EnergySystemErrorId::NESTED_GROUP,
            format!("{location}.{key}"),
            format!("'{name}' carries group keys, but groups do not nest and a component is not a group."),
            &alternatives,
            "entry keys",
            Some(key),
        ));
    }
    for (key, _) in body {
        if kind == DocumentKind::Authored && key == "constructor" {
            return Err(loader::authored_not_implemented(
                format!("{location}.constructor"),
                "the 'constructor' construct",
            ));
        }
        if ENTRY_KEYS.contains(&key.as_str()) {
            continue;
        }
        if kind == DocumentKind::Authored {
            if key == "order" {
                return Err(refusal(
                    ENERGY_SYSTEM_FORMAT_ERROR,
                    EnergySystemErrorId::NOT_IN_V1,
                    format!("{location}.{key}"),
                    "'order': a flat evaluation order on a component is not in v1 (assemblies_spec.md §13.1, D26).",
                ));
            }
            if SITE_KEYS.contains(&key.as_str()) {
                return Err(format_refusal_with_alternatives(
                    EnergySystemErrorId::UNKNOWN_ENTRY_KEY,
                    format!("{location}.{key}"),
                    format!("'{key}' is not a key of a component entry."),
                    &alternatives,
                    "entry keys",
                    Some(key),
                ));
            }
        } else if SITE_KEYS.contains(&key.as_str()) {
            return Err(document::not_implemented(
                format!("{location}.{key}"),
                "assembly-site keys and their structured identities are not implemented",
            ));
        }
        return Err(format_refusal_with_alternatives(
            EnergySystemErrorId::UNKNOWN_ENTRY_KEY,
            format!("{location}.{key}"),
            format!("'{key}' is not a key of a component entry."),
            &alternatives,
            "entry keys",
            Some(key),
        ));
    }
    Ok(())
}

/// `EntryReader._sizing_sources`: every fact's scalar reference or list of references, in written order.
///
/// # Errors
/// An `EnergySystemFormatError` refusal for a block that is no mapping, a wrong-kind source, or a malformed
/// `<component>.<fact>` reference.
pub fn sizing_sources(value: Option<&YamlValue>, location: &str) -> Result<Vec<(String, Value)>, Refusal> {
    let Some(value) = value else {
        return Ok(Vec::new());
    };
    if matches!(value, YamlValue::Null) {
        return Ok(Vec::new());
    }
    let YamlValue::Mapping(entries) = value else {
        return Err(document::malformed(location, value, "a mapping of facts to sizing sources"));
    };
    let mut sources = Vec::with_capacity(entries.len());
    for (fact, raw) in entries {
        sources.push((fact.clone(), sizing_source(raw, &format!("{location}.{fact}"))?));
    }
    Ok(sources)
}

/// `SourceReference.parse`: one `<component>.<fact>` reference, or the list of them a many read writes.
fn sizing_source(value: &YamlValue, location: &str) -> Result<Value, Refusal> {
    match value {
        YamlValue::String(_) => Ok(Value::String(reference_text(value, location)?)),
        YamlValue::Sequence(references) => {
            let mut written = Vec::with_capacity(references.len());
            for (index, reference) in references.iter().enumerate() {
                written.push(Value::String(reference_text(reference, &format!("{location}[{index}]"))?));
            }
            Ok(Value::Array(written))
        }
        other => Err(document::malformed(location, other, "a dotted reference or a list of them")),
    }
}

/// `SourceReference.text`: the canonical dotted spelling of one parsed sizing-source reference.
fn reference_text(value: &YamlValue, location: &str) -> Result<String, Refusal> {
    let (component, fact) = split_reference(Some(value), location, true)?;
    let fact = fact.ok_or_else(|| reference_error(location, "a sizing source names a component and a fact"))?;
    Ok(format!("{component}.{fact}"))
}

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

    /// A sizing source keeps the scalar and the many spelling apart; a reference with no fact is refused.
    #[test]
    fn sizing_sources_keep_both_shapes_and_require_a_dotted_reference() {
        let block = YamlValue::Mapping(vec![
            (String::from("one"), YamlValue::String(String::from("source.load"))),
            (
                String::from("many"),
                YamlValue::Sequence(vec![
                    YamlValue::String(String::from("source.load")),
                    YamlValue::String(String::from("other.load")),
                ]),
            ),
        ]);
        let sources = sizing_sources(Some(&block), "components.meter.sizing_sources").expect("sources");
        assert_eq!(sources[0], (String::from("one"), json!("source.load")));
        assert_eq!(sources[1], (String::from("many"), json!(["source.load", "other.load"])));
        let bare = YamlValue::Mapping(vec![(String::from("one"), YamlValue::String(String::from("source")))]);
        let error = sizing_sources(Some(&bare), "components.meter.sizing_sources").expect_err("a bare source");
        assert!(error.message.starts_with("EF-06 at components.meter.sizing_sources.one"), "{}", error.message);
    }

    /// An authored entry carries its preset and sparse block; a record's complete block carries no identity.
    #[test]
    fn an_authored_entry_keeps_its_preset_and_overrides() {
        let text = "class: example.Component\npreset: small\nconfig:\n  power: 2.0\ninputs: [source]\n";
        let document =
            document::parse_text(text, "authored", crate::document::ScalarVocabulary::Strict).expect("valid YAML");
        let body = document.as_mapping().expect("a mapping");
        let entry = entry("unit", &YamlValue::Mapping(body.to_vec()), "components.unit", DocumentKind::Authored)
            .expect("an entry");
        assert_eq!(entry.preset.as_deref(), Some("small"));
        assert_eq!(entry.config.len(), 1);
        assert_eq!(entry.items.len(), 1);
    }

    /// A named constructor Python's reader accepts is refused naming the bead that has not converted it.
    #[test]
    fn a_named_constructor_is_refused_naming_the_expansion_bead() {
        let body = vec![(String::from("constructor"), YamlValue::Mapping(Vec::new()))];
        let error = check_entry_keys(&body, "components.unit", "unit", DocumentKind::Authored)
            .expect_err("a named constructor");
        assert_eq!(error.class_name, "NotImplementedError");
        assert!(error.message.contains("4fhq.36.1"), "{}", error.message);
    }

    /// A version-3 site key is refused with the reader's unknown-entry-key identifier.
    #[test]
    fn an_assembly_site_key_is_ef_18() {
        let body = vec![(String::from("ports"), YamlValue::Mapping(Vec::new()))];
        let error = check_entry_keys(&body, "components.unit", "unit", DocumentKind::Authored).expect_err("a site key");
        assert_eq!(error.class_name, "EnergySystemFormatError");
        assert!(error.message.starts_with("EF-18 at components.unit.ports"), "{}", error.message);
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
