//! The whole component's construction, its operating points around the thresholds and every refusal it makes.
//!
//! Every hand-over is built from `/task/handover_example.json`'s shape (copied to `handover_example.json`). The
//! expected outputs and the derived values were computed with `python -c` over
//! `hisim.rust_engine.standin.component_from_handover` and `ElectricHeatingController.i_simulate`; the refusal
//! messages were recorded from `DiverterValve.require_valid_hysteresis` in `hisim/components/dual_circuit_system.py`.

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

/// Compare two floats by their bits, so the test also catches a different zero or a NaN that became a zero.
fn assert_same_float(got: f64, expected: f64, name: &str) {
    if expected.is_nan() {
        assert!(got.is_nan(), "{name}: got {got:?}, Python has a NaN");
    } else {
        assert_eq!(got.to_bits(), expected.to_bits(), "{name}: got {got:?}, Python has {expected:?}");
    }
}

/// The three outputs of one unforced pass against the values Python published, by bit.
fn assert_outputs(got: &[Option<f64>], expected: &[f64; 3], name: &str) {
    assert_eq!(got.len(), 3, "{name}: three outputs");
    for (index, want) in expected.iter().enumerate() {
        let have = got[index].expect("the step publishes every output");
        assert_same_float(have, *want, name);
    }
}

/// Python's exact refusal of an invalid hysteresis, with its `repr` of the value spelled out.
fn hysteresis_message(spelling: &str) -> String {
    format!(
        concat!(
            "The electric heater's controller needs hysteresis_water_temperature_offset above 0 K and below its ",
            "60.0 °C warm-water set temperature, got {spelling} K: a hot-water charge starts at the set temperature ",
            "less this hysteresis, so a negative value charges above the set temperature, 0 starts and ends a charge ",
            "at one point, and a value at or above the set temperature never starts one."
        ),
        spelling = spelling
    )
}

/// One operating point: the configuration, the inputs, the mode the timestep begins with and Python's three outputs.
#[derive(Debug, Clone, Copy)]
struct OperatingPoint {
    /// The case's name in a failure.
    name: &'static str,
    /// `with_domestic_hot_water_preparation`.
    with_dhw: bool,
    /// `parallel_space_heating_and_dhw_option`.
    parallel: bool,
    /// `hysteresis_water_temperature_offset`, in K.
    hysteresis: f64,
    /// `HeatingSeason`.
    season: f64,
    /// `WaterTemperatureInputFromWarmWaterStorage`, in °C; ignored without hot water.
    tank: f64,
    /// `previous_controller_mode`, the mode the timestep begins with.
    previous_mode: i64,
    /// Python's lift, supply set temperature and mode, in the outputs' order.
    expected: [f64; 3],
}

/// One operating point of the example's hot-water, parallel, 15 K configuration.
fn parallel_point(
    name: &'static str,
    season: f64,
    tank: f64,
    previous_mode: i64,
    expected: [f64; 3],
) -> OperatingPoint {
    OperatingPoint { name, with_dhw: true, parallel: true, hysteresis: 15.0, season, tank, previous_mode, expected }
}

/// One operating point of the exclusive hot-water configuration at 15 K.
fn exclusive_point(
    name: &'static str,
    season: f64,
    tank: f64,
    previous_mode: i64,
    expected: [f64; 3],
) -> OperatingPoint {
    OperatingPoint { name, with_dhw: true, parallel: false, hysteresis: 15.0, season, tank, previous_mode, expected }
}

/// One operating point without hot-water preparation, where the tank's input is not declared.
fn space_heating_point(
    name: &'static str,
    parallel: bool,
    season: f64,
    previous_mode: i64,
    expected: [f64; 3],
) -> OperatingPoint {
    OperatingPoint { name, with_dhw: false, parallel, hysteresis: 15.0, season, tank: 0.0, previous_mode, expected }
}

/// The operating points around the switch-on point (aim less hysteresis), the aim, the season's threshold and the
/// non-finite inputs; every expected triple was recorded from Python's `i_simulate`.
fn operating_points() -> Vec<OperatingPoint> {
    let base = parallel_point("", 0.0, 0.0, 0, [0.0; 3]);
    vec![
        parallel_point("parallel just below switch-on", 1.0, 44.999, 0, [30.000999999999998, 75.0, 3.0]),
        parallel_point("parallel exactly at switch-on", 1.0, 45.0, 0, [0.0, 75.0, 1.0]),
        parallel_point("parallel in the band, no charge running", 1.0, 50.0, 0, [0.0, 75.0, 1.0]),
        parallel_point("parallel in the band, dhw latches", 1.0, 50.0, 2, [25.0, 75.0, 3.0]),
        parallel_point("parallel in the band, parallel latches", 1.0, 50.0, 3, [25.0, 75.0, 3.0]),
        parallel_point("parallel just below the aim", 1.0, 59.999, 2, [15.000999999999998, 75.0, 3.0]),
        parallel_point("parallel exactly at the aim", 1.0, 60.0, 2, [0.0, 75.0, 1.0]),
        parallel_point("parallel above the aim", 1.0, 65.0, 0, [0.0, 75.0, 1.0]),
        parallel_point("parallel summer charge", 0.0, 20.0, 0, [55.0, 75.0, 2.0]),
        parallel_point("parallel season exactly at 0.5", 0.5, 20.0, 0, [55.0, 75.0, 2.0]),
        parallel_point("parallel season just above 0.5", 0.5000000000000001, 20.0, 0, [55.0, 75.0, 3.0]),
        parallel_point("parallel NaN season and tank", f64::NAN, f64::NAN, 0, [0.0, 75.0, 0.0]),
        parallel_point("parallel NaN tank while charging", 1.0, f64::NAN, 2, [0.0, 75.0, 1.0]),
        parallel_point("parallel infinitely cold tank", 1.0, f64::NEG_INFINITY, 0, [f64::INFINITY, 75.0, 3.0]),
        parallel_point("parallel infinitely hot tank", 1.0, f64::INFINITY, 2, [0.0, 75.0, 1.0]),
        exclusive_point("exclusive charge takes priority", 1.0, 44.999, 0, [30.000999999999998, 75.0, 2.0]),
        exclusive_point("exclusive charge latches", 1.0, 50.0, 2, [25.0, 75.0, 2.0]),
        exclusive_point("exclusive season just above 0.5", 0.5000000000000001, 20.0, 0, [55.0, 75.0, 2.0]),
        space_heating_point("no hot water in the season", false, 1.0, 2, [0.0, 75.0, 1.0]),
        space_heating_point("no hot water outside the season", false, 0.0, 0, [0.0, 75.0, 0.0]),
        space_heating_point("no hot water, NaN season", true, f64::NAN, 0, [0.0, 75.0, 0.0]),
        space_heating_point("no hot water, parallel in the season", true, 1.0, 0, [0.0, 75.0, 1.0]),
        OperatingPoint {
            name: "5 K hysteresis just below its switch-on point",
            hysteresis: 5.0,
            season: 1.0,
            tank: 54.9,
            expected: [10.100000000000001, 65.0, 3.0],
            ..base
        },
        OperatingPoint {
            name: "5 K hysteresis exactly at its switch-on point",
            hysteresis: 5.0,
            season: 1.0,
            tank: 55.0,
            expected: [0.0, 65.0, 1.0],
            ..base
        },
        OperatingPoint {
            name: "5 K hysteresis latched at its switch-on point",
            hysteresis: 5.0,
            season: 1.0,
            tank: 55.0,
            previous_mode: 2,
            expected: [10.0, 65.0, 3.0],
            ..base
        },
        OperatingPoint {
            name: "5 K hysteresis summer charge",
            hysteresis: 5.0,
            season: 0.0,
            tank: 20.0,
            expected: [45.0, 65.0, 2.0],
            ..base
        },
        OperatingPoint {
            name: "59.5 K hysteresis latched in the season",
            hysteresis: 59.5,
            season: 1.0,
            tank: 50.0,
            previous_mode: 2,
            expected: [69.5, 119.5, 3.0],
            ..base
        },
        OperatingPoint {
            name: "59.5 K hysteresis above its switch-on point",
            hysteresis: 59.5,
            season: 0.0,
            tank: 20.0,
            expected: [0.0, 119.5, 0.0],
            ..base
        },
        OperatingPoint {
            name: "59.5 K hysteresis at 0 °C",
            hysteresis: 59.5,
            season: 0.0,
            tank: 0.0,
            expected: [119.5, 119.5, 2.0],
            ..base
        },
        OperatingPoint {
            name: "59.5 K hysteresis ends at the aim",
            hysteresis: 59.5,
            season: 1.0,
            tank: 60.0,
            previous_mode: 2,
            expected: [0.0, 119.5, 1.0],
            ..base
        },
    ]
}

/// One unforced pass of a whole component built from the case's hand-over, from the mode its timestep begins with.
fn outputs_of(case: &OperatingPoint) -> Vec<Option<f64>> {
    let handover = handover_with(case.with_dhw, case.parallel, case.hysteresis);
    let mut twin = ElectricHeatingControllerTwin::from_handover(&handover).expect(case.name);
    twin.set_state("controller_mode", &StateValue::Int(case.previous_mode)).expect("a mode of Python's enum");
    twin.save_state();
    twin.restore_state();
    let inputs = inputs_of(&handover, case.season, case.tank);
    let mut outputs = Outputs::new(handover.output_names.len());
    twin.simulate(Step { timestep: 0, force_convergence: false }, &inputs, &mut outputs).expect(case.name);
    outputs.values().to_vec()
}

/// The constructor derives exactly the values Python's `__init__`, `build` and `i_prepare_simulation` computed: the
/// 60 °C aim, the supply set temperature, the off mode under both references, the run's step length and the ports.
#[test]
fn the_constructor_derives_the_values_python_computes() {
    for (hysteresis, supply_set) in [(15.0, 75.0), (5.0, 65.0), (59.5, 119.5)] {
        let handover = handover_with(true, true, hysteresis);
        let twin = ElectricHeatingControllerTwin::from_handover(&handover).expect("the configuration builds");
        assert!(twin.config.with_domestic_hot_water_preparation);
        assert!(twin.config.parallel_space_heating_and_dhw_option);
        assert_eq!(twin.config.hysteresis_water_temperature_offset, hysteresis);
        assert_eq!(twin.warm_water_temperature_aim_in_celsius, WARM_WATER_TEMPERATURE_AIM_IN_CELSIUS);
        assert_eq!(twin.hot_water_supply_temperature_set_in_celsius, supply_set);
        assert_eq!(twin.controller_mode, HeatingMode::Off);
        assert_eq!(twin.previous_controller_mode, HeatingMode::Off);
        assert_eq!(twin.my_simulation_parameters.seconds_per_timestep, 900);
        assert_eq!(twin.inputs.heating_season_channel.name, "HeatingSeason");
        assert_eq!(twin.outputs.heating_mode_output_channel.name, "HeatingMode");
        assert!(twin.inputs.water_temperature_input_channel_dhw.is_some());
    }
    let without_hot_water = handover_with(false, false, 15.0);
    let twin = ElectricHeatingControllerTwin::from_handover(&without_hot_water).expect("no hot water builds");
    assert!(twin.inputs.water_temperature_input_channel_dhw.is_none());
    assert_eq!(twin.hot_water_supply_temperature_set_in_celsius, 75.0);
}

/// Every operating point around the thresholds gives Python's lift, supply set temperature and mode bit for bit.
#[test]
fn operating_points_around_the_thresholds_agree_with_python() {
    for case in operating_points() {
        assert_outputs(&outputs_of(&case), &case.expected, case.name);
    }
}

/// `DualCircuitHotWater.lift_in_kelvin` at and above the aim, and with the non-finite temperatures Python's `max`
/// passes through, recorded from the Python function at 60 °C and 15 K.
#[test]
fn the_hot_water_lift_follows_pythons_max() {
    let cases: &[(f64, f64)] = &[
        (50.0, 25.0),
        (60.0, 15.0),
        (62.0, 15.0),
        (0.0, 75.0),
        (f64::NAN, f64::NAN),
        (f64::INFINITY, 15.0),
        (f64::NEG_INFINITY, f64::INFINITY),
    ];
    for (storage, expected) in cases {
        let got = DualCircuitHotWater::lift_in_kelvin(&LiftRequest {
            aim_temperature_in_celsius: WARM_WATER_TEMPERATURE_AIM_IN_CELSIUS,
            storage_temperature_in_celsius: *storage,
            hysteresis_in_kelvin: 15.0,
        });
        assert_same_float(got, *expected, "lift_in_kelvin");
    }
    let narrow = DualCircuitHotWater::lift_in_kelvin(&LiftRequest {
        aim_temperature_in_celsius: 60.0,
        storage_temperature_in_celsius: 54.9,
        hysteresis_in_kelvin: 5.0,
    });
    assert_same_float(narrow, 10.100000000000001, "a 5 K lift below the aim");
}

/// The valve's two-point controls latch a charge only in its charging modes and fail every comparison on a NaN.
#[test]
fn the_two_point_controls_latch_and_fail_every_nan_comparison() {
    let mut charge = HotWaterChargeNeeded {
        controller_mode: HeatingMode::Off,
        storage_temperature_in_celsius: 45.0,
        set_temperature_in_celsius: 60.0,
        hysteresis_in_kelvin: 15.0,
    };
    assert!(!DiverterValve::hot_water_charge_needed(&charge));
    charge.storage_temperature_in_celsius = 44.999;
    assert!(DiverterValve::hot_water_charge_needed(&charge));
    charge.storage_temperature_in_celsius = 50.0;
    assert!(!DiverterValve::hot_water_charge_needed(&charge));
    charge.controller_mode = HeatingMode::DomesticHotWater;
    assert!(DiverterValve::hot_water_charge_needed(&charge));
    charge.controller_mode = HeatingMode::SpaceHeatingAndDomesticHotWaterInParallel;
    assert!(DiverterValve::hot_water_charge_needed(&charge));
    charge.storage_temperature_in_celsius = 60.0;
    assert!(!DiverterValve::hot_water_charge_needed(&charge));
    charge.storage_temperature_in_celsius = f64::NAN;
    assert!(!DiverterValve::hot_water_charge_needed(&charge));

    let mut space_heating = SpaceHeatingNeeded {
        is_heating_season: true,
        water_temperature_in_celsius: 0.0,
        set_temperature_in_celsius: 60.0,
        hysteresis_in_kelvin: 15.0,
    };
    assert!(DiverterValve::space_heating_needed(&space_heating));
    space_heating.is_heating_season = false;
    assert!(!DiverterValve::space_heating_needed(&space_heating));
    space_heating.is_heating_season = true;
    space_heating.hysteresis_in_kelvin = f64::NAN;
    assert!(!DiverterValve::space_heating_needed(&space_heating));
}

/// Every hysteresis the constructor refuses, including strict JSON's `null` for the non-finite ones, refuses the
/// whole component with Python's class and exact message.
#[test]
fn every_invalid_hysteresis_refuses_construction_with_pythons_message() {
    let cases: &[(f64, &str)] = &[
        (0.0, "0.0"),
        (-0.0, "-0.0"),
        (-5.0, "-5.0"),
        (60.0, "60.0"),
        (75.0, "75.0"),
        (f64::NAN, "nan"),
        (f64::INFINITY, "nan"),
        (f64::NEG_INFINITY, "nan"),
    ];
    for (hysteresis, spelling) in cases {
        let handover = handover_with_hysteresis(*hysteresis);
        let refusal = ElectricHeatingControllerTwin::from_handover(&handover).expect_err("an invalid hysteresis");
        assert_eq!(refusal.class_name, "ValueError", "{hysteresis}");
        assert_eq!(refusal.message, hysteresis_message(spelling), "{hysteresis}");
    }
}

/// The refusal of a whole hand-over names the field and the controller, and is the first check `build` makes.
#[test]
fn the_hysteresis_refusal_names_the_field_and_the_controller() {
    let refusal = ElectricHeatingControllerTwin::from_handover(&handover_with_hysteresis(0.0))
        .expect_err("zero hysteresis is refused");
    assert!(refusal.message.contains(HYSTERESIS_FIELD_NAME), "{refusal}");
    assert!(refusal.message.contains(ELECTRIC_HEATER_CONTROLLER_DESCRIPTION), "{refusal}");
    assert_eq!(refusal.message, hysteresis_message("0.0"));
}

/// Python's `math.isfinite` branch also refuses infinities, with `repr`'s `inf` and `-inf` spellings, when the check
/// is called with the values themselves rather than through strict JSON's `null`.
#[test]
fn non_finite_hysteresis_values_keep_pythons_spelling() {
    for (hysteresis, spelling) in [(f64::INFINITY, "inf"), (f64::NEG_INFINITY, "-inf"), (f64::NAN, "nan")] {
        let refusal = DiverterValve::require_valid_hysteresis(&HysteresisRequest {
            hysteresis_in_kelvin: hysteresis,
            set_temperature_in_celsius: WARM_WATER_TEMPERATURE_AIM_IN_CELSIUS,
            field_name: HYSTERESIS_FIELD_NAME,
            controller_description: ELECTRIC_HEATER_CONTROLLER_DESCRIPTION,
        })
        .expect_err("a non-finite hysteresis");
        assert_eq!(refusal.class_name, "ValueError", "{hysteresis}");
        assert_eq!(refusal.message, hysteresis_message(spelling), "{hysteresis}");
    }
}

/// A hysteresis strictly above 0 K and below the 60 °C aim is accepted at both ends of the range, and the supply set
/// temperature is the aim plus the hysteresis in Python's order of the sum.
#[test]
fn a_hysteresis_at_either_boundary_of_the_valid_range_builds() {
    for hysteresis in [f64::MIN_POSITIVE, 1e-9, 15.0, 59.9] {
        let handover = handover_with_hysteresis(hysteresis);
        let twin = ElectricHeatingControllerTwin::from_handover(&handover).expect("a valid hysteresis");
        assert_same_float(
            twin.hot_water_supply_temperature_set_in_celsius,
            WARM_WATER_TEMPERATURE_AIM_IN_CELSIUS + hysteresis,
            "the supply set temperature",
        );
    }
}

/// The mode is the whole state: a free pass changes it, a save commits it, a forced pass publishes nothing and keeps
/// it, and a restore takes it back. The snapshot's two paths hold ints, and an unknown mode raises Python's last
/// `ValueError`.
#[test]
fn the_mode_is_the_whole_state_and_a_forced_pass_keeps_it() {
    let handover = handover_with(true, true, 15.0);
    let mut twin = ElectricHeatingControllerTwin::from_handover(&handover).expect("the example builds");
    let off = ("controller_mode".to_string(), StateValue::Int(0));
    let previous_off = ("previous_controller_mode".to_string(), StateValue::Int(0));
    assert_eq!(twin.get_state(), vec![off, previous_off]);

    let cold = inputs_of(&handover, 1.0, 20.0);
    let mut outputs = Outputs::new(handover.output_names.len());
    twin.simulate(Step { timestep: 0, force_convergence: false }, &cold, &mut outputs).expect("a free pass");
    assert_eq!(twin.get_state()[0], ("controller_mode".to_string(), StateValue::Int(3)));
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
    assert_eq!(twin.get_state().len(), 2);

    let refusal = twin.set_state("controller_mode", &StateValue::Int(9)).expect_err("an unknown mode");
    assert_eq!(refusal.class_name, "ValueError");
    assert_eq!(refusal.message, UNKNOWN_MODE_MESSAGE);
    assert!(twin.set_state("controller_mode", &StateValue::Float(0.5)).is_err());
    assert!(twin.set_state("controller_mode", &StateValue::Bool(true)).is_err());
}

/// A hand-over without the run's parameters is not the interface of a whole component.
#[test]
fn a_handover_without_simulation_parameters_is_refused() {
    let mut value = example();
    value.as_object_mut().expect("an object").remove("simulation_parameters");
    let handover = parse(&value);
    let refusal = ElectricHeatingControllerTwin::from_handover(&handover).expect_err("a missing interface value");
    assert_eq!(refusal.class_name, "ValueError");
    assert!(refusal.message.contains("simulation_parameters"), "{refusal}");
}

/// A configuration with hot-water preparation but without the tank's temperature input cannot read its one input.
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
}

/// A realized configuration whose field is missing is refused at construction, with the field's name.
#[test]
fn a_missing_configuration_field_is_refused() {
    let mut value = example();
    value["config"].as_object_mut().expect("a configuration").remove("parallel_space_heating_and_dhw_option");
    let handover = parse(&value);
    let refusal = ElectricHeatingControllerTwin::from_handover(&handover).expect_err("a missing field");
    assert_eq!(refusal.class_name, "ValueError");
    assert!(refusal.message.contains("parallel_space_heating_and_dhw_option"), "{refusal}");
}

/// A hand-over without a required output is refused by the port binding, naming the port.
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
}
