//! `GenericBoiler.__init__`'s inputs and outputs, by their Python field names, bound to the hand-over's positions once.
//!
//! Every port exists in every configuration. Which inputs are wired decides whether a requested part-load ratio is read
//! or requests the whole step; the values of unwired inputs still arrive in the call's list.

use hisim_component::{InputPort, OutputPort};

hisim_component::input_ports! {
    /// The twelve inputs `GenericBoiler` and its two `PartLoadCommand`s declare, in their declaration order.
    pub struct GenericBoilerInputs {
        /// `control_signal_channel`: the burner's commanded share of its maximal power.
        control_signal: required "ControlSignal",
        /// `operating_mode_channel`: off, space heating or domestic hot water.
        operating_mode: required "OperatingMode",
        /// `temperature_delta_channel`: the lift the controller asks for, in K.
        temperature_delta: required "TemperatureDelta",
        /// `supply_temperature_set_for_dhw_in_celsius_channel`: the hot-water supply's set temperature, in °C.
        supply_temperature_set_for_dhw_in_celsius: required "SupplyTemperatureSetForDHWInCelsius",
        /// `dhw_part_load_command.requested_ratio_channel`: the hot-water charge's requested ratio.
        requested_part_load_ratio_dhw: required "RequestedPartLoadRatioDhw",
        /// `space_heating_part_load_command.requested_ratio_channel`: the space-heating charge's requested ratio.
        requested_part_load_ratio_sh: required "RequestedPartLoadRatioSh",
        /// `control_signal_for_space_heating_remainder_channel`: the remainder's control signal.
        control_signal_for_space_heating_remainder: required "ControlSignalForSpaceHeatingRemainder",
        /// `temperature_delta_for_space_heating_remainder_channel`: the remainder's lift, in K.
        temperature_delta_for_space_heating_remainder: required "TemperatureDeltaForSpaceHeatingRemainderInKelvin",
        /// `water_input_temperature_sh_channel`: the space-heating circuit's return, in °C.
        water_input_temperature_sh: required "WaterInputTemperatureSh",
        /// `water_input_mass_flow_sh_channel`: the space-heating loop's arriving flow, in kg/s.
        water_input_mass_flow_sh: required "WaterInputMassFlowSh",
        /// `water_input_temperature_dhw_channel`: the hot-water circuit's return, in °C.
        water_input_temperature_dhw: required "WaterInputTemperatureDhw",
        /// `water_input_mass_flow_dhw_channel`: the hot-water loop's returning flow, in kg/s.
        water_input_mass_flow_dhw: required "WaterInputMassFlowDhw",
    }
}

hisim_component::output_ports! {
    /// The fourteen outputs `GenericBoiler` and its two `PartLoadCommand`s declare, in their declaration order.
    pub struct GenericBoilerOutputs {
        /// `dhw_part_load_command.actual_ratio_channel`: the hot-water charge's actual ratio.
        actual_part_load_ratio_dhw: required "ActualPartLoadRatioDhw",
        /// `space_heating_part_load_command.actual_ratio_channel`: the space-heating charge's actual ratio.
        actual_part_load_ratio_sh: required "ActualPartLoadRatioSh",
        /// `total_fuel_input_power_channel`: both circuits' fuel power, in W.
        total_fuel_consumption: required "TotalFuelConsumption",
        /// `water_output_mass_flow_sh_channel`: the space-heating circuit's flow, in kg/s.
        water_output_mass_flow_sh: required "WaterOutputMassFlowSh",
        /// `water_output_temperature_sh_channel`: the space-heating circuit's supply, in °C.
        water_output_temperature_sh: required "WaterOutputTemperatureSh",
        /// `energy_demand_sh_channel`: the space-heating circuit's fuel energy, in Wh.
        energy_demand_sh: required "EnergyDemandSh",
        /// `thermal_output_power_sh_channel`: the space-heating circuit's heat, in W.
        thermal_output_power_sh: required "ThermalOutputPowerSh",
        /// `thermal_output_energy_sh_channel`: the space-heating circuit's heat, in Wh.
        thermal_output_energy_sh: required "ThermalOutputEnergySh",
        /// `water_output_mass_flow_dhw_channel`: the hot-water circuit's flow, in kg/s.
        water_output_mass_flow_dhw: required "WaterOutputMassFlowDhw",
        /// `water_output_temperature_dhw_channel`: the hot-water circuit's supply, in °C.
        water_output_temperature_dhw: required "WaterOutputTemperatureDhw",
        /// `energy_demand_dhw_channel`: the hot-water circuit's fuel energy, in Wh.
        energy_demand_dhw: required "EnergyDemandDhw",
        /// `thermal_output_power_dhw_channel`: the hot-water circuit's heat, in W.
        thermal_output_power_dhw: required "ThermalOutputPowerDhw",
        /// `thermal_output_energy_dhw_channel`: the hot-water circuit's heat, in Wh.
        thermal_output_energy_dhw: required "ThermalOutputEnergyDhw",
        /// `combustion_heat_loss_channel`: both circuits' fuel power that did not become heat, in W.
        combustion_heat_loss: required "CombustionHeatLoss",
    }
}

/// `BoilerCircuitChannels`: the return input and the six outputs of one of the boiler's two water circuits.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct BoilerCircuitChannels {
    /// `return_temperature`: the circuit's return temperature, in °C.
    pub return_temperature: InputPort,
    /// `supply_temperature`: the circuit's supply temperature, in °C.
    pub supply_temperature: OutputPort,
    /// `mass_flow`: the circuit's mass flow, in kg/s.
    pub mass_flow: OutputPort,
    /// `thermal_power`: the heat the circuit's water carries, in W.
    pub thermal_power: OutputPort,
    /// `thermal_energy`: the heat of the step, in Wh.
    pub thermal_energy: OutputPort,
    /// `fuel_energy`: the fuel energy the circuit burnt in the step, in Wh.
    pub fuel_energy: OutputPort,
}

impl BoilerCircuitChannels {
    /// `GenericBoiler.space_heating_circuit`: the space-heating circuit's six channels.
    pub fn space_heating(inputs: &GenericBoilerInputs, outputs: &GenericBoilerOutputs) -> Self {
        Self {
            return_temperature: inputs.water_input_temperature_sh,
            supply_temperature: outputs.water_output_temperature_sh,
            mass_flow: outputs.water_output_mass_flow_sh,
            thermal_power: outputs.thermal_output_power_sh,
            thermal_energy: outputs.thermal_output_energy_sh,
            fuel_energy: outputs.energy_demand_sh,
        }
    }

    /// `GenericBoiler.hot_water_circuit`: the hot-water circuit's six channels.
    pub fn hot_water(inputs: &GenericBoilerInputs, outputs: &GenericBoilerOutputs) -> Self {
        Self {
            return_temperature: inputs.water_input_temperature_dhw,
            supply_temperature: outputs.water_output_temperature_dhw,
            mass_flow: outputs.water_output_mass_flow_dhw,
            thermal_power: outputs.thermal_output_power_dhw,
            thermal_energy: outputs.thermal_output_energy_dhw,
            fuel_energy: outputs.energy_demand_dhw,
        }
    }
}
