//! `hisim/window_offset.py`: where a run's window starts in a year-long profile, looked up among its labels.
//!
//! The weather's CSV labels are naive standard time, as `WindowOffset.standard_time_labels` leaves an
//! index without a time zone. This module reads them into [`NaiveTimestamp`]s and ports
//! `WindowOffset.resolve`: its `searchsorted` lookup, its checks on the window's last timestep and its
//! `WindowOffsetError` refusals. A time-zone-aware index only appears if a foreign file is read; it is
//! detected and refused rather than converted.

use std::fmt;

use hisim_component::Refusal;

/// The nanoseconds of one second.
const NANOS_PER_SECOND: i128 = 1_000_000_000;
/// The nanoseconds of one day, for `Timedelta.days` in `WindowOffset._leap_year_note`.
const NANOS_PER_DAY: i128 = 86_400 * NANOS_PER_SECOND;
/// `WindowOffset.LEAP_YEAR_DAYS`: the days of a profile that can serve every date of a leap year.
const LEAP_YEAR_DAYS: i128 = 366;
/// The Python exception class `WindowOffset.resolve` raises.
const WINDOW_OFFSET_ERROR: &str = "WindowOffsetError";

/// One label of a profile, as nanoseconds since 1970-01-01 00:00:00 without a time zone.
///
/// `pandas.Timestamp` resolves nanoseconds, so a label and the run's start are compared at the same
/// resolution. `i128` keeps every year a calendar label can name without overflow.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub struct NaiveTimestamp {
    /// The instant, on a proleptic Gregorian calendar without leap seconds.
    nanoseconds: i128,
}

/// The calendar parts of a label, as `datetime.datetime` holds them.
#[derive(Debug, Clone, Copy)]
struct DateParts {
    /// The year.
    year: i128,
    /// The month, from 1.
    month: i128,
    /// The day of the month, from 1.
    day: i128,
    /// The hour, from 0.
    hour: i128,
    /// The minute, from 0.
    minute: i128,
    /// The second, from 0.
    second: i128,
    /// The nanoseconds within the second.
    nanosecond: i128,
}

/// A label or a run's start read from text, and whether that text carried a time zone.
#[derive(Debug, Clone, Copy)]
pub struct ParsedTime {
    /// The instant, read as standard time without a time zone.
    pub instant: NaiveTimestamp,
    /// Whether the text carried a time zone, which `WindowOffset.resolve` refuses.
    pub has_time_zone: bool,
}

/// The run's window, the arguments of `WindowOffset.resolve` besides the labels and the source.
pub struct Window {
    /// The run's `start_date`, read in the profile's standard time.
    pub start: NaiveTimestamp,
    /// The run's start as `datetime.isoformat()` wrote it, for the refusals' text.
    pub start_text: String,
    /// Whether `start_date` carries a time zone.
    pub start_has_time_zone: bool,
    /// The run's number of timesteps.
    pub timesteps: usize,
    /// The run's step length in seconds.
    pub seconds_per_timestep: i64,
}

impl NaiveTimestamp {
    /// `datetime.datetime`'s parts as one instant, refusing a part Python's constructor refuses.
    fn from_parts(parts: &DateParts) -> Result<Self, String> {
        let valid = (1..=9999).contains(&parts.year)
            && (1..=12).contains(&parts.month)
            && (1..=days_in_month(parts.year, parts.month)).contains(&parts.day)
            && (0..24).contains(&parts.hour)
            && (0..60).contains(&parts.minute)
            && (0..60).contains(&parts.second)
            && (0..NANOS_PER_SECOND).contains(&parts.nanosecond);
        if !valid {
            return Err(format!("{parts:?} is not a date and time a Python datetime can hold"));
        }
        let days = days_from_civil(parts.year, parts.month, parts.day);
        let within_day = parts.hour * 3_600 * NANOS_PER_SECOND
            + parts.minute * 60 * NANOS_PER_SECOND
            + parts.second * NANOS_PER_SECOND
            + parts.nanosecond;
        Ok(Self { nanoseconds: days * NANOS_PER_DAY + within_day })
    }

    /// `datetime.datetime(year, month, day, hour, minute)` as one standard-time label.
    ///
    /// # Errors
    /// A message naming the parts when Python's datetime constructor would refuse them.
    pub fn from_calendar(year: i128, month: i128, day: i128, hour: i128, minute: i128) -> Result<Self, String> {
        Self::from_parts(&DateParts { year, month, day, hour, minute, second: 0, nanosecond: 0 })
    }

    /// `datetime.replace(year=year)`: the same wall-clock label in another run's year.
    ///
    /// # Errors
    /// A message naming the parts when the replacement is not a date Python can hold, such as
    /// 29 February in a year that is not a leap year.
    pub fn with_year(self, year: i128) -> Result<Self, String> {
        let mut parts = self.parts();
        parts.year = year;
        Self::from_parts(&parts)
    }

    /// The whole days since 1970-01-01, as `pd.Timestamp` counts them for a weekday.
    pub fn days_since_epoch(self) -> i128 {
        self.nanoseconds.div_euclid(NANOS_PER_DAY)
    }

    /// `(later - self).days`: Python's `timedelta.days`, a floor division by one day.
    pub fn days_until(self, later: Self) -> i128 {
        (later.nanoseconds - self.nanoseconds).div_euclid(NANOS_PER_DAY)
    }

    /// The instant `seconds` later, as `start + pd.Timedelta(seconds=...)` gives it, or `None` when
    /// the arithmetic would overflow, so an absurd window is refused instead of panicking.
    pub fn plus_seconds(self, seconds: i128) -> Option<Self> {
        let elapsed = seconds.checked_mul(NANOS_PER_SECOND)?;
        Some(Self { nanoseconds: self.nanoseconds.checked_add(elapsed)? })
    }

    /// The calendar parts of this instant, for `Display` and `calendar.isleap(missing.year)`.
    fn parts(self) -> DateParts {
        let days = self.nanoseconds.div_euclid(NANOS_PER_DAY);
        let within_day = self.nanoseconds.rem_euclid(NANOS_PER_DAY);
        let (year, month, day) = civil_from_days(days);
        DateParts {
            year,
            month,
            day,
            hour: within_day / (3_600 * NANOS_PER_SECOND),
            minute: within_day % (3_600 * NANOS_PER_SECOND) / (60 * NANOS_PER_SECOND),
            second: within_day % (60 * NANOS_PER_SECOND) / NANOS_PER_SECOND,
            nanosecond: within_day % NANOS_PER_SECOND,
        }
    }

    /// The year of this instant, as `pd.Timestamp.year`.
    pub fn year(self) -> i128 {
        self.parts().year
    }
}

impl fmt::Display for NaiveTimestamp {
    /// `str(pd.Timestamp)` as the refusals of `WindowOffset.resolve` show it.
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        let parts = self.parts();
        write!(
            formatter,
            "{:04}-{:02}-{:02} {:02}:{:02}:{:02}",
            parts.year, parts.month, parts.day, parts.hour, parts.minute, parts.second
        )?;
        if parts.nanosecond != 0 {
            let mut fraction = format!("{:09}", parts.nanosecond);
            while fraction.ends_with('0') {
                fraction.pop();
            }
            write!(formatter, ".{fraction}")?;
        }
        Ok(())
    }
}

impl Window {
    /// `datetime.isoformat()`'s text of a run's start, for the weather file named by `path`.
    ///
    /// # Errors
    /// A `ValueError` naming the file when the text is not a date and time in standard time.
    pub fn new(path: &str, start: &str, timesteps: usize, seconds_per_timestep: i64) -> Result<Self, Refusal> {
        let parsed = parse_time(start).map_err(|reason| {
            Refusal::value_error(format!("The weather series from {path} has a window start {start:?} that {reason}."))
        })?;
        Ok(Self {
            start: parsed.instant,
            start_text: start.to_string(),
            start_has_time_zone: parsed.has_time_zone,
            timesteps,
            seconds_per_timestep,
        })
    }
}

/// `WindowOffset.resolve`: the row labelled with the run's start, after checking the profile covers the window.
///
/// `labels` are the profile's own naive standard-time labels; `source` names the file, so every
/// refusal says which profile cannot serve the window. The lookup is `DatetimeIndex.searchsorted`
/// (left), and the last timestep is checked at the label of `offset + timesteps - 1`.
///
/// # Errors
/// A `WindowOffsetError` when the labels are empty, carry a time zone or are not ascending, when the
/// run's start carries a time zone or is not among the labels, when the profile ends before the
/// window, or when its label at the window's last timestep is not on the run's even grid.
pub fn resolve(
    labels: &[NaiveTimestamp],
    labels_have_time_zone: bool,
    window: &Window,
    source: &str,
) -> Result<usize, Refusal> {
    if labels.is_empty() {
        return Err(window_offset_error(format!(
            "{source} has no rows, so it cannot serve a window starting at {}.",
            window.start
        )));
    }
    if window.start_has_time_zone {
        return Err(window_offset_error(format!(
            "The window of {source} starts at {}, which carries a time zone; a window start is read in the profile's standard time without a time zone, as SimulationParameters.start_date is.",
            window.start_text
        )));
    }
    if labels_have_time_zone {
        return Err(window_offset_error(format!(
            "The labels of {source} carry a time zone; a window is looked up among labels in standard time without a time zone. Convert them with WindowOffset.standard_time_labels."
        )));
    }
    if !labels.windows(2).all(|pair| pair[0] <= pair[1]) {
        return Err(window_offset_error(format!(
            "The labels of {source} are not in ascending order, so no window can be looked up in them."
        )));
    }
    let position = labels.partition_point(|label| *label < window.start);
    if labels.get(position) != Some(&window.start) {
        return Err(window_offset_error(format!(
            "{source} has no row labelled {} (standard time), so it cannot serve a window starting there. Its rows run from {}.{}",
            window.start,
            first_and_last(labels),
            leap_year_note(labels, window.start)
        )));
    }
    if window.timesteps == 0 {
        return Err(window_offset_error(format!("{source} cannot serve a window of no timesteps.")));
    }
    let too_long = || window_offset_error(format!("{source} cannot serve a window that long."));
    let last_offset = (window.timesteps - 1) as i128;
    let last_position = (position as i128).checked_add(last_offset).ok_or_else(too_long)?;
    let elapsed_seconds = i128::from(window.seconds_per_timestep).checked_mul(last_offset).ok_or_else(too_long)?;
    let window_end = window.start.plus_seconds(elapsed_seconds).ok_or_else(too_long)?;
    if last_position >= labels.len() as i128 {
        return Err(window_offset_error(format!(
            "{source} ends before the run does: the window's last timestep, {window_end}, would be row {last_position}, but the profile has {} rows, from {}.{}",
            labels.len(),
            first_and_last(labels),
            leap_year_note(labels, window_end)
        )));
    }
    let row = usize::try_from(last_position)
        .map_err(|_| window_offset_error(format!("{source} has no row {last_position}.")))?;
    let label = labels.get(row).ok_or_else(|| window_offset_error(format!("{source} has no row {row}.")))?;
    if *label != window_end {
        return Err(window_offset_error(format!(
            "{source} does not run on an even grid of {} s across the window: row {row}, the window's last timestep, is labelled {label} instead of {window_end}. The profile was produced at another resolution, or it has a gap.",
            window.seconds_per_timestep
        )));
    }
    Ok(position)
}

/// `WindowOffset.resolve`'s refusal, which crosses the PyO3 boundary as a `ValueError` named for it.
fn window_offset_error(message: String) -> Refusal {
    Refusal::new(WINDOW_OFFSET_ERROR, message)
}

/// `WindowOffset._first_and_last`: name a profile's first and last label in a refusal.
fn first_and_last(labels: &[NaiveTimestamp]) -> String {
    match (labels.first(), labels.last()) {
        (Some(first), Some(last)) => format!("{first} to {last}"),
        _ => "no rows".to_string(),
    }
}

/// `WindowOffset._leap_year_note`: explain a missing date by a 365-day source laid onto a leap year.
fn leap_year_note(labels: &[NaiveTimestamp], missing: NaiveTimestamp) -> String {
    let year = missing.year();
    let Some((first, last)) = labels.first().zip(labels.last()) else {
        return String::new();
    };
    if !is_leap_year(year) {
        return String::new();
    }
    let covered_days = (last.nanoseconds - first.nanoseconds).div_euclid(NANOS_PER_DAY) + 1;
    if covered_days >= LEAP_YEAR_DAYS {
        return String::new();
    }
    format!(
        " {year} is a leap year of {LEAP_YEAR_DAYS} days and this source delivers {covered_days}: laid onto the year by position it has no 31 December. Run a year that is not a leap year, or a window that ends before the source does."
    )
}

/// Read a CSV label or a `datetime.isoformat()` text: `YYYY-MM-DD`, optionally `T` or space and
/// `HH:MM:SS[.fraction]`; a trailing UTC offset is reported, not applied.
///
/// # Errors
/// A message naming the text when it is not such a date and time.
pub fn parse_time(text: &str) -> Result<ParsedTime, String> {
    let bytes = text.as_bytes();
    let not_a_time = || format!("{text:?} is not a date and time in standard time without a time zone");
    if bytes.len() < 10 || bytes.get(4) != Some(&b'-') || bytes.get(7) != Some(&b'-') {
        return Err(not_a_time());
    }
    let year = i128::from(fixed_digits(bytes, 0, 4).ok_or_else(not_a_time)?);
    let month = i128::from(fixed_digits(bytes, 5, 2).ok_or_else(not_a_time)?);
    let day = i128::from(fixed_digits(bytes, 8, 2).ok_or_else(not_a_time)?);
    let mut parts = DateParts { year, month, day, hour: 0, minute: 0, second: 0, nanosecond: 0 };
    let mut position = 10;
    if bytes.get(10).is_some_and(|byte| *byte == b'T' || *byte == b' ') {
        if bytes.get(13) != Some(&b':') || bytes.get(16) != Some(&b':') {
            return Err(not_a_time());
        }
        parts.hour = i128::from(fixed_digits(bytes, 11, 2).ok_or_else(not_a_time)?);
        parts.minute = i128::from(fixed_digits(bytes, 14, 2).ok_or_else(not_a_time)?);
        parts.second = i128::from(fixed_digits(bytes, 17, 2).ok_or_else(not_a_time)?);
        position = 19;
        if bytes.get(19) == Some(&b'.') {
            let (nanosecond, end) = fraction_nanos(bytes, 20).ok_or_else(not_a_time)?;
            parts.nanosecond = i128::from(nanosecond);
            position = end;
        }
    }
    let suffix = bytes.get(position..).unwrap_or(&[]);
    let has_time_zone = suffix.first().is_some_and(|byte| matches!(*byte, b'+' | b'-' | b'Z' | b'z'));
    if !suffix.is_empty() && !has_time_zone {
        return Err(not_a_time());
    }
    Ok(ParsedTime { instant: NaiveTimestamp::from_parts(&parts)?, has_time_zone })
}

/// Read `length` ASCII digits at `start` of a date or time text.
fn fixed_digits(bytes: &[u8], start: usize, length: usize) -> Option<i64> {
    let digits = bytes.get(start..start.checked_add(length)?)?;
    if !digits.iter().all(u8::is_ascii_digit) {
        return None;
    }
    let mut value = 0i64;
    for digit in digits {
        value = value * 10 + i64::from(*digit - b'0');
    }
    Some(value)
}

/// Read a fractional second into nanoseconds, padding short fractions and ignoring digits past the ninth.
fn fraction_nanos(bytes: &[u8], start: usize) -> Option<(i64, usize)> {
    let mut end = start;
    while bytes.get(end).is_some_and(u8::is_ascii_digit) {
        end += 1;
    }
    let digits = bytes.get(start..end)?;
    if digits.is_empty() {
        return None;
    }
    let mut nanosecond = 0i64;
    for place in 0..9 {
        let digit = digits.get(place).copied().unwrap_or(b'0');
        nanosecond = nanosecond * 10 + i64::from(digit - b'0');
    }
    Some((nanosecond, end))
}

/// `calendar.isleap`: whether a year has a 29 February.
fn is_leap_year(year: i128) -> bool {
    year % 4 == 0 && (year % 100 != 0 || year % 400 == 0)
}

/// The days of a month, for the validation `datetime.datetime` makes.
fn days_in_month(year: i128, month: i128) -> i128 {
    match month {
        1 | 3 | 5 | 7 | 8 | 10 | 12 => 31,
        4 | 6 | 9 | 11 => 30,
        2 if is_leap_year(year) => 29,
        2 => 28,
        _ => 0,
    }
}

/// Days since 1970-01-01 of a proleptic Gregorian date, as `pd.Timestamp` counts them.
fn days_from_civil(year: i128, month: i128, day: i128) -> i128 {
    let shifted_year = year - i128::from(month <= 2);
    let era = shifted_year.div_euclid(400);
    let year_of_era = shifted_year - era * 400;
    let month_prime = month + if month > 2 { -3 } else { 9 };
    let day_of_year = (153 * month_prime + 2) / 5 + day - 1;
    let day_of_era = year_of_era * 365 + year_of_era / 4 - year_of_era / 100 + day_of_year;
    era * 146_097 + day_of_era - 719_468
}

/// The proleptic Gregorian date of a count of days since 1970-01-01.
fn civil_from_days(days: i128) -> (i128, i128, i128) {
    let shifted = days + 719_468;
    let era = shifted.div_euclid(146_097);
    let day_of_era = shifted - era * 146_097;
    let year_of_era = (day_of_era - day_of_era / 1_460 + day_of_era / 36_524 - day_of_era / 146_096) / 365;
    let year = year_of_era + era * 400;
    let day_of_year = day_of_era - (365 * year_of_era + year_of_era / 4 - year_of_era / 100);
    let month_prime = (5 * day_of_year + 2) / 153;
    let day = day_of_year - (153 * month_prime + 2) / 5 + 1;
    let month = month_prime + if month_prime < 10 { 3 } else { -9 };
    (year + i128::from(month <= 2), month, day)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::test_files::{remove, write};

    /// A label at midnight may be written as the date alone at a step of a day.
    #[test]
    fn a_date_only_label_at_midnight_equals_a_full_timestamp() {
        let date = parse_time("2021-01-01").expect("a date parses").instant;
        let time = parse_time("2021-01-01 00:00:00").expect("a timestamp parses").instant;
        let iso = parse_time("2021-01-01T00:00:00").expect("an isoformat timestamp parses").instant;
        assert_eq!(date, time);
        assert_eq!(date, iso);
        assert_eq!(date.to_string(), "2021-01-01 00:00:00");
    }

    /// A window start that is not a label is refused with Python's exception class, naming the file.
    #[test]
    fn a_start_that_is_not_a_label_is_a_window_offset_error() {
        let labels = labels_of(&["2021-01-01 00:00:00", "2021-01-01 00:15:00", "2021-01-01 00:30:00"]);
        let path = write("window.cache", "unused");
        let window = Window::new(&path, "2021-01-01T00:07:00", 2, 900).expect("the start parses");
        let refusal = resolve(&labels, false, &window, &format!("The weather series of {path}")).expect_err("refused");
        remove(&path);
        assert_eq!(refusal.class_name, "WindowOffsetError");
        assert!(refusal.message.contains(&path), "{}", refusal.message);
        assert!(refusal.message.contains("2021-01-01 00:07:00"), "{}", refusal.message);
    }

    /// A window past the end of the profile and one on another grid are refused with the same class.
    #[test]
    fn an_uncovered_window_and_an_uneven_grid_are_window_offset_errors() {
        let labels = labels_of(&["2021-01-01 00:00:00", "2021-01-01 00:15:00", "2021-01-01 00:30:00"]);
        let too_long = Window::new("weather.cache", "2021-01-01T00:00:00", 4, 900).expect("parses");
        let other_grid = Window::new("weather.cache", "2021-01-01T00:00:00", 3, 600).expect("parses");
        for window in [&too_long, &other_grid] {
            let refusal = resolve(&labels, false, window, "The weather series of weather.cache").expect_err("refused");
            assert_eq!(refusal.class_name, "WindowOffsetError");
            assert!(refusal.message.contains("weather.cache"), "{}", refusal.message);
        }
    }

    /// A profile out of order cannot be searched, and a time-zone-aware start is refused.
    #[test]
    fn descending_labels_and_a_time_zone_are_window_offset_errors() {
        let labels = labels_of(&["2021-01-01 00:15:00", "2021-01-01 00:00:00"]);
        let window = Window::new("weather.cache", "2021-01-01T00:00:00", 1, 900).expect("parses");
        let refusal = resolve(&labels, false, &window, "The weather series of weather.cache").expect_err("refused");
        assert_eq!(refusal.class_name, "WindowOffsetError");
        assert!(refusal.message.contains("ascending"), "{}", refusal.message);

        let ascending = labels_of(&["2021-01-01 00:00:00"]);
        let aware = Window::new("weather.cache", "2021-01-01T00:00:00+01:00", 1, 900).expect("parses");
        assert!(aware.start_has_time_zone);
        let refusal = resolve(&ascending, false, &aware, "The weather series of weather.cache").expect_err("refused");
        assert_eq!(refusal.class_name, "WindowOffsetError");
        assert!(refusal.message.contains("time zone"), "{}", refusal.message);
    }

    /// `searchsorted` takes the first of equal labels, as a left insertion does.
    #[test]
    fn equal_labels_resolve_to_the_first_one() {
        let labels = labels_of(&["2021-01-01 00:00:00", "2021-01-01 00:00:00", "2021-01-01 00:15:00"]);
        let window = Window::new("weather.cache", "2021-01-01T00:00:00", 1, 900).expect("parses");
        assert_eq!(resolve(&labels, false, &window, "The weather series of weather.cache"), Ok(0));
    }

    /// A 365-day source laid onto a leap year explains the missing 31 December.
    #[test]
    fn a_leap_year_note_names_the_missing_date() {
        let labels = labels_of(&["2020-01-01 00:00:00", "2020-01-02 00:00:00"]);
        let note = leap_year_note(&labels, parse_time("2020-12-31").expect("parses").instant);
        assert!(note.contains("2020 is a leap year of 366 days"), "{note}");
        assert!(note.contains("31 December"), "{note}");
        assert_eq!(leap_year_note(&labels, parse_time("2021-12-31").expect("parses").instant), "");
    }

    /// A label with a fractional second and one with a UTC offset parse as pandas writes them.
    #[test]
    fn fractions_and_utc_offsets_are_parsed() {
        let with_fraction = parse_time("2021-01-01T00:00:00.123456").expect("parses");
        assert_eq!(with_fraction.instant.to_string(), "2021-01-01 00:00:00.123456");
        let with_offset = parse_time("2021-01-01 00:00:00+01:00").expect("parses");
        assert!(with_offset.has_time_zone);
        assert!(parse_time("2021-13-01").is_err());
        assert!(parse_time("2021-01-01 25:00:00").is_err());
    }

    /// Turn the labels a test names into the timestamps `resolve` searches.
    fn labels_of(texts: &[&str]) -> Vec<NaiveTimestamp> {
        texts.iter().map(|text| parse_time(text).expect("a label parses").instant).collect()
    }
}
