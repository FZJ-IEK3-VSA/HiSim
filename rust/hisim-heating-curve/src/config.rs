//! `HeatingCurveControllerConfig` and `HeatDistributionSystemType` of `hisim/components/heating_curve.py`, read from
//! the resolved configuration a whole component's hand-over carries.
//!
//! Python's `dataclasses_json` decodes the four `sized_field`s with the wire codec of `hisim/config/sizing.py`, and
//! `Component.__init__` refuses a configuration that still holds `AUTO`, `None` or a blank string in one of them.
//! `HeatingCurveController.__init__` then reads each field through `float(concrete(...))`. This module keeps that
//! order and those refusals: an unresolved field is a `ConfigSizingError`, an unknown emitter is the wire decoder's
//! `ValueError`, and a value Python's `float` cannot convert keeps its `ValueError` or `TypeError` class.
//!
//! A strict-JSON `null` in a numeric field is a NaN, as `hisim/rust_engine/twins.py` writes every non-finite float;
//! the component's finite-temperature check refuses it. The component identity is validated as `ComponentID` and
//! `hisim/config/names.py` validate it, so a configuration Python declines there is declined here too.

use hisim_twin::numbers::py_float_repr;
use hisim_twin::{Fields, Refusal};
use serde_json::Value;

/// `hisim.config.sizing._AutoSize.WIRE_SPELLING`: the wire spelling of a field that still needs sizing.
const AUTO_WIRE_SPELLING: &str = "AUTO";
/// The Python configuration class named in a sizing refusal.
const CONFIG_CLASS: &str = "HeatingCurveControllerConfig";
/// `HeatingCurveControllerConfig.component_id`: the structured identity of the component.
const COMPONENT_ID_FIELD: &str = "component_id";
/// `HeatingCurveControllerConfig.set_heating_threshold_outside_temperature_in_celsius`: the heating threshold, in °C.
pub const THRESHOLD_FIELD: &str = "set_heating_threshold_outside_temperature_in_celsius";
/// `HeatingCurveControllerConfig.heat_distribution_system_type`: the emitter the curve is drawn for.
pub const EMITTER_FIELD: &str = "heat_distribution_system_type";
/// `HeatingCurveControllerConfig.heating_reference_temperature_in_celsius`: the design day, in °C.
pub const DESIGN_DAY_FIELD: &str = "heating_reference_temperature_in_celsius";
/// `HeatingCurveControllerConfig.set_heating_temperature_for_building_in_celsius`: the room set temperature, in °C.
pub const ROOM_FIELD: &str = "set_heating_temperature_for_building_in_celsius";
/// `HEATING_THRESHOLD_LAW`'s description, as `hisim.config.sizing.describe_auto_fields` prints it.
const THRESHOLD_LAW: &str = "heating_threshold_for(Size.HEATING_LOAD_IN_WATT / Size.CONDITIONED_FLOOR_AREA_IN_M2)";
/// The emitter type's sizing law, as `describe_auto_fields` prints it.
const EMITTER_LAW: &str = "Size.HEAT_DISTRIBUTION_SYSTEM_TYPE";
/// The design day's sizing law, as `describe_auto_fields` prints it.
const DESIGN_DAY_LAW: &str = "Size.HEATING_REFERENCE_TEMPERATURE_IN_CELSIUS";
/// The room set temperature's sizing law, as `describe_auto_fields` prints it.
const ROOM_LAW: &str = "Size.SET_HEATING_TEMPERATURE_IN_CELSIUS";
/// The enum's accepted wire spellings, in the order Python's `HeatDistributionSystemType.__members__` declares them.
const EMITTER_SPELLINGS: &str = "RADIATOR, FLOORHEATING, LOW_TEMPERATURE_RADIATOR";

/// `HeatDistributionSystemType`: the emitter that hands the circuit's heat to the room.
///
/// Every member carries its own name as its serialized value. Only member identity is meaningful; no ordinal is used.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum HeatDistributionSystemType {
    /// `HeatDistributionSystemType.RADIATOR`: a radiator, 70/55 °C on the design day.
    Radiator,
    /// `HeatDistributionSystemType.FLOORHEATING`: a floor heating, 35/28 °C on the design day.
    FloorHeating,
    /// `HeatDistributionSystemType.LOW_TEMPERATURE_RADIATOR`: a low-temperature radiator, 55/45 °C.
    LowTemperatureRadiator,
}

impl HeatDistributionSystemType {
    /// `hisim.config.sizing._sizable_decoder`: decode a resolved enum field from its wire value.
    ///
    /// A missing field, `"AUTO"` or `null` leaves the field unresolved, as Python's `AUTO` sentinel or `None` does;
    /// the central sizing check refuses it. Every other value must name one of the enum's members exactly.
    ///
    /// # Errors
    /// A `ValueError` refusal if the value names no member of `HeatDistributionSystemType`.
    pub fn from_wire(value: Option<&Value>) -> Result<Option<Self>, Refusal> {
        match value {
            None | Some(Value::Null) => Ok(None),
            Some(Value::String(text)) if text == AUTO_WIRE_SPELLING => Ok(None),
            Some(Value::String(text)) => match text.as_str() {
                "FLOORHEATING" => Ok(Some(Self::FloorHeating)),
                "LOW_TEMPERATURE_RADIATOR" => Ok(Some(Self::LowTemperatureRadiator)),
                "RADIATOR" => Ok(Some(Self::Radiator)),
                _ => Err(unknown_member(&python_string_repr(text))),
            },
            Some(other) => Err(unknown_member(&python_repr(other))),
        }
    }
}

/// `HeatingCurveControllerConfig`: the four resolved fields the heating curve's `__init__` reads.
///
/// The component identity is checked but not held: the step computes with the temperatures and the emitter type.
/// The sizing laws of the configuration class stay Python's; a whole component's configuration is already resolved.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct HeatingCurveControllerConfig {
    /// The daily mean outside temperature above which space heating stops, in °C.
    pub set_heating_threshold_outside_temperature_in_celsius: f64,
    /// The emitter the curve is drawn for.
    pub heat_distribution_system_type: HeatDistributionSystemType,
    /// The outside temperature of the design day, in °C.
    pub heating_reference_temperature_in_celsius: f64,
    /// The room temperature the building is heated to, in °C.
    pub set_heating_temperature_for_building_in_celsius: f64,
}

impl HeatingCurveControllerConfig {
    /// Read the resolved configuration from a hand-over's `config`, in Python's decoding and construction order.
    ///
    /// `ComponentID` is validated first, then the enum field's wire decoder, then `Component.__init__`'s check that
    /// no sized field still needs sizing. The three temperatures are then read as `float(concrete(...))` in the order
    /// `HeatingCurveController.__init__` assigns them: design day, room, threshold. Their finite and design-day
    /// checks belong to that constructor and are made by [`crate::heating_curve::HeatingCurveTwin`]'s `from_handover`.
    ///
    /// # Errors
    /// A `KeyError`, `AttributeError` or `ValueError` refusal for an invalid identity or emitter, a
    /// `ConfigSizingError` refusal for an unresolved field, or the `ValueError`/`TypeError` of Python's `float`.
    pub fn from_fields(fields: &Fields, component_name: &str) -> Result<Self, Refusal> {
        check_component_id(fields)?;
        let threshold = raw(fields, THRESHOLD_FIELD)?;
        let emitter = raw(fields, EMITTER_FIELD)?;
        let design_day = raw(fields, DESIGN_DAY_FIELD)?;
        let room = raw(fields, ROOM_FIELD)?;
        let emitter_type = HeatDistributionSystemType::from_wire(emitter)?;

        let mut unresolved = Vec::new();
        if is_unresolved(threshold) {
            unresolved.push((THRESHOLD_FIELD, THRESHOLD_LAW));
        }
        if emitter_type.is_none() {
            unresolved.push((EMITTER_FIELD, EMITTER_LAW));
        }
        if is_unresolved(design_day) {
            unresolved.push((DESIGN_DAY_FIELD, DESIGN_DAY_LAW));
        }
        if is_unresolved(room) {
            unresolved.push((ROOM_FIELD, ROOM_LAW));
        }
        if !unresolved.is_empty() {
            return Err(sizing_refusal(component_name, &unresolved));
        }

        let heating_reference_temperature_in_celsius = concrete_float(fields, DESIGN_DAY_FIELD)?;
        let set_heating_temperature_for_building_in_celsius = concrete_float(fields, ROOM_FIELD)?;
        let set_heating_threshold_outside_temperature_in_celsius = concrete_float(fields, THRESHOLD_FIELD)?;
        let heat_distribution_system_type = match emitter_type {
            Some(emitter_type) => emitter_type,
            None => return Err(sizing_refusal(component_name, &[(EMITTER_FIELD, EMITTER_LAW)])),
        };
        Ok(Self {
            set_heating_threshold_outside_temperature_in_celsius,
            heat_distribution_system_type,
            heating_reference_temperature_in_celsius,
            set_heating_temperature_for_building_in_celsius,
        })
    }
}

/// Read one configuration field's wire value; a missing field carries the `AUTO` default Python declares.
fn raw<'a>(fields: &'a Fields, key: &str) -> Result<Option<&'a Value>, Refusal> {
    if fields.contains(key) {
        Ok(Some(fields.value(key)?))
    } else {
        Ok(None)
    }
}

/// `hisim.config.sizing.auto_fields`: whether one of this configuration's sized fields still needs resolution.
///
/// A strict-JSON `null` is a NaN in a numeric field, not `None`; the enum field's decoder reports `null` as unresolved
/// instead. A missing field has Python's `AUTO` default, and `"AUTO"` and a blank string count as unresolved too.
fn is_unresolved(value: Option<&Value>) -> bool {
    match value {
        None => true,
        Some(Value::String(text)) => text == AUTO_WIRE_SPELLING || text.trim().is_empty(),
        _ => false,
    }
}

/// `Component.__init__`'s central sizing check, with `hisim.config.sizing.describe_auto_fields`'s law lines.
fn sizing_refusal(component_name: &str, unresolved: &[(&str, &str)]) -> Refusal {
    let mut lines = String::new();
    for (field, law) in unresolved {
        lines.push_str(&format!("  {field}  <-  {law}\n"));
    }
    Refusal::new(
        "ConfigSizingError",
        format!(
            "The config of component '{component_name}' ({CONFIG_CLASS}) still requires sizing in {} field(s):\n{lines}\
             Call .resolve(ctx) with a SizingContext or set the fields explicitly -- for an identity field, from its \
             provider, e.g. config.weather_identity = my_weather_config.identity().",
            unresolved.len()
        ),
    )
}

/// `float(concrete(value))` for a resolved numeric configuration field.
///
/// A number or strict-JSON `null` (a NaN) is read by [`Fields::f64_or_nan`]; a string goes through Python's
/// `float`, which accepts surrounding whitespace and underscores between digits; a bool is a real number in Python;
/// an array or object makes `float` raise `TypeError`.
fn concrete_float(fields: &Fields, key: &str) -> Result<f64, Refusal> {
    match fields.value(key)? {
        Value::String(text) => python_float(text),
        Value::Bool(flag) => Ok(if *flag { 1.0 } else { 0.0 }),
        value @ (Value::Array(_) | Value::Object(_)) => Err(Refusal::new(
            "TypeError",
            format!("float() argument must be a string or a real number, not '{}'", python_type_name(value)),
        )),
        _ => fields.f64_or_nan(key),
    }
}

/// Python's `float(text)`, as far as a configuration's numeric strings need it.
fn python_float(text: &str) -> Result<f64, Refusal> {
    let trimmed = text.trim();
    let normalized = remove_number_underscores(trimmed, text)?;
    match normalized.to_ascii_lowercase().as_str() {
        "nan" | "+nan" | "-nan" => Ok(f64::NAN),
        "inf" | "+inf" | "infinity" | "+infinity" => Ok(f64::INFINITY),
        "-inf" | "-infinity" => Ok(f64::NEG_INFINITY),
        _ => match normalized.parse::<f64>() {
            Ok(number) => Ok(number),
            Err(_) => Err(invalid_float(text)),
        },
    }
}

/// Python allows an underscore only between two digits of a float's text.
fn remove_number_underscores(text: &str, original: &str) -> Result<String, Refusal> {
    let characters: Vec<char> = text.chars().collect();
    let mut normalized = String::with_capacity(text.len());
    for (index, character) in characters.iter().enumerate() {
        if *character == '_' {
            let before = index.checked_sub(1).and_then(|position| characters.get(position)).copied();
            let after = characters.get(index + 1).copied();
            match (before, after) {
                (Some(before), Some(after)) if before.is_ascii_digit() && after.is_ascii_digit() => {}
                _ => return Err(invalid_float(original)),
            }
            continue;
        }
        normalized.push(*character);
    }
    Ok(normalized)
}

/// Python's `float` refusal for text it cannot convert.
fn invalid_float(text: &str) -> Refusal {
    Refusal::value_error(format!("could not convert string to float: {}", python_string_repr(text)))
}

/// `_sizable_decoder`'s refusal of a value that names no member of `HeatDistributionSystemType`.
fn unknown_member(repr: &str) -> Refusal {
    Refusal::value_error(format!(
        "HeatingCurveControllerConfig.{EMITTER_FIELD} is set to {repr}, which names no member of \
         HeatDistributionSystemType; write one of {EMITTER_SPELLINGS}, or {AUTO_WIRE_SPELLING}."
    ))
}

/// `ComponentID.from_dict` and `ComponentID.__post_init__`: validate the identity's name fields.
fn check_component_id(fields: &Fields) -> Result<(), Refusal> {
    if !fields.contains(COMPONENT_ID_FIELD) {
        return Err(Refusal::new("KeyError", "'component_id'"));
    }
    let identity = fields.value(COMPONENT_ID_FIELD)?;
    let object = match identity {
        Value::Object(object) => object,
        other => {
            return Err(Refusal::new(
                "AttributeError",
                format!("'{}' object has no attribute 'items'", python_type_name(other)),
            ))
        }
    };
    let name = object.get("name").ok_or_else(|| Refusal::new("KeyError", "'name'"))?;
    check_identifier(name, "component")?;
    for (field, role) in [("building", "building label"), ("unit", "unit label")] {
        if let Some(value) = object.get(field) {
            if !matches!(value, Value::Null) {
                check_identifier(value, role)?;
            }
        }
    }
    check_address_path(object.get("path"))
}

/// `AddressStep.__post_init__`: validate each step of an assembly member's serialized address.
fn check_address_path(path: Option<&Value>) -> Result<(), Refusal> {
    let steps = match path {
        Some(Value::Array(steps)) => steps,
        _ => return Ok(()),
    };
    for step in steps {
        let object = match step {
            Value::Object(object) => object,
            other => {
                return Err(Refusal::new(
                    "AttributeError",
                    format!("'{}' object has no attribute 'items'", python_type_name(other)),
                ))
            }
        };
        let import_key = object.get("import_key").ok_or_else(|| Refusal::new("KeyError", "'import_key'"))?;
        check_identifier(import_key, "import")?;
        if let Some(instance) = object.get("instance") {
            if !matches!(instance, Value::Null) {
                check_identifier(instance, "instance")?;
            }
        }
    }
    Ok(())
}

/// `NameSyntax.require_identifier`: one identity field must be an ASCII HiSim identifier.
fn check_identifier(value: &Value, role: &str) -> Result<(), Refusal> {
    let text = match value {
        Value::String(text) => text,
        other => {
            return Err(Refusal::value_error(format!(
                "'{}' is not a usable {role} name: a name must be a string, not {}.",
                python_display(other),
                python_type_name(other)
            )))
        }
    };
    let problem = if text.is_empty() {
        "a name must not be empty"
    } else if text.chars().any(|character| matches!(character, '*' | '?' | '[' | ']')) {
        "wildcards are not part of this vocabulary"
    } else if text.chars().any(|character| matches!(character, '/' | '\\')) {
        "a name identifies a component, never a path"
    } else if !is_identifier(text) {
        "a name starts with a letter or underscore and continues with letters, digits or underscores"
    } else {
        return Ok(());
    };
    Err(Refusal::value_error(format!("'{}' is not a usable {role} name: {problem}.", python_display(value))))
}

/// `NameSyntax.IDENTIFIER_PATTERN`: a letter or underscore, then letters, digits or underscores.
fn is_identifier(text: &str) -> bool {
    let mut characters = text.chars();
    match characters.next() {
        Some(first) if first.is_ascii_alphabetic() || first == '_' => {}
        _ => return false,
    }
    characters.all(|character| character.is_ascii_alphanumeric() || character == '_')
}

/// Python's `str` of a hand-over JSON value, as `f"'{value}'"` shows it in a name error.
fn python_display(value: &Value) -> String {
    match value {
        Value::String(text) => text.clone(),
        other => python_repr(other),
    }
}

/// Python's `repr` of a hand-over JSON value, as error messages show it.
fn python_repr(value: &Value) -> String {
    match value {
        Value::Null => "None".to_string(),
        Value::Bool(flag) => if *flag { "True" } else { "False" }.to_string(),
        Value::Number(number) => match number.as_i64() {
            Some(integer) => integer.to_string(),
            None => match number.as_f64() {
                Some(number) => py_float_repr(number),
                None => number.to_string(),
            },
        },
        Value::String(text) => python_string_repr(text),
        Value::Array(values) => {
            let items: Vec<String> = values.iter().map(python_repr).collect();
            format!("[{}]", items.join(", "))
        }
        Value::Object(object) => {
            let items: Vec<String> = object
                .iter()
                .map(|(key, value)| format!("{}: {}", python_string_repr(key), python_repr(value)))
                .collect();
            format!("{{{}}}", items.join(", "))
        }
    }
}

/// Python's `repr` of a short string: single quotes unless a single quote in the text asks for double quotes.
fn python_string_repr(text: &str) -> String {
    let quote = if text.contains('\'') && !text.contains('"') { '"' } else { '\'' };
    let mut repr = String::with_capacity(text.len() + 2);
    repr.push(quote);
    for character in text.chars() {
        match character {
            character if character == quote => {
                repr.push('\\');
                repr.push(character);
            }
            '\\' => repr.push_str("\\\\"),
            '\n' => repr.push_str("\\n"),
            '\r' => repr.push_str("\\r"),
            '\t' => repr.push_str("\\t"),
            other if other.is_control() => repr.push_str(&format!("\\x{:02x}", other as u32)),
            other => repr.push(other),
        }
    }
    repr.push(quote);
    repr
}

/// The Python class name a JSON value's type reports in a `float` or attribute error.
fn python_type_name(value: &Value) -> &'static str {
    match value {
        Value::Null => "NoneType",
        Value::Bool(_) => "bool",
        Value::Number(number) if number.is_i64() || number.is_u64() => "int",
        Value::Number(_) => "float",
        Value::String(_) => "str",
        Value::Array(_) => "list",
        Value::Object(_) => "dict",
    }
}
