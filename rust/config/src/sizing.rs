//! `hisim/config/sizing.py`: the `AUTO` sentinel, `sized_field`, `resolve_config`, `OwnFields` and `SizedTogether`.
//!
//! A [`WrittenConfig`] holds a configuration in the written form of a record's `config` block: an enum by member
//! name, a path as `${var}`, `AUTO`, or an inline law tree. Its [`Fields`] hold the hand-over form a component crate
//! reads: an enum by member value and an expanded path. The two are converted with the config manifest's enum maps,
//! through `hisim_wiring::codec::ConfigValueCodec` and `hisim_wiring::path_resolver::PathResolver`.

use std::collections::{BTreeMap, BTreeSet};

use hisim_component::{py_str_repr, Fields, Refusal};
pub use hisim_wiring::classes::FieldSpec;
use hisim_wiring::codec::ConfigValueCodec;
use hisim_wiring::path_resolver::{symbolize_path_field, PathResolver};
use serde::Deserialize;
use serde_json::{json, Value};

use crate::context::{RunPaths, SizingContext};
use crate::contributions::{ClassCode, DeclaredContribution, FactContribution};
use crate::laws::{
    normalize_law, py_repr, py_repr_strings, python_repr_refusal, Cardinality, ConfigSizingError, NothingToSizeError,
    OwnFieldsView, Rule, SizingLaw,
};

/// `_AutoSize.WIRE_SPELLING`: a field a law would fill in.
pub use hisim_wiring::codec::AUTO;

/// `Sizable`: a concrete JSON value, the `AUTO` sentinel, or an inline law's tree.
pub type Sizable = Value;

/// `dataclasses.fields(...)` metadata keys `sized_field` writes.
pub struct SizedFieldMetadata;

impl SizedFieldMetadata {
    /// `SizingLaw.METADATA_KEY`.
    pub const LAW: &'static str = "hisim_sizing_law";
    /// The author's source of a value.
    pub const NOTE: &'static str = "hisim_sizing_note";
    /// The concrete type a field's wire decoder coerces into.
    pub const VALUE_TYPE: &'static str = "hisim_sizing_value_type";
    /// Whether a law may legitimately resolve to `None`.
    pub const OPTIONAL: &'static str = "hisim_sizing_optional";
    /// The field's declared unit.
    pub const UNIT: &'static str = "unit";
}

/// The keyword-only arguments of Python's `sized_field`, named as a struct in Rust.
#[derive(Debug, Clone)]
pub struct SizedFieldRequest {
    /// The law, callable or constant the field declares.
    pub rule: Rule,
    /// The field's default, `AUTO` unless a nominal is wanted.
    pub default: Value,
    /// The concrete type where the written form needs coercion.
    pub value_type: Option<String>,
    /// The context facts a function law declares it reads.
    pub reads: Option<Vec<(String, Cardinality)>>,
    /// The sibling fields a function law declares it reads.
    pub fields: Vec<String>,
    /// Where the value comes from, when the author knows it.
    pub note: Option<String>,
    /// Whether the law may resolve to `None`.
    pub optional: bool,
    /// The field's declared unit.
    pub unit: Option<String>,
}

/// `dataclasses.field` with the sizing metadata `sized_field` attaches.
#[derive(Debug, Clone)]
pub struct SizedField {
    /// The normalized law.
    pub law: SizingLaw,
    /// The field's default.
    pub default: Value,
    /// The concrete type where the written form needs coercion.
    pub value_type: Option<String>,
    /// Where the value comes from, when the author knows it.
    pub note: Option<String>,
    /// Whether the law may resolve to `None`.
    pub optional: bool,
    /// The field's declared unit.
    pub unit: Option<String>,
}

/// `sized_field`: normalize a declared law and attach its metadata in one place.
///
/// # Errors
/// The refusals of [`normalize_law`].
pub fn sized_field(request: SizedFieldRequest) -> Result<SizedField, Refusal> {
    let law = normalize_law(request.rule, request.reads, request.fields, None, "", "")?;
    Ok(SizedField {
        law,
        default: request.default,
        value_type: request.value_type,
        note: request.note,
        optional: request.optional,
        unit: request.unit,
    })
}

/// `SizingRecordEntry`: the provenance of one resolved field.
#[derive(Debug, Clone, PartialEq)]
pub struct SizingRecordEntry {
    /// The field that was resolved.
    pub field: String,
    /// The law's short description.
    pub law: String,
    /// The context facts the law read.
    pub facts_read: Vec<String>,
    /// The value the field ended up holding.
    pub value: Value,
    /// `(source, value)` inputs, including `self.<field>` sibling reads.
    pub inputs: Vec<(String, Value)>,
}

/// `FactSource`: what the engine bound one fact to, one provider or the providers of a many read.
#[derive(Debug, Clone, PartialEq)]
pub enum FactSource {
    /// One provider's instance name.
    One(String),
    /// Every provider of a many read, in the sources' written order.
    Many(Vec<String>),
}

/// `OwnFields`: the read-only view through which `Self(...)` and function laws read sibling fields.
#[derive(Debug, Clone)]
pub struct OwnFields {
    /// The configuration class's short name, for its refusals.
    class_name: String,
    /// Every field's current hand-over value.
    values: BTreeMap<String, Value>,
    /// Sized fields whose laws have not run yet.
    pending: BTreeSet<String>,
}

impl OwnFields {
    /// `OwnFields.__init__`: snapshot every field and remember which laws are still waiting.
    #[must_use]
    pub fn new(fields: &Fields, class_name: &str, instance: &str, pending: &[String]) -> Self {
        let mut values: BTreeMap<String, Value> =
            fields.entries().map(|(name, value)| (name.clone(), value.clone())).collect();
        values.entry(String::from("component_id")).or_insert_with(|| json!({"name": instance}));
        Self { class_name: class_name.to_string(), values, pending: pending.iter().cloned().collect() }
    }

    /// `record`: publish a freshly computed field value to later sibling reads.
    pub fn record(&mut self, field_name: &str, value: Value) {
        self.values.insert(field_name.to_string(), value);
        self.pending.remove(field_name);
    }

    /// The view's final values, for the resolved hand-over form.
    #[must_use]
    pub fn into_values(self) -> BTreeMap<String, Value> {
        self.values
    }
}

impl OwnFieldsView for OwnFields {
    fn value_of(&self, field_name: &str) -> Result<&Value, Refusal> {
        if !self.values.contains_key(field_name) {
            let known: Vec<String> = self.values.keys().cloned().collect();
            return Err(ConfigSizingError::new(format!(
                "{} has no field '{field_name}', which a law reads via Self(...); known fields: {}",
                self.class_name,
                py_repr_strings(&known)
            )));
        }
        if self.pending.contains(field_name) {
            return Err(ConfigSizingError::new(format!(
                "{}.{field_name} is read via Self(...) before its own law ran; the resolver orders sibling reads, \
                 so this indicates a resolver bug.",
                self.class_name
            )));
        }
        self.values
            .get(field_name)
            .ok_or_else(|| ConfigSizingError::new(format!("{} has no value for '{field_name}'.", self.class_name)))
    }

    fn known_fields(&self) -> BTreeSet<String> {
        self.values.keys().cloned().collect()
    }
}

/// `SizedTogether`: groups of fields a configuration states all together or leaves all to their laws.
pub struct SizedTogether;

impl SizedTogether {
    /// `SizedTogether.CLASS_ATTRIBUTE`.
    pub const CLASS_ATTRIBUTE: &'static str = "SIZED_TOGETHER";
    /// `SizedTogether.MARKER`, the fragment every refusal carries.
    pub const MARKER: &'static str = "are sized together";

    /// `groups_of`: the class's groups as the manifest states them, each checked against its sized fields.
    ///
    /// # Errors
    /// A `TypeError` for a group of fewer than two fields or one naming a field with no law.
    pub fn groups_of(config: &WrittenConfig) -> Result<Vec<Vec<String>>, Refusal> {
        let laws = sizable_fields(config);
        let sized: BTreeSet<&str> = laws.iter().map(|(name, _)| name.as_str()).collect();
        let mut groups = Vec::new();
        for group in &config.class.sized_together {
            let names: Vec<String> = group.clone();
            let unknown: Vec<String> = names.iter().filter(|name| !sized.contains(name.as_str())).cloned().collect();
            if names.len() < 2 || !unknown.is_empty() {
                let problem = if unknown.is_empty() { String::from("a single field") } else { unknown.join(", ") };
                return Err(Refusal::new(
                    "TypeError",
                    format!(
                        "{}.{} lists the group {}; a group names two or more sized fields of the class, and {problem} is not.",
                        config.class.class_name(),
                        Self::CLASS_ATTRIBUTE,
                        tuple_repr_strings(&names)
                    ),
                ));
            }
            groups.push(names);
        }
        Ok(groups)
    }

    /// `check`: refuse a configuration that states only some members of a group.
    ///
    /// # Errors
    /// A `ConfigSizingError` naming every member, the values stated and the remedy.
    pub fn check(config: &WrittenConfig) -> Result<(), Refusal> {
        let groups = Self::groups_of(config)?;
        let optional = optional_sized_fields(config);
        for group in groups {
            let left: Vec<String> = group
                .iter()
                .filter(|name| {
                    let value = current_value(config, name);
                    needs_sizing_value(&value) || (!optional.contains(*name) && is_vacuous_value(&value))
                })
                .cloned()
                .collect();
            if left.is_empty() || left.len() == group.len() {
                continue;
            }
            let stated: Vec<String> = group.iter().filter(|name| !left.contains(name)).cloned().collect();
            let remedy = if group.len() == 2 { "state both or neither" } else { "state all of them or none" };
            let joined = format!("{} and {}", group[..group.len() - 1].join(", "), group[group.len() - 1]);
            let stated_text = stated
                .iter()
                .map(|name| format!("{name} = {}", py_repr(&current_value(config, name))))
                .collect::<Vec<_>>()
                .join(", ");
            return Err(ConfigSizingError::new(format!(
                "{} '{}': {joined} {}, but {stated_text} {} stated and {} {} left AUTO; {remedy}.",
                config.class.class_name(),
                config.instance_name(),
                Self::MARKER,
                if stated.len() == 1 { "is" } else { "are" },
                left.join(", "),
                if left.len() == 1 { "is" } else { "are" }
            )));
        }
        Ok(())
    }
}

/// One manifest entry's sized field and its declared law.
#[derive(Debug, Clone, Deserialize)]
pub struct ManifestSizedField {
    /// The field's name.
    pub name: String,
    /// The declared law tree, or a function law's declaration.
    pub law: Value,
}

/// One component class's part of `rust/energy_system/config_manifest.json`.
#[derive(Debug, Clone, Deserialize)]
pub struct ManifestClass {
    /// The configuration class's dotted path.
    pub config_class: String,
    /// Every configuration field, in declaration order.
    #[serde(default)]
    pub fields: Vec<FieldSpec>,
    /// Every sized field's declared law, in declaration order.
    #[serde(default)]
    pub sized_fields: Vec<ManifestSizedField>,
    /// The names of sized fields whose law may resolve to `None`.
    #[serde(default)]
    pub optional_sized_fields: Vec<String>,
    /// Every contribution, in declaration order.
    #[serde(default)]
    pub contributions: Vec<DeclaredContribution>,
    /// `SIZED_TOGETHER`: the groups of sized fields the class states all together or leaves all to their laws.
    #[serde(default)]
    pub sized_together: Vec<Vec<String>>,
}

/// The sizing knowledge of one configuration class, read from the committed manifest.
#[derive(Debug, Clone)]
pub struct ClassSpec {
    /// The configuration class's dotted path.
    pub config_class: String,
    /// Every field, in declaration order.
    pub fields: Vec<FieldSpec>,
    /// Every sized field's law, in declaration order.
    pub laws: Vec<(String, SizingLaw)>,
    /// The names of sized fields whose law may resolve to `None`.
    pub optional: BTreeSet<String>,
    /// Every contribution with its Rust code, in declaration order.
    pub contributions: Vec<FactContribution>,
    /// Every contribution declaration, for `declared_facts_of`.
    pub declared: Vec<DeclaredContribution>,
    /// `SIZED_TOGETHER`, as the manifest writes it.
    pub sized_together: Vec<Vec<String>>,
}

impl ClassSpec {
    /// Read one class's sizing knowledge from the manifest and bind its contributions' code.
    ///
    /// # Errors
    /// A `SizingError` for a law the algebra refuses, or the registry's `NotImplementedError` for an unported
    /// contribution of a class this system needs.
    pub fn from_manifest(manifest: &ManifestClass, code: &dyn ClassCode) -> Result<Self, Refusal> {
        let mut laws = Vec::with_capacity(manifest.sized_fields.len());
        for entry in &manifest.sized_fields {
            laws.push((
                entry.name.clone(),
                SizingLaw::parse_declared_law(&entry.law, &manifest.config_class, &entry.name)?,
            ));
        }
        let mut contributions = Vec::with_capacity(manifest.contributions.len());
        for (position, declaration) in manifest.contributions.iter().enumerate() {
            contributions.push(FactContribution::from_declaration(
                declaration,
                &manifest.config_class,
                position,
                code,
            )?);
        }
        Ok(Self {
            config_class: manifest.config_class.clone(),
            fields: manifest.fields.clone(),
            laws,
            optional: manifest.optional_sized_fields.iter().cloned().collect(),
            contributions,
            declared: manifest.contributions.clone(),
            sized_together: manifest.sized_together.clone(),
        })
    }

    /// `type(config).__name__`: the short name error messages use.
    #[must_use]
    pub fn class_name(&self) -> &str {
        self.config_class.rsplit('.').next().unwrap_or(self.config_class.as_str())
    }

    /// One field's manifest specification.
    #[must_use]
    pub fn field_spec(&self, name: &str) -> Option<&FieldSpec> {
        self.fields.iter().find(|field| field.name == name)
    }

    /// One sized field's declared law.
    #[must_use]
    pub fn law(&self, name: &str) -> Option<&SizingLaw> {
        self.laws.iter().find(|(field, _)| field == name).map(|(_, law)| law)
    }
}

/// One configuration, in both the written form and the hand-over form a component crate reads.
#[derive(Debug, Clone)]
pub struct WrittenConfig {
    /// The component's instance name, the entry's key in the file.
    pub name: String,
    /// The configuration class's dotted path.
    pub config_class: String,
    /// The class's sizing knowledge from the manifest.
    pub class: ClassSpec,
    /// The written `config` block, in the class's field order.
    pub written: Vec<(String, Value)>,
    /// The hand-over form of the same configuration, including `component_id`.
    pub fields: Fields,
    /// The provenance of its last resolution.
    pub sizing_record: Vec<SizingRecordEntry>,
}

impl WrittenConfig {
    /// Build both forms from a written `config` block, the class's manifest fields and the run's path roots.
    ///
    /// # Errors
    /// A `ValueError` for a written field the class does not declare or an enum member the manifest does not know,
    /// or the path resolver's refusal for an unregistered `${var}`.
    pub fn from_written(
        name: &str,
        config_class: &str,
        written: &[(String, Value)],
        class: ClassSpec,
        resolver: &PathResolver,
    ) -> Result<Self, Refusal> {
        let declared: BTreeMap<&str, &FieldSpec> =
            class.fields.iter().map(|field| (field.name.as_str(), field)).collect();
        let mut values = serde_json::Map::new();
        let mut ordered = Vec::new();
        for field in &class.fields {
            if field.name == "component_id" {
                continue;
            }
            let value = written
                .iter()
                .find(|(key, _)| key == &field.name)
                .map(|(_, value)| value.clone())
                .unwrap_or_else(|| field.default.clone());
            let handover = to_handover_value(field, &value, name, resolver)?;
            values.insert(field.name.clone(), handover);
            ordered.push((field.name.clone(), value));
        }
        let unknown: Vec<String> = written
            .iter()
            .filter(|(key, _)| !declared.contains_key(key.as_str()))
            .map(|(key, _)| key.clone())
            .collect();
        if !unknown.is_empty() {
            return Err(Refusal::value_error(format!(
                "'{name}' sets {}, which is no field of its configuration class.",
                py_repr_strings(&unknown)
            )));
        }
        values.insert(String::from("component_id"), json!({"name": name, "address": name}));
        let fields: Fields = serde_json::from_value(Value::Object(values)).map_err(|problem| {
            Refusal::value_error(format!("the hand-over configuration is not readable: {problem}"))
        })?;
        Ok(Self {
            name: name.to_string(),
            config_class: config_class.to_string(),
            class,
            written: ordered,
            fields,
            sizing_record: Vec::new(),
        })
    }

    /// The config's instance name, as `ComponentID.address` or `ComponentID.name` states it.
    #[must_use]
    pub fn instance_name(&self) -> String {
        let identity = self.fields.fields("component_id").ok();
        let address = identity.as_ref().and_then(|fields| fields.str("address").ok()).filter(|text| !text.is_empty());
        let plain = identity.as_ref().and_then(|fields| fields.str("name").ok()).filter(|text| !text.is_empty());
        address.or(plain).map_or_else(|| self.name.clone(), str::to_string)
    }

    /// `replace_config`: a fresh copy carrying the resolved values in both forms.
    ///
    /// # Errors
    /// A `ValueError` for an enum value the manifest's map cannot spell by its member name.
    pub fn with_resolved(
        &self,
        resolved: &BTreeMap<String, Value>,
        values: &BTreeMap<String, Value>,
        record: Vec<SizingRecordEntry>,
        paths: &RunPaths,
    ) -> Result<Self, Refusal> {
        let mut fields = Fields::default();
        for (name, value) in values {
            fields.set(name, value.clone());
        }
        let resolver = paths.resolver()?;
        let mut written = self.written.clone();
        for (name, written_value) in &mut written {
            if let Some(value) = resolved.get(name) {
                *written_value = match self.class.field_spec(name) {
                    Some(spec) => to_written_value(spec, value, &resolver)?,
                    None => value.clone(),
                };
            }
        }
        Ok(Self {
            name: self.name.clone(),
            config_class: self.config_class.clone(),
            class: self.class.clone(),
            written,
            fields,
            sizing_record: record,
        })
    }
}

/// `ConfigValueCodec.to_deserializer_payload` for one field: a member's written name becomes its value, a `${var}`
/// path becomes absolute, and everything else passes through.
fn to_handover_value(field: &FieldSpec, value: &Value, name: &str, resolver: &PathResolver) -> Result<Value, Refusal> {
    if is_inline_law(value) || matches!(value, Value::String(text) if text.as_str() == AUTO) {
        return Ok(value.clone());
    }
    let mut handover = value.clone();
    if let (Value::String(text), Some(members)) = (value, &field.enum_members) {
        let location = format!("components.{name}.config.{}", field.name);
        handover = ConfigValueCodec::decode_enum(members, text, field, &location, name)?;
    }
    if field.path {
        if let Value::String(text) = &handover {
            if !text.is_empty() {
                handover = Value::String(resolver.resolve(text)?);
            }
        }
    }
    Ok(handover)
}

/// `ConfigBlockWriter.block` for one resolved field: a member's value becomes its written name
/// (`ConfigValueCodec.enum_member_name`), and an absolute path goes back to its portable `${var}` spelling
/// (`PathFieldCodec.symbolize`).
///
/// # Errors
/// A `ValueError` for a value the field's enum has no member for.
fn to_written_value(field: &FieldSpec, value: &Value, resolver: &PathResolver) -> Result<Value, Refusal> {
    let mut written = value.clone();
    if let (Some(members), Value::String(text)) = (&field.enum_members, value) {
        let name = ConfigValueCodec::enum_member_name(members, text).ok_or_else(|| {
            Refusal::value_error(format!(
                "'{text}' names no enum member; write one of {}.",
                py_repr_strings(&members.keys().cloned().collect::<Vec<_>>())
            ))
        })?;
        written = Value::String(name);
    }
    if field.path {
        written = symbolize_path_field(&written, resolver);
    }
    Ok(written)
}

/// `sizable_fields`: a class's sized fields and laws, in declaration order.
#[must_use]
pub fn sizable_fields(config: &WrittenConfig) -> &[(String, SizingLaw)] {
    &config.class.laws
}

/// `optional_sized_fields`: the sized fields whose law may resolve to `None`.
#[must_use]
pub fn optional_sized_fields(config: &WrittenConfig) -> BTreeSet<String> {
    config.class.optional.clone()
}

/// `auto_fields`: the fields still requiring resolution, in declaration order.
#[must_use]
pub fn auto_fields(config: &WrittenConfig) -> Vec<String> {
    let optional = optional_sized_fields(config);
    sizable_fields(config)
        .iter()
        .filter(|(name, _)| {
            let value = current_value(config, name);
            needs_sizing_value(&value) || (!optional.contains(name) && is_vacuous_value(&value))
        })
        .map(|(name, _)| name.clone())
        .collect()
}

/// `describe_auto_fields`: each unresolved field with the law that would compute it.
///
/// # Errors
/// A `SizingError` for an inline law tree the algebra refuses.
pub fn describe_auto_fields(config: &WrittenConfig) -> Result<String, Refusal> {
    let mut lines = Vec::new();
    for name in auto_fields(config) {
        let described =
            effective_law(config, &name)?.map_or_else(|| String::from("<no law declared>"), |law| law.describe());
        lines.push(format!("  {name}  <-  {described}"));
    }
    Ok(lines.join("\n"))
}

/// `concrete`: assert a sizable field's value is concrete and return it.
///
/// # Errors
/// A `ConfigSizingError` for the `AUTO` sentinel or an inline law.
pub fn concrete(value: &Value) -> Result<Value, Refusal> {
    if needs_sizing_value(value) {
        return Err(ConfigSizingError::new(format!(
            "expected a concrete value, got the unresolved {}",
            py_repr(value)
        )));
    }
    Ok(value.clone())
}

/// `reads_a_null_fact`: whether any fact this law reads is carried as `None`.
#[must_use]
pub fn reads_a_null_fact(law: &SizingLaw, ctx: &SizingContext) -> bool {
    law.facts_read().iter().any(|(fact, _)| ctx.get(fact).ok().flatten().is_none_or(|value| value.is_null()))
}

/// `resolve_config`: return a copy in which every `AUTO` field is computed by its law, in sibling-read order.
///
/// # Errors
/// A `NothingToSizeError` when the class declares no sizable field, a `ConfigSizingError` for an unbound fact, an
/// unknown sibling, a cycle of sibling reads or a law that refuses, and `SizedTogether`'s `TypeError`/refusal.
pub fn resolve_config(
    config: &WrittenConfig,
    ctx: &SizingContext,
    fact_sources: Option<&BTreeMap<String, FactSource>>,
    paths: &RunPaths,
    code: &dyn ClassCode,
) -> Result<WrittenConfig, Refusal> {
    if sizable_fields(config).is_empty() {
        return Err(NothingToSizeError::new(format!(
            "{} declares no sizable field; passing a SizingContext to it cannot have any effect. Remove the \
             resolve call.",
            config.class.class_name()
        )));
    }
    SizedTogether::check(config)?;
    let optional = optional_sized_fields(config);
    let mut pending = Vec::new();
    for (field_name, declared_law) in sizable_fields(config) {
        let current = current_value(config, field_name);
        if !(needs_sizing_value(&current) || (is_vacuous_value(&current) && !optional.contains(field_name))) {
            continue;
        }
        let law = if is_inline_law(&current) { SizingLaw::from_inline(&current)? } else { declared_law.clone() };
        pending.push((field_name.clone(), law));
    }
    let pending_names: Vec<String> = pending.iter().map(|(name, _)| name.clone()).collect();
    let mut own = OwnFields::new(&config.fields, config.class.class_name(), &config.name, &pending_names);
    let order = _resolution_order(config.class.class_name(), &pending, &own.known_fields())?;
    let mut resolved = BTreeMap::new();
    let mut record = Vec::new();
    for field_name in &order {
        let law = pending_law(&pending, field_name).ok_or_else(|| {
            ConfigSizingError::new(format!("{}.{field_name} has no law to resolve.", config.class.class_name()))
        })?;
        let value = if optional.contains(field_name) && reads_a_null_fact(law, ctx) {
            Value::Null
        } else {
            evaluate_law(LawEvaluation { config, ctx, own: &own, paths, code, field_name, law })?
        };
        resolved.insert(field_name.clone(), value.clone());
        own.record(field_name, value.clone());
        record.push(_resolution_entry(field_name, law, value, ctx, &own, fact_sources)?);
    }
    let values = own.into_values();
    config.with_resolved(&resolved, &values, record, paths)
}

/// The named arguments of one law evaluation, so the resolver keeps to the workspace's argument limit.
struct LawEvaluation<'a> {
    /// The configuration under resolution.
    config: &'a WrittenConfig,
    /// The facts visible to this configuration.
    ctx: &'a SizingContext,
    /// The view of its sibling fields.
    own: &'a OwnFields,
    /// The run's path roots.
    paths: &'a RunPaths,
    /// The registry of class sizing code.
    code: &'a dyn ClassCode,
    /// The field whose law is evaluated.
    field_name: &'a str,
    /// The effective law, declared or inline.
    law: &'a SizingLaw,
}

/// Evaluate one law, wrapping a Python exception the way `resolve_config` does.
fn evaluate_law(request: LawEvaluation<'_>) -> Result<Value, Refusal> {
    let LawEvaluation { config, ctx, own, paths, code, field_name, law } = request;
    law.evaluate(ctx, Some(own), paths, code).map_err(|error| {
        let prefix = format!("{}.{field_name} <- {}", config.class.class_name(), law.describe());
        if error.class_name == "ConfigSizingError" {
            ConfigSizingError::new(format!("{prefix}: {}", error.message))
        } else {
            ConfigSizingError::new(format!("{prefix} raised {}", python_repr_refusal(&error)))
        }
    })
}

/// `effective_law`: the inline law a preset assigned, or the class's declared law.
///
/// # Errors
/// A `SizingError` for an inline law tree the algebra refuses.
pub fn effective_law(config: &WrittenConfig, field_name: &str) -> Result<Option<SizingLaw>, Refusal> {
    let current = current_value(config, field_name);
    if is_inline_law(&current) {
        return Ok(Some(SizingLaw::from_inline(&current)?));
    }
    Ok(config.class.law(field_name).cloned())
}

/// `_resolution_order`: depth-first topological sort of a config's sibling reads.
///
/// # Errors
/// A `ConfigSizingError` naming an unknown sibling or a cycle of `Self(...)` reads.
pub fn _resolution_order(
    class_name: &str,
    pending: &[(String, SizingLaw)],
    known_fields: &BTreeSet<String>,
) -> Result<Vec<String>, Refusal> {
    for (field_name, law) in pending {
        for read in law.fields_read() {
            if !known_fields.contains(&read) {
                let known: Vec<String> = known_fields.iter().cloned().collect();
                return Err(ConfigSizingError::new(format!(
                    "{class_name}.{field_name} reads the sibling field '{read}' via Self(...), which the class does \
                     not declare; known fields: {}",
                    py_repr_strings(&known)
                )));
            }
        }
    }
    let mut order = Vec::new();
    let mut finished = BTreeSet::new();
    let mut visiting = Vec::new();
    for (field_name, _) in pending {
        visit_field(field_name, pending, &mut visiting, &mut finished, &mut order, class_name)?;
    }
    Ok(order)
}

/// One field's visit in `_resolution_order`.
fn visit_field(
    field_name: &str,
    pending: &[(String, SizingLaw)],
    visiting: &mut Vec<String>,
    finished: &mut BTreeSet<String>,
    order: &mut Vec<String>,
    class_name: &str,
) -> Result<(), Refusal> {
    if finished.contains(field_name) {
        return Ok(());
    }
    if let Some(start) = visiting.iter().position(|name| name == field_name) {
        let cycle = visiting[start..].to_vec();
        let detail = match cycle.len() {
            1 => format!("field {} reads itself", cycle[0]),
            2 => format!("fields {} and {} read each other", cycle[0], cycle[1]),
            _ => format!("fields {} form a cycle", cycle.join(", ")),
        };
        return Err(ConfigSizingError::new(format!("{class_name}: {detail} via Self")));
    }
    visiting.push(field_name.to_string());
    let law = pending_law(pending, field_name)
        .ok_or_else(|| ConfigSizingError::new(format!("{class_name}.{field_name} has no law to order.")))?;
    for dependency in law.fields_read() {
        if pending_law(pending, &dependency).is_some() {
            visit_field(&dependency, pending, visiting, finished, order, class_name)?;
        }
    }
    visiting.pop();
    finished.insert(field_name.to_string());
    order.push(field_name.to_string());
    Ok(())
}

/// One pending law, by field name.
fn pending_law<'a>(pending: &'a [(String, SizingLaw)], field_name: &str) -> Option<&'a SizingLaw> {
    pending.iter().find(|(name, _)| name == field_name).map(|(_, law)| law)
}

/// `_fact_inputs`: one `(source, value)` pair per provider of a fact read.
fn _fact_inputs(
    fact: &str,
    ctx: &SizingContext,
    fact_sources: Option<&BTreeMap<String, FactSource>>,
) -> Result<Vec<(String, Value)>, Refusal> {
    let value = ctx.get(fact)?.cloned().unwrap_or(Value::Null);
    let provider = fact_sources.and_then(|sources| sources.get(fact));
    if let Some(FactSource::Many(names)) = provider {
        let values = if value.is_null() {
            vec![Value::Null; names.len()]
        } else if let Value::Array(values) = value.clone() {
            values
        } else {
            return Err(many_read_shape_error(fact, names, &value));
        };
        if values.len() != names.len() {
            return Err(many_read_shape_error(fact, names, &value));
        }
        return Ok(names.iter().zip(values).map(|(name, item)| (format!("{name}.{fact}"), item)).collect());
    }
    let source = match provider {
        Some(FactSource::One(name)) if !name.is_empty() => format!("{name}.{fact}"),
        _ => fact.to_string(),
    };
    Ok(vec![(source, value)])
}

/// The refusal of a many read whose values are not one per provider.
fn many_read_shape_error(fact: &str, names: &[String], value: &Value) -> Refusal {
    ConfigSizingError::new(format!(
        "the many read of '{fact}' names the providers {} but carries {}; a many read carries one value per provider",
        names.join(", "),
        py_repr(value)
    ))
}

/// `_resolution_entry`: one field's law, fact values, sibling values and result.
fn _resolution_entry(
    field_name: &str,
    law: &SizingLaw,
    value: Value,
    ctx: &SizingContext,
    own: &OwnFields,
    fact_sources: Option<&BTreeMap<String, FactSource>>,
) -> Result<SizingRecordEntry, Refusal> {
    let facts: Vec<String> = law.facts_read().into_iter().map(|(fact, _)| fact).collect();
    let mut inputs = Vec::new();
    for fact in &facts {
        inputs.extend(_fact_inputs(fact, ctx, fact_sources)?);
    }
    for name in law.fields_read() {
        inputs.push((format!("self.{name}"), own.value_of(&name)?.clone()));
    }
    Ok(SizingRecordEntry { field: field_name.to_string(), law: law.describe(), facts_read: facts, value, inputs })
}

/// `_needs_sizing`: `AUTO`, or the inline law a preset assigned.
#[must_use]
pub fn needs_sizing_value(value: &Value) -> bool {
    matches!(value, Value::String(text) if text.as_str() == AUTO) || is_inline_law(value)
}

/// `_is_vacuous`: `None`, or a blank string.
#[must_use]
pub fn is_vacuous_value(value: &Value) -> bool {
    value.is_null() || matches!(value, Value::String(text) if text.trim().is_empty())
}

/// An inline law is the written object `{"law": <tree>}`.
#[must_use]
pub fn is_inline_law(value: &Value) -> bool {
    value.as_object().is_some_and(|object| object.contains_key("law"))
}

/// A field's current hand-over value; a missing field reads as Python's `getattr(..., None)`.
fn current_value(config: &WrittenConfig, name: &str) -> Value {
    config.fields.value(name).cloned().unwrap_or(Value::Null)
}

/// Python's `repr` of a tuple of strings, for `SizedTogether`'s `TypeError`.
fn tuple_repr_strings(values: &[String]) -> String {
    let items = values.iter().map(|value| py_str_repr(value)).collect::<Vec<_>>().join(", ");
    let comma = if values.len() == 1 { "," } else { "" };
    format!("({items}{comma})")
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::contributions::Contribution;
    use crate::laws::FunctionLaw;

    /// Two sibling reads of each other are a cycle, not an evaluation order.
    #[test]
    fn a_cycle_of_sibling_reads_is_refused() {
        let pending = vec![
            (String::from("left"), crate::laws::self_term("right")),
            (String::from("right"), crate::laws::self_term("left")),
        ];
        let known = BTreeSet::from([String::from("left"), String::from("right")]);
        let refusal = _resolution_order("ExampleConfig", &pending, &known).expect_err("a cycle");
        assert_eq!(refusal.class_name, "ConfigSizingError");
        assert!(refusal.message.contains("read each other"), "{}", refusal.message);
    }

    /// A preset's pinned field is left alone, while its `AUTO` field gets the class law's value.
    #[test]
    fn a_field_a_preset_pins_is_not_resized() {
        let class = test_class();
        let resolver =
            PathResolver::parse(r#"{"inputs":"/inputs","utsp_results":"/out","cache":"/cache","cwd":"/work"}"#)
                .expect("roots");
        let config = WrittenConfig::from_written(
            "example",
            "example.ExampleConfig",
            &[(String::from("pinned"), Value::from(7.0)), (String::from("open"), Value::from(AUTO))],
            class,
            &resolver,
        )
        .expect("a config");
        let resolved = resolve_config(&config, &SizingContext::default(), None, &test_paths(), &NoCode)
            .expect("a resolved config");
        assert_eq!(value_of(&resolved, "pinned"), Value::from(7.0));
        assert_eq!(value_of(&resolved, "open"), Value::from(3.0));
        assert_eq!(resolved.sizing_record.len(), 1);
        assert_eq!(resolved.sizing_record[0].field, "open");
    }

    /// The manifest's enum map converts a written member name into a hand-over value, and back again.
    #[test]
    fn enum_names_and_values_convert_both_ways_through_the_manifest() {
        let members = BTreeMap::from([(String::from("GAS"), Value::String(String::from("Gas")))]);
        let field = FieldSpec {
            name: String::from("energy_carrier"),
            enum_members: Some(members),
            path: false,
            admits: None,
            items: None,
            has_default: true,
            default: Value::Null,
        };
        let resolver = PathResolver::parse(r#"{"inputs":"/inputs"}"#).expect("roots");
        let handover = to_handover_value(&field, &Value::String(String::from("GAS")), "boiler", &resolver)
            .expect("a member value");
        assert_eq!(handover, Value::String(String::from("Gas")));
        let written = to_written_value(&field, &handover, &resolver).expect("a member name");
        assert_eq!(written, Value::String(String::from("GAS")));
    }

    fn value_of(config: &WrittenConfig, name: &str) -> Value {
        config.written.iter().find(|(field, _)| field == name).map(|(_, value)| value.clone()).expect("a field")
    }

    fn test_paths() -> RunPaths {
        RunPaths::new("/inputs", "/out", "/inputs/cache", "/work")
    }

    fn test_class() -> ClassSpec {
        ClassSpec {
            config_class: String::from("example.ExampleConfig"),
            fields: vec![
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
                    name: String::from("pinned"),
                    enum_members: None,
                    path: false,
                    admits: None,
                    items: None,
                    has_default: true,
                    default: Value::Null,
                },
                FieldSpec {
                    name: String::from("open"),
                    enum_members: None,
                    path: false,
                    admits: None,
                    items: None,
                    has_default: true,
                    default: Value::Null,
                },
            ],
            laws: vec![
                (String::from("pinned"), SizingLaw::Constant { value: Value::from(999.0) }),
                (String::from("open"), SizingLaw::Constant { value: Value::from(3.0) }),
            ],
            optional: BTreeSet::new(),
            contributions: Vec::new(),
            declared: Vec::new(),
            sized_together: Vec::new(),
        }
    }

    /// A registry for a system with no function laws or contributions.
    struct NoCode;

    impl ClassCode for NoCode {
        fn function_law(&self, _class: &str, _field: &str, name: &str) -> Result<FunctionLaw, Refusal> {
            Err(Refusal::new("NotImplementedError", format!("{name} is not ported.")))
        }

        fn contribution(&self, _class: &str, _position: usize, name: &str) -> Result<Contribution, Refusal> {
            Err(Refusal::new("NotImplementedError", format!("{name} is not ported.")))
        }
    }
}
