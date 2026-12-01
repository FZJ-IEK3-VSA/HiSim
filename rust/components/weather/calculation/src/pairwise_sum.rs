//! numpy's pairwise summation of a float64 array, ported from
//! `numpy/_core/src/umath/loops_utils.h.src` (v2.4.6) so that `np.mean` and `np.add.reduceat` give the same bits.
//!
//! numpy's `add.reduce` calls `pairwise_sum(a, n, stride)` once on the whole array and adds the result to the
//! reduction's identity (`0.0`). `add.reduceat` copies the segment's *first* element into the output and calls
//! `pairwise_sum` on the remaining `n - 1` elements, then adds that to the first. Both divide by the segment's
//! length as a float64. A left-to-right sum, Kahan's and Neumaier's compensations and `math.fsum` all differ from
//! this in a large share of bins, so the aggregation cannot use any of them.

/// numpy's `PW_BLOCKSIZE`, the largest block summed by the eight accumulators in one pass.
pub const PW_BLOCKSIZE: usize = 128;

/// `DOUBLE_pairwise_sum(a, n, stride)` for a contiguous float64 slice.
///
/// Fewer than eight values are summed left to right from `-0.0` (which preserves the sign of a zero); between eight
/// and 128 values are split over eight accumulators, combined as `((r0+r1)+(r2+r3))+((r4+r5)+(r6+r7))`, and the
/// remainder is added one by one; longer arrays are halved at a multiple of eight and summed recursively.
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

/// `np.mean` of a contiguous float64 slice: the `add.reduce` sum divided by the length as a float64.
///
/// An empty slice is never a mean of anything in the producer; numpy's reduction of one would be `0.0 / 0.0`.
pub fn mean(values: &[f64]) -> f64 {
    (0.0 + pairwise_sum(values)) / values.len() as f64
}

/// `np.add.reduceat` of one contiguous segment, without the division pandas' mean does afterwards.
pub fn reduceat_sum(values: &[f64]) -> f64 {
    match values.split_first() {
        None => 0.0,
        Some((&first, rest)) => first + pairwise_sum(rest),
    }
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
        // lanes 1..7 are zero, their combination is lane 0, then 2 + 4 + 8 follows.
        assert_eq!(pairwise_sum(&values), 15.0);
    }

    /// A long array is halved at a multiple of eight; the two halves are added in that order.
    #[test]
    fn a_long_array_is_split_at_a_multiple_of_eight() {
        let values = vec![1.0; 1440];
        assert_eq!(pairwise_sum(&values), 1440.0);
        assert_eq!(pairwise_sum(&values), pairwise_sum(&values[..720]) + pairwise_sum(&values[720..]));
    }

    /// A single zero keeps its sign: numpy starts its short sum at -0.0.
    #[test]
    fn a_short_sum_preserves_the_sign_of_zero() {
        assert!(pairwise_sum(&[-0.0]).is_sign_negative());
        assert_eq!(pairwise_sum(&[]), -0.0);
    }

    /// np.mean is the reduction's sum over the length, and reduceat begins at the first element.
    #[test]
    fn the_mean_and_the_reduceat_sum_follow_the_reduction() {
        let values = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0];
        assert_eq!(mean(&values), (1.0 + 2.0 + 3.0 + 4.0 + 5.0 + 6.0 + 7.0 + 8.0 + 9.0) / 9.0);
        assert_eq!(reduceat_sum(&[]), 0.0);
        assert_eq!(reduceat_sum(&[7.0]), 7.0);
        assert_eq!(reduceat_sum(&values), 1.0 + pairwise_sum(&values[1..]));
    }
}
