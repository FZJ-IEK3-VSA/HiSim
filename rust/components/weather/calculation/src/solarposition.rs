//! `pvlib/solarposition.py`: `get_solarposition` with the default `method='nrel_numpy'`, and the `spa_python`
//! wrapper that fixes the station's arguments.

use crate::spa::{self, SolarPositionArrays, SpaOptions};
use crate::time_index::TimeIndex;

/// `_datetime_to_unixtime`: a tz-aware `DatetimeIndex` as float64 Unix seconds (UTC) for the SPA.
pub fn datetime_to_unixtime(index: &TimeIndex) -> Vec<f64> {
    index.unixtimes()
}

/// `spa_python(time, latitude, longitude, altitude=0, pressure=101325, temperature=12, delta_t=67,
/// atmos_refract=0.5667, how='numpy')`: the six columns of the NREL SPA, indexed by `time`.
pub fn spa_python(index: &TimeIndex, latitude: f64, longitude: f64) -> SolarPositionArrays {
    let unixtime = datetime_to_unixtime(index);
    spa::solar_position(&unixtime, &SpaOptions::defaults(latitude, longitude))
}

/// `get_solarposition`: with neither altitude nor pressure supplied, pvlib takes 0 m and 101325 Pa and dispatches
/// to `spa_python` in numpy mode.
pub fn get_solarposition(index: &TimeIndex, latitude: f64, longitude: f64) -> SolarPositionArrays {
    spa_python(index, latitude, longitude)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::time_index::{local_to_unixtime, LocalTime, Zone};

    /// A one-minute index's Unix times are exactly sixty seconds apart and start at the index's first instant.
    #[test]
    fn the_unixtimes_are_the_indexs_instants() {
        let start = local_to_unixtime(Zone::Utc, LocalTime::new(2021, 1, 1, 0, 0, 0)).expect("a valid date");
        let index = TimeIndex { start_unixtime: start, period_seconds: 60, len: 3, zone: Zone::Utc };
        assert_eq!(datetime_to_unixtime(&index), [start as f64, (start + 60) as f64, (start + 120) as f64]);
    }

    /// The six columns obey the identities of a zenith and an elevation, with the azimuth in [0, 360).
    #[test]
    fn the_six_columns_obey_the_zenith_identities() {
        let start = local_to_unixtime(Zone::Utc, LocalTime::new(2021, 3, 20, 0, 0, 0)).expect("a valid date");
        let index = TimeIndex { start_unixtime: start, period_seconds: 3_600, len: 24, zone: Zone::Utc };
        let position = get_solarposition(&index, 50.77, 6.08);
        assert_eq!(position.elevation.len(), 24);
        for row in 0..24 {
            assert!((position.apparent_zenith[row] + position.apparent_elevation[row] - 90.0).abs() < 1e-12);
            assert!((position.zenith[row] + position.elevation[row] - 90.0).abs() < 1e-12);
            assert!((0.0..360.0).contains(&position.azimuth[row]));
            assert!(position.elevation[row] <= 90.0 && position.elevation[row] >= -90.0);
        }
    }
}
