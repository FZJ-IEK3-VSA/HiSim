//! Unit tests of the space-heating twin beyond the component harness: the band's floor, every case of the part-load
//! rule, PV mode's outcomes and refusals, the cooling condition, the state snapshot and a forced pass.

use hisim_twin::numbers::{py_max, py_min};
use hisim_twin::{Handover, Outputs, StateValue, Step, Twin};
use serde_json::{json, Value};

use crate::controller_space_heating::{
    ConditionsHeatingCoolingOff, ConditionsOnOff, HeatPumpControllerShTwin, HeatPumpSpaceHeatingMode, HeatingBand,
    HeatingDue, PvModeRatios, SpaceHeatingController, SummerMode, SwitchTemperatures,
};
use crate::part_load::{PartLoadRule, RaisingRatio, StartOfStepPartLoadControl, StartOfStepPartLoadRule};

/// A real hand-over of the controller, taken from a mixed-mode run.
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

/// A flow request below the building's setpoint would put the switch-on point below the room temperature; the floor
/// must lift both points and keep the band's width.
#[test]
fn the_building_set_temperature_floors_both_switch_points() {
    let controller = SpaceHeatingController::from_handover(&example()).expect("builds");
    let floored = controller.heating_switch_temperatures_in_celsius(&HeatingBand {
        set_heating_flow_temperature_in_celsius: 21.0,
        upper_temperature_offset_for_state_conditions_in_celsius: 3.0,
        lower_temperature_offset_for_state_conditions_in_celsius: 8.0,
        storage_temperature_modifier: 2.5,
    });
    assert_eq!(floored, SwitchTemperatures { switch_on_in_celsius: 22.5, switch_off_in_celsius: 26.5 });
    let below_the_floor = controller.heating_switch_temperatures_in_celsius(&HeatingBand {
        set_heating_flow_temperature_in_celsius: 12.0,
        upper_temperature_offset_for_state_conditions_in_celsius: 3.0,
        lower_temperature_offset_for_state_conditions_in_celsius: 8.0,
        storage_temperature_modifier: 0.0,
    });
    assert_eq!(below_the_floor, SwitchTemperatures { switch_on_in_celsius: 20.0, switch_off_in_celsius: 23.0 });
    let plain = controller.heating_switch_temperatures_in_celsius(&HeatingBand {
        set_heating_flow_temperature_in_celsius: 35.0,
        upper_temperature_offset_for_state_conditions_in_celsius: 5.0,
        lower_temperature_offset_for_state_conditions_in_celsius: 5.0,
        storage_temperature_modifier: 0.0,
    });
    assert_eq!(plain, SwitchTemperatures { switch_on_in_celsius: 30.0, switch_off_in_celsius: 40.0 });
}

/// Every case of `raising_ratio`, in the order Python takes them, plus its two refusals of a bad actual ratio.
#[test]
fn raising_ratio_decides_its_cases_in_order() {
    let request = |actual_ratio, end, end_without, target| RaisingRatio {
        actual_ratio,
        end_temperature_in_celsius: end,
        end_temperature_without_circuit_in_celsius: end_without,
        target_temperature_in_celsius: target,
    };
    let invalid = StartOfStepPartLoadRule::raising_ratio(&request(1.5, 38.0, 26.0, 32.0)).expect_err("a bad ratio");
    assert_eq!(invalid.class_name, "ValueError");
    assert_eq!(
        invalid.message,
        "The start-of-step part-load rule's actual ratio: a part-load ratio is a fraction from 0 to 1, not 1.5."
    );
    let nan = StartOfStepPartLoadRule::raising_ratio(&request(f64::NAN, 38.0, 26.0, 32.0)).expect_err("a NaN ratio");
    assert!(nan.message.ends_with("not nan."), "{nan}");
    // The store already ends at or above the target without the circuit.
    assert_eq!(StartOfStepPartLoadRule::raising_ratio(&request(0.6, 45.0, 40.0, 40.0)).expect("no heat"), 0.0);
    // Both edges of the target band keep the actual ratio.
    assert_eq!(StartOfStepPartLoadRule::raising_ratio(&request(0.6, 40.0, 30.0, 40.0)).expect("lower edge"), 0.6);
    assert_eq!(StartOfStepPartLoadRule::raising_ratio(&request(0.6, 0.05, -1.0, 0.0)).expect("upper edge"), 0.6);
    // A circuit that ran nothing, or brought nothing, asks for the whole step.
    assert_eq!(StartOfStepPartLoadRule::raising_ratio(&request(0.0, 38.0, 30.0, 40.0)).expect("ran nothing"), 1.0);
    assert_eq!(StartOfStepPartLoadRule::raising_ratio(&request(0.6, 30.0, 35.0, 40.0)).expect("no rise"), 1.0);
    // The line from the end temperature without the circuit, and its clamp at the whole step.
    let expected =
        py_min(1.0, py_max(0.0, 1.0 * (PartLoadRule::aim_temperature_in_celsius(32.0) - 26.0) / (38.0 - 26.0)));
    assert_eq!(StartOfStepPartLoadRule::raising_ratio(&request(1.0, 38.0, 26.0, 32.0)).expect("a fraction"), expected);
    assert_eq!(StartOfStepPartLoadRule::raising_ratio(&request(1.0, 45.0, 30.0, 60.0)).expect("clamped"), 1.0);
}

/// PV mode's three outcomes: the own need's floor, the target's share of full load and the raised ratio's cap; a
/// target of 0 W leaves the raised ratio standing even with no full load.
#[test]
fn pv_mode_part_load_ratio_returns_own_need_target_share_and_raised_cap() {
    let base = PvModeRatios {
        own_part_load_ratio: 0.2,
        electrical_power_target_in_watt: 900.0,
        full_load_electrical_power_in_watt: 1500.0,
        raised_part_load_ratio: 1.0,
    };
    let share = 900.0 / 1500.0;
    assert_eq!(SpaceHeatingController::pv_mode_part_load_ratio(&base).expect("the target's share"), share);
    assert_eq!(
        SpaceHeatingController::pv_mode_part_load_ratio(&PvModeRatios { raised_part_load_ratio: 0.4, ..base })
            .expect("the raised cap"),
        0.4
    );
    assert_eq!(
        SpaceHeatingController::pv_mode_part_load_ratio(&PvModeRatios { own_part_load_ratio: 0.7, ..base })
            .expect("the own need"),
        0.7
    );
    assert_eq!(
        SpaceHeatingController::pv_mode_part_load_ratio(&PvModeRatios {
            electrical_power_target_in_watt: 0.0,
            full_load_electrical_power_in_watt: 0.0,
            ..base
        })
        .expect("outside PV mode"),
        1.0
    );
}

/// A bad ratio, a negative target or a target with no full load is a `ValueError` with Python's message.
#[test]
fn pv_mode_part_load_ratio_refuses_bad_ratios_target_and_full_load() {
    let base = PvModeRatios {
        own_part_load_ratio: 0.2,
        electrical_power_target_in_watt: 900.0,
        full_load_electrical_power_in_watt: 1500.0,
        raised_part_load_ratio: 1.0,
    };
    let bad_own = SpaceHeatingController::pv_mode_part_load_ratio(&PvModeRatios { own_part_load_ratio: 1.2, ..base })
        .expect_err("a bad own ratio");
    assert_eq!(bad_own.class_name, "ValueError");
    assert_eq!(
        bad_own.message,
        "The own need's part-load ratio: a part-load ratio is a fraction from 0 to 1, not 1.2."
    );
    let bad_raised =
        SpaceHeatingController::pv_mode_part_load_ratio(&PvModeRatios { raised_part_load_ratio: -0.1, ..base })
            .expect_err("a bad raised ratio");
    assert_eq!(
        bad_raised.message,
        "The raised part-load ratio: a part-load ratio is a fraction from 0 to 1, not -0.1."
    );
    let negative = SpaceHeatingController::pv_mode_part_load_ratio(&PvModeRatios {
        electrical_power_target_in_watt: -100.0,
        ..base
    })
    .expect_err("a negative target");
    assert_eq!(negative.message, "The energy manager's power target must not be negative, got -100.0 W.");
    let no_load = SpaceHeatingController::pv_mode_part_load_ratio(&PvModeRatios {
        full_load_electrical_power_in_watt: 0.0,
        ..base
    })
    .expect_err("a target with no full load");
    assert_eq!(
        no_load.message,
        "A power target of 900.0 W needs a full-load electricity above 0 W to turn into a ratio, got 0.0 W."
    );
}

/// Control mode 1 keeps heating exactly at the switch-off point; mode 2 ends it there, and neither starts heating
/// outside the heating season.
#[test]
fn the_two_control_laws_differ_at_the_switch_off_point() {
    let controller = SpaceHeatingController::from_handover(&example()).expect("builds");
    let switch_off = 40.0;
    let on_off = controller
        .conditions_on_off(&ConditionsOnOff {
            mode: HeatPumpSpaceHeatingMode::HEATING,
            water_temperature_input_in_celsius: switch_off,
            set_heating_flow_temperature_in_celsius: 35.0,
            summer_heating_mode: SummerMode::On,
            storage_temperature_modifier: 0.0,
            upper_temperature_offset_for_state_conditions_in_celsius: 5.0,
            lower_temperature_offset_for_state_conditions_in_celsius: 5.0,
        })
        .expect("mode 1 decides");
    assert_eq!(on_off, HeatPumpSpaceHeatingMode::HEATING);
    let with_cooling = controller
        .conditions_heating_cooling_off(&ConditionsHeatingCoolingOff {
            mode: HeatPumpSpaceHeatingMode::HEATING,
            water_temperature_input_in_celsius: switch_off,
            set_heating_flow_temperature_in_celsius: 35.0,
            summer_heating_mode: SummerMode::On,
            summer_cooling_mode: SummerMode::Off,
            storage_temperature_modifier: 0.0,
            upper_temperature_offset_for_state_conditions_in_celsius: 5.0,
            lower_temperature_offset_for_state_conditions_in_celsius: 5.0,
        })
        .expect("mode 2 decides");
    assert_eq!(with_cooling, HeatPumpSpaceHeatingMode::OFF);
    assert!(!SpaceHeatingController::heating_is_due(&HeatingDue {
        water_temperature_input_in_celsius: 20.0,
        switch_on_temperature_in_celsius: 30.0,
        summer_heating_mode: SummerMode::Off,
    }));
}

/// A day exactly at the cooling threshold, or a NaN day, is refused; no threshold allows cooling in any weather.
#[test]
fn summer_cooling_condition_refuses_a_day_at_the_threshold() {
    let controller = SpaceHeatingController::from_handover(&example()).expect("builds");
    assert_eq!(controller.summer_cooling_condition(25.0).expect("warm"), SummerMode::On);
    assert_eq!(controller.summer_cooling_condition(5.0).expect("cold"), SummerMode::Off);
    let equal = controller.summer_cooling_condition(20.0).expect_err("a day at the threshold");
    assert_eq!(equal.class_name, "ValueError");
    assert_eq!(
        equal.message,
        "daily average temperature 20.0°Cor cooling threshold temperature 20.0°C is not acceptable."
    );
    assert!(controller.summer_cooling_condition(f64::NAN).is_err());
    let any_weather = changed_handover(|value| {
        value["config"]["set_cooling_threshold_outside_temperature_in_celsius"] = json!(null);
    });
    let controller = SpaceHeatingController::from_handover(&any_weather).expect("builds");
    assert_eq!(controller.summer_cooling_condition(-5.0).expect("no threshold"), SummerMode::On);
}

/// The actual ratio's first refusal names its input's full name; without a wired store no ratio is read at all.
#[test]
fn the_actual_ratio_is_validated_twice_and_names_its_input() {
    let handover = example();
    let control = StartOfStepPartLoadControl::from_handover(&handover).expect("builds");
    assert!(control.store_is_wired());
    let invalid = inputs(&handover, &[("ActualPartLoadRatioSh", 1.5)]);
    let error = control.next_requested_raising_ratio(&invalid, true, 35.0).expect_err("an invalid actual ratio");
    assert_eq!(error.class_name, "ValueError");
    assert_eq!(
        error.message,
        "MoreAdvancedHeatPumpHPLibControllerSH # ActualPartLoadRatioSh (actual ratio): a part-load ratio is a \
         fraction from 0 to 1, not 1.5."
    );
    let unwired = changed_handover(|value| {
        let names = value["input_names"].as_array().expect("input names").clone();
        for (index, name) in names.iter().enumerate() {
            if name == "WaterTemperatureAtEndOfStepFromWaterStorageInCelsius"
                || name == "WaterTemperatureAtEndOfStepWithoutHeatPumpFromWaterStorageInCelsius"
            {
                value["connected_inputs"][index] = json!(false);
            }
        }
    });
    let control = StartOfStepPartLoadControl::from_handover(&unwired).expect("builds");
    assert!(!control.store_is_wired());
    assert!(!control.runs_fractions());
    let invalid = inputs(&unwired, &[("ActualPartLoadRatioSh", 1.5)]);
    assert_eq!(control.next_requested_raising_ratio(&invalid, true, 35.0).expect("a whole step"), 1.0);
}

/// A forced pass republishes the last free decision, and a step forced from its first pass republishes the state
/// the step before committed; the snapshot keeps the two references and the int kind of both modes.
#[test]
fn a_forced_pass_republishes_the_last_free_decision() {
    let handover = changed_handover(|value| {
        value["attributes"]["space_heating_part_load.runs_part_load"] = json!(false);
    });
    let mut twin = HeatPumpControllerShTwin::from_handover(&handover).expect("builds");
    let mut outputs = Outputs::new(handover.output_names.len());
    let heating = inputs(
        &handover,
        &[
            ("WaterTemperatureInput", 20.0),
            ("SpaceHeatingSupplyTemperatureSetInCelsius", 35.0),
            ("HeatingSeason", 1.0),
            ("DailyAverageOutsideTemperature", 5.0),
        ],
    );
    let off = inputs(
        &handover,
        &[
            ("WaterTemperatureInput", 100.0),
            ("SpaceHeatingSupplyTemperatureSetInCelsius", 35.0),
            ("HeatingSeason", 0.0),
            ("DailyAverageOutsideTemperature", 5.0),
        ],
    );
    twin.save_state();
    twin.restore_state();
    outputs.clear();
    twin.simulate(Step { timestep: 0, force_convergence: false }, &heating, &mut outputs).expect("decides");
    assert_eq!(output(&handover, &outputs, "State_SH"), 1.0);
    assert_eq!(output(&handover, &outputs, "RequestedPartLoadRatioSh"), 1.0);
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

    let state = twin.get_state();
    assert_eq!(state.len(), 12);
    assert!(state.contains(&("state_at_step_start.mode".to_string(), StateValue::Int(1))));
    assert!(state.contains(&("state_of_last_free_pass.mode".to_string(), StateValue::Int(1))));
    assert!(state.iter().any(|(path, value)| path == "state_at_step_start.target_temperature_sh_in_celsius"
        && matches!(value, StateValue::Float(_))));
}

/// `set_state` sets one path, leaves the other reference alone, ignores an unknown path and keeps the field's kind.
#[test]
fn set_state_sets_one_path_and_keeps_the_state_kinds() {
    let mut twin = HeatPumpControllerShTwin::from_handover(&example()).expect("builds");
    assert!(twin.set_state("state_at_step_start.mode", &StateValue::Int(-1)).is_ok());
    let state = twin.get_state();
    assert!(state.contains(&("state_at_step_start.mode".to_string(), StateValue::Int(-1))));
    assert!(state.contains(&("state_of_last_free_pass.mode".to_string(), StateValue::Int(0))));
    assert!(twin.set_state("state_of_last_free_pass.no_such_field", &StateValue::Int(1)).is_ok());
    assert!(twin.set_state("state_at_step_start.mode", &StateValue::Float(0.5)).is_err());
}

/// Both references start at Python's `initial_state`: off, no ratio or target, and a whole step as the own need.
#[test]
fn both_references_start_at_the_initial_state() {
    let twin = HeatPumpControllerShTwin::from_handover(&example()).expect("builds");
    let state = twin.get_state();
    for reference in ["state_at_step_start", "state_of_last_free_pass"] {
        assert!(state.contains(&(format!("{reference}.mode"), StateValue::Int(0))));
        assert!(state.contains(&(format!("{reference}.mode_without_raise"), StateValue::Int(0))));
        assert!(state.contains(&(format!("{reference}.requested_part_load_ratio_sh"), StateValue::Float(0.0))));
        assert!(state.contains(&(format!("{reference}.target_temperature_sh_in_celsius"), StateValue::Float(0.0))));
        assert!(state.contains(&(format!("{reference}.part_load_ratio_without_raise_sh"), StateValue::Float(1.0))));
        assert!(state.contains(&(format!("{reference}.own_need_electrical_power_in_watt"), StateValue::Float(0.0))));
    }
}

/// Where the rule runs fractions, a forced pass overwrites only the requested-ratio port with this pass's actual
/// ratio; the state keeps the ratio the last free pass decided.
#[test]
fn a_forced_pass_holds_the_actual_ratio_without_changing_the_state() {
    let handover = example();
    let mut twin = HeatPumpControllerShTwin::from_handover(&handover).expect("builds");
    let mut outputs = Outputs::new(handover.output_names.len());
    let operating_point = |actual_ratio| {
        inputs(
            &handover,
            &[
                ("WaterTemperatureInput", 20.0),
                ("SpaceHeatingSupplyTemperatureSetInCelsius", 35.0),
                ("HeatingSeason", 1.0),
                ("DailyAverageOutsideTemperature", 5.0),
                ("WaterTemperatureAtEndOfStepFromWaterStorageInCelsius", 38.0),
                ("WaterTemperatureAtEndOfStepWithoutHeatPumpFromWaterStorageInCelsius", 26.0),
                ("ActualPartLoadRatioSh", actual_ratio),
            ],
        )
    };
    twin.save_state();
    twin.restore_state();
    outputs.clear();
    twin.simulate(Step { timestep: 0, force_convergence: false }, &operating_point(0.5), &mut outputs)
        .expect("decides");
    let mode = output(&handover, &outputs, "State_SH");
    let target = output(&handover, &outputs, "TargetTemperatureShInCelsius");
    let own_need = output(&handover, &outputs, "OwnNeedElectricalPowerInWatt");
    let requested = output(&handover, &outputs, "RequestedPartLoadRatioSh");

    outputs.clear();
    twin.simulate(Step { timestep: 0, force_convergence: true }, &operating_point(0.25), &mut outputs).expect("holds");
    assert_eq!(output(&handover, &outputs, "RequestedPartLoadRatioSh"), 0.25);
    assert_eq!(output(&handover, &outputs, "State_SH"), mode);
    assert_eq!(output(&handover, &outputs, "TargetTemperatureShInCelsius"), target);
    assert_eq!(output(&handover, &outputs, "OwnNeedElectricalPowerInWatt"), own_need);
    assert!(twin
        .get_state()
        .contains(&("state_of_last_free_pass.requested_part_load_ratio_sh".to_string(), StateValue::Float(requested))));
}
