//! Unit tests of what the PV system twin ports beyond the component harness: the two answers of
//! `released_heat_in_watt`, a strict-JSON `null` in a series, the refusal of a forecasting hand-over, Python's list
//! indexing at and past the end of a series, and the bits of the products and differences on unusual ratios.
//!
//! The first-step values of the recorded hand-over come from Python on that hand-over; the harness replays the
//! traces, while these tests pin the details a harness case would only show as one differing output among seven.

use hisim_component::{Component, Handover, Outputs, Refusal, StateValue, Step};
use serde_json::{json, Value};

use crate::pv_system::{
    released_heat_in_watt, PvSystemTwin, AC_POWER_RATIOS_KEY, DC_POWER_RATIOS_KEY, SOLAR_POWER_RATIOS_KEY,
};

/// A recorded hand-over of a 900 s June week, in an unheated space without predictive control.
const EXAMPLE: &str = include_str!("../tests/handover_example.json");

/// The example's seven outputs, in the order of its `output_names`.
const OUTPUT_NAMES: [&str; 7] = [
    "ElectricityOutput",
    "ElectricityEnergyOutput",
    "SolarPowerOnModulesInWatt",
    "DcPowerInWatt",
    "ModuleLossInWatt",
    "HeatToHeatedZoneInWatt",
    "HeatLossInWatt",
];

/// A short hand-over with three series of ratios, a 10 kWp array in an unheated space and 900 s steps.
fn small_handover() -> Value {
    json!({
        "twin": "pv_system",
        "class": "hisim.components.generic_pv_system.PVSystem",
        "component_name": "PVSystem",
        "config_class": "hisim.components.generic_pv_system.config.PVSystemConfig",
        "config": {},
        "seconds_per_timestep": 900,
        "input_names": [
            "TemperatureOutside", "DirectNormalIrradiance", "DirectNormalIrradianceExtra",
            "DiffuseHorizontalIrradiance", "GlobalHorizontalIrradiance", "Azimuth",
            "ApparentZenith", "WindSpeed"
        ],
        "connected_inputs": [true, true, true, true, true, true, true, true],
        "output_names": OUTPUT_NAMES,
        "attributes": {"peak_power_in_watt": 10000.0},
        "state_paths": [],
        "state_types": {},
        "ac_power_ratios_for_all_timesteps_output": [0.5, 0.0],
        "dc_power_ratios_for_all_timesteps": [0.6, 0.0],
        "solar_power_ratios_for_all_timesteps": [4.6, 0.0],
        "releases_into_heated_zone": false,
        "publishes_a_forecast": false,
    })
}

/// Build a twin from a hand-over's JSON value.
fn twin_from(value: &Value) -> Result<PvSystemTwin, Refusal> {
    let handover = Handover::parse(&value.to_string()).expect("a readable hand-over");
    PvSystemTwin::from_handover(&handover)
}

/// One call of the step with eight unconnected weather inputs, in the harness's order.
fn step(twin: &mut PvSystemTwin, timestep: i64) -> Result<Outputs, Refusal> {
    let mut outputs = Outputs::new(OUTPUT_NAMES.len());
    twin.simulate(Step { timestep, force_convergence: false }, &[0.0; 8], &mut outputs)?;
    Ok(outputs)
}

/// The value of one output by its Python name.
fn output(outputs: &Outputs, name: &str) -> f64 {
    let index = OUTPUT_NAMES.iter().position(|candidate| *candidate == name).expect("a declared output");
    outputs.values()[index].expect("the step set it")
}

/// Assert that an output holds Python's exact float, including the sign of a zero.
fn assert_bits(outputs: &Outputs, name: &str, expected: f64) {
    assert_eq!(output(outputs, name).to_bits(), expected.to_bits(), "{name}");
}

/// The inverter's loss goes to one output or the other; the unused one is Python's positive 0.0, and the loss keeps
/// the sign of its zero. A branch on the wrong location, or a `-0.0` written for the unused output, would fail.
#[test]
fn released_heat_in_watt_follows_the_location() {
    assert_eq!(released_heat_in_watt(true, 120.0), (120.0, 0.0));
    assert_eq!(released_heat_in_watt(false, 120.0), (0.0, 120.0));
    let (heated, lost) = released_heat_in_watt(true, -0.0);
    assert_eq!(heated.to_bits(), (-0.0_f64).to_bits());
    assert_eq!(lost.to_bits(), 0.0_f64.to_bits());
    let (heated, lost) = released_heat_in_watt(false, -0.0);
    assert_eq!(heated.to_bits(), 0.0_f64.to_bits());
    assert_eq!(lost.to_bits(), (-0.0_f64).to_bits());
    assert!(released_heat_in_watt(true, f64::NAN).0.is_nan());
}

/// Strict JSON writes a NaN as `null`; reading it as 0.0, as `None`, or refusing the hand-over would change every
/// output of that timestep. The NaN propagates through exactly the products and differences `i_simulate` computes.
#[test]
fn a_null_in_a_series_is_read_as_a_nan() {
    for (key, product) in [
        (AC_POWER_RATIOS_KEY, "ElectricityOutput"),
        (DC_POWER_RATIOS_KEY, "DcPowerInWatt"),
        (SOLAR_POWER_RATIOS_KEY, "SolarPowerOnModulesInWatt"),
    ] {
        let mut value = small_handover();
        // Only the series under test holds a NaN at timestep 0; the other two hold 0.0, so every NaN in an
        // output comes from that one ratio through the product and the differences Python computes.
        for other in [AC_POWER_RATIOS_KEY, DC_POWER_RATIOS_KEY, SOLAR_POWER_RATIOS_KEY] {
            value[other] = json!([0.0, 0.0]);
        }
        value[key] = json!([null, 0.0]);
        let mut twin = twin_from(&value).expect("null is a ratio");
        let outputs = step(&mut twin, 0).expect("a step");
        assert!(output(&outputs, product).is_nan(), "{key}: {outputs:?}");
        if key == AC_POWER_RATIOS_KEY {
            assert!(output(&outputs, "ElectricityEnergyOutput").is_nan());
            assert!(output(&outputs, "HeatLossInWatt").is_nan());
            assert_bits(&outputs, "HeatToHeatedZoneInWatt", 0.0);
            assert_bits(&outputs, "ModuleLossInWatt", 0.0);
        } else if key == DC_POWER_RATIOS_KEY {
            assert!(output(&outputs, "HeatLossInWatt").is_nan());
            assert!(output(&outputs, "ModuleLossInWatt").is_nan());
            assert_bits(&outputs, "ElectricityEnergyOutput", 0.0);
        } else {
            assert!(output(&outputs, "ModuleLossInWatt").is_nan());
            assert_bits(&outputs, "HeatLossInWatt", 0.0);
            assert_bits(&outputs, "ElectricityEnergyOutput", 0.0);
        }
        assert_eq!(outputs.values().iter().filter(|value| value.is_some()).count(), OUTPUT_NAMES.len());
    }
}

/// Predictive control publishes a rolling forecast into the simulation repository every step, which a twin cannot
/// reach. The hand-over must be refused at construction with Python's `NotImplementedError`, not stepped without it.
#[test]
fn a_handover_that_publishes_a_forecast_is_refused() {
    let mut value: Value = serde_json::from_str(EXAMPLE).expect("the recorded example is JSON");
    value["publishes_a_forecast"] = json!(true);
    let refusal = twin_from(&value).expect_err("a forecasting PV system is refused");
    assert_eq!(refusal.class_name, "NotImplementedError");
    assert!(refusal.message.contains("forecast"), "{refusal}");
    value["publishes_a_forecast"] = json!(false);
    assert!(twin_from(&value).is_ok(), "a PV system without a forecast builds");
}

/// A recorded June-week hand-over's first and a daylight step, as Python published them. This also checks that all
/// seven outputs are set and that the energy divides after multiplying, as `i_simulate` writes it.
#[test]
fn the_recorded_handover_gives_the_recorded_steps() {
    let handover = Handover::parse(EXAMPLE).expect("parses");
    let mut twin = PvSystemTwin::from_handover(&handover).expect("builds");
    let night = step(&mut twin, 0).expect("a step");
    assert_eq!(night.values().iter().filter(|value| value.is_some()).count(), OUTPUT_NAMES.len());
    assert_bits(&night, "ElectricityOutput", -2.3031818181818178);
    assert_bits(&night, "ElectricityEnergyOutput", -0.5757954545454544);
    assert_bits(&night, "SolarPowerOnModulesInWatt", 0.0);
    assert_bits(&night, "DcPowerInWatt", 0.0);
    assert_bits(&night, "ModuleLossInWatt", 0.0);
    assert_bits(&night, "HeatToHeatedZoneInWatt", 0.0);
    assert_bits(&night, "HeatLossInWatt", 2.3031818181818178);

    let noon = step(&mut twin, 40).expect("a step");
    assert_bits(&noon, "ElectricityOutput", 10454.163646891167);
    assert_bits(&noon, "ElectricityEnergyOutput", 2613.540911722792);
    assert_bits(&noon, "SolarPowerOnModulesInWatt", 49986.141109794065);
    assert_bits(&noon, "DcPowerInWatt", 10692.027884151224);
    assert_bits(&noon, "ModuleLossInWatt", 39294.11322564284);
    assert_bits(&noon, "HeatToHeatedZoneInWatt", 0.0);
    assert_bits(&noon, "HeatLossInWatt", 237.86423726005705);
}

/// Python indexes a list past its end with an `IndexError`, and a negative timestep from the series' end. A twin
/// that panicked, refused with another class or published outputs before refusing would fail here.
#[test]
fn a_timestep_past_a_series_is_an_index_error_and_negative_timesteps_wrap() {
    let mut value = small_handover();
    value[AC_POWER_RATIOS_KEY] = json!([0.0, 0.5, 0.25]);
    value[DC_POWER_RATIOS_KEY] = json!([0.0, 0.0, 0.0]);
    value[SOLAR_POWER_RATIOS_KEY] = json!([0.0, 0.0, 0.0]);
    let mut twin = twin_from(&value).expect("builds");
    let last = step(&mut twin, -1).expect("Python's last timestep");
    assert_bits(&last, "ElectricityOutput", 2500.0);

    let mut outputs = Outputs::new(OUTPUT_NAMES.len());
    let error = twin
        .simulate(Step { timestep: 3, force_convergence: false }, &[0.0; 8], &mut outputs)
        .expect_err("past the end");
    assert_eq!(error.class_name, "IndexError");
    assert!(error.message.contains(AC_POWER_RATIOS_KEY), "{error}");
    assert!(outputs.values().iter().all(Option::is_none), "nothing is published on a refusal");
    let error = step(&mut twin, -4).expect_err("before the start");
    assert_eq!(error.class_name, "IndexError");
}

/// The products, the two differences and the energy keep IEEE semantics on ratios Python would never compute in a
/// real run: a negative zero, a subnormal, an overflow to infinity and `inf - inf`. The expected values were
/// recorded from Python's `i_simulate` arithmetic at a peak power of 10000 W and 900 s steps.
#[test]
fn unusual_ratios_keep_pythons_bits() {
    let mut value = small_handover();
    value[AC_POWER_RATIOS_KEY] = json!([0.5, -0.0, 1e300, 5e-324, 1.0, -1.7e308]);
    value[DC_POWER_RATIOS_KEY] = json!([0.6, 0.0, 1e300, 5e-324, -0.0, 1.7e308]);
    value[SOLAR_POWER_RATIOS_KEY] = json!([4.6, 0.0, 1e300, 0.0, 0.0, 1.7e308]);
    let mut twin = twin_from(&value).expect("builds");

    let normal = step(&mut twin, 0).expect("a step");
    assert_bits(&normal, "ElectricityOutput", 5000.0);
    assert_bits(&normal, "DcPowerInWatt", 6000.0);
    assert_bits(&normal, "SolarPowerOnModulesInWatt", 46000.0);
    assert_bits(&normal, "HeatLossInWatt", 1000.0);
    assert_bits(&normal, "ModuleLossInWatt", 40000.0);
    assert_bits(&normal, "ElectricityEnergyOutput", 1250.0);

    let negative_zero = step(&mut twin, 1).expect("a step");
    assert_bits(&negative_zero, "ElectricityOutput", -0.0);
    assert_bits(&negative_zero, "ElectricityEnergyOutput", -0.0);
    assert_bits(&negative_zero, "HeatLossInWatt", 0.0);
    assert_bits(&negative_zero, "HeatToHeatedZoneInWatt", 0.0);

    let huge = step(&mut twin, 2).expect("a step");
    assert_bits(&huge, "ElectricityOutput", 1.0000000000000001e304);
    assert_bits(&huge, "DcPowerInWatt", 1.0000000000000001e304);
    assert_bits(&huge, "SolarPowerOnModulesInWatt", 1.0000000000000001e304);
    assert_bits(&huge, "HeatLossInWatt", 0.0);
    assert_bits(&huge, "ModuleLossInWatt", 0.0);
    assert_bits(&huge, "ElectricityEnergyOutput", 2.5e303);

    let subnormal = step(&mut twin, 3).expect("a step");
    assert_bits(&subnormal, "ElectricityOutput", 4.9407e-320);
    assert_bits(&subnormal, "ElectricityEnergyOutput", 1.235e-320);
    assert_bits(&subnormal, "ModuleLossInWatt", -4.9407e-320);

    let dc_zero = step(&mut twin, 4).expect("a step");
    assert_bits(&dc_zero, "DcPowerInWatt", -0.0);
    assert_bits(&dc_zero, "HeatLossInWatt", -10000.0);
    assert_bits(&dc_zero, "ModuleLossInWatt", 0.0);
    assert_bits(&dc_zero, "ElectricityEnergyOutput", 2500.0);

    let overflow = step(&mut twin, 5).expect("a step");
    assert_bits(&overflow, "ElectricityOutput", f64::NEG_INFINITY);
    assert_bits(&overflow, "DcPowerInWatt", f64::INFINITY);
    assert_bits(&overflow, "SolarPowerOnModulesInWatt", f64::INFINITY);
    assert_bits(&overflow, "HeatLossInWatt", f64::INFINITY);
    assert!(output(&overflow, "ModuleLossInWatt").is_nan(), "inf - inf");
    assert_bits(&overflow, "ElectricityEnergyOutput", f64::NEG_INFINITY);
}

/// The step holds no state, reads no input and ignores `force_convergence`: repeated and forced passes with any
/// weather values give the same seven outputs, and save, restore and state paths do nothing.
#[test]
fn the_step_is_stateless_and_ignores_inputs_and_forced_passes() {
    let handover = Handover::parse(EXAMPLE).expect("parses");
    let mut twin = PvSystemTwin::from_handover(&handover).expect("builds");
    let mut free = Outputs::new(OUTPUT_NAMES.len());
    twin.simulate(Step { timestep: 40, force_convergence: false }, &[0.0; 8], &mut free).expect("a free pass");
    twin.save_state();
    let mut forced = Outputs::new(OUTPUT_NAMES.len());
    twin.simulate(
        Step { timestep: 40, force_convergence: true },
        &[f64::NAN, 1.0e300, -0.0, 25.0, 900.0, 180.0, 45.0, 3.5],
        &mut forced,
    )
    .expect("a forced pass");
    twin.restore_state();
    let mut again = Outputs::new(OUTPUT_NAMES.len());
    twin.simulate(Step { timestep: 40, force_convergence: false }, &[0.0; 8], &mut again).expect("a restored pass");
    for (have, want) in forced.values().iter().zip(free.values()).chain(again.values().iter().zip(free.values())) {
        assert_eq!(have.map(f64::to_bits), want.map(f64::to_bits), "a pass left a value behind");
    }
    assert!(twin.get_state().is_empty());
    assert!(twin.set_state("state.no_such_field", &StateValue::Float(1.0)).is_ok());
}
