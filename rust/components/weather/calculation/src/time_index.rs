//! The part of a pandas `DatetimeIndex` the weather producer uses: a uniform grid of absolute instants, carrying the
//! zone the source stamps its rows with.
//!
//! Every reader of `calculation.py` stamps its rows with `pd.date_range(..., freq=..., tz=...)`. Such an index is
//! uniform in *absolute* time, even across a daylight-saving switch, so all the producer needs of it is the first
//! instant, the step and the number of rows. The zone decides the UTC instant of a local wall-clock time (for the
//! reader's start), the standard offset of the labels (`window_offset.rs`) and the UTC day of year of a row
//! (`irradiance.rs`).

use chrono::{DateTime, Datelike, TimeZone, Utc};
use chrono_tz::Europe::Berlin;
use chrono_tz::OffsetComponents;

use hisim_component::Refusal;

/// The time zone a source's index carries, as its reader sets it.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Zone {
    /// `Europe/Berlin` for the DWD test reference years and the hourly NSRDB data.
    Berlin,
    /// UTC for the sub-hourly sources.
    Utc,
    /// A fixed offset in seconds east of UTC, from an EPW file's LOCATION line.
    Fixed(i32),
}

/// A wall-clock date and time in a source's zone, as a reader's `pd.Timestamp(datetime(...), tz=...)` states it.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct LocalTime {
    /// The calendar year.
    pub year: i32,
    /// The month, from 1.
    pub month: u32,
    /// The day of the month, from 1.
    pub day: u32,
    /// The hour, from 0.
    pub hour: u32,
    /// The minute, from 0.
    pub minute: u32,
    /// The second, from 0.
    pub second: u32,
}

impl LocalTime {
    /// A wall-clock date and time, with its six fields named so a swapped month and day cannot compile.
    pub fn new(year: i32, month: u32, day: u32, hour: u32, minute: u32, second: u32) -> Self {
        Self { year, month, day, hour, minute, second }
    }
}

/// A uniform pandas `DatetimeIndex`: `len` rows, one every `period_seconds`, from `start_unixtime` on.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct TimeIndex {
    /// The first row's instant, in Unix seconds (UTC).
    pub start_unixtime: i64,
    /// The absolute seconds between two rows.
    pub period_seconds: i64,
    /// The number of rows.
    pub len: usize,
    /// The zone the index is stamped in.
    pub zone: Zone,
}

/// A UTC datetime from Unix seconds, or a refusal naming the instant.
pub fn utc_from_unixtime(seconds: i64) -> Result<DateTime<Utc>, Refusal> {
    DateTime::from_timestamp(seconds, 0)
        .ok_or_else(|| Refusal::value_error(format!("The instant {seconds} s after the Unix epoch is not a datetime.")))
}

/// `pd.Timestamp(datetime(y, m, d, H, M, S), tz=zone)` as Unix seconds.
///
/// The readers all start on 1 January, outside daylight saving, so a wall-clock time in `Europe/Berlin` is
/// unambiguous; a start that were ambiguous or nonexistent is a refusal rather than a guess.
pub fn local_to_unixtime(zone: Zone, local: LocalTime) -> Result<i64, Refusal> {
    let LocalTime { year, month, day, hour, minute, second } = local;
    let naive = chrono::NaiveDate::from_ymd_opt(year, month, day)
        .and_then(|date| date.and_hms_opt(hour, minute, second))
        .ok_or_else(|| {
            Refusal::value_error(format!(
                "The weather's index start {year:04}-{month:02}-{day:02} {hour:02}:{minute:02}:{second:02} is not a date."
            ))
        })?;
    match zone {
        Zone::Utc => Ok(naive.and_utc().timestamp()),
        Zone::Fixed(offset) => Ok(naive.and_utc().timestamp() - i64::from(offset)),
        Zone::Berlin => {
            Berlin.from_local_datetime(&naive).single().map(|stamped| stamped.timestamp()).ok_or_else(|| {
                Refusal::value_error(format!(
                    "The weather's index start {naive} is ambiguous or nonexistent in Europe/Berlin."
                ))
            })
        }
    }
}

/// The zone's standard offset in seconds, read off the first row as `WindowOffset.standard_time_labels` does.
///
/// `first.utcoffset() - (first.dst() or timedelta(0))`: a fixed offset has no daylight saving and UTC none at all;
/// Berlin's base offset is the one its January rows carry.
pub fn standard_offset(zone: Zone, first_unixtime: i64) -> Result<i64, Refusal> {
    match zone {
        Zone::Utc => Ok(0),
        Zone::Fixed(offset) => Ok(i64::from(offset)),
        Zone::Berlin => {
            let first = utc_from_unixtime(first_unixtime)?;
            let offset = Berlin.offset_from_utc_datetime(&first.naive_utc());
            Ok(offset.base_utc_offset().num_seconds())
        }
    }
}

/// The UTC day of year of one row, as `pvlib.tools._pandas_to_doy` reads it after `tz_convert("UTC")`.
pub fn utc_day_of_year(unixtime: i64) -> Result<u32, Refusal> {
    Ok(utc_from_unixtime(unixtime)?.ordinal())
}

/// A naive timestamp as ISO text without a zone, the way `Timestamp.isoformat()` spells whole seconds.
pub fn iso_label(naive_unixtime: i64) -> Result<String, Refusal> {
    Ok(utc_from_unixtime(naive_unixtime)?.format("%Y-%m-%dT%H:%M:%S").to_string())
}

impl TimeIndex {
    /// The instant of one row in Unix seconds (UTC).
    pub fn unixtime_i64(&self, row: usize) -> i64 {
        self.start_unixtime + row as i64 * self.period_seconds
    }

    /// `_datetime_to_unixtime`: the instant of one row as the float64 the SPA receives.
    pub fn unixtime(&self, row: usize) -> f64 {
        self.unixtime_i64(row) as f64
    }

    /// The Unix times of every row, as `pvlib.solarposition._datetime_to_unixtime` returns them.
    pub fn unixtimes(&self) -> Vec<f64> {
        (0..self.len).map(|row| self.unixtime(row)).collect()
    }

    /// The UTC day of year of every row, as `pvlib.tools._pandas_to_doy` returns it.
    pub fn utc_days_of_year(&self) -> Result<Vec<u32>, Refusal> {
        (0..self.len).map(|row| utc_day_of_year(self.unixtime_i64(row))).collect()
    }

    /// A one-minute index over the same zone, for `resample("1min")`.
    pub fn one_minute(&self, start_unixtime: i64, len: usize) -> Self {
        Self { start_unixtime, period_seconds: 60, len, zone: self.zone }
    }

    /// The index of the resampling bins, for `resample(rule).mean().index` and `timestep_labels`.
    pub fn bins(&self, seconds_per_timestep: i64, len: usize) -> Self {
        Self { start_unixtime: self.start_unixtime, period_seconds: seconds_per_timestep, len, zone: self.zone }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A Berlin instant in winter is one hour behind its wall clock, and in summer two.
    #[test]
    fn a_local_time_becomes_its_absolute_instant() {
        let winter = local_to_unixtime(Zone::Berlin, LocalTime::new(2021, 1, 1, 0, 0, 0)).expect("a valid date");
        let summer = local_to_unixtime(Zone::Berlin, LocalTime::new(2021, 7, 1, 0, 0, 0)).expect("a valid date");
        assert_eq!(summer - winter, (181 * 24 - 1) * 3600);
        let utc = local_to_unixtime(Zone::Utc, LocalTime::new(2021, 1, 1, 0, 0, 0)).expect("a valid date");
        assert_eq!(winter, utc - 3600);
        assert_eq!(
            local_to_unixtime(Zone::Fixed(-7 * 3600), LocalTime::new(2021, 1, 1, 0, 0, 0)).expect("a valid date"),
            utc + 7 * 3600
        );
    }

    /// Berlin's standard offset is its winter offset, also when the first row is in summer.
    #[test]
    fn the_standard_offset_ignores_daylight_saving() {
        let january = local_to_unixtime(Zone::Utc, LocalTime::new(2021, 1, 1, 0, 0, 0)).expect("a valid date");
        let july = local_to_unixtime(Zone::Utc, LocalTime::new(2021, 7, 1, 0, 0, 0)).expect("a valid date");
        assert_eq!(standard_offset(Zone::Berlin, january).expect("an offset"), 3600);
        assert_eq!(standard_offset(Zone::Berlin, july).expect("an offset"), 3600);
        assert_eq!(standard_offset(Zone::Utc, january).expect("an offset"), 0);
        assert_eq!(standard_offset(Zone::Fixed(-25200), january).expect("an offset"), -25200);
    }

    /// The UTC day of year of the first minute of a Berlin year is the last day of the year before it.
    #[test]
    fn the_day_of_year_is_read_in_utc() {
        let berlin_midnight =
            local_to_unixtime(Zone::Berlin, LocalTime::new(2021, 1, 1, 0, 0, 0)).expect("a valid date");
        assert_eq!(utc_day_of_year(berlin_midnight).expect("a day"), 366);
        assert_eq!(utc_day_of_year(berlin_midnight + 3600).expect("a day"), 1);
        assert_eq!(iso_label(berlin_midnight + 3600).expect("a label"), "2021-01-01T00:00:00");
    }

    /// A uniform index stays uniform in absolute time across the switch to summer time.
    #[test]
    fn the_index_counts_absolute_seconds() {
        let index = TimeIndex {
            start_unixtime: local_to_unixtime(Zone::Berlin, LocalTime::new(2021, 1, 1, 0, 0, 0)).expect("a valid date"),
            period_seconds: 60,
            len: 525_600,
            zone: Zone::Berlin,
        };
        assert_eq!(index.unixtime(1) - index.unixtime(0), 60.0);
        assert_eq!(index.unixtime(index.len - 1) - index.unixtime(0), 525_599.0 * 60.0);
    }
}
