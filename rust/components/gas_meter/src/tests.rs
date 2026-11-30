//! Unit tests of what the component harness does not name: the constructor's derived values against Python, the
//! derived four channels and their summation order, every refusal of a configuration and of a wiring, Python's
//! plain `sum`, the state's memento and the interface's own refusals.
//!
//! The hand-overs have `/task/handover_example.json`'s shape and are built from the checked-in copy of that example;
//! the refused wirings and the mixed wiring edit its configuration, simulation parameters and ports. The expected
//! factors, channel orders, step outputs and messages were computed with Python (the gas meter's own `__init__` and
//! `i_simulate`, and `hisim.rust_engine.standin.component_from_handover`) and are written into the tests below.

use hisim_component::{Component, Handover, Outputs, Refusal, StateValue, Step, WireEnum};
use serde_json::{json, Value};

use crate::dynamic_component::{
    get_channel, get_channel_inputs, wired_inputs, CONSUMPTION_MASS_FLOW_CHANNEL, CONSUMPTION_UNCONTROLLED_CHANNEL,
    PRODUCTION_CHANNEL, PRODUCTION_MASS_FLOW_CHANNEL,
};
use crate::gas_meter::{python_sum, MeterWiring};
use crate::loadtypes::{GAS_CONSUMPTION_UNCONTROLLED_TAG, GAS_PRODUCTION_TAG, MASS_FLOW_TAG};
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

/// The constructor derives the factor, the step length, the state and the four channels as Python does for a
/// 900 s natural-gas boiler, a 900 s hydrogen house of all four channels and a 60 s natural-gas house.
#[test]
fn the_constructor_derives_three_configurations_as_python_does() {
    let (gas, parsed_gas) = twin(&example_handover());
    assert_eq!(gas.config.gas_loadtype, crate::loadtypes::LoadTypes::Gas);
    assert_eq!(gas.config.component_id.name, "GasMeter");
    assert_eq!(gas.timestep_duration_in_s, 900.0);
    assert_eq!(gas.watt_hours_per_step_of_one_kilogram_per_second, 12506968.641114982);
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
    assert_eq!(hydrogen.config.gas_loadtype, crate::loadtypes::LoadTypes::GreenHydrogen);
    assert_eq!(hydrogen.timestep_duration_in_s, 900.0);
    assert_eq!(hydrogen.watt_hours_per_step_of_one_kilogram_per_second, 29989431.527422406);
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

    let (short, _) = twin(&handover_with(&feeds, "Gas", 60));
    assert_eq!(short.timestep_duration_in_s, 60.0);
    assert_eq!(short.watt_hours_per_step_of_one_kilogram_per_second, 833797.9094076655);

    let ports = parsed_hydrogen.dynamic_ports().expect("dynamic ports");
    let wired = wired_inputs(&parsed_hydrogen, ports).expect("wired inputs");
    assert_eq!(wired[0].fullname.fullname, "GasMeter # Input_GenericBoiler_EnergyDemandSh_0");
}

/// One step of two configurations gives Python's seven outputs bit for bit, mass flows counted by their gas's
/// lower heating value and the channels summed in the shared participant order.
#[test]
fn a_step_of_two_configurations_gives_pythons_seven_outputs() {
    let feeds = mixed_feeds();
    let (mut hydrogen, parsed_hydrogen) = twin(&handover_with(&feeds, "Green Hydrogen", 900));
    let outputs =
        call(&mut hydrogen, &parsed_hydrogen, &[100.0, 20.0, 0.001, 0.0005, 250.0, 0.0002, 0.0003]).expect("a step");
    assert_eq!(output(&parsed_hydrogen, &outputs, "GasAvailable"), Some(-11865.772610968968));
    assert_eq!(output(&parsed_hydrogen, &outputs, "GasFromGrid"), Some(11865.772610968968));
    assert_eq!(output(&parsed_hydrogen, &outputs, "GasToGridInWattHour"), Some(0.0));
    assert_eq!(output(&parsed_hydrogen, &outputs, "GasConsumption"), Some(36107.31783290689));
    assert_eq!(output(&parsed_hydrogen, &outputs, "GasProduction"), Some(24241.545221937922));
    assert_eq!(output(&parsed_hydrogen, &outputs, "CumulativeConsumption"), Some(36107.31783290689));
    assert_eq!(output(&parsed_hydrogen, &outputs, "CumulativeProduction"), Some(24241.545221937922));

    let (mut gas, parsed_gas) = twin(&handover_with(&feeds, "Gas", 60));
    let outputs =
        call(&mut gas, &parsed_gas, &[1800.0, 250.0, 0.002, 0.0001, 6000.0, 0.00025, 0.00015]).expect("a step");
    assert_eq!(output(&parsed_gas, &outputs, "GasAvailable"), Some(2282.4041811846687));
    assert_eq!(output(&parsed_gas, &outputs, "GasFromGrid"), Some(0.0));
    assert_eq!(output(&parsed_gas, &outputs, "GasToGridInWattHour"), Some(2282.4041811846687));
    assert_eq!(output(&parsed_gas, &outputs, "GasConsumption"), Some(3926.0452961672477));
    assert_eq!(output(&parsed_gas, &outputs, "GasProduction"), Some(6208.449477351916));
    assert_eq!(output(&parsed_gas, &outputs, "CumulativeConsumption"), Some(3926.0452961672477));
    assert_eq!(output(&parsed_gas, &outputs, "CumulativeProduction"), Some(6208.449477351916));
}

/// `GasMeter.__init__` refuses a gas that is neither `LoadTypes.GAS` nor `LoadTypes.GREEN_HYDROGEN`, with the
/// message Python 3.11 writes for a str enum, at construction and not at a step.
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
    let named = handover_with(&[], "GAS", 60);
    assert_eq!(twin(&named).0.watt_hours_per_step_of_one_kilogram_per_second, 833797.9094076655);
}

/// Every channel's unit mismatch is refused at the step with Python's class and message, and no output is set.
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

/// `DynamicComponent.get_channel` refuses an undeclared channel as Python's `ChannelDeclarationError` does.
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
    assert!(get_channel_inputs(&wired, "unknown").is_err());
    for key in [
        PRODUCTION_CHANNEL,
        CONSUMPTION_UNCONTROLLED_CHANNEL,
        CONSUMPTION_MASS_FLOW_CHANNEL,
        PRODUCTION_MASS_FLOW_CHANNEL,
    ] {
        let channel = get_channel(key).expect("declared");
        assert_eq!(channel.key, key);
    }
}

/// A missing or mistyped configuration field, a missing simulation parameter or port, an unknown unit and a bad
/// `gas_loadtype` spelling all fail at construction, without a default hiding the interface's drift.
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
        },
        RefusedInterface {
            name: "a mistyped building",
            edit: |value| value["config"]["component_id"]["building"] = json!(7),
            class_name: "ValueError",
        },
        RefusedInterface {
            name: "a missing cost field",
            edit: |value| {
                let _ = value["config"].as_object_mut().expect("config").remove("lifetime_in_years");
            },
            class_name: "ValueError",
        },
        RefusedInterface {
            name: "a gas spelling that names no member",
            edit: |value| value["config"]["gas_loadtype"] = json!("Coal"),
            class_name: "ValueError",
        },
        RefusedInterface {
            name: "no simulation parameters",
            edit: |value| {
                let _ = value.as_object_mut().expect("hand-over").remove("simulation_parameters");
            },
            class_name: "ValueError",
        },
        RefusedInterface {
            name: "no dynamic ports",
            edit: |value| {
                let _ = value.as_object_mut().expect("hand-over").remove("dynamic_inputs");
            },
            class_name: "ValueError",
        },
        RefusedInterface {
            name: "a missing output",
            edit: |value| {
                let _ = value["output_names"].as_array_mut().expect("outputs").pop();
            },
            class_name: "ValueError",
        },
    ];
    for case in cases {
        assert_eq!(error(case.edit).class_name, case.class_name, "{}", case.name);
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
    assert_eq!(refusal.class_name, "KeyError");
    assert_eq!(refusal.message, "'NO_SUCH_UNIT'");
    let mut outputs = Outputs::new(parsed.output_names.len());
    let raised = meter
        .simulate(Step { timestep: 0, force_convergence: false }, &[0.0, 0.0], &mut outputs)
        .expect_err("the step raises the held refusal");
    assert_eq!(raised, refusal);
}

/// Python 3.11's `sum` starts from the int 0 and adds left to right: a lone -0.0 gives +0.0 and 1.0 disappears
/// between 1e16 and -1e16, where 3.12's compensated sum would keep it.
#[test]
fn a_channel_sum_is_python_sum_not_a_compensated_one() {
    let ports = [NamedInput::at(0), NamedInput::at(1), NamedInput::at(2)];
    let values = [1e16, 1.0, -1e16];
    assert_eq!(python_sum(&ports, &values), 0.0);
    assert_eq!(python_sum(&[], &values), 0.0);
    assert_eq!(python_sum(&ports[..1], &[-0.0]).to_bits(), 0.0_f64.to_bits());
}

/// A NaN balance publishes 0.0 on both grid outputs but NaN on the totals and the cumulatives.
#[test]
fn a_nan_balance_publishes_zero_grid_exchange() {
    let mut value = example_handover();
    value["dynamic_inputs"][0]["unit"] = json!("WATT_HOUR");
    let (mut meter, parsed) = twin(&value);
    let outputs = call(&mut meter, &parsed, &[f64::NAN, 0.0]).expect("a step");
    assert_eq!(output(&parsed, &outputs, "GasFromGrid"), Some(0.0));
    assert_eq!(output(&parsed, &outputs, "GasToGridInWattHour"), Some(0.0));
    assert!(output(&parsed, &outputs, "GasAvailable").expect("published").is_nan());
    assert!(output(&parsed, &outputs, "CumulativeConsumption").expect("published").is_nan());
}

/// Only the last pass of a timestep counts: every pass starts from the state saved at the step's start.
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
    assert_eq!(output(&parsed, &outputs, "CumulativeConsumption"), Some(1250.0));
    assert_eq!(output(&parsed, &outputs, "CumulativeProduction"), Some(0.0));
    meter.save_state();
    meter.restore_state();
    meter.simulate(Step { timestep: 1, force_convergence: true }, &[0.0, 500.0], &mut outputs).expect("a pass");
    assert_eq!(output(&parsed, &outputs, "CumulativeConsumption"), Some(1750.0));

    let state = meter.get_state();
    assert_eq!(state.len(), 4);
    assert_eq!(state[1], ("state.cumulative_consumption_in_watt_hour".to_string(), StateValue::Float(1750.0)));
    assert_eq!(state[3], ("previous_state.cumulative_consumption_in_watt_hour".to_string(), StateValue::Float(1250.0)));
    meter.set_state("previous_state.cumulative_production_in_watt_hour", &StateValue::Float(7.5)).expect("fits");
    assert_eq!(meter.get_state()[2].1, StateValue::Float(7.5));
    assert!(meter.set_state("state.cumulative_consumption_in_watt_hour", &StateValue::Int(2)).is_ok());
    assert!(meter.set_state("no_such_path", &StateValue::Int(2)).is_ok());
}

/// An input the wiring left unconnected keeps the source names the grown port was created with, so a refusal
/// still names the participant instead of Python's `None`.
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
    assert!(refusal.message.contains("reads CHP.GasDemandReal in kg/s"), "{refusal}");
}

/// `lt.Units.python_value` is the spelling a wiring refusal names, not the member name the hand-over carries.
#[test]
fn unit_values_are_the_python_enum_values() {
    use crate::loadtypes::{LoadTypes, Units};

    assert_eq!(Units::WattHour.python_value(), "Wh");
    assert_eq!(Units::KgPerSec.python_value(), "kg/s");
    assert_eq!(LoadTypes::Gas.python_name(), "GAS");
}
