//! `hisim/subcomponents/pumps.py`: `PumpOperatingPoint`, `PumpedWater` and `FixedLiftPump`, the one pump the district
//! heating substation builds.
//!
//! `FixedLiftPump` is the temperature-sensor pump: it runs the flow that carries a heat over its target lift, within
//! a smallest and a largest flow. Outside those bounds `PumpedWater.operating_point_at_nearer_bound` runs the nearer
//! bound and the supply follows the heat at that flow. The substation builds its hot-water pump with a 100 K target
//! lift and no bounds, so its flow is the connected load over `c * 100 K`. Python's `min`, `max` and float `repr`
//! come from `hisim_component::numbers`; water's specific heat is `hisim-hydronics`' constant, as `PumpedWater` reads it
//! from `hydronics.Water`.

use hisim_component::numbers::{py_float_repr, py_max, py_min};
use hisim_component::Refusal;
use hisim_hydronics::engine::WATER_SPECIFIC_HEAT_J_PER_KG_K;

use crate::py_div;

/// `PumpOperatingPoint`: the flow a pump runs in one pass and the temperature its water leaves at.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct PumpOperatingPoint {
    /// `mass_flow_in_kg_per_second`: the flow through the device, in kg/s.
    pub mass_flow_in_kg_per_second: f64,
    /// `supply_temperature_in_celsius`: the water's outlet before any limit the device sets, in °C.
    pub supply_temperature_in_celsius: f64,
    /// `flow_is_clamped`: whether the law's flow lay outside the pump's bounds.
    pub flow_is_clamped: bool,
}

/// The keyword-only arguments of `PumpedWater.operating_point_at_nearer_bound`.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct NearerBoundRequest {
    /// The flow the pump's law asks for, in kg/s, outside the bounds.
    pub mass_flow_in_kg_per_second: f64,
    /// The heat the device puts into the water, in W.
    pub heat_power_in_watt: f64,
    /// The temperature the water enters the device at, in °C.
    pub return_temperature_in_celsius: f64,
    /// The pump's smallest flow, in kg/s.
    pub minimal_mass_flow_in_kg_per_second: f64,
    /// The pump's largest flow, in kg/s.
    pub maximal_mass_flow_in_kg_per_second: f64,
}

/// `PumpedWater`: what every circulation pump knows about the water it moves.
pub struct PumpedWater;

impl PumpedWater {
    /// `SPECIFIC_HEAT_IN_JOULE_PER_KG_PER_KELVIN`: water's `c`, in J/(kg K), from `hydronics.Water`.
    pub const SPECIFIC_HEAT_IN_JOULE_PER_KG_PER_KELVIN: f64 = WATER_SPECIFIC_HEAT_J_PER_KG_K;

    /// `PumpedWater.supply_temperature_in_celsius`: `T_ret + Q / (m c)`, or the return without a positive flow.
    ///
    /// Python returns the return temperature when `m <= 0`; a NaN flow fails that comparison, so it reaches the
    /// division and carries the NaN into the supply.
    ///
    /// # Errors
    /// A `ZeroDivisionError` refusal where Python's float division by zero raises one.
    pub fn supply_temperature_in_celsius(
        heat_power_in_watt: f64,
        return_temperature_in_celsius: f64,
        mass_flow_in_kg_per_second: f64,
    ) -> Result<f64, Refusal> {
        if mass_flow_in_kg_per_second <= 0.0 {
            return Ok(return_temperature_in_celsius);
        }
        Ok(return_temperature_in_celsius
            + py_div(heat_power_in_watt, mass_flow_in_kg_per_second * Self::SPECIFIC_HEAT_IN_JOULE_PER_KG_PER_KELVIN)?)
    }

    /// `PumpedWater.check_mass_flow_bounds`: refuse bounds a pump cannot keep its flow between.
    ///
    /// `0 <= m_min <= m_max`, `m_max > 0`, both in kg/s; an infinite largest flow is a pump without an upper bound.
    /// A NaN smallest flow is not finite, and a NaN largest flow is named by `isnan`.
    ///
    /// # Errors
    /// A `ValueError` refusal with Python's message for the first bound that fails.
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

    /// `PumpedWater.operating_point_at_nearer_bound`: the bound nearer the law's flow, and the supply at that bound.
    ///
    /// Python's `min(max(m, m_min), m_max)` keeps the first argument on a tie and does no NaN handling, so
    /// [`py_max`] and [`py_min`] stand in for the builtins.
    ///
    /// # Errors
    /// A `ZeroDivisionError` refusal where the supply's float division by zero raises one.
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

/// `FixedLiftPump`: a temperature-sensor pump, `m = Q / (c dT_target)`, within a smallest and a largest flow.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct FixedLiftPump {
    /// `target_lift_in_kelvin`: the lift the pump holds, in K, finite and above 0.
    pub target_lift_in_kelvin: f64,
    /// `minimal_mass_flow_in_kg_per_second`: the smallest flow the pump runs, in kg/s.
    pub minimal_mass_flow_in_kg_per_second: f64,
    /// `maximal_mass_flow_in_kg_per_second`: the largest flow, in kg/s; infinity for none.
    pub maximal_mass_flow_in_kg_per_second: f64,
}

impl FixedLiftPump {
    /// `FixedLiftPump.__post_init__`: refuse a target lift that is not finite and above 0 K, and bad flow bounds.
    ///
    /// # Errors
    /// A `ValueError` refusal with Python's message for the lift or the bounds.
    pub fn new(
        target_lift_in_kelvin: f64,
        minimal_mass_flow_in_kg_per_second: f64,
        maximal_mass_flow_in_kg_per_second: f64,
    ) -> Result<Self, Refusal> {
        if !target_lift_in_kelvin.is_finite() || target_lift_in_kelvin <= 0.0 {
            return Err(Refusal::value_error(format!(
                "A FixedLiftPump needs a finite target lift above 0 K, got {}: its flow is the heat over c times that lift.",
                py_float_repr(target_lift_in_kelvin)
            )));
        }
        PumpedWater::check_mass_flow_bounds(
            minimal_mass_flow_in_kg_per_second,
            maximal_mass_flow_in_kg_per_second,
            "FixedLiftPump",
        )?;
        Ok(Self { target_lift_in_kelvin, minimal_mass_flow_in_kg_per_second, maximal_mass_flow_in_kg_per_second })
    }

    /// `FixedLiftPump.operating_point`: the flow that carries a heat over the target lift, and the outlet in °C.
    ///
    /// Inside the bounds the outlet is the return plus the target lift and the flow is not clamped. Outside them the
    /// pump runs the nearer bound and the outlet follows the heat at that flow.
    ///
    /// # Errors
    /// A `ZeroDivisionError` refusal where a Python float division by zero raises one.
    pub fn operating_point(
        &self,
        heat_power_in_watt: f64,
        return_temperature_in_celsius: f64,
    ) -> Result<PumpOperatingPoint, Refusal> {
        let mass_flow_in_kg_per_second = py_div(
            heat_power_in_watt,
            PumpedWater::SPECIFIC_HEAT_IN_JOULE_PER_KG_PER_KELVIN * self.target_lift_in_kelvin,
        )?;
        // Python's chained `m_min <= m <= m_max`: a NaN flow fails both comparisons and so is clamped.
        if self.minimal_mass_flow_in_kg_per_second <= mass_flow_in_kg_per_second
            && mass_flow_in_kg_per_second <= self.maximal_mass_flow_in_kg_per_second
        {
            return Ok(PumpOperatingPoint {
                mass_flow_in_kg_per_second,
                supply_temperature_in_celsius: return_temperature_in_celsius + self.target_lift_in_kelvin,
                flow_is_clamped: false,
            });
        }
        PumpedWater::operating_point_at_nearer_bound(&NearerBoundRequest {
            mass_flow_in_kg_per_second,
            heat_power_in_watt,
            return_temperature_in_celsius,
            minimal_mass_flow_in_kg_per_second: self.minimal_mass_flow_in_kg_per_second,
            maximal_mass_flow_in_kg_per_second: self.maximal_mass_flow_in_kg_per_second,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Water's specific heat, in J/(kg K).
    const WATER_C: f64 = 4180.0; // source: hisim/hydronics.py, Water.SPECIFIC_HEAT_J_PER_KG_K
    /// The substation's hot-water design lift, in K.
    const DESIGN_LIFT_IN_KELVIN: f64 = 100.0; // source: hisim/components/generic_district_heating.py, DistrictHeating.DHW_PUMP_DESIGN_LIFT_IN_KELVIN

    /// The substation's pump, built as `DistrictHeating.__init__` builds it.
    fn pump() -> FixedLiftPump {
        FixedLiftPump::new(DESIGN_LIFT_IN_KELVIN, 0.0, f64::INFINITY).expect("the design lift and no bounds")
    }

    /// Two floats agree bit for bit, or both are NaN.
    fn assert_same_bits(got: f64, expected: f64, what: &str) {
        if expected.is_nan() || got.is_nan() {
            assert!(got.is_nan() && expected.is_nan(), "{what}: {got:?} against {expected:?}");
        } else {
            assert_eq!(got.to_bits(), expected.to_bits(), "{what}: {got:?} against {expected:?}");
        }
    }

    /// The pump runs the flow `Q / (c * 100 K)` that carries the heat over its 100 K lift, and supplies the return
    /// plus that lift. With no heat it still states the lift at zero flow. A pump that multiplied in another order,
    /// clamped an ordinary flow, or let a positive flow change the lift would break the substation's heat balance.
    #[test]
    fn the_fixed_lift_pump_runs_the_flow_that_carries_the_heat_over_its_lift() {
        for (heat, return_c, flow) in [(8360.0, 45.0, 0.02), (20900.0, 50.0, 0.05), (0.0, 40.0, 0.0)] {
            // 8360 / (4180 * 100) = 0.02 kg/s; 20 900 W at the same lift give 0.05 kg/s.
            let point = pump().operating_point(heat, return_c).expect("a finite lift");
            assert_same_bits(point.mass_flow_in_kg_per_second, heat / (WATER_C * DESIGN_LIFT_IN_KELVIN), "flow");
            assert_eq!(point.mass_flow_in_kg_per_second, flow);
            assert_eq!(point.supply_temperature_in_celsius, return_c + DESIGN_LIFT_IN_KELVIN);
            assert!(!point.flow_is_clamped, "{heat} W");
        }
    }

    /// Python divides by `c * dT` in one step: for 70 W that flow is one ULP below `70 / c / dT`. A pump that split
    /// the division into two would give Python's other bits, which the harness compares live.
    #[test]
    fn the_pumps_flow_division_keeps_pythons_operation_order() {
        let point = pump().operating_point(70.0, 40.0).expect("a finite lift");
        let one_division = 70.0 / (WATER_C * DESIGN_LIFT_IN_KELVIN);
        let two_divisions = 70.0 / WATER_C / DESIGN_LIFT_IN_KELVIN;
        assert_ne!(one_division, two_divisions, "the two orders must give different bits");
        assert_same_bits(point.mass_flow_in_kg_per_second, one_division, "flow");
    }

    /// A negative heat asks for a flow below the smallest one, so Python's chained bound comparison takes the
    /// nearer-bound branch: 0 kg/s, no lift, clamped. A NaN heat fails both comparisons and carries NaN into the
    /// flow and supply; an infinite heat is an unclamped infinite flow within the infinite upper bound; a subnormal
    /// heat underflows to zero flow but is still within the bounds. Each is a branch's law, not a recorded number.
    /// A NaN guard, a saturated infinity or a zero-heat shortcut would take another branch than Python's pump.
    #[test]
    fn non_finite_and_boundary_heats_take_the_branch_python_takes() {
        let negative = pump().operating_point(-100.0, 40.0).expect("a clamped flow");
        assert_eq!(negative.mass_flow_in_kg_per_second, 0.0);
        assert_eq!(negative.supply_temperature_in_celsius, 40.0);
        assert!(negative.flow_is_clamped);

        let nan = pump().operating_point(f64::NAN, 40.0).expect("a clamped NaN flow");
        assert!(nan.mass_flow_in_kg_per_second.is_nan());
        assert!(nan.supply_temperature_in_celsius.is_nan());
        assert!(nan.flow_is_clamped);

        let infinite = pump().operating_point(f64::INFINITY, 40.0).expect("an infinite flow");
        assert_eq!(infinite.mass_flow_in_kg_per_second, f64::INFINITY);
        assert_eq!(infinite.supply_temperature_in_celsius, 40.0 + DESIGN_LIFT_IN_KELVIN);
        assert!(!infinite.flow_is_clamped);

        let subnormal = f64::from_bits(1);
        assert!(subnormal > 0.0 && subnormal < f64::MIN_POSITIVE, "the test needs a subnormal heat");
        let tiny = pump().operating_point(subnormal, 40.0).expect("an underflowed flow");
        assert_eq!(tiny.mass_flow_in_kg_per_second, 0.0);
        assert_eq!(tiny.supply_temperature_in_celsius, 40.0 + DESIGN_LIFT_IN_KELVIN);
        assert!(!tiny.flow_is_clamped);
    }

    /// Python's `min(max(m, m_min), m_max)` runs the bound nearer the asked flow, and the supply is the return plus
    /// the heat that bound's water carries: 4180 W at 0.1 kg/s from 40 °C is a 10 K rise, at 1 kg/s a 1 K rise. A
    /// pump that used the asked flow or kept the target lift would overstate the heat it puts into the water.
    #[test]
    fn the_nearer_bound_gives_the_supply_the_heat_carries_at_that_flow() {
        for (asked, bound, supply) in [(0.05, 0.1, 50.0), (2.0, 1.0, 41.0)] {
            let point = PumpedWater::operating_point_at_nearer_bound(&NearerBoundRequest {
                mass_flow_in_kg_per_second: asked,
                heat_power_in_watt: WATER_C,
                return_temperature_in_celsius: 40.0,
                minimal_mass_flow_in_kg_per_second: 0.1,
                maximal_mass_flow_in_kg_per_second: 1.0,
            })
            .expect("a positive bound");
            assert_eq!(point.mass_flow_in_kg_per_second, bound, "asked {asked} kg/s");
            assert_eq!(point.supply_temperature_in_celsius, supply, "asked {asked} kg/s");
            assert!(point.flow_is_clamped);
        }
        let no_heat = PumpedWater::operating_point_at_nearer_bound(&NearerBoundRequest {
            mass_flow_in_kg_per_second: 2.0,
            heat_power_in_watt: 0.0,
            return_temperature_in_celsius: 40.0,
            minimal_mass_flow_in_kg_per_second: 0.1,
            maximal_mass_flow_in_kg_per_second: 1.0,
        })
        .expect("a positive bound");
        assert_eq!(no_heat.supply_temperature_in_celsius, 40.0);
    }

    /// `__post_init__` and `check_mass_flow_bounds` refuse a lift, a smallest flow and a largest flow with Python's
    /// class and message, so a bad pump fails when its device is built. A non-finite lift, a signed zero lift and
    /// NaN bounds take the branches those checks name. Messages are Python's wording.
    #[test]
    fn a_broken_pump_is_refused_with_pythons_message() {
        const LIFT_MESSAGE: &str = "A FixedLiftPump needs a finite target lift above 0 K, got {}: its flow is the heat over c times that lift."; // source: hisim/subcomponents/pumps.py, FixedLiftPump.__post_init__
        for (lift, spelling) in [(0.0, "0.0"), (-0.0, "-0.0"), (f64::NAN, "nan"), (f64::INFINITY, "inf")] {
            let error =
                FixedLiftPump::new(lift, 0.0, f64::INFINITY).expect_err("a lift that is not finite and above 0");
            assert_eq!(error.class_name, "ValueError", "{lift}");
            assert_eq!(error.message, LIFT_MESSAGE.replace("{}", spelling), "{lift}");
        }
        let cases: &[(f64, f64, &str)] = &[
            (-0.1, 0.05, "A FixedLiftPump needs a finite smallest flow of at least 0 kg/s, got -0.1."),
            (f64::NAN, 1.0, "A FixedLiftPump needs a finite smallest flow of at least 0 kg/s, got nan."),
            (0.0, 0.0, "A FixedLiftPump needs a largest flow above 0 kg/s (infinity for none), got 0.0."),
            (0.0, f64::NAN, "A FixedLiftPump needs a largest flow above 0 kg/s (infinity for none), got nan."),
            (0.1, 0.05, "A FixedLiftPump's smallest flow 0.1 kg/s exceeds its largest flow 0.05 kg/s."),
        ]; // source: hisim/subcomponents/pumps.py, PumpedWater.check_mass_flow_bounds
        for (smallest, largest, message) in cases {
            let error =
                PumpedWater::check_mass_flow_bounds(*smallest, *largest, "FixedLiftPump").expect_err("invalid bounds");
            assert_eq!(error.class_name, "ValueError");
            assert_eq!(error.message, *message);
        }
    }
}
