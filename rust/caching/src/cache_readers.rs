//! `tests/rust_references/cache_readers.py`: the three prepared series, read from their cache files alone.
//!
//! The weather's file holds a whole source year and its twelve columns, indexed by naive
//! standard-time labels; `Weather.read_series` takes the columns, `WindowOffset.resolve` finds the
//! run's window among the labels and `Weather.run_window_of` cuts the series down to it. The PV
//! system's file holds three ratios, one row per timestep of the run, and the building's one column
//! of solar gains, W per timestep, with no length check. The keys of the returned maps are the
//! components' attribute names, as the reference module's are.

use std::collections::BTreeMap;

use hisim_component::Refusal;

use crate::csv::read_csv;
use crate::window_offset::{resolve, Window};

/// `Weather.LIST_ATTRIBUTE_PER_COLUMN`: each column of the produced frame and the attribute it fills.
const LIST_ATTRIBUTE_PER_COLUMN: [(&str, &str); 12] = [
    ("DNI", "dni_list"),
    ("DHI", "dhi_list"),
    ("GHI", "ghi_list"),
    ("t_out", "temperature_list"),
    ("altitude", "altitude_list"),
    ("azimuth", "azimuth_list"),
    ("apparent_zenith", "apparent_zenith_list"),
    ("Wspd", "wind_speed_list"),
    ("Pressure", "pressure_list"),
    ("DNIextra", "dniextra_list"),
    ("t_out_daily_average", "daily_average_outside_temperature_list_in_celsius"),
    ("relative_humidity_in_percent", "relative_humidity_list_in_percent"),
];
/// `ProducedFrame.INDEX_NAME`: the weather frame's index, its first column in the cache file.
const INDEX_NAME: &str = "standard_time";
/// `PvSeriesColumn.AC_POWER_RATIO`.
const AC_POWER_RATIO: &str = "output_power";
/// `PvSeriesColumn.DC_POWER_RATIO`.
const DC_POWER_RATIO: &str = "dc_power_ratio";
/// `PvSeriesColumn.SOLAR_POWER_ON_MODULES_RATIO`.
const SOLAR_POWER_ON_MODULES_RATIO: &str = "solar_power_on_modules_ratio";
/// `building.solar_gains.SERIES_COLUMN`.
const SERIES_COLUMN: &str = "solar_gain_through_windows";

/// The weather's twelve series over the run's window, by the component's attribute names.
///
/// The pressure stays in hPa as the file holds it: the component's step multiplies it by 100, not
/// the reader. `window_start` is Python's `datetime.isoformat()` of `SimulationParameters.start_date`.
///
/// # Errors
/// A `KeyError` naming a column the file lacks; a `ValueError` naming a field that is not a number
/// or a label, or a window start that is not a date and time; a `WindowOffsetError` when the file's
/// labels do not cover the window on an even grid.
pub fn weather_series(
    path: &str,
    window_start: &str,
    timesteps: usize,
    seconds_per_timestep: i64,
) -> Result<BTreeMap<String, Vec<f64>>, Refusal> {
    let columns: Vec<&'static str> = LIST_ATTRIBUTE_PER_COLUMN.iter().map(|(column, _)| *column).collect();
    let frame = read_csv(path, &columns, Some(INDEX_NAME))?;
    let window = Window::new(path, window_start, timesteps, seconds_per_timestep)?;
    let source = format!("The weather series of {path}");
    let offset = resolve(&frame.labels, frame.labels_have_time_zone, &window, &source)?;
    let mut series = BTreeMap::new();
    for ((_, attribute), values) in LIST_ATTRIBUTE_PER_COLUMN.iter().zip(frame.values) {
        series.insert((*attribute).to_string(), run_window_of(values, offset, timesteps));
    }
    Ok(series)
}

/// The PV system's three power ratios per timestep, by the component's attribute names.
///
/// # Errors
/// A `KeyError` naming a column the file lacks; a `ValueError` naming both lengths when the file
/// does not hold one row per timestep of the run; a `ValueError` naming a field that is not a number.
pub fn pv_series(path: &str, timesteps: usize) -> Result<BTreeMap<String, Vec<f64>>, Refusal> {
    let columns = [AC_POWER_RATIO, DC_POWER_RATIO, SOLAR_POWER_ON_MODULES_RATIO];
    let frame = read_csv(path, &columns, None)?;
    let attributes = [
        "ac_power_ratios_for_all_timesteps_output",
        "dc_power_ratios_for_all_timesteps",
        "solar_power_ratios_for_all_timesteps",
    ];
    let mut series = BTreeMap::new();
    for (attribute, values) in attributes.iter().zip(frame.values) {
        if values.len() != timesteps {
            return Err(Refusal::value_error(format!(
                "The PV series from {path} holds {} values of {attribute}, but the run has {timesteps} timesteps.",
                values.len()
            )));
        }
        series.insert((*attribute).to_string(), values);
    }
    Ok(series)
}

/// The building's solar gains through its windows per timestep, in W.
///
/// As `Building.fetch_solar_heat_gains_through_windows` on a cache hit, this reader does not check
/// the number of rows against the run's timesteps.
///
/// # Errors
/// A `KeyError` naming the column when the file lacks it; a `ValueError` naming a field that is not
/// a number.
pub fn solar_gains(path: &str) -> Result<Vec<f64>, Refusal> {
    let columns = [SERIES_COLUMN];
    let mut frame = read_csv(path, &columns, None)?;
    frame.values.pop().ok_or_else(|| {
        Refusal::new("KeyError", format!("The solar gains from {path} have no column {SERIES_COLUMN:?}."))
    })
}

/// `Weather.run_window_of`: the whole list when the offset is 0 and it is not longer than the window,
/// otherwise `timesteps` values from the offset.
fn run_window_of(mut values: Vec<f64>, offset: usize, timesteps: usize) -> Vec<f64> {
    if offset == 0 && values.len() <= timesteps {
        return values;
    }
    let start = offset.min(values.len());
    values.drain(..start);
    values.truncate(timesteps);
    values
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::test_files::{remove, write};

    /// A PV file of another length than the run is a `ValueError` naming both lengths.
    #[test]
    fn a_pv_file_of_another_length_is_a_value_error_naming_both_lengths() {
        let path = write(
            "pv_length.cache",
            "output_power,dc_power_ratio,solar_power_on_modules_ratio\n1.0,2.0,3.0\n4.0,5.0,6.0\n",
        );
        let refusal = pv_series(&path, 3).expect_err("the length differs");
        remove(&path);
        assert_eq!(refusal.class_name, "ValueError");
        assert!(refusal.message.contains('2'), "{}", refusal.message);
        assert!(refusal.message.contains('3'), "{}", refusal.message);
        assert!(refusal.message.contains(&path), "{}", refusal.message);
    }

    /// A PV file without its first column is a `KeyError` naming it.
    #[test]
    fn a_pv_file_without_its_column_is_a_key_error_naming_it() {
        let path = write("pv_missing.cache", "something_else\n1.0\n");
        let refusal = pv_series(&path, 1).expect_err("the column is missing");
        remove(&path);
        assert_eq!(refusal.class_name, "KeyError");
        assert!(refusal.message.contains("output_power"), "{}", refusal.message);
    }

    /// The solar gains have no length check, whatever the run's number of timesteps.
    #[test]
    fn solar_gains_return_as_many_values_as_the_file_holds() {
        let path = write("gains.cache", "solar_gain_through_windows\n1.5\n\"\"\n-0.0\n");
        let gains = solar_gains(&path).expect("the file reads");
        remove(&path);
        assert_eq!(gains.len(), 3);
        assert_eq!(gains[1].to_bits(), f64::NAN.to_bits());
        assert_eq!(gains[2].to_bits(), (-0.0f64).to_bits());
    }

    /// A weather file whose midnight labels are written as dates alone still resolves the window.
    #[test]
    fn a_weather_file_with_date_only_midnight_labels_reads_the_window() {
        let mut text = String::from("standard_time");
        for column in LIST_ATTRIBUTE_PER_COLUMN.iter().map(|(column, _)| *column) {
            text.push(',');
            text.push_str(column);
        }
        text.push_str("\n2021-01-01,1,2,3,4,5,6,7,8,9,10,11,12\n");
        text.push_str("2021-01-02,10,20,30,40,50,60,70,80,90,100,110,120\n");
        let path = write("midnight_labels.cache", &text);
        let series = weather_series(&path, "2021-01-02T00:00:00", 1, 86_400).expect("the window resolves");
        remove(&path);
        assert_eq!(series.len(), 12);
        assert_eq!(series["dni_list"], vec![10.0]);
        assert_eq!(series["relative_humidity_list_in_percent"], vec![120.0]);
    }

    /// `run_window_of` returns a shorter whole list untouched, and otherwise `timesteps` from the offset.
    #[test]
    fn the_whole_list_or_timesteps_from_the_offset() {
        assert_eq!(run_window_of(vec![1.0, 2.0], 0, 4), vec![1.0, 2.0]);
        assert_eq!(run_window_of(vec![1.0, 2.0, 3.0, 4.0], 1, 2), vec![2.0, 3.0]);
        assert_eq!(run_window_of(vec![1.0, 2.0, 3.0], 1, 8), vec![2.0, 3.0]);
        assert!(run_window_of(vec![1.0, 2.0], 5, 2).is_empty());
    }

    /// A window start not among the labels is a `WindowOffsetError` naming the file.
    #[test]
    fn a_weather_window_outside_the_file_is_a_window_offset_error() {
        let path = write(
            "weather_window.cache",
            "standard_time,DNI,DHI,GHI,t_out,altitude,azimuth,apparent_zenith,Wspd,Pressure,DNIextra,t_out_daily_average,relative_humidity_in_percent\n2021-01-01 00:00:00,1,2,3,4,5,6,7,8,9,10,11,12\n",
        );
        let refusal = weather_series(&path, "2021-01-02T00:00:00", 1, 900).expect_err("the window is not covered");
        remove(&path);
        assert_eq!(refusal.class_name, "WindowOffsetError");
        assert!(refusal.message.contains(&path), "{}", refusal.message);
    }
}
