//! The part of `hisim/loadtypes.py` the electricity meter's step uses: `DistrictNames.is_district`.
//!
//! A district meter adds two outputs that sum the feeds of its buildings. `ElectricityMeter.i_simulate` asks
//! `DistrictNames.is_district(self.config.component_id.building)` whether to publish them, and `meter_extra` asks
//! the same question when it writes the hand-over's `is_district`. The twin checks the two answers agree once, at
//! construction, so a hand-over whose district flag and configuration disagree fails rather than writing a subset
//! of the outputs.

/// `DistrictNames`: the building names that denote a district rather than a single building.
pub struct DistrictNames;

impl DistrictNames {
    /// The five values of Python's `DistrictNames` enum, in their declaration order.
    pub const VALUES: [&'static str; 5] = ["Quartier", "Bezirk", "District", "Area", "Neighborhood"];

    /// `DistrictNames.is_district`: whether a building's name denotes a district; no building (`None`) never does.
    pub fn is_district(building: Option<&str>) -> bool {
        building.is_some_and(|name| Self::VALUES.contains(&name))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Every district name must add the two outputs, and a plain building or a missing one must not.
    #[test]
    fn every_district_name_is_recognised() {
        for name in DistrictNames::VALUES {
            assert!(DistrictNames::is_district(Some(name)), "{name}");
        }
        assert!(!DistrictNames::is_district(None));
        assert!(!DistrictNames::is_district(Some("BUI1")));
        assert!(!DistrictNames::is_district(Some("district")));
    }
}
