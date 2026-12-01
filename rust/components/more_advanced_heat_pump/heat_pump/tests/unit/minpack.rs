//! MINPACK's one-parameter root, its NaN-residual branch and the scaled one-element norm.

use super::*;

/// Catches a closed-form root or a wrong Gauss-Newton step: a linear residual's zero is its intercept over its slope.
#[test]
fn a_linear_residual_reaches_the_root() {
    assert_eq!(lmdif(|x| 2.0 * x - 10_000.0), 5_000.0);
    assert_eq!(lmdif(|x| 4.0 * x - 2_000.0), 500.0);
}

/// Catches a NaN residual being propagated into a root instead of MINPACK's zero-gradient leave-at-start branch.
#[test]
fn a_nan_residual_leaves_the_starting_point() {
    let start = 1_000.0; // source: hplib 1.9 `fit_p_th_ref` calls `leastsq` from `[1000]`
    assert_eq!(lmdif(|_x| f64::NAN), start);
}

/// Catches a norm that squares a giant, underflows a subnormal or loses NaN/infinity: one element's norm is its abs.
#[test]
fn enorm_of_one_number_keeps_minpacks_scaling() {
    for value in [0.0, -0.0, 1.0, -3.0, 1e-300, f64::from_bits(1), 1e300, f64::MAX, f64::INFINITY] {
        assert_eq!(enorm(value), value.abs(), "{value}");
    }
    assert_eq!(enorm(-0.0).to_bits(), 0.0_f64.to_bits());
    assert!(enorm(f64::NAN).is_nan());
}
