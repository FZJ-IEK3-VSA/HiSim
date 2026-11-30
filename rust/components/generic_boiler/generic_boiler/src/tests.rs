//! Unit tests of the boiler's laws: the sourced efficiency curve and its size law, the burner band on the fuel's
//! reported basis, the pump's water law, the burner's minimum times and state, a step's heat and energy bookkeeping,
//! Python's two float spellings and every refusal's class and the part of its message a caller reads.
//!
//! Every hand-over is built from the recorded example's shape with round inputs (10 kW, 5 K, 80 °C, 900 s): every
//! float a test depends on is overwritten with a round one. Expected values are worked out here from the law the
//! function implements and from the constants Python's code states, each with its `// source:`. Bit-for-bit agreement
//! with Python on whole configurations - every fuel's curve, band, pump and times - is the harness's job:
//! `tests/rust_twins/test_generic_boiler.py` steps the same cases live and replays recorded traces.

use hisim_component::{Component, Handover, Outputs, Refusal, StateValue, Step};
use serde_json::{json, Value};

use crate::generic_boiler::{
    python_fixed4, python_g, BoilerEfficiencySources, BoilerType, BurnerModulation, BurnerRequest, BurnerState,
    BurnerTimes, CombustionEfficiencyCurve, CurveRequest, GenericBoilerTwin,
};
use crate::loadtypes::LoadTypes;
use crate::pumps::{ControllerLiftPump, OperatingPointRequest, PumpSizingRequest};

/// A recorded whole-component hand-over's shape. Only its port lists and configuration keys are read here; every
/// float a test depends on is overwritten with a round input by [`handover_text`].
const EXAMPLE: &str = include_str!("../tests/handover_example.json");

/// The round maximal burner power of every test hand-over and curve request, in W.
const MAXIMAL_POWER_IN_WATT: f64 = 10_000.0;
/// The round lift the pump is sized for at that power, in K.
const MINIMAL_LIFT_IN_KELVIN: f64 = 5.0;
/// The boiler's maximal supply temperature, in °C.
const MAXIMAL_FLOW_TEMPERATURE_IN_CELSIUS: f64 = 80.0; // source: hisim/components/generic_boiler.py GenericBoilerConfig.maximal_flow_temperature_in_celsius
/// The step length of the recorded example, in s.
const STEP_IN_SECONDS: i64 = 900;

/// Water's specific heat capacity, in J/(kg K).
const WATER_CP_IN_J_PER_KG_K: f64 = 4180.0; // source: hisim/hydronics.py PumpedWater.SPECIFIC_HEAT_IN_JOULE_PER_KG_PER_KELVIN
/// Joules in one watt hour, in J/Wh.
const JOULES_PER_WATT_HOUR_IN_J: f64 = 3.6e3; // source: hisim/hydronics.py UnitConversion.JOULES_PER_WATT_HOUR

/// The current condensing gas fiche's full-load efficiency, on the GCV, at the 80/60 °C test.
const GAS_ETA_100: f64 = 0.877; // source: Viessmann Vitodens 200-W B2HF 11 product fiche, Python's BoilerEfficiencySources.VITODENS_200W_B2HF_11
/// The same fiche's efficiency at 30 % load on a 30 °C return, on the GCV.
const GAS_ETA_30: f64 = 0.978; // source: Viessmann Vitodens 200-W B2HF 11 product fiche, Python's BoilerEfficiencySources.VITODENS_200W_B2HF_11
/// The condensing gas gain per kelvin below the full-load test return, on the GCV.
const GAS_GAIN_PER_KELVIN: f64 = 0.0030; // source: hisim/components/generic_boiler.py BoilerEfficiencySources.CONDENSING_GAS_GAIN_ON_GROSS_BASIS_PER_KELVIN
/// The full-load test's return temperature, in °C.
const FULL_LOAD_TEST_RETURN_IN_C: f64 = 60.0; // source: hisim/components/generic_boiler.py CombustionEfficiencyCurve.RETURN_TEMPERATURE_AT_FULL_LOAD_TEST_IN_CELSIUS
/// The part-load test's return temperature, in °C.
const PART_LOAD_TEST_RETURN_IN_C: f64 = 30.0; // source: hisim/components/generic_boiler.py CombustionEfficiencyCurve.RETURN_TEMPERATURE_AT_PART_LOAD_TEST_IN_CELSIUS
/// The part-load test's load ratio.
const PART_LOAD_TEST_RATIO: f64 = 0.3; // source: hisim/components/generic_boiler.py CombustionEfficiencyCurve.PART_LOAD_TEST_RATIO
/// The weight of eta_30 in the active-mode seasonal efficiency.
const SEASONAL_WEIGHT_OF_PART_LOAD: f64 = 0.85; // source: Commission communication 2014/C 207/02 point 4.3(a), Python's SEASONAL_WEIGHT_OF_PART_LOAD
/// The weight of eta_100 in the active-mode seasonal efficiency.
const SEASONAL_WEIGHT_OF_FULL_LOAD: f64 = 0.15; // source: Commission communication 2014/C 207/02 point 4.3(a), Python's SEASONAL_WEIGHT_OF_FULL_LOAD
/// The correction the regulations subtract from the active-mode efficiency.
const CONTROL_CORRECTION: f64 = 0.03; // source: hisim/components/generic_boiler.py BoilerEfficiencySources.TEMPERATURE_CONTROL_CORRECTION

/// IWU 2002's 1970s gas standard row, full-load and 30 %-load efficiencies on the NCV at 20 kW.
const IWU_GAS_STANDARD_1970S_ETA_100: f64 = 0.85; // source: IWU 2002 Tab. 2 eta_k,70; Python's IWU_GAS_STANDARD_1970S
const IWU_GAS_STANDARD_1970S_ETA_30: f64 = 0.80; // source: IWU 2002 Tab. 3 eta_30%; Python's IWU_GAS_STANDARD_1970S
/// IWU 2002 eq. 2-1's constant term and its coefficient of lg(P_n / 1 kW).
const SIZE_LAW_OFFSET: f64 = -0.0195; // source: IWU 2002 eq. 2-1, Python's BoilerEfficiencySources.SIZE_LAW_OFFSET
const SIZE_LAW_SLOPE: f64 = 0.015; // source: IWU 2002 eq. 2-1, Python's BoilerEfficiencySources.SIZE_LAW_SLOPE_PER_DECADE_OF_KILOWATT

/// Gas's gross and net calorific values, in J/m³, in `PhysicsConfig`'s own number-times-power-of-ten order.
const GAS_GCV_IN_J_PER_M3: f64 = 39.819 * 1e6; // source: hisim/components/configuration.py PhysicsConfig.GAS higher_heating_value_in_joule_per_m3
const GAS_NCV_IN_J_PER_M3: f64 = 35.895 * 1e6; // source: hisim/components/configuration.py PhysicsConfig.GAS lower_heating_value_in_joule_per_m3
/// Oil's gross and net calorific values, in J/m³.
const OIL_GCV_IN_J_PER_M3: f64 = 37.682 * 1e9; // source: hisim/components/configuration.py PhysicsConfig.OIL higher_heating_value_in_joule_per_m3
const OIL_NCV_IN_J_PER_M3: f64 = 35.358 * 1e9; // source: hisim/components/configuration.py PhysicsConfig.OIL lower_heating_value_in_joule_per_m3
/// Hydrogen's gross and net calorific values, in J/m³: its curve comes from gas, its fuel ratio is its own.
const HYDROGEN_GCV_IN_J_PER_M3: f64 = 12.745 * 1e6; // source: hisim/components/configuration.py PhysicsConfig.GREEN_HYDROGEN higher_heating_value_in_joule_per_m3
const HYDROGEN_NCV_IN_J_PER_M3: f64 = 10.783 * 1e6; // source: hisim/components/configuration.py PhysicsConfig.GREEN_HYDROGEN lower_heating_value_in_joule_per_m3
/// The solid fuels' sourced gross-over-net ratios.
const PELLETS_GROSS_OVER_NET: f64 = 18.89 / 17.52; // source: hisim/components/generic_boiler.py BoilerEfficiencySources.PELLETS_GROSS_OVER_NET
const WOOD_CHIPS_GROSS_OVER_NET: f64 = 17000.0 / 15522.0; // source: hisim/components/generic_boiler.py BoilerEfficiencySources.WOOD_CHIPS_GROSS_OVER_NET

/// A hand-over of the example's shape with round inputs, its name and both step lengths set, and changes applied.
fn handover_text(changes: &[(&str, Value)], seconds: i64) -> String {
    let mut handover: Value = serde_json::from_str(EXAMPLE).expect("the recorded example parses");
    handover["component_name"] = json!("Boiler");
    handover["config"]["component_id"]["name"] = json!("Boiler");
    handover["config"]["maximal_thermal_power_in_watt"] = json!(MAXIMAL_POWER_IN_WATT);
    handover["config"]["minimal_lift_at_maximal_power_in_kelvin"] = json!(MINIMAL_LIFT_IN_KELVIN);
    handover["seconds_per_timestep"] = json!(seconds);
    handover["simulation_parameters"]["seconds_per_timestep"] = json!(seconds);
    for (key, value) in changes {
        handover["config"][*key] = value.clone();
    }
    handover.to_string()
}

/// Build the whole component from the example's shape and the given changes.
fn build(changes: &[(&str, Value)], seconds: i64) -> Result<GenericBoilerTwin, Refusal> {
    let text = handover_text(changes, seconds);
    let handover = Handover::parse(&text).expect("the changed hand-over parses");
    GenericBoilerTwin::from_handover(&handover)
}

/// Assert that two floats have exactly the same bits: a law's operation order, not agreement with Python.
fn assert_same_bits(got: f64, expected: f64, label: &str) {
    assert_eq!(got.to_bits(), expected.to_bits(), "{label}: {got:?} against the law's {expected:?}");
}

/// A curve request for a round 10 kW current condensing gas boiler, with no stated seasonal efficiency.
fn gas_request() -> CurveRequest {
    CurveRequest {
        energy_carrier: LoadTypes::Gas,
        boiler_type: BoilerType::Condensing,
        installation_year: None,
        maximal_power_in_watt: MAXIMAL_POWER_IN_WATT,
        seasonal_efficiency: None,
    }
}

/// Set one input of a step by its port's name.
fn set_input(handover: &Handover, values: &mut [f64], name: &str, value: f64) {
    let index = handover.input_names.iter().position(|candidate| candidate.as_str() == name).expect("declared");
    values[index] = value;
}

/// Run one step with a plausible round command and the named input changes, returning every output by name order.
fn simulate(handover: &Handover, twin: &mut GenericBoilerTwin, changes: &[(&str, f64)]) -> Result<Vec<f64>, Refusal> {
    let mut values = vec![0.0; handover.input_names.len()];
    for (name, value) in [
        ("ControlSignal", 1.0),
        ("OperatingMode", 1.0),
        ("TemperatureDelta", 15.0),
        ("SupplyTemperatureSetForDHWInCelsius", 70.0),
        ("RequestedPartLoadRatioDhw", 1.0),
        ("RequestedPartLoadRatioSh", 1.0),
        ("WaterInputTemperatureSh", 40.0),
        ("WaterInputTemperatureDhw", 50.0),
    ] {
        set_input(handover, &mut values, name, value);
    }
    for (name, value) in changes {
        set_input(handover, &mut values, name, *value);
    }
    let mut outputs = Outputs::new(handover.output_names.len());
    twin.simulate(Step { timestep: 0, force_convergence: false }, &values, &mut outputs)?;
    Ok(outputs.values().iter().map(|value| value.expect("every output is set")).collect())
}

/// One fresh boiler's step, built with the named configuration changes and run with the named input changes.
fn step_outputs(config_changes: &[(&str, Value)], input_changes: &[(&str, f64)]) -> (Handover, Vec<f64>) {
    let text = handover_text(config_changes, STEP_IN_SECONDS);
    let handover = Handover::parse(&text).expect("the changed hand-over parses");
    let mut twin = GenericBoilerTwin::from_handover(&handover).expect("a valid construction");
    let outputs = simulate(&handover, &mut twin, input_changes).expect("a valid step");
    (handover, outputs)
}

/// Read one output of a step by its port's name.
fn output(handover: &Handover, values: &[f64], name: &str) -> f64 {
    let index = handover.output_names.iter().position(|candidate| candidate.as_str() == name).expect("declared");
    values[index]
}

/// Catches a curve that misses its sourced test points, is not linear in load and return, or stops clamping loads
/// and returns to the two test points: at full load on 60 °C the efficiency is eta_100, at 30 % load on 30 °C it is
/// eta_30, and at half load on 40 °C it is eta_100 + (eta_30 - eta_100 - 30 g) · (0.5/0.7) + 20 g.
#[test]
fn the_efficiency_curve_reproduces_its_sourced_test_points_and_linear_law() {
    let curve = build(&[], STEP_IN_SECONDS).expect("a valid construction").construction.efficiency_curve;
    assert_eq!(curve.efficiency_at_full_load, GAS_ETA_100);
    assert_eq!(curve.efficiency_at_part_load, GAS_ETA_30);
    assert_eq!(curve.condensing_gain_per_kelvin, GAS_GAIN_PER_KELVIN);
    assert_eq!(curve.efficiency_at(1.0, FULL_LOAD_TEST_RETURN_IN_C), GAS_ETA_100);
    assert_eq!(curve.efficiency_at(PART_LOAD_TEST_RATIO, PART_LOAD_TEST_RETURN_IN_C), GAS_ETA_30);

    let test_return_difference = FULL_LOAD_TEST_RETURN_IN_C - PART_LOAD_TEST_RETURN_IN_C;
    let load_term = (GAS_ETA_30 - GAS_ETA_100 - GAS_GAIN_PER_KELVIN * test_return_difference) * (1.0 - 0.5)
        / (1.0 - PART_LOAD_TEST_RATIO);
    let return_term = GAS_GAIN_PER_KELVIN * (FULL_LOAD_TEST_RETURN_IN_C - 40.0);
    assert_same_bits(curve.efficiency_at(0.5, 40.0), GAS_ETA_100 + load_term + return_term, "half load, 40 °C");
    assert_same_bits(
        curve.efficiency_at(1.0, PART_LOAD_TEST_RETURN_IN_C),
        GAS_ETA_100 + GAS_GAIN_PER_KELVIN * test_return_difference,
        "full load, 30 °C",
    );

    assert_same_bits(
        curve.efficiency_at(0.0, 40.0),
        curve.efficiency_at(PART_LOAD_TEST_RATIO, 40.0),
        "load clamped low",
    );
    assert_same_bits(curve.efficiency_at(2.0, 40.0), curve.efficiency_at(1.0, 40.0), "load clamped high");
    assert_same_bits(
        curve.efficiency_at(0.5, -100.0),
        curve.efficiency_at(0.5, PART_LOAD_TEST_RETURN_IN_C),
        "return clamped low",
    );
    assert_same_bits(
        curve.efficiency_at(0.5, 1e6),
        curve.efficiency_at(0.5, FULL_LOAD_TEST_RETURN_IN_C),
        "return clamped high",
    );
    // Python's min/max keep their first argument when a comparison fails, so a NaN stays a NaN here.
    assert!(curve.efficiency_at(f64::NAN, 40.0).is_nan(), "a NaN load must not be replaced by a test point");
    assert!(curve.efficiency_at(0.5, f64::NAN).is_nan(), "a NaN return must not be replaced by a test point");
}

/// Catches a curve that re-groups Python's `eta_100 + load_term + return_term` instead of summing it left to right.
/// Round values: eta_100 = 2^60, the load term = -2^60 and the return term = 1, so left to right gives
/// (2^60 - 2^60) + 1 = 1 while `eta_100 + (load_term + return_term)` loses the 1 to the rounding of -2^60 + 1.
#[test]
fn the_efficiency_curve_sums_its_three_terms_left_to_right() {
    let huge = 2.0f64.powi(60);
    let curve = CombustionEfficiencyCurve {
        efficiency_at_full_load: huge,
        // 30 - 2^60 - 30 rounds to -2^60; at 30 % load the load term is that times (0.7/0.7) = 1.
        efficiency_at_part_load: 30.0,
        // A 1 K gain below the 60 °C test return gives the return term 1.
        condensing_gain_per_kelvin: 1.0,
    };
    let got = curve.efficiency_at(PART_LOAD_TEST_RATIO, FULL_LOAD_TEST_RETURN_IN_C - 1.0);
    assert_eq!(huge + (-huge + 1.0), 0.0, "the two groupings must give different bits");
    assert_same_bits(got, (huge + (-huge)) + 1.0, "left-to-right sum");
    assert_eq!(got, 1.0);
}

/// Catches a stated seasonal efficiency that does not scale both test points and the gain by the same factor, or
/// whose scaled curve does not reproduce the label: for gas on the GCV, k = 1 and
/// s = (eta_s + 0.03) / (0.85 eta_30 + 0.15 eta_100), so 0.85 s eta_30 + 0.15 s eta_100 - 0.03 = eta_s.
#[test]
fn a_stated_seasonal_efficiency_scales_the_curve_to_the_label() {
    let mut request = gas_request();
    let unscaled = BoilerEfficiencySources::curve(&request).expect("an unscaled curve");
    let stated = 0.9;
    request.seasonal_efficiency = Some(stated);
    let scaled = BoilerEfficiencySources::curve(&request).expect("a scaled curve");
    let active = SEASONAL_WEIGHT_OF_PART_LOAD * unscaled.efficiency_at_part_load
        + SEASONAL_WEIGHT_OF_FULL_LOAD * unscaled.efficiency_at_full_load;
    let factor = (stated + CONTROL_CORRECTION) / active;
    assert_same_bits(scaled.efficiency_at_full_load, unscaled.efficiency_at_full_load * factor, "eta_100 scaled");
    assert_same_bits(scaled.efficiency_at_part_load, unscaled.efficiency_at_part_load * factor, "eta_30 scaled");
    assert_same_bits(scaled.condensing_gain_per_kelvin, unscaled.condensing_gain_per_kelvin * factor, "gain scaled");
    let label = SEASONAL_WEIGHT_OF_PART_LOAD * scaled.efficiency_at_part_load
        + SEASONAL_WEIGHT_OF_FULL_LOAD * scaled.efficiency_at_full_load
        - CONTROL_CORRECTION;
    assert!((label - stated).abs() < 1e-12, "the label's eta_s is {label}, not {stated}");
    assert!(
        (scaled.efficiency_at(0.5, 40.0) - unscaled.efficiency_at(0.5, 40.0) * factor).abs() < 1e-12,
        "every point of the curve must be scaled by s"
    );
    assert!(scaled.highest_efficiency() <= 1.0, "a stated 0.9 must not lift the curve above 1 on the GCV");
}

/// Catches a ceiling that is not the stated efficiency at which the scaled curve reaches 1 on the GCV:
/// eta_s <= eta_son / (H k) - 0.03, with H the highest of the four domain corners and k = 1 for condensing gas.
#[test]
fn the_seasonal_efficiency_ceiling_is_where_the_scaled_curve_reaches_one() {
    let request = gas_request();
    let unscaled = BoilerEfficiencySources::curve(&request).expect("an unscaled curve");
    let corners = [
        (PART_LOAD_TEST_RATIO, PART_LOAD_TEST_RETURN_IN_C),
        (PART_LOAD_TEST_RATIO, FULL_LOAD_TEST_RETURN_IN_C),
        (1.0, PART_LOAD_TEST_RETURN_IN_C),
        (1.0, FULL_LOAD_TEST_RETURN_IN_C),
    ];
    let highest = corners
        .iter()
        .map(|&(load, return_c)| unscaled.efficiency_at(load, return_c))
        .fold(f64::NEG_INFINITY, f64::max);
    assert_eq!(highest, GAS_ETA_30, "this fiche's highest corner is its 30 %-load test point");
    let active = SEASONAL_WEIGHT_OF_PART_LOAD * GAS_ETA_30 + SEASONAL_WEIGHT_OF_FULL_LOAD * GAS_ETA_100;
    let ceiling = active / highest - CONTROL_CORRECTION;
    assert_same_bits(
        BoilerEfficiencySources::highest_seasonal_efficiency(&request).expect("a ceiling"),
        ceiling,
        "ceiling",
    );

    let mut at_ceiling = request;
    at_ceiling.seasonal_efficiency = Some(ceiling);
    let scaled = BoilerEfficiencySources::curve(&at_ceiling).expect("the ceiling is allowed");
    assert!(
        (scaled.highest_efficiency() - 1.0).abs() < 1e-12,
        "at the ceiling the curve reaches 1, not {}",
        scaled.highest_efficiency()
    );
    let mut above = request;
    above.seasonal_efficiency = Some(ceiling + 0.01);
    let error = BoilerEfficiencySources::curve(&above).expect_err("above the ceiling is refused");
    assert_eq!(error.class_name, "ValueError");
    assert!(error.message.contains(&format!("is above {ceiling:.4}, the highest")), "{error}");
    assert!(error.message.contains("would scale the boiler's curve above 1 on the gross calorific value"), "{error}");
}

/// Catches a gross-over-net ratio that divides the two sourced heating values in the wrong order, and a reported-basis
/// factor that does not follow the two bases: k = 1 when they agree, GCV/NCV for an NCV curve under a GCV fuel, and
/// its inverse for a GCV curve under an NCV fuel. Hydrogen borrows gas's curve but keeps its own fuel ratio.
#[test]
fn the_reported_basis_factor_is_the_fuels_gross_over_net_ratio() {
    let gas_ratio = GAS_GCV_IN_J_PER_M3 / GAS_NCV_IN_J_PER_M3;
    let oil_ratio = OIL_GCV_IN_J_PER_M3 / OIL_NCV_IN_J_PER_M3;
    let hydrogen_ratio = HYDROGEN_GCV_IN_J_PER_M3 / HYDROGEN_NCV_IN_J_PER_M3;
    // PhysicsConfig stores each heating value as its sourced number times its power of ten; the ratio divides those
    // two products, in that order.
    assert_same_bits(BoilerEfficiencySources::gross_over_net(LoadTypes::Gas).expect("gas"), gas_ratio, "gas GCV/NCV");
    assert_same_bits(BoilerEfficiencySources::gross_over_net(LoadTypes::Oil).expect("oil"), oil_ratio, "oil GCV/NCV");
    assert_same_bits(
        BoilerEfficiencySources::gross_over_net(LoadTypes::GreenHydrogen).expect("hydrogen"),
        hydrogen_ratio,
        "hydrogen GCV/NCV",
    );
    assert_same_bits(
        BoilerEfficiencySources::gross_over_net(LoadTypes::Pellets).expect("pellets"),
        PELLETS_GROSS_OVER_NET,
        "pellets GCV/NCV",
    );
    assert_same_bits(
        BoilerEfficiencySources::gross_over_net(LoadTypes::WoodChips).expect("chips"),
        WOOD_CHIPS_GROSS_OVER_NET,
        "wood chips GCV/NCV",
    );
    for (carrier, boiler_type, expected, label) in [
        (LoadTypes::Gas, BoilerType::Condensing, 1.0, "condensing gas: GCV curve, GCV fuel"),
        (LoadTypes::Gas, BoilerType::Conventional, gas_ratio, "conventional gas: NCV curve, GCV fuel"),
        (LoadTypes::Oil, BoilerType::Condensing, 1.0 / oil_ratio, "condensing oil: GCV curve, NCV fuel"),
        (LoadTypes::Oil, BoilerType::Conventional, 1.0, "conventional oil: NCV curve, NCV fuel"),
        (LoadTypes::Pellets, BoilerType::Conventional, 1.0, "pellets: NCV curve, NCV fuel"),
        (LoadTypes::GreenHydrogen, BoilerType::Condensing, 1.0, "condensing hydrogen: GCV curve, GCV fuel"),
        (
            LoadTypes::GreenHydrogen,
            BoilerType::Conventional,
            hydrogen_ratio,
            "hydrogen: gas's NCV curve, its own GCV fuel",
        ),
    ] {
        let got = BoilerEfficiencySources::reported_over_curve_basis(carrier, boiler_type).expect("a covered fuel");
        assert_same_bits(got, expected, label);
    }
}

/// Catches a burner that scales its powers and its efficiency curve by the same factor instead of by k and 1/k, a
/// commanded power that drops below the burner's minimum, or a zero maximal power that is not refused as Python
/// refuses a float division by zero.
#[test]
fn burner_powers_and_curve_are_scaled_by_the_reported_basis_factor() {
    let curve = CombustionEfficiencyCurve {
        efficiency_at_full_load: GAS_ETA_100,
        efficiency_at_part_load: GAS_ETA_30,
        condensing_gain_per_kelvin: GAS_GAIN_PER_KELVIN,
    };
    let burner = BurnerModulation::on_reported_basis(&BurnerRequest {
        minimal_power_in_watt: 1000.0,
        maximal_power_in_watt: MAXIMAL_POWER_IN_WATT,
        curve_on_curve_basis: curve,
        reported_over_curve_basis: 2.0,
    })
    .expect("a band on the reported basis");
    assert_eq!(burner.minimal_power_in_watt, 2000.0);
    assert_eq!(burner.maximal_power_in_watt, 2.0 * MAXIMAL_POWER_IN_WATT);
    assert_eq!(burner.efficiency_curve.efficiency_at_full_load, GAS_ETA_100 / 2.0);
    assert_eq!(burner.efficiency_curve.efficiency_at_part_load, GAS_ETA_30 / 2.0);
    assert_eq!(burner.efficiency_curve.condensing_gain_per_kelvin, GAS_GAIN_PER_KELVIN / 2.0);

    assert_eq!(burner.commanded_power_in_watt(0.5), MAXIMAL_POWER_IN_WATT);
    assert_eq!(burner.commanded_power_in_watt(0.0), 2000.0, "a zero signal still burns the minimum");
    let power = burner.commanded_power_in_watt(0.5);
    let efficiency = burner.efficiency_at(power, 40.0).expect("a positive maximum");
    assert_eq!(efficiency, burner.efficiency_curve.efficiency_at(0.5, 40.0));
    assert_eq!(burner.heat_power_in_watt(power, 40.0).expect("a positive maximum"), power * efficiency);
    let zero = BurnerModulation { minimal_power_in_watt: 0.0, maximal_power_in_watt: 0.0, efficiency_curve: curve };
    let error = zero.efficiency_at(100.0, 40.0).expect_err("a zero maximum");
    assert_eq!(error.class_name, "ZeroDivisionError");
    assert_eq!(error.message, "float division by zero");
}

/// Catches a construction that leaves the burner on the curve basis: condensing gas keeps the configured 10 kW band,
/// while a conventional gas boiler's NCV curve and GCV fuel multiply its powers by GCV/NCV and divide its curve by it.
#[test]
fn construction_puts_the_burner_on_the_fuels_reported_basis() {
    let gas = build(&[], STEP_IN_SECONDS).expect("a valid construction").construction;
    assert_eq!(gas.burner.minimal_power_in_watt, 0.0);
    assert_eq!(gas.burner.maximal_power_in_watt, MAXIMAL_POWER_IN_WATT);
    assert_eq!(gas.burner.efficiency_curve.efficiency_at_full_load, GAS_ETA_100);

    let conventional =
        build(&[("boiler_type", json!("CONVENTIONAL"))], STEP_IN_SECONDS).expect("a valid construction").construction;
    let k = GAS_GCV_IN_J_PER_M3 / GAS_NCV_IN_J_PER_M3;
    assert!(
        (conventional.burner.maximal_power_in_watt - MAXIMAL_POWER_IN_WATT * k).abs() < 1e-9,
        "a conventional gas burner reports its power on the GCV"
    );
    assert!(
        (conventional.burner.efficiency_curve.efficiency_at_full_load
            - conventional.efficiency_curve.efficiency_at_full_load / k)
            .abs()
            < 1e-12,
        "an efficiency on the GCV is the NCV efficiency divided by k"
    );
}

/// Catches a pump whose largest flow cannot carry the maximal heat over the minimal lift: m_max = P_max eta_100 / (c
/// lift_min) = 10000 · 0.877 / (4180 · 5) kg/s. A lift below the natural rise Q/(c m_max) is raised to it, so the
/// flow never exceeds m_max; a wider lift keeps Q = m c (T_sup - T_ret); an infinite lift carries no flow at all.
#[test]
fn the_pumps_largest_flow_carries_the_maximal_heat_over_the_minimal_lift() {
    let construction = build(&[], STEP_IN_SECONDS).expect("a valid construction").construction;
    let maximal_heat = MAXIMAL_POWER_IN_WATT * GAS_ETA_100;
    let expected_flow = maximal_heat / (WATER_CP_IN_J_PER_KG_K * MINIMAL_LIFT_IN_KELVIN);
    assert_eq!(construction.pump.minimal_mass_flow_in_kg_per_second, 0.0);
    assert_same_bits(construction.pump.maximal_mass_flow_in_kg_per_second, expected_flow, "pump's largest flow");
    let pump = construction.pump;

    let design = pump
        .operating_point(&OperatingPointRequest {
            heat_power_in_watt: maximal_heat,
            return_temperature_in_celsius: FULL_LOAD_TEST_RETURN_IN_C,
            lift_to_supply_set_temperature_in_kelvin: MINIMAL_LIFT_IN_KELVIN,
        })
        .expect("an operating point");
    assert_same_bits(design.mass_flow_in_kg_per_second, expected_flow, "flow at the design lift");
    assert_eq!(design.supply_temperature_in_celsius, FULL_LOAD_TEST_RETURN_IN_C + MINIMAL_LIFT_IN_KELVIN);
    assert!(!design.flow_is_clamped, "the design lift is the natural rise itself");

    // Zero, negative, one-kelvin and subnormal lifts all lie below the natural rise, which is Q/(c m_max) = 5 K.
    for lift in [0.0, -1.0, 1.0, f64::from_bits(1)] {
        let clamped = pump
            .operating_point(&OperatingPointRequest {
                heat_power_in_watt: maximal_heat,
                return_temperature_in_celsius: FULL_LOAD_TEST_RETURN_IN_C,
                lift_to_supply_set_temperature_in_kelvin: lift,
            })
            .expect("an operating point");
        assert!(
            (clamped.mass_flow_in_kg_per_second - expected_flow).abs() < 1e-12,
            "the flow is clamped at m_max for a lift of {lift:?}"
        );
        assert!((clamped.supply_temperature_in_celsius - 65.0).abs() < 1e-9, "the rise is clamped to 5 K");
        assert!(clamped.flow_is_clamped, "a lift of {lift:?} is clamped");
    }

    let wider = pump
        .operating_point(&OperatingPointRequest {
            heat_power_in_watt: maximal_heat,
            return_temperature_in_celsius: FULL_LOAD_TEST_RETURN_IN_C,
            lift_to_supply_set_temperature_in_kelvin: 10.0,
        })
        .expect("an operating point");
    assert_eq!(wider.supply_temperature_in_celsius, FULL_LOAD_TEST_RETURN_IN_C + 10.0);
    assert_eq!(wider.mass_flow_in_kg_per_second, maximal_heat / (WATER_CP_IN_J_PER_KG_K * 10.0));
    let carried = wider.mass_flow_in_kg_per_second
        * WATER_CP_IN_J_PER_KG_K
        * (wider.supply_temperature_in_celsius - FULL_LOAD_TEST_RETURN_IN_C);
    assert!((carried - maximal_heat).abs() < 1e-9, "the water carries {carried} W, not {maximal_heat} W");

    // Python's max keeps an infinity: Q/(c · inf) = 0, so an infinite lift asks for no flow.
    let infinite = pump
        .operating_point(&OperatingPointRequest {
            heat_power_in_watt: maximal_heat,
            return_temperature_in_celsius: FULL_LOAD_TEST_RETURN_IN_C,
            lift_to_supply_set_temperature_in_kelvin: f64::INFINITY,
        })
        .expect("an operating point");
    assert_eq!(infinite.mass_flow_in_kg_per_second, 0.0);
    assert!(infinite.supply_temperature_in_celsius.is_infinite());
}

/// Catches a pump sized for a lift or heat Python refuses instead of a `ValueError` naming the bad lift: a lift of
/// 0 K (of either sign), a NaN lift and a zero heat all have no positive largest flow.
#[test]
fn a_pump_without_a_positive_lift_or_heat_is_refused() {
    for lift in [0.0, -0.0, -5.0, f64::NAN] {
        let error = ControllerLiftPump::sized_for(&PumpSizingRequest {
            maximal_heat_power_in_watt: MAXIMAL_POWER_IN_WATT * GAS_ETA_100,
            minimal_lift_at_maximal_heat_in_kelvin: lift,
        })
        .expect_err("a refused pump");
        assert_eq!(error.class_name, "ValueError");
        assert!(error.message.contains("has no largest flow: the lift must be above 0 K."), "{error}");
    }
    let error = ControllerLiftPump::sized_for(&PumpSizingRequest {
        maximal_heat_power_in_watt: 0.0,
        minimal_lift_at_maximal_heat_in_kelvin: MINIMAL_LIFT_IN_KELVIN,
    })
    .expect_err("a refused pump");
    assert_eq!(error.class_name, "ValueError");
    assert!(error.message.contains("has no finite largest flow above 0 kg/s"), "{error}");
}

/// Catches a size law that moves only one test point, applies the sourced fiche's points to an old boiler, or applies
/// IWU 2002 eq. 2-1 to a current one: at 10 kW lg(P_n / 1 kW) = 1, so the correction is -0.0195 + 0.015 = -0.0045.
#[test]
fn the_iwu_size_law_moves_both_test_points_by_the_same_correction() {
    let correction = SIZE_LAW_OFFSET + SIZE_LAW_SLOPE;
    assert_same_bits(
        BoilerEfficiencySources::size_correction(MAXIMAL_POWER_IN_WATT).expect("10 kW"),
        correction,
        "10 kW",
    );
    assert_same_bits(BoilerEfficiencySources::size_correction(1000.0).expect("1 kW"), SIZE_LAW_OFFSET, "1 kW");
    let old = CurveRequest { boiler_type: BoilerType::Conventional, installation_year: Some(1975), ..gas_request() };
    let curve = BoilerEfficiencySources::curve(&old).expect("a 1970s row");
    assert!((curve.efficiency_at_full_load - (IWU_GAS_STANDARD_1970S_ETA_100 + correction)).abs() < 1e-12);
    assert!((curve.efficiency_at_part_load - (IWU_GAS_STANDARD_1970S_ETA_30 + correction)).abs() < 1e-12);
    for power in [1000.0, 100_000.0] {
        let mut request = gas_request();
        request.maximal_power_in_watt = power;
        let curve = BoilerEfficiencySources::curve(&request).expect("a current fiche");
        assert_eq!(curve.efficiency_at_full_load, GAS_ETA_100);
        assert_eq!(curve.efficiency_at_part_load, GAS_ETA_30);
    }
    // Non-finite, zero and negative powers all take the finite-positive-power refusal before the log10.
    for power in [0.0, -0.0, -5.0, f64::INFINITY, f64::NEG_INFINITY, f64::NAN] {
        let error = BoilerEfficiencySources::size_correction(power).expect_err("a refused power");
        assert_eq!(error.class_name, "ValueError");
        assert!(error.message.contains("must be a finite power above 0 W"), "{error}");
    }
}

/// Catches a minimum time that is not rounded down to whole steps of the run's step length: pellets keep 30 min of
/// firing and 15 min of pause, wood chips 60 and 30 min, every other fuel none. A whole time is floor(t/step)·step,
/// a multiple of step that is no larger than t; a zero step length takes Python's float-division branch.
#[test]
fn burner_times_round_down_to_whole_steps() {
    for (fuel, firing, pause, label) in [
        (LoadTypes::Pellets, 30.0 * 60.0, 15.0 * 60.0, "pellets"), // source: hisim/components/generic_boiler.py BurnerTimes.PELLET_MINIMUM_*_IN_SECONDS
        (LoadTypes::WoodChips, 60.0 * 60.0, 30.0 * 60.0, "wood chips"), // source: hisim/components/generic_boiler.py BurnerTimes.WOOD_CHIP_MINIMUM_*_IN_SECONDS
        (LoadTypes::Gas, 0.0, 0.0, "gas"),
    ] {
        let times = BurnerTimes::of_fuel(fuel);
        assert_eq!(times.minimum_firing_time_in_seconds, firing, "{label} firing time");
        assert_eq!(times.minimum_pause_in_seconds, pause, "{label} pause");
        for step in [60.0, 700.0, 900.0, 3600.0] {
            for time in [firing, pause] {
                let whole = BurnerTimes::whole_steps_in_seconds(time, step).expect("a positive step");
                assert_eq!(whole, (time / step).floor() * step, "{label}: {time} s at {step} s steps");
                assert!(whole <= time && whole + step > time, "the largest multiple of {step} not above {time}");
                assert_eq!(whole % step, 0.0, "a whole number of steps");
            }
        }
    }
    // A step longer than the minimum leaves no whole step: pellets' 1800 s firing at 3600 s steps gives 0 s.
    assert_eq!(BurnerTimes::whole_steps_in_seconds(1800.0, 3600.0).expect("3600 s"), 0.0);
    assert_eq!(BurnerTimes::whole_steps_in_seconds(1800.0, 700.0).expect("700 s"), 1400.0);
    // Infinities and NaNs pass through Python's math.floor; a zero divisor of either sign is refused.
    assert!(BurnerTimes::whole_steps_in_seconds(f64::INFINITY, 900.0).expect("infinity").is_infinite());
    assert!(BurnerTimes::whole_steps_in_seconds(f64::NAN, 900.0).expect("NaN").is_nan());
    for step in [0.0, -0.0] {
        let error = BurnerTimes::whole_steps_in_seconds(1800.0, step).expect_err("a zero step length");
        assert_eq!(error.class_name, "ZeroDivisionError");
        assert_eq!(error.message, "float division by zero");
    }
}

/// Catches a burner that ignores its minimum firing time or pause: a lit burner asked to go out stays lit until it
/// has burnt for 1800 s, an out burner asked to light stays out for 900 s, and a burner out since forever may light.
#[test]
fn minimum_times_hold_the_burner_lit_or_out() {
    let pellets = BurnerTimes::of_fuel(LoadTypes::Pellets);
    let start = BurnerState::at_start();
    assert!(pellets.burner_is_lit(true, &start, STEP_IN_SECONDS).expect("an infinite pause has elapsed"));
    for (is_lit, seconds, ask, held, label) in [
        (true, 900.0, false, true, "lit after 900 s stays lit"),
        (true, 1800.0, false, false, "lit after 1800 s may go out"),
        (false, 0.0, true, false, "out after 0 s stays out"),
        (false, 900.0, true, true, "out after 900 s may light"),
    ] {
        let state = BurnerState { is_lit, seconds_in_state: seconds };
        assert_eq!(pellets.burner_is_lit(ask, &state, STEP_IN_SECONDS).expect("a positive step"), held, "{label}");
    }
    let gas = BurnerTimes::of_fuel(LoadTypes::Gas);
    let lit = BurnerState { is_lit: true, seconds_in_state: 0.0 };
    assert!(!gas.burner_is_lit(false, &lit, STEP_IN_SECONDS).expect("no minimum times"), "gas follows the ask");
    let error = gas.burner_is_lit(true, &start, 0).expect_err("a zero step length");
    assert_eq!(error.class_name, "ZeroDivisionError");
    assert_eq!(error.message, "float division by zero");
}

/// Catches a burner state that loses the "out since forever" start, restarts its counter while held in one state, or
/// forgets to restart when the state changes: infinity plus one step is still infinity, two lit steps give 1800 s.
#[test]
fn burner_state_counts_held_time_and_restarts_on_a_change() {
    let start = BurnerState::at_start();
    assert!(!start.is_lit);
    assert_eq!(start.seconds_in_state, f64::INFINITY);
    let held = start.after_step(false, STEP_IN_SECONDS);
    assert_eq!(held.seconds_in_state, f64::INFINITY, "infinity plus 900 s is infinity");
    let lit = start.after_step(true, STEP_IN_SECONDS);
    assert!(lit.is_lit);
    assert_eq!(lit.seconds_in_state, 900.0);
    let lit_again = lit.after_step(true, STEP_IN_SECONDS);
    assert_eq!(lit_again.seconds_in_state, 1800.0);
    let out = lit_again.after_step(false, STEP_IN_SECONDS);
    assert!(!out.is_lit);
    assert_eq!(out.seconds_in_state, 900.0);
}

/// Catches a full-load step whose published heat is not the heat its water carries, whose fuel is not the commanded
/// 10 kW, or whose step energies are not power · 900 s / 3.6e3 J/Wh: at a 40 °C return the full-load efficiency is
/// 0.877 + 0.003 · 20 = 0.937, so 9370 W of heat over a 15 K lift needs 9370 / (4180 · 15) kg/s.
#[test]
fn a_full_load_step_delivers_the_heat_its_flow_carries() {
    let (handover, values) = step_outputs(&[], &[]);
    let heat = output(&handover, &values, "ThermalOutputPowerSh");
    let fuel = output(&handover, &values, "TotalFuelConsumption");
    let loss = output(&handover, &values, "CombustionHeatLoss");
    let flow = output(&handover, &values, "WaterOutputMassFlowSh");
    let supply = output(&handover, &values, "WaterOutputTemperatureSh");
    let return_c = 40.0;
    let lift = 15.0;
    let efficiency = GAS_ETA_100 + GAS_GAIN_PER_KELVIN * (FULL_LOAD_TEST_RETURN_IN_C - return_c);
    assert_eq!(efficiency, 0.937);
    assert_eq!(supply, return_c + lift);
    assert_eq!(flow, (MAXIMAL_POWER_IN_WATT * efficiency) / (WATER_CP_IN_J_PER_KG_K * lift));
    assert_same_bits(heat, flow * WATER_CP_IN_J_PER_KG_K * (supply - return_c), "the water's heat");
    assert!((heat - MAXIMAL_POWER_IN_WATT * efficiency).abs() < 1e-9, "the burner's heat at full load");
    assert_eq!(fuel, MAXIMAL_POWER_IN_WATT, "an unthrottled step burns the commanded power");
    assert_eq!(loss, fuel - heat, "the combustion loss is the fuel that did not become heat");
    assert_eq!(output(&handover, &values, "ActualPartLoadRatioSh"), 1.0);
    let seconds = STEP_IN_SECONDS as f64;
    assert_eq!(output(&handover, &values, "EnergyDemandSh"), fuel * seconds / JOULES_PER_WATT_HOUR_IN_J);
    assert_eq!(output(&handover, &values, "ThermalOutputEnergySh"), heat * seconds / JOULES_PER_WATT_HOUR_IN_J);
    assert_eq!(output(&handover, &values, "ThermalOutputPowerDhw"), 0.0, "the idle hot-water circuit");
    assert_eq!(output(&handover, &values, "WaterOutputTemperatureDhw"), 50.0, "an idle supply is its return");
}

/// Catches a boiler that fires with no demand: off mode with a zero signal burns no fuel, moves no water and publishes
/// each circuit's return as its supply, with zero ratios, powers and step energies.
#[test]
fn zero_demand_burns_no_fuel_and_publishes_the_returns() {
    let (handover, values) = step_outputs(&[], &[("OperatingMode", 0.0), ("ControlSignal", 0.0)]);
    for name in [
        "TotalFuelConsumption",
        "CombustionHeatLoss",
        "ThermalOutputPowerSh",
        "ThermalOutputPowerDhw",
        "ThermalOutputEnergySh",
        "ThermalOutputEnergyDhw",
        "EnergyDemandSh",
        "EnergyDemandDhw",
        "WaterOutputMassFlowSh",
        "WaterOutputMassFlowDhw",
        "ActualPartLoadRatioSh",
        "ActualPartLoadRatioDhw",
    ] {
        assert_eq!(output(&handover, &values, name), 0.0, "{name} of an idle step");
    }
    assert_eq!(output(&handover, &values, "WaterOutputTemperatureSh"), 40.0);
    assert_eq!(output(&handover, &values, "WaterOutputTemperatureDhw"), 50.0);
}

/// Catches a requested part-load ratio that does not scale the flow, heat and fuel by the ratio while keeping the
/// supply: half a step of a full-load firing carries half its heat at half its flow, and a zero ratio fires nothing.
#[test]
fn a_requested_part_load_ratio_scales_the_heat_flow_and_fuel() {
    let (handover, full) = step_outputs(&[], &[]);
    let (_, half) = step_outputs(&[], &[("RequestedPartLoadRatioSh", 0.5)]);
    assert_eq!(output(&handover, &half, "ActualPartLoadRatioSh"), 0.5);
    assert_eq!(
        output(&handover, &half, "WaterOutputTemperatureSh"),
        output(&handover, &full, "WaterOutputTemperatureSh")
    );
    assert_eq!(
        output(&handover, &half, "WaterOutputMassFlowSh"),
        0.5 * output(&handover, &full, "WaterOutputMassFlowSh")
    );
    assert_same_bits(
        output(&handover, &half, "ThermalOutputPowerSh"),
        0.5 * output(&handover, &full, "ThermalOutputPowerSh"),
        "half the heat",
    );
    assert_eq!(
        output(&handover, &half, "TotalFuelConsumption"),
        0.5 * output(&handover, &full, "TotalFuelConsumption")
    );
    let (_, zero) = step_outputs(&[], &[("RequestedPartLoadRatioSh", 0.0)]);
    assert_eq!(output(&handover, &zero, "ThermalOutputPowerSh"), 0.0);
    assert_eq!(output(&handover, &zero, "TotalFuelConsumption"), 0.0);
    assert_eq!(output(&handover, &zero, "WaterOutputTemperatureSh"), 40.0, "an idle supply is its return");
}

/// Catches a supply that exceeds the boiler's 80 °C limit, or a throttled step that still burns the commanded power:
/// a 100 K lift asks for 140 °C, so the supply is capped at 80 °C, the water carries m c (80 - 40) W and the burner
/// cycles down to that heat divided by its efficiency.
#[test]
fn a_supply_above_the_limit_is_throttled_and_the_burner_cycles_down() {
    let (handover, values) = step_outputs(&[], &[("TemperatureDelta", 100.0)]);
    let flow = output(&handover, &values, "WaterOutputMassFlowSh");
    let supply = output(&handover, &values, "WaterOutputTemperatureSh");
    let heat = output(&handover, &values, "ThermalOutputPowerSh");
    let fuel = output(&handover, &values, "TotalFuelConsumption");
    assert_eq!(supply, MAXIMAL_FLOW_TEMPERATURE_IN_CELSIUS);
    assert_same_bits(heat, flow * WATER_CP_IN_J_PER_KG_K * (supply - 40.0), "the capped stream's heat");
    let efficiency = GAS_ETA_100 + GAS_GAIN_PER_KELVIN * (FULL_LOAD_TEST_RETURN_IN_C - 40.0);
    assert!((fuel - heat / efficiency).abs() < 1e-9, "the burner burns only the fuel the capped heat needs");
    assert!(fuel < MAXIMAL_POWER_IN_WATT, "a throttled step burns less than the commanded 10 kW");
    assert_eq!(output(&handover, &values, "CombustionHeatLoss"), fuel - heat);
}

/// Catches an edge lift that takes a branch other than Python's: an infinite lift gives Q/(c · inf) = 0 flow, the
/// supply is still capped at 80 °C and no fuel is burnt; a NaN lift fails `lift > 0`, so the whole step idles.
#[test]
fn an_infinite_or_nan_lift_takes_the_branch_python_takes() {
    let (handover, infinite) = step_outputs(&[], &[("TemperatureDelta", f64::INFINITY)]);
    assert_eq!(output(&handover, &infinite, "WaterOutputMassFlowSh"), 0.0);
    assert_eq!(output(&handover, &infinite, "ThermalOutputPowerSh"), 0.0);
    assert_eq!(output(&handover, &infinite, "TotalFuelConsumption"), 0.0);
    assert_eq!(output(&handover, &infinite, "WaterOutputTemperatureSh"), MAXIMAL_FLOW_TEMPERATURE_IN_CELSIUS);

    let (_, nan) = step_outputs(&[], &[("TemperatureDelta", f64::NAN)]);
    assert_eq!(output(&handover, &nan, "TotalFuelConsumption"), 0.0, "a NaN lift asks for no fire");
    assert_eq!(output(&handover, &nan, "ThermalOutputPowerSh"), 0.0);
    assert_eq!(output(&handover, &nan, "WaterOutputTemperatureSh"), 40.0);
}

/// Catches a hot-water step whose two circuits' fuel does not add up to the published total, or whose step energies
/// are not the sum of both circuits' powers: the total fuel is the sum of its circuits and the demand energy is
/// total fuel · 900 s / 3.6e3 J/Wh.
#[test]
fn hot_water_and_its_remainder_add_their_fuel_and_energies() {
    let (handover, values) = step_outputs(
        &[],
        &[
            ("OperatingMode", 2.0),
            ("RequestedPartLoadRatioDhw", 0.5),
            ("RequestedPartLoadRatioSh", 0.25),
            ("ControlSignalForSpaceHeatingRemainder", 1.0),
            ("TemperatureDeltaForSpaceHeatingRemainderInKelvin", 10.0),
        ],
    );
    let fuel = output(&handover, &values, "TotalFuelConsumption");
    let heat = output(&handover, &values, "ThermalOutputPowerSh") + output(&handover, &values, "ThermalOutputPowerDhw");
    let demand = output(&handover, &values, "EnergyDemandSh") + output(&handover, &values, "EnergyDemandDhw");
    assert_eq!(output(&handover, &values, "ActualPartLoadRatioDhw"), 0.5);
    assert_eq!(output(&handover, &values, "ActualPartLoadRatioSh"), 0.25);
    let expected_demand = fuel * (STEP_IN_SECONDS as f64) / JOULES_PER_WATT_HOUR_IN_J;
    assert!((demand - expected_demand).abs() < 1e-9, "the step's fuel energies add up");
    assert!(
        (output(&handover, &values, "CombustionHeatLoss") - (fuel - heat)).abs() < 1e-9,
        "both circuits' losses add up"
    );
    for (supply_name, return_c) in [("WaterOutputTemperatureSh", 40.0), ("WaterOutputTemperatureDhw", 50.0)] {
        let supply = output(&handover, &values, supply_name);
        assert!(return_c <= supply && supply <= MAXIMAL_FLOW_TEMPERATURE_IN_CELSIUS, "{supply_name} is {supply}");
    }
}

/// Catches a boiler heating the distribution system's flow that does not publish the flow it reads, fires without a
/// flow, or lets its supply cross the 80 °C limit: on 0.5 kg/s at 40 °C the heat 9370 W lifts the water by
/// 9370 / (4180 · 0.5) K; on 0.01 kg/s the rise is capped at 80 °C and the heat is 0.01 · 4180 · 40 W.
#[test]
fn the_distribution_flow_is_published_and_its_supply_is_capped() {
    let changes = [("pumps_space_heating_loop", json!(false))];
    let (handover, values) = step_outputs(&changes, &[("WaterInputMassFlowSh", 0.5)]);
    let flow = output(&handover, &values, "WaterOutputMassFlowSh");
    let supply = output(&handover, &values, "WaterOutputTemperatureSh");
    let heat = output(&handover, &values, "ThermalOutputPowerSh");
    assert_eq!(flow, 0.5, "the flow another component pumps is passed on");
    let efficiency = GAS_ETA_100 + GAS_GAIN_PER_KELVIN * (FULL_LOAD_TEST_RETURN_IN_C - 40.0);
    assert!((supply - (40.0 + MAXIMAL_POWER_IN_WATT * efficiency / (WATER_CP_IN_J_PER_KG_K * 0.5))).abs() < 1e-9);
    assert_same_bits(heat, flow * WATER_CP_IN_J_PER_KG_K * (supply - 40.0), "the flow's heat");
    assert_eq!(output(&handover, &values, "TotalFuelConsumption"), MAXIMAL_POWER_IN_WATT);

    let (_, idle) = step_outputs(&changes, &[("WaterInputMassFlowSh", 0.0)]);
    assert_eq!(output(&handover, &idle, "TotalFuelConsumption"), 0.0, "no flow, no fire");
    assert_eq!(output(&handover, &idle, "WaterOutputTemperatureSh"), 40.0);

    let (_, capped) = step_outputs(&changes, &[("WaterInputMassFlowSh", 0.01)]);
    assert_eq!(output(&handover, &capped, "WaterOutputMassFlowSh"), 0.01);
    assert_eq!(output(&handover, &capped, "WaterOutputTemperatureSh"), MAXIMAL_FLOW_TEMPERATURE_IN_CELSIUS);
    let capped_heat = output(&handover, &capped, "ThermalOutputPowerSh");
    assert_eq!(capped_heat, 0.01 * WATER_CP_IN_J_PER_KG_K * (MAXIMAL_FLOW_TEMPERATURE_IN_CELSIUS - 40.0));
    assert!(output(&handover, &capped, "TotalFuelConsumption") < MAXIMAL_POWER_IN_WATT, "the burner cycles down");
}

/// Catches a refusal that spells a float with Rust's defaults instead of Python's `{:g}` (six significant digits)
/// or `{:.4f}` (four decimals): 999999.9 rounds up to `1e+06`, 9.999999 to `10`, -0.0 keeps its sign, non-finite
/// values spell `inf`/`-inf`/`nan`, and the smallest subnormal takes the scientific branch with six digits.
#[test]
fn python_float_formats_in_refusals_follow_the_two_format_laws() {
    let cases: &[(f64, &str, &str)] = &[
        (0.0, "0", "0.0000"),
        (-0.0, "-0", "-0.0000"),
        (8800.0, "8800", "8800.0000"),
        (10000.0, "10000", "10000.0000"),
        (1000000.0, "1e+06", "1000000.0000"),
        (999999.9, "1e+06", "999999.9000"),
        (1.2e7, "1.2e+07", "12000000.0000"),
        (1.23456789e-5, "1.23457e-05", "0.0000"),
        (0.0001, "0.0001", "0.0001"),
        (0.1, "0.1", "0.1000"),
        (9.999999, "10", "10.0000"),
        (f64::INFINITY, "inf", "inf"),
        (f64::NEG_INFINITY, "-inf", "-inf"),
        (f64::NAN, "nan", "nan"),
    ];
    for (value, general, fixed4) in cases {
        assert_eq!(python_g(*value), *general, "the six-significant-digit format of {value:?}");
        assert_eq!(python_fixed4(*value), *fixed4, "the four-decimal format of {value:?}");
    }
    // 2^-1074 is the smallest subnormal: `{:g}` keeps six significant digits in scientific notation, `{:.4f}` zero.
    let subnormal = f64::from_bits(1);
    assert_eq!(python_g(subnormal), format!("{subnormal:.5e}"), "six significant digits of 2^-1074");
    assert_eq!(python_fixed4(subnormal), "0.0000");
}

/// One refused construction: its name, changes, step length, Python's class, the message parts a caller reads, and
/// the curve request whose four-decimal ceiling a seasonal-efficiency refusal must name.
struct RefusedCase {
    name: &'static str,
    changes: Vec<(&'static str, Value)>,
    seconds: i64,
    class_name: &'static str,
    parts: Vec<String>,
    ceiling_request: Option<CurveRequest>,
}

impl RefusedCase {
    /// A `ValueError` at a 900 s step, with the message parts a caller reads.
    fn new(name: &'static str, changes: Vec<(&'static str, Value)>, parts: &[&str]) -> Self {
        Self {
            name,
            changes,
            seconds: STEP_IN_SECONDS,
            class_name: "ValueError",
            parts: parts.iter().map(|part| (*part).to_string()).collect(),
            ceiling_request: None,
        }
    }

    /// The same refusal at another step length.
    fn at_seconds(mut self, seconds: i64) -> Self {
        self.seconds = seconds;
        self
    }

    /// A seasonal-efficiency refusal: its ceiling must be the four-decimal form of this request's law.
    fn with_ceiling(mut self, request: CurveRequest) -> Self {
        self.ceiling_request = Some(request);
        self
    }
}

/// The fuel, power and minimum-power refusals, with Python's class and the message a caller reads.
fn refusal_cases_fuel_and_power() -> Vec<RefusedCase> {
    vec![
        RefusedCase::new(
            "pellets without minimal power",
            vec![
                ("energy_carrier", json!("Pellets")),
                ("boiler_type", json!("CONVENTIONAL")),
                ("minimal_thermal_power_in_watt", json!(0.0)),
            ],
            &[
                "Boiler: a Pellets burner keeps a minimum firing time and burns at least its minimal power while it is held lit, so its minimal_thermal_power_in_watt must be above 0, not 0.0.", // source: hisim/components/generic_boiler.py
            ],
        ),
        RefusedCase::new(
            "wood chips without minimal power",
            vec![
                ("energy_carrier", json!("WoodChips")),
                ("boiler_type", json!("CONVENTIONAL")),
                ("minimal_thermal_power_in_watt", json!(0.0)),
            ],
            &[
                "Boiler: a WoodChips burner keeps a minimum firing time and burns at least its minimal power while it is held lit, so its minimal_thermal_power_in_watt must be above 0, not 0.0.", // source: hisim/components/generic_boiler.py
            ],
        )
        .at_seconds(60),
        RefusedCase::new(
            "electricity has no sourced row",
            vec![("energy_carrier", json!("Electricity"))],
            &[
                "No sourced combustion efficiency for a boiler burning LoadTypes.ELECTRICITY: the sources cover gas, oil, hydrogen (as gas), pellets and wood chips.", // source: hisim/components/generic_boiler.py
            ],
        ),
        RefusedCase::new(
            "district heating has no sourced row",
            vec![("energy_carrier", json!("DistrictHeating"))],
            &[
                "No sourced combustion efficiency for a boiler burning LoadTypes.DISTRICTHEATING: the sources cover gas, oil, hydrogen (as gas), pellets and wood chips.", // source: hisim/components/generic_boiler.py
            ],
        ),
        RefusedCase::new(
            "water has no energy-balance carrier",
            vec![("energy_carrier", json!("Water"))],
            &["<LoadTypes.WATER: 'Water'> is not a fuel with an energy-balance carrier."], // source: hisim/energy_port.py
        ),
        RefusedCase::new(
            "zero maximal power",
            vec![("maximal_thermal_power_in_watt", json!(0.0))],
            &["The boiler's maximal_thermal_power_in_watt must be a finite power above 0 W, got 0.0: the efficiency's size law and the pump's largest flow need it."], // source: hisim/components/generic_boiler.py
        ),
        RefusedCase::new(
            "negative maximal power",
            vec![("maximal_thermal_power_in_watt", json!(-5.0))],
            &["The boiler's maximal_thermal_power_in_watt must be a finite power above 0 W, got -5.0: the efficiency's size law and the pump's largest flow need it."], // source: hisim/components/generic_boiler.py
        ),
        RefusedCase::new(
            "-0.0 maximal power",
            vec![("maximal_thermal_power_in_watt", json!(-0.0))],
            &["The boiler's maximal_thermal_power_in_watt must be a finite power above 0 W, got -0.0"], // source: hisim/components/generic_boiler.py
        ),
        RefusedCase::new(
            "NaN maximal power",
            vec![("maximal_thermal_power_in_watt", Value::Null)],
            &["The boiler's maximal_thermal_power_in_watt must be a finite power above 0 W, got nan"], // source: hisim/components/generic_boiler.py
        ),
    ]
}

/// The seasonal-efficiency refusals: every one names the boiler, the stated value, its ceiling and the consequence
/// the caller must act on. The ceilings are derived from the law, not pasted from a Python run.
fn refusal_cases_seasonal_efficiency() -> Vec<RefusedCase> {
    vec![
        RefusedCase::new(
            "condensing gas above its ceiling",
            vec![("seasonal_efficiency", json!(0.96))],
            &[
                "A seasonal efficiency of 0.96 is above ", // source: hisim/components/generic_boiler.py
                ", the highest a CONDENSING Gas boiler of 10000 W (a current one) can take: it would scale the boiler's curve above 1 on the gross calorific value; ", // source: hisim/components/generic_boiler.py
                "the stated value must be the Ecodesign seasonal space heating efficiency eta_s of the energy label, on the gross calorific value.", // source: hisim/components/generic_boiler.py
            ],
        )
        .with_ceiling(gas_request()),
        RefusedCase::new(
            "conventional oil above its ceiling",
            vec![
                ("energy_carrier", json!("Oil")),
                ("boiler_type", json!("CONVENTIONAL")),
                ("seasonal_efficiency", json!(0.92)),
            ],
            &[
                "A seasonal efficiency of 0.92 is above ", // source: hisim/components/generic_boiler.py
                ", the highest a CONVENTIONAL Oil boiler of 10000 W (a current one) can take: it would scale the boiler's curve above 1 on the net calorific value; ", // source: hisim/components/generic_boiler.py
                "a boiler that does not condense cannot exceed 1: its heat would exceed the fuel it burns.", // source: hisim/components/generic_boiler.py
            ],
        )
        .with_ceiling(CurveRequest {
            energy_carrier: LoadTypes::Oil,
            boiler_type: BoilerType::Conventional,
            ..gas_request()
        }),
        RefusedCase::new(
            "1975 gas above its ceiling",
            vec![
                ("boiler_type", json!("CONVENTIONAL")),
                ("installation_year", json!(1975)),
                ("seasonal_efficiency", json!(0.9)),
            ],
            &[
                "A seasonal efficiency of 0.9 is above ", // source: hisim/components/generic_boiler.py
                ", the highest a CONVENTIONAL Gas boiler of 10000 W (installed in 1975) can take: it would scale the boiler's curve above 1 on the net calorific value; ", // source: hisim/components/generic_boiler.py
                "a boiler that does not condense cannot exceed 1: its heat would exceed the fuel it burns.", // source: hisim/components/generic_boiler.py
            ],
        )
        .with_ceiling(CurveRequest {
            boiler_type: BoilerType::Conventional,
            installation_year: Some(1975),
            ..gas_request()
        }),
        RefusedCase::new(
            "pellets above their ceiling",
            vec![
                ("energy_carrier", json!("Pellets")),
                ("boiler_type", json!("CONVENTIONAL")),
                ("seasonal_efficiency", json!(0.9)),
            ],
            &[
                "A seasonal efficiency of 0.9 is above ", // source: hisim/components/generic_boiler.py
                ", the highest a CONVENTIONAL Pellets boiler of 10000 W (a current one) can take: it would scale the boiler's curve above 1 on the net calorific value; ", // source: hisim/components/generic_boiler.py
                "a boiler that does not condense cannot exceed 1: its heat would exceed the fuel it burns.", // source: hisim/components/generic_boiler.py
            ],
        )
        .with_ceiling(CurveRequest {
            energy_carrier: LoadTypes::Pellets,
            boiler_type: BoilerType::Conventional,
            ..gas_request()
        }),
    ]
}

/// Catches a construction refusal with the wrong Python class, a message that does not name the bad field or the
/// fuel, or a seasonal-efficiency ceiling that is not the four-decimal ceiling the law gives for that boiler.
#[test]
fn construction_refusals_name_the_class_the_field_and_the_ceiling() {
    for case in refusal_cases_fuel_and_power().into_iter().chain(refusal_cases_seasonal_efficiency()) {
        let error = build(&case.changes, case.seconds).expect_err("a refused construction");
        assert_eq!(error.class_name, case.class_name, "{}: {error}", case.name);
        for part in &case.parts {
            assert!(error.message.contains(part), "{}: {error} lacks {part:?}", case.name);
        }
        if let Some(request) = case.ceiling_request {
            let ceiling = BoilerEfficiencySources::highest_seasonal_efficiency(&request).expect("a ceiling");
            assert!(
                error.message.contains(&format!("is above {ceiling:.4}, the highest")),
                "{}: {error} should name the law's ceiling {ceiling:.4}",
                case.name
            );
        }
    }
}

/// One refused step: its name, input changes, Python's exception class and Python's whole message.
struct StepRefusalCase {
    name: &'static str,
    changes: Vec<(&'static str, f64)>,
    class_name: &'static str,
    message: &'static str,
}

/// The step's refusals, with Python's class and the whole message a caller reads for the round input.
fn step_refusal_cases() -> Vec<StepRefusalCase> {
    vec![
        StepRefusalCase {
            name: "signal above 1",
            changes: vec![("ControlSignal", 1.5)],
            class_name: "ValueError",
            message: "Expected a control signal between 0 and 1, not 1.5", // source: hisim/components/generic_boiler.py
        },
        StepRefusalCase {
            name: "signal below 0",
            changes: vec![("ControlSignal", -0.01)],
            class_name: "ValueError",
            message: "Expected a control signal between 0 and 1, not -0.01", // source: hisim/components/generic_boiler.py
        },
        StepRefusalCase {
            name: "infinite signal",
            changes: vec![("ControlSignal", f64::INFINITY)],
            class_name: "ValueError",
            message: "Expected a control signal between 0 and 1, not inf", // source: hisim/components/generic_boiler.py
        },
        StepRefusalCase {
            name: "NaN signal",
            changes: vec![("ControlSignal", f64::NAN)],
            class_name: "ValueError",
            message: "Expected a control signal between 0 and 1, not nan", // source: hisim/components/generic_boiler.py
        },
        StepRefusalCase {
            name: "parallel mode",
            changes: vec![("OperatingMode", 3.0)],
            class_name: "ValueError",
            message: "Unknown operating mode 3.0", // source: hisim/components/generic_boiler.py
        },
        StepRefusalCase {
            name: "NaN mode",
            changes: vec![("OperatingMode", f64::NAN)],
            class_name: "ValueError",
            message: "Unknown operating mode nan", // source: hisim/components/generic_boiler.py
        },
        StepRefusalCase {
            name: "space-heating ratio above 1",
            changes: vec![("RequestedPartLoadRatioSh", 1.2)],
            class_name: "ValueError",
            message: "Boiler # RequestedPartLoadRatioSh: a part-load ratio is a fraction from 0 to 1, not 1.2.", // source: hisim/part_load.py
        },
        StepRefusalCase {
            name: "NaN space-heating ratio",
            changes: vec![("RequestedPartLoadRatioSh", f64::NAN)],
            class_name: "ValueError",
            message: "Boiler # RequestedPartLoadRatioSh: a part-load ratio is a fraction from 0 to 1, not nan.", // source: hisim/part_load.py
        },
        StepRefusalCase {
            name: "hot-water set temperature above the maximum",
            changes: vec![("OperatingMode", 2.0), ("SupplyTemperatureSetForDHWInCelsius", 80.5)],
            class_name: "SetTemperatureAboveMaximumError",
            message: "The hot-water set temperature 80.5 degC lies above the generator's maximum supply temperature 80.0 degC, so a charge towards it never ends; lower the controller's set temperature or raise the generator's maximum.", // source: rust/hydronics/src/engine.rs capped_hot_water_supply_temperature_c, Python's SetTemperatureAboveMaximumError
        },
    ]
}

/// Catches a refused step that raises the wrong Python class or spells its message differently: control signals
/// outside [0, 1] (including an infinity and a NaN), unknown modes, part-load ratios outside [0, 1] and a hot-water
/// set temperature above the boiler's 80 °C limit each keep their class and the message a caller reads.
#[test]
fn step_refusals_match_python_classes_and_messages() {
    let text = handover_text(&[], STEP_IN_SECONDS);
    let handover = Handover::parse(&text).expect("the example parses");
    for case in step_refusal_cases() {
        let mut twin = GenericBoilerTwin::from_handover(&handover).expect("a valid construction");
        let error = simulate(&handover, &mut twin, &case.changes).expect_err("a refused step");
        assert_eq!(error.class_name, case.class_name, "{}: {error}", case.name);
        assert_eq!(error.message, case.message, "{}", case.name);
    }
}

/// Catches state paths that mix the committed and the current burner state, a kind misfit that is accepted, or an
/// unknown path that is refused: both states start out since an infinitely long time and a float field also takes an
/// int, as Python's dataclass does.
#[test]
fn burner_state_paths_read_and_write_both_states() {
    let text = handover_text(&[], STEP_IN_SECONDS);
    let handover = Handover::parse(&text).expect("the example parses");
    let mut twin = GenericBoilerTwin::from_handover(&handover).expect("a valid construction");
    assert_eq!(
        twin.get_state(),
        vec![
            ("committed_burner_state.is_lit".to_string(), StateValue::Bool(false)),
            ("committed_burner_state.seconds_in_state".to_string(), StateValue::Float(f64::INFINITY)),
            ("burner_state.is_lit".to_string(), StateValue::Bool(false)),
            ("burner_state.seconds_in_state".to_string(), StateValue::Float(f64::INFINITY)),
        ]
    );
    twin.set_state("burner_state.is_lit", &StateValue::Bool(true)).expect("a bool fits");
    twin.set_state("committed_burner_state.seconds_in_state", &StateValue::Float(900.0)).expect("a float fits");
    twin.set_state("burner_state.seconds_in_state", &StateValue::Int(60)).expect("an int fits a float field");
    let state = twin.get_state();
    assert_eq!(state[1], ("committed_burner_state.seconds_in_state".to_string(), StateValue::Float(900.0)));
    assert_eq!(state[2], ("burner_state.is_lit".to_string(), StateValue::Bool(true)));
    assert_eq!(state[3], ("burner_state.seconds_in_state".to_string(), StateValue::Float(60.0)));
    let error = twin.set_state("burner_state.is_lit", &StateValue::Float(1.0)).expect_err("a kind misfit");
    assert_eq!(error.class_name, "ValueError");
    assert_eq!(error.message, "The state value burner_state.is_lit should be Bool, got Float(1.0).");
    twin.set_state("unknown.path", &StateValue::Float(1.0)).expect("an unknown path is ignored");
}
