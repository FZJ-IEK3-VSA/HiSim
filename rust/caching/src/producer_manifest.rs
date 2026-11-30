//! `hisim/rust_engine/producer_manifest.py`: the producers' fingerprints the build embeds.
//!
//! `manifest()` of the Python module computes every producer's code and third-party fingerprint in the
//! environment that builds the binary. `build.rs` copies its JSON into `OUT_DIR`; this module parses that
//! copy once, keeps the two fingerprints by artifact kind and leaves `producer_module` out of the public
//! manifest, as `tests/rust_references/cache_keys.py::producer_manifest` does. A build without
//! `HISIM_PRODUCER_MANIFEST` carries no manifest and every key function refuses.

use std::collections::BTreeMap;
use std::sync::OnceLock;

use hisim_component::Refusal;

/// `HISIM_PRODUCER_MANIFEST`, the build variable naming the JSON this crate embeds.
pub(crate) const ENVIRONMENT_VARIABLE: &str = "HISIM_PRODUCER_MANIFEST";
/// `build.rs`'s copy of `python -m hisim.rust_engine.producer_manifest > ...`.
const EMBEDDED_MANIFEST: &str = include_str!(concat!(env!("OUT_DIR"), "/producer_manifest.json"));
/// `build.rs`'s marker: `"true"` when the variable named a file, `"false"` when it did not.
const EMBEDDED_MARKER: &str = include_str!(concat!(env!("OUT_DIR"), "/has_producer_manifest"));

/// `manifest()`'s two fingerprints of one producer, as its cache keys carry them.
#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) struct ProducerFingerprints {
    /// `Fingerprints.code` of the producer's Python import closure.
    pub(crate) code_fingerprint: String,
    /// `Fingerprints.third_party` of the producer's installed libraries and Python version.
    pub(crate) third_party_fingerprint: String,
}

/// `producer_manifest.manifest()`: every producer's fingerprints, by artifact kind.
pub(crate) type ProducerManifest = BTreeMap<String, ProducerFingerprints>;

/// `producer_manifest.manifest()` of the embedded JSON, parsed once for the life of the process.
///
/// # Errors
/// A `ValueError` naming `HISIM_PRODUCER_MANIFEST` when the build embedded no manifest or its JSON
/// cannot be read as a manifest.
pub(crate) fn manifest() -> Result<&'static ProducerManifest, Refusal> {
    /// The one parsed copy of the build's manifest; a refusal is cached too.
    static PARSED: OnceLock<Result<ProducerManifest, Refusal>> = OnceLock::new();
    PARSED.get_or_init(parse_embedded).as_ref().map_err(|error| error.clone())
}

/// `tests/rust_references/cache_keys.py::producer_manifest`: the embedded fingerprints as Python gives them.
///
/// # Errors
/// A `ValueError` naming `HISIM_PRODUCER_MANIFEST` when the build embedded no manifest or it is invalid.
pub fn producer_manifest() -> Result<BTreeMap<String, BTreeMap<String, String>>, Refusal> {
    let fingerprints = manifest()?;
    let mut entries = BTreeMap::new();
    for (kind, pair) in fingerprints {
        let mut fields = BTreeMap::new();
        fields.insert("code_fingerprint".to_string(), pair.code_fingerprint.clone());
        fields.insert("third_party_fingerprint".to_string(), pair.third_party_fingerprint.clone());
        entries.insert(kind.clone(), fields);
    }
    Ok(entries)
}

/// Whether `build.rs` found a `HISIM_PRODUCER_MANIFEST` and copied a manifest into the crate.
pub(crate) fn embedded() -> bool {
    EMBEDDED_MARKER.trim() == "true"
}

/// The refusal of every key function of a module built without a manifest.
pub(crate) fn no_manifest_refusal() -> Refusal {
    Refusal::value_error(format!(
        "No producer manifest was embedded in this module: set {ENVIRONMENT_VARIABLE} to the output of \
         python -m hisim.rust_engine.producer_manifest and rebuild it."
    ))
}

/// Read the copy `build.rs` embedded, or refuse a build that has none.
fn parse_embedded() -> Result<ProducerManifest, Refusal> {
    if !embedded() {
        return Err(no_manifest_refusal());
    }
    parse_manifest(EMBEDDED_MANIFEST)
}

/// `json.loads` of `main()`'s output: keep the two fingerprints every kind's cache key needs.
///
/// # Errors
/// A `ValueError` naming `HISIM_PRODUCER_MANIFEST` when the JSON is not an object of objects with both
/// fingerprint strings.
pub(crate) fn parse_manifest(text: &str) -> Result<ProducerManifest, Refusal> {
    let value: serde_json::Value = serde_json::from_str(text)
        .map_err(|error| Refusal::value_error(format!("The embedded {ENVIRONMENT_VARIABLE} is not JSON: {error}.")))?;
    let entries = value.as_object().ok_or_else(|| {
        Refusal::value_error(format!("The embedded {ENVIRONMENT_VARIABLE} is not a JSON object of producers."))
    })?;
    let mut manifest = ProducerManifest::new();
    for (kind, entry) in entries {
        manifest.insert(
            kind.clone(),
            ProducerFingerprints {
                code_fingerprint: fingerprint_field(entry, kind, "code_fingerprint")?,
                third_party_fingerprint: fingerprint_field(entry, kind, "third_party_fingerprint")?,
            },
        );
    }
    Ok(manifest)
}

/// One string field of one producer's entry; `producer_module` is not part of a key's material.
fn fingerprint_field(entry: &serde_json::Value, kind: &str, field: &str) -> Result<String, Refusal> {
    let value = entry.get(field).and_then(serde_json::Value::as_str).ok_or_else(|| {
        Refusal::value_error(format!(
            "The embedded {ENVIRONMENT_VARIABLE} has no string {field:?} for artifact kind {kind:?}."
        ))
    })?;
    Ok(value.to_string())
}

#[cfg(test)]
mod tests {
    //! The embedded manifest, its two fields and the refusal of a build without one.

    use super::*;

    /// A sample of `python -m hisim.rust_engine.producer_manifest`, whose extra `producer_module` is ignored.
    const SAMPLE: &str = r#"{
        "weather_series": {
            "code_fingerprint": "abc",
            "producer_module": "hisim.components.weather.calculation",
            "third_party_fingerprint": "numpy==2.4.6;python==3.11"
        }
    }"#;

    /// `manifest()` keeps exactly the two fingerprints a `CacheKey` uses, by artifact kind.
    #[test]
    fn a_manifest_keeps_the_two_fingerprints_of_each_kind() {
        let parsed = parse_manifest(SAMPLE).expect("the sample is a manifest");
        assert_eq!(parsed.len(), 1);
        let pair = &parsed["weather_series"];
        assert_eq!(pair.code_fingerprint, "abc");
        assert_eq!(pair.third_party_fingerprint, "numpy==2.4.6;python==3.11");
        let fields = python_fields(pair);
        assert_eq!(fields.len(), 2);
        assert_eq!(fields["code_fingerprint"], "abc");
        assert_eq!(fields["third_party_fingerprint"], "numpy==2.4.6;python==3.11");
    }

    /// A missing fingerprint cannot build a key; the refusal names the variable, kind and field.
    #[test]
    fn a_manifest_without_a_fingerprint_is_a_value_error() {
        let refusal = parse_manifest(r#"{"pv_series": {"code_fingerprint": "abc"}}"#)
            .expect_err("the third-party fingerprint is missing");
        assert_eq!(refusal.class_name, "ValueError");
        assert!(refusal.message.contains(ENVIRONMENT_VARIABLE), "{}", refusal.message);
        assert!(refusal.message.contains("pv_series"), "{}", refusal.message);
        assert!(refusal.message.contains("third_party_fingerprint"), "{}", refusal.message);
    }

    /// A build without the variable refuses with `HISIM_PRODUCER_MANIFEST` in the message.
    #[test]
    fn a_build_without_a_manifest_refuses_naming_the_build_variable() {
        let refusal = no_manifest_refusal();
        assert_eq!(refusal.class_name, "ValueError");
        assert!(refusal.message.contains(ENVIRONMENT_VARIABLE), "{}", refusal.message);
    }

    /// The embedded manifest is parsed once, and this build either carries a valid one or names the variable.
    #[test]
    fn the_embedded_manifest_is_parsed_once() {
        let first = manifest();
        let second = manifest();
        if embedded() {
            let first = first.expect("the embedded manifest parses");
            let second = second.expect("the embedded manifest parses");
            assert!(std::ptr::eq(first, second));
            for fields in crate::producer_manifest().expect("the manifest is public").values() {
                assert_eq!(fields.len(), 2);
            }
        } else {
            let refusal = first.expect_err("a build without a manifest refuses");
            assert_eq!(refusal.class_name, "ValueError");
            assert!(refusal.message.contains(ENVIRONMENT_VARIABLE), "{}", refusal.message);
        }
    }

    /// `producer_manifest()`'s two string fields of one entry, as Python compares them.
    fn python_fields(pair: &ProducerFingerprints) -> BTreeMap<String, String> {
        let mut fields = BTreeMap::new();
        fields.insert("code_fingerprint".to_string(), pair.code_fingerprint.clone());
        fields.insert("third_party_fingerprint".to_string(), pair.third_party_fingerprint.clone());
        fields
    }
}
