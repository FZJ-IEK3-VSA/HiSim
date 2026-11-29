//! The part of HiSim's `hisim/loadtypes.py` the hot-water tank's step uses: `InstallationLocation`.
//!
//! A tank stands in the heated zone, in an unheated space or outdoors. The location picks the temperature input the
//! tank loses its standby heat against, and decides whether that heat enters the building as a room gain. The
//! configuration names the location; `SimpleWaterStorage.SURROUNDING_TEMPERATURE_INPUT_BY_LOCATION` names the input
//! that follows from it, and this module's enum decides where the standby heat goes.

use hisim_twin::Refusal;

/// Where a device stands, by the string value of Python's `InstallationLocation` member.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum InstallationLocation {
    /// Inside the building's heated envelope: the standby heat becomes a room gain.
    HeatedZone,
    /// Outside the envelope but under the same roof, such as an unheated cellar: the heat leaves the house.
    UnheatedSpace,
    /// In the weather: the heat leaves the house.
    Outdoors,
}

impl InstallationLocation {
    /// Return the location a configuration's wire value names, by the enum member's value or its name.
    ///
    /// `_sizable_decoder` accepts both spellings of a member, so a realized configuration may hold either.
    ///
    /// # Errors
    /// A `ValueError` refusal naming the value if the configuration names none of the three locations; the caller
    /// (`sizing::decode_sized_location`) turns it into the decoder's own refusal, which lists the accepted words.
    pub fn from_name(name: &str) -> Result<Self, Refusal> {
        match name {
            "heated_zone" | "HEATED_ZONE" => Ok(Self::HeatedZone),
            "unheated_space" | "UNHEATED_SPACE" => Ok(Self::UnheatedSpace),
            "outdoors" | "OUTDOORS" => Ok(Self::Outdoors),
            other => Err(Refusal::value_error(format!(
                "The configuration names the installation location {other:?}, which is not heated_zone, \
                 unheated_space or outdoors."
            ))),
        }
    }

    /// Whether the standby heat enters the heated zone: `InstallationLocation.releases_into_heated_zone`, true for
    /// `HEATED_ZONE` only.
    pub fn releases_into_heated_zone(self) -> bool {
        matches!(self, Self::HeatedZone)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A location read as another one would send the standby heat to the wrong output and read the wrong temperature.
    #[test]
    fn the_three_locations_keep_their_names_and_their_heat_destination() {
        assert_eq!(
            InstallationLocation::from_name("heated_zone").expect("a location"),
            InstallationLocation::HeatedZone
        );
        assert_eq!(
            InstallationLocation::from_name("unheated_space").expect("a location"),
            InstallationLocation::UnheatedSpace
        );
        assert_eq!(InstallationLocation::from_name("outdoors").expect("a location"), InstallationLocation::Outdoors);
        assert_eq!(InstallationLocation::from_name("HEATED_ZONE").expect("a name"), InstallationLocation::HeatedZone);
        assert_eq!(InstallationLocation::from_name("OUTDOORS").expect("a name"), InstallationLocation::Outdoors);
        assert!(InstallationLocation::HeatedZone.releases_into_heated_zone());
        assert!(!InstallationLocation::UnheatedSpace.releases_into_heated_zone());
        assert!(!InstallationLocation::Outdoors.releases_into_heated_zone());
    }

    /// A renamed enum value must fail at construction instead of silently booking the loss as outside the house.
    #[test]
    fn an_unknown_location_is_refused_with_its_name() {
        let error = InstallationLocation::from_name("cellar").expect_err("not a location");
        assert_eq!(error.class_name, "ValueError");
        assert!(error.message.contains("cellar"), "{error}");
    }
}
