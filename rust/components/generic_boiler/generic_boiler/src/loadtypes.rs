//! `hisim/loadtypes.py`: the energy carriers the boiler burns, and the calorific basis its fuel is reported on.
//!
//! A realized configuration writes a `LoadTypes` member's name or its value; [`WireEnum`] maps both spellings.
//! `CalorificBasis.reported_for` decides whether a fuel's energy is booked on its gross or its net calorific value.

use hisim_component::{Refusal, WireEnum, WireEnumMember};

/// `lt.LoadTypes`: the carrier, energy domain or control signal of a port, as `hisim/loadtypes.py` declares it.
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

/// `lt.CalorificBasis`: the calorific value an amount of fuel energy is stated on.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CalorificBasis {
    /// The gross calorific value, GCV.
    Gross,
    /// The net calorific value, NCV.
    Net,
}

impl CalorificBasis {
    /// `CalorificBasis.reported_for`: the basis HiSim reports a fuel's energy on, by the fuel's own declaration.
    ///
    /// # Errors
    /// A `ValueError` refusal if the carrier is no fuel, with the accepted fuels in Python's order.
    pub fn reported_for(fuel: LoadTypes) -> Result<Self, Refusal> {
        match fuel {
            LoadTypes::Gas | LoadTypes::GreenHydrogen => Ok(Self::Gross),
            LoadTypes::Oil | LoadTypes::Pellets | LoadTypes::WoodChips | LoadTypes::Diesel => Ok(Self::Net),
            _ => Err(Refusal::value_error(format!(
                "{} is no fuel and has no calorific basis; the fuels are Gas, Green Hydrogen, Oil, Pellets, \
                 WoodChips, Diesel.",
                fuel.python_value()
            ))),
        }
    }
}
