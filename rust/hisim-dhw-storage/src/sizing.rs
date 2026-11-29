//! `hisim/config/sizing.py`: the wire form of `SimpleDHWStorageConfig`'s two sizable fields and the checks that
//! refuse a configuration which still needs sizing.
//!
//! A whole component's configuration is realized for the run, so both fields are resolved. Python still decodes it
//! with `SimpleDHWStorageConfig.from_dict` (`_sizable_decoder`), checks it centrally in `Component.__init__`
//! (`auto_fields`) and reads the two fields through `concrete` in `build()` and `__init__`. This module mirrors that
//! sequence, so a hand-over whose configuration is not realized fails with the same Python exception class.

use hisim_twin::Refusal;
use serde_json::Value;

use crate::loadtypes::InstallationLocation;

/// `_AutoSize.WIRE_SPELLING`: the word a configuration writes for a field that still needs sizing.
pub const AUTO_SPELLING: &str = "AUTO";

/// `SimpleDHWStorageConfig.VOLUME_LAW.describe()`: how the volume's sizing law spells itself in a refusal.
pub const VOLUME_LAW: &str = "250.0 * Size.NUMBER_OF_APARTMENTS.at_least(1)";

/// `Size.TECHNICAL_ROOM_LOCATION.describe()`: how the location's sizing law spells itself in a refusal.
pub const LOCATION_LAW: &str = "Size.TECHNICAL_ROOM_LOCATION";

/// One field `auto_fields` finds unresolved, with the law that would size it.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct UnresolvedField {
    /// The configuration field's name.
    pub name: &'static str,
    /// `SizingLaw.describe()` of the law that would compute it.
    pub law: &'static str,
}

/// `Component.__init__`: refuse a configuration whose sizable fields are not all resolved.
///
/// The refusal lists every unresolved field in the dataclass's order, with its law, as
/// `describe_auto_fields` writes them. `SimpleDHWStorageConfig` has exactly two sized fields: the volume first,
/// the installation location second.
///
/// # Errors
/// A `ConfigSizingError` refusal naming the component, the number of unresolved fields and their laws.
pub fn check_resolved(component_name: &str, unresolved: &[UnresolvedField]) -> Result<(), Refusal> {
    if unresolved.is_empty() {
        return Ok(());
    }
    let lines =
        unresolved.iter().map(|field| format!("  {}  <-  {}", field.name, field.law)).collect::<Vec<_>>().join("\n");
    Err(Refusal::new(
        "ConfigSizingError",
        format!(
            "The config of component '{component_name}' (SimpleDHWStorageConfig) still requires sizing in {} \
             field(s):\n{lines}\nCall .resolve(ctx) with a SizingContext or set the fields explicitly -- for an \
             identity field, from its provider, e.g. config.weather_identity = my_weather_config.identity().",
            unresolved.len()
        ),
    ))
}

/// `hisim.config.sizing.concrete`: return a sizable field's value, refusing the unresolved `AUTO` sentinel.
///
/// # Errors
/// A `ConfigSizingError` refusal naming the field, where Python's `concrete` raises.
pub fn concrete<T: Copy>(value: Option<T>, name: &str) -> Result<T, Refusal> {
    value.ok_or_else(|| {
        Refusal::new(
            "ConfigSizingError",
            format!("expected a concrete value, got the unresolved {AUTO_SPELLING} for {name}."),
        )
    })
}

/// Whether a wire value is the `AUTO` sentinel: `_sizable_decoder` maps a missing field's default and the word
/// `AUTO` to it, and `auto_fields` calls `_needs_sizing` on the result.
pub fn is_auto(value: Option<&Value>) -> bool {
    match value {
        None => true,
        Some(Value::String(text)) => text == AUTO_SPELLING,
        _ => false,
    }
}

/// `_is_vacuous`: a `None` (JSON `null`) or a blank string can never be a resolved size.
pub fn is_vacuous(value: Option<&Value>) -> bool {
    match value {
        None | Some(Value::Null) => true,
        Some(Value::String(text)) => text.trim().is_empty(),
        _ => false,
    }
}

/// `SimpleDHWStorageConfig.from_dict`: decode the non-sized float field `heat_transfer_coefficient...`.
///
/// A missing field takes the dataclass's default, 0.36 W/(m² K). `dataclasses_json` coerces a numeric string to a
/// float; a `null` stays `None` and Python's multiplication by the surface then raises `TypeError`. A Python `bool`
/// is an `int` in this arithmetic.
///
/// # Errors
/// A `TypeError` refusal for a value Python cannot multiply by the tank's surface, or a `ValueError` refusal for a
/// string that is not a number.
pub fn decode_float_field(value: Option<&Value>, default: f64, key: &str) -> Result<f64, Refusal> {
    let Some(value) = value else {
        return Ok(default);
    };
    match value {
        Value::Null => {
            Err(Refusal::new("TypeError", "unsupported operand type(s) for *: 'NoneType' and 'float'".to_string()))
        }
        Value::Bool(flag) => Ok(if *flag { 1.0 } else { 0.0 }),
        Value::Number(number) => number.as_f64().ok_or_else(|| wrong_type(key, value)),
        Value::String(text) => text
            .parse::<f64>()
            .map_err(|_| Refusal::value_error(format!("could not convert string to float: {}.", py_str_repr(text)))),
        other => Err(Refusal::new(
            "TypeError",
            format!("unsupported operand type(s) for *: '{}' and 'float'", json_type_name(other)),
        )),
    }
}

/// `_sizable_decoder` of `volume_heating_water_storage_in_liter`: a float's wire form, or `None` while unresolved.
///
/// The field has no `value_type`, so its decoder passes a number through untouched; `AUTO`, a missing field, `null`
/// and a blank string all count as unresolved for `auto_fields`. A non-blank string reaches `build`, where Python's
/// `density * "..."` raises `TypeError`.
///
/// # Errors
/// A `TypeError` refusal for a wire value Python's multiplication of the density cannot use.
pub fn decode_sized_volume(value: Option<&Value>) -> Result<Option<f64>, Refusal> {
    if is_auto(value) || is_vacuous(value) {
        return Ok(None);
    }
    let value = value.ok_or_else(|| Refusal::value_error("The configuration has no volume.".to_string()))?;
    match value {
        Value::Bool(flag) => Ok(Some(if *flag { 1.0 } else { 0.0 })),
        Value::Number(number) => number.as_f64().map(Some).ok_or_else(|| wrong_type("volume", value)),
        Value::String(_) => {
            Err(Refusal::new("TypeError", "can't multiply sequence by non-int of type 'float'".to_string()))
        }
        other => Err(Refusal::new(
            "TypeError",
            format!("can't multiply sequence by non-int of type 'float' ({})", json_type_name(other)),
        )),
    }
}

/// `_sizable_decoder` of `installation_location`: an `InstallationLocation` member, or `None` while unresolved.
///
/// The decoder accepts an enum member's name and its value, maps `AUTO` to the sentinel and leaves `null` as `None`
/// (both unresolved). Every other spelling is refused with Python's message, which lists the accepted words.
///
/// # Errors
/// A `ValueError` refusal naming the spelling and the members of `InstallationLocation` the decoder accepts.
pub fn decode_sized_location(value: Option<&Value>) -> Result<Option<InstallationLocation>, Refusal> {
    if is_auto(value) {
        return Ok(None);
    }
    let Some(value) = value else {
        return Ok(None);
    };
    if matches!(value, Value::Null) {
        return Ok(None);
    }
    let Some(text) = value.as_str() else {
        return Err(invalid_location(&python_repr(value)));
    };
    InstallationLocation::from_name(text).map(Some).map_err(|_| invalid_location(&py_str_repr(text)))
}

/// The refusal of `_sizable_decoder` for an enum spelling that names no member.
fn invalid_location(spelling: &str) -> Refusal {
    Refusal::value_error(format!(
        "SimpleDHWStorageConfig.installation_location is set to {spelling}, which names no member of \
         InstallationLocation; write one of HEATED_ZONE ('heated_zone'), UNHEATED_SPACE ('unheated_space'), \
         OUTDOORS ('outdoors'), or {AUTO_SPELLING}."
    ))
}

/// Python's `repr` of a short string, for a decoder's refusal.
pub fn py_str_repr(text: &str) -> String {
    format!("'{}'", text.replace('\\', "\\\\").replace('\'', "\\'"))
}

/// Python's `repr` of a JSON value that is not a string, for a decoder's refusal.
fn python_repr(value: &Value) -> String {
    match value {
        Value::Null => "None".to_string(),
        Value::Bool(flag) => if *flag { "True" } else { "False" }.to_string(),
        Value::String(text) => py_str_repr(text),
        other => other.to_string(),
    }
}

/// The Python type name of a JSON value a float multiplication refuses.
fn json_type_name(value: &Value) -> &'static str {
    match value {
        Value::Array(_) => "list",
        Value::Object(_) => "dict",
        _ => "object",
    }
}

/// The refusal of a JSON number `serde_json` cannot read as an f64.
fn wrong_type(key: &str, value: &Value) -> Refusal {
    Refusal::value_error(format!("The configuration's {key} should be a number, got {value}."))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A wire value of a sizable field that is not a number must keep Python's exception class.
    #[test]
    fn a_sized_volume_string_is_refused_as_python_refuses_the_multiplication() {
        let error = decode_sized_volume(Some(&Value::String("250".to_string()))).expect_err("not a number");
        assert_eq!(error.class_name, "TypeError");
        assert_eq!(error.message, "can't multiply sequence by non-int of type 'float'");
    }

    /// The AUTO sentinel, a missing field, null and a blank string are all unresolved sizes.
    #[test]
    fn every_form_of_an_unresolved_volume_keeps_the_field_unset() {
        for value in [
            None,
            Some(Value::Null),
            Some(Value::String(AUTO_SPELLING.to_string())),
            Some(Value::String("  ".to_string())),
        ] {
            assert_eq!(decode_sized_volume(value.as_ref()).expect("unresolved"), None);
        }
    }

    /// A blank string names no enum member: the decoder refuses it before the central sizing check sees it.
    #[test]
    fn a_blank_location_is_refused_by_the_decoder_not_left_unresolved() {
        let error = decode_sized_location(Some(&Value::String(String::new()))).expect_err("not a member");
        assert_eq!(error.class_name, "ValueError");
        assert_eq!(
            error.message,
            "SimpleDHWStorageConfig.installation_location is set to '', which names no member of \
             InstallationLocation; write one of HEATED_ZONE ('heated_zone'), UNHEATED_SPACE ('unheated_space'), \
             OUTDOORS ('outdoors'), or AUTO."
        );
    }

    /// Both unresolved fields appear in Python's order, with their laws, in one ConfigSizingError.
    #[test]
    fn the_central_sizing_check_names_every_unresolved_field_in_order() {
        let error = check_resolved(
            "DHWStorage",
            &[
                UnresolvedField { name: "volume_heating_water_storage_in_liter", law: VOLUME_LAW },
                UnresolvedField { name: "installation_location", law: LOCATION_LAW },
            ],
        )
        .expect_err("two unresolved fields");
        assert_eq!(error.class_name, "ConfigSizingError");
        assert!(error.message.contains("still requires sizing in 2 field(s):"), "{error}");
        assert!(error.message.contains(&format!("volume_heating_water_storage_in_liter  <-  {VOLUME_LAW}")), "{error}");
        assert!(error.message.contains(&format!("installation_location  <-  {LOCATION_LAW}")), "{error}");
        assert!(check_resolved("DHWStorage", &[]).is_ok());
    }

    /// The whole ConfigSizingError message is Python's, including the law's spelling: a hidden difference in the
    /// message would make a refused configuration look like another failure.
    #[test]
    fn the_sizing_refusal_repeats_pythons_message() {
        let error = check_resolved(
            "DHWStorage",
            &[UnresolvedField { name: "volume_heating_water_storage_in_liter", law: VOLUME_LAW }],
        )
        .expect_err("one unresolved field");
        assert_eq!(
            error.message,
            "The config of component 'DHWStorage' (SimpleDHWStorageConfig) still requires sizing in 1 \
             field(s):\n  volume_heating_water_storage_in_liter  <-  250.0 * \
             Size.NUMBER_OF_APARTMENTS.at_least(1)\nCall .resolve(ctx) with a SizingContext or set the fields \
             explicitly -- for an identity field, from its provider, e.g. config.weather_identity = \
             my_weather_config.identity()."
        );
    }

    /// `concrete` refuses the sentinel instead of substituting a plausible volume.
    #[test]
    fn concrete_refuses_an_unresolved_value() {
        let error: Result<f64, Refusal> = concrete(None, "volume_heating_water_storage_in_liter");
        assert_eq!(error.expect_err("unresolved").class_name, "ConfigSizingError");
        assert_eq!(concrete(Some(250.0), "volume").expect("a volume"), 250.0);
    }
}
