//! `hisim/part_load.py`: `PartLoadCommand` and `PartLoadRule.validated_ratio`, as the solar pump's circuit uses them.
//!
//! An unwired requested-ratio input requests the whole step (1.0); that is the only default of this module, and the
//! Python line it mirrors is named in [`PartLoadCommand::requested_ratio`]. A wired ratio is checked before the
//! circuit uses it, and the ratio the circuit publishes is checked too.

use hisim_component::numbers::py_float_repr;
use hisim_component::{ComponentInput, InputPort, OutputPort, Outputs, Refusal};

/// `PartLoadCommand`: the solar pump's requested-ratio input and its actual-ratio output.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct PartLoadCommand {
    /// `requested_ratio_channel`: the controller's requested ratio, dimensionless.
    pub requested_ratio: InputPort,
    /// `actual_ratio_channel`: the ratio the pump reports it ran with, dimensionless.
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

#[cfg(test)]
mod tests {
    use super::*;

    /// A ratio outside [0, 1], and a NaN, must fail with Python's class rather than reaching the circuit.
    #[test]
    fn a_ratio_outside_the_fraction_is_refused() {
        for ratio in [-0.25, 1.000_000_1, f64::NAN] {
            let refusal = validated_ratio(ratio, "SolarThermalSystem # RequestedPartLoadRatio")
                .expect_err("a ratio outside [0, 1]");
            assert_eq!(refusal.class_name, "ValueError");
            assert!(refusal.message.contains("SolarThermalSystem # RequestedPartLoadRatio"), "{refusal}");
        }
        assert_eq!(validated_ratio(0.0, "x").expect("a fraction"), 0.0);
        assert_eq!(validated_ratio(0.5, "x").expect("a fraction"), 0.5);
        assert_eq!(validated_ratio(1.0, "x").expect("a fraction"), 1.0);
    }
}
