//! `hisim/energy_system/parameters_format.py`: a run's parameters compared, named and written.
//!
//! `ParameterNormalisation.normalise` reduces a `SimulationParametersReader.read` result to the values two runs are
//! compared through. `ParameterFileWriter.text` writes that mapping by hand, with every string JSON-quoted, the
//! options sorted and no key that describes the machine. `ParameterFileName` names the horizon, the resolution and
//! the purpose of the option set in the same words a library file uses.

use std::collections::BTreeSet;

use hisim_component::numbers::py_float_repr;
use hisim_component::Refusal;
use serde_json::{json, Value};

use crate::document::YamlValue;
use crate::executor::SimulationParameters;
use crate::simulation_parameters::{DateTime, MICROS_PER_DAY};

/// One scalar of a simulation-parameters file, with the Python kind `str` writes it as.
#[derive(Debug, Clone, PartialEq)]
pub enum Scalar {
    /// `None`, written `None` by `str`.
    Null,
    /// A boolean, written `True` or `False` by `str`.
    Bool(bool),
    /// An integer.
    Integer(i128),
    /// A float, written by Python's `repr`.
    Float(f64),
    /// A string, which a parameters file writes JSON-quoted.
    Text(String),
    /// An unquoted YAML timestamp, which Python holds as a `datetime`.
    Timestamp(String),
}

impl Scalar {
    /// `ParameterFileWriter.scalar`: keep the scalar's written type when it is read back.
    #[must_use]
    pub fn from_yaml(value: &YamlValue) -> Self {
        match value {
            YamlValue::Null => Self::Null,
            YamlValue::Bool(flag) => Self::Bool(*flag),
            YamlValue::Integer(integer) => Self::Integer(i128::from(*integer)),
            YamlValue::Real(real) => Self::Float(*real),
            YamlValue::String(text) => Self::Text(text.clone()),
            YamlValue::Timestamp(text) => Self::Timestamp(text.clone()),
            other => Self::Text(other.python_repr()),
        }
    }

    /// Python's `str` of this scalar.
    #[must_use]
    pub fn python_str(&self) -> String {
        match self {
            Self::Null => String::from("None"),
            Self::Bool(flag) => String::from(if *flag { "True" } else { "False" }),
            Self::Integer(integer) => integer.to_string(),
            Self::Float(real) => py_float_repr(*real),
            Self::Text(text) | Self::Timestamp(text) => text.clone(),
        }
    }

    /// `ParameterFileWriter.scalar`: JSON's quoting for a string, Python's `str` for every other kind.
    #[must_use]
    pub fn written(&self) -> String {
        match self {
            Self::Text(text) => json_quoted(text),
            other => other.python_str(),
        }
    }

    /// `int(value)` of a number, as `ParameterFileName` names a run's resolution.
    ///
    /// # Errors
    /// A `ValueError` refusal for a scalar that is no number or does not fit an `i64`.
    pub fn as_i64(&self) -> Result<i64, Refusal> {
        match self {
            Self::Integer(integer) => i64::try_from(*integer)
                .map_err(|_| Refusal::value_error(format!("the integer {integer} does not fit a parameter name."))),
            Self::Float(real) if real.is_finite() => Ok(real.trunc() as i64),
            _ => Err(Refusal::value_error(format!("{} is not a number of seconds.", self.python_str()))),
        }
    }
}

/// `ParameterNormalisation.normalise`'s mapping, with its keys in the order a file writes them.
#[derive(Debug, Clone, PartialEq)]
pub struct NormalisedParameters {
    /// The start date as an ISO string.
    pub start_date: String,
    /// The end date as an ISO string.
    pub end_date: String,
    /// The step length in seconds.
    pub seconds_per_timestep: Scalar,
    /// The country of the run's data.
    pub country: Scalar,
    /// The logging priority.
    pub logging_level: Scalar,
    /// The distinct option names, sorted.
    pub post_processing_options: Vec<String>,
    /// The calendar year derived from the start date; compared but never written.
    pub year: i64,
    /// The weather year, when the parameters set one.
    pub weather_year: Option<i64>,
    /// The part-load threshold, when it is not the default.
    pub part_load_above_seconds: Option<Scalar>,
    /// The components that run on Rust twins, when the parameters name any.
    pub rust_twins: Vec<String>,
}

/// `ParameterNormalisation`: the semantic identity of one parameter set.
pub struct ParameterNormalisation;

impl ParameterNormalisation {
    /// `COMPARED_FIELDS`: the single-valued fields the comparison keeps, in the order a file lists them.
    pub const COMPARED_FIELDS: &'static [&'static str] =
        &["start_date", "end_date", "seconds_per_timestep", "country", "logging_level"];
    /// `OPTIONS_KEY`: the sorted option names.
    pub const OPTIONS_KEY: &'static str = "post_processing_options";
    /// `YEAR_KEY`: the derived year, compared but never written.
    pub const YEAR_KEY: &'static str = "year";
    /// `WEATHER_YEAR_KEY`: written only when the parameters set a weather year.
    pub const WEATHER_YEAR_KEY: &'static str = "weather_year";
    /// `PART_LOAD_KEY`: written only when the threshold is not the default.
    pub const PART_LOAD_KEY: &'static str = "part_load_above_seconds";
    /// `RUST_TWINS_KEY`: written only when the parameters name any Rust twins.
    pub const RUST_TWINS_KEY: &'static str = "rust_twins";
    /// `IGNORED_FIELDS`: what describes the machine or the invocation rather than the run.
    pub const IGNORED_FIELDS: &'static [&'static str] =
        &["cache_dir_path", "result_directory", "figure_format", "timesteps", "duration"];

    /// `ParameterNormalisation.normalise`: reduce one run's parameters to the mapping two runs are compared through.
    #[must_use]
    pub fn normalise(parameters: &SimulationParameters) -> NormalisedParameters {
        let part_load = (!parameters.part_load_threshold_is_default()).then(|| {
            let seconds = parameters.part_load_above_seconds;
            if seconds.fract() == 0.0 {
                Scalar::Integer(seconds.trunc() as i128)
            } else {
                Scalar::Float(seconds)
            }
        });
        NormalisedParameters {
            start_date: parameters.start_date.clone(),
            end_date: parameters.end_date.clone(),
            seconds_per_timestep: parameters.seconds_per_timestep.clone(),
            country: parameters.country.clone(),
            logging_level: parameters.logging_level.clone(),
            post_processing_options: Self::option_names(&parameters.post_processing_options),
            year: parameters.year,
            weather_year: parameters.weather_year,
            part_load_above_seconds: part_load,
            rust_twins: parameters.rust_twins.clone(),
        }
    }

    /// `ParameterNormalisation.option_names`: the distinct member names, sorted.
    #[must_use]
    pub fn option_names(options: &[String]) -> Vec<String> {
        let names: BTreeSet<String> = options.iter().cloned().collect();
        names.into_iter().collect()
    }

    /// `ParameterNormalisation.normalise` as a JSON object, for a reader that compares two parameter sets.
    #[must_use]
    pub fn to_document(normalised: &NormalisedParameters) -> Value {
        let mut written = json!({
            "start_date": normalised.start_date,
            "end_date": normalised.end_date,
            "seconds_per_timestep": normalised.seconds_per_timestep.python_str(),
            "country": normalised.country.python_str(),
            "logging_level": normalised.logging_level.python_str(),
            "post_processing_options": normalised.post_processing_options,
            "year": normalised.year,
        });
        if let Some(year) = normalised.weather_year {
            written["weather_year"] = json!(year);
        }
        if let Some(seconds) = &normalised.part_load_above_seconds {
            written["part_load_above_seconds"] = json!(seconds.python_str());
        }
        if !normalised.rust_twins.is_empty() {
            written["rust_twins"] = json!(normalised.rust_twins);
        }
        written
    }
}

/// `ParameterFileName`: the name a parameters file gets from the run it describes.
pub struct ParameterFileName;

impl ParameterFileName {
    /// `SUFFIX`: every simulation-parameters file of this format.
    pub const SUFFIX: &'static str = ".simulation.yaml";
    /// `HORIZONS`: whole-day durations with a name of their own, longest first.
    pub const HORIZONS: &'static [(i128, &'static str)] =
        &[(1, "one_day"), (2, "two_days"), (7, "one_week"), (14, "two_weeks"), (30, "one_month")];
    /// `RESOLUTIONS`: step lengths with a name of their own, in seconds.
    pub const RESOLUTIONS: &'static [(i64, &'static str)] =
        &[(60, "minutely"), (300, "5min"), (600, "10min"), (900, "15min"), (1800, "30min"), (3600, "hourly")];
    /// `PURPOSES`: what an option set is for, in the order its words are written.
    pub const PURPOSES: &'static [(&'static str, &'static [&'static str])] = &[
        ("kpis", &["COMPUTE_KPIS", "WRITE_KPIS_TO_JSON", "WRITE_KPIS_TO_JSON_FOR_BUILDING_SIZER"]),
        ("costs", &["COMPUTE_OPEX", "COMPUTE_CAPEX"]),
        ("lifecycle", &["COMPUTE_LIFECYCLE_COSTS", "LIFECYCLE_COST_REPORT"]),
        ("balance", &["EXPORT_ENERGY_BALANCE"]),
        (
            "plots",
            &[
                "PLOT_LINE",
                "PLOT_CARPET",
                "PLOT_SANKEY",
                "PLOT_SINGLE_DAYS",
                "PLOT_MONTHLY_BAR_CHARTS",
                "PLOT_SPECIAL_TESTING_SINGLE_DAY",
                "MAKE_NETWORK_CHARTS",
            ],
        ),
        (
            "report",
            &[
                "GENERATE_PDF_REPORT",
                "WRITE_COMPONENTS_TO_REPORT",
                "WRITE_ALL_OUTPUTS_TO_REPORT",
                "WRITE_NETWORK_CHARTS_TO_REPORT",
                "INCLUDE_CONFIGS_IN_PDF_REPORT",
                "INCLUDE_IMAGES_IN_PDF_REPORT",
            ],
        ),
        ("export", &["EXPORT_TO_CSV", "EXPORT_TO_PKL", "EXPORT_MONTHLY_RESULTS", "EXPORT_RESULTS_IN_ONE_FILE"]),
        ("scenarios", &["PREPARE_OUTPUTS_FOR_SCENARIO_EVALUATION"]),
    ];
    /// `NO_PURPOSE`: a run that asks for no post-processing at all.
    pub const NO_PURPOSE: &'static str = "plain";
    /// `OTHER_PURPOSE`: an option set none of the families covers.
    pub const OTHER_PURPOSE: &'static str = "options";
    /// `SEPARATOR`: between the parts of a name.
    pub const SEPARATOR: &'static str = "_";
    /// `WEATHER_PREFIX`: a set weather year's suffix.
    pub const WEATHER_PREFIX: &'static str = "weather";
    /// `PART_LOAD_PREFIX`: a part-load threshold's suffix.
    pub const PART_LOAD_PREFIX: &'static str = "partload";

    /// `ParameterFileName.stem`: the file stem describing one normalised parameter set.
    ///
    /// # Errors
    /// A `ValueError` refusal for a date that is not an ISO date or datetime.
    pub fn stem(normalised: &NormalisedParameters) -> Result<String, Refusal> {
        let mut parts = vec![
            Self::horizon(&normalised.start_date, &normalised.end_date)?,
            Self::resolution(normalised.seconds_per_timestep.as_i64()?),
            Self::purpose(&normalised.post_processing_options),
        ];
        if let Some(year) = normalised.weather_year {
            parts.push(format!("{}{year}", Self::WEATHER_PREFIX));
        }
        if let Some(seconds) = &normalised.part_load_above_seconds {
            parts.push(format!("{}{}", Self::PART_LOAD_PREFIX, general_format(seconds)));
        }
        Ok(parts.join(Self::SEPARATOR))
    }

    /// `ParameterFileName.horizon`: a whole calendar year by its year, a whole-day period by its name.
    ///
    /// # Errors
    /// A `ValueError` refusal for a date that is not an ISO date or datetime.
    pub fn horizon(start: &str, end: &str) -> Result<String, Refusal> {
        let first = DateTime::parse(start)?;
        let last = DateTime::parse(end)?;
        if is_midnight_january(first) && is_midnight_january(last) && last.year == first.year + 1 {
            return Ok(first.year.to_string());
        }
        let span = last.timestamp_micros() - first.timestamp_micros();
        let days = span.div_euclid(MICROS_PER_DAY);
        let remainder = span.rem_euclid(MICROS_PER_DAY);
        if remainder == 0 && days > 0 {
            if let Some((_, word)) = Self::HORIZONS.iter().find(|(length, _)| *length == days) {
                return Ok((*word).to_string());
            }
            return Ok(format!("{days}_days"));
        }
        Ok(format!(
            "{:04}{:02}{:02}T{:02}{:02}to{:04}{:02}{:02}T{:02}{:02}",
            first.year,
            first.month,
            first.day,
            first.hour,
            first.minute,
            last.year,
            last.month,
            last.day,
            last.hour,
            last.minute
        ))
    }

    /// `ParameterFileName.resolution`: the timestep length's name, or a plain number of seconds.
    #[must_use]
    pub fn resolution(seconds_per_timestep: i64) -> String {
        Self::RESOLUTIONS
            .iter()
            .find(|(seconds, _)| *seconds == seconds_per_timestep)
            .map_or_else(|| format!("{seconds_per_timestep}s"), |(_, word)| (*word).to_string())
    }

    /// `ParameterFileName.purpose`: the words of every option family the set asks for.
    #[must_use]
    pub fn purpose(option_names: &[String]) -> String {
        if option_names.is_empty() {
            return String::from(Self::NO_PURPOSE);
        }
        let words: Vec<&str> = Self::PURPOSES
            .iter()
            .filter(|(_, family)| family.iter().any(|name| option_names.iter().any(|option| option == name)))
            .map(|(word, _)| *word)
            .collect();
        if words.is_empty() {
            String::from(Self::OTHER_PURPOSE)
        } else {
            words.join(Self::SEPARATOR)
        }
    }
}

/// `ParameterFileWriter`: the text of a newly written simulation-parameters file.
pub struct ParameterFileWriter;

impl ParameterFileWriter {
    /// `SCALAR_KEYS`: the scalar keys between the dates and the option list.
    pub const SCALAR_KEYS: &'static [&'static str] = &["seconds_per_timestep", "country", "logging_level"];
    /// `HEADER`: the library file's opening comment lines.
    pub const HEADER: &'static str = concat!(
        "# {horizon} at {resolution} resolution, post-processing for {purpose}. One of this\n",
        "# repository's shared simulation-parameters files: any run may be started from it, and\n",
        "# every recording whose parameters normalise to this content references it.\n"
    );
    /// `RUN_HEADER`: the parameter record a finished run writes beside its realized record.
    pub const RUN_HEADER: &'static str = concat!(
        "# {horizon} at {resolution} resolution, post-processing for {purpose}. What this run\n",
        "# was given, written beside the realized record of what it built; the two together are\n",
        "# the arguments that re-run it. Machine-specific settings -- the cache and result\n",
        "# directories above all -- are deliberately absent.\n"
    );

    /// `ParameterFileWriter.scalar`: JSON's quoting for a string, `str` for every other value.
    #[must_use]
    pub fn scalar(value: &Scalar) -> String {
        value.written()
    }

    /// `ParameterFileWriter.text`: the complete file text, ending in a newline.
    ///
    /// # Errors
    /// A `ValueError` refusal for a date that is not an ISO date or datetime.
    pub fn text(normalised: &NormalisedParameters, header: Option<&str>) -> Result<String, Refusal> {
        let options = &normalised.post_processing_options;
        let header = (header.unwrap_or(Self::HEADER))
            .replace("{horizon}", &ParameterFileName::horizon(&normalised.start_date, &normalised.end_date)?)
            .replace("{resolution}", &ParameterFileName::resolution(normalised.seconds_per_timestep.as_i64()?))
            .replace("{purpose}", &ParameterFileName::purpose(options));
        let mut lines = vec![
            format!("start_date: {}", json_quoted(&normalised.start_date)),
            format!("end_date: {}", json_quoted(&normalised.end_date)),
        ];
        lines.push(format!("seconds_per_timestep: {}", Self::scalar(&normalised.seconds_per_timestep)));
        lines.push(format!("country: {}", Self::scalar(&normalised.country)));
        lines.push(format!("logging_level: {}", Self::scalar(&normalised.logging_level)));
        if let Some(year) = normalised.weather_year {
            lines.push(format!("weather_year: {year}"));
        }
        if let Some(seconds) = &normalised.part_load_above_seconds {
            lines.push(format!("{}: {}", ParameterNormalisation::PART_LOAD_KEY, Self::scalar(seconds)));
        }
        if !normalised.rust_twins.is_empty() {
            let names = normalised.rust_twins.iter().map(|name| json_quoted(name)).collect::<Vec<_>>().join(", ");
            lines.push(format!("{}: [{names}]", ParameterNormalisation::RUST_TWINS_KEY));
        }
        lines.push(format!("{}:{}", ParameterNormalisation::OPTIONS_KEY, if options.is_empty() { " []" } else { "" }));
        lines.extend(options.iter().map(|name| format!("  - {name}")));
        Ok(header + &lines.join("\n") + "\n")
    }
}

/// Python's `json.dumps` of a string, with its default `ensure_ascii=True`.
fn json_quoted(text: &str) -> String {
    let mut written = String::from("\"");
    for character in text.chars() {
        match character {
            '"' => written.push_str("\\\""),
            '\\' => written.push_str("\\\\"),
            '\n' => written.push_str("\\n"),
            '\r' => written.push_str("\\r"),
            '\t' => written.push_str("\\t"),
            '\u{08}' => written.push_str("\\b"),
            '\u{0c}' => written.push_str("\\f"),
            low if low < ' ' => written.push_str(&format!("\\u{:04x}", u32::from(low))),
            high if !high.is_ascii() => {
                let point = u32::from(high);
                if point > 0xFFFF {
                    let shifted = point - 0x10000;
                    for surrogate in [0xD800 + (shifted >> 10), 0xDC00 + (shifted & 0x3FF)] {
                        written.push_str(&format!("\\u{surrogate:04x}"));
                    }
                } else {
                    written.push_str(&format!("\\u{point:04x}"));
                }
            }
            plain => written.push(plain),
        }
    }
    written.push('"');
    written
}

/// A whole calendar year's first instant, the condition `horizon` names by its year.
fn is_midnight_january(value: DateTime) -> bool {
    value.month == 1
        && value.day == 1
        && value.hour == 0
        && value.minute == 0
        && value.second == 0
        && value.microsecond == 0
}

/// Python's `:g` for the part-load suffix of a file stem.
fn general_format(value: &Scalar) -> String {
    let written = value.python_str();
    written.strip_suffix(".0").unwrap_or(&written).to_string()
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::executor::SimulationParametersReader;

    /// One year, one week and one day are named by the calendar, not by a machine's clock.
    #[test]
    fn the_horizon_names_whole_years_and_whole_days() {
        assert_eq!(ParameterFileName::horizon("2021-01-01T00:00:00", "2022-01-01T00:00:00").expect("a year"), "2021");
        assert_eq!(
            ParameterFileName::horizon("2021-01-01T00:00:00", "2021-01-08T00:00:00").expect("a week"),
            "one_week"
        );
        assert_eq!(ParameterFileName::horizon("2021-01-01T00:00:00", "2021-01-02T00:00:00").expect("a day"), "one_day");
    }

    /// The sorted, distinct option names give the purpose words in the table's order.
    #[test]
    fn option_names_are_sorted_and_purposes_keep_the_table_s_order() {
        let names = ParameterNormalisation::option_names(&[
            String::from("PLOT_LINE"),
            String::from("COMPUTE_KPIS"),
            String::from("PLOT_LINE"),
        ]);
        assert_eq!(names, vec![String::from("COMPUTE_KPIS"), String::from("PLOT_LINE")]);
        assert_eq!(ParameterFileName::purpose(&names), "kpis_plots");
        assert_eq!(ParameterFileName::purpose(&[]), ParameterFileName::NO_PURPOSE);
    }

    /// A string is quoted so the reader gives it back as a string; a boolean keeps Python's `str` spelling.
    #[test]
    fn a_scalar_keeps_its_type_when_it_is_written() {
        assert_eq!(ParameterFileWriter::scalar(&Scalar::Text(String::from("2022"))), "\"2022\"");
        assert_eq!(ParameterFileWriter::scalar(&Scalar::Bool(false)), "False");
        assert_eq!(ParameterFileWriter::scalar(&Scalar::Float(900.0)), "900.0");
    }

    /// A parameters file written from a read file normalises to the same run when read back.
    #[test]
    fn a_written_parameters_file_describes_the_same_run_when_read_back() {
        let original = "start_date: \"2021-01-01T00:00:00\"\nend_date: \"2022-01-01T00:00:00\"\nseconds_per_timestep: 900\ncountry: \"DE\"\nlogging_level: 3\npost_processing_options:\n  - COMPUTE_KPIS\n";
        let first = SimulationParametersReader::read(original).expect("the original parameters");
        let text = ParameterFileWriter::text(
            &ParameterNormalisation::normalise(&first),
            Some(ParameterFileWriter::RUN_HEADER),
        )
        .expect("the written parameters");
        let second = SimulationParametersReader::read(&text).expect("the written parameters again");
        assert_eq!(
            ParameterNormalisation::to_document(&ParameterNormalisation::normalise(&first)),
            ParameterNormalisation::to_document(&ParameterNormalisation::normalise(&second))
        );
    }
}
