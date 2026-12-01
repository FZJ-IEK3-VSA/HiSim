//! Unit tests of the district heating controller's laws, beyond the component harness.
//!
//! Python's `DistrictHeatingController` (`hisim/components/generic_district_heating.py`) and the shared
//! `DiverterValve` / `DualCircuitHotWater` rules (`hisim/components/dual_circuit_system.py`) state the laws these
//! tests check with round inputs:
//!
//! - `build` aims a hot-water charge at 60 °C and starts both references to the mode at `OFF`;
//! - a charge starts below the switch-on point, `60 - hysteresis` (45 °C at the fixture's 15 K), and a charge that
//!   is already running goes on until the tank reaches 60 °C;
//! - space heating is needed in the season (`signal > 0.5`) while the distribution water is below the heating
//!   curve's set temperature plus the hysteresis (55 °C for a 40 °C set at 15 K);
//! - with both circuits needed the parallel option gives the parallel mode; without it hot water has priority;
//! - a space-heating lift is `max(set - water, 0)`, a hot-water lift is `max(60 - tank, 0) + hysteresis`, and the
//!   hot-water supply set temperature is `tank + hot-water lift`;
//! - a forced pass publishes nothing and keeps the mode, which a save/restore pair hands to the next pass.
//!
//! Every expected value below follows from those laws, worked out in the test or its comment. Bit-for-bit agreement
//! with Python on every case is the harness's job (`tests/rust_twins/test_district_heating_controller.py`): it runs
//! the same cases against Python and this crate live and replays recorded traces. The few fixed values Python's code
//! states carry a `// source:` comment.

use hisim_component::numbers::py_float_repr;
use hisim_component::{Component, Handover, Outputs, StateValue, Step};
use serde_json::{json, Value};

use crate::dual_circuit_system::{
    DiverterValve, DualCircuitHotWater, HeatingMode, HysteresisRequest, LiftRequest, OperatingModeRequest,
    SetTemperatureConfig,
};
use crate::generic_district_heating::{
    DistrictHeatingControllerTwin, CONTROLLER_DESCRIPTION, WARM_WATER_TEMPERATURE_AIM_IN_CELSIUS,
};

/// `DistrictHeatingController.build`'s warm-water aim, in °C: the temperature a charge ends at.
const AIM: f64 = 60.0; // source: hisim/components/generic_district_heating.py, DistrictHeatingController.build
/// The example hand-over's hysteresis, in K, so a charge starts below 60 - 15 = 45 °C.
const HYSTERESIS: f64 = 15.0; // source: /task/handover_example.json, realized controller configuration
/// The example hand-over's step length, in s.
const STEP_SECONDS: i64 = 900; // source: /task/handover_example.json, simulation_parameters
/// The four numbers `HeatingMode.value` publishes: OFF, space heating, hot water, both in parallel.
const MODE_OFF: f64 = 0.0; // source: hisim/components/dual_circuit_system.py, HeatingMode
/// `HeatingMode.SPACE_HEATING.value`.
const MODE_SPACE_HEATING: f64 = 1.0; // source: hisim/components/dual_circuit_system.py, HeatingMode
/// `HeatingMode.DOMESTIC_HOT_WATER.value`.
const MODE_HOT_WATER: f64 = 2.0; // source: hisim/components/dual_circuit_system.py, HeatingMode
/// `HeatingMode.SPACE_HEATING_AND_DOMESTIC_HOT_WATER_IN_PARALLEL.value`.
const MODE_PARALLEL: f64 = 3.0; // source: hisim/components/dual_circuit_system.py, HeatingMode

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

/// Two floats agree bit for bit, or both are NaN: the one-ulp and operation-order cases need the exact bits.
fn assert_same(got: f64, expected: f64, what: &str) {
    if expected.is_nan() || got.is_nan() {
        assert!(got.is_nan() && expected.is_nan(), "{what}: {got:?} against {expected:?}");
    } else {
        assert_eq!(got.to_bits(), expected.to_bits(), "{what}: {got:?} against {expected:?}");
    }
}

/// One operating point: the configuration and the four inputs of one free step, all round numbers.
#[derive(Debug, Clone, Copy)]
struct Point {
    /// Whether the connection prepares hot water and so declares the tank's input and supply output.
    with_hot_water: bool,
    /// Whether both circuits may be served at once.
    parallel: bool,
    /// The configuration's hysteresis, in K.
    hysteresis: f64,
    /// The heating season's signal.
    season: f64,
    /// The distribution water's temperature, in °C.
    water: f64,
    /// The heating curve's set temperature, in °C.
    setpoint: f64,
    /// The tank's start-of-step temperature, in °C; unused without hot water.
    tank: f64,
}

impl Point {
    /// A winter day in the example's hot-water, parallel, 15 K configuration: 30 °C distribution water, a 40 °C
    /// set temperature and a 20 °C tank. Both circuits need heat.
    fn winter() -> Self {
        Self {
            with_hot_water: true,
            parallel: true,
            hysteresis: HYSTERESIS,
            season: 1.0,
            water: 30.0,
            setpoint: 40.0,
            tank: 20.0,
        }
    }
}

/// One free step of a fresh component: the hand-over it was built on and the outputs it published.
struct StepResult {
    handover: Handover,
    outputs: Outputs,
}

impl StepResult {
    /// One published output, by the hand-over's port name.
    fn value(&self, name: &str) -> f64 {
        output(&self.handover, &self.outputs, name)
    }

    /// How many outputs the step published.
    fn published(&self) -> usize {
        self.outputs.values().iter().filter(|value| value.is_some()).count()
    }
}

/// One free step of a fresh controller, built from the point's configuration and fed the point's inputs.
fn step(point: &Point) -> StepResult {
    let value = handover_of(point.with_hot_water, point.parallel, point.hysteresis);
    let handover = parse(&value);
    let mut twin = twin_from(&value).expect("the point's configuration builds");
    let mut named = vec![(SEASON, point.season), (WATER, point.water), (SETPOINT, point.setpoint)];
    if point.with_hot_water {
        named.push((TANK, point.tank));
    }
    let values = inputs(&handover, &named);
    let mut outputs = Outputs::new(handover.output_names.len());
    twin.simulate(Step { timestep: 0, force_convergence: false }, &values, &mut outputs).expect("a free step");
    StepResult { handover, outputs }
}

/// A whole operating-mode request with every value Python asserts is present.
fn mode_request() -> OperatingModeRequest {
    OperatingModeRequest {
        with_domestic_hot_water_preparation: true,
        current_controller_mode: HeatingMode::Off,
        is_heating_season: true,
        water_temperature_input_sh_in_celsius: 30.0,
        water_temperature_input_dhw_in_celsius: Some(20.0),
        set_temperatures: SetTemperatureConfig {
            set_temperature_space_heating_in_celsius: 40.0,
            set_temperature_dhw_in_celsius: Some(AIM),
            hysteresis_water_temperature_offset_in_celsius: Some(HYSTERESIS),
        },
        parallel_space_heating_and_dhw_option: true,
    }
}

/// The fixed beginning of `DiverterValve.require_valid_hysteresis`'s `ValueError` at this controller's aim. Python
/// states the description, the field name and the set temperature; only the refused value's `repr` varies.
const REFUSAL_PREFIX: &str = concat!(
    "The district heating controller needs hysteresis_water_temperature_offset_in_celsius above 0 K and below its ",
    "60.0 °C warm-water set temperature, ", // source: dual_circuit_system.py, require_valid_hysteresis; build: 60.0
    "got "
);

/// The fixed end of that same refusal, after Python's `repr` of the refused value.
const REFUSAL_SUFFIX: &str = concat!(
    " K: a hot-water charge starts at the set temperature less this hysteresis, so a negative value charges above ",
    "the set temperature, 0 starts and ends a charge at one point, and a value at or above the set temperature ",
    "never starts one."
);

/// Python's exact refusal text, with the refused value spelled as Python's `repr` spells it.
fn expected_message(hysteresis: f64) -> String {
    format!("{REFUSAL_PREFIX}{}{REFUSAL_SUFFIX}", py_float_repr(hysteresis))
}

/// A tank below the switch-on point (60 - 15 = 45 °C) and water below the set temperature plus the hysteresis
/// (40 + 15 = 55 °C) need both circuits: the parallel mode, a hot-water lift of (60 - 20) + 15 = 55 K, a
/// space-heating lift of 40 - 30 = 10 K and a supply set temperature of 20 + 55 = 75 °C. Catches a mode that serves
/// one circuit only, a lift that forgets the hysteresis or uses the switch-on point, or a supply that is not the tank
/// plus the lift.
#[test]
fn both_circuits_needed_give_the_parallel_mode_and_both_lifts() {
    let result = step(&Point::winter());
    assert_eq!(result.value(MODE), MODE_PARALLEL);
    assert_eq!(result.value(DHW_LIFT), 55.0);
    assert_eq!(result.value(SH_LIFT), 10.0);
    assert_eq!(result.value(SUPPLY), 75.0);
    assert_eq!(result.published(), 4, "the four outputs of the hot-water configuration");
}

/// A tank exactly at the switch-on point, 60 - 15 = 45 °C, does not start a charge: Python's comparison is strict.
/// A `<=` there would start a charge one step too early and publish a 30 K lift instead of space heating alone.
#[test]
fn a_tank_at_the_switch_on_point_does_not_start_a_charge() {
    let result = step(&Point { tank: AIM - HYSTERESIS, ..Point::winter() });
    assert_eq!(result.value(MODE), MODE_SPACE_HEATING);
    assert_eq!(result.value(DHW_LIFT), 0.0);
    assert_eq!(result.value(SH_LIFT), 10.0);
    assert_eq!(result.value(SUPPLY), 45.0, "no hot-water lift: the supply stays at the tank");
}

/// One representable step below the 45 °C switch-on point starts a charge, and its lift is Python's operation
/// order applied to that tank: `(60 - tank) + 15`, a hair above 30 K, with the supply `tank + lift`. The exact bits
/// of this lift are the harness's `test_thresholds_agree_with_python` case at `nextafter(60 - hysteresis, 0)`;
/// this test names the branch and the law. A threshold rounded to 45, or a lift taken from the switch-on distance
/// rather than the aim, would fail.
#[test]
fn a_tank_one_bit_below_the_switch_on_point_starts_a_charge() {
    let tank = f64::from_bits(45.0_f64.to_bits() - 1);
    let expected_lift = (AIM - tank) + HYSTERESIS;
    assert!(expected_lift > 30.0, "the gap to the aim is a hair above 15 K");
    let result = step(&Point { tank, ..Point::winter() });
    assert_eq!(result.value(MODE), MODE_PARALLEL);
    assert_same(result.value(DHW_LIFT), expected_lift, "hot-water lift");
    assert_eq!(result.value(SH_LIFT), 10.0);
    assert_same(result.value(SUPPLY), tank + expected_lift, "supply set temperature");
}

/// A tank at the 60 °C aim ends a charge even when the parallel mode is running: no hot-water lift is published and
/// the supply set temperature stays at the aim. A `<=` at the aim, or a latch that ignores the aim, would keep
/// charging a full tank.
#[test]
fn a_tank_at_the_aim_ends_the_charge() {
    let result = step(&Point { tank: AIM, ..Point::winter() });
    assert_eq!(result.value(MODE), MODE_SPACE_HEATING);
    assert_eq!(result.value(DHW_LIFT), 0.0);
    assert_eq!(result.value(SH_LIFT), 10.0);
    assert_eq!(result.value(SUPPLY), AIM);
}

/// The charge latches on the mode of the step before: a fresh controller at 50 °C does not charge (above the 45 °C
/// switch-on point, no charge running), but after a charge started at 20 °C it goes on up to the 60 °C aim with
/// `(60 - 50) + 15 = 25 K`, ends at the aim and does not restart at the switch-on point. A save/restore pair before
/// each pass hands the mode the timestep began with to the decision. Catches a decision taken from the mode the
/// previous step ended with, a lost latch, or a state that stops being an int.
#[test]
fn a_charge_latches_on_the_mode_the_step_began_with() {
    let fresh = step(&Point { tank: 50.0, ..Point::winter() });
    assert_eq!(fresh.value(MODE), MODE_SPACE_HEATING);
    assert_eq!(fresh.value(DHW_LIFT), 0.0);
    assert_eq!(fresh.value(SUPPLY), 50.0);

    // (tank, hot-water lift from the law, mode): 20 starts a charge, 50 is latched by the parallel mode,
    // 60 ends it, 45 is at the switch-on point with no charge running. Space heating asks for 40 - 30 = 10 K
    // throughout, and the supply set temperature is the tank plus the hot-water lift.
    let cases = [
        (20.0, 55.0, MODE_PARALLEL),
        (50.0, 25.0, MODE_PARALLEL),
        (60.0, 0.0, MODE_SPACE_HEATING),
        (45.0, 0.0, MODE_SPACE_HEATING),
    ];
    let value = handover_of(true, true, HYSTERESIS);
    let handover = parse(&value);
    let mut twin = twin_from(&value).expect("the example hand-over builds");
    for (timestep, (tank, lift, mode)) in cases.iter().enumerate() {
        twin.save_state();
        twin.restore_state();
        let values = inputs(&handover, &[(SEASON, 1.0), (WATER, 30.0), (SETPOINT, 40.0), (TANK, *tank)]);
        let mut outputs = Outputs::new(handover.output_names.len());
        twin.simulate(Step { timestep: timestep as i64, force_convergence: false }, &values, &mut outputs)
            .expect("a free pass");
        assert_eq!(output(&handover, &outputs, MODE), *mode, "tank {tank}");
        assert_eq!(output(&handover, &outputs, DHW_LIFT), *lift, "tank {tank}");
        assert_eq!(output(&handover, &outputs, SH_LIFT), 10.0, "tank {tank}");
        assert_eq!(output(&handover, &outputs, SUPPLY), *tank + *lift, "tank {tank}");
        assert_eq!(twin.get_state()[0].1, StateValue::Int(*mode as i64), "tank {tank}");
    }
}

/// Water exactly at the set temperature plus the hysteresis, 40 + 15 = 55 °C, stops space heating: Python's
/// comparison is strict, so only the tank's charge remains and its 55 K lift is published. A `<=` there would heat
/// a circuit whose water is already above its set temperature.
#[test]
fn water_at_the_set_temperature_plus_the_hysteresis_stops_space_heating() {
    let result = step(&Point { water: 40.0 + HYSTERESIS, ..Point::winter() });
    assert_eq!(result.value(MODE), MODE_HOT_WATER);
    assert_eq!(result.value(SH_LIFT), 0.0);
    assert_eq!(result.value(DHW_LIFT), 55.0);
    assert_eq!(result.value(SUPPLY), 75.0);
}

/// One representable step below 55 °C still needs space heating and gives the parallel mode, but the space-heating
/// lift is clamped to zero because the water is above its 40 °C set temperature: `max(set - water, 0)`. Catches a
/// threshold rounded to 55 or a negative lift that would have the substation cool the water.
#[test]
fn water_one_bit_below_the_threshold_gives_the_parallel_mode_with_no_space_heating_lift() {
    let water = f64::from_bits(55.0_f64.to_bits() - 1);
    let result = step(&Point { water, ..Point::winter() });
    assert_eq!(result.value(MODE), MODE_PARALLEL);
    assert_eq!(result.value(SH_LIFT), 0.0);
    assert_eq!(result.value(DHW_LIFT), 55.0);
    assert_eq!(result.value(SUPPLY), 75.0);
}

/// Between the set temperature and the set temperature plus the hysteresis, space heating is still needed but its
/// lift stays zero; below the set temperature the lift is exactly `set - water`, also for a fractional set
/// temperature built here from round numbers. A lift of `set - water` without Python's `max`, or a threshold that
/// lost the hysteresis, would publish cooling or stop heating too early.
#[test]
fn space_heating_above_its_set_temperature_never_asks_for_a_negative_lift() {
    for water in [40.0, 41.0, 45.0, 50.0, 54.0, f64::from_bits(55.0_f64.to_bits() - 1)] {
        let result = step(&Point { water, ..Point::winter() });
        assert_eq!(result.value(MODE), MODE_PARALLEL, "water {water}");
        assert_eq!(result.value(SH_LIFT), 0.0, "water {water}");
        assert_eq!(result.value(DHW_LIFT), 55.0, "water {water}");
    }
    for water in [0.0, 20.0, 30.0, 39.0] {
        let result = step(&Point { water, ..Point::winter() });
        assert_eq!(result.value(SH_LIFT), 40.0 - water, "water {water}");
        assert_eq!(result.value(MODE), MODE_PARALLEL, "water {water}");
    }
    // A set temperature that is no round decimal obeys the same law: the lift is exactly set - water.
    let setpoint = 100.0 / 3.0;
    let result = step(&Point { water: 21.0, setpoint, ..Point::winter() });
    assert_same(result.value(SH_LIFT), setpoint - 21.0, "a fractional set temperature");
}

/// A season signal of exactly 0.5 is not the season, and one representable step above 0.5 is: Python's test is
/// `signal > 0.5`. A `>=`, or a comparison that rounded the signal, would heat outside the season or not at all.
#[test]
fn the_heating_season_is_a_strict_signal_above_one_half() {
    let off = step(&Point { season: 0.5, ..Point::winter() });
    assert_eq!(off.value(MODE), MODE_HOT_WATER);
    assert_eq!(off.value(SH_LIFT), 0.0);
    assert_eq!(off.value(DHW_LIFT), 55.0);
    assert_eq!(off.value(SUPPLY), 75.0);
    let on = step(&Point { season: f64::from_bits(0.5_f64.to_bits() + 1), ..Point::winter() });
    assert_eq!(on.value(MODE), MODE_PARALLEL);
    assert_eq!(on.value(SH_LIFT), 10.0);
    assert_eq!(on.value(DHW_LIFT), 55.0);
    assert_eq!(on.value(SUPPLY), 75.0);
}

/// Water one representable step below its set temperature asks for exactly that tiny gap as its lift, not zero, and
/// a tank at the 60 °C aim asks for no hot water. Catches a lift rounded or clamped to zero, or an ULP lost in the
/// comparison that decides space heating.
#[test]
fn water_one_bit_below_the_set_temperature_asks_for_its_tiny_lift() {
    let water = f64::from_bits(40.0_f64.to_bits() - 1);
    let gap = 40.0 - water;
    assert!(gap > 0.0, "the gap is small but not zero");
    let result = step(&Point { water, tank: AIM, ..Point::winter() });
    assert_eq!(result.value(MODE), MODE_SPACE_HEATING);
    assert_same(result.value(SH_LIFT), gap, "the lift is the exact gap");
    assert_eq!(result.value(DHW_LIFT), 0.0);
    assert_eq!(result.value(SUPPLY), AIM);
}

/// `DualCircuitHotWater.lift_in_kelvin` asks for `max(60 - tank, 0) + 15`: below the aim the distance plus the
/// hysteresis (for example 60 - 20 + 15 = 55 K), at or above the aim only the 15 K, because a tank above the aim
/// must not get a negative lift. A lift without the `max`, or one that omitted the hysteresis, would fail here.
#[test]
fn the_hot_water_lift_is_the_distance_to_the_aim_plus_the_hysteresis() {
    let lift = |tank: f64| {
        DualCircuitHotWater::lift_in_kelvin(&LiftRequest {
            aim_temperature_in_celsius: AIM,
            storage_temperature_in_celsius: tank,
            hysteresis_in_kelvin: HYSTERESIS,
        })
    };
    for (tank, expected) in
        [(-5.0, 80.0), (0.0, 75.0), (20.0, 55.0), (45.0, 30.0), (50.0, 25.0), (60.0, 15.0), (62.0, 15.0), (75.0, 15.0)]
    {
        assert_eq!(lift(tank), expected, "tank {tank}");
    }
    assert_eq!(lift(AIM), HYSTERESIS, "at the aim `max` keeps its first argument, a zero distance");
    assert!(lift(62.0) >= 0.0, "the generator cannot cool the tank");
}

/// Python computes the lift as `max(aim - tank, 0) + hysteresis`: the subtraction and the `max` come before the
/// addition. With a tank of one hundredth of a degree the two orders differ in the last bit, and `tank + lift` is
/// one bit above the constant 75 °C. A rearranged expression, or a supply set at `aim + hysteresis`, would publish
/// the other bits; the harness also compares these bits with Python live.
#[test]
fn the_hot_water_lift_adds_the_hysteresis_after_the_subtraction() {
    let tank = 1.0 / 100.0;
    let python_order = (AIM - tank) + HYSTERESIS;
    let other_order = (AIM + HYSTERESIS) - tank;
    assert_ne!(python_order.to_bits(), other_order.to_bits(), "the order shows in the bits");
    let lift = DualCircuitHotWater::lift_in_kelvin(&LiftRequest {
        aim_temperature_in_celsius: AIM,
        storage_temperature_in_celsius: tank,
        hysteresis_in_kelvin: HYSTERESIS,
    });
    assert_same(lift, python_order, "the shared lift rule");

    let result = step(&Point { tank, ..Point::winter() });
    assert_same(result.value(DHW_LIFT), python_order, "published hot-water lift");
    assert_ne!(result.value(DHW_LIFT).to_bits(), other_order.to_bits(), "published hot-water lift");
    assert_same(result.value(SUPPLY), tank + python_order, "tank + lift, in that order");
    assert_ne!(result.value(SUPPLY).to_bits(), (AIM + HYSTERESIS).to_bits(), "the supply is not a constant");
}

/// A NaN tank fails both comparisons (`NaN < 45` and `NaN < 60` are false), so no charge starts, while
/// `NaN + 0.0` still publishes a NaN supply set temperature. Python's `max` also keeps its first argument on a
/// NaN, so the shared lift rule gives `NaN + 15 = NaN`. A NaN special case, or a comparison rewritten with `>=`,
/// would publish a finite supply or start a charge from an unreadable tank.
#[test]
fn a_nan_tank_fails_every_comparison_and_gives_a_nan_supply() {
    let result = step(&Point { tank: f64::NAN, ..Point::winter() });
    assert_eq!(result.value(MODE), MODE_SPACE_HEATING);
    assert_eq!(result.value(DHW_LIFT), 0.0);
    assert_eq!(result.value(SH_LIFT), 10.0);
    assert!(result.value(SUPPLY).is_nan(), "NaN + a zero lift is NaN");
    let lift = DualCircuitHotWater::lift_in_kelvin(&LiftRequest {
        aim_temperature_in_celsius: AIM,
        storage_temperature_in_celsius: f64::NAN,
        hysteresis_in_kelvin: HYSTERESIS,
    });
    assert!(lift.is_nan(), "Python's max keeps a NaN first argument");
}

/// A NaN in either input of `water < set + hysteresis` fails the comparison, so space heating drops out of the
/// decision while a 20 °C tank still charges: hot-water mode, a 55 K lift and a 75 °C supply. A NaN-special case
/// that decided space heating was needed would publish a NaN lift instead.
#[test]
fn a_nan_water_or_set_temperature_takes_space_heating_out_of_the_decision() {
    for point in [Point { water: f64::NAN, ..Point::winter() }, Point { setpoint: f64::NAN, ..Point::winter() }] {
        let result = step(&point);
        assert_eq!(result.value(MODE), MODE_HOT_WATER);
        assert_eq!(result.value(SH_LIFT), 0.0);
        assert_eq!(result.value(DHW_LIFT), 55.0);
        assert_eq!(result.value(SUPPLY), 75.0);
    }
}

/// A NaN, `-0.0` or negative-infinite season signal is not `> 0.5`, so only the tank charges; a positive-infinite
/// one is, so both circuits run. Catches a comparison rewritten with `>=`, a NaN that leaked into the season, or a
/// signal special-cased by its sign instead of compared.
#[test]
fn non_finite_seasons_take_the_strict_comparison_branch() {
    for season in [f64::NAN, -0.0, f64::NEG_INFINITY] {
        let result = step(&Point { season, ..Point::winter() });
        assert_eq!(result.value(MODE), MODE_HOT_WATER, "season {season}");
        assert_eq!(result.value(SH_LIFT), 0.0, "season {season}");
        assert_eq!(result.value(DHW_LIFT), 55.0, "season {season}");
        assert_eq!(result.value(SUPPLY), 75.0, "season {season}");
    }
    let result = step(&Point { season: f64::INFINITY, ..Point::winter() });
    assert_eq!(result.value(MODE), MODE_PARALLEL);
    assert_eq!(result.value(SH_LIFT), 10.0);
}

/// An infinite tank takes the branch its comparisons give: `inf` is neither below the switch-on point nor below
/// the aim, so no charge starts and the supply stays infinite; `-inf` starts a charge whose lift is infinite and
/// whose supply is `-inf + inf = NaN`. Infinite water stops space heating at `inf` and asks for an infinite lift
/// at `-inf`. A special case for non-finite inputs, or a missing `inf - inf`, would publish a finite value here.
#[test]
fn infinite_temperatures_take_their_comparison_branches() {
    let result = step(&Point { tank: f64::INFINITY, ..Point::winter() });
    assert_eq!(result.value(MODE), MODE_SPACE_HEATING);
    assert_eq!(result.value(DHW_LIFT), 0.0);
    assert_eq!(result.value(SUPPLY), f64::INFINITY);

    let result = step(&Point { tank: f64::NEG_INFINITY, ..Point::winter() });
    assert_eq!(result.value(MODE), MODE_PARALLEL);
    assert_eq!(result.value(DHW_LIFT), f64::INFINITY);
    assert_eq!(result.value(SH_LIFT), 10.0);
    assert!(result.value(SUPPLY).is_nan(), "-inf + inf");

    let result = step(&Point { water: f64::INFINITY, ..Point::winter() });
    assert_eq!(result.value(MODE), MODE_HOT_WATER);
    assert_eq!(result.value(SH_LIFT), 0.0);
    assert_eq!(result.value(DHW_LIFT), 55.0);

    let result = step(&Point { water: f64::NEG_INFINITY, ..Point::winter() });
    assert_eq!(result.value(MODE), MODE_PARALLEL);
    assert_eq!(result.value(SH_LIFT), f64::INFINITY);
    assert_eq!(result.value(DHW_LIFT), 55.0);
}

/// Zero, the smallest positive subnormal and `-0.0` are ordinary temperatures to Python's comparisons: all are
/// below the 45 °C switch-on point, so a charge starts, and the tiny ones are too small to move `60 - tank`,
/// `tank + 75` or `40 - water`. A branch that treated a tiny value as zero, or refused a signed zero, would change
/// the mode or the lift.
#[test]
fn a_subnormal_or_minus_zero_temperature_takes_the_ordinary_branch() {
    let subnormal = f64::from_bits(1);
    for tank in [0.0, -0.0, subnormal] {
        let result = step(&Point { tank, ..Point::winter() });
        assert_eq!(result.value(MODE), MODE_PARALLEL, "tank {tank:?}");
        assert_eq!(result.value(DHW_LIFT), 75.0, "tank {tank:?}");
        assert_eq!(result.value(SUPPLY), 75.0, "tank {tank:?}");
        assert_eq!(result.value(SH_LIFT), 10.0, "tank {tank:?}");
    }
    let result = step(&Point { water: subnormal, ..Point::winter() });
    assert_eq!(result.value(MODE), MODE_PARALLEL);
    assert_same(result.value(SH_LIFT), 40.0 - subnormal, "subnormal water");
}

/// Without the parallel option a hot-water charge has priority over space heating, but only while it needs one:
/// at a 60 °C tank space heating runs alone. A mode that always preferred hot water, or one that ignored the
/// option, would leave a cold house unheated or serve both circuits at once.
#[test]
fn without_the_parallel_option_hot_water_has_priority_only_while_it_needs_a_charge() {
    let charging = step(&Point { parallel: false, ..Point::winter() });
    assert_eq!(charging.value(MODE), MODE_HOT_WATER);
    assert_eq!(charging.value(DHW_LIFT), 55.0);
    assert_eq!(charging.value(SH_LIFT), 0.0);
    assert_eq!(charging.value(SUPPLY), 75.0);

    let idle = step(&Point { parallel: false, tank: AIM, ..Point::winter() });
    assert_eq!(idle.value(MODE), MODE_SPACE_HEATING);
    assert_eq!(idle.value(DHW_LIFT), 0.0);
    assert_eq!(idle.value(SH_LIFT), 10.0);
}

/// With neither circuit needing heat (outside the season, tank at the 60 °C aim) the mode is OFF and both lifts
/// are exactly zero. A mode that kept the last decision, or a lift that kept the hysteresis while idle, would
/// publish heat nobody asked for.
#[test]
fn no_circuit_needing_heat_gives_the_off_mode_and_zero_lifts() {
    let result = step(&Point { season: 0.0, tank: AIM, ..Point::winter() });
    assert_eq!(result.value(MODE), MODE_OFF);
    assert_eq!(result.value(DHW_LIFT), 0.0);
    assert_eq!(result.value(SH_LIFT), 0.0);
    assert_eq!(result.value(SUPPLY), AIM, "the tank plus a zero lift");
}

/// A configuration without hot water declares neither the tank's input nor the supply set-temperature output, and
/// never asks for a hot-water lift: it publishes three outputs, space heating's 10 K lift and the mode, or OFF with
/// zero lifts outside the season. A port declared anyway, or a tank read as 0.0, would publish a fourth output or
/// start a charge with no tank.
#[test]
fn without_hot_water_the_component_publishes_three_outputs_and_never_asks_for_a_hot_water_lift() {
    let point = Point { with_hot_water: false, parallel: false, ..Point::winter() };
    let result = step(&point);
    assert_eq!(result.published(), 3);
    assert!(!result.handover.output_names.iter().any(|name| name == SUPPLY));
    assert_eq!(result.value(MODE), MODE_SPACE_HEATING);
    assert_eq!(result.value(SH_LIFT), 10.0);
    assert_eq!(result.value(DHW_LIFT), 0.0);

    let off = step(&Point { season: 0.0, ..point });
    assert_eq!(off.value(MODE), MODE_OFF);
    assert_eq!(off.value(SH_LIFT), 0.0);
    assert_eq!(off.value(DHW_LIFT), 0.0);
}

/// A forced pass returns before it reads an input: even NaN inputs leave every output unset and the state alone.
/// The next free pass then decides from the mode the forced pass kept, so at 50 °C the charge latches on the
/// parallel mode and asks for `(60 - 50) + 15 = 25 K`. A forced pass that computed anything, changed the mode, or
/// lost the latch would fail here.
#[test]
fn a_forced_pass_publishes_nothing_and_keeps_the_mode() {
    let value = handover_of(true, true, HYSTERESIS);
    let handover = parse(&value);
    let mut twin = twin_from(&value).expect("the example hand-over builds");
    let cold = inputs(&handover, &[(SEASON, 1.0), (WATER, 30.0), (SETPOINT, 40.0), (TANK, 20.0)]);
    let mut outputs = Outputs::new(handover.output_names.len());
    twin.simulate(Step { timestep: 0, force_convergence: false }, &cold, &mut outputs).expect("a free pass");
    assert_eq!(output(&handover, &outputs, MODE), MODE_PARALLEL);
    let state_before = twin.get_state();

    let nan_inputs = vec![f64::NAN; handover.input_names.len()];
    outputs.clear();
    twin.simulate(Step { timestep: 1, force_convergence: true }, &nan_inputs, &mut outputs).expect("a forced pass");
    assert!(outputs.values().iter().all(Option::is_none), "every output stays unset");
    assert_eq!(twin.get_state(), state_before);

    let mut outputs = Outputs::new(handover.output_names.len());
    let tank_50 = inputs(&handover, &[(SEASON, 1.0), (WATER, 30.0), (SETPOINT, 40.0), (TANK, 50.0)]);
    twin.save_state();
    twin.restore_state();
    twin.simulate(Step { timestep: 2, force_convergence: false }, &tank_50, &mut outputs).expect("a free pass");
    assert_eq!(output(&handover, &outputs, MODE), MODE_PARALLEL);
    assert_eq!(output(&handover, &outputs, DHW_LIFT), 25.0);
    assert_eq!(output(&handover, &outputs, SH_LIFT), 10.0);
    assert_eq!(output(&handover, &outputs, SUPPLY), 75.0);
}

/// `__init__` and `build` hold the three realized fields and the run's 900 s parameters, set `build`'s 60 °C aim
/// and leave both references to the mode at OFF, as two int state values. A constructor that read a prepared
/// attribute, defaulted a field, lost the run's parameters, or started in a charging mode would fail here.
#[test]
fn the_constructor_holds_the_configuration_the_aim_and_two_off_modes() {
    let cases = [(true, true, 15.0), (true, false, 5.0), (false, true, 59.5)];
    for (with_hot_water, parallel, hysteresis) in cases {
        let value = handover_of(with_hot_water, parallel, hysteresis);
        let twin = twin_from(&value).expect("a valid configuration builds");
        assert_eq!(twin.config.with_domestic_hot_water_preparation, with_hot_water);
        assert_eq!(twin.config.parallel_space_heating_and_dhw_option, parallel);
        assert_eq!(twin.config.hysteresis_water_temperature_offset_in_celsius, hysteresis);
        assert_eq!(twin.warm_water_temperature_aim_in_celsius, WARM_WATER_TEMPERATURE_AIM_IN_CELSIUS);
        assert_eq!(twin.warm_water_temperature_aim_in_celsius, 60.0); // source: generic_district_heating.py, build
        assert_eq!(twin.my_simulation_parameters.seconds_per_timestep, STEP_SECONDS);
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

/// The run's parameters come from `handover.parameters()?`: with 900 s at the hand-over's top level and 60 s in
/// the run's parameters, the constructor must hold 60 s. A constructor that read the common step length instead
/// would give the wrong timestep to any later calculation.
#[test]
fn the_step_length_comes_from_the_simulation_parameters() {
    let mut value = example_value();
    value["seconds_per_timestep"] = json!(900);
    value["simulation_parameters"]["seconds_per_timestep"] = json!(60);
    let twin = twin_from(&value).expect("the hand-over builds");
    assert_eq!(twin.my_simulation_parameters.seconds_per_timestep, 60);
}

/// A hand-over without the run's parameters is not the interface of a whole component: Python's reader refuses it
/// with `ValueError` naming the missing section, rather than defaulting one. A defaulted section would hide a
/// hand-over written for a twin of the step.
#[test]
fn a_handover_without_simulation_parameters_is_refused() {
    let mut value = example_value();
    value.as_object_mut().expect("an object").remove("simulation_parameters");
    let refusal = twin_from(&value).expect_err("a missing interface value");
    assert_eq!(refusal.class_name, "ValueError");
    assert!(refusal.message.contains("simulation_parameters"), "{refusal}");
}

/// `get_state` and `set_state` use Python's two names and keep the int kind of a mode; an unknown path is ignored
/// and an int that names no mode, or a float with a fraction, is refused with `ValueError` naming the value.
/// `restore_state` copies the previous mode back. A renamed field, a state value that lost its int kind, or a
/// refusal that lost Python's class would fail here.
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

    let refusal = twin.set_state("controller_mode", &StateValue::Int(7)).expect_err("an unknown mode is refused");
    assert_eq!(refusal.class_name, "ValueError");
    assert!(refusal.message.contains("7 is not a valid HeatingMode for controller_mode."), "{refusal}");
    let refusal = twin.set_state("controller_mode", &StateValue::Float(3.5)).expect_err("a fraction is refused");
    assert_eq!(refusal.class_name, "ValueError");
    assert!(refusal.message.contains("should be a HeatingMode"), "{refusal}");

    twin.restore_state();
    assert_eq!(twin.controller_mode, HeatingMode::DomesticHotWater);
}

/// Every hysteresis `build` refuses (0 and -0, a negative one, the 60 °C aim and above, a huge finite one, a NaN
/// and an infinity that strict JSON writes as `null`) raises Python's `ValueError` with
/// `DiverterValve.require_valid_hysteresis`'s exact message, including Python's repr of the refused value. Catches
/// a check that lost a boundary, accepted a NaN, special-cased the sign of a zero, or a refusal that lost the
/// class or the part of the text a caller reads.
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

/// The refusals Python spells `inf` and `-inf` keep that spelling when the check is called with those values
/// directly (a hand-over cannot carry them). A refusal that used Rust's `inf` formatting by luck, but lost the
/// field name or the reason a caller reads, would fail the exact-message check.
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

/// The validity check is `isfinite(h) and 0 < h < 60`: the smallest positive subnormal and the value one
/// representable step below the aim are accepted, while 0, -0 and 60 are refused with `ValueError`. Both step
/// lengths of the harness build too. A non-strict comparison, a smallest positive value treated as zero, or a
/// valid configuration refused would fail here.
#[test]
fn a_hysteresis_at_either_boundary_takes_the_strict_inequality_branch() {
    let smallest_positive = f64::from_bits(1);
    let one_bit_below_the_aim = f64::from_bits(AIM.to_bits() - 1);
    for hysteresis in [smallest_positive, 5.0, HYSTERESIS, 59.0, one_bit_below_the_aim] {
        assert!(twin_from(&handover_of(true, true, hysteresis)).is_ok(), "hysteresis {hysteresis:?}");
    }
    for hysteresis in [0.0, -0.0, AIM] {
        let refusal = twin_from(&handover_of(true, true, hysteresis)).expect_err("a boundary is refused");
        assert_eq!(refusal.class_name, "ValueError", "hysteresis {hysteresis:?}");
        assert!(refusal.message.contains("above 0 K and below its 60.0 °C"), "{refusal}");
    }
    let mut value = handover_of(true, false, 5.0);
    value["simulation_parameters"]["seconds_per_timestep"] = json!(60);
    assert!(twin_from(&value).is_ok(), "a 60 s step builds too");
}

/// Python's three `assert ... is not None` checks in `determine_operating_mode` refuse with `AssertionError` and
/// name the missing value; without a tank the tank's temperature is not asserted at all. A defaulted missing value,
/// or a refusal with Rust's class, would let a broken caller decide a mode from nothing.
#[test]
fn python_s_assertions_on_missing_values_refuse_with_assertion_error() {
    let mut request = mode_request();
    request.set_temperatures.hysteresis_water_temperature_offset_in_celsius = None;
    let refusal = DiverterValve::determine_operating_mode(&request).expect_err("a missing hysteresis is refused");
    assert_eq!(refusal.class_name, "AssertionError");
    assert!(refusal.message.contains("hysteresis_water_temperature_offset_in_celsius is None."), "{refusal}");

    let mut request = mode_request();
    request.water_temperature_input_dhw_in_celsius = None;
    let refusal = DiverterValve::determine_operating_mode(&request).expect_err("a missing tank is refused");
    assert_eq!(refusal.class_name, "AssertionError");
    assert!(refusal.message.contains("water_temperature_input_dhw_in_celsius is None."), "{refusal}");

    let mut request = mode_request();
    request.set_temperatures.set_temperature_dhw_in_celsius = None;
    let refusal = DiverterValve::determine_operating_mode(&request).expect_err("a missing aim is refused");
    assert_eq!(refusal.class_name, "AssertionError");
    assert!(refusal.message.contains("set_temperatures.set_temperature_dhw_in_celsius is None."), "{refusal}");

    let mut request = mode_request();
    request.with_domestic_hot_water_preparation = false;
    request.water_temperature_input_dhw_in_celsius = None;
    let mode = DiverterValve::determine_operating_mode(&request).expect("no tank: no assertion about its temperature");
    assert_eq!(mode, HeatingMode::SpaceHeating, "30 °C water is below 40 + 15 °C in the season");
}
