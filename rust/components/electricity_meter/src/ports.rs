//! The electricity meter's fixed outputs and its wiring-grown inputs, bound to their positions once, at construction.
//!
//! `ElectricityMeter.__init__` declares twelve outputs and, for a district, two more. Its inputs grow with the
//! wiring; [`crate::dynamic_component`] binds each one from the hand-over's typed `dynamic_inputs` and
//! `input_sources`. [`NamedInput`] holds only the position the name has in `input_names`, resolved once, and a pass
//! reads `inputs[position]`; [`Reading`] adds the factor the meter reads that input's value with. The fixed outputs
//! use the shared crate's ports. Each port's Python field name is written once here, as `=> CONSTANT`: the declaration
//! names the port by that constant and the step binds the same spelling, so the two cannot drift apart.

use hisim_component::{Handover, Refusal};

hisim_component::output_ports! {
    /// The twelve outputs every electricity meter declares, by `ElectricityMeter`'s class-constant names.
    pub struct ElectricityMeterOutputs {
        /// `electricity_to_grid_in_watt_channel`: the export to the grid in this pass, in W.
        electricity_to_grid_in_watt: required "ElectricityToGridInWatt" => ELECTRICITY_TO_GRID_IN_WATT,
        /// `electricity_from_grid_in_watt_channel`: the import from the grid in this pass, in W.
        electricity_from_grid_in_watt: required "ElectricityFromGridInWatt" => ELECTRICITY_FROM_GRID_IN_WATT,
        /// `electricity_production_in_watt_channel`: every production port's power, in W.
        electricity_production_in_watt: required "ElectricityProductionInWatt" => ELECTRICITY_PRODUCTION_IN_WATT,
        /// `electricity_consumption_uncontrolled_in_watt_channel`: every consumption port's power, in W.
        electricity_consumption_uncontrolled_in_watt: required "ElectricityConsumptionInWatt" => ELECTRICITY_CONSUMPTION_IN_WATT,
        /// `electricity_available_channel`: production minus consumption, in W.
        electricity_available: required "ElectricityAvailable" => ELECTRICITY_AVAILABLE,
        /// `electricity_to_and_from_grid_channel`: production minus consumption over the step, in Wh.
        electricity_to_and_from_grid: required "ElectricityToAndFromGrid" => ELECTRICITY_TO_AND_FROM_GRID,
        /// `electricity_to_grid_channel`: the export over the step, in Wh.
        electricity_to_grid: required "ElectricityToGrid" => ELECTRICITY_TO_GRID,
        /// `electricity_from_grid_channel`: the import over the step, in Wh.
        electricity_from_grid: required "ElectricityFromGrid" => ELECTRICITY_FROM_GRID,
        /// `electricity_consumption_channel`: consumption over the step, in Wh.
        electricity_consumption: required "ElectricityConsumption" => ELECTRICITY_CONSUMPTION,
        /// `electricity_production_channel`: production over the step, in Wh.
        electricity_production: required "ElectricityProduction" => ELECTRICITY_PRODUCTION,
        /// `cumulative_electricity_consumption_channel`: consumption since the run began, in Wh.
        cumulative_electricity_consumption: required "CumulativeConsumption" => CUMULATIVE_ELECTRICITY_CONSUMPTION,
        /// `cumulative_electricity_production_channel`: production since the run began, in Wh.
        cumulative_electricity_production: required "CumulativeProduction" => CUMULATIVE_ELECTRICITY_PRODUCTION,
    }
}

hisim_component::output_ports! {
    /// The two outputs a district meter declares in addition to [`ElectricityMeterOutputs`].
    pub struct DistrictOutputs {
        /// `surplus_electricity_unused_to_district_ems_from_building_ems_output`: its buildings' surplus, in W.
        surplus_electricity_unused_to_district_ems_from_building_ems_output: required "SurplusUnusedFromBuildingEMSOutput" => SURPLUS_UNUSED_FROM_BUILDING_EMS_OUTPUT,
        /// `electricity_consumption_building_uncontrolled_in_watt_channel`: its buildings' consumption, in W.
        electricity_consumption_building_uncontrolled_in_watt: required "ElectricityConsumptionOfBuildingsInWatt" => ELECTRICITY_CONSUMPTION_OF_BUILDINGS_IN_WATT,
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

    /// Catches a named input bound to the first position instead of its own, or an unknown name that binds
    /// silently instead of refusing with Python's `ValueError` naming the name.
    #[test]
    fn a_named_input_reads_its_own_position() {
        let handover = crate::tests::example_handover();
        let parsed = Handover::parse(&handover.to_string()).expect("a hand-over");
        let mut inputs = vec![0.0; parsed.input_names.len()];
        // Two distinct, round values in distinct positions.
        let named_values = [("ElectricityOutputFromPVSystem", 1000.0), ("ChargingPowerFromBattery", 2000.0)]; // source: src/handover_example.json, input_names
        for (name, value) in named_values {
            let port = NamedInput::bind(&parsed, name).expect("binds");
            let position = parsed.input_names.iter().position(|candidate| candidate == name).expect("declared");
            inputs[position] = value;
            assert_eq!(port.value(&inputs), value, "{name}");
            assert_eq!(NamedInput::at(position), port, "{name}");
        }
        let refusal = NamedInput::bind(&parsed, "NoSuchInput").expect_err("an undeclared input");
        assert_eq!(refusal.class_name, "ValueError");
        assert!(refusal.message.contains("NoSuchInput"), "{}", refusal.message);
    }
}
