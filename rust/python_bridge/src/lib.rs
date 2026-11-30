//! The PyO3 layer of every Rust twin: [`python_twin!`] turns a type implementing [`hisim_component::Component`] into the
//! Python module `hisim.rust_engine.twins` runs in mixed mode.
//!
//! The module holds one class, `Twin`, with the contract of `hisim.rust_engine.twins`: `Twin(handover_json)`,
//! `simulate(timestep, inputs, force_convergence) -> list[float | None]`, `save_state()`, `restore_state()`,
//! `get_state() -> dict` and `set_state(dict)`. A [`hisim_component::Refusal`] becomes a Python `ValueError` whose message
//! starts with the Python exception class's name and a colon. Only the `python/` crates beside each component depend on this
//! one, so a twin's own crate cannot call into Python.

use hisim_component::{Refusal, StateValue};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyFloat, PyInt, PyString};

#[doc(hidden)]
pub use hisim_component;
#[doc(hidden)]
pub use pyo3;

/// The Python `ValueError` a refusal is raised as.
pub fn to_py_error(refusal: Refusal) -> PyErr {
    PyValueError::new_err(refusal.python_message())
}

/// The sim repository entries a component publishes (D20), as the JSON object text `hisim.rust_engine.twins` reads.
///
/// # Errors
/// A `ValueError` if an entry cannot be written as JSON, which a `serde_json::Value` always can.
pub fn published_json(entries: Vec<(String, serde_json::Value)>) -> PyResult<String> {
    let object: serde_json::Map<String, serde_json::Value> = entries.into_iter().collect();
    serde_json::to_string(&object).map_err(|error| PyValueError::new_err(format!("ValueError: {error}")))
}

/// `Component::declare` of a twin type over JSON texts: the realized configuration and the whole hand-over's
/// simulation parameters in, the declaration out (bead 4fhq.72).
///
/// # Errors
/// A `ValueError` naming the refusal's Python class for unreadable JSON or a component that refuses to declare.
pub fn declare_json<T: hisim_component::Component>(config_json: &str, parameters_json: &str) -> PyResult<String> {
    let config: hisim_component::Fields = serde_json::from_str(config_json)
        .map_err(|error| PyValueError::new_err(format!("ValueError: the configuration is not readable: {error}")))?;
    let parameters: hisim_component::SimulationParameters = serde_json::from_str(parameters_json).map_err(|error| {
        PyValueError::new_err(format!("ValueError: the simulation parameters are not readable: {error}"))
    })?;
    let declaration = T::declare(&config, &parameters).map_err(to_py_error)?;
    serde_json::to_string(&declaration).map_err(|error| PyValueError::new_err(format!("ValueError: {error}")))
}

/// `Declaration::feeds_from` over JSON texts: the default feeds a target declares from one participant.
///
/// # Errors
/// A `ValueError` if either declaration is not readable.
pub fn feeds_from_json(target_json: &str, source_json: &str, source_is_self: bool) -> PyResult<String> {
    let read = |text: &str| -> PyResult<hisim_component::Declaration> {
        serde_json::from_str(text)
            .map_err(|error| PyValueError::new_err(format!("ValueError: the declaration is not readable: {error}")))
    };
    let feeds = read(target_json)?.feeds_from(&read(source_json)?, source_is_self);
    serde_json::to_string(&feeds).map_err(|error| PyValueError::new_err(format!("ValueError: {error}")))
}

/// The state entries as a Python dict, each value in its Python kind (an int stays an int).
///
/// # Errors
/// A Python error if a value cannot be set in the dict.
pub fn state_dict<'py>(py: Python<'py>, entries: Vec<(String, StateValue)>) -> PyResult<Bound<'py, PyDict>> {
    let dict = PyDict::new(py);
    for (path, value) in entries {
        match value {
            StateValue::Bool(flag) => dict.set_item(path, flag)?,
            StateValue::Int(number) => dict.set_item(path, number)?,
            StateValue::Float(number) => dict.set_item(path, number)?,
            StateValue::Str(text) => dict.set_item(path, text)?,
        }
    }
    Ok(dict)
}

/// A Python value of a state dict as a state value; `None` for a value that is no bool, int, float or str (Python's
/// `None`), which the twin then leaves alone.
///
/// A `bool` is checked before an `int`, since Python's `bool` is a subclass of `int`. A str enum's member is a `str`,
/// so it arrives as its value (`"heating"`).
///
/// # Errors
/// A Python error if an int does not fit 64 bits.
pub fn state_value(value: &Bound<'_, PyAny>) -> PyResult<Option<StateValue>> {
    if value.is_instance_of::<PyBool>() {
        return Ok(Some(StateValue::Bool(value.extract()?)));
    }
    if value.is_instance_of::<PyInt>() {
        return Ok(Some(StateValue::Int(value.extract()?)));
    }
    if value.is_instance_of::<PyFloat>() {
        return Ok(Some(StateValue::Float(value.extract()?)));
    }
    if value.is_instance_of::<PyString>() {
        return Ok(Some(StateValue::Str(value.extract()?)));
    }
    Ok(None)
}

/// Make a twin type a Python extension module: `python_twin!(HeatPumpTwin, hisim_rust_heat_pump);`.
///
/// The crate calling it depends on `pyo3` (for the attribute macros) and `hisim-python-bridge`, and is built with maturin
/// into a module of the given name, the one `hisim.rust_engine.twins.TWINS` registers.
#[macro_export]
macro_rules! python_twin {
    ($twin:ty, $module:ident) => {
        use $crate::pyo3::prelude::*;
        // pyo3's attribute macros do not accept `$crate` in the items they expand, so the paths get local names.
        use $crate as hisim_python_bridge_glue;
        use $crate::hisim_component as hisim_component_glue;

        /// The twin contract of `hisim.rust_engine.twins` over the plain Rust twin.
        #[pyclass(name = "Twin", unsendable)]
        struct PythonTwin {
            /// The plain Rust twin.
            twin: $twin,
            /// The outputs of the last call, reused so that a call allocates nothing.
            outputs: hisim_component_glue::Outputs,
        }

        #[pymethods]
        impl PythonTwin {
            /// Build the twin from a hand-over's JSON text.
            #[new]
            fn new(handover_json: &str) -> PyResult<Self> {
                let handover = hisim_component_glue::Handover::parse(handover_json)
                    .map_err(hisim_python_bridge_glue::to_py_error)?;
                let twin = <$twin as hisim_component_glue::Component>::from_handover(&handover)
                    .map_err(hisim_python_bridge_glue::to_py_error)?;
                Ok(Self { twin, outputs: hisim_component_glue::Outputs::new(handover.output_names.len()) })
            }

            /// `Component::declare`: what the component declares, from its realized configuration and the simulation
            /// parameters, as JSON (bead 4fhq.72).
            #[staticmethod]
            fn declare(config_json: &str, parameters_json: &str) -> PyResult<String> {
                hisim_python_bridge_glue::declare_json::<$twin>(config_json, parameters_json)
            }

            /// One `i_simulate`: the inputs in the hand-over's order in, the outputs in its order out, `None` where unset.
            fn simulate(
                &mut self,
                timestep: i64,
                inputs: Vec<f64>,
                force_convergence: bool,
            ) -> PyResult<Vec<Option<f64>>> {
                self.outputs.clear();
                let step = hisim_component_glue::Step { timestep, force_convergence };
                <$twin as hisim_component_glue::Component>::simulate(&mut self.twin, step, &inputs, &mut self.outputs)
                    .map_err(hisim_python_bridge_glue::to_py_error)?;
                Ok(self.outputs.values().to_vec())
            }

            /// `i_save_state`.
            fn save_state(&mut self) {
                <$twin as hisim_component_glue::Component>::save_state(&mut self.twin);
            }

            /// `i_restore_state`.
            fn restore_state(&mut self) {
                <$twin as hisim_component_glue::Component>::restore_state(&mut self.twin);
            }

            /// The state under the snapshot's dotted paths.
            fn get_state<'py>(
                &self,
                py: Python<'py>,
            ) -> PyResult<Bound<'py, hisim_python_bridge_glue::pyo3::types::PyDict>> {
                hisim_python_bridge_glue::state_dict(
                    py,
                    <$twin as hisim_component_glue::Component>::get_state(&self.twin),
                )
            }

            /// The sim repository entries the component publishes (D20), as JSON object text.
            fn published(&self) -> PyResult<String> {
                hisim_python_bridge_glue::published_json(<$twin as hisim_component_glue::Component>::published(
                    &self.twin,
                ))
            }

            /// Set the state from a snapshot's dotted paths; paths and values the twin does not model are ignored.
            fn set_state(&mut self, state: &Bound<'_, hisim_python_bridge_glue::pyo3::types::PyDict>) -> PyResult<()> {
                for (key, value) in state.iter() {
                    let path: String = key.extract()?;
                    if let Some(value) = hisim_python_bridge_glue::state_value(&value)? {
                        <$twin as hisim_component_glue::Component>::set_state(&mut self.twin, &path, &value)
                            .map_err(hisim_python_bridge_glue::to_py_error)?;
                    }
                }
                Ok(())
            }
        }

        /// `Declaration::feeds_from` over JSON texts, the same in every twin module (bead 4fhq.72).
        #[pyfunction]
        fn feeds_from(target_json: &str, source_json: &str, source_is_self: bool) -> PyResult<String> {
            hisim_python_bridge_glue::feeds_from_json(target_json, source_json, source_is_self)
        }

        /// The Python module of the twin.
        #[pymodule]
        fn $module(module: &Bound<'_, PyModule>) -> PyResult<()> {
            module.add_class::<PythonTwin>()?;
            module.add_function(wrap_pyfunction!(feeds_from, module)?)?;
            Ok(())
        }
    };
}
