//! A realized record and its parameters read as a run without Python reads them (spec §4.10, bead 4fhq.71).
//!
//! The realized record (`hisim/energy_system/record.py`) is the energy-system file a run writes back: every preset
//! expanded into a complete `config` block, every sized value written as the number it was sized to, nothing `AUTO`.
//! Reading it is Python's loader (`hisim/energy_system/loader.py`, `document.py`), the class binding (`classes.py`),
//! the codec (`codec.py`: an enum from its member's name to its value) and the configurator (`configure.py`: the
//! identity injected, the `${var}` paths expanded); `tests/rust_references/realized_record.py` states the JSON this
//! module must give, and `tests/test_rust_realized_record.py` compares it.
//!
//! What a configuration class's fields are (their order, which enum a value is a member of, which field is a path,
//! which spellings name a component class) is not knowable without Python: [`CONFIG_MANIFEST`] carries it, generated
//! by `python -m tests.rust_references.config_manifest` and kept current by the harness.

use std::collections::BTreeMap;

use hisim_component::Refusal;
use serde::ser::SerializeMap;
use serde::{Serialize, Serializer};
use serde_json::{json, Value};

use crate::classes::{ClassCatalogue, ClassSpec, FieldSpec};
use crate::configure;
use crate::energy_system_errors::{refusal, EnergySystemErrorId, ENERGY_SYSTEM_CLASS_BINDING_ERROR};
use crate::loader::{ComponentEntry, EnergySystemFile};
use crate::path_resolver::PathResolver;
use crate::simulation_parameters;

/// The name of the realized record in a refusal's location, as `RawDocument.read` names a file by its basename.
const RECORD_ORIGIN: &str = "realized.energy_system.yaml";

/// `ConfigBlockWriter.block`: a complete `config` block in the class's field order, identity left out.
///
/// `serde_json::Map` sorts its keys, so the written block owns its order and serializes it with `serialize_map`.
/// The values it writes are already in the form a record uses; `EntryConfigurator.expand_paths` symbolizes the paths.
#[derive(Debug, Clone)]
pub struct WrittenBlock(Vec<(String, Value)>);

impl Serialize for WrittenBlock {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        let mut map = serializer.serialize_map(Some(self.0.len()))?;
        for (key, value) in &self.0 {
            map.serialize_entry(key, value)?;
        }
        map.end()
    }
}

impl WrittenBlock {
    /// `ConfigBlockWriter.block`: every field of the configuration except its identity, in declaration order.
    ///
    /// # Errors
    /// An `EnergySystemClassBindingError: EF-1A` refusal when a field with no default is missing from the values.
    pub fn block(fields: &[FieldSpec], values: &BTreeMap<String, Value>, name: &str) -> Result<Self, Refusal> {
        let mut written = Vec::with_capacity(fields.len());
        for field in fields {
            if field.name == configure::IDENTITY_FIELD {
                continue;
            }
            let value = match values.get(&field.name) {
                Some(value) => value.clone(),
                None if field.has_default => field.default.clone(),
                None => {
                    return Err(refusal(
                        ENERGY_SYSTEM_CLASS_BINDING_ERROR,
                        EnergySystemErrorId::UNDECODABLE_VALUE,
                        format!("components.{name}.config.{}", field.name),
                        format!("the configuration of '{name}' leaves '{}' out.", field.name),
                    ));
                }
            };
            written.push((field.name.clone(), value));
        }
        Ok(Self(written))
    }

    /// The written value of one field, for a reader that checks what a configuration holds.
    pub fn get(&self, field: &str) -> Option<&Value> {
        self.0.iter().find(|(name, _)| name == field).map(|(_, value)| value)
    }

    /// The field names in the order they are written.
    pub fn fields(&self) -> Vec<&str> {
        self.0.iter().map(|(name, _)| name.as_str()).collect()
    }
}

/// The config manifest (`tests/rust_references/config_manifest.py`): every component class a file may name, by its
/// dotted path, with the spellings a file may write for it, its configuration class and every field in order with
/// its enum (member name to value) and whether it is a path.
pub const CONFIG_MANIFEST: &str = include_str!("../config_manifest.json");

/// Read a realized record and its parameters (both YAML text) with the path roots (a JSON object of variable name to
/// directory) into the JSON of `tests.rust_references.realized_record.realized_record_of`.
///
/// # Errors
/// An `EnergySystemFormatError: EF-03` refusal for invalid YAML or a document that is no mapping;
/// `EnergySystemClassBindingError: EF-10`, `EF-1A` or `EF-04` for a class, enum member or path variable nobody
/// registered; `EnergySystemRecordError: EF-61` for a field left `AUTO`; and a `NotImplementedError` refusal for the
/// structured identities of a record written from imported assemblies.
pub fn realized_record_json(
    record_text: &str,
    parameters_text: &str,
    path_roots_json: &str,
) -> Result<String, Refusal> {
    let parameters = simulation_parameters::read(parameters_text)?;
    let model = crate::loader::load(record_text, RECORD_ORIGIN)?;
    let catalogue = ClassCatalogue::parse(CONFIG_MANIFEST)?;
    let resolver = PathResolver::parse(path_roots_json)?;
    let bindings = bind_all(&model, &catalogue)?;
    let components = configure_all(&model, &bindings, &resolver)?;
    configure::refuse_what_was_sized(&model.components)?;
    let reading = json!({
        "name": model.name,
        "setup_kind": model.setup_kind,
        "simulation_parameters": parameters,
        "components": components,
    });
    serde_json::to_string(&reading)
        .map_err(|problem| Refusal::value_error(format!("the reading cannot be written as JSON: {problem}")))
}

/// `validate_classes`: bind every entry before one configuration is built, so `EF-10` outranks a value error.
fn bind_all<'a>(model: &EnergySystemFile, catalogue: &'a ClassCatalogue) -> Result<Vec<&'a ClassSpec>, Refusal> {
    model.components.iter().map(|entry| catalogue.bind(&entry.class_path, &entry.name)).collect()
}

/// `configure_energy_system`: build every component's hand-over configuration, in file order.
fn configure_all(
    model: &EnergySystemFile,
    bindings: &[&ClassSpec],
    resolver: &PathResolver,
) -> Result<Vec<Value>, Refusal> {
    let mut components = Vec::with_capacity(model.components.len());
    for (entry, class) in model.components.iter().zip(bindings) {
        components.push(component_json(entry, class, resolver)?);
    }
    Ok(components)
}

/// One component of `realized_record_of`: the file's key, the runtime name, both class paths, config and items.
fn component_json(entry: &ComponentEntry, class: &ClassSpec, resolver: &PathResolver) -> Result<Value, Refusal> {
    Ok(json!({
        "name": entry.name,
        "runtime_name": configure::runtime_name(&entry.name),
        "class": class.class_path,
        "config_class": class.config_class,
        "config": configure::realized_config(entry, class, resolver)?,
        "items": entry.items,
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A year's run parameters, used by the reading's unit tests without a golden record's values.
    const PARAMETERS: &str =
        "start_date: \"2021-01-01T00:00:00\"\nend_date: \"2022-01-01T00:00:00\"\nseconds_per_timestep: 900\n";

    /// The embedded manifest is JSON with a configuration class, its spellings and its fields for every component
    /// class; a manifest that does not parse would fail only when the first record is read.
    #[test]
    fn the_embedded_manifest_names_every_class_s_configuration() {
        let manifest: serde_json::Value = serde_json::from_str(CONFIG_MANIFEST).expect("the manifest is JSON");
        let classes = manifest.as_object().expect("an object of component classes");
        assert!(!classes.is_empty());
        for (class_path, entry) in classes {
            assert!(entry["config_class"].is_string(), "{class_path}");
            assert!(!entry["spellings"].as_array().expect("spellings").is_empty(), "{class_path}");
            assert!(entry["fields"].as_array().expect("fields").iter().all(|field| field["name"].is_string()));
        }
        assert!(!ClassCatalogue::parse(CONFIG_MANIFEST).expect("a catalogue").is_empty());
    }

    /// A record that is not a mapping is refused with the format error's class and identifier.
    #[test]
    fn invalid_record_yaml_is_ef_03() {
        let error = realized_record_json("components: [\n", PARAMETERS, "{}").expect_err("invalid YAML");
        assert_eq!(error.class_name, "EnergySystemFormatError");
        assert!(error.message.starts_with("EF-03 at realized.energy_system.yaml"), "{}", error.message);
    }

    /// A class no manifest spelling names is refused before its configuration block is interpreted.
    #[test]
    fn an_unknown_class_is_ef_10() {
        let record = "schema_version: 3\nname: Example\nsetup_kind: demo\ncomponents:\n  boiler:\n    class: hisim.components.no_such_module.Boiler\n    config: {}\n";
        let error = realized_record_json(record, PARAMETERS, "{}").expect_err("an unknown class");
        assert_eq!(error.class_name, "EnergySystemClassBindingError");
        assert!(error.message.starts_with("EF-10 at components.boiler.class"), "{}", error.message);
    }

    /// A complete block that still says `AUTO` is refused with the record's re-run error, after a class binds it.
    #[test]
    fn a_field_left_to_size_is_ef_61_after_binding_and_configuration() {
        let record = "schema_version: 3\nname: Example\nsetup_kind: demo\ncomponents:\n  numbers:\n    class: hisim.components.random_numbers.RandomNumbers\n    config:\n      minimum: 0.0\n      maximum: AUTO\n      seed: 1\n";
        let error = realized_record_json(record, PARAMETERS, "{}").expect_err("a sized field");
        assert_eq!(error.class_name, "EnergySystemRecordError");
        assert!(error.message.starts_with("EF-61 at components.numbers.config"), "{}", error.message);
        assert!(error.message.contains("maximum"), "{}", error.message);
    }

    /// The written block keeps the class's field order rather than a JSON map's sorted order.
    #[test]
    fn a_written_block_serializes_fields_in_the_class_s_order() {
        let fields = vec![
            FieldSpec {
                name: String::from("component_id"),
                enum_members: None,
                path: false,
                admits: None,
                items: None,
                has_default: false,
                default: Value::Null,
            },
            FieldSpec {
                name: String::from("zulu"),
                enum_members: None,
                path: false,
                admits: None,
                items: None,
                has_default: true,
                default: Value::Null,
            },
            FieldSpec {
                name: String::from("alpha"),
                enum_members: None,
                path: false,
                admits: None,
                items: None,
                has_default: true,
                default: Value::Null,
            },
        ];
        let values = BTreeMap::from([
            (String::from("zulu"), Value::Number(1.into())),
            (String::from("alpha"), Value::Number(2.into())),
        ]);
        let block = WrittenBlock::block(&fields, &values, "unit").expect("a block");
        assert_eq!(block.fields(), vec!["zulu", "alpha"]);
        let text = serde_json::to_string(&block).expect("JSON");
        assert!(text.find("\"zulu\"") < text.find("\"alpha\""), "{text}");
    }

    /// A record with no components still hands over the run's derived parameters and the file's own two names.
    #[test]
    fn the_reading_carries_the_file_names_and_derived_parameters() {
        let record = "schema_version: 3\nname: Empty\nsetup_kind: demo\ncomponents: {}\n";
        let reading: Value = serde_json::from_str(&realized_record_json(record, PARAMETERS, "{}").expect("a reading"))
            .expect("the reading is JSON");
        assert_eq!(reading.get("name"), Some(&Value::String(String::from("Empty"))));
        assert_eq!(reading.get("setup_kind"), Some(&Value::String(String::from("demo"))));
        assert_eq!(reading.get("components"), Some(&Value::Array(Vec::new())));
        assert_eq!(reading["simulation_parameters"]["year"], Value::Number(2021.into()));
    }
}
