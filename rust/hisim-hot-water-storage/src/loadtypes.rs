//! `hisim/loadtypes.py`: the `InstallationLocation` the space-heating buffer's construction reads.
//!
//! The configuration's realized `installation_location` names one of three places. Python's decoder accepts a member's
//! name (`HEATED_ZONE`) and its value (`heated_zone`); both spellings occur in a realized configuration. The location
//! decides the input the tank reads as its surroundings (the mapping
//! `SimpleWaterStorage.SURROUNDING_TEMPERATURE_INPUT_BY_LOCATION` lives in
//! [`crate::simple_water_storage::surrounding_temperature_port`]) and, through
//! `InstallationLocation.releases_into_heated_zone`, which output carries the standby loss.

use hisim_twin::Refusal;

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

impl InstallationLocation {
    /// The location a realized configuration's wire spelling names, accepting a member's name or its value.
    ///
    /// # Errors
    /// A `ValueError` refusal naming the spelling if it names none of the three locations; Python's decoder refuses
    /// such a configuration before the component is built, and a twin must not default it to another location.
    pub fn from_wire(name: &str) -> Result<Self, Refusal> {
        match name {
            "heated_zone" | "HEATED_ZONE" => Ok(Self::HeatedZone),
            "unheated_space" | "UNHEATED_SPACE" => Ok(Self::UnheatedSpace),
            "outdoors" | "OUTDOORS" => Ok(Self::Outdoors),
            other => Err(Refusal::value_error(format!(
                "The configuration names the installation location {other:?}, which is neither a member name nor a \
                 value of InstallationLocation (HEATED_ZONE, UNHEATED_SPACE, OUTDOORS)."
            ))),
        }
    }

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

    /// An unknown spelling must fail at construction rather than book the loss in the wrong place.
    #[test]
    fn an_unknown_location_is_refused_as_a_value_error() {
        let error = InstallationLocation::from_wire("cellar").expect_err("not a location");
        assert_eq!(error.class_name, "ValueError");
        assert!(error.message.contains("cellar"), "{error}");
    }
}
