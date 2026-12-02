//! `hisim/components/weather/config.py`: `WeatherConfig.identity` and its two sizing contributions.

use std::path::Path;

use hisim_component::{Fields, Refusal};
use hisim_config::{FactValues, RunPaths, SizingContext};
use serde_json::Value;

/// `WeatherConfig`: the identity and design temperature this configuration contributes to its siblings.
pub struct WeatherConfig;

impl WeatherConfig {
    /// `identity`: `<location>/<data source>/<inputs-relative path or basename>`, as Python spells it.
    ///
    /// # Errors
    /// A `ValueError` refusal for a missing or mistyped identity field.
    pub fn identity(fields: &Fields, paths: &RunPaths) -> Result<String, Refusal> {
        let location = fields.str("location")?;
        let data_source = fields.str("data_source")?;
        let source = fields.str("source_path")?;
        let inputs = paths.inputs_directory();
        let relative = relative_or_basename(inputs, source);
        Ok(format!("{location}/{data_source}/{relative}"))
    }

    /// `WeatherConfig.identity_facts`: the identity under which other configurations cache their weather results.
    ///
    /// # Errors
    /// The refusals of [`WeatherConfig::identity`].
    pub fn identity_facts(fields: &Fields, _ctx: &SizingContext, paths: &RunPaths) -> Result<FactValues, Refusal> {
        Ok(vec![(String::from("weather_identity"), Value::String(Self::identity(fields, paths)?))])
    }

    /// `WeatherConfig.design_temperature_facts`: the design condition the place is heated for, verbatim.
    ///
    /// # Errors
    /// A `ValueError` refusal if the configuration does not carry the field.
    pub fn design_temperature_facts(
        fields: &Fields,
        _ctx: &SizingContext,
        _paths: &RunPaths,
    ) -> Result<FactValues, Refusal> {
        let value = fields.value("heating_reference_temperature_in_celsius")?.clone();
        Ok(vec![(String::from("heating_reference_temperature_in_celsius"), value)])
    }
}

/// `WeatherConfig._is_under` and `os.path.relpath`: the source's path below the inputs tree, or its basename.
fn relative_or_basename(inputs: &str, source: &str) -> String {
    let directory = Path::new(inputs);
    let path = Path::new(source);
    if is_under(directory, path) {
        let relative = path.strip_prefix(directory).map_or(Path::new("."), |rest| rest);
        let text = relative.to_string_lossy().replace('\\', "/");
        return if text.is_empty() { String::from(".") } else { text };
    }
    basename(source)
}

/// `os.path.commonpath([directory, path]) == directory`, on the two paths' components.
fn is_under(directory: &Path, path: &Path) -> bool {
    let mut path_parts = path.components();
    for left in directory.components() {
        match path_parts.next() {
            Some(right) if right == left => continue,
            _ => return false,
        }
    }
    true
}

/// `os.path.basename`: the text after the last `/`, which is also `PurePath(...).name` on POSIX.
fn basename(path: &str) -> String {
    path.rsplit('/').next().map_or_else(|| path.to_string(), str::to_string)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    /// A weather file below the inputs tree contributes the directories that identify its dataset family.
    #[test]
    fn identity_keeps_the_path_relative_to_the_inputs_tree() {
        let fields: Fields = serde_json::from_value(json!({
            "location": "Station",
            "data_source": "DWD_TRY",
            "source_path": "/inputs/weather/dataset/station",
        }))
        .expect("a configuration");
        let paths = RunPaths::new("/inputs", "/results", "/inputs/cache", "/work");
        assert_eq!(
            WeatherConfig::identity(&fields, &paths).expect("an identity"),
            "Station/DWD_TRY/weather/dataset/station"
        );
    }

    /// A file outside the inputs tree contributes only its basename, not a machine-specific directory.
    #[test]
    fn identity_outside_the_inputs_tree_keeps_only_the_basename() {
        let fields: Fields = serde_json::from_value(json!({
            "location": "Station",
            "data_source": "DWD_TRY",
            "source_path": "/elsewhere/dataset/station",
        }))
        .expect("a configuration");
        let paths = RunPaths::new("/inputs", "/results", "/inputs/cache", "/work");
        assert_eq!(WeatherConfig::identity(&fields, &paths).expect("an identity"), "Station/DWD_TRY/station");
    }
}
