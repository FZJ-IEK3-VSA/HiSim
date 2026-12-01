//! The part of HiSim's `hisim/loadtypes.py` the battery uses: `InstallationLocation` and the enum members its
//! declaration of ports names.
//!
//! A battery stands in the heated zone, in an unheated space or outdoors. The configuration's realized wire value
//! names the member by its value (`"heated_zone"`) or its name (`"HEATED_ZONE"`); only the heated zone releases the
//! battery's losses into the building, through `InstallationLocation.releases_into_heated_zone`. The other enums here
//! hold the member names, a unit's symbol and the qualified tags a declaration writes, so a port's load type, unit,
//! energy port and component type are spelled once in the crate.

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

/// `LoadTypes`: the members the battery declares its ports with, by Python member name.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum LoadType {
    /// `ELECTRICITY`: an electrical power or energy.
    Electricity,
    /// `HEATING`: heat, in W.
    Heating,
    /// `ANY`: a state signal with no physical flow, such as a state of charge.
    Any,
}

impl LoadType {
    /// The member's name, as `LoadTypes.<NAME>.name` gives it.
    pub const fn member_name(self) -> &'static str {
        match self {
            Self::Electricity => "ELECTRICITY",
            Self::Heating => "HEATING",
            Self::Any => "ANY",
        }
    }
}

/// `Units`: the members the battery declares its ports with, by Python member name and symbol.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Unit {
    /// `WATT = "W"`: a power, in W.
    Watt,
    /// `WATT_HOUR = "Wh"`: an energy, in Wh.
    WattHour,
    /// `ANY = "-"`: a dimensionless signal.
    Any,
}

impl Unit {
    /// The member's name, as `Units.<NAME>.name` gives it.
    pub const fn member_name(self) -> &'static str {
        match self {
            Self::Watt => "WATT",
            Self::WattHour => "WATT_HOUR",
            Self::Any => "ANY",
        }
    }

    /// The member's value, the symbol `Units.<NAME>.value` writes in a declaration.
    pub const fn symbol(self) -> &'static str {
        match self {
            Self::Watt => "W",
            Self::WattHour => "Wh",
            Self::Any => "-",
        }
    }
}

/// `ComponentType`: the members that appear among a battery output's `postprocessing_flag`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ComponentType {
    /// `BATTERY`: a storage device the energy manager ranks and the KPIs group.
    Battery,
}

impl ComponentType {
    /// The qualified name `tag_name` writes (`ComponentType.<NAME>`).
    pub const fn qualified_name(self) -> &'static str {
        match self {
            Self::Battery => "ComponentType.BATTERY",
        }
    }
}

/// `EnergyRole`: the roles of the battery's declared energy ports.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum EnergyRole {
    /// `CONSUMPTION`: electricity taken while charging.
    Consumption,
    /// `PRODUCTION`: electricity given while discharging, or room heat released into the heated zone.
    Production,
    /// `STORED_CHANGE`: the change of the energy held in the cells.
    StoredChange,
    /// `LOSS`: energy that leaves the house.
    Loss,
}

impl EnergyRole {
    /// The member's name, as `EnergyRole.<NAME>.name` gives it.
    pub const fn member_name(self) -> &'static str {
        match self {
            Self::Consumption => "CONSUMPTION",
            Self::Production => "PRODUCTION",
            Self::StoredChange => "STORED_CHANGE",
            Self::Loss => "LOSS",
        }
    }
}

/// `EnergyBalanceCarrier`: the carriers of the battery's declared energy ports.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum EnergyBalanceCarrier {
    /// `ELECTRICITY`: the battery's electrical flows and its loss out of the house.
    Electricity,
    /// `ROOM_HEAT`: heat released into the building's heated zone.
    RoomHeat,
}

impl EnergyBalanceCarrier {
    /// The member's name, as `EnergyBalanceCarrier.<NAME>.name` gives it.
    pub const fn member_name(self) -> &'static str {
        match self {
            Self::Electricity => "ELECTRICITY",
            Self::RoomHeat => "ROOM_HEAT",
        }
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

    /// A name or symbol shared by two members would make a declared port ambiguous; the spellings themselves are
    /// Python's (`hisim/loadtypes.py`), which the declaration harness compares live.
    #[test]
    fn declared_member_names_and_symbols_are_distinct() {
        let load_types = [LoadType::Electricity, LoadType::Heating, LoadType::Any];
        let mut names: Vec<&str> = load_types.into_iter().map(LoadType::member_name).collect();
        let count = names.len();
        names.sort_unstable();
        names.dedup();
        assert_eq!(names.len(), count, "each load type has its own member name");

        let units = [Unit::Watt, Unit::WattHour, Unit::Any];
        let mut names_and_symbols: Vec<(&str, &str)> =
            units.into_iter().map(|unit| (unit.member_name(), unit.symbol())).collect();
        let count = names_and_symbols.len();
        names_and_symbols.sort_unstable();
        names_and_symbols.dedup();
        assert_eq!(names_and_symbols.len(), count, "each unit has its own name and symbol");
        assert!(units.into_iter().all(|unit| !unit.symbol().is_empty()));

        let roles = [EnergyRole::Consumption, EnergyRole::Production, EnergyRole::StoredChange, EnergyRole::Loss];
        let mut names: Vec<&str> = roles.into_iter().map(EnergyRole::member_name).collect();
        let count = names.len();
        names.sort_unstable();
        names.dedup();
        assert_eq!(names.len(), count, "each energy role has its own member name");
        assert_ne!(
            EnergyBalanceCarrier::Electricity.member_name(),
            EnergyBalanceCarrier::RoomHeat.member_name(),
            "electricity and room heat are different carriers"
        );
        assert!(ComponentType::Battery.qualified_name().starts_with("ComponentType."));
    }
}
