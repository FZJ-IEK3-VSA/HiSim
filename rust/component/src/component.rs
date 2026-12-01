//! `hisim/component.py`: `Component.__init__`'s central sizing check and the full name `ComponentInput` gives one input
//! when a component declares it.
//!
//! `ComponentInput.__init__` sets `self.fullname = object_name + " # " + field_name`; `hisim/part_load.py`'s
//! `StartOfStepPartLoadControl` uses it to name the actual-ratio input in a refusal. The identifier checks that
//! `__init__` also makes belong to the configuration reader, which validated the component's name and its port
//! names before the hand-over was written, so a whole component does not repeat them.

use serde_json::Value;

use crate::{Fields, Refusal};

/// `_AutoSize.WIRE_SPELLING`: an unresolved sizable field's value on the wire.
pub const AUTO_WIRE_SPELLING: &str = "AUTO";

/// `Component.__init__`'s central sizing check over a configuration's `sized_field`s: a field that is missing, `None`,
/// blank or `AUTO` still requires sizing, and Python refuses to construct the component.
///
/// # Errors
/// A `ConfigSizingError` refusal naming the configuration class and every unresolved field, or the reader's refusal
/// of a field it cannot read.
pub fn refuse_unresolved_sized_fields(
    config: &Fields,
    component_name: &str,
    config_class_name: &str,
    sized_fields: &[&str],
) -> Result<(), Refusal> {
    let mut unresolved = Vec::new();
    for &field_name in sized_fields {
        let needs_sizing = !config.contains(field_name)
            || match config.value(field_name)? {
                Value::Null => true,
                Value::String(text) => text == AUTO_WIRE_SPELLING || text.trim().is_empty(),
                _ => false,
            };
        if needs_sizing {
            unresolved.push(field_name);
        }
    }
    if unresolved.is_empty() {
        return Ok(());
    }
    Err(Refusal::new(
        "ConfigSizingError",
        format!(
            "The config of component '{component_name}' ({config_class_name}) still requires sizing in {} field(s): \
             {}. Call .resolve(ctx) with a SizingContext or set the fields explicitly.",
            unresolved.len(),
            unresolved.join(", ")
        ),
    ))
}

/// `hisim/component.py`'s `ComponentInput`: the part of an input's declaration its refusals name.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ComponentInput {
    /// `fullname`: `"<component name> # <field name>"`.
    pub fullname: String,
}

impl ComponentInput {
    /// `hisim/component.py`'s `ComponentInput.__init__`: join `Component.get_component_name()` and the input's field
    /// name with `" # "`.
    ///
    /// The component's runtime name is the hand-over's `component_name`; the field name is the one the port is
    /// wired under.
    pub fn new(object_name: &str, field_name: &str) -> Self {
        Self { fullname: format!("{object_name} # {field_name}") }
    }
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    /// A field that is missing, null, blank or AUTO needs sizing and is named; a concrete value does not.
    #[test]
    fn an_unresolved_sized_field_refuses_the_component() {
        let config: Fields =
            serde_json::from_value(json!({"a": "AUTO", "b": null, "c": " ", "d": 4.0, "e": "x"})).unwrap();
        let refusal =
            refuse_unresolved_sized_fields(&config, "hp", "HpConfig", &["a", "b", "c", "d", "e", "f"]).unwrap_err();
        assert_eq!(refusal.class_name, "ConfigSizingError");
        assert!(refusal.message.contains("(HpConfig) still requires sizing in 4 field(s): a, b, c, f."));
        assert!(refuse_unresolved_sized_fields(&config, "hp", "HpConfig", &["d", "e"]).is_ok());
    }

    /// Python's `ComponentInput.fullname` joins the object and field names with a space, a hash and a space.
    #[test]
    fn fullname_joins_the_component_and_field_names() {
        assert_eq!(
            ComponentInput::new("HeatDistributionController", "ActualPartLoadRatio").fullname,
            "HeatDistributionController # ActualPartLoadRatio"
        );
    }
}
