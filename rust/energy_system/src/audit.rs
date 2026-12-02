//! `hisim/energy_system/audit.py`: collect the machine-readable facts a record's comments render.
//!
//! Nothing here recomputes a configuration or reruns a law. `configure::configured_provenance` gives the origin and
//! the overrides, the sizing kernel gives each resolved field with the values its law read, and the resolution report
//! gives the sizing facts the record added. `build_audit` puts those facts into one `AuditRecord`, which `comments.rs`
//! renders and an audit companion file can carry as data.

use std::fs;
use std::path::Path;

use hisim_component::Refusal;
use serde_json::Value;

use crate::audit_records::{AuditRecord, BuiltFrom, ComponentAudit, OverriddenField, SizedField};
use crate::emitter::{EnergySystemEmitter, Node};

/// `SizableFieldKind.LAW.value`: a law that reads facts or sibling fields.
const LAW_KIND: &str = "law";
/// `SizableFieldKind.CONSTANT.value`: a law that reads nothing.
const CONSTANT_KIND: &str = "constant";

/// `SizingRecordEntry`: one field the sizing kernel resolved, with the inputs its law read.
#[derive(Debug, Clone, PartialEq)]
pub struct LawResolution {
    /// The field that was resolved.
    pub field: String,
    /// The law's short description.
    pub law: String,
    /// `(qualified source, value)` inputs, `self.<field>` for a sibling read.
    pub inputs: Vec<(String, Value)>,
    /// The value the field ended up holding.
    pub value: Value,
}

/// `AuditBuilder.component`'s facts about one component of the run.
#[derive(Debug, Clone, PartialEq)]
pub struct ComponentFacts {
    /// The component's key in the file.
    pub name: String,
    /// Its canonical dotted class path.
    pub class_path: String,
    /// Where its configuration came from.
    pub built_from: BuiltFrom,
    /// The fields the file overrode, in the file's order.
    pub overrides: Vec<OverriddenField>,
    /// The fields a law computed, in the order the laws ran.
    pub sized_fields: Vec<LawResolution>,
    /// Sizing facts the record wrote although the author did not.
    pub added_sizing_sources: Vec<String>,
}

/// `AuditBuilder`: the facts a finished build already holds, collected into an audit record.
pub struct AuditBuilder<'a> {
    /// The run's system name.
    system: &'a str,
    /// One set of facts per live component, in file order.
    facts: &'a [ComponentFacts],
}

impl<'a> AuditBuilder<'a> {
    /// `AuditBuilder.__init__`: the system's name and the facts of its components.
    #[must_use]
    pub fn new(system: &'a str, facts: &'a [ComponentFacts]) -> Self {
        Self { system, facts }
    }

    /// `AuditBuilder.build`: the audit of one run.
    #[must_use]
    pub fn build(&self) -> AuditRecord {
        AuditRecord {
            system: self.system.to_string(),
            components: self.facts.iter().map(|facts| self.component(facts)).collect(),
        }
    }

    /// `AuditBuilder.component`: the class, origin, overrides and sized fields of one component.
    #[must_use]
    pub fn component(&self, facts: &ComponentFacts) -> ComponentAudit {
        ComponentAudit {
            name: facts.name.clone(),
            class_path: facts.class_path.clone(),
            built_from: Self::origin(facts),
            overrides: Self::overrides(facts),
            sized_fields: Self::sized_fields(&facts.sized_fields),
            added_sizing_sources: facts.added_sizing_sources.clone(),
        }
    }

    /// `AuditBuilder.origin`: the builder the class-bound stage selected.
    #[must_use]
    pub fn origin(facts: &ComponentFacts) -> BuiltFrom {
        facts.built_from.clone()
    }

    /// `AuditBuilder.overrides`: one record per field the file wrote on top of the origin.
    #[must_use]
    pub fn overrides(facts: &ComponentFacts) -> Vec<OverriddenField> {
        facts.overrides.clone()
    }

    /// `AuditBuilder.origin_value`: the sentinel's wire spelling, a law's description, or the plain value.
    #[must_use]
    pub fn origin_value(value: &Value, name: &str, field: &str) -> Value {
        let _ = name;
        crate::configure::origin_value(value.clone(), field)
    }

    /// `AuditBuilder.sized_fields`: one record per field a law computed, in the order the laws ran.
    #[must_use]
    pub fn sized_fields(resolutions: &[LawResolution]) -> Vec<SizedField> {
        resolutions
            .iter()
            .map(|entry| SizedField {
                field: entry.field.clone(),
                law: entry.law.clone(),
                kind: String::from(if entry.inputs.is_empty() { CONSTANT_KIND } else { LAW_KIND }),
                inputs: entry.inputs.clone(),
                value: entry.value.clone(),
            })
            .collect()
    }
}

/// `build_audit`: the audit companion of one built energy system.
#[must_use]
pub fn build_audit(system: &str, facts: &[ComponentFacts]) -> AuditRecord {
    AuditBuilder::new(system, facts).build()
}

/// `AuditWriter.write_audit`: write the audit's data beside the record it explains.
///
/// # Errors
/// A `ValueError` refusal if the audit's data cannot be rendered, or an `OSError` if the file cannot be written.
pub fn write_audit(audit: &AuditRecord, path: &Path) -> Result<String, Refusal> {
    let document = Node::from_json(&audit.to_document())?;
    let text = EnergySystemEmitter::render(&document)?;
    fs::write(path, text).map_err(|problem| {
        Refusal::new("OSError", format!("the run audit at {} cannot be written: {problem}.", path.display()))
    })?;
    Ok(path.to_string_lossy().to_string())
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    /// A law that reads nothing is an author's constant; one that reads a fact is a derivation.
    #[test]
    fn a_sized_field_s_kind_follows_the_inputs_its_law_read() {
        let resolutions = vec![
            LawResolution { field: String::from("fixed"), law: String::from("0.0"), inputs: vec![], value: json!(0.0) },
            LawResolution {
                field: String::from("load"),
                law: String::from("a law"),
                inputs: vec![(String::from("building.load"), json!(10.0))],
                value: json!(10.0),
            },
        ];
        let fields = AuditBuilder::sized_fields(&resolutions);
        assert_eq!(fields[0].kind, CONSTANT_KIND);
        assert_eq!(fields[1].kind, LAW_KIND);
        assert_eq!(fields[1].inputs[0].0, "building.load");
    }

    /// A preset's AUTO sentinel is described as AUTO, not refused as a value a record may not carry.
    #[test]
    fn an_origin_value_left_to_size_is_named_by_its_wire_spelling() {
        assert_eq!(AuditBuilder::origin_value(&json!("AUTO"), "unit", "power"), json!("AUTO"));
        assert_eq!(AuditBuilder::origin_value(&json!(false), "unit", "flag"), json!(false));
    }

    /// The audit keeps every component in file order, with the added sizing sources the report named.
    #[test]
    fn an_audit_keeps_the_file_order_and_the_report_s_added_facts() {
        let facts = vec![ComponentFacts {
            name: String::from("unit"),
            class_path: String::from("example.Component"),
            built_from: BuiltFrom { kind: String::from(BuiltFrom::CONFIG), name: None, arguments: vec![] },
            overrides: vec![],
            sized_fields: vec![],
            added_sizing_sources: vec![String::from("load")],
        }];
        let audit = build_audit("Example", &facts);
        assert_eq!(audit.components.len(), 1);
        assert_eq!(audit.component("unit").expect("the unit").added_sizing_sources, vec![String::from("load")]);
    }
}
