//! `hisim/loadtypes.py`: the load types, units, energy-balance carriers and wiring tags the gas meter reads.
//!
//! `GasMeter.__init__` decodes `gas_loadtype` from the realized configuration, turns it into a balance carrier and
//! checks it; `sort_inputs_by_channel` compares a grown input's own unit with its channel's and names both units'
//! Python values in its refusal. The hand-over spells a port's unit and load type by the enum member's *name*,
//! while a configuration's `gas_loadtype` is decoded by name or by value (`hisim/config/sizing.py`). The three
//! wiring tags are spelled `"<enum class>.<member name>"` by `hisim.rust_engine.twins.ports_as_wired`.

use hisim_component::{WireEnum, WireEnumMember};

/// `InandOutputType.GAS_PRODUCTION`, spelled as a wiring tag.
pub const GAS_PRODUCTION_TAG: &str = "InandOutputType.GAS_PRODUCTION";
/// `InandOutputType.GAS_CONSUMPTION_UNCONTROLLED`, spelled as a wiring tag.
pub const GAS_CONSUMPTION_UNCONTROLLED_TAG: &str = "InandOutputType.GAS_CONSUMPTION_UNCONTROLLED";
/// `InandOutputType.MASS_FLOW`, spelled as a wiring tag.
pub const MASS_FLOW_TAG: &str = "InandOutputType.MASS_FLOW";
/// `lt.InandOutputType.MASS_FLOW.name`, the member name a wiring refusal names.
pub const MASS_FLOW_MEMBER_NAME: &str = "MASS_FLOW";

/// `lt.LoadTypes`: the load type of a configuration's gas, and of a grown input's declaration.
///
/// Only [`Self::Gas`] and [`Self::GreenHydrogen`] are gases this meter accounts; every other member reaches the
/// component as a realized configuration and is refused by `GasMeter.__init__` with Python's message.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum LoadTypes {
    /// `ANY = "Any"`.
    Any,
    /// `ELECTRICITY = "Electricity"`.
    Electricity,
    /// `IRRADIANCE = "Irradiance"`.
    Irradiance,
    /// `SPEED = "Speed"`.
    Speed,
    /// `HEATING = "Heating"`.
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
    /// `GAS = "Gas"`: natural gas.
    Gas,
    /// `AIR = "Air"`.
    Air,
    /// `GREEN_HYDROGEN = "Green Hydrogen"`.
    GreenHydrogen,
    /// `OXYGEN = "Oxygen"`.
    Oxygen,
    /// `WATER = "Water"`.
    Water,
    /// `WARM_WATER = "WarmWater"`.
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
    /// `str(lt.LoadTypes.GAS)` and an f-string of a member, which Python 3.11 writes as `"LoadTypes.GAS"`.
    pub fn python_str(self) -> String {
        format!("LoadTypes.{}", self.python_name())
    }

    /// `repr(lt.LoadTypes.GAS)`, which Python writes as `"<LoadTypes.GAS: 'Gas'>"`.
    pub fn python_repr(self) -> String {
        format!("<LoadTypes.{}: '{}'>", self.python_name(), self.python_value())
    }
}

/// `lt.Units`: the unit of a grown input and of one of the meter's four channels.
///
/// The hand-over spells a port's unit by the member's name; a refusal names the member's value, as
/// `component_input.unit.value` and `channel.unit.value` do in `sort_inputs_by_channel`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Units {
    /// `ANY = "-"`.
    Any,
    /// `PERCENT = "%"`.
    Percent,
    /// `FRACTION = "fraction"`.
    Fraction,
    /// `WATT = "W"`.
    Watt,
    /// `KILOWATT = "kW"`.
    Kilowatt,
    /// `KWH_PER_TIMESTEP = "kWh per timestep"`.
    KwhPerTimestep,
    /// `WATT_PER_METER = "W per meter"`.
    WattPerMeter,
    /// `WATT_PER_SQUARE_METER = "W per square meter"`.
    WattPerSquareMeter,
    /// `WATT_HOUR_PER_SQUARE_METER = "Wh per square meter"`.
    WattHourPerSquareMeter,
    /// `METER_PER_SECOND = "m/s"`.
    MeterPerSecond,
    /// `METER = "m"`.
    Meter,
    /// `SQUARE_METER = "m2"`.
    SquareMeter,
    /// `WATT_HOUR = "Wh"`: an energy per step, the two plain channels' unit.
    WattHour,
    /// `KWH = "kWh"`.
    Kwh,
    /// `JOULE = "J"`.
    Joule,
    /// `KILOJOULE = "kJ"`.
    Kilojoule,
    /// `LITER = "L"`.
    Liter,
    /// `CUBICMETERS = "m3"`.
    CubicMeters,
    /// `LITER_PER_TIMESTEP = "Liter per timestep"`.
    LiterPerTimestep,
    /// `CUBICMETERS_PER_SECOND = "Cubic meters per second"`.
    CubicMetersPerSecond,
    /// `KG = "kg"`.
    Kg,
    /// `KG_PER_SEC = "kg/s"`: a mass flow, the two mass-flow channels' unit.
    KgPerSec,
    /// `CELSIUS = "°C"`.
    Celsius,
    /// `KELVIN = "K"`.
    Kelvin,
    /// `DEGREES = "Degrees"`.
    Degrees,
    /// `BAR = "bar"`.
    Bar,
}

impl WireEnum for Units {
    const PYTHON_NAME: &'static str = "Units";
    const MEMBERS: &'static [Self] = &[
        Self::Any,
        Self::Percent,
        Self::Fraction,
        Self::Watt,
        Self::Kilowatt,
        Self::KwhPerTimestep,
        Self::WattPerMeter,
        Self::WattPerSquareMeter,
        Self::WattHourPerSquareMeter,
        Self::MeterPerSecond,
        Self::Meter,
        Self::SquareMeter,
        Self::WattHour,
        Self::Kwh,
        Self::Joule,
        Self::Kilojoule,
        Self::Liter,
        Self::CubicMeters,
        Self::LiterPerTimestep,
        Self::CubicMetersPerSecond,
        Self::Kg,
        Self::KgPerSec,
        Self::Celsius,
        Self::Kelvin,
        Self::Degrees,
        Self::Bar,
    ];

    fn wire_member(self) -> WireEnumMember<Self> {
        match self {
            Self::Any => WireEnumMember::new("ANY", "-", &["ANY", "-"], self),
            Self::Percent => WireEnumMember::new("PERCENT", "%", &["PERCENT", "%"], self),
            Self::Fraction => WireEnumMember::new("FRACTION", "fraction", &["FRACTION", "fraction"], self),
            Self::Watt => WireEnumMember::new("WATT", "W", &["WATT", "W"], self),
            Self::Kilowatt => WireEnumMember::new("KILOWATT", "kW", &["KILOWATT", "kW"], self),
            Self::KwhPerTimestep => WireEnumMember::new(
                "KWH_PER_TIMESTEP",
                "kWh per timestep",
                &["KWH_PER_TIMESTEP", "kWh per timestep"],
                self,
            ),
            Self::WattPerMeter => {
                WireEnumMember::new("WATT_PER_METER", "W per meter", &["WATT_PER_METER", "W per meter"], self)
            }
            Self::WattPerSquareMeter => WireEnumMember::new(
                "WATT_PER_SQUARE_METER",
                "W per square meter",
                &["WATT_PER_SQUARE_METER", "W per square meter"],
                self,
            ),
            Self::WattHourPerSquareMeter => WireEnumMember::new(
                "WATT_HOUR_PER_SQUARE_METER",
                "Wh per square meter",
                &["WATT_HOUR_PER_SQUARE_METER", "Wh per square meter"],
                self,
            ),
            Self::MeterPerSecond => WireEnumMember::new("METER_PER_SECOND", "m/s", &["METER_PER_SECOND", "m/s"], self),
            Self::Meter => WireEnumMember::new("METER", "m", &["METER", "m"], self),
            Self::SquareMeter => WireEnumMember::new("SQUARE_METER", "m2", &["SQUARE_METER", "m2"], self),
            Self::WattHour => WireEnumMember::new("WATT_HOUR", "Wh", &["WATT_HOUR", "Wh"], self),
            Self::Kwh => WireEnumMember::new("KWH", "kWh", &["KWH", "kWh"], self),
            Self::Joule => WireEnumMember::new("JOULE", "J", &["JOULE", "J"], self),
            Self::Kilojoule => WireEnumMember::new("KILOJOULE", "kJ", &["KILOJOULE", "kJ"], self),
            Self::Liter => WireEnumMember::new("LITER", "L", &["LITER", "L"], self),
            Self::CubicMeters => WireEnumMember::new("CUBICMETERS", "m3", &["CUBICMETERS", "m3"], self),
            Self::LiterPerTimestep => WireEnumMember::new(
                "LITER_PER_TIMESTEP",
                "Liter per timestep",
                &["LITER_PER_TIMESTEP", "Liter per timestep"],
                self,
            ),
            Self::CubicMetersPerSecond => WireEnumMember::new(
                "CUBICMETERS_PER_SECOND",
                "Cubic meters per second",
                &["CUBICMETERS_PER_SECOND", "Cubic meters per second"],
                self,
            ),
            Self::Kg => WireEnumMember::new("KG", "kg", &["KG", "kg"], self),
            Self::KgPerSec => WireEnumMember::new("KG_PER_SEC", "kg/s", &["KG_PER_SEC", "kg/s"], self),
            Self::Celsius => WireEnumMember::new("CELSIUS", "°C", &["CELSIUS", "°C"], self),
            Self::Kelvin => WireEnumMember::new("KELVIN", "K", &["KELVIN", "K"], self),
            Self::Degrees => WireEnumMember::new("DEGREES", "Degrees", &["DEGREES", "Degrees"], self),
            Self::Bar => WireEnumMember::new("BAR", "bar", &["BAR", "bar"], self),
        }
    }
}

impl Units {
    /// `EnergyPort.ENERGY_UNITS_IN_KILOWATT_HOUR`: whether the unit is an energy taken per step as it is.
    pub fn is_energy_in_kilowatt_hour(self) -> bool {
        matches!(self, Self::WattHour | Self::Kwh | Self::KwhPerTimestep | Self::Joule | Self::Kilojoule)
    }

    /// `EnergyPort.POWER_UNITS_IN_KILOWATT`: whether the unit is a power multiplied by the step.
    pub fn is_power_in_kilowatt(self) -> bool {
        matches!(self, Self::Watt | Self::Kilowatt)
    }

    /// `repr(lt.Units.WATT_HOUR)`, which Python writes as `"<Units.WATT_HOUR: 'Wh'>"`.
    pub fn python_repr(self) -> String {
        format!("<Units.{}: '{}'>", self.python_name(), self.python_value())
    }
}

/// `lt.EnergyBalanceCarrier`: the carriers `EnergyPort.FUEL_CARRIERS` and `MASS_FLOW_FUELS` name.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum EnergyBalanceCarrier {
    /// `ELECTRICITY = "electricity"`.
    Electricity,
    /// `NATURAL_GAS = "natural_gas"`: natural gas, the carrier of `lt.LoadTypes.GAS`.
    NaturalGas,
    /// `HEATING_OIL = "heating_oil"`.
    HeatingOil,
    /// `PELLETS = "pellets"`.
    Pellets,
    /// `WOOD_CHIPS = "wood_chips"`.
    WoodChips,
    /// `HYDROGEN = "hydrogen"`: the carrier of `lt.LoadTypes.GREEN_HYDROGEN`.
    Hydrogen,
    /// `DIESEL = "diesel"`.
    Diesel,
    /// `DISTRICT_HEAT = "district_heat"`.
    DistrictHeat,
}

impl EnergyBalanceCarrier {
    /// `carrier.value`, the spelling a Python refusal names.
    pub fn python_value(self) -> &'static str {
        match self {
            Self::Electricity => "electricity",
            Self::NaturalGas => "natural_gas",
            Self::HeatingOil => "heating_oil",
            Self::Pellets => "pellets",
            Self::WoodChips => "wood_chips",
            Self::Hydrogen => "hydrogen",
            Self::Diesel => "diesel",
            Self::DistrictHeat => "district_heat",
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The two gases decode by both their Python value and their member name, and a refusal prints Python 3.11's
    /// `str` and `repr` of a str enum, not the value alone. Catches a decoder that accepts only one spelling, a
    /// spelling that names no member but is silently accepted, or a message that drops the class name.
    #[test]
    fn the_two_gases_keep_their_wire_spellings() {
        assert_eq!(LoadTypes::from_wire("Gas"), Some(LoadTypes::Gas)); // source: hisim/loadtypes.py, LoadTypes.GAS
        assert_eq!(LoadTypes::from_wire("GAS"), Some(LoadTypes::Gas)); // source: hisim/loadtypes.py, LoadTypes.GAS
        assert_eq!(LoadTypes::from_wire("Green Hydrogen"), Some(LoadTypes::GreenHydrogen)); // source: hisim/loadtypes.py, LoadTypes.GREEN_HYDROGEN
        assert_eq!(LoadTypes::from_wire("GREEN_HYDROGEN"), Some(LoadTypes::GreenHydrogen)); // source: hisim/loadtypes.py, LoadTypes.GREEN_HYDROGEN
        assert_eq!(LoadTypes::Gas.python_str(), "LoadTypes.GAS"); // source: Python 3.11's str of a str enum
        assert_eq!(LoadTypes::GreenHydrogen.python_str(), "LoadTypes.GREEN_HYDROGEN"); // source: Python 3.11's str of a str enum
        assert_eq!(LoadTypes::Electricity.python_repr(), "<LoadTypes.ELECTRICITY: 'Electricity'>"); // source: Python 3.11's repr of a str enum
        assert_eq!(LoadTypes::from_wire("no such gas"), None);
    }

    /// The two units of the meter's channels keep the names and values a wiring refusal prints; only an energy or
    /// a power takes the energy-port branch, a mass flow does not. Catches a refusal that prints the hand-over's
    /// member name where Python prints the value, or a unit classified as an energy when it is a mass flow.
    #[test]
    fn the_channel_units_keep_their_names_and_values() {
        assert_eq!(Units::from_wire("WATT_HOUR"), Some(Units::WattHour)); // source: hisim/loadtypes.py, Units.WATT_HOUR
        assert_eq!(Units::from_wire("KG_PER_SEC"), Some(Units::KgPerSec)); // source: hisim/loadtypes.py, Units.KG_PER_SEC
        assert_eq!(Units::WattHour.python_value(), "Wh"); // source: hisim/loadtypes.py, Units.WATT_HOUR
        assert_eq!(Units::KgPerSec.python_value(), "kg/s"); // source: hisim/loadtypes.py, Units.KG_PER_SEC
        assert_eq!(Units::WattHour.python_repr(), "<Units.WATT_HOUR: 'Wh'>"); // source: Python 3.11's repr of a str enum
        assert!(Units::WattHour.is_energy_in_kilowatt_hour());
        assert!(Units::Watt.is_power_in_kilowatt());
        assert!(!Units::KgPerSec.is_energy_in_kilowatt_hour());
        assert_eq!(EnergyBalanceCarrier::Hydrogen.python_value(), "hydrogen"); // source: hisim/loadtypes.py, EnergyBalanceCarrier.HYDROGEN
    }
}
