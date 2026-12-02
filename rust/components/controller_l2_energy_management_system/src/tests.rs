//! Unit tests of what the component harness does not name: the ranked participants, channels and pairings the
//! constructor derives from three configurations against the values Python computes for them, every refusal of a
//! configuration and of its wiring, the state's paths and kinds, Python's left-to-right channel sum, the held
//! decision of a forced pass and the ties and NaNs of `min`/`max`.
//!
//! The hand-overs are built in `/task/handover_example.json`'s shape: a realized configuration, the run's
//! simulation parameters, the ports as wired and nothing of Python's internals. The expected values were recorded
//! from Python with `hisim.rust_engine.standin.component_from_handover`, `hisim.rust_engine.twins.ems_wiring` and
//! one first step of `L2GenericEnergyManagementSystem.i_simulate`.

use std::cell::RefCell;

use hisim_component::loadtypes::{LoadTypes, Units};
use hisim_component::numbers::py_max;
use hisim_component::{Component, Fields, Handover, Outputs, Refusal, SimulationParameters, StateValue, Step};
use hisim_postprocessing::{
    component_kpi_entries, CapexCostDataClass, ComponentKpis, ComponentRun, KpiSource, KpiTagEnumClass, KpiValue,
    OpexCostDataClass, OutputColumn, Results,
};
use serde_json::{json, Value};

use crate::controller_l2_energy_management_system::{
    battery_charging_share_in_watt, grid_share_kpi_name, offered_participant_grid_draw_in_watt,
    pv_mode_power_target_in_watt, raises_set_temperatures, runs_pv_mode, BatteryChargingShare, PowerTarget, PvMode,
    RaiseSetTemperatures,
};
use crate::loadtypes::ComponentType;
use crate::EmsTwin;

/// A real whole hand-over of a heat-pump household with a battery: a January week at 900 s.
const HANDOVER: &str = include_str!("../tests/handover_example.json");
/// A whole hand-over of a household wired by hand: two batteries, a CHP, a car, a district controller, a generic
/// hot-water heat pump, a fuel cell, a smart device, two PV systems and two uncontrolled consumers.
const HAND_WIRED: &str = include_str!("../tests/handover_hand_wired.json");

/// The example hand-over as a JSON value, so a test can change its interface.
fn example() -> Value {
    serde_json::from_str(HANDOVER).expect("the example hand-over is JSON")
}

/// The hand-wired hand-over as a JSON value.
fn hand_wired() -> Value {
    serde_json::from_str(HAND_WIRED).expect("the hand-wired hand-over is JSON")
}

/// Parse a hand-over's JSON value.
fn parse(value: &Value) -> Handover {
    Handover::parse(&value.to_string()).expect("a readable hand-over")
}

/// A copy of the example with one change to its interface.
fn changed(change: impl FnOnce(&mut Value)) -> Value {
    let mut value = example();
    change(&mut value);
    value
}

/// Build the whole component from a hand-over's JSON value.
fn twin_from(value: &Value) -> Result<EmsTwin, Refusal> {
    EmsTwin::from_handover(&parse(value))
}

/// A component and the hand-over it was built from.
fn twin(value: &Value) -> (EmsTwin, Handover) {
    let parsed = parse(value);
    let twin = EmsTwin::from_handover(&parsed).expect("a buildable hand-over");
    (twin, parsed)
}

/// Remove one grown input, keeping `input_names`, `connected_inputs` and `input_sources` aligned.
fn remove_input(value: &mut Value, name: &str) {
    let names = value["input_names"].as_array().expect("input names");
    let index = names.iter().position(|candidate| candidate.as_str() == Some(name)).expect("a declared input");
    for key in ["input_names", "connected_inputs", "input_sources"] {
        value[key].as_array_mut().expect("an array of the same length").remove(index);
    }
    let grown = value["dynamic_inputs"].as_array_mut().expect("grown inputs");
    let position = grown.iter().position(|entry| entry["field_name"].as_str() == Some(name)).expect("a grown input");
    grown.remove(position);
}

/// Remove one grown output, keeping `output_names` aligned.
fn remove_output(value: &mut Value, name: &str) {
    let names = value["output_names"].as_array().expect("output names");
    let index = names.iter().position(|candidate| candidate.as_str() == Some(name)).expect("a declared output");
    value["output_names"].as_array_mut().expect("output names").remove(index);
    let grown = value["dynamic_outputs"].as_array_mut().expect("grown outputs");
    let position = grown.iter().position(|entry| entry["field_name"].as_str() == Some(name)).expect("a grown output");
    grown.remove(position);
}

/// Add a second grown input with the tags and weight of an existing one, under a new name and source.
fn add_input_like(value: &mut Value, existing: &str, name: &str, source: &str) {
    let grown = value["dynamic_inputs"].as_array().expect("grown inputs");
    let mut entry = grown
        .iter()
        .find(|entry| entry["field_name"].as_str() == Some(existing))
        .expect("an existing grown input")
        .clone();
    entry["field_name"] = json!(name);
    entry["source_object_name"] = json!(source);
    value["dynamic_inputs"].as_array_mut().expect("grown inputs").push(entry);
    value["input_names"].as_array_mut().expect("input names").push(json!(name));
    value["connected_inputs"].as_array_mut().expect("connected inputs").push(json!(true));
    let sources = value["input_sources"].as_array().expect("input sources");
    let mut source_entry = sources
        .iter()
        .find(|entry| entry["source_field_name"].as_str() == Some("ElectricityOutput"))
        .cloned()
        .unwrap_or_else(|| {
            json!({"source_object_name": null, "source_field_name": null,
                                  "load_type": null, "unit": null, "energy_port": null})
        });
    source_entry["source_object_name"] = json!(source);
    value["input_sources"].as_array_mut().expect("input sources").push(source_entry);
}

/// The step's inputs, all zero but the named ones; a name this hand-over does not declare is ignored.
fn inputs(handover: &Handover, values: &[(&str, f64)]) -> Vec<f64> {
    let mut inputs = vec![0.0; handover.input_names.len()];
    for (name, value) in values {
        if let Some(index) = handover.input_names.iter().position(|candidate| candidate == name) {
            inputs[index] = *value;
        }
    }
    inputs
}

/// One output's value by name; None for one the step left unset.
fn output(handover: &Handover, outputs: &Outputs, name: &str) -> Option<f64> {
    let index = handover.output_names.iter().position(|candidate| candidate == name).expect("declared output");
    outputs.values()[index]
}

/// One unforced call of the twin at timestep 0.
fn call(twin: &mut EmsTwin, handover: &Handover, values: &[(&str, f64)]) -> Result<Outputs, Refusal> {
    let mut outputs = Outputs::new(handover.output_names.len());
    let inputs = inputs(handover, values);
    twin.simulate(Step { timestep: 0, force_convergence: false }, &inputs, &mut outputs)?;
    Ok(outputs)
}

/// The names of a list of bound ports.
fn names(ports: &[hisim_component::InputPort]) -> Vec<&str> {
    ports.iter().map(|port| port.name).collect()
}

/// The names of a list of bound outputs.
fn output_names(ports: &[hisim_component::OutputPort]) -> Vec<&str> {
    ports.iter().map(|port| port.name).collect()
}

/// An operation point recorded for the first step of each configuration.
const COMMON_INPUTS: &[(&str, f64)] = &[
    ("ElectricityOutputFromPVSystem", 3000.0),
    ("ElectricalPowerConsumptionFromUTSPConnector", 400.0),
    ("ElectricalInputPowerSHFromMoreAdvancedHeatPumpHPLib", 500.0),
    ("ElectricalInputPowerDHWFromMoreAdvancedHeatPumpHPLib", 600.0),
    ("AcBatteryPowerUsedFromBattery", -700.0),
    ("MaximumChargingPowerInWattFromBattery", 5000.0),
    ("MinimumChargingPowerInWattFromBattery", 200.0),
    ("ElectricalPowerAtFullLoadSpaceHeatingInWattFromMoreAdvancedHeatPumpHPLib", 2400.0),
    ("ElectricalPowerAtMinimumLoadSpaceHeatingInWattFromMoreAdvancedHeatPumpHPLib", 450.0),
    ("OwnNeedElectricalPowerInWattFromMoreAdvancedHeatPumpHPLibControllerSH", 300.0),
    ("ChargesWithoutRaiseFromHeatPumpControllerDHW", 0.0),
    ("Input_PVSystemEast_ElectricityOutput_14", 3000.0),
    ("Input_PVSystemWest_ElectricityOutput_15", 1200.0),
    ("Input_Battery1_AcBatteryPowerUsed_2", -500.0),
    ("Input_Battery2_AcBatteryPowerUsed_5", 300.0),
    ("Input_Battery1_MaximumChargingPowerInWatt_3", 4000.0),
    ("Input_Battery2_MaximumChargingPowerInWatt_6", 2000.0),
    ("Input_Battery1_MinimumChargingPowerInWatt_4", 100.0),
    ("Input_Battery2_MinimumChargingPowerInWatt_7", 50.0),
    ("Input_Fridge_ElectricityOutput_16", 120.0),
    ("Input_Lights_ElectricityOutput_17", 80.0),
    ("Input_CHP_ElectricityOutput_8", 250.0),
    ("Input_Car_ElectricityOutput_9", 1100.0),
    ("Input_District_ElectricityOutput_10", 30.0),
    ("Input_HotWaterHeatPump_ElectricityOutput_11", 350.0),
    ("Input_FuelCell_ElectricityOutput_12", 0.0),
    ("Input_SmartDevice_ElectricityOutput_13", 60.0),
];

/// PV mode's five information inputs, by name; the last two are absent without a ranked hot-water heat pump.
type Information = (&'static str, &'static str, &'static str, Option<&'static str>, Option<&'static str>);

/// One change to the hand-over's interface, the case's name and the value its refusal names.
type InterfaceChange = (&'static str, Box<dyn FnOnce(&mut Value)>, &'static str);

/// What Python's `__init__` and first-step derivation hold for one configuration.
struct Expected {
    /// The case's name in an assertion.
    name: &'static str,
    /// The component's runtime name.
    component_name: &'static str,
    /// The realized strategy.
    strategy: &'static str,
    /// The building's set-temperature raise, in K.
    building: f64,
    /// The hot-water storage's raise, in K.
    hot_water: f64,
    /// The space-heating storage's raise, in K.
    space_heating: f64,
    /// The run's step length, in s.
    seconds_per_timestep: i64,
    /// `inputs_sorted`, by field name.
    ranked: &'static [&'static str],
    /// `component_types_sorted`, as the step's participant kinds.
    types: &'static [ComponentType],
    /// `src_object_name` of every ranked input.
    sources: &'static [Option<&'static str>],
    /// `outputs_sorted`, by field name.
    outputs: &'static [&'static str],
    /// `production_inputs`, in summation order.
    production: &'static [&'static str],
    /// `consumption_uncontrolled_inputs`, in summation order.
    uncontrolled: &'static [&'static str],
    /// `consumption_ems_controlled_inputs`, in summation order.
    controlled: &'static [&'static str],
    /// `(ranked index, maximum charging input, minimum charging input)` of every paired battery.
    batteries: &'static [(usize, &'static str, &'static str)],
    /// PV mode's `(full load, minimum load, own need, own-charge flag, hot-water draw)`, or None without a
    /// space-heating heat pump.
    information: Option<Information>,
    /// The outputs Python publishes on the first step at [`COMMON_INPUTS`].
    first_step: &'static [(&'static str, f64)],
}

/// The example's heat-pump household: residents, space heating, hot water, a battery and PV.
const EXAMPLE_EXPECTED: Expected = Expected {
    name: "a heat-pump household with a battery at 900 s",
    component_name: "L2EMSElectricityController",
    strategy: "optimize_own_consumption",
    building: 2.0,
    hot_water: 10.0,
    space_heating: 10.0,
    seconds_per_timestep: 900,
    ranked: &[
        "ElectricalPowerConsumptionFromUTSPConnector",
        "ElectricalInputPowerSHFromMoreAdvancedHeatPumpHPLib",
        "ElectricalInputPowerDHWFromMoreAdvancedHeatPumpHPLib",
        "AcBatteryPowerUsedFromBattery",
    ],
    types: &[
        ComponentType::Residents,
        ComponentType::HeatPumpBuilding,
        ComponentType::HeatPumpDhw,
        ComponentType::Battery,
    ],
    sources: &[
        Some("UTSPConnector"),
        Some("MoreAdvancedHeatPumpHPLib"),
        Some("MoreAdvancedHeatPumpHPLib"),
        Some("Battery"),
    ],
    outputs: &[
        "DispatchForUTSPConnector_ElectricalPowerConsumption",
        "DispatchForMoreAdvancedHeatPumpHPLib_ElectricalInputPowerSH",
        "DispatchForMoreAdvancedHeatPumpHPLib_ElectricalInputPowerDHW",
        "DispatchToBattery_LoadingPowerInput",
    ],
    production: &["ElectricityOutputFromPVSystem"],
    uncontrolled: &[],
    controlled: &[
        "ElectricalPowerConsumptionFromUTSPConnector",
        "ElectricalInputPowerSHFromMoreAdvancedHeatPumpHPLib",
        "ElectricalInputPowerDHWFromMoreAdvancedHeatPumpHPLib",
        "AcBatteryPowerUsedFromBattery",
    ],
    batteries: &[(3, "MaximumChargingPowerInWattFromBattery", "MinimumChargingPowerInWattFromBattery")],
    information: Some((
        "ElectricalPowerAtFullLoadSpaceHeatingInWattFromMoreAdvancedHeatPumpHPLib",
        "ElectricalPowerAtMinimumLoadSpaceHeatingInWattFromMoreAdvancedHeatPumpHPLib",
        "OwnNeedElectricalPowerInWattFromMoreAdvancedHeatPumpHPLibControllerSH",
        Some("ChargesWithoutRaiseFromHeatPumpControllerDHW"),
        Some("ElectricalInputPowerDHWFromMoreAdvancedHeatPumpHPLib"),
    )),
    first_step: &[
        ("TotalElectricityToOrFromGrid", 2200.0),
        ("TotalElectricityConsumption", 800.0),
        ("BuildingTemperatureModifierInKelvin", 0.0),
        ("DomesticHotWaterStorageTemperatureModifier", 0.0),
        ("SpaceHeatingWaterStorageTemperatureModifier", 0.0),
        ("HeatPumpElectricalPowerTargetInWatt", 0.0),
        ("DispatchToBattery_LoadingPowerInput", 1500.0),
        ("DispatchForMoreAdvancedHeatPumpHPLib_ElectricalInputPowerDHW", 1500.0),
    ],
};

/// The second configuration, edited from the example's shape: a heat pump that prepares no hot water, no battery
/// dispatch for hot water, another strategy, other offsets and a 60 s step.
fn space_heating_only() -> Value {
    changed(|handover| {
        remove_input(handover, "ElectricalInputPowerDHWFromMoreAdvancedHeatPumpHPLib");
        remove_input(handover, "ChargesWithoutRaiseFromHeatPumpControllerDHW");
        remove_output(handover, "DispatchForMoreAdvancedHeatPumpHPLib_ElectricalInputPowerDHW");
        handover["component_name"] = json!("EMS_SecondBuilding");
        handover["config"]["component_id"]["name"] = json!("EMS_SecondBuilding");
        handover["config"]["strategy"] = json!("peak_shaving_from_grid");
        handover["config"]["building_indoor_temperature_offset_in_kelvin"] = json!(1.5);
        handover["config"]["domestic_hot_water_storage_temperature_offset_value"] = json!(5.0);
        handover["config"]["space_heating_water_storage_temperature_offset_value"] = json!(7.5);
        handover["seconds_per_timestep"] = json!(60);
        handover["simulation_parameters"]["seconds_per_timestep"] = json!(60);
    })
}

/// A space-heating heat pump without hot water, at 60 s, with a strategy that distributes nothing.
const SPACE_HEATING_EXPECTED: Expected = Expected {
    name: "a space-heating-only heat pump at 60 s",
    component_name: "EMS_SecondBuilding",
    strategy: "peak_shaving_from_grid",
    building: 1.5,
    hot_water: 5.0,
    space_heating: 7.5,
    seconds_per_timestep: 60,
    ranked: &[
        "ElectricalPowerConsumptionFromUTSPConnector",
        "ElectricalInputPowerSHFromMoreAdvancedHeatPumpHPLib",
        "AcBatteryPowerUsedFromBattery",
    ],
    types: &[ComponentType::Residents, ComponentType::HeatPumpBuilding, ComponentType::Battery],
    sources: &[Some("UTSPConnector"), Some("MoreAdvancedHeatPumpHPLib"), Some("Battery")],
    outputs: &[
        "DispatchForUTSPConnector_ElectricalPowerConsumption",
        "DispatchForMoreAdvancedHeatPumpHPLib_ElectricalInputPowerSH",
        "DispatchToBattery_LoadingPowerInput",
    ],
    production: &["ElectricityOutputFromPVSystem"],
    uncontrolled: &[],
    controlled: &[
        "ElectricalPowerConsumptionFromUTSPConnector",
        "ElectricalInputPowerSHFromMoreAdvancedHeatPumpHPLib",
        "AcBatteryPowerUsedFromBattery",
    ],
    batteries: &[(2, "MaximumChargingPowerInWattFromBattery", "MinimumChargingPowerInWattFromBattery")],
    information: Some((
        "ElectricalPowerAtFullLoadSpaceHeatingInWattFromMoreAdvancedHeatPumpHPLib",
        "ElectricalPowerAtMinimumLoadSpaceHeatingInWattFromMoreAdvancedHeatPumpHPLib",
        "OwnNeedElectricalPowerInWattFromMoreAdvancedHeatPumpHPLibControllerSH",
        None,
        None,
    )),
    first_step: &[
        ("TotalElectricityToOrFromGrid", 3000.0),
        ("TotalElectricityConsumption", 200.0),
        ("ElectricityToBuildingFromDistrictEMSOutput", 0.0),
    ],
};

/// Two batteries, a CHP, a car, a district controller and a generic hot-water heat pump, wired by hand.
const HAND_WIRED_EXPECTED: Expected = Expected {
    name: "a household wired by hand",
    component_name: "EMS",
    strategy: "optimize_own_consumption",
    building: 2.0,
    hot_water: 10.0,
    space_heating: 10.0,
    seconds_per_timestep: 900,
    ranked: &[
        "Input_Battery1_AcBatteryPowerUsed_2",
        "Input_Battery2_AcBatteryPowerUsed_5",
        "Input_CHP_ElectricityOutput_8",
        "Input_Car_ElectricityOutput_9",
        "Input_District_ElectricityOutput_10",
        "Input_HotWaterHeatPump_ElectricityOutput_11",
        "Input_FuelCell_ElectricityOutput_12",
        "Input_SmartDevice_ElectricityOutput_13",
    ],
    types: &[
        ComponentType::Battery,
        ComponentType::Battery,
        ComponentType::Chp,
        ComponentType::CarBattery,
        ComponentType::SurplusControllerDistrict,
        ComponentType::HeatPump,
        ComponentType::FuelCell,
        ComponentType::SmartDevice,
    ],
    sources: &[
        Some("Battery1"),
        Some("Battery2"),
        Some("CHP"),
        Some("Car"),
        Some("District"),
        Some("HotWaterHeatPump"),
        Some("FuelCell"),
        Some("SmartDevice"),
    ],
    outputs: &[
        "LoadingPowerInputForBattery_1",
        "ElectricityTarget2",
        "ElectricityFromCHPTarget_3",
        "CarTarget_4",
        "DistrictTarget_5",
        "HotWaterHeatPumpTarget_6",
        "FuelCellTarget_7",
        "SmartDeviceTarget_8",
    ],
    production: &["Input_PVSystemEast_ElectricityOutput_14", "Input_PVSystemWest_ElectricityOutput_15"],
    uncontrolled: &["Input_Fridge_ElectricityOutput_16", "Input_Lights_ElectricityOutput_17"],
    controlled: &[
        "Input_Battery1_AcBatteryPowerUsed_2",
        "Input_Battery2_AcBatteryPowerUsed_5",
        "Input_CHP_ElectricityOutput_8",
        "Input_Car_ElectricityOutput_9",
        "Input_District_ElectricityOutput_10",
        "Input_HotWaterHeatPump_ElectricityOutput_11",
        "Input_FuelCell_ElectricityOutput_12",
        "Input_SmartDevice_ElectricityOutput_13",
    ],
    batteries: &[
        (0, "Input_Battery1_MaximumChargingPowerInWatt_3", "Input_Battery1_MinimumChargingPowerInWatt_4"),
        (1, "Input_Battery2_MaximumChargingPowerInWatt_6", "Input_Battery2_MinimumChargingPowerInWatt_7"),
    ],
    information: None,
    first_step: &[
        ("TotalElectricityToOrFromGrid", 2910.0),
        ("TotalElectricityConsumption", 1790.0),
        ("LoadingPowerInputForBattery_1", 4000.0),
        ("ElectricityTarget2", 4500.0),
        ("DistrictTarget_5", 3320.0),
        ("SmartDeviceTarget_8", 2910.0),
        ("DomesticHotWaterStorageTemperatureModifier", 0.0),
        ("HeatPumpElectricalPowerTargetInWatt", 0.0),
    ],
};

/// Assert the configuration, its derived wiring, the initial state and the first step of one configuration.
fn assert_construction(value: &Value, expected: &Expected) {
    let handover = parse(value);
    let mut built = twin_from(value).expect(expected.name);
    assert_eq!(built.config.strategy, expected.strategy, "{}", expected.name);
    assert_eq!(built.config.building_indoor_temperature_offset_in_kelvin, expected.building, "{}", expected.name);
    assert_eq!(
        built.config.domestic_hot_water_storage_temperature_offset_value, expected.hot_water,
        "{}",
        expected.name
    );
    assert_eq!(
        built.config.space_heating_water_storage_temperature_offset_value, expected.space_heating,
        "{}",
        expected.name
    );
    assert_eq!(built.simulation_parameters().seconds_per_timestep, expected.seconds_per_timestep, "{}", expected.name);
    assert_eq!(built.wiring.component_name, expected.component_name, "{}", expected.name);
    assert_eq!(names(&built.wiring.inputs), expected.ranked, "{}", expected.name);
    let types: Vec<Option<ComponentType>> = expected.types.iter().copied().map(Some).collect();
    assert_eq!(built.wiring.component_types, types, "{}", expected.name);
    let sources: Vec<Option<&str>> = built.wiring.input_sources.iter().map(Option::as_deref).collect();
    assert_eq!(sources, expected.sources, "{}", expected.name);
    assert_eq!(output_names(&built.wiring.outputs), expected.outputs, "{}", expected.name);
    assert_eq!(names(&built.wiring.production_inputs), expected.production, "{}", expected.name);
    assert_eq!(names(&built.wiring.consumption_uncontrolled_inputs), expected.uncontrolled, "{}", expected.name);
    assert_eq!(names(&built.wiring.consumption_ems_controlled_inputs), expected.controlled, "{}", expected.name);
    assert_eq!(built.wiring.battery_limits.len(), expected.ranked.len(), "{}", expected.name);
    for (index, limits) in built.wiring.battery_limits.iter().enumerate() {
        let paired = expected.batteries.iter().find(|(position, _, _)| *position == index);
        match (paired, limits) {
            (Some((_, maximum, minimum)), Some(limits)) => {
                assert_eq!(limits.maximum_charging_power_in_watt.name, *maximum, "{}", expected.name);
                assert_eq!(limits.minimum_charging_power_in_watt.name, *minimum, "{}", expected.name);
            }
            (None, None) => {}
            _ => panic!("{}: battery limits at ranked input {index} disagree with Python", expected.name),
        }
    }
    assert_information(&built, expected);
    assert_eq!(
        built.get_state(),
        vec![
            ("state.set_temperatures_are_raised".to_string(), StateValue::Bool(false)),
            ("previous_state.set_temperatures_are_raised".to_string(), StateValue::Bool(false)),
        ],
        "{}",
        expected.name
    );
    let outputs = call(&mut built, &handover, COMMON_INPUTS).expect(expected.name);
    for (name, wanted) in expected.first_step {
        let got = output(&handover, &outputs, name).unwrap_or_else(|| panic!("{}: {name} unset", expected.name));
        assert_eq!(got.to_bits(), wanted.to_bits(), "{}: {name}: got {got}, Python gave {wanted}", expected.name);
    }
}

/// Assert PV mode's information inputs of one configuration against Python's pairing.
fn assert_information(built: &EmsTwin, expected: &Expected) {
    match (expected.information, built.wiring.heat_pump_information) {
        (None, None) => {}
        (Some((full, minimum, own_need, charge, draw)), Some(information)) => {
            assert_eq!(information.full_load_electrical_power_in_watt.name, full, "{}", expected.name);
            assert_eq!(information.minimum_load_electrical_power_in_watt.name, minimum, "{}", expected.name);
            assert_eq!(information.own_need_electrical_power_in_watt.name, own_need, "{}", expected.name);
            assert_eq!(information.hot_water_charge_is_own_need.map(|port| port.name), charge, "{}", expected.name);
            assert_eq!(information.hot_water_draw_in_watt.map(|port| port.name), draw, "{}", expected.name);
        }
        _ => panic!("{}: heat pump information disagrees with Python", expected.name),
    }
}

/// Three configurations' derived wiring and first step are the values Python computes for them.
#[test]
fn the_constructor_derives_three_configurations_as_python_does() {
    assert_construction(&example(), &EXAMPLE_EXPECTED);
    assert_construction(&space_heating_only(), &SPACE_HEATING_EXPECTED);
    assert_construction(&hand_wired(), &HAND_WIRED_EXPECTED);
}

/// A refused interface carries Python's exception class and names the value that is missing or mistyped.
#[test]
fn every_refusal_of_the_interface_names_its_value() {
    let changes: Vec<InterfaceChange> = vec![
        (
            "strategy missing",
            Box::new(|h| {
                h["config"].as_object_mut().expect("config").remove("strategy");
            }),
            "strategy",
        ),
        ("strategy null", Box::new(|h| h["config"]["strategy"] = Value::Null), "strategy"),
        (
            "offset a string",
            Box::new(|h| h["config"]["building_indoor_temperature_offset_in_kelvin"] = json!("two")),
            "building_indoor_temperature_offset_in_kelvin",
        ),
        (
            "no parameters",
            Box::new(|h| {
                h.as_object_mut().expect("hand-over").remove("simulation_parameters");
            }),
            "simulation_parameters",
        ),
        (
            "no grown inputs",
            Box::new(|h| {
                h.as_object_mut().expect("hand-over").remove("dynamic_inputs");
            }),
            "dynamic_inputs",
        ),
        (
            "no grown outputs",
            Box::new(|h| {
                h.as_object_mut().expect("hand-over").remove("dynamic_outputs");
            }),
            "dynamic_outputs",
        ),
        (
            "no input sources",
            Box::new(|h| {
                h.as_object_mut().expect("hand-over").remove("input_sources");
            }),
            "input_sources",
        ),
        (
            "static input renamed",
            Box::new(|h| h["input_names"][0] = json!("NoSuchInput")),
            "ElectricityToElectrolyzerUnused",
        ),
        (
            "static output renamed",
            Box::new(|h| h["output_names"][0] = json!("NoSuchOutput")),
            "TotalElectricityToOrFromGrid",
        ),
        (
            "grown input renamed",
            Box::new(|h| h["input_names"][2] = json!("NoSuchInput")),
            "ElectricalPowerConsumptionFromUTSPConnector",
        ),
    ];
    for (case, change, named) in changes {
        let refusal = twin_from(&changed(change)).expect_err(case);
        assert_eq!(refusal.class_name, "ValueError", "{case}: {refusal}");
        assert!(refusal.message.contains(named), "{case}: {refusal}");
    }
}

/// The refusal one of the first step's three derivations raises, exactly as Python spells it.
const MISSING_MAXIMUM: &str = concat!(
    "ValueError: L2EMSElectricityController: the battery 'Battery' needs exactly one input on each of the channels ",
    "['storage_maximum_charging_power'], got [0]. Wire its MaximumChargingPowerInWatt and ",
    "MinimumChargingPowerInWatt to the energy manager: the manager computes the battery's share of a surplus ",
    "from them."
);
/// Python's refusal of a charging-limit channel that is wired twice for one battery.
const DOUBLED_MAXIMUM: &str = concat!(
    "ValueError: L2EMSElectricityController: the battery 'Battery' needs exactly one input on each of the channels ",
    "['storage_maximum_charging_power'], got [2]. Wire its MaximumChargingPowerInWatt and ",
    "MinimumChargingPowerInWatt to the energy manager: the manager computes the battery's share of a surplus ",
    "from them."
);
/// Python's refusal of a space-heating heat pump without its full-load information input.
const MISSING_FULL_LOAD: &str = concat!(
    "ValueError: L2EMSElectricityController: PV mode needs one ranked space-heating heat pump (1 found), at most ",
    "one hot-water heat pump (1 found), exactly one input on each of the channels ",
    "['heat_pump_full_load_electricity', 'heat_pump_minimum_load_electricity', 'heat_pump_own_need_electricity'] ",
    "(missing or doubled: ['heat_pump_full_load_electricity']) and 1 on 'hot_water_own_need_charge' (1 found). ",
    "Wire the heat pump's ElectricalPowerAtFullLoadSpaceHeatingInWatt and ",
    "ElectricalPowerAtMinimumLoadSpaceHeatingInWatt, its space-heating controller's ",
    "OwnNeedElectricalPowerInWatt and, with hot water, its hot-water controller's ChargesWithoutRaise to the ",
    "energy manager: it decides the raise from them."
);
/// Python's refusal of an own-charge signal with no ranked hot-water heat pump.
const OWN_CHARGE_WITHOUT_HOT_WATER: &str = concat!(
    "ValueError: EMS_SecondBuilding: PV mode needs one ranked space-heating heat pump (1 found), at most one ",
    "hot-water heat pump (0 found), exactly one input on each of the channels ",
    "['heat_pump_full_load_electricity', 'heat_pump_minimum_load_electricity', 'heat_pump_own_need_electricity'] ",
    "(missing or doubled: []) and 0 on 'hot_water_own_need_charge' (1 found). Wire the heat pump's ",
    "ElectricalPowerAtFullLoadSpaceHeatingInWatt and ElectricalPowerAtMinimumLoadSpaceHeatingInWatt, its ",
    "space-heating controller's OwnNeedElectricalPowerInWatt and, with hot water, its hot-water controller's ",
    "ChargesWithoutRaise to the energy manager: it decides the raise from them."
);
/// Python's refusal of two ranked space-heating heat pumps.
const TWO_SPACE_HEATING: &str = concat!(
    "ValueError: L2EMSElectricityController: PV mode needs one ranked space-heating heat pump (2 found), at most ",
    "one hot-water heat pump (1 found), exactly one input on each of the channels ",
    "['heat_pump_full_load_electricity', 'heat_pump_minimum_load_electricity', 'heat_pump_own_need_electricity'] ",
    "(missing or doubled: []) and 1 on 'hot_water_own_need_charge' (1 found). Wire the heat pump's ",
    "ElectricalPowerAtFullLoadSpaceHeatingInWatt and ElectricalPowerAtMinimumLoadSpaceHeatingInWatt, its ",
    "space-heating controller's OwnNeedElectricalPowerInWatt and, with hot water, its hot-water controller's ",
    "ChargesWithoutRaise to the energy manager: it decides the raise from them."
);
/// Python's refusal of a ranked participant with no dispatch output, raised by `distribute` in the step.
const TOO_FEW_OUTPUTS: &str = concat!(
    "ValueError: Lengths of inputs, component types, and outputs must match. Got 4, 4, and 3.",
    "Make sure all inputs have the same source weight as the corresponding output! ",
    "Please check all your default and manual connections. \n",
    "Inputs: ['L2EMSElectricityController # ElectricalPowerConsumptionFromUTSPConnector', ",
    "'L2EMSElectricityController # ElectricalInputPowerSHFromMoreAdvancedHeatPumpHPLib', ",
    "'L2EMSElectricityController # ElectricalInputPowerDHWFromMoreAdvancedHeatPumpHPLib', ",
    "'L2EMSElectricityController # AcBatteryPowerUsedFromBattery'] \n",
    "Outputs: ['L2EMSElectricityController # DispatchForUTSPConnector_ElectricalPowerConsumption', ",
    "'L2EMSElectricityController # DispatchForMoreAdvancedHeatPumpHPLib_ElectricalInputPowerSH', ",
    "'L2EMSElectricityController # DispatchForMoreAdvancedHeatPumpHPLib_ElectricalInputPowerDHW'] \n"
);

/// Assert a wiring refusal is raised at the first step, not at construction, with Python's class and message.
fn assert_wiring_refusal(value: &Value, expected: &str) {
    let (mut built, handover) = twin(value);
    let refusal = call(&mut built, &handover, COMMON_INPUTS).expect_err("the first step refuses the wiring");
    assert_eq!(refusal.python_message(), expected, "Python: {expected}\nRust:   {refusal}");
}

/// Every refusal of the wiring Python's first step can raise keeps its class, message and place.
#[test]
fn every_refusal_of_a_wiring_comes_at_the_first_step() {
    assert_wiring_refusal(&changed(|h| remove_input(h, "MaximumChargingPowerInWattFromBattery")), MISSING_MAXIMUM);
    assert_wiring_refusal(
        &changed(|h| {
            add_input_like(
                h,
                "MaximumChargingPowerInWattFromBattery",
                "MaximumChargingPowerInWattFromBattery2",
                "Battery",
            )
        }),
        DOUBLED_MAXIMUM,
    );
    assert_wiring_refusal(
        &changed(|h| remove_input(h, "ElectricalPowerAtFullLoadSpaceHeatingInWattFromMoreAdvancedHeatPumpHPLib")),
        MISSING_FULL_LOAD,
    );
    assert_wiring_refusal(
        &changed(|h| {
            remove_input(h, "ElectricalInputPowerDHWFromMoreAdvancedHeatPumpHPLib");
            remove_output(h, "DispatchForMoreAdvancedHeatPumpHPLib_ElectricalInputPowerDHW");
            h["component_name"] = json!("EMS_SecondBuilding");
        }),
        OWN_CHARGE_WITHOUT_HOT_WATER,
    );
    assert_wiring_refusal(
        &changed(|h| {
            add_input_like(
                h,
                "ElectricalInputPowerSHFromMoreAdvancedHeatPumpHPLib",
                "SecondHeatPumpInput",
                "SecondHeatPump",
            )
        }),
        TWO_SPACE_HEATING,
    );
    assert_wiring_refusal(&changed(|h| remove_output(h, "DispatchToBattery_LoadingPowerInput")), TOO_FEW_OUTPUTS);
}

/// A negative own need refuses before the distribution, with Python's spelling of both powers.
#[test]
fn a_negative_own_need_refuses_before_the_distribution() {
    let (mut built, handover) = twin(&example());
    let error = call(
        &mut built,
        &handover,
        &[
            ("OwnNeedElectricalPowerInWattFromMoreAdvancedHeatPumpHPLibControllerSH", -10.0),
            ("ElectricityOutputFromPVSystem", 9000.0),
        ],
    )
    .expect_err("refuses");
    assert_eq!(error.class_name, "ValueError");
    assert_eq!(
        error.message,
        "The heat pump's own need and hot-water draw must not be negative, got -10.0 W and 0.0 W."
    );
}

/// A negative charging limit refuses at the battery, after the participants' signals of that pass.
#[test]
fn a_negative_battery_limit_refuses_at_that_battery() {
    let (mut built, handover) = twin(&example());
    let error = call(
        &mut built,
        &handover,
        &[
            ("MaximumChargingPowerInWattFromBattery", -1.0),
            ("MinimumChargingPowerInWattFromBattery", 50.0),
            ("ElectricityOutputFromPVSystem", 9000.0),
        ],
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
    let (mut built, handover) = twin(&example());
    let error = call(
        &mut built,
        &handover,
        &[
            ("ElectricityOutputFromPVSystem", 20000.0),
            ("MaximumChargingPowerInWattFromBattery", 5000.0),
            ("ElectricalPowerAtMinimumLoadSpaceHeatingInWattFromMoreAdvancedHeatPumpHPLib", 5000.0),
            ("ElectricalPowerAtFullLoadSpaceHeatingInWattFromMoreAdvancedHeatPumpHPLib", 2400.0),
        ],
    )
    .expect_err("refuses");
    assert_eq!(error.class_name, "ValueError");
    assert_eq!(
        error.message,
        "The heat pump's minimum-load electricity must lie between 0 W and its full-load electricity, got 5000.0 W and 2400.0 W."
    );
}

/// A forced pass distributes and publishes the balance but holds the decision and leaves its outputs unset.
#[test]
fn a_forced_pass_holds_the_decision_and_does_not_write_the_modifiers() {
    let (mut built, handover) = twin(&example());
    let values = &[
        ("ElectricityOutputFromPVSystem", 20000.0),
        ("MaximumChargingPowerInWattFromBattery", 5000.0),
        ("ElectricalPowerAtMinimumLoadSpaceHeatingInWattFromMoreAdvancedHeatPumpHPLib", 450.0),
        ("ElectricalPowerAtFullLoadSpaceHeatingInWattFromMoreAdvancedHeatPumpHPLib", 2400.0),
    ];
    let outputs = call(&mut built, &handover, values).expect("an unforced pass");
    assert_eq!(output(&handover, &outputs, "BuildingTemperatureModifierInKelvin"), Some(2.0));
    assert_eq!(output(&handover, &outputs, "DomesticHotWaterStorageTemperatureModifier"), Some(10.0));
    assert_eq!(output(&handover, &outputs, "HeatPumpElectricalPowerTargetInWatt"), Some(2400.0));

    built.save_state();
    built.restore_state();
    let mut forced = Outputs::new(handover.output_names.len());
    let forced_inputs = inputs(&handover, values);
    built.simulate(Step { timestep: 0, force_convergence: true }, &forced_inputs, &mut forced).expect("a forced pass");
    assert_eq!(output(&handover, &forced, "BuildingTemperatureModifierInKelvin"), None);
    assert_eq!(output(&handover, &forced, "SpaceHeatingWaterStorageTemperatureModifier"), None);
    assert_eq!(output(&handover, &forced, "DomesticHotWaterStorageTemperatureModifier"), None);
    assert_eq!(output(&handover, &forced, "HeatPumpElectricalPowerTargetInWatt"), None);
    let state = built.get_state();
    assert!(state.contains(&("state.set_temperatures_are_raised".to_string(), StateValue::Bool(true))));
    assert!(state.contains(&("previous_state.set_temperatures_are_raised".to_string(), StateValue::Bool(true))));
}

/// Both state paths keep Python's names and bool kind; a wrong kind refuses and an unknown path is ignored.
#[test]
fn state_paths_keep_python_names_and_kinds() {
    let (mut built, _) = twin(&example());
    let state = built.get_state();
    assert_eq!(state.len(), 2);
    assert!(state.contains(&("state.set_temperatures_are_raised".to_string(), StateValue::Bool(false))));
    assert!(state.contains(&("previous_state.set_temperatures_are_raised".to_string(), StateValue::Bool(false))));
    built.set_state("previous_state.set_temperatures_are_raised", &StateValue::Bool(true)).expect("a bool");
    assert!(built
        .get_state()
        .contains(&("previous_state.set_temperatures_are_raised".to_string(), StateValue::Bool(true))));
    assert!(built.set_state("state.set_temperatures_are_raised", &StateValue::Int(1)).is_err());
    assert!(built.set_state("inputs_initialized", &StateValue::Bool(true)).is_ok());
}

/// Python's `sum` is a left-to-right sum from int zero, not `math.fsum`: these three production feeds leave 0.0.
#[test]
fn the_channel_sum_is_left_to_right() {
    let handover = changed(|h| {
        add_input_like(h, "ElectricityOutputFromPVSystem", "PVSystem2Input", "PVSystem2");
        add_input_like(h, "ElectricityOutputFromPVSystem", "PVSystem3Input", "PVSystem3");
    });
    let (mut built, parsed) = twin(&handover);
    assert_eq!(
        names(&built.wiring.production_inputs),
        ["ElectricityOutputFromPVSystem", "PVSystem2Input", "PVSystem3Input"]
    );
    let outputs = call(
        &mut built,
        &parsed,
        &[("ElectricityOutputFromPVSystem", 1e16), ("PVSystem2Input", 1.0), ("PVSystem3Input", -1e16)],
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

/// The J in one kWh, the conversion a power series in W needs to become an energy in kWh.
const JOULES_PER_KWH: f64 = 3.6e6;
/// The seconds in one day, the period a constant-power test covers.
const SECONDS_PER_DAY: i64 = 24 * 3600;
/// The configuration fields `overwrite_config_values_with_new_capex_values` writes.
const CAPEX_FIELDS: [&str; 5] = [
    "investment_costs_in_euro",
    "device_co2_footprint_in_kg",
    "lifetime_in_years",
    "maintenance_costs_in_euro_per_year",
    "subsidy_as_percentage_of_investment_costs",
];

/// One whole hand-over, its twin and the objects a `ComponentRun` borrows for a KPI call.
struct KpiFixture {
    /// The hand-over the twin was built from.
    handover: Handover,
    /// The whole component.
    twin: EmsTwin,
    /// The mutable configuration capex writes back into.
    config: RefCell<Fields>,
    /// The run's simulation parameters.
    parameters: SimulationParameters,
}

impl KpiFixture {
    /// Build a fixture from one hand-over's JSON value.
    fn new(value: &Value) -> Self {
        let handover = parse(value);
        let twin = EmsTwin::from_handover(&handover).expect("a buildable hand-over");
        let config = RefCell::new(handover.config.clone());
        let parameters = handover.parameters().expect("whole hand-over parameters").clone();
        Self { handover, twin, config, parameters }
    }

    /// The run one KPI call reads.
    fn run<'a>(&'a self, results: &'a Results) -> ComponentRun<'a> {
        ComponentRun::new(&self.handover.component_name, &self.config, &self.parameters, results)
    }

    /// The manager's own KPI source, a component written directly into the energy system.
    fn source(&self) -> KpiSource {
        KpiSource::for_component(
            &self.handover.component_name,
            &self.handover.component_name,
            Vec::new(),
            None,
            None,
            None,
        )
    }

    /// The first dispatch output's field name, whose participant has a grid-share KPI.
    fn dispatch_field(&self) -> &'static str {
        self.twin.wiring.outputs[0].name
    }

    /// The grid-share KPI name of the first dispatch output's participant.
    fn grid_share_name(&self) -> &'static str {
        grid_share_kpi_name(self.twin.wiring.component_types[0].expect("a participant kind"))
            .expect("a named grid-share KPI")
    }

    /// The number of ranked participants, and therefore of priority entries.
    fn ranked_count(&self) -> usize {
        self.twin.wiring.inputs.len()
    }
}

/// Build a run's results from output names, units and columns, as `all_outputs` and the results frame align them.
fn kpi_results(
    component_name: &str,
    outputs: &[(&str, Units)],
    columns: Vec<Vec<f64>>,
    seconds_per_timestep: i64,
) -> Results {
    let outputs = outputs
        .iter()
        .map(|&(field_name, unit)| OutputColumn {
            component_name: component_name.to_owned(),
            building_label: String::new(),
            field_name: field_name.to_owned(),
            load_type: LoadTypes::Electricity.name().to_owned(),
            unit: unit.name().to_owned(),
            postprocessing_flags: Vec::new(),
        })
        .collect();
    Results::new(outputs, columns, seconds_per_timestep).expect("well-formed results")
}

/// A component that declares `MODELS_NO_DEVICE`: the shared trait answers zero KPIs and costs for it.
struct Deviceless;
impl ComponentKpis for Deviceless {
    const MODELS_NO_DEVICE: bool = true;
}

/// A grid-share entry appears only for the manager's own Watt dispatch output; another component's output with the
/// same name, or a non-Watt output of the manager, leaves only the ranked participants' priorities.
#[test]
fn a_grid_share_entry_exists_only_when_the_component_has_its_dispatch_output() {
    let fixture = KpiFixture::new(&example());
    let priorities = fixture.ranked_count();
    let field = fixture.dispatch_field();
    let name = fixture.grid_share_name();
    let own_name = fixture.handover.component_name.as_str();

    let results =
        kpi_results(own_name, &[(field, Units::Watt)], vec![vec![-1.0]], fixture.parameters.seconds_per_timestep);
    let run = fixture.run(&results);
    let entries = component_kpi_entries(&fixture.twin, &run, &fixture.source()).expect("KPI entries");
    assert_eq!(entries.len(), priorities + 1);
    assert_eq!(entries[0].name, name);
    assert_eq!(entries[0].unit, Units::Kwh.value());
    assert_eq!(entries[0].tag, Some(KpiTagEnumClass::EnergyManagementSystem));
    assert_eq!(entries[0].description, Some(fixture.handover.component_name.clone()));
    assert_eq!(
        entries[0].source.as_ref().map(|source| source.name.as_str()),
        fixture.twin.wiring.input_sources[0].as_deref()
    );
    assert_eq!(entries[0].name_of_source_component.as_deref(), fixture.twin.wiring.input_sources[0].as_deref());
    assert_eq!(entries[1].source, Some(fixture.source()));
    assert_eq!(entries[1].unit, Units::Any.value());
    assert_eq!(entries[1].value, Some(KpiValue::Integer(0)));
    assert!(entries[1].name.starts_with("Priority for"));

    for (component_name, unit) in [("AnotherComponent", Units::Watt), (own_name, Units::Any)] {
        let results =
            kpi_results(component_name, &[(field, unit)], vec![vec![-1.0]], fixture.parameters.seconds_per_timestep);
        let run = fixture.run(&results);
        let entries = component_kpi_entries(&fixture.twin, &run, &fixture.source()).expect("priority entries");
        assert_eq!(entries.len(), priorities);
        assert!(entries.iter().all(|entry| entry.name.starts_with("Priority for")));
    }
}

/// A constant negative dispatch over a day reports the power times 24 h, because `Series.sum()` times the step
/// length is the energy in joules and 3.6e6 J is one kWh.
#[test]
fn a_constant_grid_draw_over_a_day_is_power_times_twenty_four_hours() {
    let fixture = KpiFixture::new(&example());
    let seconds_per_timestep = fixture.parameters.seconds_per_timestep;
    let steps = usize::try_from(SECONDS_PER_DAY / seconds_per_timestep).expect("whole steps in a day");
    let power_in_watt = 2000.0;
    let results = kpi_results(
        &fixture.handover.component_name,
        &[(fixture.dispatch_field(), Units::Watt)],
        vec![vec![-power_in_watt; steps]],
        seconds_per_timestep,
    );
    let run = fixture.run(&results);
    let entries = component_kpi_entries(&fixture.twin, &run, &fixture.source()).expect("KPI entries");
    let Some(KpiValue::Number(energy_in_kwh)) = &entries[0].value else {
        panic!("a grid-share KPI is a number");
    };
    let expected_in_kwh = power_in_watt * steps as f64 * seconds_per_timestep as f64 / JOULES_PER_KWH;
    assert!((energy_in_kwh - expected_in_kwh).abs() < 1e-12, "{energy_in_kwh} != {expected_in_kwh}");
}

/// A deviceless component costs nothing; the energy manager is not one, and its OPEX maintenance is the CAPEX
/// helper's maintenance for the simulated period.
#[test]
fn a_deviceless_component_costs_nothing_and_the_ems_reports_its_own_costs() {
    let fixture = KpiFixture::new(&example());
    let results =
        kpi_results(&fixture.handover.component_name, &[], Vec::new(), fixture.parameters.seconds_per_timestep);
    let run = fixture.run(&results);
    assert_eq!(Deviceless.get_cost_opex(&run).unwrap(), OpexCostDataClass::get_default_opex_cost_data_class());
    assert_eq!(Deviceless::calc_maintenance_cost(&run).unwrap(), 0.0);
    assert_eq!(run.capital_cost_data::<Deviceless>().unwrap(), CapexCostDataClass::get_default_capex_cost_data_class());

    let opex = fixture.twin.get_cost_opex(&run).expect("the manager's OPEX");
    let capex = run.capital_cost_data::<EmsTwin>().expect("the manager's CAPEX");
    assert_eq!(opex.opex_energy_cost_in_euro, 0.0);
    assert_eq!(opex.loadtype, LoadTypes::Electricity);
    assert_eq!(opex.kpi_tag, Some(KpiTagEnumClass::EnergyManagementSystem));
    assert_eq!(opex.opex_maintenance_cost_in_euro, capex.maintenance_cost_per_simulated_period_in_euro);
    assert_eq!(capex.kpi_tag, Some(KpiTagEnumClass::EnergyManagementSystem));
    assert_ne!(opex, OpexCostDataClass::get_default_opex_cost_data_class());
    assert_ne!(capex, CapexCostDataClass::get_default_capex_cost_data_class());
}

/// CAPEX writes the figures it costs back into the configuration, so a later CAPEX or maintenance call reads them.
#[test]
fn capex_writes_its_figures_back_into_the_configuration() {
    let fixture = KpiFixture::new(&example());
    let mut config = fixture.handover.config.clone();
    let capex = <EmsTwin as ComponentKpis>::get_cost_capex(&mut config, &fixture.parameters).expect("the CAPEX");
    let figures = [
        capex.capex_investment_cost_in_euro,
        capex.device_co2_footprint_in_kg,
        capex.lifetime_in_years,
        capex.maintenance_costs_in_euro_per_year,
        capex.subsidy_as_percentage_of_investment_costs,
    ];
    for (field, figure) in CAPEX_FIELDS.into_iter().zip(figures) {
        assert_eq!(config.f64(field).expect("a written figure"), figure);
    }
    assert_eq!(capex.kpi_tag, Some(KpiTagEnumClass::EnergyManagementSystem));
}

/// The offered participant takes from the grid only the part of its draw a positive offer does not cover; a NaN
/// offer stays NaN, as numpy's clip leaves it, and unequal series lengths refuse as Python does.
#[test]
fn an_offered_participant_takes_from_the_grid_only_what_its_offer_does_not_cover() {
    for (offer, draw) in [(2.0, 5.0), (6.0, 4.0), (-1.0, 4.0)] {
        let expected = py_max(0.0, draw - py_max(0.0, offer));
        let got = offered_participant_grid_draw_in_watt(&[offer], &[draw]).expect("same-length series");
        assert_eq!(got[0], expected);
    }
    let got = offered_participant_grid_draw_in_watt(&[f64::NAN], &[1.0]).expect("a NaN is kept");
    assert!(got[0].is_nan());
    assert_eq!(offered_participant_grid_draw_in_watt(&[1.0], &[1.0, 2.0]).unwrap_err().class_name, "ValueError");
}

/// A dispatch output whose measuring input was removed refuses with Python's `ValueError`, not an empty entry.
#[test]
fn a_dispatch_without_its_measuring_input_refuses_with_python_s_class() {
    let fixture = KpiFixture::new(&changed(|h| remove_input(h, "ElectricalPowerConsumptionFromUTSPConnector")));
    let residents_dispatch =
        example()["dynamic_outputs"][0]["field_name"].as_str().expect("the first grown dispatch output").to_owned();
    let results = kpi_results(
        &fixture.handover.component_name,
        &[(&residents_dispatch, Units::Watt)],
        vec![vec![-1.0]],
        fixture.parameters.seconds_per_timestep,
    );
    let run = fixture.run(&results);
    let refusal = component_kpi_entries(&fixture.twin, &run, &fixture.source()).expect_err("a missing participant");
    assert_eq!(refusal.class_name, "ValueError");
}
