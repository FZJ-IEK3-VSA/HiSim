//! `hisim/part_load.py`'s `PartLoadCommand` and `PartLoadRule.validated_ratio`, as the heat distribution system's step
//! uses them: read the requested part-load ratio and publish the actual one.
//!
//! `validated_ratio` is the one check every ratio passes, written as Python's negation of `0.0 <= ratio <= 1.0`, so
//! a NaN is refused without a NaN special case. An unwired requested-ratio input requests the whole step (1.0); that
//! is the only default in this module, and the Python `PartLoadCommand.requested_ratio` line it mirrors is named in
//! the doc comment of [`PartLoadCommand::requested_ratio`].

use hisim_component::numbers::py_float_repr;
use hisim_component::{InputPort, OutputPort, Outputs, Refusal};

/// `PartLoadCommand`: the requested-ratio input and the actual-ratio output of one device.
///
/// The Python object holds the channels it added to the component; here the twin's `ports` module binds them once and
/// keeps the pair, exactly as Python's `self.part_load_command` holds its two channels.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct PartLoadCommand {
    /// `requested_ratio_channel`: the controller's requested ratio, dimensionless.
    pub requested_ratio: InputPort,
    /// `actual_ratio_channel`: the ratio the device reports it ran with, dimensionless.
    pub actual_ratio: OutputPort,
}

impl PartLoadCommand {
    /// `PartLoadCommand.requested_ratio`: return the requested ratio of this pass, 1.0 while its input is unwired.
    ///
    /// Python returns 1.0 without reading `stsv` when `self.requested_ratio_channel.source_output is None`; an
    /// unwired input otherwise reads 0.0. A wired ratio is validated before the step uses it.
    ///
    /// # Errors
    /// A `ValueError` refusal if a wired ratio lies outside [0, 1] or is NaN.
    pub fn requested_ratio(self, inputs: &[f64]) -> Result<f64, Refusal> {
        if !self.requested_ratio.is_connected() {
            return Ok(1.0);
        }
        validated_ratio(self.requested_ratio.value(inputs), self.requested_ratio.name)
    }

    /// `PartLoadCommand.publish_actual_ratio`: publish the validated actual ratio of this pass.
    ///
    /// Python sets `self.actual_ratio_channel` to `PartLoadRule.validated_ratio(actual_ratio, ...)`; the value it
    /// publishes is the checked ratio, not the raw one.
    ///
    /// # Errors
    /// A `ValueError` refusal if the actual ratio lies outside [0, 1] or is NaN.
    pub fn publish_actual_ratio(self, outputs: &mut Outputs, actual_ratio: f64) -> Result<(), Refusal> {
        let ratio = validated_ratio(actual_ratio, "the heat distribution system's circuit (actual ratio)")?;
        outputs.set(self.actual_ratio, ratio);
        Ok(())
    }
}

/// `PartLoadRule.validated_ratio`: return a part-load ratio after checking that it lies from 0 to 1.
///
/// Python's `float(value)` is a no-op for the f64 the twin holds. The comparison is the negation Python writes,
/// `if not 0.0 <= ratio <= 1.0`, so a NaN fails the check rather than passing through either comparison.
///
/// # Errors
/// A `ValueError` refusal if the ratio is NaN or lies outside [0, 1].
pub fn validated_ratio(value: f64, name: &str) -> Result<f64, Refusal> {
    let ratio = value;
    #[allow(clippy::manual_range_contains)]
    // Python's chained `0.0 <= ratio <= 1.0`; a range's `contains` hides the NaN case.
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
    use crate::ports::{HeatDistributionInputs, HeatDistributionOutputs};
    use hisim_component::Handover;

    /// The whole-component hand-over fixture: a January week at 900 s, behind a buffer.
    const EXAMPLE: &str = include_str!("../tests/handover_example.json");

    /// Python's `not 0.0 <= ratio <= 1.0` accepts both bounds and refuses a NaN, either infinity and one ulp
    /// outside them. A rewritten comparison with `>=`/`<=` would let a NaN through and publish a non-finite
    /// ratio; an accepted value must come back with its bits unchanged, `-0.0` included.
    #[test]
    fn validated_ratio_accepts_the_bounds_and_refuses_outside_them_and_nan() {
        for value in [0.0, -0.0, 1.0, 0.5, f64::from_bits(1)] {
            let ratio = validated_ratio(value, "x").expect("a ratio in [0, 1]");
            assert_eq!(ratio.to_bits(), value.to_bits(), "{value:?}");
        }
        // 1.0 + EPSILON is the next float above 1, built here rather than recorded; a subnormal below 0 is the
        // next float below -0.
        for value in [-f64::from_bits(1), -1e-12, 1.0 + f64::EPSILON, 1.2, f64::INFINITY, f64::NEG_INFINITY, f64::NAN] {
            let error = validated_ratio(value, "x").expect_err("a ratio outside [0, 1]");
            assert_eq!(error.class_name, "ValueError", "{value:?}");
            assert!(error.message.starts_with("x:"), "{error}");
            assert!(error.message.contains("a part-load ratio is a fraction from 0 to 1"), "{error}");
        }
    }

    /// An unwired input reads 0.0 in the simulator but requests 1.0, the whole step; wired ratios come back
    /// unchanged, and an out-of-range or NaN wired ratio is refused. A default borrowed from the input's value
    /// would shut the circuit off behind a buffer.
    #[test]
    fn an_unwired_requested_ratio_requests_the_whole_step() {
        let handover = Handover::parse(EXAMPLE).expect("parses");
        let index = handover.input_names.iter().position(|name| name == "RequestedPartLoadRatio").expect("declared");
        let mut json: serde_json::Value = serde_json::from_str(EXAMPLE).expect("a hand-over");
        json["connected_inputs"][index] = serde_json::json!(false);
        let handover = Handover::parse(&json.to_string()).expect("parses");
        let inputs = HeatDistributionInputs::bind(&handover).expect("binds");
        let command = PartLoadCommand {
            requested_ratio: inputs.requested_ratio,
            actual_ratio: OutputPort::bind(&handover, "ActualPartLoadRatio").expect("declared"),
        };
        let values = vec![0.0; handover.input_names.len()];
        assert_eq!(command.requested_ratio(&values).expect("whole step"), 1.0);

        let json: serde_json::Value = serde_json::from_str(EXAMPLE).expect("a hand-over");
        let handover = Handover::parse(&json.to_string()).expect("parses");
        let inputs = HeatDistributionInputs::bind(&handover).expect("binds");
        let command = PartLoadCommand {
            requested_ratio: inputs.requested_ratio,
            actual_ratio: OutputPort::bind(&handover, "ActualPartLoadRatio").expect("declared"),
        };
        let mut values = vec![0.0; handover.input_names.len()];
        for value in [0.0, 0.4, 1.0] {
            values[index] = value;
            assert_eq!(command.requested_ratio(&values).expect("a wired ratio"), value);
        }
        for value in [1.2, -0.1, f64::NAN] {
            values[index] = value;
            let error = command.requested_ratio(&values).expect_err("an invalid wired ratio");
            assert_eq!(error.class_name, "ValueError", "{value:?}");
            assert!(error.message.contains("a part-load ratio is a fraction from 0 to 1"), "{error}");
        }
    }

    /// The published actual ratio is the checked value at both bounds; a refusal leaves the output unset, as
    /// Python's `set_output_value` is never reached. A check placed after the write would publish an invalid ratio.
    #[test]
    fn publish_actual_ratio_validates_before_it_sets_the_output() {
        let handover = Handover::parse(EXAMPLE).expect("parses");
        let ports = HeatDistributionOutputs::bind(&handover).expect("binds");
        let command = PartLoadCommand {
            requested_ratio: InputPort::bind(&handover, "RequestedPartLoadRatio").expect("declared"),
            actual_ratio: ports.actual_ratio,
        };
        let index = handover.output_names.iter().position(|name| name == "ActualPartLoadRatio").expect("declared");
        for value in [0.0, 0.4, 1.0] {
            let mut outputs = Outputs::new(handover.output_names.len());
            command.publish_actual_ratio(&mut outputs, value).expect("a valid ratio");
            assert_eq!(outputs.values()[index], Some(value));
        }

        let mut outputs = Outputs::new(handover.output_names.len());
        let error = command.publish_actual_ratio(&mut outputs, -0.1).expect_err("out of range");
        assert_eq!(error.class_name, "ValueError");
        assert!(error.message.contains("a part-load ratio is a fraction from 0 to 1"), "{error}");
        assert_eq!(outputs.values()[index], None);
    }
}
