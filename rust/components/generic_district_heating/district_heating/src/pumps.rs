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

    /// The substation's pump, built as `DistrictHeating.__init__` builds it.
    fn pump() -> FixedLiftPump {
        FixedLiftPump::new(100.0, 0.0, f64::INFINITY).expect("the design lift and no bounds")
    }

    /// Two floats agree bit for bit, or both are NaN.
    fn assert_same(got: f64, expected: f64, what: &str) {
        if expected.is_nan() || got.is_nan() {
            assert!(got.is_nan() && expected.is_nan(), "{what}: {got:?} against {expected:?}");
        } else {
            assert_eq!(got.to_bits(), expected.to_bits(), "{what}: {got:?} against {expected:?}");
        }
    }

    /// The pump's flow and supply at five operating points, recorded from
    /// `FixedLiftPump(target_lift_in_kelvin=100.0).operating_point(...)` in Python. A negative heat asks for a
    /// negative flow and is clamped to the smallest one; a NaN heat keeps its NaN at the nearer bound.
    #[test]
    fn fixed_lift_pump_operating_points_match_python() {
        let cases: &[(f64, f64, f64, f64, bool)] = &[
            (9123.4, 45.0, 0.021826315789473683, 145.0, false),
            (15000.0, 50.0, 0.03588516746411483, 150.0, false),
            (0.0, 52.3, 0.0, 152.3, false),
            (-100.0, 40.0, 0.0, 40.0, true),
            (f64::NAN, 40.0, f64::NAN, f64::NAN, true),
        ];
        for (heat, return_c, flow, supply, clamped) in cases {
            let point = pump().operating_point(*heat, *return_c).expect("a finite lift");
            assert_same(point.mass_flow_in_kg_per_second, *flow, "flow");
            assert_same(point.supply_temperature_in_celsius, *supply, "supply");
            assert_eq!(point.flow_is_clamped, *clamped, "clamped at {heat} W");
        }
    }

    /// `PumpedWater.operating_point_at_nearer_bound` at a lower and an upper bound, recorded from Python: 200 W from
    /// 40 °C asking for 0.0024 and 0.2 kg/s at bounds of 0.005 and 0.05 kg/s.
    #[test]
    fn the_nearer_bound_gives_the_supply_the_heat_carries_at_that_flow() {
        for (asked, expected_bound, expected_supply) in
            [(0.0024, 0.005, 49.569377990430624), (0.2, 0.05, 40.95693779904306)]
        {
            let point = PumpedWater::operating_point_at_nearer_bound(&NearerBoundRequest {
                mass_flow_in_kg_per_second: asked,
                heat_power_in_watt: 200.0,
                return_temperature_in_celsius: 40.0,
                minimal_mass_flow_in_kg_per_second: 0.005,
                maximal_mass_flow_in_kg_per_second: 0.05,
            })
            .expect("a positive bound");
            assert_same(point.mass_flow_in_kg_per_second, expected_bound, "bound");
            assert_same(point.supply_temperature_in_celsius, expected_supply, "supply");
            assert!(point.flow_is_clamped);
        }
    }

    /// `__post_init__` and `check_mass_flow_bounds` refuse a lift, a smallest flow and a largest flow with the exact
    /// messages Python writes, so a bad pump fails when its device is built.
    #[test]
    fn a_broken_pump_is_refused_with_pythons_message() {
        let lift = FixedLiftPump::new(0.0, 0.0, f64::INFINITY).expect_err("a zero lift");
        assert_eq!(lift.class_name, "ValueError");
        assert_eq!(
            lift.message,
            "A FixedLiftPump needs a finite target lift above 0 K, got 0.0: its flow is the heat over c times that lift."
        );
        let cases: &[(f64, f64, &str)] = &[
            (-0.1, 0.05, "A FixedLiftPump needs a finite smallest flow of at least 0 kg/s, got -0.1."),
            (0.0, 0.0, "A FixedLiftPump needs a largest flow above 0 kg/s (infinity for none), got 0.0."),
            (0.1, 0.05, "A FixedLiftPump's smallest flow 0.1 kg/s exceeds its largest flow 0.05 kg/s."),
        ];
        for (smallest, largest, message) in cases {
            let error =
                PumpedWater::check_mass_flow_bounds(*smallest, *largest, "FixedLiftPump").expect_err("invalid bounds");
            assert_eq!(error.class_name, "ValueError");
            assert_eq!(error.message, *message);
        }
    }
}
