//! Unit tests of properties the component harness cannot name: the constructor's derived wiring, the branches an
//! edge input takes, the two summation and conversion orders, the state's memento and every refusal's Python class
//! and message.
//!
//! `tests/rust_twins/test_electricity_meter.py` compares the whole component with Python on every case, live, and
//! replays recorded traces; no test here holds a value Python printed. Expected values follow from the meter's law:
//! each channel is the sum of its tagged feeds, a W total over a step of `seconds` s is `W * seconds / 3600` Wh,
//! and the grid exchange is the positive or negative part of that balance. Fixed spellings and constants from
//! Python's code carry `// source:` on their line.

use hisim_component::numbers::fsum;
use hisim_component::{Component, Handover, Outputs, Refusal, StateValue, Step};
use serde_json::{json, Value};

use crate::dynamic_component::{
    get_all_dynamic_outputs, get_channel_inputs, get_first_dynamic_output, wired_inputs, BUILDINGS_TAG,
    ELECTRICITY_CONSUMPTION_UNCONTROLLED_TAG, ELECTRICITY_PRODUCTION_TAG,
};
use crate::electricity_meter::{
    building_total_in_watt, channel_total_in_watt, grid_exchange_in_watt_hour, GridExchangeInWattHour, MeterWiring,
};
use crate::loadtypes::DistrictNames;
use crate::ports::NamedInput;
use crate::ElectricityMeterTwin;

/// The checked-in whole hand-over of a 900 s household with a battery, a heat pump, PV and the occupants.
const EXAMPLE: &str = include_str!("handover_example.json"); // source: src/handover_example.json, the checked-in example

/// The seconds in one hour, the divisor of `ElectricityMeter.i_simulate`'s W-to-Wh conversion.
const SECONDS_PER_HOUR: f64 = crate::electricity_meter::SECONDS_PER_HOUR; // source: hisim/components/electricity_meter.py, i_simulate

/// One value of Python's `DistrictNames.DISTRICT`.
const DISTRICT_NAME: &str = "District"; // source: hisim/loadtypes.py, DistrictNames.DISTRICT
/// The wire spelling of `EnergyRole.LOSS`.
const LOSS_ROLE: &str = "LOSS"; // source: hisim/loadtypes.py, EnergyRole.LOSS
/// The wire spelling of `EnergyRole.PRODUCTION`.
const PRODUCTION_ROLE: &str = "PRODUCTION"; // source: hisim/loadtypes.py, EnergyRole.PRODUCTION
/// The wire spelling of `EnergyBalanceCarrier.VEHICLE_ELECTRICITY`.
const VEHICLE_CARRIER: &str = "VEHICLE_ELECTRICITY"; // source: hisim/loadtypes.py, EnergyBalanceCarrier.VEHICLE_ELECTRICITY

/// Python's first district output, declared after the first three W outputs.
const SURPLUS_OUTPUT: &str = "SurplusUnusedFromBuildingEMSOutput"; // source: hisim/components/electricity_meter.py, __init__
/// Python's second district output, declared after the first three W outputs.
const BUILDING_CONSUMPTION_OUTPUT: &str = "ElectricityConsumptionOfBuildingsInWatt"; // source: hisim/components/electricity_meter.py, __init__

/// The current state's production total, in Wh.
const PRODUCTION_STATE_PATH: &str = "state.cumulative_production_in_watt_hour"; // source: hisim/components/electricity_meter.py, ElectricityMeterState
/// The saved state's production total, in Wh.
const SAVED_PRODUCTION_STATE_PATH: &str = "previous_state.cumulative_production_in_watt_hour"; // source: hisim/components/electricity_meter.py, ElectricityMeterState

/// Python's `ChannelDeclarationError` class name.
const CHANNEL_DECLARATION_ERROR: &str = "ChannelDeclarationError"; // source: hisim/dynamic_component.py, get_channel
/// Python's refusal for a key `ElectricityMeter.CHANNELS` does not declare.
const CHANNEL_REFUSAL_MESSAGE: &str = concat!(
    "hisim.components.electricity_meter.ElectricityMeter declares no dynamic-connection channel 'unknown'; ",
    "its channels are ['production', 'consumption_uncontrolled']."
); // source: hisim/dynamic_component.py, get_channel; hisim/components/electricity_meter.py, CHANNELS
/// What CPython's `math.fsum` says when infinities of both signs meet.
const INF_SUM_MESSAGE: &str = "-inf + inf in fsum"; // source: CPython's math.fsum ValueError
/// What CPython's `math.fsum` says when finite summands overflow in an intermediate sum.
const OVERFLOW_MESSAGE: &str = "intermediate overflow in fsum"; // source: CPython's math.fsum OverflowError

/// The first `readings_of_channel` refusal: an electricity loss port on the consumption channel.
const LOSS_REFUSAL: &str = concat!(
    "The electricity meter 'ElectricityMeter' reads Battery.ChargingPower, a electricity loss port. A meter reads ",
    "the electricity a component takes in or gives out (its CONSUMPTION and PRODUCTION ports of electricity), ",
    "never a loss, a stored change or another carrier."
); // source: hisim/components/electricity_meter.py, readings_of_channel
/// The same refusal for a port of a carrier no electricity meter reads.
const CARRIER_REFUSAL: &str = concat!(
    "The electricity meter 'ElectricityMeter' reads Battery.ChargingPower, a vehicle_electricity consumption port. ",
    "A meter reads the electricity a component takes in or gives out (its CONSUMPTION and PRODUCTION ports of ",
    "electricity), never a loss, a stored change or another carrier."
); // source: hisim/components/electricity_meter.py, readings_of_channel
/// The second `readings_of_channel` refusal: a production port tagged as consumption.
const ROLE_REFUSAL: &str = concat!(
    "The electricity meter 'ElectricityMeter' reads PVSystem.ElectricityOutput, an electricity production port, as ",
    "ELECTRICITY_CONSUMPTION_UNCONTROLLED; its role makes it ELECTRICITY_PRODUCTION. Feed it with that tag."
); // source: hisim/components/electricity_meter.py, readings_of_channel

/// One edit of the whole component's interface that its constructor must refuse.
struct RefusedInterface {
    /// The case's name, in an assertion.
    name: &'static str,
    /// The edit of the example hand-over.
    edit: fn(&mut Value),
    /// The part of the refusal a caller needs to find the broken field.
    message_part: &'static str,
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

/// Change both spellings of the run's step length to a round number of seconds.
fn set_seconds_per_timestep(handover: &mut Value, seconds: i64) {
    handover["seconds_per_timestep"] = json!(seconds);
    handover["simulation_parameters"]["seconds_per_timestep"] = json!(seconds);
}

/// A 60 s district meter of the same wiring: two building-tagged feeds in each channel and the district outputs.
fn district_handover() -> Value {
    let mut value = example_handover();
    value["config"]["component_id"]["building"] = json!(DISTRICT_NAME);
    value["component_name"] = json!("District_ElectricityMeter");
    set_seconds_per_timestep(&mut value, 60);
    let mut names = value["output_names"].as_array().expect("output names").clone();
    names.insert(3, json!(SURPLUS_OUTPUT));
    names.insert(4, json!(BUILDING_CONSUMPTION_OUTPUT));
    value["output_names"] = Value::Array(names);
    // Two production and two consumption feeds become buildings' feeds.
    let building_feeds = [
        "DischargingPowerFromBattery",
        "ElectricityOutputFromPVSystem",
        "ChargingPowerFromBattery",
        "ElectricalPowerConsumptionFromUTSPConnector",
    ]; // source: src/handover_example.json, dynamic_inputs
    for entry in value["dynamic_inputs"].as_array_mut().expect("dynamic inputs") {
        let field_name = entry["field_name"].as_str().expect("a field name").to_string();
        if building_feeds.contains(&field_name.as_str()) {
            entry["tags"].as_array_mut().expect("tags").insert(0, json!(BUILDINGS_TAG));
        }
    }
    value
}

/// The example hand-over with one wiring the first step refuses.
fn refused_handover(kind: &str) -> Value {
    let mut value = example_handover();
    match kind {
        "loss" => value["input_sources"][0]["energy_port"]["role"] = json!(LOSS_ROLE),
        "carrier" => value["input_sources"][0]["energy_port"]["carrier"] = json!(VEHICLE_CARRIER),
        "role" => {
            let index = value["dynamic_inputs"]
                .as_array()
                .expect("dynamic inputs")
                .iter()
                .position(|entry| entry["field_name"] == "ElectricityOutputFromPVSystem")
                .expect("the PV feed");
            value["dynamic_inputs"][index]["tags"] = json!([ELECTRICITY_CONSUMPTION_UNCONTROLLED_TAG]);
            value["input_sources"][index]["energy_port"]["role"] = json!(PRODUCTION_ROLE);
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
    // source: hisim/components/electricity_meter.py, ElectricityMeter's output class constants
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
fn wiring(twin: &ElectricityMeterTwin) -> &MeterWiring {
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

/// The channel law's expected `(input name, factor)` pairs.
fn expected_readings(values: &[(&str, f64)]) -> Vec<(String, f64)> {
    values.iter().map(|(name, factor)| ((*name).to_string(), *factor)).collect()
}

/// The `(weight, source component, source output)` key of Python's stable summation sort.
fn summation_key(entry: &Value) -> (i64, String, String) {
    // source: hisim/config/channels.py, ResolvedDynamicConnection.order_key
    (
        entry["weight"].as_i64().expect("a weight"),
        entry["source_object_name"].as_str().unwrap_or("").to_string(),
        entry["source_field_name"].as_str().unwrap_or("").to_string(),
    )
}

/// The grown inputs carrying every searched tag, in Python's stable summation order.
fn fields_with_tags(handover: &Value, tags: &[&str]) -> Vec<Value> {
    let mut entries: Vec<Value> = handover["dynamic_inputs"]
        .as_array()
        .expect("dynamic inputs")
        .iter()
        .filter(|entry| {
            let on_input = entry["tags"].as_array().expect("tags");
            tags.iter().all(|tag| on_input.iter().any(|candidate| candidate.as_str() == Some(*tag)))
        })
        .cloned()
        .collect();
    entries.sort_by_key(summation_key);
    entries
}

/// Whether a connected feed's source declares a port published with the opposite sign of its role.
fn source_negated(handover: &Value, field_name: &str) -> bool {
    // An unconnected feed, or one whose output declares no load type, has no energy port to read.
    // source: hisim/dynamic_component.py, WiredInput.source_energy_port; hisim/energy_port.py, EnergyPort.negated
    let position = handover["input_names"]
        .as_array()
        .expect("input names")
        .iter()
        .position(|candidate| candidate.as_str() == Some(field_name))
        .expect("a declared input");
    let connected = handover["connected_inputs"][position].as_bool().expect("a connection flag");
    let source = &handover["input_sources"][position];
    connected && source["load_type"].as_str().is_some() && source["energy_port"]["negated"].as_bool() == Some(true)
}

/// What `readings_of_channel` gives from a hand-over's tags, connection flags and source ports.
fn channel_law_readings(handover: &Value, channel_tag: &str) -> Vec<(String, f64)> {
    // A feed joins the channel whose flow tag it carries; a negated port is read with -1, every other feed with 1.
    // source: hisim/components/electricity_meter.py, readings_of_channel
    fields_with_tags(handover, &[channel_tag])
        .iter()
        .map(|entry| {
            let name = entry["field_name"].as_str().expect("a field name").to_string();
            let factor = if source_negated(handover, &name) { -1.0 } else { 1.0 };
            (name, factor)
        })
        .collect()
}

/// What a district's building sum gives: the feeds carrying both the channel tag and the buildings tag.
fn building_law_inputs(handover: &Value, channel_tag: &str) -> Vec<String> {
    // source: hisim/components/electricity_meter.py, i_simulate's two building tag queries
    fields_with_tags(handover, &[channel_tag, BUILDINGS_TAG])
        .iter()
        .map(|entry| entry["field_name"].as_str().expect("a field name").to_string())
        .collect()
}

/// One production channel's `(input name, factor)` pairs from a built hand-over.
fn production_readings(handover: &Value) -> Vec<(String, f64)> {
    let (meter, parsed) = twin(handover);
    readings(&meter, &parsed, true)
}

/// Every wired input's `ComponentInput.fullname` is its own component name and field name, at its own position.
fn assert_wired_fullnames(handover: &Handover) {
    let ports = handover.dynamic_ports().expect("dynamic ports");
    let wired = wired_inputs(handover, ports).expect("wired inputs");
    assert_eq!(wired.len(), ports.inputs.len());
    for (wired_input, entry) in wired.iter().zip(ports.inputs) {
        let expected = format!("{} # {}", handover.component_name, entry.field_name); // source: hisim/component.py, ComponentInput.fullname
        assert_eq!(wired_input.fullname.fullname, expected);
        let position = handover.input_names.iter().position(|name| name == &entry.field_name).expect("declared input");
        assert_eq!(wired_input.position, position);
    }
}

/// A float of a state snapshot, refusing a missing path or a value Python would hold under another kind.
fn state_float(state: &[(String, StateValue)], path: &str) -> f64 {
    let (_, value) = state.iter().find(|(name, _)| name == path).unwrap_or_else(|| panic!("no state path {path}"));
    match value {
        StateValue::Float(number) => *number,
        other => panic!("{path} holds {other:?}, not a float"),
    }
}

/// Catches a constructor that defaults the run's step length, starts a memento at a nonzero total or gives a plain
/// building district outputs.
#[test]
fn construction_reads_the_step_length_and_starts_both_references_at_zero() {
    let value = example_handover();
    let declared_seconds = value["simulation_parameters"]["seconds_per_timestep"].as_f64().expect("a step length");
    let (meter, _) = twin(&value);
    assert_eq!(meter.seconds_per_timestep, declared_seconds);
    assert!(!meter.config.is_district());
    assert!(meter.district_outputs.is_none());
    assert_eq!(meter.state.current, meter.state.saved);
    for total in [
        meter.state.current.cumulative_production_in_watt_hour,
        meter.state.current.cumulative_consumption_in_watt_hour,
        meter.state.saved.cumulative_production_in_watt_hour,
        meter.state.saved.cumulative_consumption_in_watt_hour,
    ] {
        assert_eq!(total.to_bits(), 0.0_f64.to_bits());
    }

    let mut short_step = value;
    set_seconds_per_timestep(&mut short_step, 60);
    assert_eq!(short_step["seconds_per_timestep"], json!(60));
    assert_eq!(short_step["simulation_parameters"]["seconds_per_timestep"], json!(60));
    let (short_meter, _) = twin(&short_step);
    assert_eq!(short_meter.seconds_per_timestep, 60.0);
}

/// Catches a district test that accepts an ordinary building or an enum member's name/case, or that binds the two
/// district outputs without publishing them.
#[test]
fn district_buildings_declare_and_publish_the_two_extra_outputs() {
    let (household, _) = twin(&example_handover());
    assert!(!household.config.is_district());
    assert!(household.district_outputs.is_none());
    let (district, _) = twin(&district_handover());
    assert_eq!(district.seconds_per_timestep, 60.0);
    assert_eq!(district.config.component_id.building.as_deref(), Some(DISTRICT_NAME));
    assert_eq!(district.state.current, district.state.saved);
    assert_eq!(district.state.current.cumulative_production_in_watt_hour.to_bits(), 0.0_f64.to_bits());
    assert_eq!(district.state.current.cumulative_consumption_in_watt_hour.to_bits(), 0.0_f64.to_bits());

    let district_names = DistrictNames::VALUES; // source: hisim/loadtypes.py, class DistrictNames
    for name in district_names {
        let mut value = district_handover();
        value["config"]["component_id"]["building"] = json!(name);
        let (mut meter, parsed) = twin(&value);
        assert_eq!(meter.config.component_id.building.as_deref(), Some(name), "{name}");
        assert!(meter.config.is_district(), "{name}");
        assert!(meter.district_outputs.is_some(), "{name}");
        let outputs = call(&mut meter, &parsed, &[]).expect("a step");
        assert_eq!(output(&parsed, &outputs, SURPLUS_OUTPUT), Some(0.0), "{name}");
        assert_eq!(output(&parsed, &outputs, BUILDING_CONSUMPTION_OUTPUT), Some(0.0), "{name}");
        assert!(outputs.values().iter().all(Option::is_some), "{name}");
    }

    for building in ["BUI1", "DISTRICT", "district"] {
        let mut value = district_handover();
        value["config"]["component_id"]["building"] = json!(building);
        let (mut meter, parsed) = twin(&value);
        assert!(!meter.config.is_district(), "{building}");
        assert!(meter.district_outputs.is_none(), "{building}");
        let outputs = call(&mut meter, &parsed, &[]).expect("a step");
        assert_eq!(output(&parsed, &outputs, SURPLUS_OUTPUT), None, "{building}");
        assert_eq!(output(&parsed, &outputs, BUILDING_CONSUMPTION_OUTPUT), None, "{building}");
    }
}

/// Catches a channel that reads an untagged feed, forgets the -1 of a negated port, or sums its feeds out of
/// Python's declared order.
#[test]
fn channel_readings_follow_each_feeds_tag_and_negated_port() {
    for value in [example_handover(), district_handover()] {
        let (meter, parsed) = twin(&value);
        for (production, tag) in [(true, ELECTRICITY_PRODUCTION_TAG), (false, ELECTRICITY_CONSUMPTION_UNCONTROLLED_TAG)]
        {
            let expected = channel_law_readings(&value, tag);
            let actual = readings(&meter, &parsed, production);
            assert_eq!(actual.len(), fields_with_tags(&value, &[tag]).len(), "{tag}");
            assert_eq!(actual, expected, "{tag}");
        }
        let production_names: Vec<String> =
            channel_law_readings(&value, ELECTRICITY_PRODUCTION_TAG).into_iter().map(|(name, _)| name).collect();
        let consumption_names: Vec<String> = channel_law_readings(&value, ELECTRICITY_CONSUMPTION_UNCONTROLLED_TAG)
            .into_iter()
            .map(|(name, _)| name)
            .collect();
        assert!(production_names.iter().all(|name| !consumption_names.contains(name)));
    }
}

/// Catches a fullname built from a feed's source instead of the meter and its field, or a building sum that reads
/// an untagged feed, applies a channel factor or loses Python's summation order.
#[test]
fn wired_fullnames_and_district_subsets_follow_the_handover() {
    let household_value = example_handover();
    let (household, parsed_household) = twin(&household_value);
    assert_wired_fullnames(&parsed_household);
    assert!(building_inputs(&household, &parsed_household, true).is_empty());
    assert!(building_inputs(&household, &parsed_household, false).is_empty());

    let district_value = district_handover();
    let (district, parsed_district) = twin(&district_value);
    assert_wired_fullnames(&parsed_district);
    let production_feeds = building_law_inputs(&district_value, ELECTRICITY_PRODUCTION_TAG);
    let consumption_feeds = building_law_inputs(&district_value, ELECTRICITY_CONSUMPTION_UNCONTROLLED_TAG);
    assert_eq!(production_feeds.len(), 2);
    assert_eq!(consumption_feeds.len(), 2);
    assert_eq!(building_inputs(&district, &parsed_district, true), production_feeds);
    assert_eq!(building_inputs(&district, &parsed_district, false), consumption_feeds);
    for name in production_feeds.iter().chain(consumption_feeds.iter()) {
        assert!(parsed_district.input_names.contains(name), "{name}");
    }
}

/// Catches a step that swaps production and consumption, exports and imports at once, or converts W to Wh with
/// the wrong step length.
#[test]
fn a_step_sums_the_two_channels_and_bills_the_difference() {
    let (mut meter, parsed) = twin(&example_handover());
    let seconds = meter.seconds_per_timestep;
    let watt_hours = |watt: f64| watt * seconds / SECONDS_PER_HOUR;
    // 1 kW of PV, 2 kW of heat pump and 0.5 kW of occupants: 1 kW produced, 2.5 kW consumed, 1.5 kW imported.
    // source: hisim/components/electricity_meter.py, ElectricityMeter's class docstring
    let outputs = call(
        &mut meter,
        &parsed,
        &[
            ("ElectricityOutputFromPVSystem", 1000.0),
            ("ElectricalInputPowerSHFromMoreAdvancedHeatPumpHPLib", 2000.0),
            ("ElectricalPowerConsumptionFromUTSPConnector", 500.0),
        ],
    )
    .expect("a step");
    let production = 1000.0;
    let consumption = 2000.0 + 500.0;
    let import = consumption - production;
    assert_eq!(output(&parsed, &outputs, "ElectricityProductionInWatt"), Some(production));
    assert_eq!(output(&parsed, &outputs, "ElectricityConsumptionInWatt"), Some(consumption));
    assert_eq!(output(&parsed, &outputs, "ElectricityAvailable"), Some(-import));
    assert_eq!(output(&parsed, &outputs, "ElectricityToGridInWatt"), Some(0.0));
    assert_eq!(output(&parsed, &outputs, "ElectricityFromGridInWatt"), Some(import));
    assert_eq!(output(&parsed, &outputs, "ElectricityToAndFromGrid"), Some(watt_hours(-import)));
    assert_eq!(output(&parsed, &outputs, "ElectricityToGrid"), Some(0.0));
    assert_eq!(output(&parsed, &outputs, "ElectricityFromGrid"), Some(watt_hours(import)));
    assert_eq!(output(&parsed, &outputs, "ElectricityProduction"), Some(watt_hours(production)));
    assert_eq!(output(&parsed, &outputs, "ElectricityConsumption"), Some(watt_hours(consumption)));
    assert_eq!(output(&parsed, &outputs, "CumulativeProduction"), Some(watt_hours(production)));
    assert_eq!(output(&parsed, &outputs, "CumulativeConsumption"), Some(watt_hours(consumption)));
    assert!(outputs.values().iter().all(Option::is_some));
}

/// Catches a refusal that is dropped after construction, changes Python's class, loses the message a caller reads,
/// or lets a refused pass publish outputs.
#[test]
fn every_wiring_refusal_keeps_its_python_class_and_message() {
    for (kind, message) in [("loss", LOSS_REFUSAL), ("carrier", CARRIER_REFUSAL), ("role", ROLE_REFUSAL)] {
        let (mut meter, parsed) = twin(&refused_handover(kind));
        let held_message = meter.wiring.as_ref().expect_err("a held refusal").python_message();
        assert_eq!(held_message, format!("ValueError: {message}"), "{kind}");
        for timestep in [0, 1, 2] {
            for force_convergence in [false, true] {
                let mut outputs = Outputs::new(parsed.output_names.len());
                let inputs = vec![0.0; parsed.input_names.len()];
                meter.save_state();
                meter.restore_state();
                let refusal = meter
                    .simulate(Step { timestep, force_convergence }, &inputs, &mut outputs)
                    .expect_err("refuses every step");
                assert_eq!(refusal.class_name, "ValueError", "{kind}");
                assert_eq!(refusal.python_message(), format!("ValueError: {message}"), "{kind}");
                assert!(
                    refusal.message.contains("Battery.ChargingPower") || refusal.message.contains("PVSystem"),
                    "{kind}"
                );
                assert!(outputs.values().iter().all(Option::is_none), "{kind}");
            }
        }
    }
}

/// Catches a default that hides a renamed field, a missing run parameter or ports, or district outputs that were
/// never declared, with a refusal that fails to name the broken part of the interface.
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
            message_part: "component_id",
        },
        RefusedInterface {
            name: "a mistyped building",
            edit: |value| value["config"]["component_id"]["building"] = json!(7),
            message_part: "building should be a string or null",
        },
        RefusedInterface {
            name: "a missing cost field",
            edit: |value| {
                let _ = value["config"].as_object_mut().expect("config").remove("lifetime_in_years");
            },
            message_part: "lifetime_in_years",
        },
        RefusedInterface {
            name: "no simulation parameters",
            edit: |value| {
                let _ = value.as_object_mut().expect("hand-over").remove("simulation_parameters");
            },
            message_part: "simulation_parameters",
        },
        RefusedInterface {
            name: "no dynamic ports",
            edit: |value| {
                let _ = value.as_object_mut().expect("hand-over").remove("dynamic_inputs");
            },
            message_part: "dynamic_inputs",
        },
        RefusedInterface {
            name: "a district without its outputs",
            edit: |value| value["config"]["component_id"]["building"] = json!(DISTRICT_NAME),
            message_part: SURPLUS_OUTPUT,
        },
    ];
    for case in cases {
        let refusal = error(case.edit);
        assert_eq!(refusal.class_name, "ValueError", "{}", case.name);
        assert!(refusal.python_message().starts_with("ValueError: "), "{}", case.name);
        assert!(refusal.message.contains(case.message_part), "{}: {}", case.name, refusal.message);
    }
}

/// Catches an undeclared channel key treated as an empty list, or refused as a plain ValueError without naming the
/// two declared channels.
#[test]
fn an_undeclared_channel_is_refused_with_python_class() {
    let parsed = Handover::parse(&example_handover().to_string()).expect("a hand-over");
    let ports = parsed.dynamic_ports().expect("dynamic ports");
    let wired = wired_inputs(&parsed, ports).expect("wired inputs");
    let refusal = get_channel_inputs(&wired, "unknown").expect_err("an undeclared channel");
    // source: hisim/dynamic_component.py, DynamicComponent.get_channel's ChannelDeclarationError
    assert_eq!(refusal.class_name, CHANNEL_DECLARATION_ERROR);
    assert_eq!(refusal.message, CHANNEL_REFUSAL_MESSAGE);
    assert_eq!(refusal.python_message(), format!("{CHANNEL_DECLARATION_ERROR}: {CHANNEL_REFUSAL_MESSAGE}"));
    for channel in crate::dynamic_component::CHANNELS {
        assert!(refusal.message.contains(channel.key), "{}", channel.key);
    }
}

/// Catches a lookup that ignores weight or only one of several searched tags, or returns matches out of creation
/// order.
#[test]
fn dynamic_output_lookups_follow_weight_and_tags() {
    let mut value = example_handover();
    value["dynamic_outputs"] = json!([ // source: hisim/loadtypes.py, ComponentType and InandOutputType member names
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
    assert_eq!(
        get_all_dynamic_outputs(ports.outputs, &["ComponentType.BATTERY", "InandOutputType.CHARGE_DISCHARGE"], 1)
            .iter()
            .map(|output| output.field_name.as_str())
            .collect::<Vec<_>>(),
        ["DispatchToBattery_1"]
    );
    assert_eq!(
        get_first_dynamic_output(ports.outputs, &["ComponentType.PV"], 2).map(|output| output.field_name.as_str()),
        Some("DispatchToPV_2")
    );
}

/// Catches a factor read from an unconnected or undeclared source instead of the channel's neutral factor 1.
#[test]
fn unconnected_and_undeclared_ports_are_read_with_one() {
    let name_of = |name: &str| {
        example_handover()["input_names"]
            .as_array()
            .expect("input names")
            .iter()
            .position(|candidate| candidate == name)
            .expect("a declared input")
    };
    let battery = name_of("DischargingPowerFromBattery");
    let pv = name_of("ElectricityOutputFromPVSystem");
    let expected = expected_readings(&[("DischargingPowerFromBattery", 1.0), ("ElectricityOutputFromPVSystem", 1.0)]);

    // A negated port exists, but an unconnected feed reads no source output at all. // source: hisim/dynamic_component.py
    let mut unconnected = example_handover();
    unconnected["connected_inputs"][battery] = json!(false);
    assert_eq!(production_readings(&unconnected), expected);

    // A connected feed whose output declares no energy port is read as its channel says. // source: hisim/energy_port.py
    let mut undeclared = example_handover();
    undeclared["input_sources"][battery]["energy_port"] = Value::Null;
    assert_eq!(production_readings(&undeclared), expected);
    assert_eq!(production_readings(&undeclared), channel_law_readings(&undeclared, ELECTRICITY_PRODUCTION_TAG));

    // The same branch for a feed with neither a connection nor a declared load type or port, next to a feed whose
    // connected output declares no energy port.
    let mut no_source = example_handover();
    no_source["connected_inputs"][pv] = json!(false);
    no_source["input_sources"][pv]["load_type"] = Value::Null;
    no_source["input_sources"][pv]["energy_port"] = Value::Null;
    no_source["input_sources"][battery]["energy_port"] = Value::Null;
    assert_eq!(production_readings(&no_source), expected);
    assert_eq!(production_readings(&no_source), channel_law_readings(&no_source, ELECTRICITY_PRODUCTION_TAG));
}

/// Catches a plain sum that publishes the battery's negated zero through the -1 factor, or a pass that leaves any
/// output unset.
#[test]
fn fsum_turns_a_negated_zero_into_positive_zero() {
    // CPython's math.fsum starts from +0.0, so even a lone -0.0 gives +0.0. // source: CPython's math.fsum
    assert_eq!(fsum(&[-0.0]).expect("a finite sum").to_bits(), 0.0_f64.to_bits());
    let (mut meter, parsed) = twin(&example_handover());
    let outputs = call(&mut meter, &parsed, &[("DischargingPowerFromBattery", -0.0)]).expect("a step");
    assert_eq!(
        output(&parsed, &outputs, "ElectricityProductionInWatt").expect("published").to_bits(),
        0.0_f64.to_bits()
    );
    for value in outputs.values().iter().flatten() {
        assert_eq!(value.to_bits(), 0.0_f64.to_bits(), "a zero step must publish +0.0");
    }
    assert!(outputs.values().iter().all(Option::is_some));
}

/// Catches a sum that swallows `inf + -inf` or an intermediate overflow instead of raising Python's class and
/// message, or that refuses a NaN reading.
#[test]
fn fsum_refusals_keep_their_python_classes_and_messages() {
    let (_, parsed) = twin(&example_handover());
    let meter = ElectricityMeterTwin::from_handover(&parsed).expect("a twin");
    let readings = wiring(&meter).production_readings.clone();
    // The -1 factor of the battery's discharging power turns -inf into +inf, against PV's -inf.
    let infinities = inputs(
        &parsed,
        &[("DischargingPowerFromBattery", f64::NEG_INFINITY), ("ElectricityOutputFromPVSystem", f64::NEG_INFINITY)],
    );
    let inf_refusal = channel_total_in_watt(&readings, &infinities).expect_err("inf - inf");
    assert_eq!(inf_refusal.class_name, "ValueError");
    assert_eq!(inf_refusal.python_message(), format!("ValueError: {INF_SUM_MESSAGE}"));
    // Two finite maxima overflow only when added, which CPython names an intermediate overflow.
    let overflow =
        inputs(&parsed, &[("DischargingPowerFromBattery", -f64::MAX), ("ElectricityOutputFromPVSystem", f64::MAX)]);
    let overflow_refusal = channel_total_in_watt(&readings, &overflow).expect_err("overflow");
    assert_eq!(overflow_refusal.class_name, "OverflowError");
    assert_eq!(overflow_refusal.python_message(), format!("OverflowError: {OVERFLOW_MESSAGE}"));
    let nan = inputs(&parsed, &[("ElectricityOutputFromPVSystem", f64::NAN)]);
    assert!(channel_total_in_watt(&readings, &nan).expect("a NaN passes").is_nan());
}

/// Catches a district `sum` replaced by `math.fsum` or a right-to-left association, and a zero start with the
/// wrong sign.
#[test]
fn the_district_sum_is_python_sum_not_fsum() {
    let ports = [NamedInput::at(0), NamedInput::at(1), NamedInput::at(2), NamedInput::at(3)];
    // 1e16 + 1.0 rounds back to 1e16, so left to right loses the 1.0; an exactly rounded sum keeps it.
    let cancellation = [1e16, 1.0, -1e16];
    let left_to_right = (cancellation[0] + cancellation[1]) + cancellation[2];
    assert_eq!(left_to_right, 0.0);
    assert_eq!(fsum(&cancellation).expect("exactly rounded"), 1.0);
    assert_eq!(building_total_in_watt(&ports[..3], &cancellation), left_to_right);
    assert_eq!(building_total_in_watt(&[], &cancellation), 0.0);

    // Left to right cancels the large pair first and keeps the 1.0; right to left loses it in -1e16 + 1.0.
    let order: [f64; 3] = [1e16, -1e16, 1.0];
    let left_to_right: f64 = (order[0] + order[1]) + order[2];
    let right_to_left: f64 = order[0] + (order[1] + order[2]);
    assert_eq!(left_to_right, 1.0);
    assert_eq!(right_to_left, 0.0);
    assert_ne!(left_to_right.to_bits(), right_to_left.to_bits());
    assert_eq!(building_total_in_watt(&ports[..3], &order), left_to_right);

    // Python's int 0 becomes +0.0 on the first addition, so 0 + -0.0 is +0.0. // source: Python's built-in sum
    assert_eq!(building_total_in_watt(&ports[..1], &[-0.0]).to_bits(), 0.0_f64.to_bits());
}

/// Catches a step that converts the W balance once instead of converting each channel separately, or that
/// publishes the Wh grid exchange from the W balance.
#[test]
fn the_step_converts_each_channel_before_differencing() {
    // At 60 s, 3000 W converts exactly to 50 Wh; 2999 W converts to 2999/60 Wh and rounds before the
    // subtraction. A single conversion of their 1 W balance gives 1/60 Wh, a few bits different.
    let high = 3000.0;
    let low = high - 1.0;
    let seconds = 60.0;
    for (production, consumption) in [(high, low), (low, high)] {
        let mut value = example_handover();
        set_seconds_per_timestep(&mut value, 60);
        let (mut meter, parsed) = twin(&value);
        let outputs = call(
            &mut meter,
            &parsed,
            &[
                ("ElectricityOutputFromPVSystem", production),
                ("ElectricalPowerConsumptionFromUTSPConnector", consumption),
            ],
        )
        .expect("a step");

        let production_wh = production * seconds / SECONDS_PER_HOUR;
        let consumption_wh = consumption * seconds / SECONDS_PER_HOUR;
        let separate_conversions = production_wh - consumption_wh;
        let one_conversion = (production - consumption) * seconds / SECONDS_PER_HOUR;
        assert_ne!(separate_conversions.to_bits(), one_conversion.to_bits());
        let watt_difference = production - consumption;
        let to_grid_watt = if watt_difference > 0.0 { watt_difference } else { 0.0 };
        let from_grid_watt = if watt_difference < 0.0 { -watt_difference } else { 0.0 };
        let to_grid_wh = if separate_conversions > 0.0 { separate_conversions } else { 0.0 };
        let from_grid_wh = if separate_conversions < 0.0 { -separate_conversions } else { 0.0 };
        assert_eq!(output(&parsed, &outputs, "ElectricityAvailable"), Some(watt_difference));
        assert_eq!(output(&parsed, &outputs, "ElectricityToGridInWatt"), Some(to_grid_watt));
        assert_eq!(output(&parsed, &outputs, "ElectricityFromGridInWatt"), Some(from_grid_watt));
        assert_eq!(output(&parsed, &outputs, "ElectricityToAndFromGrid"), Some(separate_conversions));
        assert_eq!(output(&parsed, &outputs, "ElectricityToGrid"), Some(to_grid_wh));
        assert_eq!(output(&parsed, &outputs, "ElectricityFromGrid"), Some(from_grid_wh));
        assert_eq!(output(&parsed, &outputs, "ElectricityProduction"), Some(production_wh));
        assert_eq!(output(&parsed, &outputs, "ElectricityConsumption"), Some(consumption_wh));
        assert_eq!(output(&parsed, &outputs, "CumulativeProduction"), Some(production_wh));
        assert_eq!(output(&parsed, &outputs, "CumulativeConsumption"), Some(consumption_wh));
        assert!(outputs.values().iter().all(Option::is_some));
    }
    assert_eq!(high * seconds / SECONDS_PER_HOUR, 50.0);
}

/// Catches a comparison rewritten with `<=`/`>=` that lets a NaN through as an import or export, or a NaN hidden
/// in one of the production totals or cumulatives.
#[test]
fn a_nan_balance_publishes_zero_grid_exchange() {
    let (mut meter, parsed) = twin(&example_handover());
    let outputs = call(&mut meter, &parsed, &[("ElectricityOutputFromPVSystem", f64::NAN)]).expect("a step");
    for name in ["ElectricityToGridInWatt", "ElectricityFromGridInWatt", "ElectricityToGrid", "ElectricityFromGrid"] {
        assert_eq!(output(&parsed, &outputs, name).expect("published").to_bits(), 0.0_f64.to_bits(), "{name}");
    }
    for name in [
        "ElectricityAvailable",
        "ElectricityProductionInWatt",
        "ElectricityToAndFromGrid",
        "ElectricityProduction",
        "CumulativeProduction",
    ] {
        assert!(output(&parsed, &outputs, name).expect("published").is_nan(), "{name}");
    }
    assert_eq!(output(&parsed, &outputs, "ElectricityConsumptionInWatt"), Some(0.0));
    assert_eq!(output(&parsed, &outputs, "ElectricityConsumption"), Some(0.0));
    assert_eq!(output(&parsed, &outputs, "CumulativeConsumption"), Some(0.0));
    assert!(outputs.values().iter().all(Option::is_some));
}

/// Catches a step that clamps or refuses an infinite total, or loses its sign on the way to the W and Wh grid
/// outputs.
#[test]
fn infinite_totals_are_exported_and_imported_not_clamped() {
    let (mut meter, parsed) = twin(&example_handover());
    let exports = call(&mut meter, &parsed, &[("ElectricityOutputFromPVSystem", f64::INFINITY)]).expect("a step");
    assert_eq!(output(&parsed, &exports, "ElectricityProductionInWatt"), Some(f64::INFINITY));
    assert_eq!(output(&parsed, &exports, "ElectricityAvailable"), Some(f64::INFINITY));
    assert_eq!(output(&parsed, &exports, "ElectricityToGridInWatt"), Some(f64::INFINITY));
    assert_eq!(output(&parsed, &exports, "ElectricityFromGridInWatt"), Some(0.0));
    assert_eq!(output(&parsed, &exports, "ElectricityToAndFromGrid"), Some(f64::INFINITY));
    assert_eq!(output(&parsed, &exports, "ElectricityToGrid"), Some(f64::INFINITY));
    assert_eq!(output(&parsed, &exports, "ElectricityFromGrid"), Some(0.0));
    assert_eq!(output(&parsed, &exports, "CumulativeProduction"), Some(f64::INFINITY));
    assert!(exports.values().iter().all(Option::is_some));

    let (mut fresh, parsed) = twin(&example_handover());
    let imports =
        call(&mut fresh, &parsed, &[("ElectricalPowerConsumptionFromUTSPConnector", f64::INFINITY)]).expect("a step");
    assert_eq!(output(&parsed, &imports, "ElectricityConsumptionInWatt"), Some(f64::INFINITY));
    assert_eq!(output(&parsed, &imports, "ElectricityAvailable"), Some(f64::NEG_INFINITY));
    assert_eq!(output(&parsed, &imports, "ElectricityToGridInWatt"), Some(0.0));
    assert_eq!(output(&parsed, &imports, "ElectricityFromGridInWatt"), Some(f64::INFINITY));
    assert_eq!(output(&parsed, &imports, "ElectricityToAndFromGrid"), Some(f64::NEG_INFINITY));
    assert_eq!(output(&parsed, &imports, "ElectricityToGrid"), Some(0.0));
    assert_eq!(output(&parsed, &imports, "ElectricityFromGrid"), Some(f64::INFINITY));
    assert_eq!(output(&parsed, &imports, "CumulativeConsumption"), Some(f64::INFINITY));
    assert!(imports.values().iter().all(Option::is_some));
}

/// Catches a subnormal W export that is clamped to zero in W or that survives the W-to-Wh conversion; the Wh
/// comparison then takes Python's zero branch.
#[test]
fn a_subnormal_watt_export_underflows_to_zero_watt_hours() {
    let smallest = f64::from_bits(1); // source: IEEE 754 binary64, the smallest positive subnormal (2^-1074)
    let (mut meter, parsed) = twin(&example_handover());
    let seconds = meter.seconds_per_timestep;
    assert_eq!(smallest * seconds / SECONDS_PER_HOUR, 0.0);
    let outputs = call(&mut meter, &parsed, &[("ElectricityOutputFromPVSystem", smallest)]).expect("a step");
    assert_eq!(
        output(&parsed, &outputs, "ElectricityProductionInWatt").expect("published").to_bits(),
        smallest.to_bits()
    );
    assert_eq!(output(&parsed, &outputs, "ElectricityToGridInWatt").expect("published").to_bits(), smallest.to_bits());
    assert_eq!(output(&parsed, &outputs, "ElectricityFromGridInWatt"), Some(0.0));
    assert_eq!(output(&parsed, &outputs, "ElectricityAvailable").expect("published").to_bits(), smallest.to_bits());
    assert_eq!(output(&parsed, &outputs, "ElectricityToAndFromGrid"), Some(0.0));
    assert_eq!(output(&parsed, &outputs, "ElectricityToGrid"), Some(0.0));
    assert_eq!(output(&parsed, &outputs, "ElectricityFromGrid"), Some(0.0));
    assert_eq!(output(&parsed, &outputs, "ElectricityProduction"), Some(0.0));
    assert_eq!(output(&parsed, &outputs, "CumulativeProduction"), Some(0.0));
    assert!(outputs.values().iter().all(Option::is_some));
}

/// Catches a `<=`/`>=` rewrite that lets a NaN through, a negative import or export, or a zero branch that
/// propagates a signed zero instead of publishing +0.0.
#[test]
fn the_grid_exchange_follows_pythons_if_elif_else() {
    // source: hisim/components/electricity_meter.py, i_simulate's if / elif / else on the Wh difference
    let cases = [
        (-3.0, 0.0, 3.0),
        (4.0, 4.0, 0.0),
        (0.0, 0.0, 0.0),
        (-0.0, 0.0, 0.0),
        (f64::NAN, 0.0, 0.0),
        (f64::INFINITY, f64::INFINITY, 0.0),
        (f64::NEG_INFINITY, 0.0, f64::INFINITY),
    ];
    for (difference, to_grid, from_grid) in cases {
        let expected = GridExchangeInWattHour {
            electricity_to_grid_in_watt_hour: to_grid,
            electricity_from_grid_in_watt_hour: from_grid,
        };
        let exchange = grid_exchange_in_watt_hour(difference);
        assert_eq!(exchange, expected, "{difference}");
        assert_eq!(exchange.electricity_to_grid_in_watt_hour.to_bits(), to_grid.to_bits(), "{difference}");
        assert_eq!(exchange.electricity_from_grid_in_watt_hour.to_bits(), from_grid.to_bits(), "{difference}");
        if difference.is_finite() && difference != 0.0 {
            assert_eq!(to_grid - from_grid, difference);
        }
    }
}

/// Catches a district sum that applies a channel factor, reads an untagged feed, or publishes a channel total
/// instead of the raw building sums; the rest of the step still uses the channel's factors.
#[test]
fn a_district_meter_publishes_its_two_building_sums() {
    let discharging = -1500.0;
    let pv = 2000.0;
    let occupants = 350.0;
    for charging in [0.0, 250.0] {
        let (mut meter, parsed) = twin(&district_handover());
        let seconds = meter.seconds_per_timestep;
        let watt_hours = |watt: f64| watt * seconds / SECONDS_PER_HOUR;
        let outputs = call(
            &mut meter,
            &parsed,
            &[
                ("DischargingPowerFromBattery", discharging),
                ("ElectricityOutputFromPVSystem", pv),
                ("ChargingPowerFromBattery", charging),
                ("ElectricalPowerConsumptionFromUTSPConnector", occupants),
            ],
        )
        .expect("a step");
        // The building sums read the feeds raw: the negated production feed keeps its negative sign.
        let building_production = discharging + pv;
        let building_consumption = charging + occupants;
        assert_eq!(output(&parsed, &outputs, SURPLUS_OUTPUT), Some(building_production));
        assert_eq!(output(&parsed, &outputs, BUILDING_CONSUMPTION_OUTPUT), Some(building_consumption));
        // The channel's -1 factor turns the discharging power into a positive production.
        let production = -discharging + pv;
        let consumption = building_consumption;
        let difference = production - consumption;
        let difference_wh = watt_hours(production) - watt_hours(consumption);
        assert_eq!(output(&parsed, &outputs, "ElectricityProductionInWatt"), Some(production));
        assert_eq!(output(&parsed, &outputs, "ElectricityConsumptionInWatt"), Some(consumption));
        assert_eq!(output(&parsed, &outputs, "ElectricityAvailable"), Some(difference));
        assert_eq!(output(&parsed, &outputs, "ElectricityToGridInWatt"), Some(difference));
        assert_eq!(output(&parsed, &outputs, "ElectricityFromGridInWatt"), Some(0.0));
        assert_eq!(output(&parsed, &outputs, "ElectricityToAndFromGrid"), Some(difference_wh));
        assert_eq!(output(&parsed, &outputs, "ElectricityToGrid"), Some(difference_wh));
        assert_eq!(output(&parsed, &outputs, "ElectricityFromGrid"), Some(0.0));
        assert_eq!(output(&parsed, &outputs, "ElectricityProduction"), Some(watt_hours(production)));
        assert_eq!(output(&parsed, &outputs, "ElectricityConsumption"), Some(watt_hours(consumption)));
        assert!(outputs.values().iter().all(Option::is_some));
    }
}

/// Catches a pass that accumulates into the state without a restore, a forced pass that changes the law, or a
/// cumulative total that is not the sum of its steps' energies.
#[test]
fn repeated_passes_restart_from_the_saved_state() {
    let (mut meter, parsed) = twin(&example_handover());
    let seconds = meter.seconds_per_timestep;
    let watt_hours = |watt: f64| watt * seconds / SECONDS_PER_HOUR;
    let first_production = 1000.0;
    let first_consumption = 500.0;
    let mut outputs = Outputs::new(parsed.output_names.len());
    let step = Step { timestep: 0, force_convergence: false };
    meter.save_state();
    for _ in 0..3 {
        meter.restore_state();
        meter
            .simulate(
                step,
                &inputs(
                    &parsed,
                    &[
                        ("ElectricityOutputFromPVSystem", first_production),
                        ("ElectricalPowerConsumptionFromUTSPConnector", first_consumption),
                    ],
                ),
                &mut outputs,
            )
            .expect("a pass");
    }
    let first_total_production = watt_hours(first_production);
    let first_total_consumption = watt_hours(first_consumption);
    assert_eq!(output(&parsed, &outputs, "CumulativeProduction"), Some(first_total_production));
    assert_eq!(output(&parsed, &outputs, "CumulativeConsumption"), Some(first_total_consumption));

    meter.save_state();
    let second_production = 2000.0;
    let second_consumption = 1000.0;
    let second_inputs = inputs(
        &parsed,
        &[
            ("ElectricityOutputFromPVSystem", second_production),
            ("ElectricalPowerConsumptionFromUTSPConnector", second_consumption),
        ],
    );
    let expected_production = first_total_production + watt_hours(second_production);
    let expected_consumption = first_total_consumption + watt_hours(second_consumption);
    for force_convergence in [false, true] {
        meter.restore_state();
        meter.simulate(Step { timestep: 1, force_convergence }, &second_inputs, &mut outputs).expect("a pass");
        assert_eq!(output(&parsed, &outputs, "CumulativeProduction"), Some(expected_production));
        assert_eq!(output(&parsed, &outputs, "CumulativeConsumption"), Some(expected_consumption));
    }
    let state = meter.get_state();
    assert_eq!(state.len(), 4);
    assert_eq!(state_float(&state, PRODUCTION_STATE_PATH), expected_production);
    assert_eq!(state_float(&state, SAVED_PRODUCTION_STATE_PATH), first_total_production);
    assert_eq!(state_float(&state, "state.cumulative_consumption_in_watt_hour"), expected_consumption);
    assert_eq!(state_float(&state, "previous_state.cumulative_consumption_in_watt_hour"), first_total_consumption);
}

/// Catches a snapshot with the wrong paths or kinds, a state setter that rejects the int Python may start with,
/// or a setter that silently accepts a bool for a float field.
#[test]
fn the_state_snapshot_names_both_references_and_keeps_their_float_kinds() {
    let (mut meter, _) = twin(&example_handover());
    meter.set_state(PRODUCTION_STATE_PATH, &StateValue::Float(0.5)).expect("fits");
    meter.set_state(SAVED_PRODUCTION_STATE_PATH, &StateValue::Float(7.5)).expect("fits");
    meter
        .set_state("state.cumulative_consumption_in_watt_hour", &StateValue::Int(5))
        .expect("Python's int 0 becomes a float");
    meter.set_state("heatpump.delta_t", &StateValue::Int(5)).expect("an unrelated path is ignored");
    let state = meter.get_state();
    assert_eq!(state.len(), 4);
    assert!(state.iter().all(|(_, value)| matches!(value, StateValue::Float(_))));
    assert_eq!(state_float(&state, PRODUCTION_STATE_PATH), 0.5);
    assert_eq!(state_float(&state, SAVED_PRODUCTION_STATE_PATH), 7.5);
    assert_eq!(state_float(&state, "state.cumulative_consumption_in_watt_hour"), 5.0);
    assert_eq!(state_float(&state, "previous_state.cumulative_consumption_in_watt_hour"), 0.0);

    let refusal = meter.set_state(PRODUCTION_STATE_PATH, &StateValue::Bool(true)).expect_err("a bool is not a float");
    assert_eq!(refusal.class_name, "ValueError");
    assert!(refusal.message.contains(PRODUCTION_STATE_PATH), "{}", refusal.message);
}
