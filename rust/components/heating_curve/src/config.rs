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
use hisim_config::{OwnFieldsView, RunPaths, SizingContext};
use serde_json::Value;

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
    /// `heating_threshold_for`: the heating threshold rises with the building's specific heating load, in W/m².
    #[must_use]
    pub fn heating_threshold_for(specific_heating_load_of_building_in_watt_per_m2: f64) -> f64 {
        if specific_heating_load_of_building_in_watt_per_m2 > 80.0 {
            20.0
        } else if specific_heating_load_of_building_in_watt_per_m2 > 50.0 {
            18.0
        } else {
            16.0
        }
    }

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

/// `HEATING_THRESHOLD_LAW`: `heating_threshold_for(Size.HEATING_LOAD_IN_WATT / Size.CONDITIONED_FLOOR_AREA_IN_M2)`.
///
/// # Errors
/// A `TypeError` for a missing fact, or a `ZeroDivisionError` where Python's float division by zero raises.
pub fn heating_threshold_law(
    ctx: &SizingContext,
    _own: Option<&dyn OwnFieldsView>,
    _paths: &RunPaths,
) -> Result<Value, Refusal> {
    let heating_load_in_watt = ctx.number("heating_load_in_watt")?;
    let conditioned_floor_area_in_m2 = ctx.number("conditioned_floor_area_in_m2")?;
    if conditioned_floor_area_in_m2 == 0.0 {
        return Err(Refusal::new("ZeroDivisionError", "float division by zero"));
    }
    let threshold =
        HeatingCurveControllerConfig::heating_threshold_for(heating_load_in_watt / conditioned_floor_area_in_m2);
    Ok(Value::from(threshold))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The threshold's three steps meet at 50 and 80 W/m², and the law divides the load by the area.
    #[test]
    fn the_threshold_steps_at_the_specific_heating_load() {
        let mut ctx = SizingContext::default();
        ctx.set("conditioned_floor_area_in_m2", Value::from(2.0)).expect("an area");
        for (load, expected) in [(100.0, 16.0), (160.0, 18.0), (200.0, 20.0)] {
            ctx.set("heating_load_in_watt", Value::from(load)).expect("a load");
            let value = heating_threshold_law(&ctx, None, &test_paths()).expect("a threshold");
            assert_eq!(value.as_f64(), Some(expected));
        }
    }

    /// A zero floor area is Python's float division by zero, not an infinite threshold.
    #[test]
    fn a_zero_floor_area_is_a_zero_division_error() {
        let mut ctx = SizingContext::default();
        ctx.set("heating_load_in_watt", Value::from(1.0)).expect("a load");
        ctx.set("conditioned_floor_area_in_m2", Value::from(0.0)).expect("an area");
        let refusal = heating_threshold_law(&ctx, None, &test_paths()).expect_err("a division by zero");
        assert_eq!(refusal.class_name, "ZeroDivisionError");
    }

    fn test_paths() -> RunPaths {
        RunPaths::new("/inputs", "/results", "/inputs/cache", "/work")
    }
}
