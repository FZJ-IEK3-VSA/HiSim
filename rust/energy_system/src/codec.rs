//! `hisim/energy_system/codec.py`: `ConfigValueCodec.to_deserializer_payload` and `_decode_enum`.
//!
//! A complete `config` block writes an enum by its member's *name*, while a configuration class's deserializer reads
//! its member's *value*; the manifest carries that name-to-value map. Nothing else is decoded: numbers, booleans,
//! nulls, strings, nested mappings and lists are handed on as the YAML parser typed them. The bare word `AUTO` is
//! passed through here too — a record's refusal of a field left to size belongs to the record's re-run check.

use std::collections::BTreeMap;

use hisim_component::Refusal;
use serde_json::Value;

use crate::classes::FieldSpec;
use crate::document::{Mapping, YamlValue};
use crate::energy_system_errors::{CatalogueRefusal, EnergySystemErrorId, ENERGY_SYSTEM_CLASS_BINDING_ERROR};

/// `_AutoSize.WIRE_SPELLING`: a field a law would fill in, which a realized record must not carry.
pub const AUTO: &str = "AUTO";

/// `ConfigValueCodec` for a complete configuration block, built from one class's manifest fields.
pub struct ConfigValueCodec;

impl ConfigValueCodec {
    /// `to_deserializer_payload`: rewrite the block's enum names into values, field by field, in written order.
    ///
    /// # Errors
    /// An `EnergySystemClassBindingError: EF-17` refusal for a key that is no field of the class, `EF-1A` for a name
    /// no enum member admits, or an `EnergySystemFormatError` refusal for a float JSON cannot carry.
    pub fn to_deserializer_payload(
        block: &Mapping,
        fields: &[FieldSpec],
        name: &str,
    ) -> Result<BTreeMap<String, Value>, Refusal> {
        let declared: BTreeMap<&str, &FieldSpec> = fields.iter().map(|field| (field.name.as_str(), field)).collect();
        let alternatives: Vec<String> = fields.iter().map(|field| field.name.clone()).collect();
        let mut payload = BTreeMap::new();
        for (key, value) in block {
            let Some(field) = declared.get(key.as_str()) else {
                return Err(binding_refusal(
                    EnergySystemErrorId::UNKNOWN_CONFIG_FIELD,
                    format!("components.{name}.config.{key}"),
                    format!("'{name}' sets '{key}', which is no field of its configuration class."),
                    &alternatives,
                    "configuration fields",
                    Some(key),
                ));
            };
            let location = format!("components.{name}.config.{key}");
            let written = match (value, &field.enum_members) {
                (YamlValue::String(text), Some(members)) if text != AUTO => {
                    Self::decode_enum(members, text, field, &location, name)?
                }
                _ => value.to_json(&location)?,
            };
            payload.insert(key.clone(), written);
        }
        Ok(payload)
    }

    /// `_decode_enum`: look a written string up by member name first, then by member value.
    ///
    /// # Errors
    /// An `EnergySystemClassBindingError: EF-1A` refusal listing the members when neither lookup finds one.
    pub fn decode_enum(
        members: &BTreeMap<String, Value>,
        text: &str,
        field: &FieldSpec,
        location: &str,
        name: &str,
    ) -> Result<Value, Refusal> {
        if let Some(value) = members.get(text) {
            return Ok(value.clone());
        }
        if members.values().any(|value| value.as_str() == Some(text)) {
            return Ok(Value::String(text.to_string()));
        }
        let alternatives: Vec<String> = members.keys().cloned().collect();
        Err(binding_refusal(
            EnergySystemErrorId::UNDECODABLE_VALUE,
            location,
            format!("'{name}' sets '{}' to '{text}', which is no member of its enum.", field.name),
            &alternatives,
            "members of the enum",
            Some(text),
        ))
    }

    /// The first field of a block whose value tree still says `AUTO`, as `assert_no_sentinels` walks it.
    pub fn first_auto_field(block: &Mapping) -> Option<String> {
        block.iter().find(|(_, value)| contains_auto(value)).map(|(key, _)| key.clone())
    }
}

/// A class-binding refusal whose message lists the closed set of values the field admits.
fn binding_refusal(
    error_id: EnergySystemErrorId,
    location: impl Into<String>,
    problem: impl Into<String>,
    alternatives: &[String],
    alternatives_label: &str,
    offending_value: Option<&str>,
) -> Refusal {
    let message = CatalogueRefusal::new(error_id, location, problem)
        .with_alternatives(alternatives.iter().cloned(), alternatives_label, offending_value)
        .message();
    Refusal::new(ENERGY_SYSTEM_CLASS_BINDING_ERROR, message)
}

/// Whether one written value is the `AUTO` sentinel, or a mapping or sequence that contains one.
fn contains_auto(value: &YamlValue) -> bool {
    match value {
        YamlValue::String(text) => text == AUTO,
        YamlValue::Sequence(items) => items.iter().any(contains_auto),
        YamlValue::Mapping(entries) => entries.iter().any(|(_, item)| contains_auto(item)),
        _ => false,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A member's name becomes its value, a value is accepted as written, and an unknown name is `EF-1A`.
    #[test]
    fn enum_names_and_values_decode_but_a_foreign_name_is_refused() {
        let members = BTreeMap::from([
            (String::from("GAS"), Value::String(String::from("Gas"))),
            (String::from("OIL"), Value::String(String::from("Oil"))),
        ]);
        let field = FieldSpec { name: String::from("energy_carrier"), enum_members: Some(members), path: false };
        let decode = |text: &str| {
            ConfigValueCodec::decode_enum(
                field.enum_members.as_ref().expect("an enum"),
                text,
                &field,
                "components.boiler.config.energy_carrier",
                "boiler",
            )
        };
        assert_eq!(decode("GAS").expect("a name"), Value::String(String::from("Gas")));
        assert_eq!(decode("Gas").expect("a value"), Value::String(String::from("Gas")));
        let error = decode("NATURAL_GAS").expect_err("a foreign name");
        assert_eq!(error.class_name, ENERGY_SYSTEM_CLASS_BINDING_ERROR);
        assert!(error.message.starts_with("EF-1A at components.boiler.config.energy_carrier:"), "{}", error.message);
        assert!(error.message.contains("Valid members of the enum: GAS, OIL."), "{}", error.message);
    }

    /// A nested mapping and a long decimal pass through with their YAML kinds, while an enum field is rewritten.
    #[test]
    fn everything_but_top_level_enums_passes_through_as_written() {
        let fields = vec![
            FieldSpec { name: String::from("component_id"), enum_members: None, path: false },
            FieldSpec {
                name: String::from("mode"),
                enum_members: Some(BTreeMap::from([(String::from("HEATING"), Value::String(String::from("Heating")))])),
                path: false,
            },
            FieldSpec { name: String::from("nested"), enum_members: None, path: false },
        ];
        let block = vec![
            (String::from("mode"), YamlValue::String(String::from("HEATING"))),
            (
                String::from("nested"),
                YamlValue::Mapping(vec![(String::from("size"), YamlValue::Real(8558.827420000001))]),
            ),
        ];
        let payload = ConfigValueCodec::to_deserializer_payload(&block, &fields, "boiler").expect("a payload");
        assert_eq!(payload.get("mode"), Some(&Value::String(String::from("Heating"))));
        let nested = payload.get("nested").and_then(Value::as_object).expect("a nested mapping");
        assert_eq!(nested.get("size").and_then(Value::as_f64), Some(8558.827420000001));
    }

    /// A sentinel anywhere below a field makes that field the record's first field left to size.
    #[test]
    fn the_first_field_holding_auto_is_named_wherever_the_sentinel_sits() {
        let block = vec![
            (String::from("fixed"), YamlValue::Integer(20)),
            (String::from("open"), YamlValue::Sequence(vec![YamlValue::String(String::from(AUTO))])),
        ];
        assert_eq!(ConfigValueCodec::first_auto_field(&block), Some(String::from("open")));
    }
}
