//! Unit tests of the laws the electric heater's controller implements, not of Python's recorded outputs.
//!
//! Whether the twin gives Python's bits is the harness's question: `tests/rust_twins/test_electric_heating_controller.py`
//! steps the same cases against Python and the twin live and replays recorded traces. No test here holds a number
//! printed by Python: every expected value follows from a law written out in the test, from round inputs. `build`
//! aims at 60 °C and derives a supply set of `60 + hysteresis` °C; a hot-water charge starts below
//! `60 − hysteresis` °C, a running charge ends at 60 °C, and its lift is `max(60 − tank, 0) + hysteresis` in that
//! order; space heating runs when the season's input is `> 0.5`. An edge is checked by the branch it takes: a NaN
//! fails every comparison, an infinitely cold tank asks for an infinite lift, `-0.0` and subnormals take the finite
//! branch Python's comparisons give. The fixed external values carry `// source:` on their line, and every refusal
//! keeps Python's class and the part of its message a caller reads.
//!
//! Each hand-over has `/task/handover_example.json`'s shape (copied to `handover_example.json`). Strict JSON writes
//! a non-finite configuration float as `null`, as Python's `handover_json` does, which the reader decodes as a NaN.

use hisim_component::{Component, Handover, Outputs, StateValue, Step};
use serde_json::{json, Value};

use crate::dual_circuit_system::{
    DiverterValve, DualCircuitHotWater, HeatingMode, HotWaterChargeNeeded, HysteresisRequest, LiftRequest,
    SpaceHeatingNeeded,
};
use crate::generic_electric_heating::{
    ElectricHeatingControllerTwin, ELECTRIC_HEATER_CONTROLLER_DESCRIPTION, HYSTERESIS_FIELD_NAME, UNKNOWN_MODE_MESSAGE,
    WARM_WATER_TEMPERATURE_AIM_IN_CELSIUS,
};

/// The warm-water temperature a charge ends at, in °C.
const AIM: f64 = 60.0; // source: hisim/components/generic_electric_heating.py, ElectricHeatingController.build
/// The electric heater has no space-heating water: it passes 0 °C against an artificial 60 °C set temperature.
const SPACE_HEATING_WATER: f64 = 0.0; // source: hisim/components/generic_electric_heating.py, determine_operating_mode
const SPACE_HEATING_SET: f64 = 60.0; // source: hisim/components/generic_electric_heating.py, determine_operating_mode
/// The heating-season input above which space heating runs.
const SEASON_THRESHOLD: f64 = 0.5; // source: hisim/components/generic_electric_heating.py, ElectricHeatingController.i_simulate
/// The example configuration's hysteresis, in K, and its run's step length, in s.
const DEFAULT_HYSTERESIS: f64 = 15.0; // source: src/handover_example.json, config.hysteresis_water_temperature_offset
const STEP_SECONDS: i64 = 900; // source: src/handover_example.json, simulation_parameters.seconds_per_timestep
/// The four modes Python's enum names, published as floats in the `HeatingMode` output.
const MODE_OFF: f64 = 0.0; // source: hisim/components/dual_circuit_system.py, HeatingMode.OFF
const MODE_SPACE_HEATING: f64 = 1.0; // source: hisim/components/dual_circuit_system.py, HeatingMode.SPACE_HEATING
const MODE_DHW: f64 = 2.0; // source: hisim/components/dual_circuit_system.py, HeatingMode.DOMESTIC_HOT_WATER
const MODE_PARALLEL: f64 = 3.0; // source: hisim/components/dual_circuit_system.py, HeatingMode.SPACE_HEATING_AND_DOMESTIC_HOT_WATER_IN_PARALLEL

/// `/task/handover_example.json`'s shape, as a JSON value a test may change before parsing it as a `Handover`.
fn example() -> Value {
    serde_json::from_str(include_str!("handover_example.json")).expect("the example parses as JSON")
}

/// Strict JSON writes a non-finite configuration float as `null`, as Python's `handover_json` does.
fn config_number(value: f64) -> Value {
    if value.is_finite() {
        json!(value)
    } else {
        Value::Null
    }
}

/// Parse a changed example as a whole component's hand-over.
fn parse(value: &Value) -> Handover {
    Handover::parse(&value.to_string()).expect("the whole hand-over parses")
}

/// One whole hand-over of the example's shape, with the configuration and the ports the case declares.
fn handover_with(with_dhw: bool, parallel: bool, hysteresis_in_kelvin: f64) -> Handover {
    let mut value = example();
    value["config"]["with_domestic_hot_water_preparation"] = json!(with_dhw);
    value["config"]["parallel_space_heating_and_dhw_option"] = json!(parallel);
    value["config"]["hysteresis_water_temperature_offset"] = config_number(hysteresis_in_kelvin);
    if !with_dhw {
        let names = value["input_names"].as_array().expect("input names").clone();
        let index = names
            .iter()
            .position(|name| name == "WaterTemperatureInputFromWarmWaterStorage")
            .expect("the example declares the tank's start temperature");
        value["input_names"].as_array_mut().expect("input names").remove(index);
        value["connected_inputs"].as_array_mut().expect("connections").remove(index);
    }
    parse(&value)
}

/// The example's hot-water, parallel configuration with one hysteresis width.
fn handover_with_hysteresis(hysteresis_in_kelvin: f64) -> Handover {
    let mut value = example();
    value["config"]["hysteresis_water_temperature_offset"] = config_number(hysteresis_in_kelvin);
    parse(&value)
}

/// The inputs of one call, in the hand-over's order; the tank's value is ignored where it is not declared.
fn inputs_of(handover: &Handover, season: f64, tank: f64) -> Vec<f64> {
    handover
        .input_names
        .iter()
        .map(|name| match name.as_str() {
            "HeatingSeason" => season,
            "WaterTemperatureInputFromWarmWaterStorage" => tank,
            _ => 0.0,
        })
        .collect()
}

/// Compare two floats by their bits, so the test also catches a different zero, a NaN that became a zero or a
/// one-bit difference in the operation order.
fn assert_bits(got: f64, want: f64, what: &str) {
    if want.is_nan() {
        assert!(got.is_nan(), "{what}: got {got:?}, the law gives a NaN");
    } else {
        assert_eq!(got.to_bits(), want.to_bits(), "{what}: got {got:?}, the law gives {want:?}");
    }
}

/// The three floats one unforced pass publishes, in the hand-over's output order: lift, supply set, mode.
fn published(outputs: &[Option<f64>]) -> [f64; 3] {
    assert_eq!(outputs.len(), 3, "a pass publishes all three outputs");
    std::array::from_fn(|index| outputs[index].expect("the step publishes every output"))
}

/// One unforced pass of a whole component, from the mode its timestep begins with. The mode is first set as a
/// snapshot would, then saved and restored, so the step sees it both as `controller_mode` and as the previous mode.
fn pass(with_dhw: bool, parallel: bool, hysteresis: f64, season: f64, tank: f64, previous_mode: i64) -> [f64; 3] {
    let handover = handover_with(with_dhw, parallel, hysteresis);
    let mut twin = ElectricHeatingControllerTwin::from_handover(&handover).expect("the configuration builds");
    twin.set_state("controller_mode", &StateValue::Int(previous_mode)).expect("a mode of Python's enum");
    twin.save_state();
    twin.restore_state();
    let inputs = inputs_of(&handover, season, tank);
    let mut outputs = Outputs::new(handover.output_names.len());
    twin.simulate(Step { timestep: 0, force_convergence: false }, &inputs, &mut outputs).expect("a free pass");
    published(outputs.values())
}

/// `DualCircuitHotWater.lift_in_kelvin`'s law: Python's `max(aim - tank, 0.0) + hysteresis`, in that order. Python's
/// `max` keeps its first argument on a tie and on a NaN, because `0.0 > x` is false for a NaN.
fn stated_lift(aim: f64, tank: f64, hysteresis: f64) -> f64 {
    let distance = aim - tank;
    let floored = if 0.0 > distance { 0.0 } else { distance };
    floored + hysteresis
}

/// Python's refusal of an invalid hysteresis, with `repr`'s spelling of the value.
fn hysteresis_message(spelling: &str) -> String {
    // source: hisim/components/dual_circuit_system.py, DiverterValve.require_valid_hysteresis
    format!(
        concat!(
            "The electric heater's controller needs hysteresis_water_temperature_offset above 0 K and below its ",
            "60.0 °C warm-water set temperature, got {spelling} K: a hot-water charge starts at the set temperature ", // source: hisim/components/generic_electric_heating.py, ElectricHeatingController.build (60.0 °C aim)
            "less this hysteresis, so a negative value charges above the set temperature, 0 starts and ends a charge ",
            "at one point, and a value at or above the set temperature never starts one."
        ),
        spelling = spelling
    )
}

/// The hysteresis check `build` makes, with the controller's field and description.
fn check_hysteresis(hysteresis: f64) -> Result<(), hisim_component::Refusal> {
    DiverterValve::require_valid_hysteresis(&HysteresisRequest {
        hysteresis_in_kelvin: hysteresis,
        set_temperature_in_celsius: AIM,
        field_name: HYSTERESIS_FIELD_NAME,
        controller_description: ELECTRIC_HEATER_CONTROLLER_DESCRIPTION,
    })
}

/// `build` derives the stated 60 °C aim and the `60 + hysteresis` °C supply set from the realized configuration,
/// starts in the off mode under both state names, takes the run's step length from `simulation_parameters` and binds
/// the tank's input only when hot water is prepared. Catches a builder that reads prepared internals, mixes up the
/// two modes, uses a step length it was not given, or binds a port the configuration does not declare.
#[test]
fn the_constructor_derives_the_aim_supply_set_off_modes_and_ports() {
    let example = example();
    let step_seconds = example["simulation_parameters"]["seconds_per_timestep"].as_i64().expect("a step length");
    assert_eq!(step_seconds, STEP_SECONDS);
    assert_eq!(example["config"]["hysteresis_water_temperature_offset"].as_f64(), Some(DEFAULT_HYSTERESIS));
    assert_eq!(WARM_WATER_TEMPERATURE_AIM_IN_CELSIUS, AIM);

    for hysteresis in [5.0, DEFAULT_HYSTERESIS, 59.5] {
        let handover = handover_with(true, true, hysteresis);
        let twin = ElectricHeatingControllerTwin::from_handover(&handover).expect("the configuration builds");
        assert!(twin.config.with_domestic_hot_water_preparation);
        assert!(twin.config.parallel_space_heating_and_dhw_option);
        assert_eq!(twin.config.hysteresis_water_temperature_offset, hysteresis);
        assert_eq!(twin.warm_water_temperature_aim_in_celsius, AIM);
        assert_bits(
            twin.hot_water_supply_temperature_set_in_celsius,
            AIM + hysteresis,
            "the supply set is the 60 °C aim plus the hysteresis",
        );
        assert_eq!(twin.controller_mode, HeatingMode::Off);
        assert_eq!(twin.previous_controller_mode, HeatingMode::Off);
        assert_eq!(twin.my_simulation_parameters.seconds_per_timestep, step_seconds);
        assert_eq!(twin.inputs.heating_season_channel.name, "HeatingSeason");
        assert_eq!(twin.outputs.heating_mode_output_channel.name, "HeatingMode");
        assert_eq!(
            handover.output_names,
            ["DeltaTemperatureNeededForDHW", "SupplyTemperatureSetForDHWInCelsius", "HeatingMode"]
        );
        assert!(twin.inputs.water_temperature_input_channel_dhw.is_some());
    }

    let without_hot_water = handover_with(false, false, DEFAULT_HYSTERESIS);
    let twin = ElectricHeatingControllerTwin::from_handover(&without_hot_water).expect("no hot water builds");
    assert!(!twin.config.with_domestic_hot_water_preparation);
    assert!(twin.inputs.water_temperature_input_channel_dhw.is_none());
    assert_bits(
        twin.hot_water_supply_temperature_set_in_celsius,
        AIM + DEFAULT_HYSTERESIS,
        "the supply set is derived even without hot-water preparation",
    );
}

/// At a 60 °C aim and 15 K hysteresis a charge starts strictly below `60 − 15 = 45` °C and asks for
/// `max(60 − tank, 0) + 15` K: 40 °C gives `20 + 15 = 35` K in the parallel mode. At the switch-on point, in the
/// band, at the aim and above it, no charge starts and only space heating remains, with no lift. Catches a control
/// that uses `<=` at the switch-on point, publishes a lift in a non-charging mode, or drops the hysteresis from the
/// lift.
#[test]
fn a_charge_starts_below_the_switch_on_point_with_the_lift_of_its_distance_below_the_aim() {
    let hysteresis = DEFAULT_HYSTERESIS;
    let switch_on = AIM - hysteresis;
    assert_eq!(switch_on, 45.0, "60 − 15 = 45 °C");
    let just_below = f64::from_bits(switch_on.to_bits() - 1);
    assert!(just_below < switch_on, "the next float below the switch-on point");

    for tank in [40.0, just_below] {
        let [lift, supply, mode] = pass(true, true, hysteresis, 1.0, tank, 0);
        assert_bits(lift, stated_lift(AIM, tank, hysteresis), "lift = max(60 − tank, 0) + 15 K");
        assert_bits(supply, AIM + hysteresis, "60 + 15 = 75 °C");
        assert_bits(mode, MODE_PARALLEL, "a charge and space heating run in parallel");
    }
    let [cold_lift, _, _] = pass(true, true, hysteresis, 1.0, 40.0, 0);
    assert_bits(cold_lift, 20.0 + 15.0, "60 − 40 + 15 = 35 K");

    for tank in [switch_on, 50.0, AIM, 65.0] {
        let [lift, supply, mode] = pass(true, true, hysteresis, 1.0, tank, 0);
        assert_bits(lift, 0.0, "no charge publishes no lift");
        assert_bits(supply, AIM + hysteresis, "the supply set does not depend on the tank");
        assert_bits(mode, MODE_SPACE_HEATING, "the season still asks for space heating");
    }
}

/// A charge already running in mode 2 or 3 goes on while the tank is below the 60 °C aim: at 50 °C it asks for
/// `60 − 50 + 15 = 25` K, in the parallel mode when both circuits may run and in mode 2 without the parallel option.
/// One bit below the aim the latch still runs, at the aim it ends the charge; a step that began off or
/// space-heating-only does not latch. Catches a control that ends a running charge at the switch-on point,
/// forgets the parallel mode's latch, or charges past the aim.
#[test]
fn a_running_charge_latches_until_the_tank_reaches_the_aim() {
    let hysteresis = DEFAULT_HYSTERESIS;
    let tank = 50.0;
    let want_lift = (AIM - tank) + hysteresis;
    assert_eq!(want_lift, 25.0, "60 − 50 + 15 = 25 K");

    for previous in [2, 3] {
        let [lift, supply, mode] = pass(true, true, hysteresis, 1.0, tank, previous);
        assert_bits(lift, want_lift, "a latched charge asks for 25 K");
        assert_bits(supply, AIM + hysteresis, "the supply set is 75 °C");
        assert_bits(mode, MODE_PARALLEL, "both circuits run with the parallel option");
    }
    for previous in [0, 1] {
        let [lift, _, mode] = pass(true, true, hysteresis, 1.0, tank, previous);
        assert_bits(lift, 0.0, "a mode outside CHARGING_MODES does not latch");
        assert_bits(mode, MODE_SPACE_HEATING, "only space heating runs");
    }
    let just_below_aim = f64::from_bits(AIM.to_bits() - 1);
    assert!(just_below_aim < AIM, "the next float below the aim");
    let [lift, _, mode] = pass(true, true, hysteresis, 1.0, just_below_aim, 2);
    assert_bits(lift, (AIM - just_below_aim) + hysteresis, "a charge still runs one bit below the aim");
    assert_bits(mode, MODE_PARALLEL, "the parallel mode latches up to the aim");

    let [lift, _, mode] = pass(true, true, hysteresis, 1.0, AIM, 2);
    assert_bits(lift, 0.0, "a charge ends at the 60 °C aim");
    assert_bits(mode, MODE_SPACE_HEATING, "only space heating remains");

    let [lift, _, mode] = pass(true, false, hysteresis, 1.0, tank, 2);
    assert_bits(lift, want_lift, "the exclusive valve charges with the same lift");
    assert_bits(mode, MODE_DHW, "without the parallel option hot water has priority");
}

/// With `> 0.5` as the season's threshold, 0.5 leaves space heating off and the next float above it turns it on.
/// A cold tank at 20 °C asks for `60 − 20 + 15 = 55` K in mode 2 outside the season, in mode 3 in the season with
/// the parallel option and in mode 2 without it: hot water has priority. Without hot-water preparation the season
/// alone decides between modes 0 and 1. Catches a `>=` season threshold, a valve that runs both circuits when the
/// option is off, or a mode read from the wrong branch.
#[test]
fn hot_water_has_priority_over_space_heating_and_the_season_threshold_is_strict() {
    let hysteresis = DEFAULT_HYSTERESIS;
    let tank = 20.0;
    let charge_lift = (AIM - tank) + hysteresis;
    assert_eq!(charge_lift, 55.0, "60 − 20 + 15 = 55 K");
    let just_above = f64::from_bits(SEASON_THRESHOLD.to_bits() + 1);
    assert!(just_above > SEASON_THRESHOLD, "the next float above 0.5");

    for (season, parallel, want_mode) in [
        (0.0, true, MODE_DHW),
        (SEASON_THRESHOLD, true, MODE_DHW),
        (0.0, false, MODE_DHW),
        (SEASON_THRESHOLD, false, MODE_DHW),
        (1.0, true, MODE_PARALLEL),
        (just_above, true, MODE_PARALLEL),
        (1.0, false, MODE_DHW),
        (just_above, false, MODE_DHW),
    ] {
        let [lift, supply, mode] = pass(true, parallel, hysteresis, season, tank, 0);
        assert_bits(lift, charge_lift, "a cold tank asks for 55 K in every season and option");
        assert_bits(supply, AIM + hysteresis, "the supply set is 75 °C");
        assert_bits(mode, want_mode, "the season and the parallel option pick the mode");
    }
    for parallel in [false, true] {
        for (season, want_mode) in
            [(0.0, MODE_OFF), (SEASON_THRESHOLD, MODE_OFF), (1.0, MODE_SPACE_HEATING), (just_above, MODE_SPACE_HEATING)]
        {
            let [lift, supply, mode] = pass(false, parallel, hysteresis, season, tank, 0);
            assert_bits(lift, 0.0, "without a tank no lift is published");
            assert_bits(supply, AIM + hysteresis, "the supply set is still derived");
            assert_bits(mode, want_mode, "the season alone decides the mode, with or without the parallel option");
        }
    }
}

/// The switch-on point and the lift both follow the configured band: at 5 K the switch-on point is `60 − 5 = 55` °C
/// (a 50 °C tank asks for `60 − 50 + 5 = 15` K, 55 °C starts nothing unless a charge is latched, when it asks for
/// `60 − 55 + 5 = 10` K); at 59.5 K it is 0.5 °C, so a 0 °C tank asks for `60 + 59.5 = 119.5` K while a 20 °C
/// tank idles. The supply set is `60 + band` in both. Catches a step with a hard-coded 15 K band, a switch-on point
/// that ignores the configuration, or a lift that uses the default band.
#[test]
fn the_band_width_moves_the_switch_on_point_the_lift_and_the_supply_set() {
    let narrow = 5.0;
    let narrow_switch_on = AIM - narrow;
    assert_eq!(narrow_switch_on, 55.0);
    let [lift, supply, mode] = pass(true, true, narrow, 1.0, 50.0, 0);
    assert_bits(lift, (AIM - 50.0) + narrow, "60 − 50 + 5 = 15 K");
    assert_bits(supply, AIM + narrow, "60 + 5 = 65 °C");
    assert_bits(mode, MODE_PARALLEL, "a cold tank charges in parallel");
    let [lift, _, mode] = pass(true, true, narrow, 1.0, narrow_switch_on, 0);
    assert_bits(lift, 0.0, "exactly at 55 °C no charge starts");
    assert_bits(mode, MODE_SPACE_HEATING, "only space heating runs");
    let [lift, _, mode] = pass(true, true, narrow, 1.0, narrow_switch_on, 2);
    assert_bits(lift, (AIM - narrow_switch_on) + narrow, "a latched charge at 55 °C asks for 10 K");
    assert_bits(mode, MODE_PARALLEL, "the charge latches past the switch-on point");
    let [lift, _, _] = pass(true, false, narrow, 0.0, 20.0, 0);
    assert_bits(lift, (AIM - 20.0) + narrow, "a summer charge asks for 45 K");

    let wide = 59.5;
    let wide_switch_on = AIM - wide;
    assert_eq!(wide_switch_on, 0.5);
    let [lift, supply, mode] = pass(true, false, wide, 0.0, 0.0, 0);
    assert_bits(lift, AIM + wide, "60 − 0 + 59.5 = 119.5 K");
    assert_bits(supply, AIM + wide, "60 + 59.5 = 119.5 °C");
    assert_bits(mode, MODE_DHW, "0 °C starts a charge");
    let [lift, _, mode] = pass(true, false, wide, 0.0, 20.0, 0);
    assert_bits(lift, 0.0, "20 °C is above the 0.5 °C switch-on point");
    assert_bits(mode, MODE_OFF, "summer and no charge leave the controller off");
    let [lift, _, mode] = pass(true, false, wide, 1.0, 50.0, 2);
    assert_bits(lift, (AIM - 50.0) + wide, "a latched charge at 50 °C asks for 69.5 K");
    assert_bits(mode, MODE_DHW, "without the parallel option hot water has priority");
    let [lift, _, mode] = pass(true, false, wide, 1.0, AIM, 2);
    assert_bits(lift, 0.0, "the charge ends at the aim");
    assert_bits(mode, MODE_SPACE_HEATING, "only space heating remains");
}

/// The published supply set is the 60 °C aim plus the configured hysteresis in every pass, charging or not, in
/// every season and whatever mode the timestep began with; a 10 K wider band raises it by exactly 10 K. Catches a
/// step that recomputes the supply set from the tank, from the mode or from a stale hysteresis.
#[test]
fn the_supply_set_temperature_is_the_aim_plus_the_hysteresis_on_every_pass() {
    for hysteresis in [5.0, DEFAULT_HYSTERESIS, 59.5] {
        for (season, tank, previous) in [(0.0, 20.0, 0), (1.0, 40.0, 0), (1.0, 50.0, 2), (0.0, 65.0, 3)] {
            let [_, supply, _] = pass(true, true, hysteresis, season, tank, previous);
            assert_bits(supply, AIM + hysteresis, "the supply set is 60 °C + hysteresis in every mode");
        }
    }
    assert_eq!((AIM + 15.0) - (AIM + 5.0), 10.0, "ten more kelvin of band raises the set by ten kelvin");
}

/// A NaN season is not `> 0.5` and a NaN tank fails both `tank < 45` and `tank < 60`: no charge starts or latches,
/// so the mode is off without space heating and space-heating-only with it, and no lift is published. A NaN season
/// does not stop a cold tank's charge. Catches a rewrite using Rust's `f64::max`-style NaN handling or a comparison
/// whose NaN branch accidentally becomes true.
#[test]
fn nan_inputs_fail_the_comparisons_they_reach_and_no_nan_tank_charges() {
    let hysteresis = DEFAULT_HYSTERESIS;
    let [lift, supply, mode] = pass(true, true, hysteresis, f64::NAN, f64::NAN, 0);
    assert_bits(lift, 0.0, "a NaN tank starts no charge, so no lift");
    assert_bits(supply, AIM + hysteresis, "the supply set is a constant");
    assert_bits(mode, MODE_OFF, "a NaN season is not > 0.5 and a NaN tank fails every comparison");

    let [lift, _, mode] = pass(true, true, hysteresis, 1.0, f64::NAN, 2);
    assert_bits(lift, 0.0, "a NaN tank ends even a latched charge");
    assert_bits(mode, MODE_SPACE_HEATING, "the season alone still asks for space heating");

    let [lift, _, mode] = pass(true, true, hysteresis, f64::NAN, 20.0, 0);
    assert_bits(lift, (AIM - 20.0) + hysteresis, "a NaN season does not stop a cold tank's 55 K charge");
    assert_bits(mode, MODE_DHW, "the charge runs without space heating");

    let [lift, _, mode] = pass(false, false, hysteresis, f64::NAN, 20.0, 0);
    assert_bits(lift, 0.0, "without hot water there is no lift");
    assert_bits(mode, MODE_OFF, "a NaN season leaves the controller off");
}

/// An infinitely cold tank starts a charge whose lift `60 − (−∞) + 15` is `+∞`; an infinitely hot one ends it, so
/// only space heating remains and the lift is zero. A `-0.0` or positive subnormal tank is still below the 45 °C
/// switch-on point and gives `60 − 0 + 15 = 75` K, while a `-0.0` season is not `> 0.5`; a 1e300 °C tank is above
/// the aim. Catches a rewrite that flushes subnormals, orders infinities differently, or treats `-0.0` as a season.
#[test]
fn infinities_signed_zero_and_subnormals_take_the_branch_their_comparison_gives() {
    let hysteresis = DEFAULT_HYSTERESIS;
    let [lift, _, mode] = pass(true, true, hysteresis, 1.0, f64::NEG_INFINITY, 0);
    assert!(lift.is_infinite() && lift.is_sign_positive(), "60 − (−∞) + 15 = +∞ K, got {lift:?}");
    assert_bits(mode, MODE_PARALLEL, "an infinitely cold tank starts a charge");

    let [lift, _, mode] = pass(true, true, hysteresis, 1.0, f64::INFINITY, 2);
    assert_bits(lift, 0.0, "an infinitely hot tank ends a charge");
    assert_bits(mode, MODE_SPACE_HEATING, "only space heating remains");

    let subnormal = f64::from_bits(1);
    for tank in [-0.0, subnormal] {
        let [lift, _, mode] = pass(true, true, hysteresis, 0.0, tank, 0);
        assert_bits(lift, (AIM - tank) + hysteresis, "60 − 0 + 15 = 75 K, with a positive sign");
        assert_bits(mode, MODE_DHW, "a tank below 45 °C starts a charge in summer");
    }
    let [lift, _, mode] = pass(true, true, hysteresis, 1.0, 1e300, 0);
    assert_bits(lift, 0.0, "a tank far above the aim publishes no lift");
    assert_bits(mode, MODE_SPACE_HEATING, "space heating remains");

    let [lift, _, mode] = pass(true, true, hysteresis, -0.0, 20.0, 0);
    assert_bits(lift, (AIM - 20.0) + hysteresis, "a −0.0 season is not > 0.5 but the tank still charges");
    assert_bits(mode, MODE_DHW, "the charge runs without space heating");
}

/// `lift_in_kelvin` is `max(aim − tank, 0.0) + hysteresis`: a 62 °C tank at a 60 °C aim with 15 K asks for 15 K,
/// not 13 K, because the floor belongs before the addition; a NaN tank stays a NaN because Python's `max` keeps its
/// first argument; an infinite tank gets the hysteresis alone. With aim 60, tank 0.3 and hysteresis 0.1 the
/// subtraction happens before the addition, so the left-to-right result differs in the last bit from grouping it as
/// `60 − (0.3 − 0.1)`: the lift is the former. Python's `max` also keeps the first argument on a `-0.0` tie, where
/// `max(−0.0 − 0.0, 0.0) + (−0.0)` stays `-0.0`. Catches a floor applied after adding the hysteresis, a different
/// grouping, or Rust's `f64::max` on a NaN or a signed zero.
#[test]
fn the_lift_floors_the_distance_before_adding_the_hysteresis_and_keeps_pythons_operation_order() {
    let hysteresis = DEFAULT_HYSTERESIS;
    let lift_of = |tank: f64| {
        DualCircuitHotWater::lift_in_kelvin(&LiftRequest {
            aim_temperature_in_celsius: AIM,
            storage_temperature_in_celsius: tank,
            hysteresis_in_kelvin: hysteresis,
        })
    };
    assert_bits(lift_of(50.0), (AIM - 50.0) + hysteresis, "60 − 50 + 15 = 25 K");
    assert_bits(lift_of(0.0), (AIM - 0.0) + hysteresis, "60 − 0 + 15 = 75 K");
    assert_bits(lift_of(AIM), hysteresis, "at the aim the floor gives 0 + 15 K");
    assert_bits(lift_of(62.0), hysteresis, "above the aim the floor gives 15 K, not −2 + 15 = 13 K");
    assert_ne!(hysteresis, (AIM - 62.0) + hysteresis, "adding before the floor would give 13 K");
    assert!(lift_of(f64::NAN).is_nan(), "Python's max keeps its NaN first argument");
    assert_bits(lift_of(f64::INFINITY), hysteresis, "max(−∞, 0) + 15 = 15 K");
    assert!(lift_of(f64::NEG_INFINITY).is_infinite(), "60 − (−∞) is +∞ K");

    let aim = 60.0;
    let tank = 0.3;
    let narrow = 0.1;
    let left_to_right = (aim - tank) + narrow;
    let grouped = aim - (tank - narrow);
    assert_ne!(left_to_right, grouped, "the two operation orders give different bits");
    let got = DualCircuitHotWater::lift_in_kelvin(&LiftRequest {
        aim_temperature_in_celsius: aim,
        storage_temperature_in_celsius: tank,
        hysteresis_in_kelvin: narrow,
    });
    assert_bits(got, left_to_right, "Python adds the hysteresis to the floored distance, in that order");
    assert_ne!(got, grouped, "grouping the subtraction differently changes the bits");
    let five_kelvin = DualCircuitHotWater::lift_in_kelvin(&LiftRequest {
        aim_temperature_in_celsius: AIM,
        storage_temperature_in_celsius: 54.9,
        hysteresis_in_kelvin: 5.0,
    });
    assert_bits(five_kelvin, (AIM - 54.9) + 5.0, "the lift of a 54.9 °C tank at 5 K is that same left-to-right sum");

    let tie = DualCircuitHotWater::lift_in_kelvin(&LiftRequest {
        aim_temperature_in_celsius: -0.0,
        storage_temperature_in_celsius: 0.0,
        hysteresis_in_kelvin: -0.0,
    });
    assert_eq!(tie.to_bits(), (-0.0f64).to_bits(), "a −0.0 tie keeps Python's first argument");
}

/// The two-point control starts a charge strictly below `60 − 15 = 45` °C, latches only in modes 2 and 3 up to the
/// 60 °C aim, and fails every comparison on a NaN, an infinity or a NaN in the sum. The latch compares the tank
/// with the set temperature alone, so a NaN hysteresis does not stop a running charge. Space heating needs the
/// season and a water temperature strictly below `60 + 15 = 75` °C. Catches a latch in the wrong mode, a `<=` at
/// either threshold, a NaN whose comparison accidentally succeeds, or a space-heating control that ignores the
/// season.
#[test]
fn the_two_point_controls_latch_only_in_charging_modes_and_fail_nan_comparisons() {
    let mut charge = HotWaterChargeNeeded {
        controller_mode: HeatingMode::Off,
        storage_temperature_in_celsius: AIM - DEFAULT_HYSTERESIS,
        set_temperature_in_celsius: AIM,
        hysteresis_in_kelvin: DEFAULT_HYSTERESIS,
    };
    assert_eq!(charge.storage_temperature_in_celsius, 45.0);
    assert!(!DiverterValve::hot_water_charge_needed(&charge), "the switch-on point itself does not start a charge");
    for tank in [44.0, -0.0, f64::from_bits(1), f64::NEG_INFINITY] {
        charge.storage_temperature_in_celsius = tank;
        assert!(DiverterValve::hot_water_charge_needed(&charge), "a tank below 45 °C starts a charge");
    }
    charge.storage_temperature_in_celsius = 50.0;
    assert!(!DiverterValve::hot_water_charge_needed(&charge), "50 °C is in the band, no charge running");
    for mode in [HeatingMode::DomesticHotWater, HeatingMode::SpaceHeatingAndDomesticHotWaterInParallel] {
        charge.controller_mode = mode;
        assert!(DiverterValve::hot_water_charge_needed(&charge), "the two charging modes latch");
    }
    for mode in [HeatingMode::Off, HeatingMode::SpaceHeating] {
        charge.controller_mode = mode;
        assert!(!DiverterValve::hot_water_charge_needed(&charge), "the other two modes do not latch");
    }
    charge.controller_mode = HeatingMode::DomesticHotWater;
    charge.storage_temperature_in_celsius = AIM;
    assert!(!DiverterValve::hot_water_charge_needed(&charge), "the latch ends at the aim");
    for tank in [f64::NAN, f64::INFINITY, 1e300] {
        charge.storage_temperature_in_celsius = tank;
        assert!(!DiverterValve::hot_water_charge_needed(&charge), "an unordered or hot tank fails both comparisons");
    }
    for (tank, set) in [(f64::NAN, AIM), (20.0, f64::NAN)] {
        charge.storage_temperature_in_celsius = tank;
        charge.set_temperature_in_celsius = set;
        assert!(!DiverterValve::hot_water_charge_needed(&charge), "a NaN tank or set fails both comparisons");
    }
    charge.storage_temperature_in_celsius = 20.0;
    charge.set_temperature_in_celsius = AIM;
    charge.hysteresis_in_kelvin = f64::NAN;
    assert!(
        DiverterValve::hot_water_charge_needed(&charge),
        "the latch compares the tank with the set temperature only, so a NaN band does not end a charge"
    );

    let mut space = SpaceHeatingNeeded {
        is_heating_season: true,
        water_temperature_in_celsius: SPACE_HEATING_WATER,
        set_temperature_in_celsius: SPACE_HEATING_SET,
        hysteresis_in_kelvin: DEFAULT_HYSTERESIS,
    };
    assert_eq!(SPACE_HEATING_SET + DEFAULT_HYSTERESIS, 75.0);
    assert!(DiverterValve::space_heating_needed(&space), "0 °C is below 60 + 15 = 75 °C in the season");
    space.water_temperature_in_celsius = SPACE_HEATING_SET + DEFAULT_HYSTERESIS;
    assert!(!DiverterValve::space_heating_needed(&space), "the upper threshold itself does not ask for heat");
    space.water_temperature_in_celsius = f64::from_bits(1);
    assert!(DiverterValve::space_heating_needed(&space), "a subnormal water temperature is below 75 °C");
    space.is_heating_season = false;
    assert!(!DiverterValve::space_heating_needed(&space), "outside the season no water asks for heat");
    space.is_heating_season = true;
    for (water, set, band) in [
        (f64::NAN, SPACE_HEATING_SET, DEFAULT_HYSTERESIS),
        (SPACE_HEATING_WATER, f64::NAN, DEFAULT_HYSTERESIS),
        (SPACE_HEATING_WATER, SPACE_HEATING_SET, f64::NAN),
    ] {
        space.water_temperature_in_celsius = water;
        space.set_temperature_in_celsius = set;
        space.hysteresis_in_kelvin = band;
        assert!(!DiverterValve::space_heating_needed(&space), "a NaN in the sum fails the comparison");
    }
}

/// Every hysteresis outside `0 < h < 60 °C` refuses the whole component with Python's `ValueError` and the exact
/// message Python's check writes, including `-0.0` (finite, but not above 0 K) and the non-finite values strict JSON
/// writes as `null` and the reader decodes as a NaN. Catches a check that accepts a boundary, loses the sign of a
/// zero, or changes the class or the wording a caller reads.
#[test]
fn every_invalid_hysteresis_refuses_construction_with_pythons_class_and_message() {
    // The spellings are Python 3.11's `repr(float)` of the value the check sees.
    // source: Python 3.11, repr of a float; hisim/components/dual_circuit_system.py, require_valid_hysteresis
    let cases: &[(f64, &str)] = &[
        (0.0, "0.0"),         // source: Python 3.11, repr(0.0)
        (-0.0, "-0.0"),       // source: Python 3.11, repr(-0.0)
        (-5.0, "-5.0"),       // source: Python 3.11, repr(-5.0)
        (AIM, "60.0"),        // source: Python 3.11, repr(60.0)
        (AIM + 15.0, "75.0"), // source: Python 3.11, repr(75.0)
        (f64::NAN, "nan"),    // source: Python 3.11, repr(float("nan"))
        // An infinity goes through strict JSON as null, which the reader decodes as a NaN.
        (f64::INFINITY, "nan"),     // source: Python 3.11, repr(float("nan")); strict JSON's null
        (f64::NEG_INFINITY, "nan"), // source: Python 3.11, repr(float("nan")); strict JSON's null
    ];
    for (hysteresis, spelling) in cases {
        let handover = handover_with_hysteresis(*hysteresis);
        let refusal = ElectricHeatingControllerTwin::from_handover(&handover).expect_err("an invalid hysteresis");
        assert_eq!(refusal.class_name, "ValueError", "{hysteresis}");
        assert_eq!(refusal.message, hysteresis_message(spelling), "{hysteresis}");
    }
}

/// The construction refusal names the configuration field, the controller, the 60 °C bound and the value the caller
/// configured. Catches a refusal that becomes a bare class name or points at another field or controller.
#[test]
fn the_hysteresis_refusal_names_the_field_the_controller_and_the_value() {
    let refusal = ElectricHeatingControllerTwin::from_handover(&handover_with_hysteresis(0.0))
        .expect_err("zero hysteresis is refused");
    assert_eq!(refusal.class_name, "ValueError");
    assert!(refusal.message.contains(HYSTERESIS_FIELD_NAME), "{refusal}");
    assert!(refusal.message.contains(ELECTRIC_HEATER_CONTROLLER_DESCRIPTION), "{refusal}");
    assert!(refusal.message.contains("above 0 K and below its 60.0 °C"), "{refusal}");
    assert!(refusal.message.contains("got 0.0 K"), "{refusal}");
    assert_eq!(refusal.message, hysteresis_message("0.0"));
    const FIELD: &str = "hysteresis_water_temperature_offset"; // source: hisim/components/generic_electric_heating.py, build
    const DESCRIPTION: &str = "The electric heater's controller"; // source: hisim/components/generic_electric_heating.py, build
    assert_eq!(HYSTERESIS_FIELD_NAME, FIELD);
    assert_eq!(ELECTRIC_HEATER_CONTROLLER_DESCRIPTION, DESCRIPTION);
}

/// Python's `math.isfinite` branch refuses an infinity before the range check, with `repr`'s `inf` and `-inf`
/// spellings when the values themselves reach the check, while a finite `-0.0` takes the range branch and a
/// subnormal is accepted. Catches a check that hides the non-finite spelling or rejects a finite positive subnormal.
#[test]
fn non_finite_hysteresis_values_refuse_pythons_isfinite_branch_with_reprs_spelling() {
    for (hysteresis, spelling) in [
        (f64::INFINITY, "inf"),      // source: Python 3.11, repr(math.inf)
        (f64::NEG_INFINITY, "-inf"), // source: Python 3.11, repr(-math.inf)
        (f64::NAN, "nan"),           // source: Python 3.11, repr(float("nan"))
    ] {
        let refusal = check_hysteresis(hysteresis).expect_err("math.isfinite refuses a non-finite hysteresis");
        assert_eq!(refusal.class_name, "ValueError", "{hysteresis}");
        assert_eq!(refusal.message, hysteresis_message(spelling), "{hysteresis}");
    }
    let finite = check_hysteresis(-0.0).expect_err("−0.0 is finite but not above 0 K");
    assert_eq!(finite.class_name, "ValueError");
    assert_eq!(finite.message, hysteresis_message("-0.0"));
    assert!(check_hysteresis(f64::from_bits(1)).is_ok(), "a subnormal is finite and above 0 K");
}

/// A hysteresis strictly above 0 K and below the 60 °C aim builds at both ends of the range, even when subnormal,
/// and the supply set is the aim plus that hysteresis in Python's order of the sum. A subnormal band still starts a
/// charge below the aim, since `60 − subnormal` rounds to 60. Catches a check using `>=`/`<=` at a boundary, a
/// subnormal treated as zero, or a supply set derived from a different hysteresis.
#[test]
fn a_hysteresis_above_zero_and_below_the_aim_builds_even_when_subnormal() {
    let subnormal = f64::from_bits(1);
    for hysteresis in [subnormal, f64::MIN_POSITIVE, 1e-9, DEFAULT_HYSTERESIS, 59.9, AIM - 1.0] {
        assert!(check_hysteresis(hysteresis).is_ok(), "0 < {hysteresis} < 60 °C is accepted");
        let twin = ElectricHeatingControllerTwin::from_handover(&handover_with_hysteresis(hysteresis))
            .expect("a valid hysteresis");
        assert_bits(
            twin.hot_water_supply_temperature_set_in_celsius,
            AIM + hysteresis,
            "the supply set is 60 °C + hysteresis",
        );
    }
    assert!(check_hysteresis(0.0).is_err(), "0 K is refused");
    assert!(check_hysteresis(AIM).is_err(), "the 60 °C aim itself is refused");

    let [lift, supply, mode] = pass(true, false, subnormal, 0.0, 59.0, 0);
    assert_bits(lift, (AIM - 59.0) + subnormal, "60 − 59 + subnormal = 1 K");
    assert_bits(supply, AIM + subnormal, "60 + subnormal rounds to 60 °C");
    assert_bits(mode, MODE_DHW, "a tank below the aim starts a charge");
}

/// The mode is the whole state under the two names Python's snapshot gives it: a free pass that charges in parallel
/// changes it, a save commits it, a forced pass publishes nothing and keeps it, and a restore takes it back. An
/// unknown path is ignored; an unknown mode and a value of the wrong kind are refused with Python's `ValueError`
/// and the message a caller reads. Catches a state that has a third field, a forced pass that reads an input, or a
/// snapshot whose refusal loses Python's class or message.
#[test]
fn the_mode_is_the_whole_state_and_a_forced_pass_keeps_it() {
    let handover = handover_with(true, true, DEFAULT_HYSTERESIS);
    let mut twin = ElectricHeatingControllerTwin::from_handover(&handover).expect("the example builds");
    let off = ("controller_mode".to_string(), StateValue::Int(0));
    let previous_off = ("previous_controller_mode".to_string(), StateValue::Int(0));
    assert_eq!(twin.get_state(), vec![off, previous_off]);

    let cold = inputs_of(&handover, 1.0, 20.0);
    let mut outputs = Outputs::new(handover.output_names.len());
    twin.simulate(Step { timestep: 0, force_convergence: false }, &cold, &mut outputs).expect("a free pass");
    assert_eq!(twin.get_state()[0], ("controller_mode".to_string(), StateValue::Int(3)), "20 °C charges in parallel");
    twin.save_state();
    assert_eq!(twin.get_state()[1], ("previous_controller_mode".to_string(), StateValue::Int(3)));

    outputs.clear();
    let unread = inputs_of(&handover, f64::NAN, f64::NAN);
    twin.simulate(Step { timestep: 0, force_convergence: true }, &unread, &mut outputs).expect("a forced pass");
    assert!(outputs.values().iter().all(Option::is_none), "a forced pass publishes nothing");
    assert_eq!(twin.get_state()[0], ("controller_mode".to_string(), StateValue::Int(3)));

    twin.set_state("controller_mode", &StateValue::Int(1)).expect("a mode of Python's enum");
    twin.restore_state();
    assert_eq!(twin.get_state()[0], ("controller_mode".to_string(), StateValue::Int(3)));
    twin.set_state("previous_controller_mode", &StateValue::Int(2)).expect("a mode of Python's enum");
    assert_eq!(twin.get_state()[1], ("previous_controller_mode".to_string(), StateValue::Int(2)));
    twin.set_state("unused", &StateValue::Bool(true)).expect("an unknown path");
    assert_eq!(twin.get_state().len(), 2, "an unknown path adds no state");

    let refusal = twin.set_state("controller_mode", &StateValue::Int(9)).expect_err("an unknown mode");
    assert_eq!(refusal.class_name, "ValueError");
    assert_eq!(refusal.message, UNKNOWN_MODE_MESSAGE); // source: hisim/components/generic_electric_heating.py, determine_operating_mode's last else
    for value in [StateValue::Float(0.5), StateValue::Bool(true)] {
        let refusal = twin.set_state("controller_mode", &value).expect_err("a mode is an int");
        assert_eq!(refusal.class_name, "ValueError", "{value:?}");
        assert!(refusal.message.contains("controller_mode should be Int"), "{refusal}");
    }
}

/// A hand-over without the run's parameters is not the interface of a whole component: the refusal is Python's
/// `ValueError` naming what is missing. Catches a constructor that silently uses a default step length instead.
#[test]
fn a_handover_without_simulation_parameters_is_refused() {
    let mut value = example();
    value.as_object_mut().expect("an object").remove("simulation_parameters");
    let handover = parse(&value);
    let refusal = ElectricHeatingControllerTwin::from_handover(&handover).expect_err("a missing interface value");
    assert_eq!(refusal.class_name, "ValueError");
    assert!(refusal.message.contains("simulation_parameters"), "{refusal}");
    assert!(refusal.message.contains("ElectricHeatingController"), "{refusal}");
}

/// A configuration with hot-water preparation but without the tank's temperature input cannot read its one input:
/// the refusal is Python's `ValueError` naming that port. Catches a constructor that binds the tank's input in a
/// configuration that does not declare it.
#[test]
fn a_hot_water_configuration_without_the_tank_input_is_refused() {
    let mut value = example();
    let names = value["input_names"].as_array().expect("input names").clone();
    let index = names
        .iter()
        .position(|name| name == "WaterTemperatureInputFromWarmWaterStorage")
        .expect("the example declares the tank's start temperature");
    value["input_names"].as_array_mut().expect("input names").remove(index);
    value["connected_inputs"].as_array_mut().expect("connections").remove(index);
    let handover = parse(&value);
    let refusal = ElectricHeatingControllerTwin::from_handover(&handover).expect_err("a missing port");
    assert_eq!(refusal.class_name, "ValueError");
    assert!(refusal.message.contains("WaterTemperatureInputFromWarmWaterStorage"), "{refusal}");
    assert!(refusal.message.contains("has no input"), "{refusal}");
}

/// A realized configuration whose field is missing is refused at construction, with Python's `ValueError` and the
/// field's name. Catches a constructor that reads a default for a field the hand-over does not carry.
#[test]
fn a_missing_configuration_field_is_refused() {
    let mut value = example();
    value["config"].as_object_mut().expect("a configuration").remove("parallel_space_heating_and_dhw_option");
    let handover = parse(&value);
    let refusal = ElectricHeatingControllerTwin::from_handover(&handover).expect_err("a missing field");
    assert_eq!(refusal.class_name, "ValueError");
    assert!(refusal.message.contains("parallel_space_heating_and_dhw_option"), "{refusal}");
    assert!(refusal.message.contains("has no value for"), "{refusal}");
}

/// A hand-over without a required output is refused by the port binding, with Python's `ValueError` naming the
/// output. Catches a constructor that publishes to an undeclared position or invents a port.
#[test]
fn a_missing_output_is_refused() {
    let mut value = example();
    let names = value["output_names"].as_array().expect("output names").clone();
    let index = names.iter().position(|name| name == "HeatingMode").expect("the example declares the mode output");
    value["output_names"].as_array_mut().expect("output names").remove(index);
    let handover = parse(&value);
    let refusal = ElectricHeatingControllerTwin::from_handover(&handover).expect_err("a missing output");
    assert_eq!(refusal.class_name, "ValueError");
    assert!(refusal.message.contains("HeatingMode"), "{refusal}");
    assert!(refusal.message.contains("has no output"), "{refusal}");
}
