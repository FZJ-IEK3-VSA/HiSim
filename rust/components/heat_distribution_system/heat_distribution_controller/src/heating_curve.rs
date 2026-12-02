//! `hisim/components/heating_curve.py`: `HeatDistributionSystemType` and `EmitterDesign.for_type`, which the heat
//! distribution controller's configuration and its sizing fact use.
//!
//! `HeatDistributionControllerConfig.heating_system` names one of the three emitters, and
//! `HeatDistributionControllerInformation` derives the water mass flow that carries the building's heating load at
//! that emitter's design temperature difference. The heating curve itself and its supply-temperature law belong to
//! another component and are not mirrored here.

/// `EmitterDesign.for_type`: a floor heating's maximal supply temperature on the design day, in °C.
const FLOORHEATING_SUPPLY_IN_CELSIUS: f64 = 35.0;
/// `EmitterDesign.for_type`: a floor heating's maximal return temperature on the design day, in °C.
const FLOORHEATING_RETURN_IN_CELSIUS: f64 = 28.0;
/// `EmitterDesign.for_type`: a floor heating's emitter exponent, dimensionless.
const FLOORHEATING_EXPONENT: f64 = 1.1;
/// `EmitterDesign.for_type`: a low-temperature radiator's maximal supply temperature on the design day, in °C.
const LOW_TEMPERATURE_RADIATOR_SUPPLY_IN_CELSIUS: f64 = 55.0;
/// `EmitterDesign.for_type`: a low-temperature radiator's maximal return temperature on the design day, in °C.
const LOW_TEMPERATURE_RADIATOR_RETURN_IN_CELSIUS: f64 = 45.0;
/// `EmitterDesign.for_type`: a low-temperature radiator's emitter exponent, dimensionless.
const LOW_TEMPERATURE_RADIATOR_EXPONENT: f64 = 1.2;
/// `EmitterDesign.for_type`: a radiator's maximal supply temperature on the design day, in °C.
const RADIATOR_SUPPLY_IN_CELSIUS: f64 = 70.0;
/// `EmitterDesign.for_type`: a radiator's maximal return temperature on the design day, in °C.
const RADIATOR_RETURN_IN_CELSIUS: f64 = 55.0;
/// `EmitterDesign.for_type`: a radiator's emitter exponent, dimensionless.
const RADIATOR_EXPONENT: f64 = 1.3;

hisim_component::python_enum! {
    /// `HeatDistributionSystemType`: the emitter that hands the circuit's heat to the room.
    ///
    /// Every member carries its own name as its serialized value; only member identity is meaningful, no ordinal is
    /// used.
    pub enum HeatDistributionSystemType = "HeatDistributionSystemType" {
        Radiator = ("RADIATOR", "RADIATOR", ["RADIATOR"]),
        Floorheating = ("FLOORHEATING", "FLOORHEATING", ["FLOORHEATING"]),
        LowTemperatureRadiator = (
            "LOW_TEMPERATURE_RADIATOR",
            "LOW_TEMPERATURE_RADIATOR",
            ["LOW_TEMPERATURE_RADIATOR"]
        ),
    }
}

/// `EmitterDesign`: an emitter's supply and return temperatures on the coldest day, in °C, and its exponent.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct EmitterDesign {
    /// `maximal_supply_temperature_in_celsius`: the supply on the design day, in °C.
    pub maximal_supply_temperature_in_celsius: f64,
    /// `maximal_return_temperature_in_celsius`: the return on the design day, in °C.
    pub maximal_return_temperature_in_celsius: f64,
    /// `exponent`: the emitter exponent of its heat output over the temperature difference to the room.
    pub exponent: f64,
}

impl EmitterDesign {
    /// `EmitterDesign.for_type`: the design point of an emitter type, from the hplib heating-system table.
    ///
    /// Floor heating is 35/28 °C with exponent 1.1, low-temperature radiators 55/45 °C with 1.2, radiators 70/55 °C
    /// with 1.3. The controller's mass flow uses only the supply and return temperatures.
    pub fn for_type(heat_distribution_system_type: HeatDistributionSystemType) -> Self {
        match heat_distribution_system_type {
            HeatDistributionSystemType::Floorheating => Self {
                maximal_supply_temperature_in_celsius: FLOORHEATING_SUPPLY_IN_CELSIUS,
                maximal_return_temperature_in_celsius: FLOORHEATING_RETURN_IN_CELSIUS,
                exponent: FLOORHEATING_EXPONENT,
            },
            HeatDistributionSystemType::LowTemperatureRadiator => Self {
                maximal_supply_temperature_in_celsius: LOW_TEMPERATURE_RADIATOR_SUPPLY_IN_CELSIUS,
                maximal_return_temperature_in_celsius: LOW_TEMPERATURE_RADIATOR_RETURN_IN_CELSIUS,
                exponent: LOW_TEMPERATURE_RADIATOR_EXPONENT,
            },
            HeatDistributionSystemType::Radiator => Self {
                maximal_supply_temperature_in_celsius: RADIATOR_SUPPLY_IN_CELSIUS,
                maximal_return_temperature_in_celsius: RADIATOR_RETURN_IN_CELSIUS,
                exponent: RADIATOR_EXPONENT,
            },
        }
    }
}
