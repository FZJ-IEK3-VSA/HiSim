//! The pandas operations of `calculation.py`: `resample("1min").asfreq().interpolate(method="linear")` and
//! `resample(rule).mean()`, reproduced bit for bit.
//!
//! - pandas' linear interpolation ignores the index and calls `np.interp` with the *positions* of the valid samples;
//!   the shared crate's `np_interp_two_points` is numpy's `arr_interp` formula for one interval.
//! - pandas 3.1.0's `Resampler.mean` takes `BaseGrouper._reduceat_aggregate` for a monotonic float64 grouper:
//!   `np.add.reduceat(values, group_starts)` divided by the segment sizes as float64. `np.add.reduceat` copies the
//!   first element of each segment into the output and adds numpy's `pairwise_sum` of the rest (see
//!   [`hisim_component::numpy_reductions`]); it is not `group_mean`'s Kahan summation, which the Cython fallback would use.

use hisim_component::numbers::np_interp_two_points;

use hisim_component::numpy_reductions::reduceat_sum;

/// `np.interp` over the positions of the valid samples of a series, as pandas' `interpolate(method="linear")`.
///
/// `positions[p]` is the one-minute row of `values[p]`; they are strictly increasing and the first is zero (the
/// padding of an hourly source, or the first sample of a sub-hourly one). Rows before the first sample take its
/// value and rows past the last take the last value, exactly as `np.interp` extrapolates.
pub fn linear_interpolate(values: &[f64], positions: &[usize], len: usize) -> Vec<f64> {
    let last = positions.len() - 1;
    (0..len)
        .map(|row| {
            if row <= positions[0] {
                return values[0];
            }
            let left = positions.partition_point(|&position| position <= row).saturating_sub(1).min(last - 1);
            np_interp_two_points(
                row as f64,
                positions[left] as f64,
                positions[left + 1] as f64,
                values[left],
                values[left + 1],
            )
        })
        .collect()
}

/// `series.resample(rule).mean()`: the mean of the one-minute values of every bin of `seconds_per_timestep`.
///
/// A one-minute row at position `p` lies in bin `floor(p * 60 / seconds_per_timestep)`, the bins a tz-aware
/// `resample` with an absolute (timedelta) rule forms. Each bin gets `np.add.reduceat`'s sum divided by its size as
/// a float64, as `BaseGrouper._reduceat_aggregate` does.
pub fn resample_mean(values: &[f64], seconds_per_timestep: i64) -> Vec<f64> {
    let mut means = Vec::new();
    let mut start = 0usize;
    while start < values.len() {
        let bin = start as i64 * 60 / seconds_per_timestep;
        let mut end = start + 1;
        while end < values.len() && end as i64 * 60 / seconds_per_timestep == bin {
            end += 1;
        }
        let sum = reduceat_sum(&values[start..end]);
        means.push(sum / (end - start) as f64);
        start = end;
    }
    means
}

/// The number of rows of `resample(rule).mean()` over a one-minute series of `len` rows.
pub fn bin_count(len: usize, seconds_per_timestep: i64) -> usize {
    if len == 0 {
        return 0;
    }
    ((len - 1) as i64 * 60 / seconds_per_timestep) as usize + 1
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The interpolated value halfway between two hourly samples is their mean.
    #[test]
    fn halfway_between_two_samples_is_their_mean() {
        let interpolated = linear_interpolate(&[2.0, 6.0], &[0, 60], 61);
        assert_eq!(interpolated[0], 2.0);
        assert_eq!(interpolated[30], 4.0);
        assert_eq!(interpolated[60], 6.0);
        assert_eq!(interpolated[15], 3.0);
    }

    /// np.interp holds the last value past the last sample, which is how a sub-hourly source's open end is filled.
    #[test]
    fn the_open_end_of_a_series_keeps_its_last_sample() {
        let interpolated = linear_interpolate(&[1.0, 3.0], &[0, 15], 20);
        assert_eq!(interpolated[19], 3.0);
        assert_eq!(interpolated[16], 3.0);
    }

    /// A 15-minute mean of a constant one-minute series is that constant, at a full and at a short last bin.
    #[test]
    fn the_mean_of_a_constant_is_that_constant() {
        assert_eq!(resample_mean(&[7.5; 30], 900), vec![7.5, 7.5]);
        assert_eq!(resample_mean(&[7.5; 16], 900), vec![7.5, 7.5]);
        assert_eq!(bin_count(16, 900), 2);
        assert_eq!(bin_count(30, 900), 2);
    }

    /// A bin's mean is its reduceat sum over its size, not a left-to-right sum over its size.
    #[test]
    fn the_mean_divides_the_reduceat_sum_by_the_bin_size() {
        let values = vec![1.0; 15];
        assert_eq!(resample_mean(&values, 900)[0], reduceat_sum(&values) / 15.0);
        assert_eq!(resample_mean(&[2.0, 4.0], 60), vec![2.0, 4.0]);
    }
}
