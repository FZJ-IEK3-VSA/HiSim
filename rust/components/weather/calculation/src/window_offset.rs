//! `hisim/window_offset.py`: `WindowOffset.standard_time_labels`, the label of every row of the produced frame.
//!
//! The labels are the instants of the index converted to UTC, stripped of their zone and shifted by the zone's
//! *standard* offset: the offset of the first label (1 January, outside daylight saving) less its daylight-saving
//! part. Every source's index is uniform in absolute time, so the labels are an even grid across the switches.

use hisim_component::Refusal;

use crate::time_index::{iso_label, standard_offset, TimeIndex};

/// `WindowOffset.standard_time_labels`: one ISO label without a zone per row, in the source's standard time.
///
/// # Errors
/// A `ValueError` if the zone's offset cannot be read or a row's instant is not a datetime.
pub fn standard_time_labels(index: &TimeIndex) -> Result<Vec<String>, Refusal> {
    let offset = standard_offset(index.zone, index.start_unixtime)?;
    (0..index.len).map(|row| iso_label(index.unixtime_i64(row) + offset)).collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::time_index::{local_to_unixtime, LocalTime, Zone};

    /// A Berlin series starting at its own 1 January 00:00 is labelled 00:00 in standard time, and its rows stay
    /// one minute apart across the switch to summer time.
    #[test]
    fn berlin_labels_are_an_even_grid_in_standard_time() {
        let start = local_to_unixtime(Zone::Utc, LocalTime::new(2021, 1, 1, 0, 0, 0)).expect("a valid date");
        let index = TimeIndex { start_unixtime: start - 3600, period_seconds: 60, len: 3, zone: Zone::Berlin };
        assert_eq!(
            standard_time_labels(&index).expect("labels"),
            ["2021-01-01T00:00:00", "2021-01-01T00:01:00", "2021-01-01T00:02:00"]
        );
        let summer =
            TimeIndex { start_unixtime: start - 3600 + 181 * 86_400, period_seconds: 3600, len: 2, zone: Zone::Berlin };
        assert_eq!(standard_time_labels(&summer).expect("labels"), ["2021-07-01T00:00:00", "2021-07-01T01:00:00"]);
    }

    /// A UTC series is labelled by its own clock and an EPW's fixed offset labels 1 January 00:00 as 00:00.
    #[test]
    fn utc_and_a_fixed_offset_label_their_own_clock() {
        let start = local_to_unixtime(Zone::Utc, LocalTime::new(2021, 1, 1, 0, 0, 0)).expect("a valid date");
        let utc = TimeIndex { start_unixtime: start, period_seconds: 900, len: 2, zone: Zone::Utc };
        assert_eq!(standard_time_labels(&utc).expect("labels"), ["2021-01-01T00:00:00", "2021-01-01T00:15:00"]);
        let epw =
            TimeIndex { start_unixtime: start + 7 * 3600, period_seconds: 3600, len: 1, zone: Zone::Fixed(-7 * 3600) };
        assert_eq!(standard_time_labels(&epw).expect("labels"), ["2021-01-01T00:00:00"]);
    }
}
