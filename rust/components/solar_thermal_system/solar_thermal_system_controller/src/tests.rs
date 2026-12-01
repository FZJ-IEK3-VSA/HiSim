//! Properties of the whole component that the harness does not name: the two hysteresis bands, the requested ratio at
//! and below the part-load threshold, a forced pass, an unwired input and every refusal with its Python class.
//!
//! Each case builds the component from a whole hand-over of `/task/handover_example.json`'s shape, with the run's step
//! length and part-load threshold varied. The expected values follow from the laws the Python class states (7 K on,
//! 3 K off, 80 °C and 3 K below it, the ratio 1 for a whole step), not from a recorded output.

use hisim_component::{Component, Handover, Outputs, Refusal, StateValue, Step};
use serde_json::{json, Value};

use crate::part_load::PartLoadRule;
use crate::solar_thermal_system::{
    FullStorageStop, PumpRuns, SolarThermalSystemControllerState, SolarThermalSystemControllerTwin,
    FULL_STORAGE_RESTART_BELOW_MAXIMUM_IN_KELVIN, MAXIMUM_STORAGE_TEMPERATURE_IN_CELSIUS,
    SWITCH_OFF_TEMPERATURE_DIFFERENCE_IN_KELVIN, SWITCH_ON_TEMPERATURE_DIFFERENCE_IN_KELVIN,
};

/// The tank's start temperature of most cases, in °C: far below the stop and the target.
const COLD_TANK_IN_CELSIUS: f64 = 40.0;

/// A whole hand-over of the example's shape, with the run's step length and part-load threshold as a case needs.
fn whole_handover(seconds_per_timestep: i64, part_load_above_seconds: f64) -> Handover {
    Handover::parse(&handover_value(seconds_per_timestep, part_load_above_seconds).to_string())
        .expect("the whole hand-over parses")
}

/// A whole hand-over as a JSON value a test may change before parsing it as a `Handover`.
fn handover_value(seconds_per_timestep: i64, part_load_above_seconds: f64) -> Value {
    json!({
        "twin": "solar_thermal_system_controller",
        "class": "hisim.components.solar_thermal_system.SolarThermalSystemController",
        "component_name": "SolarThermalSystemController",
        "config_class": "hisim.components.solar_thermal_system.SolarThermalSystemControllerConfig",
        "config": {"component_id": {"name": "SolarThermalSystemController", "building": null, "unit": null}},
        "seconds_per_timestep": seconds_per_timestep,
        "input_names": [
            "StorageTemperatureAtStartOfStepInCelsius",
            "CollectorSensorTemperatureAtStartOfStepInCelsius",
            "StorageTemperatureAtEndOfStepInCelsius",
            "ActualPartLoadRatio"
        ],
        "connected_inputs": [true, true, true, true],
        "output_names": ["RequestedPartLoadRatio", "TargetTemperatureInCelsius", "ControlSignalToSolarThermalSystem"],
        "simulation_parameters": {
            "start_date": "2021-01-01T00:00:00", "end_date": "2021-01-02T00:00:00",
            "seconds_per_timestep": seconds_per_timestep, "year": 2021,
            "timesteps": 86400 / seconds_per_timestep, "country": "DE", "weather_year": null,
            "part_load_above_seconds": part_load_above_seconds, "surplus_control": true,
            "multiple_buildings": false
        },
        "repository": {},
        "attributes": {},
        "state_paths": [],
        "state_types": {}
    })
}

/// A component built from a whole hand-over at one step length and threshold.
fn component(seconds_per_timestep: i64, part_load_above_seconds: f64) -> (Handover, SolarThermalSystemControllerTwin) {
    let handover = whole_handover(seconds_per_timestep, part_load_above_seconds);
    let twin = SolarThermalSystemControllerTwin::from_handover(&handover).expect("the interface builds the component");
    (handover, twin)
}

/// One call's inputs, in the hand-over's order; a port the case leaves out reads 0.0.
fn inputs(handover: &Handover, values: &[(&str, f64)]) -> Vec<f64> {
    let mut inputs = vec![0.0; handover.input_names.len()];
    for (name, value) in values {
        let index = handover.input_names.iter().position(|candidate| candidate == name).expect("a declared input");
        inputs[index] = *value;
    }
    inputs
}

/// One `i_simulate` with inputs by port name; its outputs in the hand-over's order, `None` where the pass set none.
fn call(
    twin: &mut SolarThermalSystemControllerTwin,
    handover: &Handover,
    values: &[(&str, f64)],
    force_convergence: bool,
) -> Result<Vec<Option<f64>>, Refusal> {
    let mut outputs = Outputs::new(handover.output_names.len());
    twin.simulate(Step { timestep: 0, force_convergence }, &inputs(handover, values), &mut outputs)?;
    Ok(outputs.values().to_vec())
}

/// One output of a call by its Python field name.
fn output(handover: &Handover, outputs: &[Option<f64>], name: &str) -> Option<f64> {
    let index = handover.output_names.iter().position(|candidate| candidate == name).expect("a declared output");
    outputs[index]
}

/// The four inputs of one pass, with the tank's end temperature and the collector's actual ratio made explicit.
fn point(tank_start: f64, difference_in_kelvin: f64, tank_end: f64, actual_ratio: f64) -> [(&'static str, f64); 4] {
    [
        ("StorageTemperatureAtStartOfStepInCelsius", tank_start),
        ("CollectorSensorTemperatureAtStartOfStepInCelsius", tank_start + difference_in_kelvin),
        ("StorageTemperatureAtEndOfStepInCelsius", tank_end),
        ("ActualPartLoadRatio", actual_ratio),
    ]
}

/// One `pump_runs` request with the tank at 40 °C, the sensor a difference above it and no full-storage stop.
fn pump_request(difference_in_kelvin: f64, pump_ran_in_previous_step: bool) -> PumpRuns {
    PumpRuns {
        collector_sensor_temperature_in_celsius: COLD_TANK_IN_CELSIUS + difference_in_kelvin,
        storage_temperature_at_start_in_celsius: COLD_TANK_IN_CELSIUS,
        full_storage_stop_holds: false,
        pump_ran_in_previous_step,
    }
}

/// A pump that stood switches on only strictly above 7 K, a pump that ran keeps running down to strictly above 3 K,
/// and the full-storage stop stands above both.
#[test]
fn the_switch_differences_are_a_hysteresis_band() {
    assert!(!SolarThermalSystemControllerTwin::pump_runs(&pump_request(
        SWITCH_ON_TEMPERATURE_DIFFERENCE_IN_KELVIN,
        false
    )));
    assert!(SolarThermalSystemControllerTwin::pump_runs(&pump_request(
        SWITCH_ON_TEMPERATURE_DIFFERENCE_IN_KELVIN + 0.01,
        false
    )));
    assert!(!SolarThermalSystemControllerTwin::pump_runs(&pump_request(
        SWITCH_OFF_TEMPERATURE_DIFFERENCE_IN_KELVIN + 0.01,
        false
    )));

    assert!(!SolarThermalSystemControllerTwin::pump_runs(&pump_request(
        SWITCH_OFF_TEMPERATURE_DIFFERENCE_IN_KELVIN,
        true
    )));
    assert!(SolarThermalSystemControllerTwin::pump_runs(&pump_request(
        SWITCH_OFF_TEMPERATURE_DIFFERENCE_IN_KELVIN + 0.01,
        true
    )));
    assert!(SolarThermalSystemControllerTwin::pump_runs(&pump_request(5.0, true)));

    let mut stopped = pump_request(20.0, true);
    stopped.full_storage_stop_holds = true;
    assert!(!SolarThermalSystemControllerTwin::pump_runs(&stopped));
}

/// The saved state chooses the edge: a pump that ran keeps running at 5 K above the tank, stops at 3 K, and one that
/// stood does not start again at 7 K. Each step starts with a save and a restore, as the simulator does.
#[test]
fn the_saved_state_chooses_the_switch_edge_of_the_next_step() {
    let (handover, mut twin) = component(900, 600.0);
    let signal = |outputs: &[Option<f64>]| output(&handover, outputs, "ControlSignalToSolarThermalSystem");
    for (difference, expected) in [(20.0, 1.0), (5.0, 1.0), (3.0, 0.0), (7.0, 0.0)] {
        twin.save_state();
        twin.restore_state();
        let outputs = call(
            &mut twin,
            &handover,
            &point(COLD_TANK_IN_CELSIUS, difference, COLD_TANK_IN_CELSIUS + 1.0, 1.0),
            false,
        )
        .expect("a pass without a refusal");
        assert_eq!(signal(&outputs), Some(expected), "a difference of {difference} K");
    }
}

/// The full-storage stop sets above 80 °C, holds down to strictly above 77 °C and releases at and below 77 °C.
#[test]
fn the_full_storage_stop_holds_down_to_the_restart_temperature() {
    let maximum = MAXIMUM_STORAGE_TEMPERATURE_IN_CELSIUS;
    let restart = maximum - FULL_STORAGE_RESTART_BELOW_MAXIMUM_IN_KELVIN;
    let holds = |temperature_in_celsius, stop_held_in_previous_step| {
        SolarThermalSystemControllerTwin::full_storage_stop_holds(&FullStorageStop {
            storage_temperature_at_start_in_celsius: temperature_in_celsius,
            stop_held_in_previous_step,
        })
    };
    assert!(holds(maximum + 0.01, false));
    assert!(!holds(maximum, false));
    assert!(!holds((restart + maximum) / 2.0, false));

    assert!(holds(maximum + 0.01, true));
    assert!(holds((restart + maximum) / 2.0, true));
    assert!(holds(restart + 0.01, true));
    assert!(!holds(restart, true));
    assert!(!holds(restart - 0.01, true));
    assert!(!holds(maximum - 30.0, true));
}

/// The stop's saved state holds the pump off at 78.5 °C and releases it at 77 °C, even with a hot collector.
#[test]
fn the_saved_stop_holds_the_pump_off_between_its_edges() {
    let (handover, mut twin) = component(900, 600.0);
    let signal = |outputs: &[Option<f64>]| output(&handover, outputs, "ControlSignalToSolarThermalSystem");
    for (temperature_in_celsius, expected) in
        [(MAXIMUM_STORAGE_TEMPERATURE_IN_CELSIUS + 1.0, 0.0), (78.5, 0.0), (77.0, 1.0)]
    {
        twin.save_state();
        let outputs =
            call(&mut twin, &handover, &point(temperature_in_celsius, 20.0, temperature_in_celsius, 1.0), false)
                .expect("a pass without a refusal");
        assert_eq!(signal(&outputs), Some(expected), "a tank that starts at {temperature_in_celsius} °C");
    }
}

/// At and below the part-load threshold a running pump is asked for the whole step and a standing one for nothing,
/// at every step length up to the threshold itself.
#[test]
fn the_requested_ratio_is_one_at_and_below_the_threshold() {
    for (seconds_per_timestep, threshold) in [(60, 600.0), (600, 600.0), (600, 900.0)] {
        let (handover, mut twin) = component(seconds_per_timestep, threshold);
        assert!(!twin.part_load.runs_part_load, "{seconds_per_timestep} s at a {threshold} s threshold");
        let running = call(&mut twin, &handover, &point(COLD_TANK_IN_CELSIUS, 20.0, 90.0, 0.25), false)
            .expect("a whole-step pass");
        assert_eq!(output(&handover, &running, "RequestedPartLoadRatio"), Some(1.0));
        assert_eq!(
            output(&handover, &running, "TargetTemperatureInCelsius"),
            Some(MAXIMUM_STORAGE_TEMPERATURE_IN_CELSIUS)
        );
        assert_eq!(output(&handover, &running, "ControlSignalToSolarThermalSystem"), Some(1.0));
        let standing = call(&mut twin, &handover, &point(COLD_TANK_IN_CELSIUS, -10.0, 90.0, 0.25), false)
            .expect("a pass with the pump off");
        assert_eq!(output(&handover, &standing, "RequestedPartLoadRatio"), Some(0.0));
        assert_eq!(
            output(&handover, &standing, "TargetTemperatureInCelsius"),
            Some(MAXIMUM_STORAGE_TEMPERATURE_IN_CELSIUS)
        );
    }
}

/// Above the threshold the rule follows its line from the tank's start through the end temperature at the actual
/// ratio, and keeps the ratio of an end temperature inside the target band.
#[test]
fn above_the_threshold_the_requested_ratio_follows_the_rule() {
    let (handover, mut twin) = component(900, 600.0);
    assert!(twin.part_load.runs_part_load);
    let tank_start = COLD_TANK_IN_CELSIUS;
    let tank_end = 90.0;
    let actual_ratio = 1.0;
    // The rule's aim is the target plus half the 0.05 K band; with the whole step the line to the end temperature
    // gives r * (aim - start) / (end - start).
    let needed_in_kelvin =
        PartLoadRule::aim_temperature_in_celsius(MAXIMUM_STORAGE_TEMPERATURE_IN_CELSIUS) - tank_start;
    let expected = actual_ratio * needed_in_kelvin / (tank_end - tank_start);
    let outputs = call(&mut twin, &handover, &point(tank_start, 20.0, tank_end, actual_ratio), false)
        .expect("a pass without a refusal");
    assert_eq!(output(&handover, &outputs, "RequestedPartLoadRatio"), Some(expected));

    let inside_band = MAXIMUM_STORAGE_TEMPERATURE_IN_CELSIUS + 0.02;
    let outputs = call(&mut twin, &handover, &point(tank_start, 20.0, inside_band, 0.25), false)
        .expect("a pass without a refusal");
    assert_eq!(output(&handover, &outputs, "RequestedPartLoadRatio"), Some(0.25));
}

/// A forced pass republishes the ratio the collector reported: the signal and, above the threshold, the requested
/// ratio follow it, the target keeps its value, and below the threshold the requested port keeps its value too.
#[test]
fn a_forced_pass_follows_the_reported_ratio() {
    for (seconds_per_timestep, threshold, publishes_ratio) in [(900, 600.0, true), (60, 600.0, false)] {
        let (handover, mut twin) = component(seconds_per_timestep, threshold);
        for (actual_ratio, expected_signal) in [(0.25, 1.0), (0.0, 0.0)] {
            let outputs = call(
                &mut twin,
                &handover,
                &point(COLD_TANK_IN_CELSIUS, 20.0, COLD_TANK_IN_CELSIUS + 1.0, actual_ratio),
                true,
            )
            .expect("a forced pass without a refusal");
            assert_eq!(output(&handover, &outputs, "ControlSignalToSolarThermalSystem"), Some(expected_signal));
            let expected_ratio = if publishes_ratio { Some(actual_ratio) } else { None };
            assert_eq!(output(&handover, &outputs, "RequestedPartLoadRatio"), expected_ratio);
            assert_eq!(output(&handover, &outputs, "TargetTemperatureInCelsius"), None);
        }
    }
}

/// A forced pass also writes the state: the pump ran as reported and the full-storage stop holds above the maximum.
#[test]
fn a_forced_pass_records_the_reported_run_and_the_stop() {
    let (handover, mut twin) = component(900, 600.0);
    call(
        &mut twin,
        &handover,
        &point(MAXIMUM_STORAGE_TEMPERATURE_IN_CELSIUS + 1.0, 20.0, COLD_TANK_IN_CELSIUS, 0.25),
        true,
    )
    .expect("a forced pass without a refusal");
    assert_eq!(
        twin.state.current,
        SolarThermalSystemControllerState { pump_runs: true, full_storage_stop_holds: true }
    );
    call(&mut twin, &handover, &point(COLD_TANK_IN_CELSIUS, -20.0, COLD_TANK_IN_CELSIUS, 0.0), true)
        .expect("a forced pass without a refusal");
    assert_eq!(
        twin.state.current,
        SolarThermalSystemControllerState { pump_runs: false, full_storage_stop_holds: false }
    );
}

/// An unwired input reads 0.0: with an unwired end temperature the tank's temperature did not rise, so the rule
/// asks for the whole step even where the call's value list carries a hot end temperature.
#[test]
fn an_unwired_end_temperature_reads_zero() {
    let mut handover = whole_handover(900, 600.0);
    handover.connected_inputs[2] = false;
    let mut twin =
        SolarThermalSystemControllerTwin::from_handover(&handover).expect("the interface builds the component");
    let outputs = call(&mut twin, &handover, &point(COLD_TANK_IN_CELSIUS, 20.0, 90.0, 1.0), false)
        .expect("a pass without a refusal");
    assert_eq!(output(&handover, &outputs, "RequestedPartLoadRatio"), Some(1.0));
}

/// Every place Python reads and validates an actual ratio refuses a value outside [0, 1] with a `ValueError`; a
/// place that does not read it (a pump that stands, or a whole-step run) does not refuse.
#[test]
fn an_actual_ratio_outside_zero_to_one_is_refused_where_it_is_read() {
    for ratio in [1.5, -0.25, f64::NAN] {
        for (seconds_per_timestep, threshold, runs_part_load) in [(900, 600.0, true), (60, 600.0, false)] {
            let (handover, mut twin) = component(seconds_per_timestep, threshold);
            let forced = call(&mut twin, &handover, &point(COLD_TANK_IN_CELSIUS, -10.0, 50.0, ratio), true)
                .expect_err("a forced pass always reads the actual ratio");
            assert_eq!(forced.class_name, "ValueError", "{ratio} at {seconds_per_timestep} s");
            assert!(
                forced.message.contains("SolarThermalSystemController # ActualPartLoadRatio (actual ratio)"),
                "{forced}"
            );

            let running = call(&mut twin, &handover, &point(COLD_TANK_IN_CELSIUS, 20.0, 50.0, ratio), false);
            if runs_part_load {
                assert_eq!(running.expect_err("the rule reads the actual ratio").class_name, "ValueError");
            } else {
                assert_eq!(
                    output(
                        &handover,
                        &running.expect("a whole-step run never reads the actual ratio"),
                        "RequestedPartLoadRatio"
                    ),
                    Some(1.0)
                );
            }
            let standing = call(&mut twin, &handover, &point(COLD_TANK_IN_CELSIUS, -10.0, 50.0, ratio), false)
                .expect("a standing pump never reads the actual ratio");
            assert_eq!(output(&handover, &standing, "RequestedPartLoadRatio"), Some(0.0));
        }
    }
}

/// The rule's own check refuses a NaN with Python's spelling of it, and a value at either edge of [0, 1] passes.
#[test]
fn the_rules_validation_names_the_ratio_and_python_spells_a_nan() {
    let refusal = PartLoadRule::validated_ratio(f64::NAN, "a ratio").expect_err("a NaN is no fraction");
    assert_eq!(refusal.class_name, "ValueError");
    assert!(refusal.message.contains("a ratio: a part-load ratio is a fraction from 0 to 1, not nan."), "{refusal}");
    assert_eq!(PartLoadRule::validated_ratio(0.0, "a ratio").expect("the lower edge"), 0.0);
    assert_eq!(PartLoadRule::validated_ratio(1.0, "a ratio").expect("the upper edge"), 1.0);
}

/// A missing value of the interface refuses with Python's `ValueError`, naming what is missing.
#[test]
fn a_missing_interface_value_refuses_with_pythons_class() {
    let mut value = handover_value(900, 600.0);
    value.as_object_mut().expect("an object").remove("simulation_parameters");
    let handover = Handover::parse(&value.to_string()).expect("the hand-over still parses");
    let refusal = SolarThermalSystemControllerTwin::from_handover(&handover).expect_err("no parameters");
    assert_eq!(refusal.class_name, "ValueError");
    assert!(refusal.message.contains("simulation_parameters"), "{refusal}");

    let mut value = handover_value(900, 600.0);
    let names = value["input_names"].as_array_mut().expect("input names");
    names.pop();
    value["connected_inputs"].as_array_mut().expect("connections").pop();
    let handover = Handover::parse(&value.to_string()).expect("the hand-over still parses");
    let refusal = SolarThermalSystemControllerTwin::from_handover(&handover).expect_err("a declared port is missing");
    assert_eq!(refusal.class_name, "ValueError");
    assert!(refusal.message.contains("ActualPartLoadRatio"), "{refusal}");
}

/// The constructor derives the part-load switch from the run's parameters and holds the initial state under both
/// references, with Python's dotted paths and `bool` kinds.
#[test]
fn the_constructor_derives_the_part_load_switch_and_the_initial_state() {
    for (seconds_per_timestep, expected) in [(900, true), (601, true), (600, false), (60, false)] {
        let (_, twin) = component(seconds_per_timestep, 600.0);
        assert_eq!(twin.part_load.runs_part_load, expected, "{seconds_per_timestep} s");
        assert_eq!(twin.state.current, SolarThermalSystemControllerState::initial());
        assert_eq!(twin.state.saved, SolarThermalSystemControllerState::initial());
    }
    let (_, twin) = component(900, 600.0);
    let entries = twin.get_state();
    assert_eq!(entries.len(), 4);
    assert_eq!(entries[0], ("state.pump_runs".to_string(), StateValue::Bool(false)));
    assert_eq!(entries[1], ("state.full_storage_stop_holds".to_string(), StateValue::Bool(false)));
    assert_eq!(entries[2], ("previous_state.pump_runs".to_string(), StateValue::Bool(false)));
    assert_eq!(entries[3], ("previous_state.full_storage_stop_holds".to_string(), StateValue::Bool(false)));
}

/// A state value of the wrong Python kind is refused; an unknown path is ignored, as the contract says.
#[test]
fn a_state_value_of_the_wrong_kind_is_refused() {
    let (_, mut twin) = component(900, 600.0);
    let refusal = twin.set_state("previous_state.pump_runs", &StateValue::Float(1.0)).expect_err("a float is no bool");
    assert_eq!(refusal.class_name, "ValueError");
    twin.set_state("no.such.path", &StateValue::Int(1)).expect("an unknown path is ignored");
    twin.set_state("previous_state.pump_runs", &StateValue::Bool(true)).expect("a bool fits");
    assert!(twin.state.saved.pump_runs);
}
