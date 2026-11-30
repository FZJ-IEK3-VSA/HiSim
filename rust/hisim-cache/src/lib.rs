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
//! That module also serves a whole occupancy component: [`read_minute_profile`] reads the five shipped result
//! files, [`Run`] and [`series_of_the_run`] cut one profile to the run, and [`sum_occupancy_series`] sums the
//! households. [`occupancy_series`] keeps reading validated cache entries as the reader harness requires.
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
pub use loadprofilegenerator_utsp_connector::{
    common_start_time, lpg_minute_profile_key, occupancy_series, occupancy_series_from_profiles, read_minute_profile,
    series_of_the_run, sum_occupancy_series, LpgResultFiles, MinuteProfile, NumberSeries, OccupancySeries, Run,
};
pub use producer_manifest::producer_manifest;
pub use python_json::legacy_json;

#[cfg(test)]
mod tests;
#[cfg(test)]
pub(crate) use tests::test_files;
