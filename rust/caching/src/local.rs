//! `hisim/caching/local.py`: `CacheEntryMetadata.hash_of`, the sha256 hex of a cache key's material.
//!
//! `CacheKey.digest` of `hisim/caching/keys.py` spells out the same expression because that module imports
//! only the standard library. Both the producer keys and the occupancy's legacy key use this one function.

use sha2::{Digest, Sha256};

/// `hashlib.sha256(cache_key_string.encode("utf-8")).hexdigest()`: the digest in an entry's filename.
pub fn hash_of(cache_key_string: &str) -> String {
    let digest = Sha256::digest(cache_key_string.as_bytes());
    format!("{digest:x}")
}

#[cfg(test)]
mod tests {
    //! Digests recorded from `hashlib.sha256` in Python 3.11.

    use super::*;

    /// The digest of ASCII text agrees with Python's `hexdigest`, with lower-case hexadecimal digits.
    #[test]
    fn an_ascii_material_hashes_as_python_hashes_it() {
        assert_eq!(hash_of("abc"), "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
    }

    /// The material is hashed as UTF-8, so non-ASCII keys and astral characters count their bytes.
    #[test]
    fn a_unicode_material_hashes_its_utf_8_bytes() {
        assert_eq!(
            hash_of("ä😀:lpg_minute_profiles"),
            "93a96b87e553f9bdb437411af9ae4d91a186f6a7ac28957cc9984c4a038e8013"
        );
    }
}
