//! The part of HiSim's `hisim/loadtypes.py` the battery's constructor uses: `InstallationLocation`.
//!
//! A battery stands in the heated zone, in an unheated space or outdoors. The configuration's realized wire value
//! names the member by its value (`"heated_zone"`) or its name (`"HEATED_ZONE"`); only the heated zone releases the
//! battery's losses into the building, through `InstallationLocation.releases_into_heated_zone`.

use hisim_component::{WireEnum, WireEnumMember};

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

impl WireEnum for InstallationLocation {
    const PYTHON_NAME: &'static str = "InstallationLocation";
    const MEMBERS: &'static [Self] = &[Self::HeatedZone, Self::UnheatedSpace, Self::Outdoors];

    fn wire_member(self) -> WireEnumMember<Self> {
        match self {
            Self::HeatedZone => {
                WireEnumMember::new("HEATED_ZONE", "heated_zone", &["HEATED_ZONE", "heated_zone"], self)
            }
            Self::UnheatedSpace => {
                WireEnumMember::new("UNHEATED_SPACE", "unheated_space", &["UNHEATED_SPACE", "unheated_space"], self)
            }
            Self::Outdoors => WireEnumMember::new("OUTDOORS", "outdoors", &["OUTDOORS", "outdoors"], self),
        }
    }
}

impl InstallationLocation {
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
}
