//! `hisim/caching/keys.py`: `CanonicalJson.dumps`, `CacheKey.material` and `CacheKey.digest`.
//!
//! The producer's key is `kind:code_fingerprint:third_party_fingerprint:dto_json`; its digest is the
//! sha256 hex of that material. The two fingerprints come from the manifest the build embedded
//! (`crate::producer_manifest`), while the DTO's canonical JSON is computed here from text
//! (`crate::python_json`), as `tests/rust_references/cache_keys.py::producer_key` states.

use hisim_component::Refusal;

use crate::local::hash_of;
use crate::producer_manifest::{self, ProducerManifest};
use crate::python_json::canonical_json_text;

/// `CacheKey.SEPARATOR`, the colon between the four parts of a producer's key material.
const SEPARATOR: &str = ":";

/// `tests/rust_references/cache_keys.py::canonical_json`: a DTO's canonical JSON from any JSON text.
///
/// # Errors
/// A `ValueError` naming `HISIM_PRODUCER_MANIFEST` when the module was built without one, or for text
/// that is not exactly one JSON value or holds a non-finite number.
pub fn canonical_json(dto_text: &str) -> Result<String, Refusal> {
    producer_manifest::manifest()?;
    canonical_json_text(dto_text)
}

/// `tests/rust_references/cache_keys.py::producer_key`: the material and digest of one producer's key.
///
/// # Errors
/// A `ValueError` naming `HISIM_PRODUCER_MANIFEST` when the module was built without one, naming an
/// artifact kind the manifest does not list, or for a DTO without a canonical JSON form.
pub fn producer_key(kind: &str, dto_text: &str) -> Result<(String, String), Refusal> {
    let manifest = producer_manifest::manifest()?;
    key_of(manifest, kind, dto_text)
}

/// `CacheKey.material` and `CacheKey.digest`, from a manifest already parsed once.
///
/// The order follows Python's reference: look the kind up, render the DTO, join the four parts, hash.
fn key_of(manifest: &ProducerManifest, kind: &str, dto_text: &str) -> Result<(String, String), Refusal> {
    let fingerprints = manifest.get(kind).ok_or_else(|| unknown_kind_refusal(manifest, kind))?;
    let dto_json = canonical_json_text(dto_text)?;
    let material = format!(
        "{kind}{SEPARATOR}{}{SEPARATOR}{}{SEPARATOR}{dto_json}",
        fingerprints.code_fingerprint, fingerprints.third_party_fingerprint
    );
    let digest = hash_of(&material);
    Ok((material, digest))
}

/// `CacheKeyError` of a kind the embedded manifest does not name, listing the kinds it does name.
fn unknown_kind_refusal(manifest: &ProducerManifest, kind: &str) -> Refusal {
    let names: Vec<&str> = manifest.keys().map(String::as_str).collect();
    Refusal::value_error(format!("The producer manifest names no artifact kind {kind:?}; it names {names:?}."))
}

#[cfg(test)]
mod tests {
    //! A producer key against Python's `CacheKey`, and every refusal of the five module functions.

    use super::*;
    use crate::producer_manifest::{parse_manifest, ENVIRONMENT_VARIABLE};

    /// A one-producer manifest with the fingerprints Python would embed.
    const SAMPLE: &str = r#"{
        "weather_series": {
            "code_fingerprint": "abc",
            "producer_module": "hisim.components.weather.calculation",
            "third_party_fingerprint": "numpy==2.3.1;python==3.11"
        }
    }"#;

    /// `CacheKey.material` joins four parts in Python's order; `CacheKey.digest` hashes its UTF-8 bytes.
    #[test]
    fn a_producer_key_is_its_material_and_its_sha256_digest() {
        let manifest = parse_manifest(SAMPLE).expect("the sample is a manifest");
        let dto = r#"{"b": [1, 1.0, "\u00e9"], "a": 5e-324}"#;
        let (material, digest) = key_of(&manifest, "weather_series", dto).expect("the key is computable");
        assert_eq!(material, r#"weather_series:abc:numpy==2.3.1;python==3.11:{"a":5e-324,"b":[1,1.0,"\u00e9"]}"#);
        assert_eq!(digest, "ef8f66170cc7dfb1b4639dfffb8d0f397a9ac3a68a5ca6b0122ff5980ea02ac8");
    }

    /// A kind the manifest does not name is refused with that kind in the message.
    #[test]
    fn a_kind_the_manifest_does_not_name_is_refused() {
        let manifest = parse_manifest(SAMPLE).expect("the sample is a manifest");
        let refusal = key_of(&manifest, "no_such_producer", "{}").expect_err("the kind is absent");
        assert_eq!(refusal.class_name, "ValueError");
        assert!(refusal.message.contains("no_such_producer"), "{}", refusal.message);
        assert!(refusal.message.contains("weather_series"), "{}", refusal.message);
    }

    /// A DTO that is not one JSON value or holds a non-finite number cannot make a producer key.
    #[test]
    fn a_dto_without_a_canonical_form_is_refused_by_the_key() {
        let manifest = parse_manifest(SAMPLE).expect("the sample is a manifest");
        for text in ["{", r#"{"a": 1} x"#, r#"{"a": NaN}"#, r#"{"a": -Infinity}"#] {
            let refusal = key_of(&manifest, "weather_series", text).expect_err("the DTO has no canonical form");
            assert_eq!(refusal.class_name, "ValueError", "{text}");
        }
    }

    /// Every function of a module built without a manifest refuses, naming the build variable.
    #[test]
    fn every_key_function_needs_the_embedded_manifest() {
        let kind = match producer_manifest::manifest() {
            Ok(entries) => entries.keys().next().map_or("weather_series", String::as_str),
            Err(_) => "weather_series",
        };
        let results = [
            crate::canonical_json("{}").map(|_| ()),
            crate::legacy_json("{}").map(|_| ()),
            crate::lpg_minute_profile_key("{}", 2021).map(|_| ()),
            crate::producer_key(kind, "{}").map(|_| ()),
            crate::producer_manifest().map(|_| ()),
        ];
        for result in results {
            if producer_manifest::embedded() {
                assert!(result.is_ok(), "{}", result.expect_err("an embedded manifest gives keys"));
            } else {
                let refusal = result.expect_err("a build without a manifest refuses");
                assert_eq!(refusal.class_name, "ValueError");
                assert!(refusal.message.contains(ENVIRONMENT_VARIABLE), "{}", refusal.message);
            }
        }
    }
}
