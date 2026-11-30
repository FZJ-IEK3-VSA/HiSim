//! The Python module `hisim_rust_weather_calculation`: a thin PyO3 wrapper over `hisim_weather_calculation`.
//!
//! `tests/rust_producers/test_weather_series.py` calls `produce_weather_series(inputs_json)` with the JSON of a
//! `WeatherSeriesInputs` (`dataclasses.asdict`, the data source as its value) and gets back the frame's labels and its
//! columns in order. A refusal is a Python `ValueError` whose message starts with the Python exception class's name and
//! a colon.

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use hisim_component::Refusal;

/// Turn a refusal into the Python `ValueError` the contract asks for.
fn to_py_error(error: Refusal) -> PyErr {
    PyValueError::new_err(error.python_message())
}

/// The full-year weather frame of one data source's file: its labels and its `(column, values)` in order.
#[pyfunction]
#[allow(clippy::type_complexity)] // the frame crosses to Python as plain lists, which this tuple is
fn produce_weather_series(inputs_json: &str) -> PyResult<(Vec<String>, Vec<(String, Vec<f64>)>)> {
    let frame = hisim_weather_calculation::produce_weather_series_json(inputs_json).map_err(to_py_error)?;
    Ok((frame.labels, frame.columns))
}

/// The Python module.
#[pymodule]
fn hisim_rust_weather_calculation(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(produce_weather_series, module)?)?;
    Ok(())
}
