//! The Carnot-efficiency COP's group mapping, fitted law and its held-minimal-lift branch.

use super::*;

/// Catches a group mapping that drops an on/off group, sends a water source to air, or accepts a group outside 1 to 6.
#[test]
fn every_hplib_group_has_a_cop_law() {
    for group in [1.0, 4.0] {
        assert_eq!(SourceType::of_group(group).expect("an air group"), SourceType::Air);
    }
    for group in [2.0, 3.0, 5.0, 6.0] {
        assert_eq!(SourceType::of_group(group).expect("a liquid-source group"), SourceType::Brine);
    }
    // Python's `int(hplib_group)` truncates a float before looking it up.
    assert_eq!(SourceType::of_group(1.9).expect("an air group"), SourceType::Air);
    assert_eq!(SourceType::of_group(6.9).expect("a liquid-source group"), SourceType::Brine);
    assert_eq!(SourceType::Air.carnot_efficiency(), 0.451); // source: `carnot_cop.py`, pooled Keymark air fit
    assert_eq!(SourceType::Brine.carnot_efficiency(), 0.568); // source: `carnot_cop.py`, pooled Keymark brine fit
}

/// Catches an unknown or non-finite group slipping into the mapping instead of Python's `ValueError`.
#[test]
fn an_unknown_hplib_group_is_refused() {
    for group in [0.0, -0.0, 0.9, 7.0, f64::INFINITY, f64::NEG_INFINITY, f64::NAN] {
        let error = SourceType::of_group(group).expect_err("an unknown group");
        assert_eq!(error.class_name, "ValueError", "{group}");
        assert!(error.message.starts_with("hplib defines groups 1 to 6"), "{group}: {}", error.message);
    }
    let error = SourceType::of_group(f64::NAN).expect_err("NaN is no group");
    assert!(error.message.contains("hplib group nan"), "{}", error.message);
}

/// Catches a COP that re-associates the Carnot law, uses the wrong offset or extrapolates below the 12 K lift.
#[test]
fn the_cop_is_efficiency_times_absolute_outlet_over_lift_plus_offset() {
    // A-7/W52: lift = 52 - (-7) = 59 K, so air's COP is 0.451 * (52 + 273.15) / (59 + 4.45).
    assert_eq!(MINIMAL_LIFT_IN_KELVIN, 12.0); // source: `carnot_cop.py`, the A12/W24 rating point's lift
    assert_eq!(TEMPERATURE_OFFSET_AIR, 4.45); // source: `carnot_cop.py`, pooled Keymark air fit
    assert_eq!(TEMPERATURE_OFFSET_BRINE, 4.50); // source: `carnot_cop.py`, pooled Keymark brine fit
    assert_eq!(ZERO_CELSIUS_IN_KELVIN, 273.15); // source: `carnot_cop.py`, degrees Celsius to kelvin
    let air = CARNOT_EFFICIENCY_AIR * (52.0 + ZERO_CELSIUS_IN_KELVIN) / (59.0 + TEMPERATURE_OFFSET_AIR);
    assert_eq!(carnot_cop(SourceType::Air, -7.0, 52.0), air);
    let brine = CARNOT_EFFICIENCY_BRINE * (35.0 + ZERO_CELSIUS_IN_KELVIN) / (35.0 + TEMPERATURE_OFFSET_BRINE);
    assert_eq!(carnot_cop(SourceType::Brine, 0.0, 35.0), brine);

    // A source warmer than the outlet holds the lift at 12 K, as at the edge of the certified points.
    let held =
        CARNOT_EFFICIENCY_AIR * (25.0 + ZERO_CELSIUS_IN_KELVIN) / (MINIMAL_LIFT_IN_KELVIN + TEMPERATURE_OFFSET_AIR);
    assert_eq!(carnot_cop(SourceType::Air, 30.0, 25.0), held);
    assert_eq!(carnot_cop(SourceType::Air, 30.0, 25.0), carnot_cop(SourceType::Air, 13.0, 25.0));
    assert!(carnot_cop(SourceType::Air, 13.0, 25.0) > carnot_cop(SourceType::Air, 13.0, 35.0));
}
