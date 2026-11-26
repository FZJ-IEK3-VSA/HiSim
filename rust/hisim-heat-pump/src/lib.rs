//! The PyO3 layer of the HiSim heat pump twin: the `Twin` class of `hisim_rust_heat_pump` over [`engine`].
//!
//! The class implements the twin contract of `hisim.rust_engine.twins`: built from a hand-over's JSON, stepped with
//! `simulate`, and saved, restored and snapshotted through `save_state`, `restore_state`, `get_state` and
//! `set_state`. A refusal of the step is a Python `ValueError` whose message starts with the Python exception
//! class's name and a colon, for example `ValueError: Unknown mode for Advanced HPLib On_Off.`

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;

pub mod engine;
pub mod handover;
pub mod hplib;
pub mod numbers;
pub mod refusal;

use engine::{HeatPumpTwin, Num};
use refusal::Refusal;

/// Turn a refusal of the step into the Python `ValueError` the contract asks for.
fn to_py_error(error: Refusal) -> PyErr {
    PyValueError::new_err(error.message)
}

/// A number as Python holds it: an `int` stays an `int`.
fn to_py_object(py: Python<'_>, value: Num) -> PyObject {
    match value {
        Num::Int(value) => value.into_pyobject(py).expect("an int is a Python object").into_any().unbind(),
        Num::Float(value) => value.into_pyobject(py).expect("a float is a Python object").into_any().unbind(),
    }
}

/// The Rust twin of `MoreAdvancedHeatPumpHPLib`'s step.
#[pyclass]
struct Twin {
    /// The component's step and state.
    twin: HeatPumpTwin,
}

#[pymethods]
impl Twin {
    /// Build the twin from a hand-over's JSON text.
    #[new]
    fn new(handover_json: &str) -> PyResult<Self> {
        let handover = handover::Handover::parse(handover_json).map_err(PyValueError::new_err)?;
        let twin = HeatPumpTwin::from_handover(&handover).map_err(to_py_error)?;
        Ok(Self { twin })
    }

    /// One `i_simulate`: the inputs in the hand-over's order in, the outputs in its order out.
    fn simulate(
        &mut self,
        timestep: i64,
        inputs: Vec<f64>,
        force_convergence: bool,
    ) -> PyResult<Vec<Option<f64>>> {
        self.twin
            .simulate(timestep, &inputs, force_convergence)
            .map_err(to_py_error)
    }

    /// `i_save_state`.
    fn save_state(&mut self) {
        self.twin.save_state();
    }

    /// `i_restore_state`.
    fn restore_state(&mut self) {
        self.twin.restore_state();
    }

    /// The state under the snapshot's dotted paths.
    fn get_state(&self, py: Python<'_>) -> PyResult<PyObject> {
        let dict = PyDict::new(py);
        for (path, value) in self.twin.get_state() {
            dict.set_item(path, to_py_object(py, value))?;
        }
        Ok(dict.into_any().unbind())
    }

    /// Set the state from a snapshot's dotted paths; paths the twin does not model are ignored.
    fn set_state(&mut self, state: &Bound<'_, PyDict>) -> PyResult<()> {
        let mut entries: Vec<(String, Num)> = Vec::with_capacity(state.len());
        for (key, value) in state.iter() {
            let path: String = key.extract()?;
            if value.is_none() {
                continue;
            }
            let number = if let Ok(integer) = value.extract::<i64>() {
                Num::Int(integer)
            } else if let Ok(float) = value.extract::<f64>() {
                Num::Float(float)
            } else {
                continue;
            };
            entries.push((path, number));
        }
        for (path, value) in entries {
            self.twin.set_state_entry(&path, value);
        }
        Ok(())
    }

    /// The input names, in the order `simulate` is called with.
    fn input_names(&self) -> Vec<String> {
        self.twin.input_names()
    }

    /// The output names, in the order `simulate` answers with.
    fn output_names(&self) -> Vec<String> {
        self.twin.output_names()
    }
}

/// The module `hisim_rust_heat_pump`: HiSim's hplib heat pump step, computed in Rust.
#[pymodule]
fn hisim_rust_heat_pump(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_class::<Twin>()?;
    Ok(())
}
