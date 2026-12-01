//! The fuel meter's two fixed outputs and its wiring-grown inputs, bound to their positions once, at construction.
//!
//! `FuelMeter.__init__` declares `HeatConsumption` and `CumulativeConsumption`; its inputs grow with the wiring, and
//! [`crate::dynamic_component`] binds each grown input to the position of its name in `input_names`. A pass reads
//! `inputs[position]`, or 0.0 for an input the wiring left without a source, as
//! `SingleTimeStepValues.get_input_value` does.

hisim_component::output_ports! {
    /// The two outputs `FuelMeter.__init__` declares, by the class-constant names.
    pub struct FuelMeterOutputs {
        /// `heat_consumption_channel`: the fuel energy this step consumed, in Wh.
        heat_consumption: required "HeatConsumption",
        /// `cumulative_heat_consumption_channel`: the fuel energy consumed since the run began, in Wh.
        cumulative_consumption: required "CumulativeConsumption",
    }
}

/// One of the meter's wiring-grown inputs, bound to its position in the call's `inputs`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct NamedInput {
    /// The input's position in `input_names` and in every call's `inputs`.
    pub position: usize,
    /// Whether the wiring connected this input to an output (`source_output is not None`).
    pub connected: bool,
}

impl NamedInput {
    /// Bind an input of an already resolved position and connection flag.
    pub fn at(position: usize, connected: bool) -> Self {
        Self { position, connected }
    }

    /// `SingleTimeStepValues.get_input_value`: the value of this pass, or 0.0 for an unconnected input.
    ///
    /// The mixed-mode shim already passes 0.0 for such an input; the check keeps a replay of a recorded hand-over
    /// whose `connected_inputs` marks one false faithful to Python even when its recorded value is not zero.
    pub fn value(self, inputs: &[f64]) -> f64 {
        if self.connected {
            inputs[self.position]
        } else {
            0.0
        }
    }
}

#[cfg(test)]
mod tests {
    use hisim_component::{Handover, Outputs};
    use serde_json::{json, Value};

    use super::*;

    /// A hand-over of the example's shape, with its two output names in the given order.
    fn example_with_outputs(names: &[&str]) -> Handover {
        let mut value: Value = serde_json::from_str(crate::tests::EXAMPLE).expect("the example is JSON");
        value["output_names"] = json!(names);
        Handover::parse(&value.to_string()).expect("a hand-over")
    }

    /// Catches a grown input that reads another position, reads a value for an unconnected feed, or normalises a
    /// connected feed's `-0.0` or subnormal: `get_input_value` passes a connected value through unchanged.
    #[test]
    fn a_named_input_reads_its_own_position_or_zero() {
        assert_eq!(NamedInput::at(1, true).value(&[10.0, 20.0]), 20.0);
        assert_eq!(NamedInput::at(1, false).value(&[10.0, 20.0]), 0.0);
        assert_eq!(NamedInput::at(1, true).value(&[0.0, -0.0]).to_bits(), (-0.0_f64).to_bits());
        assert_eq!(NamedInput::at(1, false).value(&[0.0, -0.0]).to_bits(), 0.0_f64.to_bits());
        let least_subnormal = f64::from_bits(1);
        assert_eq!(NamedInput::at(1, true).value(&[0.0, least_subnormal]).to_bits(), 1);
    }

    /// Catches two outputs bound to the first two slots instead of to their names: reversing `output_names` must
    /// reverse where 12.5 Wh (the step's sum) and 25.0 Wh (the cumulative total) land.
    #[test]
    fn the_outputs_are_bound_by_name() {
        for (names, expected) in [
            (vec!["HeatConsumption", "CumulativeConsumption"], vec![Some(12.5), Some(25.0)]),
            (vec!["CumulativeConsumption", "HeatConsumption"], vec![Some(25.0), Some(12.5)]),
        ] {
            let handover = example_with_outputs(&names);
            let ports = FuelMeterOutputs::bind(&handover).expect("binds");
            let mut outputs = Outputs::new(handover.output_names.len());
            outputs.set(ports.heat_consumption, 12.5);
            outputs.set(ports.cumulative_consumption, 25.0);
            assert_eq!(outputs.values(), expected.as_slice());
        }
    }
}
