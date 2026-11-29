//! The Python module `hisim_rust_cache`: a thin PyO3 wrapper over the plain functions of `hisim_cache`.
//!
//! `tests/test_rust_cache_readers.py` calls it with the arguments of `tests.rust_references.cache_readers`:
//! `weather_series(path, window_start, timesteps, seconds_per_timestep)`, `pv_series(path, timesteps)` and
//! `solar_gains(path)` and `occupancy_series(paths, window_start, window_end, seconds_per_timestep)`. The window's start
//! (and end) arrives as a Python `datetime` and crosses as its `isoformat()`. A refusal is
//! a Python `ValueError` whose message starts with the Python exception class's name and a colon.

use std::collections::BTreeMap;

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use hisim_twin::Refusal;

/// Turn a refusal into the Python `ValueError` the contract asks for.
fn to_py_error(error: Refusal) -> PyErr {
    PyValueError::new_err(error.python_message())
}

/// The weather's twelve series over the run's window, read from its cache file.
#[pyfunction]
fn weather_series(
    path: &str,
    window_start: &Bound<'_, PyAny>,
    timesteps: usize,
    seconds_per_timestep: i64,
) -> PyResult<BTreeMap<String, Vec<f64>>> {
    let window_start: String = window_start.call_method0("isoformat")?.extract()?;
    hisim_cache::weather_series(path, &window_start, timesteps, seconds_per_timestep).map_err(to_py_error)
}

/// The PV system's three power ratios per timestep, read from its cache file.
#[pyfunction]
fn pv_series(path: &str, timesteps: usize) -> PyResult<BTreeMap<String, Vec<f64>>> {
    hisim_cache::pv_series(path, timesteps).map_err(to_py_error)
}

/// The building's solar gains per timestep, read from its cache file.
#[pyfunction]
fn solar_gains(path: &str) -> PyResult<Vec<f64>> {
    hisim_cache::solar_gains(path).map_err(to_py_error)
}

/// The occupancy's five series per timestep, read from its cache entries and summed over the households.
#[pyfunction]
fn occupancy_series(
    paths: Vec<String>,
    window_start: &Bound<'_, PyAny>,
    window_end: &Bound<'_, PyAny>,
    seconds_per_timestep: i64,
) -> PyResult<BTreeMap<String, Vec<f64>>> {
    let window_start: String = window_start.call_method0("isoformat")?.extract()?;
    let window_end: String = window_end.call_method0("isoformat")?.extract()?;
    hisim_cache::occupancy_series(&paths, &window_start, &window_end, seconds_per_timestep).map_err(to_py_error)
}

/// The Python module.
#[pymodule]
fn hisim_rust_cache(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(weather_series, module)?)?;
    module.add_function(wrap_pyfunction!(pv_series, module)?)?;
    module.add_function(wrap_pyfunction!(solar_gains, module)?)?;
    module.add_function(wrap_pyfunction!(occupancy_series, module)?)?;
    Ok(())
}
