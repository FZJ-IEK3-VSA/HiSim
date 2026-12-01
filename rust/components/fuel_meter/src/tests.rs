//! Unit tests of the fuel meter's laws, not of its agreement with Python: the constructor copies the configuration and
//! the run's window, the channel's order follows weight / source / output, the step's two outputs are the channel's
//! plain left-to-right sum and the running total of those sums, the state is a memento of two floats, and every
//! refusal keeps Python's class and the part of its message a caller reads.
//!
//! Agreement with Python's bits is the harness's job (`tests/rust_twins/test_fuel_meter.py`): it steps the same
//! configurations, non-finite inputs, unconnected feeds and recorded traces against both implementations live. The
//! hand-overs below are built from the checked-in example; the district and refused wirings edit its configuration,
//! simulation parameters and ports with round values.

use hisim_component::{Component, Handover, Outputs, Refusal, StateValue, Step};
use serde_json::{json, Value};

use crate::dynamic_component::{get_channel_inputs, wired_inputs, CONSUMPTION_UNCONTROLLED_CHANNEL};
use crate::fuel_meter::{python_sum, FuelMeterTwin};
use crate::loadtypes::LoadTypes;
use crate::ports::NamedInput;

/// The recorded whole hand-over of a 900 s oil-heated household, in the task's example shape.
pub(crate) const EXAMPLE: &str = include_str!("handover_example.json");

/// The lower heating value of heating oil, in kWh/l: 35.358e9 J/m3 / (3.6e6 J/kWh * 1e3 l/m3) = 9.821666... .
///
/// An external physics constant Python's `PhysicsConfig` states, copied into the checked-in example's configuration;
/// it is not a value this component computes.
pub(crate) const OIL_KWH_PER_LITER: f64 = 9.821666666666667; // source: hisim/components/configuration.py, PhysicsConfig oil

/// The Python message `FuelMeter.__init__` raises for a carrier this meter does not measure.
///
/// Python 3.11 renders a `str, enum.Enum` member as `LoadTypes.<name>`, so both the configured and the four accepted
/// carriers carry that prefix. The wording is the `ValueError` Python's `FuelMeter.__init__` raises.
// source: hisim/components/fuel_meter.py, `FuelMeter.__init__`'s ValueError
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
/// Creation order and summation order disagree: the feeds carry weights 999, 999, 999, 1, 2, 2, 999 in that order,
/// so the law (weight, source component name, source output name) must rearrange them. Feed 2 has no source and is
/// marked unconnected; feed 6 is a PV output carrying another channel's tag.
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

/// The channel inputs of a hand-over, in the shared summation order, with their full names.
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

/// Catches a constructor that derives, defaults or drops a configuration field, ignores the run's window or starts
/// the cumulative total anywhere but zero: every field is a copy of the hand-over, in both state references.
#[test]
fn the_constructor_copies_the_handover_and_starts_at_zero() {
    let handover = example_handover();
    let (oil, parsed) = twin(&handover);
    let config = &handover["config"];
    assert_eq!(oil.config.component_id.name, config["component_id"]["name"].as_str().expect("a name"));
    assert_eq!(oil.config.component_id.building, None, "the example's building is null");
    assert_eq!(oil.config.component_id.unit, None, "the example's unit is null");
    assert_eq!(oil.config.fuel_loadtype, LoadTypes::Oil, "the example wires the value 'Oil'");
    // 35.358e9 J/m3 of oil / (3.6e6 J/kWh * 1e3 l/m3) is the stated physics constant, not a step result.
    assert_eq!(OIL_KWH_PER_LITER, 35.358e9 / (3.6e6 * 1e3));
    assert_eq!(oil.config.heating_value_of_fuel_in_kwh_per_liter, Some(OIL_KWH_PER_LITER));
    assert_eq!(
        oil.config.heating_value_of_fuel_in_kwh_per_liter,
        config["heating_value_of_fuel_in_kwh_per_liter"].as_f64()
    );
    assert_eq!(oil.config.fuel_density_in_kg_per_m3, config["fuel_density_in_kg_per_m3"].as_f64());
    assert_eq!(oil.my_simulation_parameters.year, handover["simulation_parameters"]["year"].as_i64().expect("a year"));
    // A week of 900 s steps: 4 steps per hour * 24 hours * 7 days = 672 steps.
    assert_eq!(oil.my_simulation_parameters.timesteps, 4 * 24 * 7);
    assert_eq!(
        oil.my_simulation_parameters.seconds_per_timestep,
        handover["simulation_parameters"]["seconds_per_timestep"].as_i64().expect("a step length")
    );
    assert_eq!(oil.seconds_per_timestep, oil.my_simulation_parameters.seconds_per_timestep);
    assert_eq!(oil.state.current.cumulative_consumption_in_watt_hour, 0.0);
    assert_eq!(oil.state.saved.cumulative_consumption_in_watt_hour, 0.0);
    // Both feeds have weight 999 and the same source, so the output name breaks the tie: 'Dhw' before 'Sh'.
    assert_eq!(
        channel_fullnames(&parsed),
        [
            "FuelMeter # EnergyDemandDhwFromConventionalOilBoiler".to_string(),
            "FuelMeter # EnergyDemandShFromConventionalOilBoiler".to_string(),
        ]
    );

    // Round constants and labels of a different build: a copy law holds for these as well, with no derivation.
    let mut edited = example_handover();
    edited["config"]["fuel_loadtype"] = json!("Pellets");
    edited["config"]["heating_value_of_fuel_in_kwh_per_liter"] = json!(5.0);
    edited["config"]["fuel_density_in_kg_per_m3"] = json!(650.0);
    edited["config"]["component_id"]["building"] = json!("BUI1");
    edited["config"]["component_id"]["unit"] = json!("W1");
    edited["seconds_per_timestep"] = json!(3600);
    edited["simulation_parameters"]["seconds_per_timestep"] = json!(3600);
    edited["simulation_parameters"]["timesteps"] = json!(24);
    let (pellets, _) = twin(&edited);
    assert_eq!(pellets.config.fuel_loadtype, LoadTypes::Pellets);
    assert_eq!(pellets.config.heating_value_of_fuel_in_kwh_per_liter, Some(5.0));
    assert_eq!(pellets.config.fuel_density_in_kg_per_m3, Some(650.0));
    assert_eq!(pellets.config.component_id.building.as_deref(), Some("BUI1"));
    assert_eq!(pellets.config.component_id.unit.as_deref(), Some("W1"));
    assert_eq!(pellets.seconds_per_timestep, 3600);
    assert_eq!(pellets.my_simulation_parameters.timesteps, 24);
    assert_eq!(pellets.state.current.cumulative_consumption_in_watt_hour, 0.0);
    assert_eq!(pellets.state.saved.cumulative_consumption_in_watt_hour, 0.0);
}

/// Catches a district-heating meter that turns the two absent fuel constants into stand-in numbers, or that reads a
/// step length other than the run's: `null` is Python's `None` because district heat burns nothing.
#[test]
fn a_district_heated_meter_has_neither_fuel_constant() {
    let (district, _) = twin(&district_handover());
    assert_eq!(district.config.component_id.name, "FuelMeter");
    assert_eq!(district.config.component_id.building.as_deref(), Some("BUI1"));
    assert_eq!(district.config.fuel_loadtype, LoadTypes::DistrictHeating);
    assert_eq!(district.config.heating_value_of_fuel_in_kwh_per_liter, None);
    assert_eq!(district.config.fuel_density_in_kg_per_m3, None);
    assert_eq!(district.my_simulation_parameters.year, 2021);
    // A week of 60 s steps: 60 steps per hour * 24 hours * 7 days = 10080 steps.
    assert_eq!(district.my_simulation_parameters.timesteps, 60 * 24 * 7);
    assert_eq!(district.seconds_per_timestep, 60);
    assert_eq!(district.state.current.cumulative_consumption_in_watt_hour, 0.0);
    assert_eq!(district.state.saved.cumulative_consumption_in_watt_hour, 0.0);
}

/// Catches a channel that keeps the wiring's creation order, ranks source names before weights, drops an unconnected
/// feed or reads a feed of another channel: the shared law is (weight, source name, output name).
#[test]
fn the_channel_follows_the_shared_summation_order() {
    let (district, parsed) = twin(&district_handover());
    // MBoiler (weight 1) first; BBoiler.Dhw and CBoiler.Dhw (weight 2, by source name); then the weight-999
    // feeds ABoiler.Dhw, ABoiler.Sh (by output name) and ZBoiler.Sh. The PV feed is grown but has another tag.
    assert_eq!(
        channel_fullnames(&parsed),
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
    assert_eq!(derived.inputs[3], NamedInput::at(2, false), "the unconnected feed stays, reading 0.0");
    assert_eq!(derived.inputs.len(), 6, "six heat-consumption feeds, not the PV feed at position 6");
}

/// Catches a refusal that loses Python's `ValueError` or any part of the message a caller reads when the configured
/// carrier is not one of the four fuels, and a configuration or interface field that is silently defaulted.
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
        /// The part of Python's message that names the field a caller has to fix.
        message_part: &'static str,
    }
    let cases = [
        RefusedInterface {
            name: "a carrier that names no enum member",
            edit: |value| value["config"]["fuel_loadtype"] = json!("Coal"),
            message_part: "fuel_loadtype",
        },
        RefusedInterface {
            name: "a missing carrier",
            edit: |value| {
                let _ = value["config"].as_object_mut().expect("config").remove("fuel_loadtype");
            },
            message_part: "fuel_loadtype",
        },
        RefusedInterface {
            name: "a heating value that is not a number",
            edit: |value| value["config"]["heating_value_of_fuel_in_kwh_per_liter"] = json!("9.8"),
            message_part: "heating_value_of_fuel_in_kwh_per_liter",
        },
        RefusedInterface {
            name: "a missing density",
            edit: |value| {
                let _ = value["config"].as_object_mut().expect("config").remove("fuel_density_in_kg_per_m3");
            },
            message_part: "fuel_density_in_kg_per_m3",
        },
        RefusedInterface {
            name: "a missing identity",
            edit: |value| {
                let _ = value["config"].as_object_mut().expect("config").remove("component_id");
            },
            message_part: "component_id",
        },
        RefusedInterface {
            name: "a mistyped identity name",
            edit: |value| value["config"]["component_id"]["name"] = json!(7),
            message_part: "name",
        },
        RefusedInterface {
            name: "a mistyped building label",
            edit: |value| value["config"]["component_id"]["building"] = json!(7),
            message_part: "component_id.building",
        },
        RefusedInterface {
            name: "no simulation parameters",
            edit: |value| {
                let _ = value.as_object_mut().expect("hand-over").remove("simulation_parameters");
            },
            message_part: "simulation_parameters",
        },
        RefusedInterface {
            name: "no ports as wired",
            edit: |value| {
                let _ = value.as_object_mut().expect("hand-over").remove("dynamic_inputs");
            },
            message_part: "dynamic_inputs",
        },
        RefusedInterface {
            name: "an output the class declares is missing",
            edit: |value| value["output_names"] = json!(["HeatConsumption"]),
            message_part: "CumulativeConsumption",
        },
    ];
    for case in cases {
        let mut value = example_handover();
        (case.edit)(&mut value);
        let parsed = Handover::parse(&value.to_string()).expect("a readable hand-over");
        let refusal = FuelMeterTwin::from_handover(&parsed).expect_err("a refused interface");
        assert_eq!(refusal.class_name, "ValueError", "{}", case.name);
        assert!(refusal.message.contains(case.message_part), "{}: {}", case.name, refusal.message);
    }
}

/// Catches a wiring refusal raised at construction (Python raises it at the step), a step that publishes outputs
/// despite a refused wiring, or a refusal that loses Python's class, message or the name of the grown port.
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
    assert!(parse_refusal.message.contains("sources of"), "{}", parse_refusal.message);
}

/// Catches a compensated sum (`math.fsum`, Python 3.12's `sum`), one that reorders its feeds or flushes a subnormal,
/// or one that loses an infinity or a NaN: Python 3.11's `sum` starts at the integer 0 and adds left to right.
#[test]
fn python_sum_is_plain_left_to_right_addition() {
    let ports = [NamedInput::at(0, true), NamedInput::at(1, true), NamedInput::at(2, true)];
    // (0 + 1e16) + 1.0 is 1e16 again: 1.0 is half an ulp there. Then -1e16 leaves 0.0.
    assert_eq!(python_sum(&ports, &[1e16, 1.0, -1e16]), 0.0);
    // The same three feeds in another order give 1.0, so the bits name the order the channel passes them in.
    assert_eq!(python_sum(&ports, &[1e16, -1e16, 1.0]), 1.0);
    assert_eq!(python_sum(&[], &[]), 0.0);
    // Python's integer start makes a lone -0.0 positive; an unconnected feed reads 0.0, too.
    assert_eq!(python_sum(&ports[..1], &[-0.0]).to_bits(), 0.0_f64.to_bits());
    assert_eq!(python_sum(&[NamedInput::at(0, false)], &[-0.0]).to_bits(), 0.0_f64.to_bits());
    // inf passes through, inf + -inf is NaN, and a NaN poisons the total: Python's sum has no special branch.
    assert_eq!(python_sum(&ports[..1], &[f64::INFINITY]), f64::INFINITY);
    assert!(python_sum(&ports[..2], &[f64::INFINITY, f64::NEG_INFINITY]).is_nan());
    assert!(python_sum(&ports[..1], &[f64::NAN]).is_nan());
    // A subnormal is not flushed to zero: 0 + x = x and x + x = 2x exactly, in subnormals too.
    let least_subnormal = f64::from_bits(1);
    assert_eq!(python_sum(&ports[..1], &[least_subnormal]).to_bits(), 1);
    assert_eq!(python_sum(&ports[..2], &[least_subnormal, least_subnormal]).to_bits(), 2);
}

/// Catches a step that sums a feed of another channel or an unconnected feed, leaves an output unset, double-counts a
/// repeated or forced pass, or publishes a cumulative total that is not the sum of its steps.
#[test]
fn the_step_publishes_the_channel_sum_and_the_running_total() {
    let (mut meter, parsed) = twin(&district_handover());
    // The channel reads positions 3, 5, 4, 2, 1, 0 in that order; position 2 is unconnected (so reads 0.0 Wh)
    // and position 6 is a PV feed of another channel, so neither contributes the value it carries.
    // Step 1: 30 + 50 + 40 + 0 + 20 + 10 = 150 Wh, with 777 Wh and 1e9 Wh on those two feeds.
    // Step 2: zero demand gives zero consumption, so the total stays 150 Wh. Step 3: 3 + 5 + 4 + 0 + 2 + 1 = 15 Wh.
    let steps = [
        [10.0, 20.0, 777.0, 30.0, 40.0, 50.0, 1e9],
        [0.0, 0.0, 777.0, 0.0, 0.0, 0.0, 1e9],
        [1.0, 2.0, 0.0, 3.0, 4.0, 5.0, 0.0],
    ];
    let step_totals = [150.0, 0.0, 15.0];
    let cumulative_totals = [150.0, 150.0, 165.0]; // 150 + 0 + 15 = 165 Wh.
    for (timestep, ((values, step_total), cumulative)) in
        steps.iter().zip(step_totals).zip(cumulative_totals).enumerate()
    {
        meter.save_state();
        // Three passes of each timestep, forced and unforced: restoring before each pass must not add a step twice.
        for _ in 0..3 {
            for force_convergence in [false, true] {
                meter.restore_state();
                let mut outputs = Outputs::new(parsed.output_names.len());
                meter
                    .simulate(Step { timestep: timestep as i64, force_convergence }, values, &mut outputs)
                    .expect("a pass");
                assert_eq!(output(&parsed, &outputs, "HeatConsumption"), Some(step_total));
                assert_eq!(output(&parsed, &outputs, "CumulativeConsumption"), Some(cumulative));
                assert!(outputs.values().iter().all(Option::is_some));
            }
        }
        assert_eq!(meter.state.current.cumulative_consumption_in_watt_hour, cumulative);
    }
}

/// Catches a sum that reorders its feeds, a compensated sum, or a cumulative total built with `math.fsum` instead of
/// one plain `+` per step: a case where the two orders give different bits, built from round numbers.
#[test]
fn the_sums_follow_pythons_left_to_right_order() {
    let (mut meter, parsed) = twin(&district_handover());
    // Channel order is MBoiler(3), BBoiler(5), CBoiler(4), ABoiler.Dhw(2, 0.0), ABoiler.Sh(1), ZBoiler(0).
    let values = [0.0, 0.0, 0.0, 1e16, -1e16, 1.0, 0.0];
    // 0 + 1e16 + 1.0 = 1e16 (1.0 is half an ulp there), then -1e16 gives 0.0.
    let outputs = call(&mut meter, &parsed, &values).expect("a step");
    assert_eq!(output(&parsed, &outputs, "HeatConsumption"), Some(0.0));
    assert_eq!(output(&parsed, &outputs, "CumulativeConsumption"), Some(0.0));
    // The very same feeds in creation order give 0 + 1e16 - 1e16 + 1.0 = 1.0; a compensated sum would too.
    let creation_order = [
        NamedInput::at(0, true),
        NamedInput::at(1, true),
        NamedInput::at(2, false),
        NamedInput::at(3, true),
        NamedInput::at(4, true),
        NamedInput::at(5, true),
    ];
    assert_eq!(python_sum(&creation_order, &values), 1.0);

    // The cumulative total is one plain addition per step, not a compensated sum over the run: 1.0 Wh is below the
    // ulp of 1e16 Wh, so three 1.0 Wh steps leave the 1e16 Wh total unchanged (fsum would keep all three).
    let (mut meter, parsed) = twin(&district_handover());
    for path in ["state.cumulative_consumption_in_watt_hour", "previous_state.cumulative_consumption_in_watt_hour"] {
        meter.set_state(path, &StateValue::Float(1e16)).expect("a float field");
    }
    for _ in 0..3 {
        let outputs = call(&mut meter, &parsed, &[0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0]).expect("a step");
        assert_eq!(output(&parsed, &outputs, "HeatConsumption"), Some(1.0));
        assert_eq!(output(&parsed, &outputs, "CumulativeConsumption"), Some(1e16));
    }
    assert_eq!(meter.state.current.cumulative_consumption_in_watt_hour, 1e16);
}

/// Catches a state that is not the memento of two float fields, a repeated pass that double-counts a step, or a
/// snapshot that accepts a boolean for Python's float field: `save_state` / `restore_state` copy the total.
#[test]
fn the_state_is_a_memento_of_two_floats() {
    let (mut meter, parsed) = twin(&district_handover());
    let first_step = [10.0, 20.0, 0.0, 30.0, 40.0, 50.0, 0.0]; // 150 Wh
    let second_step = [1.0, 2.0, 0.0, 3.0, 4.0, 5.0, 0.0]; // 15 Wh
    meter.save_state();
    call(&mut meter, &parsed, &first_step).expect("a step");
    meter.save_state(); // the memento now holds 150 Wh
    call(&mut meter, &parsed, &second_step).expect("a step"); // current = 150 + 15 = 165 Wh

    let state = meter.get_state();
    assert_eq!(state.len(), 2);
    assert_eq!(state[0].0, "state.cumulative_consumption_in_watt_hour");
    assert_eq!(state[0].1, StateValue::Float(165.0));
    assert_eq!(state[1].0, "previous_state.cumulative_consumption_in_watt_hour");
    assert_eq!(state[1].1, StateValue::Float(150.0));

    meter.restore_state();
    assert_eq!(meter.state.current.cumulative_consumption_in_watt_hour, 150.0);
    let repeated = call(&mut meter, &parsed, &second_step).expect("a repeated pass");
    assert_eq!(output(&parsed, &repeated, "CumulativeConsumption"), Some(165.0), "no double counting");

    meter.set_state("state.cumulative_consumption_in_watt_hour", &StateValue::Float(7.5)).expect("fits");
    assert_eq!(meter.state.current.cumulative_consumption_in_watt_hour, 7.5);
    // Python's __init__ puts the int 0 into this float field, so an int snapshot value is accepted as 2.0.
    meter.set_state("previous_state.cumulative_consumption_in_watt_hour", &StateValue::Int(2)).expect("an int fits");
    assert_eq!(meter.state.saved.cumulative_consumption_in_watt_hour, 2.0);
    meter.set_state("state.no_such_field", &StateValue::Int(2)).expect("an unknown path is ignored");
    let refusal = meter
        .set_state("state.cumulative_consumption_in_watt_hour", &StateValue::Bool(true))
        .expect_err("a bool is not a float");
    assert_eq!(refusal.class_name, "ValueError");
    assert!(refusal.message.contains("state.cumulative_consumption_in_watt_hour"), "{}", refusal.message);
    assert!(refusal.message.contains("Float"), "{}", refusal.message);
}

/// Catches a channel that reads a foreign or an unconnected feed: a NaN or an infinity there must not reach either
/// output, while the same non-finite value on a connected channel feed takes Python's IEEE branch and propagates.
#[test]
fn an_unconnected_and_a_foreign_input_are_not_read() {
    let (mut meter, parsed) = twin(&district_handover());
    // Only the unconnected feed 2 and the PV feed 6 are non-finite; neither is read, so the sum stays +0.0.
    let outputs = call(&mut meter, &parsed, &[0.0, 0.0, f64::NAN, 0.0, 0.0, 0.0, f64::INFINITY]).expect("a step");
    assert_eq!(output(&parsed, &outputs, "HeatConsumption"), Some(0.0));
    assert_eq!(output(&parsed, &outputs, "CumulativeConsumption").map(f64::to_bits), Some(0.0_f64.to_bits()));
    assert!(outputs.values().iter().all(Option::is_some));

    // A connected feed of +inf passes through both totals; a NaN there poisons both.
    let (mut infinite, _) = twin(&district_handover());
    let outputs = call(&mut infinite, &parsed, &[f64::INFINITY, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]).expect("a step");
    assert_eq!(output(&parsed, &outputs, "HeatConsumption"), Some(f64::INFINITY));
    assert_eq!(output(&parsed, &outputs, "CumulativeConsumption"), Some(f64::INFINITY));
    let (mut poisoned, _) = twin(&district_handover());
    let outputs = call(&mut poisoned, &parsed, &[f64::NAN, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]).expect("a step");
    assert!(output(&parsed, &outputs, "HeatConsumption").expect("published").is_nan());
    assert!(output(&parsed, &outputs, "CumulativeConsumption").expect("published").is_nan());
}
