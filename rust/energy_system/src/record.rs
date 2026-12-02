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
use crate::codec::AUTO;
use crate::configure;
use crate::document::{self, Mapping, YamlValue};
use crate::emitter::{EnergySystemDocument, Node, Scalar as DocumentScalar, Value as DocumentValue};
use crate::energy_system_errors::{
    refusal, EnergySystemErrorId, ENERGY_SYSTEM_CLASS_BINDING_ERROR, ENERGY_SYSTEM_RECORD_ERROR,
};
use crate::loader::{self, ComponentEntry, EnergySystemFile};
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

    /// `ConfigBlockWriter.block`'s complete ordered block, for the record writer and the audit.
    pub fn written_entries(&self) -> &[(String, Value)] {
        &self.0
    }

    /// A complete block the sizing kernel has already written, in the class's field order.
    #[must_use]
    pub fn from_written_entries(entries: Vec<(String, Value)>) -> Self {
        Self(entries)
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

/// `ConfigBlockWriter`: a resolved configuration in the complete form a record writes.
pub struct ConfigBlockWriter;

impl ConfigBlockWriter {
    /// `IDENTITY_FIELD`: the one field the entry's key already names.
    pub const IDENTITY_FIELD: &'static str = configure::IDENTITY_FIELD;

    /// `ConfigBlockWriter.block`: every field except the identity, in declaration order.
    ///
    /// # Errors
    /// An `EnergySystemClassBindingError: EF-1A` when a field with no default is missing.
    pub fn block(fields: &[FieldSpec], values: &BTreeMap<String, Value>, name: &str) -> Result<WrittenBlock, Refusal> {
        WrittenBlock::block(fields, values, name)
    }

    /// `ConfigBlockWriter.plain`: reduce one configuration value to the plain data a record carries.
    ///
    /// # Errors
    /// A `ValueError` refusal if a JSON value cannot be written as YAML.
    pub fn plain(value: &Value, _name: &str, path: &str) -> Result<Value, Refusal> {
        match value {
            Value::Null | Value::Bool(_) | Value::Number(_) | Value::String(_) => Ok(value.clone()),
            Value::Array(items) => {
                let mut written = Vec::with_capacity(items.len());
                for (index, item) in items.iter().enumerate() {
                    written.push(Self::plain(item, _name, &format!("{path}[{index}]"))?);
                }
                Ok(Value::Array(written))
            }
            Value::Object(entries) => {
                let mut written = serde_json::Map::new();
                for (key, item) in entries {
                    written.insert(key.clone(), Self::plain(item, _name, &format!("{path}.{key}"))?);
                }
                Ok(Value::Object(written))
            }
        }
    }
}

/// One successful fact lookup of a sizing resolution report, as `SizingSourceWriter` reads it.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct FactLookup {
    /// The component that read the fact.
    pub consumer: String,
    /// The fact's `SizingContext` field name.
    pub fact: String,
    /// The provider that answered it.
    pub source: String,
    /// Whether this lookup is one of a `Sum(Many(...))` read.
    pub many: bool,
}

/// `AnySizingSource`: one scalar reference or the list of references of a many read.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum SizingSource {
    /// One `<component>.<fact>` reference.
    One(String),
    /// One reference per provider, even when only one provider answers.
    Many(Vec<String>),
}

impl SizingSource {
    /// `SourceReference.from_written`: the written shape of one sizing source.
    ///
    /// # Errors
    /// An `EnergySystemFormatError: EF-07` for a value that is neither a scalar nor a list of references.
    pub fn from_yaml(value: &YamlValue, location: &str) -> Result<Self, Refusal> {
        match value {
            YamlValue::String(text) => Ok(Self::One(text.clone())),
            YamlValue::Sequence(items) => {
                let references = items
                    .iter()
                    .map(|item| match item {
                        YamlValue::String(text) => Ok(text.clone()),
                        other => Err(document::malformed(location, other, "a list of references")),
                    })
                    .collect::<Result<Vec<_>, _>>()?;
                Ok(Self::Many(references))
            }
            other => Err(document::malformed(location, other, "a reference or a list of them")),
        }
    }

    /// `EnergySystemEmitter.entry`: the written value of this sizing source.
    #[must_use]
    pub fn to_node(&self) -> Node {
        match self {
            Self::One(text) => Node::text(text.clone()),
            Self::Many(references) => Node::sequence(references.iter().map(|text| Node::text(text.clone())).collect()),
        }
    }
}

/// `(consumer, [(fact, providers)])`, in resolution order.
type ConsumerReads = Vec<(String, Vec<(String, Vec<String>)>)>;

/// `SizingSourceWriter`: the reads of one run, grouped by consumer and fact.
#[derive(Debug, Clone, Default)]
pub struct SizingSourceWriter {
    /// The report's reads, grouped by consumer and fact.
    reads: ConsumerReads,
    /// `(consumer, fact)` of every many read.
    many: Vec<(String, String)>,
}

impl SizingSourceWriter {
    /// `SizingSourceWriter.__init__`: collect the report's lookups in resolution order.
    #[must_use]
    pub fn new(lookups: &[FactLookup]) -> Self {
        let mut writer = Self::default();
        for lookup in lookups {
            let key = (lookup.consumer.clone(), lookup.fact.clone());
            if lookup.many && !writer.many.contains(&key) {
                writer.many.push(key);
            }
            let position = writer.reads.iter().position(|(name, _)| name == &lookup.consumer);
            let index = match position {
                Some(index) => index,
                None => {
                    writer.reads.push((lookup.consumer.clone(), Vec::new()));
                    writer.reads.len() - 1
                }
            };
            let facts = &mut writer.reads[index].1;
            let fact_position = facts.iter().position(|(fact, _)| fact == &lookup.fact);
            let fact_index = match fact_position {
                Some(index) => index,
                None => {
                    facts.push((lookup.fact.clone(), Vec::new()));
                    facts.len() - 1
                }
            };
            let providers = &mut facts[fact_index].1;
            if !providers.contains(&lookup.source) {
                providers.push(lookup.source.clone());
            }
        }
        writer
    }

    /// `SizingSourceWriter.block`: the author's lines, then every read the author did not have to write.
    #[must_use]
    pub fn block(&self, consumer: &str, written: &[(String, SizingSource)]) -> Vec<(String, SizingSource)> {
        let mut block = written.to_vec();
        for (fact, providers) in self.reads_of(consumer) {
            if written.iter().any(|(name, _)| name == fact) {
                continue;
            }
            let references: Vec<String> = providers.iter().map(|provider| format!("{provider}.{fact}")).collect();
            let many = self.many.contains(&(consumer.to_string(), fact.clone()));
            let mut items = references.into_iter();
            let first = items.next();
            let rest: Vec<String> = items.collect();
            let source = if !many && rest.is_empty() {
                match first {
                    Some(one) => SizingSource::One(one),
                    None => SizingSource::Many(Vec::new()),
                }
            } else {
                SizingSource::Many(first.into_iter().chain(rest).collect())
            };
            block.push((fact.clone(), source));
        }
        block
    }

    /// `SizingSourceWriter.added_facts`: the facts the record wrote that the author did not.
    #[must_use]
    pub fn added_facts(&self, consumer: &str, written: &[(String, SizingSource)]) -> Vec<String> {
        self.reads_of(consumer)
            .iter()
            .filter(|(fact, _)| !written.iter().any(|(name, _)| name == fact))
            .map(|(fact, _)| fact.clone())
            .collect()
    }

    /// The reads of one consumer, in resolution order.
    fn reads_of(&self, consumer: &str) -> &[(String, Vec<String>)] {
        self.reads.iter().find(|(name, _)| name == consumer).map_or(&[], |(_, facts)| facts.as_slice())
    }
}

/// One realized configuration, in the class's field order, after sizing.
#[derive(Debug, Clone)]
pub struct RealizedConfig {
    /// The component's key in the file.
    pub name: String,
    /// `ConfigBlockWriter.block`'s complete block.
    pub config: WrittenBlock,
}

/// `RecordRealizer`: rewrite an authored document into the statement of what one run built.
pub struct RecordRealizer<'a> {
    /// The authored file's top-level mapping, before expansion resolved its groups.
    authored: &'a Mapping,
    /// Every component's complete configuration, by the entry's key.
    configs: BTreeMap<&'a str, &'a WrittenBlock>,
    /// The run's fact reads, for the complete `sizing_sources` blocks.
    sources: SizingSourceWriter,
    /// `RunMetadata.collect`'s reproduction block.
    metadata: Vec<(String, Value)>,
    /// Declaration order of nested mappings, from the manifest and the authored document.
    orders: BTreeMap<String, Vec<String>>,
}

impl<'a> RecordRealizer<'a> {
    /// `RecordRealizer.__init__`: one built system's file, configurations, lookups and metadata.
    ///
    /// # Errors
    /// An `EnergySystemFormatError` if the committed config manifest cannot be read as one ordered document.
    pub fn new(
        authored: &'a Mapping,
        configs: &'a [RealizedConfig],
        lookups: &[FactLookup],
        metadata: Vec<(String, Value)>,
    ) -> Result<Self, Refusal> {
        let configs = configs.iter().map(|entry| (entry.name.as_str(), &entry.config)).collect();
        let orders = crate::emitter::object_orders(CONFIG_MANIFEST, authored)?;
        Ok(Self { authored, configs, sources: SizingSourceWriter::new(lookups), metadata, orders })
    }

    /// `RecordRealizer.realize`: the same file, with every entry stated in full and a metadata block.
    ///
    /// # Errors
    /// An `EnergySystemFormatError` for a malformed authored document, or `EnergySystemRecordError: EF-60` when the
    /// finished document is not fully concrete.
    pub fn realize(&self) -> Result<EnergySystemDocument, Refusal> {
        let components = self.components(document::get(self.authored, "components"), "components")?;
        let groups = self.groups(document::get(self.authored, "groups"), "groups")?;
        let record = EnergySystemDocument {
            schema_version: integer_field(self.authored, "schema_version")?,
            name: loader::required_string(document::get(self.authored, "name"), "authored.name", "a non-empty string")?,
            setup_kind: loader::required_string(
                document::get(self.authored, "setup_kind"),
                "authored.setup_kind",
                "a non-empty string",
            )?,
            description: document::string(document::get(self.authored, "description"), "authored.description", false)?,
            components,
            imports: plain_block(document::get(self.authored, "imports"), "imports")?,
            groups,
            variants: plain_block(document::get(self.authored, "variants"), "variants")?,
            metadata: self.metadata.clone(),
        };
        assert_fully_concrete(&record)?;
        Ok(record)
    }

    /// `RecordRealizer.entry`: one entry's complete `config` and `sizing_sources` blocks.
    fn entry(&self, name: &str, body: &Mapping) -> Result<Node, Refusal> {
        let mut written_sources = Vec::new();
        let mut nodes: Vec<(String, Node)> = Vec::new();
        let mut has_config = false;
        for (key, value) in body {
            match key.as_str() {
                "preset" | "constructor" => {}
                "config" => {
                    has_config = true;
                    nodes.push((key.clone(), self.config(name)?));
                }
                "sizing_sources" => {
                    written_sources = written_sizing_sources(value, &format!("components.{name}.sizing_sources"))?;
                    nodes.push((key.clone(), Node::mapping(Vec::new())));
                }
                _ => nodes.push((key.clone(), Node::from_yaml(value))),
            }
        }
        if !has_config {
            nodes.push((String::from("config"), self.config(name)?));
        }
        let sources = self.sources.block(name, &written_sources);
        if sources.is_empty() {
            nodes.retain(|(key, _)| key != "sizing_sources");
        } else {
            set_or_append(&mut nodes, "sizing_sources", sources_node(&sources));
        }
        Ok(Node::mapping(nodes))
    }

    /// `ConfigBlockWriter.block` of one entry, as a commentable document node.
    fn config(&self, name: &str) -> Result<Node, Refusal> {
        let block = self.configs.get(name).ok_or_else(|| {
            Refusal::value_error(format!("the realized configuration of '{name}' is missing from the sizing outcome."))
        })?;
        let entries = block
            .written_entries()
            .iter()
            .map(|(field, value)| {
                let plain = ConfigBlockWriter::plain(value, name, field)?;
                Ok((field.clone(), Node::from_json_ordered(&plain, &self.orders)?))
            })
            .collect::<Result<Vec<_>, Refusal>>()?;
        Ok(Node::mapping(entries))
    }

    /// Every component of one `components` block, in written order.
    fn components(&self, value: Option<&YamlValue>, location: &str) -> Result<Vec<(String, Node)>, Refusal> {
        document::mapping(value, location)?
            .iter()
            .map(|(name, raw)| {
                let body = raw.as_mapping().ok_or_else(|| document::malformed(location, raw, "a mapping"))?;
                Ok((name.clone(), self.entry(name, body)?))
            })
            .collect()
    }

    /// `RecordRealizer._group`: a surviving group's entries, realized in the same way.
    fn groups(&self, value: Option<&YamlValue>, location: &str) -> Result<Vec<(String, Node)>, Refusal> {
        document::mapping(value, location)?
            .iter()
            .map(|(name, raw)| {
                let body = raw.as_mapping().ok_or_else(|| document::malformed(location, raw, "a mapping"))?;
                let mut nodes = Vec::new();
                for (key, item) in body {
                    if key == "components" {
                        let components = self.components(Some(item), &format!("{location}.{name}.components"))?;
                        nodes.push((key.clone(), Node::mapping(components)));
                    } else {
                        nodes.push((key.clone(), Node::from_yaml(item)));
                    }
                }
                Ok((name.clone(), Node::mapping(nodes)))
            })
            .collect()
    }
}

/// `assert_fully_concrete`: refuse a record that still names a builder or asks to be sized.
///
/// # Errors
/// An `EnergySystemRecordError: EF-60` naming the entry and, for a sentinel, its dotted path.
pub fn assert_fully_concrete(record: &EnergySystemDocument) -> Result<(), Refusal> {
    for (name, entry) in all_entries(record) {
        if entry.get("preset").is_some() || entry.get("constructor").is_some() {
            return Err(refusal(
                ENERGY_SYSTEM_RECORD_ERROR,
                EnergySystemErrorId::RECORD_NOT_CONCRETE,
                format!("components.{name}"),
                format!("the record of '{name}' still names a preset or a constructor instead of the configuration it produced."),
            ));
        }
    }
    assert_no_sentinels(record)
}

/// `assert_no_sentinels`: the first `AUTO` path of a generated file, in the order it is written.
///
/// # Errors
/// An `EnergySystemRecordError: EF-60` for the first sentinel found.
pub fn assert_no_sentinels(record: &EnergySystemDocument) -> Result<(), Refusal> {
    for (name, entry) in all_entries(record) {
        if let Some(config) = entry.get("config") {
            if let Some(path) = sentinel_paths(config, String::new()).into_iter().next() {
                return Err(sentinel_refusal(name, &path));
            }
        }
    }
    Ok(())
}

/// Every entry of a record, top-level and grouped, in the order the emitter writes them.
fn all_entries(record: &EnergySystemDocument) -> Vec<(&String, &Node)> {
    let mut entries: Vec<(&String, &Node)> = record.components.iter().map(|(name, node)| (name, node)).collect();
    for (_, group) in &record.groups {
        if let Some(components) = group.get("components").and_then(Node::as_mapping) {
            entries.extend(components.iter().map(|(name, node)| (name, node)));
        }
    }
    entries
}

/// `_sentinel_paths`: one dotted path per `AUTO` string inside a value tree.
fn sentinel_paths(node: &Node, prefix: String) -> Vec<String> {
    match &node.value {
        DocumentValue::Scalar(DocumentScalar::Text(text)) if text == AUTO => vec![prefix],
        DocumentValue::Mapping(entries) => {
            entries.iter().flat_map(|(key, value)| sentinel_paths(value, join_path(&prefix, key))).collect()
        }
        DocumentValue::Sequence(items) => items
            .iter()
            .enumerate()
            .flat_map(|(index, value)| sentinel_paths(value, join_path(&prefix, &index.to_string())))
            .collect(),
        _ => Vec::new(),
    }
}

/// A dotted path of one nested value.
fn join_path(prefix: &str, key: &str) -> String {
    if prefix.is_empty() {
        key.to_string()
    } else {
        format!("{prefix}.{key}")
    }
}

/// The `EF-60` refusal of one sentinel, shared by the two checks.
fn sentinel_refusal(name: &str, path: &str) -> Refusal {
    refusal(
        ENERGY_SYSTEM_RECORD_ERROR,
        EnergySystemErrorId::RECORD_NOT_CONCRETE,
        format!("components.{name}.config.{path}"),
        format!("the generated file for '{name}' still says '{AUTO}', so re-running it would size that field again instead of reproducing this run."),
    )
}

/// `realize`: build the realized record of one authored file from its configurations, lookups and metadata.
///
/// # Errors
/// The authored document's format refusals, or `EnergySystemRecordError: EF-60` for a record that is not concrete.
pub fn realize(
    authored: &Mapping,
    configs: &[RealizedConfig],
    lookups: &[FactLookup],
    metadata: Vec<(String, Value)>,
) -> Result<EnergySystemDocument, Refusal> {
    RecordRealizer::new(authored, configs, lookups, metadata)?.realize()
}

/// A top-level block whose entries are carried over unchanged.
fn plain_block(value: Option<&YamlValue>, location: &str) -> Result<Vec<(String, Node)>, Refusal> {
    Ok(document::mapping(value, location)?.iter().map(|(key, item)| (key.clone(), Node::from_yaml(item))).collect())
}

/// A top-level integer, for the schema version.
fn integer_field(values: &Mapping, key: &str) -> Result<i64, Refusal> {
    match document::get(values, key) {
        Some(YamlValue::Integer(version)) => Ok(*version),
        other => Err(document::malformed(&format!("authored.{key}"), other.unwrap_or(&YamlValue::Null), "an integer")),
    }
}

/// `EntryReader.sizing_sources`: the author's own lines, in their written shape.
fn written_sizing_sources(value: &YamlValue, location: &str) -> Result<Vec<(String, SizingSource)>, Refusal> {
    document::mapping(Some(value), location)?
        .iter()
        .map(|(fact, reference)| Ok((fact.clone(), SizingSource::from_yaml(reference, &format!("{location}.{fact}"))?)))
        .collect()
}

/// `EnergySystemEmitter.entry`'s complete `sizing_sources` block.
fn sources_node(sources: &[(String, SizingSource)]) -> Node {
    Node::mapping(sources.iter().map(|(fact, source)| (fact.clone(), source.to_node())).collect())
}

/// Replace one entry key's value, or append it; `EnergySystemEmitter.entry` orders the keys.
fn set_or_append(nodes: &mut Vec<(String, Node)>, key: &str, value: Node) {
    if let Some((_, existing)) = nodes.iter_mut().find(|(name, _)| name == key) {
        *existing = value;
    } else {
        nodes.push((key.to_string(), value));
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::document::ScalarVocabulary;
    use crate::emitter::EnergySystemEmitter;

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

    /// A many read writes a list even of one provider, and a unique read writes one reference.
    #[test]
    fn sizing_sources_keep_a_many_read_s_shape_and_the_report_s_order() {
        let lookups = vec![
            FactLookup {
                consumer: String::from("battery"),
                fact: String::from("power"),
                source: String::from("pv"),
                many: true,
            },
            FactLookup {
                consumer: String::from("battery"),
                fact: String::from("power"),
                source: String::from("pv2"),
                many: true,
            },
            FactLookup {
                consumer: String::from("unit"),
                fact: String::from("load"),
                source: String::from("building"),
                many: false,
            },
        ];
        let writer = SizingSourceWriter::new(&lookups);
        assert_eq!(
            writer.block("battery", &[]),
            vec![(
                String::from("power"),
                SizingSource::Many(vec![String::from("pv.power"), String::from("pv2.power")])
            )]
        );
        assert_eq!(
            writer.block("unit", &[]),
            vec![(String::from("load"), SizingSource::One(String::from("building.load")))]
        );
        let written = vec![(String::from("own"), SizingSource::One(String::from("other.own")))];
        assert_eq!(writer.added_facts("unit", &written), vec![String::from("load")]);
        assert!(writer.added_facts("unit", &[("load".into(), written[0].1.clone())]).is_empty());
    }

    /// A record re-read by the reader gives the configurations it was written from, in their class's order.
    #[test]
    fn a_written_record_rereads_the_configurations_it_was_written_from() {
        let authored = document::read(
            "schema_version: 3\nname: Example\nsetup_kind: demo\ncomponents:\n  unit:\n    class: example.Component\n    preset: small\n    config:\n      mode: FIRST\n",
            "authored",
            ScalarVocabulary::Strict,
        )
        .expect("an authored file");
        let configs = vec![RealizedConfig {
            name: String::from("unit"),
            config: WrittenBlock::from_written_entries(vec![
                (String::from("mode"), json!("FIRST")),
                (String::from("size"), json!(2.0)),
                (String::from("nested"), json!({"Name": "unit"})),
            ]),
        }];
        let lookups = vec![FactLookup {
            consumer: String::from("unit"),
            fact: String::from("load"),
            source: String::from("building"),
            many: false,
        }];
        let record = realize(&authored, &configs, &lookups, vec![]).expect("a record");
        let text = EnergySystemEmitter::render(&EnergySystemEmitter::to_document(&record).expect("a document"))
            .expect("the record's text");
        let reread = loader::load(&text, "realized.energy_system.yaml").expect("the record re-read");
        assert_eq!(reread.components.len(), 1);
        let config = YamlValue::Mapping(reread.components[0].config.clone()).to_json("config").expect("plain data");
        assert_eq!(config, json!({"mode": "FIRST", "size": 2.0, "nested": {"Name": "unit"}}));
        assert!(text.contains("load: building.load"), "{text}");
    }

    /// A record that still names a preset, or asks to be sized, is refused with EF-60.
    #[test]
    fn a_record_with_a_builder_or_a_sentinel_is_not_fully_concrete() {
        let mut record = EnergySystemDocument {
            schema_version: 3,
            name: String::from("Example"),
            setup_kind: String::from("demo"),
            description: None,
            components: vec![(
                String::from("unit"),
                Node::mapping(vec![(String::from("preset"), Node::text("small"))]),
            )],
            imports: vec![],
            groups: vec![],
            variants: vec![],
            metadata: vec![],
        };
        let builder = assert_fully_concrete(&record).expect_err("a builder");
        assert_eq!(builder.class_name, ENERGY_SYSTEM_RECORD_ERROR);
        assert!(builder.message.starts_with("EF-60 at components.unit"), "{}", builder.message);
        record.components[0].1 = Node::mapping(vec![(
            String::from("config"),
            Node::mapping(vec![(String::from("size"), Node::text(AUTO))]),
        )]);
        let sentinel = assert_no_sentinels(&record).expect_err("a sentinel");
        assert!(sentinel.message.contains("components.unit.config.size"), "{}", sentinel.message);
    }
}
