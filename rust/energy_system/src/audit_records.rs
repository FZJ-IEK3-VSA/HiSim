//! `hisim/energy_system/audit_records.py`: the typed facts an audit and a record's comments share.
//!
//! A comment is a rendering of one of these shapes, never a second source of truth. The origin and the overrides come
//! from the configuring stage, the sized fields from the sizing kernel's record, and the added sizing sources from the
//! resolution report. Keeping the shapes here lets `audit.rs` collect them and `comments.rs` render them by the same
//! names as Python does.

use serde_json::{json, Value};

/// `BuiltFrom`: where one component's configuration came from before its overrides.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct BuiltFrom {
    /// `preset`, `constructor` or `config`.
    pub kind: String,
    /// The named preset or constructor, absent for a block the file wrote in full.
    pub name: Option<String>,
    /// A constructor's arguments, in the order the file wrote them.
    pub arguments: Vec<(String, Value)>,
}

impl BuiltFrom {
    /// `BuiltFrom.PRESET`: a named default of a configuration class.
    pub const PRESET: &'static str = "preset";
    /// `BuiltFrom.CONSTRUCTOR`: a named constructor with arguments.
    pub const CONSTRUCTOR: &'static str = "constructor";
    /// `BuiltFrom.CONFIG`: a block the file spelled out in full.
    pub const CONFIG: &'static str = "config";

    /// `BuiltFrom.to_document`: the kind, the name and the arguments where there are any.
    #[must_use]
    pub fn to_document(&self) -> Value {
        let mut written = json!({"kind": self.kind, "name": self.name});
        if !self.arguments.is_empty() {
            let arguments: Vec<(String, Value)> = self.arguments.clone();
            written["arguments"] = Value::Object(arguments.into_iter().collect());
        }
        written
    }
}

/// `OverriddenField`: one field the file set on top of the configuration its builder produced.
#[derive(Debug, Clone, PartialEq)]
pub struct OverriddenField {
    /// The field's name.
    pub field: String,
    /// The value the preset or constructor had put there.
    pub preset_default: Value,
    /// The value the file wrote.
    pub value: Value,
}

impl OverriddenField {
    /// `OverriddenField.to_document`: the field and both of its values.
    #[must_use]
    pub fn to_document(&self) -> Value {
        json!({"field": self.field, "preset_default": self.preset_default, "value": self.value})
    }
}

/// `SizedField`: one value a law computed, with the qualified inputs it read.
#[derive(Debug, Clone, PartialEq)]
pub struct SizedField {
    /// The field a law computed.
    pub field: String,
    /// The law's short description.
    pub law: String,
    /// `constant` for a law that read nothing, `law` otherwise.
    pub kind: String,
    /// `(qualified source, value)` pairs, `self.<field>` for a sibling read.
    pub inputs: Vec<(String, Value)>,
    /// The value the law produced.
    pub value: Value,
}

impl SizedField {
    /// `SizedField.to_document`: the field, its law, its inputs and its value.
    #[must_use]
    pub fn to_document(&self) -> Value {
        let inputs: Vec<Value> = self.inputs.iter().map(|(source, value)| json!([source, value])).collect();
        json!({"field": self.field, "law": self.law, "kind": self.kind, "inputs": inputs, "value": self.value})
    }
}

/// `ComponentAudit`: everything the audit says about one component of the run.
#[derive(Debug, Clone, PartialEq)]
pub struct ComponentAudit {
    /// The component's key in the file.
    pub name: String,
    /// Its canonical dotted class path.
    pub class_path: String,
    /// Where its configuration came from.
    pub built_from: BuiltFrom,
    /// The fields the file overrode, in the file's order.
    pub overrides: Vec<OverriddenField>,
    /// The fields a law computed, in the order the laws ran.
    pub sized_fields: Vec<SizedField>,
    /// Sizing sources the record added because the run read the fact.
    pub added_sizing_sources: Vec<String>,
}

impl ComponentAudit {
    /// `ComponentAudit.to_document`: the class, origin, overrides, sized fields and added sources.
    #[must_use]
    pub fn to_document(&self) -> Value {
        json!({
            "class": self.class_path,
            "built_from": self.built_from.to_document(),
            "overrides": self.overrides.iter().map(OverriddenField::to_document).collect::<Vec<_>>(),
            "sized_fields": self.sized_fields.iter().map(SizedField::to_document).collect::<Vec<_>>(),
            "added_sizing_sources": self.added_sizing_sources,
        })
    }
}

/// `AuditRecord`: the machine-readable account of one run, as far as the comments read it.
#[derive(Debug, Clone, PartialEq)]
pub struct AuditRecord {
    /// The run's system name.
    pub system: String,
    /// One audit per live component, in file order.
    pub components: Vec<ComponentAudit>,
}

impl AuditRecord {
    /// `AuditRecord.component`: the audit of one component by its file key.
    #[must_use]
    pub fn component(&self, name: &str) -> Option<&ComponentAudit> {
        self.components.iter().find(|entry| entry.name == name)
    }

    /// `AuditRecord.to_document`: the audit companion's mapping, in the order it is written.
    #[must_use]
    pub fn to_document(&self) -> Value {
        let components: Vec<(String, Value)> =
            self.components.iter().map(|entry| (entry.name.clone(), entry.to_document())).collect();
        json!({"system": self.system, "components": Value::Object(components.into_iter().collect())})
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The origin's arguments are written only when a named constructor carried any.
    #[test]
    fn a_preset_names_no_arguments_but_a_constructor_names_its_own() {
        let preset =
            BuiltFrom { kind: String::from(BuiltFrom::PRESET), name: Some(String::from("small")), arguments: vec![] };
        assert_eq!(preset.to_document(), json!({"kind": "preset", "name": "small"}));
        let constructor = BuiltFrom {
            kind: String::from(BuiltFrom::CONSTRUCTOR),
            name: Some(String::from("for_code")),
            arguments: vec![(String::from("code"), json!("X"))],
        };
        assert_eq!(constructor.to_document()["arguments"], json!({"code": "X"}));
    }

    /// A component audit keeps the order of its overrides and its sized fields.
    #[test]
    fn an_audit_keeps_the_order_of_its_explanations() {
        let audit = ComponentAudit {
            name: String::from("unit"),
            class_path: String::from("example.Component"),
            built_from: BuiltFrom { kind: String::from(BuiltFrom::CONFIG), name: None, arguments: vec![] },
            overrides: vec![OverriddenField { field: String::from("a"), preset_default: json!(1), value: json!(2) }],
            sized_fields: vec![SizedField {
                field: String::from("b"),
                law: String::from("a law"),
                kind: String::from("law"),
                inputs: vec![(String::from("other.fact"), json!(3))],
                value: json!(4),
            }],
            added_sizing_sources: vec![String::from("fact")],
        };
        let written = audit.to_document();
        assert_eq!(written["overrides"][0]["field"], json!("a"));
        assert_eq!(written["sized_fields"][0]["inputs"][0], json!(["other.fact", 3]));
        assert_eq!(written["added_sizing_sources"], json!(["fact"]));
    }
}
