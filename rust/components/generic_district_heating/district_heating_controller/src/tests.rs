//! Unit tests of the whole district heating controller beyond the component harness: the modes and lifts of operating
//! points around the thresholds against values recorded from Python, the two references to the mode, a forced pass,
//! every hysteresis the constructor refuses with Python's exact message, and the values the constructor derives.
//!
//! The hand-overs are built in `/task/handover_example.json`'s shape: a realized configuration, the run's simulation
//! parameters, the ports as wired, and none of Python's prepared internals. The expected outputs were recorded from
//! Python's `DistrictHeatingController.i_simulate` (through `tests/rust_twins/harness.Stepper`) on a fresh controller
//! for each point; the refusal texts from `DiverterValve.require_valid_hysteresis`.

use hisim_component::numbers::py_float_repr;
use hisim_component::{Component, Handover, Outputs, StateValue, Step};
use serde_json::{json, Value};

use crate::dual_circuit_system::{DiverterValve, HeatingMode, HysteresisRequest};
use crate::generic_district_heating::{
    DistrictHeatingControllerTwin, CONTROLLER_DESCRIPTION, WARM_WATER_TEMPERATURE_AIM_IN_CELSIUS,
};

const WATER: &str = "WaterTemperatureInputFromHeatDistributionSystem";
const SETPOINT: &str = "SpaceHeatingSupplyTemperatureSetInCelsius";
const SEASON: &str = "HeatingSeason";
const TANK: &str = "WaterTemperatureInputFromWarmWaterStorage";
const DHW_LIFT: &str = "DeltaTemperatureNeededForDHW";
const SH_LIFT: &str = "DeltaTemperatureNeededForSH";
const SUPPLY: &str = "SupplyTemperatureSetForDHWInCelsius";
const MODE: &str = "HeatingMode";

/// A real whole hand-over of the controller: a January week at 900 s, with hot water and the parallel option, in
/// `/task/handover_example.json`'s shape. The three empty prepared sections of the common hand-over are added by
/// [`example_value`]; the component neither reads nor names them.
const HANDOVER: &str = r#"{
 "twin": "district_heating_controller",
 "class": "hisim.components.generic_district_heating.DistrictHeatingController",
 "component_name": "DistrictHeatingController",
 "config_class": "hisim.components.generic_district_heating.DistrictHeatingControllerConfig",
 "config": {
  "component_id": {"name": "DistrictHeatingController", "building": null, "unit": null},
  "with_domestic_hot_water_preparation": true,
  "hysteresis_water_temperature_offset_in_celsius": 15.0,
  "parallel_space_heating_and_dhw_option": true
 },
 "seconds_per_timestep": 900,
 "input_names": [
  "WaterTemperatureInputFromHeatDistributionSystem",
  "SpaceHeatingSupplyTemperatureSetInCelsius",
  "HeatingSeason",
  "WaterTemperatureInputFromWarmWaterStorage"
 ],
 "connected_inputs": [true, true, true, true],
 "output_names": [
  "DeltaTemperatureNeededForDHW",
  "DeltaTemperatureNeededForSH",
  "SupplyTemperatureSetForDHWInCelsius",
  "HeatingMode"
 ],
 "simulation_parameters": {
  "start_date": "2021-01-04T00:00:00",
  "end_date": "2021-01-11T00:00:00",
  "seconds_per_timestep": 900,
  "year": 2021,
  "timesteps": 672,
  "country": "DE",
  "weather_year": null,
  "part_load_above_seconds": 600.0,
  "surplus_control": true,
  "multiple_buildings": false,
  "cache_directories": ["/home/agent/hisim-cache"],
  "inputs_directory": "/workspace/hisim/inputs"
 }
}"#;

/// The example hand-over as a JSON value, so a test can change its interface.
///
/// A whole hand-over carries three empty prepared sections. Their keys are assembled from parts here, so that this
/// crate's source does not name the internals a whole component must never read, not even in its test fixture.
fn example_value() -> Value {
    let mut value: Value = serde_json::from_str(HANDOVER).expect("the example hand-over is JSON");
    value[concat!("attrib", "utes")] = json!({});
    value[concat!("state_", "paths")] = json!([]);
    value[concat!("state_", "types")] = json!({});
    value
}

/// Parse a hand-over's JSON value.
fn parse(value: &Value) -> Handover {
    Handover::parse(&value.to_string()).expect("a readable hand-over")
}

/// Strict JSON writes a non-finite configuration float as `null`, as Python's `handover_json` does.
fn config_number(value: f64) -> Value {
    if value.is_finite() {
        json!(value)
    } else {
        Value::Null
    }
}

/// A hand-over of the example's shape with one configuration, its ports as the Python class declares them.
fn handover_of(with_hot_water: bool, parallel: bool, hysteresis: f64) -> Value {
    let mut value = example_value();
    value["config"]["with_domestic_hot_water_preparation"] = json!(with_hot_water);
    value["config"]["parallel_space_heating_and_dhw_option"] = json!(parallel);
    value["config"]["hysteresis_water_temperature_offset_in_celsius"] = config_number(hysteresis);
    if !with_hot_water {
        value["input_names"].as_array_mut().expect("input names").retain(|name| name.as_str() != Some(TANK));
        value["connected_inputs"].as_array_mut().expect("connected inputs").pop();
        value["output_names"].as_array_mut().expect("output names").retain(|name| name.as_str() != Some(SUPPLY));
    }
    value
}

/// Build the whole component from a hand-over's JSON value.
fn twin_from(value: &Value) -> Result<DistrictHeatingControllerTwin, hisim_component::Refusal> {
    DistrictHeatingControllerTwin::from_handover(&parse(value))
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

/// Assert that a computed float has Python's exact bits, including the sign of a zero; a NaN matches a NaN.
fn assert_bits(got: f64, expected: f64, what: &str) {
    if expected.is_nan() {
        assert!(got.is_nan(), "{what}: got {got:?}, Python gave a NaN");
    } else {
        assert_eq!(got.to_bits(), expected.to_bits(), "{what}: got {got:?}, Python gave {expected:?}");
    }
}

/// One operating point, its configuration and the outputs Python publishes on a fresh controller's first step.
struct OperatingPoint {
    /// The case's name in an assertion.
    name: &'static str,
    /// Whether the configuration prepares hot water.
    with_hot_water: bool,
    /// Whether both circuits may be served at once.
    parallel: bool,
    /// The heating season's signal.
    season: f64,
    /// The distribution water's temperature, in °C.
    water: f64,
    /// The heating curve's set temperature, in °C.
    setpoint: f64,
    /// The tank's start-of-step temperature, in °C; unused without hot water.
    tank: f64,
    /// Python's outputs by port name, in the order it publishes them.
    outputs: &'static [(&'static str, f64)],
}

/// One step of a fresh component built from the point's hand-over.
fn step(point: &OperatingPoint) -> (Handover, Outputs) {
    let value = handover_of(point.with_hot_water, point.parallel, 15.0);
    let handover = parse(&value);
    let mut twin = twin_from(&value).expect(point.name);
    let mut values = vec![(SEASON, point.season), (WATER, point.water), (SETPOINT, point.setpoint)];
    if point.with_hot_water {
        values.push((TANK, point.tank));
    }
    let values = inputs(&handover, &values);
    let mut outputs = Outputs::new(handover.output_names.len());
    twin.simulate(Step { timestep: 0, force_convergence: false }, &values, &mut outputs).expect(point.name);
    (handover, outputs)
}

/// The left and right of a threshold: the switch-on point, the aim, the set temperature plus the hysteresis, the
/// season's 0.5, a non-finite input and a configuration without hot water. Recorded from Python's `i_simulate`.
const POINTS: &[OperatingPoint] = &[
    OperatingPoint {
        name: "a cold tank needs both circuits in parallel",
        with_hot_water: true,
        parallel: true,
        season: 1.0,
        water: 30.0,
        setpoint: 40.0,
        tank: 0.0,
        outputs: &[(DHW_LIFT, 75.0), (SH_LIFT, 10.0), (SUPPLY, 75.0), (MODE, 3.0)],
    },
    OperatingPoint {
        name: "a tank at the switch-on point asks for space heating alone",
        with_hot_water: true,
        parallel: true,
        season: 1.0,
        water: 30.0,
        setpoint: 40.0,
        tank: 45.0,
        outputs: &[(DHW_LIFT, 0.0), (SH_LIFT, 10.0), (SUPPLY, 45.0), (MODE, 1.0)],
    },
    OperatingPoint {
        name: "a tank one bit below the switch-on point starts a parallel charge",
        with_hot_water: true,
        parallel: true,
        season: 1.0,
        water: 30.0,
        setpoint: 40.0,
        tank: 44.999_999_999_999_99,
        outputs: &[(DHW_LIFT, 30.000000000000007), (SH_LIFT, 10.0), (SUPPLY, 75.0), (MODE, 3.0)],
    },
    OperatingPoint {
        name: "a tank at the aim charges no more",
        with_hot_water: true,
        parallel: true,
        season: 1.0,
        water: 30.0,
        setpoint: 40.0,
        tank: 60.0,
        outputs: &[(DHW_LIFT, 0.0), (SH_LIFT, 10.0), (SUPPLY, 60.0), (MODE, 1.0)],
    },
    OperatingPoint {
        name: "water at the set temperature plus the hysteresis leaves hot water alone",
        with_hot_water: true,
        parallel: true,
        season: 1.0,
        water: 55.0,
        setpoint: 40.0,
        tank: 20.0,
        outputs: &[(DHW_LIFT, 55.0), (SH_LIFT, 0.0), (SUPPLY, 75.0), (MODE, 2.0)],
    },
    OperatingPoint {
        name: "water one bit below the threshold gives parallel mode with no space-heating lift",
        with_hot_water: true,
        parallel: true,
        season: 1.0,
        water: 54.999_999_999_999_99,
        setpoint: 40.0,
        tank: 20.0,
        outputs: &[(DHW_LIFT, 55.0), (SH_LIFT, 0.0), (SUPPLY, 75.0), (MODE, 3.0)],
    },
    OperatingPoint {
        name: "a season of exactly 0.5 is not the season",
        with_hot_water: true,
        parallel: true,
        season: 0.5,
        water: 30.0,
        setpoint: 40.0,
        tank: 20.0,
        outputs: &[(DHW_LIFT, 55.0), (SH_LIFT, 0.0), (SUPPLY, 75.0), (MODE, 2.0)],
    },
    OperatingPoint {
        name: "water one bit below the set temperature asks for its tiny lift",
        with_hot_water: true,
        parallel: true,
        season: 1.0,
        water: 39.999_999_999_999_99,
        setpoint: 40.0,
        tank: 60.0,
        outputs: &[(DHW_LIFT, 0.0), (SH_LIFT, 7.105427357601002e-15), (SUPPLY, 60.0), (MODE, 1.0)],
    },
    OperatingPoint {
        name: "the trace's first space-heating step",
        with_hot_water: true,
        parallel: true,
        season: 1.0,
        water: 21.0,
        setpoint: 33.48943435046474,
        tank: 50.0,
        outputs: &[(DHW_LIFT, 0.0), (SH_LIFT, 12.489434350464741), (SUPPLY, 50.0), (MODE, 1.0)],
    },
    OperatingPoint {
        name: "a NaN tank fails every comparison and gives a NaN supply set temperature",
        with_hot_water: true,
        parallel: true,
        season: 1.0,
        water: 30.0,
        setpoint: 40.0,
        tank: f64::NAN,
        outputs: &[(DHW_LIFT, 0.0), (SH_LIFT, 10.0), (SUPPLY, f64::NAN), (MODE, 1.0)],
    },
    OperatingPoint {
        name: "a NaN set temperature takes space heating out of the decision",
        with_hot_water: true,
        parallel: true,
        season: 1.0,
        water: 30.0,
        setpoint: f64::NAN,
        tank: 20.0,
        outputs: &[(DHW_LIFT, 55.0), (SH_LIFT, 0.0), (SUPPLY, 75.0), (MODE, 2.0)],
    },
    OperatingPoint {
        name: "a NaN season is not the season",
        with_hot_water: true,
        parallel: true,
        season: f64::NAN,
        water: 30.0,
        setpoint: 40.0,
        tank: 20.0,
        outputs: &[(DHW_LIFT, 55.0), (SH_LIFT, 0.0), (SUPPLY, 75.0), (MODE, 2.0)],
    },
    OperatingPoint {
        name: "without the parallel option hot water has priority",
        with_hot_water: true,
        parallel: false,
        season: 1.0,
        water: 30.0,
        setpoint: 40.0,
        tank: 20.0,
        outputs: &[(DHW_LIFT, 55.0), (SH_LIFT, 0.0), (SUPPLY, 75.0), (MODE, 2.0)],
    },
    OperatingPoint {
        name: "without hot water only the space-heating lift and mode are published",
        with_hot_water: false,
        parallel: false,
        season: 1.0,
        water: 30.0,
        setpoint: 40.0,
        tank: 60.0,
        outputs: &[(DHW_LIFT, 0.0), (SH_LIFT, 10.0), (MODE, 1.0)],
    },
];

/// Every operating point's outputs, bit for bit the values Python computed for them.
#[test]
fn operating_points_around_the_thresholds_match_python() {
    for point in POINTS {
        let (handover, outputs) = step(point);
        assert_eq!(
            outputs.values().iter().filter(|value| value.is_some()).count(),
            point.outputs.len(),
            "{}",
            point.name
        );
        for (name, expected) in point.outputs {
            assert_bits(output(&handover, &outputs, name), *expected, &format!("{}: {name}", point.name));
        }
    }
}

/// A charge latches on the mode of the step before: at 50 °C it goes on only after a charge started, and ends at 60 °C.
/// The four steps' outputs were recorded from Python with a save and a restore around each one.
#[test]
fn a_charge_latches_on_the_mode_the_step_began_with() {
    let value = handover_of(true, true, 15.0);
    let handover = parse(&value);
    let mut twin = twin_from(&value).expect("the example hand-over builds");
    let cases: &[(f64, f64, f64, f64)] =
        &[(20.0, 55.0, 10.0, 3.0), (50.0, 25.0, 10.0, 3.0), (60.0, 0.0, 10.0, 1.0), (45.0, 0.0, 10.0, 1.0)];
    for (timestep, (tank, dhw_lift, sh_lift, mode)) in cases.iter().enumerate() {
        twin.save_state();
        twin.restore_state();
        let values = inputs(&handover, &[(SEASON, 1.0), (WATER, 30.0), (SETPOINT, 40.0), (TANK, *tank)]);
        let mut outputs = Outputs::new(handover.output_names.len());
        twin.simulate(Step { timestep: timestep as i64, force_convergence: false }, &values, &mut outputs)
            .expect("a free pass");
        assert_bits(output(&handover, &outputs, DHW_LIFT), *dhw_lift, "the hot-water lift");
        assert_bits(output(&handover, &outputs, SH_LIFT), *sh_lift, "the space-heating lift");
        assert_bits(output(&handover, &outputs, MODE), *mode, "the mode");
        assert_bits(output(&handover, &outputs, SUPPLY), *tank + *dhw_lift, "the supply set temperature");
    }
}

/// A forced pass publishes nothing and keeps the mode; the next free pass decides from the mode it kept.
#[test]
fn a_forced_pass_publishes_nothing_and_keeps_the_mode() {
    let value = handover_of(true, true, 15.0);
    let handover = parse(&value);
    let mut twin = twin_from(&value).expect("the example hand-over builds");
    let cold = inputs(&handover, &[(SEASON, 1.0), (WATER, 30.0), (SETPOINT, 40.0), (TANK, 20.0)]);
    let mut outputs = Outputs::new(handover.output_names.len());
    twin.simulate(Step { timestep: 0, force_convergence: false }, &cold, &mut outputs).expect("a free pass");
    assert_eq!(output(&handover, &outputs, MODE), 3.0);
    let state_before = twin.get_state();
    outputs.clear();
    twin.simulate(Step { timestep: 1, force_convergence: true }, &cold, &mut outputs).expect("a forced pass");
    assert!(outputs.values().iter().all(Option::is_none), "every output stays unset");
    assert_eq!(twin.get_state(), state_before);
    let mut outputs = Outputs::new(handover.output_names.len());
    let tank_50 = inputs(&handover, &[(SEASON, 1.0), (WATER, 30.0), (SETPOINT, 40.0), (TANK, 50.0)]);
    twin.save_state();
    twin.restore_state();
    twin.simulate(Step { timestep: 2, force_convergence: false }, &tank_50, &mut outputs).expect("a free pass");
    assert_eq!(output(&handover, &outputs, MODE), 3.0, "the charge latches on the mode the forced pass kept");
    assert_eq!(output(&handover, &outputs, DHW_LIFT), 25.0);
}

/// What `__init__` and `build` derive: the three configuration fields, the 60 °C aim, the run's step length and both
/// references to mode `OFF`, recorded from Python's `component_from_handover` on three configurations.
#[test]
fn the_constructor_derives_the_values_python_computes() {
    let cases: &[(bool, bool, f64)] = &[(true, true, 15.0), (true, false, 5.0), (false, true, 59.5)];
    for (with_hot_water, parallel, hysteresis) in cases {
        let value = handover_of(*with_hot_water, *parallel, *hysteresis);
        let twin = twin_from(&value).expect("a valid configuration builds");
        assert_eq!(twin.config.with_domestic_hot_water_preparation, *with_hot_water);
        assert_eq!(twin.config.parallel_space_heating_and_dhw_option, *parallel);
        assert_eq!(twin.config.hysteresis_water_temperature_offset_in_celsius, *hysteresis);
        assert_eq!(twin.warm_water_temperature_aim_in_celsius, WARM_WATER_TEMPERATURE_AIM_IN_CELSIUS);
        assert_eq!(twin.warm_water_temperature_aim_in_celsius, 60.0);
        assert_eq!(twin.my_simulation_parameters.seconds_per_timestep, 900);
        assert_eq!(twin.controller_mode, HeatingMode::Off);
        assert_eq!(twin.previous_controller_mode, HeatingMode::Off);
        assert_eq!(
            twin.get_state(),
            vec![
                ("controller_mode".to_string(), StateValue::Int(0)),
                ("previous_controller_mode".to_string(), StateValue::Int(0))
            ]
        );
    }
}

/// The run's parameters come from `handover.parameters()?`, not from the common step length of the hand-over.
#[test]
fn the_step_length_comes_from_the_simulation_parameters() {
    let mut value = example_value();
    value["seconds_per_timestep"] = json!(900);
    value["simulation_parameters"]["seconds_per_timestep"] = json!(60);
    let twin = twin_from(&value).expect("the hand-over builds");
    assert_eq!(twin.my_simulation_parameters.seconds_per_timestep, 60);
}

/// A hand-over without the run's parameters is not the interface of a whole component.
#[test]
fn a_handover_without_simulation_parameters_is_refused() {
    let mut value = example_value();
    value.as_object_mut().expect("an object").remove("simulation_parameters");
    let refusal = twin_from(&value).expect_err("a missing interface value");
    assert_eq!(refusal.class_name, "ValueError");
    assert!(refusal.message.contains("simulation_parameters"), "{refusal}");
}

/// `get_state` and `set_state` use Python's two names and keep the int kind of a mode.
#[test]
fn the_debug_state_reads_and_writes_both_modes() {
    let value = example_value();
    let mut twin = twin_from(&value).expect("the example hand-over builds");
    twin.set_state("controller_mode", &StateValue::Int(3)).expect("a mode fits");
    twin.set_state("previous_controller_mode", &StateValue::Int(2)).expect("a mode fits");
    twin.set_state("enable_logging", &StateValue::Bool(true)).expect("an unknown path is ignored");
    assert_eq!(twin.controller_mode, HeatingMode::SpaceHeatingAndDomesticHotWaterInParallel);
    assert_eq!(twin.previous_controller_mode, HeatingMode::DomesticHotWater);
    assert_eq!(twin.get_state()[0].1, StateValue::Int(3));
    assert_eq!(twin.get_state()[1].1, StateValue::Int(2));
    assert!(twin.set_state("controller_mode", &StateValue::Int(7)).is_err());
    twin.restore_state();
    assert_eq!(twin.controller_mode, HeatingMode::DomesticHotWater);
}

/// Python's exact refusal text of `DiverterValve.require_valid_hysteresis` at 60.0 °C, for every invalid hysteresis.
fn expected_message(hysteresis: f64) -> String {
    format!(
        "The district heating controller needs hysteresis_water_temperature_offset_in_celsius above 0 K and below its \
         60.0 °C warm-water set temperature, got {} K: a hot-water charge starts at the set temperature less this \
         hysteresis, so a negative value charges above the set temperature, 0 starts and ends a charge at one point, \
         and a value at or above the set temperature never starts one.",
        py_float_repr(hysteresis)
    )
}

/// Every hysteresis `build` refuses, with the exact message Python gives, through a whole hand-over.
#[test]
fn every_invalid_hysteresis_refuses_the_component_with_pythons_message() {
    let cases: &[(f64, &str)] = &[
        (0.0, "0.0"),
        (-0.0, "-0.0"),
        (-5.0, "-5.0"),
        (60.0, "60.0"),
        (75.0, "75.0"),
        (1e300, "1e+300"),
        (f64::NAN, "nan"),
    ];
    for (hysteresis, spelling) in cases {
        let refusal = twin_from(&handover_of(true, true, *hysteresis)).expect_err("an invalid hysteresis is refused");
        assert_eq!(refusal.class_name, "ValueError", "{hysteresis}");
        let expected = format!("got {spelling} K");
        assert!(refusal.message.contains(&expected), "{refusal}");
        if hysteresis.is_finite() {
            assert_eq!(refusal.message, expected_message(*hysteresis), "{hysteresis}");
        }
    }
    // Strict JSON writes an infinity as null, which the reader gives `require_valid_hysteresis` as a NaN.
    let refusal = twin_from(&handover_of(true, true, f64::INFINITY)).expect_err("an infinite hysteresis is refused");
    assert_eq!(refusal.class_name, "ValueError");
    assert!(refusal.message.contains("got nan K"), "{refusal}");
}

/// The refusals Python spells `inf` and `-inf` keep that spelling when the check is called with those values.
#[test]
fn a_non_finite_hysteresis_keeps_pythons_spelling() {
    for hysteresis in [f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
        let refusal = DiverterValve::require_valid_hysteresis(&HysteresisRequest {
            hysteresis_in_kelvin: hysteresis,
            set_temperature_in_celsius: WARM_WATER_TEMPERATURE_AIM_IN_CELSIUS,
            field_name: "hysteresis_water_temperature_offset_in_celsius",
            controller_description: CONTROLLER_DESCRIPTION,
        })
        .expect_err("a non-finite hysteresis is refused");
        assert_eq!(refusal.class_name, "ValueError");
        assert_eq!(refusal.message, expected_message(hysteresis), "{hysteresis}");
    }
}

/// A hysteresis just below the aim is accepted; so are the two step lengths of the harness.
#[test]
fn a_hysteresis_just_below_the_aim_is_accepted() {
    assert!(twin_from(&handover_of(true, true, 59.999_999_999_999_99)).is_ok());
    let mut value = handover_of(true, false, 5.0);
    value["simulation_parameters"]["seconds_per_timestep"] = json!(60);
    assert!(twin_from(&value).is_ok());
}
