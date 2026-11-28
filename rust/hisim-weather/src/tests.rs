//! Unit tests of the details the component harness cannot name: which output each series feeds, the unset outputs of
//! a second or forced pass, strict JSON's `null`, the bits of unusual values, the class of a refused step and hand-over,
//! and the one state path outside a state record.

use hisim_twin::{Handover, Outputs, Refusal, StateValue, Step, Twin};
use serde_json::{json, Value};

use crate::weather::LAST_TIMESTEP_WITH_UPDATE;
use crate::WeatherTwin;

/// A hand-over of a weather with a two-timestep window, named as `hisim.rust_engine.twins.weather_extra` writes it.
/// Each series holds a different number at each row, so a series read at the wrong output is visible.
fn base_handover() -> Value {
    json!({
        "twin": "weather",
        "class": "hisim.components.weather.Weather",
        "component_name": "Weather",
        "config_class": "hisim.components.weather.config.WeatherConfig",
        "config": {"predictive_control": false},
        "seconds_per_timestep": 900,
        "input_names": [],
        "connected_inputs": [],
        "output_names": [
            "TemperatureOutside", "DirectNormalIrradiance", "DirectNormalIrradianceExtra",
            "DiffuseHorizontalIrradiance", "GlobalHorizontalIrradiance", "Altitude", "Azimuth",
            "ApparentZenith", "WindSpeed", "Pressure", "RelativeHumidity",
            "DailyAverageOutsideTemperatures"
        ],
        "attributes": {"last_timestep_with_update": -1},
        "state_paths": [LAST_TIMESTEP_WITH_UPDATE],
        "state_types": {(LAST_TIMESTEP_WITH_UPDATE): "int"},
        "publishes_a_forecast": false,
        "temperature_list": [1.0, 11.0],
        "dni_list": [2.0, 12.0],
        "dniextra_list": [3.0, 13.0],
        "dhi_list": [4.0, 14.0],
        "ghi_list": [5.0, 15.0],
        "altitude_list": [6.0, 16.0],
        "azimuth_list": [7.0, 17.0],
        "apparent_zenith_list": [8.0, 18.0],
        "wind_speed_list": [9.0, 19.0],
        "pressure_list": [10.0, 20.0],
        "daily_average_outside_temperature_list_in_celsius": [11.0, 21.0],
        "relative_humidity_list_in_percent": [12.0, 22.0]
    })
}

/// A twin and the hand-over it was built from.
fn twin(handover: &Value) -> (WeatherTwin, Handover) {
    let parsed = Handover::parse(&handover.to_string()).expect("a hand-over");
    let twin = WeatherTwin::from_handover(&parsed).expect("a twin");
    (twin, parsed)
}

/// One unforced or forced call of the twin; the weather has no inputs.
fn call(
    twin: &mut WeatherTwin,
    handover: &Handover,
    timestep: i64,
    force_convergence: bool,
) -> Result<Outputs, Refusal> {
    let mut outputs = Outputs::new(handover.output_names.len());
    let step = Step { timestep, force_convergence };
    twin.simulate(step, &[], &mut outputs)?;
    Ok(outputs)
}

/// One output's value by name; `None` for one the step left unset.
fn output(handover: &Handover, outputs: &Outputs, name: &str) -> Option<f64> {
    let position = handover.output_names.iter().position(|candidate| candidate == name).expect("declared output");
    outputs.values()[position]
}

/// A series read at another output's position, or a pressure left in hPa, would disagree on every timestep.
#[test]
fn every_series_feeds_its_output_and_only_pressure_is_scaled() {
    let (mut weather, handover) = twin(&base_handover());
    let first = call(&mut weather, &handover, 0, false).expect("publishes");
    let expected = [
        ("TemperatureOutside", 1.0),
        ("DirectNormalIrradiance", 2.0),
        ("DirectNormalIrradianceExtra", 3.0),
        ("DiffuseHorizontalIrradiance", 4.0),
        ("GlobalHorizontalIrradiance", 5.0),
        ("Altitude", 6.0),
        ("Azimuth", 7.0),
        ("ApparentZenith", 8.0),
        ("WindSpeed", 9.0),
        ("Pressure", 1000.0),
        ("RelativeHumidity", 12.0),
        ("DailyAverageOutsideTemperatures", 11.0),
    ];
    for (name, value) in expected {
        assert_eq!(output(&handover, &first, name), Some(value), "{name}");
    }
    let second = call(&mut weather, &handover, 1, false).expect("publishes");
    assert_eq!(output(&handover, &second, "TemperatureOutside"), Some(11.0));
    assert_eq!(output(&handover, &second, "WindSpeed"), Some(19.0));
    assert_eq!(output(&handover, &second, "Pressure"), Some(2000.0));
    assert_eq!(output(&handover, &second, "RelativeHumidity"), Some(22.0));
}

/// A pass at the timestep last published would republish its row instead of leaving the outputs unset.
#[test]
fn a_second_pass_of_a_timestep_sets_nothing() {
    let (mut weather, handover) = twin(&base_handover());
    let first = call(&mut weather, &handover, 0, false).expect("publishes");
    assert_eq!(output(&handover, &first, "Pressure"), Some(1000.0));
    let second = call(&mut weather, &handover, 0, false).expect("a second pass");
    assert!(second.values().iter().all(Option::is_none), "a second pass published {second:?}");
    weather.save_state();
    weather.restore_state();
    let third = call(&mut weather, &handover, 0, false).expect("a third pass");
    assert!(third.values().iter().all(Option::is_none), "save and restore lost the remembered timestep");
    assert_eq!(weather.get_state(), vec![(LAST_TIMESTEP_WITH_UPDATE.to_string(), StateValue::Int(0))]);
    let next = call(&mut weather, &handover, 1, false).expect("publishes the next timestep");
    assert_eq!(output(&handover, &next, "Pressure"), Some(2000.0));
}

/// A forced pass would publish a row or advance the remembered timestep, so the next free pass would set nothing.
#[test]
fn a_forced_pass_sets_nothing_and_does_not_count_as_published() {
    let (mut weather, handover) = twin(&base_handover());
    let forced = call(&mut weather, &handover, 0, true).expect("a forced pass");
    assert!(forced.values().iter().all(Option::is_none), "a forced pass published {forced:?}");
    assert_eq!(weather.get_state(), vec![(LAST_TIMESTEP_WITH_UPDATE.to_string(), StateValue::Int(-1))]);
    let free = call(&mut weather, &handover, 0, false).expect("a free pass");
    assert_eq!(output(&handover, &free, "Pressure"), Some(1000.0));
    let forced = call(&mut weather, &handover, 1, true).expect("a forced pass at a new timestep");
    assert!(forced.values().iter().all(Option::is_none), "a forced pass published {forced:?}");
    assert_eq!(weather.get_state(), vec![(LAST_TIMESTEP_WITH_UPDATE.to_string(), StateValue::Int(0))]);
    let free = call(&mut weather, &handover, 1, false).expect("a free pass");
    assert_eq!(output(&handover, &free, "Pressure"), Some(2000.0));
}

/// Strict JSON writes a NaN as `null`; reading it as zero or as a missing value would change the published row.
#[test]
fn a_null_in_a_series_is_read_as_a_nan() {
    let mut handover = base_handover();
    handover["temperature_list"] = json!([null, 11.0]);
    handover["pressure_list"] = json!([null, 20.0]);
    let (mut weather, parsed) = twin(&handover);
    let first = call(&mut weather, &parsed, 0, false).expect("publishes");
    assert!(output(&parsed, &first, "TemperatureOutside").expect("published").is_nan());
    assert!(output(&parsed, &first, "Pressure").expect("published").is_nan());
    let second = call(&mut weather, &parsed, 1, false).expect("publishes");
    assert_eq!(output(&parsed, &second, "TemperatureOutside"), Some(11.0));
    assert_eq!(output(&parsed, &second, "Pressure"), Some(2000.0));
}

/// Huge, subnormal and signed-zero values must keep their bits; only the huge pressure overflows as Python's does.
#[test]
fn unusual_values_keep_their_bits_and_the_pressure_overflows() {
    let mut handover = base_handover();
    handover["temperature_list"] = json!([5e-324, -0.0]);
    handover["pressure_list"] = json!([1.7e308, -5e-324]);
    let (mut weather, parsed) = twin(&handover);
    let first = call(&mut weather, &parsed, 0, false).expect("publishes");
    assert_eq!(output(&parsed, &first, "TemperatureOutside").expect("published").to_bits(), 5e-324_f64.to_bits());
    assert_eq!(output(&parsed, &first, "Pressure"), Some(f64::INFINITY));
    let second = call(&mut weather, &parsed, 1, false).expect("publishes");
    assert_eq!(output(&parsed, &second, "TemperatureOutside").expect("published").to_bits(), (-0.0_f64).to_bits());
    assert_eq!(output(&parsed, &second, "Pressure").expect("published").to_bits(), (-5e-324_f64 * 100.0).to_bits());
}

/// serde_json's default float parser can lose the last bit; the hand-over's floats must arrive exactly as written.
#[test]
fn a_series_keeps_every_bit_of_a_handover_float() {
    let mut handover = base_handover();
    handover["temperature_list"] = json!([16.991666666666667, 1.0]);
    let (mut weather, parsed) = twin(&handover);
    let first = call(&mut weather, &parsed, 0, false).expect("publishes");
    assert_eq!(
        output(&parsed, &first, "TemperatureOutside").expect("published").to_bits(),
        16.991666666666667_f64.to_bits()
    );
}

/// A step past the window would either panic on an index or publish a partial row before refusing.
#[test]
fn a_timestep_past_the_window_is_refused_with_nothing_published() {
    let (mut weather, handover) = twin(&base_handover());
    let mut outputs = Outputs::new(handover.output_names.len());
    let refusal =
        weather.simulate(Step { timestep: 2, force_convergence: false }, &[], &mut outputs).expect_err("refuses");
    assert_eq!(refusal.class_name, "IndexError", "{refusal}");
    assert!(outputs.values().iter().all(Option::is_none), "a refused step published {outputs:?}");
    assert_eq!(weather.get_state(), vec![(LAST_TIMESTEP_WITH_UPDATE.to_string(), StateValue::Int(-1))]);

    call(&mut weather, &handover, 0, false).expect("publishes");
    let mut outputs = Outputs::new(handover.output_names.len());
    let refusal =
        weather.simulate(Step { timestep: 2, force_convergence: false }, &[], &mut outputs).expect_err("refuses");
    assert_eq!(refusal.class_name, "IndexError", "{refusal}");
    assert!(outputs.values().iter().all(Option::is_none), "a refused step published {outputs:?}");
    assert_eq!(weather.get_state(), vec![(LAST_TIMESTEP_WITH_UPDATE.to_string(), StateValue::Int(0))]);
    let refusal = call(&mut weather, &handover, -1, false).expect_err("refuses a negative timestep");
    assert_eq!(refusal.class_name, "IndexError", "{refusal}");
}

/// The two early returns precede the series lookup: a repeated or forced timestep past the window does not index.
#[test]
fn a_repeated_or_forced_pass_does_not_index_the_window() {
    let (mut weather, handover) = twin(&base_handover());
    weather.set_state(LAST_TIMESTEP_WITH_UPDATE, &StateValue::Int(5)).expect("an int fits");
    let repeated = call(&mut weather, &handover, 5, false).expect("a repeated timestep");
    assert!(repeated.values().iter().all(Option::is_none), "a repeated timestep published {repeated:?}");
    let forced = call(&mut weather, &handover, 6, true).expect("a forced timestep");
    assert!(forced.values().iter().all(Option::is_none), "a forced timestep published {forced:?}");
    assert_eq!(weather.get_state(), vec![(LAST_TIMESTEP_WITH_UPDATE.to_string(), StateValue::Int(5))]);
}

/// A forecasting weather writes into the simulation repository, which no twin can reach: it is refused at build time.
#[test]
fn a_forecasting_weather_is_refused_with_not_implemented_error() {
    let mut handover = base_handover();
    handover["publishes_a_forecast"] = json!(true);
    let parsed = Handover::parse(&handover.to_string()).expect("a hand-over");
    let refusal = WeatherTwin::from_handover(&parsed).expect_err("refuses");
    assert_eq!(refusal.class_name, "NotImplementedError", "{refusal}");
    assert!(refusal.message.contains("forecast"), "{refusal}");
}

/// A missing series, a mistyped row and a state path re-annotated as a float must fail at construction, not default.
#[test]
fn a_broken_handover_is_refused_with_value_error() {
    let mut handover = base_handover();
    handover.as_object_mut().expect("an object").remove("dni_list");
    let parsed = Handover::parse(&handover.to_string()).expect("a hand-over");
    let refusal = WeatherTwin::from_handover(&parsed).expect_err("refuses");
    assert_eq!(refusal.class_name, "ValueError", "{refusal}");
    assert!(refusal.message.contains("dni_list"), "{refusal}");

    let mut handover = base_handover();
    handover["pressure_list"] = json!("not a series");
    let parsed = Handover::parse(&handover.to_string()).expect("a hand-over");
    let refusal = WeatherTwin::from_handover(&parsed).expect_err("refuses");
    assert_eq!(refusal.class_name, "ValueError", "{refusal}");

    let mut handover = base_handover();
    handover["azimuth_list"] = json!([0.0, "not a number"]);
    let parsed = Handover::parse(&handover.to_string()).expect("a hand-over");
    let refusal = WeatherTwin::from_handover(&parsed).expect_err("refuses");
    assert_eq!(refusal.class_name, "ValueError", "{refusal}");
    assert!(refusal.message.contains("azimuth_list[1]"), "{refusal}");

    let mut handover = base_handover();
    handover["state_types"][LAST_TIMESTEP_WITH_UPDATE] = json!("float");
    let parsed = Handover::parse(&handover.to_string()).expect("a hand-over");
    let refusal = WeatherTwin::from_handover(&parsed).expect_err("refuses");
    assert_eq!(refusal.class_name, "ValueError", "{refusal}");
}

/// A trace sets the remembered timestep before a call and reads it after; its kind stays Python's `int`.
#[test]
fn the_state_path_is_set_and_read_as_an_int() {
    let (mut weather, handover) = twin(&base_handover());
    weather.set_state(LAST_TIMESTEP_WITH_UPDATE, &StateValue::Int(1)).expect("an int fits");
    let repeated = call(&mut weather, &handover, 1, false).expect("a repeated timestep");
    assert!(repeated.values().iter().all(Option::is_none), "the trace's state was not used");
    let next = call(&mut weather, &handover, 2, false).expect_err("past the window");
    assert_eq!(next.class_name, "IndexError");
    assert_eq!(weather.get_state(), vec![(LAST_TIMESTEP_WITH_UPDATE.to_string(), StateValue::Int(1))]);
    weather.set_state("state.no_such_field", &StateValue::Float(2.0)).expect("an unknown path is ignored");
    let refusal = weather.set_state(LAST_TIMESTEP_WITH_UPDATE, &StateValue::Float(0.5)).expect_err("no int");
    assert_eq!(refusal.class_name, "ValueError", "{refusal}");
}
