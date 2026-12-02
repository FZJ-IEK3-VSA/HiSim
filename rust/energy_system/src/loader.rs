//! `hisim/energy_system/loader.py` and `executor.py`: `EnergySystemReader.build` and `EnergySystemExecutor.expand`.
//!
//! A realized record has no variants left and keeps only enabled groups, so this reader collects the top-level
//! components, then the surviving groups' components, in file order. An authored file starts one stage earlier: its
//! entries name a `preset` and a sparse `config` block of overrides instead of a complete block, and its schema
//! version is 3. It checks the schema version, the top-level keys, the mandatory name and setup kind, and each entry's
//! shape, without resolving a class. A record of a file that imported assemblies carries structured identities (an
//! `imports` address table, schema version 4, expanded names or an identity inside a `config` block); those are out
//! of scope and refused with a message that says so. Groups, variants, imports, assemblies and named constructors of
//! an authored file are refused: with Python's reader's refusal where Python refuses the same construct, otherwise
//! with a `NotImplementedError` naming bead 4fhq.36.1. Its `sizing_sources` are kept for the sizing bridge and the
//! record writer.

use hisim_component::Refusal;
use serde_json::Value;

use crate::document::{self, Mapping, ScalarVocabulary, YamlValue};
use crate::energy_system_errors::{
    format_refusal_with_alternatives, refusal, EnergySystemErrorId, ENERGY_SYSTEM_FORMAT_ERROR,
};
use crate::entries;

/// `EnergySystemFile.TOP_LEVEL_KEYS`: every key a version-3 or version-4 document may carry.
const TOP_LEVEL_KEYS: &[&str] =
    &["schema_version", "name", "setup_kind", "description", "components", "imports", "groups", "variants", "metadata"];
/// `Group.GROUP_KEYS`: a group's on/off flag and its components.
const GROUP_KEYS: &[&str] = &["enabled", "components"];
/// `Variant.VARIANT_KEYS`: a variant's selection and its options.
const VARIANT_KEYS: &[&str] = &["selected", "options"];
/// `VariantOption.OPTION_KEYS`: an option is one complete alternative components block.
const OPTION_KEYS: &[&str] = &["components"];
/// `SetupKind`: the four values a file may declare under `setup_kind`.
const SETUP_KINDS: &[&str] = &["demo", "residential", "commercial", "plant"];

/// `ComponentEntry`: one component of an authored file or a realized record, as the file writes it.
#[derive(Debug, Clone)]
pub struct ComponentEntry {
    /// The file's key, the whole identity of a component outside an assembly.
    pub name: String,
    /// The dotted class path as the file wrote it, not the canonical path a binding gives.
    pub class_path: String,
    /// The named preset that produces the configuration's origin, absent for a complete `config` block.
    pub preset: Option<String>,
    /// The complete configuration block of a record, or the sparse overrides of an authored entry.
    pub config: Mapping,
    /// The entry's input items as `model_dump(mode="json")` gives them.
    pub items: Vec<Value>,
    /// `sizing_sources_bridge`: every fact's reference or list of references, in the written form the kernel reads.
    pub sizing_sources: Vec<(String, Value)>,
}

/// Which direction of the file boundary one reading serves: an authored file or a realized record.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DocumentKind {
    /// A file an author wrote: schema version 3, presets and sparse overrides.
    Authored,
    /// A record a run wrote back: every `config` block complete, groups and variants expanded.
    RealizedRecord,
}

/// `EnergySystemFile`, after imports, groups and variants have been expanded: a name, a kind and ordered components.
#[derive(Debug, Clone)]
pub struct EnergySystemFile {
    /// The file's `name`.
    pub name: String,
    /// The declared `SetupKind`'s value, not its Python member name.
    pub setup_kind: String,
    /// Every live component, in file order.
    pub components: Vec<ComponentEntry>,
}

/// `RawDocument.read` plus `EnergySystemReader.build`: read an authored file's YAML into the model.
///
/// # Errors
/// An `EnergySystemFormatError` refusal for invalid YAML or a malformed document, or a `NotImplementedError` refusal
/// naming bead 4fhq.36.1 for a construct that bead has not converted.
pub fn load_authored(text: &str, origin: &str) -> Result<EnergySystemFile, Refusal> {
    let document = document::read(text, origin, ScalarVocabulary::Strict)?;
    build(&document, origin, DocumentKind::Authored)
}

/// `RawDocument.read` plus `EnergySystemReader.build`: read a realized record's YAML into the expanded model.
///
/// # Errors
/// An `EnergySystemFormatError` refusal for invalid YAML or a malformed document, or a `NotImplementedError` refusal
/// for a record whose components carry imported assemblies' structured identities.
pub fn load(text: &str, origin: &str) -> Result<EnergySystemFile, Refusal> {
    let document = document::read(text, origin, ScalarVocabulary::Strict)?;
    build(&document, origin, DocumentKind::RealizedRecord)
}

/// `EnergySystemReader.build`: check the document's top level and collect its live components in file order.
///
/// # Errors
/// An `EnergySystemFormatError` refusal for a bad schema version, unknown key, missing name or kind, or a malformed
/// entry; a `NotImplementedError` refusal for an out-of-scope construct.
pub fn build(document: &Mapping, origin: &str, kind: DocumentKind) -> Result<EnergySystemFile, Refusal> {
    if kind == DocumentKind::Authored {
        check_authored_top_level(document, origin)?;
    } else {
        check_schema(document, origin)?;
    }
    check_top_level_keys(document, origin)?;
    let name = required_string(document::get(document, "name"), &format!("{origin}.name"), "a non-empty string")?;
    let setup_kind = setup_kind(document::get(document, "setup_kind"), origin)?;
    let _ = document::string(document::get(document, "description"), &format!("{origin}.description"), false)?;
    let mut components =
        component_entries(document::get(document, "components"), &format!("{origin}.components"), kind)?;
    if kind == DocumentKind::RealizedRecord {
        components.extend(group_components(document::get(document, "groups"), &format!("{origin}.groups"))?);
        components.extend(variant_components(document::get(document, "variants"), &format!("{origin}.variants"))?);
    }
    if !["components", "groups", "variants", "imports"].iter().any(|key| document::get(document, key).is_some()) {
        return Err(refusal(
            ENERGY_SYSTEM_FORMAT_ERROR,
            EnergySystemErrorId::TOP_LEVEL_SHAPE,
            origin,
            "the document declares no components at all.",
        ));
    }
    if kind == DocumentKind::Authored {
        check_configuration_stated(&components)?;
    }
    Ok(EnergySystemFile { name, setup_kind, components })
}

/// `EnergySystemReader.build` of an authored file: the schema and every out-of-scope top-level block.
fn check_authored_top_level(document: &Mapping, origin: &str) -> Result<(), Refusal> {
    let version = document::get(document, "schema_version");
    match version {
        Some(YamlValue::Integer(3)) => {}
        Some(YamlValue::Integer(4)) => {
            return Err(authored_not_implemented(
                format!("{origin}.schema_version"),
                "schema version 4's imports and assemblies",
            ));
        }
        _ => {
            return Err(format_refusal_with_alternatives(
                EnergySystemErrorId::SCHEMA_VERSION,
                format!("{origin}.schema_version"),
                "the document declares no supported schema_version.",
                &[String::from("3"), String::from("4")],
                "schema versions",
                None,
            ));
        }
    }
    if document::get(document, "imports").is_some() {
        return Err(format_refusal_with_alternatives(
            EnergySystemErrorId::SCHEMA_VERSION,
            format!("{origin}.imports"),
            "the document imports assemblies but declares schema_version 3.",
            &[String::from("4")],
            "schema versions that import",
            None,
        ));
    }
    for key in ["groups", "variants"] {
        if document::get(document, key).is_some() {
            return Err(authored_not_implemented(format!("{origin}.{key}"), format!("the expansion of {key}")));
        }
    }
    if let Some(metadata) = document::get(document, "metadata") {
        let block = document::mapping(Some(metadata), &format!("{origin}.metadata"))?;
        if document::get(block, "imports").is_some() {
            return Err(authored_not_implemented(
                format!("{origin}.metadata.imports"),
                "the address table of imported assemblies",
            ));
        }
        return Err(refusal(
            ENERGY_SYSTEM_FORMAT_ERROR,
            EnergySystemErrorId::METADATA_ON_A_PLAIN_RUN,
            origin,
            "this file carries a 'metadata' block, which only a generated run record has.",
        ));
    }
    Ok(())
}

/// A construct of bead 4fhq.36.1's expansion that this reader has not converted.
pub fn authored_not_implemented(location: impl Into<String>, construct: impl Into<String>) -> Refusal {
    Refusal::new(
        "NotImplementedError",
        format!("not implemented at {}: {} (bead 4fhq.36.1 has not converted it).", location.into(), construct.into()),
    )
}

/// `ConfigurationStated`: an entry with neither a preset nor a `config` block says nothing about its configuration.
fn check_configuration_stated(components: &[ComponentEntry]) -> Result<(), Refusal> {
    for entry in components {
        if entry.preset.is_none() && entry.config.is_empty() {
            return Err(refusal(
                ENERGY_SYSTEM_FORMAT_ERROR,
                EnergySystemErrorId::NO_CONFIGURATION_SOURCE,
                format!("components.{}", entry.name),
                format!("'{}' says nothing about how it is configured.", entry.name),
            ));
        }
    }
    Ok(())
}

/// `_check_schema_version` and the out-of-scope assembly check: version 3 records have no import address table.
fn check_schema(document: &Mapping, origin: &str) -> Result<(), Refusal> {
    let version = document::get(document, "schema_version");
    let supported = matches!(version, Some(YamlValue::Integer(3 | 4)));
    if !supported {
        return Err(format_refusal_with_alternatives(
            EnergySystemErrorId::SCHEMA_VERSION,
            format!("{origin}.schema_version"),
            "the document declares no supported schema_version.",
            &[String::from("3"), String::from("4")],
            "schema versions",
            None,
        ));
    }
    if matches!(version, Some(YamlValue::Integer(4)))
        || document::get(document, "imports").is_some()
        || metadata_has_imports(document)?
    {
        return Err(document::not_implemented(
            format!("{origin}.metadata.imports"),
            "records of files that import assemblies carry structured identities, which are not implemented",
        ));
    }
    Ok(())
}

/// `AddressTable.from_metadata`: an `imports` block in metadata means expanded addresses and identities.
fn metadata_has_imports(document: &Mapping) -> Result<bool, Refusal> {
    let metadata = document::mapping(document::get(document, "metadata"), "metadata")?;
    Ok(document::get(metadata, "imports").is_some())
}

/// `_build`'s unknown-key check, with the top-level keys Python lists in its message.
fn check_top_level_keys(document: &Mapping, origin: &str) -> Result<(), Refusal> {
    let alternatives: Vec<String> = TOP_LEVEL_KEYS.iter().map(|key| (*key).to_string()).collect();
    for (key, _) in document {
        if TOP_LEVEL_KEYS.contains(&key.as_str()) {
            continue;
        }
        return Err(format_refusal_with_alternatives(
            EnergySystemErrorId::TOP_LEVEL_SHAPE,
            format!("{origin}.{key}"),
            format!("'{key}' is not a top-level key of an energy-system file."),
            &alternatives,
            "top-level keys",
            Some(key),
        ));
    }
    Ok(())
}

/// `_setup_kind`: the kind's value, which is mandatory and has no default.
fn setup_kind(value: Option<&YamlValue>, origin: &str) -> Result<String, Refusal> {
    let Some(YamlValue::String(written)) = value else {
        return Err(refusal(
            ENERGY_SYSTEM_FORMAT_ERROR,
            EnergySystemErrorId::TOP_LEVEL_SHAPE,
            format!("{origin}.setup_kind"),
            "the document declares no setup_kind: every energy-system file states what it is.",
        ));
    };
    if !SETUP_KINDS.contains(&written.as_str()) {
        let alternatives: Vec<String> = SETUP_KINDS.iter().map(|kind| (*kind).to_string()).collect();
        return Err(format_refusal_with_alternatives(
            EnergySystemErrorId::TOP_LEVEL_SHAPE,
            format!("{origin}.setup_kind"),
            format!("the document declares setup_kind '{written}'."),
            &alternatives,
            "setup kinds",
            Some(written),
        ));
    }
    Ok(written.clone())
}

/// `RawDocument.string` where a present value is mandatory: no caller supplies a default.
pub fn required_string(value: Option<&YamlValue>, location: &str, expected: &str) -> Result<String, Refusal> {
    match document::string(value, location, true)? {
        Some(text) => Ok(text),
        None => Err(document::malformed(location, &YamlValue::Null, expected)),
    }
}

/// `EntryReader.components`: every entry of a components mapping, checked and kept in written order.
fn component_entries(
    value: Option<&YamlValue>,
    location: &str,
    kind: DocumentKind,
) -> Result<Vec<ComponentEntry>, Refusal> {
    let block = document::mapping(value, location)?;
    let mut components = Vec::with_capacity(block.len());
    for (name, raw) in block {
        if kind == DocumentKind::RealizedRecord && name.contains('-') {
            return Err(document::not_implemented(
                format!("{location}.{name}"),
                "expanded assembly addresses and their structured identities are not implemented",
            ));
        }
        entries::check_identifier(name, location, "component")?;
        components.push(entries::entry(name, raw, &format!("{location}.{name}"), kind)?);
    }
    Ok(components)
}

/// `EnergySystemExecutor.expand`: enabled groups survive; disabled groups contribute no components.
fn group_components(value: Option<&YamlValue>, location: &str) -> Result<Vec<ComponentEntry>, Refusal> {
    let groups = document::mapping(value, location)?;
    let mut components = Vec::new();
    for (name, raw) in groups {
        entries::check_identifier(name, location, "group")?;
        let group_location = format!("{location}.{name}");
        let body = document::mapping(Some(raw), &group_location)?;
        check_block_keys(body, GROUP_KEYS, &group_location, "group")?;
        let enabled = match document::get(body, "enabled") {
            Some(YamlValue::Bool(flag)) => *flag,
            _ => {
                return Err(refusal(
                    ENERGY_SYSTEM_FORMAT_ERROR,
                    EnergySystemErrorId::MALFORMED_BLOCK,
                    format!("{group_location}.enabled"),
                    format!("group '{name}' has no boolean 'enabled' flag."),
                ));
            }
        };
        if enabled {
            components.extend(component_entries(
                document::get(body, "components"),
                &format!("{group_location}.components"),
                DocumentKind::RealizedRecord,
            )?);
        }
    }
    Ok(components)
}

/// `EnergySystemExecutor.expand`: only one option of each variant survives, selected by its name.
fn variant_components(value: Option<&YamlValue>, location: &str) -> Result<Vec<ComponentEntry>, Refusal> {
    let variants = document::mapping(value, location)?;
    let mut components = Vec::new();
    for (name, raw) in variants {
        entries::check_identifier(name, location, "variant")?;
        let variant_location = format!("{location}.{name}");
        let body = document::mapping(Some(raw), &variant_location)?;
        check_block_keys(body, VARIANT_KEYS, &variant_location, "variant")?;
        let selected = required_string(
            document::get(body, "selected"),
            &format!("{variant_location}.selected"),
            "a non-empty string",
        )?;
        let options = document::mapping(document::get(body, "options"), &format!("{variant_location}.options"))?;
        let Some(option_raw) = document::get(options, &selected) else {
            return Err(refusal(
                ENERGY_SYSTEM_FORMAT_ERROR,
                EnergySystemErrorId::MALFORMED_BLOCK,
                format!("{variant_location}.selected"),
                format!("variant '{name}' selects '{selected}', which is none of its options."),
            ));
        };
        let option_location = format!("{variant_location}.options.{selected}");
        let option_body = document::mapping(Some(option_raw), &option_location)?;
        check_block_keys(option_body, OPTION_KEYS, &option_location, "variant option")?;
        components.extend(component_entries(
            document::get(option_body, "components"),
            &format!("{option_location}.components"),
            DocumentKind::RealizedRecord,
        )?);
    }
    Ok(components)
}

/// `_check_block_keys`: groups, variants and options all have a closed set of keys.
fn check_block_keys(body: &[(String, YamlValue)], allowed: &[&str], location: &str, role: &str) -> Result<(), Refusal> {
    let alternatives: Vec<String> = allowed.iter().map(|key| (*key).to_string()).collect();
    for (key, _) in body {
        if allowed.contains(&key.as_str()) {
            continue;
        }
        return Err(format_refusal_with_alternatives(
            EnergySystemErrorId::UNKNOWN_ENTRY_KEY,
            format!("{location}.{key}"),
            format!("'{key}' is not a key of a {role}."),
            &alternatives,
            &format!("{role} keys"),
            Some(key),
        ));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A realized record's components keep their file order and their input items survive the loader.
    #[test]
    fn a_flat_record_keeps_file_order_and_items() {
        let text = "schema_version: 3\nname: Example\nsetup_kind: residential\ncomponents:\n  first:\n    class: Example.One\n    config:\n      size: 20\n    inputs: [second]\n  second:\n    class: Example.Two\n    config: {}\n";
        let model = load(text, "realized.energy_system.yaml").expect("a record");
        assert_eq!(model.name, "Example");
        assert_eq!(model.setup_kind, "residential");
        assert_eq!(model.components.len(), 2);
        assert_eq!(model.components[0].name, "first");
        assert_eq!(model.components[0].items.len(), 1);
    }

    /// An import address table and a config identity both signal the out-of-scope assembly identities.
    #[test]
    fn imported_identities_are_refused_as_not_implemented() {
        let imported = "schema_version: 3\nname: Example\nsetup_kind: demo\ncomponents: {}\nmetadata:\n  imports:\n    addresses: {}\n";
        let identity = "schema_version: 3\nname: Example\nsetup_kind: demo\ncomponents:\n  pv:\n    class: Example.PV\n    config:\n      component_id:\n        name: PVSystem\n";
        for text in [imported, identity] {
            let error = load(text, "realized.energy_system.yaml").expect_err("an assembly identity");
            assert_eq!(error.class_name, "NotImplementedError");
            assert!(error.message.contains("not implemented"), "{}", error.message);
        }
    }

    /// A foreign top-level key and a missing schema version are refused before a class is bound.
    #[test]
    fn top_level_shape_and_schema_version_are_checked_first() {
        let unknown =
            load("schema_version: 3\nname: Example\nsetup_kind: demo\nunknown: 1\ncomponents: {}\n", "record")
                .expect_err("an unknown key");
        assert!(unknown.message.starts_with("EF-03 at record.unknown"), "{}", unknown.message);
        let version = load("name: Example\nsetup_kind: demo\ncomponents: {}\n", "record").expect_err("no version");
        assert!(version.message.starts_with("EF-01 at record.schema_version"), "{}", version.message);
    }
}
