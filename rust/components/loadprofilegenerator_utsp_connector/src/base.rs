//! `hisim/config/base.py` and `dataclasses_json`: `ConfigBase.cache_key_view` and the `to_json` spelling.
//!
//! A whole component receives its configuration as a JSON object whose keys have been sorted by the
//! reader. `to_json` instead writes the dataclass fields in their declared order, so the legacy cache
//! key is rendered here from typed fields in that order. Python's `json.dumps` adds a space after each
//! comma and colon and escapes every non-ASCII character; `hisim_cache::legacy_json` writes
//! exactly that text. `cache_key_view` clears the identity's building, address and display fields and
//! leaves the unit, so only `name`, a null building and `unit` are written.

use hisim_component::Refusal;
use serde::Serialize;

/// `json.dumps` of one scalar or array, before the whole object is rendered as Python writes it.
///
/// # Errors
/// A `ValueError` if a value cannot be serialized, which a string, bool, integer or list cannot.
pub fn to_json<T: Serialize + ?Sized>(value: &T) -> Result<String, Refusal> {
    serde_json::to_string(value)
        .map_err(|error| Refusal::value_error(format!("A cache-key field cannot be written as JSON: {error}.")))
}

/// `dataclasses_json.to_json`: re-render one JSON object with Python's separators and string escapes.
///
/// # Errors
/// A `ValueError` naming `HISIM_PRODUCER_MANIFEST` when the build embedded none, or for text that is not
/// exactly one JSON value. The legacy key does not use the manifest's fingerprints, but the key functions
/// of `hisim-cache` check that the build and the cache come from one commit.
pub fn python_to_json(value_text: &str) -> Result<String, Refusal> {
    hisim_cache::legacy_json(value_text)
}

/// `ComponentID.to_json` after `ConfigBase.cache_key_view`: name, a cleared building, and the unit.
///
/// The address, assembly and display name are cleared too and `to_json` leaves them out while empty.
///
/// # Errors
/// A `ValueError` if a string cannot be serialized.
pub fn component_id_view_json(name: &str, unit: Option<&str>) -> Result<String, Refusal> {
    let name = to_json(&name)?;
    let unit = to_json(&unit)?;
    Ok(format!("{{\"name\": {name}, \"building\": null, \"unit\": {unit}}}"))
}

/// `json.dumps` of one object whose fields arrive in the dataclass's declared order.
///
/// # Errors
/// A `ValueError` if a field name cannot be serialized, or if the rendered object is not one JSON value.
pub fn render_view(fields: &[(&str, String)]) -> Result<String, Refusal> {
    let mut text = String::from("{");
    for (position, (name, value)) in fields.iter().enumerate() {
        if position > 0 {
            text.push_str(", ");
        }
        text.push_str(&to_json(name)?);
        text.push_str(": ");
        text.push_str(value);
    }
    text.push('}');
    python_to_json(&text)
}
