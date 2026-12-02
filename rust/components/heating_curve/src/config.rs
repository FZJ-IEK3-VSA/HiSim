//! `HeatingCurveControllerConfig` and `HeatDistributionSystemType` of `hisim/components/heating_curve.py`, read from
//! the realized configuration a whole component's hand-over carries.
//!
//! Python's reader has decoded the configuration, resolved its sized fields and validated the component's identity
//! before the hand-over is written. The four fields are therefore read as the types their configuration class
//! declares: three floats and one enum wire spelling. The component's own Python enum is declared once with
//! [`python_enum!`](hisim_component::python_enum), so its members and spellings have one spelling.
//! `HeatingCurveController.__init__` checks the temperatures it reads; those checks live in
//! [`crate::heating_curve`], not here.

use hisim_component::{Fields, Refusal};

/// `HeatingCurveControllerConfig.component_id`: the configuration's structured identity.
pub const COMPONENT_ID_FIELD: &str = "component_id";
/// `HeatingCurveControllerConfig.set_heating_threshold_outside_temperature_in_celsius`: the heating threshold, in °C.
pub const THRESHOLD_FIELD: &str = "set_heating_threshold_outside_temperature_in_celsius";
/// `HeatingCurveControllerConfig.heat_distribution_system_type`: the emitter the curve is drawn for.
pub const EMITTER_FIELD: &str = "heat_distribution_system_type";
/// `HeatingCurveControllerConfig.heating_reference_temperature_in_celsius`: the design day, in °C.
pub const DESIGN_DAY_FIELD: &str = "heating_reference_temperature_in_celsius";
/// `HeatingCurveControllerConfig.set_heating_temperature_for_building_in_celsius`: the room set temperature, in °C.
pub const ROOM_FIELD: &str = "set_heating_temperature_for_building_in_celsius";

hisim_component::python_enum! {
    /// `HeatDistributionSystemType`: the emitter that hands the circuit's heat to the room.
    ///
    /// Every member carries its own name as its serialized value. Only member identity is meaningful; no ordinal is
    /// used anywhere.
    pub enum HeatDistributionSystemType = "HeatDistributionSystemType" {
        Radiator = ("RADIATOR", "RADIATOR", ["RADIATOR"]),
        FloorHeating = ("FLOORHEATING", "FLOORHEATING", ["FLOORHEATING"]),
        LowTemperatureRadiator = (
            "LOW_TEMPERATURE_RADIATOR",
            "LOW_TEMPERATURE_RADIATOR",
            ["LOW_TEMPERATURE_RADIATOR"]
        ),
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
