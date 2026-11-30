//! `hisim/subcomponents/pumps.py`: the circulation pump of the electric heater's hot-water circuit.
//!
//! `ElectricHeating.__init__` builds a `ControllerLiftPump()` with no smallest and no largest flow. Its
//! `operating_point` holds the lift the controller asks for between the rises the heat gives at the pump's largest
//! and smallest flow, then runs `m = Q / (c lift)` and supplies `T_ret + lift`. The other pump laws of the Python
//! module belong to other devices and are not mirrored here.

use hisim_component::numbers::{py_float_repr, py_max, py_min};
use hisim_component::Refusal;
use hisim_hydronics::engine::WATER_SPECIFIC_HEAT_J_PER_KG_K;

/// `PumpedWater`: what every circulation pump knows about the water it moves.
pub struct PumpedWater;

impl PumpedWater {
    /// `SPECIFIC_HEAT_IN_JOULE_PER_KG_PER_KELVIN`: water's `c`, in J/(kg K), from `hisim/hydronics.py`.
    pub const SPECIFIC_HEAT_IN_JOULE_PER_KG_PER_KELVIN: f64 = WATER_SPECIFIC_HEAT_J_PER_KG_K;

    /// `check_mass_flow_bounds`: refuse bounds a pump cannot keep its flow between.
    ///
    /// `0 <= m_min <= m_max`, `m_max > 0`, both in kg/s; an infinite largest flow is a pump without an upper bound.
    ///
    /// # Errors
    /// A `ValueError` refusal if the smallest flow is negative or not finite, the largest is NaN or not above 0,
    /// or the smallest exceeds the largest. The messages name the pump class and Python's `repr` of the values.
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
}

/// `PumpOperatingPoint`: the flow a pump runs in one pass and the temperature its water leaves at.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct PumpOperatingPoint {
    /// `mass_flow_in_kg_per_second`: the flow through the device, in kg/s.
    pub mass_flow_in_kg_per_second: f64,
    /// `supply_temperature_in_celsius`: the water's outlet, in °C, before any device limit.
    pub supply_temperature_in_celsius: f64,
    /// `flow_is_clamped`: whether the pump's law asked for a lift outside its bounds.
    pub flow_is_clamped: bool,
}

/// The keyword-only values of `ControllerLiftPump.operating_point`.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct ControllerLiftPumpRequest {
    /// `heat_power_in_watt`: the heat the device puts into the water, in W.
    pub heat_power_in_watt: f64,
    /// `return_temperature_in_celsius`: the water's inlet, in °C.
    pub return_temperature_in_celsius: f64,
    /// `lift_to_supply_set_temperature_in_kelvin`: the lift the controller asks for, in K.
    pub lift_to_supply_set_temperature_in_kelvin: f64,
}

/// `ControllerLiftPump`: a pump that carries the heat over the lift the controller asks for, within bounds.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct ControllerLiftPump {
    /// `minimal_mass_flow_in_kg_per_second`: the smallest flow the pump runs, in kg/s.
    pub minimal_mass_flow_in_kg_per_second: f64,
    /// `maximal_mass_flow_in_kg_per_second`: the largest flow, in kg/s; infinity for no upper bound.
    pub maximal_mass_flow_in_kg_per_second: f64,
}

impl ControllerLiftPump {
    /// `ControllerLiftPump()`: the electric heater's pump, with no smallest and no largest flow.
    ///
    /// # Errors
    /// A `ValueError` refusal if the bounds fail `PumpedWater.check_mass_flow_bounds`; the defaults pass.
    pub fn new() -> Result<Self, Refusal> {
        Self::with_bounds(0.0, f64::INFINITY)
    }

    /// `ControllerLiftPump.__post_init__`: check the bounds Python's dataclass declares.
    ///
    /// # Errors
    /// A `ValueError` refusal for bounds the pump cannot keep.
    pub fn with_bounds(
        minimal_mass_flow_in_kg_per_second: f64,
        maximal_mass_flow_in_kg_per_second: f64,
    ) -> Result<Self, Refusal> {
        PumpedWater::check_mass_flow_bounds(
            minimal_mass_flow_in_kg_per_second,
            maximal_mass_flow_in_kg_per_second,
            "ControllerLiftPump",
        )?;
        Ok(Self { minimal_mass_flow_in_kg_per_second, maximal_mass_flow_in_kg_per_second })
    }

    /// `operating_point`: the flow, supply and clamp flag of one pass, with Python's `max`/`min` and its order.
    ///
    /// The pump clamps the lift, not the flow, because that is the variable this law holds. An unbounded pump's
    /// `Q / (c m_max)` is `Q / infinity`, so it divides by an infinite flow as Python does.
    ///
    /// # Errors
    /// A `ZeroDivisionError` refusal where Python's float division has a zero divisor.
    pub fn operating_point(&self, request: &ControllerLiftPumpRequest) -> Result<PumpOperatingPoint, Refusal> {
        let specific_heat = PumpedWater::SPECIFIC_HEAT_IN_JOULE_PER_KG_PER_KELVIN;
        let lift_at_largest_flow =
            python_divide(request.heat_power_in_watt, specific_heat * self.maximal_mass_flow_in_kg_per_second)?;
        let mut lift_in_kelvin = py_max(request.lift_to_supply_set_temperature_in_kelvin, lift_at_largest_flow);
        let smallest = self.minimal_mass_flow_in_kg_per_second;
        if smallest > 0.0 {
            let lift_at_smallest_flow = python_divide(request.heat_power_in_watt, specific_heat * smallest)?;
            lift_in_kelvin = py_min(lift_in_kelvin, lift_at_smallest_flow);
        }
        let mass_flow_in_kg_per_second = python_divide(request.heat_power_in_watt, specific_heat * lift_in_kelvin)?;
        Ok(PumpOperatingPoint {
            mass_flow_in_kg_per_second,
            supply_temperature_in_celsius: request.return_temperature_in_celsius + lift_in_kelvin,
            flow_is_clamped: lift_in_kelvin != request.lift_to_supply_set_temperature_in_kelvin,
        })
    }
}

/// Python's division of two plain floats, which refuses a zero divisor instead of giving an infinity or a NaN.
///
/// # Errors
/// A `ZeroDivisionError` refusal with Python's message when the divisor is +0.0 or -0.0.
fn python_divide(numerator: f64, denominator: f64) -> Result<f64, Refusal> {
    if denominator == 0.0 {
        return Err(Refusal::new("ZeroDivisionError", "float division by zero"));
    }
    Ok(numerator / denominator)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Values recorded from Python's `ControllerLiftPump().operating_point`: an unbounded pump never clamps.
    #[test]
    fn the_unbounded_pumps_flow_and_supply_match_python() {
        let pump = ControllerLiftPump::new().expect("the default bounds are valid");
        assert_eq!(pump.minimal_mass_flow_in_kg_per_second, 0.0);
        assert!(pump.maximal_mass_flow_in_kg_per_second.is_infinite());
        assert_eq!(PumpedWater::SPECIFIC_HEAT_IN_JOULE_PER_KG_PER_KELVIN, 4180.0);
        for (heat, return_temperature, lift, flow, supply) in [
            (1500.0, 50.0, 25.0, 0.014354066985645933, 75.0),
            (1945.1880500000002, 50.811114569185534, 25.0, 0.018614239712918663, 75.81111456918553),
            (-1000.0, 50.0, 25.0, -0.009569377990430622, 75.0),
        ] {
            let point = pump
                .operating_point(&ControllerLiftPumpRequest {
                    heat_power_in_watt: heat,
                    return_temperature_in_celsius: return_temperature,
                    lift_to_supply_set_temperature_in_kelvin: lift,
                })
                .expect("a positive lift divides");
            assert_eq!(point.mass_flow_in_kg_per_second, flow, "flow at {heat} W");
            assert_eq!(point.supply_temperature_in_celsius, supply, "supply at {heat} W");
            assert!(!point.flow_is_clamped, "clamp at {heat} W");
        }
    }

    /// Python's bounded pump clamps the lift at the rises its smallest and largest flows allow.
    #[test]
    fn a_bounded_pump_clamps_the_lift_and_the_flow() {
        let pump = ControllerLiftPump::with_bounds(0.005, 0.5).expect("valid bounds");
        for (heat, lift, flow, supply) in
            [(100.0, 5.0, 0.005000000000000001, 44.78468899521531), (100000.0, 20.0, 0.5, 87.8468899521531)]
        {
            let point = pump
                .operating_point(&ControllerLiftPumpRequest {
                    heat_power_in_watt: heat,
                    return_temperature_in_celsius: 40.0,
                    lift_to_supply_set_temperature_in_kelvin: lift,
                })
                .expect("bounded operating point");
            assert_eq!(point.mass_flow_in_kg_per_second, flow, "flow at {heat} W");
            assert_eq!(point.supply_temperature_in_celsius, supply, "supply at {heat} W");
            assert!(point.flow_is_clamped, "clamp at {heat} W");
        }
    }

    /// The bounds' refusals name the same class, value and Python `repr` as `PumpedWater` does.
    #[test]
    fn bounds_refusals_match_pythons_messages() {
        for (smallest, largest, message) in [
            (-0.1, 1.0, "A ControllerLiftPump needs a finite smallest flow of at least 0 kg/s, got -0.1."),
            (f64::INFINITY, 1.0, "A ControllerLiftPump needs a finite smallest flow of at least 0 kg/s, got inf."),
            (0.0, 0.0, "A ControllerLiftPump needs a largest flow above 0 kg/s (infinity for none), got 0.0."),
            (0.1, f64::NAN, "A ControllerLiftPump needs a largest flow above 0 kg/s (infinity for none), got nan."),
            (0.2, 0.1, "A ControllerLiftPump's smallest flow 0.2 kg/s exceeds its largest flow 0.1 kg/s."),
        ] {
            let refusal = PumpedWater::check_mass_flow_bounds(smallest, largest, "ControllerLiftPump")
                .expect_err("invalid bounds");
            assert_eq!(refusal.class_name, "ValueError", "{smallest} / {largest}");
            assert_eq!(refusal.message, message, "{smallest} / {largest}");
        }
    }

    /// Python's plain-float division refuses a zero divisor where Rust would give an infinity or a NaN.
    #[test]
    fn a_zero_lift_refuses_with_pythons_zero_division_error() {
        let pump = ControllerLiftPump::new().expect("the default bounds are valid");
        let refusal = pump
            .operating_point(&ControllerLiftPumpRequest {
                heat_power_in_watt: 0.0,
                return_temperature_in_celsius: 40.0,
                lift_to_supply_set_temperature_in_kelvin: 0.0,
            })
            .expect_err("zero divisor");
        assert_eq!(refusal.class_name, "ZeroDivisionError");
        assert_eq!(refusal.message, "float division by zero");
    }
}
