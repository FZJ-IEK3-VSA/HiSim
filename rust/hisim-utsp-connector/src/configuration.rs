//! `hisim/components/configuration.py`: the constants the occupancy's warm-water branch reads there.
//!
//! `UtspLpgConnector.i_simulate` reads three attributes of `HouseholdWarmWaterDemandConfig` and the heat capacity
//! `PhysicsConfig.get_properties_for_energy_carrier(WATER)` returns. `utsp_connector_extra` carries them, as floats,
//! in the hand-over's `warm_water` object; the twin reads them there instead of repeating the Python class
//! attributes. Strict JSON writes a non-finite float as `null`, which [`Fields::f64_or_nan`] reads as a NaN.

use hisim_twin::{Fields, Refusal};

/// The four warm-water constants of `hisim/components/configuration.py` the step computes with.
#[derive(Debug, Clone, Copy)]
pub struct WarmWaterConfig {
    /// `HouseholdWarmWaterDemandConfig.ww_temperature_demand`: the temperature the household wants, in °C.
    pub ww_temperature_demand_in_celsius: f64,
    /// `HouseholdWarmWaterDemandConfig.freshwater_temperature`: the water to heat up, in °C.
    pub freshwater_temperature_in_celsius: f64,
    /// `HouseholdWarmWaterDemandConfig.temperature_difference_cold`: the return's difference to the fresh water,
    /// in K; its sum with the fresh water's temperature is the water going back to the storage.
    pub temperature_difference_cold_in_kelvin: f64,
    /// `PhysicsConfig`'s water property `specific_heat_capacity_in_joule_per_kg_per_kelvin`, in J/(kg·K), the
    /// factor of the divisor of the branch's mass flow.
    pub specific_heat_capacity_of_water_in_joule_per_kg_per_kelvin: f64,
}

impl WarmWaterConfig {
    /// Read the four constants from the hand-over's `warm_water` object.
    ///
    /// # Errors
    /// A `ValueError` refusal if a constant is missing or is neither a number nor `null`.
    pub fn from_fields(fields: &Fields) -> Result<Self, Refusal> {
        Ok(Self {
            ww_temperature_demand_in_celsius: fields.f64_or_nan("ww_temperature_demand_in_celsius")?,
            freshwater_temperature_in_celsius: fields.f64_or_nan("freshwater_temperature_in_celsius")?,
            temperature_difference_cold_in_kelvin: fields.f64_or_nan("temperature_difference_cold_in_kelvin")?,
            specific_heat_capacity_of_water_in_joule_per_kg_per_kelvin: fields
                .f64_or_nan("specific_heat_capacity_of_water_in_joule_per_kg_per_kelvin")?,
        })
    }
}
