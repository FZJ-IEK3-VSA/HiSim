//! The energy manager's ports, by the Python attribute names of `L2GenericEnergyManagementSystem.__init__` (without
//! the `_channel` suffix), bound to their positions in the hand-over once.
//!
//! Only the two static inputs and the eight static outputs are fixed. Every other port belongs to a participant or
//! a channel the wiring grew; [`input_by_name`] and [`output_by_name`] bind such a name once, at construction, so the
//! wiring derivation and every later pass read `port.value(inputs)` instead of looking a name up. Each static port's
//! Python field name is written once, in the declaration below: `=> CONSTANT` makes it both the constant
//! [`crate::declaration`] names and the field the step binds, so the two cannot drift apart.

use hisim_component::{Handover, InputPort, OutputPort, Refusal};

hisim_component::input_ports! {
    /// The two inputs the class itself declares in `__init__`.
    pub struct EmsInputs {
        /// `ElectricityToElectrolyzerUnused`; declared but never read by the step.
        electricity_to_electrolyzer_unused: required "ElectricityToElectrolyzerUnused" => ELECTRICITY_TO_ELECTROLYZER_UNUSED,
        /// `ElectricityToBuildingFromDistrict`; read as an unconnected input's 0.0 when it has no source.
        electricity_to_building_from_district: required "ElectricityToBuildingFromDistrict" => ELECTRICITY_TO_BUILDING_FROM_DISTRICT,
    }
}

hisim_component::output_ports! {
    /// The eight outputs the class itself declares in `__init__`.
    pub struct EmsOutputs {
        /// `TotalElectricityToOrFromGrid`, the grid balance of this pass, in W.
        total_electricity_to_or_from_grid: required "TotalElectricityToOrFromGrid" => TOTAL_ELECTRICITY_TO_OR_FROM_GRID,
        /// `TotalElectricityConsumption`, uncontrolled plus controlled consumption, in W.
        total_electricity_consumption: required "TotalElectricityConsumption" => TOTAL_ELECTRICITY_CONSUMPTION,
        /// `BuildingTemperatureModifierInKelvin`, the building's set-temperature raise, in K.
        building_indoor_temperature_modifier: required "BuildingTemperatureModifierInKelvin" => BUILDING_TEMPERATURE_MODIFIER_IN_KELVIN,
        /// `DomesticHotWaterStorageTemperatureModifier`, the hot-water storage's raise, in K.
        domestic_hot_water_storage_temperature_modifier: required "DomesticHotWaterStorageTemperatureModifier" => DOMESTIC_HOT_WATER_STORAGE_TEMPERATURE_MODIFIER,
        /// `SpaceHeatingWaterStorageTemperatureModifier`, the space-heating storage's raise, in K.
        space_heating_water_storage_temperature_modifier: required "SpaceHeatingWaterStorageTemperatureModifier" => SPACE_HEATING_WATER_STORAGE_TEMPERATURE_MODIFIER,
        /// `PeakShavingStatus`; declared but never written by the step.
        peak_shaving_status: required "PeakShavingStatus" => PEAK_SHAVING_STATUS,
        /// `ElectricityToBuildingFromDistrictEMSOutput`, the district input passed through, in W.
        electricity_to_building_from_district_output: required "ElectricityToBuildingFromDistrictEMSOutput" => ELECTRICITY_TO_BUILDING_FROM_DISTRICT_EMS_OUTPUT,
        /// `HeatPumpElectricalPowerTargetInWatt`, the space-heating heat pump's PV-mode target, in W.
        heat_pump_electrical_power_target: required "HeatPumpElectricalPowerTargetInWatt" => HEAT_PUMP_ELECTRICAL_POWER_TARGET_IN_WATT,
    }
}

/// Bind an input whose name the hand-over carries, once at construction.
///
/// `hisim_component::InputPort` keeps a `&'static str` name, while a dynamic input's name comes from JSON at run time.
/// The name is leaked once per port of one twin; the energy manager builds one twin per component per run, and this
/// keeps every read on the shared crate's `InputPort::value` instead of a private index.
///
/// # Errors
/// A `ValueError` refusal if the hand-over declares no input of that name.
pub fn input_by_name(handover: &Handover, name: &str) -> Result<InputPort, Refusal> {
    let name: &'static str = Box::leak(name.to_owned().into_boxed_str());
    InputPort::bind(handover, name)
}

/// Bind an output whose name the hand-over carries, once at construction; see [`input_by_name`].
///
/// # Errors
/// A `ValueError` refusal if the hand-over declares no output of that name.
pub fn output_by_name(handover: &Handover, name: &str) -> Result<OutputPort, Refusal> {
    let name: &'static str = Box::leak(name.to_owned().into_boxed_str());
    OutputPort::bind(handover, name)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A dynamic name must bind to its own position, not to the first port of the hand-over.
    #[test]
    fn a_named_port_reads_its_own_input() {
        let handover = Handover::parse(include_str!("../../../component/tests/handover_example.json")).expect("parses");
        let port = input_by_name(&handover, "TemperatureAmbient").expect("binds");
        let index = handover.input_names.iter().position(|name| name == "TemperatureAmbient").expect("declared");
        let mut inputs = vec![0.0; handover.input_names.len()];
        inputs[index] = -7.25;
        assert_eq!(port.value(&inputs), -7.25);
        assert!(input_by_name(&handover, "NoSuchInput").is_err());
        assert!(output_by_name(&handover, "COP").is_ok());
    }
}
