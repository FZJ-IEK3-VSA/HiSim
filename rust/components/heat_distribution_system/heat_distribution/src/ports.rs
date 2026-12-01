//! The heat distribution system's inputs and outputs, by the Python attribute names of
//! `HeatDistribution.__init__` and `PartLoadCommand.__init__` (without the `_channel` suffix), bound to their positions
//! in the hand-over once.
//!
//! Every port exists in every configuration. `WaterMassFlowInput` and `RequestedPartLoadRatio` may be unwired: the
//! first then reads 0.0, as an unconnected input does, and the second requests the whole step (1.0), which
//! [`crate::part_load::PartLoadCommand::requested_ratio`] decides from `InputPort::is_connected`.

hisim_component::input_ports! {
    /// The inputs `HeatDistribution` declares for every position.
    pub struct HeatDistributionInputs {
        /// `state_channel`: the controller's valve state, 1 heating, -1 cooling, 0 shut.
        state: required "State",
        /// `theoretical_thermal_building_demand_channel`: the building's demand, in W, negative while cooling.
        theoretical_thermal_building_demand: required "TheoreticalThermalBuildingDemand",
        /// `water_temperature_input_channel`: the generator's or buffer's supply temperature, in °C.
        water_temperature_input: required "WaterTemperatureInput",
        /// `residence_temperature_input_channel`: the room temperature at the start of the step, in °C.
        residence_temperature_input: required "ResidenceTemperatureIndoorAir",
        /// `water_mass_flow_rate_hp_in_kg_per_second_channel`: the generator's flow, in kg/s, read where the circuit
        /// does not pump itself.
        water_mass_flow_rate_hp_in_kg_per_second: required "WaterMassFlowInput",
        /// `PartLoadCommand.requested_ratio_channel`: the controller's requested part-load ratio, dimensionless.
        requested_ratio: required "RequestedPartLoadRatio",
    }
}

hisim_component::output_ports! {
    /// The outputs `HeatDistribution` and its `PartLoadCommand` declare, every one set in every step.
    pub struct HeatDistributionOutputs {
        /// `water_temperature_inlet_channel`: the circuit's inlet temperature, in °C.
        water_temperature_inlet: required "WaterTemperatureInlet",
        /// `water_temperature_outlet_channel`: the circuit's return temperature, in °C.
        water_temperature_outlet: required "WaterTemperatureOutput",
        /// `water_temperature_difference_channel`: inlet minus outlet, in K.
        water_temperature_difference: required "WaterTemperatureDifference",
        /// `thermal_power_delivered_channel`: the signed heat the circuit delivers, in W.
        thermal_power_delivered: required "ThermalPowerDelivered",
        /// `heat_delivered_channel`: the positive part of the delivered heat, in W.
        heat_delivered: required "HeatDeliveredInWatt",
        /// `heat_drawn_for_cooling_channel`: minus the negative part of the delivered heat, in W.
        heat_drawn_for_cooling: required "HeatDrawnForCoolingInWatt",
        /// `water_mass_flow_channel`: the circuit's mass flow of this pass, in kg/s.
        water_mass_flow: required "WaterMassFlowHDS",
        /// `PartLoadCommand.actual_ratio_channel`: the actual part-load ratio of this pass, dimensionless.
        actual_ratio: required "ActualPartLoadRatio",
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use hisim_component::Handover;

    /// The whole-component hand-over fixture: a January week at 900 s, behind a buffer.
    const EXAMPLE: &str = include_str!("../tests/handover_example.json");

    /// Every input and output port binds to the position its own name has in the hand-over. A port bound to
    /// another input's position would feed the step the wrong valve state or supply temperature, and one bound to
    /// another output's position would publish the value under the wrong name.
    #[test]
    fn the_ports_bind_to_the_names_in_the_handover() {
        let handover = Handover::parse(EXAMPLE).expect("parses");
        let inputs = HeatDistributionInputs::bind(&handover).expect("binds");
        let outputs = HeatDistributionOutputs::bind(&handover).expect("binds");
        let mut values = vec![0.0; handover.input_names.len()];
        for (port, expected) in [
            (inputs.state, "State"),
            (inputs.theoretical_thermal_building_demand, "TheoreticalThermalBuildingDemand"),
            (inputs.water_temperature_input, "WaterTemperatureInput"),
            (inputs.residence_temperature_input, "ResidenceTemperatureIndoorAir"),
            (inputs.water_mass_flow_rate_hp_in_kg_per_second, "WaterMassFlowInput"),
            (inputs.requested_ratio, "RequestedPartLoadRatio"),
        ] {
            assert_eq!(port.name, expected);
            values[handover.input_names.iter().position(|name| name == expected).expect("declared")] = 2.5;
            assert_eq!(port.value(&values), 2.5, "{expected}");
        }
        for (port, expected) in [
            (outputs.water_temperature_inlet, "WaterTemperatureInlet"),
            (outputs.water_temperature_outlet, "WaterTemperatureOutput"),
            (outputs.water_temperature_difference, "WaterTemperatureDifference"),
            (outputs.thermal_power_delivered, "ThermalPowerDelivered"),
            (outputs.heat_delivered, "HeatDeliveredInWatt"),
            (outputs.heat_drawn_for_cooling, "HeatDrawnForCoolingInWatt"),
            (outputs.water_mass_flow, "WaterMassFlowHDS"),
            (outputs.actual_ratio, "ActualPartLoadRatio"),
        ] {
            assert_eq!(port.name, expected);
            let index = handover.output_names.iter().position(|name| name == expected).expect("declared");
            let mut written = hisim_component::Outputs::new(handover.output_names.len());
            written.set(port, 3.5);
            assert_eq!(written.values()[index], Some(3.5), "{expected}");
        }
    }

    /// An unwired requested-ratio input still binds, with its connected flag false: that flag is what makes
    /// `PartLoadCommand.requested_ratio` return 1.0. A binding that read the flag from the port's name, or that
    /// refused an unconnected port, would shut a circuit with no controller off.
    #[test]
    fn an_unwired_input_still_binds_with_its_connected_flag() {
        let handover = Handover::parse(EXAMPLE).expect("parses");
        let inputs = HeatDistributionInputs::bind(&handover).expect("binds");
        assert!(inputs.requested_ratio.is_connected());
        let mut json: serde_json::Value = serde_json::from_str(EXAMPLE).expect("a hand-over");
        let index = handover.input_names.iter().position(|name| name == "RequestedPartLoadRatio").expect("declared");
        json["connected_inputs"][index] = serde_json::json!(false);
        let handover = Handover::parse(&json.to_string()).expect("parses");
        let inputs = HeatDistributionInputs::bind(&handover).expect("binds");
        assert!(!inputs.requested_ratio.is_connected());
        assert!(inputs.state.is_connected(), "only the one input was unwired");
    }
}
