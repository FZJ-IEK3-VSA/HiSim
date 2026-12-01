//! `hisim/simulationparameters.py`: the run's parameters a whole component is built with.
//!
//! A whole component's hand-over carries them as `hisim.rust_engine.twins.simulation_parameters_of` writes them: the
//! window, the step length, the year and the number of timesteps, the country, the weather year, the part-load
//! threshold and two switches. The dates are ISO text, `2021-01-01T00:00:00`, as Python's `isoformat` writes them; a
//! component that needs a date's parts reads them with [`SimulationParameters::start_date_parts`].

use serde::Deserialize;

use crate::refusal::Refusal;

/// `SimulationParameters`, the part a component may read.
#[derive(Debug, Clone, PartialEq, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SimulationParameters {
    /// The start of the window, at midnight, ISO text.
    pub start_date: String,
    /// The end of the window, excluded, ISO text.
    pub end_date: String,
    /// The step length, in s.
    pub seconds_per_timestep: i64,
    /// The year of the start date.
    pub year: i64,
    /// The number of timesteps in the window.
    pub timesteps: i64,
    /// The country code, such as `DE`.
    pub country: String,
    /// The year whose weather the run reads, or None for the window's own.
    pub weather_year: Option<i64>,
    /// The part-load threshold, in s.
    pub part_load_above_seconds: f64,
    /// `surplus_control`.
    pub surplus_control: bool,
    /// `multiple_buildings`.
    pub multiple_buildings: bool,
    /// `cache_locations().directories`: the cache directories the run reads prepared data from, in order (D19). A
    /// hand-over written before they joined it has none.
    #[serde(default)]
    pub cache_directories: Vec<String>,
    /// `hisim.utils.get_input_directory()`: where the run's shipped data lies, such as the occupancy's predefined
    /// profile. A hand-over written before it joined has none.
    #[serde(default)]
    pub inputs_directory: Option<String>,
}

impl SimulationParameters {
    /// `runs_part_load`: whether the steps are longer than the part-load threshold, strictly.
    #[must_use]
    pub fn runs_part_load(&self) -> bool {
        // Python compares an int with a float: exact for every step length a day divides into.
        let seconds = self.seconds_per_timestep as f64;
        seconds > self.part_load_above_seconds
    }

    /// `duration.total_seconds()`: the window's length, in s. The window contract
    /// (`SimulationParameters.validated_window`) makes the duration a whole number of steps, so it is the steps times
    /// the step length.
    #[must_use]
    pub fn duration_in_seconds(&self) -> f64 {
        (self.timesteps * self.seconds_per_timestep) as f64
    }

    /// The start date's year, month and day.
    ///
    /// # Errors
    /// A `ValueError` refusal if the start date is not ISO text that begins `YYYY-MM-DD`.
    pub fn start_date_parts(&self) -> Result<(i64, u32, u32), Refusal> {
        date_parts(&self.start_date)
    }
}

/// The year, month and day of ISO text that begins `YYYY-MM-DD`.
fn date_parts(text: &str) -> Result<(i64, u32, u32), Refusal> {
    let refuse = || Refusal::value_error(format!("The date {text:?} is not ISO text that begins YYYY-MM-DD."));
    let date = text.get(..10).ok_or_else(refuse)?;
    let mut parts = date.split('-');
    let year = parts.next().and_then(|part| part.parse::<i64>().ok()).ok_or_else(refuse)?;
    let month = parts.next().and_then(|part| part.parse::<u32>().ok()).ok_or_else(refuse)?;
    let day = parts.next().and_then(|part| part.parse::<u32>().ok()).ok_or_else(refuse)?;
    Ok((year, month, day))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn parameters(seconds_per_timestep: i64, part_load_above_seconds: f64) -> SimulationParameters {
        serde_json::from_value(serde_json::json!({
            "start_date": "2021-03-15T00:00:00", "end_date": "2021-03-17T00:00:00",
            "seconds_per_timestep": seconds_per_timestep, "year": 2021, "timesteps": 192, "country": "DE",
            "weather_year": null, "part_load_above_seconds": part_load_above_seconds, "surplus_control": true,
            "multiple_buildings": false
        }))
        .expect("parameters")
    }

    #[test]
    fn part_load_runs_strictly_above_the_threshold() {
        assert!(parameters(900, 600.0).runs_part_load());
        assert!(!parameters(600, 600.0).runs_part_load());
        assert!(!parameters(60, 600.0).runs_part_load());
    }

    #[test]
    fn the_start_date_splits_into_its_parts() {
        assert_eq!(parameters(900, 600.0).start_date_parts().expect("parts"), (2021, 3, 15));
    }

    #[test]
    fn the_cache_and_inputs_directories_are_read_and_default_to_none() {
        assert!(parameters(900, 600.0).cache_directories.is_empty());
        let value = serde_json::json!({
            "start_date": "2021-03-15T00:00:00", "end_date": "2021-03-17T00:00:00", "seconds_per_timestep": 900, "year": 2021,
            "timesteps": 192, "country": "DE", "weather_year": null, "part_load_above_seconds": 600.0,
            "surplus_control": true, "multiple_buildings": false, "cache_directories": ["/seed", "/volume"],
            "inputs_directory": "/hisim/inputs"
        });
        let read: SimulationParameters = serde_json::from_value(value).expect("parameters");
        assert_eq!(read.cache_directories, ["/seed", "/volume"]);
        assert_eq!(read.inputs_directory.as_deref(), Some("/hisim/inputs"));
        assert_eq!(parameters(900, 600.0).inputs_directory, None);
    }

    #[test]
    fn an_unknown_field_is_refused() {
        let mut value = serde_json::to_value(serde_json::json!({
            "start_date": "2021-03-15T00:00:00", "end_date": "2021-03-17T00:00:00", "seconds_per_timestep": 900,
            "year": 2021, "timesteps": 192, "country": "DE", "weather_year": null, "part_load_above_seconds": 600.0,
            "surplus_control": true, "multiple_buildings": false
        }))
        .expect("value");
        value["renamed"] = serde_json::json!(1);
        assert!(serde_json::from_value::<SimulationParameters>(value).is_err());
    }
}
