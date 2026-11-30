//! `hisim/loadtypes.py`: the `InstallationLocation` the space-heating buffer's construction reads.
//!
//! The configuration's realized `installation_location` names one of three places. Python's decoder accepts a member's
//! name (`HEATED_ZONE`) and its value (`heated_zone`); both spellings occur in a realized configuration. The location
//! decides the input the tank reads as its surroundings (the mapping
//! `SimpleWaterStorage.SURROUNDING_TEMPERATURE_INPUT_BY_LOCATION` lives in
//! [`crate::simple_water_storage::surrounding_temperature_port`]) and, through
//! `InstallationLocation.releases_into_heated_zone`, which output carries the standby loss.

use hisim_component::{WireEnum, WireEnumMember};

/// Where the buffer stands, by the wire spelling of Python's `InstallationLocation` member.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum InstallationLocation {
    /// `InstallationLocation.HEATED_ZONE`: inside the heated envelope, the loss becomes a room gain.
    HeatedZone,
    /// `InstallationLocation.UNHEATED_SPACE`: outside the envelope but under the same roof, the loss leaves the house.
    UnheatedSpace,
    /// `InstallationLocation.OUTDOORS`: in the weather, the loss leaves the house.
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
    /// `InstallationLocation.releases_into_heated_zone`: true for the heated zone only.
    pub fn releases_into_heated_zone(self) -> bool {
        matches!(self, Self::HeatedZone)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A location read as another one sends the standby heat to the wrong output and reads the wrong input.
    #[test]
    fn both_spellings_of_every_location_are_accepted() {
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
