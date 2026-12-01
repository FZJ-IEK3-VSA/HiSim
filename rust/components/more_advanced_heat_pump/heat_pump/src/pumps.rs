//! `hisim/subcomponents/pumps.py`: the constant-flow pump a fixed-flow heat pump builds in its `__init__`.

use hisim_component::numbers::py_float_repr;
use hisim_component::Refusal;

/// `ConstantFlowPump.__post_init__`: check the design flow it will run whatever the heat, in kg/s.
///
/// # Errors
/// A `ValueError` refusal for a design flow that is not finite or not above 0 kg/s.
pub fn constant_flow_pump_design_flow(design_mass_flow_in_kg_per_second: f64) -> Result<f64, Refusal> {
    if !design_mass_flow_in_kg_per_second.is_finite() || design_mass_flow_in_kg_per_second <= 0.0 {
        return Err(Refusal::value_error(format!(
            "A ConstantFlowPump needs a finite design flow above 0 kg/s, got {}: it runs that flow whatever the heat.",
            py_float_repr(design_mass_flow_in_kg_per_second)
        )));
    }
    Ok(design_mass_flow_in_kg_per_second)
}

#[cfg(test)]
#[path = "../tests/unit/pumps.rs"]
mod tests;
