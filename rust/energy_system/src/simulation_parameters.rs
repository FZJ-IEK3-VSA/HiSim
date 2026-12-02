//! `hisim/energy_system/executor.py` and `hisim/simulationparameters.py`: the run's parameters in a hand-over.
//!
//! `SimulationParametersReader.read` uses `yaml.safe_load`, turns ISO date strings into datetimes and gives every
//! other key to `SimulationParameters`, whose constructor derives the year, the number of timesteps and the defaults
//! of the keys a record leaves out. `simulation_parameters_of` writes the ten entries a whole component's hand-over
//! carries of that object, without the two that describe the machine rather than the run. The civil-date arithmetic
//! below is the Gregorian calendar Python's `datetime` uses; a hand-over's window is whole days of whole timesteps.

use hisim_component::Refusal;
use serde_json::{Map, Number, Value};

use crate::document::{self, ScalarVocabulary, YamlValue};
use crate::energy_system_errors::{refusal, EnergySystemErrorId, ENERGY_SYSTEM_FORMAT_ERROR};

/// `SimulationParameters.SECONDS_PER_DAY`: one whole day of a simulation window, in seconds.
const SECONDS_PER_DAY: i128 = 86_400;
/// Microseconds of one whole day, the unit `datetime.timedelta` uses internally.
pub(crate) const MICROS_PER_DAY: i128 = SECONDS_PER_DAY * 1_000_000;
/// `SimulationParameters.PART_LOAD_ABOVE_SECONDS_DEFAULT`: whole steps at and below 600 s.
const PART_LOAD_ABOVE_SECONDS_DEFAULT: f64 = 600.0;
/// `SimulationParameters.__init__`'s default country.
const DEFAULT_COUNTRY: &str = "DE";
/// Every parameter name `SimulationParameters.__init__` accepts; `SimulationParametersReader.build` adds `options`.
const PARAMETER_KEYS: &[&str] = &[
    "start_date",
    "end_date",
    "seconds_per_timestep",
    "country",
    "result_directory",
    "post_processing_options",
    "logging_level",
    "skip_finished_results",
    "surplus_control",
    "cache_dir_path",
    "multiple_buildings",
    "log_connections",
    "cache_directories",
    "weather_year",
    "part_load_above_seconds",
    "rust_twins",
];
/// The name of the parameters file in a refusal's location, as `SimulationParametersReader.read` writes it.
const PARAMETERS_ORIGIN: &str = "realized.simulation.yaml";

/// One civil date and time, with the microsecond and timezone parts `datetime.isoformat` writes.
///
/// `pub(crate)` so `parameters_format.rs` can name a run's horizon with the same Gregorian arithmetic as the reader.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct DateTime {
    /// The calendar year.
    pub(crate) year: i32,
    /// The month, from 1 to 12.
    pub(crate) month: u32,
    /// The day of the month.
    pub(crate) day: u32,
    /// The hour, from 0 to 23.
    pub(crate) hour: u32,
    /// The minute, from 0 to 59.
    pub(crate) minute: u32,
    /// The second, from 0 to 59.
    pub(crate) second: u32,
    /// The microsecond, from 0 to 999 999.
    pub(crate) microsecond: u32,
    /// The timezone offset in minutes, or `None` for a naive datetime.
    pub(crate) offset_minutes: Option<i32>,
}

impl DateTime {
    /// `datetime.datetime.fromisoformat` for the ISO dates and datetimes a parameters file writes.
    ///
    /// # Errors
    /// A `ValueError` refusal when the text is not an ISO date or datetime, or a part falls outside its range.
    pub(crate) fn parse(text: &str) -> Result<Self, Refusal> {
        let parsed = Self::parse_date(text).and_then(|(date, rest)| Self::parse_time(date, rest));
        match parsed {
            Some(datetime) if datetime.is_valid() => Ok(datetime),
            _ => Err(Refusal::value_error(format!("Invalid isoformat string: '{text}'"))),
        }
    }

    /// Parse the `YYYY-MM-DD` date part and return the untouched time part.
    fn parse_date(text: &str) -> Option<(Self, &str)> {
        let bytes = text.as_bytes();
        if bytes.len() < 10 || bytes[4] != b'-' || bytes[7] != b'-' {
            return None;
        }
        let date = Self {
            year: digits(bytes, 0, 4)? as i32,
            month: digits(bytes, 5, 2)?,
            day: digits(bytes, 8, 2)?,
            hour: 0,
            minute: 0,
            second: 0,
            microsecond: 0,
            offset_minutes: None,
        };
        Some((date, &text[10..]))
    }

    /// Parse an optional time, fraction and timezone after the date part.
    fn parse_time(mut date: Self, rest: &str) -> Option<Self> {
        if rest.is_empty() {
            return Some(date);
        }
        let time = rest
            .strip_prefix('T')
            .or_else(|| rest.strip_prefix('t'))
            .or_else(|| rest.strip_prefix(' '))
            .or_else(|| rest.strip_prefix('\t'))?;
        let (hour_text, after_hour) = time.split_once(':')?;
        if hour_text.is_empty() || hour_text.len() > 2 {
            return None;
        }
        date.hour = hour_text.parse().ok()?;
        let bytes = after_hour.as_bytes();
        date.minute = digits(bytes, 0, 2)?;
        let mut cursor = 2;
        if bytes.get(cursor) == Some(&b':') {
            date.second = digits(bytes, cursor + 1, 2)?;
            cursor += 3;
        }
        if bytes.get(cursor) == Some(&b'.') {
            let mut count = 0;
            while bytes.get(cursor + 1 + count).is_some_and(u8::is_ascii_digit) {
                count += 1;
            }
            if count == 0 {
                return None;
            }
            let mut micros = 0_u32;
            for position in 0..6 {
                micros *= 10;
                if position < count {
                    micros += u32::from(bytes[cursor + 1 + position] - b'0');
                }
            }
            date.microsecond = micros;
            cursor += 1 + count;
        }
        let time_cursor = hour_text.len() + 1 + cursor;
        let offset_text = time.get(time_cursor..)?.trim_start_matches([' ', '\t']);
        date.offset_minutes = Self::parse_offset(offset_text)?;
        Some(date)
    }

    /// Parse a trailing `Z`, `+HH[:MM]` or `-HH[:MM]` offset; the caller has consumed the time part.
    fn parse_offset(text: &str) -> Option<Option<i32>> {
        if text.is_empty() {
            return Some(None);
        }
        if text == "Z" {
            return Some(Some(0));
        }
        let (sign, body) = match text.as_bytes().first() {
            Some(b'+') => (1, &text[1..]),
            Some(b'-') => (-1, &text[1..]),
            _ => return None,
        };
        // `datetime.fromisoformat` accepts `+HH` with the minute part defaulting to zero.
        let (hours_text, minutes_text) = body.split_once(':').unwrap_or((body, "0"));
        if hours_text.is_empty() || hours_text.len() > 2 || minutes_text.len() != 2 && minutes_text != "0" {
            return None;
        }
        let hours: i32 = hours_text.parse().ok()?;
        let minutes: i32 = minutes_text.parse().ok()?;
        if hours > 23 || minutes > 59 {
            return None;
        }
        Some(Some(sign * (hours * 60 + minutes)))
    }

    /// Whether every part fits the Gregorian calendar and a day's clock.
    fn is_valid(self) -> bool {
        let valid_date =
            (1..=12).contains(&self.month) && self.day >= 1 && self.day <= days_in_month(self.year, self.month);
        let valid_time = self.hour < 24 && self.minute < 60 && self.second < 60 && self.microsecond < 1_000_000;
        valid_date && valid_time
    }

    /// `datetime.datetime.isoformat`: the date, `T`, the clock, microseconds when present, and the UTC offset.
    fn isoformat(self) -> String {
        let mut text = format!(
            "{:04}-{:02}-{:02}T{:02}:{:02}:{:02}",
            self.year, self.month, self.day, self.hour, self.minute, self.second
        );
        if self.microsecond != 0 {
            text.push_str(&format!(".{:06}", self.microsecond));
        }
        if let Some(offset) = self.offset_minutes {
            let sign = if offset < 0 { '-' } else { '+' };
            let magnitude = offset.abs();
            text.push_str(&format!("{sign}{:02}:{:02}", magnitude / 60, magnitude % 60));
        }
        text
    }

    /// Microseconds since the Unix epoch, with a timezone offset applied as `datetime` applies it.
    pub(crate) fn timestamp_micros(self) -> i128 {
        let days = i128::from(days_from_civil(self.year, self.month, self.day));
        let clock = i128::from(self.hour) * 3_600_000_000
            + i128::from(self.minute) * 60_000_000
            + i128::from(self.second) * 1_000_000
            + i128::from(self.microsecond);
        // A naive datetime has no offset; subtracting two naive datetimes never consults a timezone.
        let offset = i128::from(self.offset_minutes.unwrap_or(0)) * 60_000_000;
        days * MICROS_PER_DAY + clock - offset
    }
}

/// `SimulationParametersReader.read` and `simulation_parameters_of`: the ten run parameters as JSON.
///
/// # Errors
/// An `EnergySystemFormatError: EF-07` refusal for a non-mapping file, an unknown parameter, a missing or wrong-kind
/// value, or a window that is not whole days of whole timesteps; a `ValueError` refusal for a malformed ISO date.
pub fn read(parameters_text: &str) -> Result<Value, Refusal> {
    let parsed = document::parse_text(parameters_text, PARAMETERS_ORIGIN, ScalarVocabulary::Safe)?;
    let values = document::mapping(Some(&parsed), PARAMETERS_ORIGIN)?;
    check_keys(values)?;
    let start = date_of(values, "start_date")?;
    let end = date_of(values, "end_date")?;
    let (step, step_seconds) = step_length(values)?;
    let timesteps = window_timesteps(start, end, step_seconds)?;
    let country = country_of(values)?;
    let weather_year = weather_year_of(values)?;
    let part_load = part_load_of(values)?;
    let surplus_control = match document::get(values, "surplus_control") {
        Some(value) => truthy(value),
        None => true,
    };
    let multiple_buildings = match document::get(values, "multiple_buildings") {
        Some(value) => truthy(value),
        None => false,
    };
    let mut written = Map::new();
    written.insert(String::from("start_date"), Value::String(start.isoformat()));
    written.insert(String::from("end_date"), Value::String(end.isoformat()));
    written.insert(String::from("seconds_per_timestep"), Value::Number(Number::from(step)));
    written.insert(String::from("year"), Value::Number(Number::from(i64::from(start.year))));
    written.insert(String::from("timesteps"), Value::Number(Number::from(timesteps)));
    written.insert(String::from("country"), Value::String(country));
    written.insert(String::from("weather_year"), weather_year);
    written.insert(String::from("part_load_above_seconds"), float_value(part_load)?);
    written.insert(String::from("surplus_control"), Value::Bool(surplus_control));
    written.insert(String::from("multiple_buildings"), Value::Bool(multiple_buildings));
    Ok(Value::Object(written))
}

/// `SimulationParameters(**prepared)`: a key the constructor does not declare is `EF-07`.
fn check_keys(values: &[(String, YamlValue)]) -> Result<(), Refusal> {
    for (key, _) in values {
        if !PARAMETER_KEYS.contains(&key.as_str()) {
            return Err(parameter_error(format!("'{key}' is not a simulation parameter.")));
        }
    }
    Ok(())
}

/// `SimulationParametersReader.build`: a date is an ISO string or an unquoted YAML timestamp.
fn date_of(values: &[(String, YamlValue)], key: &str) -> Result<DateTime, Refusal> {
    match document::get(values, key) {
        Some(YamlValue::String(text) | YamlValue::Timestamp(text)) => DateTime::parse(text),
        _ => Err(parameter_error(format!("'{key}' must be an ISO date or datetime."))),
    }
}

/// `SimulationParameters.seconds_per_timestep`: a positive real number, handed over as `int(...)`.
fn step_length(values: &[(String, YamlValue)]) -> Result<(i64, f64), Refusal> {
    let seconds = match document::get(values, "seconds_per_timestep") {
        Some(YamlValue::Integer(value)) => *value as f64,
        Some(YamlValue::Real(value)) => *value,
        _ => return Err(parameter_error("seconds_per_timestep must be a positive number of seconds.")),
    };
    if !seconds.is_finite() || seconds <= 0.0 {
        return Err(parameter_error("seconds_per_timestep must be a positive, finite number of seconds."));
    }
    Ok((seconds.trunc() as i64, seconds))
}

/// `SimulationParameters.validated_window`: whole days, divided into whole timesteps that divide a day.
fn window_timesteps(start: DateTime, end: DateTime, step_seconds: f64) -> Result<i64, Refusal> {
    if start.hour != 0 || start.minute != 0 || start.second != 0 || start.microsecond != 0 {
        return Err(parameter_error("The simulation must start at midnight."));
    }
    let duration = end.timestamp_micros() - start.timestamp_micros();
    let step_micros = (step_seconds * 1_000_000.0).round() as i128;
    if duration < MICROS_PER_DAY || duration % MICROS_PER_DAY != 0 || step_micros <= 0 {
        return Err(parameter_error("The simulation must cover whole days of whole timesteps."));
    }
    if MICROS_PER_DAY % step_micros != 0 || duration % step_micros != 0 {
        return Err(parameter_error("The simulated duration is not whole timesteps that divide a day."));
    }
    i64::try_from(duration / step_micros)
        .map_err(|_| parameter_error("The number of timesteps does not fit a hand-over."))
}

/// `str(parameters.country)`, whose constructor defaults to `DE`.
fn country_of(values: &[(String, YamlValue)]) -> Result<String, Refusal> {
    match document::get(values, "country") {
        None | Some(YamlValue::Null) => Ok(String::from(DEFAULT_COUNTRY)),
        Some(YamlValue::String(text)) => Ok(text.clone()),
        Some(YamlValue::Integer(value)) => Ok(value.to_string()),
        Some(YamlValue::Bool(value)) => Ok(String::from(if *value { "True" } else { "False" })),
        Some(YamlValue::Real(value)) => Ok(format!("{value}")),
        Some(_) => Err(parameter_error("country must be a string.")),
    }
}

/// `SimulationParameters.validated_weather_year`: an optional year in the catalogue's range.
fn weather_year_of(values: &[(String, YamlValue)]) -> Result<Value, Refusal> {
    match document::get(values, "weather_year") {
        None | Some(YamlValue::Null) => Ok(Value::Null),
        Some(YamlValue::Integer(year)) if (1900..=2100).contains(year) => Ok(Value::Number(Number::from(*year))),
        _ => Err(parameter_error("weather_year must be a year from 1900 to 2100.")),
    }
}

/// `SimulationParameters.validated_part_load_above_seconds`: a finite, non-negative float or its default.
fn part_load_of(values: &[(String, YamlValue)]) -> Result<f64, Refusal> {
    let seconds = match document::get(values, "part_load_above_seconds") {
        None | Some(YamlValue::Null) => PART_LOAD_ABOVE_SECONDS_DEFAULT,
        Some(YamlValue::Integer(value)) => *value as f64,
        Some(YamlValue::Real(value)) => *value,
        _ => return Err(parameter_error("part_load_above_seconds must be a number of seconds.")),
    };
    if !seconds.is_finite() || seconds < 0.0 {
        return Err(parameter_error("part_load_above_seconds must be a finite number >= 0."));
    }
    Ok(seconds)
}

/// `bool(value)` as `simulation_parameters_of` applies it to the two switches.
fn truthy(value: &YamlValue) -> bool {
    match value {
        YamlValue::Null => false,
        YamlValue::Bool(flag) => *flag,
        YamlValue::Integer(number) => *number != 0,
        YamlValue::Real(number) => *number != 0.0,
        YamlValue::String(text) | YamlValue::Timestamp(text) => !text.is_empty(),
        YamlValue::Sequence(items) => !items.is_empty(),
        YamlValue::Mapping(entries) => !entries.is_empty(),
    }
}

/// A JSON float, refusing the infinities and NaNs `serde_json` cannot carry.
fn float_value(value: f64) -> Result<Value, Refusal> {
    Number::from_f64(value)
        .map(Value::Number)
        .ok_or_else(|| parameter_error("a simulation parameter has no finite JSON representation."))
}

/// `EnergySystemFormatError: EF-07` at the parameters file, as `SimulationParametersReader.build` wraps a TypeError.
fn parameter_error(problem: impl Into<String>) -> Refusal {
    refusal(
        ENERGY_SYSTEM_FORMAT_ERROR,
        EnergySystemErrorId::MALFORMED_BLOCK,
        PARAMETERS_ORIGIN,
        format!("the simulation parameters could not be built: {}.", problem.into()),
    )
}

/// Read a fixed-width run of ASCII decimal digits.
fn digits(bytes: &[u8], start: usize, length: usize) -> Option<u32> {
    let end = start.checked_add(length)?;
    let part = bytes.get(start..end)?;
    let mut value = 0_u32;
    for byte in part {
        if !byte.is_ascii_digit() {
            return None;
        }
        value = value * 10 + u32::from(*byte - b'0');
    }
    Some(value)
}

/// The number of days in one Gregorian month, with leap years as `datetime` counts them.
fn days_in_month(year: i32, month: u32) -> u32 {
    match month {
        1 | 3 | 5 | 7 | 8 | 10 | 12 => 31,
        4 | 6 | 9 | 11 => 30,
        2 if year % 4 == 0 && (year % 100 != 0 || year % 400 == 0) => 29,
        2 => 28,
        _ => 0,
    }
}

/// Days since 1970-01-01 of a proleptic Gregorian date, without a calendar crate.
fn days_from_civil(year: i32, month: u32, day: u32) -> i64 {
    let shifted = i64::from(year) - i64::from(month <= 2);
    let era = if shifted >= 0 { shifted } else { shifted - 399 } / 400;
    let year_of_era = shifted - era * 400;
    let shifted_month = i64::from(month) + if month > 2 { -3 } else { 9 };
    let day_of_year = (153 * shifted_month + 2) / 5 + i64::from(day) - 1;
    let day_of_era = year_of_era * 365 + year_of_era / 4 - year_of_era / 100 + day_of_year;
    era * 146_097 + day_of_era - 719_468
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A whole non-leap year at four steps an hour has the number of timesteps its days and step length give.
    #[test]
    fn a_whole_year_has_days_times_steps_per_day() {
        let parameters =
            "start_date: \"2021-01-01T00:00:00\"\nend_date: \"2022-01-01T00:00:00\"\nseconds_per_timestep: 900\n";
        let handover = read(parameters).expect("parameters");
        assert_eq!(handover.get("timesteps"), Some(&Value::Number(Number::from(365 * 24 * 4))));
        assert_eq!(handover.get("year"), Some(&Value::Number(Number::from(2021))));
        assert_eq!(handover.get("country"), Some(&Value::String(String::from("DE"))));
        assert_eq!(handover.get("weather_year"), Some(&Value::Null));
        assert_eq!(
            handover.get("part_load_above_seconds"),
            Some(&Value::Number(Number::from_f64(600.0).expect("a finite float")))
        );
        assert_eq!(handover.get("surplus_control"), Some(&Value::Bool(true)));
        assert_eq!(handover.get("multiple_buildings"), Some(&Value::Bool(false)));
    }

    /// A leap year has one more day, and the parameter file's `yes`/`no` are PyYAML booleans, not record strings.
    #[test]
    fn a_leap_year_and_safe_booleans_reach_the_handover() {
        let parameters = "start_date: \"2020-01-01T00:00:00\"\nend_date: \"2021-01-01T00:00:00\"\nseconds_per_timestep: 60\nmultiple_buildings: yes\nsurplus_control: no\npart_load_above_seconds: 900\nweather_year: 2015\n";
        let handover = read(parameters).expect("parameters");
        assert_eq!(handover.get("timesteps"), Some(&Value::Number(Number::from(366 * 24 * 60))));
        assert_eq!(handover.get("multiple_buildings"), Some(&Value::Bool(true)));
        assert_eq!(handover.get("surplus_control"), Some(&Value::Bool(false)));
        assert_eq!(handover.get("weather_year"), Some(&Value::Number(Number::from(2015))));
        assert_eq!(
            handover.get("part_load_above_seconds"),
            Some(&Value::Number(Number::from_f64(900.0).expect("a finite float")))
        );
    }

    /// An invalid ISO date is a `ValueError`, and a step that does not divide a day is `EF-07`.
    #[test]
    fn a_bad_date_and_a_bad_window_are_refused() {
        let bad_date =
            "start_date: \"2021-02-30T00:00:00\"\nend_date: \"2022-01-01T00:00:00\"\nseconds_per_timestep: 900\n";
        assert_eq!(read(bad_date).expect_err("an invalid date").class_name, "ValueError");
        let bad_step =
            "start_date: \"2021-01-01T00:00:00\"\nend_date: \"2022-01-01T00:00:00\"\nseconds_per_timestep: 7000\n";
        let error = read(bad_step).expect_err("an indivisible day");
        assert_eq!(error.class_name, ENERGY_SYSTEM_FORMAT_ERROR);
        assert!(error.message.starts_with("EF-07 at realized.simulation.yaml"), "{}", error.message);
    }

    /// A UTC offset shifts a datetime to the same instant as the clock written without it.
    #[test]
    fn an_iso_offset_and_fraction_keep_the_same_instant() {
        let shifted = DateTime::parse("2021-01-01T02:00:00.5+02:00").expect("an offset datetime");
        let utc = DateTime::parse("2021-01-01T00:00:00.500000+00:00").expect("a UTC datetime");
        assert_eq!(shifted.timestamp_micros(), utc.timestamp_micros());
        assert_eq!(shifted.isoformat(), "2021-01-01T02:00:00.500000+02:00");
    }

    /// An unquoted YAML timestamp reaches `SimulationParameters` as a datetime, not as an ISO string.
    #[test]
    fn an_unquoted_yaml_timestamp_gives_the_same_window() {
        let parameters = "start_date: 2021-01-01T00:00:00\nend_date: 2022-01-01T00:00:00\nseconds_per_timestep: 900\n";
        let handover = read(parameters).expect("parameters");
        assert_eq!(handover.get("start_date"), Some(&Value::String(String::from("2021-01-01T00:00:00"))));
        assert_eq!(handover.get("timesteps"), Some(&Value::Number(Number::from(365 * 24 * 4))));
    }
}
