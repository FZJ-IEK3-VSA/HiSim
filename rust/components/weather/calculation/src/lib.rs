//! The weather producer of `hisim/components/weather/calculation.py` (`produce_weather_series`), a placeholder that
//! refuses every input until its conversion (bead 4fhq.62) is accepted.
//!
//! The producer turns one data source's raw file into the full-year frame the weather caches under its key
//! (D19 of `roadmap/rust_ideas/renovisor_rust_engine_spec.md`): read the file with its source's reader, bring every
//! column to one minute, compute the sun position and the extraterrestrial irradiance, aggregate to the step
//! length, add the daily average temperature, and label every row in the source's standard time. Its oracle is
//! Python's producer, compared column by column by `tests/rust_producers/test_weather_series.py`.
//!
//! The crate lies beside the weather component's (`rust/components/weather/`), as `calculation.py` lies beside
//! `weather.py` in the Python package `hisim/components/weather/`: the component finds and reads the cached frame,
//! this crate makes it.

use hisim_component::Refusal;
use serde::Deserialize;

/// `WeatherSeriesInputs`: everything the producer depends on, as `dataclasses.asdict` writes it, the data source as its
/// value (`DWD_TRY`, `NSRDB`, `NSRDB_15MIN`, `DWD_10MIN`, `DWD_15MIN`, `ERA5`, `EPW`).
#[derive(Debug, Clone, PartialEq, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct WeatherSeriesInputs {
    /// Which reader understands the file.
    pub data_source: String,
    /// `WeatherSourceFiles.content_hash` of the data file(s): key material, unused by the computation.
    pub source_content_hash: String,
    /// The simulated year every reader stamps its raw frame with.
    pub year: i64,
    /// The simulation's step length, in s.
    pub seconds_per_timestep: i64,
    /// The station's latitude, in degrees, from the file's own header.
    pub latitude_in_degrees: f64,
    /// The station's longitude, in degrees, from the file's own header.
    pub longitude_in_degrees: f64,
    /// Where the file is on this machine (the stem of a `.dat` file for the DWD test reference years and NSRDB).
    pub source_path: String,
}

/// The produced frame: one label per row, in the source's standard time as ISO text without a zone
/// (`2021-01-01T00:00:00`), and the twelve columns of `PRODUCED_COLUMNS` in their order.
#[derive(Debug, Clone, PartialEq)]
pub struct ProducedFrame {
    /// `ProducedFrame.INDEX_NAME`'s values, one per row.
    pub labels: Vec<String>,
    /// `(column name, one value per row)`, in the order of `PRODUCED_COLUMNS`.
    pub columns: Vec<(String, Vec<f64>)>,
}

/// `produce_weather_series`: the full-year frame of one data source's file.
///
/// # Errors
/// Every refusal of Python's producer with its exception class; until the conversion is accepted, a
/// `NotImplementedError` for every input.
pub fn produce_weather_series(inputs: &WeatherSeriesInputs) -> Result<ProducedFrame, Refusal> {
    Err(Refusal::new(
        "NotImplementedError",
        format!(
            "The Rust weather producer is a placeholder (bead 4fhq.62); it does not produce the {} frame of {}.",
            inputs.data_source, inputs.source_path
        ),
    ))
}

/// Read the inputs' JSON text and produce the frame.
///
/// # Errors
/// A `ValueError` refusal if the text is not `WeatherSeriesInputs`; then every refusal of
/// [`produce_weather_series`].
pub fn produce_weather_series_json(inputs_json: &str) -> Result<ProducedFrame, Refusal> {
    let inputs: WeatherSeriesInputs = serde_json::from_str(inputs_json)
        .map_err(|error| Refusal::value_error(format!("The weather producer's inputs are not readable: {error}.")))?;
    produce_weather_series(&inputs)
}
