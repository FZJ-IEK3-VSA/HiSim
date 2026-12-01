//! `hisim/loadtypes.py`, `hisim/config/channels.py` and `hisim/energy_port.py`: the enum members `Building.__init__`
//! declares, and the one enum field a realized `BuildingConfig` carries.
//!
//! A declaration writes a load type and a unit by their Python member *name* and a unit by its *value* (the symbol a
//! message shows). The members below are the only ones the building declares, so their names and symbols live here once;
//! [`InstallationLocation`](self::InstallationLocation) is read from the configuration with
//! [`Fields::wire_enum`](hisim_component::Fields::wire_enum), the shared crate's one reader of a Python `str` enum.

use hisim_component::declaration::EnergyPortDeclaration;
use hisim_component::{WireEnum, WireEnumMember};

/// `lt.LoadTypes`: the kinds of the building's named ports and of its device-heat channel.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum LoadTypes {
    /// `ANY = "Any"`: a control value, the sun's angles or the load-type wildcard of the channel.
    Any,
    /// `IRRADIANCE = "Irradiance"`: the weather's irradiances.
    Irradiance,
    /// `HEATING = "Heating"`: space heat, a heat flow or a temperature of the heated zone.
    Heating,
    /// `COOLING = "Cooling"`: heat a cooling device takes out of the zone.
    Cooling,
    /// `TEMPERATURE = "Temperature"`: a temperature or a temperature difference.
    Temperature,
}

impl LoadTypes {
    /// The member's name, as `declaration_of` writes `load_type`.
    pub const fn member_name(self) -> &'static str {
        match self {
            Self::Any => "ANY",
            Self::Irradiance => "IRRADIANCE",
            Self::Heating => "HEATING",
            Self::Cooling => "COOLING",
            Self::Temperature => "TEMPERATURE",
        }
    }
}

/// `lt.Units`: the units of the building's named ports, of its channel and of the energy-port outputs.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Units {
    /// `WATT = "W"`.
    Watt,
    /// `WATT_HOUR = "Wh"`.
    WattHour,
    /// `WATT_PER_SQUARE_METER = "W per square meter"`.
    WattPerSquareMeter,
    /// `DEGREES = "Degrees"`.
    Degrees,
    /// `CELSIUS = "°C"`.
    Celsius,
    /// `KELVIN = "K"`.
    Kelvin,
    /// `TIMESTEPS = "timesteps"`.
    Timesteps,
}

impl Units {
    /// The member's name, as `declaration_of` writes `unit`.
    pub const fn member_name(self) -> &'static str {
        match self {
            Self::Watt => "WATT",
            Self::WattHour => "WATT_HOUR",
            Self::WattPerSquareMeter => "WATT_PER_SQUARE_METER",
            Self::Degrees => "DEGREES",
            Self::Celsius => "CELSIUS",
            Self::Kelvin => "KELVIN",
            Self::Timesteps => "TIMESTEPS",
        }
    }

    /// The member's value: the unit's symbol, as `declaration_of` writes `unit_value`.
    pub const fn value(self) -> &'static str {
        match self {
            Self::Watt => "W",
            Self::WattHour => "Wh",
            Self::WattPerSquareMeter => "W per square meter",
            Self::Degrees => "Degrees",
            Self::Celsius => "°C",
            Self::Kelvin => "K",
            Self::Timesteps => "timesteps",
        }
    }
}

/// `DispatchRule`: whether a channel sends its participants a dispatch signal.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DispatchRule {
    /// `FORBIDDEN = "forbidden"`: the building only reads the device heat.
    Forbidden,
    /// `OPTIONAL = "optional"`: a channel that may dispatch.
    Optional,
    /// `REQUIRED = "required"`: a channel that must dispatch.
    Required,
}

impl DispatchRule {
    /// The member's name, as `channel_entry` writes `dispatch`.
    pub const fn member_name(self) -> &'static str {
        match self {
            Self::Forbidden => "FORBIDDEN",
            Self::Optional => "OPTIONAL",
            Self::Required => "REQUIRED",
        }
    }
}

/// `lt.EnergyRole`: what a port's quantity is in the building's energy balance.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum EnergyRole {
    /// `CONSUMPTION`: heat entering the zone.
    Consumption,
    /// `PRODUCTION`: heat a device gives the zone.
    Production,
    /// `LOSS`: heat leaving the zone unused.
    Loss,
    /// `STORED_CHANGE`: the change of the heat the thermal mass holds.
    StoredChange,
}

impl EnergyRole {
    /// The member's name, as `energy_port_entry` writes `role`.
    pub const fn member_name(self) -> &'static str {
        match self {
            Self::Consumption => "CONSUMPTION",
            Self::Production => "PRODUCTION",
            Self::Loss => "LOSS",
            Self::StoredChange => "STORED_CHANGE",
        }
    }
}

/// `lt.EnergyBalanceCarrier`: the carrier of one of the building's energy ports.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum EnergyBalanceCarrier {
    /// `ROOM_HEAT`: heat released into or lost from the heated zone.
    RoomHeat,
    /// `SOLAR`: the sun's heat through the windows.
    Solar,
}

impl EnergyBalanceCarrier {
    /// The member's name, as `energy_port_entry` writes `carrier`.
    pub const fn member_name(self) -> &'static str {
        match self {
            Self::RoomHeat => "ROOM_HEAT",
            Self::Solar => "SOLAR",
        }
    }
}

/// `lt.EnvironmentNode`: the boundary peer an energy port names itself.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum EnvironmentNode {
    /// `SOLAR`: the sun, which gives the zone its solar gain.
    Solar,
}

impl EnvironmentNode {
    /// The member's name, as `energy_port_entry` writes `environment`.
    pub const fn member_name(self) -> &'static str {
        match self {
            Self::Solar => "SOLAR",
        }
    }
}

/// `EnergyPort`, by the member names of its three enums, as `Building.__init__` and `Building.CHANNELS` construct it.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct EnergyPortSpec {
    /// The port's role in the balance.
    pub role: EnergyRole,
    /// The port's carrier.
    pub carrier: EnergyBalanceCarrier,
    /// A boundary peer the port names, or `None` for a component peer.
    pub environment: Option<EnvironmentNode>,
    /// Whether the port publishes with the opposite sign of its role.
    pub negated: bool,
}

impl EnergyPortSpec {
    /// One of the building's energy ports, none of which publishes a negated value.
    pub const fn new(role: EnergyRole, carrier: EnergyBalanceCarrier, environment: Option<EnvironmentNode>) -> Self {
        Self { role, carrier, environment, negated: false }
    }

    /// The port as `energy_port_entry` writes it in a declaration.
    pub fn declaration(self) -> EnergyPortDeclaration {
        EnergyPortDeclaration {
            role: self.role.member_name().to_string(),
            carrier: self.carrier.member_name().to_string(),
            environment: self.environment.map(|node| node.member_name().to_string()),
            negated: self.negated,
        }
    }
}

/// `EnergyPort.HEAT_RELEASED_INTO_THE_HEATED_ZONE`: the port a device's output declares when it heats the zone.
pub const HEAT_RELEASED_INTO_THE_HEATED_ZONE: EnergyPortSpec =
    EnergyPortSpec::new(EnergyRole::Production, EnergyBalanceCarrier::RoomHeat, None);
/// The sun's heat through the windows: a consumption from the `SOLAR` environment node.
pub const SOLAR_GAIN_PORT: EnergyPortSpec =
    EnergyPortSpec::new(EnergyRole::Consumption, EnergyBalanceCarrier::Solar, Some(EnvironmentNode::Solar));
/// One of the heated zone's four losses to the outside, all of `ROOM_HEAT`.
pub const ROOM_HEAT_LOSS_PORT: EnergyPortSpec =
    EnergyPortSpec::new(EnergyRole::Loss, EnergyBalanceCarrier::RoomHeat, None);
/// The increase of the heat the thermal mass holds over a step.
pub const STORED_ROOM_HEAT_PORT: EnergyPortSpec =
    EnergyPortSpec::new(EnergyRole::StoredChange, EnergyBalanceCarrier::RoomHeat, None);

/// `lt.InstallationLocation`: `technical_room_location` of a realized `BuildingConfig`.
///
/// Python's decoder accepts a member's name or its value; `BuildingConfig.__post_init__` refuses `OUTDOORS` because a
/// technical room is under the house's roof.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum InstallationLocation {
    /// `HEATED_ZONE = "heated_zone"`.
    HeatedZone,
    /// `UNHEATED_SPACE = "unheated_space"`.
    UnheatedSpace,
    /// `OUTDOORS = "outdoors"`.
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
