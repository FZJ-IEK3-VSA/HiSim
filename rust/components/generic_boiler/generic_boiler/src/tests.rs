//! Unit tests of the boiler's construction, its derived values and Python's refusal messages.
//!
//! Every hand-over is built from the recorded example's shape, with its component name and step length set to those the
//! Python reference uses. The expected floats and messages were recorded from `hisim/components/generic_boiler.py`.

use hisim_component::{Component, Handover, Outputs, Refusal, StateValue, Step};
use serde_json::{json, Value};

use crate::generic_boiler::{
    python_fixed4, python_g, BoilerEfficiencySources, BoilerType, BurnerTimes, CurveRequest, GenericBoilerTwin,
};
use crate::loadtypes::LoadTypes;

/// A recorded whole-component hand-over of a January week at 900 s.
const EXAMPLE: &str = include_str!("../tests/handover_example.json");
/// The example's resolved maximal burner power, in W.
const MAXIMAL_POWER_IN_WATT: f64 = 8558.827420000001;
/// A pellet or wood-chip preset's minimal burner power, a twelfth of the maximal one, in W.
const MINIMAL_POWER_OF_SOLID_FUEL_IN_WATT: f64 = MAXIMAL_POWER_IN_WATT * (1.0 / 12.0);

/// One derived-construction case: its name, configuration changes, step length and Python's derived values.
#[derive(Debug, Clone)]
struct Case {
    /// The case's name in a failure message.
    name: &'static str,
    /// Changes to the example's configuration.
    changes: Vec<(&'static str, Value)>,
    /// The run's step length, in s.
    seconds: i64,
    /// Python's derived values.
    expected: Expected,
}

/// Python's curve, burner, pump and burner-time values of one configuration.
#[derive(Debug, Clone, Copy, PartialEq)]
struct Expected {
    /// `eta_100`, `eta_30` and `g` of the curve on the curve basis.
    curve: [f64; 3],
    /// The curve's efficiency at half load and a 40 °C return.
    curve_at_half: f64,
    /// `eta_100`, `eta_30` and `g` of the burner's curve on the reported basis.
    burner_curve: [f64; 3],
    /// The burner curve's efficiency at half load and a 40 °C return.
    burner_curve_at_half: f64,
    /// The burner's minimal and maximal powers, in W.
    burner_band: [f64; 2],
    /// The pump's minimal and maximal flows, in kg/s.
    pump_band: [f64; 2],
    /// The minimum firing time and pause, in s.
    times: [f64; 2],
    /// Both times counted in whole steps at this case's step length, in s.
    whole_times: [f64; 2],
}

/// One refused construction: its name, changes, step length and Python's whole message.
#[derive(Debug, Clone)]
struct RefusedCase {
    /// The case's name in a failure message.
    name: &'static str,
    /// Changes to the example's configuration.
    changes: Vec<(&'static str, Value)>,
    /// The run's step length, in s.
    seconds: i64,
    /// Python's message, without the exception class.
    message: &'static str,
}

/// One refused step: its name, input changes, Python exception class and whole message.
#[derive(Debug, Clone)]
struct StepRefusalCase {
    /// The case's name in a failure message.
    name: &'static str,
    /// Changes to the plausible command of one step.
    changes: Vec<(&'static str, f64)>,
    /// The Python exception class of the refusal.
    class_name: &'static str,
    /// Python's message, without the exception class.
    message: &'static str,
}

/// A hand-over of the example's shape, with its name and both step lengths set and the configuration changed.
fn handover_text(changes: &[(&str, Value)], seconds: i64) -> String {
    let mut handover: Value = serde_json::from_str(EXAMPLE).expect("the recorded example parses");
    handover["component_name"] = json!("Boiler");
    handover["config"]["component_id"]["name"] = json!("Boiler");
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

/// Assert that two finite floats have exactly the same bits.
fn assert_same(got: f64, expected: f64, label: &str) {
    assert_eq!(got.to_bits(), expected.to_bits(), "{label}: {got:?} against Python's {expected:?}");
}

/// The first four derived-construction cases, recorded from Python.
fn derived_cases_first() -> Vec<Case> {
    vec![
        Case {
            name: "condensing gas, current",
            changes: vec![],
            seconds: 900,
            expected: Expected {
                curve: [0.877, 0.978, 0.003],
                curve_at_half: 0.9448571428571428,
                burner_curve: [0.877, 0.978, 0.003],
                burner_curve_at_half: 0.9448571428571428,
                burner_band: [0.0, MAXIMAL_POWER_IN_WATT],
                pump_band: [0.0, 0.35914314102105266],
                times: [0.0, 0.0],
                whole_times: [0.0, 0.0],
            },
        },
        Case {
            name: "condensing oil, installed in 1995",
            changes: vec![
                ("energy_carrier", json!("Oil")),
                ("boiler_type", json!("CONDENSING")),
                ("installation_year", json!(1995)),
                ("minimal_thermal_power_in_watt", json!(1000.0)),
                ("maximal_thermal_power_in_watt", json!(12000.0)),
            ],
            seconds: 900,
            expected: Expected {
                curve: [0.8601519122516394, 0.9070682118111107, 0.002],
                curve_at_half: 0.8908064119369761,
                burner_curve: [0.9166877186907144, 0.9666877186907143, 0.002131455399061033],
                burner_curve_at_half: 0.9493570681206271,
                burner_band: [938.3259911894273, 11259.911894273127],
                pump_band: [0.0, 0.493867126651659],
                times: [0.0, 0.0],
                whole_times: [0.0, 0.0],
            },
        },
        Case {
            name: "pellets, stated seasonal efficiency 0.85",
            changes: vec![
                ("energy_carrier", json!("Pellets")),
                ("boiler_type", json!("CONVENTIONAL")),
                ("minimal_thermal_power_in_watt", json!(MINIMAL_POWER_OF_SOLID_FUEL_IN_WATT)),
                ("seasonal_efficiency", json!(0.85)),
            ],
            seconds: 900,
            expected: Expected {
                curve: [0.9801254492273386, 0.9432870211812086, 0.0],
                curve_at_half: 0.9538122863372457,
                burner_curve: [0.9801254492273386, 0.9432870211812086, 0.0],
                burner_curve_at_half: 0.9538122863372457,
                burner_band: [713.2356183333334, MAXIMAL_POWER_IN_WATT],
                pump_band: [0.0, 0.401374381334295],
                times: [1800.0, 900.0],
                whole_times: [1800.0, 900.0],
            },
        },
        Case {
            name: "wood chips, 60 s steps",
            changes: vec![
                ("energy_carrier", json!("WoodChips")),
                ("boiler_type", json!("CONVENTIONAL")),
                ("minimal_thermal_power_in_watt", json!(1000.0)),
                ("maximal_thermal_power_in_watt", json!(12000.0)),
            ],
            seconds: 60,
            expected: Expected {
                curve: [0.939, 0.914, 0.0],
                curve_at_half: 0.9211428571428572,
                burner_curve: [0.939, 0.914, 0.0],
                burner_curve_at_half: 0.9211428571428572,
                burner_band: [1000.0, 12000.0],
                pump_band: [0.0, 0.5391387559808613],
                times: [3600.0, 1800.0],
                whole_times: [3600.0, 1800.0],
            },
        },
    ]
}

/// The last three derived-construction cases, including a conventional hydrogen boiler and an IWU vintage.
fn derived_cases_second() -> Vec<Case> {
    vec![
        Case {
            name: "conventional hydrogen, gas curve on hydrogen's reported basis",
            changes: vec![("energy_carrier", json!("Green Hydrogen")), ("boiler_type", json!("CONVENTIONAL"))],
            seconds: 900,
            expected: Expected {
                curve: [0.937, 0.96, 0.0],
                curve_at_half: 0.9534285714285714,
                burner_curve: [0.7927556688897607, 0.812214986269125, 0.0],
                burner_curve_at_half: 0.8066551813035924,
                burner_band: [0.0, 10116.132381331729],
                pump_band: [0.0, 0.3837139374421053],
                times: [0.0, 0.0],
                whole_times: [0.0, 0.0],
            },
        },
        Case {
            name: "conventional gas, installed in 1975, hourly steps",
            changes: vec![
                ("boiler_type", json!("CONVENTIONAL")),
                ("installation_year", json!(1975)),
                ("minimal_thermal_power_in_watt", json!(1000.0)),
                ("maximal_thermal_power_in_watt", json!(12000.0)),
            ],
            seconds: 3600,
            expected: Expected {
                curve: [0.8466877186907144, 0.7966877186907144, 0.0],
                curve_at_half: 0.8109734329764287,
                burner_curve: [0.7632500982546822, 0.7181773942691477, 0.0],
                burner_curve_at_half: 0.7310553096935861,
                burner_band: [1109.3188466360218, 13311.82615963226],
                pump_band: [0.0, 0.48613648920041014],
                times: [0.0, 0.0],
                whole_times: [0.0, 0.0],
            },
        },
        Case {
            name: "condensing gas, installed in 1985, stated seasonal efficiency 0.9",
            changes: vec![("installation_year", json!(1985)), ("seasonal_efficiency", json!(0.9))],
            seconds: 900,
            expected: Expected {
                curve: [0.8636053382528889, 0.9417167050141961, 0.0032493904231806286],
                curve_at_half: 0.9147571853349932,
                burner_curve: [0.8636053382528889, 0.9417167050141961, 0.0032493904231806286],
                burner_curve_at_half: 0.9147571853349932,
                burner_band: [0.0, MAXIMAL_POWER_IN_WATT],
                pump_band: [0.0, 0.35365784923910054],
                times: [0.0, 0.0],
                whole_times: [0.0, 0.0],
            },
        },
    ]
}

/// Every fuel, a vintage and two stated seasonal efficiencies give Python's curve, band, pump and burner times.
#[test]
fn construction_derives_python_values_for_every_fuel() {
    for case in derived_cases_first().into_iter().chain(derived_cases_second()) {
        let twin = build(&case.changes, case.seconds).expect("a valid construction");
        let construction = &twin.construction;
        let expected = case.expected;
        let prefix = case.name;
        assert_same(
            construction.efficiency_curve.efficiency_at_full_load,
            expected.curve[0],
            &format!("{prefix} eta_100"),
        );
        assert_same(
            construction.efficiency_curve.efficiency_at_part_load,
            expected.curve[1],
            &format!("{prefix} eta_30"),
        );
        assert_same(
            construction.efficiency_curve.condensing_gain_per_kelvin,
            expected.curve[2],
            &format!("{prefix} gain"),
        );
        assert_same(
            construction.efficiency_curve.efficiency_at(0.5, 40.0),
            expected.curve_at_half,
            &format!("{prefix} curve at half load"),
        );
        let burner_curve = construction.burner.efficiency_curve;
        assert_same(
            burner_curve.efficiency_at_full_load,
            expected.burner_curve[0],
            &format!("{prefix} burner eta_100"),
        );
        assert_same(burner_curve.efficiency_at_part_load, expected.burner_curve[1], &format!("{prefix} burner eta_30"));
        assert_same(
            burner_curve.condensing_gain_per_kelvin,
            expected.burner_curve[2],
            &format!("{prefix} burner gain"),
        );
        assert_same(
            burner_curve.efficiency_at(0.5, 40.0),
            expected.burner_curve_at_half,
            &format!("{prefix} burner curve at half load"),
        );
        assert_same(
            construction.burner.minimal_power_in_watt,
            expected.burner_band[0],
            &format!("{prefix} burner minimum"),
        );
        assert_same(
            construction.burner.maximal_power_in_watt,
            expected.burner_band[1],
            &format!("{prefix} burner maximum"),
        );
        assert_same(
            construction.pump.minimal_mass_flow_in_kg_per_second,
            expected.pump_band[0],
            &format!("{prefix} pump minimum"),
        );
        assert_same(
            construction.pump.maximal_mass_flow_in_kg_per_second,
            expected.pump_band[1],
            &format!("{prefix} pump maximum"),
        );
        let times = construction.burner_times;
        assert_same(times.minimum_firing_time_in_seconds, expected.times[0], &format!("{prefix} firing time"));
        assert_same(times.minimum_pause_in_seconds, expected.times[1], &format!("{prefix} pause"));
        let step = case.seconds as f64;
        assert_same(
            BurnerTimes::whole_steps_in_seconds(times.minimum_firing_time_in_seconds, step)
                .expect("whole firing steps"),
            expected.whole_times[0],
            &format!("{prefix} firing time in whole steps"),
        );
        assert_same(
            BurnerTimes::whole_steps_in_seconds(times.minimum_pause_in_seconds, step).expect("whole pause steps"),
            expected.whole_times[1],
            &format!("{prefix} pause in whole steps"),
        );
    }
}

/// The current condensing gas boiler's ceiling, from its four curve corners and the GCV conversion.
#[test]
fn the_current_gas_ceiling_matches_python() {
    let request = CurveRequest {
        energy_carrier: LoadTypes::Gas,
        boiler_type: BoilerType::Condensing,
        installation_year: None,
        maximal_power_in_watt: MAXIMAL_POWER_IN_WATT,
        seasonal_efficiency: None,
    };
    let ceiling = BoilerEfficiencySources::highest_seasonal_efficiency(&request).expect("a ceiling");
    assert_same(ceiling, 0.9545092024539877, "current condensing gas ceiling");
}

/// The refusal messages' float formats match Python's `{:g}` and `{:.4f}` for recorded values.
#[test]
fn python_float_formats_in_refusals_match_python() {
    let cases: &[(f64, &str, &str)] = &[
        (0.0, "0", "0.0000"),
        (-0.0, "-0", "-0.0000"),
        (8800.0, "8800", "8800.0000"),
        (12000.0, "12000", "12000.0000"),
        (8558.827420000001, "8558.83", "8558.8274"),
        (1000000.0, "1e+06", "1000000.0000"),
        (999999.9, "1e+06", "999999.9000"),
        (1.23456789e-5, "1.23457e-05", "0.0000"),
        (0.0001, "0.0001", "0.0001"),
        (0.1, "0.1", "0.1000"),
        (9.999999, "10", "10.0000"),
        (f64::INFINITY, "inf", "inf"),
        (f64::NEG_INFINITY, "-inf", "-inf"),
        (f64::NAN, "nan", "nan"),
    ];
    for (value, general, fixed4) in cases {
        assert_eq!(python_g(*value), *general, "the general format of {value:?}");
        assert_eq!(python_fixed4(*value), *fixed4, "the four-decimal format of {value:?}");
    }
}

/// Pellet and wood-chip minimum times are counted in whole steps at 900 s, 60 s and 3600 s.
#[test]
fn burner_times_round_down_to_whole_steps() {
    let pellets = BurnerTimes::of_fuel(LoadTypes::Pellets);
    let chips = BurnerTimes::of_fuel(LoadTypes::WoodChips);
    for (step, pellet_firing, pellet_pause, chip_firing, chip_pause) in
        [(900.0, 1800.0, 900.0, 3600.0, 1800.0), (60.0, 1800.0, 900.0, 3600.0, 1800.0), (3600.0, 0.0, 0.0, 3600.0, 0.0)]
    {
        assert_same(
            BurnerTimes::whole_steps_in_seconds(pellets.minimum_firing_time_in_seconds, step).expect("pellet firing"),
            pellet_firing,
            "pellet firing in whole steps",
        );
        assert_same(
            BurnerTimes::whole_steps_in_seconds(pellets.minimum_pause_in_seconds, step).expect("pellet pause"),
            pellet_pause,
            "pellet pause in whole steps",
        );
        assert_same(
            BurnerTimes::whole_steps_in_seconds(chips.minimum_firing_time_in_seconds, step).expect("chip firing"),
            chip_firing,
            "wood-chip firing in whole steps",
        );
        assert_same(
            BurnerTimes::whole_steps_in_seconds(chips.minimum_pause_in_seconds, step).expect("chip pause"),
            chip_pause,
            "wood-chip pause in whole steps",
        );
    }
}

/// The fuel, power and minimum-power refusals of the construction, with Python's whole message.
fn refusal_cases_fuel_and_power() -> Vec<RefusedCase> {
    vec![
        RefusedCase {
            name: "pellets without minimal power",
            changes: vec![
                ("energy_carrier", json!("Pellets")),
                ("boiler_type", json!("CONVENTIONAL")),
                ("minimal_thermal_power_in_watt", json!(0.0)),
            ],
            seconds: 900,
            message: "Boiler: a Pellets burner keeps a minimum firing time and burns at least its minimal power while it is held lit, so its minimal_thermal_power_in_watt must be above 0, not 0.0.",
        },
        RefusedCase {
            name: "wood chips without minimal power",
            changes: vec![
                ("energy_carrier", json!("WoodChips")),
                ("boiler_type", json!("CONVENTIONAL")),
                ("minimal_thermal_power_in_watt", json!(0.0)),
            ],
            seconds: 60,
            message: "Boiler: a WoodChips burner keeps a minimum firing time and burns at least its minimal power while it is held lit, so its minimal_thermal_power_in_watt must be above 0, not 0.0.",
        },
        RefusedCase {
            name: "electricity has no sourced row",
            changes: vec![("energy_carrier", json!("Electricity"))],
            seconds: 900,
            message: "No sourced combustion efficiency for a boiler burning LoadTypes.ELECTRICITY: the sources cover gas, oil, hydrogen (as gas), pellets and wood chips.",
        },
        RefusedCase {
            name: "district heating has no sourced row",
            changes: vec![("energy_carrier", json!("DistrictHeating"))],
            seconds: 900,
            message: "No sourced combustion efficiency for a boiler burning LoadTypes.DISTRICTHEATING: the sources cover gas, oil, hydrogen (as gas), pellets and wood chips.",
        },
        RefusedCase {
            name: "water has no energy-balance carrier",
            changes: vec![("energy_carrier", json!("Water"))],
            seconds: 900,
            message: "<LoadTypes.WATER: 'Water'> is not a fuel with an energy-balance carrier.",
        },
        RefusedCase {
            name: "zero maximal power",
            changes: vec![("maximal_thermal_power_in_watt", json!(0.0))],
            seconds: 900,
            message: "The boiler's maximal_thermal_power_in_watt must be a finite power above 0 W, got 0.0: the efficiency's size law and the pump's largest flow need it.",
        },
        RefusedCase {
            name: "negative maximal power",
            changes: vec![("maximal_thermal_power_in_watt", json!(-5.0))],
            seconds: 900,
            message: "The boiler's maximal_thermal_power_in_watt must be a finite power above 0 W, got -5.0: the efficiency's size law and the pump's largest flow need it.",
        },
        RefusedCase {
            name: "NaN maximal power",
            changes: vec![("maximal_thermal_power_in_watt", Value::Null)],
            seconds: 900,
            message: "The boiler's maximal_thermal_power_in_watt must be a finite power above 0 W, got nan: the efficiency's size law and the pump's largest flow need it.",
        },
    ]
}

/// The seasonal-efficiency refusals of the construction, with Python's whole message.
fn refusal_cases_seasonal_efficiency() -> Vec<RefusedCase> {
    vec![
        RefusedCase {
            name: "condensing gas above its ceiling",
            changes: vec![("seasonal_efficiency", json!(0.96))],
            seconds: 900,
            message: "A seasonal efficiency of 0.96 is above 0.9545, the highest a CONDENSING Gas boiler of 8558.83 W (a current one) can take: it would scale the boiler's curve above 1 on the gross calorific value; the stated value must be the Ecodesign seasonal space heating efficiency eta_s of the energy label, on the gross calorific value.",
        },
        RefusedCase {
            name: "conventional oil above its ceiling",
            changes: vec![
                ("energy_carrier", json!("Oil")),
                ("boiler_type", json!("CONVENTIONAL")),
                ("seasonal_efficiency", json!(0.92)),
            ],
            seconds: 900,
            message: "A seasonal efficiency of 0.92 is above 0.9050, the highest a CONVENTIONAL Oil boiler of 8558.83 W (a current one) can take: it would scale the boiler's curve above 1 on the net calorific value; the boiler's efficiency curve is stated on the net calorific value, on which a boiler that does not condense cannot exceed 1: its heat would exceed the fuel it burns.",
        },
        RefusedCase {
            name: "1975 gas above its ceiling",
            changes: vec![
                ("boiler_type", json!("CONVENTIONAL")),
                ("installation_year", json!(1975)),
                ("seasonal_efficiency", json!(0.9)),
            ],
            seconds: 900,
            message: "A seasonal efficiency of 0.9 is above 0.8261, the highest a CONVENTIONAL Gas boiler of 8558.83 W (installed in 1975) can take: it would scale the boiler's curve above 1 on the net calorific value; the boiler's efficiency curve is stated on the net calorific value, on which a boiler that does not condense cannot exceed 1: its heat would exceed the fuel it burns.",
        },
        RefusedCase {
            name: "pellets above their ceiling",
            changes: vec![
                ("energy_carrier", json!("Pellets")),
                ("boiler_type", json!("CONVENTIONAL")),
                ("minimal_thermal_power_in_watt", json!(MINIMAL_POWER_OF_SOLID_FUEL_IN_WATT)),
                ("seasonal_efficiency", json!(0.9)),
            ],
            seconds: 900,
            message: "A seasonal efficiency of 0.9 is above 0.8678, the highest a CONVENTIONAL Pellets boiler of 8558.83 W (a current one) can take: it would scale the boiler's curve above 1 on the net calorific value; the boiler's efficiency curve is stated on the net calorific value, on which a boiler that does not condense cannot exceed 1: its heat would exceed the fuel it burns.",
        },
    ]
}

/// Every refusal of the construction is a `ValueError` with Python's message.
#[test]
fn construction_refusals_match_python_messages() {
    for case in refusal_cases_fuel_and_power().into_iter().chain(refusal_cases_seasonal_efficiency()) {
        let error = build(&case.changes, case.seconds).expect_err("a refused construction");
        assert_eq!(error.class_name, "ValueError", "{}: {error}", case.name);
        assert_eq!(error.message, case.message, "{}", case.name);
    }
}

/// Set one input of a call by the port's name.
fn set_input(handover: &Handover, values: &mut [f64], name: &str, value: f64) {
    let index = handover.input_names.iter().position(|candidate| candidate.as_str() == name).expect("declared");
    values[index] = value;
}

/// Run one step with the plausible command of the harness and a few changed inputs.
fn simulate_with_changes(
    handover: &Handover,
    twin: &mut GenericBoilerTwin,
    changes: &[(&str, f64)],
) -> Result<(), Refusal> {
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
    twin.simulate(Step { timestep: 0, force_convergence: false }, &values, &mut outputs)
}

/// The step's refusals name the Python class and carry Python's message.
#[test]
fn step_refusals_match_python_classes_and_messages() {
    let text = handover_text(&[], 900);
    let handover = Handover::parse(&text).expect("the example parses");
    let cases = vec![
        StepRefusalCase {
            name: "signal above 1",
            changes: vec![("ControlSignal", 1.5)],
            class_name: "ValueError",
            message: "Expected a control signal between 0 and 1, not 1.5",
        },
        StepRefusalCase {
            name: "NaN signal",
            changes: vec![("ControlSignal", f64::NAN)],
            class_name: "ValueError",
            message: "Expected a control signal between 0 and 1, not nan",
        },
        StepRefusalCase {
            name: "parallel mode",
            changes: vec![("OperatingMode", 3.0)],
            class_name: "ValueError",
            message: "Unknown operating mode 3.0",
        },
        StepRefusalCase {
            name: "space-heating ratio above 1",
            changes: vec![("RequestedPartLoadRatioSh", 1.2)],
            class_name: "ValueError",
            message: "Boiler # RequestedPartLoadRatioSh: a part-load ratio is a fraction from 0 to 1, not 1.2.",
        },
        StepRefusalCase {
            name: "hot-water set temperature above the maximum",
            changes: vec![("OperatingMode", 2.0), ("SupplyTemperatureSetForDHWInCelsius", 80.5)],
            class_name: "SetTemperatureAboveMaximumError",
            message: "The hot-water set temperature 80.5 degC lies above the generator's maximum supply temperature 80.0 degC, so a charge towards it never ends; lower the controller's set temperature or raise the generator's maximum.",
        },
    ];
    for case in cases {
        let mut twin = GenericBoilerTwin::from_handover(&handover).expect("a valid construction");
        let error = simulate_with_changes(&handover, &mut twin, &case.changes).expect_err("a refused step");
        assert_eq!(error.class_name, case.class_name, "{}: {error}", case.name);
        assert_eq!(error.message, case.message, "{}", case.name);
    }
}

/// `get_state` and `set_state` read and write the two burner states under Python's dotted paths.
#[test]
fn burner_state_paths_read_and_write_both_states() {
    let text = handover_text(&[], 900);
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
    let state = twin.get_state();
    assert_eq!(state[1], ("committed_burner_state.seconds_in_state".to_string(), StateValue::Float(900.0)));
    assert_eq!(state[2], ("burner_state.is_lit".to_string(), StateValue::Bool(true)));
    assert!(twin.set_state("burner_state.is_lit", &StateValue::Float(1.0)).is_err());
    twin.set_state("unknown.path", &StateValue::Float(1.0)).expect("an unknown path is ignored");
}
