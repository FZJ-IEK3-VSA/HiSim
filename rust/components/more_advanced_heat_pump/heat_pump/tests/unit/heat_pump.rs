//! The heat pump's construction, refusals, cache, state kinds and pure step laws, stated as properties.

use super::*;
use crate::carnot_cop::SourceType;
use crate::hplib::HplibParams;
use crate::seasonal_cop::{ScopApplication, SCOP_ANCHOR_W35_IN_CELSIUS, SCOP_ANCHOR_W55_IN_CELSIUS};
use serde_json::{json, Value};

/// A whole hand-over of the example's Generic air/water machine, with round 10 kW ratings.
const EXAMPLE: &str = include_str!("../data/handover_example.json");

/// A whole hand-over of a Generic brine/water machine in series, calibrated to stated SCOPs 4.1 and 3.0.
const BRINE_SCOP: &str = include_str!("../data/handover_brine_scop.json");

/// A hand-over with configuration fields replaced, otherwise of the recorded shape.
fn handover_with(base: &str, changes: Vec<(&'static str, Value)>) -> Handover {
    let mut document: Value = serde_json::from_str(base).expect("the whole hand-over parses");
    for (field, value) in changes {
        document["config"][field] = value;
    }
    Handover::parse(&document.to_string()).expect("the changed hand-over parses")
}

/// A refusal of a changed configuration, checked against Python's exception class and a message a caller reads.
fn refuse(base: &str, changes: Vec<(&'static str, Value)>, class_name: &str, message_part: &str) -> Refusal {
    let error = HeatPumpTwin::from_handover(&handover_with(base, changes)).expect_err("the configuration is refused");
    assert_eq!(error.class_name, class_name, "{error}");
    assert!(error.message.contains(message_part), "expected {message_part:?} in {}", error.message);
    error
}

/// One hplib parameter field, by the column name the database uses.
fn field(params: &HplibParams, column: &str) -> f64 {
    params.field(column).unwrap_or_else(|| panic!("no field {column}"))
}

/// The example's air/water machine.
fn example_twin() -> HeatPumpTwin {
    HeatPumpTwin::from_handover(&Handover::parse(EXAMPLE).expect("the example hand-over parses"))
        .expect("the example twin builds")
}

/// The brine/water machine with two stated SCOPs.
fn brine_scop_twin() -> HeatPumpTwin {
    HeatPumpTwin::from_handover(&Handover::parse(BRINE_SCOP).expect("the brine hand-over parses"))
        .expect("the brine twin builds")
}

/// A round operating point: 0 °C source and ambient, 45 °C space-heating return, 50 °C hot-water return.
fn example_conditions() -> StepConditions {
    StepConditions {
        source_temperature_in_celsius: 0.0,
        ambient_temperature_in_celsius: 0.0,
        space_heating_return_temperature_in_celsius: 45.0,
        hot_water_return_temperature_in_celsius: 50.0,
        space_heating_set_temperature_in_celsius: None,
        hot_water_supply_set_temperature_in_celsius: Some(60.0),
    }
}

/// Catches a lost declared port, a nonzero starting state or a calibration none was stated.
#[test]
fn the_example_handover_builds_the_declared_ports_and_initial_state() {
    let twin = example_twin();
    assert_eq!(twin.heatpump.params.group_id, 1.0);
    assert_eq!(twin.heatpump.source_type, SourceType::Air);
    assert_eq!(twin.heatpump.delta_t, PythonNumber::int(5));
    assert_eq!(twin.heatpump.params.cp, 4200.0); // source: hplib 1.9 `simulate`: water cp = 4200 J/(kg K)
    assert_eq!(twin.m_dot_ref, Some(0.333));
    assert_eq!(twin.fixed_flow_design_flow, Some(0.333));
    assert_eq!(twin.electrical_input_power_brine_pump_in_watt, 0.0);
    assert_eq!(twin.specific_heat_capacity_of_primary_fluid, Some(0.0));
    assert_eq!(twin.rod_rated_electrical_power_in_watt, 10_000.0);
    assert_eq!(twin.scop_calibration.factor(35.0), 1.0);
    assert_eq!(twin.seconds_per_timestep, 900);
    assert_eq!(twin.state.current, initial_state());
    assert!(twin.parallel_storage);
    assert!(twin.dhw_inputs.is_some());
    assert!(twin.dhw_outputs.is_some());
    assert!(twin.primary_outputs.is_none());
    assert!(twin.space_heating_set_temperature.is_none());
    let state = twin.get_state();
    assert_eq!(state.len(), 2 * HeatPumpState::FIELDS.len() + 1);
    assert!(state.contains(&(DELTA_T_PATH.to_string(), StateValue::Int(5))));
}

/// Catches a generic fit whose reference powers no longer deliver the rated 10 kW at hplib's A-7/W52 point.
#[test]
fn a_generic_fit_delivers_the_stated_full_load_at_its_reference_point() {
    let twin = example_twin();
    let params = twin.heatpump.params;
    assert!(params.cop_ref > 1.0);
    assert_eq!(params.p_el_ref, params.p_th_ref / params.cop_ref);
    // At A-7/W52 the return is 47 °C and hplib's 5 K lift gives a 52 °C outlet.
    let (source, return_temperature, ambient) = (-7.0, 47.0, -7.0); // source: hplib 1.9 A-7/W52
    let results =
        twin.heatpump.hplib_simulate(source, return_temperature, ambient, 1, 0.0).expect("the reference point");
    assert_eq!(results.outlet_temperature_in_celsius, 52.0);
    assert_eq!(results.cop, params.cop_ref);
    assert_eq!(results.thermal_power_in_watt, results.electrical_power_in_watt * results.cop);
    assert!((results.thermal_power_in_watt - 10_000.0).abs() < 1e-3, "{} W", results.thermal_power_in_watt);
    assert_eq!(results.mass_flow_in_kg_per_second, (results.thermal_power_in_watt / (5.0 * params.cp)).abs());
}

/// Catches a lost primary circuit or a calibration that misses either stated SCOP.
#[test]
fn a_brine_machine_calibrates_to_both_stated_scops() {
    let twin = brine_scop_twin();
    assert_eq!(twin.heatpump.params.group_id, 2.0);
    assert_eq!(twin.heatpump.source_type, SourceType::Brine);
    assert_eq!(twin.heatpump.delta_t, PythonNumber::int(5));
    assert_eq!(twin.heatpump.params.cp, 4200.0); // source: hplib 1.9 `simulate`: water cp = 4200 J/(kg K)
    assert_eq!(twin.m_dot_ref, Some(0.333));
    assert_eq!(twin.fixed_flow_design_flow, Some(0.333));
    assert_eq!(twin.electrical_input_power_brine_pump_in_watt, 150.0);
    assert_eq!(twin.specific_heat_capacity_of_primary_fluid, Some(3976.8)); // source: `hisim/hydronics.py` brine cp
    assert_eq!(twin.rod_rated_electrical_power_in_watt, 9_000.0);
    assert_eq!(twin.seconds_per_timestep, 900);
    assert_eq!(twin.state.current, initial_state());
    assert!(!twin.parallel_storage);
    assert!(twin.primary_outputs.is_some());
    assert!(twin.space_heating_set_temperature.is_some());

    // A solved pair holds its two factors at the anchors, interpolates halfway and holds outside them.
    assert_ne!(twin.scop_calibration, ScopCalibration::default());
    let w35_factor = twin.scop_calibration.factor(SCOP_ANCHOR_W35_IN_CELSIUS);
    let w55_factor = twin.scop_calibration.factor(SCOP_ANCHOR_W55_IN_CELSIUS);
    assert_ne!(w35_factor, w55_factor);
    assert_eq!(twin.scop_calibration.factor(SCOP_ANCHOR_W35_IN_CELSIUS - 10.0), w35_factor);
    assert_eq!(twin.scop_calibration.factor(SCOP_ANCHOR_W55_IN_CELSIUS + 10.0), w55_factor);
    let middle = (SCOP_ANCHOR_W35_IN_CELSIUS + SCOP_ANCHOR_W55_IN_CELSIUS) / 2.0;
    assert!((twin.scop_calibration.factor(middle) - (w35_factor + w55_factor) / 2.0).abs() < 1e-12);

    let rated_w35 = StandardizedSeasonalCop::of(&twin.heatpump, ScopApplication::W35, Some(&twin.scop_calibration))
        .expect("the W35 rating");
    let rated_w55 = StandardizedSeasonalCop::of(&twin.heatpump, ScopApplication::W55, Some(&twin.scop_calibration))
        .expect("the W55 rating");
    assert!((rated_w35 - 4.1).abs() < 1e-3, "W35 {rated_w35}");
    assert!((rated_w55 - 3.0).abs() < 1e-3, "W55 {rated_w55}");
}

/// Catches named models being fitted as Generic, or an empty database cell not becoming Python's NaN.
#[test]
fn named_models_read_their_first_database_row() {
    let air = handover_with(EXAMPLE, vec![("model", json!("i-SHWAK V4 06"))]);
    let air_twin = HeatPumpTwin::from_handover(&air).expect("the named air machine builds");
    let air_params = &air_twin.heatpump.params;
    assert_eq!(field(air_params, "Group"), 1.0); // source: hplib 1.9 database, i-SHWAK V4 06
    assert_eq!(field(air_params, "P_el_h_ref [W]"), 2866.0); // source: hplib 1.9 database, i-SHWAK V4 06
    assert_eq!(field(air_params, "P_th_h_ref [W]"), 4500.0); // source: hplib 1.9 database, i-SHWAK V4 06
    assert_eq!(field(air_params, "COP_ref"), 1.57); // source: hplib 1.9 database, i-SHWAK V4 06
    assert_eq!(field(air_params, "p1_P_el_h [1/°C]"), 255.16615195455165); // source: hplib 1.9 database, i-SHWAK V4 06
    assert_eq!(field(air_params, "P_th_c_ref [W]"), 5070.0); // source: hplib 1.9 database, i-SHWAK V4 06
    assert!(field(air_params, "EER_ref").is_nan());
    assert_eq!(air_twin.heatpump.source_type, SourceType::Air);
    assert!(air_twin.primary_outputs.is_none());
    assert_eq!(air_twin.scop_calibration.factor(35.0), 1.0);

    let brine = handover_with(
        BRINE_SCOP,
        vec![
            ("model", json!("Bosch Compress 6000 10 LW")),
            ("standardized_scop_en14825_w35", Value::Null),
            ("standardized_scop_en14825_w55", Value::Null),
        ],
    );
    let brine_twin = HeatPumpTwin::from_handover(&brine).expect("the named brine machine builds");
    let brine_params = &brine_twin.heatpump.params;
    assert_eq!(field(brine_params, "Group"), 5.0); // source: hplib 1.9 database, Bosch Compress 6000 10 LW
    assert_eq!(field(brine_params, "P_el_h_ref [W]"), 3010.0); // source: hplib 1.9 database, Bosch Compress 6000 10 LW
    assert_eq!(field(brine_params, "P_th_h_ref [W]"), 9300.0); // source: hplib 1.9 database, Bosch Compress 6000 10 LW
    assert_eq!(field(brine_params, "COP_ref"), 3.09); // source: hplib 1.9 database, Bosch Compress 6000 10 LW
    assert_eq!(field(brine_params, "p1_P_el_h [1/°C]"), -0.0173928734034399); // source: hplib 1.9 CSV
    for column in ["P_th_c_ref [W]", "EER_ref", "p1_EER [-]", "p1_P_el_c [1/°C]"] {
        assert!(field(brine_params, column).is_nan(), "{column} is an empty database cell");
    }
    assert_eq!(brine_twin.heatpump.source_type, SourceType::Brine);
    assert!(brine_twin.primary_outputs.is_some());
    assert_eq!(brine_twin.scop_calibration.factor(35.0), 1.0);
}

/// Catches a constructor check that accepts a bad configuration or raises a class or message Python does not use.
#[test]
fn the_constructors_configuration_checks_refuse_with_python_classes() {
    for power in [json!(0.5), json!(0.0), json!(-1.0), Value::Null] {
        refuse(
            EXAMPLE,
            vec![("set_thermal_output_power_in_watt", power)],
            "ValueError",
            "set_thermal_output_power_in_watt must be a finite power",
        );
    }
    refuse(
        EXAMPLE,
        vec![("heating_reference_temperature_in_celsius", Value::Null)],
        "ValueError",
        "cannot convert float NaN to integer in heating_reference_temperature_in_celsius",
    );
    refuse(
        EXAMPLE,
        vec![("flow_temperature_in_celsius", Value::Null)],
        "ValueError",
        "cannot convert float NaN to integer in flow_temperature_in_celsius",
    );
    refuse(
        EXAMPLE,
        vec![("massflow_nominal_secondary_side_in_kg_per_s", json!(-1.0))],
        "ValueError",
        "must be a finite mass flow of at least 0 kg/s",
    );
    refuse(
        EXAMPLE,
        vec![("massflow_nominal_secondary_side_in_kg_per_s", Value::Null)],
        "ValueError",
        "must be a finite mass flow of at least 0 kg/s",
    );
    for position in ["SERIES", "NO_STORAGE"] {
        refuse(
            EXAMPLE,
            vec![
                ("position_hot_water_storage_in_system", json!(position)),
                ("massflow_nominal_secondary_side_in_kg_per_s", json!(0.0)),
            ],
            "ValueError",
            "without parallel hot water storage",
        );
    }
    refuse(
        EXAMPLE,
        vec![("minimum_running_time_in_seconds", json!(-1.0))],
        "ValueError",
        "minimum_running_time_in_seconds must be a finite time of at least 0 s",
    );
    refuse(
        EXAMPLE,
        vec![("minimum_idle_time_in_seconds", json!(-1.0))],
        "ValueError",
        "minimum_idle_time_in_seconds must be a finite time of at least 0 s",
    );
    for rating in [json!(-1.0), Value::Null] {
        refuse(
            EXAMPLE,
            vec![("heating_rod_rated_electrical_power_in_watt", rating)],
            "ValueError",
            "rated electrical power must be a finite number of watts",
        );
    }
    refuse(
        EXAMPLE,
        vec![("position_hot_water_storage_in_system", json!("UNKNOWN"))],
        "ValueError",
        "names no member of PositionHotWaterStorageInSystemSetup",
    );
    refuse(EXAMPLE, vec![("model", json!("NoSuchModel"))], "IndexError", "index 0 is out of bounds");
    refuse(EXAMPLE, vec![("group_id", json!(7))], "IndexError", "index 0 is out of bounds");
    let low_cop = refuse(
        EXAMPLE,
        vec![("heating_reference_temperature_in_celsius", json!(-30)), ("flow_temperature_in_celsius", json!(20))],
        "ValueError",
        "COP too low! Increase t_in or decrease t_out.",
    );
    assert_eq!(low_cop.message, "COP too low! Increase t_in or decrease t_out.");
    let nan = python_int(f64::NAN, "a temperature").expect_err("NaN");
    assert_eq!(nan.class_name, "ValueError");
    assert!(nan.message.contains("cannot convert float NaN to integer in a temperature"));
    let infinity = python_int(f64::INFINITY, "a temperature").expect_err("infinity");
    assert_eq!(infinity.class_name, "OverflowError");
    assert!(infinity.message.contains("cannot convert float infinity to integer in a temperature"));
}

/// Catches a heat-source mismatch that is silently defaulted or refused with a class other than Python's `KeyError`.
#[test]
fn heat_source_mismatches_refuse_with_key_error() {
    let fluid = "HP modell does not fit to heat source in config!";
    let passive = "does not support passive cooling with brine";
    let air_pump = "does not support electrical input power for brine pump";
    let need_cp = "need config parameter specific_heat_capacity_of_primary_fluid";
    let need_pump = "need config parameter electrical_input_power_brine_pump_in_watt";
    refuse(EXAMPLE, vec![("fluid_primary_side", json!("brine"))], "KeyError", fluid);
    refuse(EXAMPLE, vec![("passive_cooling_with_brine", json!(true))], "KeyError", passive);
    refuse(EXAMPLE, vec![("electrical_input_power_brine_pump_in_watt", json!(150.0))], "KeyError", air_pump);
    refuse(BRINE_SCOP, vec![("fluid_primary_side", json!("air"))], "KeyError", fluid);
    refuse(BRINE_SCOP, vec![("specific_heat_capacity_of_primary_fluid", json!(0.0))], "KeyError", need_cp);
    refuse(BRINE_SCOP, vec![("electrical_input_power_brine_pump_in_watt", Value::Null)], "KeyError", need_pump);
    let water = vec![
        ("group_id", json!(3)),
        ("fluid_primary_side", json!("water")),
        ("electrical_input_power_brine_pump_in_watt", json!(150.0)),
        ("specific_heat_capacity_of_primary_fluid", json!(3976.8)),
    ];
    let mismatched: Vec<_> = water
        .clone()
        .into_iter()
        .map(|(name, value)| (name, if name == "fluid_primary_side" { json!("air") } else { value }))
        .collect();
    refuse(EXAMPLE, mismatched, "KeyError", fluid);
    let no_pump: Vec<_> = water
        .into_iter()
        .map(|(name, value)| {
            (name, if name == "electrical_input_power_brine_pump_in_watt" { Value::Null } else { value })
        })
        .collect();
    refuse(EXAMPLE, no_pump, "KeyError", need_pump);
    refuse(EXAMPLE, vec![("group_id", json!(4)), ("fluid_primary_side", json!("brine"))], "KeyError", fluid);
    refuse(
        EXAMPLE,
        vec![
            ("group_id", json!(5)),
            ("fluid_primary_side", json!("brine")),
            ("specific_heat_capacity_of_primary_fluid", json!(0.0)),
            ("electrical_input_power_brine_pump_in_watt", json!(150.0)),
        ],
        "KeyError",
        need_cp,
    );
    refuse(EXAMPLE, vec![("group_id", json!(6)), ("fluid_primary_side", json!("water"))], "KeyError", need_pump);
}

/// Catches a stated SCOP outside its range, W55 above W35, or a group or solve refusing with the wrong class/message.
#[test]
fn scop_configurations_refuse_with_python_classes() {
    for w35 in [1.0, 10.1] {
        refuse(
            EXAMPLE,
            vec![("standardized_scop_en14825_w35", json!(w35))],
            "ValueError",
            "a standardised SCOP is above 1 and at most 10",
        );
    }
    refuse(
        EXAMPLE,
        vec![("standardized_scop_en14825_w35", json!(3.0)), ("standardized_scop_en14825_w55", json!(4.0))],
        "ConfigurationRefusedError",
        "is above the W35 SCOP",
    );
    refuse(
        EXAMPLE,
        vec![
            ("group_id", json!(3)),
            ("fluid_primary_side", json!("water")),
            ("electrical_input_power_brine_pump_in_watt", json!(150.0)),
            ("standardized_scop_en14825_w35", json!(4.1)),
        ],
        "ValueError",
        "calibrates air/water",
    );
    refuse(
        EXAMPLE,
        vec![("standardized_scop_en14825_w35", json!(4.1)), ("standardized_scop_en14825_w55", json!(1.01))],
        "ValueError",
        "cannot be met",
    );
}

/// Catches one of the five unreachable SCOP branches returning a factor instead of naming the impossible rating.
#[test]
fn every_unreachable_scop_branch_refuses_with_value_error() {
    let heatpump = example_twin().heatpump.clone();
    let cases = [
        ((Some(0.5), None), "would need a factor below"),
        ((Some(5_000.0), None), "above 1000"),
        ((Some(5_000.0), Some(4_000.0)), "above 1000"),
        ((Some(2.0), Some(1_000.0)), "with W35 at 2"),
        ((Some(1.01), Some(1.001)), "with W35 at 1.01"),
    ];
    for ((w35, w55), branch) in cases {
        let error = ScopCalibration::of(&heatpump, w35, w55, "the Carnot-efficiency COP")
            .expect_err("the stated SCOP cannot be met");
        assert_eq!(error.class_name, "ValueError", "{error}");
        assert!(error.message.contains("cannot be met"), "{branch}: {}", error.message);
        assert!(error.message.contains(branch), "{}", error.message);
    }
}

/// Catches a cache key that includes the minimal power or omits the temperature, mode or operation-mode parts.
#[test]
fn the_hplib_cache_key_omits_the_minimal_power() {
    let mut twin = example_twin();
    let conditions = example_conditions();
    let first = twin.hplib_result(&conditions, 45.0, 1, HEATING_BUILDING_OPERATION_MODE, 0.0).expect("hplib answers");
    let second =
        twin.hplib_result(&conditions, 45.0, 1, HEATING_BUILDING_OPERATION_MODE, 15_000.0).expect("the cached answer");
    assert_eq!(first, second, "the cached answer is the one computed first");
    assert_eq!(twin.calculation_cache.len(), 1);
    assert!(twin.calculation_cache.contains_key(&(
        0.0_f64.to_bits(),
        45.0_f64.to_bits(),
        0.0_f64.to_bits(),
        1,
        HEATING_BUILDING_OPERATION_MODE
    )));
    twin.hplib_result(&conditions, 45.0, 1, POWER_RANGE_OPERATION_MODE, 0.0).expect("another operation mode");
    assert_eq!(twin.calculation_cache.len(), 2, "the operation mode is part of the key");

    // A fresh twin asks hplib with the 15 kW demand. A regulated compressor raises its output to
    // min(demand, P_el_ref * hplib's COP), the most its full-load electricity can carry.
    let mut other = example_twin();
    let hplib = other.heatpump.hplib_simulate(0.0, 45.0, 0.0, 1, 0.0).expect("hplib answers");
    assert!(hplib.cop > 1.0);
    let capacity = other.heatpump.p_el_ref() * hplib.cop;
    let with_minimum =
        other.hplib_result(&conditions, 45.0, 1, HEATING_BUILDING_OPERATION_MODE, 15_000.0).expect("hplib answers");
    assert!(first.thermal_power_in_watt < 15_000.0);
    assert_eq!(with_minimum.thermal_power_in_watt, 15_000.0_f64.min(capacity));
    assert!(with_minimum.thermal_power_in_watt > first.thermal_power_in_watt);
    assert!(with_minimum.thermal_power_in_watt <= 15_000.0);
}

/// Catches a return off the 0.1 K grid using one grid point's answer or interpolating only some of the six fields.
#[test]
fn the_return_temperature_is_interpolated_field_by_field() {
    let mut twin = example_twin();
    let conditions = example_conditions();
    let lower = twin.hplib_result(&conditions, 45.0, 1, HEATING_BUILDING_OPERATION_MODE, 0.0).expect("hplib answers");
    let upper = twin.hplib_result(&conditions, 45.1, 1, HEATING_BUILDING_OPERATION_MODE, 0.0).expect("hplib answers");
    let between =
        twin.hplib_result(&conditions, 45.04, 1, HEATING_BUILDING_OPERATION_MODE, 0.0).expect("hplib answers");
    // 45.04 °C is 40 % of the way from 45.0 to 45.1; the code computes the share on the 0.1 K grid.
    let cells_per_kelvin = 1.0 / HPLIB_GRID_IN_KELVIN;
    let share = 45.04 * cells_per_kelvin - 450.0;
    assert!((share - 0.4).abs() < 1e-12, "{share}");
    let interpolated = |low: f64, high: f64| low + share * (high - low);
    assert_eq!(
        between.outlet_temperature_in_celsius,
        interpolated(lower.outlet_temperature_in_celsius, upper.outlet_temperature_in_celsius)
    );
    assert_eq!(
        between.mass_flow_in_kg_per_second,
        interpolated(lower.mass_flow_in_kg_per_second, upper.mass_flow_in_kg_per_second)
    );
    assert_eq!(between.thermal_power_in_watt, interpolated(lower.thermal_power_in_watt, upper.thermal_power_in_watt));
    assert_eq!(
        between.electrical_power_in_watt,
        interpolated(lower.electrical_power_in_watt, upper.electrical_power_in_watt)
    );
    assert_eq!(between.cop, interpolated(lower.cop, upper.cop));
    assert_eq!(between.eer, interpolated(lower.eer, upper.eer));
    assert_eq!(twin.calculation_cache.len(), 2, "both grid points are cached");
    let again =
        twin.hplib_result(&conditions, 45.04, 1, HEATING_BUILDING_OPERATION_MODE, 0.0).expect("the same interpolation");
    assert_eq!(again, between);
    assert_eq!(twin.calculation_cache.len(), 2, "an interpolated point adds no cache entry");
}

/// Catches a save or restore that touches hplib's lift, which lives outside the state dataclass.
#[test]
fn save_and_restore_leave_the_lift_alone() {
    let mut twin = example_twin();
    twin.state.current.time_on_heating = 900;
    twin.heatpump.delta_t = PythonNumber::float(4.5);
    twin.save_state();
    twin.state.current.time_on_heating = 1800;
    twin.heatpump.delta_t = PythonNumber::float(3.0);
    twin.restore_state();
    assert_eq!(twin.state.current.time_on_heating, 900);
    assert_eq!(twin.heatpump.delta_t, PythonNumber::float(3.0));
    assert!(twin.get_state().contains(&(DELTA_T_PATH.to_string(), StateValue::Float(3.0))));
}

/// Catches a snapshot that changes an int field to a float, drops the lift's own path or accepts a boolean.
#[test]
fn the_state_paths_hold_pythons_kinds() {
    let mut twin = example_twin();
    let entry = |twin: &HeatPumpTwin, path: &str| {
        twin.get_state().into_iter().find(|(name, _)| name == path).map(|(_, value)| value)
    };
    assert_eq!(entry(&twin, "state.time_on_heating"), Some(StateValue::Int(0)));
    assert_eq!(entry(&twin, "state.on_off_previous"), Some(StateValue::Float(0.0)));
    assert_eq!(entry(&twin, DELTA_T_PATH), Some(StateValue::Int(5)));
    twin.set_state("state.time_on_heating", &StateValue::Int(600)).expect("an int field");
    twin.set_state(DELTA_T_PATH, &StateValue::Float(4.0)).expect("a number");
    twin.set_state("state.unknown_field", &StateValue::Int(1)).expect("ignored");
    assert_eq!(twin.state.current.time_on_heating, 600);
    assert_eq!(twin.heatpump.delta_t, PythonNumber::float(4.0));
    assert_eq!(entry(&twin, DELTA_T_PATH), Some(StateValue::Float(4.0)));

    twin.set_state(DELTA_T_PATH, &StateValue::Int(5)).expect("an int lift");
    assert_eq!(entry(&twin, DELTA_T_PATH), Some(StateValue::Int(5)));
    let bad_int_field = twin.set_state("state.time_on_heating", &StateValue::Bool(true)).expect_err("a boolean");
    assert_eq!(bad_int_field.class_name, "ValueError");
    assert!(bad_int_field.message.contains("should be Int"), "{}", bad_int_field.message);
    let bad_lift = twin.set_state(DELTA_T_PATH, &StateValue::Bool(true)).expect_err("a boolean");
    assert_eq!(bad_lift.class_name, "ValueError");
    assert!(bad_lift.message.contains("should be Float"), "{}", bad_lift.message);
}

/// Catches timers that accumulate the wrong mode, fail to reset the other two or accept an unknown mode.
#[test]
fn mode_timers_grow_and_restart() {
    let timers = RunTimers { time_on_heating_in_seconds: 600, time_on_cooling_in_seconds: 30, time_off_in_seconds: 10 };
    for on_off in [1.0, 2.0] {
        assert_eq!(
            advanced_run_timers(on_off, &timers, 60).expect("a known mode"),
            RunTimers { time_on_heating_in_seconds: 660, time_on_cooling_in_seconds: 0, time_off_in_seconds: 0 }
        );
    }
    assert_eq!(
        advanced_run_timers(-1.0, &timers, 60).expect("cooling"),
        RunTimers { time_on_heating_in_seconds: 0, time_on_cooling_in_seconds: 90, time_off_in_seconds: 0 }
    );
    assert_eq!(
        advanced_run_timers(0.0, &timers, 60).expect("off"),
        RunTimers { time_on_heating_in_seconds: 0, time_on_cooling_in_seconds: 0, time_off_in_seconds: 70 }
    );
    for on_off in [0.5, f64::NAN] {
        let error = advanced_run_timers(on_off, &timers, 60).expect_err("an unknown mode");
        assert_eq!(error.class_name, "ValueError", "{on_off}");
        assert_eq!(error.message, "Unknown mode for Advanced HPLib On_Off.");
    }
}

/// Catches minimum running/idle times that block a mode Python lets through or let a mode end too early.
#[test]
fn a_minimum_running_time_keeps_the_mode() {
    let running = RunTimers { time_on_heating_in_seconds: 300, time_on_cooling_in_seconds: 0, time_off_in_seconds: 0 };
    assert_eq!(on_off_after_minimum_times(0.0, 1.0, &running, 600.0, 600.0), 1.0);
    assert_eq!(on_off_after_minimum_times(2.0, 1.0, &running, 600.0, 600.0), 2.0);
    assert_eq!(on_off_after_minimum_times(0.0, 2.0, &running, 600.0, 600.0), 2.0);
    let finished = RunTimers { time_on_heating_in_seconds: 600, time_on_cooling_in_seconds: 0, time_off_in_seconds: 0 };
    assert_eq!(on_off_after_minimum_times(0.0, 1.0, &finished, 600.0, 600.0), 0.0);

    let cooling = RunTimers { time_on_heating_in_seconds: 0, time_on_cooling_in_seconds: 300, time_off_in_seconds: 0 };
    assert_eq!(on_off_after_minimum_times(1.0, -1.0, &cooling, 600.0, 600.0), -1.0);
    let idle = RunTimers { time_on_heating_in_seconds: 0, time_on_cooling_in_seconds: 0, time_off_in_seconds: 300 };
    assert_eq!(on_off_after_minimum_times(1.0, 0.0, &idle, 600.0, 600.0), 0.0);
    let idle_finished =
        RunTimers { time_on_heating_in_seconds: 0, time_on_cooling_in_seconds: 0, time_off_in_seconds: 600 };
    assert_eq!(on_off_after_minimum_times(1.0, 0.0, &idle_finished, 600.0, 600.0), 1.0);
    // NaN fails every equality in Python's chain, so no minimum-time branch is taken.
    assert_eq!(on_off_after_minimum_times(2.0, f64::NAN, &running, 600.0, 600.0), 2.0);
}

/// Catches a zero part load being published as heating, or a NaN ratio being silently turned into off.
#[test]
fn a_ratio_of_zero_publishes_as_off() {
    assert_eq!(published_mode(1.0, 0.0), 0.0);
    assert_eq!(published_mode(1.0, -0.0), 0.0);
    assert_eq!(published_mode(1.0, 0.3), 1.0);
    assert_eq!(published_mode(2.0, 0.0), 2.0);
    assert_eq!(published_mode(-1.0, 0.0), -1.0);
    assert_eq!(published_mode(1.0, f64::NAN), 1.0);
}

/// Catches a start-up ramp that overshoots its target, uses another time constant or mishandles an infinite time.
#[test]
fn the_start_up_ramp_grows_towards_the_target() {
    // 0.5 kg/s over a 10 K lift carries 0.5 * 4180 * 10 = 20 900 W; the ramp multiplies it by
    // 1 - exp(-t / 360 s), so the supply rises from 30 °C towards 40 °C, never crossing it.
    let cp = hydronics::WATER_SPECIFIC_HEAT_J_PER_KG_K; // source: `hisim/hydronics.py` water cp = 4180 J/(kg K)
    let tau = START_UP_TIME_CONSTANT_IN_SECONDS; // source: `heat_pump.py` start-up time constant = 360 s
    assert_eq!(cp, 4180.0); // source: `hisim/hydronics.py` `WATER_SPECIFIC_HEAT_J_PER_KG_K`
    assert_eq!(tau, 360.0); // source: `heat_pump.py` `START_UP_TIME_CONSTANT_IN_SECONDS`
    let supply_at = |seconds: f64| fixed_flow_operating_point(0.5, 30.0, 10.0, 0.0, seconds).1;
    let (flow, at_start) = fixed_flow_operating_point(0.5, 30.0, 10.0, 0.0, 0.0);
    assert_eq!(flow, 0.5);
    assert_eq!(at_start, 30.0);
    let half_time = tau * 2.0_f64.ln();
    assert!((supply_at(half_time) - 35.0).abs() < 1e-12, "{}", supply_at(half_time));
    let long_run = supply_at(10.0 * tau);
    assert!(long_run > 39.99 && long_run < 40.0, "{long_run}");
    assert_eq!(supply_at(f64::INFINITY), 40.0);
    assert!(supply_at(f64::NAN).is_nan(), "math.exp(NaN) is NaN");
    assert_eq!(fixed_flow_operating_point(0.0, 30.0, 10.0, 0.0, tau).1, 30.0);
}

/// Catches step energies that do not use W·s / 3600 or cumulative totals that are not the sum of their steps.
#[test]
fn energy_totals_are_the_sum_of_their_steps() {
    assert_eq!(hydronics::JOULES_PER_WATT_HOUR, 3.6e3); // source: `hisim/hydronics.py` J per Wh
    let conditions = example_conditions();
    let mut operation = HeatPumpOperation::idle(&conditions);
    operation.thermal_power_space_heating_in_watt = 2_000.0;
    operation.thermal_power_hot_water_in_watt = 1_000.0;
    operation.electrical_power_space_heating_in_watt = 500.0;
    operation.electrical_power_hot_water_in_watt = 250.0;
    operation.electrical_power_brine_pump_in_watt = 50.0;
    operation.electrical_power_heating_rod_in_watt = 100.0;

    let mut state = initial_state();
    state.cumulative_thermal_energy_tot_in_watt_hour = 100.0;
    state.cumulative_thermal_energy_space_heating_in_watt_hour = 10.0;
    state.cumulative_thermal_energy_dhw_in_watt_hour = 5.0;
    state.cumulative_electrical_energy_tot_in_watt_hour = 20.0;
    state.cumulative_electrical_energy_space_heating_in_watt_hour = 4.0;
    state.cumulative_electrical_energy_dhw_in_watt_hour = 2.0;
    let totals = stepped_energy_totals(&operation, &state, 900);
    // 900 s is a quarter of an hour: 3000 W gives 750 Wh, 900 W of electricity gives 225 Wh.
    assert_eq!(totals.thermal_total_in_watt_hour, 750.0);
    assert_eq!(totals.thermal_space_heating_in_watt_hour, 500.0);
    assert_eq!(totals.thermal_hot_water_in_watt_hour, 250.0);
    assert_eq!(totals.electrical_total_in_watt_hour, 225.0);
    assert_eq!(totals.electrical_space_heating_in_watt_hour, 125.0);
    assert_eq!(totals.electrical_hot_water_in_watt_hour, 62.5);
    assert_eq!(totals.cumulative_thermal_total_in_watt_hour, 850.0);
    assert_eq!(totals.cumulative_thermal_space_heating_in_watt_hour, 510.0);
    assert_eq!(totals.cumulative_thermal_hot_water_in_watt_hour, 255.0);
    assert_eq!(totals.cumulative_electrical_total_in_watt_hour, 245.0);
    assert_eq!(totals.cumulative_electrical_space_heating_in_watt_hour, 129.0);
    assert_eq!(totals.cumulative_electrical_hot_water_in_watt_hour, 64.5);

    // Cooling heat is negative in the step but positive in a cumulative total.
    let empty = initial_state();
    operation.thermal_power_space_heating_in_watt = -2_000.0;
    operation.thermal_power_hot_water_in_watt = 0.0;
    let cooling = stepped_energy_totals(&operation, &empty, 900);
    assert_eq!(cooling.thermal_total_in_watt_hour, -500.0);
    assert_eq!(cooling.cumulative_thermal_total_in_watt_hour, 500.0);
}

/// Catches minimum-load electricity that scales past full load, is nonzero at zero demand or accepts a negative input.
#[test]
fn minimum_load_electricity_scales_with_the_demand_and_clamps_at_full_load() {
    assert_eq!(minimum_load_electrical_power_in_watt(2_000.0, 8_000.0, 0.0).expect("zero"), 0.0);
    assert_eq!(minimum_load_electrical_power_in_watt(2_000.0, 8_000.0, 4_000.0).expect("half"), 1_000.0);
    assert_eq!(minimum_load_electrical_power_in_watt(2_000.0, 8_000.0, 8_000.0).expect("full"), 2_000.0);
    assert_eq!(minimum_load_electrical_power_in_watt(2_000.0, 8_000.0, 12_000.0).expect("clamped"), 2_000.0);
    assert_eq!(minimum_load_electrical_power_in_watt(2_000.0, 0.0, 4_000.0).expect("no heat"), 2_000.0);
    let error = minimum_load_electrical_power_in_watt(-1.0, 8_000.0, 0.0).expect_err("a negative input");
    assert_eq!(error.class_name, "ValueError");
    assert!(error.message.contains("must not be negative"), "{}", error.message);
}

/// Catches cooling electricity with the wrong sign or a non-positive/NaN EER being accepted instead of refused.
#[test]
fn active_cooling_electricity_is_heat_over_eer() {
    assert_eq!(active_cooling_electrical_power_in_watt(-3_000.0, 3.0).expect("a positive EER"), 1_000.0);
    assert_eq!(active_cooling_electrical_power_in_watt(0.0, 3.0).expect("a positive EER"), 0.0);
    for eer in [0.0, -0.0, -1.0, f64::NAN] {
        let error = active_cooling_electrical_power_in_watt(-3_000.0, eer).expect_err("a bad EER");
        assert_eq!(error.class_name, "ValueError", "{eer}");
        assert!(error.message.contains("energy efficiency ratio above 0"), "{eer}: {}", error.message);
    }
}

/// Catches a part-load ratio outside 0 to 1 or a NaN slipping through an inverted comparison.
#[test]
fn a_part_load_ratio_is_a_fraction_from_zero_to_one() {
    assert_eq!(validated_ratio(0.0, "a ratio").expect("zero"), 0.0);
    assert_eq!(validated_ratio(0.5, "a ratio").expect("half"), 0.5);
    assert_eq!(validated_ratio(1.0, "a ratio").expect("one"), 1.0);
    assert_eq!(validated_ratio(-0.0, "a ratio").expect("negative zero").to_bits(), (-0.0_f64).to_bits());
    for ratio in [-1.0, 1.1, f64::INFINITY, f64::NAN] {
        let error = validated_ratio(ratio, "a ratio").expect_err("an invalid ratio");
        assert_eq!(error.class_name, "ValueError", "{ratio}");
        assert!(error.message.contains("a part-load ratio is a fraction from 0 to 1"), "{ratio}: {}", error.message);
    }
}

/// Catches a switch counter that counts a step in the same mode or forgets the off-to-on transition.
#[test]
fn switch_counters_count_only_changes_into_a_mode() {
    let mut state = initial_state();
    state.counter_switch_space_heating = 3;
    state.counter_switch_dhw = 4;
    state.counter_onoff = 5;
    assert_eq!(switch_counters(1.0, &state), HeatPumpSwitchCounters { space_heating: 4, hot_water: 4, on_off: 6 });
    assert_eq!(switch_counters(2.0, &state), HeatPumpSwitchCounters { space_heating: 3, hot_water: 5, on_off: 6 });
    assert_eq!(switch_counters(0.0, &state), HeatPumpSwitchCounters { space_heating: 3, hot_water: 4, on_off: 5 });
    state.published_on_off_previous = 1.0;
    assert_eq!(switch_counters(1.0, &state), HeatPumpSwitchCounters { space_heating: 3, hot_water: 4, on_off: 5 });
}
