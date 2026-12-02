//! `tests/rust_references/configured_system.py`: the JSON of the configurations handed to the sizing kernel.
//!
//! `build_energy_system` reads an authored file, expands it, binds the classes and configures every entry; then
//! `resolve_sizing` receives the configurations. This module stops at that call: it writes, in the file's order, each
//! component's name, configuration class and written `config` block. Sizing the `AUTO` fields is a later bead.
//!
//! One module per Python step: [`crate::document`] reads the YAML, [`crate::loader`] builds the expanded file,
//! [`crate::entries`] reads an entry, [`crate::classes`] validates the bindings, [`crate::codec`] decodes the values,
//! [`crate::presets`] replaces the overridden fields, [`crate::configure`] realizes the origins and expands the paths,
//! [`crate::record`] writes the block in the class's field order, and [`crate::path_resolver`] symbolizes paths.

use hisim_component::Refusal;
use serde_json::{Map, Value};

use crate::classes::{self, ClassCatalogue, ClassSpec};
use crate::configure::{self, ConfiguredEntry};
use crate::loader::{self, EnergySystemFile};
use crate::path_resolver::PathResolver;
use crate::record::CONFIG_MANIFEST;

/// The name of an authored file in a refusal's location, as `RawDocument.read` names a file by its basename.
const AUTHORED_ORIGIN: &str = "authored.energy_system.yaml";

/// `ConfiguredSystem`: the authored file's expanded model, its class bindings and its written configurations.
///
/// The model carries each entry's input items and sizing sources; the resolver is the one the sizing kernel and the
/// hand-over conversion use. No sizing has taken place yet: `configure_energy_system` stops at `resolve_sizing`'s
/// input, as its Python counterpart's recorded call does.
#[derive(Debug, Clone)]
pub struct ConfiguredSystem {
    /// `EnergySystemReader.build` and `EnergySystemExecutor.expand`: the flat authored file, in file order.
    pub model: EnergySystemFile,
    /// `validate_classes`: the canonical class, configuration class, fields and presets of every entry.
    pub bindings: Vec<ClassSpec>,
    /// `configure_energy_system`: every entry's name, configuration class and complete written block.
    pub entries: Vec<ConfiguredEntry>,
    /// `PathResolver` built from the run's `${var}` roots.
    pub resolver: PathResolver,
}

/// `configured_system(file_text)`: the configured entries of one authored file, as JSON.
///
/// # Errors
/// A refusal Python's reader, class binder or configurator would give the same file, with its class and identifier.
pub fn configured_system_json(file_text: &str) -> Result<String, Refusal> {
    let catalogue = ClassCatalogue::parse(CONFIG_MANIFEST)?;
    configured_with_catalogue(file_text, &catalogue)
}

/// `build_energy_system`'s read, expand, validate and configure steps, with the run's `${var}` roots.
///
/// This is the configured system the sizing kernel is handed; a run without Python continues from here without
/// writing a realized record. Its bindings are cloned from the catalogue so the caller can outlive the catalogue.
///
/// # Errors
/// A refusal Python's reader, class binder or configurator would give the same file, with its class and identifier;
/// a `ValueError` for unreadable path roots.
pub fn configured_system_with_roots(file_text: &str, path_roots_json: &str) -> Result<ConfiguredSystem, Refusal> {
    let catalogue = ClassCatalogue::parse(CONFIG_MANIFEST)?;
    configure_with_catalogue(file_text, &catalogue, path_roots_json)
}

/// `configured_system` over a caller's catalogue, so a unit test can state a property without Python's classes.
///
/// The PyO3 module is given no path roots: an authored file writes its paths in the portable `${var}` spelling the
/// record writer emits, so resolving and symbolizing them is the identity.
pub fn configured_with_catalogue(file_text: &str, catalogue: &ClassCatalogue) -> Result<String, Refusal> {
    let configured = configure_with_catalogue(file_text, catalogue, "{}")?;
    configured_json(&configured.entries)
}

/// The four authored-file stages shared by the two callers of `configure_energy_system`.
fn configure_with_catalogue(
    file_text: &str,
    catalogue: &ClassCatalogue,
    path_roots_json: &str,
) -> Result<ConfiguredSystem, Refusal> {
    let model = loader::load_authored(file_text, AUTHORED_ORIGIN)?;
    let bindings = classes::validate_classes(&model, catalogue)?;
    let resolver = PathResolver::parse(path_roots_json)?;
    let entries = configure::configure_energy_system(&model, &bindings, &resolver)?;
    let owned_bindings = bindings.into_iter().cloned().collect();
    Ok(ConfiguredSystem { model, bindings: owned_bindings, entries, resolver })
}

/// `sizing_sources_bridge`: the authored file's per-consumer sources as the sizing kernel reads them.
///
/// A consumer with no `sizing_sources` is absent. A scalar reference stays a string and a many read stays a list,
/// so the kernel's shape check sees exactly what the file wrote.
///
/// # Errors
/// A `ValueError` refusal if the bridged mapping cannot be written as JSON.
pub fn sizing_sources_json(model: &EnergySystemFile) -> Result<String, Refusal> {
    let mut bridge = Map::new();
    for entry in &model.components {
        if entry.sizing_sources.is_empty() {
            continue;
        }
        let facts: Map<String, Value> = entry.sizing_sources.iter().cloned().collect();
        bridge.insert(entry.name.clone(), Value::Object(facts));
    }
    serde_json::to_string(&Value::Object(bridge))
        .map_err(|problem| Refusal::value_error(format!("the sizing sources cannot be written as JSON: {problem}")))
}

/// `configured_json`: `[{"name": ..., "config_class": ..., "config": {...}}, ...]`, fields in the class's order.
///
/// # Errors
/// A `ValueError` refusal if a written value cannot be serialized as JSON.
pub fn configured_json(entries: &[ConfiguredEntry]) -> Result<String, Refusal> {
    serde_json::to_string(entries)
        .map_err(|problem| Refusal::value_error(format!("the configured system cannot be written as JSON: {problem}")))
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::{json, Value};

    /// A synthetic manifest with one preset, an enum, a path and a field left to size.
    const MANIFEST: &str = r#"{"example.Component": {
        "spellings": ["example.Component"],
        "config_class": "example.ComponentConfig",
        "fields": [
            {"name": "component_id", "enum": null, "path": false, "has_default": false, "default": null},
            {"name": "mode", "enum": {"FIRST": "first", "SECOND": "second"}, "path": false, "has_default": true, "default": "FIRST"},
            {"name": "power", "enum": null, "path": false, "has_default": true, "default": "AUTO"},
            {"name": "source_path", "enum": null, "path": true, "has_default": true, "default": "${inputs}/default"}
        ],
        "presets": {"small": {"mode": "SECOND", "power": 1.0, "source_path": "${inputs}/preset"}}
    }}"#;

    /// The two entries of a synthetic authored file: one preset with an override, one complete block.
    const FILE: &str = "schema_version: 3\nname: Example\nsetup_kind: demo\ncomponents:\n  first:\n    class: example.Component\n    preset: small\n    config:\n      mode: first\n  second:\n    class: example.Component\n    config:\n      power: 2.0\n";

    /// One entry with the two facts the later stages need: an input item and both shapes of a sizing source.
    const WITH_ITEMS: &str = "schema_version: 3\nname: Example\nsetup_kind: demo\ncomponents:\n  meter:\n    class: example.Component\n    config:\n      power: 2.0\n    inputs: [source]\n    sizing_sources:\n      one: source.load\n      many: [source.load, other.load]\n";

    /// Every entry reaches the hand-over in the file's order, with its fields in the class's order.
    #[test]
    fn every_entry_and_field_keeps_its_written_order() {
        let catalogue = ClassCatalogue::parse(MANIFEST).expect("a manifest");
        let text = configured_with_catalogue(FILE, &catalogue).expect("a configured system");
        let entries: Value = serde_json::from_str(&text).expect("JSON");
        let list = entries.as_array().expect("an array");
        assert_eq!(list.len(), 2);
        assert_eq!(list[0]["name"], json!("first"));
        assert_eq!(list[1]["name"], json!("second"));
        assert_eq!(list[0]["config_class"], json!("example.ComponentConfig"));
        assert!(text.find("\"mode\"").expect("mode") < text.find("\"power\"").expect("power"), "{text}");
        assert!(text.find("\"power\"").expect("power") < text.find("\"source_path\"").expect("path"), "{text}");
    }

    /// The preset's fields survive, an override replaces only its field, and a complete block gets every default.
    #[test]
    fn a_preset_an_override_and_a_complete_block_reach_the_written_form() {
        let catalogue = ClassCatalogue::parse(MANIFEST).expect("a manifest");
        let text = configured_with_catalogue(FILE, &catalogue).expect("a configured system");
        let entries: Vec<Value> = serde_json::from_str(&text).expect("JSON");
        assert_eq!(entries[0]["config"]["mode"], json!("FIRST"));
        assert_eq!(entries[0]["config"]["power"], json!(1.0));
        assert_eq!(entries[0]["config"]["source_path"], json!("${inputs}/preset"));
        assert_eq!(entries[1]["config"]["mode"], json!("FIRST"));
        assert_eq!(entries[1]["config"]["power"], json!(2.0));
        assert_eq!(entries[1]["config"]["source_path"], json!("${inputs}/default"));
    }

    /// Input items and both spellings of `sizing_sources` reach the two stages after configuring.
    #[test]
    fn an_entrys_inputs_and_sizing_sources_survive_configuring() {
        let catalogue = ClassCatalogue::parse(MANIFEST).expect("a manifest");
        let configured = configure_with_catalogue(WITH_ITEMS, &catalogue, "{}").expect("a configured system");
        assert_eq!(configured.model.components[0].items[0]["source"], json!("source"));
        let sources: Value =
            serde_json::from_str(&sizing_sources_json(&configured.model).expect("sources")).expect("JSON");
        assert_eq!(sources["meter"]["one"], json!("source.load"));
        assert_eq!(sources["meter"]["many"], json!(["source.load", "other.load"]));
    }

    /// An authored concrete path below a registered root is configured in the record's portable spelling.
    #[test]
    fn a_registered_root_symbolizes_an_authored_path() {
        let catalogue = ClassCatalogue::parse(MANIFEST).expect("a manifest");
        let file = FILE.replace("power: 2.0", "source_path: /data/inputs/custom");
        let configured =
            configure_with_catalogue(&file, &catalogue, r#"{"inputs": "/data/inputs"}"#).expect("a configured system");
        let text = configured_json(&configured.entries).expect("JSON");
        let entries: Vec<Value> = serde_json::from_str(&text).expect("entries");
        assert_eq!(entries[1]["config"]["source_path"], json!("${inputs}/custom"));
    }

    /// An unknown preset is refused with the class and identifier of Python's binding rule.
    #[test]
    fn an_unknown_preset_is_ef_13() {
        let catalogue = ClassCatalogue::parse(MANIFEST).expect("a manifest");
        let text = FILE.replace("preset: small", "preset: tiny");
        let error = configured_with_catalogue(&text, &catalogue).expect_err("an unknown preset");
        assert_eq!(error.class_name, "EnergySystemClassBindingError");
        assert!(error.message.starts_with("EF-13 at components.first.preset"), "{}", error.message);
    }

    /// A construct Python's reader accepts but bead 4fhq.36.1 has not converted is a `NotImplementedError`.
    #[test]
    fn groups_are_refused_naming_the_expansion_bead() {
        let catalogue = ClassCatalogue::parse(MANIFEST).expect("a manifest");
        let text = format!("{FILE}groups:\n  extra:\n    enabled: true\n    components: {{}}\n");
        let error = configured_with_catalogue(&text, &catalogue).expect_err("a group");
        assert_eq!(error.class_name, "NotImplementedError");
        assert!(error.message.contains("4fhq.36.1"), "{}", error.message);
    }

    /// A version-3 file that imports assemblies is refused with Python's reader's `EF-01`.
    #[test]
    fn imports_in_a_version_3_file_are_ef_01() {
        let catalogue = ClassCatalogue::parse(MANIFEST).expect("a manifest");
        let text = format!("{FILE}imports: {{}}\n");
        let error = configured_with_catalogue(&text, &catalogue).expect_err("imports");
        assert_eq!(error.class_name, "EnergySystemFormatError");
        assert!(error.message.starts_with("EF-01 at authored.energy_system.yaml.imports"), "{}", error.message);
    }

    /// A named constructor Python's reader accepts is refused with bead 4fhq.36.1's name.
    #[test]
    fn a_named_constructor_is_not_implemented() {
        let catalogue = ClassCatalogue::parse(MANIFEST).expect("a manifest");
        let text = FILE.replace("preset: small", "constructor:\n      for_code:\n        code: X");
        let error = configured_with_catalogue(&text, &catalogue).expect_err("a constructor");
        assert_eq!(error.class_name, "NotImplementedError");
        assert!(error.message.contains("4fhq.36.1"), "{}", error.message);
    }
}
