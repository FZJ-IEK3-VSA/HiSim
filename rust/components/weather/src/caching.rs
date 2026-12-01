//! `hisim/caching/keys.py`, `client.py` and `local.py`: the weather series' key and its cache entry.
//!
//! `CacheKey.for_producer` joins the artifact kind, the producer's two fingerprints and the DTO's
//! canonical JSON; [`hisim_cache::producer_key`] computes both that material and its sha256 digest
//! from the producer manifest the build embeds, so nothing of the key scheme is repeated here.
//! `CacheClient.lookup_producer` walks the run's cache directories in order and counts a file as a
//! hit only when `CacheEntryMetadata.describes` says its `.meta` companion hashes to the digest in
//! its name. Where Python would compute a missing entry, or discard and recompute one that fails
//! that check, this component refuses: the producer is ported later (bead 4fhq.62). It writes
//! nothing and deletes nothing.

use std::ffi::OsStr;
use std::path::{Path, PathBuf};

use hisim_component::Refusal;

/// `CacheClient.SUFFIX`, from `CacheEntryMetadata.DATA_SUFFIX`: every local entry's extension.
pub const DATA_SUFFIX: &str = ".cache";
/// `CacheEntryMetadata.SUFFIX`: the companion file's extension, appended to the entry's whole path.
pub const META_SUFFIX: &str = ".meta";

/// `CacheKey` of `hisim/caching/keys.py`: the four parts' material, its digest and the artifact kind.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CacheKey {
    /// `artifact_kind`: the producer's short name, also the prefix of the entry's filename.
    pub artifact_kind: String,
    /// `material`: the four parts joined by colons, which a `.meta` companion records.
    pub material: String,
    /// `digest`: sha256 of the material's UTF-8 bytes, the hash in the entry's filename.
    pub digest: String,
}

impl CacheKey {
    /// `CacheKey.for_producer`: build the key of one calculation from the producer's manifest and
    /// the DTO's canonical JSON.
    ///
    /// # Errors
    /// A `ValueError` refusal naming `HISIM_PRODUCER_MANIFEST` when the build embedded no manifest,
    /// naming an artifact kind the manifest does not list, or for a DTO without a canonical form.
    pub fn for_producer(artifact_kind: &str, dto_json: &str) -> Result<Self, Refusal> {
        if !valid_artifact_kind(artifact_kind) {
            return Err(Refusal::value_error(format!(
                "Artifact kind {artifact_kind:?} is not usable as a filename and URL segment; use letters, digits, underscores and hyphens, starting with a letter or digit."
            )));
        }
        let (material, digest) = hisim_cache::producer_key(artifact_kind, dto_json)?;
        Ok(Self { artifact_kind: artifact_kind.to_string(), material, digest })
    }
}

/// `CacheKey.KIND_PATTERN`: whether a kind can serve as a filename and URL segment.
fn valid_artifact_kind(kind: &str) -> bool {
    let mut characters = kind.chars();
    characters.next().is_some_and(|first| first.is_ascii_alphanumeric())
        && characters.all(|rest| rest.is_ascii_alphanumeric() || rest == '_' || rest == '-')
}

/// `CacheClient.entry_filename`: `<artifact_kind>_<digest>.cache`.
///
/// # Errors
/// A `ValueError` refusal if the artifact kind contains a path separator, which would file the
/// entry outside its cache directory.
pub fn entry_filename(artifact_kind: &str, digest: &str) -> Result<String, Refusal> {
    if artifact_kind.contains('/') || artifact_kind.contains('\\') {
        return Err(Refusal::value_error(format!(
            "The artifact kind {artifact_kind:?} contains a path separator and cannot name a cache entry."
        )));
    }
    Ok(format!("{artifact_kind}_{digest}{DATA_SUFFIX}"))
}

/// `CacheEntryMetadata.metadata_filepath`: the companion file's path, `<entry path>.meta`.
pub fn metadata_filepath(cache_filepath: &Path) -> PathBuf {
    let mut companion = cache_filepath.as_os_str().to_os_string();
    companion.push(META_SUFFIX);
    PathBuf::from(companion)
}

/// `CacheEntryMetadata.hash_in_filename`: the digest after the last underscore of a `.cache` name,
/// or an empty string when the name does not have that shape.
pub fn hash_in_filename(cache_filepath: &Path) -> String {
    let Some(filename) = cache_filepath.file_name().and_then(OsStr::to_str) else {
        return String::new();
    };
    if !filename.ends_with(DATA_SUFFIX) || !filename.contains('_') {
        return String::new();
    }
    let stem = filename.get(..filename.len() - DATA_SUFFIX.len()).unwrap_or("");
    stem.rsplit_once('_').map_or_else(String::new, |(_, digest)| digest.to_string())
}

/// `CacheEntryMetadata.describes`: whether the entry's `.meta` exists and its sha256 equals the
/// digest in the entry's name.
///
/// Python's `open(..., encoding="utf-8")` translates CRLF and CR line endings to LF and catches an
/// `OSError` as a failed validation; an unreadable or non-UTF-8 companion is likewise no hit here.
pub fn describes(cache_filepath: &Path) -> bool {
    let companion = metadata_filepath(cache_filepath);
    if !companion.is_file() {
        return false;
    }
    let Ok(bytes) = std::fs::read(companion) else {
        return false;
    };
    let Ok(text) = String::from_utf8(bytes) else {
        return false;
    };
    let text = text.replace("\r\n", "\n").replace('\r', "\n");
    hisim_cache::local::hash_of(&text) == hash_in_filename(cache_filepath)
}

/// `CacheClient.lookup_producer`: look a producer's entry up under its key.
///
/// # Errors
/// A `ValueError` refusal naming the artifact kind, the digest and the directories when no
/// validated entry is found. Python would compute the entry there; a whole Rust weather component
/// must not, and leaves every candidate file in place.
pub fn lookup_producer(key: &CacheKey, directories: &[String]) -> Result<String, Refusal> {
    lookup_across(&key.artifact_kind, &key.digest, directories)
}

/// `CacheClient.lookup_across`: the first of `directories` that holds the named file with a
/// companion whose sha256 is the digest in its name.
///
/// # Errors
/// A `ValueError` refusal naming the artifact kind, the digest and every directory looked in.
pub fn lookup_across(artifact_kind: &str, digest: &str, directories: &[String]) -> Result<String, Refusal> {
    let filename = entry_filename(artifact_kind, digest)?;
    for directory in directories {
        let path = Path::new(directory).join(&filename);
        if path.is_file() && describes(&path) {
            return Ok(path.to_string_lossy().into_owned());
        }
    }
    Err(Refusal::value_error(format!(
        "The {artifact_kind} entry {filename} of digest {digest} is missing from the cache directories {directories:?}: \
         no validated entry was found there. A Rust weather reads Python's prepared series by its key and does not \
         compute, write or delete an entry; the producer is ported later (bead 4fhq.62)."
    )))
}

#[cfg(test)]
mod tests {
    //! The entry's name, its digest in that name and the metadata check, on a file a test writes.

    use super::*;

    /// A name's digest is taken after its last underscore, not its first.
    #[test]
    fn the_digest_comes_after_the_last_underscore() {
        assert_eq!(entry_filename("weather_series", "abc").expect("a name"), "weather_series_abc.cache");
        assert_eq!(hash_in_filename(Path::new("/cache/weather_series_abc.cache")), "abc");
        assert_eq!(hash_in_filename(Path::new("/cache/weather_series.cache")), "series");
        assert_eq!(hash_in_filename(Path::new("/cache/weatherseries.cache")), "");
        let refusal = entry_filename("weather/series", "abc").expect_err("a separator");
        assert_eq!(refusal.class_name, "ValueError", "{refusal}");
        assert!(refusal.message.contains("weather/series"), "{refusal}");
        assert_eq!(
            metadata_filepath(Path::new("/cache/weather_series_abc.cache")),
            PathBuf::from("/cache/weather_series_abc.cache.meta")
        );
    }

    /// An artifact kind Python's `CacheKey` refuses is refused before the manifest is read, with the
    /// kind in the message: a caller whose configuration named a kind with a leading hyphen or a path
    /// separator would otherwise not know which field to correct.
    #[test]
    fn an_unknown_kind_is_refused_before_the_key() {
        let refusal = CacheKey::for_producer("-not-a-kind", "{}").expect_err("an invalid kind");
        assert_eq!(refusal.class_name, "ValueError", "{refusal}");
        assert!(refusal.message.contains("-not-a-kind"), "{refusal}");
    }
}
