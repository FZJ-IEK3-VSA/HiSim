//! A placeholder: the readers of the data sources' cache files, which the conversion task replaces.
//!
//! The functions keep the signatures the Python module `hisim_rust_cache` (`rust/python/hisim-rust-cache`) calls and
//! refuse every call.

use std::collections::BTreeMap;

use hisim_twin::Refusal;

/// The refusal of the placeholder.
fn not_implemented() -> Refusal {
    Refusal::new("NotImplementedError", "The cache readers are a placeholder.")
}

/// The weather's twelve series over the run's window, by the component's attribute names.
///
/// # Errors
/// Always, as a placeholder.
pub fn weather_series(
    _path: &str,
    _window_start: &str,
    _timesteps: usize,
    _seconds_per_timestep: i64,
) -> Result<BTreeMap<String, Vec<f64>>, Refusal> {
    Err(not_implemented())
}

/// The PV system's three power ratios per timestep, by the component's attribute names.
///
/// # Errors
/// Always, as a placeholder.
pub fn pv_series(_path: &str, _timesteps: usize) -> Result<BTreeMap<String, Vec<f64>>, Refusal> {
    Err(not_implemented())
}

/// The building's solar gains through its windows per timestep, in W.
///
/// # Errors
/// Always, as a placeholder.
pub fn solar_gains(_path: &str) -> Result<Vec<f64>, Refusal> {
    Err(not_implemented())
}
