//! The Python module `hisim_rust_wiring`: a thin PyO3 wrapper over the plain functions of `hisim_wiring`.
//!
//! `tests/test_rust_wiring.py` calls it: `loop_plan(wired_system_json) -> plan_json` and
//! `evaluation_positions(kinds, sources) -> (positions, physics_cycles, l2_cycles)`; `tests/test_rust_wiring_plan.py`
//! calls `wiring_plan(constructed_system_json) -> plan_json`; `tests/test_rust_wiring_rules.py` calls
//! `wiring_findings(constructed_system_json) -> findings_json`; `tests/test_rust_realized_record.py` calls
//! `realized_record(record_text, parameters_text, path_roots_json) -> json`; `tests/rust_twins/test_configured_system.py`
//! calls `configured_system(file_text) -> json`. A refusal is a Python `ValueError` whose message starts with the
//! Python exception class's name and a colon.

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use hisim_component::Refusal;

/// Turn a refusal into the Python `ValueError` the contract asks for.
fn to_py_error(error: Refusal) -> PyErr {
    PyValueError::new_err(error.python_message())
}

/// The loop plan of a wired system (`tests.rust_references.wired_system`), both as JSON text.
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

/// The wires an energy-system file plans to, from its constructed system (`tests.rust_references.constructed_system`), both
/// as JSON text.
#[pyfunction]
fn wiring_plan(constructed_system_json: &str) -> PyResult<String> {
    hisim_wiring::wiring_plan_json(constructed_system_json).map_err(to_py_error)
}

/// What the wiring rules find in an energy-system file, from its constructed system
/// (`tests.rust_references.constructed_system`), both as JSON text.
#[pyfunction]
fn wiring_findings(constructed_system_json: &str) -> PyResult<String> {
    hisim_wiring::wiring_findings_json(constructed_system_json).map_err(to_py_error)
}

/// A realized record and its parameters (YAML text) read with the path roots (JSON) into the JSON of
/// `tests.rust_references.realized_record.realized_record_of`.
#[pyfunction]
fn realized_record(record_text: &str, parameters_text: &str, path_roots_json: &str) -> PyResult<String> {
    hisim_wiring::realized_record_json(record_text, parameters_text, path_roots_json).map_err(to_py_error)
}

/// An authored energy-system file (YAML text) configured into the JSON of
/// `tests.rust_references.configured_system.configured_json`: every entry's configuration before sizing.
#[pyfunction]
fn configured_system(file_text: &str) -> PyResult<String> {
    hisim_wiring::configured_system_json(file_text).map_err(to_py_error)
}

/// The Python module.
#[pymodule]
fn hisim_rust_wiring(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(loop_plan, module)?)?;
    module.add_function(wrap_pyfunction!(evaluation_positions, module)?)?;
    module.add_function(wrap_pyfunction!(wiring_plan, module)?)?;
    module.add_function(wrap_pyfunction!(wiring_findings, module)?)?;
    module.add_function(wrap_pyfunction!(realized_record, module)?)?;
    module.add_function(wrap_pyfunction!(configured_system, module)?)?;
    Ok(())
}
