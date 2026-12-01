//! `hisim/subcomponents/pumps.py`: `FixedLiftPump`, `PumpOperatingPoint` and `PumpedWater`, as the collector uses them.
//!
//! A temperature-sensor pump runs the flow that carries the collector's heat over its target lift. Outside the pump's
//! two flow bounds it runs the nearer bound, and the collector then solves the lift its curve gives at that flow.

use hisim_component::numbers::{py_float_repr, py_max, py_min};
use hisim_component::Refusal;
use hisim_hydronics::engine::WATER_SPECIFIC_HEAT_J_PER_KG_K;

/// `PumpedWater.SPECIFIC_HEAT_IN_JOULE_PER_KG_PER_KELVIN`: water's `c`, in J/(kg K).
pub const SPECIFIC_HEAT_IN_JOULE_PER_KG_PER_KELVIN: f64 = WATER_SPECIFIC_HEAT_J_PER_KG_K;

/// Python's float division, which raises `ZeroDivisionError` on an exact zero denominator.
///
/// Rust's division would give an infinity or a NaN there; every division of two Python floats in this crate uses this
/// one helper, with Python's bare message. A division with a numpy array on either side is IEEE's instead, and is
/// ported in `pvlib_irradiance` without this check.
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
    /// `supply_temperature_in_celsius`: the water's outlet, in °C.
    pub supply_temperature_in_celsius: f64,
    /// `flow_is_clamped`: whether the flow the law asked for lay outside its bounds.
    pub flow_is_clamped: bool,
}

/// `PumpedWater.check_mass_flow_bounds`'s keyword-only arguments.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct MassFlowBoundsRequest {
    /// `minimal_mass_flow_in_kg_per_second`: the pump's smallest flow, in kg/s.
    pub minimal_mass_flow_in_kg_per_second: f64,
    /// `maximal_mass_flow_in_kg_per_second`: the pump's largest flow, in kg/s.
    pub maximal_mass_flow_in_kg_per_second: f64,
    /// `pump_name`: the pump class, named in the error message.
    pub pump_name: &'static str,
}

/// `PumpedWater.operating_point_at_nearer_bound`'s keyword-only arguments.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct NearerBoundRequest {
    /// `mass_flow_in_kg_per_second`: the flow the pump's law asks for, in kg/s.
    pub mass_flow_in_kg_per_second: f64,
    /// `heat_power_in_watt`: the heat the water carries, in W.
    pub heat_power_in_watt: f64,
    /// `return_temperature_in_celsius`: the water's inlet temperature, in °C.
    pub return_temperature_in_celsius: f64,
    /// `minimal_mass_flow_in_kg_per_second`: the pump's smallest flow, in kg/s.
    pub minimal_mass_flow_in_kg_per_second: f64,
    /// `maximal_mass_flow_in_kg_per_second`: the pump's largest flow, in kg/s.
    pub maximal_mass_flow_in_kg_per_second: f64,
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
    pub fn check_mass_flow_bounds(request: &MassFlowBoundsRequest) -> Result<(), Refusal> {
        let smallest = request.minimal_mass_flow_in_kg_per_second;
        let largest = request.maximal_mass_flow_in_kg_per_second;
        let pump_name = request.pump_name;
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
    /// Python's `min(max(...))` uses [`py_min`] and [`py_max`], which keep the first argument on a tie and do no NaN
    /// handling.
    ///
    /// # Errors
    /// A `ZeroDivisionError` refusal where Python divides the heat by a zero `m c`.
    pub fn operating_point_at_nearer_bound(request: &NearerBoundRequest) -> Result<PumpOperatingPoint, Refusal> {
        let bound_in_kg_per_second = py_min(
            py_max(request.mass_flow_in_kg_per_second, request.minimal_mass_flow_in_kg_per_second),
            request.maximal_mass_flow_in_kg_per_second,
        );
        Ok(PumpOperatingPoint {
            mass_flow_in_kg_per_second: bound_in_kg_per_second,
            supply_temperature_in_celsius: Self::supply_temperature_in_celsius(
                request.heat_power_in_watt,
                request.return_temperature_in_celsius,
                bound_in_kg_per_second,
            )?,
            flow_is_clamped: true,
        })
    }
}

/// `FixedLiftPump.__init__`'s keyword-only arguments.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct FixedLiftPumpRequest {
    /// `target_lift_in_kelvin`: the lift the pump holds, in K.
    pub target_lift_in_kelvin: f64,
    /// `minimal_mass_flow_in_kg_per_second`: the pump's smallest flow, in kg/s.
    pub minimal_mass_flow_in_kg_per_second: f64,
    /// `maximal_mass_flow_in_kg_per_second`: the pump's largest flow, in kg/s.
    pub maximal_mass_flow_in_kg_per_second: f64,
}

/// `FixedLiftPump.operating_point`'s keyword-only arguments.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct OperatingPointRequest {
    /// `heat_power_in_watt`: the heat the water carries, in W.
    pub heat_power_in_watt: f64,
    /// `return_temperature_in_celsius`: the water's inlet temperature, in °C.
    pub return_temperature_in_celsius: f64,
}

/// `FixedLiftPump`: a temperature-sensor pump, the flow that carries heat over a fixed lift, within two flow bounds.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct FixedLiftPump {
    /// `target_lift_in_kelvin`: the lift the pump holds, in K, finite and above 0.
    pub target_lift_in_kelvin: f64,
    /// `minimal_mass_flow_in_kg_per_second`: the pump's smallest flow, in kg/s.
    pub minimal_mass_flow_in_kg_per_second: f64,
    /// `maximal_mass_flow_in_kg_per_second`: the pump's largest flow, in kg/s.
    pub maximal_mass_flow_in_kg_per_second: f64,
}

impl FixedLiftPump {
    /// `FixedLiftPump.__post_init__`: refuse a lift that is not finite and above 0 K, and bounds it cannot keep.
    ///
    /// The configuration reader has validated the lift and the flows before the hand-over was written, but the pump
    /// checks them itself when Python's `__init__` builds it.
    ///
    /// # Errors
    /// A `ValueError` refusal naming the lift or the bounds Python refuses.
    pub fn new(request: &FixedLiftPumpRequest) -> Result<Self, Refusal> {
        let lift = request.target_lift_in_kelvin;
        if !lift.is_finite() || lift <= 0.0 {
            return Err(Refusal::value_error(format!(
                "A FixedLiftPump needs a finite target lift above 0 K, got {}: its flow is the heat over c times that lift.",
                py_float_repr(lift)
            )));
        }
        PumpedWater::check_mass_flow_bounds(&MassFlowBoundsRequest {
            minimal_mass_flow_in_kg_per_second: request.minimal_mass_flow_in_kg_per_second,
            maximal_mass_flow_in_kg_per_second: request.maximal_mass_flow_in_kg_per_second,
            pump_name: "FixedLiftPump",
        })?;
        Ok(Self {
            target_lift_in_kelvin: lift,
            minimal_mass_flow_in_kg_per_second: request.minimal_mass_flow_in_kg_per_second,
            maximal_mass_flow_in_kg_per_second: request.maximal_mass_flow_in_kg_per_second,
        })
    }

    /// `FixedLiftPump.operating_point`: `m = Q / (c lift)`, the inlet plus the lift, or the nearer bound.
    ///
    /// # Errors
    /// A `ZeroDivisionError` refusal where Python divides the heat by a zero `c lift`.
    pub fn operating_point(&self, request: &OperatingPointRequest) -> Result<PumpOperatingPoint, Refusal> {
        let mass_flow_in_kg_per_second =
            py_div(request.heat_power_in_watt, SPECIFIC_HEAT_IN_JOULE_PER_KG_PER_KELVIN * self.target_lift_in_kelvin)?;
        if self.minimal_mass_flow_in_kg_per_second <= mass_flow_in_kg_per_second
            && mass_flow_in_kg_per_second <= self.maximal_mass_flow_in_kg_per_second
        {
            return Ok(PumpOperatingPoint {
                mass_flow_in_kg_per_second,
                supply_temperature_in_celsius: request.return_temperature_in_celsius + self.target_lift_in_kelvin,
                flow_is_clamped: false,
            });
        }
        PumpedWater::operating_point_at_nearer_bound(&NearerBoundRequest {
            mass_flow_in_kg_per_second,
            heat_power_in_watt: request.heat_power_in_watt,
            return_temperature_in_celsius: request.return_temperature_in_celsius,
            minimal_mass_flow_in_kg_per_second: self.minimal_mass_flow_in_kg_per_second,
            maximal_mass_flow_in_kg_per_second: self.maximal_mass_flow_in_kg_per_second,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The docstring's example: 1672 W over a 20 K lift at 4180 J/(kg K) run 0.02 kg/s and supply 60 °C.
    #[test]
    fn a_fixed_lift_pump_carries_heat_over_its_lift() {
        let pump = FixedLiftPump::new(&FixedLiftPumpRequest {
            target_lift_in_kelvin: 20.0,
            minimal_mass_flow_in_kg_per_second: 5.0 * 4.0 / 3600.0,
            maximal_mass_flow_in_kg_per_second: 40.0 * 4.0 / 3600.0,
        })
        .expect("a valid pump");
        let point = pump
            .operating_point(&OperatingPointRequest { heat_power_in_watt: 1672.0, return_temperature_in_celsius: 40.0 })
            .expect("a positive heat");
        assert_eq!(point.mass_flow_in_kg_per_second, 1672.0 / (4180.0 * 20.0));
        assert_eq!(point.supply_temperature_in_celsius, 60.0);
        assert!(!point.flow_is_clamped);
    }

    /// Outside the bounds the pump runs the nearer bound and the heat it carries gives the lift, `Q / (c m)`.
    #[test]
    fn a_clamped_pump_runs_its_bound_with_the_heat_that_bound_carries() {
        let smallest = 5.0 * 4.0 / 3600.0;
        let pump = FixedLiftPump::new(&FixedLiftPumpRequest {
            target_lift_in_kelvin: 20.0,
            minimal_mass_flow_in_kg_per_second: smallest,
            maximal_mass_flow_in_kg_per_second: 40.0 * 4.0 / 3600.0,
        })
        .expect("a valid pump");
        let point = pump
            .operating_point(&OperatingPointRequest { heat_power_in_watt: 200.0, return_temperature_in_celsius: 40.0 })
            .expect("a positive heat");
        assert!(point.flow_is_clamped);
        assert_eq!(point.mass_flow_in_kg_per_second, smallest);
        assert_eq!(point.supply_temperature_in_celsius, 40.0 + 200.0 / (smallest * 4180.0));
    }
}
