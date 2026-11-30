//! Unit tests of what the component harness does not name: the values the constructor derives from two configurations
//! against Python, every refusal of a configuration or wiring, the channel and dispatch lookups, the two sums'
//! rounding, the district outputs and the state's memento.
//!
//! The hand-overs have `/task/handover_example.json`'s shape and are built from the checked-in copy of that example;
//! the district and refused wirings edit its configuration, simulation parameters and ports. The expected channel
//! orders, factors and messages were computed with `hisim.rust_engine.standin.component_from_handover` in Python and
//! are written into the tests below.

use hisim_component::numbers::fsum;
use hisim_component::{Component, Handover, Outputs, Refusal, StateValue, Step};
use serde_json::{json, Value};

use crate::dynamic_component::{
    get_all_dynamic_outputs, get_channel_inputs, get_first_dynamic_output, wired_inputs, BUILDINGS_TAG,
    ELECTRICITY_CONSUMPTION_UNCONTROLLED_TAG,
};
use crate::electricity_meter::{
    building_total_in_watt, channel_total_in_watt, grid_exchange_in_watt_hour, GridExchangeInWattHour,
};
use crate::ports::NamedInput;
use crate::ElectricityMeterTwin;

/// The recorded whole hand-over of a 900 s household with a battery, a heat pump, PV and the occupants.
const EXAMPLE: &str = include_str!("handover_example.json");

/// The first `readings_of_channel` refusal: an electricity loss port on the consumption channel.
const LOSS_REFUSAL: &str = concat!(
    "The electricity meter 'ElectricityMeter' reads Battery.ChargingPower, a electricity loss port. A meter reads ",
    "the electricity a component takes in or gives out (its CONSUMPTION and PRODUCTION ports of electricity), ",
    "never a loss, a stored change or another carrier."
);
/// The same refusal for a port of a carrier no electricity meter reads.
const CARRIER_REFUSAL: &str = concat!(
    "The electricity meter 'ElectricityMeter' reads Battery.ChargingPower, a vehicle_electricity consumption port. ",
    "A meter reads the electricity a component takes in or gives out (its CONSUMPTION and PRODUCTION ports of ",
    "electricity), never a loss, a stored change or another carrier."
);
/// The second `readings_of_channel` refusal: a production port tagged as consumption.
const ROLE_REFUSAL: &str = concat!(
    "The electricity meter 'ElectricityMeter' reads PVSystem.ElectricityOutput, an electricity production port, as ",
    "ELECTRICITY_CONSUMPTION_UNCONTROLLED; its role makes it ELECTRICITY_PRODUCTION. Feed it with that tag."
);

/// One edit of the whole component's interface that its constructor must refuse.
struct RefusedInterface {
    /// The case's name, in an assertion.
    name: &'static str,
    /// The edit of the example hand-over.
    edit: fn(&mut Value),
}

/// A copy of the recorded whole hand-over, in `/task/handover_example.json`'s shape.
pub(crate) fn example_handover() -> Value {
    serde_json::from_str(EXAMPLE).expect("the example is JSON")
}

/// Parse a hand-over and build its whole component, including one whose first step would refuse its wiring.
fn twin(handover: &Value) -> (ElectricityMeterTwin, Handover) {
    let parsed = Handover::parse(&handover.to_string()).expect("a hand-over");
    let twin = ElectricityMeterTwin::from_handover(&parsed).expect("a buildable hand-over");
    (twin, parsed)
}

/// A 60 s district meter of the same wiring: two building-tagged feeds in each channel and the district outputs.
fn district_handover() -> Value {
    let mut value = example_handover();
    value["config"]["component_id"]["building"] = json!("District");
    value["component_name"] = json!("District_ElectricityMeter");
    value["seconds_per_timestep"] = json!(60);
    value["simulation_parameters"]["seconds_per_timestep"] = json!(60);
    let mut names = value["output_names"].as_array().expect("output names").clone();
    names.insert(3, json!("SurplusUnusedFromBuildingEMSOutput"));
    names.insert(4, json!("ElectricityConsumptionOfBuildingsInWatt"));
    value["output_names"] = Value::Array(names);
    for entry in value["dynamic_inputs"].as_array_mut().expect("dynamic inputs") {
        let field_name = entry["field_name"].as_str().expect("a field name").to_string();
        let building_tagged = [
            "DischargingPowerFromBattery",
            "ElectricityOutputFromPVSystem",
            "ChargingPowerFromBattery",
            "ElectricalPowerConsumptionFromUTSPConnector",
        ]
        .contains(&field_name.as_str());
        if building_tagged {
            entry["tags"].as_array_mut().expect("tags").insert(0, json!(BUILDINGS_TAG));
        }
    }
    value
}

/// The example hand-over with one wiring the first step refuses.
fn refused_handover(kind: &str) -> Value {
    let mut value = example_handover();
    match kind {
        "loss" => value["input_sources"][0]["energy_port"]["role"] = json!("LOSS"),
        "carrier" => value["input_sources"][0]["energy_port"]["carrier"] = json!("VEHICLE_ELECTRICITY"),
        "role" => {
            let index = value["dynamic_inputs"]
                .as_array()
                .expect("dynamic inputs")
                .iter()
                .position(|entry| entry["field_name"] == "ElectricityOutputFromPVSystem")
                .expect("the PV feed");
            value["dynamic_inputs"][index]["tags"] = json!([ELECTRICITY_CONSUMPTION_UNCONTROLLED_TAG]);
            value["input_sources"][index]["energy_port"]["role"] = json!("PRODUCTION");
        }
        other => panic!("no such refused wiring: {other}"),
    }
    value
}

/// The step's inputs in the hand-over's order, all zero but the named ones.
fn inputs(handover: &Handover, values: &[(&str, f64)]) -> Vec<f64> {
    let mut inputs = vec![0.0; handover.input_names.len()];
    for (name, value) in values {
        let position = handover.input_names.iter().position(|candidate| candidate == name).expect("declared input");
        inputs[position] = *value;
    }
    inputs
}

/// One output's value by name; None for one the step left unset.
fn output(handover: &Handover, outputs: &Outputs, name: &str) -> Option<f64> {
    let position = handover.output_names.iter().position(|candidate| candidate == name).expect("declared output");
    outputs.values()[position]
}

/// One unforced call of the twin, with the hand-over's input order.
fn call(twin: &mut ElectricityMeterTwin, handover: &Handover, values: &[(&str, f64)]) -> Result<Outputs, Refusal> {
    let mut outputs = Outputs::new(handover.output_names.len());
    let inputs = inputs(handover, values);
    twin.simulate(Step { timestep: 0, force_convergence: false }, &inputs, &mut outputs)?;
    Ok(outputs)
}

/// The accepted wiring of one twin, for a test to read its derived values.
fn wiring(twin: &ElectricityMeterTwin) -> &crate::electricity_meter::MeterWiring {
    twin.wiring.as_ref().expect("an accepted wiring")
}

/// One channel's readings as `(input name, factor)`, in Python's summation order.
fn readings(twin: &ElectricityMeterTwin, handover: &Handover, production: bool) -> Vec<(String, f64)> {
    let wiring = wiring(twin);
    let readings = if production { &wiring.production_readings } else { &wiring.consumption_readings };
    readings.iter().map(|reading| (handover.input_names[reading.input.position].clone(), reading.factor)).collect()
}

/// One district sum's inputs by name, in Python `sum`'s order.
fn building_inputs(twin: &ElectricityMeterTwin, handover: &Handover, production: bool) -> Vec<String> {
    let wiring = wiring(twin);
    let inputs = if production { &wiring.production_inputs_building } else { &wiring.consumption_inputs_building };
    inputs.iter().map(|input| handover.input_names[input.position].clone()).collect()
}

/// Build the expected `(input name, factor)` pairs of a Python-derived channel.
fn expected_readings(values: &[(&str, f64)]) -> Vec<(String, f64)> {
    values.iter().map(|(name, factor)| ((*name).to_string(), *factor)).collect()
}

/// Build the expected input names of a Python-derived district sum.
fn expected_names(values: &[&str]) -> Vec<String> {
    values.iter().map(|name| (*name).to_string()).collect()
}

/// The constructor derives both channels, the building feeds, the step length, the district flag and the state as
/// `standin.component_from_handover` computes them for the recorded 900 s household and a 60 s district meter.
#[test]
fn the_constructor_derives_two_configurations_as_python_does() {
    let (household, parsed_household) = twin(&example_handover());
    assert_eq!(household.seconds_per_timestep, 900.0);
    assert!(!household.config.is_district());
    assert!(household.district_outputs.is_none());
    assert_eq!(household.state.current.cumulative_production_in_watt_hour, 0.0);
    assert_eq!(household.state.current.cumulative_consumption_in_watt_hour, 0.0);
    assert_eq!(
        readings(&household, &parsed_household, true),
        expected_readings(&[("DischargingPowerFromBattery", -1.0), ("ElectricityOutputFromPVSystem", 1.0)])
    );
    assert_eq!(
        readings(&household, &parsed_household, false),
        expected_readings(&[
            ("ChargingPowerFromBattery", 1.0),
            ("ElectricalInputPowerBrinePumpFromMoreAdvancedHeatPumpHPLib", 1.0),
            ("ElectricalInputPowerDHWFromMoreAdvancedHeatPumpHPLib", 1.0),
            ("ElectricalInputPowerForCoolingFromMoreAdvancedHeatPumpHPLib", 1.0),
            ("ElectricalInputPowerHeatingRodFromMoreAdvancedHeatPumpHPLib", 1.0),
            ("ElectricalInputPowerSHFromMoreAdvancedHeatPumpHPLib", 1.0),
            ("ElectricalPowerConsumptionFromUTSPConnector", 1.0)
        ])
    );
    assert!(building_inputs(&household, &parsed_household, true).is_empty());
    assert!(building_inputs(&household, &parsed_household, false).is_empty());

    let (district, parsed_district) = twin(&district_handover());
    assert_eq!(district.seconds_per_timestep, 60.0);
    assert_eq!(district.config.component_id.building.as_deref(), Some("District"));
    assert!(district.config.is_district());
    assert!(district.district_outputs.is_some());
    assert_eq!(district.state.current.cumulative_production_in_watt_hour, 0.0);
    assert_eq!(district.state.current.cumulative_consumption_in_watt_hour, 0.0);
    assert_eq!(
        readings(&district, &parsed_district, true),
        expected_readings(&[("DischargingPowerFromBattery", -1.0), ("ElectricityOutputFromPVSystem", 1.0)])
    );
    assert_eq!(readings(&district, &parsed_district, false), readings(&household, &parsed_household, false));
    assert_eq!(
        building_inputs(&district, &parsed_district, true),
        expected_names(&["DischargingPowerFromBattery", "ElectricityOutputFromPVSystem"])
    );
    assert_eq!(
        building_inputs(&district, &parsed_district, false),
        expected_names(&["ChargingPowerFromBattery", "ElectricalPowerConsumptionFromUTSPConnector"])
    );

    let ports = parsed_household.dynamic_ports().expect("dynamic ports");
    let wired = wired_inputs(&parsed_household, ports).expect("wired inputs");
    assert_eq!(wired[0].fullname.fullname, "ElectricityMeter # ChargingPowerFromBattery");
}

/// Every refusal of `readings_of_channel` is held by the constructor and raised at every step, with Python's message.
#[test]
fn every_wiring_refusal_keeps_its_python_class_and_message() {
    for (kind, message) in [("loss", LOSS_REFUSAL), ("carrier", CARRIER_REFUSAL), ("role", ROLE_REFUSAL)] {
        let (mut meter, parsed) = twin(&refused_handover(kind));
        assert!(meter.wiring.is_err(), "{kind}");
        for timestep in [0, 1, 2] {
            let mut outputs = Outputs::new(parsed.output_names.len());
            let inputs = vec![0.0; parsed.input_names.len()];
            meter.save_state();
            meter.restore_state();
            let refusal = meter
                .simulate(Step { timestep, force_convergence: false }, &inputs, &mut outputs)
                .expect_err("refuses every step");
            assert_eq!(refusal.class_name, "ValueError", "{kind}");
            assert_eq!(refusal.python_message(), format!("ValueError: {message}"), "{kind}");
            assert!(outputs.values().iter().all(Option::is_none), "{kind}");
        }
    }
}

/// A missing or mistyped configuration field, a missing run parameter or port, and a district without its outputs
/// all fail at construction as `ValueError`, without a default hiding the interface's drift.
#[test]
fn a_broken_interface_is_refused_at_construction() {
    let error = |edit: fn(&mut Value)| {
        let mut value = example_handover();
        edit(&mut value);
        let parsed = Handover::parse(&value.to_string()).expect("a readable hand-over");
        ElectricityMeterTwin::from_handover(&parsed).expect_err("a refused interface")
    };
    let cases = [
        RefusedInterface {
            name: "a missing identity",
            edit: |value| {
                let _ = value["config"].as_object_mut().expect("config").remove("component_id");
            },
        },
        RefusedInterface {
            name: "a mistyped building",
            edit: |value| value["config"]["component_id"]["building"] = json!(7),
        },
        RefusedInterface {
            name: "a missing cost field",
            edit: |value| {
                let _ = value["config"].as_object_mut().expect("config").remove("lifetime_in_years");
            },
        },
        RefusedInterface {
            name: "no simulation parameters",
            edit: |value| {
                let _ = value.as_object_mut().expect("hand-over").remove("simulation_parameters");
            },
        },
        RefusedInterface {
            name: "no dynamic ports",
            edit: |value| {
                let _ = value.as_object_mut().expect("hand-over").remove("dynamic_inputs");
            },
        },
        RefusedInterface {
            name: "a district without its outputs",
            edit: |value| value["config"]["component_id"]["building"] = json!("District"),
        },
    ];
    for case in cases {
        assert_eq!(error(case.edit).class_name, "ValueError", "{}", case.name);
    }
}

/// `get_channel_inputs` refuses an undeclared channel as Python's `ChannelDeclarationError` does.
#[test]
fn an_undeclared_channel_is_refused_with_python_class() {
    let parsed = Handover::parse(&example_handover().to_string()).expect("a hand-over");
    let ports = parsed.dynamic_ports().expect("dynamic ports");
    let wired = wired_inputs(&parsed, ports).expect("wired inputs");
    let refusal = get_channel_inputs(&wired, "unknown").expect_err("an undeclared channel");
    assert_eq!(refusal.class_name, "ChannelDeclarationError");
    assert_eq!(
        refusal.message,
        "hisim.components.electricity_meter.ElectricityMeter declares no dynamic-connection channel 'unknown'; \
         its channels are ['production', 'consumption_uncontrolled']."
    );
}

/// `get_all_dynamic_outputs` and `get_first_dynamic_output` filter a grown output by weight and every searched tag.
#[test]
fn dynamic_output_lookups_follow_weight_and_tags() {
    let mut value = example_handover();
    value["dynamic_outputs"] = json!([
        {"field_name": "DispatchToBattery_1", "load_type": "ELECTRICITY", "unit": "WATT", "weight": 1,
         "tags": ["ComponentType.BATTERY", "InandOutputType.CHARGE_DISCHARGE"],
         "source_component_class": "Battery", "name_prefix": "DispatchToBattery_",
         "grown_by_a_default_connection": true},
        {"field_name": "DispatchToPV_2", "load_type": "ELECTRICITY", "unit": "WATT", "weight": 2,
         "tags": ["ComponentType.PV"], "source_component_class": "PVSystem", "name_prefix": "DispatchToPV_",
         "grown_by_a_default_connection": true},
        {"field_name": "DispatchToBattery_1b", "load_type": "ELECTRICITY", "unit": "WATT", "weight": 1,
         "tags": ["ComponentType.BATTERY"], "source_component_class": "Battery", "name_prefix": null,
         "grown_by_a_default_connection": false}
    ]);
    let parsed = Handover::parse(&value.to_string()).expect("a hand-over");
    let ports = parsed.dynamic_ports().expect("dynamic ports");
    let tags = ["ComponentType.BATTERY"];
    let matches = get_all_dynamic_outputs(ports.outputs, &tags, 1);
    assert_eq!(
        matches.iter().map(|output| output.field_name.as_str()).collect::<Vec<_>>(),
        ["DispatchToBattery_1", "DispatchToBattery_1b"]
    );
    assert_eq!(
        get_first_dynamic_output(ports.outputs, &tags, 1).map(|output| output.field_name.as_str()),
        Some("DispatchToBattery_1")
    );
    assert!(get_all_dynamic_outputs(ports.outputs, &tags, 2).is_empty());
    assert!(get_all_dynamic_outputs(ports.outputs, &["ComponentType.PV"], 1).is_empty());
}

/// An unconnected feed and a feed whose output declares no energy port are both read with the factor 1.
#[test]
fn unconnected_and_undeclared_ports_are_read_with_one() {
    let mut value = example_handover();
    value["input_sources"][1]["energy_port"] = Value::Null;
    let pv = value["input_names"]
        .as_array()
        .expect("input names")
        .iter()
        .position(|name| name == "ElectricityOutputFromPVSystem")
        .expect("the PV feed");
    value["connected_inputs"][pv] = json!(false);
    value["input_sources"][pv]["load_type"] = Value::Null;
    value["input_sources"][pv]["energy_port"] = Value::Null;
    let (meter, parsed) = twin(&value);
    assert_eq!(
        readings(&meter, &parsed, true),
        expected_readings(&[("DischargingPowerFromBattery", 1.0), ("ElectricityOutputFromPVSystem", 1.0)])
    );
}

/// A battery that is not discharging reads -0.0 with its -1 factor; `fsum` must publish +0.0, not -0.0.
#[test]
fn fsum_turns_a_negated_zero_into_positive_zero() {
    let (mut meter, parsed) = twin(&example_handover());
    let outputs = call(&mut meter, &parsed, &[("DischargingPowerFromBattery", -0.0)]).expect("a step");
    let production = output(&parsed, &outputs, "ElectricityProductionInWatt").expect("published");
    assert_eq!(production.to_bits(), 0.0_f64.to_bits());
    assert_eq!(output(&parsed, &outputs, "ElectricityToGridInWatt"), Some(0.0));
    assert_eq!(output(&parsed, &outputs, "ElectricityFromGridInWatt"), Some(0.0));
    assert!(outputs.values().iter().all(Option::is_some));
}

/// `math.fsum` refuses `inf + -inf` with a ValueError and an overflow of finite summands with an OverflowError.
#[test]
fn fsum_refusals_keep_their_python_classes() {
    let (_, parsed) = twin(&example_handover());
    let meter = ElectricityMeterTwin::from_handover(&parsed).expect("a twin");
    let readings = wiring(&meter).production_readings.clone();
    // The -1 factor of the battery's discharging power turns -inf into +inf, against PV's -inf.
    let infinities = inputs(
        &parsed,
        &[("DischargingPowerFromBattery", f64::NEG_INFINITY), ("ElectricityOutputFromPVSystem", f64::NEG_INFINITY)],
    );
    assert_eq!(channel_total_in_watt(&readings, &infinities).expect_err("inf - inf").class_name, "ValueError");
    let overflow =
        inputs(&parsed, &[("DischargingPowerFromBattery", -1.7e308), ("ElectricityOutputFromPVSystem", 1.7e308)]);
    assert_eq!(channel_total_in_watt(&readings, &overflow).expect_err("overflow").class_name, "OverflowError");
    let nan = inputs(&parsed, &[("ElectricityOutputFromPVSystem", f64::NAN)]);
    assert!(channel_total_in_watt(&readings, &nan).expect("a NaN passes").is_nan());
}

/// Python's `sum` starts from the int 0 and adds left to right, so a lone -0.0 gives +0.0 and 1.0 disappears
/// between 1e16 and -1e16, where `fsum` would keep it.
#[test]
fn the_district_sum_is_python_sum_not_fsum() {
    let ports = [NamedInput::at(0), NamedInput::at(1), NamedInput::at(2)];
    let values = [1e16, 1.0, -1e16];
    assert_eq!(building_total_in_watt(&[], &values), 0.0);
    assert_eq!(building_total_in_watt(&ports, &values), 0.0);
    assert_eq!(fsum(&values).expect("exactly rounded"), 1.0);
    assert_eq!(building_total_in_watt(&ports[..1], &[-0.0]).to_bits(), 0.0_f64.to_bits());
}

/// The Wh difference is `production * seconds / 3600 - consumption * seconds / 3600`, never
/// `(production - consumption) * seconds / 3600`: at 60 s those two round differently.
#[test]
fn the_watt_hour_difference_is_not_the_watt_difference_converted() {
    let mut value = example_handover();
    value["seconds_per_timestep"] = json!(60);
    value["simulation_parameters"]["seconds_per_timestep"] = json!(60);
    let (mut meter, parsed) = twin(&value);
    let production = 4954.350870919409_f64;
    let consumption = 4494.910647887381_f64;
    let outputs = call(
        &mut meter,
        &parsed,
        &[("ElectricityOutputFromPVSystem", production), ("ElectricalPowerConsumptionFromUTSPConnector", consumption)],
    )
    .expect("a step");
    let watt_difference = production - consumption;
    let watt_hour_difference = production * 60.0 / 3600.0 - consumption * 60.0 / 3600.0;
    assert_ne!(watt_hour_difference, watt_difference * 60.0 / 3600.0);
    assert_eq!(output(&parsed, &outputs, "ElectricityAvailable"), Some(watt_difference));
    assert_eq!(output(&parsed, &outputs, "ElectricityToAndFromGrid"), Some(watt_hour_difference));
    assert_eq!(output(&parsed, &outputs, "ElectricityToGrid"), Some(watt_hour_difference));
    assert_eq!(output(&parsed, &outputs, "ElectricityFromGrid"), Some(0.0));
    assert_eq!(output(&parsed, &outputs, "ElectricityProduction"), Some(production * 60.0 / 3600.0));
}

/// A NaN balance publishes 0.0 on both W and both Wh grid outputs but a NaN on the totals and cumulatives.
#[test]
fn a_nan_balance_publishes_zero_grid_exchange() {
    let (mut meter, parsed) = twin(&example_handover());
    let outputs = call(&mut meter, &parsed, &[("ElectricityOutputFromPVSystem", f64::NAN)]).expect("a step");
    for name in ["ElectricityToGridInWatt", "ElectricityFromGridInWatt", "ElectricityToGrid", "ElectricityFromGrid"] {
        assert_eq!(output(&parsed, &outputs, name), Some(0.0), "{name}");
    }
    assert!(output(&parsed, &outputs, "ElectricityAvailable").expect("published").is_nan());
    assert!(output(&parsed, &outputs, "CumulativeProduction").expect("published").is_nan());
}

/// The Wh grid exchange branches on `< 0`, `> 0` and the remaining zero, -0.0 and NaN values.
#[test]
fn the_grid_exchange_follows_pythons_if_elif_else() {
    assert_eq!(
        grid_exchange_in_watt_hour(-2.5),
        GridExchangeInWattHour { electricity_to_grid_in_watt_hour: 0.0, electricity_from_grid_in_watt_hour: 2.5 }
    );
    assert_eq!(
        grid_exchange_in_watt_hour(2.5),
        GridExchangeInWattHour { electricity_to_grid_in_watt_hour: 2.5, electricity_from_grid_in_watt_hour: 0.0 }
    );
    for difference in [0.0, -0.0, f64::NAN] {
        assert_eq!(
            grid_exchange_in_watt_hour(difference),
            GridExchangeInWattHour { electricity_to_grid_in_watt_hour: 0.0, electricity_from_grid_in_watt_hour: 0.0 }
        );
    }
}

/// A district meter writes its two extra outputs from the building feeds, with no factor and Python's `sum`.
#[test]
fn a_district_meter_publishes_its_two_building_sums() {
    let (mut meter, parsed) = twin(&district_handover());
    let outputs = call(
        &mut meter,
        &parsed,
        &[
            ("DischargingPowerFromBattery", -1500.0),
            ("ElectricityOutputFromPVSystem", 2000.0),
            ("ElectricalPowerConsumptionFromUTSPConnector", 350.0),
        ],
    )
    .expect("a step");
    // The building sum reads the feeds raw: a negated port keeps its negative sign.
    assert_eq!(output(&parsed, &outputs, "SurplusUnusedFromBuildingEMSOutput"), Some(500.0));
    assert_eq!(output(&parsed, &outputs, "ElectricityConsumptionOfBuildingsInWatt"), Some(350.0));
    // The channel's factor still turns the discharging power into a positive production.
    assert_eq!(output(&parsed, &outputs, "ElectricityProductionInWatt"), Some(3500.0));
    assert!(outputs.values().iter().all(Option::is_some));
}

/// Only the pass that ends a step counts: every pass starts from the state saved at the step's start.
#[test]
fn repeated_passes_do_not_stack_their_cumulative_totals() {
    let (mut meter, parsed) = twin(&example_handover());
    let step_energy = 1000.0 * 900.0 / 3600.0;
    let mut outputs = Outputs::new(parsed.output_names.len());
    let step = Step { timestep: 0, force_convergence: false };
    meter.save_state();
    for _ in 0..3 {
        meter.restore_state();
        meter
            .simulate(step, &inputs(&parsed, &[("ElectricityOutputFromPVSystem", 1000.0)]), &mut outputs)
            .expect("a pass");
    }
    assert_eq!(output(&parsed, &outputs, "CumulativeProduction"), Some(step_energy));
    meter.save_state();
    meter.restore_state();
    meter
        .simulate(
            Step { timestep: 1, force_convergence: true },
            &inputs(&parsed, &[("ElectricityOutputFromPVSystem", 1000.0)]),
            &mut outputs,
        )
        .expect("a pass");
    assert_eq!(output(&parsed, &outputs, "CumulativeProduction"), Some(2.0 * step_energy));

    let state = meter.get_state();
    assert_eq!(state.len(), 4);
    assert_eq!(
        state[0],
        ("state.cumulative_production_in_watt_hour".to_string(), StateValue::Float(2.0 * step_energy))
    );
    assert_eq!(
        state[2],
        ("previous_state.cumulative_production_in_watt_hour".to_string(), StateValue::Float(step_energy))
    );
    meter.set_state("previous_state.cumulative_production_in_watt_hour", &StateValue::Float(7.5)).expect("fits");
    assert!(meter.set_state("state.cumulative_production_in_watt_hour", &StateValue::Float(0.5)).is_ok());
    assert!(meter.set_state("heatpump.delta_t", &StateValue::Int(5)).is_ok());
}
