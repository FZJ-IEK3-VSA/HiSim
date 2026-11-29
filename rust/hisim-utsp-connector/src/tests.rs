//! Unit tests of what the occupancy twin ports beyond the component harness: the warm-water branch's
//! `ZeroDivisionError` and its placeholder, the hand-over as the source of its constants, a strict-JSON `null` in a
//! series, Python's list indexing at and past the end of a series, the refusal of a forecasting hand-over, the bits
//! of unusual series values, and the recorded January-week hand-over's steps.
//!
//! The expected values were recorded from Python's `i_simulate` arithmetic. The harness compares the twin with
//! Python at its boundary; these tests pin the details a harness case would only show as one differing output among
//! eight, or as a refusal among a whole day of steps.

use hisim_twin::{Handover, Outputs, Refusal, StateValue, Step, Twin};
use serde_json::{json, Value};

use crate::configuration::WarmWaterConfig;
use crate::loadprofilegenerator_utsp_connector::{
    warm_water_branch, UtspConnectorTwin, WarmWaterBranchRequest, WarmWaterDefaults, ELECTRICITY_CONSUMPTION_KEY,
    HEATING_BY_DEVICES_KEY, HEATING_BY_RESIDENTS_KEY, NUMBER_OF_RESIDENTS_KEY, WARM_WATER_KEY, WATER_CONSUMPTION_KEY,
};

/// A recorded hand-over of a 900 s January week, with both warm-water inputs unwired.
const EXAMPLE: &str = include_str!("../tests/handover_example.json");

/// The example's two inputs, in the order of its `input_names`.
const INPUT_NAMES: [&str; 2] = ["WarmWaterMassInput", "WarmWaterTemperatureInput"];

/// The example's eight outputs, in the order of its `output_names`.
const OUTPUT_NAMES: [&str; 8] = [
    "NumberOfResidents",
    "HeatingByResidents",
    "HeatingByDevices",
    "ElectricalPowerConsumption",
    "ElectricalEnergyConsumption",
    "WaterConsumption",
    "BodyHeatToBuildingInWatt",
    "ApplianceElectricityNotReleasedIndoorsInWatt",
];

/// A hand-over with two timesteps, both warm-water inputs unwired and the constants Python's configuration gives.
fn small_handover() -> Value {
    json!({
        "twin": "utsp_connector",
        "class": "hisim.components.loadprofilegenerator_utsp_connector.UtspLpgConnector",
        "component_name": "UTSPConnector",
        "config_class": "hisim.components.loadprofilegenerator_utsp_connector.UtspLpgConnectorConfig",
        "config": {},
        "seconds_per_timestep": 900,
        "input_names": INPUT_NAMES,
        "connected_inputs": [false, false],
        "output_names": OUTPUT_NAMES,
        "attributes": {},
        "state_paths": [],
        "state_types": {},
        "number_of_residents": [1.0, 2.0],
        "heating_by_residents": [100.0, 200.0],
        "heating_by_devices": [10.0, 20.0],
        "electricity_consumption": [30.0, 60.0],
        "water_consumption": [0.0, 10.0],
        "warm_water": warm_water(),
        "publishes_a_forecast": false,
    })
}

/// The `warm_water` object `utsp_connector_extra` writes from Python's configuration and module constants.
fn warm_water() -> Value {
    json!({
        "ww_temperature_demand_in_celsius": 45.0,
        "freshwater_temperature_in_celsius": 10.0,
        "temperature_difference_cold_in_kelvin": 6.0,
        "default_ww_temperature_input_in_celsius": 40.45,
        "default_ww_mass_input_in_kg_per_second": 9.3,
        "specific_heat_capacity_of_water_in_joule_per_kg_per_kelvin": 4180.0,
    })
}

/// Python's `HouseholdWarmWaterDemandConfig` temperatures and `PhysicsConfig`'s water heat capacity.
fn config() -> WarmWaterConfig {
    WarmWaterConfig {
        ww_temperature_demand_in_celsius: 45.0,
        freshwater_temperature_in_celsius: 10.0,
        temperature_difference_cold_in_kelvin: 6.0,
        specific_heat_capacity_of_water_in_joule_per_kg_per_kelvin: 4180.0,
    }
}

/// Python's two `DEFAULT_WW_*` constants.
fn defaults() -> WarmWaterDefaults {
    WarmWaterDefaults { default_ww_temperature_input_in_celsius: 40.45, default_ww_mass_input_in_kg_per_second: 9.3 }
}

/// One call of the warm-water branch, with the water draw and the two storage inputs Python reads.
fn request(water_consumption_in_liter: f64, mass: f64, temperature: f64) -> WarmWaterBranchRequest {
    WarmWaterBranchRequest {
        water_consumption_in_liter,
        ww_mass_input_in_kg_per_second: mass,
        ww_temperature_input_in_celsius: temperature,
    }
}

/// Build a twin from a hand-over's JSON value.
fn twin_from(value: &Value) -> Result<UtspConnectorTwin, Refusal> {
    let handover = Handover::parse(&value.to_string()).expect("a readable hand-over");
    UtspConnectorTwin::from_handover(&handover)
}

/// One call of the step, with the two warm-water inputs in the hand-over's order.
fn step(twin: &mut UtspConnectorTwin, timestep: i64, inputs: [f64; 2]) -> Result<Outputs, Refusal> {
    let mut outputs = Outputs::new(OUTPUT_NAMES.len());
    twin.simulate(Step { timestep, force_convergence: false }, &inputs, &mut outputs)?;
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

/// Python raises `ZeroDivisionError` for a zero divisor of either sign, even with an infinite demand, but a NaN or
/// an infinite divisor divides normally. A twin that let Rust's IEEE division handle a zero, or refused a NaN
/// divisor, would disagree with the branch's only observable behaviour.
#[test]
fn the_warm_water_branch_refuses_a_zero_divisor_of_either_sign() {
    let at_return =
        warm_water_branch(&config(), &defaults(), &request(1.0, 0.1, 16.0)).expect_err("the return temperature");
    assert_eq!(at_return.class_name, "ZeroDivisionError");
    assert!(at_return.message.contains("float division by zero"), "{at_return}");

    let mut zero_return = config();
    zero_return.freshwater_temperature_in_celsius = 0.0;
    zero_return.temperature_difference_cold_in_kelvin = 0.0;
    let negative_zero =
        warm_water_branch(&zero_return, &defaults(), &request(1.0, 0.1, -0.0)).expect_err("a -0.0 divisor");
    assert_eq!(negative_zero.class_name, "ZeroDivisionError");

    let mut zero_heat_capacity = config();
    zero_heat_capacity.specific_heat_capacity_of_water_in_joule_per_kg_per_kelvin = 0.0;
    let zero_cp = warm_water_branch(&zero_heat_capacity, &defaults(), &request(1.0, 0.1, 50.0))
        .expect_err("a zero heat capacity makes the divisor zero");
    assert_eq!(zero_cp.class_name, "ZeroDivisionError");

    let infinite_demand = warm_water_branch(&config(), &defaults(), &request(f64::INFINITY, 0.1, 16.0))
        .expect_err("Python checks the divisor before it divides");
    assert_eq!(infinite_demand.class_name, "ZeroDivisionError");

    let above = warm_water_branch(&config(), &defaults(), &request(1.0, 0.1, 50.0)).expect("a positive divisor");
    assert_eq!(above.ww_mass_input_in_kg_per_second.to_bits(), 0.000_285_947_712_418_300_67_f64.to_bits());
    assert_eq!(above.ww_temperature_output_in_celsius, 16.0);
    assert_eq!(above.energy_discharged_in_watt_hour, 40.638_888_888_888_89);
    let below = warm_water_branch(&config(), &defaults(), &request(1.0, 0.1, 0.0)).expect("a negative divisor");
    assert_eq!(below.ww_mass_input_in_kg_per_second.to_bits(), (-0.000_607_638_888_888_888_9_f64).to_bits());

    let infinite = warm_water_branch(&config(), &defaults(), &request(1.0, 0.1, f64::INFINITY))
        .expect("an infinite divisor is no refusal");
    assert_eq!(infinite.ww_mass_input_in_kg_per_second.to_bits(), 0.0_f64.to_bits());
    let not_a_number =
        warm_water_branch(&config(), &defaults(), &request(1.0, 0.1, f64::NAN)).expect("a NaN divisor is no refusal");
    assert!(not_a_number.ww_mass_input_in_kg_per_second.is_nan());
}

/// The placeholder is read when the demand is positive and both inputs are exactly zero (Python's `== 0` also holds
/// for `-0.0`), and not when either is nonzero or the demand is not positive. Python's placeholder mass flow is
/// overwritten by the division, so changing it changes nothing.
#[test]
fn the_warm_water_branch_reads_its_placeholder_only_before_the_storage_publishes() {
    let placeholder = warm_water_branch(&config(), &defaults(), &request(10.0, 0.0, 0.0)).expect("the placeholder");
    assert_eq!(placeholder.ww_temperature_output_in_celsius, 16.0);
    assert_eq!(placeholder.ww_mass_input_in_kg_per_second.to_bits(), 0.003_976_369_007_043_854_f64.to_bits());
    assert_eq!(placeholder.energy_discharged_in_watt_hour, 406.388_888_888_888_9);

    let negative_zeros = warm_water_branch(&config(), &defaults(), &request(10.0, -0.0, -0.0)).expect("-0.0 is zero");
    assert_eq!(
        negative_zeros.ww_mass_input_in_kg_per_second.to_bits(),
        placeholder.ww_mass_input_in_kg_per_second.to_bits()
    );

    let mut other_defaults = defaults();
    other_defaults.default_ww_mass_input_in_kg_per_second = 123.0;
    let overwritten = warm_water_branch(&config(), &other_defaults, &request(10.0, 0.0, 0.0)).expect("overwritten");
    assert_eq!(overwritten.ww_mass_input_in_kg_per_second, placeholder.ww_mass_input_in_kg_per_second);

    let temperature_published = warm_water_branch(&config(), &defaults(), &request(10.0, 0.0, 50.0))
        .expect("the temperature alone stops the placeholder");
    assert_eq!(temperature_published.ww_mass_input_in_kg_per_second.to_bits(), 0.002_859_477_124_183_007_f64.to_bits());
    let mass_published = warm_water_branch(&config(), &defaults(), &request(10.0, 0.1, 0.0))
        .expect("the mass flow alone stops the placeholder");
    assert_eq!(mass_published.ww_mass_input_in_kg_per_second.to_bits(), (-0.006_076_388_888_888_889_f64).to_bits());

    for water in [0.0, -1.0, f64::NAN] {
        let no_demand = warm_water_branch(&config(), &defaults(), &request(water, 0.0, 0.0)).expect("no demand");
        assert_eq!(no_demand.ww_temperature_output_in_celsius, 0.0);
        assert_eq!(no_demand.ww_mass_input_in_kg_per_second.to_bits(), 0.0_f64.to_bits());
        assert_eq!(no_demand.energy_discharged_in_watt_hour.to_bits(), 0.0_f64.to_bits());
    }
}

/// The warm-water constants come from the hand-over, not from literals in the twin: a placeholder supply at the
/// return's temperature refuses the step, a demanded temperature equal to the fresh water's leaves no demand to
/// divide, and a missing constant refuses the hand-over.
#[test]
fn the_warm_water_constants_come_from_the_hand_over() {
    let mut value = small_handover();
    value["connected_inputs"] = json!([true, true]);
    let mut twin = twin_from(&value).expect("builds");
    step(&mut twin, 1, [0.0, 0.0]).expect("the recorded constants give a nonzero divisor");

    value[WARM_WATER_KEY]["default_ww_temperature_input_in_celsius"] = json!(16.0);
    let mut twin = twin_from(&value).expect("builds");
    let error = step(&mut twin, 1, [0.0, 0.0]).expect_err("the placeholder supply is now the return temperature");
    assert_eq!(error.class_name, "ZeroDivisionError");

    value[WARM_WATER_KEY] = warm_water();
    value[WARM_WATER_KEY]["ww_temperature_demand_in_celsius"] = json!(10.0);
    let mut twin = twin_from(&value).expect("builds");
    step(&mut twin, 1, [0.1, 16.0]).expect("the demand is zero, so no division happens");

    value[WARM_WATER_KEY].as_object_mut().expect("an object").remove("freshwater_temperature_in_celsius");
    let error = twin_from(&value).expect_err("a missing constant is not defaulted");
    assert_eq!(error.class_name, "ValueError");
    assert!(error.message.contains("freshwater_temperature_in_celsius"), "{error}");
}

/// Strict JSON writes a NaN as `null`; reading it as 0.0 or as `None` would change the outputs of that timestep. The
/// NaN propagates through exactly the difference and the multiply-then-divide `i_simulate` computes.
#[test]
fn a_null_in_a_series_is_read_as_a_nan() {
    let cases: &[(&str, &[&str])] = &[
        (NUMBER_OF_RESIDENTS_KEY, &["NumberOfResidents"]),
        (HEATING_BY_RESIDENTS_KEY, &["HeatingByResidents", "BodyHeatToBuildingInWatt"]),
        (HEATING_BY_DEVICES_KEY, &["HeatingByDevices", "ApplianceElectricityNotReleasedIndoorsInWatt"]),
        (
            ELECTRICITY_CONSUMPTION_KEY,
            &[
                "ElectricalPowerConsumption",
                "ElectricalEnergyConsumption",
                "ApplianceElectricityNotReleasedIndoorsInWatt",
            ],
        ),
        (WATER_CONSUMPTION_KEY, &["WaterConsumption"]),
    ];
    for (key, nan_outputs) in cases {
        let mut value = small_handover();
        for series in [
            NUMBER_OF_RESIDENTS_KEY,
            HEATING_BY_RESIDENTS_KEY,
            HEATING_BY_DEVICES_KEY,
            ELECTRICITY_CONSUMPTION_KEY,
            WATER_CONSUMPTION_KEY,
        ] {
            value[series] = json!([0.0, 0.0]);
        }
        value[key] = json!([null, 0.0]);
        let mut twin = twin_from(&value).expect("null is a NaN in a series");
        let outputs = step(&mut twin, 0, [0.0, 0.0]).expect("a step with a NaN");
        assert_eq!(outputs.values().iter().filter(|value| value.is_some()).count(), OUTPUT_NAMES.len(), "{key}");
        for name in OUTPUT_NAMES {
            if nan_outputs.contains(&name) {
                assert!(output(&outputs, name).is_nan(), "{key} -> {name}: {outputs:?}");
            } else {
                assert_bits(&outputs, name, 0.0);
            }
        }
    }

    // With the warm-water input wired, a NaN water draw makes the demand NaN, so neither the placeholder nor the
    // division is taken, and the step still publishes all eight outputs.
    let mut value = small_handover();
    value["connected_inputs"] = json!([true, true]);
    value[WATER_CONSUMPTION_KEY] = json!([null, 0.0]);
    let mut twin = twin_from(&value).expect("builds");
    let outputs = step(&mut twin, 0, [0.0, 16.0]).expect("a NaN demand does not divide");
    assert!(output(&outputs, "WaterConsumption").is_nan());
    assert_eq!(outputs.values().iter().filter(|value| value.is_some()).count(), OUTPUT_NAMES.len());
}

/// Python indexes a list past its end with an `IndexError`, and a negative timestep from the series' end. The
/// warm-water branch reads `water_consumption[timestep]` before any output, so a refusal there publishes nothing.
#[test]
fn a_timestep_past_a_series_is_an_index_error_and_negative_timesteps_wrap() {
    for connected in [[false, false], [true, true]] {
        let mut value = small_handover();
        value["connected_inputs"] = json!(connected);
        let mut twin = twin_from(&value).expect("builds");
        let last = step(&mut twin, -1, [0.1, 50.0]).expect("Python's last timestep");
        assert_bits(&last, "NumberOfResidents", 2.0);
        assert_bits(&last, "HeatingByResidents", 200.0);
        assert_bits(&last, "ElectricalEnergyConsumption", 15.0);
        assert_bits(&last, "ApplianceElectricityNotReleasedIndoorsInWatt", 40.0);

        let mut outputs = Outputs::new(OUTPUT_NAMES.len());
        let error = twin
            .simulate(Step { timestep: 2, force_convergence: false }, &[0.1, 50.0], &mut outputs)
            .expect_err("past the end");
        assert_eq!(error.class_name, "IndexError");
        let key = if connected[0] { WATER_CONSUMPTION_KEY } else { NUMBER_OF_RESIDENTS_KEY };
        assert!(error.message.contains(key), "{error}");
        assert!(outputs.values().iter().all(Option::is_none), "nothing is published on a refusal");
        let error = step(&mut twin, -3, [0.1, 50.0]).expect_err("before the start");
        assert_eq!(error.class_name, "IndexError");
    }
}

/// Predictive control writes a 24 h electricity forecast into the simulation repository every step, which a twin
/// cannot reach. Its hand-over must be refused at construction with Python's `NotImplementedError`.
#[test]
fn a_handover_that_publishes_a_forecast_is_refused() {
    for mut value in [small_handover(), serde_json::from_str(EXAMPLE).expect("the recorded example is JSON")] {
        value["publishes_a_forecast"] = json!(true);
        let refusal = twin_from(&value).expect_err("a forecasting occupancy is refused");
        assert_eq!(refusal.class_name, "NotImplementedError");
        assert!(refusal.message.contains("forecast"), "{refusal}");
        value["publishes_a_forecast"] = json!(false);
        assert!(twin_from(&value).is_ok(), "an occupancy without a forecast builds");
    }
}

/// The recorded January-week hand-over's first, a middle and the last timestep, as Python published them. This also
/// checks that all eight outputs are set and that the energy divides after multiplying by the step length.
#[test]
fn the_recorded_handover_gives_the_recorded_steps() {
    let handover = Handover::parse(EXAMPLE).expect("parses");
    let mut twin = UtspConnectorTwin::from_handover(&handover).expect("builds");
    for (timestep, electricity, energy, device_heat) in [
        (0, 179.022_634_535_570_03, 44.755_658_633_892_51, 179.022_634_535_570_03),
        (100, 131.488_230_474_727_71, 32.872_057_618_681_93, 131.488_230_474_727_71),
        (671, 97.252_602_471_112_85, 24.313_150_617_778_213, 97.252_602_471_112_85),
    ] {
        let outputs = step(&mut twin, timestep, [0.0, 0.0]).expect("a recorded step");
        assert_eq!(outputs.values().iter().filter(|value| value.is_some()).count(), OUTPUT_NAMES.len());
        assert_bits(&outputs, "NumberOfResidents", 2.0);
        assert_bits(&outputs, "HeatingByResidents", 200.0);
        assert_bits(&outputs, "HeatingByDevices", device_heat);
        assert_bits(&outputs, "ElectricalPowerConsumption", electricity);
        assert_bits(&outputs, "ElectricalEnergyConsumption", energy);
        assert_bits(&outputs, "WaterConsumption", 0.0);
        assert_bits(&outputs, "BodyHeatToBuildingInWatt", 200.0);
        assert_bits(&outputs, "ApplianceElectricityNotReleasedIndoorsInWatt", 0.0);
    }
}

/// The five series' values, the difference, the multiply-then-divide energy and the body heat's second read keep
/// IEEE semantics on values Python would never compute in a real run: negative zeros, subnormals, an overflow to
/// infinity and a NaN. The expected rows were recorded from Python's `i_simulate` at 900 s steps.
#[test]
fn unusual_series_values_keep_pythons_bits() {
    let mut value = small_handover();
    value[NUMBER_OF_RESIDENTS_KEY] = json!([-0.0, 1.7e308, 5e-324, -0.0, null, -12.5, 1e-300, 123456789.12345679]);
    value[HEATING_BY_RESIDENTS_KEY] = json!([0.0, -1.7e308, -5e-324, 0.0, 12.5, 123456789.12345679, 1e-300, 1.7e308]);
    value[HEATING_BY_DEVICES_KEY] = json!([0.0, -1.7e308, -5e-324, 0.0, 12.5, 123456789.12345679, 1e-300, -1.7e308]);
    value[ELECTRICITY_CONSUMPTION_KEY] = json!([-0.0, 1.7e308, 5e-324, -0.0, null, -12.5, 1e-300, 123456789.12345679]);
    value[WATER_CONSUMPTION_KEY] = json!([0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]);
    let mut twin = twin_from(&value).expect("builds");

    let expected: &[[f64; 8]] = &[
        [-0.0_f64, 0.0_f64, 0.0_f64, -0.0_f64, -0.0_f64, 0.0_f64, 0.0_f64, -0.0_f64],
        [1.7e308_f64, -1.7e308_f64, -1.7e308_f64, 1.7e308_f64, f64::INFINITY, 0.0_f64, -1.7e308_f64, f64::INFINITY],
        [5e-324_f64, -5e-324_f64, -5e-324_f64, 5e-324_f64, 0.0_f64, 0.0_f64, -5e-324_f64, 1e-323_f64],
        [-0.0_f64, 0.0_f64, 0.0_f64, -0.0_f64, -0.0_f64, 0.0_f64, 0.0_f64, -0.0_f64],
        [f64::NAN, 12.5_f64, 12.5_f64, f64::NAN, f64::NAN, 0.0_f64, 12.5_f64, f64::NAN],
        [
            -12.5_f64,
            123456789.12345679_f64,
            123456789.12345679_f64,
            -12.5_f64,
            -3.125_f64,
            0.0_f64,
            123456789.12345679_f64,
            -123456801.62345679_f64,
        ],
        [1e-300_f64, 1e-300_f64, 1e-300_f64, 1e-300_f64, 2.5e-301_f64, 0.0_f64, 1e-300_f64, 0.0_f64],
        [
            123456789.12345679_f64,
            1.7e308_f64,
            -1.7e308_f64,
            123456789.12345679_f64,
            30864197.280864198_f64,
            0.0_f64,
            1.7e308_f64,
            1.7e308_f64,
        ],
    ];
    for (timestep, row) in expected.iter().enumerate() {
        let outputs = step(&mut twin, timestep as i64, [0.0, 0.0]).expect("a step with unusual values");
        for (name, want) in OUTPUT_NAMES.iter().zip(row) {
            assert_bits(&outputs, name, *want);
        }
    }
}

/// The step holds no state and ignores `force_convergence`: repeated and forced passes with any warm-water inputs
/// give the same eight outputs, save, restore and state paths do nothing, and an unwired mass input skips the branch
/// even where a wired one would refuse.
#[test]
fn the_step_is_stateless_and_only_the_mass_inputs_wiring_selects_the_branch() {
    let mut value = small_handover();
    value["connected_inputs"] = json!([true, true]);
    let handover = Handover::parse(&value.to_string()).expect("parses");
    let mut twin = UtspConnectorTwin::from_handover(&handover).expect("builds");
    let mut free = Outputs::new(OUTPUT_NAMES.len());
    twin.simulate(Step { timestep: 1, force_convergence: false }, &[0.1, 50.0], &mut free).expect("a free pass");
    twin.save_state();
    let mut forced = Outputs::new(OUTPUT_NAMES.len());
    twin.simulate(Step { timestep: 1, force_convergence: true }, &[f64::INFINITY, f64::NAN], &mut forced)
        .expect("a forced pass");
    twin.restore_state();
    let mut again = Outputs::new(OUTPUT_NAMES.len());
    twin.simulate(Step { timestep: 1, force_convergence: false }, &[-0.0, -1.7e308], &mut again)
        .expect("a restored pass");
    for (have, want) in forced.values().iter().zip(free.values()).chain(again.values().iter().zip(free.values())) {
        assert_eq!(have.map(f64::to_bits), want.map(f64::to_bits), "a pass left a value behind");
    }
    assert!(twin.get_state().is_empty());
    assert!(twin.set_state("state.no_such_field", &StateValue::Float(1.0)).is_ok());

    let mut unwired = small_handover();
    unwired["connected_inputs"] = json!([false, true]);
    let mut twin = twin_from(&unwired).expect("builds");
    let outputs = step(&mut twin, 1, [0.1, 16.0]).expect("an unwired mass input skips the zero divisor");
    assert_bits(&outputs, "ElectricalPowerConsumption", 60.0);
    let mut wired = small_handover();
    wired["connected_inputs"] = json!([true, true]);
    let mut twin = twin_from(&wired).expect("builds");
    assert_eq!(
        step(&mut twin, 1, [0.1, 16.0]).expect_err("a wired mass input divides").class_name,
        "ZeroDivisionError"
    );
}
