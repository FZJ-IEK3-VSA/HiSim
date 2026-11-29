//! Unit tests of the heat distribution twin beyond the component harness: the refusals with their class and names,
//! the state snapshot's paths and kinds, the valve's transitions, the floor rule's cases and a forced pass.

use hisim_twin::numbers::{py_max, py_min};
use hisim_twin::{Handover, Outputs, StateValue, Step, Twin};
use serde_json::{json, Value};

use crate::heat_distribution_system::{
    HeatDistributionController, HeatDistributionControllerTwin, HeatDistributionValveMode, CLOSED_STATE, COOLING_STATE,
    HEATING_STATE,
};
use crate::part_load::{LoweringRatio, PartLoadRule, StartOfStepPartLoadControl, StartOfStepPartLoadRule};

/// A real hand-over of the controller, taken from a mixed-mode run behind a buffer at 900 s.
const HANDOVER: &str = include_str!("../tests/handover_example.json");

/// The example hand-over, parsed.
fn example() -> Handover {
    Handover::parse(HANDOVER).expect("the example hand-over parses")
}

/// The example hand-over with one value changed, as a different configuration of the same component.
fn changed_handover(change: impl FnOnce(&mut Value)) -> Handover {
    let mut value: Value = serde_json::from_str(HANDOVER).expect("the example is JSON");
    change(&mut value);
    Handover::parse(&value.to_string()).expect("the changed hand-over parses")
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

/// The first refusal of a bad actual ratio names the input's full name, in a free and in a forced pass.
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
/// the forced pass's inputs but the valve's state is held.
#[test]
fn a_forced_pass_republishes_the_last_free_decision() {
    let handover = changed_handover(|value| value["attributes"]["part_load.runs_part_load"] = json!(false));
    let mut twin = HeatDistributionControllerTwin::from_handover(&handover).expect("builds");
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
    let control = StartOfStepPartLoadControl::from_handover(&handover).expect("builds");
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

/// A hand-over without `cooling_enabled`, or with only part of a state reference, fails at construction.
#[test]
fn a_handover_missing_a_step_value_refuses() {
    let no_cooling = changed_handover(|value| {
        value["config"].as_object_mut().expect("config").remove("cooling_enabled");
    });
    assert!(HeatDistributionControllerTwin::from_handover(&no_cooling).is_err());
    let half_reference = changed_handover(|value| {
        value["attributes"].as_object_mut().expect("attributes").remove("state_at_step_start.state");
    });
    assert!(HeatDistributionControllerTwin::from_handover(&half_reference).is_err());
}
