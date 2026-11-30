//! The four values of `BuildingInformation` (`hisim/components/building/information.py`) the building's step reads.
//!
//! Python builds `my_building_information` in `Building.__init__` from the configuration and the TABULA row; the
//! hand-over's attributes hold the results. The twin reads those values and does not repeat the lookup, the scaling
//! or the sizing: like the conductances of `build()`, they are frozen inputs of the step.

use hisim_component::{Fields, Refusal};

/// The path prefix of `Building.my_building_information` in the hand-over's attributes.
const PREFIX: &str = "my_building_information.";

/// The effective mass area, all internal surface area, heat capacity and conditioned floor area of the building.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct BuildingInformation {
    /// `A_m`, the effective mass area in m²: the share of the gains (C.2, C.3) given to the thermal mass node.
    pub effective_mass_area_in_m2: f64,
    /// `A_t`, the total internal surface area in m²: the denominator of the gain split (C.2, C.3).
    pub total_internal_surface_area_in_m2: f64,
    /// `C_m`, the heat capacity of the thermal mass in J/K: the mass's temperature change over a step.
    pub thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin: f64,
    /// The scaled conditioned floor area in m²: the trial heating power of the demand's second step (C.4.2).
    pub scaled_conditioned_floor_area_in_m2: f64,
}

impl BuildingInformation {
    /// Read the four results of `BuildingInformation` from the hand-over's attributes.
    ///
    /// # Errors
    /// A `ValueError` refusal for a value the hand-over lacks or does not hold as a number.
    pub fn from_attributes(attributes: &Fields) -> Result<Self, Refusal> {
        let value = |name: &str| attributes.f64(&format!("{PREFIX}{name}"));
        Ok(Self {
            effective_mass_area_in_m2: value("effective_mass_area_in_m2")?,
            total_internal_surface_area_in_m2: value("total_internal_surface_area_in_m2")?,
            thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin: value(
                "thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin",
            )?,
            scaled_conditioned_floor_area_in_m2: value("scaled_conditioned_floor_area_in_m2")?,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A missing TABULA result must fail at construction instead of silently changing the gain split.
    #[test]
    fn the_four_values_come_from_the_attributes() {
        let json = r#"{
            "my_building_information.effective_mass_area_in_m2": 303.0,
            "my_building_information.total_internal_surface_area_in_m2": 545.4,
            "my_building_information.thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin": 19998000.0,
            "my_building_information.scaled_conditioned_floor_area_in_m2": 121.2
        }"#;
        let fields: Fields = serde_json::from_str(json).expect("an object of attributes");
        let information = BuildingInformation::from_attributes(&fields).expect("reads");
        assert_eq!(information.effective_mass_area_in_m2, 303.0);
        assert_eq!(information.scaled_conditioned_floor_area_in_m2, 121.2);
        let incomplete: Fields =
            serde_json::from_str(r#"{"my_building_information.effective_mass_area_in_m2": 303.0}"#)
                .expect("an incomplete object");
        let error = BuildingInformation::from_attributes(&incomplete).expect_err("missing");
        assert!(error.message.contains("total_internal_surface_area_in_m2"), "{error}");
    }
}
