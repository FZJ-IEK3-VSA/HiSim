//! `hisim/loadtypes.py`: the `InstallationLocation` the hot-water tank's construction reads.
//!
//! The realized configuration names one of three places. Python's decoder accepts a member's name (`HEATED_ZONE`)
//! and its value (`heated_zone`); both spellings occur in a realized configuration. The location picks the
//! temperature input the tank loses its standby heat against, and decides whether that heat enters the building as a
//! room gain.

use hisim_component::{WireEnum, WireEnumMember};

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

    /// A location read as another one would send the standby heat to the wrong output and read the wrong temperature.
    #[test]
    fn the_three_locations_keep_their_names_and_their_heat_destination() {
        for (name, want) in [
            ("heated_zone", InstallationLocation::HeatedZone),
            ("HEATED_ZONE", InstallationLocation::HeatedZone),
            ("unheated_space", InstallationLocation::UnheatedSpace),
            ("UNHEATED_SPACE", InstallationLocation::UnheatedSpace),
            ("outdoors", InstallationLocation::Outdoors),
            ("OUTDOORS", InstallationLocation::Outdoors),
        ] {
            assert_eq!(InstallationLocation::from_wire(name).expect("a location"), want, "{name}");
        }
        assert!(InstallationLocation::HeatedZone.releases_into_heated_zone());
        assert!(!InstallationLocation::UnheatedSpace.releases_into_heated_zone());
        assert!(!InstallationLocation::Outdoors.releases_into_heated_zone());
    }
}
