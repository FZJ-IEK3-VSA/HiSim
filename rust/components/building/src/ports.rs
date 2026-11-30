//! The building's ports, by the Python attribute names of `Building.__init__` (without the `_channel` suffix),
//! bound to their positions in the hand-over once.
//!
//! The step reads six of the named inputs; the weather irradiances belong to the solar-gain producer, which stays in
//! Python, and the two energy-port inputs only book the two directions of the delivered heat. The inputs a device
//! grows on the building are dynamic: [`crate::dynamic_component`] binds them by name, in the channel's summation
//! order. Every output below is one the step sets in every pass.

hisim_component::input_ports! {
    /// The inputs `Building.__init__` declares in every configuration.
    pub struct BuildingInputs {
        /// `ThermalPowerDelivered`: the heating or cooling delivered to the zone, in W.
        thermal_power_delivered: required "ThermalPowerDelivered",
        /// `ThermalPowerCHP`: the heat a CHP delivers to the zone, in W.
        thermal_power_chp: required "ThermalPowerCHP",
        /// `HeatReceivedInWatt`: the energy port booking the heating direction, in W.
        heat_received: required "HeatReceivedInWatt",
        /// `HeatRemovedByCoolingInWatt`: the energy port booking the cooling direction, in W.
        heat_removed_by_cooling: required "HeatRemovedByCoolingInWatt",
        /// `Altitude`: the sun's altitude, in degrees, read by the solar-gain producer.
        altitude: required "Altitude",
        /// `Azimuth`: the sun's azimuth, in degrees, read by the solar-gain producer.
        azimuth: required "Azimuth",
        /// `ApparentZenith`: the sun's apparent zenith, in degrees, read by the solar-gain producer.
        apparent_zenith: required "ApparentZenith",
        /// `DirectNormalIrradiance`: direct normal irradiance, in W/m², read by the solar-gain producer.
        direct_normal_irradiance: required "DirectNormalIrradiance",
        /// `DirectNormalIrradianceExtra`: extraterrestrial irradiance, in W/m², read by the solar-gain producer.
        direct_normal_irradiance_extra: required "DirectNormalIrradianceExtra",
        /// `DiffuseHorizontalIrradiance`: diffuse irradiance, in W/m², read by the solar-gain producer.
        diffuse_horizontal_irradiance: required "DiffuseHorizontalIrradiance",
        /// `GlobalHorizontalIrradiance`: global irradiance, in W/m², read by the solar-gain producer.
        global_horizontal_irradiance: required "GlobalHorizontalIrradiance",
        /// `TemperatureOutside`: the outside air temperature in °C.
        temperature_outside: required "TemperatureOutside",
        /// `HeatingByResidents`: the occupants' body heat, in W.
        occupancy_heat_gain: required "HeatingByResidents",
        /// `HeatingByDevices`: the occupancy's appliance heat, in W.
        device_heat_gain: required "HeatingByDevices",
        /// `BuildingTemperatureModifierInKelvin`: the energy manager's setpoint offset, in K.
        building_temperature_modifier: required "BuildingTemperatureModifierInKelvin",
    }
}

hisim_component::output_ports! {
    /// The outputs `Building.__init__` and `add_energy_port_outputs` declare, all set by `i_simulate`.
    pub struct BuildingOutputs {
        /// `TemperatureMeanThermalMass`: the step's mean thermal mass temperature, in °C.
        thermal_mass_temperature: required "TemperatureMeanThermalMass",
        /// `TemperatureInternalSurface`: the internal surface node's temperature, in °C.
        internal_surface_temperature: required "TemperatureInternalSurface",
        /// `TemperatureIndoorAir`: the indoor air node's temperature, in °C, after airing.
        indoor_air_temperature: required "TemperatureIndoorAir",
        /// `TemperatureIndoorAirAtStartOfStepInCelsius`: the air temperature the step started from, in °C.
        indoor_air_temperature_at_start_of_step: required "TemperatureIndoorAirAtStartOfStepInCelsius",
        /// `TotalThermalPowerToResidence`: the gains and delivered heat of the step, in W.
        total_thermal_power_to_residence: required "TotalThermalPowerToResidence",
        /// `SolarGainThroughWindows`: the solar gain of this timestep, in W.
        solar_gain_through_windows: required "SolarGainThroughWindows",
        /// `InternalHeatGainsFromOccupancy`: the residents' and occupancy's devices' gains, in W.
        internal_heat_gains_from_residents_and_devices: required "InternalHeatGainsFromOccupancy",
        /// `TheoreticalThermalBuildingDemand`: the signed theoretical heating or cooling demand, in W.
        theoretical_thermal_building_demand: required "TheoreticalThermalBuildingDemand",
        /// `TheoreticalThermalEnergyBuildingDemand`: the signed demand of the step, in Wh.
        theoretical_thermal_energy_building_demand: required "TheoreticalThermalEnergyBuildingDemand",
        /// `TheoreticalHeatingDemand`: the demand's heating part, in W, never negative.
        theoretical_heating_demand: required "TheoreticalHeatingDemand",
        /// `TheoreticalHeatingEnergyDemand`: the heating part of the step's energy, in Wh.
        theoretical_heating_energy_demand: required "TheoreticalHeatingEnergyDemand",
        /// `TheoreticalCoolingDemand`: the demand's cooling part, in W, never positive.
        theoretical_cooling_demand: required "TheoreticalCoolingDemand",
        /// `TheoreticalCoolingEnergyDemand`: the cooling part of the step's energy, in Wh.
        theoretical_cooling_energy_demand: required "TheoreticalCoolingEnergyDemand",
        /// `HeatFluxToThermalMass`: the gains given to the thermal mass node, in W.
        heat_flow_rate_to_thermal_mass_node: required "HeatFluxToThermalMass",
        /// `HeatFluxToInternalSurface`: the gains given to the internal surface node, in W.
        heat_flow_rates_to_internal_surface_node: required "HeatFluxToInternalSurface",
        /// `TotalThermalMassHeatFlux`: the equivalent flux of the Crank-Nicolson solve, in W.
        total_heat_flow_rates_thermal_mass: required "TotalThermalMassHeatFlux",
        /// `OpenWindow`: 1 when the occupants air the room in this step, 0 otherwise.
        open_window: required "OpenWindow",
        /// `TemperatureUnheatedCellarInCelsius`: the temperature below the heated zone, in °C.
        unheated_cellar_temperature: required "TemperatureUnheatedCellarInCelsius",
        /// `HeatReleasedByDevicesInWatt`: the sum of the device-heat channel's inputs, in W.
        heat_released_by_devices: required "HeatReleasedByDevicesInWatt",
        /// `VentilationLossInWatt`: `H_ve` times the air node's temperature difference to the outside, in W.
        ventilation_loss: required "VentilationLossInWatt",
        /// `TransmissionLossWindowsAndDoorsInWatt`: `H_tr_w` times the surface node's difference, in W.
        transmission_loss_windows_and_doors: required "TransmissionLossWindowsAndDoorsInWatt",
        /// `TransmissionLossOpaqueInWatt`: `H_tr_em` times the mean mass temperature's difference, in W.
        transmission_loss_opaque: required "TransmissionLossOpaqueInWatt",
        /// `GainsLostThroughWindowsInWatt`: the gains on the window surfaces, which reach no node, in W.
        gains_lost_through_windows: required "GainsLostThroughWindowsInWatt",
        /// `ThermalMassStoredEnergyIncreaseInWattHour`: the mass's change of stored heat, in Wh.
        thermal_mass_stored_energy_increase: required "ThermalMassStoredEnergyIncreaseInWattHour",
    }
}

#[cfg(test)]
mod tests {
    use hisim_component::Handover;

    use super::*;

    /// A real hand-over's port names must all bind; a renamed one fails at construction, not in a step.
    #[test]
    fn the_example_handover_binds_every_named_port() {
        let handover = Handover::parse(include_str!("../tests/handover_example.json")).expect("parses");
        BuildingInputs::bind(&handover).expect("the inputs bind");
        BuildingOutputs::bind(&handover).expect("the outputs bind");
    }
}
