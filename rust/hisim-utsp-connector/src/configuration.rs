//! `hisim/components/configuration.py`: the constants the occupancy's warm-water branch reads there.
//!
//! `UtspLpgConnector.i_simulate` reads three attributes of `HouseholdWarmWaterDemandConfig` and the water
//! property `PhysicsConfig.get_properties_for_energy_carrier(WATER)` returns. A whole component carries
//! them as the constants of the Python classes, pinned against Python by a unit test, instead of reading
//! them from a prepared hand-over. The step keeps the four values as doubles, as Python's multiplication
//! with a float does.

/// The four warm-water constants of `hisim/components/configuration.py` the step computes with.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct WarmWaterConfig {
    /// `HouseholdWarmWaterDemandConfig.ww_temperature_demand`: the temperature the household wants, in °C.
    pub ww_temperature_demand_in_celsius: f64,
    /// `HouseholdWarmWaterDemandConfig.freshwater_temperature`: the water to heat up, in °C.
    pub freshwater_temperature_in_celsius: f64,
    /// `HouseholdWarmWaterDemandConfig.temperature_difference_cold`: the return's difference to the fresh
    /// water, in K; its sum with the fresh water's temperature is the water going back to the storage.
    pub temperature_difference_cold_in_kelvin: f64,
    /// `PhysicsConfig`'s water property `specific_heat_capacity_in_joule_per_kg_per_kelvin`, in J/(kg·K),
    /// the factor of the divisor of the branch's mass flow.
    pub specific_heat_capacity_of_water_in_joule_per_kg_per_kelvin: f64,
}

impl WarmWaterConfig {
    /// Python's four class and property values, as the step's doubles read them.
    #[must_use]
    pub fn constants() -> Self {
        Self {
            ww_temperature_demand_in_celsius: 45.0,
            freshwater_temperature_in_celsius: 10.0,
            temperature_difference_cold_in_kelvin: 6.0,
            specific_heat_capacity_of_water_in_joule_per_kg_per_kelvin: 4180.0,
        }
    }
}
