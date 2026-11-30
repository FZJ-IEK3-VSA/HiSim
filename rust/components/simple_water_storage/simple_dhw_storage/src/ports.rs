//! The hot-water tank's ports, by the Python attribute names of `SimpleDHWStorage.__init__` (without the `_channel`
//! suffix), bound to their positions in the hand-over once.
//!
//! `SimpleWaterStorage.add_surrounding_temperature_inputs` declares all three surrounding-temperature inputs whatever
//! the installation location; `SimpleWaterStorage.SURROUNDING_TEMPERATURE_INPUT_BY_LOCATION` names the one the step
//! reads from that location. The other two are still read as 0.0 where they are unconnected, and must not stand in
//! for the picked one.

use hisim_component::{InputPort, Refusal};

hisim_component::input_ports! {
    /// The inputs `SimpleDHWStorage` declares for every configuration.
    pub struct DhwStorageInputs {
        /// `water_consumption_channel`: the household's warm-water demand, in litres per step.
        water_consumption: required "WaterConsumption",
        /// `IndoorAirTemperatureInCelsius`: the building's air temperature at the start of the step, in °C.
        indoor_air_temperature_in_celsius: required "IndoorAirTemperatureInCelsius",
        /// `UnheatedCellarTemperatureInCelsius`: the cellar's temperature, in °C.
        unheated_cellar_temperature_in_celsius: required "UnheatedCellarTemperatureInCelsius",
        /// `OutsideAirTemperatureInCelsius`: the weather's outside temperature, in °C.
        outside_air_temperature_in_celsius: required "OutsideAirTemperatureInCelsius",
        /// `water_temperature_heat_generator_input_channel`: the primary coil's supply temperature, in °C.
        water_temperature_heat_generator_input: required "WaterTemperatureFromHeatGenerator",
        /// `water_mass_flow_rate_heat_generator_input_channel`: the primary coil's flow, in kg/s.
        water_mass_flow_rate_heat_generator_input: required "WaterMassFlowRateFromHeatGenerator",
        /// `water_temperature_secondary_heat_generator_input_channel`: the solar coil's supply temperature, in °C.
        water_temperature_secondary_heat_generator_input: required "WaterTemperatureFromSecondaryHeatGenerator",
        /// `water_mass_flow_rate_secondary_heat_generator_input_channel`: the solar coil's flow, in kg/s.
        water_mass_flow_rate_secondary_heat_generator_input: required "WaterMassFlowRateFromSecondaryHeatGenerator",
    }
}

impl DhwStorageInputs {
    /// Return the one of the three surrounding-temperature inputs the installation location names, in °C.
    ///
    /// `SimpleWaterStorage.add_surrounding_temperature_inputs` looks the name up in
    /// `SimpleWaterStorage.SURROUNDING_TEMPERATURE_INPUT_BY_LOCATION` and returns that input; the name comes from
    /// the constructor, not from the hand-over.
    ///
    /// # Errors
    /// A `ValueError` refusal naming the unknown input, where Python's mapping holds no such field name.
    pub fn surrounding_temperature_input(self, name: &str) -> Result<InputPort, Refusal> {
        match name {
            "IndoorAirTemperatureInCelsius" => Ok(self.indoor_air_temperature_in_celsius),
            "UnheatedCellarTemperatureInCelsius" => Ok(self.unheated_cellar_temperature_in_celsius),
            "OutsideAirTemperatureInCelsius" => Ok(self.outside_air_temperature_in_celsius),
            other => Err(Refusal::value_error(format!(
                "The installation location names {other:?} as the surrounding temperature input, which the tank \
                 does not declare."
            ))),
        }
    }
}

hisim_component::output_ports! {
    /// The outputs `SimpleDHWStorage` declares, every one set in every step.
    pub struct DhwStorageOutputs {
        /// `water_temperature_to_heat_generator_channel`: the step mean, the primary coil's return, in °C.
        water_temperature_to_heat_generator: required "StepMeanWaterTemperatureToHeatGeneratorInCelsius",
        /// `water_temperature_secondary_heat_generator_output_channel`: the secondary coil's return, in °C.
        water_temperature_secondary_heat_generator_output: required "StepMeanWaterTemperatureToSecondaryHeatGeneratorInCelsius",
        /// `water_mass_flow_rate_to_heat_generator_channel`: the primary coil's flow back to its generator, in kg/s.
        water_mass_flow_rate_to_heat_generator: required "WaterMassFlowRateToHeatGenerator",
        /// `water_mass_flow_rate_to_secondary_heat_generator_channel`: the secondary coil's flow back, in kg/s.
        water_mass_flow_rate_to_secondary_heat_generator: required "WaterMassFlowRateToSecondaryHeatGenerator",
        /// `water_temperature_from_heat_generator_channel`: the primary supply as received, in °C.
        water_temperature_from_heat_generator: required "WaterTemperatureFromHeatGenerator",
        /// `water_temperature_from_secondary_heat_generator_channel`: the secondary supply as received, in °C.
        water_temperature_from_secondary_heat_generator: required "WaterTemperatureFromSecondaryHeatGenerator",
        /// `water_temperature_at_start_of_step_channel`: `T0`, in °C.
        water_temperature_at_start_of_step: required "WaterTemperatureAtStartOfStepInCelsius",
        /// `water_temperature_at_end_of_step_in_celsius_channel`: `T_end`, in °C.
        water_temperature_at_end_of_step_in_celsius: required "WaterTemperatureAtEndOfStepInCelsius",
        /// `temperature_loss_channel`: the standby loss over the step divided by the heat capacity, in K.
        temperature_loss: required "StandbyTemperatureLoss",
        /// `thermal_energy_in_storage_channel`: `C T_end`, in Wh.
        thermal_energy_in_storage: required "ThermalEnergyInStorage",
        /// `thermal_energy_from_heat_generator_channel`: the primary coil's heat over the step, in Wh.
        thermal_energy_from_heat_generator: required "ThermalEnergyFromHeatGenerator",
        /// `thermal_energy_from_secondary_heat_generator_channel`: the secondary coil's heat, in Wh.
        thermal_energy_from_secondary_heat_generator: required "ThermalEnergyFromSecondaryHeatGenerator",
        /// `thermal_energy_dhw_channel`: the heat the tap drew over the step, positive, in Wh.
        thermal_energy_dhw: required "ThermalEnergyConsumptionDHW",
        /// `thermal_energy_unmet_dhw_in_watt_hour_channel`: the demand's heat the tank could not cover, in Wh.
        thermal_energy_unmet_dhw_in_watt_hour: required "ThermalEnergyUnmetDHWInWattHour",
        /// `thermal_energy_increase_in_storage_channel`: `C (T_end - T0)`, in Wh.
        thermal_energy_increase_in_storage: required "ThermalEnergyIncreaseInStorage",
        /// `surrounding_temperature_output_channel`: the picked surrounding temperature, in °C.
        surrounding_temperature_output: required "SurroundingTemperatureInCelsius",
        /// `heat_to_heated_zone_channel`: the standby loss as a room gain, in W, or 0 elsewhere.
        heat_to_heated_zone: required "HeatToHeatedZoneInWatt",
        /// `heat_loss_channel`: the standby loss out of the house, in W, or 0 in the heated zone.
        heat_loss: required "HeatLossInWatt",
        /// `thermal_power_dhw_channel`: the heat flow the tap drew, positive, in W.
        thermal_power_dhw: required "ThermalPowerConsumptionDHW",
        /// `thermal_power_from_heat_generator_channel`: the primary coil's heat flow, in W.
        thermal_power_from_heat_generator: required "ThermalPowerFromHeatGenerator",
        /// `thermal_power_from_secondary_heat_generator_channel`: the secondary coil's heat flow, in W.
        thermal_power_from_secondary_heat_generator: required "ThermalPowerFromSecondaryHeatGenerator",
        /// `water_mass_flow_rate_dhw_output_channel`: the warm water the household asks for, in kg/s.
        water_mass_flow_rate_dhw_output: required "WaterMassFlowRateOfDHW",
        /// `hot_water_mass_flow_rate_from_storage_in_kg_per_second_channel`: the tank water the valve let out, in kg/s.
        hot_water_mass_flow_rate_from_storage_in_kg_per_second: required "HotWaterMassFlowRateFromStorageInKgPerSecond",
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use hisim_component::Handover;

    /// A recorded whole hand-over of this component, with an unheated-cellar tank.
    const EXAMPLE: &str = include_str!("../tests/handover_example.json");

    /// Catches a mapping that reads the wrong one of the three temperature inputs: each location's name must
    /// pick its own port, at its own position, and no two names may pick the same port.
    #[test]
    fn the_named_surrounding_temperature_input_is_the_one_its_location_picks() {
        let handover = Handover::parse(EXAMPLE).expect("parses");
        let inputs = DhwStorageInputs::bind(&handover).expect("binds");
        let mut positions = Vec::new();
        for (name, temperature) in [
            ("IndoorAirTemperatureInCelsius", 22.0),
            ("UnheatedCellarTemperatureInCelsius", 8.5),
            ("OutsideAirTemperatureInCelsius", -3.5),
        ] {
            let picked = inputs.surrounding_temperature_input(name).expect("a declared input");
            assert_eq!(picked.name, name);
            let position = handover.input_names.iter().position(|candidate| candidate == name).expect("declared");
            let mut values = vec![0.0; handover.input_names.len()];
            values[position] = temperature;
            assert_eq!(picked.value(&values), temperature, "{name}");
            positions.push(position);
        }
        assert_eq!(positions.len(), 3);
        assert_ne!(positions[0], positions[1]);
        assert_ne!(positions[1], positions[2]);
        assert_ne!(positions[0], positions[2]);
    }

    /// Catches an input name the tank does not declare standing in as 0.0 instead of being refused at
    /// construction with Python's class and the name a caller must correct.
    #[test]
    fn an_unknown_surrounding_temperature_input_is_refused() {
        let handover = Handover::parse(EXAMPLE).expect("parses");
        let inputs = DhwStorageInputs::bind(&handover).expect("binds");
        let error = inputs.surrounding_temperature_input("RoomTemperature").expect_err("not declared");
        assert_eq!(error.class_name, "ValueError");
        assert!(error.message.contains("RoomTemperature"), "{error}");
    }
}
