//! The district heating substation's inputs and outputs, by the Python attribute names of
//! `DistrictHeating.__init__` (without the `_channel` suffix), bound to their positions in the hand-over once.
//!
//! Five inputs and all nine outputs are declared in every configuration. The three hot-water inputs are declared
//! only with `with_domestic_hot_water_preparation`: Python keeps `water_input_temperature_dhw_channel` as `None`
//! without a tank and declares no set-temperature input at all. [`HotWaterInputs`] is therefore held as an `Option`
//! and bound exactly when the configuration declares those ports.
//!
//! The returning hot-water flow is the hot-water loop's fourth wire: Python declares it but the step never reads it,
//! so the twin binds it and leaves its value alone.

hisim_component::input_ports! {
    /// The five inputs `DistrictHeating` declares for every configuration.
    pub struct DistrictHeatingInputs {
        /// `heating_mode_channel`: the controller's `HeatingMode`, one of 0, 1, 2 or 3 as a float.
        heating_mode: required "HeatingMode",
        /// `delta_temperature_for_dhw_channel`: the lift the controller asks the hot-water circuit for, in K.
        delta_temperature_for_dhw: required "DeltaTemperatureNeededForDHW",
        /// `delta_temperature_for_sh_channel`: the lift the controller asks the space-heating circuit for, in K.
        delta_temperature_for_sh: required "DeltaTemperatureNeededForSH",
        /// `water_input_temperature_sh_channel`: the distribution water's temperature, in °C.
        water_input_temperature_sh: required "WaterInputTemperatureSh",
        /// `water_input_mass_flow_rate_sh_channel`: the flow the heat distribution system pumps, in kg/s.
        water_input_mass_flow_rate_sh: required "WaterInputMassFlowRateFromHeatDistributionSystem",
    }
}

hisim_component::input_ports! {
    /// The three inputs `DistrictHeating` declares only with hot-water preparation.
    pub struct HotWaterInputs {
        /// `supply_temperature_set_for_dhw_in_celsius_channel`: the hot-water supply's set temperature, in °C.
        supply_temperature_set_for_dhw_in_celsius: required "SupplyTemperatureSetForDHWInCelsius",
        /// `water_input_temperature_dhw_channel`: the tank's step mean, the hot-water circuit's return, in °C.
        water_input_temperature_dhw: required "WaterInputTemperatureDhw",
        /// `water_input_mass_flow_dhw_channel`: the hot-water loop's flow back from the tank, in kg/s; not read by
        /// the step, which books its heat from the flow its own pump runs.
        water_input_mass_flow_dhw: required "WaterInputMassFlowRateReturningDhw",
    }
}

hisim_component::output_ports! {
    /// The nine outputs `DistrictHeating` declares, every one set in every unforced step.
    pub struct DistrictHeatingOutputs {
        /// `water_mass_flow_sh_output_channel`: the space-heating circuit's flow, in kg/s.
        water_mass_flow_sh_output: required "WaterOutputShMassFlowRate",
        /// `water_output_temperature_sh_channel`: the space-heating circuit's supply, in °C.
        water_output_temperature_sh: required "WaterOutputShTemperature",
        /// `thermal_output_power_sh_channel`: the space-heating circuit's heat flow, in W.
        thermal_output_power_sh: required "ThermalOutputShPower",
        /// `thermal_output_energy_sh_channel`: the space-heating circuit's heat of the step, in Wh.
        thermal_output_energy_sh: required "ThermalOutputShEnergy",
        /// `water_mass_flow_dhw_output_channel`: the hot-water circuit's flow, in kg/s.
        water_mass_flow_dhw_output: required "WaterOutputDhwMassFlowRate",
        /// `water_output_temperature_dhw_channel`: the hot-water circuit's supply, in °C.
        water_output_temperature_dhw: required "WaterOutputDhwTemperature",
        /// `thermal_output_power_dhw_channel`: the hot-water circuit's heat flow, in W.
        thermal_output_power_dhw: required "ThermalOutputDhwPower",
        /// `district_heat_drawn_channel`: the heat taken from the network in this step, in Wh.
        district_heat_drawn: required "DistrictHeatDrawn",
        /// `thermal_output_energy_dhw_channel`: the hot-water circuit's heat of the step, in Wh.
        thermal_output_energy_dhw: required "ThermalOutputDhwEnergy",
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use hisim_component::{Handover, Outputs};

    /// A recorded whole-component hand-over of this component, with hot-water preparation.
    const EXAMPLE: &str = include_str!("../tests/handover_example.json");

    /// A port bound to another input's position would feed the step another circuit's lift or temperature; a
    /// misnamed output would publish a circuit's heat into another channel. Distinct values at every position make
    /// either mistake visible.
    #[test]
    fn every_port_binds_to_its_name_in_the_handover() {
        let handover = Handover::parse(EXAMPLE).expect("parses");
        let inputs = DistrictHeatingInputs::bind(&handover).expect("binds");
        let hot_water = HotWaterInputs::bind(&handover).expect("binds");
        let outputs = DistrictHeatingOutputs::bind(&handover).expect("binds");
        let values: Vec<f64> = (0..handover.input_names.len()).map(|position| 10.0 + position as f64).collect();
        for (port, name) in [
            (inputs.heating_mode, "HeatingMode"),
            (inputs.delta_temperature_for_dhw, "DeltaTemperatureNeededForDHW"),
            (inputs.delta_temperature_for_sh, "DeltaTemperatureNeededForSH"),
            (inputs.water_input_temperature_sh, "WaterInputTemperatureSh"),
            (inputs.water_input_mass_flow_rate_sh, "WaterInputMassFlowRateFromHeatDistributionSystem"),
            (hot_water.supply_temperature_set_for_dhw_in_celsius, "SupplyTemperatureSetForDHWInCelsius"),
            (hot_water.water_input_temperature_dhw, "WaterInputTemperatureDhw"),
            (hot_water.water_input_mass_flow_dhw, "WaterInputMassFlowRateReturningDhw"),
        ] {
            assert_eq!(port.name, name);
            let index = handover.input_names.iter().position(|candidate| candidate == name).expect("declared");
            assert_eq!(port.value(&values), 10.0 + index as f64, "{name}");
        }
        let mut written = Outputs::new(handover.output_names.len());
        for (port, name) in [
            (outputs.water_mass_flow_sh_output, "WaterOutputShMassFlowRate"),
            (outputs.water_output_temperature_sh, "WaterOutputShTemperature"),
            (outputs.thermal_output_power_sh, "ThermalOutputShPower"),
            (outputs.thermal_output_energy_sh, "ThermalOutputShEnergy"),
            (outputs.water_mass_flow_dhw_output, "WaterOutputDhwMassFlowRate"),
            (outputs.water_output_temperature_dhw, "WaterOutputDhwTemperature"),
            (outputs.thermal_output_power_dhw, "ThermalOutputDhwPower"),
            (outputs.district_heat_drawn, "DistrictHeatDrawn"),
            (outputs.thermal_output_energy_dhw, "ThermalOutputDhwEnergy"),
        ] {
            assert_eq!(port.name, name);
            let index = handover.output_names.iter().position(|candidate| candidate == name).expect("declared");
            written.set(port, 10.0 + index as f64);
        }
        for (index, value) in written.values().iter().enumerate() {
            assert_eq!(*value, Some(10.0 + index as f64), "output {index}");
        }
    }

    /// A required input the hand-over lacks must fail at construction with Python's class and the port's name, not
    /// read a plausible default value for the controller's lift.
    #[test]
    fn a_missing_required_input_is_refused() {
        let one_input = serde_json::json!({
            "twin": "district_heating", "class": "x", "component_name": "DistrictHeating",
            "config_class": "x", "config": {}, "seconds_per_timestep": 900,
            "input_names": ["HeatingMode"], "connected_inputs": [true], "output_names": [],
            "attributes": {}, "state_paths": [], "state_types": {}
        });
        let handover = Handover::parse(&one_input.to_string()).expect("parses");
        let error = DistrictHeatingInputs::bind(&handover).expect_err("the four other inputs are missing");
        assert_eq!(error.class_name, "ValueError");
        assert!(error.message.contains("DeltaTemperatureNeededForDHW"), "{error}");
        assert!(error.message.contains("DistrictHeating"), "{error}");
    }
}
