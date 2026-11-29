//! `hisim/config/base.py`: the `ComponentID` a realized configuration carries, and `NameSyntax`'s identifier rule.
//!
//! `HeatDistribution.__init__` names the component by `config.component_id.key` (`Component.get_component_name`), and
//! the central sizing check names the same key. The distribution circuit reads nothing else of the identity; the
//! building, unit and assembly address are mirrored so a wired component outside a single-building run gets the same
//! name as Python.

use hisim_twin::{Fields, Refusal};
use serde_json::Value;

/// `ComponentID`: one component's runtime key, derived from its structured identity.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ComponentID {
    /// `ComponentID.key`: the present building, unit and serialized address joined by underscores.
    pub key: String,
}

impl ComponentID {
    /// `ComponentID.from_dict`: read a configuration's identity and derive `ComponentID.key`.
    ///
    /// A missing identity is Python's `KeyError`; every present name part is checked as an identifier by
    /// `ComponentID.__post_init__` and `AddressStep.__post_init__`. The serialized address joins the path's import
    /// and instance keys and the name by `-`, and the key joins building, unit and address by `_`.
    ///
    /// # Errors
    /// A `KeyError` refusal for a missing identity or name, a `ValueError` refusal for a name that is no
    /// identifier, and a `TypeError` refusal for a path that is neither a list nor null.
    pub fn from_fields(fields: &Fields) -> Result<Self, Refusal> {
        let identity = fields.fields("component_id").map_err(|_| Refusal::new("KeyError", "'component_id'"))?;
        let name =
            optional_identifier(&identity, "name", "component")?.ok_or_else(|| Refusal::new("KeyError", "'name'"))?;
        let building = optional_identifier(&identity, "building", "building label")?;
        let unit = optional_identifier(&identity, "unit", "unit label")?;
        let address = address_of(&identity, &name)?;
        let mut parts = Vec::with_capacity(3);
        parts.extend(building);
        parts.extend(unit);
        parts.push(address);
        Ok(Self { key: parts.join("_") })
    }
}

/// `NameSyntax.is_identifier`: a letter or underscore, then letters, digits or underscores.
fn is_identifier(value: &str) -> bool {
    let mut characters = value.chars();
    let first_is_valid = characters.next().is_some_and(|character| character == '_' || character.is_ascii_alphabetic());
    first_is_valid && characters.all(|character| character == '_' || character.is_ascii_alphanumeric())
}

/// `NameSyntax.require_identifier`: refuse a name that is no identifier, naming the role Python gives it.
///
/// # Errors
/// A `ValueError` refusal for a name that breaks the identifier rule.
fn require_identifier(value: &str, role: &str) -> Result<(), Refusal> {
    if !is_identifier(value) {
        return Err(Refusal::value_error(format!(
            "'{value}' is not a usable {role} name: a name starts with a letter or underscore and continues with \
             letters, digits or underscores."
        )));
    }
    Ok(())
}

/// `ComponentID.__post_init__`: read one optional identifier of the identity, `None` where Python's field is null.
///
/// A missing field is Python's dataclass default of `None`, not an error; a present value of another JSON kind is
/// refused with the Python type name.
///
/// # Errors
/// A `ValueError` refusal if the field is neither a string identifier nor null.
fn optional_identifier(identity: &Fields, key: &str, role: &str) -> Result<Option<String>, Refusal> {
    match identity.value(key) {
        Ok(Value::Null) | Err(_) => Ok(None),
        Ok(Value::String(text)) => {
            require_identifier(text, role)?;
            Ok(Some(text.to_string()))
        }
        Ok(other) => Err(Refusal::value_error(format!(
            "'{other}' is not a usable {role} name: a name must be a string, not {}.",
            python_type_name(other)
        ))),
    }
}

/// `ComponentID.address`: the path's import and instance keys and the name, joined by `-`.
///
/// # Errors
/// A `ValueError` refusal for a path step without an identifier `import_key`, or a `TypeError` refusal for a path
/// that is neither a list of steps nor null.
fn address_of(identity: &Fields, name: &str) -> Result<String, Refusal> {
    let mut parts = Vec::new();
    match identity.value("path") {
        Ok(Value::Null) | Err(_) => {}
        Ok(Value::Array(steps)) => {
            for step in steps {
                let object = step.as_object().ok_or_else(|| {
                    Refusal::value_error(format!("A component address step must be an AddressStep, not {step:?}."))
                })?;
                let import_key = object
                    .get("import_key")
                    .and_then(Value::as_str)
                    .ok_or_else(|| Refusal::value_error("A component address step has no import_key.".to_string()))?;
                require_identifier(import_key, "import")?;
                parts.push(import_key.to_string());
                if let Some(instance) = object.get("instance").and_then(Value::as_str) {
                    require_identifier(instance, "instance")?;
                    parts.push(instance.to_string());
                }
            }
        }
        Ok(other) => {
            return Err(Refusal::new("TypeError", format!("'{}' object is not iterable", python_type_name(other))))
        }
    }
    parts.push(name.to_string());
    Ok(parts.join("-"))
}

/// Python's type name of a JSON value, as `ComponentID.__post_init__` and `NameSyntax` name it in their refusals.
pub(crate) fn python_type_name(value: &Value) -> &'static str {
    match value {
        Value::Null => "NoneType",
        Value::Bool(_) => "bool",
        Value::Number(number) => {
            if number.as_i64().is_some() {
                "int"
            } else {
                "float"
            }
        }
        Value::String(_) => "str",
        Value::Array(_) => "list",
        Value::Object(_) => "dict",
    }
}
