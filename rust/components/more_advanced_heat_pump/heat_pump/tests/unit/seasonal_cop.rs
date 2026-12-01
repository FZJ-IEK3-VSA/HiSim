//! EN 14825's rating anchors, calibration factors and the refusals of its solve.

use super::*;
use crate::carnot_cop::SourceType;
use crate::hplib::HplibParams;
use hisim_component::PythonNumber;

/// The W35/W55 heat-weighted mean outlets, computed from EN 14825's bins and its two flow lines.
fn mean_outlet_from_standard(application: ScopApplication) -> f64 {
    let ((t_1, f_1), (t_2, f_2)) = match application {
        ScopApplication::W35 => ((-7.0, 34.0), (12.0, 24.0)), // source: EN 14825:2022 W35 flow line, `seasonal_cop.py`
        ScopApplication::W55 => ((-7.0, 52.0), (12.0, 30.0)), // source: EN 14825:2022 W55 flow line, `seasonal_cop.py`
    };
    let mut heat_weighted_outlet = 0.0;
    let mut total_weight = 0.0;
    let bins = BINS; // source: EN 14825:2022 average climate, `seasonal_cop.py` `BINS`
    for (outdoor, hours) in bins {
        let part_load = (outdoor - 16.0) / (-10.0 - 16.0); // source: `seasonal_cop.py` design -10 °C, limit 16 °C
        let flow = f_1 + (f_2 - f_1) * (outdoor - t_1) / (t_2 - t_1);
        let weight = hours as f64 * part_load;
        heat_weighted_outlet += weight * flow;
        total_weight += weight;
    }
    heat_weighted_outlet / total_weight
}

/// Catches a rating anchored at an unweighted outlet or a W35/W55 line that no longer follows EN 14825.
#[test]
fn the_anchors_are_the_heat_weighted_mean_outlets() {
    let flow = |application, outdoor| StandardizedSeasonalCop::flow_temperature(application, outdoor);
    assert_eq!(flow(ScopApplication::W35, -7.0), 34.0); // source: EN 14825:2022 W35 line
    assert_eq!(flow(ScopApplication::W35, 12.0), 24.0); // source: EN 14825:2022 W35 line
    assert_eq!(flow(ScopApplication::W55, -7.0), 52.0); // source: EN 14825:2022 W55 line
    assert_eq!(flow(ScopApplication::W55, 12.0), 30.0); // source: EN 14825:2022 W55 line
    assert_eq!(StandardizedSeasonalCop::part_load(-10.0), 1.0);
    assert_eq!(StandardizedSeasonalCop::part_load(16.0), 0.0);
    assert_eq!(StandardizedSeasonalCop::part_load(-7.0), 23.0 / 26.0);

    for (application, anchor) in
        [(ScopApplication::W35, SCOP_ANCHOR_W35_IN_CELSIUS), (ScopApplication::W55, SCOP_ANCHOR_W55_IN_CELSIUS)]
    {
        let mean = mean_outlet_from_standard(application);
        assert!((StandardizedSeasonalCop::mean_outlet_temperature(application) - mean).abs() < 1e-12);
        assert!((anchor - mean).abs() < 1e-9, "{application:?}: {anchor} against {mean}");
    }
    assert!((SCOP_ANCHOR_W35_IN_CELSIUS - 28.873002526425555).abs() < 1e-9); // source: EN 14825:2022 W35 bin mean
    assert!((SCOP_ANCHOR_W55_IN_CELSIUS - 40.720605558136214).abs() < 1e-9); // source: EN 14825:2022 W55 bin mean
}

/// Catches a calibration applied outside heating or one that changes the heat, divides by a different factor or
/// re-associates COP's multiplication.
#[test]
fn a_calibration_applies_only_in_heating() {
    let original = HplibResult {
        outlet_temperature_in_celsius: 35.0,
        mass_flow_in_kg_per_second: 0.4,
        thermal_power_in_watt: 6_000.0,
        electrical_power_in_watt: 2_000.0,
        cop: 3.0,
        eer: 0.0,
    };
    let mut empty = original;
    ScopCalibration::default().apply(&mut empty, 1);
    assert_eq!(empty, original);

    let calibration = ScopCalibration::one(0.8);
    assert_eq!(calibration.factor(100.0), 0.8);
    let mut heating = original;
    calibration.apply(&mut heating, 1);
    assert_eq!(heating.thermal_power_in_watt, original.thermal_power_in_watt);
    assert_eq!(heating.mass_flow_in_kg_per_second, original.mass_flow_in_kg_per_second);
    assert_eq!(heating.electrical_power_in_watt, 2_000.0 / 0.8);
    // Python multiplies the old COP by the factor: 3.0 * 0.8 is one bit above the literal 2.4.
    assert_eq!(heating.cop, 3.0 * 0.8);
    assert_ne!(heating.cop, 2.4);

    let mut not_heating = original;
    calibration.apply(&mut not_heating, 2);
    assert_eq!(not_heating, original);
}

/// Catches a two-anchor calibration that extrapolates outside its anchors or does not halve the two factors halfway.
#[test]
fn a_pair_calibration_interpolates_between_its_anchors() {
    let calibration = ScopCalibration::pair(0.5, 1.5);
    assert_eq!(calibration.factor(SCOP_ANCHOR_W35_IN_CELSIUS), 0.5);
    assert_eq!(calibration.factor(SCOP_ANCHOR_W55_IN_CELSIUS), 1.5);
    assert_eq!(calibration.factor(SCOP_ANCHOR_W35_IN_CELSIUS - 10.0), 0.5);
    assert_eq!(calibration.factor(SCOP_ANCHOR_W55_IN_CELSIUS + 10.0), 1.5);
    let middle = (SCOP_ANCHOR_W35_IN_CELSIUS + SCOP_ANCHOR_W55_IN_CELSIUS) / 2.0;
    assert!((calibration.factor(middle) - 1.0).abs() < 1e-12);
    assert!(calibration.factor(f64::NAN).is_nan(), "NumPy's interpolation propagates a NaN outlet");
    assert_eq!(ScopCalibration::default().factor(f64::NAN), 1.0);
}

/// Catches a solve that returns an unconverged bracket or a refusal whose caller cannot see the iteration limit.
#[test]
fn a_solve_that_never_converges_raises_runtime_error() {
    let error = ScopCalibration::solve(|factor| Ok(if factor < 1.0 { 0.0 } else { 2.0 }), 1.0, TOLERANCE)
        .expect_err("the rating never comes within the tolerance");
    assert_eq!(error.class_name, "RuntimeError");
    assert!(error.message.contains(&format!("did not converge in {MAXIMUM_ITERATIONS} rounds")), "{}", error.message);
    assert!(error.message.contains("rating of 1"), "{}", error.message);
}

/// Catches a rating that simulates a water/water machine or refuses with a class other than Python's `ValueError`.
#[test]
fn the_rating_refuses_an_unrated_group() {
    assert_eq!(StandardizedSeasonalCop::rated_group_name(1.0), Some("air/water"));
    assert_eq!(StandardizedSeasonalCop::rated_group_name(2.0), Some("brine/water"));
    assert_eq!(StandardizedSeasonalCop::rated_group_name(3.0), None);
    let heatpump = HeatPump {
        params: HplibParams { group_id: 3.0, ..HplibParams::default() },
        source_type: SourceType::Brine,
        delta_t: PythonNumber::int(5),
    };
    let error = StandardizedSeasonalCop::of(&heatpump, ScopApplication::W35, None)
        .expect_err("the bin method covers air/water and brine/water only");
    assert_eq!(error.class_name, "ValueError");
    assert!(error.message.contains("covers air/water (hplib group 1) and brine/water (group 2)"), "{}", error.message);
}
