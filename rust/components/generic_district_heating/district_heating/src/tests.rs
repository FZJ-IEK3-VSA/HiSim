//! Unit tests of the whole substation: what it derives at construction, the circuits' values recorded from Python,
//! every refusal of a step with Python's class and message, and the absence of state between steps.
//!
//! The hand-overs are built from `tests/handover_example.json`, a recorded whole-component hand-over of the
//! district-heated house (hot-water preparation, 7780.752200000001 W, 900 s). Tests change its configuration,
//! parameters and port lists with `serde_json::Value`, as the harness changes a case's inputs.

use hisim_component::{Component, Handover, Outputs, Refusal, StateValue, Step};
use serde_json::{json, Value};

use crate::generic_district_heating::{
    calculate_space_heating_outputs, check_delta_temperature, hot_water_circuit, DistrictHeatingConfig,
    DistrictHeatingConstruction, DistrictHeatingTwin, HotWaterCircuitRequest, SpaceHeatingRequest,
    DHW_PUMP_DESIGN_LIFT_IN_KELVIN,
};
use crate::pumps::FixedLiftPump;

/// A recorded whole-component hand-over of this component, with hot-water preparation.
const EXAMPLE: &str = include_str!("../tests/handover_example.json");

/// The example hand-over as a JSON value, for a test to change its configuration, parameters or ports.
fn example_json() -> Value {
    serde_json::from_str(EXAMPLE).expect("a hand-over")
}

/// Parse a whole-component hand-over's JSON value.
fn parse(value: &Value) -> Handover {
    Handover::parse(&value.to_string()).expect("parses")
}

/// The example's shape with hot-water preparation off: the three hot-water inputs are not declared and the load is
/// a 7 kW space-heating-only connection, as `tests/rust_twins/test_district_heating.py` builds one.
fn no_hot_water_json() -> Value {
    let mut value = example_json();
    value["config"]["with_domestic_hot_water_preparation"] = json!(false);
    value["config"]["connected_load_in_w"] = json!(7000.0);
    let names = value["input_names"].as_array().expect("input names").clone();
    let connected = value["connected_inputs"].as_array().expect("connected flags").clone();
    let hot_water_names =
        ["SupplyTemperatureSetForDHWInCelsius", "WaterInputTemperatureDhw", "WaterInputMassFlowRateReturningDhw"];
    let kept: Vec<(Value, Value)> = names
        .into_iter()
        .zip(connected)
        .filter(|(name, _)| !hot_water_names.contains(&name.as_str().expect("a string name")))
        .collect();
    value["input_names"] = json!(kept.iter().map(|(name, _)| name.clone()).collect::<Vec<_>>());
    value["connected_inputs"] = json!(kept.iter().map(|(_, flag)| flag.clone()).collect::<Vec<_>>());
    value
}

/// One ordinary parallel step's inputs by port name, with the named values overridden. Names the hand-over does not
/// declare are left out, as `TwinReplayTarget.call` and the mixed-mode shim do.
fn inputs_of(handover: &Handover, overrides: &[(&str, f64)]) -> Vec<f64> {
    let mut values = vec![0.0; handover.input_names.len()];
    for (name, value) in [
        ("HeatingMode", 3.0),
        ("DeltaTemperatureNeededForDHW", 20.0),
        ("DeltaTemperatureNeededForSH", 10.0),
        ("WaterInputTemperatureSh", 35.0),
        ("WaterInputMassFlowRateFromHeatDistributionSystem", 0.2),
        ("SupplyTemperatureSetForDHWInCelsius", 65.0),
        ("WaterInputTemperatureDhw", 45.0),
        ("WaterInputMassFlowRateReturningDhw", 0.0),
    ] {
        if let Some(index) = handover.input_names.iter().position(|candidate| candidate == name) {
            values[index] = value;
        }
    }
    for (name, value) in overrides {
        let index = handover.input_names.iter().position(|candidate| candidate == *name).expect("declared input");
        values[index] = *value;
    }
    values
}

/// One call of a fresh twin, from the given hand-over.
fn outputs_of(handover: &Handover, timestep: i64, overrides: &[(&str, f64)]) -> Result<Outputs, Refusal> {
    let mut twin = DistrictHeatingTwin::from_handover(handover).expect("builds");
    let mut outputs = Outputs::new(handover.output_names.len());
    twin.simulate(Step { timestep, force_convergence: false }, &inputs_of(handover, overrides), &mut outputs)?;
    Ok(outputs)
}

/// The value of one output of a call.
fn value_of(handover: &Handover, outputs: &Outputs, name: &str) -> f64 {
    let index = handover.output_names.iter().position(|candidate| candidate == name).expect("declared output");
    outputs.values()[index].expect("set in an unforced step")
}

/// The refusal one call of a fresh twin gives.
fn refusal_of(handover: &Handover, timestep: i64, overrides: &[(&str, f64)]) -> Refusal {
    outputs_of(handover, timestep, overrides).expect_err("a refusal")
}

/// Two floats agree bit for bit, or both are NaN, as the harness compares them.
fn assert_same(got: f64, expected: f64, what: &str) {
    if expected.is_nan() || got.is_nan() {
        assert!(got.is_nan() && expected.is_nan(), "{what}: {got:?} against {expected:?}");
    } else {
        assert_eq!(got.to_bits(), expected.to_bits(), "{what}: {got:?} against {expected:?}");
    }
}

/// The pump the constructor builds, for the circuit tests.
fn pump() -> FixedLiftPump {
    FixedLiftPump::new(DHW_PUMP_DESIGN_LIFT_IN_KELVIN, 0.0, f64::INFINITY).expect("the design lift, without bounds")
}

/// `DistrictHeating.__init__` derives the connected load, the pump over the 100 K design lift and the step length
/// from the configuration and the run's simulation parameters; the hot-water ports follow the configuration.
#[test]
fn the_constructor_derives_pythons_values_from_the_interface() {
    let handover = parse(&example_json());
    let config = DistrictHeatingConfig::from_fields(&handover.config).expect("a resolved configuration");
    let construction = DistrictHeatingConstruction::from_config(
        config.clone(),
        handover.parameters().expect("parameters"),
        &handover.component_name,
    )
    .expect("a valid configuration");
    assert_eq!(construction.config, config);
    assert_eq!(construction.config.connected_load_in_w, 7780.752200000001);
    assert_eq!(construction.hot_water_pump, pump());
    assert_eq!(construction.hot_water_pump.target_lift_in_kelvin, 100.0);
    assert_eq!(construction.hot_water_pump.minimal_mass_flow_in_kg_per_second, 0.0);
    assert_eq!(construction.hot_water_pump.maximal_mass_flow_in_kg_per_second, f64::INFINITY);
    assert_eq!(construction.seconds_per_timestep, 900);
    let twin = DistrictHeatingTwin::from_handover(&handover).expect("builds");
    assert!(twin.hot_water_inputs.is_some());
    assert_eq!(twin.config, config);
    assert_eq!(twin.seconds_per_timestep, 900);
    let without = parse(&no_hot_water_json());
    assert!(DistrictHeatingTwin::from_handover(&without).expect("builds").hot_water_inputs.is_none());

    // The step length comes from the run's parameters, not the hand-over's top-level one.
    let mut changed = example_json();
    changed["simulation_parameters"]["seconds_per_timestep"] = json!(60);
    let twin = DistrictHeatingTwin::from_handover(&parse(&changed)).expect("builds");
    assert_eq!(twin.seconds_per_timestep, 60);
}

/// A whole component needs the run's parameters; a hand-over written for a twin of the step carries none.
#[test]
fn a_handover_without_simulation_parameters_is_refused() {
    let mut value = example_json();
    value.as_object_mut().expect("a hand-over object").remove("simulation_parameters");
    let error = DistrictHeatingTwin::from_handover(&parse(&value)).expect_err("no parameters");
    assert_eq!(error.class_name, "ValueError");
    assert!(error.message.contains("simulation_parameters"), "{error}");
}

/// `DistrictHeating.hot_water_circuit` at four operating points, recorded from Python: a throttled charge, another
/// at 15 kW, a lift of 0 (an idle circuit at its return) and an unthrottled charge at the full 100 K lift.
#[test]
fn the_hot_water_circuit_matches_python_at_four_operating_points() {
    let cases: &[(f64, f64, f64, f64, f64, f64, f64)] = &[
        (45.0, 20.0, 65.0, 9123.4, 0.021826315789473683, 65.0, 1824.6799999999998),
        (50.0, 15.0, 70.0, 15000.0, 0.03588516746411483, 70.0, 3000.0),
        (52.3, 0.0, 60.0, 9123.4, 0.0, 52.3, 0.0),
        (40.0, 25.0, 200.0, 7780.752200000001, 0.018614239712918663, 140.0, 7780.752200000001),
    ];
    for (return_c, lift, set_c, load, expected_flow, expected_supply, expected_power) in cases {
        let stream = hot_water_circuit(&HotWaterCircuitRequest {
            return_temperature_in_celsius: *return_c,
            lift_in_kelvin: *lift,
            supply_temperature_set_in_celsius: *set_c,
            connected_load_in_watt: *load,
            pump: pump(),
        })
        .expect("a circuit Python computes");
        assert_same(stream.0, *expected_flow, "hot-water flow");
        assert_same(stream.1, *expected_supply, "hot-water supply");
        assert_same(stream.2, *expected_power, "hot-water power");
    }
}

/// `DistrictHeating._calculate_space_heating_outputs` at three operating points, recorded from Python: a load-limited
/// lift, an unclamped 10 K lift and a load-limited lift at the distribution system's flow in a recorded trace.
#[test]
fn the_space_heating_circuit_matches_python_at_three_operating_points() {
    let cases: &[(f64, f64, f64, f64, f64, f64, f64)] = &[
        (0.2, 10.0, 35.0, 5000.0, 5000.0, 1250.0, 40.98086124401914),
        (0.2, 10.0, 35.0, 20000.0, 8360.0, 2090.0, 45.0),
        (0.35, 33.48943435046474, 0.0, 7780.752200000001, 7780.752200000001, 1945.1880500000002, 5.3183542036910465),
    ];
    for (flow, lift, temperature, load, expected_power, expected_energy, expected_supply) in cases {
        let circuit = calculate_space_heating_outputs(
            &SpaceHeatingRequest {
                water_mass_flow_rate_in_kg_per_s: *flow,
                delta_temperature_needed_in_celsius: *lift,
                water_input_temperature_deg_c: *temperature,
                available_load_in_w: *load,
            },
            900,
        )
        .expect("a circuit Python computes");
        assert_same(circuit.thermal_power_in_watt, *expected_power, "space-heating power");
        assert_same(circuit.thermal_energy_in_watt_hour, *expected_energy, "space-heating energy");
        assert_same(circuit.supply_temperature_in_celsius, *expected_supply, "space-heating supply");
        assert_same(circuit.mass_flow_in_kg_per_second, *flow, "space-heating flow");
    }
}

/// Two whole steps against Python's nine outputs: the parallel mode (hot water first, space heating limited by what
/// it leaves) and hot water alone, both at the example hand-over's 7780.752200000001 W and 900 s. Values recorded
/// from `DistrictHeating.i_simulate`.
#[test]
fn the_step_matches_python_at_two_operating_points() {
    let handover = parse(&example_json());
    let cases: &[(f64, [f64; 9])] = &[
        (
            3.0,
            [
                0.2,                  // WaterOutputShMassFlowRate
                42.44569588516747,    // WaterOutputShTemperature
                6224.6017600000005,   // ThermalOutputShPower
                1556.1504400000001,   // ThermalOutputShEnergy
                0.018614239712918663, // WaterOutputDhwMassFlowRate
                65.0,                 // WaterOutputDhwTemperature
                1556.1504400000001,   // ThermalOutputDhwPower
                1945.1880500000002,   // DistrictHeatDrawn
                389.03761000000003,   // ThermalOutputDhwEnergy
            ],
        ),
        (
            2.0,
            [
                0.0,
                35.0,
                0.0,
                0.0,
                0.018614239712918663,
                65.0,
                1556.1504400000001,
                389.03761000000003,
                389.03761000000003,
            ],
        ),
    ];
    for (mode, expected) in cases {
        let outputs = outputs_of(&handover, 0, &[("HeatingMode", *mode)]).expect("a step Python computes");
        for (name, value) in handover.output_names.iter().zip(expected.iter()) {
            assert_same(value_of(&handover, &outputs, name), *value, name);
        }
    }
}

/// The off, space-heating and no-hot-water-preparation modes: the idle circuits publish their returns, and a
/// substation without a tank publishes 0 °C as its idle hot-water supply. Values recorded from Python.
#[test]
fn the_idle_circuits_publish_their_returns() {
    let handover = parse(&example_json());
    let off = outputs_of(&handover, 0, &[("HeatingMode", 0.0)]).expect("off");
    assert_same(value_of(&handover, &off, "WaterOutputDhwTemperature"), 45.0, "hot-water return");
    assert_same(value_of(&handover, &off, "WaterOutputShTemperature"), 35.0, "space-heating return");
    assert_same(value_of(&handover, &off, "DistrictHeatDrawn"), 0.0, "no heat drawn");
    let space = outputs_of(&handover, 0, &[("HeatingMode", 1.0)]).expect("space heating");
    assert_same(value_of(&handover, &space, "ThermalOutputShPower"), 7780.752200000001, "limited power");
    assert_same(value_of(&handover, &space, "WaterOutputShTemperature"), 44.30711985645933, "lifted supply");
    assert_same(value_of(&handover, &space, "WaterOutputDhwTemperature"), 45.0, "idle hot-water supply");

    let without = parse(&no_hot_water_json());
    let only_space = outputs_of(&without, 0, &[("HeatingMode", 1.0)]).expect("space heating without a tank");
    assert_same(value_of(&without, &only_space, "WaterOutputDhwTemperature"), 0.0, "no tank: 0 °C");
    assert_same(value_of(&without, &only_space, "ThermalOutputShPower"), 7000.0, "7 kW connection");
    assert_same(value_of(&without, &only_space, "WaterOutputShTemperature"), 43.37320574162679, "lifted supply");
}

/// `force_convergence` returns before it reads an input, publishing nothing.
#[test]
fn a_forced_pass_publishes_nothing() {
    let handover = parse(&example_json());
    let mut twin = DistrictHeatingTwin::from_handover(&handover).expect("builds");
    let mut outputs = Outputs::new(handover.output_names.len());
    twin.simulate(
        Step { timestep: 0, force_convergence: true },
        &inputs_of(&handover, &[("HeatingMode", 99.0)]),
        &mut outputs,
    )
    .expect("a forced pass reads nothing");
    assert!(outputs.values().iter().all(Option::is_none));
}

/// `DistrictHeating.__init__` refuses a configuration that asks for a space-heating pump, with Python's message;
/// the name in it is the component's runtime name from the hand-over.
#[test]
fn a_pumped_space_heating_loop_is_refused_with_pythons_message() {
    let mut value = example_json();
    value["config"]["pumps_space_heating_loop"] = json!(true);
    let error = DistrictHeatingTwin::from_handover(&parse(&value)).expect_err("a space-heating pump");
    assert_eq!(error.class_name, "ValueError");
    assert_eq!(
        error.message,
        "DistrictHeating: pumps_space_heating_loop is true, but the district-heating substation has no \
         space-heating pump: it heats the flow the heat distribution system pumps. Leave it false and let the \
         heat distribution system pump the loop (pumps_the_distribution_loop)."
    );
    value["component_name"] = json!("BuildingA_DistrictHeating");
    let renamed = DistrictHeatingTwin::from_handover(&parse(&value)).expect_err("a space-heating pump");
    assert!(renamed.message.starts_with("BuildingA_DistrictHeating:"), "{renamed}");
}

/// One refusal case of a step: the hand-over it runs on, the inputs it overrides, Python's class and its message.
struct RefusalCase {
    /// The hand-over to build the twin from.
    handover: Handover,
    /// The inputs that differ from an ordinary parallel step.
    overrides: Vec<(&'static str, f64)>,
    /// The Python exception class.
    class_name: &'static str,
    /// Python's exact message.
    message: String,
}

/// One refusal case on the example's hand-over.
fn refusal_case(
    overrides: &[(&'static str, f64)],
    class_name: &'static str,
    message: impl Into<String>,
) -> RefusalCase {
    RefusalCase { handover: parse(&example_json()), overrides: overrides.to_vec(), class_name, message: message.into() }
}

/// An unknown controller mode, a negative or implausible lift in either circuit, a hot-water mode on a substation
/// without hot-water preparation and a hot-water load that leaves nothing for space heating: every refusal of the
/// step, with the class and message Python raises. The messages were recorded from `DistrictHeating.i_simulate`.
#[test]
fn every_refusal_of_a_step_has_pythons_class_and_message() {
    const NEGATIVE: &str = "Delta temperature is {} °Cbut it should not be negative because district heating \
                            cannot provide cooling. Please check your district heating controller.";
    let mut cases = vec![
        refusal_case(&[("HeatingMode", 4.0)], "ValueError", "4.0 is not a valid HeatingMode"),
        refusal_case(&[("HeatingMode", 0.5)], "ValueError", "0.5 is not a valid HeatingMode"),
        refusal_case(&[("HeatingMode", -1.0)], "ValueError", "-1.0 is not a valid HeatingMode"),
        refusal_case(&[("HeatingMode", f64::NAN)], "ValueError", "nan is not a valid HeatingMode"),
        refusal_case(&[("HeatingMode", f64::INFINITY)], "ValueError", "inf is not a valid HeatingMode"),
        refusal_case(
            &[("HeatingMode", 2.0), ("DeltaTemperatureNeededForDHW", -1e-9)],
            "ValueError",
            NEGATIVE.replace("{}", "-1e-09"),
        ),
        refusal_case(
            &[("HeatingMode", 2.0), ("DeltaTemperatureNeededForDHW", 100.000001)],
            "ValueError",
            "Delta temperature is 100.000001 °C in timestep 7.This is way too high. ",
        ),
        refusal_case(
            &[("HeatingMode", 1.0), ("DeltaTemperatureNeededForSH", -0.5)],
            "ValueError",
            NEGATIVE.replace("{}", "-0.5"),
        ),
        refusal_case(
            &[("HeatingMode", 1.0), ("DeltaTemperatureNeededForSH", 250.0)],
            "ValueError",
            "Delta temperature is 250.0 °C in timestep 7.This is way too high. ",
        ),
        refusal_case(
            &[("DeltaTemperatureNeededForSH", 101.0)],
            "ValueError",
            "Delta temperature is 101.0 °C in timestep 7.This is way too high. ",
        ),
        refusal_case(
            &[("WaterInputTemperatureDhw", 40.0), ("SupplyTemperatureSetForDHWInCelsius", 200.0)],
            "ValueError",
            "Thermal load for DHW 7780.752200000001W is equal or higher than maximal connected load 7780.752200000001. ",
        ),
    ];
    let mut no_load = example_json();
    no_load["config"]["connected_load_in_w"] = json!(0.0);
    cases.push(RefusalCase {
        handover: parse(&no_load),
        overrides: vec![],
        class_name: "ValueError",
        message: "Thermal load for DHW 0.0W is equal or higher than maximal connected load 0.0. ".into(),
    });
    let attribute_error =
        "'DistrictHeating' object has no attribute 'supply_temperature_set_for_dhw_in_celsius_channel'";
    for overrides in [vec![("HeatingMode", 2.0)], vec![]] {
        cases.push(RefusalCase {
            handover: parse(&no_hot_water_json()),
            overrides,
            class_name: "AttributeError",
            message: attribute_error.into(),
        });
    }
    for case in cases {
        let error = refusal_of(&case.handover, 7, &case.overrides);
        assert_eq!(error.class_name, case.class_name, "{:?}: {error}", case.overrides);
        assert_eq!(error.message, case.message, "{:?}", case.overrides);
    }
}

/// A NaN lift fails both comparisons of `DistrictHeating._check_delta_temperature` and passes, as Python's does.
/// A hot-water mode then only compares the lift with 0, so the circuit runs as usual; a space-heating mode carries
/// the NaN into that circuit's power and supply.
#[test]
fn a_nan_lift_passes_the_check_and_carries_as_python_does() {
    assert!(check_delta_temperature(f64::NAN, 7).is_ok());
    let handover = parse(&example_json());
    let ordinary = outputs_of(&handover, 7, &[("HeatingMode", 2.0)]).expect("a hot-water step");
    let nan_lift = outputs_of(&handover, 7, &[("HeatingMode", 2.0), ("DeltaTemperatureNeededForDHW", f64::NAN)])
        .expect("a NaN lift passes the check");
    assert_eq!(ordinary.values(), nan_lift.values());
    let nan_space_heating =
        outputs_of(&handover, 7, &[("HeatingMode", 1.0), ("DeltaTemperatureNeededForSH", f64::NAN)])
            .expect("a NaN lift passes the check");
    assert!(value_of(&handover, &nan_space_heating, "WaterOutputShTemperature").is_nan());
    assert!(value_of(&handover, &nan_space_heating, "ThermalOutputShPower").is_nan());
    assert_eq!(value_of(&handover, &nan_space_heating, "WaterOutputShMassFlowRate"), 0.2);
}

/// The substation keeps no state between steps: save and restore do nothing, the debug snapshot is empty and a
/// state value handed to it is ignored. Two identical passes give identical outputs.
#[test]
fn the_substation_keeps_no_state() {
    let handover = parse(&example_json());
    let mut twin = DistrictHeatingTwin::from_handover(&handover).expect("builds");
    assert!(twin.get_state().is_empty());
    twin.set_state("state.some_path", &StateValue::Float(1.0)).expect("no state to set");
    let mut first = Outputs::new(handover.output_names.len());
    twin.save_state();
    twin.restore_state();
    twin.simulate(Step { timestep: 0, force_convergence: false }, &inputs_of(&handover, &[]), &mut first)
        .expect("a step");
    let mut second = Outputs::new(handover.output_names.len());
    twin.restore_state();
    twin.simulate(Step { timestep: 1, force_convergence: false }, &inputs_of(&handover, &[]), &mut second)
        .expect("a step");
    assert_eq!(first.values(), second.values());
}
