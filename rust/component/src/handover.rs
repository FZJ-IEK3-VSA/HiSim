//! The hand-over a twin is built from, as `hisim.rust_engine.twins.TwinSpec.handover` writes it.
//!
//! The hand-over is strict JSON: Python writes a NaN or an infinity as `null`. Every value is read through
//! [`Fields`], whose readers fail with the value's path when it is missing or of the wrong type, so a twin never
//! computes with a default that hides a renamed configuration field.

use std::collections::BTreeMap;

use serde::Deserialize;
use serde_json::{Map, Value};

use crate::dynamic_component::{DynamicInput, DynamicOutput, DynamicPorts, InputSource};
use crate::enums::WireEnum;
use crate::refusal::Refusal;
use crate::simulation_parameters::SimulationParameters;
use crate::state::Kind;

/// One component's hand-over.
#[derive(Debug, Clone, Deserialize)]
pub struct Handover {
    /// The twin's registered name, such as `heat_pump`.
    pub twin: String,
    /// The mirrored Python class, `module.ClassName`.
    #[serde(rename = "class")]
    pub class_path: String,
    /// The component's name in the simulation.
    pub component_name: String,
    /// The configuration's Python class, `module.ClassName`.
    pub config_class: String,
    /// The configuration, by field name.
    pub config: Fields,
    /// The simulation's step length, in s.
    pub seconds_per_timestep: i64,
    /// The input names, in the order `simulate` receives the values.
    pub input_names: Vec<String>,
    /// Whether each input, in the same order, is connected to an output.
    pub connected_inputs: Vec<bool>,
    /// The output names, in the order `simulate` answers.
    pub output_names: Vec<String>,
    /// The run's simulation parameters; present exactly in a whole component's hand-over, which carries no
    /// attributes, state paths, state kinds or extra (`hisim.rust_engine.twins`, D18 of the spec).
    #[serde(default)]
    pub simulation_parameters: Option<SimulationParameters>,
    /// A whole dynamic component's grown inputs (`hisim.rust_engine.twins.ports_as_wired`); read them with
    /// [`Handover::dynamic_ports`].
    #[serde(default)]
    pub dynamic_inputs: Option<Vec<DynamicInput>>,
    /// A whole dynamic component's grown outputs; read them with [`Handover::dynamic_ports`].
    #[serde(default)]
    pub dynamic_outputs: Option<Vec<DynamicOutput>>,
    /// What each input of a whole dynamic component reads, in the order of `input_names`; read them with
    /// [`Handover::dynamic_ports`].
    #[serde(default)]
    pub input_sources: Option<Vec<InputSource>>,
    /// The component's scalar attributes after `__init__`, by dotted path; empty for a whole component.
    pub attributes: Fields,
    /// The state paths beyond `state.*` and `previous_state.*` the twin must model.
    pub state_paths: Vec<String>,
    /// The kind of every state path, as Python declares it.
    pub state_types: BTreeMap<String, Kind>,
    /// The sim repository's entries the component declares it reads (D20 of the engine spec), as the run's repository
    /// held them when the hand-over was written: the weather's key digest for the PV, for example. A hand-over written
    /// before D20, or for a component that reads none, has none.
    #[serde(default)]
    pub repository: BTreeMap<String, serde_json::Value>,
    /// What the class adds to the common hand-over, such as hplib's parameter row.
    #[serde(flatten)]
    pub extra: Fields,
}

impl Handover {
    /// Parse a hand-over's JSON text.
    ///
    /// # Errors
    /// A `ValueError` refusal if the text is not a hand-over, or if its port lists disagree in length.
    pub fn parse(json: &str) -> Result<Self, Refusal> {
        let handover: Handover = serde_json::from_str(json)
            .map_err(|error| Refusal::value_error(format!("The hand-over is not readable: {error}.")))?;
        if handover.connected_inputs.len() != handover.input_names.len() {
            return Err(Refusal::value_error(format!(
                "The hand-over of {} names {} inputs but says for {} whether they are connected.",
                handover.component_name,
                handover.input_names.len(),
                handover.connected_inputs.len()
            )));
        }
        if let Some(sources) = &handover.input_sources {
            if sources.len() != handover.input_names.len() {
                return Err(Refusal::value_error(format!(
                    "The hand-over of {} names {} inputs but the sources of {}.",
                    handover.component_name,
                    handover.input_names.len(),
                    sources.len()
                )));
            }
        }
        Ok(handover)
    }

    /// A whole dynamic component's ports as wired: its grown inputs and outputs and what every input reads.
    ///
    /// # Errors
    /// A `ValueError` refusal if the hand-over carries them not: it was written for a twin of the step, or for a
    /// component that is not a `DynamicComponent`.
    pub fn dynamic_ports(&self) -> Result<DynamicPorts<'_>, Refusal> {
        match (&self.dynamic_inputs, &self.dynamic_outputs, &self.input_sources) {
            (Some(inputs), Some(outputs), Some(sources)) => Ok(DynamicPorts { inputs, outputs, sources }),
            _ => Err(Refusal::value_error(format!(
                "The hand-over of {} carries no dynamic_inputs, dynamic_outputs and input_sources: it was not written \
                 for a whole dynamic component.",
                self.component_name
            ))),
        }
    }

    /// The simulation parameters of a whole component's hand-over.
    ///
    /// # Errors
    /// A `ValueError` refusal if the hand-over carries none: it was written for a twin of the step, not for a whole
    /// component.
    pub fn parameters(&self) -> Result<&SimulationParameters, Refusal> {
        self.simulation_parameters.as_ref().ok_or_else(|| {
            Refusal::value_error(format!(
                "The hand-over of {} carries no simulation_parameters: it was written for a twin of the step, not for \
                 a whole component.",
                self.component_name
            ))
        })
    }

    /// One of the sim repository's entries the component declares it reads (D20).
    ///
    /// # Errors
    /// A `KeyError` refusal, as Python's `SimRepository.get_entry` raises, if the hand-over does not carry the entry:
    /// the component's twin entry does not declare it among its reads, or nothing published it before the hand-over
    /// was written.
    pub fn repository_entry(&self, key: &str) -> Result<&serde_json::Value, Refusal> {
        self.repository.get(key).ok_or_else(|| {
            Refusal::new(
                "KeyError",
                format!(
                    "The hand-over of {} carries no sim repository entry '{key}': its twin entry must declare it among \
                     its reads, and a component that publishes it must prepare first.",
                    self.component_name
                ),
            )
        })
    }

    /// A text entry of the sim repository the component declares it reads (D20), such as a cache key's digest.
    ///
    /// # Errors
    /// A `KeyError` refusal if the hand-over does not carry the entry; a `TypeError` refusal if it is not text.
    pub fn repository_text(&self, key: &str) -> Result<&str, Refusal> {
        self.repository_entry(key)?.as_str().ok_or_else(|| {
            Refusal::new(
                "TypeError",
                format!("The sim repository entry '{key}' of {} is not text.", self.component_name),
            )
        })
    }

    /// Check that the hand-over declares each of a record's state paths with the kind the record holds it in.
    ///
    /// # Errors
    /// A `ValueError` refusal naming the first path that is missing or has another kind; a Python field
    /// re-annotated from int to float then fails at construction instead of drifting in the last bits.
    pub fn check_state_kinds(&self, prefix: &str, fields: &[(&str, Kind)]) -> Result<(), Refusal> {
        for (name, kind) in fields {
            let path = format!("{prefix}{name}");
            match self.state_types.get(&path) {
                Some(declared) if declared == kind => {}
                declared => {
                    return Err(Refusal::value_error(format!(
                        "The twin holds {path} as {kind:?}, but the hand-over declares it as {declared:?}."
                    )))
                }
            }
        }
        Ok(())
    }
}

/// A JSON object of the hand-over (the configuration, the attributes, an extra), read by key.
///
/// A key is the dotted path for the attributes (`state.time_on_heating`) and the field name for the configuration.
#[derive(Debug, Clone, Default, Deserialize)]
#[serde(transparent)]
pub struct Fields(Map<String, Value>);

impl Fields {
    /// The raw value under a key.
    ///
    /// # Errors
    /// A `ValueError` refusal if the key is missing.
    pub fn value(&self, key: &str) -> Result<&Value, Refusal> {
        self.0.get(key).ok_or_else(|| Refusal::value_error(format!("The hand-over has no value for {key}.")))
    }

    /// Set the value under a key, as Python assigns a configuration attribute (`config.lifetime_in_years = ...`).
    pub fn set(&mut self, key: &str, value: Value) {
        self.0.insert(key.to_owned(), value);
    }

    /// Whether the object holds a key.
    pub fn contains(&self, key: &str) -> bool {
        self.0.contains_key(key)
    }

    /// The keys and values, in key order.
    pub fn entries(&self) -> impl Iterator<Item = (&String, &Value)> {
        self.0.iter()
    }

    /// A finite or non-finite number; `null` is not accepted (use [`Fields::f64_or_nan`] or [`Fields::optional_f64`]).
    ///
    /// # Errors
    /// A `ValueError` refusal if the key is missing or not a number.
    pub fn f64(&self, key: &str) -> Result<f64, Refusal> {
        let value = self.value(key)?;
        value.as_f64().ok_or_else(|| wrong_type(key, "a number", value))
    }

    /// A number, where `null` stands for a NaN (strict JSON's spelling of it).
    ///
    /// # Errors
    /// A `ValueError` refusal if the key is missing or neither a number nor `null`.
    pub fn f64_or_nan(&self, key: &str) -> Result<f64, Refusal> {
        match self.value(key)? {
            Value::Null => Ok(f64::NAN),
            value => value.as_f64().ok_or_else(|| wrong_type(key, "a number or null", value)),
        }
    }

    /// A number Python may leave `None`.
    ///
    /// # Errors
    /// A `ValueError` refusal if the key is missing or neither a number nor `null`.
    pub fn optional_f64(&self, key: &str) -> Result<Option<f64>, Refusal> {
        match self.value(key)? {
            Value::Null => Ok(None),
            value => value.as_f64().map(Some).ok_or_else(|| wrong_type(key, "a number or null", value)),
        }
    }

    /// An integer (a Python `int`, or a float with an integral value).
    ///
    /// # Errors
    /// A `ValueError` refusal if the key is missing or not an integral number.
    pub fn i64(&self, key: &str) -> Result<i64, Refusal> {
        let value = self.value(key)?;
        integral(value).ok_or_else(|| wrong_type(key, "an integer", value))
    }

    /// A boolean.
    ///
    /// # Errors
    /// A `ValueError` refusal if the key is missing or not a boolean.
    pub fn bool(&self, key: &str) -> Result<bool, Refusal> {
        let value = self.value(key)?;
        value.as_bool().ok_or_else(|| wrong_type(key, "a boolean", value))
    }

    /// A string, such as an enum's value.
    ///
    /// # Errors
    /// A `ValueError` refusal if the key is missing or not a string.
    pub fn str(&self, key: &str) -> Result<&str, Refusal> {
        let value = self.value(key)?;
        value.as_str().ok_or_else(|| wrong_type(key, "a string", value))
    }

    /// A Python `str` enum's wire spelling, as `dataclasses_json` and `hisim/config/sizing.py` decode it.
    ///
    /// `E` implements [`WireEnum`] with the spellings Python's decoder accepts; a spelling that names no member is
    /// refused with the Python `ValueError` of that decoder, naming the accepted ones. The reader has validated the
    /// configuration before the hand-over was written, so this is a mapping, not another validation of the run.
    ///
    /// # Errors
    /// A `ValueError` refusal if the key is missing, is not a string, or names no member of `E`.
    pub fn wire_enum<E: WireEnum>(&self, key: &str) -> Result<E, Refusal> {
        let wire = self.str(key)?;
        E::from_wire(wire).ok_or_else(|| {
            Refusal::value_error(format!(
                "The configuration's {key} is set to '{wire}', which names no member of {}; write one of {}.",
                E::PYTHON_NAME,
                E::accepted_wire_spellings()
            ))
        })
    }

    /// A nested object, such as an extra of the hand-over.
    ///
    /// # Errors
    /// A `ValueError` refusal if the key is missing or not an object.
    pub fn fields(&self, key: &str) -> Result<Fields, Refusal> {
        match self.value(key)? {
            Value::Object(map) => Ok(Fields(map.clone())),
            value => Err(wrong_type(key, "an object", value)),
        }
    }
}

/// A JSON number's integral value: an int, or a float whose value is a whole number.
pub(crate) fn integral(value: &Value) -> Option<i64> {
    value.as_i64().or_else(|| {
        value
            .as_f64()
            .filter(|number| number.fract() == 0.0 && number.abs() < 9.007_199_254_740_992e15)
            .map(|number| number as i64)
    })
}

/// The refusal for a value of the wrong JSON type.
fn wrong_type(key: &str, expected: &str, value: &Value) -> Refusal {
    Refusal::value_error(format!("The hand-over's {key} should be {expected}, got {value}."))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn fields(json: &str) -> Fields {
        serde_json::from_str(json).expect("an object")
    }

    /// D20: a hand-over without `repository` (one written before D20, or for a component that reads none) carries
    /// no entry, and a read of one is Python's `KeyError`; a declared entry is read back as written, and a text read of
    /// an entry that is no text is a `TypeError`, not an empty string.
    #[test]
    fn the_repository_entries_are_the_declared_reads_only() {
        let plain = Handover::parse(include_str!("../tests/handover_example.json")).expect("parses");
        assert!(plain.repository.is_empty());
        let missing = plain.repository_entry("weather_series_artifact_key").expect_err("no entry");
        assert_eq!(missing.class_name, "KeyError");
        assert!(missing.message.contains("weather_series_artifact_key"), "{missing}");

        let mut value: Value = serde_json::from_str(include_str!("../tests/handover_example.json")).expect("example");
        value["repository"] = serde_json::json!({"weather_series_artifact_key": "abc", "year": 2021});
        let handover = Handover::parse(&value.to_string()).expect("parses");
        assert_eq!(handover.repository_text("weather_series_artifact_key").expect("text"), "abc");
        assert_eq!(handover.repository_entry("year").expect("number"), &serde_json::json!(2021));
        assert_eq!(handover.repository_text("year").expect_err("not text").class_name, "TypeError");
        assert!(!handover.extra.contains("repository"), "the repository is no extra of the class");
    }

    /// A default for a missing value would hide a configuration field renamed in Python.
    #[test]
    fn a_missing_key_fails_with_its_name() {
        let error = fields("{}").f64("minimum_thermal_output_power_in_watt").expect_err("missing");
        assert!(error.message.contains("minimum_thermal_output_power_in_watt"), "{error}");
    }

    /// Strict JSON writes a NaN as null; reading it as 0 or as None would change the arithmetic.
    #[test]
    fn null_is_a_nan_or_a_none_only_where_asked() {
        let object = fields(r#"{"x": null, "y": 2, "z": 2.5, "b": true, "s": "air"}"#);
        assert!(object.f64("x").is_err());
        assert!(object.f64_or_nan("x").expect("nan").is_nan());
        assert_eq!(object.optional_f64("x").expect("none"), None);
        assert_eq!(object.f64("y").expect("int as float"), 2.0);
        assert_eq!(object.i64("y").expect("int"), 2);
        assert!(object.i64("z").is_err());
        assert!(object.bool("b").expect("bool"));
        assert!(object.bool("y").is_err());
        assert_eq!(object.str("s").expect("str"), "air");
    }

    /// The committed example hand-over must parse, with its class extras kept apart from the common keys.
    #[test]
    fn the_example_handover_parses_with_its_extras() {
        let handover = Handover::parse(include_str!("../tests/handover_example.json")).expect("parses");
        assert_eq!(handover.input_names.len(), handover.connected_inputs.len());
        assert!(handover.extra.contains("scop_calibration_factors"));
        assert!(!handover.extra.contains("config"));
        assert_eq!(handover.state_types.get("state.time_on_heating"), Some(&Kind::Int));
        assert_eq!(handover.state_types.get("state.on_off_previous"), Some(&Kind::Float));
    }

    /// A whole dynamic component reads its grown ports and the far end of every wire, typed.
    #[test]
    fn a_dynamic_components_ports_as_wired_are_read() {
        let mut value: Value = serde_json::from_str(include_str!("../tests/handover_example.json")).expect("example");
        value["dynamic_inputs"] = serde_json::json!([{"field_name": "Input_Battery_DischargingPower_1",
            "load_type": "ELECTRICITY", "unit": "WATT",
            "source_object_name": "Battery", "source_field_name": "DischargingPower", "weight": 999,
            "tags": ["InandOutputType.ELECTRICITY_PRODUCTION"]}]);
        value["dynamic_outputs"] = serde_json::json!([]);
        let inputs = value["input_names"].as_array().expect("names").len();
        let unconnected = serde_json::json!({"source_object_name": null, "source_field_name": null,
            "load_type": null, "unit": null, "energy_port": null});
        let mut sources = vec![unconnected; inputs];
        sources[0] = serde_json::json!({"source_object_name": "Battery", "source_field_name": "DischargingPower",
            "load_type": "ELECTRICITY", "unit": "WATT",
            "energy_port": {"role": "PRODUCTION", "carrier": "ELECTRICITY", "environment": null, "negated": true}});
        value["input_sources"] = Value::Array(sources);
        let handover = Handover::parse(&value.to_string()).expect("a whole dynamic hand-over");
        let ports = handover.dynamic_ports().expect("ports as wired");
        assert!(ports.inputs[0].has_tag("InandOutputType.ELECTRICITY_PRODUCTION"));
        assert_eq!(ports.inputs[0].weight, 999);
        assert!(ports.sources[0].energy_port.as_ref().is_some_and(|port| port.negated && port.role == "PRODUCTION"));
        assert!(ports.sources[1].energy_port.is_none());
        assert!(!handover.extra.contains("input_sources"), "typed, not an extra");

        value["input_sources"] = serde_json::json!([]);
        assert_eq!(Handover::parse(&value.to_string()).expect_err("too few sources").class_name, "ValueError");
        let plain = Handover::parse(include_str!("../tests/handover_example.json")).expect("example");
        assert_eq!(plain.dynamic_ports().expect_err("not dynamic").class_name, "ValueError");
    }

    /// An enum's unknown wire spelling must fail at construction, naming every spelling Python accepts.
    #[test]
    fn an_unknown_wire_spelling_names_the_accepted_ones() {
        #[derive(Debug, Clone, Copy, PartialEq, Eq)]
        enum Example {
            HeatedZone,
        }
        impl crate::enums::WireEnum for Example {
            const PYTHON_NAME: &'static str = "InstallationLocation";
            const MEMBERS: &'static [Self] = &[Self::HeatedZone];
            fn wire_member(self) -> crate::enums::WireEnumMember<Self> {
                crate::enums::WireEnumMember::new("HEATED_ZONE", "heated_zone", &["HEATED_ZONE", "heated_zone"], self)
            }
        }
        let object = fields(r#"{"location": "cellar"}"#);
        let error = object.wire_enum::<Example>("location").expect_err("not a member");
        assert_eq!(error.class_name, "ValueError");
        assert!(error.message.contains("cellar"), "{error}");
        assert!(error.message.contains("HEATED_ZONE, heated_zone"), "{error}");
        assert_eq!(object.wire_enum::<Example>("missing").expect_err("missing").class_name, "ValueError");
        let named = fields(r#"{"location": "HEATED_ZONE"}"#);
        assert_eq!(named.wire_enum::<Example>("location").expect("a member"), Example::HeatedZone);
    }

    /// A twin whose field kinds drift from Python's annotations must fail at construction.
    #[test]
    fn state_kinds_are_checked_against_the_handover() {
        let handover = Handover::parse(include_str!("../tests/handover_example.json")).expect("parses");
        assert!(handover.check_state_kinds("state.", &[("time_on_heating", Kind::Int)]).is_ok());
        assert!(handover.check_state_kinds("state.", &[("time_on_heating", Kind::Float)]).is_err());
        assert!(handover.check_state_kinds("state.", &[("no_such_field", Kind::Int)]).is_err());
    }

    /// A long decimal Python's `repr` wrote reads back as the same binary64: serde_json's fast parser is off by one ULP
    /// on such numbers unless `float_roundtrip` is on, which a twin's arithmetic would carry into its bits.
    #[test]
    fn a_long_decimal_reads_back_as_the_float_python_wrote() {
        for written in ["201.81934079999994", "248793.59999999998", "0.30000000000000004"] {
            let fields: Fields = serde_json::from_str(&format!("{{\"value\": {written}}}")).expect("fields");
            let expected: f64 = written.parse().expect("Rust's own exact parser");
            assert_eq!(fields.f64("value").expect("a float").to_bits(), expected.to_bits(), "{written}");
        }
    }
}
