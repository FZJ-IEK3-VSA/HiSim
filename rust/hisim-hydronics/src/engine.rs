//! The hydronic water arithmetic of HiSim, in plain Rust.
//!
//! This module is a twin of the Python module `hisim/hydronics.py` and reproduces its arithmetic operation by
//! operation, in the same order, so that the same inputs give the same bits. It does not call into Python: the
//! PyO3 module `hisim_rust_hydronics` (`rust/python/hisim-rust-hydronics`) is a thin wrapper over the functions
//! here, and a Rust engine can call them directly. Python's `max`, `min`, `math.fsum` and float `repr` come from
//! `hisim_twin::numbers`; every refusal is a `hisim_twin::Refusal` named by the `HydronicsError` subclass Python
//! raises.
//!
//! A **circuit** is one closed water loop between two components: a mass flow `m >= 0` (kg/s), a supply
//! temperature (the water leaving the supply owner, degC) and a return temperature (the water coming back to it,
//! degC). A **node** is a component that holds water and integrates its temperature over a step, fully mixed.
//!
//! Names keep the Python module's short unit suffixes: `_w` (W), `_c` (degC), `_j` (J), `_s` (s),
//! `_kg_per_s` (kg/s), `_w_per_k` (W/K), `_j_per_k` (J/K).

use hisim_twin::numbers::{fsum, py_float_repr, py_max, py_min};
use hisim_twin::Refusal;

// ---------------------------------------------------------------- the constants

/// Joules in one watt hour, J/Wh.
pub const JOULES_PER_WATT_HOUR: f64 = 3.6e3;

/// Joules in one kilowatt hour, J/kWh.
pub const JOULES_PER_KILOWATT_HOUR: f64 = 3.6e6;

/// Watt hours in one kilowatt hour, Wh/kWh.
pub const WATT_HOURS_PER_KILOWATT_HOUR: f64 = 1000.0;

/// Litres in one cubic metre, l/m3.
pub const LITERS_PER_CUBIC_METER: f64 = 1000.0;

/// Specific heat capacity of water, J/(kg K).
pub const WATER_SPECIFIC_HEAT_J_PER_KG_K: f64 = 4180.0;

/// Density of water at 40 degC, kg/m3 (the mean temperature of a domestic hot-water or heating storage).
pub const WATER_DENSITY_KG_PER_M3: f64 = 992.0;

/// The same density in kg/l, the unit storage volumes are configured in.
pub const WATER_DENSITY_KG_PER_LITER: f64 = WATER_DENSITY_KG_PER_M3 / LITERS_PER_CUBIC_METER;

/// Specific heat capacity of propylene glycol, 20 % by mass in water, at 20 degC, J/(kg K).
pub const BRINE_SPECIFIC_HEAT_J_PER_KG_K: f64 = 3976.8;

/// Below this relaxation exponent `a = k dt` the relaxation mean factor is the Taylor polynomial.
pub const SMALL_A_THRESHOLD: f64 = 1e-4;

// ---------------------------------------------------------------- Python's max and min

/// Python's `not (a > b)`: true as well when either value is a NaN, which fails every comparison.
fn python_not_greater(a: f64, b: f64) -> bool {
    a <= b || a.is_nan() || b.is_nan()
}

/// Python's `not (a >= b)`: true as well when either value is a NaN, which fails every comparison.
fn python_not_at_least(a: f64, b: f64) -> bool {
    a < b || a.is_nan() || b.is_nan()
}

// ---------------------------------------------------------------- math.fsum

// ---------------------------------------------------------------- the circuits

/// The heat flow a circuit's water carries, `m c (T_sup - T_ret)`, in W.
pub fn circuit_power_w(
    mass_flow_kg_per_s: f64,
    t_supply_c: f64,
    t_return_c: f64,
) -> Result<f64, Refusal> {
    if mass_flow_kg_per_s < 0.0 {
        return Err(Refusal::new(
            "NegativeMassFlowError",
            format!(
                "mass_flow_kg_per_s must be >= 0 kg/s, got {}.",
                py_float_repr(mass_flow_kg_per_s)
            ),
        ));
    }
    Ok(mass_flow_kg_per_s * WATER_SPECIFIC_HEAT_J_PER_KG_K * (t_supply_c - t_return_c))
}

/// A circuit's stream over one step: `(mass_flow_kg_per_s, t_supply_c, power_w)`.
pub type FluidStream = (f64, f64, f64);

/// The stream of a circuit that moves no water: no flow, its supply at its return, no heat.
pub fn fluid_stream_idle(t_return_c: f64) -> FluidStream {
    (0.0, t_return_c, 0.0)
}

/// The stream of a circuit that moves a flow at a supply temperature, with the heat its water carries.
pub fn fluid_stream_carrying(
    mass_flow_kg_per_s: f64,
    t_supply_c: f64,
    t_return_c: f64,
) -> Result<FluidStream, Refusal> {
    let power_w = circuit_power_w(mass_flow_kg_per_s, t_supply_c, t_return_c)?;
    Ok((mass_flow_kg_per_s, t_supply_c, power_w))
}

/// This full-load stream of a circuit when its generator runs only a fraction of the step.
pub fn fluid_stream_at_part_load(
    stream: FluidStream,
    part_load_ratio: f64,
    t_return_c: f64,
) -> Result<FluidStream, Refusal> {
    // Python: `not 0.0 <= part_load_ratio <= 1.0`, which a NaN fails and so is refused.
    if part_load_ratio.is_nan() || part_load_ratio < 0.0 || part_load_ratio > 1.0 {
        return Err(Refusal::new(
            "ValueError",
            format!(
                "A part-load ratio is a fraction from 0 to 1, not {}.",
                py_float_repr(part_load_ratio)
            ),
        ));
    }
    if part_load_ratio == 1.0 {
        return Ok(stream);
    }
    if part_load_ratio == 0.0 {
        return Ok(fluid_stream_idle(t_return_c));
    }
    fluid_stream_carrying(part_load_ratio * stream.0, stream.1, t_return_c)
}

/// The supply temperature of a generator that holds its lift, throttled at a supply limit, in degC.
pub fn throttled_supply_temperature_c(
    unthrottled_supply_c: f64,
    return_c: f64,
    supply_limit_c: f64,
) -> f64 {
    if python_not_greater(unthrottled_supply_c, supply_limit_c) {
        return unthrottled_supply_c;
    }
    py_max(supply_limit_c, return_c)
}

/// A generator's hot-water supply temperature, capped at its maximum and its controller's set point, in degC.
pub fn capped_hot_water_supply_temperature_c(
    unthrottled_supply_c: f64,
    return_c: f64,
    maximal_supply_c: f64,
    set_supply_c: f64,
) -> Result<f64, Refusal> {
    if set_supply_c > maximal_supply_c {
        return Err(Refusal::new(
            "SetTemperatureAboveMaximumError",
            format!(
                "The hot-water set temperature {} degC lies above the generator's maximum supply temperature \
                 {} degC, so a charge towards it never ends; lower the controller's set temperature or raise \
                 the generator's maximum.",
                py_float_repr(set_supply_c),
                py_float_repr(maximal_supply_c)
            ),
        ));
    }
    let limit = py_min(maximal_supply_c, set_supply_c);
    Ok(throttled_supply_temperature_c(
        unthrottled_supply_c,
        return_c,
        limit,
    ))
}

// ---------------------------------------------------------------- the mixed node

/// `phi(a) = (1 - e^(-a)) / a`, the share of a node's start deviation left in its step mean.
pub fn relaxation_mean_factor(a: f64) -> Result<f64, Refusal> {
    if a < 0.0 {
        return Err(Refusal::new(
            "HydronicsError",
            format!(
                "The relaxation exponent a = k dt must be >= 0, got {}.",
                py_float_repr(a)
            ),
        ));
    }
    if a < SMALL_A_THRESHOLD {
        return Ok(1.0 - a / 2.0 * (1.0 - a / 3.0 * (1.0 - a / 4.0)));
    }
    Ok(-(-a).exp_m1() / a)
}

/// Refuse a node's loss coefficient, step length or heat capacity that the step cannot integrate with.
pub fn check_constants(
    ua_w_per_k: f64,
    dt_s: f64,
    heat_capacity_j_per_k: f64,
) -> Result<(), Refusal> {
    if python_not_at_least(ua_w_per_k, 0.0) {
        return Err(Refusal::new(
            "NegativeHeatLossCoefficientError",
            format!(
                "ua_w_per_k must be >= 0 W/K, got {}.",
                py_float_repr(ua_w_per_k)
            ),
        ));
    }
    if python_not_greater(dt_s, 0.0) {
        return Err(Refusal::new(
            "NonPositiveTimestepError",
            format!("dt_s must be > 0 s, got {}.", py_float_repr(dt_s)),
        ));
    }
    if python_not_greater(heat_capacity_j_per_k, 0.0) {
        return Err(Refusal::new(
            "NonPositiveHeatCapacityError",
            format!(
                "heat_capacity_j_per_k must be > 0 J/K, got {}.",
                py_float_repr(heat_capacity_j_per_k)
            ),
        ));
    }
    Ok(())
}

/// The result of one step of a fully mixed node.
#[derive(Debug, Clone, PartialEq)]
pub struct NodeStep {
    /// The node's temperature at the end of the step, in degC, its start temperature for the next step.
    pub t_end_c: f64,
    /// The mean of the node's temperature over the step, in degC.
    pub t_mean_c: f64,
    /// The heat each inflow brought over the step, in J, in the order of the inflows.
    pub heat_in_j_per_inflow: Vec<f64>,
    /// The heat the node lost to its surroundings over the step, in J.
    pub loss_j: f64,
}

/// The end temperature, step mean, inflow heats and loss of a fully mixed node over one step.
///
/// The inflows are `(mass_flow_kg_per_s, temperature_c)` pairs, read once, in order. The loss coefficient, the step
/// duration and the heat capacity are not checked here; [`check_constants`] checks them once, when the component
/// that owns the node is built. A NaN passes through into the result.
pub fn mixed_node_step(
    t0_c: f64,
    inflows: &[(f64, f64)],
    ua_w_per_k: f64,
    t_amb_c: f64,
    dt_s: f64,
    heat_capacity_j_per_k: f64,
) -> Result<NodeStep, Refusal> {
    let mut conductances: Vec<f64> = Vec::with_capacity(inflows.len());
    for (mass_flow_kg_per_s, _temperature_c) in inflows {
        if *mass_flow_kg_per_s < 0.0 {
            return Err(Refusal::new(
                "NegativeMassFlowError",
                format!(
                    "An inflow's mass_flow_kg_per_s must be >= 0 kg/s, got {}.",
                    py_float_repr(*mass_flow_kg_per_s)
                ),
            ));
        }
        conductances.push(*mass_flow_kg_per_s * WATER_SPECIFIC_HEAT_J_PER_KG_K);
    }

    let mut conductance_terms = conductances.clone();
    conductance_terms.push(ua_w_per_k);
    let total_conductance = fsum(&conductance_terms)?;

    let (t_inf_c, a) = if total_conductance > 0.0 {
        let mut weighted: Vec<f64> = conductances
            .iter()
            .zip(inflows.iter())
            .map(|(conductance, (_mass_flow_kg_per_s, temperature_c))| conductance * temperature_c)
            .collect();
        weighted.push(ua_w_per_k * t_amb_c);
        let t_inf_c = fsum(&weighted)? / total_conductance;
        let a = total_conductance * dt_s / heat_capacity_j_per_k;
        (t_inf_c, a)
    } else {
        (t0_c, 0.0)
    };

    let phi = relaxation_mean_factor(a)?;
    let t_mean_c = t_inf_c + (t0_c - t_inf_c) * phi;
    let t_end_c = t0_c + (t_inf_c - t0_c) * (a * phi);
    let heat_in_j_per_inflow: Vec<f64> = conductances
        .iter()
        .zip(inflows.iter())
        .map(|(conductance, (_mass_flow_kg_per_s, temperature_c))| {
            conductance * (temperature_c - t_mean_c) * dt_s
        })
        .collect();
    let loss_j = ua_w_per_k * (t_mean_c - t_amb_c) * dt_s;

    Ok(NodeStep {
        t_end_c,
        t_mean_c,
        heat_in_j_per_inflow,
        loss_j,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The docstring's circuit example: 0.4 kg/s leaving at 35.0 degC with a return of 30.04 degC carries 8293.12 W.
    #[test]
    fn circuit_power_matches_the_documented_example() {
        let power_w = circuit_power_w(0.4, 35.0, 30.04).expect("the flow is positive");
        assert!((power_w - 8293.12).abs() < 1e-9, "{power_w}");
    }

    /// The docstring's stream example: 0.025 kg/s supplied at 60 degC with a 40 degC return carry 2090 W.
    #[test]
    fn carrying_stream_books_the_heat_its_flow_carries() {
        let stream = fluid_stream_carrying(0.025, 60.0, 40.0).expect("the flow is positive");
        assert_eq!(stream, (0.025, 60.0, 2090.0));
        assert_eq!(
            stream.2,
            circuit_power_w(0.025, 60.0, 40.0).expect("positive")
        );
    }

    /// An idle circuit moves no water and supplies its return.
    #[test]
    fn idle_stream_is_at_its_return() {
        assert_eq!(fluid_stream_idle(47.5), (0.0, 47.5, 0.0));
    }

    /// The docstring's part-load example: 0.0144 kg/s at 75 degC on a 50 degC return at a ratio of 0.25.
    #[test]
    fn part_load_averages_the_flow() {
        let full_load = fluid_stream_carrying(0.0144, 75.0, 50.0).expect("positive");
        let part =
            fluid_stream_at_part_load(full_load, 0.25, 50.0).expect("the ratio is in [0, 1]");
        assert!((part.0 - 0.0036).abs() < 1e-15, "{}", part.0);
        assert_eq!(part.1, 75.0);
        assert!((part.2 - 376.2).abs() < 1e-9, "{}", part.2);
        assert_eq!(
            fluid_stream_at_part_load(full_load, 1.0, 50.0).expect("ok"),
            full_load
        );
        assert_eq!(
            fluid_stream_at_part_load(full_load, 0.0, 50.0).expect("ok"),
            fluid_stream_idle(50.0)
        );
        assert!(fluid_stream_at_part_load(full_load, 1.5, 50.0).is_err());
        assert!(fluid_stream_at_part_load(full_load, -0.1, 50.0).is_err());
    }

    /// The docstring's throttle examples with an 80 degC limit and a 10 K lift.
    #[test]
    fn the_supply_is_throttled_at_its_limit_and_never_below_the_return() {
        assert_eq!(throttled_supply_temperature_c(82.0, 72.0, 80.0), 80.0);
        assert_eq!(throttled_supply_temperature_c(95.0, 85.0, 80.0), 85.0);
        assert_eq!(throttled_supply_temperature_c(70.0, 60.0, 80.0), 70.0);
        assert_eq!(throttled_supply_temperature_c(80.0, 70.0, 80.0), 80.0);
        assert!(throttled_supply_temperature_c(f64::NAN, 50.0, 80.0).is_nan());
    }

    /// The docstring's hot-water example: a 70 degC set temperature, an 80 degC maximum and a 65 degC return.
    #[test]
    fn the_hot_water_supply_is_capped_at_the_lower_of_maximum_and_set_temperature() {
        assert_eq!(
            capped_hot_water_supply_temperature_c(75.0, 65.0, 80.0, 70.0).expect("ok"),
            70.0
        );
        assert_eq!(
            capped_hot_water_supply_temperature_c(65.0, 55.0, 80.0, 70.0).expect("ok"),
            65.0
        );
        assert_eq!(
            capped_hot_water_supply_temperature_c(85.0, 75.0, 80.0, 80.0).expect("ok"),
            80.0
        );
        assert_eq!(
            capped_hot_water_supply_temperature_c(78.0, 72.0, 80.0, 70.0).expect("ok"),
            72.0
        );
        let error = capped_hot_water_supply_temperature_c(75.0, 65.0, 75.0, 75.5)
            .expect_err("the set temperature is above the maximum");
        assert_eq!(error.class_name, "SetTemperatureAboveMaximumError");
    }

    /// The docstring's factor examples: phi(0) = 1 and phi(1) = 0.632.
    #[test]
    fn the_relaxation_mean_factor_is_one_at_zero() {
        assert_eq!(relaxation_mean_factor(0.0).expect("ok"), 1.0);
        let phi = relaxation_mean_factor(1.0).expect("ok");
        assert!((phi - 0.632).abs() < 1e-3, "{phi}");
        assert!(relaxation_mean_factor(-1e-12).is_err());
    }

    /// Both sides of the small-a threshold, and a NaN, which passes through as a NaN factor.
    #[test]
    fn the_relaxation_mean_factor_switches_at_its_threshold() {
        let below = f64::from_bits(SMALL_A_THRESHOLD.to_bits() - 1);
        let above = f64::from_bits(SMALL_A_THRESHOLD.to_bits() + 1);
        let taylor = 1.0 - below / 2.0 * (1.0 - below / 3.0 * (1.0 - below / 4.0));
        assert_eq!(relaxation_mean_factor(below).expect("ok"), taylor);
        let exponential = -(-above).exp_m1() / above;
        assert_eq!(relaxation_mean_factor(above).expect("ok"), exponential);
        assert_eq!(relaxation_mean_factor(SMALL_A_THRESHOLD).expect("ok"), {
            let a = SMALL_A_THRESHOLD;
            -(-a).exp_m1() / a
        });
        assert!(relaxation_mean_factor(f64::NAN)
            .expect("a NaN passes")
            .is_nan());
    }

    /// The docstring's node example: 248 kg of water at 50 degC charged with 0.2 kg/s at 70 degC for 900 s.
    #[test]
    fn the_node_step_matches_the_documented_example() {
        let step = mixed_node_step(
            50.0,
            &[(0.2, 70.0)],
            0.0,
            20.0,
            900.0,
            248.0 * WATER_SPECIFIC_HEAT_J_PER_KG_K,
        )
        .expect("ok");
        assert!((step.t_end_c - 60.3).abs() < 0.05, "{}", step.t_end_c);
        assert!((step.t_mean_c - 55.8).abs() < 0.05, "{}", step.t_mean_c);
        assert_eq!(step.loss_j, 0.0);
    }

    /// A node with no flow and no loss keeps its start temperature exactly, and books no heat.
    #[test]
    fn zero_flow_and_zero_loss_leave_the_node_unchanged() {
        let step =
            mixed_node_step(50.0, &[(0.0, 70.0), (0.0, 10.0)], 0.0, 20.0, 900.0, 1e6).expect("ok");
        assert_eq!(step.t_end_c, 50.0);
        assert_eq!(step.t_mean_c, 50.0);
        assert_eq!(step.loss_j, 0.0);
        assert_eq!(step.heat_in_j_per_inflow, vec![0.0, 0.0]);
    }

    /// The inflow heats and the loss close the energy balance against `C (T_end - T0)`.
    #[test]
    fn the_step_closes_its_heat_balance() {
        let heat_capacity_j_per_k = 300.0 * WATER_SPECIFIC_HEAT_J_PER_KG_K;
        let step = mixed_node_step(
            40.0,
            &[(0.2, 60.0)],
            2.0,
            20.0,
            900.0,
            heat_capacity_j_per_k,
        )
        .expect("ok");
        let stored_j = heat_capacity_j_per_k * (step.t_end_c - 40.0);
        let booked_j = step.heat_in_j_per_inflow[0] - step.loss_j;
        assert!(
            (stored_j - booked_j).abs() <= 1e-9 * stored_j.abs(),
            "{stored_j} vs {booked_j}"
        );
    }

    /// A negative inflow is refused, and the refusal names the Python exception class.
    #[test]
    fn a_negative_inflow_is_refused() {
        let error = mixed_node_step(40.0, &[(0.2, 60.0), (-1e-9, 50.0)], 2.0, 20.0, 900.0, 1e6)
            .expect_err("the second inflow is negative");
        assert_eq!(error.class_name, "NegativeMassFlowError");
        assert!(error
            .python_message()
            .starts_with("NegativeMassFlowError: "));
    }

    /// A negative exponent is refused as Python's base HydronicsError, not one of its subclasses.
    #[test]
    fn a_negative_relaxation_exponent_is_a_hydronics_error() {
        let error = relaxation_mean_factor(-1.0).expect_err("negative");
        assert_eq!(error.python_message(), "HydronicsError: The relaxation exponent a = k dt must be >= 0, got -1.0.");
    }

    /// The check-constant refusals name the class Python raises for each of the three values.
    #[test]
    fn check_constants_refuses_each_bad_constant() {
        assert!(check_constants(0.83, 900.0, 1.04e6).is_ok());
        assert_eq!(
            check_constants(-0.1, 900.0, 1e6)
                .expect_err("negative")
                .class_name,
            "NegativeHeatLossCoefficientError"
        );
        assert_eq!(
            check_constants(f64::NAN, 900.0, 1e6)
                .expect_err("NaN")
                .class_name,
            "NegativeHeatLossCoefficientError"
        );
        assert_eq!(
            check_constants(0.5, 0.0, 1e6)
                .expect_err("zero step")
                .class_name,
            "NonPositiveTimestepError"
        );
        assert_eq!(
            check_constants(0.5, 900.0, f64::NAN)
                .expect_err("NaN capacity")
                .class_name,
            "NonPositiveHeatCapacityError"
        );
    }
}
