//! `hisim/loadtypes.py`: the part of `InstallationLocation` the PV system's constructor reads.
//!
//! The realized configuration names where the inverter stands by the enum's name or its value. Only the heated zone
//! releases the inverter's loss into the building; an unheated space and outdoors lose it out of the house. Python
//! reads this through `InstallationLocation.releases_into_heated_zone` in `PVSystem.released_heat_in_watt`.

use hisim_component::{WireEnum, WireEnumMember};

/// `InstallationLocation`: where a device stands, by its Python enum member.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum InstallationLocation {
    /// `HEATED_ZONE = "heated_zone"`: inside the building's thermal envelope.
    HeatedZone,
    /// `UNHEATED_SPACE = "unheated_space"`: outside the envelope but under the same roof.
    UnheatedSpace,
    /// `OUTDOORS = "outdoors"`: outside the house altogether.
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
