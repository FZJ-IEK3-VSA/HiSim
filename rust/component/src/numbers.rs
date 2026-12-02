//! Python's and numpy's arithmetic where it differs from the obvious Rust, reproduced bit for bit.
//!
//! A twin keeps the Python step's operations in their order; where a Python built-in or numpy function rounds or
//! breaks ties differently from Rust's nearest equivalent, the twin calls the function here instead. Each one is
//! tested against values recorded from Python.
//!
//! - `max`/`min` return the first argument on a tie and have no NaN special case;
//! - `round(x, n)` rounds the exact binary value to the nearest `n`-decimal number and returns the float closest to
//!   that decimal, which a fixed-point formatting and a parse reproduce;
//! - `math.fsum` sums exactly (Shewchuk), so its result differs from a left-to-right sum;
//! - `np.interp` computes its slope first, then `slope * (x - xp[j]) + fp[j]`;
//! - `repr(float)` spells exponents and the non-finite values its own way, which error messages show.

use crate::refusal::Refusal;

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

/// numpy's `np.around(value, decimals)`, which is also Python's `round(x, decimals)` on a `numpy.float64` scalar:
/// scale by `10**decimals`, round half to even (`np.rint`), divide again.
///
/// It differs from [`py_round`], which rounds the exact binary value, where the scaled product lands on a half:
/// `np.around(84.255, 2)` is `84.26`, `round(84.255, 2)` is `84.25`.
pub fn np_around(value: f64, decimals: u32) -> f64 {
    let scale = 10.0_f64.powi(decimals as i32);
    (value * scale).round_ties_even() / scale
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

/// `np.interp` of one point through two sample points, as `compiled_base.c`'s `arr_interp` computes it.
pub fn np_interp_two_points(x: f64, x0: f64, x1: f64, f0: f64, f1: f64) -> f64 {
    if x.is_nan() {
        return x;
    }
    if x < x0 {
        return f0;
    }
    if x > x1 {
        return f1;
    }
    // The linear search from the second sample point: `x >= x1` puts the point on the last interval's start.
    if x >= x1 {
        return f1;
    }
    if x0 == x {
        return f0;
    }
    let slope = (f1 - f0) / (x1 - x0);
    let mut result = slope * (x - x0) + f0;
    if result.is_nan() {
        result = slope * (x - x1) + f1;
        if result.is_nan() && f0 == f1 {
            result = f0;
        }
    }
    result
}

/// `float.__repr__`: Python's shortest round-trip digits, fixed notation from 1e-4 up to below 1e16, scientific with a
/// signed two-digit exponent outside that range, `nan`, `inf` and `-inf` for the non-finite values.
///
/// CPython's dtoa breaks a shortest-decimal tie to even, where Rust's `format!("{:?}")` rounds it up
/// (`-111275153569243.12` against `-111275153569243.13`); Ryu's shortest digits agree with CPython's, and this applies
/// CPython's `format_float_short` (`case 'r'`) to them. A CSV or JSON writer that must match Python's text byte for
/// byte relies on it.
pub fn py_float_repr(value: f64) -> String {
    if value.is_nan() {
        return "nan".to_string();
    }
    if value.is_infinite() {
        return if value.is_sign_positive() { "inf" } else { "-inf" }.to_string();
    }
    let mut buffer = ryu::Buffer::new();
    python_float_text(&ShortestDecimal::of(buffer.format_finite(value)))
}

/// The significant digits and decimal point of a shortest decimal: `0.digits * 10^decpt`.
struct ShortestDecimal {
    /// Whether Python's `repr` starts with a minus sign.
    negative: bool,
    /// The significant digits, without leading or trailing zeros; `"0"` for a zero.
    digits: String,
    /// `format_float_short`'s `decpt`: the position of the decimal point before the digits.
    decpt: i64,
}

impl ShortestDecimal {
    /// Read `ryu::Buffer::format_finite`'s fixed (`123.45`) or scientific (`1.2345e-7`) text.
    fn of(text: &str) -> Self {
        let (negative, body) = match text.strip_prefix('-') {
            Some(rest) => (true, rest),
            None => (false, text),
        };
        let (mantissa, exponent) = match body.split_once(['e', 'E']) {
            Some((digits, power)) => (digits, power.parse::<i64>().unwrap_or(0)),
            None => (body, 0),
        };
        let (integer, fraction) = mantissa.split_once('.').unwrap_or((mantissa, ""));
        let raw = format!("{integer}{fraction}");
        let leading = raw.bytes().take_while(|byte| *byte == b'0').count() as i64;
        let digits = raw.trim_start_matches('0').trim_end_matches('0');
        if digits.is_empty() {
            return Self { negative, digits: "0".to_string(), decpt: 0 };
        }
        Self { negative, digits: digits.to_string(), decpt: integer.len() as i64 + exponent - leading }
    }
}

/// `format_float_short`'s `case 'r'`: fixed for a `decpt` from -3 through 16, scientific outside that range.
fn python_float_text(parts: &ShortestDecimal) -> String {
    let sign = if parts.negative { "-" } else { "" };
    let digits = parts.digits.as_str();
    if digits == "0" {
        return format!("{sign}0.0");
    }
    let count = digits.len() as i64;
    if parts.decpt <= -4 || parts.decpt > 16 {
        let (first, rest) = digits.split_at(1);
        let point = if rest.is_empty() { "" } else { "." };
        let exponent = parts.decpt - 1;
        let exponent_sign = if exponent < 0 { '-' } else { '+' };
        return format!("{sign}{first}{point}{rest}e{exponent_sign}{:02}", exponent.abs());
    }
    if parts.decpt <= 0 {
        return format!("{sign}0.{}{digits}", "0".repeat((-parts.decpt) as usize));
    }
    if parts.decpt >= count {
        return format!("{sign}{digits}{}.0", "0".repeat((parts.decpt - count) as usize));
    }
    let (left, right) = digits.split_at(parts.decpt as usize);
    format!("{sign}{left}.{right}")
}

/// Python's builtin `sum` of floats: the int `0` plus each value, left to right. Not `Series.sum` or `np.sum`, which
/// sum pairwise (`crate::numpy_reductions`): a component that writes `sum(postprocessing_results.iloc[:, index])`
/// iterates the column one value at a time. `0 + x` is `x`, except that a negative zero becomes a positive one.
#[must_use]
pub fn py_sum(values: &[f64]) -> f64 {
    values.iter().fold(0.0, |total, value| total + value)
}

/// An exactly rounded sum of the values, IEEE-754 half-even, as CPython's `math.fsum`.
///
/// Shewchuk's algorithm with CPython's partials table and its final half-even fix-up, so the bits agree with
/// `math.fsum` on every input. A NaN summand makes the sum NaN; of several infinities only one sign survives.
///
/// The two refusals CPython makes are made here as well: `OverflowError` for an intermediate overflow of finite
/// summands, and `ValueError` for `-inf + inf`.
pub fn fsum(values: &[f64]) -> Result<f64, Refusal> {
    let mut partials: Vec<f64> = Vec::new();
    let mut special_sum = 0.0f64;
    let mut inf_sum = 0.0f64;

    for &value in values {
        let xsave = value;
        let mut x = value;
        let mut written = 0usize;
        for read in 0..partials.len() {
            let mut y = partials[read];
            if x.abs() < y.abs() {
                std::mem::swap(&mut x, &mut y);
            }
            let hi = x + y;
            let year = hi - x;
            let lo = y - year;
            if lo != 0.0 {
                partials[written] = lo;
                written += 1;
            }
            x = hi;
        }
        partials.truncate(written);

        if x != 0.0 {
            if !x.is_finite() {
                // A non-finite x from summands: CPython separates an overflow of finite summands from the
                // infinities the summands themselves brought.
                if xsave.is_finite() {
                    return Err(Refusal::new("OverflowError", "intermediate overflow in fsum"));
                }
                if xsave.is_infinite() {
                    inf_sum += xsave;
                }
                special_sum += xsave;
                partials.clear();
            } else {
                partials.push(x);
            }
        }
    }

    if special_sum != 0.0 {
        if inf_sum.is_nan() {
            return Err(Refusal::new("ValueError", "-inf + inf in fsum"));
        }
        return Ok(special_sum);
    }

    let mut remaining = partials.len();
    let mut hi = 0.0f64;
    if remaining > 0 {
        remaining -= 1;
        hi = partials[remaining];
        let mut lo = 0.0f64;
        while remaining > 0 {
            let x = hi;
            remaining -= 1;
            let y = partials[remaining];
            hi = x + y;
            let year = hi - x;
            lo = y - year;
            if lo != 0.0 {
                break;
            }
        }
        // Make half-even rounding work across multiple partials, as CPython does.
        if remaining > 0 && ((lo < 0.0 && partials[remaining - 1] < 0.0) || (lo > 0.0 && partials[remaining - 1] > 0.0))
        {
            let y = lo * 2.0;
            let x = hi + y;
            let year = x - hi;
            if y == year {
                hi = x;
            }
        }
    }
    Ok(hi)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// `float.__repr__` of the boundary, subnormal, integral, negative-zero and non-finite cases: Python's exponent
    /// thresholds and its signed two-digit exponent.
    #[test]
    fn the_float_repr_uses_python_s_exponent_thresholds() {
        let cases: [(f64, &str); 26] = [
            (0.0, "0.0"),
            (-0.0, "-0.0"),
            (5e-324, "5e-324"),
            (-5e-324, "-5e-324"),
            (f64::MAX, "1.7976931348623157e+308"),
            (1e-7, "1e-07"),
            (1e-5, "1e-05"),
            (1e16, "1e+16"),
            (1e17, "1e+17"),
            (0.1, "0.1"),
            (0.30000000000000004, "0.30000000000000004"),
            (123456789.12345679, "123456789.12345679"),
            (2.5e-05, "2.5e-05"),
            (1e22, "1e+22"),
            (100.0, "100.0"),
            (4.35, "4.35"),
            (1.0, "1.0"),
            (1234567890123456.0, "1234567890123456.0"),
            (0.0001, "0.0001"),
            (1e15, "1000000000000000.0"),
            (f64::MIN_POSITIVE, "2.2250738585072014e-308"),
            (-1e-5, "-1e-05"),
            (13.57, "13.57"),
            (f64::NAN, "nan"),
            (f64::INFINITY, "inf"),
            (f64::NEG_INFINITY, "-inf"),
        ];
        for (value, expected) in cases {
            assert_eq!(py_float_repr(value), expected);
        }
    }

    /// CPython's dtoa breaks shortest-decimal ties to even; Rust's `format!("{:?}")` rounds them up.
    #[test]
    fn the_float_repr_breaks_ties_as_cpython_does() {
        let cases: [(u64, &str); 4] = [
            (14040338048714897096, "-111275153569243.12"),
            (14059219268800671845, "-1997107851181081.2"),
            (4836085424095405545, "2056655888558458.2"),
            (14025755045254482080, "-11815244629156.312"),
        ];
        for (bits, expected) in cases {
            assert_eq!(py_float_repr(f64::from_bits(bits)), expected);
        }
    }

    /// numpy rounds the scaled value half to even, Python's float round the exact binary value: on a decimal half
    /// that the binary value lies just below, numpy rounds up and Python down; elsewhere they agree.
    #[test]
    fn numpy_rounds_the_scaled_value_and_python_the_exact_one() {
        assert_eq!(np_around(84.255, 2), 84.26);
        assert_eq!(py_round(84.255, 2), 84.25);
        assert_eq!(np_around(0.125, 2), 0.12);
        assert_eq!(np_around(1.234, 2), py_round(1.234, 2));
    }

    /// The builtin sum adds in the list's order, so a small value before a cancelling pair is lost and after it is
    /// kept; it starts from the int 0, so a lone negative zero sums to a positive one.
    #[test]
    fn the_builtin_sum_adds_left_to_right_from_zero() {
        assert_eq!(py_sum(&[1.0, 1e16, -1e16]), 0.0);
        assert_eq!(py_sum(&[1e16, -1e16, 1.0]), 1.0);
        assert!(py_sum(&[-0.0]).is_sign_positive());
        assert_eq!(py_sum(&[]), 0.0);
    }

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

    /// numpy's interpolation at, inside and outside the two sample points.
    #[test]
    fn the_interpolation_follows_numpy() {
        assert_eq!(np_interp_two_points(30.0, 28.873002526425555, 40.720605558136214, 1.0, 2.0), 1.0951245134191265);
        assert_eq!(np_interp_two_points(20.0, 28.0, 40.0, 1.0, 2.0), 1.0);
        assert_eq!(np_interp_two_points(50.0, 28.0, 40.0, 1.0, 2.0), 2.0);
        assert_eq!(np_interp_two_points(40.0, 28.0, 40.0, 1.0, 2.0), 2.0);
        assert!(np_interp_two_points(f64::NAN, 28.0, 40.0, 1.0, 2.0).is_nan());
    }

    /// Python's float repr in error messages: exponents with a sign and two digits, nan and inf spelled out.
    #[test]
    fn the_float_repr_follows_python() {
        assert_eq!(py_float_repr(-1.0), "-1.0");
        assert_eq!(py_float_repr(1e20), "1e+20");
        assert_eq!(py_float_repr(1.5e-7), "1.5e-07");
        assert_eq!(py_float_repr(f64::NAN), "nan");
        assert_eq!(py_float_repr(f64::NEG_INFINITY), "-inf");
    }

    /// fsum is exactly rounded: a left-to-right sum of these differs in the last bits.
    #[test]
    fn fsum_is_exactly_rounded() {
        assert_eq!(fsum(&[1e3, 1.0, -1e3]).expect("ok"), 1.0);
        let exact = fsum(&[0.1, 0.2, 0.3]).expect("ok");
        assert_eq!(exact, 0.6);
        assert_ne!(0.1 + 0.2 + 0.3, exact);
        assert_eq!(fsum(&[1e16, 1.0, 1.0, 1.0, -1e16]).expect("ok"), 3.0);
        assert_eq!(fsum(&[]).expect("ok"), 0.0);
        assert_eq!(fsum(&[-0.0]).expect("ok"), 0.0);
        assert!(fsum(&[f64::NAN]).expect("a NaN passes").is_nan());
        assert_eq!(fsum(&[f64::INFINITY, 1.0]).expect("ok"), f64::INFINITY);
        assert_eq!(fsum(&[f64::INFINITY, f64::NEG_INFINITY]).expect_err("inf - inf").class_name, "ValueError");
        assert_eq!(
            fsum(&[f64::MAX, f64::MAX]).expect_err("an overflow of finite summands").class_name,
            "OverflowError"
        );
    }
}
