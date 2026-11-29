//! The Python module `hisim_rust_wiring`: a thin PyO3 wrapper over the plain functions of `hisim_wiring`.
//!
//! `tests/test_rust_wiring.py` calls it: `loop_plan(wired_system_json) -> plan_json` and
//! `evaluation_positions(kinds, sources) -> (positions, physics_cycles, l2_cycles)`. A refusal is a Python
//! `ValueError` whose message starts with the Python exception class's name and a colon.

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use hisim_twin::Refusal;

/// Turn a refusal into the Python `ValueError` the contract asks for.
fn to_py_error(error: Refusal) -> PyErr {
    PyValueError::new_err(error.python_message())
}

/// The loop plan of a wired system (`hisim.rust_engine.wired_system`), both as JSON text.
#[pyfunction]
fn loop_plan(wired_system_json: &str) -> PyResult<String> {
    hisim_wiring::loop_plan_json(wired_system_json).map_err(to_py_error)
}

/// The evaluation order of components given by their kinds' class names and their sources' positions.
#[pyfunction]
#[allow(clippy::type_complexity)] // the Python tuple of the contract: positions, physics cycles, L2 cycles
fn evaluation_positions(
    kinds: Vec<String>,
    sources: Vec<Vec<usize>>,
) -> PyResult<(Vec<usize>, Vec<Vec<usize>>, Vec<Vec<usize>>)> {
    let order = hisim_wiring::evaluation_positions_of_kind_names(&kinds, &sources).map_err(to_py_error)?;
    Ok((order.positions, order.physics_cycles, order.l2_cycles))
}

/// The Python module.
#[pymodule]
fn hisim_rust_wiring(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(loop_plan, module)?)?;
    module.add_function(wrap_pyfunction!(evaluation_positions, module)?)?;
    Ok(())
}
