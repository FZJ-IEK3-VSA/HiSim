//! The names of `hisim/loadtypes.py`'s `ComponentType` the energy manager's step branches on.
//!
//! The hand-over carries a ranked participant's type as the enum member's *name*, not its string value. Every
//! member that appears in one of the step's comparisons has a variant here; any other member becomes
//! [`ComponentType::Other`], for which the step writes no signal, leaves the surplus alone and publishes no
//! modifier, exactly as Python's chain of `if`/`elif` does.

/// A participant's component type, as the hand-over names it.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ComponentType {
    /// `BATTERY`: offered the surplus, and counted by its charging share in the decision surpluses.
    Battery,
    /// `CAR_BATTERY`: offered the surplus before its draw is subtracted.
    CarBattery,
    /// `CHP`: a producer, whose draw is added to the surplus.
    Chp,
    /// `ELECTROLYZER`: an ordinary consumer.
    Electrolyzer,
    /// `ELECTRIC_HEATING_SH`: an ordinary consumer.
    ElectricHeatingSh,
    /// `ELECTRIC_HEATING_DHW`: an ordinary consumer.
    ElectricHeatingDhw,
    /// `FUEL_CELL`: in no branch of the participant step, so it writes no signal.
    FuelCell,
    /// `HEAT_PUMP`: an ordinary consumer, and a hot-water set-temperature modifier when the raise is on.
    HeatPump,
    /// `HEAT_PUMP_BUILDING`: a consumer whose own need replaces its draw in the raise's budget.
    HeatPumpBuilding,
    /// `HEAT_PUMP_DHW`: a consumer that leaves the raise's budget unchanged.
    HeatPumpDhw,
    /// `RESIDENTS`: an ordinary consumer.
    Residents,
    /// `SMART_DEVICE`: an ordinary consumer.
    SmartDevice,
    /// `SOLAR_THERMAL_SYSTEM`: an ordinary consumer.
    SolarThermalSystem,
    /// `SURPLUS_CONTROLLER_DISTRICT`: subtracts its draw only from a positive surplus.
    SurplusControllerDistrict,
    /// Any other member of Python's enum: no branch of the step knows it.
    Other,
}

impl ComponentType {
    /// The participant kind a grown input's first tag names, or [`ComponentType::Other`] for a tag that is no
    /// `ComponentType` or a member no branch compares.
    ///
    /// `sort_source_weights_and_components` takes `source_tags[0]` as the participant's component type. The hand-over
    /// spells a tag `"<enum class>.<member name>"`, so a tag of another enum leaves every branch of the step
    /// unvisited, exactly as Python's comparisons of it with `ComponentType` members do.
    pub fn from_tag(tag: &str) -> Self {
        match tag.strip_prefix("ComponentType.") {
            Some(member) => Self::from_name(member),
            None => Self::Other,
        }
    }

    /// The participant kind the hand-over names, or [`ComponentType::Other`] for one no branch compares.
    pub fn from_name(name: &str) -> Self {
        match name {
            "BATTERY" => Self::Battery,
            "CAR_BATTERY" => Self::CarBattery,
            "CHP" => Self::Chp,
            "ELECTROLYZER" => Self::Electrolyzer,
            "ELECTRIC_HEATING_SH" => Self::ElectricHeatingSh,
            "ELECTRIC_HEATING_DHW" => Self::ElectricHeatingDhw,
            "FUEL_CELL" => Self::FuelCell,
            "HEAT_PUMP" => Self::HeatPump,
            "HEAT_PUMP_BUILDING" => Self::HeatPumpBuilding,
            "HEAT_PUMP_DHW" => Self::HeatPumpDhw,
            "RESIDENTS" => Self::Residents,
            "SMART_DEVICE" => Self::SmartDevice,
            "SOLAR_THERMAL_SYSTEM" => Self::SolarThermalSystem,
            "SURPLUS_CONTROLLER_DISTRICT" => Self::SurplusControllerDistrict,
            _ => Self::Other,
        }
    }

    /// Whether Python's first branch offers the participant the surplus before subtracting its draw.
    pub fn is_offered_the_surplus(self) -> bool {
        matches!(self, Self::Battery | Self::CarBattery)
    }

    /// Whether Python's consumer branch subtracts the draw and publishes what is left (or minus the draw).
    pub fn is_consumer(self) -> bool {
        matches!(
            self,
            Self::Residents
                | Self::Electrolyzer
                | Self::SmartDevice
                | Self::HeatPumpDhw
                | Self::HeatPump
                | Self::HeatPumpBuilding
                | Self::ElectricHeatingSh
                | Self::ElectricHeatingDhw
                | Self::SolarThermalSystem
        )
    }

    /// Whether Python's producer branch adds the participant's draw to the surplus.
    pub fn is_chp(self) -> bool {
        self == Self::Chp
    }

    /// Whether Python's district branch subtracts the draw only from a positive surplus.
    pub fn is_surplus_controller_district(self) -> bool {
        self == Self::SurplusControllerDistrict
    }

    /// Whether the participant is the battery whose charging limits the decision surpluses read.
    pub fn is_battery(self) -> bool {
        self == Self::Battery
    }

    /// Whether the participant's own need replaces its realized draw in the raise's budget.
    pub fn is_space_heating_heat_pump(self) -> bool {
        self == Self::HeatPumpBuilding
    }

    /// Whether the participant leaves the raise's budget unchanged.
    pub fn is_hot_water_heat_pump(self) -> bool {
        self == Self::HeatPumpDhw
    }

    /// Whether the participant publishes the building's and the space-heating storage's raises.
    pub fn raises_building_temperatures(self) -> bool {
        self == Self::HeatPumpBuilding
    }

    /// Whether the participant publishes the hot-water storage's raise.
    pub fn raises_hot_water_temperature(self) -> bool {
        matches!(self, Self::HeatPumpDhw | Self::HeatPump)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A member the step does not compare must behave like a fuel cell, not like a consumer.
    #[test]
    fn unknown_members_take_no_branch() {
        assert_eq!(ComponentType::from_tag("ComponentType.BATTERY"), ComponentType::Battery);
        assert_eq!(ComponentType::from_tag("InandOutputType.ELECTRICITY_TARGET"), ComponentType::Other);
        assert_eq!(ComponentType::from_tag("ComponentType.PV"), ComponentType::Other);
        assert_eq!(ComponentType::from_name("PV"), ComponentType::Other);
        let other = ComponentType::from_name("GAS_HEATER");
        assert!(!other.is_consumer());
        assert!(!other.is_offered_the_surplus());
        assert!(!other.raises_hot_water_temperature());
        assert!(ComponentType::from_name("FUEL_CELL").eq(&ComponentType::FuelCell));
        assert!(ComponentType::from_name("HEAT_PUMP_BUILDING").is_space_heating_heat_pump());
        assert!(ComponentType::from_name("HEAT_PUMP_DHW").is_hot_water_heat_pump());
        assert!(ComponentType::from_name("HEAT_PUMP").raises_hot_water_temperature());
    }
}
