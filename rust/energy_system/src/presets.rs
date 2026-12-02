//! `hisim/config/presets.py`: `replace_config`, the one way an override is written onto a configuration.
//!
//! Python's `replace_config` is `dataclasses.replace` plus the preset provenance stamp; the stamp is not a field and
//! does not reach a record's `config` block. Here a configuration is its written fields, so replacement is exactly
//! the changes inserted into a fresh map: a field the entry does not override keeps the value its origin produced.

use std::collections::BTreeMap;

use serde_json::Value;

/// `replace_config`: copy a configuration with its overrides applied, field by field, in one replacement.
pub fn replace_config(config: BTreeMap<String, Value>, changes: BTreeMap<String, Value>) -> BTreeMap<String, Value> {
    let mut replaced = config;
    replaced.extend(changes);
    replaced
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    /// An override replaces only its own field; the other fields and the preset's inline law survive.
    #[test]
    fn a_replacement_changes_exactly_the_named_fields() {
        let origin = BTreeMap::from([
            (String::from("first"), json!(1)),
            (String::from("second"), json!({"law": {"fact": "load"}})),
        ]);
        let changes = BTreeMap::from([(String::from("first"), json!(2))]);
        let replaced = replace_config(origin, changes);
        assert_eq!(replaced["first"], json!(2));
        assert_eq!(replaced["second"], json!({"law": {"fact": "load"}}));
        assert_eq!(replaced.len(), 2);
    }
}
