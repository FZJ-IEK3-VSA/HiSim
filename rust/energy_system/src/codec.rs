//! `hisim/energy_system/codec.py`: `ConfigValueCodec.to_deserializer_payload`, its JSON entry point for a sized written
//! block, `_decode_enum`, `decode`, `decode_argument`'s numeric item coercion and `ConfigBase.from_dict`.
//!
//! A complete `config` block writes an enum by its member's *name*, while a configuration class's deserializer reads
//! its member's *value*; the manifest carries that name-to-value map. A sparse override names a member too, and the
//! written block a record emits names it again, so [`ConfigValueCodec::decode`] returns the *written* spelling:
//! `ConfigValueCodec.decode` followed by `ConfigBlockWriter.plain`. The bare word `AUTO` re-opens a sizable field in
//! both paths, and a numeric sequence is decoded item-wise as `from_dict` decodes a `List[float]` field.

use std::collections::BTreeMap;

use hisim_component::Refusal;
use serde_json::{Number, Value};

use crate::classes::FieldSpec;
use crate::document::{Mapping, YamlValue};
use crate::energy_system_errors::{CatalogueRefusal, EnergySystemErrorId, ENERGY_SYSTEM_CLASS_BINDING_ERROR};

/// `_AutoSize.WIRE_SPELLING`: a field a law would fill in, which a realized record must not carry.
pub const AUTO: &str = "AUTO";

/// `ConfigBlockWriter.IDENTITY_FIELD`: the one field a written `config` block leaves out.
const IDENTITY_FIELD: &str = "component_id";

/// `ConfigValueCodec`: the wire spellings of one configuration class's fields, read from the manifest.
pub struct ConfigValueCodec;

impl ConfigValueCodec {
    /// `KnownConfigField`: the field a `config` key names, or `EF-17` when the class declares no such field.
    ///
    /// # Errors
    /// An `EnergySystemClassBindingError: EF-17` refusal listing the class's fields.
    pub fn field<'a>(fields: &'a [FieldSpec], key: &str, name: &str) -> Result<&'a FieldSpec, Refusal> {
        let alternatives: Vec<String> = fields.iter().map(|field| field.name.clone()).collect();
        let field = fields.iter().find(|field| field.name == key).ok_or_else(|| {
            binding_refusal(
                EnergySystemErrorId::UNKNOWN_CONFIG_FIELD,
                format!("components.{name}.config.{key}"),
                format!("'{name}' sets '{key}', which is no field of its configuration class."),
                &alternatives,
                "configuration fields",
                Some(key),
            )
        })?;
        if field.name == IDENTITY_FIELD {
            return Err(binding_refusal(
                EnergySystemErrorId::UNKNOWN_CONFIG_FIELD,
                format!("components.{name}.config.{IDENTITY_FIELD}"),
                format!(
                    "'{name}' sets '{IDENTITY_FIELD}' in its config block; the entry's key is \
                     the component's identity and the only place it is written."
                ),
                &[],
                "configuration fields",
                None,
            ));
        }
        Ok(field)
    }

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
        let mut payload = BTreeMap::new();
        for (key, value) in block {
            let field = Self::field(fields, key, name)?;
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

    /// `to_deserializer_payload` of a written block already held as JSON, as sizing writes it back.
    ///
    /// The class's enum map turns member names into member values; every other value is already plain JSON. Paths
    /// stay in their portable `${var}` spelling until the configurator expands them.
    ///
    /// # Errors
    /// An `EnergySystemClassBindingError: EF-17` refusal for a key that is no field of the class, or `EF-1A` for
    /// a name no enum member admits.
    pub fn to_deserializer_payload_of_json(
        block: &[(String, Value)],
        fields: &[FieldSpec],
        name: &str,
    ) -> Result<BTreeMap<String, Value>, Refusal> {
        let mut payload = BTreeMap::new();
        for (key, value) in block {
            let field = Self::field(fields, key, name)?;
            let location = format!("components.{name}.config.{key}");
            let written = match (value, &field.enum_members) {
                (Value::String(text), Some(members)) if text != AUTO => {
                    Self::decode_enum(members, text, field, &location, name)?
                }
                _ => value.clone(),
            };
            payload.insert(key.clone(), written);
        }
        Ok(payload)
    }

    /// `ConfigValueCodec.decode`: one written value as the record's `config` block writes it.
    ///
    /// `AUTO` is the sentinel a law fills in; an enum arrives as a member (by name or by value) and is written back
    /// by its name; a path keeps its portable `${var}` spelling; an integer is widened to a float where the field's
    /// annotation admits a float and no integer (`wire_value`), a list's integers where its items do.
    ///
    /// # Errors
    /// An `EnergySystemClassBindingError: EF-1A` refusal for a name no enum member admits, or an
    /// `EnergySystemFormatError` refusal for a float JSON cannot carry.
    pub fn decode(field: &FieldSpec, value: &YamlValue, location: &str, name: &str) -> Result<Value, Refusal> {
        if matches!(value, YamlValue::String(text) if text == AUTO) {
            return Ok(Value::String(String::from(AUTO)));
        }
        if let (YamlValue::String(text), Some(members)) = (value, &field.enum_members) {
            let member = Self::enum_member_name(members, text).ok_or_else(|| {
                let alternatives: Vec<String> = members.keys().cloned().collect();
                binding_refusal(
                    EnergySystemErrorId::UNDECODABLE_VALUE,
                    location,
                    format!("'{name}' sets '{}' to '{text}', which is no member of its enum.", field.name),
                    &alternatives,
                    "members of the enum",
                    Some(text),
                )
            })?;
            return Ok(Value::String(member));
        }
        let written = value.to_json(location)?;
        Ok(wire_value(written, field))
    }

    /// `ConfigBase.from_dict`: a complete `config` block over the class's defaults, in the written form.
    ///
    /// The identity is injected by the caller, not written here; every other field is either a default of the
    /// manifest or the written value decoded by [`ConfigValueCodec::decode`]. A field with no default that the
    /// block leaves out is `EF-1A`, the refusal of a `from_dict` that cannot construct the class.
    ///
    /// # Errors
    /// An `EnergySystemClassBindingError: EF-17` for a foreign key, `EF-1A` for an undecodable or missing value.
    pub fn from_dict(
        block: &[(String, YamlValue)],
        fields: &[FieldSpec],
        name: &str,
    ) -> Result<BTreeMap<String, Value>, Refusal> {
        let mut values: BTreeMap<String, Value> = fields
            .iter()
            .filter(|field| field.has_default && field.name != IDENTITY_FIELD)
            .map(|field| (field.name.clone(), field.default.clone()))
            .collect();
        for (key, written) in block {
            let field = Self::field(fields, key, name)?;
            let location = format!("components.{name}.config.{key}");
            let decoded = Self::decode(field, written, &location, name)?;
            values.insert(key.clone(), decoded);
        }
        for field in fields {
            if field.name != IDENTITY_FIELD && !field.has_default && !values.contains_key(&field.name) {
                return Err(binding_refusal(
                    EnergySystemErrorId::UNDECODABLE_VALUE,
                    format!("components.{name}.config"),
                    format!(
                        "the config block of '{name}' could not be read by its configuration class: \
                         the field '{}' has no default and the block leaves it out.",
                        field.name
                    ),
                    &[],
                    "configuration fields",
                    None,
                ));
            }
        }
        Ok(values)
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

    /// `_enum_member`: the name of the member a written string names, by name first and then by value.
    pub fn enum_member_name(members: &BTreeMap<String, Value>, text: &str) -> Option<String> {
        if members.contains_key(text) {
            return Some(text.to_string());
        }
        members.iter().find(|(_, value)| value.as_str() == Some(text)).map(|(name, _)| name.clone())
    }

    /// The first field of a block whose value tree still says `AUTO`, as `assert_no_sentinels` walks it.
    pub fn first_auto_field(block: &Mapping) -> Option<String> {
        block.iter().find(|(_, value)| contains_auto(value)).map(|(key, _)| key.clone())
    }
}

/// `ConfigValueCodec.wire_value`, and `decode_argument`'s decoding of a list item by item: an integer is widened to a
/// float where the field's annotation admits a float and no integer, a list's integers where its item annotation does.
/// Nothing else is converted, and a field whose annotation the codec could not resolve is left alone.
fn wire_value(value: Value, field: &FieldSpec) -> Value {
    match value {
        Value::Number(number) if !number.is_f64() && only_float(field.admits.as_deref()) => number_as_float(number),
        Value::Array(items) if only_float(field.items.as_deref()) => Value::Array(
            items
                .into_iter()
                .map(|item| match item {
                    Value::Number(number) if !number.is_f64() => number_as_float(number),
                    other => other,
                })
                .collect(),
        ),
        other => other,
    }
}

/// `float in candidates and int not in candidates`: the one numeric kind admitted is the float.
fn only_float(kinds: Option<&[String]>) -> bool {
    kinds.is_some_and(|kinds| kinds.iter().any(|kind| kind == "float") && !kinds.iter().any(|kind| kind == "int"))
}

/// A written integer as the float `wire_value` gives it.
fn number_as_float(number: Number) -> Value {
    match number.as_f64() {
        Some(value) => Number::from_f64(value).map(Value::Number).unwrap_or(Value::Number(number)),
        None => Value::Number(number),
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

    /// A field of a synthetic manifest, with the parts a decoder reads.
    fn field(
        name: &str,
        enum_members: Option<BTreeMap<String, Value>>,
        has_default: bool,
        default: Value,
    ) -> FieldSpec {
        FieldSpec {
            name: String::from(name),
            enum_members,
            path: false,
            admits: None,
            items: None,
            has_default,
            default,
        }
    }

    /// A member's name becomes its value, a value is accepted as written, and an unknown name is `EF-1A`.
    #[test]
    fn enum_names_and_values_decode_but_a_foreign_name_is_refused() {
        let members = BTreeMap::from([
            (String::from("GAS"), Value::String(String::from("Gas"))),
            (String::from("OIL"), Value::String(String::from("Oil"))),
        ]);
        let energy = field("energy_carrier", Some(members), false, Value::Null);
        let decode = |text: &str| {
            ConfigValueCodec::decode_enum(
                energy.enum_members.as_ref().expect("an enum"),
                text,
                &energy,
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
            field("component_id", None, false, Value::Null),
            field(
                "mode",
                Some(BTreeMap::from([(String::from("HEATING"), Value::String(String::from("Heating")))])),
                false,
                Value::Null,
            ),
            field("nested", None, false, Value::Null),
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

    /// An override naming an enum by its value is written by the member's name, and `AUTO` stays the sentinel.
    #[test]
    fn an_enum_override_is_written_by_its_member_name() {
        let members = BTreeMap::from([(String::from("GAS"), Value::String(String::from("Gas")))]);
        let energy = field("energy_carrier", Some(members), true, Value::String(String::from("OIL")));
        let decode = |text: &str| {
            ConfigValueCodec::decode(
                &energy,
                &YamlValue::String(String::from(text)),
                "components.boiler.config.energy_carrier",
                "boiler",
            )
        };
        assert_eq!(decode("Gas").expect("a value"), Value::String(String::from("GAS")));
        assert_eq!(decode("GAS").expect("a name"), Value::String(String::from("GAS")));
        assert_eq!(decode(AUTO).expect("a sentinel"), Value::String(String::from(AUTO)));
    }

    /// The kinds an annotation admits, as the manifest writes them.
    fn kinds(names: &[&str]) -> Option<Vec<String>> {
        Some(names.iter().map(|name| String::from(*name)).collect())
    }

    /// An integer becomes a float only where the annotation admits a float and no integer, a list's integers only
    /// where its items do; an integer field, a string field and an unresolved annotation keep what was written.
    #[test]
    fn a_complete_block_widens_an_integer_only_where_the_annotation_admits_float_alone() {
        let annotated = |name: &str, admits: Option<Vec<String>>, items: Option<Vec<String>>| FieldSpec {
            admits,
            items,
            ..field(name, None, true, Value::Null)
        };
        let fields = vec![
            field("component_id", None, false, Value::Null),
            annotated("power", kinds(&["float"]), None),
            annotated("optional_power", kinds(&["float", "other"]), None),
            annotated("count", kinds(&["int"]), None),
            annotated("curve", kinds(&["float"]), kinds(&["float"])),
            annotated("labels", kinds(&["other"]), kinds(&["str"])),
            annotated("unresolved", None, None),
        ];
        let block = vec![
            (String::from("power"), YamlValue::Integer(4)),
            (String::from("optional_power"), YamlValue::Integer(5)),
            (String::from("count"), YamlValue::Integer(6)),
            (String::from("curve"), YamlValue::Sequence(vec![YamlValue::Integer(1), YamlValue::Real(2.5)])),
            (String::from("labels"), YamlValue::Sequence(vec![YamlValue::Integer(1)])),
            (String::from("unresolved"), YamlValue::Integer(7)),
        ];
        let values = ConfigValueCodec::from_dict(&block, &fields, "unit").expect("a block");
        let float = |value: f64| Value::Number(Number::from_f64(value).expect("a float"));
        assert_eq!(values["power"], float(4.0));
        assert_eq!(values["optional_power"], float(5.0));
        assert_eq!(values["count"], Value::Number(6.into()));
        assert_eq!(values["curve"], Value::Array(vec![float(1.0), float(2.5)]));
        assert_eq!(values["labels"], Value::Array(vec![Value::Number(1.into())]));
        assert_eq!(values["unresolved"], Value::Number(7.into()));
    }

    /// A required field a complete block leaves out cannot construct the class and is `EF-1A`.
    #[test]
    fn a_complete_block_without_a_required_field_is_ef_1a() {
        let fields = vec![field("component_id", None, false, Value::Null), field("required", None, false, Value::Null)];
        let error = ConfigValueCodec::from_dict(&[], &fields, "unit").expect_err("a missing field");
        assert_eq!(error.class_name, ENERGY_SYSTEM_CLASS_BINDING_ERROR);
        assert!(error.message.starts_with("EF-1A at components.unit.config"), "{}", error.message);
        assert!(error.message.contains("required"), "{}", error.message);
    }
}
