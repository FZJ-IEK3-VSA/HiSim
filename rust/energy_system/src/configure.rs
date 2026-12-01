//! `hisim/energy_system/configure.py`: `EntryConfigurator._realize_origin` and `_expand_paths`.
//!
//! A complete `config` block is identity-free: `_realize_origin` injects `{"name": <the file's key>}` under
//! `component_id`, then the class's deserializer gives every field its declared place. `_expand_paths` resolves the
//! fields the manifest marks as paths. The result is `json.loads(config.to_json())`: the same object a whole
//! component's hand-over carries. `ComponentID.key` joins building, unit and address, so with neither building nor
//! unit the runtime name is the file's key. The record's `AUTO` check is `record.verify_rerun`'s re-run refusal.

use hisim_component::Refusal;
use serde_json::{Map, Value};

use crate::classes::ClassSpec;
use crate::codec::ConfigValueCodec;
use crate::energy_system_errors::{
    refusal, EnergySystemErrorId, ENERGY_SYSTEM_CLASS_BINDING_ERROR, ENERGY_SYSTEM_RECORD_ERROR,
};
use crate::loader::ComponentEntry;
use crate::path_resolver::PathResolver;

/// `ConfigBase.component_id`: the identity a complete block lacks, with the two optional parts absent.
pub fn component_id(name: &str) -> Value {
    let mut identity = Map::new();
    identity.insert(String::from("name"), Value::String(name.to_string()));
    identity.insert(String::from("building"), Value::Null);
    identity.insert(String::from("unit"), Value::Null);
    Value::Object(identity)
}

/// `ComponentID.key`: building, unit and address joined by `_`, with the absent parts left out.
pub fn runtime_name(name: &str) -> String {
    name.to_string()
}

/// `EntryConfigurator.build`: the configuration a component is handed, in its class's field order.
///
/// # Errors
/// An `EnergySystemClassBindingError: EF-17` or `EF-1A` refusal for a key that is no field, an enum name the field
/// lacks, or a field a complete record omitted; `EF-04` for a path variable nobody registered.
pub fn realized_config(entry: &ComponentEntry, class: &ClassSpec, resolver: &PathResolver) -> Result<Value, Refusal> {
    let payload = ConfigValueCodec::to_deserializer_payload(&entry.config, &class.fields, &entry.name)?;
    let mut written = Map::new();
    for field in &class.fields {
        let location = format!("components.{}.config.{}", entry.name, field.name);
        let value = if field.name == "component_id" {
            component_id(&entry.name)
        } else {
            let Some(value) = payload.get(&field.name) else {
                return Err(refusal(
                    ENERGY_SYSTEM_CLASS_BINDING_ERROR,
                    EnergySystemErrorId::UNDECODABLE_VALUE,
                    location,
                    format!(
                        "the config block of '{}' leaves '{}' out, but a record states every field.",
                        entry.name, field.name
                    ),
                ));
            };
            expand_path(value, field.path, resolver)?
        };
        written.insert(field.name.clone(), value);
    }
    Ok(Value::Object(written))
}

/// `_expand_paths`: `PathFieldCodec.resolve` changes only non-empty string fields the manifest marks as paths.
fn expand_path(value: &Value, is_path: bool, resolver: &PathResolver) -> Result<Value, Refusal> {
    if !is_path {
        return Ok(value.clone());
    }
    let Value::String(path) = value else {
        return Ok(value.clone());
    };
    if path.is_empty() {
        return Ok(value.clone());
    }
    Ok(Value::String(resolver.resolve(path)?))
}

/// `record.verify_rerun` as the reading applies it: a record sizes nothing, so the first `AUTO` field is `EF-61`.
///
/// # Errors
/// An `EnergySystemRecordError: EF-61` refusal naming the first component and field that the record left to size.
pub fn refuse_what_was_sized(entries: &[ComponentEntry]) -> Result<(), Refusal> {
    for entry in entries {
        if let Some(field) = ConfigValueCodec::first_auto_field(&entry.config) {
            return Err(refusal(
                ENERGY_SYSTEM_RECORD_ERROR,
                EnergySystemErrorId::RERUN_NOT_REPRODUCED,
                format!("components.{}.config", entry.name),
                format!(
                    "re-running a record sized '{field}' of '{}' instead of taking the value the record states.",
                    entry.name
                ),
            ));
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::classes::FieldSpec;
    use crate::document::YamlValue;

    /// With no building or unit, the identity holds the file's key and the runtime name is that key alone.
    #[test]
    fn the_file_key_is_the_whole_identity_and_runtime_name() {
        assert_eq!(runtime_name("weather"), "weather");
        let identity = component_id("weather");
        assert_eq!(identity.get("name"), Some(&Value::String(String::from("weather"))));
        assert_eq!(identity.get("building"), Some(&Value::Null));
        assert_eq!(identity.get("unit"), Some(&Value::Null));
    }

    /// The manifest's field order puts the injected identity first; an enum value and an expanded path follow it.
    #[test]
    fn a_complete_block_gets_its_identity_enums_and_paths() {
        let entry = ComponentEntry {
            name: String::from("weather"),
            class_path: String::from("hisim.components.weather.Weather"),
            config: vec![
                (String::from("location"), YamlValue::String(String::from("Aachen"))),
                (String::from("source_path"), YamlValue::String(String::from("${inputs}/weather/aachen"))),
            ],
            items: Vec::new(),
        };
        let class = ClassSpec {
            class_path: entry.class_path.clone(),
            config_class: String::from("WeatherConfig"),
            fields: vec![
                FieldSpec { name: String::from("component_id"), enum_members: None, path: false },
                FieldSpec { name: String::from("location"), enum_members: None, path: false },
                FieldSpec { name: String::from("source_path"), enum_members: None, path: true },
            ],
        };
        let resolver = PathResolver::parse(r#"{"inputs": "/data/inputs"}"#).expect("roots");
        let config = realized_config(&entry, &class, &resolver).expect("a configuration");
        assert_eq!(config.get("component_id"), Some(&component_id("weather")));
        assert_eq!(config.get("source_path"), Some(&Value::String(String::from("/data/inputs/weather/aachen"))));
    }

    /// A record that still carries `AUTO` is refused with the re-run's class and identifier.
    #[test]
    fn a_field_left_to_size_is_ef_61() {
        let entries = vec![ComponentEntry {
            name: String::from("boiler"),
            class_path: String::from("GenericBoiler"),
            config: vec![(String::from("maximal_thermal_power_in_watt"), YamlValue::String(String::from("AUTO")))],
            items: Vec::new(),
        }];
        let error = refuse_what_was_sized(&entries).expect_err("a sized field");
        assert_eq!(error.class_name, ENERGY_SYSTEM_RECORD_ERROR);
        assert!(error.message.starts_with("EF-61 at components.boiler.config:"), "{}", error.message);
        assert!(error.message.contains("maximal_thermal_power_in_watt"), "{}", error.message);
    }
}
