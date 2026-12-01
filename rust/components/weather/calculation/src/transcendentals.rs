//! The scalar floating-point functions the producer calls, and numpy's spelling of them.
//!
//! numpy's `cos`, `sin`, `deg2rad` and `rad2deg` agree with libm on every argument measured on this image; its
//! `tan`, `arcsin`, `arctan2`, `arctan` and `power` dispatch to AVX512 kernels that can differ in the last bit,
//! which is why the sun position and what is computed from it are within D7's tolerance rather than bit-identical.
//! The wrappers here name which of numpy's operations each call stands for, and every one of them has its own table
//! of property cases below: the harness sees them only through whole frames.
//!
//! `power` is numpy's `DOUBLE_power` fast path (`loops.c.src`): squared exponentiation for integer exponents above
//! two, not libm's `pow`. `py_mod` is numpy's `npy_divmod` / Python's float `%`: `fmod` plus the divisor's sign.

/// `np.pi`, the same IEEE double as Python's `math.pi` and numpy's `np.pi`.
pub const PI: f64 = std::f64::consts::PI;

/// numpy's `np.cos` (libm's `cos` on this image).
pub fn cos(value: f64) -> f64 {
    value.cos()
}

/// numpy's `np.sin` (libm's `sin` on this image).
pub fn sin(value: f64) -> f64 {
    value.sin()
}

/// numpy's `np.tan`; the AVX512 kernel can differ from libm's in the last bit.
pub fn tan(value: f64) -> f64 {
    value.tan()
}

/// numpy's `np.arcsin`; the AVX512 kernel can differ from libm's in the last bit.
pub fn asin(value: f64) -> f64 {
    value.asin()
}

/// numpy's `np.arctan`; the AVX512 kernel can differ from libm's in the last bit.
pub fn atan(value: f64) -> f64 {
    value.atan()
}

/// numpy's `np.arctan2`; the AVX512 kernel can differ from libm's in the last bit.
pub fn atan2(numerator: f64, denominator: f64) -> f64 {
    numerator.atan2(denominator)
}

/// numpy's `np.deg2rad` / `np.radians`: a multiplication by `pi / 180`.
pub fn deg2rad(degrees: f64) -> f64 {
    degrees * (PI / 180.0)
}

/// numpy's `np.rad2deg` / `np.degrees`: a multiplication by `180 / pi`.
pub fn rad2deg(radians: f64) -> f64 {
    radians * (180.0 / PI)
}

/// `np.degrees`, as pvlib spells it.
pub fn degrees(radians: f64) -> f64 {
    rad2deg(radians)
}

/// `np.radians`, as pvlib spells it.
pub fn radians(degrees: f64) -> f64 {
    deg2rad(degrees)
}

/// numpy's `DOUBLE_power` for a positive integer exponent, including its fast paths for 0, 1 and 2.
pub fn power(base: f64, exponent: u32) -> f64 {
    if exponent == 0 || base == 1.0 {
        return 1.0;
    }
    if exponent == 1 {
        return base;
    }
    if exponent == 2 {
        return base * base;
    }
    let mut result = if exponent & 1 == 1 { base } else { 1.0 };
    let mut squared = base;
    let mut remaining = exponent >> 1;
    while remaining > 0 {
        squared *= squared;
        if remaining & 1 == 1 {
            result *= squared;
        }
        remaining >>= 1;
    }
    result
}

/// numpy's `np.remainder` / Python's float `%`: `fmod` corrected to the divisor's sign.
pub fn py_mod(dividend: f64, divisor: f64) -> f64 {
    let remainder = dividend % divisor;
    if remainder != 0.0 && (divisor < 0.0) != (remainder < 0.0) {
        remainder + divisor
    } else {
        remainder
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// cos: the four quadrants, even symmetry and the period of 2 pi.
    #[test]
    fn the_cosine_table() {
        let cases = [(0.0, 1.0), (PI / 2.0, 0.0), (PI, -1.0), (3.0 * PI / 2.0, 0.0), (2.0 * PI, 1.0), (PI / 3.0, 0.5)];
        for &(angle, expected) in &cases {
            assert!((cos(angle) - expected).abs() < 1e-15, "cos({angle}) = {}", cos(angle));
            assert!((cos(-angle) - expected).abs() < 1e-15, "cos(-{angle})");
            assert!((cos(angle + 2.0 * PI) - expected).abs() < 1e-15, "cos({angle} + 2 pi)");
        }
        for angle in [-1.0, 0.3, 2.0, 30.0] {
            assert!((cos(angle).powi(2) + sin(angle).powi(2) - 1.0).abs() < 1e-15);
        }
    }

    /// sin: the four quadrants, odd symmetry and the period of 2 pi.
    #[test]
    fn the_sine_table() {
        let cases = [(0.0, 0.0), (PI / 2.0, 1.0), (PI, 0.0), (3.0 * PI / 2.0, -1.0), (2.0 * PI, 0.0)];
        for &(angle, expected) in &cases {
            assert!((sin(angle) - expected).abs() < 1e-15, "sin({angle}) = {}", sin(angle));
            assert!((sin(angle - 2.0 * PI) - expected).abs() < 1e-15, "sin({angle} - 2 pi)");
        }
        for angle in [-1.0, 0.3, 2.0, 30.0] {
            assert!((sin(-angle) + sin(angle)).abs() < 1e-15, "sin is odd at {angle}");
        }
    }

    /// tan: odd symmetry, the identity tan = sin / cos, the sign change at each pole and the value at pi / 4.
    #[test]
    fn the_tangent_table() {
        let cases = [(0.0, 0.0), (PI / 4.0, 1.0), (-PI / 4.0, -1.0)];
        for &(angle, expected) in &cases {
            assert!((tan(angle) - expected).abs() < 1e-15, "tan({angle}) = {}", tan(angle));
        }
        for angle in [-1.0, 0.3, 2.0] {
            assert!((tan(-angle) + tan(angle)).abs() < 1e-14, "tan is odd at {angle}");
            assert!((tan(angle) * cos(angle) - sin(angle)).abs() < 1e-15, "tan = sin / cos at {angle}");
        }
        let below = tan(PI / 2.0 - 1e-8);
        let above = tan(PI / 2.0 + 1e-8);
        assert!(below > 1e7 && above < -1e7, "tan changes sign across its pole: {below}, {above}");
        assert!((below + above).abs() < below.abs() * 1e-6, "the pole is symmetric: {below}, {above}");
    }

    /// arcsin: the domain ends, odd symmetry, and the inverse of sin on its principal branch.
    #[test]
    fn the_arcsine_table() {
        assert_eq!(asin(0.0), 0.0);
        assert_eq!(asin(1.0), PI / 2.0);
        assert_eq!(asin(-1.0), -PI / 2.0);
        assert!(asin(1.0 + 1e-12).is_nan(), "outside the domain is NaN");
        assert!(asin(-1.0 - 1e-12).is_nan(), "outside the domain is NaN");
        for value in [0.0, 0.25, 0.5, 0.75, 1.0] {
            assert!((asin(-value) + asin(value)).abs() < 1e-15, "arcsin is odd at {value}");
            assert!((sin(asin(value)) - value).abs() < 1e-15, "sin(arcsin({value}))");
        }
        for angle in [-PI / 2.0, -1.0, 0.0, 0.7, PI / 2.0] {
            assert!((asin(sin(angle)) - angle).abs() < 1e-15, "arcsin is sin's inverse at {angle}");
        }
    }

    /// arctan: odd symmetry, the value at one, and the limits at infinity.
    #[test]
    fn the_arctangent_table() {
        assert_eq!(atan(0.0), 0.0);
        assert!((atan(1.0) - PI / 4.0).abs() < 1e-15);
        assert!((atan(-1.0) + PI / 4.0).abs() < 1e-15);
        for value in [0.25, 1.0, 7.0, 1e6] {
            assert!((atan(-value) + atan(value)).abs() < 1e-15, "arctan is odd at {value}");
        }
        assert!((atan(f64::INFINITY) - PI / 2.0).abs() < 1e-15);
        assert!((atan(f64::NEG_INFINITY) + PI / 2.0).abs() < 1e-15);
    }

    /// arctan2: the four quadrants, the negative x axis, odd symmetry in the numerator and the branch at zero.
    #[test]
    fn the_arctan2_table() {
        let cases = [
            ((0.0, 1.0), 0.0),
            ((1.0, 1.0), PI / 4.0),
            ((1.0, 0.0), PI / 2.0),
            ((1.0, -1.0), 3.0 * PI / 4.0),
            ((0.0, -1.0), PI),
            ((-1.0, -1.0), -3.0 * PI / 4.0),
            ((-1.0, 0.0), -PI / 2.0),
            ((-1.0, 1.0), -PI / 4.0),
        ];
        for &((numerator, denominator), expected) in &cases {
            let got = atan2(numerator, denominator);
            assert!((got - expected).abs() < 1e-15, "atan2({numerator}, {denominator}) = {got}");
            assert!((sin(got) - numerator / numerator.hypot(denominator)).abs() < 1e-15);
            assert!((cos(got) - denominator / numerator.hypot(denominator)).abs() < 1e-15);
        }
        for (numerator, denominator) in [(1.0, 2.0), (-3.0, 4.0)] {
            assert!((atan2(-numerator, denominator) + atan2(numerator, denominator)).abs() < 1e-15);
        }
        assert_eq!(atan2(0.0, -0.0), PI);
    }

    /// Degrees and radians are inverse, odd and linear, with the quadrant boundaries as fixed points.
    #[test]
    fn the_degree_conversion_table() {
        for &(angle_degrees, angle_radians) in
            &[(0.0, 0.0), (90.0, PI / 2.0), (180.0, PI), (-180.0, -PI), (360.0, 2.0 * PI)]
        {
            assert!((deg2rad(angle_degrees) - angle_radians).abs() < 1e-15, "{angle_degrees} degrees");
            assert!((rad2deg(angle_radians) - angle_degrees).abs() < 1e-14, "{angle_radians} radians");
            assert!((radians(angle_degrees) - angle_radians).abs() < 1e-15);
            assert!((degrees(angle_radians) - angle_degrees).abs() < 1e-14);
            assert_eq!(deg2rad(-angle_degrees), -deg2rad(angle_degrees));
        }
    }

    /// numpy's integer power is squared exponentiation: the fast paths and the exponent's binary expansion.
    #[test]
    fn the_power_table() {
        assert_eq!(power(2.0, 0), 1.0);
        assert_eq!(power(2.0, 1), 2.0);
        assert_eq!(power(-3.0, 2), 9.0);
        assert_eq!(power(2.0, 3), 8.0);
        assert_eq!(power(2.0, 10), 1024.0);
        assert_eq!(power(-2.0, 5), -32.0);
        assert_eq!(power(1.0, 9), 1.0);
        for base in [-2.0, 0.25, 3.0] {
            assert_eq!(power(base, 2), base * base);
            assert_eq!(power(base, 3), base * (base * base));
            assert_eq!(power(base, 4), (base * base) * (base * base));
            assert_eq!(power(base, 8), power(power(base, 4), 2));
        }
    }

    /// Python's float modulo follows the divisor's sign, unlike Rust's `%`.
    #[test]
    fn the_remainder_table() {
        assert_eq!(py_mod(370.0, 360.0), 10.0);
        assert_eq!(py_mod(-10.0, 360.0), 350.0);
        assert_eq!(py_mod(10.0, -360.0), -350.0);
        assert_eq!(py_mod(-370.0, -360.0), -10.0);
        for dividend in [-1000.0, -1.0, 0.0, 1.0, 1000.0] {
            let remainder = py_mod(dividend, 360.0);
            assert!((0.0..360.0).contains(&remainder), "the remainder of {dividend} is {remainder}");
        }
    }
}
