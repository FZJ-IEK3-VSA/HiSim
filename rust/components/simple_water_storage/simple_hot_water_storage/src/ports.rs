//! The ports of `SimpleHotWaterStorage` (`hisim/components/simple_water_storage.py`), bound to their positions in
//! the hand-over's input and output lists once, at construction.
//!
//! Fields keep the Python channel attribute names without the `_channel` suffix. The buffer declares the four
//! generator inputs only when it stands parallel to its heat source, so they are a separate group held as an
//! `Option`. The three surrounding-temperature inputs are always declared: the configuration's installation location
//! picks one of them by `SURROUNDING_TEMPERATURE_INPUT_BY_LOCATION`, and the other two are read by nobody.
//!
//! Each port's Python field name is written once below: `=> CONSTANT` makes it both the constant the declaration names
//! and the field the step binds, so `Component::declare` and the port bindings cannot drift.

use hisim_component::OutputPort;

use crate::NUMBER_OF_CIRCUITS;

hisim_component::input_ports! {
    /// The inputs every buffer declares, in the order `SimpleHotWaterStorage.__init__` declares them.
    pub struct StorageInputs {
        /// `WaterTemperatureFromHeatDistribution`: the distribution system's return, in °C.
        water_temperature_heat_distribution_system_input: required "WaterTemperatureFromHeatDistribution" => WATER_TEMPERATURE_FROM_HEAT_DISTRIBUTION,
        /// `WaterMassFlowRateFromHeatDistributionSystem`: the distribution system's flow, in kg/s.
        water_mass_flow_rate_heat_distribution_system_input: required "WaterMassFlowRateFromHeatDistributionSystem" => WATER_MASS_FLOW_RATE_FROM_HEAT_DISTRIBUTION_SYSTEM,
        /// `State`: the mass-mixing path's controller state, 0 or 1; unconnected reads 0.0.
        state: required "State" => STATE,
        /// `IndoorAirTemperatureInCelsius`: the surroundings of a buffer in the heated zone, in °C.
        indoor_air_temperature_in_celsius: required "IndoorAirTemperatureInCelsius" => INDOOR_AIR_TEMPERATURE_IN_CELSIUS,
        /// `UnheatedCellarTemperatureInCelsius`: the surroundings of a buffer in an unheated space, in °C.
        unheated_cellar_temperature_in_celsius: required "UnheatedCellarTemperatureInCelsius" => UNHEATED_CELLAR_TEMPERATURE_IN_CELSIUS,
        /// `OutsideAirTemperatureInCelsius`: the surroundings of a buffer outdoors, in °C.
        outside_air_temperature_in_celsius: required "OutsideAirTemperatureInCelsius" => OUTSIDE_AIR_TEMPERATURE_IN_CELSIUS,
    }
}

hisim_component::input_ports! {
    /// The four generator inputs, declared only when the buffer is parallel to its heat source.
    ///
    /// The secondary generator's two inputs may be unconnected: `stsv.get_input_value` then reads 0.0, which is a
    /// circuit with no flow.
    pub struct GeneratorInputs {
        /// `WaterTemperatureFromHeatGenerator`: the primary generator's supply, in °C.
        water_temperature_heat_generator_input: required "WaterTemperatureFromHeatGenerator" => WATER_TEMPERATURE_FROM_HEAT_GENERATOR,
        /// `WaterMassFlowRateFromHeatGenerator`: the primary generator's flow, in kg/s.
        water_mass_flow_rate_heat_generator_input: required "WaterMassFlowRateFromHeatGenerator" => WATER_MASS_FLOW_RATE_FROM_HEAT_GENERATOR,
        /// `WaterTemperatureFromSecondaryHeatGenerator`: the second generator's supply, in °C.
        water_temperature_secondary_heat_generator_input: required "WaterTemperatureFromSecondaryHeatGenerator" => WATER_TEMPERATURE_FROM_SECONDARY_HEAT_GENERATOR,
        /// `WaterMassFlowRateFromSecondaryHeatGenerator`: the second generator's flow, in kg/s.
        water_mass_flow_rate_secondary_heat_generator_input: required "WaterMassFlowRateFromSecondaryHeatGenerator" => WATER_MASS_FLOW_RATE_FROM_SECONDARY_HEAT_GENERATOR,
    }
}

hisim_component::output_ports! {
    /// The outputs every buffer declares, in the order `SimpleHotWaterStorage.__init__` declares them.
    pub struct StorageOutputs {
        /// `WaterTemperatureToHeatDistribution`: the supply to the distribution system, in °C.
        water_temperature_heat_distribution_system_output: required "WaterTemperatureToHeatDistribution" => WATER_TEMPERATURE_TO_HEAT_DISTRIBUTION,
        /// `WaterTemperatureToHeatGenerator`: the return to the primary generator, in °C.
        water_temperature_heat_generator_output: required "WaterTemperatureToHeatGenerator" => WATER_TEMPERATURE_TO_HEAT_GENERATOR,
        /// `WaterTemperatureToSecondaryHeatGenerator`: the return to the second generator, in °C.
        water_temperature_secondary_heat_generator_output: required "WaterTemperatureToSecondaryHeatGenerator" => WATER_TEMPERATURE_TO_SECONDARY_HEAT_GENERATOR,
        /// `WaterMassFlowRateToHeatGenerator`: the primary generator's flow, passed on in kg/s.
        water_mass_flow_rate_to_heat_generator: required "WaterMassFlowRateToHeatGenerator" => WATER_MASS_FLOW_RATE_TO_HEAT_GENERATOR,
        /// `WaterMassFlowRateToSecondaryHeatGenerator`: the second generator's flow, passed on in kg/s.
        water_mass_flow_rate_to_secondary_heat_generator: required "WaterMassFlowRateToSecondaryHeatGenerator" => WATER_MASS_FLOW_RATE_TO_SECONDARY_HEAT_GENERATOR,
        /// `WaterMassFlowRateToHeatDistributionSystem`: the distribution system's flow, passed on in kg/s.
        water_mass_flow_rate_to_heat_distribution_system: required "WaterMassFlowRateToHeatDistributionSystem" => WATER_MASS_FLOW_RATE_TO_HEAT_DISTRIBUTION_SYSTEM,
        /// `WaterMeanTemperatureInStorage`: the temperature at the start of the step, in °C.
        water_temperature_mean: required "WaterMeanTemperatureInStorage" => WATER_MEAN_TEMPERATURE_IN_STORAGE,
        /// `WaterTemperatureAtStartOfStepInCelsius`: the controllers' sensor, in °C.
        water_temperature_at_start_of_step: required "WaterTemperatureAtStartOfStepInCelsius" => WATER_TEMPERATURE_AT_START_OF_STEP_IN_CELSIUS,
        /// `WaterTemperatureAtEndOfStepInCelsius`: the next step's start temperature, in °C.
        water_temperature_at_end_of_step: required "WaterTemperatureAtEndOfStepInCelsius" => WATER_TEMPERATURE_AT_END_OF_STEP_IN_CELSIUS,
        /// `ThermalEnergyInStorage`: the heat the buffer holds relative to 0 °C, in Wh.
        thermal_energy_in_storage: required "ThermalEnergyInStorage" => THERMAL_ENERGY_IN_STORAGE,
        /// `ThermalEnergyFromHeatGenerator`: the primary circuit's heat over the step, in Wh.
        thermal_energy_from_heat_generator: required "ThermalEnergyFromHeatGenerator" => THERMAL_ENERGY_FROM_HEAT_GENERATOR,
        /// `ThermalEnergyFromSecondaryHeatGenerator`: the secondary circuit's heat over the step, in Wh.
        thermal_energy_from_secondary_heat_generator: required "ThermalEnergyFromSecondaryHeatGenerator" => THERMAL_ENERGY_FROM_SECONDARY_HEAT_GENERATOR,
        /// `ThermalEnergyFromHeatDistribution`: the distribution circuit's heat over the step, in Wh.
        thermal_energy_input_heat_distribution_system: required "ThermalEnergyFromHeatDistribution" => THERMAL_ENERGY_FROM_HEAT_DISTRIBUTION,
        /// `ThermalEnergyIncreaseInStorage`: the change of the heat held over the step, in Wh.
        thermal_energy_increase_in_storage: required "ThermalEnergyIncreaseInStorage" => THERMAL_ENERGY_INCREASE_IN_STORAGE,
        /// `SurroundingTemperatureInCelsius`: the temperature the buffer loses its standby heat to, in °C.
        surrounding_temperature_output: required "SurroundingTemperatureInCelsius" => SURROUNDING_TEMPERATURE_IN_CELSIUS,
        /// `HeatToHeatedZoneInWatt`: the standby heat released into the heated zone, in W.
        heat_to_heated_zone: required "HeatToHeatedZoneInWatt" => HEAT_TO_HEATED_ZONE_IN_WATT,
        /// `HeatLossInWatt`: the standby heat lost out of the house, in W.
        heat_loss: required "HeatLossInWatt" => HEAT_LOSS_IN_WATT,
        /// `ThermalPowerConsumptionHeatDistribution`: the distribution circuit's heat over the step, in W.
        thermal_power_heat_distribution: required "ThermalPowerConsumptionHeatDistribution" => THERMAL_POWER_CONSUMPTION_HEAT_DISTRIBUTION,
        /// `ThermalPowerFromHeatGenerator`: the primary circuit's heat over the step, in W.
        thermal_power_from_heat_generator: required "ThermalPowerFromHeatGenerator" => THERMAL_POWER_FROM_HEAT_GENERATOR,
        /// `ThermalPowerFromSecondaryHeatGenerator`: the secondary circuit's heat over the step, in W.
        thermal_power_from_secondary_heat_generator: required "ThermalPowerFromSecondaryHeatGenerator" => THERMAL_POWER_FROM_SECONDARY_HEAT_GENERATOR,
    }
}

hisim_component::output_ports! {
    /// The three end temperatures had one circuit exchanged nothing, a tuple of channels in Python.
    pub struct EndOfStepWithoutCircuitOutputs {
        /// `WaterTemperatureAtEndOfStepWithoutHeatGeneratorInCelsius`, in °C.
        without_heat_generator: required "WaterTemperatureAtEndOfStepWithoutHeatGeneratorInCelsius" => WATER_TEMPERATURE_AT_END_OF_STEP_WITHOUT_HEAT_GENERATOR_IN_CELSIUS,
        /// `WaterTemperatureAtEndOfStepWithoutSecondaryHeatGeneratorInCelsius`, in °C.
        without_secondary_heat_generator: required "WaterTemperatureAtEndOfStepWithoutSecondaryHeatGeneratorInCelsius" => WATER_TEMPERATURE_AT_END_OF_STEP_WITHOUT_SECONDARY_HEAT_GENERATOR_IN_CELSIUS,
        /// `WaterTemperatureAtEndOfStepWithoutHeatDistributionInCelsius`, in °C.
        without_heat_distribution: required "WaterTemperatureAtEndOfStepWithoutHeatDistributionInCelsius" => WATER_TEMPERATURE_AT_END_OF_STEP_WITHOUT_HEAT_DISTRIBUTION_IN_CELSIUS,
    }
}

impl EndOfStepWithoutCircuitOutputs {
    /// The three channels in the Python tuple's order: primary generator, secondary generator, distribution.
    pub fn as_array(self) -> [OutputPort; NUMBER_OF_CIRCUITS] {
        [self.without_heat_generator, self.without_secondary_heat_generator, self.without_heat_distribution]
    }
}
