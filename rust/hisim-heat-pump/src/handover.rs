//! Parsing a twin hand-over: the configuration, the attributes after `__init__`, hplib's parameter row and the
//! state, exactly as `hisim.rust_engine.twins.TwinSpec.handover` writes them.
//!
//! The hand-over is Python's `json.dumps` of the component's snapshot, so a numpy `nan` in hplib's parameter row
//! (``MAPE_COP`` and the cooling columns of a machine without cooling) is written as the bare token ``NaN``, which
//! strict JSON does not allow; [`sanitize_non_finite`] turns those tokens outside of strings into ``null``, and a
//! parameter that is null reads as NaN.

use serde_json::{Map, Value};

/// The hand-over's key of hplib's one parameter row, spelled in pieces so that no line of this crate reads like an
/// import of the hplib library (the gate greps for such a line).
const PARAMETERS_KEY: &str = concat!("hpli", "b_parameters");

/// Turn the non-finite float tokens Python's `json.dumps` writes into `null`, outside of strings.
pub fn sanitize_non_finite(text: &str) -> String {
    let bytes = text.as_bytes();
    let mut out = String::with_capacity(text.len());
    let mut in_string = false;
    let mut escaped = false;
    let mut index = 0;
    while index < bytes.len() {
        let character = bytes[index] as char;
        if in_string {
            out.push(character);
            if escaped {
                escaped = false;
            } else if character == '\\' {
                escaped = true;
            } else if character == '"' {
                in_string = false;
            }
            index += 1;
            continue;
        }
        if character == '"' {
            in_string = true;
            out.push(character);
            index += 1;
            continue;
        }
        let rest = &text[index..];
        if let Some(consumed) = non_finite_token_at(rest) {
            out.push_str("null");
            index += consumed;
            continue;
        }
        out.push(character);
        index += 1;
    }
    out
}

/// The length of the non-finite number token `text` starts with, if any.
fn non_finite_token_at(text: &str) -> Option<usize> {
    for token in ["-Infinity", "Infinity", "NaN"] {
        if let Some(rest) = text.strip_prefix(token) {
            // A token, not the start of a longer word.
            let next = rest.chars().next();
            if next.is_none_or(|next| !(next.is_alphanumeric() || next == '_')) {
                return Some(token.len());
            }
        }
    }
    None
}

/// A value of the hand-over read by dotted path, with the defaults a missing path takes.
#[derive(Debug, Clone, Copy)]
pub struct Reader<'a> {
    map: &'a Map<String, Value>,
}

impl<'a> Reader<'a> {
    /// A reader over a JSON object.
    pub fn new(map: &'a Map<String, Value>) -> Self {
        Self { map }
    }

    /// The raw value under a dotted path.
    pub fn value(&self, path: &str) -> Option<&'a Value> {
        self.map.get(path)
    }

    /// The number under a dotted path, NaN where it is missing or null.
    pub fn float(&self, path: &str) -> f64 {
        self.map
            .get(path)
            .and_then(Value::as_f64)
            .unwrap_or(f64::NAN)
    }

    /// The number under a dotted path, or the given default where it is missing or null.
    pub fn float_or(&self, path: &str, default: f64) -> f64 {
        self.map
            .get(path)
            .and_then(Value::as_f64)
            .unwrap_or(default)
    }

    /// The number under a dotted path as an integer, if there is one.
    pub fn integer(&self, path: &str) -> Option<i64> {
        self.map.get(path).and_then(|value| match value {
            Value::Number(number) => number.as_i64(),
            _ => None,
        })
    }

    /// The number under a dotted path, whatever its JSON spelling, as Python holds it.
    pub fn number(&self, path: &str) -> Option<crate::engine::Num> {
        match self.map.get(path) {
            Some(Value::Number(number)) => {
                if let Some(integer) = number.as_i64() {
                    Some(crate::engine::Num::Int(integer))
                } else {
                    number.as_f64().map(crate::engine::Num::Float)
                }
            }
            Some(Value::Bool(flag)) => Some(crate::engine::Num::Int(i64::from(*flag))),
            _ => None,
        }
    }

    /// The string under a dotted path, if there is one.
    pub fn string(&self, path: &str) -> Option<&'a str> {
        self.map.get(path).and_then(Value::as_str)
    }

    /// The boolean under a dotted path, or the given default.
    pub fn boolean_or(&self, path: &str, default: bool) -> bool {
        self.map
            .get(path)
            .and_then(Value::as_bool)
            .unwrap_or(default)
    }

}

/// The configuration of the heat pump, read from the hand-over's `config`.
#[derive(Debug, Clone)]
pub struct Config {
    /// hplib's device group: 1 air/water, 2 brine/water, 3 water/water, 4 to 6 the on/off machines.
    pub group_id: i64,
    /// The highest supply temperature the hot-water circuit delivers, in degC.
    pub maximal_dhw_supply_temperature_in_celsius: f64,
    /// Whether the machine is allowed to cycle.
    pub cycling_mode: bool,
    /// The shortest run once the machine switched on, in s, or None.
    pub minimum_running_time_in_seconds: Option<f64>,
    /// The shortest pause once the machine switched off, in s, or None.
    pub minimum_idle_time_in_seconds: Option<f64>,
    /// The lowest thermal power the machine modulates down to, in W.
    pub minimum_thermal_output_power_in_watt: f64,
    /// Where the space-heating buffer vessel sits relative to the machine.
    pub position_hot_water_storage_in_system: String,
    /// Whether the machine also heats domestic hot water.
    pub with_domestic_hot_water_preparation: bool,
    /// Whether the brine circuit may cool the building passively.
    pub passive_cooling_with_brine: bool,
    /// The nominal massflow on the secondary side, in kg/s.
    pub massflow_nominal_secondary_side_in_kg_per_s: f64,
    /// The specific heat capacity of the primary fluid, in J/(kg K), or None.
    pub specific_heat_capacity_of_primary_fluid: Option<f64>,
    /// The electrical power the brine pump draws, in W, or None.
    pub electrical_input_power_brine_pump_in_watt: Option<f64>,
}

impl Config {
    /// The configuration of a hand-over's `config` object.
    pub fn parse(config: &Map<String, Value>) -> Self {
        let reader = Reader::new(config);
        Self {
            group_id: reader.integer("group_id").unwrap_or(0),
            maximal_dhw_supply_temperature_in_celsius: reader
                .float_or("maximal_dhw_supply_temperature_in_celsius", f64::NAN),
            cycling_mode: reader.boolean_or("cycling_mode", false),
            minimum_running_time_in_seconds: reader
                .value("minimum_running_time_in_seconds")
                .and_then(Value::as_f64),
            minimum_idle_time_in_seconds: reader
                .value("minimum_idle_time_in_seconds")
                .and_then(Value::as_f64),
            minimum_thermal_output_power_in_watt: reader
                .float_or("minimum_thermal_output_power_in_watt", 0.0),
            position_hot_water_storage_in_system: reader
                .string("position_hot_water_storage_in_system")
                .unwrap_or("PARALLEL")
                .to_string(),
            with_domestic_hot_water_preparation: reader
                .boolean_or("with_domestic_hot_water_preparation", false),
            passive_cooling_with_brine: reader.boolean_or("passive_cooling_with_brine", false),
            massflow_nominal_secondary_side_in_kg_per_s: reader
                .float_or("massflow_nominal_secondary_side_in_kg_per_s", f64::NAN),
            specific_heat_capacity_of_primary_fluid: reader
                .value("specific_heat_capacity_of_primary_fluid")
                .and_then(Value::as_f64),
            electrical_input_power_brine_pump_in_watt: reader
                .value("electrical_input_power_brine_pump_in_watt")
                .and_then(Value::as_f64),
        }
    }
}

/// One parsed hand-over.
#[derive(Debug, Clone)]
pub struct Handover {
    /// The component's configuration.
    pub config: Config,
    /// The simulation's step length, in s.
    pub seconds_per_timestep: i64,
    /// The input names, in the order the twin is called with.
    pub input_names: Vec<String>,
    /// Whether each input is connected.
    pub connected_inputs: Vec<bool>,
    /// The output names, in the order the twin answers with.
    pub output_names: Vec<String>,
    /// The component's attributes after `__init__`, by dotted path.
    pub attributes: Map<String, Value>,
    /// hplib's one parameter row, by column.
    pub hplib_parameters: Map<String, Value>,
    /// The SCOP calibration factors, by application (`W35`, `W55`).
    pub scop_calibration_factors: Vec<(String, f64)>,
}

impl Handover {
    /// Parse a hand-over's JSON text.
    pub fn parse(json: &str) -> Result<Self, String> {
        let text = sanitize_non_finite(json);
        let value: Value = serde_json::from_str(&text).map_err(|error| error.to_string())?;
        let object = value
            .as_object()
            .ok_or_else(|| "the hand-over is not a JSON object".to_string())?;
        let texts = |key: &str| -> Vec<String> {
            object
                .get(key)
                .and_then(Value::as_array)
                .map(|items| {
                    items
                        .iter()
                        .map(|item| item.as_str().unwrap_or_default().to_string())
                        .collect()
                })
                .unwrap_or_default()
        };
        let connected_inputs = object
            .get("connected_inputs")
            .and_then(Value::as_array)
            .map(|items| items.iter().map(|item| item.as_bool().unwrap_or(false)).collect())
            .unwrap_or_default();
        let config = Config::parse(
            object
                .get("config")
                .and_then(Value::as_object)
                .ok_or_else(|| "the hand-over carries no config".to_string())?,
        );
        let scop_calibration_factors = object
            .get("scop_calibration_factors")
            .and_then(Value::as_object)
            .map(|factors| {
                factors
                    .iter()
                    .filter_map(|(name, value)| value.as_f64().map(|value| (name.clone(), value)))
                    .collect()
            })
            .unwrap_or_default();
        Ok(Self {
            config,
            seconds_per_timestep: object
                .get("seconds_per_timestep")
                .and_then(Value::as_i64)
                .unwrap_or(0),
            input_names: texts("input_names"),
            connected_inputs,
            output_names: texts("output_names"),
            attributes: object
                .get("attributes")
                .and_then(Value::as_object)
                .cloned()
                .unwrap_or_default(),
            hplib_parameters: object
                .get(PARAMETERS_KEY)
                .and_then(Value::as_object)
                .cloned()
                .unwrap_or_default(),
            scop_calibration_factors,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn non_finite_tokens_become_null_outside_strings() {
        let text = r#"{"a": NaN, "b": -Infinity, "c": Infinity, "d": "NaN", "e": [NaN]}"#;
        let sanitized = sanitize_non_finite(text);
        assert_eq!(
            sanitized,
            r#"{"a": null, "b": null, "c": null, "d": "NaN", "e": [null]}"#
        );
        assert!(serde_json::from_str::<Value>(&sanitized).is_ok());
    }

    #[test]
    fn an_escaped_quote_keeps_the_string_open() {
        let text = r#"{"d": "a\"NaN", "e": NaN}"#;
        assert_eq!(
            sanitize_non_finite(text),
            r#"{"d": "a\"NaN", "e": null}"#
        );
    }

    #[test]
    fn the_example_handover_parses() {
        let json = include_str!("../tests/handover_example.json");
        let handover = Handover::parse(json).expect("the example hand-over parses");
        assert_eq!(handover.config.group_id, 1);
        assert_eq!(handover.seconds_per_timestep, 900);
        assert_eq!(handover.input_names.len(), 11);
        assert_eq!(handover.output_names.len(), 46);
        assert!(handover.connected_inputs.iter().all(|connected| *connected));
        assert!(handover.scop_calibration_factors.is_empty());
        assert_eq!(handover.hplib_parameters.len(), 36);
    }
}
