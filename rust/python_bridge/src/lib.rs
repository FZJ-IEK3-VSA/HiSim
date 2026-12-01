//! The PyO3 layer of every Rust twin: [`python_twin!`] turns a type implementing [`hisim_component::Component`] into the
//! Python module `hisim.rust_engine.twins` runs in mixed mode.
//!
//! The module holds one class, `Twin`, with the contract of `hisim.rust_engine.twins`: `Twin(handover_json)`,
//! `simulate(timestep, inputs, force_convergence) -> list[float | None]`, `save_state()`, `restore_state()`,
//! `get_state() -> dict` and `set_state(dict)`, and the post-processing methods `component_kpi_entries`, `get_cost_opex`
//! and the static `capital_cost_data`, whose results go to Python as JSON text (bead 4fhq.37.2). A [`hisim_component::Refusal`] becomes a Python `ValueError` whose message
//! starts with the Python exception class's name and a colon. Only the `python/` crates beside each component depend on this
//! one, so a twin's own crate cannot call into Python.

use hisim_component::{Refusal, StateValue};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyFloat, PyInt, PyString};

#[doc(hidden)]
pub use hisim_component;
#[doc(hidden)]
pub use hisim_postprocessing;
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

/// What a twin keeps of its hand-over for its post-processing methods: its runtime name, its realized configuration
/// and the run's simulation parameters, which a whole component's hand-over carries.
#[derive(Debug, Clone)]
pub struct TwinIdentity {
    /// `component_name`.
    pub component_name: String,
    /// The realized configuration, which capex writes into as Python's does.
    pub config: std::cell::RefCell<hisim_component::Fields>,
    /// The simulation parameters; `None` in a hand-over that is not a whole component's.
    pub simulation_parameters: Option<hisim_component::SimulationParameters>,
}

impl TwinIdentity {
    /// The identity a hand-over gives.
    #[must_use]
    pub fn of(handover: &hisim_component::Handover) -> Self {
        Self {
            component_name: handover.component_name.clone(),
            config: std::cell::RefCell::new(handover.config.clone()),
            simulation_parameters: handover.simulation_parameters.clone(),
        }
    }

    /// The simulation parameters.
    ///
    /// # Errors
    /// A `ValueError` for a hand-over that is not a whole component's.
    fn simulation_parameters(&self) -> PyResult<&hisim_component::SimulationParameters> {
        self.simulation_parameters.as_ref().ok_or_else(|| {
            PyValueError::new_err(format!(
                "ValueError: the hand-over of {} carries no simulation parameters; only a whole component reports \
                 KPIs.",
                self.component_name
            ))
        })
    }

    /// The run's results from the oracle's JSON text of `all_outputs` and its column-major float64 block.
    ///
    /// # Errors
    /// A `ValueError` for unreadable outputs or a block that does not hold `timesteps` values per output.
    pub fn results(
        &self,
        outputs_json: &str,
        columns: &[u8],
        timesteps: usize,
    ) -> PyResult<hisim_postprocessing::Results> {
        let outputs: Vec<hisim_postprocessing::OutputColumn> = serde_json::from_str(outputs_json)
            .map_err(|error| PyValueError::new_err(format!("ValueError: the outputs are not readable: {error}")))?;
        let seconds_per_timestep = self.simulation_parameters()?.seconds_per_timestep;
        hisim_postprocessing::Results::from_column_major_bytes(outputs, columns, timesteps, seconds_per_timestep)
            .map_err(to_py_error)
    }

    /// `Component.component_kpi_entries` of the twin over the run's results, as the JSON list of `KpiEntry.to_dict`.
    ///
    /// # Errors
    /// A `ValueError` naming the refusal's Python class for unreadable input or the component's refusal.
    pub fn component_kpi_entries_json<T: hisim_postprocessing::ComponentKpis>(
        &self,
        component: &T,
        source_json: &str,
        results: &hisim_postprocessing::Results,
    ) -> PyResult<String> {
        let source: hisim_postprocessing::KpiSource = serde_json::from_str(source_json)
            .map_err(|error| PyValueError::new_err(format!("ValueError: the KPI source is not readable: {error}")))?;
        let run = hisim_postprocessing::ComponentRun::new(
            &self.component_name,
            &self.config,
            self.simulation_parameters()?,
            results,
        );
        let entries = hisim_postprocessing::component_kpi_entries(component, &run, &source).map_err(to_py_error)?;
        serde_json::to_string(&entries).map_err(|error| PyValueError::new_err(format!("ValueError: {error}")))
    }

    /// `Component.get_cost_opex` of the twin over the run's results, as the JSON of `dataclasses.asdict`.
    ///
    /// # Errors
    /// A `ValueError` naming the refusal's Python class for the component's refusal.
    pub fn cost_opex_json<T: hisim_postprocessing::ComponentKpis>(
        &self,
        component: &T,
        results: &hisim_postprocessing::Results,
    ) -> PyResult<String> {
        let run = hisim_postprocessing::ComponentRun::new(
            &self.component_name,
            &self.config,
            self.simulation_parameters()?,
            results,
        );
        let opex = component.get_cost_opex(&run).map_err(to_py_error)?;
        serde_json::to_string(&opex).map_err(|error| PyValueError::new_err(format!("ValueError: {error}")))
    }

    /// `Component.capital_cost_data` of the twin type over its own configuration and parameters, as `asdict` JSON.
    ///
    /// # Errors
    /// A `ValueError` naming the refusal's Python class for the component's refusal.
    pub fn capital_cost_data_json<T: hisim_postprocessing::ComponentKpis>(&self) -> PyResult<String> {
        let capex =
            hisim_postprocessing::capital_cost_data::<T>(&mut self.config.borrow_mut(), self.simulation_parameters()?)
                .map_err(to_py_error)?;
        serde_json::to_string(&capex).map_err(|error| PyValueError::new_err(format!("ValueError: {error}")))
    }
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
            /// What the post-processing methods read of the hand-over.
            identity: hisim_python_bridge_glue::TwinIdentity,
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
                Ok(Self {
                    twin,
                    outputs: hisim_component_glue::Outputs::new(handover.output_names.len()),
                    identity: hisim_python_bridge_glue::TwinIdentity::of(&handover),
                })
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

            /// `component_kpi_entries`: the twin's KPI entries over the run's results (`all_outputs` as JSON, the
            /// results frame as one column-major float64 block), stamped with the component's `KpiSource` JSON.
            fn component_kpi_entries(
                &self,
                source_json: &str,
                outputs_json: &str,
                columns: &[u8],
                timesteps: usize,
            ) -> PyResult<String> {
                let results = self.identity.results(outputs_json, columns, timesteps)?;
                self.identity.component_kpi_entries_json(&self.twin, source_json, &results)
            }

            /// `get_cost_opex`: the twin's operational costs over the run's results, as `asdict` JSON.
            fn get_cost_opex(&self, outputs_json: &str, columns: &[u8], timesteps: usize) -> PyResult<String> {
                let results = self.identity.results(outputs_json, columns, timesteps)?;
                self.identity.cost_opex_json(&self.twin, &results)
            }

            /// `capital_cost_data`: the twin's capital costs from its own configuration and parameters, as `asdict`
            /// JSON.
            fn capital_cost_data(&self) -> PyResult<String> {
                self.identity.capital_cost_data_json::<$twin>()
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
