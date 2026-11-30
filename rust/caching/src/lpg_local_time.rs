//! `hisim/components/lpg_local_time.py`: the LoadProfileGenerator's wall-clock minutes on standard time.
//!
//! The generator labels a year's minutes on the Berlin wall clock, without daylight-saving switches. A row of
//! the spring hour the clock skips names no instant and is dropped; a row of the autumn hour the clock passes
//! twice names two instants and is read twice. Every instant is then labelled in standard time (UTC + 1 h),
//! and the run's window is looked up among those labels by `WindowOffset.resolve`. Europe/Berlin follows the
//! EU rule from 1996: summer time from the last Sunday of March at 01:00 UTC to the last Sunday of October
//! at 01:00 UTC. The harness uses 2019 to 2021; a year before 1996 is refused, naming it.

use hisim_component::Refusal;

use crate::window_offset::{parse_time, resolve, NaiveTimestamp, Window};

/// `LpgLocalTime.SECONDS_PER_MINUTE`: the resolution of a LoadProfileGenerator profile, in s.
pub(crate) const SECONDS_PER_MINUTE: i64 = 60;
/// The standard-time offset of Europe/Berlin, in s: UTC + 1 h all year on the run's clock.
const STANDARD_OFFSET_SECONDS: i128 = 3_600;
/// The summer-time offset of Europe/Berlin, in s: UTC + 2 h.
const SUMMER_OFFSET_SECONDS: i128 = 7_200;
/// The seconds of one hour, the length of both daylight-saving switches on the wall clock.
const SECONDS_PER_HOUR: i128 = 3_600;
/// The first year of the EU's common daylight-saving rule in Europe/Berlin.
const EU_RULE_FIRST_YEAR: i128 = 1996;
/// The last year a Python `datetime.datetime` can hold.
const LAST_SUPPORTED_YEAR: i128 = 9999;
/// March, the month of the spring switch, from 1.
const MARCH: i128 = 3;
/// October, the month of the autumn switch, from 1.
const OCTOBER: i128 = 10;
/// The wall-clock hour of the spring's missing and the autumn's repeated hour, from 0.
const SWITCH_WALL_HOUR: i128 = 2;
/// March and October both end on this day of the month.
const LAST_DAY_OF_LONG_MONTH: i128 = 31;
/// 1970-01-01 was a Thursday, weekday 3 when Monday is 0; it turns a day count into a weekday.
const WEEKDAY_OFFSET: i128 = 3;
/// The days of one week.
const DAYS_PER_WEEK: i128 = 7;
/// The Python exception class of `WindowOffset.resolve` and of an uncovered window here.
const WINDOW_OFFSET_ERROR: &str = "WindowOffsetError";

/// What a wall-clock label names in Europe/Berlin under the EU rule.
#[derive(Debug, Clone, Copy)]
enum DstState {
    /// Standard time, UTC + 1 h.
    Winter,
    /// Summer time, UTC + 2 h.
    Summer,
    /// The autumn hour: one summer-time and one winter-time instant.
    Ambiguous,
    /// The spring hour: no instant at all, so `tz_localize` gives NaT.
    Nonexistent,
}

/// The four wall-clock boundaries of one year's daylight-saving switches.
#[derive(Debug, Clone, Copy)]
struct YearTransitions {
    /// First label of the missing spring hour, 02:00 on the last Sunday of March.
    spring_start: NaiveTimestamp,
    /// First label after the spring switch, 03:00 summer time.
    summer_start: NaiveTimestamp,
    /// First label of the repeated autumn hour, 02:00 on the last Sunday of October.
    autumn_start: NaiveTimestamp,
    /// First label after the autumn switch, 03:00 standard time.
    autumn_end: NaiveTimestamp,
}

impl YearTransitions {
    /// The EU rule's wall-clock boundaries of one year.
    ///
    /// # Errors
    /// A `ValueError` naming the year when pandas' datetime cannot hold one of its boundaries.
    fn of_year(year: i128) -> Result<Self, Refusal> {
        let march_sunday = last_sunday(year, MARCH)?;
        let october_sunday = last_sunday(year, OCTOBER)?;
        let spring_start = from_wall_clock(year, MARCH, march_sunday)?;
        let autumn_start = from_wall_clock(year, OCTOBER, october_sunday)?;
        Ok(Self {
            spring_start,
            summer_start: shifted(spring_start, SECONDS_PER_HOUR, "the spring switch")?,
            autumn_start,
            autumn_end: shifted(autumn_start, SECONDS_PER_HOUR, "the autumn switch")?,
        })
    }
}

/// `LpgLocalTime.first_label_in_year`: a profile's `StartTime` laid onto the run's year.
///
/// # Errors
/// A `ValueError` for an unreadable or time-zone-aware start, a year before the EU rule, or a date
/// `datetime.replace(year=...)` cannot hold, such as 29 February in a year that is not a leap year.
pub(crate) fn first_label_in_year(start_time: &str, year: i128) -> Result<NaiveTimestamp, Refusal> {
    let parsed = parse_time(start_time).map_err(|reason| {
        Refusal::value_error(format!(
            "The LoadProfileGenerator profile's start_time {start_time:?} cannot be read as a datetime: {reason}."
        ))
    })?;
    if parsed.has_time_zone {
        return Err(Refusal::value_error(format!(
            "The LoadProfileGenerator profile's start_time {start_time:?} carries a time zone; its rows are wall-clock labels without one."
        )));
    }
    if year < EU_RULE_FIRST_YEAR {
        return Err(Refusal::value_error(format!(
            "The Europe/Berlin daylight-saving rule is known only from {EU_RULE_FIRST_YEAR}; the run's year {year} is before it."
        )));
    }
    parsed.instant.with_year(year).map_err(|reason| {
        Refusal::value_error(format!(
            "The LoadProfileGenerator profile's start_time {start_time:?} cannot be laid onto {year}: {reason}."
        ))
    })
}

/// `LpgLocalTime.standard_time_rows`: which profile row each standard-time minute reads, and its label.
///
/// The rows are labelled from `first_label` in steps of a minute. The first pass takes every existing row
/// at its summer-time interpretation, as `tz_localize(ambiguous=True)` does; the autumn hour's winter-time
/// interpretation is appended, as `tz_localize(ambiguous=False)` gives it. A stable sort by instant puts
/// the repeated hour between its summer reading and the next wall-clock hour, and labels every instant in
/// standard time. The spring's nonexistent rows appear in neither part.
///
/// # Errors
/// A `ValueError` naming a year before 1996 or beyond Python's datetime range, or a window so long that
/// its minute arithmetic overflows.
pub(crate) fn standard_time_rows(
    first_label: NaiveTimestamp,
    number_of_rows: usize,
) -> Result<(Vec<usize>, Vec<NaiveTimestamp>), Refusal> {
    if number_of_rows == 0 {
        return Ok((Vec::new(), Vec::new()));
    }
    let last_minute = i128::try_from(number_of_rows - 1)
        .map_err(|_| Refusal::value_error("The profile has more rows than a Python datetime can label."))?;
    let last_seconds = last_minute
        .checked_mul(i128::from(SECONDS_PER_MINUTE))
        .ok_or_else(|| Refusal::value_error("The profile's last minute is too far from its first."))?;
    let last_label = shifted(first_label, last_seconds, "the profile's last minute")?;
    let transitions = transitions_for(first_label.year(), last_label.year())?;
    let entries = standard_time_entries(first_label, number_of_rows, &transitions)?;
    let mut positions = Vec::with_capacity(entries.len());
    let mut labels = Vec::with_capacity(entries.len());
    for (instant, row) in entries {
        positions.push(row);
        labels.push(shifted(instant, STANDARD_OFFSET_SECONDS, "a standard-time label")?);
    }
    Ok((positions, labels))
}

/// `LpgLocalTime.window_in_standard_time`: the profile rows of the run's standard-time window.
///
/// Python returns `minute_values.iloc[window_positions].reset_index(drop=True)`; returning the positions
/// keeps this clock module independent of the five columns, which the caller cuts by the same rows.
///
/// # Errors
/// A `WindowOffsetError` when [`resolve`] cannot find the window among the standard-time labels, or
/// when the window's positions are not all in the profile.
pub(crate) fn window_in_standard_time(
    number_of_rows: usize,
    first_label: NaiveTimestamp,
    window: &Window,
    window_minutes: usize,
    source: &str,
) -> Result<Vec<usize>, Refusal> {
    if window.timesteps != window_minutes || window.seconds_per_timestep != SECONDS_PER_MINUTE {
        return Err(window_offset_error(format!(
            "{source} asks for {window_minutes} minutes on a window of {} timesteps at {} s.",
            window.timesteps, window.seconds_per_timestep
        )));
    }
    let (positions, labels) = standard_time_rows(first_label, number_of_rows)?;
    let offset = resolve(&labels, false, window, source)?;
    let end = offset.checked_add(window_minutes).ok_or_else(|| {
        window_offset_error(format!(
            "{source} asks for a window of {window_minutes} minutes that ends past the profile."
        ))
    })?;
    positions.get(offset..end).map(<[usize]>::to_vec).ok_or_else(|| {
        window_offset_error(format!(
            "{source} ends before the run does: the profile has {} standard-time minutes.",
            positions.len()
        ))
    })
}

/// Build the instants of all rows, in `np.argsort(..., kind="stable")`'s order.
///
/// The first segment holds every existing row in profile order and the second the autumn hour's
/// winter-time readings, as `np.concatenate` and `DatetimeIndex.append` give them.
fn standard_time_entries(
    first_label: NaiveTimestamp,
    number_of_rows: usize,
    transitions: &[YearTransitions],
) -> Result<Vec<(NaiveTimestamp, usize)>, Refusal> {
    let mut entries = Vec::with_capacity(number_of_rows);
    let mut repeated = Vec::new();
    for row in 0..number_of_rows {
        let minute =
            i128::try_from(row).map_err(|_| Refusal::value_error("A profile row is too far from the first one."))?;
        let seconds = minute
            .checked_mul(i128::from(SECONDS_PER_MINUTE))
            .ok_or_else(|| Refusal::value_error("A profile row is too far from the first one."))?;
        let wall_clock = shifted(first_label, seconds, "a wall-clock minute")?;
        let (summer_instant, winter_instant) = instants_of(wall_clock, dst_state(wall_clock, transitions))?;
        if let Some(instant) = summer_instant {
            entries.push((instant, row));
        }
        if let Some(instant) = winter_instant {
            repeated.push((instant, row));
        }
    }
    entries.extend(repeated);
    entries.sort_by_key(|(instant, _)| *instant);
    Ok(entries)
}

/// The summer-time and, in the autumn hour, winter-time instant of one wall-clock label.
///
/// A nonexistent spring label has no instant in either reading, so it is left out of both parts.
fn instants_of(
    wall_clock: NaiveTimestamp,
    state: DstState,
) -> Result<(Option<NaiveTimestamp>, Option<NaiveTimestamp>), Refusal> {
    match state {
        DstState::Winter => Ok((Some(shifted(wall_clock, -STANDARD_OFFSET_SECONDS, "a winter-time instant")?), None)),
        DstState::Summer => Ok((Some(shifted(wall_clock, -SUMMER_OFFSET_SECONDS, "a summer-time instant")?), None)),
        DstState::Ambiguous => Ok((
            Some(shifted(wall_clock, -SUMMER_OFFSET_SECONDS, "an autumn hour's summer instant")?),
            Some(shifted(wall_clock, -STANDARD_OFFSET_SECONDS, "an autumn hour's winter instant")?),
        )),
        DstState::Nonexistent => Ok((None, None)),
    }
}

/// `tz_localize`'s four cases for one wall-clock label, from the year's switch boundaries.
fn dst_state(wall_clock: NaiveTimestamp, transitions: &[YearTransitions]) -> DstState {
    for year in transitions {
        if wall_clock < year.spring_start {
            return DstState::Winter;
        }
        if wall_clock < year.summer_start {
            return DstState::Nonexistent;
        }
        if wall_clock < year.autumn_start {
            return DstState::Summer;
        }
        if wall_clock < year.autumn_end {
            return DstState::Ambiguous;
        }
    }
    DstState::Winter
}

/// The switch boundaries of every year the profile's wall-clock labels can reach.
fn transitions_for(first_year: i128, last_year: i128) -> Result<Vec<YearTransitions>, Refusal> {
    if first_year < EU_RULE_FIRST_YEAR {
        return Err(Refusal::value_error(format!(
            "The Europe/Berlin daylight-saving rule is known only from {EU_RULE_FIRST_YEAR}; the profile starts in {first_year}."
        )));
    }
    if last_year > LAST_SUPPORTED_YEAR {
        return Err(Refusal::value_error(format!(
            "The profile ends in {last_year}, past the last year {LAST_SUPPORTED_YEAR} a Python datetime can hold."
        )));
    }
    let start = (first_year - 1).max(EU_RULE_FIRST_YEAR);
    let end = (last_year + 1).min(LAST_SUPPORTED_YEAR);
    (start..=end).map(YearTransitions::of_year).collect()
}

/// The day of the last Sunday of March or October, under the proleptic Gregorian calendar.
fn last_sunday(year: i128, month: i128) -> Result<i128, Refusal> {
    let month_end = from_wall_clock(year, month, LAST_DAY_OF_LONG_MONTH)?;
    let weekday = (month_end.days_since_epoch() + WEEKDAY_OFFSET).rem_euclid(DAYS_PER_WEEK);
    Ok(LAST_DAY_OF_LONG_MONTH - (weekday + 1).rem_euclid(DAYS_PER_WEEK))
}

/// One wall-clock label of a switch day, at the hour the generator's rows name.
fn from_wall_clock(year: i128, month: i128, day: i128) -> Result<NaiveTimestamp, Refusal> {
    NaiveTimestamp::from_calendar(year, month, day, SWITCH_WALL_HOUR, 0).map_err(|reason| {
        Refusal::value_error(format!("The Europe/Berlin switch of {year} cannot be labelled: {reason}."))
    })
}

/// `label + seconds`, refusing an overflow instead of panicking.
fn shifted(label: NaiveTimestamp, seconds: i128, what: &str) -> Result<NaiveTimestamp, Refusal> {
    label.plus_seconds(seconds).ok_or_else(|| Refusal::value_error(format!("{what} is outside the datetime range.")))
}

/// A window refusal with Python's `WindowOffsetError` class.
fn window_offset_error(message: String) -> Refusal {
    Refusal::new(WINDOW_OFFSET_ERROR, message)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The autumn hour's 60 rows appear twice, between the summer reading and the next wall-clock hour.
    #[test]
    fn the_autumn_hours_rows_are_repeated_in_standard_time() {
        let first = parse_time("2021-10-31T01:58:00").expect("the wall clock parses").instant;
        let (positions, labels) = standard_time_rows(first, 65).expect("the autumn hour resolves");
        let expected: Vec<usize> = (0..=61).chain(2..=61).chain(62..=64).collect();
        assert_eq!(positions, expected);
        assert_eq!(labels.len(), 125);
        let first_label = parse_time("2021-10-31T00:58:00").expect("the standard clock parses").instant;
        for (minute, label) in labels.iter().enumerate() {
            let expected =
                first_label.plus_seconds(i128::try_from(minute).expect("a small row") * 60).expect("a label");
            assert_eq!(*label, expected, "standard-time minute {minute}");
        }
    }

    /// The spring hour's 60 rows are dropped and the labels stay one even minute grid.
    #[test]
    fn the_spring_hours_rows_are_dropped_without_a_gap() {
        let first = parse_time("2021-03-28T01:58:00").expect("the wall clock parses").instant;
        let (positions, labels) = standard_time_rows(first, 65).expect("the spring hour resolves");
        assert_eq!(positions, vec![0, 1, 62, 63, 64]);
        let texts: Vec<String> = labels.iter().map(ToString::to_string).collect();
        assert_eq!(
            texts,
            vec![
                "2021-03-28 01:58:00",
                "2021-03-28 01:59:00",
                "2021-03-28 02:00:00",
                "2021-03-28 02:01:00",
                "2021-03-28 02:02:00",
            ]
        );
    }

    /// A summer wall-clock label is one hour earlier on the run's standard-time clock.
    #[test]
    fn a_summer_wall_clock_label_is_an_hour_earlier_in_standard_time() {
        let first = parse_time("2021-07-01T00:00:00").expect("the wall clock parses").instant;
        let (positions, labels) = standard_time_rows(first, 3).expect("a summer minute resolves");
        assert_eq!(positions, vec![0, 1, 2]);
        assert_eq!(labels[0].to_string(), "2021-06-30 23:00:00");
        assert_eq!(labels[2].to_string(), "2021-06-30 23:02:00");
    }

    /// A year before the EU rule is refused by name, and a leap day cannot be laid onto a common year.
    #[test]
    fn an_unsupported_year_and_an_impossible_replacement_are_value_errors() {
        let refusal = first_label_in_year("2021-01-01T00:00:00", 1995).expect_err("1995 predates the EU rule");
        assert_eq!(refusal.class_name, "ValueError");
        assert!(refusal.message.contains("1995"), "{}", refusal.message);
        let refusal = first_label_in_year("2020-02-29T00:00:00", 2021).expect_err("2021 has no leap day");
        assert_eq!(refusal.class_name, "ValueError");
        let old_label = parse_time("1995-01-01T00:00:00").expect("the wall clock parses").instant;
        let refusal = standard_time_rows(old_label, 1).expect_err("1995 predates the EU rule");
        assert_eq!(refusal.class_name, "ValueError");
        assert!(refusal.message.contains("1995"), "{}", refusal.message);
    }
}
