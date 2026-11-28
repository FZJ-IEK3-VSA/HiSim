//! The electricity meter's fixed outputs and its wiring-grown inputs, bound to their positions once, at construction.
//!
//! `ElectricityMeter.__init__` declares twelve outputs and, for a district, two more. All of its inputs are grown by
//! the wiring and carried by the hand-over's extra by name (`hisim.rust_engine.twins.meter_extra`).
//! `hisim_twin::InputPort::bind` takes a `&'static str` name, which a name read from JSON is not, and leaking one
//! (`Box::leak`) would keep it for the process's lifetime. So [`NamedInput`] here holds only the position the name
//! has in `input_names`, resolved once, and a pass reads `inputs[position]`; [`Reading`] adds the factor the meter
//! reads that input's value with. The fixed outputs use the shared crate's ports.

use hisim_twin::{Fields, Handover, Refusal};
use serde_json::Value;

hisim_twin::output_ports! {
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

hisim_twin::output_ports! {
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
    position: usize,
}

impl NamedInput {
    /// Bind an input the hand-over's extra names to its position, once at construction.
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

/// Bind one channel's readings from the hand-over's `production_readings` or `consumption_readings`.
///
/// # Errors
/// A `ValueError` refusal if the key is missing, is not a list of objects with an input and a factor, or names an
/// input the hand-over does not declare.
pub fn readings(handover: &Handover, extra: &Fields, key: &str) -> Result<Vec<Reading>, Refusal> {
    let value = extra.value(key)?;
    let list = value.as_array().ok_or_else(|| wrong_type(key, "a list of readings", value))?;
    list.iter().map(|item| reading(handover, key, item)).collect()
}

/// Bind one list of building-tagged inputs from the hand-over's extra, in summation order.
///
/// # Errors
/// A `ValueError` refusal if the key is missing, is not a list of names, or names an input the hand-over lacks.
pub fn named_inputs(handover: &Handover, extra: &Fields, key: &str) -> Result<Vec<NamedInput>, Refusal> {
    let value = extra.value(key)?;
    let list = value.as_array().ok_or_else(|| wrong_type(key, "a list of input names", value))?;
    list.iter()
        .map(|item| {
            let name = item.as_str().ok_or_else(|| wrong_type(key, "a list of input names", item))?;
            NamedInput::bind(handover, name)
        })
        .collect()
}

/// One reading's JSON object, read through the shared crate's `Fields` so a wrong kind fails with its path.
fn reading(handover: &Handover, key: &str, item: &Value) -> Result<Reading, Refusal> {
    let fields: Fields = serde_json::from_value(item.clone()).map_err(|error| {
        Refusal::value_error(format!("The hand-over's {key} should hold objects, got {item}: {error}."))
    })?;
    Ok(Reading { input: NamedInput::bind(handover, fields.str("input")?)?, factor: fields.f64("factor")? })
}

/// The refusal for a hand-over value of the wrong JSON type.
fn wrong_type(key: &str, expected: &str, value: &Value) -> Refusal {
    Refusal::value_error(format!("The hand-over's {key} should be {expected}, got {value}."))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A dynamic name is only bound once, and reads its own input, not the first one in the hand-over.
    #[test]
    fn a_named_input_reads_its_own_position() {
        let handover = crate::tests::base_handover();
        let parsed = Handover::parse(&handover.to_string()).expect("a hand-over");
        let port = NamedInput::bind(&parsed, "PVInput").expect("binds");
        let position = parsed.input_names.iter().position(|name| name == "PVInput").expect("declared");
        let mut inputs = vec![0.0; parsed.input_names.len()];
        inputs[position] = 1250.5;
        assert_eq!(port.value(&inputs), 1250.5);
        assert!(NamedInput::bind(&parsed, "NoSuchInput").is_err());
    }

    /// A factor or a summation order lost on the way from the hand-over changes both totals' last bits.
    #[test]
    fn readings_keep_the_handovers_order_and_factors() {
        let handover = crate::tests::base_handover();
        let parsed = Handover::parse(&handover.to_string()).expect("a hand-over");
        let production = readings(&parsed, &parsed.extra, "production_readings").expect("reads");
        assert_eq!(production.len(), 2);
        assert_eq!(production[0].factor, -1.0);
        assert_eq!(production[1].factor, 1.0);
        assert_eq!(production[0].input, NamedInput::bind(&parsed, "BatteryDischarging").expect("binds"));
        assert_eq!(production[1].input, NamedInput::bind(&parsed, "PVInput").expect("binds"));
        let consumption = readings(&parsed, &parsed.extra, "consumption_readings").expect("reads");
        assert_eq!(consumption.len(), 2);
        assert_eq!(named_inputs(&parsed, &parsed.extra, "production_inputs_building").expect("reads").len(), 0);
    }

    /// A malformed extra must fail at construction instead of silently summing nothing.
    #[test]
    fn a_malformed_reading_is_refused() {
        let mut handover = crate::tests::base_handover();
        handover["production_readings"] = serde_json::json!([{"input": "PVInput"}]);
        let parsed = Handover::parse(&handover.to_string()).expect("a hand-over");
        assert!(readings(&parsed, &parsed.extra, "production_readings").is_err());
        assert!(named_inputs(&parsed, &parsed.extra, "no_such_key").is_err());
    }
}
