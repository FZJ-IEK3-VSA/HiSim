//! The prepared series of a run without Python, read from the cache files Python's data sources write.
//!
//! Python is the reference: `tests/rust_references/cache_readers.py` states what the weather, the PV
//! system, the building's solar gains and the occupancy hold after a cache hit, and these readers
//! return exactly those values, bit for bit, from the file alone. The modules mirror the Python ones:
//! [`cache_readers`] (`tests/rust_references/cache_readers.py`), [`window_offset`]
//! (`hisim/window_offset.py`), [`csv`] (the `pandas.read_csv` they share),
//! [`loadprofilegenerator_utsp_connector`] (the occupancy's minute profiles) and
//! [`lpg_local_time`] (`hisim/components/lpg_local_time.py`). The occupancy's JSON reader is
//! `minute_profile_json`, a private module of the reading the Python component does with `json.load`.
//!
//! The crate also computes the keys a run without Python finds those entries by (D19 of the engine spec):
//! [`keys`] (`hisim/caching/keys.py`), [`local`] (`hisim/caching/local.py`'s `hash_of`),
//! [`producer_manifest`] (`hisim/rust_engine/producer_manifest.py`, embedded by `build.rs`),
//! [`python_json`] (Python's `json` encoding) and the occupancy's key in
//! [`loadprofilegenerator_utsp_connector`] (`hisim/components/loadprofilegenerator_utsp_connector.py`).
//! The PyO3 wrapper `hisim_rust_cache` (`rust/python/hisim-rust-cache`) calls the nine functions
//! re-exported here. A failure is a `hisim_twin::Refusal` named for the Python exception class.

pub mod cache_readers;
pub mod csv;
pub mod keys;
pub mod loadprofilegenerator_utsp_connector;
pub mod local;
pub mod lpg_local_time;
mod minute_profile_json;
pub mod producer_manifest;
mod python_json;
pub mod window_offset;

pub use cache_readers::{pv_series, solar_gains, weather_series};
pub use keys::{canonical_json, producer_key};
pub use loadprofilegenerator_utsp_connector::{lpg_minute_profile_key, occupancy_series};
pub use producer_manifest::producer_manifest;
pub use python_json::legacy_json;

/// A unique file in the temporary directory for a unit test's CSV text.
#[cfg(test)]
pub(crate) mod test_files {
    use std::sync::atomic::{AtomicUsize, Ordering};

    /// The number of files this test process has written, so names cannot collide.
    static NEXT: AtomicUsize = AtomicUsize::new(0);

    /// Write `contents` to a unique temporary file and return its path.
    pub fn write(name: &str, contents: &str) -> String {
        let path = std::env::temp_dir().join(format!(
            "hisim-cache-test-{}-{}-{name}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        std::fs::write(&path, contents).expect("the temporary directory is writable");
        path.to_string_lossy().into_owned()
    }

    /// Remove a file a test wrote.
    pub fn remove(path: &str) {
        let _ = std::fs::remove_file(path);
    }
}
