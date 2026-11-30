//! hplib 1.9's `get_parameters` bit for bit: every recorded generic fit, refusal and named model's first row.

#![allow(clippy::expect_used, clippy::unwrap_used)] // A missing recorded field is a broken test fixture, not a twin error.

use hisim_heat_pump::hplib::get_parameters;
use serde_json::{Map, Value};

/// A Python `float.hex()` spelling, or `nan`, as the exact binary64 it denotes.
fn python_hex(text: &str) -> f64 {
    if text == "nan" {
        return f64::NAN;
    }
    if text == "inf" {
        return f64::INFINITY;
    }
    if text == "-inf" {
        return f64::NEG_INFINITY;
    }
    let (negative, unsigned) = match text.strip_prefix('-') {
        Some(rest) => (true, rest),
        None => (false, text),
    };
    let hexadecimal = unsigned.strip_prefix("0x").unwrap_or_else(|| panic!("{text} is not a hex float"));
    let (mantissa, exponent_text) = hexadecimal.split_once('p').unwrap_or_else(|| panic!("{text} has no exponent"));
    let exponent: i32 = exponent_text.parse().unwrap_or_else(|_error| panic!("{text} has no integer exponent"));
    let (integer, fraction) = mantissa.split_once('.').unwrap_or((mantissa, ""));
    let digits = format!("{integer}{fraction}");
    let significand = u64::from_str_radix(&digits, 16).unwrap_or_else(|_error| panic!("{text} has no hex mantissa"));
    let value = significand as f64 * 2.0_f64.powi(exponent - 4 * fraction.len() as i32);
    if negative {
        -value
    } else {
        value
    }
}

/// One parameter field's bits, with a NaN recorded without a payload or sign.
fn assert_same_bits(actual: f64, expected_text: &str, label: &str) {
    if expected_text == "nan" {
        assert!(actual.is_nan(), "{label}: expected a NaN, got {actual}");
        return;
    }
    let expected = python_hex(expected_text);
    assert_eq!(actual.to_bits(), expected.to_bits(), "{label}: expected {expected_text}, got {:x}", actual.to_bits());
}

/// Every generic case: the fields of a successful fit, or the recorded exception's class and message.
fn check_generic(cases: &[Value]) {
    for case in cases {
        let group = case["group"].as_i64().expect("a group");
        let t_in = case["t_in"].as_i64().expect("a source temperature");
        let t_out = case["t_out"].as_i64().expect("an outlet temperature");
        let p_th = case["p_th"].as_i64().expect("a thermal power");
        let label = format!("Generic({group}, {t_in}, {t_out}, {p_th})");
        let result = get_parameters("Generic", group, t_in, t_out, p_th);
        if let Some(error) = case.get("error") {
            let refusal = result.expect_err(&format!("{label} should refuse"));
            assert_eq!(refusal.class_name, error.as_str().expect("a class"), "{label}");
            assert_eq!(refusal.message, case["message"].as_str().expect("a message"), "{label}");
            continue;
        }
        let parameters = result.unwrap_or_else(|error| panic!("{label} should fit: {error}"));
        let fields = case["result"].as_object().expect("recorded fields");
        for (field, expected) in fields {
            let actual = parameters.field(field).unwrap_or_else(|| panic!("{label} has no field {field}"));
            assert_same_bits(actual, expected.as_str().expect("a hex float"), &format!("{label} {field}"));
        }
    }
}

/// Every named model: the first matching database row's fields, including the NaN of an empty cell.
fn check_models(models: &Map<String, Value>) {
    for (model, fields) in models {
        let parameters = get_parameters(model, 0, 0, 0, 0)
            .unwrap_or_else(|error| panic!("the named model {model} should be readable: {error}"));
        for (field, expected) in fields.as_object().expect("recorded fields") {
            let actual = parameters.field(field).unwrap_or_else(|| panic!("{model} has no field {field}"));
            assert_same_bits(actual, expected.as_str().expect("a hex float"), &format!("{model} {field}"));
        }
    }
}

/// Every one of the 4000 generic cases and 505 named models matches hplib 1.9's recorded answer bit for bit.
#[test]
fn every_recorded_get_parameters_case_is_bit_identical() {
    let document: Value =
        serde_json::from_str(include_str!("data/hplib_cases.json")).expect("the recorded cases parse");
    assert_eq!(document["hplib_version"].as_str(), Some("1.9"));
    let generic = document["generic"].as_array().expect("the generic cases");
    let models = document["models"].as_object().expect("the named models");
    assert_eq!(generic.len(), 4000);
    assert_eq!(models.len(), 505);
    check_generic(generic);
    check_models(models);
}
