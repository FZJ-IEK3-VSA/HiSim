//! Unit tests of the whole heat distribution controller beyond the component harness: the values the constructor
//! derives from four configurations against Python, every refusal of a configuration, the derived full name in a
//! ratio refusal, the state snapshot's paths and kinds, the valve's transitions, the floor rule's cases and a
//! forced pass.
//!
//! The hand-overs are built in `/task/handover_example.json`'s shape: a realized configuration, the run's simulation
//! parameters, the ports as wired, and nothing of Python's internals. The expected floats were recorded from Python
//! with `hisim.rust_engine.standin.component_from_handover` and `HeatDistributionControllerInformation`; the step's
//! outputs are the ones a fresh Python controller publishes on its first call.

use hisim_twin::numbers::{py_max, py_min};
use hisim_twin::{Handover, Outputs, Refusal, StateValue, Step, Twin};
use serde_json::{json, Value};

use crate::heat_distribution_system::{
    HeatDistributionController, HeatDistributionControllerInformation, HeatDistributionControllerTwin,
    HeatDistributionValveMode, CLOSED_STATE, COOLING_STATE, HEATING_STATE,
};
use crate::heating_curve::{EmitterDesign, HeatDistributionSystemType};
use crate::part_load::{LoweringRatio, PartLoadRule, StartOfStepPartLoadControl, StartOfStepPartLoadRule};

/// A real whole hand-over of the controller: a January week at 900 s behind a buffer.
const HANDOVER: &str = include_str!("../tests/handover_example.json");

/// The example hand-over as a JSON value, so a test can change its interface.
fn example_value() -> Value {
    serde_json::from_str(HANDOVER).expect("the example hand-over is JSON")
}

/// Parse a hand-over's JSON value.
fn parse(value: &Value) -> Handover {
    Handover::parse(&value.to_string()).expect("a readable hand-over")
}

/// The example hand-over, parsed.
fn example() -> Handover {
    parse(&example_value())
}

/// A copy of the example hand-over with one change to its interface.
fn changed_value(change: impl FnOnce(&mut Value)) -> Value {
    let mut value = example_value();
    change(&mut value);
    value
}

/// The example hand-over with one change to its interface, parsed.
fn changed_handover(change: impl FnOnce(&mut Value)) -> Handover {
    parse(&changed_value(change))
}

/// Build the component from a hand-over's JSON value; a malformed interface is a refusal, as Python's is.
fn twin_from(value: &Value) -> Result<HeatDistributionControllerTwin, Refusal> {
    let handover = Handover::parse(&value.to_string())?;
    HeatDistributionControllerTwin::from_handover(&handover)
}

/// Inputs in the hand-over's order, with the named values set and the rest 0.0.
fn inputs(handover: &Handover, values: &[(&str, f64)]) -> Vec<f64> {
    let mut inputs = vec![0.0; handover.input_names.len()];
    for (name, value) in values {
        let index = handover.input_names.iter().position(|candidate| candidate == name).expect("declared input");
        inputs[index] = *value;
    }
    inputs
}

/// One published output, by the hand-over's port name.
fn output(handover: &Handover, outputs: &Outputs, name: &str) -> f64 {
    let index = handover.output_names.iter().position(|candidate| candidate == name).expect("declared output");
    outputs.values()[index].expect("published")
}

/// A valve mode as the state holds it, Python's str enum value.
fn mode(value: &str) -> StateValue {
    StateValue::Str(value.to_string())
}

/// A heating operating point whose floor rule reads the actual ratio.
fn heating(handover: &Handover, actual_ratio: f64) -> Vec<f64> {
    inputs(
        handover,
        &[
            ("TheoreticalThermalBuildingDemand", 500.0),
            ("HeatingSeason", 1.0),
            ("TemperatureIndoorAirAtStartOfStepInCelsius", 20.0),
            ("WaterTemperatureAtEndOfStepFromWaterStorageInCelsius", 18.0),
            ("WaterTemperatureAtEndOfStepWithoutHeatDistributionFromWaterStorageInCelsius", 25.0),
            ("ActualPartLoadRatio", actual_ratio),
        ],
    )
}

/// Assert that a computed float has Python's exact bits, including the sign of a zero.
fn assert_bits(got: f64, expected: f64, what: &str) {
    assert_eq!(got.to_bits(), expected.to_bits(), "{what}: got {got:?}, Python gave {expected:?}");
}

/// One configuration's constructor values and its first step, as Python computes them.
struct ExpectedConstruction {
    /// The case's name, in an assertion.
    name: &'static str,
    /// The emitter's wire spelling in the configuration.
    heating_system: &'static str,
    /// The emitter the wire spelling decodes to.
    heating_system_type: HeatDistributionSystemType,
    /// The resolved heating load, in W.
    heating_load_of_building_in_watt: f64,
    /// Whether a negative demand may open the valve for cooling.
    cooling_enabled: bool,
    /// The run's step length, in s.
    seconds_per_timestep: i64,
    /// The run's part-load threshold, in s.
    part_load_above_seconds: f64,
    /// The component's runtime name, from its configuration identity.
    component_name: &'static str,
    /// `HeatDistributionControllerInformation.water_mass_flow_rate_in_kg_per_second`, in kg/s.
    water_mass_flow_rate_in_kg_per_second: f64,
    /// `part_load.runs_part_load`.
    runs_part_load: bool,
    /// `RequestedPartLoadRatio` of the first heating step, from the floor rule or a whole step.
    requested_ratio: f64,
}

/// The derived values of four configurations, recorded from Python with
/// `hisim.rust_engine.standin.component_from_handover` and `HeatDistributionControllerInformation(config)`.
const CASES: &[ExpectedConstruction] = &[
    ExpectedConstruction {
        name: "floor heating at 900 s",
        heating_system: "FLOORHEATING",
        heating_system_type: HeatDistributionSystemType::Floorheating,
        heating_load_of_building_in_watt: 7780.75,
        cooling_enabled: false,
        seconds_per_timestep: 900,
        part_load_above_seconds: 600.0,
        component_name: "HeatDistributionController",
        water_mass_flow_rate_in_kg_per_second: 0.2659176349965824,
        runs_part_load: true,
        requested_ratio: 0.35714285714285715,
    },
    ExpectedConstruction {
        name: "radiator at 60 s",
        heating_system: "RADIATOR",
        heating_system_type: HeatDistributionSystemType::Radiator,
        heating_load_of_building_in_watt: 8000.0,
        cooling_enabled: false,
        seconds_per_timestep: 60,
        part_load_above_seconds: 600.0,
        component_name: "HeatDistributionController",
        water_mass_flow_rate_in_kg_per_second: 0.12759170653907495,
        runs_part_load: false,
        requested_ratio: 1.0,
    },
    ExpectedConstruction {
        name: "low-temperature radiator at the threshold",
        heating_system: "LOW_TEMPERATURE_RADIATOR",
        heating_system_type: HeatDistributionSystemType::LowTemperatureRadiator,
        heating_load_of_building_in_watt: 12345.67,
        cooling_enabled: false,
        seconds_per_timestep: 600,
        part_load_above_seconds: 600.0,
        component_name: "HeatDistributionController",
        water_mass_flow_rate_in_kg_per_second: 0.29535095693779906,
        runs_part_load: false,
        requested_ratio: 1.0,
    },
    ExpectedConstruction {
        name: "cooling enabled in a second building",
        heating_system: "LOW_TEMPERATURE_RADIATOR",
        heating_system_type: HeatDistributionSystemType::LowTemperatureRadiator,
        heating_load_of_building_in_watt: 12345.67,
        cooling_enabled: true,
        seconds_per_timestep: 900,
        part_load_above_seconds: 600.0,
        component_name: "BuildingA_HeatDistributionController",
        water_mass_flow_rate_in_kg_per_second: 0.29535095693779906,
        runs_part_load: true,
        requested_ratio: 0.35714285714285715,
    },
];

/// A whole hand-over of one configuration, in the example's shape.
fn derived_value(case: &ExpectedConstruction) -> Value {
    changed_value(|handover| {
        handover["config"]["heating_system"] = json!(case.heating_system);
        handover["config"]["heating_load_of_building_in_watt"] = json!(case.heating_load_of_building_in_watt);
        handover["config"]["cooling_enabled"] = json!(case.cooling_enabled);
        handover["config"]["component_id"]["name"] = json!(case.component_name);
        handover["component_name"] = json!(case.component_name);
        handover["seconds_per_timestep"] = json!(case.seconds_per_timestep);
        handover["simulation_parameters"]["seconds_per_timestep"] = json!(case.seconds_per_timestep);
        handover["simulation_parameters"]["part_load_above_seconds"] = json!(case.part_load_above_seconds);
    })
}

/// Assert the configuration, its derived facts, the initial state and the first step of one configuration.
fn assert_derived(value: &Value, case: &ExpectedConstruction) {
    let handover = parse(value);
    let mut twin = twin_from(value).expect(case.name);
    let controller = &twin.controller;
    assert_eq!(controller.config.heating_system, case.heating_system_type, "{} emitter", case.name);
    assert_eq!(controller.config.heating_system.value(), case.heating_system, "{} wire spelling", case.name);
    assert_bits(
        controller.config.heating_load_of_building_in_watt,
        case.heating_load_of_building_in_watt,
        &format!("{} heating load", case.name),
    );
    assert_eq!(controller.config.cooling_enabled, case.cooling_enabled, "{} cooling", case.name);
    assert_eq!(controller.information.heat_distribution_system_type, case.heating_system_type, "{} fact", case.name);
    assert_bits(
        controller.information.water_mass_flow_rate_in_kg_per_second,
        case.water_mass_flow_rate_in_kg_per_second,
        &format!("{} mass flow", case.name),
    );
    assert_eq!(controller.part_load.runs_part_load, case.runs_part_load, "{} part load", case.name);
    assert_eq!(
        controller.part_load.actual_ratio_input_fullname,
        format!("{} # ActualPartLoadRatio", case.component_name),
        "{} full name",
        case.name
    );
    assert_eq!(
        controller.part_load.actual_ratio_name(),
        format!("{} # ActualPartLoadRatio (actual ratio)", case.component_name),
        "{} refusal name",
        case.name
    );
    assert_eq!(
        twin.simulation_parameters().seconds_per_timestep,
        case.seconds_per_timestep,
        "{} step length",
        case.name
    );

    // Python's `initial_state()` sets both references to a closed valve publishing 0.
    let snapshot = twin.get_state();
    for reference in ["state_at_step_start", "state_of_last_free_pass"] {
        assert!(snapshot.contains(&(format!("{reference}.valve_mode"), mode("off"))), "{}", case.name);
        assert!(snapshot.contains(&(format!("{reference}.state"), StateValue::Int(CLOSED_STATE))), "{}", case.name);
    }

    let mut outputs = Outputs::new(handover.output_names.len());
    twin.simulate(Step { timestep: 0, force_convergence: false }, &heating(&handover, 0.5), &mut outputs)
        .expect(case.name);
    assert_bits(output(&handover, &outputs, "State"), 1.0, &format!("{} first state", case.name));
    assert_bits(
        output(&handover, &outputs, "RequestedPartLoadRatio"),
        case.requested_ratio,
        &format!("{} first ratio", case.name),
    );
}

/// A wrong initial state, part-load switch, emitter design or full name shows here before a trace does.
#[test]
fn the_constructor_derives_the_values_python_computes() {
    for case in CASES {
        assert_derived(&derived_value(case), case);
    }
}

/// The refusal of one changed interface, as a configuration the component declines.
fn refused(change: impl FnOnce(&mut Value)) -> Refusal {
    twin_from(&changed_value(change)).expect_err("the configuration is refused")
}

/// Assert that a refused configuration carries Python's exception class and names the problem.
fn assert_refusal(change: impl FnOnce(&mut Value), class_name: &str, text: &str) {
    let refusal = refused(change);
    assert_eq!(refusal.class_name, class_name, "{refusal}");
    assert!(refusal.message.contains(text), "{refusal}");
}

/// Every way the component's constructor declines an interface keeps the exception class Python raises there: a
/// missing, mistyped or unknown configuration field, missing simulation parameters or a missing required port.
#[test]
fn every_configuration_refusal_keeps_pythons_exception_class() {
    for field in ["heating_system", "heating_load_of_building_in_watt", "cooling_enabled"] {
        assert_refusal(
            |handover| {
                handover["config"].as_object_mut().expect("config").remove(field);
            },
            "ValueError",
            field,
        );
    }
    assert_refusal(
        |handover| handover["config"]["heating_system"] = json!("UNDERFLOOR"),
        "ValueError",
        "'UNDERFLOOR' is not a valid HeatDistributionSystemType",
    );
    assert_refusal(|handover| handover["config"]["heating_system"] = json!(1), "ValueError", "heating_system");
    assert_refusal(|handover| handover["config"]["heating_system"] = json!(null), "ValueError", "heating_system");
    assert_refusal(
        |handover| handover["config"]["heating_load_of_building_in_watt"] = json!("7780.75"),
        "ValueError",
        "heating_load_of_building_in_watt",
    );
    assert_refusal(|handover| handover["config"]["cooling_enabled"] = json!("false"), "ValueError", "cooling_enabled");
    assert_refusal(
        |handover| {
            handover.as_object_mut().expect("hand-over").remove("simulation_parameters");
        },
        "ValueError",
        "no simulation_parameters",
    );
    assert_refusal(
        |handover| {
            handover["simulation_parameters"].as_object_mut().expect("parameters").remove("part_load_above_seconds");
        },
        "ValueError",
        "part_load_above_seconds",
    );
    let bad_threshold = changed_value(|handover| {
        handover["simulation_parameters"]["part_load_above_seconds"] = json!("600");
    });
    assert_eq!(twin_from(&bad_threshold).expect_err("a mistyped threshold").class_name, "ValueError");
    assert_refusal(
        |handover| handover["connected_inputs"] = json!([true, true, true, true, true]),
        "ValueError",
        "connected",
    );
    assert_refusal(|handover| handover["input_names"][5] = json!("NoSuchRatio"), "ValueError", "ActualPartLoadRatio");
    assert_refusal(|handover| handover["output_names"][1] = json!("NoSuchState"), "ValueError", "State");

    // Python's float division by zero raises ZeroDivisionError; Rust's would give an infinity.
    let flat = EmitterDesign {
        maximal_supply_temperature_in_celsius: 35.0,
        maximal_return_temperature_in_celsius: 35.0,
        exponent: 1.1,
    };
    let refusal = HeatDistributionControllerInformation::water_mass_flow_rate_for(7000.0, &flat)
        .expect_err("no temperature lift");
    assert_eq!(refusal.class_name, "ZeroDivisionError", "{refusal}");
}

/// A strict-JSON `null` heating load is a NaN, not a refused or defaulted field: Python's sizing fact divides a
/// NaN and keeps it, so the constructor must read it as the number the configuration declares.
#[test]
fn a_null_heating_load_is_a_nan_not_a_default() {
    let value = changed_value(|handover| handover["config"]["heating_load_of_building_in_watt"] = json!(null));
    let twin = twin_from(&value).expect("a NaN load is a number");
    assert!(twin.controller.config.heating_load_of_building_in_watt.is_nan());
    assert!(twin.controller.information.water_mass_flow_rate_in_kg_per_second.is_nan());
}

/// The first refusal of a bad actual ratio names the input's derived full name, in a free and in a forced pass.
#[test]
fn a_bad_actual_ratio_refuses_with_its_class_and_port_name() {
    let handover = example();
    let mut twin = HeatDistributionControllerTwin::from_handover(&handover).expect("builds");
    let mut outputs = Outputs::new(handover.output_names.len());
    let invalid = heating(&handover, 1.5);
    let error = twin
        .simulate(Step { timestep: 0, force_convergence: false }, &invalid, &mut outputs)
        .expect_err("an invalid actual ratio");
    assert_eq!(error.class_name, "ValueError");
    assert_eq!(
        error.message,
        "HeatDistributionController # ActualPartLoadRatio (actual ratio): a part-load ratio is a fraction from 0 to 1, not 1.5."
    );

    let valid = heating(&handover, 0.5);
    twin.simulate(Step { timestep: 0, force_convergence: false }, &valid, &mut outputs).expect("decides");
    let forced = twin
        .simulate(Step { timestep: 0, force_convergence: true }, &invalid, &mut outputs)
        .expect_err("a forced pass reads the actual ratio too");
    assert_eq!(forced.class_name, "ValueError");
    assert_eq!(forced.message, error.message);

    let nan = heating(&handover, f64::NAN);
    let error =
        twin.simulate(Step { timestep: 1, force_convergence: false }, &nan, &mut outputs).expect_err("a NaN ratio");
    assert!(error.message.ends_with("not nan."), "{error}");
    assert_eq!(
        PartLoadRule::validated_ratio(-1e-12, "x").expect_err("below zero").message,
        "x: a part-load ratio is a fraction from 0 to 1, not -1e-12."
    );
}

/// The full name of the actual-ratio input follows the component's runtime name, as `ComponentInput.fullname` does.
#[test]
fn a_renamed_component_names_the_ratio_refusal_after_itself() {
    let handover = changed_handover(|value| {
        value["component_name"] = json!("BuildingA_HeatDistributionController");
        value["config"]["component_id"]["name"] = json!("BuildingA_HeatDistributionController");
    });
    let mut twin = HeatDistributionControllerTwin::from_handover(&handover).expect("builds");
    let mut outputs = Outputs::new(handover.output_names.len());
    let error = twin
        .simulate(Step { timestep: 0, force_convergence: false }, &heating(&handover, 1.5), &mut outputs)
        .expect_err("an invalid actual ratio");
    assert_eq!(
        error.message,
        "BuildingA_HeatDistributionController # ActualPartLoadRatio (actual ratio): a part-load ratio is a fraction from 0 to 1, not 1.5."
    );
}

/// A valve open for cooling where cooling is disabled is a `ValueError`; only a restored state reaches it.
#[test]
fn a_cooling_valve_without_cooling_enabled_refuses() {
    let handover = example();
    let mut twin = HeatDistributionControllerTwin::from_handover(&handover).expect("builds");
    let mut outputs = Outputs::new(handover.output_names.len());
    twin.set_state("state_at_step_start.valve_mode", &mode("cooling")).expect("restores the mode");
    twin.set_state("state_at_step_start.state", &StateValue::Int(COOLING_STATE)).expect("restores the state");
    let point = heating(&handover, 0.5);
    let error = twin
        .simulate(Step { timestep: 0, force_convergence: false }, &point, &mut outputs)
        .expect_err("a cooling valve without cooling enabled");
    assert_eq!(error.class_name, "ValueError");
    assert_eq!(error.message, "The heat distribution valve is open for cooling, but cooling is not enabled.");

    let with_cooling = changed_handover(|value| value["config"]["cooling_enabled"] = json!(true));
    let mut twin = HeatDistributionControllerTwin::from_handover(&with_cooling).expect("builds");
    twin.set_state("state_at_step_start.valve_mode", &mode("cooling")).expect("restores the mode");
    twin.simulate(Step { timestep: 0, force_convergence: false }, &point, &mut outputs).expect("cooling stays on");
    assert_eq!(output(&with_cooling, &outputs, "State"), -1.0);
    assert_eq!(output(&with_cooling, &outputs, "RequestedPartLoadRatio"), 1.0);
}

/// `get_state` names both references' two fields, with the mode as a `str` and the published state as an `int`.
#[test]
fn the_state_paths_and_kinds_follow_python() {
    let handover = example();
    let mut twin = HeatDistributionControllerTwin::from_handover(&handover).expect("builds");
    let snapshot = twin.get_state();
    assert_eq!(snapshot.len(), 4);
    for reference in ["state_at_step_start", "state_of_last_free_pass"] {
        assert!(snapshot.contains(&(format!("{reference}.valve_mode"), mode("off"))));
        assert!(snapshot.contains(&(format!("{reference}.state"), StateValue::Int(CLOSED_STATE))));
    }

    twin.set_state("state_of_last_free_pass.valve_mode", &mode("heating")).expect("sets a mode");
    twin.set_state("state_of_last_free_pass.state", &StateValue::Int(HEATING_STATE)).expect("sets a state");
    let snapshot = twin.get_state();
    assert!(snapshot.contains(&("state_of_last_free_pass.valve_mode".to_string(), mode("heating"))));
    assert!(snapshot.contains(&("state_at_step_start.valve_mode".to_string(), mode("off"))));
    assert!(snapshot.contains(&("state_of_last_free_pass.state".to_string(), StateValue::Int(1))));
    twin.set_state("no_such_reference.valve_mode", &mode("off")).expect("an unknown path is ignored");

    let wrong_mode = twin.set_state("state_at_step_start.valve_mode", &mode("warm"));
    assert_eq!(wrong_mode.expect_err("an unknown mode").class_name, "ValueError");
    assert!(twin
        .set_state("state_at_step_start.valve_mode", &StateValue::Int(1))
        .expect_err("a mode is not an int")
        .message
        .contains("should be a str"));
    assert!(twin.set_state("state_at_step_start.state", &StateValue::Float(0.5)).is_err());
    assert!(twin.set_state("state_at_step_start.state", &mode("0")).is_err());
}

/// A forced pass republishes the last free decision, also in a step forced from its first pass; the floor rule reads
/// the forced pass's inputs but the valve's state is held. A 60 s run derives `runs_part_load = false` itself.
#[test]
fn a_forced_pass_republishes_the_last_free_decision() {
    let handover = changed_handover(|value| {
        value["seconds_per_timestep"] = json!(60);
        value["simulation_parameters"]["seconds_per_timestep"] = json!(60);
    });
    let mut twin = HeatDistributionControllerTwin::from_handover(&handover).expect("builds");
    assert!(!twin.controller.part_load.runs_part_load);
    let mut outputs = Outputs::new(handover.output_names.len());
    let on = heating(&handover, 0.5);
    let off = inputs(&handover, &[("TheoreticalThermalBuildingDemand", -500.0), ("HeatingSeason", 0.0)]);

    twin.save_state();
    twin.restore_state();
    outputs.clear();
    twin.simulate(Step { timestep: 0, force_convergence: false }, &on, &mut outputs).expect("decides");
    assert_eq!(output(&handover, &outputs, "State"), 1.0);
    assert_eq!(output(&handover, &outputs, "RequestedPartLoadRatio"), 1.0);
    let published = outputs.values().to_vec();

    outputs.clear();
    twin.simulate(Step { timestep: 0, force_convergence: true }, &off, &mut outputs).expect("republishes");
    assert_eq!(outputs.values(), published.as_slice());

    twin.save_state();
    twin.restore_state();
    outputs.clear();
    twin.simulate(Step { timestep: 1, force_convergence: true }, &off, &mut outputs)
        .expect("holds the committed state");
    assert_eq!(outputs.values(), published.as_slice());
    let snapshot = twin.get_state();
    assert!(snapshot.contains(&("state_at_step_start.valve_mode".to_string(), mode("heating"))));
    assert!(snapshot.contains(&("state_of_last_free_pass.state".to_string(), StateValue::Int(1))));
}

/// Every valve transition, including both signs of zero, a NaN demand and the cooling configuration.
#[test]
fn next_valve_mode_keeps_python_s_transitions() {
    let off = HeatDistributionValveMode::OFF;
    let heating = HeatDistributionValveMode::HEATING;
    let cooling = HeatDistributionValveMode::COOLING;
    assert_eq!(HeatDistributionController::next_valve_mode(off, 500.0, false).expect("opens"), heating);
    assert_eq!(HeatDistributionController::next_valve_mode(off, -500.0, false).expect("stays shut"), off);
    assert_eq!(HeatDistributionController::next_valve_mode(off, -500.0, true).expect("opens for cooling"), cooling);
    for zero in [0.0, -0.0] {
        assert_eq!(HeatDistributionController::next_valve_mode(off, zero, true).expect("stays shut"), off);
        assert_eq!(HeatDistributionController::next_valve_mode(heating, zero, false).expect("closes"), off);
        assert_eq!(HeatDistributionController::next_valve_mode(cooling, zero, true).expect("closes"), off);
    }
    assert_eq!(HeatDistributionController::next_valve_mode(off, f64::NAN, true).expect("a NaN demand"), off);
    assert_eq!(HeatDistributionController::next_valve_mode(heating, f64::NAN, false).expect("a NaN demand"), heating);
    assert_eq!(HeatDistributionController::next_valve_mode(cooling, f64::NAN, true).expect("a NaN demand"), cooling);
    assert_eq!(HeatDistributionController::next_valve_mode(heating, -500.0, false).expect("stays open"), heating);
    assert_eq!(
        HeatDistributionController::next_valve_mode(cooling, 500.0, false).expect_err("cooling disabled").class_name,
        "ValueError"
    );

    assert_eq!(HeatDistributionController::valve_state(heating, true), HEATING_STATE);
    assert_eq!(HeatDistributionController::valve_state(heating, false), CLOSED_STATE);
    assert_eq!(HeatDistributionController::valve_state(cooling, false), COOLING_STATE);
    assert_eq!(HeatDistributionController::valve_state(off, true), CLOSED_STATE);
}

/// The floor rule's cases, in Python's order, with Python's `min`/`max` on a NaN and both ratio checks.
#[test]
fn lowering_ratio_decides_its_cases_in_order() {
    let request = |actual_ratio, end, end_without, floor| LoweringRatio {
        actual_ratio,
        end_temperature_in_celsius: end,
        end_temperature_without_circuit_in_celsius: end_without,
        floor_temperature_in_celsius: floor,
    };
    let invalid = StartOfStepPartLoadRule::lowering_ratio(&request(1.2, 18.0, 25.0, 20.0)).expect_err("a bad ratio");
    assert_eq!(invalid.class_name, "ValueError");
    assert_eq!(
        invalid.message,
        "The start-of-step part-load rule's actual ratio: a part-load ratio is a fraction from 0 to 1, not 1.2."
    );
    // The store is at or below the floor without the circuit.
    assert_eq!(StartOfStepPartLoadRule::lowering_ratio(&request(1.0, 18.0, 20.0, 20.0)).expect("no run"), 0.0);
    // A circuit that ran nothing, or took nothing, asks for the whole step.
    assert_eq!(StartOfStepPartLoadRule::lowering_ratio(&request(0.0, 18.0, 25.0, 20.0)).expect("ran nothing"), 1.0);
    assert_eq!(StartOfStepPartLoadRule::lowering_ratio(&request(0.7, 25.5, 25.0, 20.0)).expect("no fall"), 1.0);
    // The line from the end temperature without the circuit, its floor at 0 and its cap at 1.
    let expected = py_min(1.0, py_max(0.0, 1.0 * (25.0 - 20.0) / (25.0 - 15.0)));
    assert_eq!(StartOfStepPartLoadRule::lowering_ratio(&request(1.0, 15.0, 25.0, 20.0)).expect("a fraction"), expected);
    assert_eq!(StartOfStepPartLoadRule::lowering_ratio(&request(1.0, 24.0, 25.0, 20.0)).expect("capped"), 1.0);
    // A NaN floor makes the line NaN; Python's max(0.0, nan) keeps 0.0, so the ratio is 0.
    assert_eq!(StartOfStepPartLoadRule::lowering_ratio(&request(1.0, 15.0, 25.0, f64::NAN)).expect("a NaN floor"), 0.0);
}

/// With one end-temperature input unwired the circuit runs whole steps and never reads the actual ratio.
#[test]
fn an_unwired_buffer_runs_whole_steps() {
    let handover = changed_handover(|value| {
        let names = value["input_names"].as_array().expect("input names").clone();
        for (index, name) in names.iter().enumerate() {
            if name == "WaterTemperatureAtEndOfStepFromWaterStorageInCelsius" {
                value["connected_inputs"][index] = json!(false);
            }
        }
    });
    let parameters = handover.parameters().expect("parameters");
    let control = StartOfStepPartLoadControl::from_handover(&handover, parameters).expect("builds");
    assert!(control.runs_part_load);
    assert!(!control.store_is_wired());
    assert!(!control.runs_fractions());

    let mut twin = HeatDistributionControllerTwin::from_handover(&handover).expect("builds");
    let mut outputs = Outputs::new(handover.output_names.len());
    let point = heating(&handover, 1.5);
    twin.simulate(Step { timestep: 0, force_convergence: false }, &point, &mut outputs)
        .expect("an unwired buffer does not read the actual ratio");
    assert_eq!(output(&handover, &outputs, "State"), 1.0);
    assert_eq!(output(&handover, &outputs, "RequestedPartLoadRatio"), 1.0);
}
