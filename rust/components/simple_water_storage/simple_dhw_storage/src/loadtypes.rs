//! `hisim/loadtypes.py`: the `InstallationLocation` the hot-water tank's construction reads and the load types,
//! units and energy-port members its `__init__` declares.
//!
//! The realized configuration names one of three places. Python's decoder accepts a member's name (`HEATED_ZONE`)
//! and its value (`heated_zone`); both spellings occur in a realized configuration. The location picks the
//! temperature input the tank loses its standby heat against, and decides whether that heat enters the building as a
//! room gain. The other enums state, in one place, the member names and unit symbols a declaration writes.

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

/// The `LoadTypes` members the tank's declared ports carry, by Python member name.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum LoadType {
    /// `LoadTypes.TEMPERATURE`, a temperature in °C.
    Temperature,
    /// `LoadTypes.WARM_WATER`, a volume or mass flow of domestic hot water.
    WarmWater,
    /// `LoadTypes.HEATING`, an amount or flow of heat.
    Heating,
}

impl LoadType {
    /// The member name `declaration_of` writes, without the enum class prefix.
    pub(crate) const fn member_name(self) -> &'static str {
        match self {
            Self::Temperature => "TEMPERATURE",
            Self::WarmWater => "WARM_WATER",
            Self::Heating => "HEATING",
        }
    }
}

/// The `Units` members the tank's declared ports carry, with the symbol `declaration_of` writes.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Unit {
    /// `Units.CELSIUS`, whose value is `°C`.
    Celsius,
    /// `Units.LITER`, whose value is `L`.
    Liter,
    /// `Units.KG_PER_SEC`, whose value is `kg/s`.
    KgPerSec,
    /// `Units.WATT_HOUR`, whose value is `Wh`.
    WattHour,
    /// `Units.WATT`, whose value is `W`.
    Watt,
}

impl Unit {
    /// The member name `declaration_of` writes, without the enum class prefix.
    pub(crate) const fn member_name(self) -> &'static str {
        match self {
            Self::Celsius => "CELSIUS",
            Self::Liter => "LITER",
            Self::KgPerSec => "KG_PER_SEC",
            Self::WattHour => "WATT_HOUR",
            Self::Watt => "WATT",
        }
    }

    /// `Units.<MEMBER>.value`: the unit's symbol in a message.
    pub(crate) const fn symbol(self) -> &'static str {
        match self {
            Self::Celsius => "°C",
            Self::Liter => "L",
            Self::KgPerSec => "kg/s",
            Self::WattHour => "Wh",
            Self::Watt => "W",
        }
    }
}

/// The `EnergyRole` members of the tank's four energy-carrying outputs.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum EnergyRole {
    /// `EnergyRole.PRODUCTION`: useful heat leaving the tank or entering the building.
    Production,
    /// `EnergyRole.LOSS`: heat leaving the house unused.
    Loss,
    /// `EnergyRole.STORED_CHANGE`: the increase of the heat the tank holds.
    StoredChange,
}

impl EnergyRole {
    /// The member name `energy_port_entry` writes.
    pub(crate) const fn member_name(self) -> &'static str {
        match self {
            Self::Production => "PRODUCTION",
            Self::Loss => "LOSS",
            Self::StoredChange => "STORED_CHANGE",
        }
    }
}

/// The `EnergyBalanceCarrier` members of the tank's four energy-carrying outputs.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum EnergyCarrier {
    /// `EnergyBalanceCarrier.ROOM_HEAT`: heat released into the heated zone.
    RoomHeat,
    /// `EnergyBalanceCarrier.DOMESTIC_HOT_WATER_HEAT`: the tank's own carrier.
    DomesticHotWaterHeat,
}

impl EnergyCarrier {
    /// The member name `energy_port_entry` writes.
    pub(crate) const fn member_name(self) -> &'static str {
        match self {
            Self::RoomHeat => "ROOM_HEAT",
            Self::DomesticHotWaterHeat => "DOMESTIC_HOT_WATER_HEAT",
        }
    }
}

/// The `EnvironmentNode` member the tank's tap-heat output names as its boundary peer.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum EnvironmentNode {
    /// `EnvironmentNode.HOT_WATER_USE`: the hot water drawn at the taps.
    HotWaterUse,
}

impl EnvironmentNode {
    /// The member name `energy_port_entry` writes.
    pub(crate) const fn member_name(self) -> &'static str {
        match self {
            Self::HotWaterUse => "HOT_WATER_USE",
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Catches a location read as another one (the standby heat would go to the wrong output and the wrong
    /// surrounding temperature would be read), a spelling Python's decoder accepts that the mirror does not, or
    /// an unknown spelling silently accepted as one of the three.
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
            let location = InstallationLocation::from_wire(name).expect("a location");
            assert_eq!(location, want, "{name}");
            assert_eq!(location.python_value(), name.to_lowercase(), "{name}");
        }
        assert!(InstallationLocation::HeatedZone.releases_into_heated_zone());
        assert!(!InstallationLocation::UnheatedSpace.releases_into_heated_zone());
        assert!(!InstallationLocation::Outdoors.releases_into_heated_zone());
        for unknown in ["", "HEATED", "heated zone"] {
            assert_eq!(InstallationLocation::from_wire(unknown), None, "{unknown:?} names no member");
        }
    }
}
