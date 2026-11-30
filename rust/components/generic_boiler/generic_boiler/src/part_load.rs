//! `hisim/part_load.py`: `PartLoadCommand` and `PartLoadRule.validated_ratio`, as the boiler's two circuits use them.
//!
//! An unwired requested-ratio input requests the whole step (1.0); that is the only default of this module, and the
//! Python line it mirrors is named in [`PartLoadCommand::requested_ratio`]. A wired ratio is checked before the circuit
//! uses it, and the ratio the circuit publishes is checked too.

use hisim_component::numbers::py_float_repr;
use hisim_component::{ComponentInput, InputPort, OutputPort, Outputs, Refusal};

/// `PartLoadCommand`: the requested-ratio input and the actual-ratio output of one of the boiler's circuits.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct PartLoadCommand {
    /// `requested_ratio_channel`: the controller's requested ratio, dimensionless.
    pub requested_ratio: InputPort,
    /// `actual_ratio_channel`: the ratio the circuit reports it ran with, dimensionless.
    pub actual_ratio: OutputPort,
}

impl PartLoadCommand {
    /// `PartLoadCommand.requested_ratio`: return the requested ratio, 1.0 while its input is unwired.
    ///
    /// Python returns 1.0 without reading `stsv` when `self.requested_ratio_channel.source_output is None`; an
    /// unwired input otherwise reads 0.0. A wired ratio is validated with the input's `ComponentInput.fullname`.
    ///
    /// # Errors
    /// A `ValueError` refusal if a wired ratio lies outside [0, 1] or is NaN.
    pub fn requested_ratio(self, inputs: &[f64], component_name: &str) -> Result<f64, Refusal> {
        if !self.requested_ratio.is_connected() {
            return Ok(1.0);
        }
        let name = ComponentInput::new(component_name, self.requested_ratio.name).fullname;
        validated_ratio(self.requested_ratio.value(inputs), &name)
    }

    /// `PartLoadCommand.publish_actual_ratio`: publish the validated actual ratio of this pass.
    ///
    /// Python names the output with `ComponentOutput.full_name`, then sets it to the checked ratio.
    ///
    /// # Errors
    /// A `ValueError` refusal if the actual ratio lies outside [0, 1] or is NaN.
    pub fn publish_actual_ratio(
        self,
        outputs: &mut Outputs,
        actual_ratio: f64,
        component_name: &str,
    ) -> Result<(), Refusal> {
        let name = format!("{} # {} (actual ratio)", component_name, self.actual_ratio.name);
        let ratio = validated_ratio(actual_ratio, &name)?;
        outputs.set(self.actual_ratio, ratio);
        Ok(())
    }
}

/// `PartLoadRule.validated_ratio`: return a part-load ratio after checking that it lies from 0 to 1.
///
/// Python's `float(value)` is a no-op for the `f64` the twin holds. The comparison is the negation Python writes,
/// `if not 0.0 <= ratio <= 1.0`, so a NaN fails the check rather than passing through either comparison.
///
/// # Errors
/// A `ValueError` refusal if the ratio is NaN or lies outside [0, 1].
#[allow(clippy::manual_range_contains)] // Python's chained `0.0 <= ratio <= 1.0`; a range's `contains` hides the NaN case.
pub fn validated_ratio(value: f64, name: &str) -> Result<f64, Refusal> {
    let ratio = value;
    let in_range = 0.0 <= ratio && ratio <= 1.0;
    if !in_range {
        return Err(Refusal::value_error(format!(
            "{name}: a part-load ratio is a fraction from 0 to 1, not {}.",
            py_float_repr(ratio)
        )));
    }
    Ok(ratio)
}
