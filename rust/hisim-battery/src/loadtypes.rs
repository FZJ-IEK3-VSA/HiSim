//! The part of HiSim's `hisim/loadtypes.py` the battery's constructor uses: `InstallationLocation`.
//!
//! A battery stands in the heated zone, in an unheated space or outdoors. The configuration's realized wire value
//! names the member by its value (`"heated_zone"`) or its name (`"HEATED_ZONE"`); only the heated zone releases the
//! battery's losses into the building, through `InstallationLocation.releases_into_heated_zone`.

use hisim_twin::Refusal;

/// `InstallationLocation`: where a device stands, by its Python enum member.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum InstallationLocation {
    /// `HEATED_ZONE`: inside the building's heated envelope, so its losses become a room gain.
    HeatedZone,
    /// `UNHEATED_SPACE`: outside the envelope but under the same roof, so its losses leave the house.
    UnheatedSpace,
    /// `OUTDOORS`: in the weather, so its losses leave the house.
    Outdoors,
}

impl InstallationLocation {
    /// Return the location a realized configuration's wire string names, by a member's value or its name.
    ///
    /// # Errors
    /// A `ValueError` refusal naming the unknown spelling; a renamed enum value must fail at construction instead
    /// of sending the losses to the other output.
    pub fn from_wire(wire: &str) -> Result<Self, Refusal> {
        match wire {
            "heated_zone" | "HEATED_ZONE" => Ok(Self::HeatedZone),
            "unheated_space" | "UNHEATED_SPACE" => Ok(Self::UnheatedSpace),
            "outdoors" | "OUTDOORS" => Ok(Self::Outdoors),
            other => Err(Refusal::value_error(format!(
                "The configuration names the installation location {other:?}, which is not heated_zone, \
                 unheated_space or outdoors."
            ))),
        }
    }

    /// `InstallationLocation.releases_into_heated_zone`: true for `HEATED_ZONE` only.
    pub fn releases_into_heated_zone(self) -> bool {
        matches!(self, Self::HeatedZone)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A location read as another one would send every step's losses to the wrong output.
    #[test]
    fn the_three_locations_keep_their_wire_spellings_and_their_heat_destination() {
        assert_eq!(
            InstallationLocation::from_wire("heated_zone").expect("a location"),
            InstallationLocation::HeatedZone
        );
        assert_eq!(
            InstallationLocation::from_wire("unheated_space").expect("a location"),
            InstallationLocation::UnheatedSpace
        );
        assert_eq!(InstallationLocation::from_wire("outdoors").expect("a location"), InstallationLocation::Outdoors);
        assert_eq!(InstallationLocation::from_wire("HEATED_ZONE").expect("a name"), InstallationLocation::HeatedZone);
        assert_eq!(InstallationLocation::from_wire("OUTDOORS").expect("a name"), InstallationLocation::Outdoors);
        assert!(InstallationLocation::HeatedZone.releases_into_heated_zone());
        assert!(!InstallationLocation::UnheatedSpace.releases_into_heated_zone());
        assert!(!InstallationLocation::Outdoors.releases_into_heated_zone());
    }

    /// An unknown wire spelling is a refusal, not a silent unheated-space installation.
    #[test]
    fn an_unknown_location_is_refused_with_value_error() {
        let error = InstallationLocation::from_wire("cellar").expect_err("not a location");
        assert_eq!(error.class_name, "ValueError");
        assert!(error.message.contains("cellar"), "{error}");
    }
}
