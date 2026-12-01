//! The parts of `hisim/loadtypes.py` the electricity meter's construction and wiring use:
//! `DistrictNames.is_district`, `EnergyRole`, `EnergyBalanceCarrier` and the two `InandOutputType` flow tags.
//!
//! `ElectricityMeter.__init__` asks `DistrictNames.is_district(config.component_id.building)` whether to declare its
//! two district outputs, and `i_simulate` asks the same question every step. Its first step reads the role and
//! carrier of the energy port of every feed and names the two flow tags in a refusal. The wire spellings of those
//! enums are declared once with `hisim_component::WireEnum`: the hand-over's typed ports spell a member by its name,
//! while Python's messages use its value or its name.

use hisim_component::{WireEnum, WireEnumMember};

/// `DistrictNames`: the five building names that denote a district rather than a single building.
pub struct DistrictNames;

/// One value of Python's `DistrictNames` enum.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DistrictName {
    /// `QUARTIER = "Quartier"`.
    Quartier,
    /// `BEZIRK = "Bezirk"`.
    Bezirk,
    /// `DISTRICT = "District"`.
    District,
    /// `AREA = "Area"`.
    Area,
    /// `NEIGHBORHOOD = "Neighborhood"`.
    Neighborhood,
}

impl WireEnum for DistrictName {
    const PYTHON_NAME: &'static str = "DistrictNames";
    const MEMBERS: &'static [Self] = &[Self::Quartier, Self::Bezirk, Self::District, Self::Area, Self::Neighborhood];

    fn wire_member(self) -> WireEnumMember<Self> {
        match self {
            Self::Quartier => WireEnumMember::new("QUARTIER", "Quartier", &["Quartier"], self),
            Self::Bezirk => WireEnumMember::new("BEZIRK", "Bezirk", &["Bezirk"], self),
            Self::District => WireEnumMember::new("DISTRICT", "District", &["District"], self),
            Self::Area => WireEnumMember::new("AREA", "Area", &["Area"], self),
            Self::Neighborhood => WireEnumMember::new("NEIGHBORHOOD", "Neighborhood", &["Neighborhood"], self),
        }
    }
}

impl DistrictNames {
    /// The five values of Python's `DistrictNames` enum, in their declaration order.
    pub const VALUES: [&'static str; 5] = ["Quartier", "Bezirk", "District", "Area", "Neighborhood"];

    /// `DistrictNames.is_district`: whether a building's name is one of the enum's values; `None` never is.
    ///
    /// A plain building such as `"BUI1"` is a string, not an enum member, and does not denote a district. The
    /// comparison is against the Python values only, so neither a member's uppercase name nor a different case
    /// matches.
    pub fn is_district(building: Option<&str>) -> bool {
        building.is_some_and(|name| DistrictName::from_wire(name).is_some())
    }
}

/// `EnergyRole`: the role an energy port has in its component's balance.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum EnergyRole {
    /// `CONSUMPTION = "consumption"`: energy enters the component.
    Consumption,
    /// `PRODUCTION = "production"`: useful energy leaves the component.
    Production,
    /// `LOSS = "loss"`: energy leaves unused, to the environment.
    Loss,
    /// `STORED_CHANGE = "stored_change"`: the change of the energy a store holds.
    StoredChange,
}

impl WireEnum for EnergyRole {
    const PYTHON_NAME: &'static str = "EnergyRole";
    const MEMBERS: &'static [Self] = &[Self::Consumption, Self::Production, Self::Loss, Self::StoredChange];

    fn wire_member(self) -> WireEnumMember<Self> {
        match self {
            Self::Consumption => WireEnumMember::new("CONSUMPTION", "consumption", &["CONSUMPTION"], self),
            Self::Production => WireEnumMember::new("PRODUCTION", "production", &["PRODUCTION"], self),
            Self::Loss => WireEnumMember::new("LOSS", "loss", &["LOSS"], self),
            Self::StoredChange => WireEnumMember::new("STORED_CHANGE", "stored_change", &["STORED_CHANGE"], self),
        }
    }
}

impl EnergyRole {
    /// `ElectricityMeter.FLOW_TAG_OF_ROLE`: the flow tag of the two roles a meter reads, `None` for the others.
    pub fn flow_tag(self) -> Option<FlowTag> {
        match self {
            Self::Consumption => Some(FlowTag::ElectricityConsumptionUncontrolled),
            Self::Production => Some(FlowTag::ElectricityProduction),
            Self::Loss | Self::StoredChange => None,
        }
    }
}

/// `EnergyBalanceCarrier`: the carrier of one energy port, whose Python value a refusal names.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum EnergyBalanceCarrier {
    /// `ELECTRICITY = "electricity"`.
    Electricity,
    /// `NATURAL_GAS = "natural_gas"`.
    NaturalGas,
    /// `HEATING_OIL = "heating_oil"`.
    HeatingOil,
    /// `PELLETS = "pellets"`.
    Pellets,
    /// `WOOD_CHIPS = "wood_chips"`.
    WoodChips,
    /// `HYDROGEN = "hydrogen"`.
    Hydrogen,
    /// `DIESEL = "diesel"`.
    Diesel,
    /// `DISTRICT_HEAT = "district_heat"`.
    DistrictHeat,
    /// `SPACE_HEATING_HEAT = "space_heating_heat"`.
    SpaceHeatingHeat,
    /// `DOMESTIC_HOT_WATER_HEAT = "domestic_hot_water_heat"`.
    DomesticHotWaterHeat,
    /// `COOLING = "cooling"`.
    Cooling,
    /// `AMBIENT_HEAT = "ambient_heat"`.
    AmbientHeat,
    /// `SOLAR = "solar"`.
    Solar,
    /// `ROOM_HEAT = "room_heat"`.
    RoomHeat,
    /// `DRIVING = "driving"`.
    Driving,
    /// `VEHICLE_ELECTRICITY = "vehicle_electricity"`.
    VehicleElectricity,
    /// `WIND_ELECTRICITY = "wind_electricity"`.
    WindElectricity,
}

impl WireEnum for EnergyBalanceCarrier {
    const PYTHON_NAME: &'static str = "EnergyBalanceCarrier";
    const MEMBERS: &'static [Self] = &[
        Self::Electricity,
        Self::NaturalGas,
        Self::HeatingOil,
        Self::Pellets,
        Self::WoodChips,
        Self::Hydrogen,
        Self::Diesel,
        Self::DistrictHeat,
        Self::SpaceHeatingHeat,
        Self::DomesticHotWaterHeat,
        Self::Cooling,
        Self::AmbientHeat,
        Self::Solar,
        Self::RoomHeat,
        Self::Driving,
        Self::VehicleElectricity,
        Self::WindElectricity,
    ];

    fn wire_member(self) -> WireEnumMember<Self> {
        match self {
            Self::Electricity => WireEnumMember::new("ELECTRICITY", "electricity", &["ELECTRICITY"], self),
            Self::NaturalGas => WireEnumMember::new("NATURAL_GAS", "natural_gas", &["NATURAL_GAS"], self),
            Self::HeatingOil => WireEnumMember::new("HEATING_OIL", "heating_oil", &["HEATING_OIL"], self),
            Self::Pellets => WireEnumMember::new("PELLETS", "pellets", &["PELLETS"], self),
            Self::WoodChips => WireEnumMember::new("WOOD_CHIPS", "wood_chips", &["WOOD_CHIPS"], self),
            Self::Hydrogen => WireEnumMember::new("HYDROGEN", "hydrogen", &["HYDROGEN"], self),
            Self::Diesel => WireEnumMember::new("DIESEL", "diesel", &["DIESEL"], self),
            Self::DistrictHeat => WireEnumMember::new("DISTRICT_HEAT", "district_heat", &["DISTRICT_HEAT"], self),
            Self::SpaceHeatingHeat => {
                WireEnumMember::new("SPACE_HEATING_HEAT", "space_heating_heat", &["SPACE_HEATING_HEAT"], self)
            }
            Self::DomesticHotWaterHeat => WireEnumMember::new(
                "DOMESTIC_HOT_WATER_HEAT",
                "domestic_hot_water_heat",
                &["DOMESTIC_HOT_WATER_HEAT"],
                self,
            ),
            Self::Cooling => WireEnumMember::new("COOLING", "cooling", &["COOLING"], self),
            Self::AmbientHeat => WireEnumMember::new("AMBIENT_HEAT", "ambient_heat", &["AMBIENT_HEAT"], self),
            Self::Solar => WireEnumMember::new("SOLAR", "solar", &["SOLAR"], self),
            Self::RoomHeat => WireEnumMember::new("ROOM_HEAT", "room_heat", &["ROOM_HEAT"], self),
            Self::Driving => WireEnumMember::new("DRIVING", "driving", &["DRIVING"], self),
            Self::VehicleElectricity => {
                WireEnumMember::new("VEHICLE_ELECTRICITY", "vehicle_electricity", &["VEHICLE_ELECTRICITY"], self)
            }
            Self::WindElectricity => {
                WireEnumMember::new("WIND_ELECTRICITY", "wind_electricity", &["WIND_ELECTRICITY"], self)
            }
        }
    }
}

/// `InandOutputType`: the two flow tags `ElectricityMeter.FLOW_TAG_OF_ROLE` maps a port's role to.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum FlowTag {
    /// `ELECTRICITY_PRODUCTION = "ElectricityProduction"`.
    ElectricityProduction,
    /// `ELECTRICITY_CONSUMPTION_UNCONTROLLED = "Consumption without any EMS control"`.
    ElectricityConsumptionUncontrolled,
}

impl WireEnum for FlowTag {
    const PYTHON_NAME: &'static str = "InandOutputType";
    const MEMBERS: &'static [Self] = &[Self::ElectricityProduction, Self::ElectricityConsumptionUncontrolled];

    fn wire_member(self) -> WireEnumMember<Self> {
        match self {
            Self::ElectricityProduction => WireEnumMember::new(
                "ELECTRICITY_PRODUCTION",
                "ElectricityProduction",
                &["ELECTRICITY_PRODUCTION"],
                self,
            ),
            Self::ElectricityConsumptionUncontrolled => WireEnumMember::new(
                "ELECTRICITY_CONSUMPTION_UNCONTROLLED",
                "Consumption without any EMS control",
                &["ELECTRICITY_CONSUMPTION_UNCONTROLLED"],
                self,
            ),
        }
    }
}

#[cfg(test)]
mod tests {
    use hisim_component::Fields;
    use serde_json::json;

    use super::*;

    /// Catches a district check that accepts a missing building, an ordinary building name, or a member's name or
    /// case instead of one of Python's five district values.
    #[test]
    fn every_district_value_is_recognised() {
        let district_names = DistrictNames::VALUES; // source: hisim/loadtypes.py, class DistrictNames
        for name in district_names {
            assert!(DistrictNames::is_district(Some(name)), "{name}");
        }
        assert!(!DistrictNames::is_district(None));
        assert!(!DistrictNames::is_district(Some("BUI1")));
        assert!(!DistrictNames::is_district(Some("DISTRICT"))); // a member's name, not its value
        assert!(!DistrictNames::is_district(Some("district"))); // the value in another case
    }

    /// Catches a wire spelling mapped to the wrong enum member, or a missing key defaulted instead of refused with
    /// Python's `ValueError` naming the key.
    #[test]
    fn wire_spellings_follow_the_python_enums() {
        let building: Fields = serde_json::from_value(json!({"building": "District"})).expect("fields"); // source: hisim/loadtypes.py, DistrictNames.DISTRICT
        assert_eq!(building.wire_enum::<DistrictName>("building").expect("a value"), DistrictName::District);
        let role: Fields = serde_json::from_value(json!({"role": "PRODUCTION"})).expect("fields"); // source: hisim/loadtypes.py, EnergyRole.PRODUCTION
        assert_eq!(role.wire_enum::<EnergyRole>("role").expect("a member"), EnergyRole::Production);
        let refusal = building.wire_enum::<DistrictName>("missing").expect_err("a missing key");
        assert_eq!(refusal.class_name, "ValueError");
        assert!(refusal.message.contains("missing"), "{}", refusal.message);
    }

    /// Catches a loss or stored-change role gaining a meter flow tag, or a refusal message that spells a Python
    /// enum's value or name wrong.
    #[test]
    fn only_consumption_and_production_carry_a_meter_flow_tag() {
        use hisim_component::WireEnum as _;

        assert_eq!(EnergyRole::Consumption.flow_tag(), Some(FlowTag::ElectricityConsumptionUncontrolled));
        assert_eq!(EnergyRole::Production.flow_tag(), Some(FlowTag::ElectricityProduction));
        assert_eq!(EnergyRole::Loss.flow_tag(), None);
        assert_eq!(EnergyRole::StoredChange.flow_tag(), None);
        assert_eq!(EnergyRole::Production.python_value(), "production"); // source: hisim/loadtypes.py, EnergyRole.PRODUCTION
        assert_eq!(EnergyBalanceCarrier::VehicleElectricity.python_value(), "vehicle_electricity"); // source: hisim/loadtypes.py, EnergyBalanceCarrier.VEHICLE_ELECTRICITY
        assert_eq!(
            FlowTag::ElectricityProduction.python_name(),
            "ELECTRICITY_PRODUCTION" // source: hisim/loadtypes.py, InandOutputType.ELECTRICITY_PRODUCTION
        );
    }
}
