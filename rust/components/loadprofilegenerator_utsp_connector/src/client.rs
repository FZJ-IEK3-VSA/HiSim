//! `hisim/caching/client.py`: `CacheClient.entry_filename` and `CacheClient.lookup_across`.
//!
//! The read walk tries the configured cache directories in order and returns the first validated hit.
//! Python creates the write directory and discards an invalid entry on a miss; a whole component only
//! reads, so a miss carries the path of the first directory without changing the filesystem.

use std::path::Path;

use hisim_component::Refusal;

use crate::local::{describes, DATA_SUFFIX};

/// `CacheEntry`: where one lookup found, or would have found, the entry of one request.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CacheEntry {
    /// The absolute path the entry is, or would be, filed at.
    pub path: String,
    /// Whether a validated entry was found at that path.
    pub exists: bool,
    /// The raw string the entry's name is hashed from.
    pub key_material: String,
    /// `CacheEntryMetadata.hash_of(key_material)`, the digest in the entry's name.
    pub digest: String,
}

/// `CacheClient.entry_filename`: `<component_key>_<digest>.cache`.
///
/// # Errors
/// A `ValueError` naming a component key that holds a path separator, as Python's filename check raises.
pub fn entry_filename(component_key: &str, digest: &str) -> Result<String, Refusal> {
    if component_key.contains('/') || component_key.contains('\\') {
        return Err(Refusal::value_error(format!(
            "The component key {component_key:?} contains a path separator and cannot name a cache entry; \
             rename the component so its cache files stay inside the cache directory."
        )));
    }
    Ok(format!("{component_key}_{digest}{DATA_SUFFIX}"))
}

/// `CacheClient.lookup_across`: the first directory holding the named entry with a matching companion.
///
/// # Errors
/// A `ValueError` for a component key with a path separator; a `UnicodeDecodeError` for metadata that
/// is not UTF-8. An unreadable entry or companion is a miss, as Python's read walk treats it.
pub fn lookup_across(
    component_key: &str,
    key_material: &str,
    digest: &str,
    directories: &[String],
) -> Result<CacheEntry, Refusal> {
    let filename = entry_filename(component_key, digest)?;
    for directory in directories {
        let path = Path::new(directory).join(&filename).to_string_lossy().into_owned();
        if Path::new(&path).is_file() && describes(&path, digest)? {
            return Ok(CacheEntry {
                path,
                exists: true,
                key_material: key_material.to_string(),
                digest: digest.to_string(),
            });
        }
    }
    let path = match directories.first() {
        Some(directory) => Path::new(directory).join(&filename).to_string_lossy().into_owned(),
        None => filename,
    };
    Ok(CacheEntry { path, exists: false, key_material: key_material.to_string(), digest: digest.to_string() })
}
