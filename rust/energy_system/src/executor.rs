//! `hisim/energy_system/executor.py`: `SimulationParametersReader` and the run's parameter record.
//!
//! The reader takes a `*.simulation.yaml` or `*.simulation.json` file through PyYAML's safe vocabulary, turns the ISO
//! dates into civil datetimes, decodes the post-processing options by member name and hands every other key to
//! `SimulationParameters`. The record writer needs the effective parameters, with their written scalar kinds, so the
//! reader keeps those kinds instead of reducing everything to JSON strings. `write_parameters` itself lives in
//! `hisim-executor`, where the configuring, sizing and writing crates are all visible.

use std::path::Path;

use hisim_component::numbers::py_float_repr;
use hisim_component::{PostProcessingOptions, Refusal, WireEnum};
use serde_json::Value;

use crate::document::{self, Mapping, ScalarVocabulary, YamlValue};
use crate::energy_system_errors::{
    format_refusal_with_alternatives, refusal, EnergySystemErrorId, ENERGY_SYSTEM_FORMAT_ERROR,
};
use crate::parameters_format::Scalar;
use crate::simulation_parameters;

/// The location a parameters refusal names when the caller gives text rather than a path.
const PARAMETERS_LOCATION: &str = "realized.simulation.yaml";
/// `SimulationParameters.PART_LOAD_ABOVE_SECONDS_DEFAULT`: whole steps at and below 600 s.
const PART_LOAD_ABOVE_SECONDS_DEFAULT: f64 = 600.0;

/// `SimulationParameters` as the parameter normalisation and file writer read it.
#[derive(Debug, Clone, PartialEq)]
pub struct SimulationParameters {
    /// `datetime.isoformat` of the start date.
    pub start_date: String,
    /// `datetime.isoformat` of the end date.
    pub end_date: String,
    /// The written step length, its kind preserved.
    pub seconds_per_timestep: Scalar,
    /// The written country, its kind preserved.
    pub country: Scalar,
    /// The written logging priority, its kind preserved.
    pub logging_level: Scalar,
    /// The post-processing options, in the order the file wrote them.
    pub post_processing_options: Vec<String>,
    /// The calendar year derived from the start date.
    pub year: i64,
    /// The weather year, when one was set.
    pub weather_year: Option<i64>,
    /// The validated part-load threshold in seconds.
    pub part_load_above_seconds: f64,
    /// The components that run on Rust twins, in written order.
    pub rust_twins: Vec<String>,
}

impl SimulationParameters {
    /// `SimulationParameters.part_load_threshold_is_default`: whether the parameter record omits the threshold.
    #[must_use]
    pub fn part_load_threshold_is_default(&self) -> bool {
        self.part_load_above_seconds == PART_LOAD_ABOVE_SECONDS_DEFAULT
    }
}

/// `SimulationParametersReader`: the run's period, resolution and post-processing from its own file.
pub struct SimulationParametersReader;

impl SimulationParametersReader {
    /// `YAML_SUFFIXES`: the suffixes read as YAML.
    pub const YAML_SUFFIXES: &'static [&'static str] = &[".yaml", ".yml"];
    /// `JSON_SUFFIX`: the suffix of the parameter files the Python setups ship.
    pub const JSON_SUFFIX: &'static str = ".json";
    /// `DATE_KEYS`: keys holding an ISO date or datetime.
    pub const DATE_KEYS: &'static [&'static str] = &["start_date", "end_date"];
    /// `OPTIONS_KEY`: the key holding the post-processing option names.
    pub const OPTIONS_KEY: &'static str = "post_processing_options";

    /// `SimulationParametersReader.read`: read one parameters text into the object a run is handed.
    ///
    /// # Errors
    /// An `EnergySystemFormatError: EF-07` for a document that is no mapping, an unknown key or option, a missing or
    /// wrong-kind parameter, a broken window, a bad weather year or a part-load threshold that is not a step length;
    /// a `ValueError` for a malformed ISO date; `EF-00` for a suffix nobody reads.
    pub fn read(text: &str) -> Result<SimulationParameters, Refusal> {
        let parsed = document::parse_text(text, PARAMETERS_LOCATION, ScalarVocabulary::Safe)?;
        let values = match &parsed {
            YamlValue::Mapping(entries) => entries,
            _ => {
                return Err(refusal(
                    ENERGY_SYSTEM_FORMAT_ERROR,
                    EnergySystemErrorId::MALFORMED_BLOCK,
                    PARAMETERS_LOCATION,
                    "a simulation-parameters file is a mapping of parameter names to values.",
                ))
            }
        };
        let handover = simulation_parameters::read(text)?;
        Self::build(values, PARAMETERS_LOCATION, &handover)
    }

    /// `SimulationParametersReader.read` with the file's path, so its suffix is checked as Python checks it.
    ///
    /// # Errors
    /// `EF-00` for a suffix no reader accepts, or the refusals of [`Self::read`].
    pub fn read_path(path: &Path, text: &str) -> Result<SimulationParameters, Refusal> {
        let suffix = path
            .extension()
            .map(|extension| format!(".{}", extension.to_string_lossy().to_lowercase()))
            .unwrap_or_else(|| path.to_string_lossy().to_lowercase());
        let mut alternatives = Self::YAML_SUFFIXES.to_vec();
        alternatives.push(Self::JSON_SUFFIX);
        if !alternatives.contains(&suffix.as_str()) {
            return Err(format_refusal_with_alternatives(
                EnergySystemErrorId::UNSUPPORTED_FORMAT,
                path.to_string_lossy().to_string(),
                format!("'{suffix}' is not a simulation-parameters format."),
                &alternatives.iter().map(|text| (*text).to_string()).collect::<Vec<_>>(),
                "suffixes",
                None,
            ));
        }
        Self::read(text)
    }

    /// `SimulationParametersReader.build`: turn the raw parameter mapping into the parameters object.
    ///
    /// # Errors
    /// An `EnergySystemFormatError: EF-07` for an unknown option, `PLOT_SANKEY` without `COMPUTE_KPIS`, a bare
    /// `rust_twins` string, or a parameter the constructor cannot build.
    pub fn build(values: &Mapping, location: &str, handover: &Value) -> Result<SimulationParameters, Refusal> {
        let options = Self::_options(document::get(values, Self::OPTIONS_KEY), location)?;
        Self::refuse_sankey_without_kpis(&options, location)?;
        Ok(SimulationParameters {
            start_date: text_field(handover, "start_date")?,
            end_date: text_field(handover, "end_date")?,
            seconds_per_timestep: written_scalar(values, "seconds_per_timestep")?,
            country: match document::get(values, "country") {
                None => Scalar::Text(String::from("DE")),
                Some(value) => Scalar::from_yaml(value),
            },
            logging_level: match document::get(values, "logging_level") {
                None => Scalar::Integer(3),
                Some(value) => Scalar::from_yaml(value),
            },
            post_processing_options: options,
            year: integer_field(handover, "year")?,
            weather_year: optional_integer(handover, "weather_year")?,
            part_load_above_seconds: real_field(handover, "part_load_above_seconds")?,
            rust_twins: Self::rust_twins(document::get(values, "rust_twins"), location)?,
        })
    }

    /// `SimulationParametersReader.refuse_sankey_without_kpis`: the Sankey figure reads the run's KPIs.
    ///
    /// # Errors
    /// An `EnergySystemFormatError: EF-07` when `PLOT_SANKEY` is set without `COMPUTE_KPIS`.
    pub fn refuse_sankey_without_kpis(options: &[String], location: &str) -> Result<(), Refusal> {
        if options.iter().any(|name| name == "PLOT_SANKEY") && !options.iter().any(|name| name == "COMPUTE_KPIS") {
            return Err(refusal(
                ENERGY_SYSTEM_FORMAT_ERROR,
                EnergySystemErrorId::MALFORMED_BLOCK,
                location,
                "PLOT_SANKEY draws the Sankey figure from the run's KPIs, so it requires COMPUTE_KPIS; add COMPUTE_KPIS or drop PLOT_SANKEY.",
            ));
        }
        Ok(())
    }

    /// `SimulationParametersReader._options`: decode every option from its member name.
    ///
    /// # Errors
    /// An `EnergySystemFormatError: EF-07` listing the valid options when a name belongs to none of them.
    pub fn _options(written: Option<&YamlValue>, location: &str) -> Result<Vec<String>, Refusal> {
        let items = match written {
            None | Some(YamlValue::Null) => return Ok(Vec::new()),
            Some(YamlValue::Sequence(items)) => items,
            Some(other) => {
                return Err(parameter_error(format!("{} is not a list of post-processing options.", other.type_name())))
            }
        };
        let alternatives: Vec<String> =
            PostProcessingOptions::MEMBERS.iter().map(|option| option.name().to_owned()).collect();
        let mut decoded = Vec::with_capacity(items.len());
        for item in items {
            let name = written_name(item);
            if PostProcessingOptions::from_wire(&name).is_none() {
                return Err(format_refusal_with_alternatives(
                    EnergySystemErrorId::MALFORMED_BLOCK,
                    location,
                    format!("'{name}' is not a post-processing option."),
                    &alternatives,
                    "options",
                    Some(&name),
                ));
            }
            decoded.push(name);
        }
        Ok(decoded)
    }

    /// `SimulationParameters.validated_rust_twins`: a bare string is one name per letter, not a list of names.
    ///
    /// # Errors
    /// An `EnergySystemFormatError: EF-07` wrapping the constructor's `TypeError`.
    fn rust_twins(written: Option<&YamlValue>, location: &str) -> Result<Vec<String>, Refusal> {
        let _ = location;
        match written {
            None | Some(YamlValue::Null) => Ok(Vec::new()),
            Some(YamlValue::Sequence(items)) => items
                .iter()
                .map(|item| match item {
                    YamlValue::String(name) => Ok(name.clone()),
                    other => Err(parameter_error(format!(
                        "rust_twins is a list of twin names such as ['heat_pump'] or ['*'], not {}.",
                        other.python_repr()
                    ))),
                })
                .collect(),
            Some(other) => Err(parameter_error(format!(
                "rust_twins is a list of twin names such as ['heat_pump'] or ['*'], not {}.",
                other.python_repr()
            ))),
        }
    }
}

/// `str(name)` of one written option, without Python's quotes around a string.
fn written_name(value: &YamlValue) -> String {
    match value {
        YamlValue::String(text) | YamlValue::Timestamp(text) => text.clone(),
        YamlValue::Bool(flag) => String::from(if *flag { "True" } else { "False" }),
        YamlValue::Integer(integer) => integer.to_string(),
        YamlValue::Real(real) => py_float_repr(*real),
        YamlValue::Null => String::from("None"),
        other => other.python_repr(),
    }
}

/// A scalar the file wrote, kept in its written kind.
fn written_scalar(values: &Mapping, key: &str) -> Result<Scalar, Refusal> {
    document::get(values, key)
        .map(Scalar::from_yaml)
        .ok_or_else(|| parameter_error(format!("'{key}' must be written in the parameters file.")))
}

/// A string field of the validated parameter hand-over.
fn text_field(handover: &Value, key: &str) -> Result<String, Refusal> {
    handover
        .get(key)
        .and_then(Value::as_str)
        .map(str::to_string)
        .ok_or_else(|| parameter_error(format!("'{key}' is not in the parameter hand-over.")))
}

/// An integer field of the validated parameter hand-over.
fn integer_field(handover: &Value, key: &str) -> Result<i64, Refusal> {
    handover.get(key).and_then(Value::as_i64).ok_or_else(|| parameter_error(format!("'{key}' is not an integer.")))
}

/// An optional integer field of the validated parameter hand-over.
fn optional_integer(handover: &Value, key: &str) -> Result<Option<i64>, Refusal> {
    match handover.get(key) {
        None | Some(Value::Null) => Ok(None),
        Some(value) => value.as_i64().map(Some).ok_or_else(|| parameter_error(format!("'{key}' is not an integer."))),
    }
}

/// A float field of the validated parameter hand-over.
fn real_field(handover: &Value, key: &str) -> Result<f64, Refusal> {
    handover.get(key).and_then(Value::as_f64).ok_or_else(|| parameter_error(format!("'{key}' is not a number.")))
}

/// `EnergySystemFormatError: EF-07` as `SimulationParametersReader.build` wraps a constructor error.
fn parameter_error(problem: impl Into<String>) -> Refusal {
    refusal(
        ENERGY_SYSTEM_FORMAT_ERROR,
        EnergySystemErrorId::MALFORMED_BLOCK,
        PARAMETERS_LOCATION,
        format!("the simulation parameters could not be built: {}.", problem.into()),
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A year's parameters, used by the reader's unit tests without a recorded file's values.
    const PARAMETERS: &str = "start_date: \"2021-01-01T00:00:00\"\nend_date: \"2022-01-01T00:00:00\"\nseconds_per_timestep: 900\ncountry: \"DE\"\nlogging_level: 3\npost_processing_options:\n  - COMPUTE_KPIS\n";

    /// A written scalar keeps the kind the file gave it, while the dates are Python's ISO spelling.
    #[test]
    fn the_reader_keeps_the_written_scalar_kinds_and_derived_year() {
        let parameters = SimulationParametersReader::read(PARAMETERS).expect("parameters");
        assert_eq!(parameters.start_date, "2021-01-01T00:00:00");
        assert_eq!(parameters.year, 2021);
        assert_eq!(parameters.seconds_per_timestep, Scalar::Integer(900));
        assert_eq!(parameters.country, Scalar::Text(String::from("DE")));
        assert_eq!(parameters.logging_level, Scalar::Integer(3));
        assert_eq!(parameters.post_processing_options, vec![String::from("COMPUTE_KPIS")]);
    }

    /// An unknown option is EF-07 and names the valid options, as the reader's catalogue refusal does.
    #[test]
    fn an_unknown_option_is_ef_07() {
        let text = PARAMETERS.replace("COMPUTE_KPIS", "NO_SUCH_OPTION");
        let error = SimulationParametersReader::read(&text).expect_err("an unknown option");
        assert_eq!(error.class_name, ENERGY_SYSTEM_FORMAT_ERROR);
        assert!(error.message.starts_with("EF-07 at realized.simulation.yaml"), "{}", error.message);
        assert!(error.message.contains("Valid options"), "{}", error.message);
    }

    /// A Sankey without KPIs cannot draw its values, so it is refused before a run starts.
    #[test]
    fn a_sankey_without_kpis_is_refused() {
        let text = PARAMETERS.replace("COMPUTE_KPIS", "PLOT_SANKEY");
        let error = SimulationParametersReader::read(&text).expect_err("a Sankey without KPIs");
        assert!(error.message.contains("requires COMPUTE_KPIS"), "{}", error.message);
    }

    /// A bare string of Rust twins would be read as one name per letter and is refused.
    #[test]
    fn a_bare_rust_twins_string_is_refused() {
        let text = format!("{PARAMETERS}rust_twins: heat_pump\n");
        let error = SimulationParametersReader::read(&text).expect_err("a bare twin name");
        assert!(error.message.contains("rust_twins is a list of twin names"), "{}", error.message);
    }

    /// A suffix nobody reads is EF-00, with the three accepted suffixes named.
    #[test]
    fn an_unsupported_suffix_is_ef_00() {
        let error = SimulationParametersReader::read_path(Path::new("run.simulation.txt"), PARAMETERS)
            .expect_err("an unsupported suffix");
        assert!(error.message.starts_with("EF-00 at run.simulation.txt"), "{}", error.message);
        assert!(error.message.contains(".yaml"), "{}", error.message);
    }
}
