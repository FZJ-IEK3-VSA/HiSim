//! `hisim/energy_system/configure.py`: `EntryConfigurator.build` and `configure_energy_system`.
//!
//! An authored entry's configuration has an *origin* — the manifest's preset block, or the class's defaults read by
//! `from_dict` when the entry's own complete `config` block is the origin — and then, only where a builder produced
//! the origin, the entry's sparse overrides decoded by `ConfigValueCodec` and written by `replace_config`. Paths are
//! expanded and symbolized back into their portable `${var}` spelling. The result is the written `config` block a
//! record uses, which the realized-record reader already turns into a configuration.
//!
//! A complete `config` block is identity-free: `_realize_origin` injects `{"name": <the file's key>}` under
//! `component_id`, then the class's deserializer gives every field its declared place. The result of the record's
//! reading is `json.loads(config.to_json())`: the same object a whole component's hand-over carries. `ComponentID.key`
//! joins building, unit and address, so with neither building nor unit the runtime name is the file's key. The
//! record's `AUTO` check is `record.verify_rerun`'s re-run refusal.

use std::collections::BTreeMap;

use hisim_component::numbers::py_float_repr;
use hisim_component::Refusal;
use serde::Serialize;
use serde_json::{Map, Value};

use crate::audit_records::{BuiltFrom, OverriddenField};
use crate::classes::{self, ClassSpec, FieldSpec};
use crate::codec::ConfigValueCodec;
use crate::energy_system_errors::{
    refusal, EnergySystemErrorId, ENERGY_SYSTEM_CLASS_BINDING_ERROR, ENERGY_SYSTEM_RECORD_ERROR,
};
use crate::loader::{ComponentEntry, EnergySystemFile};
use crate::path_resolver::{symbolize_path_field, PathResolver};
use crate::presets;
use crate::record::WrittenBlock;

/// `ConfigBase.component_id`: the identity field every configuration class declares.
pub const IDENTITY_FIELD: &str = "component_id";

/// `AuditBuilder.component`'s facts from configuring: where an entry's configuration came from and what it replaced.
#[derive(Debug, Clone)]
pub struct ConfiguredProvenance {
    /// The component's key in the file.
    pub name: String,
    /// The canonical dotted class path the manifest bound the entry to.
    pub class_path: String,
    /// A named preset, a named constructor or the file's own complete block.
    pub built_from: BuiltFrom,
    /// One entry per key the file wrote on top of the origin.
    pub overrides: Vec<OverriddenField>,
}

/// `ConfiguredEntry`: one component's configuration as the sizing kernel was handed it, before sizing.
#[derive(Debug, Clone, Serialize)]
pub struct ConfiguredEntry {
    /// The component's name, the entry's key in the file.
    pub name: String,
    /// The dotted path of the configuration class the manifest binds the entry to.
    pub config_class: String,
    /// The complete written `config` block, in the class's field order.
    pub config: WrittenBlock,
}

/// `EntryConfigurator`: one entry's class binding, path registry and the three steps of its configuration.
pub struct EntryConfigurator<'a> {
    /// The entry as the reader read it.
    entry: &'a ComponentEntry,
    /// The entry's configuration class, its fields, defaults and presets from the manifest.
    class: &'a ClassSpec,
    /// The registry that expands and symbolizes the file's `${var}` references.
    resolver: &'a PathResolver,
}

impl<'a> EntryConfigurator<'a> {
    /// `EntryConfigurator.build`: the written configuration before the sizing kernel sees it.
    ///
    /// # Errors
    /// An `EnergySystemClassBindingError: EF-13` for a preset the class does not declare, `EF-17` for a foreign
    /// `config` key, `EF-1A` for an undecodable or missing value, or `EF-04` for an unregistered path variable.
    pub fn build(&self) -> Result<ConfiguredEntry, Refusal> {
        let mut values = self.realize_origin()?;
        if !self.origin_is_the_entrys_own_block() {
            values = self.apply_overrides(values)?;
        }
        self.expand_paths(&mut values);
        let config = WrittenBlock::block(&self.class.fields, &values, &self.entry.name)?;
        Ok(ConfiguredEntry { name: self.entry.name.clone(), config_class: self.class.config_class.clone(), config })
    }

    /// `_realize_origin`: the preset's written block, or the class's defaults read from the complete block.
    fn realize_origin(&self) -> Result<BTreeMap<String, Value>, Refusal> {
        let Some(preset) = &self.entry.preset else {
            return ConfigValueCodec::from_dict(&self.entry.config, &self.class.fields, &self.entry.name);
        };
        self.class
            .presets
            .get(preset)
            .cloned()
            .ok_or_else(|| classes::unknown_preset(preset, &self.entry.name, self.class))
    }

    /// `origin_is_the_entrys_own_block`: an entry naming no builder is configured by its complete block alone.
    fn origin_is_the_entrys_own_block(&self) -> bool {
        self.entry.preset.is_none()
    }

    /// `_apply_overrides`: decode the sparse block and write it onto the origin in one `replace_config`.
    fn apply_overrides(&self, values: BTreeMap<String, Value>) -> Result<BTreeMap<String, Value>, Refusal> {
        let mut changes = BTreeMap::new();
        for (key, written) in &self.entry.config {
            let field = ConfigValueCodec::field(&self.class.fields, key, &self.entry.name)?;
            let location = format!("components.{}.config.{key}", self.entry.name);
            let decoded = ConfigValueCodec::decode(field, written, &location, &self.entry.name)?;
            changes.insert(key.clone(), decoded);
        }
        Ok(presets::replace_config(values, changes))
    }

    /// `_expand_paths`: resolving a `${var}` path on this machine and symbolizing it back is the identity.
    ///
    /// `configured_system` is given no path roots, so a portable reference is already the spelling the record writer
    /// emits; `PathResolver.symbolize` leaves it alone and turns a concrete path below a root into one.
    fn expand_paths(&self, values: &mut BTreeMap<String, Value>) {
        for field in &self.class.fields {
            if !field.path {
                continue;
            }
            if let Some(value) = values.get_mut(&field.name) {
                *value = symbolize_path_field(value, self.resolver);
            }
        }
    }
}

/// `configure_energy_system`: build every component's written configuration, in file order, before sizing.
///
/// # Errors
/// A `ValueError` refusal if the bindings and the entries differ in number, or any entry's configuration refuses.
pub fn configure_energy_system(
    model: &EnergySystemFile,
    bindings: &[&ClassSpec],
    resolver: &PathResolver,
) -> Result<Vec<ConfiguredEntry>, Refusal> {
    if model.components.len() != bindings.len() {
        return Err(Refusal::value_error("one class binding is needed for every component of the file."));
    }
    let mut configured = Vec::with_capacity(model.components.len());
    for (entry, class) in model.components.iter().zip(bindings) {
        configured.push(EntryConfigurator { entry, class, resolver }.build()?);
    }
    Ok(configured)
}

/// `AuditBuilder.component`: the origin and overrides of every configured entry, in file order.
///
/// Exposed as its own entry point so the record writer need not know how a preset's block, a class default or an
/// inline law is stored in the manifest. An entry whose complete `config` block is the origin overrides nothing.
///
/// # Errors
/// A `ValueError` refusal if the entries, bindings and configurations differ in number.
pub fn configured_provenance(
    model: &EnergySystemFile,
    bindings: &[&ClassSpec],
    configured: &[ConfiguredEntry],
) -> Result<Vec<ConfiguredProvenance>, Refusal> {
    if model.components.len() != bindings.len() || model.components.len() != configured.len() {
        return Err(Refusal::value_error(
            "one binding and one configuration are needed for every component of the file.",
        ));
    }
    let mut provenance = Vec::with_capacity(model.components.len());
    for ((entry, class), built) in model.components.iter().zip(bindings).zip(configured) {
        let origin = class.presets.get(entry.preset.as_deref().unwrap_or(""));
        let built_from = match &entry.preset {
            Some(preset) => {
                BuiltFrom { kind: String::from(BuiltFrom::PRESET), name: Some(preset.clone()), arguments: vec![] }
            }
            None => BuiltFrom { kind: String::from(BuiltFrom::CONFIG), name: None, arguments: vec![] },
        };
        let mut overrides = Vec::new();
        if origin.is_some() {
            for (field, _) in &entry.config {
                let before = origin_value(origin_value_of(origin, class, field), field);
                let after = built.config.get(field).cloned().unwrap_or(Value::Null);
                overrides.push(OverriddenField { field: field.clone(), preset_default: before, value: after });
            }
        }
        provenance.push(ConfiguredProvenance {
            name: entry.name.clone(),
            class_path: class.class_path.clone(),
            built_from,
            overrides,
        });
    }
    Ok(provenance)
}

/// `AuditBuilder.origin_value`: the sentinel's wire spelling, a law's description, or the plain value.
pub fn origin_value(value: Value, field: &str) -> Value {
    if matches!(&value, Value::String(text) if text == crate::codec::AUTO) {
        return value;
    }
    if value.get("law").is_some() {
        return Value::String(law_description(&value, field));
    }
    value
}

/// The origin value of one overridden field: the preset's block, else the class's default.
fn origin_value_of(origin: Option<&BTreeMap<String, Value>>, class: &ClassSpec, field: &str) -> Value {
    origin
        .and_then(|block| block.get(field))
        .or_else(|| class.fields.iter().find(|spec| spec.name == field).map(|spec| &spec.default))
        .cloned()
        .unwrap_or(Value::Null)
}

/// The short description the sizing layer gives one inline law tree (`SizingLaw.describe`).
fn law_description(value: &Value, field: &str) -> String {
    if let (Some(sibling), Some(factor)) = (value.pointer("/law/inner/self"), value.pointer("/law/scaled")) {
        let name = sibling.as_str().unwrap_or(field);
        return format!("{} * Self(\"{name}\")", factor.as_f64().map(py_float_repr).unwrap_or_default());
    }
    value.to_string()
}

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

/// `EntryConfigurator.build` of a realized record: the configuration a component is handed, in its class's order.
///
/// # Errors
/// An `EnergySystemClassBindingError: EF-17` or `EF-1A` refusal for a key that is no field, an enum name the field
/// lacks, or a field a complete record omitted; `EF-04` for a path variable nobody registered.
pub fn realized_config(entry: &ComponentEntry, class: &ClassSpec, resolver: &PathResolver) -> Result<Value, Refusal> {
    let payload = ConfigValueCodec::to_deserializer_payload(&entry.config, &class.fields, &entry.name)?;
    handover_config(&payload, &class.fields, &entry.name, resolver)
}

/// `EntryConfigurator.build` of a sized written `config` block: the hand-over form the planner declares from.
///
/// Sizing writes back the same complete block a realized record carries, but as JSON and without a round trip
/// through YAML. The record reader's own codec, identity and `${var}` expansion give the component its `Fields`.
///
/// # Errors
/// An `EnergySystemClassBindingError: EF-17` or `EF-1A` refusal for a key that is no field, an enum name the field
/// lacks, or a field the sized block omitted; `EF-04` for a path variable nobody registered.
pub fn realized_config_of_written(
    block: &[(String, Value)],
    fields: &[FieldSpec],
    name: &str,
    resolver: &PathResolver,
) -> Result<Value, Refusal> {
    let payload = ConfigValueCodec::to_deserializer_payload_of_json(block, fields, name)?;
    handover_config(&payload, fields, name, resolver)
}

/// The hand-over configuration of a complete block, in the class's field order, with the entry's identity injected.
fn handover_config(
    payload: &BTreeMap<String, Value>,
    fields: &[FieldSpec],
    name: &str,
    resolver: &PathResolver,
) -> Result<Value, Refusal> {
    let mut written = Map::new();
    for field in fields {
        let location = format!("components.{name}.config.{}", field.name);
        let value = if field.name == IDENTITY_FIELD {
            component_id(name)
        } else {
            let Some(value) = payload.get(&field.name) else {
                return Err(refusal(
                    ENERGY_SYSTEM_CLASS_BINDING_ERROR,
                    EnergySystemErrorId::UNDECODABLE_VALUE,
                    location,
                    format!(
                        "the config block of '{name}' leaves '{}' out, but a record states every field.",
                        field.name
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
    use serde_json::json;

    /// A field of a synthetic manifest, with the parts the configurator reads.
    fn field(name: &str, path: bool, has_default: bool, default: Value) -> FieldSpec {
        FieldSpec {
            name: String::from(name),
            enum_members: None,
            path,
            admits: None,
            items: None,
            has_default,
            default,
        }
    }

    /// One entry of a synthetic authored file.
    fn entry(name: &str, preset: Option<&str>, config: Vec<(String, YamlValue)>) -> ComponentEntry {
        ComponentEntry {
            name: String::from(name),
            class_path: String::from("example.Component"),
            preset: preset.map(String::from),
            config,
            items: Vec::new(),
            sizing_sources: Vec::new(),
        }
    }

    /// A synthetic class: three fields and one preset whose second field holds an inline law.
    fn class() -> ClassSpec {
        ClassSpec {
            class_path: String::from("example.Component"),
            config_class: String::from("example.ComponentConfig"),
            fields: vec![
                field(IDENTITY_FIELD, false, false, Value::Null),
                field("first", false, true, json!(1)),
                field("second", false, true, json!(2)),
                field("third", true, true, json!("${inputs}/data")),
            ],
            presets: BTreeMap::from([(
                String::from("law"),
                BTreeMap::from([
                    (String::from("first"), json!(10)),
                    (String::from("second"), json!({"law": {"fact": "load"}})),
                    (String::from("third"), json!("${inputs}/preset")),
                ]),
            )]),
        }
    }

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
        let record_entry = ComponentEntry {
            name: String::from("weather"),
            class_path: String::from("hisim.components.weather.Weather"),
            preset: None,
            config: vec![
                (String::from("location"), YamlValue::String(String::from("Aachen"))),
                (String::from("source_path"), YamlValue::String(String::from("${inputs}/weather/aachen"))),
            ],
            items: Vec::new(),
            sizing_sources: Vec::new(),
        };
        let spec = ClassSpec {
            class_path: record_entry.class_path.clone(),
            config_class: String::from("WeatherConfig"),
            fields: vec![
                field("component_id", false, false, Value::Null),
                field("location", false, false, Value::Null),
                field("source_path", true, false, Value::Null),
            ],
            presets: BTreeMap::new(),
        };
        let resolver = PathResolver::parse(r#"{"inputs": "/data/inputs"}"#).expect("roots");
        let config = realized_config(&record_entry, &spec, &resolver).expect("a configuration");
        assert_eq!(config.get("component_id"), Some(&component_id("weather")));
        assert_eq!(config.get("source_path"), Some(&Value::String(String::from("/data/inputs/weather/aachen"))));
    }

    /// A sized JSON block reaches the same hand-over form as a realized record: identity, enum values and paths.
    #[test]
    fn a_sized_written_block_gets_the_record_handovers_form() {
        let mut fields = vec![
            field(IDENTITY_FIELD, false, false, Value::Null),
            field("mode", false, true, json!("FIRST")),
            field("source_path", true, true, json!("${inputs}/default")),
            field("power", false, true, json!("AUTO")),
        ];
        fields[1].enum_members = Some(std::collections::BTreeMap::from([
            (String::from("FIRST"), json!("first")),
            (String::from("SECOND"), json!("second")),
        ]));
        let resolved = 5;
        let block = vec![
            (String::from("mode"), json!("SECOND")),
            (String::from("source_path"), json!("${inputs}/sized")),
            (String::from("power"), json!(resolved)),
        ];
        let resolver = PathResolver::parse(r#"{"inputs": "/data/inputs"}"#).expect("roots");
        let config = realized_config_of_written(&block, &fields, "unit", &resolver).expect("a hand-over");
        assert_eq!(config.get("component_id"), Some(&component_id("unit")));
        assert_eq!(config.get("mode"), Some(&json!("second")));
        assert_eq!(config.get("source_path"), Some(&json!("/data/inputs/sized")));
        assert_eq!(config.get("power"), Some(&json!(resolved)));
    }

    /// A record that still carries `AUTO` is refused with the re-run's class and identifier.
    #[test]
    fn a_field_left_to_size_is_ef_61() {
        let entries = vec![entry(
            "boiler",
            None,
            vec![(String::from("power"), YamlValue::String(String::from(crate::codec::AUTO)))],
        )];
        let error = refuse_what_was_sized(&entries).expect_err("a sized field");
        assert_eq!(error.class_name, ENERGY_SYSTEM_RECORD_ERROR);
        assert!(error.message.starts_with("EF-61 at components.boiler.config:"), "{}", error.message);
        assert!(error.message.contains("power"), "{}", error.message);
    }

    /// An override replaces exactly its field: the preset's other fields and its inline law survive untouched.
    #[test]
    fn an_override_replaces_exactly_its_field() {
        let spec = class();
        let authored = entry("unit", Some("law"), vec![(String::from("first"), YamlValue::Integer(7))]);
        let resolver = PathResolver::parse("{}").expect("no roots");
        let configured =
            EntryConfigurator { entry: &authored, class: &spec, resolver: &resolver }.build().expect("a configuration");
        assert_eq!(configured.config.fields(), vec!["first", "second", "third"]);
        assert_eq!(configured.config.get("first"), Some(&json!(7)));
        assert_eq!(configured.config.get("second"), Some(&json!({"law": {"fact": "load"}})));
        assert_eq!(configured.config.get("third"), Some(&json!("${inputs}/preset")));
    }

    /// An entry without a preset gets every default, and its complete block replaces one of them.
    #[test]
    fn an_entry_without_a_preset_gets_every_default() {
        let spec = class();
        let authored = entry("unit", None, vec![(String::from("second"), YamlValue::Integer(9))]);
        let resolver = PathResolver::parse("{}").expect("no roots");
        let configured =
            EntryConfigurator { entry: &authored, class: &spec, resolver: &resolver }.build().expect("a configuration");
        assert_eq!(configured.config.get("first"), Some(&json!(1)));
        assert_eq!(configured.config.get("second"), Some(&json!(9)));
        assert_eq!(configured.config.get("third"), Some(&json!("${inputs}/data")));
    }

    /// An enum override, written by its member's value, comes back in the block by its member's name.
    #[test]
    fn an_enum_override_is_written_by_its_member_name() {
        let mut spec = class();
        spec.fields[1].enum_members =
            Some(BTreeMap::from([(String::from("FIRST"), json!("first")), (String::from("SECOND"), json!("second"))]));
        let authored =
            entry("unit", Some("law"), vec![(String::from("first"), YamlValue::String(String::from("second")))]);
        let resolver = PathResolver::parse("{}").expect("no roots");
        let configured =
            EntryConfigurator { entry: &authored, class: &spec, resolver: &resolver }.build().expect("a configuration");
        assert_eq!(configured.config.get("first"), Some(&json!("SECOND")));
    }

    /// An unknown preset cannot produce an origin and is refused with `EF-13`.
    #[test]
    fn an_unknown_preset_is_refused_by_the_configurator() {
        let spec = class();
        let authored = entry("unit", Some("missing"), Vec::new());
        let resolver = PathResolver::parse("{}").expect("no roots");
        let error = EntryConfigurator { entry: &authored, class: &spec, resolver: &resolver }
            .build()
            .expect_err("an unknown preset");
        assert_eq!(error.class_name, ENERGY_SYSTEM_CLASS_BINDING_ERROR);
        assert!(error.message.starts_with("EF-13 at components.unit.preset"), "{}", error.message);
    }

    /// A path field keeps its portable reference, and a concrete path below a root gains one.
    #[test]
    fn path_fields_are_written_in_their_portable_spelling() {
        let spec = class();
        let authored = entry(
            "unit",
            Some("law"),
            vec![(String::from("third"), YamlValue::String(String::from("/data/inputs/other")))],
        );
        let resolver = PathResolver::parse(r#"{"inputs": "/data/inputs"}"#).expect("roots");
        let configured =
            EntryConfigurator { entry: &authored, class: &spec, resolver: &resolver }.build().expect("a configuration");
        assert_eq!(configured.config.get("third"), Some(&json!("${inputs}/other")));
    }
}
