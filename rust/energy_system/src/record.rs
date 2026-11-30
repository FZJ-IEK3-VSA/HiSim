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
//!
//! The crate's placeholder: [`realized_record_json`] refuses every record until the conversion is written.

use hisim_component::Refusal;

/// The config manifest (`tests/rust_references/config_manifest.py`): every component class a file may name, by its
/// dotted path, with the spellings a file may write for it, its configuration class and every field in order with
/// its enum (member name to value) and whether it is a path.
pub const CONFIG_MANIFEST: &str = include_str!("../config_manifest.json");

/// Read a realized record and its parameters (both YAML text) with the path roots (a JSON object of variable name to
/// directory) into the JSON of `tests.rust_references.realized_record.realized_record_of`.
///
/// # Errors
/// A `NotImplementedError` refusal: the conversion of bead 4fhq.71 has not been written yet.
pub fn realized_record_json(
    record_text: &str,
    parameters_text: &str,
    path_roots_json: &str,
) -> Result<String, Refusal> {
    let _ = (record_text, parameters_text, path_roots_json);
    Err(Refusal::new("NotImplementedError", "Reading a realized record in Rust is the conversion of bead 4fhq.71."))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The manifest the build embeds is JSON with a configuration class, its spellings and its fields for every
    /// component class: a manifest that does not parse would only fail when the first record is read.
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
    }

    /// The placeholder refuses with a class a caller can tell from a reading error.
    #[test]
    fn the_placeholder_refuses_every_record() {
        assert_eq!(realized_record_json("", "", "{}").expect_err("a placeholder").class_name, "NotImplementedError");
    }
}
