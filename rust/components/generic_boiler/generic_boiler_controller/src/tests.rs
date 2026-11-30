//! The whole component's construction: the values Python's `__init__` derives and every refusal it makes.
//!
//! Each hand-over is built from `/task/handover_example.json`'s shape (copied to `tests/handover_example.json`), with
//! the realized configuration, the run's parameters and the ports as wired changed as a case needs. The expected
//! derived values were computed with `python -c` over Python's `standin.Twin` on the same hand-overs, so they are
//! not expectations reasoned out from the Rust code. The refusal messages were recorded from
//! `DiverterValve.require_valid_hysteresis` in `hisim/components/dual_circuit_system.py`.

use hisim_component::{Component, Controller, Handover, Kind, StateRecord, StateValue};
use serde_json::{json, Value};

use crate::dual_circuit_system::{DiverterValve, HeatingMode, HotWaterPriorityTimer, HysteresisRequest};
use crate::generic_boiler::{
    GenericBoilerControllerState, BOILER_CONTROLLER_DESCRIPTION, HYSTERESIS_FIELD_NAME, WARM_WATER_AIM_IN_CELSIUS,
};
use crate::GenericBoilerControllerTwin;

/// `/task/handover_example.json`'s shape, as a JSON value a test may change before parsing it as a `Handover`.
fn example() -> Value {
    serde_json::from_str(include_str!("../tests/handover_example.json")).expect("the example parses as JSON")
}

/// Strict JSON writes a non-finite configuration float as `null`, as Python's `handover_json` does.
fn config_number(value: f64) -> Value {
    if value.is_finite() {
        json!(value)
    } else {
        Value::Null
    }
}

/// One realized configuration and every value Python's stand-in derives from its whole hand-over.
#[derive(Debug, Clone, Copy)]
struct DerivedCase {
    /// The harness's name for the configuration.
    name: &'static str,
    /// The run's step length, in s.
    seconds_per_timestep: i64,
    /// The run's part-load threshold, in s.
    part_load_above_seconds: f64,
    /// `minimum_runtime_in_seconds`, in s.
    runtime_seconds: f64,
    /// `minimum_resting_time_in_seconds`, in s.
    resting_seconds: f64,
    /// `hysteresis_water_temperature_offset`, in K.
    hysteresis: f64,
    /// `is_modulating`.
    is_modulating: bool,
    /// `with_domestic_hot_water_preparation`, which also declares the tank's start-temperature input.
    with_hot_water: bool,
    /// Whether the buffer's two end-temperature inputs are connected.
    buffer_wired: bool,
    /// The hot-water supply set temperature Python derives, in °C.
    supply_set: f64,
    /// `minimum_runtime_in_timesteps` Python derives.
    runtime_steps: i64,
    /// `minimum_resting_time_in_timesteps` Python derives.
    resting_steps: i64,
    /// `dhw_part_load.runs_part_load` Python derives.
    dhw_part_load: bool,
    /// `space_heating_part_load.runs_part_load` Python derives.
    sh_part_load: bool,
    /// `space_heating_part_load.store_is_wired()` Python derives.
    sh_store_wired: bool,
    /// `space_heating_part_load.runs_fractions()` Python derives.
    sh_fractions: bool,
}

/// Build one case's whole hand-over from the example's shape, including the hot-water input it may not declare.
fn handover_for_case(case: &DerivedCase) -> Handover {
    let mut value = example();
    value["seconds_per_timestep"] = json!(case.seconds_per_timestep);
    value["simulation_parameters"]["seconds_per_timestep"] = json!(case.seconds_per_timestep);
    value["simulation_parameters"]["part_load_above_seconds"] = json!(case.part_load_above_seconds);
    value["config"]["minimum_runtime_in_seconds"] = json!(case.runtime_seconds);
    value["config"]["minimum_resting_time_in_seconds"] = json!(case.resting_seconds);
    value["config"]["hysteresis_water_temperature_offset"] = json!(case.hysteresis);
    value["config"]["is_modulating"] = json!(case.is_modulating);
    value["config"]["with_domestic_hot_water_preparation"] = json!(case.with_hot_water);
    if !case.with_hot_water {
        let names = value["input_names"].as_array().expect("input names").clone();
        let index = names
            .iter()
            .position(|name| name == "WaterTemperatureInputFromDHWStorage")
            .expect("the example declares the tank's start temperature");
        value["input_names"].as_array_mut().expect("input names").remove(index);
        value["connected_inputs"].as_array_mut().expect("connections").remove(index);
    }
    if !case.buffer_wired {
        let names = value["input_names"].as_array().expect("input names");
        let indices: Vec<usize> = [
            "WaterTemperatureAtEndOfStepFromWaterStorageInCelsius",
            "WaterTemperatureAtEndOfStepWithoutBoilerFromWaterStorageInCelsius",
        ]
        .iter()
        .map(|name| names.iter().position(|candidate| candidate == name).expect("a buffer end temperature"))
        .collect();
        for index in indices {
            value["connected_inputs"][index] = json!(false);
        }
    }
    Handover::parse(&value.to_string()).expect("the whole hand-over parses")
}

/// Replace the example's hysteresis with one value, to build a refused or accepted configuration.
fn handover_with_hysteresis(hysteresis_in_kelvin: f64) -> Handover {
    let mut value = example();
    value["config"]["hysteresis_water_temperature_offset"] = config_number(hysteresis_in_kelvin);
    Handover::parse(&value.to_string()).expect("the whole hand-over parses")
}

/// Python's exact refusal of an invalid hysteresis, with its `repr` of the value spelled out.
fn hysteresis_message(spelling: &str) -> String {
    format!(
        concat!(
            "The boiler's controller needs hysteresis_water_temperature_offset above 0 K and below its 60.0 °C ",
            "warm-water set temperature, got {spelling} K: a hot-water charge starts at the set temperature less ",
            "this hysteresis, so a negative value charges above the set temperature, 0 starts and ends a charge at ",
            "one point, and a value at or above the set temperature never starts one."
        ),
        spelling = spelling
    )
}

/// The standard 900 s configuration's realized fields and every value Python's stand-in derives from them.
fn standard_case() -> DerivedCase {
    DerivedCase {
        name: "standard_900s",
        seconds_per_timestep: 900,
        part_load_above_seconds: 600.0,
        runtime_seconds: 1800.0,
        resting_seconds: 1800.0,
        hysteresis: 10.0,
        is_modulating: true,
        with_hot_water: true,
        buffer_wired: true,
        supply_set: 70.0,
        runtime_steps: 2,
        resting_steps: 2,
        dhw_part_load: true,
        sh_part_load: true,
        sh_store_wired: true,
        sh_fractions: true,
    }
}

/// The six configurations and the values recorded from Python's `standin.Twin` on hand-overs of the example's shape.
///
/// They cover both control laws, hot water on and off, 60 s, the 600 s threshold itself, 900 s and 3600 s, short
/// minimum times, a wider band and an unwired buffer. Each case names only what differs from the standard one.
fn derived_cases() -> [DerivedCase; 6] {
    let standard = standard_case();
    [
        standard,
        DerivedCase {
            name: "standard_60s",
            seconds_per_timestep: 60,
            runtime_steps: 30,
            resting_steps: 30,
            dhw_part_load: false,
            sh_part_load: false,
            sh_fractions: false,
            ..standard
        },
        DerivedCase {
            name: "threshold_600s",
            seconds_per_timestep: 600,
            runtime_steps: 3,
            resting_steps: 3,
            dhw_part_load: false,
            sh_part_load: false,
            sh_fractions: false,
            ..standard
        },
        DerivedCase {
            name: "short_times_900s",
            runtime_seconds: 600.0,
            resting_seconds: 1500.0,
            runtime_steps: 0,
            resting_steps: 1,
            ..standard
        },
        DerivedCase {
            name: "on_off_no_dhw_3600s",
            seconds_per_timestep: 3600,
            resting_seconds: 900.0,
            hysteresis: 5.0,
            is_modulating: false,
            with_hot_water: false,
            supply_set: 65.0,
            runtime_steps: 0,
            resting_steps: 0,
            ..standard
        },
        DerivedCase {
            name: "unwired_buffer_900s",
            buffer_wired: false,
            sh_store_wired: false,
            sh_fractions: false,
            ..standard
        },
    ]
}

/// The constructor derives exactly the values Python's `__init__` and `i_prepare_simulation` computed for each case.
#[test]
fn the_constructor_derives_the_values_python_computes() {
    for case in derived_cases() {
        let handover = handover_for_case(&case);
        let twin = GenericBoilerControllerTwin::from_handover(&handover).expect(case.name);
        let controller = &twin.controller;
        assert_eq!(controller.config.is_modulating, case.is_modulating, "{}", case.name);
        assert_eq!(controller.config.hysteresis_water_temperature_offset, case.hysteresis, "{}", case.name);
        assert_eq!(controller.warm_water_temperature_aim_in_celsius, WARM_WATER_AIM_IN_CELSIUS, "{}", case.name);
        assert_eq!(controller.hot_water_supply_temperature_set_in_celsius, case.supply_set, "{}", case.name);
        assert_eq!(controller.minimum_runtime_in_timesteps, case.runtime_steps, "{}", case.name);
        assert_eq!(controller.minimum_resting_time_in_timesteps, case.resting_steps, "{}", case.name);
        assert_eq!(controller.seconds_per_timestep, case.seconds_per_timestep as f64, "{}", case.name);
        assert_eq!(controller.dhw_part_load.runs_part_load, case.dhw_part_load, "{}", case.name);
        assert_eq!(controller.dhw_part_load.controls_a_store, case.with_hot_water, "{}", case.name);
        assert_eq!(controller.space_heating_part_load.runs_part_load, case.sh_part_load, "{}", case.name);
        assert_eq!(controller.space_heating_part_load.store_is_wired(), case.sh_store_wired, "{}", case.name);
        assert_eq!(controller.space_heating_part_load.runs_fractions(), case.sh_fractions, "{}", case.name);
        assert_eq!(controller.initial_state(), GenericBoilerControllerState::initial(), "{}", case.name);
    }
}

/// The whole hand-over builds `initial_state` itself under both references, with the nested priority timer's paths
/// and the kinds Python's `NamedTuple` and frozen dataclass declare.
#[test]
fn the_handover_builds_the_initial_state_under_both_references() {
    let handover = Handover::parse(include_str!("../tests/handover_example.json")).expect("the example parses");
    let twin = GenericBoilerControllerTwin::from_handover(&handover).expect("the example hand-over builds");
    let initial = GenericBoilerControllerState::initial();
    assert_eq!(twin.state.state_at_step_start, initial);
    assert_eq!(twin.state.state_of_last_free_pass, initial);
    assert_eq!(initial.mode, HeatingMode::Off);
    assert_eq!(initial.hot_water_priority_timer, HotWaterPriorityTimer::idle());

    let entries = twin.get_state();
    let fields = <GenericBoilerControllerState as StateRecord>::FIELDS;
    assert_eq!(fields.len(), 13);
    assert_eq!(entries.len(), 2 * fields.len());
    assert_eq!(entries[0], ("state_at_step_start.mode".to_string(), StateValue::Int(0)));
    assert!(entries.iter().any(|(path, value)| {
        path == "state_at_step_start.hot_water_priority_timer.charge_interrupted" && *value == StateValue::Bool(false)
    }));
    assert!(entries.iter().any(|(path, value)| {
        path == "state_of_last_free_pass.hot_water_priority_timer.charge_time_in_seconds"
            && *value == StateValue::Float(0.0)
    }));
    for (path, value) in &entries {
        let name = path
            .strip_prefix("state_at_step_start.")
            .or_else(|| path.strip_prefix("state_of_last_free_pass."))
            .expect("one of the two references");
        let kind = fields.iter().find(|(field, _)| *field == name).map(|(_, kind)| *kind).expect("a declared field");
        assert_eq!(value.kind(), kind, "{path}");
    }
    assert!(fields.contains(&("mode", Kind::Int)));
}

/// Every hysteresis the harness's construction cases refuse, plus a NaN from strict JSON's `null`, refuses the
/// whole component with Python's class and exact message.
#[test]
fn every_invalid_hysteresis_refuses_construction_with_pythons_message() {
    let cases: &[(f64, &str)] = &[(0.0, "0.0"), (-2.0, "-2.0"), (60.0, "60.0"), (75.0, "75.0"), (f64::NAN, "nan")];
    for (hysteresis, spelling) in cases {
        let handover = handover_with_hysteresis(*hysteresis);
        let refusal = GenericBoilerControllerTwin::from_handover(&handover).expect_err("an invalid hysteresis");
        assert_eq!(refusal.class_name, "ValueError", "{hysteresis}");
        assert_eq!(refusal.message, hysteresis_message(spelling), "{hysteresis}");
    }
}

/// Python's `math.isfinite` branch also refuses infinities, with `repr`'s `inf` and `-inf` spellings.
#[test]
fn non_finite_hysteresis_values_keep_pythons_spelling() {
    for (hysteresis, spelling) in [(f64::INFINITY, "inf"), (f64::NEG_INFINITY, "-inf"), (f64::NAN, "nan")] {
        let refusal = DiverterValve::require_valid_hysteresis(&HysteresisRequest {
            hysteresis_in_kelvin: hysteresis,
            set_temperature_in_celsius: WARM_WATER_AIM_IN_CELSIUS,
            field_name: HYSTERESIS_FIELD_NAME,
            controller_description: BOILER_CONTROLLER_DESCRIPTION,
        })
        .expect_err("a non-finite hysteresis");
        assert_eq!(refusal.class_name, "ValueError", "{hysteresis}");
        assert_eq!(refusal.message, hysteresis_message(spelling), "{hysteresis}");
    }
}

/// A hysteresis strictly above 0 K and below the 60 °C aim is accepted at both boundaries.
#[test]
fn a_hysteresis_at_either_boundary_of_the_valid_range_builds() {
    for hysteresis in [f64::MIN_POSITIVE, 1e-9, 10.0, 59.9] {
        let handover = handover_with_hysteresis(hysteresis);
        GenericBoilerControllerTwin::from_handover(&handover).expect("a valid hysteresis");
    }
}

/// The component takes its step length from `simulation_parameters`, as Python's stand-in does, not from the
/// hand-over's common step length.
#[test]
fn the_step_length_comes_from_the_simulation_parameters() {
    let mut value = example();
    value["seconds_per_timestep"] = json!(900);
    value["simulation_parameters"]["seconds_per_timestep"] = json!(60);
    let handover = Handover::parse(&value.to_string()).expect("the whole hand-over parses");
    let twin = GenericBoilerControllerTwin::from_handover(&handover).expect("the hand-over builds");
    assert_eq!(twin.controller.seconds_per_timestep, 60.0);
    assert_eq!(twin.controller.minimum_runtime_in_timesteps, 30);
    assert!(!twin.controller.dhw_part_load.runs_part_load);
}

/// A hand-over without the run's parameters is not the interface of a whole component.
#[test]
fn a_handover_without_simulation_parameters_is_refused() {
    let mut value = example();
    value.as_object_mut().expect("an object").remove("simulation_parameters");
    let handover = Handover::parse(&value.to_string()).expect("the hand-over parses");
    let refusal = GenericBoilerControllerTwin::from_handover(&handover).expect_err("a missing interface value");
    assert_eq!(refusal.class_name, "ValueError");
    assert!(refusal.message.contains("simulation_parameters"), "{refusal}");
}
