//! The parts of `hisim/loadtypes.py` the fuel meter's configuration, its refusal and its channel declaration read:
//! `LoadTypes`, the `Units.WATT_HOUR` member name and the `InandOutputType.HEAT_CONSUMPTION` tag.
//!
//! `FuelMeterConfig.fuel_loadtype` is a sizable `LoadTypes`, so the realized configuration writes either a member's
//! name (`OIL`) or its value (`Oil`); [`WireEnum`] is the one reader of both spellings. Python's `str, enum.Enum`
//! renders a member as `LoadTypes.<name>` in a 3.11 f-string, which the fuel meter's own refusal names verbatim. The
//! channel's tag and unit are wiring facts; the hand-over spells them by member names, as `ports_as_wired` does.

use hisim_component::{WireEnum, WireEnumMember};

/// `Units.WATT_HOUR`, spelled as `FuelMeter.CHANNELS` and `dynamic_inputs` spell it.
pub const WATT_HOUR_UNIT: &str = "WATT_HOUR";

/// `InandOutputType.HEAT_CONSUMPTION`, spelled as a wiring tag.
pub const HEAT_CONSUMPTION_TAG: &str = "InandOutputType.HEAT_CONSUMPTION";

/// `LoadTypes`: the carrier, energy domain or control signal of a port, as `hisim/loadtypes.py` declares it.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum LoadTypes {
    /// `ANY = "Any"`: the wildcard carrier of the fuel meter's one channel.
    Any,
    /// `ELECTRICITY = "Electricity"`.
    Electricity,
    /// `IRRADIANCE = "Irradiance"`.
    Irradiance,
    /// `SPEED = "Speed"`.
    Speed,
    /// `HEATING = "Heating"`: space heat, one of a district-heating source's two domains.
    Heating,
    /// `COOLING = "Cooling"`.
    Cooling,
    /// `TEMPERATURE = "Temperature"`.
    Temperature,
    /// `PRESSURE = "Pressure"`.
    Pressure,
    /// `HUMIDITY = "Humidity"`.
    Humidity,
    /// `TIME = "Time"`.
    Time,
    /// `PRICE = "Price"`.
    Price,
    /// `GAS = "Gas"`.
    Gas,
    /// `AIR = "Air"`.
    Air,
    /// `GREEN_HYDROGEN = "Green Hydrogen"`.
    GreenHydrogen,
    /// `OXYGEN = "Oxygen"`.
    Oxygen,
    /// `WATER = "Water"`.
    Water,
    /// `WARM_WATER = "WarmWater"`: domestic hot water, the other district-heating domain.
    WarmWater,
    /// `DIESEL = "Diesel"`.
    Diesel,
    /// `OIL = "Oil"`.
    Oil,
    /// `PELLETS = "Pellets"`.
    Pellets,
    /// `WOOD_CHIPS = "WoodChips"`.
    WoodChips,
    /// `DISTRICTHEATING = "DistrictHeating"`.
    DistrictHeating,
    /// `ON_OFF = "OnOff"`.
    OnOff,
    /// `ACTIVATION = "Activation"`.
    Activation,
}

impl WireEnum for LoadTypes {
    const PYTHON_NAME: &'static str = "LoadTypes";
    const MEMBERS: &'static [Self] = &[
        Self::Any,
        Self::Electricity,
        Self::Irradiance,
        Self::Speed,
        Self::Heating,
        Self::Cooling,
        Self::Temperature,
        Self::Pressure,
        Self::Humidity,
        Self::Time,
        Self::Price,
        Self::Gas,
        Self::Air,
        Self::GreenHydrogen,
        Self::Oxygen,
        Self::Water,
        Self::WarmWater,
        Self::Diesel,
        Self::Oil,
        Self::Pellets,
        Self::WoodChips,
        Self::DistrictHeating,
        Self::OnOff,
        Self::Activation,
    ];

    fn wire_member(self) -> WireEnumMember<Self> {
        match self {
            Self::Any => WireEnumMember::new("ANY", "Any", &["ANY", "Any"], self),
            Self::Electricity => {
                WireEnumMember::new("ELECTRICITY", "Electricity", &["ELECTRICITY", "Electricity"], self)
            }
            Self::Irradiance => WireEnumMember::new("IRRADIANCE", "Irradiance", &["IRRADIANCE", "Irradiance"], self),
            Self::Speed => WireEnumMember::new("SPEED", "Speed", &["SPEED", "Speed"], self),
            Self::Heating => WireEnumMember::new("HEATING", "Heating", &["HEATING", "Heating"], self),
            Self::Cooling => WireEnumMember::new("COOLING", "Cooling", &["COOLING", "Cooling"], self),
            Self::Temperature => {
                WireEnumMember::new("TEMPERATURE", "Temperature", &["TEMPERATURE", "Temperature"], self)
            }
            Self::Pressure => WireEnumMember::new("PRESSURE", "Pressure", &["PRESSURE", "Pressure"], self),
            Self::Humidity => WireEnumMember::new("HUMIDITY", "Humidity", &["HUMIDITY", "Humidity"], self),
            Self::Time => WireEnumMember::new("TIME", "Time", &["TIME", "Time"], self),
            Self::Price => WireEnumMember::new("PRICE", "Price", &["PRICE", "Price"], self),
            Self::Gas => WireEnumMember::new("GAS", "Gas", &["GAS", "Gas"], self),
            Self::Air => WireEnumMember::new("AIR", "Air", &["AIR", "Air"], self),
            Self::GreenHydrogen => {
                WireEnumMember::new("GREEN_HYDROGEN", "Green Hydrogen", &["GREEN_HYDROGEN", "Green Hydrogen"], self)
            }
            Self::Oxygen => WireEnumMember::new("OXYGEN", "Oxygen", &["OXYGEN", "Oxygen"], self),
            Self::Water => WireEnumMember::new("WATER", "Water", &["WATER", "Water"], self),
            Self::WarmWater => WireEnumMember::new("WARM_WATER", "WarmWater", &["WARM_WATER", "WarmWater"], self),
            Self::Diesel => WireEnumMember::new("DIESEL", "Diesel", &["DIESEL", "Diesel"], self),
            Self::Oil => WireEnumMember::new("OIL", "Oil", &["OIL", "Oil"], self),
            Self::Pellets => WireEnumMember::new("PELLETS", "Pellets", &["PELLETS", "Pellets"], self),
            Self::WoodChips => WireEnumMember::new("WOOD_CHIPS", "WoodChips", &["WOOD_CHIPS", "WoodChips"], self),
            Self::DistrictHeating => {
                WireEnumMember::new("DISTRICTHEATING", "DistrictHeating", &["DISTRICTHEATING", "DistrictHeating"], self)
            }
            Self::OnOff => WireEnumMember::new("ON_OFF", "OnOff", &["ON_OFF", "OnOff"], self),
            Self::Activation => WireEnumMember::new("ACTIVATION", "Activation", &["ACTIVATION", "Activation"], self),
        }
    }
}

impl LoadTypes {
    /// Python's rendering of one of these `str, enum.Enum` members in an f-string on Python 3.11: `LoadTypes.<name>`.
    ///
    /// `FuelMeter.__init__` names both the carrier it was given and the four it accepts this way, not by their values.
    pub fn python_display(self) -> String {
        format!("LoadTypes.{}", self.python_name())
    }

    /// `FuelMeter.__init__`'s list of the four carriers this meter measures.
    pub fn is_metered_fuel(self) -> bool {
        matches!(self, Self::Oil | Self::Pellets | Self::WoodChips | Self::DistrictHeating)
    }
}

#[cfg(test)]
mod tests {
    use hisim_component::Fields;
    use serde_json::json;

    use super::*;

    /// Catches a member missing from the wire table under either of its two spellings, or a rendering that drops
    /// Python 3.11's `LoadTypes.` prefix in the fuel meter's own refusal message.
    #[test]
    fn both_wire_spellings_of_every_member_decode() {
        for member in LoadTypes::MEMBERS {
            let name: Fields = serde_json::from_value(json!({"fuel": member.python_name()})).expect("fields");
            let value: Fields = serde_json::from_value(json!({"fuel": member.python_value()})).expect("fields");
            assert_eq!(name.wire_enum::<LoadTypes>("fuel").expect("a name"), *member);
            assert_eq!(value.wire_enum::<LoadTypes>("fuel").expect("a value"), *member);
            assert_eq!(member.python_display(), format!("LoadTypes.{}", member.python_name()));
        }
        assert_eq!(LoadTypes::Gas.python_display(), "LoadTypes.GAS");
        assert_eq!(LoadTypes::WoodChips.python_value(), "WoodChips");
        assert_eq!(LoadTypes::from_wire("Green Hydrogen"), Some(LoadTypes::GreenHydrogen));
        assert_eq!(LoadTypes::from_wire("GREEN_HYDROGEN"), Some(LoadTypes::GreenHydrogen));
        assert_eq!(LoadTypes::from_wire("Coal"), None);
    }

    /// Catches a carrier added to or dropped from `FuelMeter.__init__`'s list of the four fuels this meter measures,
    /// checked over every member of the enum rather than a few examples.
    #[test]
    fn only_the_four_fuels_are_metered() {
        let metered = [LoadTypes::Oil, LoadTypes::Pellets, LoadTypes::WoodChips, LoadTypes::DistrictHeating];
        for fuel in LoadTypes::MEMBERS {
            assert_eq!(fuel.is_metered_fuel(), metered.contains(fuel), "{}", fuel.python_name());
        }
    }
}
