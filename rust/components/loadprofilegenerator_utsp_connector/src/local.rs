//! `hisim/caching/local.py`: `CacheEntryMetadata.describes` of a legacy occupancy cache entry.
//!
//! A data file counts as a hit only when a `.cache.meta` companion holds text whose sha256 is the
//! digest the data file is filed under. Python discards a file that fails the check and recomputes it;
//! the whole component refuses it as a miss, writes nothing and deletes nothing.

use std::io;
use std::path::Path;

use hisim_component::Refusal;

/// `CacheEntryMetadata.SUFFIX`: the metadata companion is the data path plus `.meta`.
pub const METADATA_SUFFIX: &str = ".meta";
/// `CacheEntryMetadata.DATA_SUFFIX`: the extension of every local cache entry.
pub const DATA_SUFFIX: &str = ".cache";

/// `CacheEntryMetadata.metadata_filepath`: the path of the companion metadata file.
#[must_use]
pub fn metadata_filepath(cache_filepath: &str) -> String {
    format!("{cache_filepath}{METADATA_SUFFIX}")
}

/// `CacheEntryMetadata.hash_in_filename`: the digest after the last underscore of a `.cache` name.
#[must_use]
pub fn hash_in_filename(cache_filepath: &str) -> Option<&str> {
    let filename = Path::new(cache_filepath).file_name()?.to_str()?;
    let stem = filename.strip_suffix(DATA_SUFFIX)?;
    stem.rsplit_once('_').map(|(_, digest)| digest)
}

/// `CacheEntryMetadata.describes`: whether the companion exists and hashes to the name it is filed under.
///
/// The requested digest is checked as well, as `CacheClient.lookup_across` built that name from the key.
///
/// # Errors
/// A `UnicodeDecodeError` for a companion that is not UTF-8, as Python's `open(..., encoding="utf-8")`
/// raises; an unreadable or missing companion is a miss, as Python's `except OSError` returns false.
pub fn describes(cache_filepath: &str, digest: &str) -> Result<bool, Refusal> {
    let metadata_path = metadata_filepath(cache_filepath);
    let bytes = match std::fs::read(&metadata_path) {
        Ok(bytes) => bytes,
        Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(false),
        Err(_) => return Ok(false),
    };
    let text = std::str::from_utf8(&bytes).map_err(|error| {
        Refusal::new("UnicodeDecodeError", format!("The cache metadata {metadata_path} is not UTF-8: {error}."))
    })?;
    let Some(filed_digest) = hash_in_filename(cache_filepath) else {
        return Ok(false);
    };
    Ok(filed_digest == digest && hisim_cache::local::hash_of(text) == filed_digest)
}
