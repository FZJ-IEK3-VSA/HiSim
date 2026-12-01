//! `GasMeter.__init__`'s seven fixed outputs and one wiring-grown input, bound to their positions once.
//!
//! Python passes a step's inputs in the order of the hand-over's `input_names` and expects the outputs in the order
//! of `output_names`. [`GasMeterOutputs`] binds the seven outputs the class declares; [`NamedInput`] holds only the
//! position a channel's input has, resolved from `dynamic_inputs` at construction.

use hisim_component::{Handover, Refusal};

hisim_component::output_ports! {
    /// The seven outputs every gas meter declares, by `GasMeter`'s class-constant names.
    pub struct GasMeterOutputs {
        /// `gas_available_channel`: production minus consumption over the step, in Wh.
        gas_available: required "GasAvailable",
        /// `gas_from_grid_channel`: consumption minus production where positive, in Wh.
        gas_from_grid: required "GasFromGrid",
        /// `gas_to_grid_channel`: production minus consumption where positive, in Wh.
        gas_to_grid: required "GasToGridInWattHour",
        /// `gas_consumption_channel`: every consumer's gas over the step, in Wh.
        gas_consumption: required "GasConsumption",
        /// `gas_production_channel`: every producer's gas over the step, in Wh.
        gas_production: required "GasProduction",
        /// `cumulative_gas_consumption_channel`: consumption since the run began, in Wh.
        cumulative_gas_consumption: required "CumulativeConsumption",
        /// `cumulative_gas_production_channel`: production since the run began, in Wh.
        cumulative_gas_production: required "CumulativeProduction",
    }
}

/// One of the meter's wiring-grown inputs, bound to its position in the call's `inputs`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct NamedInput {
    /// The input's position in `input_names` and in every call's `inputs`.
    pub(crate) position: usize,
}

impl NamedInput {
    /// Bind an input of an already resolved position in the hand-over's `input_names`.
    pub(crate) fn at(position: usize) -> Self {
        Self { position }
    }

    /// Bind an input the hand-over names to its position, once at construction.
    ///
    /// # Errors
    /// A `ValueError` refusal if the hand-over declares no input of that name.
    pub fn bind(handover: &Handover, name: &str) -> Result<Self, Refusal> {
        let position = handover.input_names.iter().position(|candidate| candidate == name).ok_or_else(|| {
            Refusal::value_error(format!(
                "The hand-over of {} has no input {name}; it has {:?}.",
                handover.component_name, handover.input_names
            ))
        })?;
        Ok(Self { position })
    }

    /// The input's value in this pass; an unconnected input reads 0.0, as the Python step does.
    pub fn value(self, inputs: &[f64]) -> f64 {
        inputs[self.position]
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A channel input reads its own position, not the first input of the hand-over: giving the other input a
    /// different round value shows which of the two the port reads. Catches a port that always reads index 0, or
    /// an undeclared name that binds silently instead of refusing.
    #[test]
    fn a_named_input_reads_its_own_position() {
        let handover = crate::tests::example_handover();
        let parsed = Handover::parse(&handover.to_string()).expect("a hand-over");
        let port = NamedInput::bind(&parsed, "EnergyDemandShFromCondensingGasBoiler").expect("binds");
        let other = NamedInput::bind(&parsed, "EnergyDemandDhwFromCondensingGasBoiler").expect("binds");
        let position = parsed
            .input_names
            .iter()
            .position(|name| name == "EnergyDemandShFromCondensingGasBoiler")
            .expect("declared");
        let other_position = parsed
            .input_names
            .iter()
            .position(|name| name == "EnergyDemandDhwFromCondensingGasBoiler")
            .expect("declared");
        assert_ne!(position, other_position);
        let mut inputs = vec![0.0; parsed.input_names.len()];
        inputs[position] = 1250.5;
        assert_eq!(port.value(&inputs), 1250.5);
        assert_eq!(other.value(&inputs), 0.0);
        let mut swapped = vec![0.0; parsed.input_names.len()];
        swapped[other_position] = 250.0;
        assert_eq!(other.value(&swapped), 250.0);
        assert_eq!(port.value(&swapped), 0.0);
        assert_eq!(NamedInput::at(position), port);
        assert!(NamedInput::bind(&parsed, "NoSuchInput").is_err());
    }
}
