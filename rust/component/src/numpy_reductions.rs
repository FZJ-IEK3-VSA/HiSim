//! numpy's reductions of a float64 array, in numpy's order of operations, so a sum, mean, maximum or minimum a
//! Python component or KPI computes over a column has the same bits in Rust.
//!
//! The sum is numpy's pairwise summation, ported from `numpy/_core/src/umath/loops_utils.h.src` (v2.4.6): a
//! left-to-right sum, Kahan's and Neumaier's compensations and `math.fsum` all differ from it in the last bits of a
//! large share of long columns. `add.reduce` (`np.sum`, `np.mean`, `pandas.Series.sum` and `.mean` of a column without
//! NaN) starts from the reduction's identity `0.0` and adds `pairwise_sum` of the whole array; `add.reduceat` copies a
//! segment's first element and adds `pairwise_sum` of the rest. `maximum.reduce` and `minimum.reduce` walk the array
//! from its first element and let a NaN win, as numpy's scalar loops do.
//!
//! pandas' `Series.sum`, `.mean`, `.max` and `.min` skip NaN (`pandas.core.nanops`): the sum and the mean fill a NaN
//! with `0.0` and reduce the whole array as numpy does, the mean dividing by the count of the other values; the
//! extremes of nothing, or of NaN alone, are NaN.

use crate::Refusal;

/// numpy's `PW_BLOCKSIZE`, the largest block summed by the eight accumulators in one pass.
pub const PW_BLOCKSIZE: usize = 128;

/// `DOUBLE_pairwise_sum(a, n, stride)` for a contiguous float64 slice.
///
/// Fewer than eight values are summed left to right from `-0.0` (which preserves the sign of a zero); between eight
/// and 128 values are split over eight accumulators, combined as `((r0+r1)+(r2+r3))+((r4+r5)+(r6+r7))`, and the
/// remainder is added one by one; longer arrays are halved at a multiple of eight and summed recursively.
#[must_use]
pub fn pairwise_sum(values: &[f64]) -> f64 {
    let n = values.len();
    if n < 8 {
        let mut result = -0.0;
        for &value in values {
            result += value;
        }
        return result;
    }
    if n <= PW_BLOCKSIZE {
        let mut accumulators = [0.0; 8];
        accumulators.copy_from_slice(&values[..8]);
        let mut row = 8;
        while row < n - (n % 8) {
            for (lane, accumulator) in accumulators.iter_mut().enumerate() {
                *accumulator += values[row + lane];
            }
            row += 8;
        }
        let mut result = ((accumulators[0] + accumulators[1]) + (accumulators[2] + accumulators[3]))
            + ((accumulators[4] + accumulators[5]) + (accumulators[6] + accumulators[7]));
        for &value in &values[row..] {
            result += value;
        }
        return result;
    }
    let half = n / 2 - (n / 2) % 8;
    pairwise_sum(&values[..half]) + pairwise_sum(&values[half..])
}

/// `np.add.reduce` (`np.sum`, `Series.sum` of a column without NaN): the identity `0.0` plus the pairwise sum.
#[must_use]
pub fn sum(values: &[f64]) -> f64 {
    0.0 + pairwise_sum(values)
}

/// `np.mean`: the `add.reduce` sum divided by the length as a float64; `NaN` for an empty slice, as numpy's
/// `0.0 / 0.0` (numpy warns, it does not raise).
#[must_use]
pub fn mean(values: &[f64]) -> f64 {
    sum(values) / values.len() as f64
}

/// `np.add.reduceat` of one contiguous segment, without the division pandas' mean does afterwards.
#[must_use]
pub fn reduceat_sum(values: &[f64]) -> f64 {
    match values.split_first() {
        None => 0.0,
        Some((&first, rest)) => first + pairwise_sum(rest),
    }
}

/// `np.max`: the largest value, or `NaN` when any value is `NaN`.
///
/// # Errors
/// numpy's `ValueError` for an empty slice, which `maximum` has no identity to reduce to.
pub fn max(values: &[f64]) -> Result<f64, Refusal> {
    reduce_without_identity(values, "maximum", |kept, next| if kept >= next || kept.is_nan() { kept } else { next })
}

/// `np.min`: the smallest value, or `NaN` when any value is `NaN`.
///
/// # Errors
/// numpy's `ValueError` for an empty slice, which `minimum` has no identity to reduce to.
pub fn min(values: &[f64]) -> Result<f64, Refusal> {
    reduce_without_identity(values, "minimum", |kept, next| if kept <= next || kept.is_nan() { kept } else { next })
}

/// `Series.sum()`: `nanops.nansum`, the `add.reduce` sum with every NaN counted as `0.0`.
#[must_use]
pub fn nansum(values: &[f64]) -> f64 {
    if values.iter().any(|value| value.is_nan()) {
        sum(&without_nan(values))
    } else {
        sum(values)
    }
}

/// `Series.mean()`: `nanops.nanmean`, the NaN-skipping sum over the count of the values that are not NaN; NaN when
/// every value is NaN or there is none.
#[must_use]
pub fn nanmean(values: &[f64]) -> f64 {
    let count = values.iter().filter(|value| !value.is_nan()).count();
    nansum(values) / count as f64
}

/// `Series.max()`: the largest value that is not NaN, or NaN when there is none.
#[must_use]
pub fn nanmax(values: &[f64]) -> f64 {
    values
        .iter()
        .copied()
        .filter(|value| !value.is_nan())
        .reduce(|kept, next| if kept >= next { kept } else { next })
        .unwrap_or(f64::NAN)
}

/// `Series.min()`: the smallest value that is not NaN, or NaN when there is none.
#[must_use]
pub fn nanmin(values: &[f64]) -> f64 {
    values
        .iter()
        .copied()
        .filter(|value| !value.is_nan())
        .reduce(|kept, next| if kept <= next { kept } else { next })
        .unwrap_or(f64::NAN)
}

/// The values with every NaN replaced by `0.0`, in place, as `nanops._get_values` fills them.
fn without_nan(values: &[f64]) -> Vec<f64> {
    values.iter().map(|&value| if value.is_nan() { 0.0 } else { value }).collect()
}

/// A reduction from the first element, as numpy's `maximum.reduce` and `minimum.reduce` run their scalar loop.
fn reduce_without_identity(values: &[f64], ufunc: &str, keep: impl Fn(f64, f64) -> f64) -> Result<f64, Refusal> {
    let (&first, rest) = values.split_first().ok_or_else(|| {
        Refusal::value_error(format!("zero-size array to reduction operation {ufunc} which has no identity"))
    })?;
    Ok(rest.iter().fold(first, |kept, &next| keep(kept, next)))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Eight ones sum to eight, and 129 values sum as a block of 128 and one value summed in that order.
    #[test]
    fn a_short_block_uses_eight_accumulators() {
        assert_eq!(pairwise_sum(&[1.0; 8]), 8.0);
        assert_eq!(pairwise_sum(&[1.0; 129]), 129.0);
        assert_eq!(pairwise_sum(&[1.0; 128]), 128.0);
    }

    /// The remainder of a block of eleven values is added after the eight lanes have been combined.
    #[test]
    fn the_remainder_is_added_after_the_lanes() {
        let mut values = vec![0.0; 11];
        values[0] = 1.0;
        values[8] = 2.0;
        values[9] = 4.0;
        values[10] = 8.0;
        assert_eq!(pairwise_sum(&values), 15.0);
    }

    /// A long array is halved at a multiple of eight; the two halves are added in that order.
    #[test]
    fn a_long_array_is_split_at_a_multiple_of_eight() {
        let values: Vec<f64> = (0..1440).map(|index| f64::from(index).sin()).collect();
        assert_eq!(pairwise_sum(&values), pairwise_sum(&values[..720]) + pairwise_sum(&values[720..]));
    }

    /// A short sum keeps the sign of a zero, the reduction's identity does not.
    #[test]
    fn the_identity_turns_a_negative_zero_positive() {
        assert!(pairwise_sum(&[-0.0]).is_sign_negative());
        assert!(sum(&[-0.0]).is_sign_positive());
        assert_eq!(sum(&[]), 0.0);
    }

    /// The mean is the reduction's sum over the length, NaN for nothing; reduceat begins at the first element.
    #[test]
    fn the_mean_and_the_reduceat_sum_follow_the_reduction() {
        let values = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0];
        assert_eq!(mean(&values), sum(&values) / 9.0);
        assert!(mean(&[]).is_nan());
        assert_eq!(reduceat_sum(&[]), 0.0);
        assert_eq!(reduceat_sum(&[7.0]), 7.0);
        assert_eq!(reduceat_sum(&values), 1.0 + pairwise_sum(&values[1..]));
    }

    /// The extremes are values of the slice, bound every other value, and a NaN anywhere wins.
    #[test]
    fn the_extremes_bound_the_values_and_a_nan_wins() {
        let values: Vec<f64> = (0..300).map(|index| f64::from(index).cos() * 40.0).collect();
        let (largest, smallest) = (max(&values).unwrap(), min(&values).unwrap());
        assert!(values.contains(&largest) && values.contains(&smallest));
        assert!(values.iter().all(|&value| smallest <= value && value <= largest));
        for position in [0, 150, 299] {
            let mut with_nan = values.clone();
            with_nan[position] = f64::NAN;
            assert!(max(&with_nan).unwrap().is_nan() && min(&with_nan).unwrap().is_nan());
        }
    }

    /// pandas skips NaN: the sum counts it as zero in its place, the mean leaves it out of the count, and the
    /// extremes of nothing are NaN.
    #[test]
    fn pandas_skips_nan() {
        let values: Vec<f64> = (0..200).map(|index| f64::from(index).sin()).collect();
        let mut with_nan = values.clone();
        with_nan[17] = f64::NAN;
        let mut zeroed = values.clone();
        zeroed[17] = 0.0;
        assert_eq!(nansum(&with_nan).to_bits(), sum(&zeroed).to_bits());
        assert_eq!(nansum(&values).to_bits(), sum(&values).to_bits());
        assert_eq!(nanmean(&with_nan).to_bits(), (sum(&zeroed) / 199.0).to_bits());
        let others: Vec<f64> = values.iter().enumerate().filter(|(index, _)| *index != 17).map(|(_, v)| *v).collect();
        assert_eq!(nanmax(&with_nan), max(&others).unwrap());
        assert_eq!(nanmin(&with_nan), min(&others).unwrap());
        assert!(nanmax(&[]).is_nan() && nanmin(&[f64::NAN]).is_nan() && nanmean(&[f64::NAN]).is_nan());
    }

    /// An empty slice has no extreme: numpy's ValueError, naming the reduction.
    #[test]
    fn an_empty_slice_has_no_extreme() {
        let refusal = max(&[]).unwrap_err();
        assert_eq!(refusal.class_name, "ValueError");
        assert!(refusal.message.contains("maximum"));
        assert!(min(&[]).unwrap_err().message.contains("minimum"));
    }
}
