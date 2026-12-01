//! hplib's planes, its heating-rod branches, the Carnot wrapper and field-by-field interpolation, as laws.

use super::*;
use crate::carnot_cop::{carnot_cop, SourceType};
use hisim_component::PythonNumber;

/// A machine with constant fitted planes: COP `cop`, heating electricity `electrical_power_in_watt`,
/// cooling EER 3 and cooling electricity 1000 W. All other plane coefficients are zero.
fn plane_pump(group_id: f64, cop: f64, electrical_power_in_watt: f64) -> HeatPump {
    HeatPump {
        params: HplibParams {
            group_id,
            p3_p_el_h: 1.0,
            p3_cop: cop,
            p_el_ref: electrical_power_in_watt,
            p_th_ref: 8_000.0,
            cop_ref: cop,
            p3_eer: 3.0,
            p3_p_el_c: 1.0,
            p_el_col_ref: 1_000.0,
            cp: WATER_SPECIFIC_HEAT_J_PER_KG_K, // source: hplib 1.9 `simulate`: water cp = 4200 J/(kg K)
            ..HplibParams::default()
        },
        source_type: SourceType::of_group(group_id).expect("a hplib group from 1 to 6"),
        delta_t: PythonNumber::int(5),
    }
}

/// Catches hplib heating that loses the plane's `P_th = P_el * COP`, its 5 K lift or `m = P_th / (cp * ΔT)`.
#[test]
fn hplibs_heating_planes_follow_the_stated_cop_and_flow_law() {
    // Round planes: P_el = 1000 W and COP = 4, so P_th = 4000 W. A 25 °C return leaves at 30 °C and
    // carries 4000 W at 4000 / (5 K * 4200 J/(kg K)) kg/s.
    let pump = plane_pump(1.0, 4.0, 1_000.0);
    let results = pump.hplib_simulate(2.0, 25.0, 2.0, 1, 0.0).expect("heating is allowed");
    assert_eq!(results.outlet_temperature_in_celsius, 30.0);
    assert_eq!(results.cop, 4.0);
    assert_eq!(results.electrical_power_in_watt, 1_000.0);
    assert_eq!(results.thermal_power_in_watt, 4_000.0);
    assert_eq!(results.mass_flow_in_kg_per_second, 4_000.0 / (5.0 * WATER_SPECIFIC_HEAT_J_PER_KG_K));
    assert_eq!(results.eer, 0.0);
}

/// Catches the COP-at-or-below-one branch losing hplib's rod-alone rule: `P_th = P_el = P_th_ref` at COP 1.
#[test]
fn the_heating_rod_alone_branch_books_the_reference_power_at_cop_one() {
    let pump = plane_pump(1.0, 0.5, 1_000.0);
    let results = pump.hplib_simulate(2.0, 25.0, 2.0, 1, 0.0).expect("heating is allowed");
    assert_eq!(results.cop, HPLIB_HEATING_ROD_ALONE_MAXIMAL_COP);
    assert_eq!(results.electrical_power_in_watt, pump.params.p_th_ref);
    assert_eq!(results.thermal_power_in_watt, pump.params.p_th_ref);
    assert_eq!(results.mass_flow_in_kg_per_second, pump.params.p_th_ref / (5.0 * WATER_SPECIFIC_HEAT_J_PER_KG_K));
}

/// Catches the minimal-power branch forgetting that hplib adds its reference rod to the compressor and recomputes COP.
#[test]
fn the_minimal_power_branch_adds_the_reference_rod_to_the_compressor() {
    // P_el * COP = 1000 W * 2 = 2000 W, below the 3000 W demand. hplib cannot modulate up: it books
    // P_el = 1000 + 8000 W, P_th = 1000 * 2 + 8000 W and COP = P_th / P_el.
    let pump = plane_pump(1.0, 2.0, 1_000.0);
    let results = pump.hplib_simulate(2.0, 25.0, 2.0, 1, 3_000.0).expect("heating is allowed");
    let electrical_power_in_watt = 1_000.0 + pump.params.p_th_ref;
    let thermal_power_in_watt = 1_000.0 * 2.0 + pump.params.p_th_ref;
    assert_eq!(results.electrical_power_in_watt, electrical_power_in_watt);
    assert_eq!(results.thermal_power_in_watt, thermal_power_in_watt);
    assert_eq!(results.cop, thermal_power_in_watt / electrical_power_in_watt);
}

/// Catches a non-air group being allowed to cool: hplib refuses mode 2 for every group above 1.
#[test]
fn cooling_is_refused_for_a_non_air_group() {
    let pump = plane_pump(2.0, 4.0, 1_000.0);
    let error = pump.hplib_simulate(7.0, 25.0, 7.0, 2, 0.0).expect_err("a brine machine cannot cool");
    assert_eq!(error.class_name, "ValueError");
    assert_eq!(error.message, "Cooling is only possible with heat pumps of group id = 1.");
}

/// Catches cooling that books positive heat or misuses EER: `P_th = -EER * P_el`, and EER below 1 shuts it off.
#[test]
fn cooling_uses_the_eer_plane_and_books_negative_heat() {
    let pump = plane_pump(1.0, 4.0, 1_000.0);
    let results = pump.hplib_simulate(7.0, 25.0, 35.0, 2, 0.0).expect("air/water can cool");
    assert_eq!(results.outlet_temperature_in_celsius, 20.0);
    assert_eq!(results.eer, 3.0);
    assert_eq!(results.electrical_power_in_watt, 1_000.0);
    assert_eq!(results.thermal_power_in_watt, -(3.0 * 1_000.0));
    assert_eq!(results.mass_flow_in_kg_per_second, 3_000.0 / (5.0 * WATER_SPECIFIC_HEAT_J_PER_KG_K));
    assert_eq!(results.cop, 0.0);

    let mut weak = pump;
    weak.params.p3_eer = 0.5;
    let switched_off = weak.hplib_simulate(7.0, 25.0, 35.0, 2, 0.0).expect("cooling is allowed");
    assert_eq!(switched_off.eer, 0.0);
    assert_eq!(switched_off.electrical_power_in_watt, 0.0);
    assert_eq!(switched_off.thermal_power_in_watt, 0.0);
    assert_eq!(switched_off.mass_flow_in_kg_per_second, 0.0);
}

/// Catches a wrapper that replaces hplib's COP outside heating or computes electricity or flow from a different power.
#[test]
fn the_wrapper_replaces_the_cop_in_heating_only() {
    let pump = plane_pump(1.0, 4.0, 1_000.0);
    let results = pump.simulate(2.0, 25.0, 2.0, 1, 0.0).expect("heating is allowed");
    let cop = carnot_cop(SourceType::Air, 2.0, 30.0);
    assert_eq!(results.outlet_temperature_in_celsius, 30.0);
    assert_eq!(results.thermal_power_in_watt, 4_000.0);
    assert_eq!(results.cop, cop);
    assert_eq!(results.electrical_power_in_watt, 4_000.0 / cop);
    assert_eq!(results.mass_flow_in_kg_per_second, (4_000.0 / (5.0 * pump.params.cp)).abs());

    // Mode 2 is hplib's own answer, not a second Carnot COP.
    let hplib_cooling = pump.hplib_simulate(7.0, 25.0, 35.0, 2, 0.0).expect("air/water can cool");
    let simulated_cooling = pump.simulate(7.0, 25.0, 35.0, 2, 0.0).expect("air/water can cool");
    assert_eq!(simulated_cooling, hplib_cooling);
}

/// Catches a maximal outlet that is not hplib's COP-1 crossing, or a non-decreasing COP plane reported as finite.
#[test]
fn maximal_outlet_is_hplibs_cop_one_line() {
    // The COP plane is 10 - outlet / 2, so COP = 1 at 18 °C. Python solves the plane's COP-1 line.
    let mut pump = plane_pump(1.0, 10.0, 1_000.0);
    pump.params.p2_cop = -0.5;
    let outlet = pump.maximal_outlet_temperature_in_celsius(0.0, 0.0);
    assert_eq!(outlet, 18.0);
    let cop = pump.params.p1_cop * 0.0 + pump.params.p2_cop * outlet + pump.params.p3_cop + pump.params.p4_cop * 0.0;
    assert_eq!(cop, HPLIB_HEATING_ROD_ALONE_MAXIMAL_COP);

    pump.params.p2_cop = 0.0;
    assert!(pump.maximal_outlet_temperature_in_celsius(0.0, 0.0).is_infinite());
}

/// Catches an interpolation that averages one field but copies, reorders or omits another.
#[test]
fn interpolation_is_field_by_field() {
    let lower = HplibResult {
        outlet_temperature_in_celsius: 20.0,
        mass_flow_in_kg_per_second: 0.2,
        thermal_power_in_watt: 4_000.0,
        electrical_power_in_watt: 1_000.0,
        cop: 4.0,
        eer: 0.0,
    };
    let upper = HplibResult {
        outlet_temperature_in_celsius: 24.0,
        mass_flow_in_kg_per_second: 0.6,
        thermal_power_in_watt: 8_000.0,
        electrical_power_in_watt: 2_000.0,
        cop: 5.0,
        eer: 2.0,
    };
    let share = 0.5;
    let between = |low: f64, high: f64| low + share * (high - low);
    let middle = HplibResult::interpolated(&lower, &upper, share);
    assert_eq!(middle.outlet_temperature_in_celsius, between(20.0, 24.0));
    assert_eq!(middle.mass_flow_in_kg_per_second, between(0.2, 0.6));
    assert_eq!(middle.thermal_power_in_watt, between(4_000.0, 8_000.0));
    assert_eq!(middle.electrical_power_in_watt, between(1_000.0, 2_000.0));
    assert_eq!(middle.cop, between(4.0, 5.0));
    assert_eq!(middle.eer, between(0.0, 2.0));
    assert_eq!(HplibResult::interpolated(&lower, &upper, 0.0), lower);
    assert_eq!(HplibResult::interpolated(&lower, &upper, 1.0), upper);
}

/// Catches a re-associated interpolation: Python computes `low + share * (high - low)`, not a weighted sum.
#[test]
fn interpolation_keeps_pythons_operation_order() {
    // Round inputs where the two spellings differ by one binary64: 1e16 + 0.9 * (1e15 - 1e16)
    // is 1.9e15, while (1 - 0.9) * 1e16 + 0.9 * 1e15 is the next float below it.
    let lower = 1e16;
    let upper = 1e15;
    let share = 0.9;
    let low = HplibResult {
        outlet_temperature_in_celsius: lower,
        mass_flow_in_kg_per_second: 0.0,
        thermal_power_in_watt: 0.0,
        electrical_power_in_watt: 0.0,
        cop: 0.0,
        eer: 0.0,
    };
    let high = HplibResult { outlet_temperature_in_celsius: upper, ..low };
    let middle = HplibResult::interpolated(&low, &high, share);
    let python_order = lower + share * (upper - lower);
    let re_associated = (1.0 - share) * lower + share * upper;
    assert_ne!(python_order.to_bits(), re_associated.to_bits(), "the case must distinguish the orders");
    assert_eq!(middle.outlet_temperature_in_celsius.to_bits(), python_order.to_bits());
}
