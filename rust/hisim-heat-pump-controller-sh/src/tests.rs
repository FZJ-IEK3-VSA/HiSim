//! Unit tests of the whole space-heating component beyond the component harness: the values Python derives from three
//! configurations, every refusal of a configuration, the state's kinds, the band's floor, every case of the
//! part-load rule, PV mode's outcomes and refusals, the cooling condition and a forced pass.

use hisim_twin::numbers::{py_max, py_min};
use hisim_twin::{Handover, Kind, Outputs, StateRecord, StateValue, Step, Twin};
use serde_json::{json, Value};

use crate::controller_space_heating::{
    ConditionsHeatingCoolingOff, ConditionsOnOff, HeatPumpControllerShTwin, HeatPumpSpaceHeatingControllerState,
    HeatPumpSpaceHeatingMode, HeatingBand, HeatingDue, PvModeRatios, SpaceHeatingController,
    SpaceHeatingControllerConfig, SummerMode, SwitchTemperatures,
};
use crate::explicit_state_controller::Controller;
use crate::heating_curve::HeatDistributionSystemType;
use crate::part_load::{PartLoadRule, RaisingRatio, StartOfStepPartLoadControl, StartOfStepPartLoadRule};

/// A real whole hand-over of the controller, in `/task/handover_example.json`'s shape.
const HANDOVER: &str = include_str!("../tests/handover_example.json");

/// The actual-ratio input's full name plus the suffix `part_load.py` adds in a refusal, for the example component.
const DEFAULT_FULLNAME: &str = "MoreAdvancedHeatPumpHPLibControllerSH # ActualPartLoadRatioSh (actual ratio)";

/// The example hand-over, parsed.
fn example() -> Handover {
    Handover::parse(HANDOVER).expect("the example hand-over parses")
}

/// The whole example hand-over with one value changed, as a different interface of the same component.
fn changed_handover(change: impl FnOnce(&mut Value)) -> Handover {
    let mut value: Value = serde_json::from_str(HANDOVER).expect("the example is JSON");
    change(&mut value);
    Handover::parse(&value.to_string()).expect("the changed hand-over parses")
}

/// A whole hand-over of the example's shape with configuration overrides and the run's step length.
fn whole_handover(changes: &[(&str, Value)], seconds_per_timestep: i64) -> Handover {
    changed_handover(|value| {
        for (name, replacement) in changes {
            value["config"][*name] = replacement.clone();
        }
        value["seconds_per_timestep"] = json!(seconds_per_timestep);
        value["simulation_parameters"]["seconds_per_timestep"] = json!(seconds_per_timestep);
    })
}

/// The state `initial_state` sets before the first step, as Python's `component_from_handover` reports it.
fn expected_initial_state() -> HeatPumpSpaceHeatingControllerState {
    HeatPumpSpaceHeatingControllerState {
        mode: HeatPumpSpaceHeatingMode::OFF,
        requested_part_load_ratio_sh: 0.0,
        target_temperature_sh_in_celsius: 0.0,
        mode_without_raise: HeatPumpSpaceHeatingMode::OFF,
        part_load_ratio_without_raise_sh: 1.0,
        own_need_electrical_power_in_watt: 0.0,
    }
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
        value["simulation_parameters"]["part_load_above_seconds"] = json!(900.0);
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

/// One configuration and the derived values Python's `component_from_handover`, `i_prepare_simulation` and
/// `standin.Twin` compute from it, with the example's 600 s part-load threshold and all inputs connected.
#[derive(Debug)]
struct DerivedValuesCase {
    /// The harness's name for the configuration.
    name: &'static str,
    /// The realized configuration fields that replace the example's.
    changes: Vec<(&'static str, Value)>,
    /// The run's step length, in s.
    seconds_per_timestep: i64,
    /// The six fields the constructor derives from the configuration.
    config: SpaceHeatingControllerConfig,
    /// `space_heating_part_load.runs_part_load`, as the run's parameters decide it.
    runs_part_load: bool,
    /// `runs_fractions`: the part-load threshold and the wired store together.
    runs_fractions: bool,
    /// The name the actual-ratio input gives a bad ratio in its refusal.
    fullname: &'static str,
}

/// Assert every value Python derives for one configuration, including both initial state references.
fn assert_derived_values(case: &DerivedValuesCase) {
    let handover = whole_handover(&case.changes, case.seconds_per_timestep);
    let twin = HeatPumpControllerShTwin::from_handover(&handover).expect(case.name);
    assert_eq!(twin.controller.config, case.config, "{}", case.name);
    let part_load = &twin.controller.space_heating_part_load;
    assert!(part_load.store_is_wired(), "{}", case.name);
    assert_eq!(part_load.runs_part_load, case.runs_part_load, "{}", case.name);
    assert_eq!(part_load.runs_fractions(), case.runs_fractions, "{}", case.name);
    assert_eq!(part_load.actual_ratio_name.as_str(), case.fullname, "{}", case.name);
    assert!(part_load.target.is_some(), "{}", case.name);
    assert_eq!(twin.controller.initial_state(), expected_initial_state(), "{}", case.name);
    assert_eq!(twin.lifecycle.state_at_step_start, expected_initial_state(), "{}", case.name);
    assert_eq!(twin.lifecycle.state_of_last_free_pass, expected_initial_state(), "{}", case.name);
}

/// Three configurations' derived values, recorded from Python's `standin.component_from_handover` followed by
/// `i_prepare_simulation` and from `standin.Twin` for the wired ports: mode, band, room setpoint, cooling threshold,
/// emitter, part-load threshold, the actual-ratio input's full name, target output and both initial state records.
#[test]
fn the_constructor_derives_the_values_python_computes() {
    let cases = [
        DerivedValuesCase {
            name: "floor_900s",
            changes: vec![],
            seconds_per_timestep: 900,
            config: SpaceHeatingControllerConfig {
                mode: 1,
                upper_temperature_offset_for_state_conditions_in_celsius: 5.0,
                lower_temperature_offset_for_state_conditions_in_celsius: 5.0,
                set_heating_temperature_for_building_in_celsius: 20.0,
                set_cooling_threshold_outside_temperature_in_celsius: Some(20.0),
                heat_distribution_system_type: HeatDistributionSystemType::Floorheating,
            },
            runs_part_load: true,
            runs_fractions: true,
            fullname: DEFAULT_FULLNAME,
        },
        DerivedValuesCase {
            name: "radiator_narrow_60s",
            changes: vec![
                ("heat_distribution_system_type", json!("RADIATOR")),
                ("set_heating_temperature_for_building_in_celsius", json!(22.0)),
                ("upper_temperature_offset_for_state_conditions_in_celsius", json!(3.0)),
                ("lower_temperature_offset_for_state_conditions_in_celsius", json!(8.0)),
                ("set_cooling_threshold_outside_temperature_in_celsius", Value::Null),
            ],
            seconds_per_timestep: 60,
            config: SpaceHeatingControllerConfig {
                mode: 1,
                upper_temperature_offset_for_state_conditions_in_celsius: 3.0,
                lower_temperature_offset_for_state_conditions_in_celsius: 8.0,
                set_heating_temperature_for_building_in_celsius: 22.0,
                set_cooling_threshold_outside_temperature_in_celsius: None,
                heat_distribution_system_type: HeatDistributionSystemType::Radiator,
            },
            runs_part_load: false,
            runs_fractions: false,
            fullname: DEFAULT_FULLNAME,
        },
        DerivedValuesCase {
            name: "cooling_floor_900s",
            changes: vec![
                ("mode", json!(2)),
                ("set_heating_temperature_for_building_in_celsius", json!(21.0)),
                ("upper_temperature_offset_for_state_conditions_in_celsius", json!(4.0)),
                ("lower_temperature_offset_for_state_conditions_in_celsius", json!(6.0)),
                ("set_cooling_threshold_outside_temperature_in_celsius", json!(18.5)),
            ],
            seconds_per_timestep: 900,
            config: SpaceHeatingControllerConfig {
                mode: 2,
                upper_temperature_offset_for_state_conditions_in_celsius: 4.0,
                lower_temperature_offset_for_state_conditions_in_celsius: 6.0,
                set_heating_temperature_for_building_in_celsius: 21.0,
                set_cooling_threshold_outside_temperature_in_celsius: Some(18.5),
                heat_distribution_system_type: HeatDistributionSystemType::Floorheating,
            },
            runs_part_load: true,
            runs_fractions: true,
            fullname: DEFAULT_FULLNAME,
        },
    ];
    for case in &cases {
        assert_derived_values(case);
    }
}

/// The full name Python's `ComponentInput.fullname` computes from a changed component identity and the port's field
/// name: `"<component name> # <field name>"`, with `part_load.py`'s suffix. Python's stand-in gives
/// `"WholeControllerSH # ActualPartLoadRatioSh (actual ratio): ..."` for a bad ratio.
#[test]
fn the_actual_ratio_name_follows_the_component_and_port_names() {
    let handover = changed_handover(|value| {
        value["component_name"] = json!("WholeControllerSH");
        value["config"]["component_id"]["name"] = json!("WholeControllerSH");
    });
    let twin = HeatPumpControllerShTwin::from_handover(&handover).expect("the renamed component builds");
    let invalid = inputs(&handover, &[("ActualPartLoadRatioSh", 1.5)]);
    let error = twin
        .controller
        .space_heating_part_load
        .next_requested_raising_ratio(&invalid, true, 35.0)
        .expect_err("an invalid actual ratio");
    assert_eq!(error.class_name, "ValueError");
    assert_eq!(
        error.message,
        "WholeControllerSH # ActualPartLoadRatioSh (actual ratio): a part-load ratio is a fraction from 0 to 1, \
         not 1.5."
    );
}

/// `runs_part_load` reads the run's step length from `simulation_parameters`, not the common hand-over's field.
#[test]
fn the_part_load_threshold_uses_the_simulation_parameters() {
    let handover = changed_handover(|value| {
        value["seconds_per_timestep"] = json!(900);
        value["simulation_parameters"]["seconds_per_timestep"] = json!(60);
    });
    let twin = HeatPumpControllerShTwin::from_handover(&handover).expect("the hand-over builds");
    assert!(!twin.controller.space_heating_part_load.runs_part_load);
    assert!(!twin.controller.space_heating_part_load.runs_fractions());
}

/// Every control law other than 1 or 2 fails `build()` with Python's message, before the emitter check.
#[test]
fn every_invalid_control_mode_is_refused_with_pythons_message() {
    for mode in [0, 3, -1] {
        let handover = whole_handover(&[("mode", json!(mode))], 900);
        let refusal = HeatPumpControllerShTwin::from_handover(&handover).expect_err("an invalid mode");
        assert_eq!(refusal.class_name, "ValueError", "{mode}");
        assert_eq!(
            refusal.message,
            format!(
                "MoreAdvancedHeatPumpHPLibControllerSH: the space-heating controller's mode must be 1 (on/off) or \
                 2 (heating, cooling, off), got {mode}."
            ),
            "{mode}"
        );
    }
    let both = whole_handover(&[("mode", json!(3)), ("heat_distribution_system_type", json!("RADIATOR"))], 900);
    let refusal = HeatPumpControllerShTwin::from_handover(&both).expect_err("two invalid fields");
    assert!(refusal.message.contains("mode must be 1 (on/off) or 2"), "{refusal}");
}

/// Control mode 2 with either emitter that cannot cool fails `build()` with Python's `repr` of the enum member.
#[test]
fn mode_two_refuses_every_emitter_but_floor_heating() {
    let cases = [
        ("RADIATOR", "<HeatDistributionSystemType.RADIATOR: 'RADIATOR'>"),
        (
            "LOW_TEMPERATURE_RADIATOR",
            "<HeatDistributionSystemType.LOW_TEMPERATURE_RADIATOR: 'LOW_TEMPERATURE_RADIATOR'>",
        ),
    ];
    for (emitter, python_repr) in cases {
        let handover = whole_handover(&[("mode", json!(2)), ("heat_distribution_system_type", json!(emitter))], 900);
        let refusal = HeatPumpControllerShTwin::from_handover(&handover).expect_err("an emitter that cannot cool");
        assert_eq!(refusal.class_name, "ValueError", "{emitter}");
        assert_eq!(
            refusal.message,
            format!(
                "MoreAdvancedHeatPumpHPLibControllerSH: the space-heating controller's mode 2 cools through the \
                 emitter, which only floor heating can do, but the emitter is {python_repr}."
            ),
            "{emitter}"
        );
    }
}

/// `build()` accepts mode 1 with any emitter, mode 2 with floor heating, and a cooling threshold of Python's `None`.
#[test]
fn the_build_checks_accept_their_boundaries() {
    let radiator = whole_handover(&[("heat_distribution_system_type", json!("RADIATOR"))], 60);
    assert!(HeatPumpControllerShTwin::from_handover(&radiator).is_ok());
    let cooling = whole_handover(&[("mode", json!(2))], 900);
    assert!(HeatPumpControllerShTwin::from_handover(&cooling).is_ok());
    let any_weather = whole_handover(
        &[("mode", json!(2)), ("set_cooling_threshold_outside_temperature_in_celsius", Value::Null)],
        60,
    );
    assert!(HeatPumpControllerShTwin::from_handover(&any_weather).is_ok());
}

/// The three wire names map to the enum members, and any other name is refused with a `ValueError`.
#[test]
fn every_emitter_wire_name_maps_to_its_member_and_others_are_refused() {
    let cases = [
        ("RADIATOR", HeatDistributionSystemType::Radiator, "<HeatDistributionSystemType.RADIATOR: 'RADIATOR'>"),
        (
            "FLOORHEATING",
            HeatDistributionSystemType::Floorheating,
            "<HeatDistributionSystemType.FLOORHEATING: 'FLOORHEATING'>",
        ),
        (
            "LOW_TEMPERATURE_RADIATOR",
            HeatDistributionSystemType::LowTemperatureRadiator,
            "<HeatDistributionSystemType.LOW_TEMPERATURE_RADIATOR: 'LOW_TEMPERATURE_RADIATOR'>",
        ),
    ];
    for (name, member, python_repr) in cases {
        let mapped = HeatDistributionSystemType::from_wire(name).expect("a member");
        assert_eq!(mapped, member, "{name}");
        assert_eq!(mapped.python_repr(), python_repr, "{name}");
    }
    for name in ["FLOOR", "AUTO", ""] {
        let handover = whole_handover(&[("heat_distribution_system_type", json!(name))], 900);
        let refusal = HeatPumpControllerShTwin::from_handover(&handover).expect_err("an unknown emitter");
        assert_eq!(refusal.class_name, "ValueError", "{name}");
        assert!(refusal.message.contains("names no member of HeatDistributionSystemType"), "{refusal}");
    }
}

/// A missing field, a mistyped field, absent simulation parameters or a missing port fails at construction.
#[test]
fn missing_or_mistyped_interface_values_are_refused() {
    let missing_field = changed_handover(|value| {
        assert!(value["config"].as_object_mut().expect("a configuration object").remove("mode").is_some());
    });
    let refusal = HeatPumpControllerShTwin::from_handover(&missing_field).expect_err("a missing field");
    assert_eq!(refusal.class_name, "ValueError");
    assert!(refusal.message.contains("mode"), "{refusal}");

    let mistyped = whole_handover(&[("upper_temperature_offset_for_state_conditions_in_celsius", json!("5.0"))], 900);
    let refusal = HeatPumpControllerShTwin::from_handover(&mistyped).expect_err("a string for a float field");
    assert_eq!(refusal.class_name, "ValueError");
    assert!(refusal.message.contains("upper_temperature_offset_for_state_conditions_in_celsius"), "{refusal}");

    let no_parameters = changed_handover(|value| {
        assert!(value.as_object_mut().expect("an object").remove("simulation_parameters").is_some());
    });
    let refusal = HeatPumpControllerShTwin::from_handover(&no_parameters).expect_err("no run parameters");
    assert_eq!(refusal.class_name, "ValueError");
    assert!(refusal.message.contains("simulation_parameters"), "{refusal}");

    let no_port = changed_handover(|value| {
        value["input_names"].as_array_mut().expect("input names").remove(0);
        value["connected_inputs"].as_array_mut().expect("connected inputs").remove(0);
    });
    let refusal = HeatPumpControllerShTwin::from_handover(&no_port).expect_err("a missing port");
    assert_eq!(refusal.class_name, "ValueError");
    assert!(refusal.message.contains("WaterTemperatureInput"), "{refusal}");
}

/// The Rust state record declares the int and float kinds of Python's `NamedTuple`, for both references.
#[test]
fn the_state_record_declares_pythons_kinds() {
    let declared: &[(&str, Kind)] = &[
        ("mode", Kind::Int),
        ("requested_part_load_ratio_sh", Kind::Float),
        ("target_temperature_sh_in_celsius", Kind::Float),
        ("mode_without_raise", Kind::Int),
        ("part_load_ratio_without_raise_sh", Kind::Float),
        ("own_need_electrical_power_in_watt", Kind::Float),
    ];
    assert_eq!(HeatPumpSpaceHeatingControllerState::FIELDS, declared);
    let twin = HeatPumpControllerShTwin::from_handover(&example()).expect("the example builds");
    let entries = twin.get_state();
    assert_eq!(entries.len(), 2 * declared.len());
    for (path, value) in entries {
        let name = path
            .strip_prefix("state_at_step_start.")
            .or_else(|| path.strip_prefix("state_of_last_free_pass."))
            .expect("one of the two references");
        let kind = declared.iter().find(|(field, _)| *field == name).map(|(_, kind)| *kind).expect("a declared field");
        assert_eq!(value.kind(), kind, "{path}");
    }
}

/// A whole component builds both state references from `initial_state`, never from a prepared snapshot.
#[test]
fn the_state_record_refuses_the_prepared_snapshot_reader() {
    let refusal =
        <HeatPumpSpaceHeatingControllerState as StateRecord>::from_attributes(&example(), "state_at_step_start.")
            .expect_err("a whole component has no prepared state");
    assert_eq!(refusal.class_name, "ValueError");
    assert!(refusal.message.contains("configuration"), "{refusal}");
}
