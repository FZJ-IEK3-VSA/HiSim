//! Unit tests of the whole heat distribution controller: the laws a reader can check from round inputs, and the
//! branches Python's comparisons take at an edge. Agreement with Python's bits is the live component harness's job
//! (`tests/rust_twins/test_heat_distribution_controller.py`); no expected value here is a recorded Python output.
//!
//! The hand-overs are built in `/task/handover_example.json`'s shape: a realized configuration, the run's simulation
//! parameters and the ports as wired, with none of Python's internals. Fixed values Python's code states carry a
//! `// source:` on their line; every other number is a round input or follows from a law worked out in the test.

use std::cell::RefCell;

use hisim_component::loadtypes::{LoadTypes, Units};
use hisim_component::numbers::{py_max, py_min, py_sum};
use hisim_component::{Component, Fields, Handover, Outputs, Refusal, SimulationParameters, StateValue, Step};
use hisim_postprocessing::{
    capital_cost_data, component_kpi_entries, CapexCostDataClass, ComponentKpis, ComponentRun, KpiSource,
    OpexCostDataClass, OutputColumn, Results,
};
use serde_json::{json, Value};

use crate::configuration::PhysicsConfig;
use crate::heat_distribution_system::{
    HeatDistributionController, HeatDistributionControllerInformation, HeatDistributionControllerTwin,
    HeatDistributionValveMode, CLOSED_STATE, COMPONENT_ID_FIELD, COOLING_ENABLED_FIELD, COOLING_STATE,
    HEATING_LOAD_FIELD, HEATING_SEASON_THRESHOLD, HEATING_STATE, HEATING_SYSTEM_FIELD,
};
use crate::heating_curve::{EmitterDesign, HeatDistributionSystemType};
use crate::part_load::{LoweringRatio, PartLoadRule, StartOfStepPartLoadControl, StartOfStepPartLoadRule};
use crate::ports::{
    ACTUAL_PART_LOAD_RATIO as ACTUAL, HEATING_SEASON as SEASON, REQUESTED_PART_LOAD_RATIO as REQUESTED, STATE,
    TEMPERATURE_INDOOR_AIR_AT_START_OF_STEP_IN_CELSIUS as ROOM, THEORETICAL_THERMAL_BUILDING_DEMAND as DEMAND,
    WATER_TEMPERATURE_AT_END_OF_STEP_FROM_WATER_STORAGE_IN_CELSIUS as END,
    WATER_TEMPERATURE_AT_END_OF_STEP_WITHOUT_HEAT_DISTRIBUTION_FROM_WATER_STORAGE_IN_CELSIUS as END_WITHOUT,
};

/// A whole hand-over of the controller: a January week at 900 s behind a buffer.
const HANDOVER: &str = include_str!("../tests/handover_example.json");

/// Water's specific heat capacity, in J/(kg K), as Python's water properties state it.
const WATER_CP: f64 = 4180.0; // source: hisim/hydronics.py, Water.SPECIFIC_HEAT_J_PER_KG_K
/// The three emitters' design supply and return temperatures, in °C, from the hplib heating-system table.
const FLOORHEATING_SUPPLY: f64 = 35.0; // source: hisim/components/heating_curve.py, EmitterDesign.for_type
const FLOORHEATING_RETURN: f64 = 28.0; // source: hisim/components/heating_curve.py, EmitterDesign.for_type
const LOW_TEMPERATURE_RADIATOR_SUPPLY: f64 = 55.0; // source: hisim/components/heating_curve.py, EmitterDesign.for_type
const LOW_TEMPERATURE_RADIATOR_RETURN: f64 = 45.0; // source: hisim/components/heating_curve.py, EmitterDesign.for_type
const RADIATOR_SUPPLY: f64 = 70.0; // source: hisim/components/heating_curve.py, EmitterDesign.for_type
const RADIATOR_RETURN: f64 = 55.0; // source: hisim/components/heating_curve.py, EmitterDesign.for_type
/// The default step length above which a device may run a fraction of a step, in s.
const PART_LOAD_THRESHOLD_IN_SECONDS: f64 = 600.0; // source: hisim/simulationparameters.py, PART_LOAD_ABOVE_SECONDS_DEFAULT
/// The heating-season input above which a heating valve publishes 1.
const SEASON_THRESHOLD: f64 = 0.5; // source: hisim/components/heat_distribution_system.py, HeatDistributionController.decide

/// A round heating point: the store ends at 25 °C without the circuit and 15 °C with it, the room starts at 20 °C.
/// A whole-step circuit therefore has a 10 K fall, of which the 20 °C floor allows 5 K.
const ROOM_START: f64 = 20.0;
const STORE_WITHOUT_CIRCUIT: f64 = 25.0;
const STORE_WITH_CIRCUIT: f64 = 15.0;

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

/// One call's step: a free pass decides, a forced one republishes.
fn pass(timestep: i64, force_convergence: bool) -> Step {
    Step { timestep, force_convergence }
}

/// A heating operating point with the round store temperatures above and the given actual ratio.
fn heating(handover: &Handover, actual_ratio: f64) -> Vec<f64> {
    inputs(
        handover,
        &[
            (DEMAND, 500.0),
            (SEASON, 1.0),
            (ROOM, ROOM_START),
            (END, STORE_WITH_CIRCUIT),
            (END_WITHOUT, STORE_WITHOUT_CIRCUIT),
            (ACTUAL, actual_ratio),
        ],
    )
}

/// The keyword-only arguments of the floor rule, with named temperatures in °C.
fn lowering_request(actual_ratio: f64, end: f64, end_without: f64, floor: f64) -> LoweringRatio {
    LoweringRatio {
        actual_ratio,
        end_temperature_in_celsius: end,
        end_temperature_without_circuit_in_celsius: end_without,
        floor_temperature_in_celsius: floor,
    }
}

/// A step's two published values: `State` and `RequestedPartLoadRatio`.
fn published(handover: &Handover, twin: &mut HeatDistributionControllerTwin, step: Step, point: &[f64]) -> (f64, f64) {
    let mut outputs = Outputs::new(handover.output_names.len());
    twin.simulate(step, point, &mut outputs).expect("a publishable step");
    (output(handover, &outputs, STATE), output(handover, &outputs, REQUESTED))
}

/// A step's refusal, with Python's class and message.
fn refused_step(handover: &Handover, twin: &mut HeatDistributionControllerTwin, step: Step, point: &[f64]) -> Refusal {
    let mut outputs = Outputs::new(handover.output_names.len());
    twin.simulate(step, point, &mut outputs).expect_err("a refused step")
}

/// Assert that a computed float has the bits of the law's expression, including the sign of a zero.
fn assert_law_bits(got: f64, expected: f64, what: &str) {
    assert_eq!(got.to_bits(), expected.to_bits(), "{what}: got {got:?}, the law gives {expected:?}");
}

/// A round configuration whose derived facts follow from the sizing, threshold and port-naming laws.
struct ConstructionCase {
    /// The case's name in an assertion.
    name: &'static str,
    /// The emitter's wire spelling in the configuration.
    heating_system: &'static str,
    /// The emitter that wire spelling decodes to.
    heating_system_type: HeatDistributionSystemType,
    /// The resolved heating load, in W.
    heating_load_in_watt: f64,
    /// The emitter's design supply temperature, in °C.
    design_supply: f64,
    /// The emitter's design return temperature, in °C.
    design_return: f64,
    /// Whether a negative demand may open the valve for cooling.
    cooling_enabled: bool,
    /// The run's step length, in s.
    seconds_per_timestep: i64,
    /// The run's part-load threshold, in s.
    part_load_above_seconds: f64,
    /// The component's runtime name, from its configuration identity.
    component_name: &'static str,
}

/// Four round configurations: above, at and below the threshold, and a renamed component with cooling enabled.
const CASES: &[ConstructionCase] = &[
    ConstructionCase {
        name: "floor heating at 900 s",
        heating_system: "FLOORHEATING",
        heating_system_type: HeatDistributionSystemType::Floorheating,
        heating_load_in_watt: 700.0,
        design_supply: FLOORHEATING_SUPPLY,
        design_return: FLOORHEATING_RETURN,
        cooling_enabled: false,
        seconds_per_timestep: 900,
        part_load_above_seconds: PART_LOAD_THRESHOLD_IN_SECONDS,
        component_name: "HeatDistributionController",
    },
    ConstructionCase {
        name: "radiator at 60 s",
        heating_system: "RADIATOR",
        heating_system_type: HeatDistributionSystemType::Radiator,
        heating_load_in_watt: 1400.0,
        design_supply: RADIATOR_SUPPLY,
        design_return: RADIATOR_RETURN,
        cooling_enabled: false,
        seconds_per_timestep: 60,
        part_load_above_seconds: PART_LOAD_THRESHOLD_IN_SECONDS,
        component_name: "HeatDistributionController",
    },
    ConstructionCase {
        name: "low-temperature radiator at the threshold",
        heating_system: "LOW_TEMPERATURE_RADIATOR",
        heating_system_type: HeatDistributionSystemType::LowTemperatureRadiator,
        heating_load_in_watt: 1300.0,
        design_supply: LOW_TEMPERATURE_RADIATOR_SUPPLY,
        design_return: LOW_TEMPERATURE_RADIATOR_RETURN,
        cooling_enabled: false,
        seconds_per_timestep: 600,
        part_load_above_seconds: PART_LOAD_THRESHOLD_IN_SECONDS,
        component_name: "HeatDistributionController",
    },
    ConstructionCase {
        name: "cooling enabled in a second building",
        heating_system: "LOW_TEMPERATURE_RADIATOR",
        heating_system_type: HeatDistributionSystemType::LowTemperatureRadiator,
        heating_load_in_watt: 1300.0,
        design_supply: LOW_TEMPERATURE_RADIATOR_SUPPLY,
        design_return: LOW_TEMPERATURE_RADIATOR_RETURN,
        cooling_enabled: true,
        seconds_per_timestep: 900,
        part_load_above_seconds: PART_LOAD_THRESHOLD_IN_SECONDS,
        component_name: "BuildingA_HeatDistributionController",
    },
];

/// A whole hand-over of one configuration, in the example's shape.
fn derived_value(case: &ConstructionCase) -> Value {
    changed_value(|handover| {
        handover["config"][HEATING_SYSTEM_FIELD] = json!(case.heating_system);
        handover["config"][HEATING_LOAD_FIELD] = json!(case.heating_load_in_watt);
        handover["config"][COOLING_ENABLED_FIELD] = json!(case.cooling_enabled);
        handover["config"][COMPONENT_ID_FIELD]["name"] = json!(case.component_name);
        handover["component_name"] = json!(case.component_name);
        handover["seconds_per_timestep"] = json!(case.seconds_per_timestep);
        handover["simulation_parameters"]["seconds_per_timestep"] = json!(case.seconds_per_timestep);
        handover["simulation_parameters"]["part_load_above_seconds"] = json!(case.part_load_above_seconds);
    })
}

/// Both state references start at Python's closed valve, with the mode a `str` and the state an `int`.
fn assert_initial_state(twin: &HeatDistributionControllerTwin, case: &ConstructionCase) {
    let snapshot = twin.get_state();
    assert_eq!(snapshot.len(), 4, "{} has two references of two fields", case.name);
    for reference in ["state_at_step_start", "state_of_last_free_pass"] {
        assert!(snapshot.contains(&(format!("{reference}.valve_mode"), mode("off"))), "{}", case.name);
        assert!(snapshot.contains(&(format!("{reference}.state"), StateValue::Int(CLOSED_STATE))), "{}", case.name);
    }
}

/// Catches a constructor that decodes the wrong emitter, sizes the flow by another law, reads the part-load switch
/// from anything but the run's strict threshold, names the ratio input after the class instead of the component, or
/// starts in a state other than both references to a closed valve. `P = m c ΔT` gives `m = P / (c ΔT)`.
#[test]
fn the_constructor_derives_its_facts_from_the_configuration_and_the_run() {
    let water = PhysicsConfig::get_properties_for_energy_carrier(LoadTypes::Water).expect("water properties");
    assert_eq!(water.specific_heat_capacity_in_joule_per_kg_per_kelvin, WATER_CP);
    assert_eq!(HEATING_SEASON_THRESHOLD, SEASON_THRESHOLD);
    for case in CASES {
        let value = derived_value(case);
        let twin = twin_from(&value).expect(case.name);
        let controller = &twin.controller;
        assert_eq!(controller.config.heating_system, case.heating_system_type, "{} emitter", case.name);
        assert_eq!(controller.config.heating_system.value(), case.heating_system, "{} wire spelling", case.name);
        assert_eq!(controller.config.heating_load_of_building_in_watt, case.heating_load_in_watt);
        assert_eq!(controller.config.cooling_enabled, case.cooling_enabled, "{} cooling", case.name);
        assert_eq!(controller.information.heat_distribution_system_type, case.heating_system_type);

        let design = EmitterDesign::for_type(case.heating_system_type);
        assert_eq!(design.maximal_supply_temperature_in_celsius, case.design_supply, "{} design", case.name);
        assert_eq!(design.maximal_return_temperature_in_celsius, case.design_return, "{} design", case.name);
        let lift = case.design_supply - case.design_return;
        let divisor = WATER_CP * lift;
        let expected_flow = case.heating_load_in_watt / divisor;
        let got_flow = controller.information.water_mass_flow_rate_in_kg_per_second;
        assert_law_bits(got_flow, expected_flow, &format!("{} mass flow", case.name));
        assert!(
            (got_flow * divisor - case.heating_load_in_watt).abs() <= 1e-9 * case.heating_load_in_watt,
            "{}: m c ΔT must recover the heating load",
            case.name
        );

        let runs_part_load = (case.seconds_per_timestep as f64) > case.part_load_above_seconds;
        assert_eq!(controller.part_load.runs_part_load, runs_part_load, "{} strict threshold", case.name);
        assert_eq!(controller.part_load.runs_fractions(), runs_part_load, "{} wired store", case.name);
        let fullname = format!("{} # {}", case.component_name, ACTUAL);
        assert_eq!(controller.part_load.actual_ratio_input_fullname, fullname, "{} full name", case.name);
        assert_eq!(controller.part_load.actual_ratio_name(), format!("{fullname} (actual ratio)"));
        assert_eq!(twin.simulation_parameters().seconds_per_timestep, case.seconds_per_timestep);
        assert_eq!(twin.simulation_parameters().part_load_above_seconds, case.part_load_above_seconds);
        assert_initial_state(&twin, case);
    }
}

/// Catches a first step whose valve state or ratio ignores the sign of the demand, the strict season threshold or
/// the floor rule. The store allows 5 K of a 10 K fall: at actual ratio 0.5 the line gives 0.5 × 5 / 10 = 0.25,
/// whose projected end is 25 − (0.25 / 0.5) × 10 = 20 °C, exactly the room's floor. At and below the part-load
/// threshold a heating circuit runs the whole step; cooling runs the whole step and never reads the actual ratio.
#[test]
fn a_first_step_publishes_the_valve_and_floor_rule_laws() {
    let allowed = STORE_WITHOUT_CIRCUIT - ROOM_START;
    let fall = STORE_WITHOUT_CIRCUIT - STORE_WITH_CIRCUIT;
    for case in CASES {
        let value = derived_value(case);
        let handover = parse(&value);
        let mut twin = twin_from(&value).expect(case.name);
        let (state, ratio) = published(&handover, &mut twin, pass(0, false), &heating(&handover, 0.5));
        assert_eq!(state, 1.0, "{}: a positive demand in season heats", case.name);
        let whole_step = (case.seconds_per_timestep as f64) <= case.part_load_above_seconds;
        let expected = if whole_step { 1.0 } else { 0.5 * allowed / fall };
        assert_law_bits(ratio, expected, &format!("{} first ratio", case.name));
        if !whole_step {
            assert_eq!(expected, 0.25, "0.5 × 5 K / 10 K");
            assert_eq!(STORE_WITHOUT_CIRCUIT - ratio / 0.5 * fall, ROOM_START, "the store ends at its floor");
        }
    }

    // A season input of exactly 0.5 is not above Python's threshold; a hair above it is.
    let handover = example();
    let mut twin = HeatDistributionControllerTwin::from_handover(&handover).expect("builds");
    let off_season = inputs(
        &handover,
        &[
            (DEMAND, 500.0),
            (SEASON, SEASON_THRESHOLD),
            (ROOM, ROOM_START),
            (END, STORE_WITH_CIRCUIT),
            (END_WITHOUT, STORE_WITHOUT_CIRCUIT),
            (ACTUAL, 0.5),
        ],
    );
    assert_eq!(published(&handover, &mut twin, pass(0, false), &off_season), (0.0, 0.0));
    let in_season = inputs(
        &handover,
        &[
            (DEMAND, 500.0),
            (SEASON, SEASON_THRESHOLD + 0.0000001),
            (ROOM, ROOM_START),
            (END, STORE_WITH_CIRCUIT),
            (END_WITHOUT, STORE_WITHOUT_CIRCUIT),
            (ACTUAL, 0.5),
        ],
    );
    assert_eq!(published(&handover, &mut twin, pass(1, false), &in_season).0, 1.0);

    // A negative demand with cooling enabled publishes -1 and 1, even with an actual ratio the rule would refuse.
    let value = changed_value(|handover| handover["config"][COOLING_ENABLED_FIELD] = json!(true));
    let handover = parse(&value);
    let mut twin = twin_from(&value).expect("cooling enabled");
    let cooling = inputs(
        &handover,
        &[
            (DEMAND, -500.0),
            (SEASON, 1.0),
            (ROOM, ROOM_START),
            (END, STORE_WITH_CIRCUIT),
            (END_WITHOUT, STORE_WITHOUT_CIRCUIT),
            (ACTUAL, 1.5),
        ],
    );
    assert_eq!(published(&handover, &mut twin, pass(0, false), &cooling), (-1.0, 1.0));
}

/// Catches a sizing fact that divides by `c_p` and `ΔT` one after the other instead of forming Python's one
/// divisor first, or one that is not linear in the load. For 700 W at a 7 K design lift the two orders differ in
/// the last bit; a load of `c_p × ΔT` needs 1 kg/s, twice that 2 kg/s, and zero load needs no flow.
#[test]
fn water_mass_flow_forms_the_divisor_before_dividing_and_scales_with_load() {
    let design = EmitterDesign::for_type(HeatDistributionSystemType::Floorheating);
    assert_eq!(design.maximal_supply_temperature_in_celsius, FLOORHEATING_SUPPLY);
    assert_eq!(design.maximal_return_temperature_in_celsius, FLOORHEATING_RETURN);
    let lift = FLOORHEATING_SUPPLY - FLOORHEATING_RETURN;
    let divisor = WATER_CP * lift;
    let load = 700.0;
    let divisor_first = load / divisor;
    let divide_twice = load / WATER_CP / lift;
    assert_ne!(divisor_first.to_bits(), divide_twice.to_bits(), "this round load separates the two orders");

    let flow = |watts| HeatDistributionControllerInformation::water_mass_flow_rate_for(watts, &design).expect("a lift");
    assert_law_bits(flow(load), divisor_first, "Python forms c_p × ΔT before dividing");
    assert_ne!(flow(load).to_bits(), divide_twice.to_bits());
    assert_eq!(flow(0.0), 0.0);
    assert_eq!(flow(divisor), 1.0);
    assert_eq!(flow(2.0 * divisor), 2.0);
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

/// Catches an interface built without Python's parameters or declared ports, an emitter spelling Python's enum
/// does not accept, or a zero design lift that Rust's division would turn into an infinity instead of Python's
/// `ZeroDivisionError`.
#[test]
fn the_interface_and_the_components_own_refusal_keep_pythons_exception_class() {
    assert_refusal(
        |handover| {
            handover.as_object_mut().expect("hand-over").remove("simulation_parameters");
        },
        "ValueError",
        "no simulation_parameters",
    );
    assert_refusal(
        |handover| handover["connected_inputs"] = json!([true, true, true, true, true]),
        "ValueError",
        "connected",
    );
    assert_refusal(|handover| handover["input_names"][5] = json!("NoSuchRatio"), "ValueError", ACTUAL);
    assert_refusal(|handover| handover["output_names"][1] = json!("NoSuchState"), "ValueError", STATE);
    assert_refusal(
        |handover| handover["config"][HEATING_SYSTEM_FIELD] = json!("NO_SUCH_EMITTER"),
        "ValueError",
        "names no member of HeatDistributionSystemType",
    );

    let mut flat = EmitterDesign::for_type(HeatDistributionSystemType::Floorheating);
    flat.maximal_return_temperature_in_celsius = flat.maximal_supply_temperature_in_celsius;
    let refusal =
        HeatDistributionControllerInformation::water_mass_flow_rate_for(7000.0, &flat).expect_err("a zero design lift");
    assert_eq!(refusal.class_name, "ZeroDivisionError", "{refusal}");
    let python_message = "float division by zero"; // source: CPython's float division by zero
    assert_eq!(refusal.message, python_message, "{refusal}");
}

/// Catches a NaN heating load that a field reader defaults or refuses: Python's sizing fact divides a NaN by a
/// nonzero divisor and keeps it, so both the configuration and the derived fact must carry a NaN.
#[test]
fn a_null_heating_load_is_a_nan_not_a_default() {
    let value = changed_value(|handover| handover["config"][HEATING_LOAD_FIELD] = json!(null));
    let twin = twin_from(&value).expect("a NaN load is a number");
    assert!(twin.controller.config.heating_load_of_building_in_watt.is_nan());
    assert!(twin.controller.information.water_mass_flow_rate_in_kg_per_second.is_nan());
    let design = EmitterDesign::for_type(HeatDistributionSystemType::Floorheating);
    assert!(HeatDistributionControllerInformation::water_mass_flow_rate_for(f64::NAN, &design)
        .expect("a nonzero lift")
        .is_nan());
}

/// Catches an actual-ratio refusal that loses Python's class, the input's derived full name or Python's repr of the
/// bad value, in a free or a forced pass. A NaN and a value just below zero take the same `not 0 <= r <= 1` branch.
#[test]
fn a_bad_actual_ratio_refuses_with_its_class_and_port_name() {
    let handover = example();
    let mut twin = HeatDistributionControllerTwin::from_handover(&handover).expect("builds");
    let invalid = heating(&handover, 1.5);
    let error = refused_step(&handover, &mut twin, pass(0, false), &invalid);
    assert_eq!(error.class_name, "ValueError");
    assert_eq!(
        error.message,
        "HeatDistributionController # ActualPartLoadRatio (actual ratio): a part-load ratio is a fraction from 0 to 1, not 1.5." // source: hisim/part_load.py, PartLoadRule.validated_ratio
    );

    published(&handover, &mut twin, pass(0, false), &heating(&handover, 0.5));
    let forced = refused_step(&handover, &mut twin, pass(0, true), &invalid);
    assert_eq!(forced.class_name, "ValueError");
    assert_eq!(forced.message, error.message);

    let nan = refused_step(&handover, &mut twin, pass(1, false), &heating(&handover, f64::NAN));
    assert_eq!(nan.class_name, "ValueError");
    assert!(nan.message.ends_with("not nan."), "{nan}");
    let below_zero = PartLoadRule::validated_ratio(-1e-12, "x").expect_err("below zero");
    assert_eq!(below_zero.class_name, "ValueError");
    assert_eq!(
        below_zero.message,
        "x: a part-load ratio is a fraction from 0 to 1, not -1e-12." // source: hisim/part_load.py, PartLoadRule.validated_ratio
    );
}

/// Catches a ratio refusal that uses the class's fixed name rather than the component's runtime name, and a derived
/// full name that loses either the component or the port: Python writes `<component> # <port> (actual ratio)`.
#[test]
fn a_renamed_component_names_the_ratio_refusal_after_itself() {
    let value = changed_value(|handover| {
        handover["component_name"] = json!("BuildingA_HeatDistributionController");
        handover["config"][COMPONENT_ID_FIELD]["name"] = json!("BuildingA_HeatDistributionController");
    });
    let handover = parse(&value);
    let mut twin = twin_from(&value).expect("builds");
    let fullname = format!("BuildingA_HeatDistributionController # {ACTUAL}");
    assert_eq!(twin.controller.part_load.actual_ratio_input_fullname, fullname);
    assert_eq!(twin.controller.part_load.actual_ratio_name(), format!("{fullname} (actual ratio)"));
    let error = refused_step(&handover, &mut twin, pass(0, false), &heating(&handover, 1.5));
    assert_eq!(error.class_name, "ValueError");
    assert_eq!(
        error.message,
        "BuildingA_HeatDistributionController # ActualPartLoadRatio (actual ratio): a part-load ratio is a fraction from 0 to 1, not 1.5." // source: hisim/part_load.py, PartLoadRule.validated_ratio
    );
}

/// Catches a cooling valve restored into a run with cooling disabled that is not refused with Python's whole
/// `ValueError` message, and a cooling-enabled run that fails to publish -1 and its whole-step ratio.
#[test]
fn a_cooling_valve_without_cooling_enabled_refuses() {
    let handover = example();
    let mut twin = HeatDistributionControllerTwin::from_handover(&handover).expect("builds");
    twin.set_state("state_at_step_start.valve_mode", &mode("cooling")).expect("restores the mode");
    twin.set_state("state_at_step_start.state", &StateValue::Int(COOLING_STATE)).expect("restores the state");
    let point = heating(&handover, 0.5);
    let error = refused_step(&handover, &mut twin, pass(0, false), &point);
    assert_eq!(error.class_name, "ValueError");
    assert_eq!(
        error.message,
        "The heat distribution valve is open for cooling, but cooling is not enabled." // source: hisim/components/heat_distribution_system.py, next_valve_mode
    );

    let value = changed_value(|handover| handover["config"][COOLING_ENABLED_FIELD] = json!(true));
    let handover = parse(&value);
    let mut twin = twin_from(&value).expect("builds");
    twin.set_state("state_at_step_start.valve_mode", &mode("cooling")).expect("restores the mode");
    let point = heating(&handover, 0.5);
    assert_eq!(published(&handover, &mut twin, pass(0, false), &point), (-1.0, 1.0));
}

/// Catches a state snapshot that drops one reference or holds a mode or state in the wrong Python kind, and a
/// restore that accepts an unknown mode or a wrong kind without Python's `ValueError` and the path it names.
#[test]
fn the_state_paths_and_kinds_follow_python() {
    let handover = example();
    let mut twin = HeatDistributionControllerTwin::from_handover(&handover).expect("builds");
    assert_initial_state(&twin, &CASES[0]);

    twin.set_state("state_of_last_free_pass.valve_mode", &mode("heating")).expect("sets a mode");
    twin.set_state("state_of_last_free_pass.state", &StateValue::Int(HEATING_STATE)).expect("sets a state");
    let snapshot = twin.get_state();
    assert!(snapshot.contains(&("state_of_last_free_pass.valve_mode".to_string(), mode("heating"))));
    assert!(snapshot.contains(&("state_at_step_start.valve_mode".to_string(), mode("off"))));
    assert!(snapshot.contains(&("state_of_last_free_pass.state".to_string(), StateValue::Int(HEATING_STATE))));
    twin.set_state("no_such_reference.valve_mode", &mode("off")).expect("an unknown path is ignored");
    assert_eq!(twin.get_state().len(), 4);

    let wrong_mode = twin.set_state("state_at_step_start.valve_mode", &mode("warm")).expect_err("an unknown mode");
    assert_eq!(wrong_mode.class_name, "ValueError");
    assert!(wrong_mode.message.contains("should be a HeatDistributionValveMode"), "{wrong_mode}");
    assert!(wrong_mode.message.contains("warm"), "{wrong_mode}");
    let mode_as_int =
        twin.set_state("state_at_step_start.valve_mode", &StateValue::Int(1)).expect_err("a mode is not an int");
    assert_eq!(mode_as_int.class_name, "ValueError");
    assert!(mode_as_int.message.contains("should be a str"), "{mode_as_int}");
    for wrong in [StateValue::Float(0.5), mode("0")] {
        let refusal = twin.set_state("state_at_step_start.state", &wrong).expect_err("a state is an int");
        assert_eq!(refusal.class_name, "ValueError");
        assert!(refusal.message.contains("state_at_step_start.state"), "{refusal}");
        assert!(refusal.message.contains("Int"), "{refusal}");
    }
}

/// Catches a forced pass that decides the valve again, loses the last free pass's whole-step outputs, or commits the
/// wrong state across save/restore. A 60 s run is not above the 600 s threshold, so a heating pass publishes (1, 1).
#[test]
fn a_forced_pass_republishes_the_last_free_decision() {
    let handover = changed_handover(|value| {
        value["seconds_per_timestep"] = json!(60);
        value["simulation_parameters"]["seconds_per_timestep"] = json!(60);
        value["simulation_parameters"]["part_load_above_seconds"] = json!(PART_LOAD_THRESHOLD_IN_SECONDS);
    });
    let mut twin = HeatDistributionControllerTwin::from_handover(&handover).expect("builds");
    assert!(!twin.controller.part_load.runs_part_load);
    let on = heating(&handover, 0.5);
    let off = inputs(&handover, &[(DEMAND, -500.0), (SEASON, 0.0)]);

    twin.save_state();
    twin.restore_state();
    let first = published(&handover, &mut twin, pass(0, false), &on);
    assert_eq!(first, (1.0, 1.0));
    let republished = published(&handover, &mut twin, pass(0, true), &off);
    assert_eq!(republished, first, "a forced pass holds the free pass's decision");

    twin.save_state();
    twin.restore_state();
    assert_eq!(published(&handover, &mut twin, pass(1, true), &off), first, "the committed state is held");
    let snapshot = twin.get_state();
    assert!(snapshot.contains(&("state_at_step_start.valve_mode".to_string(), mode("heating"))));
    assert!(snapshot.contains(&("state_of_last_free_pass.state".to_string(), StateValue::Int(HEATING_STATE))));
}

/// Catches a forced pass that republishes the free pass's ratio instead of recomputing it from its own store
/// temperatures, or that lets a negative demand and the off season change the held valve. At 900 s the free pass's
/// 5 K allowance of a 10 K fall at actual 0.5 asks 0.25; the forced pass's 5 K allowance of a 5 K fall at actual 1
/// asks 1, while the state stays 1.
#[test]
fn a_forced_pass_holds_the_valve_but_recomputes_the_floor_ratio() {
    let handover = example();
    let mut twin = HeatDistributionControllerTwin::from_handover(&handover).expect("builds");
    assert_eq!(published(&handover, &mut twin, pass(0, false), &heating(&handover, 0.5)), (1.0, 0.25));
    let forced_point = inputs(
        &handover,
        &[
            (DEMAND, -500.0),
            (SEASON, 0.0),
            (ROOM, ROOM_START),
            (END, ROOM_START),
            (END_WITHOUT, STORE_WITHOUT_CIRCUIT),
            (ACTUAL, 1.0),
        ],
    );
    assert_eq!(published(&handover, &mut twin, pass(0, true), &forced_point), (1.0, 1.0));
    let snapshot = twin.get_state();
    assert!(snapshot.contains(&("state_at_step_start.valve_mode".to_string(), mode("off"))));
    assert!(snapshot.contains(&("state_of_last_free_pass.valve_mode".to_string(), mode("heating"))));
}

/// Catches a valve that treats a NaN as a zero, an infinity as a finite demand, `-0.0` as a negative demand or a
/// subnormal as zero, and a cooling valve that is not refused when cooling is disabled. It also catches a shut
/// valve publishing a negative zero or reading an actual ratio it must not touch.
#[test]
fn next_valve_mode_takes_each_demand_comparison_branch() {
    let off = HeatDistributionValveMode::OFF;
    let heating = HeatDistributionValveMode::HEATING;
    let cooling = HeatDistributionValveMode::COOLING;
    let subnormal = f64::from_bits(1);
    for demand in [500.0, f64::INFINITY, subnormal] {
        assert_eq!(HeatDistributionController::next_valve_mode(off, demand, false).expect("opens"), heating);
    }
    assert_eq!(HeatDistributionController::next_valve_mode(off, -500.0, false).expect("stays shut"), off);
    assert_eq!(HeatDistributionController::next_valve_mode(off, -500.0, true).expect("opens for cooling"), cooling);
    assert_eq!(HeatDistributionController::next_valve_mode(off, f64::NEG_INFINITY, false).expect("stays shut"), off);
    assert_eq!(HeatDistributionController::next_valve_mode(off, f64::NEG_INFINITY, true).expect("opens"), cooling);
    assert_eq!(HeatDistributionController::next_valve_mode(off, -subnormal, true).expect("opens"), cooling);
    assert_eq!(
        HeatDistributionController::next_valve_mode(heating, f64::INFINITY, false).expect("stays open"),
        heating
    );
    assert_eq!(
        HeatDistributionController::next_valve_mode(cooling, f64::NEG_INFINITY, true).expect("stays open"),
        cooling
    );
    for zero in [0.0, -0.0] {
        assert_eq!(HeatDistributionController::next_valve_mode(off, zero, true).expect("stays shut"), off);
        assert_eq!(HeatDistributionController::next_valve_mode(heating, zero, false).expect("closes"), off);
        assert_eq!(HeatDistributionController::next_valve_mode(cooling, zero, true).expect("closes"), off);
    }
    assert_eq!(HeatDistributionController::next_valve_mode(off, f64::NAN, true).expect("a NaN demand"), off);
    assert_eq!(HeatDistributionController::next_valve_mode(heating, f64::NAN, false).expect("a NaN demand"), heating);
    assert_eq!(HeatDistributionController::next_valve_mode(cooling, f64::NAN, true).expect("a NaN demand"), cooling);
    assert_eq!(HeatDistributionController::next_valve_mode(heating, -500.0, false).expect("stays open"), heating);
    let error = HeatDistributionController::next_valve_mode(cooling, 500.0, false).expect_err("cooling disabled");
    assert_eq!(error.class_name, "ValueError");
    assert_eq!(
        error.message,
        "The heat distribution valve is open for cooling, but cooling is not enabled." // source: hisim/components/heat_distribution_system.py, next_valve_mode
    );

    assert_eq!(HeatDistributionController::valve_state(heating, true), HEATING_STATE);
    assert_eq!(HeatDistributionController::valve_state(heating, false), CLOSED_STATE);
    assert_eq!(HeatDistributionController::valve_state(cooling, true), COOLING_STATE);
    assert_eq!(HeatDistributionController::valve_state(cooling, false), COOLING_STATE);
    assert_eq!(HeatDistributionController::valve_state(off, true), CLOSED_STATE);
    assert_eq!(HeatDistributionController::valve_state(off, false), CLOSED_STATE);

    let value = changed_value(|handover| handover["config"][COOLING_ENABLED_FIELD] = json!(true));
    let handover = parse(&value);
    let mut twin = twin_from(&value).expect("builds");
    let negative_zero = inputs(
        &handover,
        &[
            (DEMAND, -0.0),
            (SEASON, 1.0),
            (ROOM, ROOM_START),
            (END, STORE_WITH_CIRCUIT),
            (END_WITHOUT, STORE_WITHOUT_CIRCUIT),
            (ACTUAL, 1.5),
        ],
    );
    let (state, ratio) = published(&handover, &mut twin, pass(0, false), &negative_zero);
    assert_eq!(state, 0.0);
    assert_law_bits(ratio, 0.0, "a shut valve publishes positive zero");
}

/// Catches a ratio check that treats an infinity as a large in-range number, a NaN as a finite number, or `-0.0`
/// and a subnormal as out of range. Python refuses everything for which `not 0.0 <= r <= 1.0`, with that value's
/// repr in the message, and keeps the bits of every ratio in range.
#[test]
fn ratio_validation_refuses_non_finite_values_and_accepts_signed_zero_and_subnormals() {
    let subnormal = f64::from_bits(1);
    for good in [0.0, -0.0, 1.0, subnormal] {
        let ratio = PartLoadRule::validated_ratio(good, "x").expect("a fraction from 0 to 1");
        assert_eq!(ratio.to_bits(), good.to_bits(), "the check keeps the ratio's bits");
    }
    for (bad, python_repr) in [
        (f64::INFINITY, "inf"),
        (f64::NEG_INFINITY, "-inf"),
        (f64::NAN, "nan"),
        (-1e-12, "-1e-12"),
        (1.0000001, "1.0000001"),
    ] {
        let error = PartLoadRule::validated_ratio(bad, "x").expect_err("outside [0, 1]");
        assert_eq!(error.class_name, "ValueError");
        let expected = format!(
            "x: a part-load ratio is a fraction from 0 to 1, not {python_repr}." // source: hisim/part_load.py, PartLoadRule.validated_ratio
        );
        assert_eq!(error.message, expected);
    }
}

/// Catches a floor rule that applies its cases in the wrong order, loses a clamp or refuses with another class or
/// message. A store without the circuit at 30 °C, with 20 °C after a whole-step circuit and a 25 °C floor, allows
/// 5 K of its 10 K fall: actual 0.5 asks 0.5 × 5 / 10 = 0.25. A line above 1 is capped at 1; a NaN floor makes
/// Python's `max(0.0, nan)` keep 0.0.
#[test]
fn lowering_ratio_applies_its_cases_in_order_and_clamps_the_line() {
    let invalid =
        StartOfStepPartLoadRule::lowering_ratio(&lowering_request(1.2, 20.0, 30.0, 25.0)).expect_err("a ratio above 1");
    assert_eq!(invalid.class_name, "ValueError");
    assert_eq!(
        invalid.message,
        "The start-of-step part-load rule's actual ratio: a part-load ratio is a fraction from 0 to 1, not 1.2." // source: hisim/part_load.py, PartLoadRule.validated_ratio
    );

    // The store is already at or below the floor without the circuit, so the circuit must not run.
    assert_eq!(StartOfStepPartLoadRule::lowering_ratio(&lowering_request(1.0, 20.0, 25.0, 25.0)).expect("no run"), 0.0);
    assert_eq!(StartOfStepPartLoadRule::lowering_ratio(&lowering_request(1.0, 20.0, 25.0, 30.0)).expect("no run"), 0.0);
    // A circuit that ran nothing, or took nothing, asks for the whole step.
    assert_eq!(
        StartOfStepPartLoadRule::lowering_ratio(&lowering_request(0.0, 20.0, 30.0, 25.0)).expect("ran nothing"),
        1.0
    );
    assert_eq!(
        StartOfStepPartLoadRule::lowering_ratio(&lowering_request(0.7, 30.0, 30.0, 25.0)).expect("no fall"),
        1.0
    );
    assert_eq!(StartOfStepPartLoadRule::lowering_ratio(&lowering_request(0.7, 31.0, 30.0, 25.0)).expect("a rise"), 1.0);

    let line = 0.5 * (30.0 - 25.0) / (30.0 - 20.0);
    assert_eq!(line, 0.25, "half a step may use half the allowed 5 K of the 10 K fall");
    let ratio = StartOfStepPartLoadRule::lowering_ratio(&lowering_request(0.5, 20.0, 30.0, 25.0)).expect("a fraction");
    assert_law_bits(ratio, line, "the line from the store's end without the circuit");
    assert_eq!(30.0 - ratio / 0.5 * 10.0, 25.0, "the projected end meets but does not cross the floor");

    // 1.0 × 10 K / 2 K = 5 is capped at 1; a NaN floor leaves the line NaN, which Python's max turns into 0.
    assert_eq!(StartOfStepPartLoadRule::lowering_ratio(&lowering_request(1.0, 28.0, 30.0, 20.0)).expect("capped"), 1.0);
    assert_eq!(
        StartOfStepPartLoadRule::lowering_ratio(&lowering_request(1.0, 20.0, 30.0, f64::NAN)).expect("a NaN floor"),
        0.0
    );
}

/// Catches a floor rule that divides the allowed fall before multiplying by the actual ratio: Python writes
/// `r × allowed / fall` left to right. With r = 0.1, allowed = 5 K and fall = 25 K the two orders give different
/// bits, so a round case separates them without a recorded number.
#[test]
fn lowering_ratio_forms_the_line_left_to_right() {
    let actual = 0.1;
    let allowed = 25.0 - 20.0;
    let fall = 25.0 - 0.0;
    let left_to_right = py_min(1.0, py_max(0.0, actual * allowed / fall));
    let divided_first = py_min(1.0, py_max(0.0, actual * (allowed / fall)));
    assert_ne!(left_to_right.to_bits(), divided_first.to_bits(), "this round case separates the orders");
    let got = StartOfStepPartLoadRule::lowering_ratio(&lowering_request(actual, 0.0, 25.0, 20.0)).expect("a fraction");
    assert_law_bits(got, left_to_right, "Python multiplies before it divides");
    assert_ne!(got.to_bits(), divided_first.to_bits());
}

/// Catches a floor rule that uses IEEE's NaN handling instead of Python's `min`/`max`, or lets an infinite
/// temperature escape its clamp. `inf / inf` and a NaN floor give a NaN line, which `max(0.0, nan)` keeps at 0.0;
/// an infinite fall gives a zero line; an infinite floor takes the store-at-or-below-floor branch; and `-0.0`
/// compares equal to `0.0` in that first branch.
#[test]
fn lowering_ratio_takes_the_branch_of_infinite_nan_and_signed_zero_temperatures() {
    for request in [
        lowering_request(0.5, 0.0, f64::INFINITY, 20.0),
        lowering_request(0.5, f64::NEG_INFINITY, 30.0, 25.0),
        lowering_request(0.5, 20.0, 30.0, f64::INFINITY),
        lowering_request(0.5, 20.0, 30.0, f64::NAN),
        lowering_request(0.5, 20.0, f64::NAN, 25.0),
        lowering_request(0.5, -0.0, 0.0, -0.0),
    ] {
        let ratio = StartOfStepPartLoadRule::lowering_ratio(&request).expect("the branch gives a fraction");
        assert_eq!(ratio, 0.0, "the branch's law gives no run");
    }
}

/// A hand-over with one of the buffer's two end-temperature inputs unwired.
fn disconnected(name: &str) -> Handover {
    changed_handover(|value| {
        let names = value["input_names"].as_array().expect("input names").clone();
        for (index, candidate) in names.iter().enumerate() {
            if candidate.as_str() == Some(name) {
                value["connected_inputs"][index] = json!(false);
            }
        }
    })
}

/// Catches a controller that reads the floor rule from a buffer with either end-temperature input unwired: a wired
/// store needs both, and without one the circuit runs whole steps and never reads even an invalid actual ratio.
#[test]
fn an_unwired_buffer_runs_whole_steps() {
    for missing in [END, END_WITHOUT] {
        let handover = disconnected(missing);
        let parameters = handover.parameters().expect("parameters");
        let control = StartOfStepPartLoadControl::from_handover(&handover, parameters).expect("builds");
        assert!(control.runs_part_load, "900 s is above the 600 s threshold");
        assert!(!control.store_is_wired(), "{missing} is unwired");
        assert!(!control.runs_fractions(), "an unwired store sets no fractions");

        let mut twin = HeatDistributionControllerTwin::from_handover(&handover).expect("builds");
        let point = heating(&handover, 1.5);
        assert_eq!(published(&handover, &mut twin, pass(0, false), &point), (1.0, 1.0));
    }
}

/// The length of a step in the KPI tests' day, in s.
const KPI_SECONDS_PER_TIMESTEP: i64 = 900; // source: tests/handover_example.json, seconds_per_timestep
/// The number of seconds in an hour.
const KPI_SECONDS_PER_HOUR: i64 = 3600; // source: Python's `3600` in the energy-from-power helpers
/// The number of hours in a day.
const KPI_HOURS_PER_DAY: i64 = 24; // source: a day has 24 hours
/// The number of 900 s steps in a day.
const KPI_TIMESTEPS_PER_DAY: i64 = KPI_HOURS_PER_DAY * KPI_SECONDS_PER_HOUR / KPI_SECONDS_PER_TIMESTEP;
/// A round constant heating power in the KPI tests' results, in kW.
const KPI_CONSTANT_POWER_IN_KILOWATT: f64 = 2.0;
/// The controller's configured and runtime name in the example hand-over.
const KPI_NAME: &str = "HeatDistributionController";

/// One day's simulation parameters, as a whole hand-over writes them.
fn kpi_parameters() -> SimulationParameters {
    serde_json::from_value(json!({
        "start_date": "2021-01-04T00:00:00", "end_date": "2021-01-05T00:00:00",
        "seconds_per_timestep": KPI_SECONDS_PER_TIMESTEP, "year": 2021, "timesteps": KPI_TIMESTEPS_PER_DAY,
        "country": "DE", "weather_year": null, "part_load_above_seconds": 600.0,
        "surplus_control": true, "multiple_buildings": false
    }))
    .expect("simulation parameters")
}

/// The realized configuration of the example hand-over, which a capex might write figures back into.
fn kpi_config() -> Fields {
    serde_json::from_value(example_value()["config"].clone()).expect("a configuration")
}

/// The configuration's fields, so a test can see whether a capex changed any of them.
fn fields_entries(fields: &Fields) -> Vec<(String, Value)> {
    fields.entries().map(|(key, value)| (key.clone(), value.clone())).collect()
}

/// One result column, described as the oracle describes `all_outputs`.
fn kpi_output(component_name: &str, field_name: &str, load_type: LoadTypes, unit: Units) -> OutputColumn {
    OutputColumn {
        component_name: component_name.into(),
        building_label: String::new(),
        field_name: field_name.into(),
        load_type: load_type.name().into(),
        unit: unit.name().into(),
        postprocessing_flags: Vec::new(),
    }
}

/// A constant 2 kW over a day, as one energy value in kWh per 900 s step.
fn constant_day_energy_in_kilowatt_hour() -> Vec<f64> {
    let hours_per_step = KPI_SECONDS_PER_TIMESTEP as f64 / KPI_SECONDS_PER_HOUR as f64;
    let timesteps = usize::try_from(KPI_TIMESTEPS_PER_DAY).expect("a whole number of steps per day");
    vec![KPI_CONSTANT_POWER_IN_KILOWATT * hours_per_step; timesteps]
}

/// A run's results with a foreign heating-energy column and, when asked, the controller's own outputs.
fn kpi_results(with_own_outputs: bool) -> Results {
    let energy = constant_day_energy_in_kilowatt_hour();
    let mut columns = vec![(
        kpi_output("Building", "TheoreticalThermalBuildingDemand", LoadTypes::Heating, Units::Kwh),
        energy.clone(),
    )];
    if with_own_outputs {
        columns.push((kpi_output(KPI_NAME, STATE, LoadTypes::Any, Units::Any), vec![1.0; energy.len()]));
        columns.push((kpi_output(KPI_NAME, REQUESTED, LoadTypes::Any, Units::Any), energy));
    }
    let (outputs, values): (Vec<_>, Vec<_>) = columns.into_iter().unzip();
    Results::new(outputs, values, KPI_SECONDS_PER_TIMESTEP).expect("a result set")
}

/// Catches an implementation that reports an entry from the run's columns, or takes the deviceless defaults instead
/// of the controller's own overrides. Python's `get_component_kpi_entries` returns `[]` without walking
/// `all_outputs`, so even a day's constant power in its own outputs gives no entry: its builtin sum is the power
/// times 24 h, which shows the test's results are not accidentally empty. The class does not declare
/// `MODELS_NO_DEVICE`; its opex and capex are the two zero defaults.
#[test]
fn the_controller_reports_nothing_from_a_days_results() {
    const { assert!(!<HeatDistributionControllerTwin as ComponentKpis>::MODELS_NO_DEVICE) };
    let energy = constant_day_energy_in_kilowatt_hour();
    assert_eq!(
        py_sum(&energy),
        KPI_CONSTANT_POWER_IN_KILOWATT * KPI_HOURS_PER_DAY as f64,
        "a constant power over a day is the power times 24 h"
    );

    let twin = twin_from(&example_value()).expect("a twin");
    let config = RefCell::new(kpi_config());
    let parameters = kpi_parameters();
    let source = KpiSource::for_component(KPI_NAME, KPI_NAME, Vec::new(), None, None, None);
    for results in [kpi_results(true), kpi_results(false)] {
        let run = ComponentRun::new(KPI_NAME, &config, &parameters, &results);
        assert!(component_kpi_entries(&twin, &run, &source).expect("no entries").is_empty());
        assert_eq!(twin.get_cost_opex(&run).expect("zero opex"), OpexCostDataClass::get_default_opex_cost_data_class());
        assert_eq!(
            run.capital_cost_data::<HeatDistributionControllerTwin>().expect("zero capex"),
            CapexCostDataClass::get_default_capex_cost_data_class()
        );
    }
}

/// Catches a capex that prices the controller through the device table or writes its figures back into the
/// configuration: Python's static method only returns the zero default. A deviceless component costs nothing too, but
/// by the trait's short-circuit, not by its own capex (which refuses here), so the controller's zeros must come from
/// its own override.
#[test]
fn the_capex_writes_nothing_back_and_a_deviceless_component_costs_nothing() {
    /// A component that models no device, and whose own capex is not implemented.
    struct Deviceless;
    impl ComponentKpis for Deviceless {
        const MODELS_NO_DEVICE: bool = true;

        fn get_cost_capex(_: &mut Fields, _: &SimulationParameters) -> Result<CapexCostDataClass, Refusal> {
            Err(Refusal::new("NotImplementedError", "a deviceless component has no capex"))
        }
    }

    let original = kpi_config();
    let config = RefCell::new(original.clone());
    let parameters = kpi_parameters();
    let results = kpi_results(false);
    let run = ComponentRun::new(KPI_NAME, &config, &parameters, &results);
    let zero_capex = CapexCostDataClass::get_default_capex_cost_data_class();

    let mut direct = original.clone();
    assert_eq!(
        HeatDistributionControllerTwin::get_cost_capex(&mut direct, &parameters).expect("the controller's capex"),
        zero_capex,
        "the controller's own capex answers rather than refusing"
    );
    assert_eq!(fields_entries(&direct), fields_entries(&original), "Python's static method changes no field");
    assert_eq!(run.capital_cost_data::<HeatDistributionControllerTwin>().expect("the controller's capex"), zero_capex);
    assert_eq!(fields_entries(&config.borrow()), fields_entries(&original), "no capex figure was written back");

    assert!(Deviceless.get_component_kpi_entries(&run).expect("no entries").is_empty());
    assert_eq!(
        Deviceless.get_cost_opex(&run).expect("zero opex"),
        OpexCostDataClass::get_default_opex_cost_data_class()
    );
    assert_eq!(
        capital_cost_data::<Deviceless>(&mut original.clone(), &parameters).expect("zero capex"),
        zero_capex,
        "the deviceless short-circuit never calls its refusing capex"
    );
    assert_eq!(
        Deviceless::get_cost_capex(&mut original.clone(), &parameters)
            .expect_err("the deviceless capex refuses")
            .class_name,
        "NotImplementedError"
    );
}
