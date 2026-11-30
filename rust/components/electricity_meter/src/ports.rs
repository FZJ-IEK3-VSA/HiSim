//! The electricity meter's fixed outputs and its wiring-grown inputs, bound to their positions once, at construction.
//!
//! `ElectricityMeter.__init__` declares twelve outputs and, for a district, two more. Its inputs grow with the
//! wiring; [`crate::dynamic_component`] binds each one from the hand-over's typed `dynamic_inputs` and
//! `input_sources`. [`NamedInput`] holds only the position the name has in `input_names`, resolved once, and a pass
//! reads `inputs[position]`; [`Reading`] adds the factor the meter reads that input's value with. The fixed outputs
//! use the shared crate's ports.

use hisim_component::{Handover, Refusal};

hisim_component::output_ports! {
    /// The twelve outputs every electricity meter declares, by `ElectricityMeter`'s class-constant names.
    pub struct ElectricityMeterOutputs {
        /// `electricity_to_grid_in_watt_channel`: the export to the grid in this pass, in W.
        electricity_to_grid_in_watt: required "ElectricityToGridInWatt",
        /// `electricity_from_grid_in_watt_channel`: the import from the grid in this pass, in W.
        electricity_from_grid_in_watt: required "ElectricityFromGridInWatt",
        /// `electricity_production_in_watt_channel`: every production port's power, in W.
        electricity_production_in_watt: required "ElectricityProductionInWatt",
        /// `electricity_consumption_uncontrolled_in_watt_channel`: every consumption port's power, in W.
        electricity_consumption_uncontrolled_in_watt: required "ElectricityConsumptionInWatt",
        /// `electricity_available_channel`: production minus consumption, in W.
        electricity_available: required "ElectricityAvailable",
        /// `electricity_to_and_from_grid_channel`: production minus consumption over the step, in Wh.
        electricity_to_and_from_grid: required "ElectricityToAndFromGrid",
        /// `electricity_to_grid_channel`: the export over the step, in Wh.
        electricity_to_grid: required "ElectricityToGrid",
        /// `electricity_from_grid_channel`: the import over the step, in Wh.
        electricity_from_grid: required "ElectricityFromGrid",
        /// `electricity_consumption_channel`: consumption over the step, in Wh.
        electricity_consumption: required "ElectricityConsumption",
        /// `electricity_production_channel`: production over the step, in Wh.
        electricity_production: required "ElectricityProduction",
        /// `cumulative_electricity_consumption_channel`: consumption since the run began, in Wh.
        cumulative_electricity_consumption: required "CumulativeConsumption",
        /// `cumulative_electricity_production_channel`: production since the run began, in Wh.
        cumulative_electricity_production: required "CumulativeProduction",
    }
}

hisim_component::output_ports! {
    /// The two outputs a district meter declares in addition to [`ElectricityMeterOutputs`].
    pub struct DistrictOutputs {
        /// `surplus_electricity_unused_to_district_ems_from_building_ems_output`: its buildings' surplus, in W.
        surplus_electricity_unused_to_district_ems_from_building_ems_output: required "SurplusUnusedFromBuildingEMSOutput",
        /// `electricity_consumption_building_uncontrolled_in_watt_channel`: its buildings' consumption, in W.
        electricity_consumption_building_uncontrolled_in_watt: required "ElectricityConsumptionOfBuildingsInWatt",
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

    /// The input's value in this pass, in W; an unconnected input reads 0.0, as the Python step does.
    pub fn value(self, inputs: &[f64]) -> f64 {
        inputs[self.position]
    }
}

/// One entry of `readings_of_channel`: an input and the factor its value is read with, in summation order.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Reading {
    /// The input's position in the call's `inputs`.
    pub input: NamedInput,
    /// 1.0, or -1.0 for a port published with the opposite sign of its role (the battery's discharging power).
    pub factor: f64,
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A dynamic name is only bound once, and reads its own input, not the first one in the hand-over.
    #[test]
    fn a_named_input_reads_its_own_position() {
        let handover = crate::tests::example_handover();
        let parsed = Handover::parse(&handover.to_string()).expect("a hand-over");
        let port = NamedInput::bind(&parsed, "ElectricityOutputFromPVSystem").expect("binds");
        let position =
            parsed.input_names.iter().position(|name| name == "ElectricityOutputFromPVSystem").expect("declared");
        let mut inputs = vec![0.0; parsed.input_names.len()];
        inputs[position] = 1250.5;
        assert_eq!(port.value(&inputs), 1250.5);
        assert_eq!(NamedInput::at(position), port);
        assert!(NamedInput::bind(&parsed, "NoSuchInput").is_err());
    }
}
