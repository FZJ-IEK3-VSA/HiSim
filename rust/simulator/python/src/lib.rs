//! The Python module `hisim_rust_engine`: `native_twins()`, `Loop(plan_json, components, hooks).run()`, `sized_system(...)`
//! over the plain-Rust sizing kernel, the run of a realized record without Python, `plan_of_record(...)` and
//! `run_plan(plan_json)` (bead 4fhq.73), the plan of an authored file `plan_of_authored(...)` (bead 4fhq.38), the column
//! reductions, KPI helpers and a building's general KPIs the post-processing computes with, which
//! `tests/test_rust_kpi_helpers.py` and `tests/rust_twins/test_general_kpis.py` check against numpy, pandas and Python
//! (bead 4fhq.37), the two cost tables of a run without Python (bead 4fhq.37.5), the cost and emission entries a
//! building reads from those tables (bead 4fhq.37.9), and a run's whole `all_kpis.json` text (bead 4fhq.37.6).
//!
//! The plain Rust loop in [`hisim_engine`] does the fixed-point iteration. Here the callback components and hooks
//! are Python objects. Their methods and each callback's `values` list are bound once, when the loop is built; every
//! pass writes the precomputed gathered slots with `PyList` set-item and reads the output slots back as `f64`. The
//! GIL is held for the whole run, and a Python exception travels back through the loop as the same `PyErr`.
//! `all_kpis_of_record` and `all_kpis_of_authored` are the whole pure Rust path beside `plan_of_record` and `run_plan`:
//! (configure and size an authored file,) plan, run, post-process and answer the text of `all_kpis.json` (bead
//! 4fhq.38).

use hisim_config::sizing_bridge::{failure_json, sized_system_json};
use hisim_config::RunPaths;
use hisim_engine::{
    parse_plan, CallbackComponent, Loop as EngineLoop, LoopError, LoopHooks, Progress, Step, TwinRegistry,
};
use hisim_postprocessing::cost_and_emission_computation::opex_and_capex_cost_calculation::{
    capex_calculation as rust_capex_calculation, opex_calculation as rust_opex_calculation, CostTable, TableInputs,
};
use hisim_postprocessing::{CapexCostDataClass, OpexCostDataClass};
use hisim_python_bridge::to_py_error;
use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyList, PyModule};

/// A callback component's bound methods and value list, with the slots it reads and writes.
struct PythonCallback {
    /// The component's own `values` list, shared with its value store.
    values: Py<PyList>,
    /// Its bound `save_state` method.
    save_state: Py<PyAny>,
    /// Its bound `restore_state` method.
    restore_state: Py<PyAny>,
    /// Its bound `simulate` method.
    simulate: Py<PyAny>,
    /// Connected input sources and own output slots, ascending and without repeats.
    gathered_slots: Vec<usize>,
    /// The component's output slots, in the order it declares them.
    output_slots: Vec<usize>,
}

impl PythonCallback {
    /// Bind a component's methods and value list once, before any pass runs.
    ///
    /// # Errors
    /// A `ValueError` if its `values` is not a list long enough for the plan, or a method is missing.
    fn new(
        component: &Bound<'_, PyAny>,
        number_of_values: usize,
        gathered_slots: Vec<usize>,
        output_slots: Vec<usize>,
    ) -> PyResult<Self> {
        let raw_values = component
            .getattr("values")
            .map_err(|error| value_error("A callback component has no values list", error))?;
        let values = raw_values
            .downcast_into::<PyList>()
            .map_err(|error| value_error("A callback component's values must be a list", error.into()))?;
        if values.len() < number_of_values {
            return Err(PyValueError::new_err(format!(
                "A callback component's values list has {} entries, the plan has {number_of_values} values.",
                values.len()
            )));
        }
        Ok(Self {
            values: values.unbind(),
            save_state: bound_method(component, "callback component", "save_state")?,
            restore_state: bound_method(component, "callback component", "restore_state")?,
            simulate: bound_method(component, "callback component", "simulate")?,
            gathered_slots,
            output_slots,
        })
    }
}

impl<'py> CallbackComponent<Python<'py>, PyErr> for PythonCallback {
    fn gather(&mut self, context: &Python<'py>, values: &[f64]) -> Result<(), PyErr> {
        let own = self.values.bind(*context);
        for &slot in &self.gathered_slots {
            own.set_item(slot, values[slot])?;
        }
        Ok(())
    }

    fn restore_state(&mut self, context: &Python<'py>) -> Result<(), PyErr> {
        self.restore_state.call0(*context)?;
        Ok(())
    }

    fn simulate(&mut self, context: &Python<'py>, step: Step) -> Result<(), PyErr> {
        self.simulate.call1(*context, (step.timestep, step.force_convergence))?;
        Ok(())
    }

    fn scatter(&mut self, context: &Python<'py>, values: &mut [f64]) -> Result<(), PyErr> {
        let own = self.values.bind(*context);
        for &slot in &self.output_slots {
            values[slot] = own.get_item(slot)?.extract::<f64>()?;
        }
        Ok(())
    }

    fn save_state(&mut self, context: &Python<'py>) -> Result<(), PyErr> {
        self.save_state.call0(*context)?;
        Ok(())
    }
}

/// The simulator's hooks, with their bound methods.
struct PythonHooks {
    /// Its bound `progress` method.
    progress: Py<PyAny>,
    /// Its bound `pass_limit` method.
    pass_limit: Py<PyAny>,
    /// Its bound `doublecheck` method.
    doublecheck: Py<PyAny>,
}

impl PythonHooks {
    /// Bind the three hook methods once, before any pass runs.
    ///
    /// # Errors
    /// A `ValueError` if the hooks object lacks one of the methods.
    fn new(hooks: &Bound<'_, PyAny>) -> PyResult<Self> {
        Ok(Self {
            progress: bound_method(hooks, "hooks", "progress")?,
            pass_limit: bound_method(hooks, "hooks", "pass_limit")?,
            doublecheck: bound_method(hooks, "hooks", "doublecheck")?,
        })
    }
}

impl<'py> LoopHooks<Python<'py>, PyErr> for PythonHooks {
    fn check_signals(&mut self, context: &Python<'py>, _timestep: i64) -> Result<(), PyErr> {
        (*context).check_signals()
    }

    fn pass_limit(
        &mut self,
        context: &Python<'py>,
        timestep: i64,
        current: &[f64],
        previous: &[f64],
    ) -> Result<(), PyErr> {
        let py = *context;
        let current_list = float_list(py, current)?;
        let previous_list = float_list(py, previous)?;
        self.pass_limit.call1(py, (timestep, current_list, previous_list))?;
        Ok(())
    }

    fn doublecheck(&mut self, context: &Python<'py>, timestep: i64, row: &[f64]) -> Result<(), PyErr> {
        let py = *context;
        let row_list = float_list(py, row)?;
        self.doublecheck.call1(py, (timestep, row_list))?;
        Ok(())
    }

    fn progress(&mut self, context: &Python<'py>, progress: Progress) -> Result<(), PyErr> {
        self.progress
            .call1(*context, (progress.step, progress.passes, progress.last_step, progress.force_convergence))?;
        Ok(())
    }
}

/// A fresh Python list of floats, so a hook cannot change the loop's own values.
///
/// # Errors
/// A Python error if a float cannot be converted.
fn float_list<'py>(py: Python<'py>, values: &[f64]) -> PyResult<Bound<'py, PyList>> {
    PyList::new(py, values.iter().copied())
}

/// A bound Python method, looked up once at construction.
///
/// # Errors
/// A `ValueError` naming the owner and the method when the object does not have it.
fn bound_method(object: &Bound<'_, PyAny>, owner: &str, name: &str) -> PyResult<Py<PyAny>> {
    object
        .getattr(name)
        .map(|method| method.unbind())
        .map_err(|error| value_error(&format!("The {owner} has no {name} method"), error))
}

/// A construction error as a Python `ValueError`, with the original error's message.
fn value_error(context: &str, error: PyErr) -> PyErr {
    PyValueError::new_err(format!("{context}: {error}"))
}

/// A loop error as a Python error: callback, hook and signal errors are passed through unchanged.
fn loop_error(error: LoopError<PyErr>) -> PyErr {
    match error {
        LoopError::Refusal(refusal) => to_py_error(refusal),
        LoopError::Callback(error) | LoopError::Hook(error) | LoopError::Signal(error) => error,
        LoopError::PassLimitReturned(timestep) => {
            PyRuntimeError::new_err(format!("hooks.pass_limit returned at time step {timestep} instead of raising."))
        }
    }
}

/// `Loop(plan_json, components, hooks)`: the engine's contract over the plain Rust loop.
#[pyclass(name = "Loop", unsendable)]
struct PyLoop {
    /// The loop, with its Python callbacks and hooks.
    engine: EngineLoop<PythonCallback, PythonHooks>,
}

#[pymethods]
impl PyLoop {
    /// Build the loop from a plan's JSON, one optional callback per component and the hooks object.
    ///
    /// # Errors
    /// A `ValueError` for an invalid plan, a callback list that does not fit it, an unknown twin, or a twin's
    /// refusal; a Python object without the methods or value list the contract asks for is refused as well.
    #[new]
    fn new(plan_json: &str, components: &Bound<'_, PyAny>, hooks: &Bound<'_, PyAny>) -> PyResult<Self> {
        let py = components.py();
        let plan = parse_plan(plan_json).map_err(to_py_error)?;
        let components: Vec<Option<Py<PyAny>>> = components
            .extract()
            .map_err(|error| value_error("The components must be a sequence of callbacks or None", error))?;
        if components.len() != plan.components.len() {
            return Err(PyValueError::new_err(format!(
                "The plan has {} components, the loop was given {}.",
                plan.components.len(),
                components.len()
            )));
        }
        let gathered = plan.gathered_slots();
        let mut callbacks = Vec::with_capacity(components.len());
        for (position, (entry, component)) in plan.components.iter().zip(components).enumerate() {
            let callback = match (entry.native.is_some(), component) {
                (false, Some(object)) => Some(PythonCallback::new(
                    object.bind(py),
                    plan.number_of_values,
                    gathered[position].clone(),
                    entry.output_slots.clone(),
                )?),
                (true, None) => None,
                _ => {
                    return Err(PyValueError::new_err(format!(
                        "The component {} must be given as a callback exactly when the plan does not run it natively.",
                        entry.name
                    )))
                }
            };
            callbacks.push(callback);
        }
        let engine = EngineLoop::new(plan, callbacks, PythonHooks::new(hooks)?).map_err(to_py_error)?;
        Ok(Self { engine })
    }

    /// Run every time step; return the rows as one `bytes` object and the pass counts as a list of ints.
    ///
    /// # Errors
    /// A callback's, hook's or signal's own Python exception, or a native twin's refusal as a `ValueError`.
    fn run(&mut self, py: Python<'_>) -> PyResult<(Py<PyBytes>, Py<PyList>)> {
        let output = self.engine.run(&py).map_err(loop_error)?;
        let data = PyBytes::new(py, &output.data).unbind();
        let pass_counts = PyList::new(py, output.pass_counts)?.unbind();
        Ok((data, pass_counts))
    }
}

/// The names of the twins this engine runs natively.
#[pyfunction]
fn native_twins() -> Vec<&'static str> {
    hisim_engine::native_twins()
}

/// `realized_record_text(file_text, path_roots_json, version)`: the record Python writes for an authored file.
///
/// The authored file is configured and sized in Rust; `path_roots_json` holds the `${var}` roots and `version` names
/// the version in the record's header and metadata. A refusal is the reader's, binder's, configurator's, kernel's or
/// writer's Python exception class and message.
#[pyfunction]
fn realized_record_text(file_text: &str, path_roots_json: &str, version: &str) -> PyResult<String> {
    hisim_executor::realized_record_text(file_text, path_roots_json, version).map_err(to_py_error)
}

/// `realized_parameters_text(parameters_text)`: the `realized.simulation.yaml` Python writes for a parameters file.
///
/// A refusal is `SimulationParametersReader`'s Python exception class and message.
#[pyfunction]
fn realized_parameters_text(parameters_text: &str) -> PyResult<String> {
    hisim_executor::realized_parameters_text(parameters_text).map_err(to_py_error)
}

/// `sized_system(configured_json, sources_json)`: size a configured energy system with the plain-Rust kernel.
///
/// The answer is `{"entries": [{"name", "config"}, ...], "lookups": [...], "failure": null}`, or an empty
/// entries list and `"<class>: <message>"` where Python's kernel would have failed.
#[pyfunction]
fn sized_system(configured_json: &str, sources_json: &str) -> String {
    let paths = match RunPaths::discover() {
        Ok(paths) => paths,
        Err(error) => return failure_json(&error),
    };
    let registry = TwinRegistry::standard();
    sized_system_json(configured_json, sources_json, &paths, &registry)
}

/// `hisim_executor::plan_of_record`: the loop plan of a realized record with every component native, as JSON text.
///
/// `cache_directories` and `inputs_directory` are the machine's (`simulation_parameters_of`); `declarations_json` maps
/// a component's name in the file to a declaration used only where its Rust type does not declare yet.
#[pyfunction]
fn plan_of_record(
    record_text: &str,
    parameters_text: &str,
    path_roots_json: &str,
    cache_directories: Vec<String>,
    inputs_directory: String,
    declarations_json: &str,
) -> PyResult<String> {
    let declared_elsewhere: std::collections::BTreeMap<String, hisim_component::Declaration> =
        serde_json::from_str(declarations_json)
            .map_err(|error| PyValueError::new_err(format!("The declarations are not readable: {error}.")))?;
    let machine = hisim_executor::Machine { cache_directories, inputs_directory };
    let plan =
        hisim_executor::plan_of_record(record_text, parameters_text, path_roots_json, &machine, &declared_elsewhere)
            .map_err(to_py_error)?;
    Ok(plan.to_string())
}

/// `hisim_executor::plan_of_authored`: configure, size and plan an authored file with every component native.
///
/// `parameters_text` is the run's simulation parameters, `path_roots_json` the `${var}` roots, and the last two
/// arguments the machine's cache and inputs directories. No declarations are handed in: every component declares in
/// Rust from its sized configuration. A refusal is a `ValueError("<Python class>: <message>")`.
#[pyfunction]
fn plan_of_authored(
    file_text: &str,
    parameters_text: &str,
    path_roots_json: &str,
    cache_directories: Vec<String>,
    inputs_directory: &str,
) -> PyResult<String> {
    let machine = hisim_executor::Machine { cache_directories, inputs_directory: String::from(inputs_directory) };
    let plan =
        hisim_executor::plan_of_authored(file_text, parameters_text, path_roots_json, &machine).map_err(to_py_error)?;
    Ok(plan.to_string())
}

/// `hisim_executor::run_plan`: run a plan of native components; the rows as native-endian `f64` bytes and the pass
/// counts, as `Loop.run` gives them.
#[pyfunction]
fn run_plan(py: Python<'_>, plan_json: &str) -> PyResult<(Py<PyBytes>, Py<PyList>)> {
    let plan: serde_json::Value = serde_json::from_str(plan_json)
        .map_err(|error| PyValueError::new_err(format!("The plan is not JSON: {error}.")))?;
    let output = hisim_executor::run_plan(&plan).map_err(to_py_error)?;
    Ok((PyBytes::new(py, &output.data).unbind(), PyList::new(py, output.pass_counts)?.unbind()))
}

/// `hisim_executor::all_kpis_of_record`: plan, run and post-process a realized record with every component native.
///
/// Every component declares in Rust; no declaration is handed in. The answer is the text of `all_kpis.json`, or an
/// empty text when the run's options do not write the file. A refusal is this module's `ValueError` with the Python
/// exception class and message, as `plan_of_record` and `run_plan` raise it.
///
/// # Errors
/// A `ValueError` for the planning, run, results, a component's KPI or cost, a cost table, the KPI generator or the
/// file writer's refusal.
#[pyfunction]
fn all_kpis_of_record(
    record_text: &str,
    parameters_text: &str,
    path_roots_json: &str,
    cache_directories: Vec<String>,
    inputs_directory: &str,
) -> PyResult<String> {
    let machine = hisim_executor::Machine { cache_directories, inputs_directory: inputs_directory.to_owned() };
    hisim_executor::all_kpis_of_record(record_text, parameters_text, path_roots_json, &machine).map_err(to_py_error)
}

/// `hisim_executor::all_kpis_of_authored`: the run without Python from the two files a user writes — configure, size,
/// plan, run and post-process an authored file with every component native; the text of `all_kpis.json`.
///
/// # Errors
/// A `ValueError` for the reader's, configurator's, sizing kernel's or planner's refusal, or the run's and
/// post-processing's as `all_kpis_of_record` raises them.
#[pyfunction]
fn all_kpis_of_authored(
    file_text: &str,
    parameters_text: &str,
    path_roots_json: &str,
    cache_directories: Vec<String>,
    inputs_directory: &str,
) -> PyResult<String> {
    let machine = hisim_executor::Machine { cache_directories, inputs_directory: inputs_directory.to_owned() };
    hisim_executor::all_kpis_of_authored(file_text, parameters_text, path_roots_json, &machine).map_err(to_py_error)
}

/// numpy's and pandas' reductions of one column (`hisim_component::numpy_reductions`):
/// `[np.sum, np.mean, Series.sum, Series.mean, Series.max, Series.min]`.
#[pyfunction]
fn column_reductions(values: Vec<f64>) -> [f64; 6] {
    use hisim_component::numpy_reductions as reductions;
    [
        reductions::sum(&values),
        reductions::mean(&values),
        reductions::nansum(&values),
        reductions::nanmean(&values),
        reductions::nanmax(&values),
        reductions::nanmin(&values),
    ]
}

/// `KpiHelperClass.compute_mean_max_min_values`: `(np.mean, np.max, np.min)`, numpy's `ValueError` for no values.
#[pyfunction]
fn compute_mean_max_min_values(values: Vec<f64>) -> PyResult<(f64, f64, f64)> {
    hisim_postprocessing::KpiHelperClass::compute_mean_max_min_values(&values).map_err(to_py_error)
}

/// `KpiHelperClass.compute_total_energy_from_power_timeseries`: the energy in kWh of a power series in W.
#[pyfunction]
fn compute_total_energy_from_power_timeseries(values: Vec<f64>, time_resolution_in_seconds: f64) -> f64 {
    hisim_postprocessing::KpiHelperClass::compute_total_energy_from_power_timeseries(
        &values,
        time_resolution_in_seconds,
    )
}

/// Python's builtin `sum` of floats (`hisim_component::numbers::py_sum`), left to right from the int 0.
#[pyfunction]
fn builtin_sum(values: Vec<f64>) -> f64 {
    hisim_component::numbers::py_sum(&values)
}

/// `EmissionFactorsAndCostsForFuelsConfig.get_values_for_year`, as the JSON of `dataclasses.asdict`.
#[pyfunction]
fn fuel_factors_for_year(year: i64, country: &str) -> PyResult<String> {
    let factors = hisim_configuration::EmissionFactorsAndCostsForFuelsConfig::get_values_for_year(year, country)
        .map_err(to_py_error)?;
    serde_json::to_string(&factors).map_err(|error| PyValueError::new_err(format!("ValueError: {error}")))
}

/// `CapexComputationHelperFunctions.compute_capex_costs_and_emissions` over JSON texts: the simulation parameters
/// (`hisim.rust_engine.twins.simulation_parameters_of`), the component type and unit by member name, the size, the
/// configuration's capex fields and the KPI tag by member name; the result as `asdict` JSON, members as values.
#[pyfunction]
#[pyo3(signature = (parameters_json, component_type, unit, size_of_energy_system, config_json, kpi_tag=None))]
fn compute_capex_costs_and_emissions(
    parameters_json: &str,
    component_type: &str,
    unit: &str,
    size_of_energy_system: f64,
    config_json: &str,
    kpi_tag: Option<&str>,
) -> PyResult<String> {
    use hisim_component::loadtypes::{ComponentType, Units};
    use hisim_component::WireEnum;
    let unreadable = |what: &str| PyValueError::new_err(format!("ValueError: {what} is not readable"));
    let parameters: hisim_component::SimulationParameters =
        serde_json::from_str(parameters_json).map_err(|_| unreadable("the simulation parameters"))?;
    let config: hisim_component::Fields =
        serde_json::from_str(config_json).map_err(|_| unreadable("the configuration"))?;
    let component_type = ComponentType::from_wire(component_type).ok_or_else(|| unreadable(component_type))?;
    let unit = Units::from_wire(unit).ok_or_else(|| unreadable(unit))?;
    let kpi_tag = kpi_tag
        .map(|tag| hisim_postprocessing::KpiTagEnumClass::from_wire(tag).ok_or_else(|| unreadable(tag)))
        .transpose()?;
    let capex = hisim_postprocessing::CapexComputationHelperFunctions::compute_capex_costs_and_emissions(
        &parameters,
        component_type,
        unit,
        size_of_energy_system,
        &config,
        kpi_tag,
    )
    .map_err(to_py_error)?;
    serde_json::to_string(&capex).map_err(|error| PyValueError::new_err(format!("ValueError: {error}")))
}

/// A cost table as the oracle's `rows` JSON: the headline first, a missing cell `null`, an empty row `[]`.
fn table_rows_json(table: &CostTable) -> PyResult<String> {
    serde_json::to_string(table).map_err(|error| PyValueError::new_err(format!("ValueError: {error}")))
}

/// The oracle's `inputs_json` of one table call, or Python's `ValueError` for text that is not readable.
fn table_inputs<C: serde::de::DeserializeOwned>(inputs_json: &str) -> PyResult<TableInputs<C>> {
    serde_json::from_str(inputs_json)
        .map_err(|error| PyValueError::new_err(format!("ValueError: the table inputs are not readable: {error}")))
}

/// `opex_and_capex_cost_calculation.opex_calculation` over the oracle's inputs: `(rows_json, csv_text)`.
///
/// # Errors
/// A `ValueError` for unreadable inputs or a refusal of the table calculation, as `to_py_error` writes it.
#[pyfunction]
fn opex_calculation(inputs_json: &str) -> PyResult<(String, String)> {
    let inputs: TableInputs<OpexCostDataClass> = table_inputs(inputs_json)?;
    let table =
        rust_opex_calculation(&inputs.components, inputs.multiple_buildings, &inputs.buildings).map_err(to_py_error)?;
    Ok((table_rows_json(&table)?, table.to_csv()))
}

/// `opex_and_capex_cost_calculation.capex_calculation` over the oracle's inputs: `(rows_json, csv_text)`.
///
/// # Errors
/// A `ValueError` for unreadable inputs or a refusal of the table calculation, as `to_py_error` writes it.
#[pyfunction]
fn capex_calculation(inputs_json: &str) -> PyResult<(String, String)> {
    let inputs: TableInputs<CapexCostDataClass> = table_inputs(inputs_json)?;
    let table = rust_capex_calculation(&inputs.components, inputs.multiple_buildings, &inputs.buildings)
        .map_err(to_py_error)?;
    Ok((table_rows_json(&table)?, table.to_csv()))
}

/// `KpiGenerator.create_kpi_collection`'s general part: the entries one building's KPIs add before the cost tables.
///
/// `outputs_json` and `columns` are the run's `all_outputs` and its column-major float64 results frame; `prior_json`
/// is that building's ordered `[[key, KpiEntry.to_dict()], ...]` collection when its turn began. The answer is the
/// added `[[key, entry], ...]` pairs in Python's order, a NaN written as `null`.
///
/// # Errors
/// A `ValueError` naming the Python class of a refusal from the results, an unconvertible unit, an unbalanced battery
/// or a rate beyond 100 %, and for input JSON that cannot be read.
#[pyfunction]
fn general_kpi_entries(
    outputs_json: &str,
    columns: &[u8],
    timesteps: usize,
    seconds_per_timestep: i64,
    building: &str,
    prior_json: &str,
) -> PyResult<String> {
    let outputs: Vec<hisim_postprocessing::OutputColumn> = serde_json::from_str(outputs_json)
        .map_err(|error| PyValueError::new_err(format!("ValueError: the outputs are not readable: {error}")))?;
    let results =
        hisim_postprocessing::Results::from_column_major_bytes(outputs, columns, timesteps, seconds_per_timestep)
            .map_err(to_py_error)?;
    let prior: Vec<(String, hisim_postprocessing::KpiEntry)> = serde_json::from_str(prior_json).map_err(|error| {
        PyValueError::new_err(format!("ValueError: the prior KPI entries are not readable: {error}"))
    })?;
    let mut preparation = hisim_postprocessing::KpiPreparation::new(prior, seconds_per_timestep);
    preparation.create_kpi_collection(&results, building).map_err(to_py_error)?;
    serde_json::to_string(&preparation.added_entries())
        .map_err(|error| PyValueError::new_err(format!("ValueError: {error}")))
}

/// `seconds_per_timestep` of a `KpiPreparation` built for the cost part only, which reads no power series.
const COST_KPI_TIMESTEP_UNUSED: i64 = 0;

/// `KpiGenerator.create_kpi_collection`'s cost part: the 28 cost and emission entries one building adds.
///
/// `collection_json` is that building's ordered `[[key, KpiEntry.to_dict()], ...]` collection when the method began.
/// Each `*_inputs_json` is the `TableInputs` the table function read, or `None` where its CSV file did not exist;
/// the tables are rebuilt with `opex_calculation` / `capex_calculation` and read back as `pd.read_csv` reads the
/// text `CostTable::to_csv` writes. The answer is the added `[[key, entry], ...]` pairs in Python's order, a NaN or
/// `None` written as `null`.
///
/// # Errors
/// A `ValueError` naming the Python class of a refusal, as `to_py_error` writes it, for an unreadable collection or
/// table input, a missing key, row or column, and a value that is no number.
#[pyfunction]
#[pyo3(signature = (collection_json, building, multiple_buildings, opex_inputs_json=None, capex_inputs_json=None))]
fn cost_kpi_entries(
    collection_json: &str,
    building: &str,
    multiple_buildings: bool,
    opex_inputs_json: Option<&str>,
    capex_inputs_json: Option<&str>,
) -> PyResult<String> {
    let collection: Vec<(String, hisim_postprocessing::KpiEntry)> =
        serde_json::from_str(collection_json).map_err(|error| {
            PyValueError::new_err(format!("ValueError: the prior KPI entries are not readable: {error}"))
        })?;
    let opex_table = opex_inputs_json
        .map(|json| -> PyResult<CostTable> {
            let inputs: TableInputs<OpexCostDataClass> = table_inputs(json)?;
            rust_opex_calculation(&inputs.components, inputs.multiple_buildings, &inputs.buildings).map_err(to_py_error)
        })
        .transpose()?;
    let capex_table = capex_inputs_json
        .map(|json| -> PyResult<CostTable> {
            let inputs: TableInputs<CapexCostDataClass> = table_inputs(json)?;
            rust_capex_calculation(&inputs.components, inputs.multiple_buildings, &inputs.buildings)
                .map_err(to_py_error)
        })
        .transpose()?;
    let mut preparation = hisim_postprocessing::KpiPreparation::new(collection, COST_KPI_TIMESTEP_UNUSED);
    preparation
        .read_opex_and_capex_costs_from_results(building, multiple_buildings, opex_table.as_ref(), capex_table.as_ref())
        .map_err(to_py_error)?;
    serde_json::to_string(&preparation.added_entries())
        .map_err(|error| PyValueError::new_err(format!("ValueError: {error}")))
}

/// `KpiGenerator` and `write_kpis_to_json_file`: the text of a run's `all_kpis.json`.
///
/// `components_json` is every component of the run in the simulator's order, with its building label and the entries
/// `component_kpi_entries` answered; `outputs_json`, `columns`, `timesteps` and `seconds_per_timestep` are the run's
/// outputs and results frame; `buildings_json` is `building_objects_in_district_list`; each `*_inputs_json` is the
/// table inputs of the cost CSV that existed, or `None` where its file was not written. The two tables are rebuilt
/// with `opex_calculation` / `capex_calculation` before the generator reads them.
///
/// # Errors
/// A `ValueError` naming the Python class of a refusal, as `to_py_error` writes it, and for unreadable input JSON.
#[pyfunction]
#[pyo3(signature = (components_json, outputs_json, columns, timesteps, seconds_per_timestep, buildings_json, multiple_buildings, opex_inputs_json=None, capex_inputs_json=None))]
#[allow(clippy::too_many_arguments)] // the Python signature fixes all nine arguments of all_kpis_json
fn all_kpis_json(
    components_json: &str,
    outputs_json: &str,
    columns: &[u8],
    timesteps: usize,
    seconds_per_timestep: i64,
    buildings_json: &str,
    multiple_buildings: bool,
    opex_inputs_json: Option<&str>,
    capex_inputs_json: Option<&str>,
) -> PyResult<String> {
    let unreadable = |what: &str, error: serde_json::Error| {
        PyValueError::new_err(format!("ValueError: the {what} are not readable: {error}"))
    };
    let components: Vec<hisim_postprocessing::ComponentKpiEntries> =
        serde_json::from_str(components_json).map_err(|error| unreadable("component KPI entries", error))?;
    let outputs: Vec<hisim_postprocessing::OutputColumn> =
        serde_json::from_str(outputs_json).map_err(|error| unreadable("outputs", error))?;
    let buildings: Vec<String> =
        serde_json::from_str(buildings_json).map_err(|error| unreadable("buildings", error))?;
    let results =
        hisim_postprocessing::Results::from_column_major_bytes(outputs, columns, timesteps, seconds_per_timestep)
            .map_err(to_py_error)?;
    let opex_table = opex_inputs_json
        .map(|json| -> PyResult<CostTable> {
            let inputs: TableInputs<OpexCostDataClass> = table_inputs(json)?;
            rust_opex_calculation(&inputs.components, inputs.multiple_buildings, &inputs.buildings).map_err(to_py_error)
        })
        .transpose()?;
    let capex_table = capex_inputs_json
        .map(|json| -> PyResult<CostTable> {
            let inputs: TableInputs<CapexCostDataClass> = table_inputs(json)?;
            rust_capex_calculation(&inputs.components, inputs.multiple_buildings, &inputs.buildings)
                .map_err(to_py_error)
        })
        .transpose()?;
    let generator = hisim_postprocessing::KpiGenerator::new(hisim_postprocessing::KpiGeneratorInputs {
        components,
        results,
        building_objects_in_district_list: buildings,
        multiple_buildings,
        opex_table,
        capex_table,
    })
    .map_err(to_py_error)?;
    hisim_postprocessing::write_kpis_to_json_file(Some(&generator.kpi_collection_dict_sorted)).map_err(to_py_error)
}

/// The Python module's exports: `native_twins`, `Loop`, `plan_of_record`, `plan_of_authored`, `run_plan`,
/// `all_kpis_of_record`, `all_kpis_of_authored` and the post-processing's column reductions, KPI helpers, general
/// KPIs, cost helpers, the two cost tables, the cost KPI entries and the whole `all_kpis.json` text over inputs handed
/// in by Python.
#[pymodule]
fn hisim_rust_engine(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(native_twins, module)?)?;
    module.add_function(wrap_pyfunction!(sized_system, module)?)?;
    module.add_function(wrap_pyfunction!(realized_record_text, module)?)?;
    module.add_function(wrap_pyfunction!(realized_parameters_text, module)?)?;
    module.add_function(wrap_pyfunction!(plan_of_record, module)?)?;
    module.add_function(wrap_pyfunction!(plan_of_authored, module)?)?;
    module.add_function(wrap_pyfunction!(run_plan, module)?)?;
    module.add_function(wrap_pyfunction!(all_kpis_of_record, module)?)?;
    module.add_function(wrap_pyfunction!(all_kpis_of_authored, module)?)?;
    module.add_function(wrap_pyfunction!(column_reductions, module)?)?;
    module.add_function(wrap_pyfunction!(compute_mean_max_min_values, module)?)?;
    module.add_function(wrap_pyfunction!(compute_total_energy_from_power_timeseries, module)?)?;
    module.add_function(wrap_pyfunction!(builtin_sum, module)?)?;
    module.add_function(wrap_pyfunction!(fuel_factors_for_year, module)?)?;
    module.add_function(wrap_pyfunction!(compute_capex_costs_and_emissions, module)?)?;
    module.add_function(wrap_pyfunction!(opex_calculation, module)?)?;
    module.add_function(wrap_pyfunction!(capex_calculation, module)?)?;
    module.add_function(wrap_pyfunction!(general_kpi_entries, module)?)?;
    module.add_function(wrap_pyfunction!(cost_kpi_entries, module)?)?;
    module.add_function(wrap_pyfunction!(all_kpis_json, module)?)?;
    module.add_class::<PyLoop>()?;
    Ok(())
}
