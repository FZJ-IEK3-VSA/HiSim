//! The electric heater's inputs and outputs, by the Python attribute names of `ElectricHeating.__init__` (without the
//! `_channel` suffix), bound to their positions in the hand-over once.
//!
//! The four common inputs and all ten outputs exist in every configuration. `with_domestic_hot_water_preparation`
//! adds the three hot-water inputs; they live in a separate struct, held as `Option`, and are bound exactly when
//! Python's `__init__` declares them. An input with no source reads 0.0 in Python's `get_input_value`; [`read`]
//! keeps that rule at the component's boundary, so a direct caller of the Rust component sees it too.

use hisim_component::{Handover, InputPort, Refusal};

hisim_component::input_ports! {
    /// The inputs `ElectricHeating` declares in every configuration.
    pub struct ElectricHeatingInputs {
        /// `heating_mode_channel`: the controller's mode.
        heating_mode: required "HeatingMode",
        /// `delta_temperature_for_dhw_channel`: the lift the controller asks for, in K.
        delta_temperature_for_dhw: required "DeltaTemperatureNeededForDHW",
        /// `theoretical_thermal_building_power_channel`: the building's demand, in W.
        theoretical_thermal_building_power: required "TheoreticalHeatingDemand",
        /// `theoretical_thermal_building_energy_channel`: the building's energy demand, in Wh.
        theoretical_thermal_building_energy: required "TheoreticalHeatingEnergyDemand",
    }
}

hisim_component::input_ports! {
    /// The three inputs `ElectricHeating.__init__` declares only with hot-water preparation.
    pub struct ElectricHeatingHotWaterInputs {
        /// `supply_temperature_set_for_dhw_in_celsius_channel`: the controller's supply aim, in °C.
        supply_temperature_set_for_dhw_in_celsius: required "SupplyTemperatureSetForDHWInCelsius",
        /// `water_input_temperature_dhw_channel`: the tank's step mean, in °C.
        water_input_temperature_dhw: required "WaterInputTemperatureDhw",
        /// `water_input_mass_flow_dhw_channel`: the loop's returning flow, in kg/s; the step does not read it.
        water_input_mass_flow_dhw: required "WaterInputMassFlowRateReturningDhw",
    }
}

hisim_component::output_ports! {
    /// The outputs `ElectricHeating` declares in every configuration.
    pub struct ElectricHeatingOutputs {
        /// `thermal_output_power_sh_channel`: the rooms' heat flow, in W.
        thermal_output_power_sh: required "ThermalOutputShPower",
        /// `thermal_output_energy_sh_channel`: the rooms' heat over the step, in Wh.
        thermal_output_energy_sh: required "ThermalOutputShEnergy",
        /// `electric_output_power_sh_channel`: the electricity of the rooms' heat, in W.
        electric_output_power_sh: required "ElectricOutputShPower",
        /// `electric_output_energy_sh_channel`: the electricity of the rooms' heat, in Wh.
        electric_output_energy_sh: required "ElectricOutputShEnergy",
        /// `water_mass_flow_dhw_output_channel`: the hot-water circuit's flow, in kg/s.
        water_mass_flow_dhw_output: required "WaterOutputDhwMassFlowRate",
        /// `water_output_temperature_dhw_channel`: the hot-water circuit's supply, in °C.
        water_output_temperature_dhw: required "WaterOutputDhwTemperature",
        /// `thermal_output_power_dhw_channel`: the hot water's heat flow, in W.
        thermal_output_power_dhw: required "ThermalOutputDhwPower",
        /// `thermal_output_energy_dhw_channel`: the hot water's heat over the step, in Wh.
        thermal_output_energy_dhw: required "ThermalOutputDhwEnergy",
        /// `electric_output_power_dhw_channel`: the electricity of the hot water's heat, in W.
        electric_output_power_dhw: required "ElectricOutputDhwPower",
        /// `electric_output_energy_dhw_channel`: the electricity of the hot water's heat, in Wh.
        electric_output_energy_dhw: required "ElectricOutputDhwEnergy",
    }
}

/// Every port of one configuration, bound once at construction.
#[derive(Debug, Clone, Copy)]
pub struct Ports {
    /// The four inputs the heater always declares.
    pub inputs: ElectricHeatingInputs,
    /// The hot-water inputs, present exactly when the configuration prepares domestic hot water.
    pub hot_water_inputs: Option<ElectricHeatingHotWaterInputs>,
    /// The ten outputs the heater always declares.
    pub outputs: ElectricHeatingOutputs,
}

impl Ports {
    /// Bind the common ports, then the hot-water inputs exactly when `__init__` declares them, then the outputs.
    ///
    /// # Errors
    /// A `ValueError` refusal for a required port the hand-over's wiring lacks.
    pub fn bind(handover: &Handover, with_hot_water: bool) -> Result<Self, Refusal> {
        let inputs = ElectricHeatingInputs::bind(handover)?;
        let hot_water_inputs = if with_hot_water { Some(ElectricHeatingHotWaterInputs::bind(handover)?) } else { None };
        let outputs = ElectricHeatingOutputs::bind(handover)?;
        Ok(Self { inputs, hot_water_inputs, outputs })
    }

    /// `self.water_input_temperature_dhw_channel`: `None` on a heater without a hot-water tank.
    pub fn return_temperature_channel(&self) -> Option<InputPort> {
        self.hot_water_inputs.map(|ports| ports.water_input_temperature_dhw)
    }
}

/// `stsv.get_input_value`: the source's value, or 0.0 when the input has no source.
pub fn read(port: InputPort, inputs: &[f64]) -> f64 {
    if port.is_connected() {
        port.value(inputs)
    } else {
        0.0
    }
}

#[cfg(test)]
mod tests {
    //! Unit tests of the component's wiring: each port reads its own name's value, an unwired input reads Python's
    //! 0.0, and the three hot-water inputs exist only when the configuration declares them. The harness compares the
    //! wired step's outputs with Python live; these tests name the wiring a reader can check from the hand-over.

    use super::*;
    use hisim_component::Outputs;
    use serde_json::{json, Value};

    /// A recorded whole hand-over of the electric heater, with hot-water preparation.
    const EXAMPLE: &str = include_str!("../tests/handover_example.json");

    /// Every port bound to another name's position would feed the step another value: the mode as a demand, or a
    /// tank temperature as a supply aim. Writing a distinct round value at each name and reading it back catches a
    /// swapped or missing binding, for inputs and outputs alike.
    #[test]
    fn the_ports_bind_to_their_names_in_the_handover() {
        let handover = Handover::parse(EXAMPLE).expect("parses");
        let ports = Ports::bind(&handover, true).expect("binds");
        let hot_water = ports.hot_water_inputs.expect("the example prepares hot water");
        let mut values = vec![0.0; handover.input_names.len()];
        for (number, (port, name)) in [
            (ports.inputs.heating_mode, "HeatingMode"),
            (ports.inputs.delta_temperature_for_dhw, "DeltaTemperatureNeededForDHW"),
            (ports.inputs.theoretical_thermal_building_power, "TheoreticalHeatingDemand"),
            (ports.inputs.theoretical_thermal_building_energy, "TheoreticalHeatingEnergyDemand"),
            (hot_water.supply_temperature_set_for_dhw_in_celsius, "SupplyTemperatureSetForDHWInCelsius"),
            (hot_water.water_input_temperature_dhw, "WaterInputTemperatureDhw"),
            (hot_water.water_input_mass_flow_dhw, "WaterInputMassFlowRateReturningDhw"),
        ]
        .into_iter()
        .enumerate()
        {
            assert_eq!(port.name, name);
            let index = handover.input_names.iter().position(|candidate| candidate == name).expect("declared");
            let value = number as f64 + 0.5;
            values[index] = value;
            assert_eq!(read(port, &values), value, "{name}");
        }
        let mut outputs = Outputs::new(handover.output_names.len());
        for (number, (port, name)) in [
            (ports.outputs.thermal_output_power_sh, "ThermalOutputShPower"),
            (ports.outputs.thermal_output_energy_sh, "ThermalOutputShEnergy"),
            (ports.outputs.electric_output_power_sh, "ElectricOutputShPower"),
            (ports.outputs.electric_output_energy_sh, "ElectricOutputShEnergy"),
            (ports.outputs.water_mass_flow_dhw_output, "WaterOutputDhwMassFlowRate"),
            (ports.outputs.water_output_temperature_dhw, "WaterOutputDhwTemperature"),
            (ports.outputs.thermal_output_power_dhw, "ThermalOutputDhwPower"),
            (ports.outputs.thermal_output_energy_dhw, "ThermalOutputDhwEnergy"),
            (ports.outputs.electric_output_power_dhw, "ElectricOutputDhwPower"),
            (ports.outputs.electric_output_energy_dhw, "ElectricOutputDhwEnergy"),
        ]
        .into_iter()
        .enumerate()
        {
            assert_eq!(port.name, name);
            let value = number as f64 + 10.5;
            outputs.set(port, value);
            let index = handover.output_names.iter().position(|candidate| candidate == name).expect("declared");
            assert_eq!(outputs.values()[index], Some(value), "{name}");
        }
    }

    /// An unwired input that read its place in the value vector anyway would run a mode the controller never asked
    /// for: Python's `get_input_value` gives 0.0 for a port with no source, whatever the value beside it.
    #[test]
    fn an_unwired_input_reads_zero() {
        let mut value: Value = serde_json::from_str(EXAMPLE).expect("example");
        value["connected_inputs"][0] = json!(false);
        let handover = Handover::parse(&value.to_string()).expect("parses");
        let ports = Ports::bind(&handover, true).expect("binds");
        let mut inputs = vec![0.0; handover.input_names.len()];
        inputs[0] = 99.0;
        assert_eq!(read(ports.inputs.heating_mode, &inputs), 0.0);
    }

    /// A heater without hot-water preparation that still bound the three DHW inputs would read a set temperature the
    /// Python class never declared, and would give an idle hot-water circuit the tank's return instead of 0 °C.
    #[test]
    fn hot_water_ports_are_bound_only_when_the_configuration_declares_them() {
        let mut value: Value = serde_json::from_str(EXAMPLE).expect("example");
        let common = value["input_names"].as_array().expect("input names")[..4].to_vec();
        value["input_names"] = json!(common);
        value["connected_inputs"] = json!([true, true, true, true]);
        value["config"]["with_domestic_hot_water_preparation"] = json!(false);
        let handover = Handover::parse(&value.to_string()).expect("parses");
        let ports = Ports::bind(&handover, false).expect("binds");
        assert!(ports.hot_water_inputs.is_none());
        assert!(ports.return_temperature_channel().is_none());
    }
}
