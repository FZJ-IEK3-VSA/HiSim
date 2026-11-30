//! `hisim/subcomponents/pumps.py`: `ControllerLiftPump`, `PumpOperatingPoint` and `PumpedWater`, as the boiler uses them.
//!
//! The boiler's pump carries the burner's heat over the lift its controller asks for, between the rises that heat gives
//! at the pump's largest and smallest flow. `sized_for` builds it once from the maximal heat and the minimal lift.

use hisim_component::numbers::{py_float_repr, py_max, py_min};
use hisim_component::Refusal;
use hisim_hydronics::engine::WATER_SPECIFIC_HEAT_J_PER_KG_K;

/// `PumpedWater.SPECIFIC_HEAT_IN_JOULE_PER_KG_PER_KELVIN`: water's `c`, in J/(kg K).
pub const SPECIFIC_HEAT_IN_JOULE_PER_KG_PER_KELVIN: f64 = WATER_SPECIFIC_HEAT_J_PER_KG_K;

/// Python's float division, which raises `ZeroDivisionError` on an exact zero denominator.
///
/// Rust's division would give an infinity or a NaN there; every division of two Python floats in this crate uses this
/// one helper, with Python's bare message.
///
/// # Errors
/// A `ZeroDivisionError` refusal if the denominator is `0.0`, of either sign.
pub fn py_div(numerator: f64, denominator: f64) -> Result<f64, Refusal> {
    if denominator == 0.0 {
        return Err(Refusal::new("ZeroDivisionError", "float division by zero"));
    }
    Ok(numerator / denominator)
}

/// `PumpOperatingPoint`: the flow a pump runs, its unthrottled supply and whether its law was clamped.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct PumpOperatingPoint {
    /// `mass_flow_in_kg_per_second`: the flow through the device, in kg/s.
    pub mass_flow_in_kg_per_second: f64,
    /// `supply_temperature_in_celsius`: the water's outlet before a device's own limit, in °C.
    pub supply_temperature_in_celsius: f64,
    /// `flow_is_clamped`: whether the flow the law asked for lay outside its bounds.
    pub flow_is_clamped: bool,
}

/// `PumpedWater`: what every circulation pump knows about the water it moves.
pub struct PumpedWater;

impl PumpedWater {
    /// `PumpedWater.supply_temperature_in_celsius`: `T_ret + Q / (m c)`, or the return without flow.
    ///
    /// # Errors
    /// A `ZeroDivisionError` refusal where Python divides by a zero `m c`.
    pub fn supply_temperature_in_celsius(
        heat_power_in_watt: f64,
        return_temperature_in_celsius: f64,
        mass_flow_in_kg_per_second: f64,
    ) -> Result<f64, Refusal> {
        if mass_flow_in_kg_per_second <= 0.0 {
            return Ok(return_temperature_in_celsius);
        }
        Ok(return_temperature_in_celsius
            + py_div(heat_power_in_watt, mass_flow_in_kg_per_second * SPECIFIC_HEAT_IN_JOULE_PER_KG_PER_KELVIN)?)
    }

    /// `PumpedWater.check_mass_flow_bounds`: refuse bounds a pump cannot keep its flow between.
    ///
    /// # Errors
    /// A `ValueError` refusal for a non-finite or negative smallest flow, a NaN or non-positive largest flow, or a
    /// smallest flow above the largest, each with Python's message.
    pub fn check_mass_flow_bounds(
        minimal_mass_flow_in_kg_per_second: f64,
        maximal_mass_flow_in_kg_per_second: f64,
        pump_name: &str,
    ) -> Result<(), Refusal> {
        let smallest = minimal_mass_flow_in_kg_per_second;
        let largest = maximal_mass_flow_in_kg_per_second;
        if !smallest.is_finite() || smallest < 0.0 {
            return Err(Refusal::value_error(format!(
                "A {pump_name} needs a finite smallest flow of at least 0 kg/s, got {}.",
                py_float_repr(smallest)
            )));
        }
        if largest.is_nan() || largest <= 0.0 {
            return Err(Refusal::value_error(format!(
                "A {pump_name} needs a largest flow above 0 kg/s (infinity for none), got {}.",
                py_float_repr(largest)
            )));
        }
        if smallest > largest {
            return Err(Refusal::value_error(format!(
                "A {pump_name}'s smallest flow {} kg/s exceeds its largest flow {} kg/s.",
                py_float_repr(smallest),
                py_float_repr(largest)
            )));
        }
        Ok(())
    }

    /// `PumpedWater.operating_point_at_nearer_bound`: the nearer flow bound and the supply it carries the heat to.
    ///
    /// # Errors
    /// A `ZeroDivisionError` refusal where Python divides the heat by a zero `m c`.
    pub fn operating_point_at_nearer_bound(
        mass_flow_in_kg_per_second: f64,
        heat_power_in_watt: f64,
        return_temperature_in_celsius: f64,
        minimal_mass_flow_in_kg_per_second: f64,
        maximal_mass_flow_in_kg_per_second: f64,
    ) -> Result<PumpOperatingPoint, Refusal> {
        let bound_in_kg_per_second = py_min(
            py_max(mass_flow_in_kg_per_second, minimal_mass_flow_in_kg_per_second),
            maximal_mass_flow_in_kg_per_second,
        );
        Ok(PumpOperatingPoint {
            mass_flow_in_kg_per_second: bound_in_kg_per_second,
            supply_temperature_in_celsius: Self::supply_temperature_in_celsius(
                heat_power_in_watt,
                return_temperature_in_celsius,
                bound_in_kg_per_second,
            )?,
            flow_is_clamped: true,
        })
    }
}

/// `ControllerLiftPump`: the flow that carries heat over the lift the controller asks for, within its flow bounds.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct ControllerLiftPump {
    /// `minimal_mass_flow_in_kg_per_second`: the pump's smallest flow, in kg/s.
    pub minimal_mass_flow_in_kg_per_second: f64,
    /// `maximal_mass_flow_in_kg_per_second`: the pump's largest flow, in kg/s.
    pub maximal_mass_flow_in_kg_per_second: f64,
}

/// `ControllerLiftPump.sized_for`'s keyword-only arguments.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct PumpSizingRequest {
    /// `maximal_heat_power_in_watt`: the largest heat the device puts into the water, in W.
    pub maximal_heat_power_in_watt: f64,
    /// `minimal_lift_at_maximal_heat_in_kelvin`: the smallest lift at that heat, in K.
    pub minimal_lift_at_maximal_heat_in_kelvin: f64,
}

/// `ControllerLiftPump.operating_point`'s keyword-only arguments.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct OperatingPointRequest {
    /// `heat_power_in_watt`: the heat the device puts into the water, in W.
    pub heat_power_in_watt: f64,
    /// `return_temperature_in_celsius`: the water's inlet temperature, in °C.
    pub return_temperature_in_celsius: f64,
    /// `lift_to_supply_set_temperature_in_kelvin`: the lift the controller asks for, in K.
    pub lift_to_supply_set_temperature_in_kelvin: f64,
}

impl ControllerLiftPump {
    /// `ControllerLiftPump.sized_for`: `m_max = Q_max / (c lift_min)`, then the pump's own bounds check.
    ///
    /// # Errors
    /// A `ValueError` refusal for a lift or a resulting largest flow Python's pump refuses, and a `ZeroDivisionError`
    /// refusal for a zero lift that reaches a float division.
    pub fn sized_for(request: &PumpSizingRequest) -> Result<Self, Refusal> {
        let lift = request.minimal_lift_at_maximal_heat_in_kelvin;
        if lift.is_nan() || lift <= 0.0 {
            return Err(Refusal::value_error(format!(
                "A ControllerLiftPump sized for a minimal lift of {} K has no largest flow: the lift must be above 0 K.",
                py_float_repr(lift)
            )));
        }
        let maximal_mass_flow_in_kg_per_second =
            py_div(request.maximal_heat_power_in_watt, SPECIFIC_HEAT_IN_JOULE_PER_KG_PER_KELVIN * lift)?;
        if !maximal_mass_flow_in_kg_per_second.is_finite() || maximal_mass_flow_in_kg_per_second <= 0.0 {
            return Err(Refusal::value_error(format!(
                "A ControllerLiftPump sized for {} W over {} K has no finite largest flow above 0 kg/s, got {}: the \
                 heat must be finite and above 0.",
                py_float_repr(request.maximal_heat_power_in_watt),
                py_float_repr(lift),
                py_float_repr(maximal_mass_flow_in_kg_per_second)
            )));
        }
        let pump = Self { minimal_mass_flow_in_kg_per_second: 0.0, maximal_mass_flow_in_kg_per_second };
        PumpedWater::check_mass_flow_bounds(
            pump.minimal_mass_flow_in_kg_per_second,
            pump.maximal_mass_flow_in_kg_per_second,
            "ControllerLiftPump",
        )?;
        Ok(pump)
    }

    /// `ControllerLiftPump.operating_point`: clamp the lift, then return `m = Q / (c lift)` and `T_ret + lift`.
    ///
    /// Python's `max` and `min` keep the first argument on a tie and do no NaN handling, so the twin uses
    /// [`py_max`] and [`py_min`]; the smallest flow of a boiler's pump is 0 kg/s.
    ///
    /// # Errors
    /// A `ZeroDivisionError` refusal where Python divides by a zero lift or a zero `c m`.
    pub fn operating_point(&self, request: &OperatingPointRequest) -> Result<PumpOperatingPoint, Refusal> {
        let specific_heat = SPECIFIC_HEAT_IN_JOULE_PER_KG_PER_KELVIN;
        let mut lift_in_kelvin = py_max(
            request.lift_to_supply_set_temperature_in_kelvin,
            py_div(request.heat_power_in_watt, specific_heat * self.maximal_mass_flow_in_kg_per_second)?,
        );
        let smallest = self.minimal_mass_flow_in_kg_per_second;
        if smallest > 0.0 {
            lift_in_kelvin = py_min(lift_in_kelvin, py_div(request.heat_power_in_watt, specific_heat * smallest)?);
        }
        Ok(PumpOperatingPoint {
            mass_flow_in_kg_per_second: py_div(request.heat_power_in_watt, specific_heat * lift_in_kelvin)?,
            supply_temperature_in_celsius: request.return_temperature_in_celsius + lift_in_kelvin,
            flow_is_clamped: lift_in_kelvin != request.lift_to_supply_set_temperature_in_kelvin,
        })
    }
}
