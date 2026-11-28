//! Unit tests of the details the component harness cannot name: the refusal messages, the state paths and kinds,
//! the held decision of a forced pass, Python's left-to-right sum and the ties and NaNs of `min`/`max`.

use hisim_twin::{Handover, Outputs, Refusal, StateValue, Step, Twin};
use serde_json::{json, Value};

use crate::controller_l2_energy_management_system::{
    battery_charging_share_in_watt, pv_mode_power_target_in_watt, raises_set_temperatures, runs_pv_mode,
    BatteryChargingShare, PowerTarget, PvMode, RaiseSetTemperatures,
};
use crate::EmsTwin;

/// A hand-over of a heat-pump household with a battery, named as `hisim.rust_engine.twins.ems_extra` writes it.
fn base_handover() -> Value {
    let input_names = json!([
        "ElectricityToElectrolyzerUnused",
        "ElectricityToBuildingFromDistrict",
        "ResidentsInput",
        "HeatPumpShInput",
        "HeatPumpDhwInput",
        "BatteryInput",
        "PVInput",
        "MaximumChargingPower",
        "MinimumChargingPower",
        "FullLoad",
        "MinimumLoad",
        "OwnNeed",
        "OwnCharge",
    ]);
    let connected = Value::Array(vec![Value::Bool(true); input_names.as_array().expect("an array").len()]);
    json!({
        "twin": "ems",
        "class": "hisim.components.controller_l2_energy_management_system.L2GenericEnergyManagementSystem",
        "component_name": "EMS",
        "config_class": "hisim.components.controller_l2_energy_management_system.EMSConfig",
        "config": {"strategy": "optimize_own_consumption"},
        "seconds_per_timestep": 900,
        "input_names": input_names,
        "connected_inputs": connected,
        "output_names": [
            "TotalElectricityToOrFromGrid",
            "TotalElectricityConsumption",
            "BuildingTemperatureModifierInKelvin",
            "DomesticHotWaterStorageTemperatureModifier",
            "SpaceHeatingWaterStorageTemperatureModifier",
            "PeakShavingStatus",
            "ElectricityToBuildingFromDistrictEMSOutput",
            "HeatPumpElectricalPowerTargetInWatt",
            "DispatchResidents",
            "DispatchSh",
            "DispatchDhw",
            "DispatchBattery"
        ],
        "attributes": {
            "strategy": "optimize_own_consumption",
            "building_indoor_temperature_offset_in_kelvin": 2.0,
            "domestic_hot_water_storage_temperature_offset_value": 10.0,
            "space_heating_water_storage_temperature_offset_value": 10.0,
            "state.set_temperatures_are_raised": false,
            "previous_state.set_temperatures_are_raised": false
        },
        "state_paths": [],
        "state_types": {
            "state.set_temperatures_are_raised": "bool",
            "previous_state.set_temperatures_are_raised": "bool"
        },
        "wiring_refusal": null,
        "ranked_input_names": ["ResidentsInput", "HeatPumpShInput", "HeatPumpDhwInput", "BatteryInput"],
        "ranked_component_types": ["RESIDENTS", "HEAT_PUMP_BUILDING", "HEAT_PUMP_DHW", "BATTERY"],
        "ranked_input_sources": ["Residents", "HeatPump", "HeatPump", "Battery"],
        "ranked_output_names": ["DispatchResidents", "DispatchSh", "DispatchDhw", "DispatchBattery"],
        "production_input_names": ["PVInput"],
        "consumption_uncontrolled_input_names": [],
        "consumption_ems_controlled_input_names": [
            "ResidentsInput", "HeatPumpShInput", "HeatPumpDhwInput", "BatteryInput"
        ],
        "battery_charging_limit_input_names": {
            "Battery": {"maximum": "MaximumChargingPower", "minimum": "MinimumChargingPower"}
        },
        "heat_pump_information": {
            "full_load": "FullLoad",
            "minimum_load": "MinimumLoad",
            "own_need": "OwnNeed",
            "hot_water_charge_is_own_need": "OwnCharge",
            "hot_water_draw": "HeatPumpDhwInput"
        }
    })
}

/// A twin and the hand-over it was built from.
fn twin(handover: &Value) -> (EmsTwin, Handover) {
    let parsed = Handover::parse(&handover.to_string()).expect("a hand-over");
    let twin = EmsTwin::from_handover(&parsed).expect("a twin");
    (twin, parsed)
}

/// The step's inputs, all zero but the named ones.
fn inputs(handover: &Handover, values: &[(&str, f64)]) -> Vec<f64> {
    let mut inputs = vec![0.0; handover.input_names.len()];
    for (name, value) in values {
        let index = handover.input_names.iter().position(|candidate| candidate == name).expect("declared input");
        inputs[index] = *value;
    }
    inputs
}

/// One output's value by name; None for one the step left unset.
fn output(handover: &Handover, outputs: &Outputs, name: &str) -> Option<f64> {
    let index = handover.output_names.iter().position(|candidate| candidate == name).expect("declared output");
    outputs.values()[index]
}

/// One unforced call of the twin.
fn call(twin: &mut EmsTwin, handover: &Handover, values: &[(&str, f64)]) -> Result<Outputs, Refusal> {
    let mut outputs = Outputs::new(handover.output_names.len());
    let inputs = inputs(handover, values);
    twin.simulate(Step { timestep: 0, force_convergence: false }, &inputs, &mut outputs)?;
    Ok(outputs)
}

/// A wiring refusal must keep Python's exception class and the whole message, not just raise some ValueError.
#[test]
fn a_wiring_refusal_keeps_its_class_and_message() {
    let mut handover = base_handover();
    let text = "ValueError: EMS: PV mode needs one ranked space-heating heat pump (1 found).";
    handover["wiring_refusal"] = json!(text);
    for key in [
        "ranked_input_names",
        "ranked_component_types",
        "ranked_input_sources",
        "ranked_output_names",
        "production_input_names",
        "consumption_uncontrolled_input_names",
        "consumption_ems_controlled_input_names",
    ] {
        handover[key] = json!([]);
    }
    handover["battery_charging_limit_input_names"] = json!({});
    handover["heat_pump_information"] = Value::Null;
    let (mut twin, parsed) = twin(&handover);
    let error = call(&mut twin, &parsed, &[]).expect_err("the first step refuses");
    assert_eq!(error.class_name, "ValueError");
    assert_eq!(error.python_message(), text);
}

/// A negative own need refuses before the distribution, with Python's spelling of both powers.
#[test]
fn a_negative_own_need_refuses_before_the_distribution() {
    let (mut twin, parsed) = twin(&base_handover());
    let error = call(&mut twin, &parsed, &[("OwnNeed", -10.0), ("PVInput", 9000.0)]).expect_err("refuses");
    assert_eq!(error.class_name, "ValueError");
    assert_eq!(
        error.message,
        "The heat pump's own need and hot-water draw must not be negative, got -10.0 W and 0.0 W."
    );
}

/// A negative charging limit refuses at the battery, after the participants' signals of that pass.
#[test]
fn a_negative_battery_limit_refuses_at_that_battery() {
    let (mut twin, parsed) = twin(&base_handover());
    let error = call(
        &mut twin,
        &parsed,
        &[("MaximumChargingPower", -1.0), ("MinimumChargingPower", 50.0), ("PVInput", 9000.0), ("FullLoad", 2400.0)],
    )
    .expect_err("refuses");
    assert_eq!(error.class_name, "ValueError");
    assert_eq!(
        error.message,
        "A battery's charging limits must not be negative, got a maximum of -1.0 W and a minimum of 50.0 W."
    );
}

/// The minimum load is checked only when PV mode is on and the power target is computed.
#[test]
fn a_minimum_load_above_full_load_refuses_in_pv_mode() {
    let (mut twin, parsed) = twin(&base_handover());
    let error = call(
        &mut twin,
        &parsed,
        &[("PVInput", 20000.0), ("MaximumChargingPower", 5000.0), ("MinimumLoad", 5000.0), ("FullLoad", 2400.0)],
    )
    .expect_err("refuses");
    assert_eq!(error.class_name, "ValueError");
    assert_eq!(
        error.message,
        "The heat pump's minimum-load electricity must lie between 0 W and its full-load electricity, got 5000.0 W and 2400.0 W."
    );
}

/// Too few dispatch outputs refuse with the full names of every ranked input and output, in Python's list repr.
#[test]
fn too_few_outputs_refuse_with_python_full_names() {
    let mut handover = base_handover();
    handover["ranked_output_names"] = json!(["DispatchResidents", "DispatchSh", "DispatchDhw"]);
    let (mut twin, parsed) = twin(&handover);
    let error = call(&mut twin, &parsed, &[("PVInput", 1000.0)]).expect_err("refuses");
    assert_eq!(
        error.python_message(),
        concat!(
            "ValueError: Lengths of inputs, component types, and outputs must match. Got 4, 4, and 3.",
            "Make sure all inputs have the same source weight as the corresponding output! ",
            "Please check all your default and manual connections. \n",
            "Inputs: ['EMS # ResidentsInput', 'EMS # HeatPumpShInput', 'EMS # HeatPumpDhwInput', 'EMS # BatteryInput'] \n",
            "Outputs: ['EMS # DispatchResidents', 'EMS # DispatchSh', 'EMS # DispatchDhw'] \n"
        )
    );
}

/// A forced pass distributes and publishes the balance but holds the decision and leaves its outputs unset.
#[test]
fn a_forced_pass_holds_the_decision_and_does_not_write_the_modifiers() {
    let (mut twin, parsed) = twin(&base_handover());
    let values =
        &[("PVInput", 20000.0), ("MaximumChargingPower", 5000.0), ("MinimumLoad", 450.0), ("FullLoad", 2400.0)];
    let outputs = call(&mut twin, &parsed, values).expect("an unforced pass");
    assert_eq!(output(&parsed, &outputs, "BuildingTemperatureModifierInKelvin"), Some(2.0));
    assert_eq!(output(&parsed, &outputs, "DomesticHotWaterStorageTemperatureModifier"), Some(10.0));
    assert_eq!(output(&parsed, &outputs, "HeatPumpElectricalPowerTargetInWatt"), Some(2400.0));

    twin.save_state();
    twin.restore_state();
    let mut forced = Outputs::new(parsed.output_names.len());
    let forced_inputs = inputs(&parsed, &[("MinimumLoad", 450.0), ("FullLoad", 2400.0)]);
    twin.simulate(Step { timestep: 0, force_convergence: true }, &forced_inputs, &mut forced).expect("a forced pass");
    assert_eq!(output(&parsed, &forced, "BuildingTemperatureModifierInKelvin"), None);
    assert_eq!(output(&parsed, &forced, "SpaceHeatingWaterStorageTemperatureModifier"), None);
    assert_eq!(output(&parsed, &forced, "DomesticHotWaterStorageTemperatureModifier"), None);
    assert_eq!(output(&parsed, &forced, "HeatPumpElectricalPowerTargetInWatt"), None);
    assert_eq!(output(&parsed, &forced, "TotalElectricityToOrFromGrid"), Some(0.0));
    let state = twin.get_state();
    assert!(state.contains(&("state.set_temperatures_are_raised".to_string(), StateValue::Bool(true))));
    assert!(state.contains(&("previous_state.set_temperatures_are_raised".to_string(), StateValue::Bool(true))));
}

/// Both state paths keep Python's names and bool kind; a wrong kind refuses and an unknown path is ignored.
#[test]
fn state_paths_keep_python_names_and_kinds() {
    let (mut twin, _) = twin(&base_handover());
    let state = twin.get_state();
    assert_eq!(state.len(), 2);
    assert!(state.contains(&("state.set_temperatures_are_raised".to_string(), StateValue::Bool(false))));
    assert!(state.contains(&("previous_state.set_temperatures_are_raised".to_string(), StateValue::Bool(false))));
    twin.set_state("previous_state.set_temperatures_are_raised", &StateValue::Bool(true)).expect("a bool");
    assert!(twin
        .get_state()
        .contains(&("previous_state.set_temperatures_are_raised".to_string(), StateValue::Bool(true))));
    assert!(twin.set_state("state.set_temperatures_are_raised", &StateValue::Int(1)).is_err());
    assert!(twin.set_state("inputs_initialized", &StateValue::Bool(true)).is_ok());
}

/// Python's `sum` is a left-to-right sum from int zero, not `math.fsum`: these three terms leave 0.0.
#[test]
fn the_channel_sum_is_left_to_right() {
    let mut handover = base_handover();
    let names = handover["input_names"].as_array_mut().expect("an array");
    names.push(json!("PVInput2"));
    names.push(json!("PVInput3"));
    let connected = handover["connected_inputs"].as_array_mut().expect("an array");
    connected.push(json!(true));
    connected.push(json!(true));
    handover["production_input_names"] = json!(["PVInput", "PVInput2", "PVInput3"]);
    let (mut twin, parsed) = twin(&handover);
    let outputs = call(
        &mut twin,
        &parsed,
        &[("PVInput", 1e16), ("PVInput2", 1.0), ("PVInput3", -1e16), ("MinimumLoad", 450.0), ("FullLoad", 2400.0)],
    )
    .expect("a step");
    assert_eq!(output(&parsed, &outputs, "TotalElectricityToOrFromGrid"), Some(0.0));
}

/// The hysteresis band's edges keep the previous decision, PV mode's threshold is a `>=`, and Python's
/// `min`/`max` pass a NaN through the power target while a NaN surplus gives the battery no share.
#[test]
fn the_raise_decisions_keep_python_ties_and_nans() {
    let band = crate::controller_l2_energy_management_system::SURPLUS_HYSTERESIS_BAND_IN_WATT;
    assert!(raises_set_temperatures(RaiseSetTemperatures {
        surplus_after_battery_in_watt: band,
        raised_in_previous_step: true,
    }));
    assert!(!raises_set_temperatures(RaiseSetTemperatures {
        surplus_after_battery_in_watt: -band,
        raised_in_previous_step: false,
    }));
    assert!(raises_set_temperatures(RaiseSetTemperatures {
        surplus_after_battery_in_watt: band + 1e-6,
        raised_in_previous_step: false,
    }));
    assert!(!raises_set_temperatures(RaiseSetTemperatures {
        surplus_after_battery_in_watt: -band - 1e-6,
        raised_in_previous_step: true,
    }));
    assert!(runs_pv_mode(PvMode {
        raise_budget_in_watt: 550.0,
        own_need_in_watt: 0.0,
        minimum_load_electrical_power_in_watt: 450.0,
        pv_mode_in_previous_step: false,
    }));
    let target = pv_mode_power_target_in_watt(PowerTarget {
        own_need_in_watt: f64::NAN,
        raise_budget_in_watt: 900.0,
        minimum_load_electrical_power_in_watt: 450.0,
        full_load_electrical_power_in_watt: 2400.0,
    })
    .expect("a NaN target");
    assert!(target.is_nan());
    let share = battery_charging_share_in_watt(BatteryChargingShare {
        surplus_in_watt: f64::NAN,
        maximum_charging_power_in_watt: 5000.0,
        minimum_charging_power_in_watt: 200.0,
    })
    .expect("no share");
    assert_eq!(share, 0.0);
}
