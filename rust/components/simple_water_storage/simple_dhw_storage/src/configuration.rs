//! The part of `hisim/components/configuration.py` the hot-water tank's construction reads:
//! `HouseholdWarmWaterDemandConfig`.
//!
//! `SimpleDHWStorage.build` takes the tap's warm-water temperature and the mains water that refills the tank from
//! this class, not from its own configuration. The three values are plain class attributes in Python; they are
//! constants here, named after them.

/// `HouseholdWarmWaterDemandConfig.freshwater_temperature`: the mains water's temperature, in °C.
pub const FRESHWATER_TEMPERATURE: f64 = 10.0;

/// `HouseholdWarmWaterDemandConfig.ww_temperature_demand`: the warm water the household asks for, in °C.
pub const WW_TEMPERATURE_DEMAND: f64 = 45.0;

/// `HouseholdWarmWaterDemandConfig.temperature_difference_hot`: the tap's approach difference, in K.
pub const TEMPERATURE_DIFFERENCE_HOT: f64 = 5.0;

#[cfg(test)]
mod tests {
    use super::*;

    /// Catches a constant that stops naming `HouseholdWarmWaterDemandConfig`: the tank's tap temperature is the
    /// 45 °C warm-water demand less its 5 K approach difference, and the mains water is at 10 °C.
    #[test]
    fn the_tap_and_mains_temperatures_are_the_warm_water_demand_constants() {
        assert_eq!(WW_TEMPERATURE_DEMAND, 45.0); // source: hisim/components/configuration.py, HouseholdWarmWaterDemandConfig.ww_temperature_demand
        assert_eq!(TEMPERATURE_DIFFERENCE_HOT, 5.0); // source: hisim/components/configuration.py, HouseholdWarmWaterDemandConfig.temperature_difference_hot
        assert_eq!(FRESHWATER_TEMPERATURE, 10.0); // source: hisim/components/configuration.py, HouseholdWarmWaterDemandConfig.freshwater_temperature
        assert_eq!(WW_TEMPERATURE_DEMAND - TEMPERATURE_DIFFERENCE_HOT, 40.0);
    }
}
