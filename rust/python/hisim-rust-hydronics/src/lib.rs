//! The Python module `hisim_rust_hydronics`: a thin PyO3 wrapper over the plain functions of `hisim_hydronics::engine`.
//!
//! Every function takes its arguments keyword-only, as the Python reference does, and returns plain floats or
//! tuples of floats. A refusal of the arithmetic is a Python `ValueError` whose message starts with the Python
//! exception class's name and a colon, for example
//! `NegativeMassFlowError: mass_flow_kg_per_s must be >= 0 kg/s, got -1.0.`

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyTuple;

use hisim_hydronics::engine::{self, FluidStream};
use hisim_twin::Refusal;

/// Turn an arithmetic refusal into the Python `ValueError` the contract asks for.
fn to_py_error(error: Refusal) -> PyErr {
    PyValueError::new_err(error.python_message())
}

/// The heat flow a circuit's water carries, `m c (T_sup - T_ret)`, in W.
#[pyfunction]
#[pyo3(signature = (*, mass_flow_kg_per_s, t_supply_c, t_return_c))]
fn circuit_power_w(mass_flow_kg_per_s: f64, t_supply_c: f64, t_return_c: f64) -> PyResult<f64> {
    engine::circuit_power_w(mass_flow_kg_per_s, t_supply_c, t_return_c).map_err(to_py_error)
}

/// The stream of a circuit that moves no water: `(mass_flow_kg_per_s, t_supply_c, power_w)`.
#[pyfunction]
#[pyo3(signature = (*, t_return_c))]
fn fluid_stream_idle(t_return_c: f64) -> FluidStream {
    engine::fluid_stream_idle(t_return_c)
}

/// The stream of a circuit that moves a flow at a supply temperature, with the heat its water carries.
#[pyfunction]
#[pyo3(signature = (*, mass_flow_kg_per_s, t_supply_c, t_return_c))]
fn fluid_stream_carrying(
    mass_flow_kg_per_s: f64,
    t_supply_c: f64,
    t_return_c: f64,
) -> PyResult<FluidStream> {
    engine::fluid_stream_carrying(mass_flow_kg_per_s, t_supply_c, t_return_c).map_err(to_py_error)
}

/// A full-load stream when its generator runs only a fraction of the step.
#[pyfunction]
#[pyo3(signature = (*, stream, part_load_ratio, t_return_c))]
fn fluid_stream_at_part_load(
    stream: FluidStream,
    part_load_ratio: f64,
    t_return_c: f64,
) -> PyResult<FluidStream> {
    engine::fluid_stream_at_part_load(stream, part_load_ratio, t_return_c).map_err(to_py_error)
}

/// The supply temperature of a generator that holds its lift, throttled at a supply limit, in degC.
#[pyfunction]
#[pyo3(signature = (*, unthrottled_supply_c, return_c, supply_limit_c))]
fn throttled_supply_temperature_c(
    unthrottled_supply_c: f64,
    return_c: f64,
    supply_limit_c: f64,
) -> f64 {
    engine::throttled_supply_temperature_c(unthrottled_supply_c, return_c, supply_limit_c)
}

/// A generator's hot-water supply temperature, capped at its maximum and its controller's set point, in degC.
#[pyfunction]
#[pyo3(signature = (*, unthrottled_supply_c, return_c, maximal_supply_c, set_supply_c))]
fn capped_hot_water_supply_temperature_c(
    unthrottled_supply_c: f64,
    return_c: f64,
    maximal_supply_c: f64,
    set_supply_c: f64,
) -> PyResult<f64> {
    engine::capped_hot_water_supply_temperature_c(
        unthrottled_supply_c,
        return_c,
        maximal_supply_c,
        set_supply_c,
    )
    .map_err(to_py_error)
}

/// `phi(a) = (1 - e^(-a)) / a`, the share of a node's start deviation left in its step mean.
#[pyfunction]
#[pyo3(signature = (*, a))]
fn relaxation_mean_factor(a: f64) -> PyResult<f64> {
    engine::relaxation_mean_factor(a).map_err(to_py_error)
}

/// Refuse a node's loss coefficient, step length or heat capacity that the step cannot integrate with.
#[pyfunction]
#[pyo3(signature = (*, ua_w_per_k, dt_s, heat_capacity_j_per_k))]
fn check_constants(ua_w_per_k: f64, dt_s: f64, heat_capacity_j_per_k: f64) -> PyResult<()> {
    engine::check_constants(ua_w_per_k, dt_s, heat_capacity_j_per_k).map_err(to_py_error)
}

/// The end temperature, step mean, inflow heats and loss of a fully mixed node over one step.
#[pyfunction]
#[pyo3(signature = (*, t0_c, inflows, ua_w_per_k, t_amb_c, dt_s, heat_capacity_j_per_k))]
fn mixed_node_step(
    py: Python<'_>,
    t0_c: f64,
    inflows: Vec<(f64, f64)>,
    ua_w_per_k: f64,
    t_amb_c: f64,
    dt_s: f64,
    heat_capacity_j_per_k: f64,
) -> PyResult<(f64, f64, Py<PyTuple>, f64)> {
    let step = engine::mixed_node_step(
        t0_c,
        &inflows,
        ua_w_per_k,
        t_amb_c,
        dt_s,
        heat_capacity_j_per_k,
    )
    .map_err(to_py_error)?;
    let heat_in_j_per_inflow =
        PyTuple::new(py, step.heat_in_j_per_inflow.iter().copied())?.unbind();
    Ok((
        step.t_end_c,
        step.t_mean_c,
        heat_in_j_per_inflow,
        step.loss_j,
    ))
}

/// The module `hisim_rust_hydronics`: the hydronic arithmetic of HiSim, computed in Rust.
#[pymodule]
fn hisim_rust_hydronics(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add("JOULES_PER_WATT_HOUR", engine::JOULES_PER_WATT_HOUR)?;
    module.add("JOULES_PER_KILOWATT_HOUR", engine::JOULES_PER_KILOWATT_HOUR)?;
    module.add(
        "WATT_HOURS_PER_KILOWATT_HOUR",
        engine::WATT_HOURS_PER_KILOWATT_HOUR,
    )?;
    module.add("LITERS_PER_CUBIC_METER", engine::LITERS_PER_CUBIC_METER)?;
    module.add(
        "WATER_SPECIFIC_HEAT_J_PER_KG_K",
        engine::WATER_SPECIFIC_HEAT_J_PER_KG_K,
    )?;
    module.add("WATER_DENSITY_KG_PER_M3", engine::WATER_DENSITY_KG_PER_M3)?;
    module.add(
        "WATER_DENSITY_KG_PER_LITER",
        engine::WATER_DENSITY_KG_PER_LITER,
    )?;
    module.add(
        "BRINE_SPECIFIC_HEAT_J_PER_KG_K",
        engine::BRINE_SPECIFIC_HEAT_J_PER_KG_K,
    )?;
    module.add("SMALL_A_THRESHOLD", engine::SMALL_A_THRESHOLD)?;

    module.add_function(wrap_pyfunction!(circuit_power_w, module)?)?;
    module.add_function(wrap_pyfunction!(fluid_stream_idle, module)?)?;
    module.add_function(wrap_pyfunction!(fluid_stream_carrying, module)?)?;
    module.add_function(wrap_pyfunction!(fluid_stream_at_part_load, module)?)?;
    module.add_function(wrap_pyfunction!(throttled_supply_temperature_c, module)?)?;
    module.add_function(wrap_pyfunction!(
        capped_hot_water_supply_temperature_c,
        module
    )?)?;
    module.add_function(wrap_pyfunction!(relaxation_mean_factor, module)?)?;
    module.add_function(wrap_pyfunction!(check_constants, module)?)?;
    module.add_function(wrap_pyfunction!(mixed_node_step, module)?)?;
    Ok(())
}
