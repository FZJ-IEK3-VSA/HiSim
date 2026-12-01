//! Unit tests of the laws the district-heating substation implements: the heat its circuits' water carries, the
//! branches Python's edges take, every refusal with Python's class and message, and the absence of state.
//!
//! Whether the twin gives Python's bits is the harness's question: `tests/rust_twins/test_district_heating.py` steps
//! the same cases against Python and the twin live, and replays recorded traces. No test here holds a number printed
//! by Python. Every expected value follows from a law written out in the test, from round inputs; the fixed external
//! values are the constants Python's code states, each with its source on its line.
//!
//! `tests/handover_example.json` is a recorded whole-component hand-over. Tests change its configuration, parameters
//! and port lists with `serde_json::Value`, as the harness changes a case's inputs, and write a round connected load
//! into it before checking a whole step.

use hisim_component::{Component, Handover, Outputs, Refusal, StateValue, Step};
use serde_json::{json, Value};

use crate::generic_district_heating::{
    calculate_space_heating_outputs, check_delta_temperature, hot_water_circuit, DistrictHeatingConfig,
    DistrictHeatingConstruction, DistrictHeatingTwin, HotWaterCircuitRequest, SpaceHeatingRequest,
    DHW_PUMP_DESIGN_LIFT_IN_KELVIN, MAXIMAL_PLAUSIBLE_LIFT_IN_KELVIN,
};
use crate::pumps::FixedLiftPump;

/// Water's specific heat, in J/(kg K).
const WATER_C: f64 = 4180.0; // source: hisim/hydronics.py, Water.SPECIFIC_HEAT_J_PER_KG_K
/// Joules in one watt hour.
const JOULES_PER_WH: f64 = 3600.0; // source: hisim/hydronics.py, UnitConversion.JOULES_PER_WATT_HOUR
/// `DistrictHeating.DHW_PUMP_DESIGN_LIFT_IN_KELVIN`, in K.
const DESIGN_LIFT_IN_KELVIN: f64 = 100.0; // source: hisim/components/generic_district_heating.py, DHW_PUMP_DESIGN_LIFT_IN_KELVIN
/// `DistrictHeating.MAXIMAL_PLAUSIBLE_LIFT_IN_KELVIN`, in K.
const MAXIMAL_LIFT_IN_KELVIN: f64 = 100.0; // source: hisim/components/generic_district_heating.py, MAXIMAL_PLAUSIBLE_LIFT_IN_KELVIN
/// The example hand-over's step length, in s, from the run's simulation parameters.
const STEP_SECONDS: i64 = 900; // source: tests/handover_example.json, simulation_parameters.seconds_per_timestep
/// An ordinary step's space-heating flow, in kg/s, and the lift the controller asks for, in K.
const SH_FLOW: f64 = 0.2;
const SH_LIFT: f64 = 10.0;
/// An ordinary step's two returns and the hot-water set temperature, in °C.
const SH_RETURN_C: f64 = 35.0;
const DHW_RETURN_C: f64 = 45.0;
const DHW_LIFT: f64 = 20.0;
const DHW_SET_C: f64 = DHW_RETURN_C + DHW_LIFT;
/// The round connected load the whole-step tests write into the hand-over, in W: `m c dT` of the ordinary step.
const CONNECTED_LOAD_IN_W: f64 = SH_FLOW * WATER_C * SH_LIFT;
/// The substation without hot-water preparation is a 7 kW connection.
const NO_TANK_LOAD_IN_W: f64 = 7000.0;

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

/// The example with a round connected load, in W, so a whole step's heat can be worked out from the flow's law.
fn with_connected_load(load_in_w: f64) -> Value {
    let mut value = example_json();
    value["config"]["connected_load_in_w"] = json!(load_in_w);
    value
}

/// The example's shape with hot-water preparation off: the three hot-water inputs are not declared and the load is
/// the 7 kW space-heating-only connection `tests/rust_twins/test_district_heating.py` builds one with.
fn no_hot_water_json() -> Value {
    let mut value = with_connected_load(NO_TANK_LOAD_IN_W);
    value["config"]["with_domestic_hot_water_preparation"] = json!(false);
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
        ("DeltaTemperatureNeededForDHW", DHW_LIFT),
        ("DeltaTemperatureNeededForSH", SH_LIFT),
        ("WaterInputTemperatureSh", SH_RETURN_C),
        ("WaterInputMassFlowRateFromHeatDistributionSystem", SH_FLOW),
        ("SupplyTemperatureSetForDHWInCelsius", DHW_SET_C),
        ("WaterInputTemperatureDhw", DHW_RETURN_C),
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

/// A value worked out from a law: exact where the law's arithmetic is exact, a last-bit tolerance where it divides.
/// A NaN agrees only with a NaN.
fn assert_near(got: f64, expected: f64, what: &str) {
    if expected.is_nan() || got.is_nan() {
        assert!(got.is_nan() && expected.is_nan(), "{what}: {got:?} against {expected:?}");
    } else {
        assert!((got - expected).abs() <= 1e-9 * expected.abs().max(1.0), "{what}: {got:?} against {expected:?}");
    }
}

/// Two floats agree bit for bit, or both are NaN: for a property of Python's order of operations.
fn assert_same_bits(got: f64, expected: f64, what: &str) {
    if expected.is_nan() || got.is_nan() {
        assert!(got.is_nan() && expected.is_nan(), "{what}: {got:?} against {expected:?}");
    } else {
        assert_eq!(got.to_bits(), expected.to_bits(), "{what}: {got:?} against {expected:?}");
    }
}

/// The pump the constructor builds: the design lift, no smallest flow and no largest flow.
fn pump() -> FixedLiftPump {
    FixedLiftPump::new(DESIGN_LIFT_IN_KELVIN, 0.0, f64::INFINITY).expect("the design lift, without bounds")
}

/// A hot-water circuit's request with the ordinary round inputs, one field overridden.
fn hot_water_request(return_c: f64, lift: f64, set_c: f64, load_in_w: f64) -> HotWaterCircuitRequest {
    HotWaterCircuitRequest {
        return_temperature_in_celsius: return_c,
        lift_in_kelvin: lift,
        supply_temperature_set_in_celsius: set_c,
        connected_load_in_watt: load_in_w,
        pump: pump(),
    }
}

/// A constructor that defaulted the connected load, read the top-level step length, or bound the hot-water ports
/// without a tank would heat the wrong amount of water for the run.
#[test]
fn the_constructor_takes_the_load_step_length_and_ports_from_the_handover() {
    let handover = parse(&with_connected_load(CONNECTED_LOAD_IN_W));
    let config = DistrictHeatingConfig::from_fields(&handover.config).expect("a resolved configuration");
    let construction = DistrictHeatingConstruction::from_config(
        config.clone(),
        handover.parameters().expect("parameters"),
        &handover.component_name,
    )
    .expect("a valid configuration");
    assert_eq!(construction.config, config);
    assert_eq!(config.connected_load_in_w, CONNECTED_LOAD_IN_W);
    assert_eq!(construction.hot_water_pump, pump());
    assert_eq!(DHW_PUMP_DESIGN_LIFT_IN_KELVIN, DESIGN_LIFT_IN_KELVIN);
    assert_eq!(construction.hot_water_pump.target_lift_in_kelvin, DESIGN_LIFT_IN_KELVIN);
    assert_eq!(construction.hot_water_pump.minimal_mass_flow_in_kg_per_second, 0.0);
    assert_eq!(construction.hot_water_pump.maximal_mass_flow_in_kg_per_second, f64::INFINITY);
    assert_eq!(construction.seconds_per_timestep, STEP_SECONDS);
    let twin = DistrictHeatingTwin::from_handover(&handover).expect("builds");
    assert!(twin.hot_water_inputs.is_some());
    assert_eq!(twin.config, config);
    assert_eq!(twin.seconds_per_timestep, STEP_SECONDS);
    let without = parse(&no_hot_water_json());
    assert!(DistrictHeatingTwin::from_handover(&without).expect("builds").hot_water_inputs.is_none());

    // Only the run's parameters give the step length: the hand-over's top-level field is for a twin of the step.
    let mut top_level = with_connected_load(CONNECTED_LOAD_IN_W);
    top_level["seconds_per_timestep"] = json!(60);
    assert_eq!(
        DistrictHeatingTwin::from_handover(&parse(&top_level)).expect("builds").seconds_per_timestep,
        STEP_SECONDS
    );
    let mut parameters = with_connected_load(CONNECTED_LOAD_IN_W);
    parameters["simulation_parameters"]["seconds_per_timestep"] = json!(60);
    assert_eq!(DistrictHeatingTwin::from_handover(&parse(&parameters)).expect("builds").seconds_per_timestep, 60);
}

/// A whole component needs the run's parameters: a hand-over written for a twin of the step must be refused, not
/// built with a default step length that would book the wrong energy.
#[test]
fn a_handover_without_simulation_parameters_is_refused() {
    let mut value = with_connected_load(CONNECTED_LOAD_IN_W);
    value.as_object_mut().expect("a hand-over object").remove("simulation_parameters");
    let error = DistrictHeatingTwin::from_handover(&parse(&value)).expect_err("no parameters");
    assert_eq!(error.class_name, "ValueError");
    assert!(error.message.contains("simulation_parameters"), "{error}");
    assert!(error.message.contains("DistrictHeating"), "{error}");
}

/// A hot-water circuit that pumped a different flow, ignored the controller's set temperature, let the supply fall
/// below the return, or booked heat the water does not carry would break the network's heat balance.
#[test]
fn the_hot_water_circuit_delivers_what_its_throttled_flow_carries() {
    // A 8360 W connection over the 100 K design lift pumps 8360 / (4180 * 100) = 0.02 kg/s.
    let flow = CONNECTED_LOAD_IN_W / (WATER_C * DESIGN_LIFT_IN_KELVIN);
    assert_eq!(flow, 0.02);
    // The pump supplies the return plus 100 K, throttled at the set temperature and never below the return.
    for (set_c, supply_c) in [(60.0, 60.0), (140.0, 140.0), (200.0, 140.0), (30.0, 40.0)] {
        let stream = hot_water_circuit(&hot_water_request(40.0, DHW_LIFT, set_c, CONNECTED_LOAD_IN_W))
            .expect("a circuit with a positive lift");
        assert_eq!(stream.0, flow, "flow at set {set_c}");
        assert_eq!(stream.1, supply_c, "supply at set {set_c}");
        assert_same_bits(stream.2, flow * WATER_C * (supply_c - 40.0), "power at set {set_c}");
    }
    // At the full 100 K lift the delivered heat equals the stated connected load, not a fraction of it.
    let full_load = hot_water_circuit(&hot_water_request(40.0, DHW_LIFT, 200.0, CONNECTED_LOAD_IN_W))
        .expect("an unthrottled circuit");
    assert_eq!(full_load.2, CONNECTED_LOAD_IN_W);
    // A connection of 0 W pumps no water and carries no heat, though its supply is still throttled.
    let no_load = hot_water_circuit(&hot_water_request(40.0, DHW_LIFT, 60.0, 0.0)).expect("a circuit without a load");
    assert_eq!(no_load, (0.0, 60.0, 0.0));
}

/// Python multiplies `m * c * (T_sup - T_ret)` left to right. At 0.02 kg/s and a 20 K lift that product is one ULP
/// above `m * (c * 20)`: a regrouped product would give Python's other bits, which the harness compares live.
#[test]
fn the_hot_water_power_keeps_pythons_operation_order() {
    let stream = hot_water_circuit(&hot_water_request(40.0, DHW_LIFT, 60.0, CONNECTED_LOAD_IN_W))
        .expect("a circuit with a positive lift");
    let flow = CONNECTED_LOAD_IN_W / (WATER_C * DESIGN_LIFT_IN_KELVIN);
    let left_to_right = flow * WATER_C * (60.0 - 40.0);
    let regrouped = flow * (WATER_C * (60.0 - 40.0));
    assert_ne!(left_to_right, regrouped, "the two orders must give different bits for this test to say anything");
    assert_same_bits(stream.2, left_to_right, "hot-water power");
}

/// Python's `lift <= 0` decides whether the hot-water circuit runs: 0, -0.0 and a negative lift idle it at the
/// return, while a subnormal or NaN lift fails the comparison and takes the running branch, whose heat comes from
/// the pump and the throttle, not from the lift. A NaN guard, a strict `lift < 0` or a zero lift treated as a
/// request would put one of these lifts on the wrong branch and change the heat the network bills.
#[test]
fn the_hot_water_lifts_edge_branches() {
    for lift in [0.0, -0.0, -1.0] {
        let idle =
            hot_water_circuit(&hot_water_request(40.0, lift, 60.0, CONNECTED_LOAD_IN_W)).expect("an idle circuit");
        assert_eq!(idle, (0.0, 40.0, 0.0), "lift {lift}");
    }
    let subnormal = f64::from_bits(1);
    assert!(subnormal > 0.0 && subnormal < f64::MIN_POSITIVE, "the test needs a subnormal lift");
    for lift in [subnormal, f64::NAN] {
        let running =
            hot_water_circuit(&hot_water_request(40.0, lift, 60.0, CONNECTED_LOAD_IN_W)).expect("the running branch");
        assert_eq!(running.0, 0.02, "lift {lift}");
        assert_eq!(running.1, 60.0, "lift {lift}");
        assert_eq!(running.2, 0.02 * WATER_C * (60.0 - 40.0), "lift {lift}");
    }
}

/// The space-heating circuit delivers `m c dT` and books `power * seconds / 3600` Wh; a zero lift gives zero power
/// and leaves the supply at the return. A circuit that misread the flow or changed the energy's division order would
/// book the wrong heat.
#[test]
fn the_space_heating_circuit_delivers_m_c_dt_and_its_step_energy() {
    let request = SpaceHeatingRequest {
        water_mass_flow_rate_in_kg_per_s: 0.5,
        delta_temperature_needed_in_celsius: 10.0,
        water_input_temperature_deg_c: 40.0,
        available_load_in_w: 100_000.0,
    };
    let circuit = calculate_space_heating_outputs(&request, STEP_SECONDS).expect("a circuit");
    // 0.5 kg/s cooled by 10 K carries 0.5 * 4180 * 10 = 20 900 W, i.e. 20 900 * 900 / 3600 = 5225 Wh.
    let power = 0.5 * WATER_C * 10.0;
    assert_eq!(power, 20_900.0);
    assert_eq!(circuit.thermal_power_in_watt, power);
    assert_eq!(circuit.thermal_energy_in_watt_hour, power * STEP_SECONDS as f64 / JOULES_PER_WH);
    assert_eq!(circuit.thermal_energy_in_watt_hour, 5225.0);
    assert_eq!(circuit.supply_temperature_in_celsius, 40.0 + 10.0);
    assert_eq!(circuit.mass_flow_in_kg_per_second, 0.5);

    let zero = calculate_space_heating_outputs(
        &SpaceHeatingRequest { delta_temperature_needed_in_celsius: 0.0, ..request },
        STEP_SECONDS,
    )
    .expect("a circuit without a demand");
    assert_eq!(zero.thermal_power_in_watt, 0.0);
    assert_eq!(zero.thermal_energy_in_watt_hour, 0.0);
    assert_eq!(zero.supply_temperature_in_celsius, 40.0);
}

/// A demand above what the connection carries is clamped to it, and the supply is the return plus the lift the load
/// carries at the distribution system's flow, never the lift the controller asked for. An infinite flow asks for an
/// infinite demand and is clamped too, with an achieved lift of 0 K; a value at full load equals the full-load value.
/// A step that kept the asked lift after clamping, or let an infinite demand through, would overdraw the connection.
#[test]
fn a_demand_above_the_available_load_is_clamped_to_it() {
    let demand = SH_FLOW * WATER_C * SH_LIFT; // 8360 W
    for available in [5000.0, demand] {
        let circuit = calculate_space_heating_outputs(
            &SpaceHeatingRequest {
                water_mass_flow_rate_in_kg_per_s: SH_FLOW,
                delta_temperature_needed_in_celsius: SH_LIFT,
                water_input_temperature_deg_c: SH_RETURN_C,
                available_load_in_w: available,
            },
            STEP_SECONDS,
        )
        .expect("a circuit");
        assert_eq!(circuit.thermal_power_in_watt, available, "clamped at {available} W");
        assert_eq!(circuit.thermal_energy_in_watt_hour, available * STEP_SECONDS as f64 / JOULES_PER_WH);
        assert_near(
            circuit.supply_temperature_in_celsius,
            SH_RETURN_C + available / (SH_FLOW * WATER_C),
            "achieved supply",
        );
        assert!(circuit.supply_temperature_in_celsius >= SH_RETURN_C);
        assert!(circuit.supply_temperature_in_celsius <= SH_RETURN_C + SH_LIFT);
    }
    let infinite = calculate_space_heating_outputs(
        &SpaceHeatingRequest {
            water_mass_flow_rate_in_kg_per_s: f64::INFINITY,
            delta_temperature_needed_in_celsius: SH_LIFT,
            water_input_temperature_deg_c: SH_RETURN_C,
            available_load_in_w: 5000.0,
        },
        STEP_SECONDS,
    )
    .expect("an infinite demand is clamped");
    assert_eq!(infinite.thermal_power_in_watt, 5000.0);
    assert_eq!(infinite.supply_temperature_in_celsius, SH_RETURN_C + 0.0);
    assert_eq!(infinite.mass_flow_in_kg_per_second, f64::INFINITY);
}

/// Python writes `m * c * dT` and `power * seconds / 3600` left to right. With 0.01 kg/s and a 5 K lift the
/// regrouped product is one ULP below Python's; with a 1 K lift and a 900 s step the divide-first energy is one ULP
/// below Python's. A reordered expression would give the other bits, which the harness compares live.
#[test]
fn the_space_heating_circuit_keeps_pythons_operation_order() {
    let product = calculate_space_heating_outputs(
        &SpaceHeatingRequest {
            water_mass_flow_rate_in_kg_per_s: 0.01,
            delta_temperature_needed_in_celsius: 5.0,
            water_input_temperature_deg_c: 40.0,
            available_load_in_w: 1000.0,
        },
        STEP_SECONDS,
    )
    .expect("a circuit");
    let left_to_right = 0.01 * WATER_C * 5.0;
    let regrouped = 0.01 * (WATER_C * 5.0);
    assert_ne!(left_to_right, regrouped, "the two orders must give different bits");
    assert_same_bits(product.thermal_power_in_watt, left_to_right, "space-heating power");

    let quotient = calculate_space_heating_outputs(
        &SpaceHeatingRequest {
            water_mass_flow_rate_in_kg_per_s: 0.01,
            delta_temperature_needed_in_celsius: 1.0,
            water_input_temperature_deg_c: 40.0,
            available_load_in_w: 1000.0,
        },
        STEP_SECONDS,
    )
    .expect("a circuit");
    let power = 0.01 * WATER_C * 1.0;
    let energy = power * STEP_SECONDS as f64 / JOULES_PER_WH;
    let divide_first = power / JOULES_PER_WH * STEP_SECONDS as f64;
    assert_ne!(energy, divide_first, "the two orders must give different bits");
    assert_same_bits(quotient.thermal_energy_in_watt_hour, energy, "space-heating energy");
}

/// A NaN flow is a demand Python cannot compare: `NaN > load` is false, so the circuit keeps the lift it was asked
/// for in its supply but carries a NaN heat and energy. A step that refused the NaN or quietly zeroed it would take
/// another branch than Python.
#[test]
fn a_nan_space_heating_flow_carries_nan_power_without_clamping() {
    let circuit = calculate_space_heating_outputs(
        &SpaceHeatingRequest {
            water_mass_flow_rate_in_kg_per_s: f64::NAN,
            delta_temperature_needed_in_celsius: SH_LIFT,
            water_input_temperature_deg_c: SH_RETURN_C,
            available_load_in_w: 5000.0,
        },
        STEP_SECONDS,
    )
    .expect("a NaN flow is not refused");
    assert!(circuit.thermal_power_in_watt.is_nan());
    assert!(circuit.thermal_energy_in_watt_hour.is_nan());
    assert_eq!(circuit.supply_temperature_in_celsius, SH_RETURN_C + SH_LIFT);
    assert!(circuit.mass_flow_in_kg_per_second.is_nan());
}

/// Python's float division raises `ZeroDivisionError` where Rust's `/` would give an infinity: with no flow and a
/// negative available load the clamp branch divides by `m c == 0`. A step that used Rust's division would publish a
/// NaN instead of refusing with Python's class and message.
#[test]
fn a_zero_flow_clamp_refuses_the_float_division() {
    let handover = parse(&with_connected_load(-100.0));
    let error =
        refusal_of(&handover, 7, &[("HeatingMode", 1.0), ("WaterInputMassFlowRateFromHeatDistributionSystem", 0.0)]);
    assert_eq!(error.class_name, "ZeroDivisionError");
    assert_eq!(error.message, "float division by zero");
}

/// In a parallel step hot water takes its heat first: space heating gets the connected load the hot water leaves,
/// and the network bills both circuits' step energies. A step that served space heating first would overdraw the
/// connection; one that forgot the step length would bill watts as watt hours.
#[test]
fn a_parallel_step_gives_hot_water_priority_and_books_both_circuits() {
    let handover = parse(&with_connected_load(CONNECTED_LOAD_IN_W));
    let outputs = outputs_of(&handover, 0, &[]).expect("a parallel step");
    // Hot water: 0.02 kg/s at 65 °C from a 45 °C return, throttled at the controller's set temperature.
    let hot_water_flow = CONNECTED_LOAD_IN_W / (WATER_C * DESIGN_LIFT_IN_KELVIN);
    let hot_water_power = hot_water_flow * WATER_C * (DHW_SET_C - DHW_RETURN_C);
    let available = CONNECTED_LOAD_IN_W - hot_water_power;
    assert!(SH_FLOW * WATER_C * SH_LIFT > available, "the test is about a clamped space-heating demand");
    assert_eq!(value_of(&handover, &outputs, "WaterOutputDhwMassFlowRate"), hot_water_flow);
    assert_eq!(value_of(&handover, &outputs, "WaterOutputDhwTemperature"), DHW_SET_C);
    assert_eq!(value_of(&handover, &outputs, "ThermalOutputDhwPower"), hot_water_power);
    let hot_water_energy = hot_water_power * STEP_SECONDS as f64 / JOULES_PER_WH;
    assert_eq!(value_of(&handover, &outputs, "ThermalOutputDhwEnergy"), hot_water_energy);
    assert_eq!(value_of(&handover, &outputs, "WaterOutputShMassFlowRate"), SH_FLOW);
    assert_eq!(value_of(&handover, &outputs, "ThermalOutputShPower"), available);
    let space_heating_energy = available * STEP_SECONDS as f64 / JOULES_PER_WH;
    assert_eq!(value_of(&handover, &outputs, "ThermalOutputShEnergy"), space_heating_energy);
    assert_near(
        value_of(&handover, &outputs, "WaterOutputShTemperature"),
        SH_RETURN_C + available / (SH_FLOW * WATER_C),
        "clamped space-heating supply",
    );
    assert_eq!(value_of(&handover, &outputs, "DistrictHeatDrawn"), hot_water_energy + space_heating_energy);
}

/// A hot-water-only step runs just that circuit: space heating publishes no flow, no heat and its return as its
/// supply, while the network bills only the hot water's step energy. A step that also lifted the distribution
/// system's flow, or forgot to publish an idle circuit, would bill heat the house never asked for.
#[test]
fn a_hot_water_only_step_idles_the_space_heating_circuit() {
    let handover = parse(&with_connected_load(CONNECTED_LOAD_IN_W));
    let outputs = outputs_of(&handover, 0, &[("HeatingMode", 2.0)]).expect("a hot-water step");
    let flow = CONNECTED_LOAD_IN_W / (WATER_C * DESIGN_LIFT_IN_KELVIN); // 0.02 kg/s
    let power = flow * WATER_C * (DHW_SET_C - DHW_RETURN_C); // 0.02 * 4180 * 20 K
    let energy = power * STEP_SECONDS as f64 / JOULES_PER_WH;
    assert_eq!(value_of(&handover, &outputs, "WaterOutputDhwMassFlowRate"), flow);
    assert_eq!(value_of(&handover, &outputs, "WaterOutputDhwTemperature"), DHW_SET_C);
    assert_eq!(value_of(&handover, &outputs, "ThermalOutputDhwPower"), power);
    assert_eq!(value_of(&handover, &outputs, "ThermalOutputDhwEnergy"), energy);
    for name in ["WaterOutputShMassFlowRate", "ThermalOutputShPower", "ThermalOutputShEnergy"] {
        assert_eq!(value_of(&handover, &outputs, name), 0.0, "{name}");
    }
    assert_eq!(value_of(&handover, &outputs, "WaterOutputShTemperature"), SH_RETURN_C);
    assert_eq!(value_of(&handover, &outputs, "DistrictHeatDrawn"), energy);
}

/// Every step's heat drawn is the sum of its two circuits' step energies, and the cumulative total is the sum of the
/// steps. A stateful substation or one that billed the same step twice would break either equality.
#[test]
fn the_heat_drawn_is_the_sum_of_its_steps() {
    let handover = parse(&with_connected_load(CONNECTED_LOAD_IN_W));
    let mut twin = DistrictHeatingTwin::from_handover(&handover).expect("builds");
    let mut drawn_by_step = Vec::new();
    let mut total = 0.0;
    for (timestep, mode) in [3.0, 2.0, 1.0, 0.0].into_iter().enumerate() {
        let mut outputs = Outputs::new(handover.output_names.len());
        twin.simulate(
            Step { timestep: timestep as i64, force_convergence: false },
            &inputs_of(&handover, &[("HeatingMode", mode)]),
            &mut outputs,
        )
        .expect("a step");
        for (energy, power) in
            [("ThermalOutputDhwEnergy", "ThermalOutputDhwPower"), ("ThermalOutputShEnergy", "ThermalOutputShPower")]
        {
            assert_eq!(
                value_of(&handover, &outputs, energy),
                value_of(&handover, &outputs, power) * STEP_SECONDS as f64 / JOULES_PER_WH,
                "{energy} in step {timestep}"
            );
        }
        let drawn = value_of(&handover, &outputs, "DistrictHeatDrawn");
        assert_eq!(
            drawn,
            value_of(&handover, &outputs, "ThermalOutputDhwEnergy")
                + value_of(&handover, &outputs, "ThermalOutputShEnergy"),
            "step {timestep}"
        );
        drawn_by_step.push(drawn);
        total += drawn;
    }
    assert_eq!(total, drawn_by_step.into_iter().sum::<f64>());
}

/// Off publishes both returns with no flow, power, energy or heat drawn; space heating alone runs only that circuit;
/// a substation without a tank publishes Python's 0 °C as its idle hot-water supply. An idle circuit that still
/// heated, or one that published the space-heating return as the hot-water supply, would break the balance.
#[test]
fn the_idle_circuits_publish_their_returns() {
    let handover = parse(&with_connected_load(CONNECTED_LOAD_IN_W));
    let off = outputs_of(&handover, 0, &[("HeatingMode", 0.0)]).expect("off");
    for name in [
        "WaterOutputShMassFlowRate",
        "WaterOutputDhwMassFlowRate",
        "ThermalOutputShPower",
        "ThermalOutputShEnergy",
        "ThermalOutputDhwPower",
        "ThermalOutputDhwEnergy",
        "DistrictHeatDrawn",
    ] {
        assert_eq!(value_of(&handover, &off, name), 0.0, "{name}");
    }
    assert_eq!(value_of(&handover, &off, "WaterOutputDhwTemperature"), DHW_RETURN_C);
    assert_eq!(value_of(&handover, &off, "WaterOutputShTemperature"), SH_RETURN_C);

    let space = outputs_of(&handover, 0, &[("HeatingMode", 1.0)]).expect("space heating");
    assert_eq!(value_of(&handover, &space, "ThermalOutputShPower"), CONNECTED_LOAD_IN_W);
    assert_eq!(
        value_of(&handover, &space, "ThermalOutputShEnergy"),
        CONNECTED_LOAD_IN_W * STEP_SECONDS as f64 / JOULES_PER_WH
    );
    assert_eq!(value_of(&handover, &space, "WaterOutputShTemperature"), SH_RETURN_C + SH_LIFT);
    assert_eq!(value_of(&handover, &space, "WaterOutputDhwTemperature"), DHW_RETURN_C);
    assert_eq!(value_of(&handover, &space, "ThermalOutputDhwPower"), 0.0);

    let without = parse(&no_hot_water_json());
    let only_space = outputs_of(&without, 0, &[("HeatingMode", 1.0)]).expect("space heating without a tank");
    assert_eq!(value_of(&without, &only_space, "WaterOutputDhwTemperature"), 0.0); // source: hisim/components/dual_circuit_system.py, DualCircuitHotWater.RETURN_TEMPERATURE_WITHOUT_TANK_IN_CELSIUS
    assert_eq!(value_of(&without, &only_space, "ThermalOutputShPower"), NO_TANK_LOAD_IN_W);
    assert_near(
        value_of(&without, &only_space, "WaterOutputShTemperature"),
        SH_RETURN_C + NO_TANK_LOAD_IN_W / (SH_FLOW * WATER_C),
        "supply of the 7 kW connection",
    );
    let off_without = outputs_of(&without, 0, &[("HeatingMode", 0.0)]).expect("off without a tank");
    assert_eq!(value_of(&without, &off_without, "WaterOutputDhwTemperature"), 0.0);
}

/// `force_convergence` returns before it reads an input: even an invalid mode leaves every output unset, and the
/// next ordinary step still publishes all nine. A forced pass that read an input or cleared the outputs would break
/// the convergence iteration.
#[test]
fn a_forced_pass_publishes_nothing() {
    let handover = parse(&with_connected_load(CONNECTED_LOAD_IN_W));
    let mut twin = DistrictHeatingTwin::from_handover(&handover).expect("builds");
    let mut outputs = Outputs::new(handover.output_names.len());
    twin.simulate(
        Step { timestep: 0, force_convergence: true },
        &inputs_of(&handover, &[("HeatingMode", 99.0)]),
        &mut outputs,
    )
    .expect("a forced pass reads nothing");
    assert!(outputs.values().iter().all(Option::is_none));
    twin.simulate(Step { timestep: 1, force_convergence: false }, &inputs_of(&handover, &[]), &mut outputs)
        .expect("the next ordinary step");
    assert!(outputs.values().iter().all(Option::is_some));
}

/// Python's two lift checks are `< 0` and `> 100`: a NaN, -0.0 and a subnormal fail both and pass, a lift of exactly
/// 100 passes, and an infinity is refused. Rewriting either as `<=`/`>=`, or using Rust's NaN-free comparisons,
/// would let a broken controller's lift through or refuse a plausible one.
#[test]
fn the_delta_temperature_check_keeps_pythons_strict_comparisons() {
    assert_eq!(MAXIMAL_PLAUSIBLE_LIFT_IN_KELVIN, MAXIMAL_LIFT_IN_KELVIN);
    for lift in [f64::NAN, -0.0, 0.0, f64::from_bits(1), MAXIMAL_LIFT_IN_KELVIN] {
        assert!(check_delta_temperature(lift, 7).is_ok(), "lift {lift}");
    }
    let negative = check_delta_temperature(-1.0, 7).expect_err("a negative lift");
    assert_eq!(negative.class_name, "ValueError");
    assert!(negative.message.contains("should not be negative"), "{negative}");
    let too_high = check_delta_temperature(f64::INFINITY, 7).expect_err("an infinite lift");
    assert_eq!(too_high.class_name, "ValueError");
    assert!(too_high.message.contains("timestep 7"), "{too_high}");
    assert!(too_high.message.contains("way too high"), "{too_high}");
}

/// A NaN lift passes the check and takes the running branch: in a hot-water mode the lift only selects the branch,
/// so the circuit is the ordinary one; in a space-heating mode the NaN is carried into the power and supply. A lift
/// of -0.0 idles the hot-water circuit and gives space heating a signed zero demand, not a refusal. A step that
/// refused a NaN lift, or silently replaced it with zero, would take another branch than Python.
#[test]
fn a_nan_lift_passes_the_check_and_carries_as_python_does() {
    assert!(check_delta_temperature(f64::NAN, 7).is_ok());
    let handover = parse(&with_connected_load(CONNECTED_LOAD_IN_W));
    let ordinary = outputs_of(&handover, 7, &[("HeatingMode", 2.0)]).expect("a hot-water step");
    let nan_lift = outputs_of(&handover, 7, &[("HeatingMode", 2.0), ("DeltaTemperatureNeededForDHW", f64::NAN)])
        .expect("a NaN lift passes the check");
    assert_eq!(ordinary.values(), nan_lift.values());
    let subnormal_lift =
        outputs_of(&handover, 7, &[("HeatingMode", 2.0), ("DeltaTemperatureNeededForDHW", f64::from_bits(1))])
            .expect("a subnormal lift passes the check");
    assert_eq!(ordinary.values(), subnormal_lift.values());
    let signed_zero_lift = outputs_of(&handover, 7, &[("HeatingMode", 2.0), ("DeltaTemperatureNeededForDHW", -0.0)])
        .expect("a signed zero lift passes the check");
    assert_eq!(value_of(&handover, &signed_zero_lift, "ThermalOutputDhwPower"), 0.0);
    assert_eq!(value_of(&handover, &signed_zero_lift, "WaterOutputDhwMassFlowRate"), 0.0);
    assert_eq!(value_of(&handover, &signed_zero_lift, "WaterOutputDhwTemperature"), DHW_RETURN_C);

    let nan_space_heating =
        outputs_of(&handover, 7, &[("HeatingMode", 1.0), ("DeltaTemperatureNeededForSH", f64::NAN)])
            .expect("a NaN lift passes the check");
    assert!(value_of(&handover, &nan_space_heating, "WaterOutputShTemperature").is_nan());
    assert!(value_of(&handover, &nan_space_heating, "ThermalOutputShPower").is_nan());
    assert_eq!(value_of(&handover, &nan_space_heating, "WaterOutputShMassFlowRate"), SH_FLOW);
    let signed_zero_space_heating =
        outputs_of(&handover, 7, &[("HeatingMode", 1.0), ("DeltaTemperatureNeededForSH", -0.0)])
            .expect("a signed zero lift passes the check");
    assert!(value_of(&handover, &signed_zero_space_heating, "ThermalOutputShPower").is_sign_negative());
    assert_eq!(value_of(&handover, &signed_zero_space_heating, "WaterOutputShTemperature"), SH_RETURN_C);
}

/// `DistrictHeating.__init__` refuses a configuration that asks for a space-heating pump, with Python's class, its
/// whole message and the component's runtime name from the hand-over. A twin that swallowed the flag would build a
/// substation with a pump it cannot model.
#[test]
fn a_pumped_space_heating_loop_is_refused_with_pythons_message() {
    const MESSAGE: &str = "DistrictHeating: pumps_space_heating_loop is true, but the district-heating substation \
                           has no space-heating pump: it heats the flow the heat distribution system pumps. Leave it \
                           false and let the heat distribution system pump the loop (pumps_the_distribution_loop)."; // source: hisim/components/generic_district_heating.py, DistrictHeating.__init__
    let mut value = with_connected_load(CONNECTED_LOAD_IN_W);
    value["config"]["pumps_space_heating_loop"] = json!(true);
    let error = DistrictHeatingTwin::from_handover(&parse(&value)).expect_err("a space-heating pump");
    assert_eq!(error.class_name, "ValueError");
    assert_eq!(error.message, MESSAGE);
    value["component_name"] = json!("BuildingA_DistrictHeating");
    let renamed = DistrictHeatingTwin::from_handover(&parse(&value)).expect_err("a space-heating pump");
    assert_eq!(renamed.class_name, "ValueError");
    assert!(renamed.message.starts_with("BuildingA_DistrictHeating:"), "{renamed}");
    assert!(renamed.message.contains("pumps_space_heating_loop"), "{renamed}");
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

/// One refusal case on a hand-over with the round connected load.
fn refusal_case(
    overrides: &[(&'static str, f64)],
    class_name: &'static str,
    message: impl Into<String>,
) -> RefusalCase {
    RefusalCase {
        handover: parse(&with_connected_load(CONNECTED_LOAD_IN_W)),
        overrides: overrides.to_vec(),
        class_name,
        message: message.into(),
    }
}

/// An unknown controller mode, a negative, implausible or infinite lift in either circuit, a hot-water mode on a
/// substation without hot-water preparation and a hot-water load that leaves nothing for space heating: every refusal
/// of the step, with Python's class and the message a caller reads. A twin that swallowed one, or changed a class
/// or the wording a caller matches on, would hide a broken controller or a missing tank input. The messages are
/// Python's wording, and the two loads in them are the round values the test wrote into the hand-over, not recorded
/// outputs.
#[test]
fn every_refusal_of_a_step_has_pythons_class_and_message() {
    const NEGATIVE: &str = "Delta temperature is {} °Cbut it should not be negative because district heating \
                            cannot provide cooling. Please check your district heating controller."; // source: hisim/components/generic_district_heating.py, DistrictHeating._check_delta_temperature
    const TOO_HIGH: &str = "Delta temperature is {} °C in timestep 7.This is way too high. "; // source: hisim/components/generic_district_heating.py, DistrictHeating._check_delta_temperature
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
            TOO_HIGH.replace("{}", "100.000001"),
        ),
        refusal_case(
            &[("HeatingMode", 2.0), ("DeltaTemperatureNeededForDHW", f64::INFINITY)],
            "ValueError",
            TOO_HIGH.replace("{}", "inf"),
        ),
        refusal_case(
            &[("HeatingMode", 1.0), ("DeltaTemperatureNeededForSH", -0.5)],
            "ValueError",
            NEGATIVE.replace("{}", "-0.5"),
        ),
        refusal_case(
            &[("HeatingMode", 1.0), ("DeltaTemperatureNeededForSH", 250.0)],
            "ValueError",
            TOO_HIGH.replace("{}", "250.0"),
        ),
        refusal_case(&[("DeltaTemperatureNeededForSH", 101.0)], "ValueError", TOO_HIGH.replace("{}", "101.0")),
        refusal_case(
            &[("WaterInputTemperatureDhw", 40.0), ("SupplyTemperatureSetForDHWInCelsius", 200.0)],
            "ValueError",
            "Thermal load for DHW 8360.0W is equal or higher than maximal connected load 8360.0. ",
        ),
    ];
    cases.push(RefusalCase {
        handover: parse(&with_connected_load(0.0)),
        overrides: vec![],
        class_name: "ValueError",
        message: "Thermal load for DHW 0.0W is equal or higher than maximal connected load 0.0. ".into(),
    });
    let attribute_error =
        "'DistrictHeating' object has no attribute 'supply_temperature_set_for_dhw_in_celsius_channel'"; // source: hisim/components/generic_district_heating.py, DistrictHeating.hot_water_circuit_of_step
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

/// The substation keeps no state between steps: save and restore do nothing, the debug snapshot stays empty, a state
/// value handed to it is ignored, and two identical passes give identical outputs. A step that started reading a
/// saved state or left one behind would break the mixed-mode replay.
#[test]
fn the_substation_keeps_no_state() {
    let handover = parse(&with_connected_load(CONNECTED_LOAD_IN_W));
    let mut twin = DistrictHeatingTwin::from_handover(&handover).expect("builds");
    assert!(twin.get_state().is_empty());
    twin.set_state("state.some_path", &StateValue::Float(1.0)).expect("no state to set");
    assert!(twin.get_state().is_empty());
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
    assert!(twin.get_state().is_empty());
}
