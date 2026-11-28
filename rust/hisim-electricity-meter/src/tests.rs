//! Unit tests of the details the component harness cannot name: the two differences' rounding, the sign of zero in
//! `fsum` and in Python's `sum`, the refusals' classes and messages, the district outputs and the state's memento.

use hisim_twin::numbers::fsum;
use hisim_twin::{Handover, Outputs, Refusal, StateValue, Step, Twin};
use serde_json::{json, Value};

use crate::electricity_meter::{
    building_total_in_watt, channel_total_in_watt, grid_exchange_in_watt_hour, GridExchangeInWattHour,
};
use crate::ports::NamedInput;
use crate::ElectricityMeterTwin;

/// A hand-over of a household with PV and a battery, named as `hisim.rust_engine.twins.meter_extra` writes it.
pub(crate) fn base_handover() -> Value {
    json!({
        "twin": "electricity_meter",
        "class": "hisim.components.electricity_meter.ElectricityMeter",
        "component_name": "ElectricityMeter",
        "config_class": "hisim.components.electricity_meter.ElectricityMeterConfig",
        "config": {"component_id": {"name": "ElectricityMeter", "building": null, "unit": null}},
        "seconds_per_timestep": 900,
        "input_names": ["BatteryCharging", "BatteryDischarging", "PVInput", "ResidentsInput"],
        "connected_inputs": [true, true, true, true],
        "output_names": [
            "ElectricityToGridInWatt",
            "ElectricityFromGridInWatt",
            "ElectricityProductionInWatt",
            "ElectricityConsumptionInWatt",
            "ElectricityAvailable",
            "ElectricityToAndFromGrid",
            "ElectricityToGrid",
            "ElectricityFromGrid",
            "ElectricityConsumption",
            "ElectricityProduction",
            "CumulativeConsumption",
            "CumulativeProduction"
        ],
        "attributes": {
            "seconds_per_timestep": 900,
            "state.cumulative_production_in_watt_hour": 0,
            "state.cumulative_consumption_in_watt_hour": 0,
            "previous_state.cumulative_production_in_watt_hour": 0,
            "previous_state.cumulative_consumption_in_watt_hour": 0
        },
        "state_paths": [],
        "state_types": {
            "state.cumulative_production_in_watt_hour": "float",
            "state.cumulative_consumption_in_watt_hour": "float",
            "previous_state.cumulative_production_in_watt_hour": "float",
            "previous_state.cumulative_consumption_in_watt_hour": "float"
        },
        "wiring_refusal": null,
        "production_readings": [
            {"input": "BatteryDischarging", "factor": -1.0},
            {"input": "PVInput", "factor": 1.0}
        ],
        "consumption_readings": [
            {"input": "BatteryCharging", "factor": 1.0},
            {"input": "ResidentsInput", "factor": 1.0}
        ],
        "production_inputs_building": [],
        "consumption_inputs_building": [],
        "is_district": false
    })
}

/// A twin and the hand-over it was built from.
fn twin(handover: &Value) -> (ElectricityMeterTwin, Handover) {
    let parsed = Handover::parse(&handover.to_string()).expect("a hand-over");
    let twin = ElectricityMeterTwin::from_handover(&parsed).expect("a twin");
    (twin, parsed)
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

/// A battery that is not discharging reads -0.0 with its -1 factor; `fsum` must publish +0.0, not -0.0.
#[test]
fn fsum_turns_a_negated_zero_into_positive_zero() {
    let handover = base_handover();
    let (mut meter, parsed) = twin(&handover);
    let outputs = call(&mut meter, &parsed, &[("BatteryDischarging", -0.0)]).expect("a step");
    let production = output(&parsed, &outputs, "ElectricityProductionInWatt").expect("published");
    assert_eq!(production.to_bits(), 0.0_f64.to_bits());
    assert_eq!(output(&parsed, &outputs, "ElectricityToGridInWatt"), Some(0.0));
    assert_eq!(output(&parsed, &outputs, "ElectricityFromGridInWatt"), Some(0.0));
    assert!(outputs.values().iter().all(Option::is_some));
}

/// `math.fsum` refuses `inf + -inf` with a ValueError and an overflow of finite summands with an OverflowError.
#[test]
fn fsum_refusals_keep_their_python_classes() {
    let handover = base_handover();
    let (_, parsed) = twin(&handover);
    let readings = crate::ports::readings(&parsed, &parsed.extra, "production_readings").expect("readings");
    // The -1 factor of the battery's discharging power turns -inf into +inf, against PV's -inf.
    let infinities = inputs(&parsed, &[("BatteryDischarging", f64::NEG_INFINITY), ("PVInput", f64::NEG_INFINITY)]);
    assert_eq!(channel_total_in_watt(&readings, &infinities).expect_err("inf - inf").class_name, "ValueError");
    let overflow = inputs(&parsed, &[("BatteryDischarging", -1.7e308), ("PVInput", 1.7e308)]);
    assert_eq!(channel_total_in_watt(&readings, &overflow).expect_err("overflow").class_name, "OverflowError");
    let nan = inputs(&parsed, &[("PVInput", f64::NAN)]);
    assert!(channel_total_in_watt(&readings, &nan).expect("a NaN passes").is_nan());
}

/// Python's `sum` starts from the int 0 and adds left to right, so a lone -0.0 gives +0.0 and 1.0 disappears
/// between 1e16 and -1e16, where `fsum` would keep it.
#[test]
fn the_district_sum_is_python_sum_not_fsum() {
    let handover = base_handover();
    let (_, parsed) = twin(&handover);
    let ports: Vec<NamedInput> =
        parsed.input_names.iter().take(3).map(|name| NamedInput::bind(&parsed, name).expect("binds")).collect();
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
    let mut handover = base_handover();
    handover["attributes"]["seconds_per_timestep"] = json!(60);
    let (mut meter, parsed) = twin(&handover);
    let production = 4954.350870919409_f64;
    let consumption = 4494.910647887381_f64;
    let outputs =
        call(&mut meter, &parsed, &[("PVInput", production), ("ResidentsInput", consumption)]).expect("a step");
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
    let handover = base_handover();
    let (mut meter, parsed) = twin(&handover);
    let outputs = call(&mut meter, &parsed, &[("PVInput", f64::NAN)]).expect("a step");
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
    let mut handover = base_handover();
    handover["config"]["component_id"]["building"] = json!("District");
    handover["is_district"] = json!(true);
    handover["output_names"] = json!([
        "ElectricityToGridInWatt",
        "ElectricityFromGridInWatt",
        "ElectricityProductionInWatt",
        "SurplusUnusedFromBuildingEMSOutput",
        "ElectricityConsumptionOfBuildingsInWatt",
        "ElectricityConsumptionInWatt",
        "ElectricityAvailable",
        "ElectricityToAndFromGrid",
        "ElectricityToGrid",
        "ElectricityFromGrid",
        "ElectricityConsumption",
        "ElectricityProduction",
        "CumulativeConsumption",
        "CumulativeProduction"
    ]);
    handover["production_inputs_building"] = json!(["BatteryDischarging", "PVInput"]);
    handover["consumption_inputs_building"] = json!(["ResidentsInput"]);
    let (mut meter, parsed) = twin(&handover);
    let outputs =
        call(&mut meter, &parsed, &[("BatteryDischarging", -1500.0), ("PVInput", 2000.0), ("ResidentsInput", 350.0)])
            .expect("a step");
    // The building sum reads the feeds raw: a negated port keeps its negative sign.
    assert_eq!(output(&parsed, &outputs, "SurplusUnusedFromBuildingEMSOutput"), Some(500.0));
    assert_eq!(output(&parsed, &outputs, "ElectricityConsumptionOfBuildingsInWatt"), Some(350.0));
    // The channel's factor still turns the discharging power into a positive production.
    assert_eq!(output(&parsed, &outputs, "ElectricityProductionInWatt"), Some(3500.0));
    assert!(outputs.values().iter().all(Option::is_some));
}

/// A hand-over whose district flag contradicts its building name must fail at construction.
#[test]
fn the_district_flag_is_checked_against_the_building() {
    let mut handover = base_handover();
    handover["is_district"] = json!(true);
    let parsed = Handover::parse(&handover.to_string()).expect("a hand-over");
    assert!(ElectricityMeterTwin::from_handover(&parsed).is_err());
}

/// A refused wiring builds a twin that refuses every call with the recorded class and message, and sets no output.
#[test]
fn a_refused_wiring_refuses_every_call_with_its_python_message() {
    let mut handover = base_handover();
    let text =
        "ValueError: The electricity meter 'ElectricityMeter' reads Battery.LossInWatt, a electricity loss port.";
    handover["wiring_refusal"] = json!(text);
    let (mut meter, parsed) = twin(&handover);
    for timestep in [0, 1, 2] {
        let mut outputs = Outputs::new(parsed.output_names.len());
        let inputs = vec![0.0; parsed.input_names.len()];
        meter.save_state();
        meter.restore_state();
        let refusal =
            meter.simulate(Step { timestep, force_convergence: false }, &inputs, &mut outputs).expect_err("refuses");
        assert_eq!(refusal.class_name, "ValueError");
        assert_eq!(refusal.python_message(), text);
        assert!(outputs.values().iter().all(Option::is_none));
    }
}

/// Only the pass that ends a step counts: every pass starts from the state saved at the step's start.
#[test]
fn repeated_passes_do_not_stack_their_cumulative_totals() {
    let handover = base_handover();
    let (mut meter, parsed) = twin(&handover);
    let step_energy = 1000.0 * 900.0 / 3600.0;
    let mut outputs = Outputs::new(parsed.output_names.len());
    let step = Step { timestep: 0, force_convergence: false };
    meter.save_state();
    for _ in 0..3 {
        meter.restore_state();
        meter.simulate(step, &inputs(&parsed, &[("PVInput", 1000.0)]), &mut outputs).expect("a pass");
    }
    assert_eq!(output(&parsed, &outputs, "CumulativeProduction"), Some(step_energy));
    meter.save_state();
    meter.restore_state();
    meter
        .simulate(Step { timestep: 1, force_convergence: true }, &inputs(&parsed, &[("PVInput", 1000.0)]), &mut outputs)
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
