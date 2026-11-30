//! The ports of `SimpleHotWaterStorage` (`hisim/components/simple_water_storage.py`), bound to their positions in
//! the hand-over's input and output lists once, at construction.
//!
//! Fields keep the Python channel attribute names without the `_channel` suffix. The buffer declares the four
//! generator inputs only when it stands parallel to its heat source, so they are a separate group held as an
//! `Option`. The three surrounding-temperature inputs are always declared: the configuration's installation location
//! picks one of them by `SURROUNDING_TEMPERATURE_INPUT_BY_LOCATION`, and the other two are read by nobody.

use hisim_component::OutputPort;

use crate::NUMBER_OF_CIRCUITS;

/// `SimpleWaterStorage.IndoorAirTemperatureInCelsius`: the heated zone's start-of-step air temperature, in °C.
pub const INDOOR_AIR_TEMPERATURE_IN_CELSIUS: &str = "IndoorAirTemperatureInCelsius";
/// `SimpleWaterStorage.UnheatedCellarTemperatureInCelsius`: the cellar's temperature, in °C.
pub const UNHEATED_CELLAR_TEMPERATURE_IN_CELSIUS: &str = "UnheatedCellarTemperatureInCelsius";
/// `SimpleWaterStorage.OutsideAirTemperatureInCelsius`: the weather's outside temperature, in °C.
pub const OUTSIDE_AIR_TEMPERATURE_IN_CELSIUS: &str = "OutsideAirTemperatureInCelsius";

hisim_component::input_ports! {
    /// The inputs every buffer declares, in the order `SimpleHotWaterStorage.__init__` declares them.
    pub struct StorageInputs {
        /// `WaterTemperatureFromHeatDistribution`: the distribution system's return, in °C.
        water_temperature_heat_distribution_system_input: required "WaterTemperatureFromHeatDistribution",
        /// `WaterMassFlowRateFromHeatDistributionSystem`: the distribution system's flow, in kg/s.
        water_mass_flow_rate_heat_distribution_system_input: required "WaterMassFlowRateFromHeatDistributionSystem",
        /// `State`: the mass-mixing path's controller state, 0 or 1; unconnected reads 0.0.
        state: required "State",
        /// `IndoorAirTemperatureInCelsius`: the surroundings of a buffer in the heated zone, in °C.
        indoor_air_temperature_in_celsius: required "IndoorAirTemperatureInCelsius",
        /// `UnheatedCellarTemperatureInCelsius`: the surroundings of a buffer in an unheated space, in °C.
        unheated_cellar_temperature_in_celsius: required "UnheatedCellarTemperatureInCelsius",
        /// `OutsideAirTemperatureInCelsius`: the surroundings of a buffer outdoors, in °C.
        outside_air_temperature_in_celsius: required "OutsideAirTemperatureInCelsius",
    }
}

hisim_component::input_ports! {
    /// The four generator inputs, declared only when the buffer is parallel to its heat source.
    ///
    /// The secondary generator's two inputs may be unconnected: `stsv.get_input_value` then reads 0.0, which is a
    /// circuit with no flow.
    pub struct GeneratorInputs {
        /// `WaterTemperatureFromHeatGenerator`: the primary generator's supply, in °C.
        water_temperature_heat_generator_input: required "WaterTemperatureFromHeatGenerator",
        /// `WaterMassFlowRateFromHeatGenerator`: the primary generator's flow, in kg/s.
        water_mass_flow_rate_heat_generator_input: required "WaterMassFlowRateFromHeatGenerator",
        /// `WaterTemperatureFromSecondaryHeatGenerator`: the second generator's supply, in °C.
        water_temperature_secondary_heat_generator_input: required "WaterTemperatureFromSecondaryHeatGenerator",
        /// `WaterMassFlowRateFromSecondaryHeatGenerator`: the second generator's flow, in kg/s.
        water_mass_flow_rate_secondary_heat_generator_input: required "WaterMassFlowRateFromSecondaryHeatGenerator",
    }
}

hisim_component::output_ports! {
    /// The outputs every buffer declares, in the order `SimpleHotWaterStorage.__init__` declares them.
    pub struct StorageOutputs {
        /// `WaterTemperatureToHeatDistribution`: the supply to the distribution system, in °C.
        water_temperature_heat_distribution_system_output: required "WaterTemperatureToHeatDistribution",
        /// `WaterTemperatureToHeatGenerator`: the return to the primary generator, in °C.
        water_temperature_heat_generator_output: required "WaterTemperatureToHeatGenerator",
        /// `WaterTemperatureToSecondaryHeatGenerator`: the return to the second generator, in °C.
        water_temperature_secondary_heat_generator_output: required "WaterTemperatureToSecondaryHeatGenerator",
        /// `WaterMassFlowRateToHeatGenerator`: the primary generator's flow, passed on in kg/s.
        water_mass_flow_rate_to_heat_generator: required "WaterMassFlowRateToHeatGenerator",
        /// `WaterMassFlowRateToSecondaryHeatGenerator`: the second generator's flow, passed on in kg/s.
        water_mass_flow_rate_to_secondary_heat_generator: required "WaterMassFlowRateToSecondaryHeatGenerator",
        /// `WaterMassFlowRateToHeatDistributionSystem`: the distribution system's flow, passed on in kg/s.
        water_mass_flow_rate_to_heat_distribution_system: required "WaterMassFlowRateToHeatDistributionSystem",
        /// `WaterMeanTemperatureInStorage`: the temperature at the start of the step, in °C.
        water_temperature_mean: required "WaterMeanTemperatureInStorage",
        /// `WaterTemperatureAtStartOfStepInCelsius`: the controllers' sensor, in °C.
        water_temperature_at_start_of_step: required "WaterTemperatureAtStartOfStepInCelsius",
        /// `WaterTemperatureAtEndOfStepInCelsius`: the next step's start temperature, in °C.
        water_temperature_at_end_of_step: required "WaterTemperatureAtEndOfStepInCelsius",
        /// `ThermalEnergyInStorage`: the heat the buffer holds relative to 0 °C, in Wh.
        thermal_energy_in_storage: required "ThermalEnergyInStorage",
        /// `ThermalEnergyFromHeatGenerator`: the primary circuit's heat over the step, in Wh.
        thermal_energy_from_heat_generator: required "ThermalEnergyFromHeatGenerator",
        /// `ThermalEnergyFromSecondaryHeatGenerator`: the secondary circuit's heat over the step, in Wh.
        thermal_energy_from_secondary_heat_generator: required "ThermalEnergyFromSecondaryHeatGenerator",
        /// `ThermalEnergyFromHeatDistribution`: the distribution circuit's heat over the step, in Wh.
        thermal_energy_input_heat_distribution_system: required "ThermalEnergyFromHeatDistribution",
        /// `ThermalEnergyIncreaseInStorage`: the change of the heat held over the step, in Wh.
        thermal_energy_increase_in_storage: required "ThermalEnergyIncreaseInStorage",
        /// `SurroundingTemperatureInCelsius`: the temperature the buffer loses its standby heat to, in °C.
        surrounding_temperature_output: required "SurroundingTemperatureInCelsius",
        /// `HeatToHeatedZoneInWatt`: the standby heat released into the heated zone, in W.
        heat_to_heated_zone: required "HeatToHeatedZoneInWatt",
        /// `HeatLossInWatt`: the standby heat lost out of the house, in W.
        heat_loss: required "HeatLossInWatt",
        /// `ThermalPowerConsumptionHeatDistribution`: the distribution circuit's heat over the step, in W.
        thermal_power_heat_distribution: required "ThermalPowerConsumptionHeatDistribution",
        /// `ThermalPowerFromHeatGenerator`: the primary circuit's heat over the step, in W.
        thermal_power_from_heat_generator: required "ThermalPowerFromHeatGenerator",
        /// `ThermalPowerFromSecondaryHeatGenerator`: the secondary circuit's heat over the step, in W.
        thermal_power_from_secondary_heat_generator: required "ThermalPowerFromSecondaryHeatGenerator",
    }
}

hisim_component::output_ports! {
    /// The three end temperatures had one circuit exchanged nothing, a tuple of channels in Python.
    pub struct EndOfStepWithoutCircuitOutputs {
        /// `WaterTemperatureAtEndOfStepWithoutHeatGeneratorInCelsius`, in °C.
        without_heat_generator: required "WaterTemperatureAtEndOfStepWithoutHeatGeneratorInCelsius",
        /// `WaterTemperatureAtEndOfStepWithoutSecondaryHeatGeneratorInCelsius`, in °C.
        without_secondary_heat_generator: required "WaterTemperatureAtEndOfStepWithoutSecondaryHeatGeneratorInCelsius",
        /// `WaterTemperatureAtEndOfStepWithoutHeatDistributionInCelsius`, in °C.
        without_heat_distribution: required "WaterTemperatureAtEndOfStepWithoutHeatDistributionInCelsius",
    }
}

impl EndOfStepWithoutCircuitOutputs {
    /// The three channels in the Python tuple's order: primary generator, secondary generator, distribution.
    pub fn as_array(self) -> [OutputPort; NUMBER_OF_CIRCUITS] {
        [self.without_heat_generator, self.without_secondary_heat_generator, self.without_heat_distribution]
    }
}
