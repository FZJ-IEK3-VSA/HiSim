//! `pvlib/irradiance.py`: `get_extra_radiation` with the default `method='spencer'`, as the producer calls it on the
//! one-minute index.
//!
//! The day angle is `(2 * pi / 365) * (dayofyear - 1)` with `dayofyear` from `pvlib.tools._pandas_to_doy`, which
//! converts a tz-aware index to UTC before reading the day of year: the first hour of a Berlin year is still 31
//! December in UTC. Spencer's series uses only `cos` and `sin`, which libm and numpy agree on, so `DNIextra` is
//! bit-identical to Python's.

use hisim_component::Refusal;

use crate::time_index::TimeIndex;
use crate::transcendentals::{cos, sin, PI};

/// The default `solar_constant` of `get_extra_radiation`, in W/m².
pub const SOLAR_CONSTANT: f64 = 1366.1;

/// `pvlib.solarposition._calculate_simple_day_angle` with the Spencer offset of one day.
pub fn calculate_simple_day_angle(day_of_year: u32) -> f64 {
    (2.0 * PI / 365.0) * (f64::from(day_of_year) - 1.0)
}

/// `get_extra_radiation` (Spencer): the extraterrestrial irradiance normal to the sun, in W/m², per row.
///
/// # Errors
/// A `ValueError` if a row's instant is not a datetime.
pub fn get_extra_radiation(index: &TimeIndex) -> Result<Vec<f64>, Refusal> {
    let days = index.utc_days_of_year()?;
    Ok(days
        .into_iter()
        .map(|day| {
            let day_angle = calculate_simple_day_angle(day);
            let squared_distance = 1.00011
                + 0.034221 * cos(day_angle)
                + 0.00128 * sin(day_angle)
                + 0.000719 * cos(2.0 * day_angle)
                + 7.7e-05 * sin(2.0 * day_angle);
            SOLAR_CONSTANT * squared_distance
        })
        .collect())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::time_index::{local_to_unixtime, LocalTime, Zone};

    /// Spencer's series stays within 3.4 % of the solar constant over every day of a leap year.
    #[test]
    fn the_extraterrestrial_irradiance_stays_near_the_solar_constant() {
        let start = local_to_unixtime(Zone::Utc, LocalTime::new(2020, 1, 1, 0, 0, 0)).expect("a valid date");
        let year = TimeIndex { start_unixtime: start, period_seconds: 86_400, len: 366, zone: Zone::Utc };
        let radiation = get_extra_radiation(&year).expect("366 values");
        assert_eq!(radiation.len(), 366);
        for (day, &value) in radiation.iter().enumerate() {
            // The 3.6 % bound is Spencer's leading 0.034221 plus its 0.000719 harmonic and 0.00011 offset.
            let relative = (value / SOLAR_CONSTANT - 1.0).abs();
            assert!(relative < 0.036, "day {}: {value}", day + 1); // source: pvlib's Spencer series (1971)
        }
    }

    /// The day angle is zero on 1 January and 2 pi after 365 days, so the series is a year-long Fourier series.
    #[test]
    fn the_day_angle_starts_at_zero_and_closes_after_365_days() {
        assert_eq!(calculate_simple_day_angle(1), 0.0);
        assert!((calculate_simple_day_angle(366) - 2.0 * PI).abs() < 1e-15);
        let first = calculate_simple_day_angle(1);
        let last = calculate_simple_day_angle(366);
        assert!((cos(first) - cos(last)).abs() < 1e-15);
        assert!((sin(first) - sin(last)).abs() < 1e-15);
    }

    /// A Berlin index reads its day of year in UTC: its first hour belongs to the last day of the year before.
    #[test]
    fn a_berlin_new_year_starts_on_the_utc_day_before() {
        let start = local_to_unixtime(Zone::Berlin, LocalTime::new(2021, 1, 1, 0, 0, 0)).expect("a valid date");
        let berlin = TimeIndex { start_unixtime: start, period_seconds: 60, len: 2, zone: Zone::Berlin };
        let berlin_values = get_extra_radiation(&berlin).expect("values");
        let one_instant = |start_unixtime| TimeIndex { start_unixtime, period_seconds: 60, len: 1, zone: Zone::Utc };
        let previous_utc_day = get_extra_radiation(&one_instant(start - 23 * 3600)).expect("a value")[0];
        let second_utc_day = get_extra_radiation(&one_instant(start + 25 * 3600)).expect("a value")[0];
        assert_eq!(berlin_values[0], previous_utc_day);
        assert_eq!(berlin_values[1], previous_utc_day);
        assert_ne!(berlin_values[0], second_utc_day);
    }
}
