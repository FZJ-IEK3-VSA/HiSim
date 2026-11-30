//! `HeatingCurveControllerConfig` and `HeatDistributionSystemType` of `hisim/components/heating_curve.py`, read from
//! the realized configuration a whole component's hand-over carries.
//!
//! Python's reader has decoded the configuration, resolved its sized fields and validated the component's identity
//! before the hand-over is written. The four fields are therefore read as the types their configuration class
//! declares: three floats and one enum wire spelling. `HeatingCurveController.__init__` checks the temperatures it
//! reads; those checks live in [`crate::heating_curve`], not here.

use hisim_component::{Fields, Refusal, WireEnum, WireEnumMember};

/// `HeatingCurveControllerConfig.set_heating_threshold_outside_temperature_in_celsius`: the heating threshold, in °C.
pub const THRESHOLD_FIELD: &str = "set_heating_threshold_outside_temperature_in_celsius";
/// `HeatingCurveControllerConfig.heat_distribution_system_type`: the emitter the curve is drawn for.
pub const EMITTER_FIELD: &str = "heat_distribution_system_type";
/// `HeatingCurveControllerConfig.heating_reference_temperature_in_celsius`: the design day, in °C.
pub const DESIGN_DAY_FIELD: &str = "heating_reference_temperature_in_celsius";
/// `HeatingCurveControllerConfig.set_heating_temperature_for_building_in_celsius`: the room set temperature, in °C.
pub const ROOM_FIELD: &str = "set_heating_temperature_for_building_in_celsius";

/// `HeatDistributionSystemType`: the emitter that hands the circuit's heat to the room.
///
/// Every member carries its own name as its serialized value. Only member identity is meaningful; no ordinal is used.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum HeatDistributionSystemType {
    /// `HeatDistributionSystemType.RADIATOR`: a radiator, 70/55 °C on the design day.
    Radiator,
    /// `HeatDistributionSystemType.FLOORHEATING`: a floor heating, 35/28 °C on the design day.
    FloorHeating,
    /// `HeatDistributionSystemType.LOW_TEMPERATURE_RADIATOR`: a low-temperature radiator, 55/45 °C.
    LowTemperatureRadiator,
}

impl WireEnum for HeatDistributionSystemType {
    const PYTHON_NAME: &'static str = "HeatDistributionSystemType";
    const MEMBERS: &'static [Self] = &[Self::Radiator, Self::FloorHeating, Self::LowTemperatureRadiator];

    fn wire_member(self) -> WireEnumMember<Self> {
        match self {
            Self::Radiator => WireEnumMember::new("RADIATOR", "RADIATOR", &["RADIATOR"], self),
            Self::FloorHeating => WireEnumMember::new("FLOORHEATING", "FLOORHEATING", &["FLOORHEATING"], self),
            Self::LowTemperatureRadiator => WireEnumMember::new(
                "LOW_TEMPERATURE_RADIATOR",
                "LOW_TEMPERATURE_RADIATOR",
                &["LOW_TEMPERATURE_RADIATOR"],
                self,
            ),
        }
    }
}

/// `HeatingCurveControllerConfig`: the four resolved fields the heating curve's `__init__` reads.
///
/// A strict-JSON `null` in a numeric field is a NaN, as `hisim/rust_engine/twins.py` writes every non-finite float;
/// the component's finite-temperature check refuses it. The component identity is not held: the step computes with
/// the temperatures and the emitter type.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct HeatingCurveControllerConfig {
    /// The daily mean outside temperature above which space heating stops, in °C.
    pub set_heating_threshold_outside_temperature_in_celsius: f64,
    /// The emitter the curve is drawn for.
    pub heat_distribution_system_type: HeatDistributionSystemType,
    /// The outside temperature of the design day, in °C.
    pub heating_reference_temperature_in_celsius: f64,
    /// The room temperature the building is heated to, in °C.
    pub set_heating_temperature_for_building_in_celsius: f64,
}

impl HeatingCurveControllerConfig {
    /// Read the realized configuration from a hand-over's `config`, in the dataclass's field order.
    ///
    /// # Errors
    /// A `ValueError` refusal if a field is missing, is not of its declared type, or names no emitter member.
    pub fn from_fields(fields: &Fields) -> Result<Self, Refusal> {
        Ok(Self {
            set_heating_threshold_outside_temperature_in_celsius: fields.f64_or_nan(THRESHOLD_FIELD)?,
            heat_distribution_system_type: fields.wire_enum::<HeatDistributionSystemType>(EMITTER_FIELD)?,
            heating_reference_temperature_in_celsius: fields.f64_or_nan(DESIGN_DAY_FIELD)?,
            set_heating_temperature_for_building_in_celsius: fields.f64_or_nan(ROOM_FIELD)?,
        })
    }
}
