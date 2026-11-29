//! `hisim/components/loadprofilegenerator_utsp_connector.py`: the occupancy's series read from its cache entries.
//!
//! A placeholder until the task `tools/rust_agents/tasks/occupancy_reader` writes it: every call refuses.

use std::collections::BTreeMap;

use hisim_twin::Refusal;

/// `hisim.rust_engine.cache_readers.occupancy_series`: the occupancy's five series per timestep, summed over the
/// households of every entry, by the component's attributes.
///
/// # Errors
/// Always, as a placeholder: a `NotImplementedError` refusal.
pub fn occupancy_series(
    paths: &[String],
    window_start: &str,
    window_end: &str,
    seconds_per_timestep: i64,
) -> Result<BTreeMap<String, Vec<f64>>, Refusal> {
    let _ = (paths, window_start, window_end, seconds_per_timestep);
    Err(Refusal::new("NotImplementedError", "The occupancy reader is a placeholder."))
}
