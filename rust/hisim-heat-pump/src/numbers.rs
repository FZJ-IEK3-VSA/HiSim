//! The few Python built-ins the heat pump's arithmetic relies on, reproduced exactly.
//!
//! `max`/`min` return the first argument on a tie and treat a NaN as Python does (no special case);
//! `round(x, n)` rounds the exact binary value to the nearest `n`-decimal number and returns the float closest to
//! that decimal, which a fixed-point formatting and a parse reproduce bit for bit.

/// Python's `max(a, b)`: the first argument when the two compare equal, and no NaN special case.
pub fn py_max(a: f64, b: f64) -> f64 {
    if b > a {
        b
    } else {
        a
    }
}

/// Python's `min(a, b)`: the first argument when the two compare equal, and no NaN special case.
pub fn py_min(a: f64, b: f64) -> f64 {
    if b < a {
        b
    } else {
        a
    }
}

/// Python's `round(x, decimals)` for a float: the nearest `decimals`-decimal number, as the float closest to it.
///
/// A fixed-point formatting with `decimals` digits and a parse back give exactly that (both are correctly rounded),
/// including the sign of a zero and the infinities and NaN, which round to themselves.
pub fn py_round(value: f64, decimals: usize) -> f64 {
    let text = format!("{value:.decimals$}");
    text.parse::<f64>().unwrap_or(value)
}

/// Python's `math.floor(value)` as a float: the largest integral value not above it.
///
/// Python returns an exact int, which the heat pump uses as a float grid index; as a float the value is the same
/// for every temperature a simulation reaches, and infinities and NaN pass through.
pub fn py_floor(value: f64) -> f64 {
    if value.is_nan() || value.is_infinite() {
        return value;
    }
    value.floor()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn round_matches_python() {
        // Values Python's round(x, 9) and round(x, 1) give, recorded from the reference.
        assert_eq!(py_round(47.0 * 10.0, 9), 470.0);
        assert_eq!(py_round(46.99999999999999, 9), 47.0);
        assert_eq!(py_round(0.05, 1), 0.1);
        assert_eq!(py_round(0.15, 1), 0.1);
        assert_eq!(py_round(0.25, 1), 0.2);
        assert_eq!(py_round(-0.04, 1), -0.0_f64);
        assert_eq!(py_round(-0.04, 1).to_bits(), (-0.0_f64).to_bits());
        assert_eq!(py_round(1.25, 1), 1.2);
        assert_eq!(py_round(2.675, 2), 2.67);
        assert_eq!(py_round(f64::INFINITY, 1), f64::INFINITY);
        assert!(py_round(f64::NAN, 1).is_nan());
        assert_eq!(py_round(469.99999999999994, 9), 470.0);
    }

    #[test]
    fn round_matches_python_on_a_recorded_table() {
        // (input, Python's round(input, decimals), decimals), recorded from the reference.
        let cases: &[(f64, f64, usize)] = &[
        (0.0, 0.0, 1),
        (0.0, 0.0, 9),
        (-0.0, -0.0, 1),
        (-0.0, -0.0, 9),
        (1e-12, 0.0, 1),
        (1e-12, 0.0, 9),
        (-1e-12, -0.0, 1),
        (-1e-12, -0.0, 9),
        (0.05, 0.1, 1),
        (0.05, 0.05, 9),
        (0.15, 0.1, 1),
        (0.15, 0.15, 9),
        (0.25, 0.2, 1),
        (0.25, 0.25, 9),
        (2.675, 2.7, 1),
        (2.675, 2.675, 9),
        (46.99999999999999, 47.0, 1),
        (46.99999999999999, 47.0, 9),
        (469.99999999999994, 470.0, 1),
        (469.99999999999994, 470.0, 9),
        (-0.049999999999, -0.0, 1),
        (-0.049999999999, -0.05, 9),
        (1.0000000005, 1.0, 1),
        (1.0000000005, 1.000000001, 9),
        (1.0000000004999, 1.0, 1),
        (1.0000000004999, 1.0, 9),
        (123.4567890123456, 123.5, 1),
        (123.4567890123456, 123.456789012, 9),
        (-3.0000000000499, -3.0, 1),
        (-3.0000000000499, -3.0, 9),
        (5e-10, 0.0, 1),
        (5e-10, 1e-09, 9),
        (-5e-10, -0.0, 1),
        (-5e-10, -1e-09, 9),
        (1e+16, 1e+16, 1),
        (1e+16, 1e+16, 9),
        (5e-324, 0.0, 1),
        (5e-324, 0.0, 9),
        (f64::INFINITY, f64::INFINITY, 1),
        (f64::INFINITY, f64::INFINITY, 9),
        (f64::NEG_INFINITY, f64::NEG_INFINITY, 1),
        (f64::NEG_INFINITY, f64::NEG_INFINITY, 9),
        (f64::NAN, f64::NAN, 1),
        (f64::NAN, f64::NAN, 9),
        (-35.233447033367526, -35.2, 1),
        (-35.233447033367526, -35.233447033, 9),
        (-69.83016521509961, -69.8, 1),
        (-69.83016521509961, -69.830165215, 9),
        (30.186894607970743, 30.2, 1),
        (30.186894607970743, 30.186894608, 9),
        (-85.51274266649145, -85.5, 1),
        (-85.51274266649145, -85.512742666, 9),
        (7.176400861337839, 7.2, 1),
        (7.176400861337839, 7.176400861, 9),
        (-26.862216617482886, -26.9, 1),
        (-26.862216617482886, -26.862216617, 9),
        (-88.40021504505864, -88.4, 1),
        (-88.40021504505864, -88.400215045, 9),
        (1.4871466378840523, 1.5, 1),
        (1.4871466378840523, 1.487146638, 9),
        (-92.50086831160303, -92.5, 1),
        (-92.50086831160303, -92.500868312, 9),
        (-13.270863267522827, -13.3, 1),
        (-13.270863267522827, -13.270863268, 9),
        (-86.02891528507621, -86.0, 1),
        (-86.02891528507621, -86.028915285, 9),
        (-81.85739733122699, -81.9, 1),
        (-81.85739733122699, -81.857397331, 9),
        (-150961.62171497208, -150961.6, 1),
        (-150961.62171497208, -150961.621714972, 9),
        (-7.523960777007089e-06, -0.0, 1),
        (-7.523960777007089e-06, -7.524e-06, 9),
        (261251.8314634742, 261251.8, 1),
        (261251.8314634742, 261251.831463474, 9),
        (895417.8849140113, 895417.9, 1),
        (895417.8849140113, 895417.884914011, 9),
        (1.7108284528077353e-12, 0.0, 1),
        (1.7108284528077353e-12, 0.0, 9),
        (9.525102111858401e-12, 0.0, 1),
        (9.525102111858401e-12, 0.0, 9),
        (1.1332979587418523e-09, 0.0, 1),
        (1.1332979587418523e-09, 1e-09, 9),
        (-4.207814273366475e-09, -0.0, 1),
        (-4.207814273366475e-09, -4e-09, 9),
        ];
        for (value, expected, decimals) in cases {
            let got = py_round(*value, *decimals);
            assert_eq!(
                got.to_bits(),
                expected.to_bits(),
                "round({value:?}, {decimals}) gave {got:?}, Python gave {expected:?}"
            );
        }
    }

    #[test]
    fn tie_breaking_follows_python() {
        assert_eq!(py_max(0.0, -0.0).to_bits(), 0.0_f64.to_bits());
        assert_eq!(py_max(-0.0, 0.0).to_bits(), (-0.0_f64).to_bits());
        assert!(py_max(f64::NAN, 1.0).is_nan());
        assert_eq!(py_min(1.0, 1.0), 1.0);
    }
}
