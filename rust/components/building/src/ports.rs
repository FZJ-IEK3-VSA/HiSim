//! The building's ports, by the Python attribute names of `Building.__init__` (without the `_channel` suffix),
//! bound to their positions in the hand-over once.
//!
//! Each port name is written once: `building_ports!` turns it into a constant the declaration
//! reuses and into the field name `input_ports!` / `output_ports!` binds. The step reads six of the named inputs; the
//! weather irradiances belong to the solar-gain producer, which stays in Python, and the two energy-port inputs only
//! book the two directions of the delivered heat. The inputs a device grows on the building are dynamic:
//! [`crate::dynamic_component`] derives them from the ports as wired, in the channel's summation order. Every output
//! below is one the step sets in every pass.

/// Declare a struct of the building's ports and one constant per port name.
///
/// The shared crate's macro needs a literal for each port. This wrapper writes the literal once and gives the
/// declaration the same spelling as a constant, so a renamed port cannot leave one of the two behind.
macro_rules! building_ports {
    (
        $ports_macro:ident,
        $(#[$struct_meta:meta])*
        pub struct $name:ident {
            $(
                $(#[$field_meta:meta])*
                $field:ident : required $port:literal => $constant:ident
            ),* $(,)?
        }
    ) => {
        $(
            $(#[$field_meta])*
            pub const $constant: &str = $port;
        )*
        hisim_component::$ports_macro! {
            $(#[$struct_meta])*
            pub struct $name {
                $(
                    $(#[$field_meta])*
                    $field: required $port,
                )*
            }
        }
    };
}

building_ports! {
    input_ports,
    /// The inputs `Building.__init__` declares in every configuration.
    pub struct BuildingInputs {
        /// `ThermalPowerDelivered`: the heating or cooling delivered to the zone, in W.
        thermal_power_delivered: required "ThermalPowerDelivered" => THERMAL_POWER_DELIVERED,
        /// `ThermalPowerCHP`: the heat a CHP delivers to the zone, in W.
        thermal_power_chp: required "ThermalPowerCHP" => THERMAL_POWER_CHP,
        /// `HeatReceivedInWatt`: the energy port booking the heating direction, in W.
        heat_received: required "HeatReceivedInWatt" => HEAT_RECEIVED_IN_WATT,
        /// `HeatRemovedByCoolingInWatt`: the energy port booking the cooling direction, in W.
        heat_removed_by_cooling: required "HeatRemovedByCoolingInWatt" => HEAT_REMOVED_BY_COOLING_IN_WATT,
        /// `Altitude`: the sun's altitude, in degrees, read by the solar-gain producer.
        altitude: required "Altitude" => ALTITUDE,
        /// `Azimuth`: the sun's azimuth, in degrees, read by the solar-gain producer.
        azimuth: required "Azimuth" => AZIMUTH,
        /// `ApparentZenith`: the sun's apparent zenith, in degrees, read by the solar-gain producer.
        apparent_zenith: required "ApparentZenith" => APPARENT_ZENITH,
        /// `DirectNormalIrradiance`: direct normal irradiance, in W/m², read by the solar-gain producer.
        direct_normal_irradiance: required "DirectNormalIrradiance" => DIRECT_NORMAL_IRRADIANCE,
        /// `DirectNormalIrradianceExtra`: extraterrestrial irradiance, in W/m², read by the solar-gain producer.
        direct_normal_irradiance_extra: required "DirectNormalIrradianceExtra" => DIRECT_NORMAL_IRRADIANCE_EXTRA,
        /// `DiffuseHorizontalIrradiance`: diffuse irradiance, in W/m², read by the solar-gain producer.
        diffuse_horizontal_irradiance: required "DiffuseHorizontalIrradiance" => DIFFUSE_HORIZONTAL_IRRADIANCE,
        /// `GlobalHorizontalIrradiance`: global irradiance, in W/m², read by the solar-gain producer.
        global_horizontal_irradiance: required "GlobalHorizontalIrradiance" => GLOBAL_HORIZONTAL_IRRADIANCE,
        /// `TemperatureOutside`: the outside air temperature in °C.
        temperature_outside: required "TemperatureOutside" => TEMPERATURE_OUTSIDE,
        /// `HeatingByResidents`: the occupants' body heat, in W.
        occupancy_heat_gain: required "HeatingByResidents" => HEATING_BY_RESIDENTS,
        /// `HeatingByDevices`: the occupancy's appliance heat, in W.
        device_heat_gain: required "HeatingByDevices" => HEATING_BY_DEVICES,
        /// `BuildingTemperatureModifierInKelvin`: the energy manager's setpoint offset, in K.
        building_temperature_modifier: required "BuildingTemperatureModifierInKelvin" => BUILDING_TEMPERATURE_MODIFIER_IN_KELVIN,
    }
}

building_ports! {
    output_ports,
    /// The outputs `Building.__init__` and `add_energy_port_outputs` declare, all set by `i_simulate`.
    pub struct BuildingOutputs {
        /// `TemperatureMeanThermalMass`: the step's mean thermal mass temperature, in °C.
        thermal_mass_temperature: required "TemperatureMeanThermalMass" => TEMPERATURE_MEAN_THERMAL_MASS,
        /// `TemperatureInternalSurface`: the internal surface node's temperature, in °C.
        internal_surface_temperature: required "TemperatureInternalSurface" => TEMPERATURE_INTERNAL_SURFACE,
        /// `TemperatureIndoorAir`: the indoor air node's temperature, in °C, after airing.
        indoor_air_temperature: required "TemperatureIndoorAir" => TEMPERATURE_INDOOR_AIR,
        /// `TemperatureIndoorAirAtStartOfStepInCelsius`: the air temperature the step started from, in °C.
        indoor_air_temperature_at_start_of_step: required "TemperatureIndoorAirAtStartOfStepInCelsius" => TEMPERATURE_INDOOR_AIR_AT_START_OF_STEP_IN_CELSIUS,
        /// `TotalThermalPowerToResidence`: the gains and delivered heat of the step, in W.
        total_thermal_power_to_residence: required "TotalThermalPowerToResidence" => TOTAL_THERMAL_POWER_TO_RESIDENCE,
        /// `SolarGainThroughWindows`: the solar gain of this timestep, in W.
        solar_gain_through_windows: required "SolarGainThroughWindows" => SOLAR_GAIN_THROUGH_WINDOWS,
        /// `InternalHeatGainsFromOccupancy`: the residents' and occupancy's devices' gains, in W.
        internal_heat_gains_from_residents_and_devices: required "InternalHeatGainsFromOccupancy" => INTERNAL_HEAT_GAINS_FROM_OCCUPANCY,
        /// `TheoreticalThermalBuildingDemand`: the signed theoretical heating or cooling demand, in W.
        theoretical_thermal_building_demand: required "TheoreticalThermalBuildingDemand" => THEORETICAL_THERMAL_BUILDING_DEMAND,
        /// `TheoreticalThermalEnergyBuildingDemand`: the signed demand of the step, in Wh.
        theoretical_thermal_energy_building_demand: required "TheoreticalThermalEnergyBuildingDemand" => THEORETICAL_THERMAL_ENERGY_BUILDING_DEMAND,
        /// `TheoreticalHeatingDemand`: the demand's heating part, in W, never negative.
        theoretical_heating_demand: required "TheoreticalHeatingDemand" => THEORETICAL_HEATING_DEMAND,
        /// `TheoreticalHeatingEnergyDemand`: the heating part of the step's energy, in Wh.
        theoretical_heating_energy_demand: required "TheoreticalHeatingEnergyDemand" => THEORETICAL_HEATING_ENERGY_DEMAND,
        /// `TheoreticalCoolingDemand`: the demand's cooling part, in W, never positive.
        theoretical_cooling_demand: required "TheoreticalCoolingDemand" => THEORETICAL_COOLING_DEMAND,
        /// `TheoreticalCoolingEnergyDemand`: the cooling part of the step's energy, in Wh.
        theoretical_cooling_energy_demand: required "TheoreticalCoolingEnergyDemand" => THEORETICAL_COOLING_ENERGY_DEMAND,
        /// `HeatFluxToThermalMass`: the gains given to the thermal mass node, in W.
        heat_flow_rate_to_thermal_mass_node: required "HeatFluxToThermalMass" => HEAT_FLUX_TO_THERMAL_MASS,
        /// `HeatFluxToInternalSurface`: the gains given to the internal surface node, in W.
        heat_flow_rates_to_internal_surface_node: required "HeatFluxToInternalSurface" => HEAT_FLUX_TO_INTERNAL_SURFACE,
        /// `TotalThermalMassHeatFlux`: the equivalent flux of the Crank-Nicolson solve, in W.
        total_heat_flow_rates_thermal_mass: required "TotalThermalMassHeatFlux" => TOTAL_THERMAL_MASS_HEAT_FLUX,
        /// `OpenWindow`: 1 when the occupants air the room in this step, 0 otherwise.
        open_window: required "OpenWindow" => OPEN_WINDOW,
        /// `TemperatureUnheatedCellarInCelsius`: the temperature below the heated zone, in °C.
        unheated_cellar_temperature: required "TemperatureUnheatedCellarInCelsius" => TEMPERATURE_UNHEATED_CELLAR_IN_CELSIUS,
        /// `HeatReleasedByDevicesInWatt`: the sum of the device-heat channel's inputs, in W.
        heat_released_by_devices: required "HeatReleasedByDevicesInWatt" => HEAT_RELEASED_BY_DEVICES_IN_WATT,
        /// `VentilationLossInWatt`: `H_ve` times the air node's temperature difference to the outside, in W.
        ventilation_loss: required "VentilationLossInWatt" => VENTILATION_LOSS_IN_WATT,
        /// `TransmissionLossWindowsAndDoorsInWatt`: `H_tr_w` times the surface node's difference, in W.
        transmission_loss_windows_and_doors: required "TransmissionLossWindowsAndDoorsInWatt" => TRANSMISSION_LOSS_WINDOWS_AND_DOORS_IN_WATT,
        /// `TransmissionLossOpaqueInWatt`: `H_tr_em` times the mean mass temperature's difference, in W.
        transmission_loss_opaque: required "TransmissionLossOpaqueInWatt" => TRANSMISSION_LOSS_OPAQUE_IN_WATT,
        /// `GainsLostThroughWindowsInWatt`: the gains on the window surfaces, which reach no node, in W.
        gains_lost_through_windows: required "GainsLostThroughWindowsInWatt" => GAINS_LOST_THROUGH_WINDOWS_IN_WATT,
        /// `ThermalMassStoredEnergyIncreaseInWattHour`: the mass's change of stored heat, in Wh.
        thermal_mass_stored_energy_increase: required "ThermalMassStoredEnergyIncreaseInWattHour" => THERMAL_MASS_STORED_ENERGY_INCREASE_IN_WATT_HOUR,
    }
}
