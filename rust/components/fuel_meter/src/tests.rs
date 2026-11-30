//! Unit tests of what the component harness does not name: the values the constructor derives from two configurations
//! against Python, every refusal of a configuration or wiring, the shared summation order, Python 3.11's `sum` and the
//! state's memento.
//!
//! The hand-overs have `/task/handover_example.json`'s shape and are built from the checked-in copy of that example;
//! the district and refused wirings edit its configuration, simulation parameters and ports. The expected values and
//! messages were computed with `hisim.rust_engine.standin.component_from_handover` in Python and are written into the
//! tests below.

use hisim_component::{Component, Handover, Outputs, Refusal, StateValue, Step};
use serde_json::{json, Value};

use crate::dynamic_component::{get_channel_inputs, wired_inputs, CONSUMPTION_UNCONTROLLED_CHANNEL};
use crate::fuel_meter::{python_sum, FuelMeterTwin};
use crate::loadtypes::LoadTypes;
use crate::ports::NamedInput;

/// The recorded whole hand-over of a 900 s oil-heated household, in the task's example shape.
pub(crate) const EXAMPLE: &str = include_str!("handover_example.json");

/// The Python message `FuelMeter.__init__` raises for a carrier this meter does not measure.
///
/// Python 3.11 renders a `str, enum.Enum` member as `LoadTypes.<name>`, so both the configured and the four accepted
/// carriers carry that prefix. The text below is Python's, computed with `standin.component_from_handover`.
fn python_invalid_fuel(component_name: &str, member: &str) -> String {
    format!(
        "FuelMeter {component_name} has invalid fuel loadtype: LoadTypes.{member}. Either use LoadTypes.OIL, \
         LoadTypes.PELLETS, LoadTypes.WOOD_CHIPS or LoadTypes.DISTRICTHEATING or add new fuel_type (except gas or \
         electricity, for those there are already meters available)"
    )
}

/// A copy of the recorded whole hand-over, in `/task/handover_example.json`'s shape.
pub(crate) fn example_handover() -> Value {
    serde_json::from_str(EXAMPLE).expect("the example is JSON")
}

/// A district-heated 60 s meter of a building, fed out of summation order, with one foreign and one unconnected feed.
///
/// Python derives the channel's order as `MBoiler` (weight 1), `BBoiler`, `CBoiler`, `ABoiler` (twice), `ZBoiler`;
/// the PV feed carries another channel's tag and is grown but never read.
fn district_handover() -> Value {
    let mut value = example_handover();
    value["config"]["fuel_loadtype"] = json!("DistrictHeating");
    value["config"]["heating_value_of_fuel_in_kwh_per_liter"] = Value::Null;
    value["config"]["fuel_density_in_kg_per_m3"] = Value::Null;
    value["config"]["component_id"]["building"] = json!("BUI1");
    value["component_name"] = json!("BUI1_FuelMeter");
    value["seconds_per_timestep"] = json!(60);
    value["simulation_parameters"]["seconds_per_timestep"] = json!(60);
    value["simulation_parameters"]["timesteps"] = json!(10080);

    let feeds = [
        ("Input_ZBoiler_EnergyDemandSh_0", "ZBoiler", "EnergyDemandSh", 999, "InandOutputType.HEAT_CONSUMPTION"),
        ("Input_ABoiler_EnergyDemandSh_1", "ABoiler", "EnergyDemandSh", 999, "InandOutputType.HEAT_CONSUMPTION"),
        ("Input_ABoiler_EnergyDemandDhw_2", "ABoiler", "EnergyDemandDhw", 999, "InandOutputType.HEAT_CONSUMPTION"),
        ("Input_MBoiler_EnergyDemandSh_3", "MBoiler", "EnergyDemandSh", 1, "InandOutputType.HEAT_CONSUMPTION"),
        ("Input_CBoiler_EnergyDemandDhw_4", "CBoiler", "EnergyDemandDhw", 2, "InandOutputType.HEAT_CONSUMPTION"),
        ("Input_BBoiler_EnergyDemandDhw_5", "BBoiler", "EnergyDemandDhw", 2, "InandOutputType.HEAT_CONSUMPTION"),
        ("Input_PV_ElectricityOutput_6", "PV", "ElectricityOutput", 999, "InandOutputType.ELECTRICITY_PRODUCTION"),
    ];
    let mut names = Vec::with_capacity(feeds.len());
    let mut dynamic_inputs = Vec::with_capacity(feeds.len());
    let mut sources = Vec::with_capacity(feeds.len());
    for (index, (field_name, source, field, weight, tag)) in feeds.iter().enumerate() {
        names.push(json!(*field_name));
        dynamic_inputs.push(json!({"field_name": field_name, "load_type": "ANY", "unit": "WATT_HOUR",
            "source_object_name": source, "source_field_name": field, "weight": weight, "tags": [tag]}));
        let mut source_entry = json!({"source_object_name": source, "source_field_name": field,
            "load_type": "HEATING", "unit": "WATT_HOUR", "energy_port": null});
        if index == 2 {
            source_entry["load_type"] = Value::Null;
            source_entry["unit"] = Value::Null;
        }
        sources.push(source_entry);
    }
    value["input_names"] = Value::Array(names);
    value["connected_inputs"] = json!([true, true, false, true, true, true, true]);
    value["dynamic_inputs"] = Value::Array(dynamic_inputs);
    value["input_sources"] = Value::Array(sources);
    value["dynamic_outputs"] = json!([]);
    value["output_names"] = json!(["HeatConsumption", "CumulativeConsumption"]);
    value
}

/// Parse a hand-over and build its whole component, including one whose first step would refuse its wiring.
fn twin(handover: &Value) -> (FuelMeterTwin, Handover) {
    let parsed = Handover::parse(&handover.to_string()).expect("a hand-over");
    let twin = FuelMeterTwin::from_handover(&parsed).expect("a buildable hand-over");
    (twin, parsed)
}

/// The channel inputs of a hand-over, in Python's summation order, with their full names.
fn channel_fullnames(handover: &Handover) -> Vec<String> {
    let ports = handover.dynamic_ports().expect("dynamic ports");
    let wired = wired_inputs(handover, ports).expect("wired inputs");
    get_channel_inputs(&wired, CONSUMPTION_UNCONTROLLED_CHANNEL)
        .expect("the declared channel")
        .iter()
        .map(|input| input.fullname.fullname.clone())
        .collect()
}

/// One output's value by name; `None` for one the step left unset.
fn output(handover: &Handover, outputs: &Outputs, name: &str) -> Option<f64> {
    let position = handover.output_names.iter().position(|candidate| candidate == name).expect("declared output");
    outputs.values()[position]
}

/// One unforced call of the twin with the hand-over's inputs in their recorded order.
fn call(twin: &mut FuelMeterTwin, handover: &Handover, values: &[f64]) -> Result<Outputs, Refusal> {
    let mut outputs = Outputs::new(handover.output_names.len());
    twin.simulate(Step { timestep: 0, force_convergence: false }, values, &mut outputs)?;
    Ok(outputs)
}

/// The constructor derives the configuration, the run's parameters, the initial state and the channel of a 900 s oil
/// meter and a 60 s district-heated meter as Python computes them for the same two hand-overs.
#[test]
fn the_constructor_derives_two_configurations_as_python_does() {
    let (oil, parsed_oil) = twin(&example_handover());
    assert_eq!(oil.config.component_id.name, "FuelMeter");
    assert_eq!(oil.config.component_id.building, None);
    assert_eq!(oil.config.component_id.unit, None);
    assert_eq!(oil.config.fuel_loadtype, LoadTypes::Oil);
    assert_eq!(oil.config.heating_value_of_fuel_in_kwh_per_liter, Some(9.821666666666667));
    assert_eq!(oil.config.fuel_density_in_kg_per_m3, Some(830.0));
    assert_eq!(oil.my_simulation_parameters.year, 2021);
    assert_eq!(oil.my_simulation_parameters.timesteps, 672);
    assert_eq!(oil.seconds_per_timestep, 900);
    assert_eq!(oil.state.current.cumulative_consumption_in_watt_hour, 0.0);
    assert_eq!(oil.state.saved.cumulative_consumption_in_watt_hour, 0.0);
    assert_eq!(
        channel_fullnames(&parsed_oil),
        [
            "FuelMeter # EnergyDemandDhwFromConventionalOilBoiler".to_string(),
            "FuelMeter # EnergyDemandShFromConventionalOilBoiler".to_string(),
        ]
    );

    let (district, parsed_district) = twin(&district_handover());
    assert_eq!(district.config.component_id.name, "FuelMeter");
    assert_eq!(district.config.component_id.building.as_deref(), Some("BUI1"));
    assert_eq!(district.config.fuel_loadtype, LoadTypes::DistrictHeating);
    assert_eq!(district.config.heating_value_of_fuel_in_kwh_per_liter, None);
    assert_eq!(district.config.fuel_density_in_kg_per_m3, None);
    assert_eq!(district.my_simulation_parameters.year, 2021);
    assert_eq!(district.my_simulation_parameters.timesteps, 10080);
    assert_eq!(district.seconds_per_timestep, 60);
    assert_eq!(district.state.current.cumulative_consumption_in_watt_hour, 0.0);
    assert_eq!(district.state.saved.cumulative_consumption_in_watt_hour, 0.0);
    let fullnames = channel_fullnames(&parsed_district);
    assert_eq!(
        fullnames,
        [
            "BUI1_FuelMeter # Input_MBoiler_EnergyDemandSh_3".to_string(),
            "BUI1_FuelMeter # Input_BBoiler_EnergyDemandDhw_5".to_string(),
            "BUI1_FuelMeter # Input_CBoiler_EnergyDemandDhw_4".to_string(),
            "BUI1_FuelMeter # Input_ABoiler_EnergyDemandDhw_2".to_string(),
            "BUI1_FuelMeter # Input_ABoiler_EnergyDemandSh_1".to_string(),
            "BUI1_FuelMeter # Input_ZBoiler_EnergyDemandSh_0".to_string(),
        ]
    );
    let derived = district.consumption_uncontrolled_inputs.as_ref().expect("an accepted wiring");
    assert_eq!(
        derived.inputs,
        [
            NamedInput::at(3, true),
            NamedInput::at(5, true),
            NamedInput::at(4, true),
            NamedInput::at(2, false),
            NamedInput::at(1, true),
            NamedInput::at(0, true),
        ]
    );
}

/// Every refusal of a configuration is raised at construction with Python's `ValueError` and, for the check the
/// component itself makes, Python's exact message.
#[test]
fn every_configuration_refusal_keeps_pythons_class_and_message() {
    for (wire, member) in [("Gas", "GAS"), ("ELECTRICITY", "ELECTRICITY"), ("Any", "ANY")] {
        let mut value = example_handover();
        value["config"]["fuel_loadtype"] = json!(wire);
        let parsed = Handover::parse(&value.to_string()).expect("a hand-over");
        let refusal = FuelMeterTwin::from_handover(&parsed).expect_err("an unmetered carrier");
        assert_eq!(refusal.class_name, "ValueError", "{wire}");
        assert_eq!(refusal.python_message(), format!("ValueError: {}", python_invalid_fuel("FuelMeter", member)));
    }
    let mut named = district_handover();
    named["config"]["fuel_loadtype"] = json!("WarmWater");
    let parsed = Handover::parse(&named.to_string()).expect("a hand-over");
    let refusal = FuelMeterTwin::from_handover(&parsed).expect_err("a heat domain is not a fuel");
    assert_eq!(
        refusal.python_message(),
        format!("ValueError: {}", python_invalid_fuel("BUI1_FuelMeter", "WARM_WATER"))
    );

    /// One edit of the whole component's interface that its constructor must refuse.
    struct RefusedInterface {
        /// The case's name, in an assertion.
        name: &'static str,
        /// The edit of the example hand-over.
        edit: fn(&mut Value),
    }
    let cases = [
        RefusedInterface {
            name: "a carrier that names no enum member",
            edit: |value| value["config"]["fuel_loadtype"] = json!("Coal"),
        },
        RefusedInterface {
            name: "a missing carrier",
            edit: |value| {
                let _ = value["config"].as_object_mut().expect("config").remove("fuel_loadtype");
            },
        },
        RefusedInterface {
            name: "a heating value that is not a number",
            edit: |value| value["config"]["heating_value_of_fuel_in_kwh_per_liter"] = json!("9.8"),
        },
        RefusedInterface {
            name: "a missing density",
            edit: |value| {
                let _ = value["config"].as_object_mut().expect("config").remove("fuel_density_in_kg_per_m3");
            },
        },
        RefusedInterface {
            name: "a missing identity",
            edit: |value| {
                let _ = value["config"].as_object_mut().expect("config").remove("component_id");
            },
        },
        RefusedInterface {
            name: "a mistyped identity name",
            edit: |value| value["config"]["component_id"]["name"] = json!(7),
        },
        RefusedInterface {
            name: "a mistyped building label",
            edit: |value| value["config"]["component_id"]["building"] = json!(7),
        },
        RefusedInterface {
            name: "no simulation parameters",
            edit: |value| {
                let _ = value.as_object_mut().expect("hand-over").remove("simulation_parameters");
            },
        },
        RefusedInterface {
            name: "no ports as wired",
            edit: |value| {
                let _ = value.as_object_mut().expect("hand-over").remove("dynamic_inputs");
            },
        },
        RefusedInterface {
            name: "an output the class declares is missing",
            edit: |value| value["output_names"] = json!(["HeatConsumption"]),
        },
    ];
    for case in cases {
        let mut value = example_handover();
        (case.edit)(&mut value);
        let parsed = Handover::parse(&value.to_string()).expect("a readable hand-over");
        let refusal = FuelMeterTwin::from_handover(&parsed).expect_err("a refused interface");
        assert_eq!(refusal.class_name, "ValueError", "{}", case.name);
    }
}

/// A wiring refusal is held by the constructor and raised at the step; an undeclared channel keeps Python's class and
/// message, and a grown port the hand-over does not name keeps its own `ValueError`.
#[test]
fn every_wiring_refusal_is_raised_at_the_step() {
    let parsed = Handover::parse(&example_handover().to_string()).expect("a hand-over");
    let ports = parsed.dynamic_ports().expect("dynamic ports");
    let wired = wired_inputs(&parsed, ports).expect("wired inputs");
    let undeclared = get_channel_inputs(&wired, "unknown").expect_err("an undeclared channel");
    assert_eq!(undeclared.class_name, "ChannelDeclarationError");
    assert_eq!(
        undeclared.message,
        "hisim.components.fuel_meter.FuelMeter declares no dynamic-connection channel 'unknown'; its channels are \
         ['consumption_uncontrolled']."
    );

    let mut value = example_handover();
    value["dynamic_inputs"][0]["field_name"] = json!("NotAmongInputs");
    let (mut meter, parsed) = twin(&value);
    assert!(meter.consumption_uncontrolled_inputs.is_err(), "the refusal is held, not raised at construction");
    for timestep in [0, 1, 2] {
        let mut outputs = Outputs::new(parsed.output_names.len());
        let inputs = vec![0.0; parsed.input_names.len()];
        meter.save_state();
        meter.restore_state();
        let refusal = meter
            .simulate(Step { timestep, force_convergence: false }, &inputs, &mut outputs)
            .expect_err("refuses every step");
        assert_eq!(refusal.class_name, "ValueError");
        assert_eq!(
            refusal.message,
            "The hand-over of FuelMeter grows the dynamic input NotAmongInputs but does not name it among its inputs."
        );
        assert!(outputs.values().iter().all(Option::is_none));
    }

    let mut too_few_sources = example_handover();
    too_few_sources["input_sources"] = json!([]);
    let parse_refusal = Handover::parse(&too_few_sources.to_string()).expect_err("too few sources");
    assert_eq!(parse_refusal.class_name, "ValueError");
}

/// Python 3.11's `sum` starts from the integer 0 and adds left to right: `1.0` disappears between `1e16` and
/// `-1e16`, a lone `-0.0` becomes `+0.0`, and an empty channel gives 0.
#[test]
fn python_sum_is_plain_left_to_right_addition() {
    let ports = [NamedInput::at(0, true), NamedInput::at(1, true), NamedInput::at(2, true)];
    let values = [1e16, 1.0, -1e16];
    assert_eq!(python_sum(&ports, &values), 0.0);
    assert_eq!(python_sum(&[], &[]), 0.0);
    assert_eq!(python_sum(&ports[..1], &[-0.0]).to_bits(), 0.0_f64.to_bits());
    assert!(python_sum(&ports[..2], &[f64::INFINITY, f64::NEG_INFINITY]).is_nan());
    assert!(python_sum(&ports[..1], &[f64::NAN]).is_nan());
}

/// Every step writes the channel's sum and the cumulative total in Python's order, over a sequence with an
/// unconnected and a foreign feed. The values below are Python's own outputs for this hand-over.
#[test]
fn the_step_writes_the_step_and_cumulative_totals_as_python_does() {
    let (mut meter, parsed) = twin(&district_handover());
    let steps = [
        [100.0, 0.5, -1e16, 2.5, 1e16, -3.0, 1e9],
        [0.0, 0.0, 777.0, 0.0, 0.0, 0.0, 555.0],
        [1.0, 2.0, 0.0, 3.0, 4.0, 5.0, 0.0],
    ];
    let expected =
        [(1.00000000000001e16_f64, 1.00000000000001e16_f64), (0.0, 1.00000000000001e16), (15.0, 1.0000000000000116e16)];
    for (timestep, (values, (step_total, cumulative))) in steps.iter().zip(expected).enumerate() {
        meter.save_state();
        let mut outputs = Outputs::new(parsed.output_names.len());
        for _ in 0..3 {
            meter.restore_state();
            meter
                .simulate(Step { timestep: timestep as i64, force_convergence: timestep == 1 }, values, &mut outputs)
                .expect("a pass");
        }
        assert_eq!(output(&parsed, &outputs, "HeatConsumption").expect("published").to_bits(), step_total.to_bits());
        assert_eq!(
            output(&parsed, &outputs, "CumulativeConsumption").expect("published").to_bits(),
            cumulative.to_bits()
        );
        assert!(outputs.values().iter().all(Option::is_some));
    }
    assert_eq!(meter.state.current.cumulative_consumption_in_watt_hour.to_bits(), expected[2].1.to_bits());

    let state = meter.get_state();
    assert_eq!(state.len(), 2);
    assert_eq!(state[0].0, "state.cumulative_consumption_in_watt_hour");
    assert_eq!(state[0].1, StateValue::Float(expected[2].1));
    assert_eq!(state[1].0, "previous_state.cumulative_consumption_in_watt_hour");
    assert_eq!(state[1].1, StateValue::Float(1.00000000000001e16));
    meter.set_state("state.cumulative_consumption_in_watt_hour", &StateValue::Float(7.5)).expect("fits");
    assert_eq!(meter.state.current.cumulative_consumption_in_watt_hour, 7.5);
    assert!(meter.set_state("previous_state.cumulative_consumption_in_watt_hour", &StateValue::Int(2)).is_ok());
    assert_eq!(meter.state.saved.cumulative_consumption_in_watt_hour, 2.0);
    assert!(meter.set_state("state.no_such_field", &StateValue::Int(2)).is_ok());
    assert!(meter.set_state("state.cumulative_consumption_in_watt_hour", &StateValue::Bool(true)).is_err());
}

/// A feed of another channel and a feed left without a source contribute nothing, whatever their values.
#[test]
fn an_unconnected_and_a_foreign_input_are_not_read() {
    let (mut meter, parsed) = twin(&district_handover());
    let outputs =
        call(&mut meter, &parsed, &[f64::NAN, f64::NAN, 777.0, f64::NAN, f64::NAN, f64::NAN, 555.0]).expect("a step");
    // All four connected channel feeds read NaN (the unconnected one reads 0.0), so the sum stays NaN; only the
    // foreign PV feed and the unconnected input carry plain numbers, neither of which the channel reads.
    assert!(output(&parsed, &outputs, "HeatConsumption").expect("published").is_nan());
    let (mut fresh, _) = twin(&district_handover());
    let only_others = call(&mut fresh, &parsed, &[0.0, 0.0, 777.0, 0.0, 0.0, 0.0, 555.0]).expect("a step");
    assert_eq!(output(&parsed, &only_others, "HeatConsumption"), Some(0.0));
    assert_eq!(output(&parsed, &only_others, "CumulativeConsumption").map(f64::to_bits), Some(0.0_f64.to_bits()));
}
