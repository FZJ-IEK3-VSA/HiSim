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
    //! Unit tests of the pump's law `m = Q / (c lift)`, the lift its bounds allow, and the branch Python's
    //! non-finite and signed-zero inputs take. The harness compares the whole component with Python live; these
    //! tests work flows out from round heats and lifts and name each refusal's class and message.

    use super::*;

    /// Water's specific heat, in J/(kg K).
    const WATER_C: f64 = 4180.0; // source: hisim/hydronics.py, Water.SPECIFIC_HEAT_J_PER_KG_K

    /// Two floats agree bit for bit, or both are NaN: for a property of Python's order of operations.
    fn assert_same_bits(got: f64, expected: f64, what: &str) {
        if expected.is_nan() || got.is_nan() {
            assert!(got.is_nan() && expected.is_nan(), "{what}: {got:?} against {expected:?}");
        } else {
            assert_eq!(got.to_bits(), expected.to_bits(), "{what}: {got:?} against {expected:?}");
        }
    }

    /// Two floats agree to a last-bit tolerance, or both are NaN: a law that divides may round.
    fn assert_near(got: f64, expected: f64, what: &str) {
        if expected.is_nan() || got.is_nan() {
            assert!(got.is_nan() && expected.is_nan(), "{what}: {got:?} against {expected:?}");
        } else {
            assert!((got - expected).abs() <= 1e-9 * expected.abs().max(1.0), "{what}: {got:?} against {expected:?}");
        }
    }

    /// The electric heater's pump, unbounded as `__init__` builds it.
    fn unbounded_pump() -> ControllerLiftPump {
        ControllerLiftPump::new().expect("the default bounds are valid")
    }

    /// One successful call of the pump's law on round inputs.
    fn point(heat: f64, return_c: f64, lift: f64, pump: &ControllerLiftPump) -> PumpOperatingPoint {
        pump.operating_point(&ControllerLiftPumpRequest {
            heat_power_in_watt: heat,
            return_temperature_in_celsius: return_c,
            lift_to_supply_set_temperature_in_kelvin: lift,
        })
        .expect("a positive lift divides")
    }

    /// A pump that multiplied or divided in another order, clamped an ordinary flow, or forgot the lift in its
    /// supply would break the heat balance: 0.5 kg/s of water over 10 K carries 0.5 * 4180 * 10 = 20 900 W.
    #[test]
    fn the_unbounded_pump_runs_the_flow_that_carries_the_heat_over_the_lift() {
        let pump = unbounded_pump();
        assert_eq!(pump.minimal_mass_flow_in_kg_per_second, 0.0);
        assert_eq!(pump.maximal_mass_flow_in_kg_per_second, f64::INFINITY);
        assert_eq!(PumpedWater::SPECIFIC_HEAT_IN_JOULE_PER_KG_PER_KELVIN, WATER_C);
        for (heat, return_c, lift, flow) in [
            (20_900.0, 40.0, 10.0, 0.5),
            (4180.0, 50.0, 10.0, 0.1),
            (0.0, 50.0, 25.0, 0.0),
            (-1000.0, 50.0, 25.0, -1000.0 / (WATER_C * 25.0)),
        ] {
            let result = point(heat, return_c, lift, &pump);
            assert_same_bits(result.mass_flow_in_kg_per_second, heat / (WATER_C * lift), "flow");
            assert_eq!(result.mass_flow_in_kg_per_second, flow, "flow at {heat} W");
            assert_eq!(result.supply_temperature_in_celsius, return_c + lift, "supply at {heat} W");
            assert!(!result.flow_is_clamped, "an unbounded pump has no bound to clamp at {heat} W");
            assert_near(result.mass_flow_in_kg_per_second * WATER_C * lift, heat, "heat carried");
        }
    }

    /// Python divides by `c * lift` in one step: at 1500 W and 25 K that flow is one ULP above `1500 / c / 25`.
    /// A pump that split the division into two would give Python's other bits, which the harness compares live.
    #[test]
    fn the_pumps_flow_division_keeps_pythons_operation_order() {
        let one_division = 1500.0 / (WATER_C * 25.0);
        let two_divisions = 1500.0 / WATER_C / 25.0;
        assert_ne!(one_division, two_divisions, "the two orders must give different bits");
        assert_same_bits(point(1500.0, 50.0, 25.0, &unbounded_pump()).mass_flow_in_kg_per_second, one_division, "flow");
    }

    /// A bounded pump clamps the lift, not the flow: the lift stops at the rise the heat gives at the bound's flow,
    /// `Q / (c m_bound)`, so `Q / (c lift)` is that bound to rounding and the supply is the return plus the clamped
    /// lift. A pump that clamped the flow directly, or kept the controller's lift, would overstate the heat carried.
    #[test]
    fn a_bounded_pump_clamps_the_lift_to_the_rise_its_bounds_allow() {
        let smallest = 0.005;
        let largest = 0.5;
        let pump = ControllerLiftPump::with_bounds(smallest, largest).expect("valid bounds");
        // 100 W at 0.005 kg/s gives 100 / (4180 * 0.005) = 4.7847 K; the asked 5 K is above it.
        let at_smallest = 100.0 / (WATER_C * smallest);
        let low = point(100.0, 40.0, 5.0, &pump);
        assert_same_bits(low.mass_flow_in_kg_per_second, 100.0 / (WATER_C * at_smallest), "flow at the smallest bound");
        assert_near(low.mass_flow_in_kg_per_second, smallest, "flow at the smallest bound");
        assert_eq!(low.supply_temperature_in_celsius, 40.0 + at_smallest);
        assert!(low.flow_is_clamped);
        // 100 000 W at 0.5 kg/s gives 100 000 / (4180 * 0.5) = 47.8469 K; the asked 20 K is below it.
        let at_largest = 100_000.0 / (WATER_C * largest);
        let high = point(100_000.0, 40.0, 20.0, &pump);
        assert_same_bits(
            high.mass_flow_in_kg_per_second,
            100_000.0 / (WATER_C * at_largest),
            "flow at the largest bound",
        );
        assert_near(high.mass_flow_in_kg_per_second, largest, "flow at the largest bound");
        assert_eq!(high.supply_temperature_in_celsius, 40.0 + at_largest);
        assert!(high.flow_is_clamped);
        // 4180 W over 10 K is 0.1 kg/s, between the bounds: no clamp, and the water carries exactly the heat.
        let ordinary = point(4180.0, 40.0, 10.0, &pump);
        assert_eq!(ordinary.mass_flow_in_kg_per_second, 0.1);
        assert_eq!(ordinary.supply_temperature_in_celsius, 50.0);
        assert!(!ordinary.flow_is_clamped);
        assert_near(ordinary.mass_flow_in_kg_per_second * WATER_C * 10.0, 4180.0, "heat carried");
    }

    /// Python's `max`/`min` keep the first argument on a tie and do no NaN handling: an infinite, NaN, `-0.0` and
    /// subnormal heat or lift take the branch Python's comparisons name. A NaN guard, a saturated infinity or a
    /// zero-heat shortcut would move water (or refuse) on the wrong branch.
    #[test]
    fn non_finite_and_boundary_heats_and_lifts_take_pythons_branch() {
        let pump = unbounded_pump();
        let return_c = 50.0;
        // An infinite heat gives an infinite flow, a NaN heat a NaN flow, -0.0 a signed zero flow and a subnormal
        // heat a flow that underflows to zero; all keep the asked 25 K lift and its supply.
        for (heat, expected) in
            [(f64::INFINITY, f64::INFINITY), (f64::NAN, f64::NAN), (-0.0, -0.0), (f64::from_bits(1), 0.0)]
        {
            let result = point(heat, return_c, 25.0, &pump);
            assert_same_bits(result.mass_flow_in_kg_per_second, heat / (WATER_C * 25.0), "flow at heat {heat}");
            assert_same_bits(result.mass_flow_in_kg_per_second, expected, "flow at heat {heat}");
            assert_eq!(result.supply_temperature_in_celsius, return_c + 25.0);
            assert!(!result.flow_is_clamped, "heat {heat}");
        }
        // A NaN lift fails every comparison: NaN reaches the flow and supply, and `NaN != NaN` is true.
        let nan_lift = point(1500.0, return_c, f64::NAN, &pump);
        assert!(nan_lift.mass_flow_in_kg_per_second.is_nan());
        assert!(nan_lift.supply_temperature_in_celsius.is_nan());
        assert!(nan_lift.flow_is_clamped);
        // An infinite lift gives zero flow at an infinite supply; a subnormal lift gives an infinite flow at the
        // return itself, because the lift is too small to change a round temperature.
        let infinite_lift = point(1500.0, return_c, f64::INFINITY, &pump);
        assert_eq!(infinite_lift.mass_flow_in_kg_per_second, 0.0);
        assert_eq!(infinite_lift.supply_temperature_in_celsius, f64::INFINITY);
        assert!(!infinite_lift.flow_is_clamped);
        let subnormal = f64::from_bits(1);
        assert!(subnormal > 0.0 && subnormal < f64::MIN_POSITIVE, "the test needs a subnormal lift");
        let subnormal_lift = point(1500.0, return_c, subnormal, &pump);
        assert!(subnormal_lift.mass_flow_in_kg_per_second.is_infinite(), "a finite heat over a subnormal lift");
        assert_eq!(subnormal_lift.supply_temperature_in_celsius, return_c);
        assert!(!subnormal_lift.flow_is_clamped);
    }

    /// `check_mass_flow_bounds` refuses a smallest flow that is not finite or is negative, a largest flow that is
    /// NaN or not above zero, and a smallest above its largest, with Python's class and message. A signed zero, a
    /// subnormal and an infinite largest flow take the branch Python's checks name. A pump built on bad bounds would
    /// silently run outside its design.
    #[test]
    fn bounds_refusals_keep_pythons_class_and_message() {
        let cases: &[(f64, f64, &str)] = &[
            (-0.1, 1.0, "A ControllerLiftPump needs a finite smallest flow of at least 0 kg/s, got -0.1."),
            (f64::INFINITY, 1.0, "A ControllerLiftPump needs a finite smallest flow of at least 0 kg/s, got inf."),
            (f64::NAN, 1.0, "A ControllerLiftPump needs a finite smallest flow of at least 0 kg/s, got nan."),
            (0.0, 0.0, "A ControllerLiftPump needs a largest flow above 0 kg/s (infinity for none), got 0.0."),
            (0.0, -0.0, "A ControllerLiftPump needs a largest flow above 0 kg/s (infinity for none), got -0.0."),
            (
                0.0,
                f64::NEG_INFINITY,
                "A ControllerLiftPump needs a largest flow above 0 kg/s (infinity for none), got -inf.",
            ),
            (0.1, f64::NAN, "A ControllerLiftPump needs a largest flow above 0 kg/s (infinity for none), got nan."),
            (0.2, 0.1, "A ControllerLiftPump's smallest flow 0.2 kg/s exceeds its largest flow 0.1 kg/s."),
        ]; // source: hisim/subcomponents/pumps.py, PumpedWater.check_mass_flow_bounds
        for (smallest, largest, message) in cases {
            let refusal = PumpedWater::check_mass_flow_bounds(*smallest, *largest, "ControllerLiftPump")
                .expect_err("invalid bounds");
            assert_eq!(refusal.class_name, "ValueError", "{smallest} / {largest}");
            assert_eq!(refusal.message, *message, "{smallest} / {largest}");
        }
        // -0.0 is a finite smallest flow of 0, a subnormal is above 0, and an infinite largest is no upper bound.
        for (smallest, largest) in [(-0.0, 1.0), (0.0, f64::INFINITY), (0.0, f64::from_bits(1))] {
            PumpedWater::check_mass_flow_bounds(smallest, largest, "ControllerLiftPump").expect("valid bounds");
        }
    }

    /// Python's plain-float division refuses a zero divisor where Rust's `/` would give an infinity or NaN: a zero
    /// or `-0.0` lift, and a bounded pump whose clamped lift is zero because its heat is zero, all take that branch.
    /// A step that used Rust's division would publish a NaN flow instead of Python's `ZeroDivisionError`.
    #[test]
    fn a_zero_lift_refuses_with_pythons_zero_division_error() {
        let pump = unbounded_pump();
        for (heat, lift, bounded) in [(0.0, 0.0, false), (1500.0, 0.0, false), (1500.0, -0.0, false), (0.0, 25.0, true)]
        {
            let pump = if bounded { ControllerLiftPump::with_bounds(0.005, 0.5).expect("valid bounds") } else { pump };
            let refusal = pump
                .operating_point(&ControllerLiftPumpRequest {
                    heat_power_in_watt: heat,
                    return_temperature_in_celsius: 40.0,
                    lift_to_supply_set_temperature_in_kelvin: lift,
                })
                .expect_err("zero divisor");
            assert_eq!(refusal.class_name, "ZeroDivisionError", "{heat} W, {lift} K");
            assert_eq!(refusal.message, "float division by zero", "{heat} W, {lift} K");
        }
    }
}
