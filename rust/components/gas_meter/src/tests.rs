//! Unit tests of the properties the gas meter's own laws state, not of Python's recorded outputs.
//!
//! The harness (`tests/rust_twins/test_gas_meter.py`) compares the twin with Python bit for bit on every defined
//! case and replays recorded traces; agreement with Python is its job, live. A test here takes round readings and
//! works its expectations out from the law: one step of 1 kg/s of a gas carries
//! `1e3 W/kW × seconds × (stated lower heating value in J/m³ ÷ stated density in kg/m³) ÷ 3.6e6 J/kWh`, a channel
//! is Python 3.11's left-to-right `sum`, and the seven outputs are that step's balance and its running totals.
//! The only values a test quotes without deriving them are the fixed ones Python's code states, each with its source
//! on the same line. Every refusal keeps Python's class and the part of the message a caller reads. Where a
//! recorded bit pattern mattered, the test names the operation order that produces it instead.
//!
//! The hand-overs have `/task/handover_example.json`'s shape and are built from the checked-in copy of that example;
//! the refused wirings and the mixed wiring edit its configuration, simulation parameters and ports.

use hisim_component::{Component, Handover, Outputs, Refusal, StateValue, Step, WireEnum};
use serde_json::{json, Value};

use crate::dynamic_component::{
    get_channel, get_channel_inputs, wired_inputs, CONSUMPTION_MASS_FLOW_CHANNEL, CONSUMPTION_UNCONTROLLED_CHANNEL,
    PRODUCTION_CHANNEL, PRODUCTION_MASS_FLOW_CHANNEL,
};
use crate::energy_port::watt_hours_per_step_of_one_kilogram_per_second;
use crate::gas_meter::{python_sum, MeterWiring};
use crate::loadtypes::{LoadTypes, Units, GAS_CONSUMPTION_UNCONTROLLED_TAG, GAS_PRODUCTION_TAG, MASS_FLOW_TAG};
use crate::ports::NamedInput;
use crate::GasMeterTwin;

/// The recorded whole hand-over of a 900 s natural-gas household with a condensing boiler.
const EXAMPLE: &str = include_str!("handover_example.json");

/// The unit mismatch refusal of one channel, as `GasMeter.sort_inputs_by_channel` writes it.
const UNIT_REFUSAL_TAIL: &str = concat!(
    "Feed a mass flow in kg/s with the consumption or the production tag and MASS_FLOW, and an energy per step in ",
    "Wh with the consumption or the production tag alone."
);

/// One edit of the whole component's interface that its constructor must refuse.
struct RefusedInterface {
    /// The case's name, in an assertion.
    name: &'static str,
    /// The edit of the example hand-over.
    edit: fn(&mut Value),
    /// The Python exception class of the refusal.
    class_name: &'static str,
    /// The part of the message a caller reads, naming what was missing or wrong.
    message_part: &'static str,
}

/// A copy of the recorded whole hand-over, in `/task/handover_example.json`'s shape.
pub(crate) fn example_handover() -> Value {
    serde_json::from_str(EXAMPLE).expect("the example is JSON")
}

/// One grown input, as `hisim.rust_engine.twins.dynamic_inputs` writes it.
fn feed(field: &str, source: &str, output: &str, unit: &str, tags: &[&str], weight: i64) -> Value {
    json!({
        "field_name": field,
        "load_type": "ANY",
        "unit": unit,
        "source_object_name": source,
        "source_field_name": output,
        "weight": weight,
        "tags": tags,
    })
}

/// The example hand-over with a new set of grown inputs, gas and step length.
fn handover_with(feeds: &[Value], gas: &str, seconds: i64) -> Value {
    let mut value = example_handover();
    value["config"]["gas_loadtype"] = json!(gas);
    value["seconds_per_timestep"] = json!(seconds);
    value["simulation_parameters"]["seconds_per_timestep"] = json!(seconds);
    value["input_names"] = json!(feeds.iter().map(|entry| entry["field_name"].clone()).collect::<Vec<_>>());
    value["connected_inputs"] = json!(vec![true; feeds.len()]);
    value["dynamic_inputs"] = Value::Array(feeds.to_vec());
    value["input_sources"] = Value::Array(
        feeds
            .iter()
            .map(|entry| {
                json!({
                    "source_object_name": entry["source_object_name"],
                    "source_field_name": entry["source_field_name"],
                    "load_type": "GAS",
                    "unit": entry["unit"],
                    "energy_port": null,
                })
            })
            .collect(),
    );
    value
}

/// Seven feeds of all four channels, created in an order the summation order partly reverses.
fn mixed_feeds() -> Vec<Value> {
    let burned = [GAS_CONSUMPTION_UNCONTROLLED_TAG];
    let made = [GAS_PRODUCTION_TAG];
    let burned_mass = [GAS_CONSUMPTION_UNCONTROLLED_TAG, MASS_FLOW_TAG];
    let made_mass = [GAS_PRODUCTION_TAG, MASS_FLOW_TAG];
    vec![
        feed("Input_GenericBoiler_EnergyDemandSh_0", "GenericBoiler", "EnergyDemandSh", "WATT_HOUR", &burned, 999),
        feed("Input_GenericBoiler_EnergyDemandDhw_1", "GenericBoiler", "EnergyDemandDhw", "WATT_HOUR", &burned, 999),
        feed("Input_CHP_GasDemandReal_2", "CHP", "GasDemandReal", "KG_PER_SEC", &burned_mass, 999),
        feed(
            "Input_Electrolyzer_CurrentHydrogenFlowRate_3",
            "Electrolyzer",
            "CurrentHydrogenFlowRate",
            "KG_PER_SEC",
            &made_mass,
            999,
        ),
        feed(
            "Input_HydrogenStorage_HydrogenReleasedInWattHour_4",
            "HydrogenStorage",
            "HydrogenReleasedInWattHour",
            "WATT_HOUR",
            &made,
            999,
        ),
        feed("Input_ZCHP_GasDemandReal_5", "ZCHP", "GasDemandReal", "KG_PER_SEC", &burned_mass, 3),
        feed("Input_ACHPElectrolyzer_HydrogenFlow_6", "AElectrolyzer", "HydrogenFlow", "KG_PER_SEC", &made_mass, 2),
    ]
}

/// A hand-over whose first step refuses a feed's unit, by the channel that first checks it.
fn refused_handover(kind: &str) -> Value {
    let burned = [GAS_CONSUMPTION_UNCONTROLLED_TAG];
    let made = [GAS_PRODUCTION_TAG];
    let burned_mass = [GAS_CONSUMPTION_UNCONTROLLED_TAG, MASS_FLOW_TAG];
    let made_mass = [GAS_PRODUCTION_TAG, MASS_FLOW_TAG];
    let feeds = match kind {
        "consumption_uncontrolled" => vec![
            feed("Input_Boiler_EnergyDemandSh_0", "Boiler", "EnergyDemandSh", "WATT_HOUR", &burned, 999),
            feed("Input_CHP_GasDemandReal_1", "CHP", "GasDemandReal", "KG_PER_SEC", &burned, 999),
        ],
        "production" => {
            vec![feed("Input_Producer_GasInKilogram_0", "Producer", "GasInKilogram", "KG_PER_SEC", &made, 999)]
        }
        "consumption_mass_flow" => {
            vec![feed("Input_Boiler_GasInWattHour_0", "Boiler", "GasInWattHour", "WATT_HOUR", &burned_mass, 999)]
        }
        "production_mass_flow" => vec![
            feed("Input_Producer_GasInWattHour_0", "Producer", "GasInWattHour", "WATT_HOUR", &made_mass, 999),
            feed("Input_Boiler_EnergyDemandSh_1", "Boiler", "EnergyDemandSh", "WATT_HOUR", &burned, 999),
        ],
        other => panic!("no such refused wiring: {other}"),
    };
    handover_with(&feeds, "Gas", 900)
}

/// Parse a hand-over and build its whole component, including one whose first step would refuse its wiring.
fn twin(handover: &Value) -> (GasMeterTwin, Handover) {
    let parsed = Handover::parse(&handover.to_string()).expect("a hand-over");
    let twin = GasMeterTwin::from_handover(&parsed).expect("a buildable hand-over");
    (twin, parsed)
}

/// One unforced call of the twin at the first timestep, with the hand-over's input order.
fn call(twin: &mut GasMeterTwin, handover: &Handover, values: &[f64]) -> Result<Outputs, Refusal> {
    let mut outputs = Outputs::new(handover.output_names.len());
    twin.simulate(Step { timestep: 0, force_convergence: false }, values, &mut outputs)?;
    Ok(outputs)
}

/// One output's value by name; None for one the step left unset.
fn output(handover: &Handover, outputs: &Outputs, name: &str) -> Option<f64> {
    let position = handover.output_names.iter().position(|candidate| candidate == name).expect("declared output");
    outputs.values()[position]
}

/// The accepted wiring of one twin, for a test to read its derived channels.
fn wiring(twin: &GasMeterTwin) -> &MeterWiring {
    twin.wiring.as_ref().expect("an accepted wiring")
}

/// One channel's input names, in Python `sum`'s order.
fn channel(twin: &GasMeterTwin, handover: &Handover, key: &str) -> Vec<String> {
    let wiring = wiring(twin);
    let inputs = match key {
        PRODUCTION_CHANNEL => &wiring.production,
        CONSUMPTION_UNCONTROLLED_CHANNEL => &wiring.consumption_uncontrolled,
        CONSUMPTION_MASS_FLOW_CHANNEL => &wiring.consumption_mass_flow,
        PRODUCTION_MASS_FLOW_CHANNEL => &wiring.production_mass_flow,
        other => panic!("no such channel: {other}"),
    };
    inputs.iter().map(|input| handover.input_names[input.position].clone()).collect()
}

/// The two fuels' stated properties: density in kg/m³ and net calorific value in J/m³.
fn stated_fuel_properties(gas: LoadTypes) -> (f64, f64) {
    match gas {
        LoadTypes::Gas => (0.71750, 35.895 * 1e6), // source: hisim/components/configuration.py, PhysicsConfig GAS
        LoadTypes::GreenHydrogen => (0.08989, 10.783 * 1e6), // source: hisim/components/configuration.py, PhysicsConfig GREEN_HYDROGEN
        other => panic!("{other:?} is no gas this meter measures"),
    }
}

/// The Wh one step of 1 kg/s of a gas carries, worked out from the law Python's code states:
/// `1e3 W/kW × (1 kg/s × seconds × (J/m³ ÷ kg/m³) ÷ 3.6e6 J/kWh)`, in that operation order.
pub(crate) fn one_kilogram_per_second_in_watt_hours(gas: LoadTypes, seconds: f64) -> f64 {
    let (density, joule_per_cubic_metre) = stated_fuel_properties(gas);
    let joule_per_kilogram = joule_per_cubic_metre / density; // source: PhysicsConfig.__post_init__, J/m³ ÷ kg/m³
    let kilowatt_hours = 1.0 * seconds * joule_per_kilogram / 3.6e6; // source: EnergyPort.kilowatt_hours_per_step, JOULES_PER_KILOWATT_HOUR = 3.6e6 J per kWh
    1e3 * kilowatt_hours // source: GasMeter.__init__, 1e3 W per kW
}

/// A value the law states, with room for the last bit of the quotients the lower heating value goes through.
fn assert_close(have: f64, want: f64, what: &str) {
    let tolerance = 1e-12 * want.abs().max(1.0);
    assert!((have - want).abs() <= tolerance, "{what}: got {have}, want {want}");
}

/// The constructor reads the gas and the step length from the hand-over, starts both totals at zero and derives the
/// mass-flow factor from the fuel's stated heating value; the channels take every grown feed exactly once, split by
/// its tags and sorted by weight, source and output. Catches a factor that ignores the gas or the step length, a
/// state that does not start at zero, or a channel that loses or duplicates a feed or keeps creation order.
#[test]
fn the_constructor_derives_the_factor_the_state_and_the_four_channels() {
    let (gas, parsed_gas) = twin(&example_handover());
    assert_eq!(gas.config.gas_loadtype, LoadTypes::Gas);
    assert_eq!(gas.config.component_id.name, "GasMeter");
    assert_eq!(gas.timestep_duration_in_s, 900.0);
    assert_eq!(
        gas.watt_hours_per_step_of_one_kilogram_per_second,
        one_kilogram_per_second_in_watt_hours(LoadTypes::Gas, 900.0)
    );
    assert_eq!(gas.state.current.cumulative_production_in_watt_hour, 0.0);
    assert_eq!(gas.state.current.cumulative_consumption_in_watt_hour, 0.0);
    assert_eq!(channel(&gas, &parsed_gas, PRODUCTION_CHANNEL), Vec::<String>::new());
    assert_eq!(
        channel(&gas, &parsed_gas, CONSUMPTION_UNCONTROLLED_CHANNEL),
        ["EnergyDemandDhwFromCondensingGasBoiler", "EnergyDemandShFromCondensingGasBoiler"]
    );
    assert_eq!(channel(&gas, &parsed_gas, CONSUMPTION_MASS_FLOW_CHANNEL), Vec::<String>::new());
    assert_eq!(channel(&gas, &parsed_gas, PRODUCTION_MASS_FLOW_CHANNEL), Vec::<String>::new());

    let feeds = mixed_feeds();
    let (hydrogen, parsed_hydrogen) = twin(&handover_with(&feeds, "Green Hydrogen", 900));
    assert_eq!(hydrogen.config.gas_loadtype, LoadTypes::GreenHydrogen);
    assert_eq!(hydrogen.timestep_duration_in_s, 900.0);
    assert_eq!(
        hydrogen.watt_hours_per_step_of_one_kilogram_per_second,
        one_kilogram_per_second_in_watt_hours(LoadTypes::GreenHydrogen, 900.0)
    );
    assert!(
        hydrogen.watt_hours_per_step_of_one_kilogram_per_second > gas.watt_hours_per_step_of_one_kilogram_per_second
    );
    assert_eq!(
        channel(&hydrogen, &parsed_hydrogen, PRODUCTION_CHANNEL),
        ["Input_HydrogenStorage_HydrogenReleasedInWattHour_4"]
    );
    assert_eq!(
        channel(&hydrogen, &parsed_hydrogen, CONSUMPTION_UNCONTROLLED_CHANNEL),
        ["Input_GenericBoiler_EnergyDemandDhw_1", "Input_GenericBoiler_EnergyDemandSh_0"]
    );
    assert_eq!(
        channel(&hydrogen, &parsed_hydrogen, CONSUMPTION_MASS_FLOW_CHANNEL),
        ["Input_ZCHP_GasDemandReal_5", "Input_CHP_GasDemandReal_2"]
    );
    assert_eq!(
        channel(&hydrogen, &parsed_hydrogen, PRODUCTION_MASS_FLOW_CHANNEL),
        ["Input_ACHPElectrolyzer_HydrogenFlow_6", "Input_Electrolyzer_CurrentHydrogenFlowRate_3"]
    );
    let mut in_channels: Vec<String> = [
        PRODUCTION_CHANNEL,
        CONSUMPTION_UNCONTROLLED_CHANNEL,
        CONSUMPTION_MASS_FLOW_CHANNEL,
        PRODUCTION_MASS_FLOW_CHANNEL,
    ]
    .iter()
    .flat_map(|key| channel(&hydrogen, &parsed_hydrogen, key))
    .collect();
    in_channels.sort();
    let mut created: Vec<String> =
        feeds.iter().map(|entry| entry["field_name"].as_str().expect("a field name").to_string()).collect();
    created.sort();
    assert_eq!(in_channels, created);

    let (short, _) = twin(&handover_with(&feeds, "Gas", 60));
    assert_eq!(short.timestep_duration_in_s, 60.0);
    assert_eq!(
        short.watt_hours_per_step_of_one_kilogram_per_second,
        one_kilogram_per_second_in_watt_hours(LoadTypes::Gas, 60.0)
    );
    assert_close(
        short.watt_hours_per_step_of_one_kilogram_per_second,
        gas.watt_hours_per_step_of_one_kilogram_per_second * (60.0 / 900.0),
        "a 60 s step is a fifteenth of a 900 s step",
    );

    let ports = parsed_hydrogen.dynamic_ports().expect("dynamic ports");
    let wired = wired_inputs(&parsed_hydrogen, ports).expect("wired inputs");
    assert_eq!(wired[0].fullname.fullname, "GasMeter # Input_GenericBoiler_EnergyDemandSh_0");
}

/// One step of 1 kg/s carries the fuel's stated joules per kg times the step length, so the factor is linear in the
/// step length and the ratio of the two gases' factors is the ratio of their stated heating values per kg. Catches
/// a factor that uses the higher heating value, swaps the two fuels' rows, or hard-codes 900 s.
#[test]
fn the_mass_flow_factor_follows_the_stated_heating_value_and_the_step_length() {
    for gas in [LoadTypes::Gas, LoadTypes::GreenHydrogen] {
        for seconds in [60.0, 900.0, 3600.0] {
            let have = watt_hours_per_step_of_one_kilogram_per_second(seconds, gas).expect("a fuel");
            assert_eq!(have, one_kilogram_per_second_in_watt_hours(gas, seconds), "{gas:?} at {seconds} s");
        }
        let at_900 = watt_hours_per_step_of_one_kilogram_per_second(900.0, gas).expect("a fuel");
        assert_close(
            watt_hours_per_step_of_one_kilogram_per_second(3600.0, gas).expect("a fuel"),
            at_900 * 4.0,
            "four times the step carries four times the energy",
        );
        assert_close(
            watt_hours_per_step_of_one_kilogram_per_second(60.0, gas).expect("a fuel"),
            at_900 / 15.0,
            "one fifteenth of the step carries one fifteenth of the energy",
        );
    }
    let (gas_density, gas_joule) = stated_fuel_properties(LoadTypes::Gas);
    let (hydrogen_density, hydrogen_joule) = stated_fuel_properties(LoadTypes::GreenHydrogen);
    let gas = watt_hours_per_step_of_one_kilogram_per_second(900.0, LoadTypes::Gas).expect("a fuel");
    let hydrogen = watt_hours_per_step_of_one_kilogram_per_second(900.0, LoadTypes::GreenHydrogen).expect("a fuel");
    assert_close(
        hydrogen / gas,
        (hydrogen_joule / hydrogen_density) / (gas_joule / gas_density),
        "the factors differ by the fuels' stated joules per kg",
    );
}

/// A step's seven outputs follow from the four channel sums: 20 + 100 Wh of boiler demand plus (0.0002 + 0.001)
/// kg/s times the hydrogen factor of a 900 s step is the consumption, 250 Wh plus (0.0003 + 0.0005) kg/s times
/// the factor the production. Their difference is GasAvailable, its sign decides which grid output is positive,
/// and the cumulative totals are the sums of their steps. Catches a step that mixes channels, converts a mass
/// flow twice, publishes both grid directions, or forgets to carry the state into the next step.
#[test]
fn one_step_balances_the_four_channels_from_round_readings() {
    let feeds = mixed_feeds();
    let (mut hydrogen, parsed_hydrogen) = twin(&handover_with(&feeds, "Green Hydrogen", 900));
    let factor = one_kilogram_per_second_in_watt_hours(LoadTypes::GreenHydrogen, 900.0);
    let consumed = 120.0 + factor * (0.0002 + 0.001);
    let produced = 250.0 + factor * (0.0003 + 0.0005);
    let outputs =
        call(&mut hydrogen, &parsed_hydrogen, &[100.0, 20.0, 0.001, 0.0005, 250.0, 0.0002, 0.0003]).expect("a step");
    assert_close(output(&parsed_hydrogen, &outputs, "GasConsumption").expect("published"), consumed, "consumption");
    assert_close(output(&parsed_hydrogen, &outputs, "GasProduction").expect("published"), produced, "production");
    assert_close(
        output(&parsed_hydrogen, &outputs, "GasAvailable").expect("published"),
        produced - consumed,
        "GasAvailable is production minus consumption",
    );
    assert_close(
        output(&parsed_hydrogen, &outputs, "GasFromGrid").expect("published"),
        consumed - produced,
        "a deficit comes from the grid",
    );
    assert_eq!(output(&parsed_hydrogen, &outputs, "GasToGridInWattHour"), Some(0.0));
    assert_close(
        output(&parsed_hydrogen, &outputs, "CumulativeConsumption").expect("published"),
        consumed,
        "the first cumulative total is its step",
    );
    assert_close(
        output(&parsed_hydrogen, &outputs, "CumulativeProduction").expect("published"),
        produced,
        "the first cumulative total is its step",
    );

    // A natural-gas meter with a 60 s step: production now exceeds consumption, so the other sign branch publishes.
    let (mut gas, parsed_gas) = twin(&handover_with(&feeds, "Gas", 60));
    let factor = one_kilogram_per_second_in_watt_hours(LoadTypes::Gas, 60.0);
    let consumed = (250.0 + 1800.0) + factor * (0.00025 + 0.002);
    let produced = 6000.0 + factor * (0.00015 + 0.0001);
    let outputs =
        call(&mut gas, &parsed_gas, &[1800.0, 250.0, 0.002, 0.0001, 6000.0, 0.00025, 0.00015]).expect("a step");
    assert_close(output(&parsed_gas, &outputs, "GasConsumption").expect("published"), consumed, "consumption");
    assert_close(output(&parsed_gas, &outputs, "GasProduction").expect("published"), produced, "production");
    assert_eq!(output(&parsed_gas, &outputs, "GasFromGrid"), Some(0.0));
    assert_close(
        output(&parsed_gas, &outputs, "GasToGridInWattHour").expect("published"),
        produced - consumed,
        "a surplus goes to the grid",
    );
    assert_close(
        output(&parsed_gas, &outputs, "GasAvailable").expect("published"),
        produced - consumed,
        "GasAvailable is production minus consumption",
    );

    // A second step of one round 100 Wh reading: both cumulative totals are the sums of their two steps.
    let next = call(&mut gas, &parsed_gas, &[100.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]).expect("a step");
    assert_eq!(output(&parsed_gas, &next, "GasAvailable"), Some(-100.0));
    assert_close(
        output(&parsed_gas, &next, "CumulativeConsumption").expect("published"),
        consumed + 100.0,
        "cumulative consumption is the sum of the steps",
    );
    assert_close(
        output(&parsed_gas, &next, "CumulativeProduction").expect("published"),
        produced,
        "cumulative production is the sum of the steps",
    );
}

/// Zero demand gives zero power: all seven outputs are published as +0.0, and a -0.0 reading takes the `0 + value`
/// branch of Python's `sum` and still publishes +0.0. Catches a step that leaves an output unset or carries a
/// negative zero through.
#[test]
fn zero_readings_publish_positive_zero() {
    let (mut meter, parsed) = twin(&example_handover());
    for readings in [[0.0, 0.0], [-0.0, -0.0]] {
        let outputs = call(&mut meter, &parsed, &readings).expect("a step");
        for (name, value) in parsed.output_names.iter().zip(outputs.values()) {
            assert_eq!(value.expect("published").to_bits(), 0.0_f64.to_bits(), "{name}");
        }
    }
}

/// A mass-flow channel's readings are summed left to right in the wiring's (weight, source, output) order and the
/// factor multiplies that one sum, not each reading: 0.1 + 0.2 + 0.3 kg/s rounds up by one bit where the reverse
/// order 0.3 + 0.2 + 0.1 gives exactly 0.6, and multiplying each reading before adding gives a third bit pattern.
/// Catches a rewrite that multiplies before summing or that loses Python's operation order; the harness compares
/// the bits live on its out-of-order wiring.
#[test]
fn a_mass_flow_channel_is_summed_before_the_factor_multiplies_it() {
    let burned_mass = [GAS_CONSUMPTION_UNCONTROLLED_TAG, MASS_FLOW_TAG];
    let mut feeds = mixed_feeds();
    feeds.push(feed("Input_ABoiler_GasDemand_7", "ABoiler", "GasDemand", "KG_PER_SEC", &burned_mass, 1));
    let (mut meter, parsed) = twin(&handover_with(&feeds, "Green Hydrogen", 900));
    assert_eq!(
        channel(&meter, &parsed, CONSUMPTION_MASS_FLOW_CHANNEL),
        ["Input_ABoiler_GasDemand_7", "Input_ZCHP_GasDemandReal_5", "Input_CHP_GasDemandReal_2"]
    );
    let factor = one_kilogram_per_second_in_watt_hours(LoadTypes::GreenHydrogen, 900.0);
    let in_channel_order = ((0.0 + 0.1) + 0.2) + 0.3;
    let want = 0.0 + factor * in_channel_order;
    let reverse_order = 0.0 + factor * (((0.0 + 0.3) + 0.2) + 0.1);
    let multiplied_per_feed = ((0.0 + factor * 0.1) + factor * 0.2) + factor * 0.3;
    assert_ne!(want, reverse_order, "the two summation orders give different bits");
    assert_ne!(want, multiplied_per_feed, "summing the products gives different bits");

    let mut readings = vec![0.0; feeds.len()];
    readings[7] = 0.1; // weight 1: first in the channel
    readings[5] = 0.2; // weight 3
    readings[2] = 0.3; // weight 999: last
    let outputs = call(&mut meter, &parsed, &readings).expect("a step");
    assert_eq!(output(&parsed, &outputs, "GasConsumption"), Some(want));
    assert_eq!(output(&parsed, &outputs, "GasAvailable"), Some(-want));
    assert_eq!(output(&parsed, &outputs, "GasFromGrid"), Some(want));
    assert_eq!(output(&parsed, &outputs, "GasToGridInWattHour"), Some(0.0));
}

/// `GasMeter.__init__` refuses a gas that is neither `LoadTypes.GAS` nor `LoadTypes.GREEN_HYDROGEN`, with the
/// message Python 3.11 writes for a str enum, at construction and not at a step; both the name and the value
/// spelling of natural gas are accepted. Catches a constructor that accepts another load type, misspells the
/// member in the message, or decodes only one of the two spellings.
#[test]
fn an_invalid_gas_is_refused_with_pythons_message() {
    for (wire, member) in [
        ("Electricity", "LoadTypes.ELECTRICITY"),
        ("ELECTRICITY", "LoadTypes.ELECTRICITY"),
        ("Any", "LoadTypes.ANY"),
        ("Oil", "LoadTypes.OIL"),
        ("Pellets", "LoadTypes.PELLETS"),
        ("DistrictHeating", "LoadTypes.DISTRICTHEATING"),
    ] {
        let mut value = example_handover();
        value["config"]["gas_loadtype"] = json!(wire);
        let parsed = Handover::parse(&value.to_string()).expect("a hand-over");
        let refusal = GasMeterTwin::from_handover(&parsed).expect_err("an invalid gas");
        assert_eq!(refusal.class_name, "ValueError", "{wire}");
        assert_eq!(
            refusal.message,
            format!(
                "GasMeter GasMeter has invalid gas loadtype: {member}. Either use LoadTypes.GAS or \
                 LoadTypes.GREEN_HYDROGEN or add new gas_type"
            ),
            "{wire}"
        );
    }
    let by_member_name = twin(&handover_with(&[], "GAS", 60)).0;
    let by_value = twin(&handover_with(&[], "Gas", 60)).0;
    assert_eq!(by_member_name.config.gas_loadtype, LoadTypes::Gas);
    assert_eq!(by_value.config.gas_loadtype, LoadTypes::Gas);
    assert_eq!(
        by_member_name.watt_hours_per_step_of_one_kilogram_per_second,
        one_kilogram_per_second_in_watt_hours(LoadTypes::Gas, 60.0)
    );
    assert_eq!(
        by_member_name.watt_hours_per_step_of_one_kilogram_per_second,
        by_value.watt_hours_per_step_of_one_kilogram_per_second
    );
}

/// Every channel's unit mismatch is refused at the step with Python's `ValueError` and its message, with no output
/// set and with the same refusal on every later pass. Catches a wiring that accepts a mass flow on a Wh channel,
/// a message that names the wrong source or unit, or a refusal that is raised only once.
#[test]
fn every_wiring_refusal_keeps_pythons_class_and_message() {
    for (kind, channel_key, read, is_in) in [
        ("consumption_uncontrolled", "consumption_uncontrolled", "kg/s", "Wh"),
        ("production", "production", "kg/s", "Wh"),
        ("consumption_mass_flow", "consumption_mass_flow", "Wh", "kg/s"),
        ("production_mass_flow", "production_mass_flow", "Wh", "kg/s"),
    ] {
        let (mut meter, parsed) = twin(&refused_handover(kind));
        assert!(meter.wiring.is_err(), "{kind}");
        let mut outputs = Outputs::new(parsed.output_names.len());
        let inputs = vec![0.0; parsed.input_names.len()];
        let refusal = meter
            .simulate(Step { timestep: 0, force_convergence: false }, &inputs, &mut outputs)
            .expect_err("refuses the first step");
        assert_eq!(refusal.class_name, "ValueError", "{kind}");
        let source = match kind {
            "consumption_uncontrolled" => "CHP.GasDemandReal",
            "production" => "Producer.GasInKilogram",
            "consumption_mass_flow" => "Boiler.GasInWattHour",
            _ => "Producer.GasInWattHour",
        };
        assert_eq!(
            refusal.message,
            format!(
                "The gas meter 'GasMeter' reads {source} in {read} on its channel '{channel_key}', which is in \
                 {is_in}. {UNIT_REFUSAL_TAIL}"
            ),
            "{kind}"
        );
        assert!(outputs.values().iter().all(Option::is_none), "{kind}");
        // Python re-sorts and refuses at every pass of timestep 0; the held refusal does the same.
        let again = meter
            .simulate(Step { timestep: 1, force_convergence: true }, &inputs, &mut outputs)
            .expect_err("refuses every step");
        assert_eq!(again, refusal, "{kind}");
    }
}

/// `DynamicComponent.get_channel` refuses an undeclared channel as Python's `ChannelDeclarationError` does, and
/// the four declared channels keep the unit their tag set promises. Catches an unknown key that silently returns
/// an empty channel, a message that lists the wrong vocabulary, or a Wh/kWh mix-up in the channel declarations.
#[test]
fn an_undeclared_channel_is_refused_with_python_class() {
    let refusal = get_channel("unknown").expect_err("an undeclared channel");
    assert_eq!(refusal.class_name, "ChannelDeclarationError");
    assert_eq!(
        refusal.message,
        "hisim.components.gas_meter.GasMeter declares no dynamic-connection channel 'unknown'; its channels are \
         ['production', 'consumption_uncontrolled', 'consumption_mass_flow', 'production_mass_flow']."
    );
    let parsed = Handover::parse(&example_handover().to_string()).expect("a hand-over");
    let ports = parsed.dynamic_ports().expect("dynamic ports");
    let wired = wired_inputs(&parsed, ports).expect("wired inputs");
    assert_eq!(get_channel_inputs(&wired, "unknown").expect_err("undeclared").class_name, "ChannelDeclarationError");
    for (key, unit) in [
        (PRODUCTION_CHANNEL, Units::WattHour),
        (CONSUMPTION_UNCONTROLLED_CHANNEL, Units::WattHour),
        (CONSUMPTION_MASS_FLOW_CHANNEL, Units::KgPerSec),
        (PRODUCTION_MASS_FLOW_CHANNEL, Units::KgPerSec),
    ] {
        let channel = get_channel(key).expect("declared");
        assert_eq!(channel.key, key);
        assert_eq!(channel.unit, unit);
        assert!(channel.tags.iter().all(|tag| tag.starts_with("InandOutputType.")), "{key}");
    }
}

/// A missing or mistyped configuration field, a missing simulation parameter or port, an unknown unit, a bad gas
/// spelling and a missing output all refuse at construction, with Python's class and the part of the message that
/// names the broken field. Catches an interface reader that silently defaults a missing field or hides the name
/// of what it refused.
#[test]
fn a_broken_interface_is_refused_at_construction() {
    let error = |edit: fn(&mut Value)| {
        let mut value = example_handover();
        edit(&mut value);
        let parsed = Handover::parse(&value.to_string()).expect("a readable hand-over");
        GasMeterTwin::from_handover(&parsed).expect_err("a refused interface")
    };
    let cases = [
        RefusedInterface {
            name: "a missing identity",
            edit: |value| {
                let _ = value["config"].as_object_mut().expect("config").remove("component_id");
            },
            class_name: "ValueError",
            message_part: "no value for component_id",
        },
        RefusedInterface {
            name: "a mistyped building",
            edit: |value| value["config"]["component_id"]["building"] = json!(7),
            class_name: "ValueError",
            message_part: "building should be a string or null",
        },
        RefusedInterface {
            name: "a missing cost field",
            edit: |value| {
                let _ = value["config"].as_object_mut().expect("config").remove("lifetime_in_years");
            },
            class_name: "ValueError",
            message_part: "no value for lifetime_in_years",
        },
        RefusedInterface {
            name: "a gas spelling that names no member",
            edit: |value| value["config"]["gas_loadtype"] = json!("Coal"),
            class_name: "ValueError",
            message_part: "gas_loadtype is set to 'Coal'",
        },
        RefusedInterface {
            name: "no simulation parameters",
            edit: |value| {
                let _ = value.as_object_mut().expect("hand-over").remove("simulation_parameters");
            },
            class_name: "ValueError",
            message_part: "carries no simulation_parameters",
        },
        RefusedInterface {
            name: "no dynamic ports",
            edit: |value| {
                let _ = value.as_object_mut().expect("hand-over").remove("dynamic_inputs");
            },
            class_name: "ValueError",
            message_part: "carries no dynamic_inputs",
        },
        RefusedInterface {
            name: "a missing output",
            edit: |value| {
                let _ = value["output_names"].as_array_mut().expect("outputs").pop();
            },
            class_name: "ValueError",
            message_part: "has no output CumulativeProduction",
        },
    ];
    for case in cases {
        let refusal = error(case.edit);
        assert_eq!(refusal.class_name, case.class_name, "{}", case.name);
        assert!(refusal.message.contains(case.message_part), "{}: {}", case.name, refusal.message);
    }
    let mut value = example_handover();
    let _ = value["input_sources"].as_array_mut().expect("sources").pop();
    assert!(Handover::parse(&value.to_string()).is_err(), "a source for every input is required");

    // `standin.grow_dynamic_inputs` resolves a port's own unit with `lt.Units[entry["unit"]]`; an unknown
    // member is refused where the ports as wired are bound, and held for the first step to raise.
    let mut unknown_unit = example_handover();
    unknown_unit["dynamic_inputs"][0]["unit"] = json!("NO_SUCH_UNIT");
    let (mut meter, parsed) = twin(&unknown_unit);
    let refusal = meter.wiring.as_ref().expect_err("an unknown unit").clone();
    assert_eq!(refusal.python_message(), "KeyError: 'NO_SUCH_UNIT'");
    let mut outputs = Outputs::new(parsed.output_names.len());
    let raised = meter
        .simulate(Step { timestep: 0, force_convergence: false }, &[0.0, 0.0], &mut outputs)
        .expect_err("the step raises the held refusal");
    assert_eq!(raised, refusal);
    assert!(outputs.values().iter().all(Option::is_none));
}

/// Python 3.11's `sum` starts from the int 0 and adds left to right: 1e16 + 1.0 is 1e16 (a double's step there
/// is 2), so 1e16 + 1.0 - 1e16 is 0.0, while a compensated 3.12 sum or the same values in another order keep
/// the 1.0. A lone -0.0 becomes +0.0, an empty channel is 0.0, a subnormal is not flushed, and inf - inf is NaN.
/// Catches a compensated, reversed or grouped sum, or a sum that loses a subnormal.
#[test]
fn a_channel_sum_is_python_sum_not_a_compensated_one() {
    let ports = [NamedInput::at(0), NamedInput::at(1), NamedInput::at(2)];
    let values = [1e16, 1.0, -1e16];
    assert_eq!(python_sum(&ports, &values), 0.0);
    assert_eq!(python_sum(&ports, &[-1e16, 1e16, 1.0]), 1.0);
    assert_eq!(python_sum(&[], &values), 0.0);
    assert_eq!(python_sum(&ports[..1], &[-0.0]).to_bits(), 0.0_f64.to_bits());
    let subnormal = f64::from_bits(1);
    assert_eq!(python_sum(&ports[..1], &[subnormal]), subnormal);
    assert!(python_sum(&ports, &[f64::INFINITY, 1.0, -f64::INFINITY]).is_nan());
}

/// A NaN reading makes the balance NaN, so neither `difference < 0` nor `difference > 0` is taken and both grid
/// outputs are exactly 0.0, while consumption and its cumulative total stay NaN into the next step. The producer's
/// empty channel still sums to 0.0. Catches a rewrite that uses `f64::max` (which answers 0.0 for NaN on both
/// grid outputs' comparison), or that resets the state after a NaN.
#[test]
fn a_nan_balance_publishes_zero_grid_exchange() {
    let (mut meter, parsed) = twin(&example_handover());
    let outputs = call(&mut meter, &parsed, &[f64::NAN, 0.0]).expect("a step");
    assert_eq!(output(&parsed, &outputs, "GasFromGrid"), Some(0.0));
    assert_eq!(output(&parsed, &outputs, "GasToGridInWattHour"), Some(0.0));
    assert_eq!(output(&parsed, &outputs, "GasProduction"), Some(0.0));
    assert_eq!(output(&parsed, &outputs, "CumulativeProduction"), Some(0.0));
    for name in ["GasAvailable", "GasConsumption", "CumulativeConsumption"] {
        assert!(output(&parsed, &outputs, name).expect("published").is_nan(), "{name}");
    }
    let next = call(&mut meter, &parsed, &[0.0, 0.0]).expect("a step");
    assert!(output(&parsed, &next, "CumulativeConsumption").expect("published").is_nan());
    assert_eq!(output(&parsed, &next, "CumulativeProduction"), Some(0.0));
}

/// An infinite production, consumption or mass-flow reading takes only one of the two sign branches: one grid
/// output is +inf and the other exactly 0.0, and the factor keeps an infinite mass flow infinite. Catches a
/// rewrite that publishes both directions, clamps an infinity, or loses the sign of the balance.
#[test]
fn an_infinite_balance_takes_only_one_sign_branch() {
    for (label, position, producer, from_grid, to_grid) in [
        ("an infinite producer", 4, true, 0.0, f64::INFINITY),
        ("an infinite consumer", 0, false, f64::INFINITY, 0.0),
        ("an infinite mass flow", 2, false, f64::INFINITY, 0.0),
    ] {
        let feeds = mixed_feeds();
        let (mut meter, parsed) = twin(&handover_with(&feeds, "Green Hydrogen", 900));
        let mut readings = vec![0.0; feeds.len()];
        readings[position] = f64::INFINITY;
        let outputs = call(&mut meter, &parsed, &readings).expect("a step");
        assert_eq!(output(&parsed, &outputs, "GasFromGrid"), Some(from_grid), "{label}");
        assert_eq!(output(&parsed, &outputs, "GasToGridInWattHour"), Some(to_grid), "{label}");
        assert_eq!(output(&parsed, &outputs, "GasAvailable").expect("published").abs(), f64::INFINITY, "{label}");
        if producer {
            assert_eq!(output(&parsed, &outputs, "GasProduction"), Some(f64::INFINITY), "{label}");
            assert_eq!(output(&parsed, &outputs, "GasConsumption"), Some(0.0), "{label}");
        } else {
            assert_eq!(output(&parsed, &outputs, "GasConsumption"), Some(f64::INFINITY), "{label}");
            assert_eq!(output(&parsed, &outputs, "GasProduction"), Some(0.0), "{label}");
        }
    }
}

/// A subnormal reading is added as it is: Python's `sum` has no flush-to-zero, so the smallest subnormal Wh
/// reaches the step's consumption, its cumulative total and GasFromGrid, and negates GasAvailable. Catches a
/// rewrite that drops a subnormal in a sum or in a comparison with zero.
#[test]
fn a_subnormal_reading_is_not_flushed_to_zero() {
    let subnormal = f64::from_bits(1);
    let (mut meter, parsed) = twin(&example_handover());
    let outputs = call(&mut meter, &parsed, &[subnormal, 0.0]).expect("a step");
    assert_eq!(output(&parsed, &outputs, "GasConsumption"), Some(subnormal));
    assert_eq!(output(&parsed, &outputs, "CumulativeConsumption"), Some(subnormal));
    assert_eq!(output(&parsed, &outputs, "GasFromGrid"), Some(subnormal));
    assert_eq!(output(&parsed, &outputs, "GasAvailable"), Some(-subnormal));
    assert_eq!(output(&parsed, &outputs, "GasToGridInWattHour"), Some(0.0));
}

/// Only the last pass of a timestep counts: every pass starts from the state saved at the step's start, and a
/// step's cumulative totals are the saved totals plus that step's energies. Catches a meter that stacks a step on
/// every convergence pass, a `save_state` that does not copy the state, or a `get_state` that lists the wrong
/// reference or kind.
#[test]
fn repeated_passes_do_not_stack_the_cumulative_totals() {
    let (mut meter, parsed) = twin(&example_handover());
    let mut outputs = Outputs::new(parsed.output_names.len());
    let step = Step { timestep: 0, force_convergence: false };
    meter.save_state();
    for _ in 0..3 {
        meter.restore_state();
        meter.simulate(step, &[1000.0, 250.0], &mut outputs).expect("a pass");
    }
    assert_eq!(output(&parsed, &outputs, "GasConsumption"), Some(1250.0));
    assert_eq!(output(&parsed, &outputs, "CumulativeConsumption"), Some(1250.0));
    assert_eq!(output(&parsed, &outputs, "CumulativeProduction"), Some(0.0));
    assert_eq!(meter.get_state()[1].1, StateValue::Float(1250.0));
    assert_eq!(meter.get_state()[3].1, StateValue::Float(0.0));
    meter.save_state();
    meter.restore_state();
    meter.simulate(Step { timestep: 1, force_convergence: true }, &[0.0, 500.0], &mut outputs).expect("a pass");
    assert_eq!(output(&parsed, &outputs, "GasConsumption"), Some(500.0));
    assert_eq!(output(&parsed, &outputs, "GasAvailable"), Some(-500.0));
    assert_eq!(output(&parsed, &outputs, "CumulativeConsumption"), Some(1750.0));

    let state = meter.get_state();
    assert_eq!(state.len(), 4);
    assert_eq!(state[0], ("state.cumulative_production_in_watt_hour".to_string(), StateValue::Float(0.0)));
    assert_eq!(state[1], ("state.cumulative_consumption_in_watt_hour".to_string(), StateValue::Float(1750.0)));
    assert_eq!(state[2], ("previous_state.cumulative_production_in_watt_hour".to_string(), StateValue::Float(0.0)));
    assert_eq!(state[3], ("previous_state.cumulative_consumption_in_watt_hour".to_string(), StateValue::Float(1250.0)));
    meter.restore_state();
    assert_eq!(meter.get_state()[1].1, StateValue::Float(1250.0));
    meter.set_state("previous_state.cumulative_production_in_watt_hour", &StateValue::Float(7.5)).expect("fits");
    assert_eq!(meter.get_state()[2].1, StateValue::Float(7.5));
    assert!(meter.set_state("state.cumulative_consumption_in_watt_hour", &StateValue::Int(2)).is_ok());
    assert!(meter.set_state("no_such_path", &StateValue::Int(2)).is_ok());
}

/// An input the wiring left unconnected keeps the source names the grown port was created with, so a refusal
/// still names the participant instead of Python's `None`. Catches a refusal that loses the source when the wire
/// has no far end, or that publishes outputs before refusing.
#[test]
fn a_wiring_refusal_falls_back_to_the_grown_ports_source_names() {
    let mut value = refused_handover("consumption_uncontrolled");
    value["connected_inputs"] = json!([false, false]);
    value["input_sources"][1]["source_object_name"] = Value::Null;
    value["input_sources"][1]["source_field_name"] = Value::Null;
    value["input_sources"][1]["load_type"] = Value::Null;
    value["input_sources"][1]["unit"] = Value::Null;
    let (mut meter, parsed) = twin(&value);
    let mut outputs = Outputs::new(parsed.output_names.len());
    let refusal = meter
        .simulate(Step { timestep: 0, force_convergence: false }, &[0.0, 0.0], &mut outputs)
        .expect_err("a mass flow without its tag");
    assert_eq!(refusal.class_name, "ValueError");
    assert!(refusal.message.contains("reads CHP.GasDemandReal in kg/s"), "{refusal}");
    assert!(outputs.values().iter().all(Option::is_none));
}

/// `lt.Units.python_value` is the spelling a wiring refusal names, not the member name the hand-over carries.
/// Catches a refusal that prints "WATT_HOUR" where Python prints "Wh", or "KG_PER_SEC" where it prints "kg/s".
#[test]
fn unit_values_are_the_python_enum_values() {
    assert_eq!(Units::WattHour.python_value(), "Wh"); // source: hisim/loadtypes.py, Units.WATT_HOUR
    assert_eq!(Units::KgPerSec.python_value(), "kg/s"); // source: hisim/loadtypes.py, Units.KG_PER_SEC
    assert_eq!(LoadTypes::Gas.python_name(), "GAS"); // source: hisim/loadtypes.py, LoadTypes.GAS
    assert_eq!(LoadTypes::Gas.python_str(), "LoadTypes.GAS"); // source: Python 3.11's str of a str enum
}
