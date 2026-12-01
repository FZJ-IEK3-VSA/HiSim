//! Unit tests of the laws the collector's step uses, as properties a reader can check.
//!
//! Agreement with Python is the harness's question. These tests state the laws of the efficiency curve, the solved
//! lift, the pump's sizing, the energy of one step and the part-load refusal, with round inputs and expected values
//! worked out here from those laws.

use hisim_component::{Component, Handover, Outputs, SimulationParameters, StateValue, Step};
use hisim_hydronics::engine::WATER_SPECIFIC_HEAT_J_PER_KG_K;

use crate::solar_thermal_system::{
    thermal_energy_output_wh, FlatPlateCollectorCurve, HeatRequest, LiftRequest, SolarThermalSystemConfig,
    SolarThermalSystemConstruction, StagnationRequest,
};
use crate::SolarThermalSystemTwin;

/// The flat-plate preset's curve, with round coefficients.
fn curve() -> FlatPlateCollectorCurve {
    FlatPlateCollectorCurve {
        eta_0: 0.78,
        a_1_in_watt_per_m2_per_kelvin: 3.2,
        a_2_in_watt_per_m2_per_kelvin_squared: 0.015,
    }
}

/// The realized flat-plate configuration for a single apartment, with a new pump and 4 m² of collector.
fn config() -> SolarThermalSystemConfig {
    SolarThermalSystemConfig {
        azimuth: 180.0,
        tilt: 30.0,
        eta_0: 0.78,
        a_1_w_m2_k: 3.2,
        a_2_w_m2_k: 0.015,
        old_solar_pump: false,
        device_co2_footprint_in_kg: None,
        investment_costs_in_euro: None,
        lifetime_in_years: None,
        maintenance_costs_in_euro_per_year: None,
        subsidy_as_percentage_of_investment_costs: None,
        source_weight: 1,
        area_m2: 4.0,
        pump_target_lift_in_kelvin: 20.0,
        pump_minimum_mass_flow_in_kg_per_hour_per_m2: 5.0,
        pump_maximum_mass_flow_in_kg_per_hour_per_m2: 40.0,
    }
}

/// The run's parameters of a 900 s step, as a whole component's hand-over carries them.
fn parameters() -> SimulationParameters {
    serde_json::from_value(serde_json::json!({
        "start_date": "2021-07-05T00:00:00", "end_date": "2021-07-12T00:00:00",
        "seconds_per_timestep": 900, "year": 2021, "timesteps": 672, "country": "DE",
        "weather_year": null, "part_load_above_seconds": 600.0, "surplus_control": true,
        "multiple_buildings": false, "cache_directories": [], "inputs_directory": "/workspace/hisim/inputs"
    }))
    .expect("parameters")
}

/// A whole hand-over of the component, whose configuration a test may change before it builds the twin.
fn handover_json() -> serde_json::Value {
    serde_json::json!({
        "twin": "solar_thermal_system",
        "class": "hisim.components.solar_thermal_system.SolarThermalSystem",
        "component_name": "SolarThermalSystem",
        "config_class": "hisim.components.solar_thermal_system.SolarThermalSystemConfig",
        "config": {
            "component_id": {"name": "SolarThermalSystem", "building": null, "unit": null},
            "azimuth": 180.0, "tilt": 30.0, "eta_0": 0.78, "a_1_w_m2_k": 3.2, "a_2_w_m2_k": 0.015,
            "old_solar_pump": false, "device_co2_footprint_in_kg": null, "investment_costs_in_euro": null,
            "lifetime_in_years": null, "maintenance_costs_in_euro_per_year": null,
            "subsidy_as_percentage_of_investment_costs": null, "source_weight": 1, "area_m2": 4.0,
            "pump_target_lift_in_kelvin": 20.0, "pump_minimum_mass_flow_in_kg_per_hour_per_m2": 5.0,
            "pump_maximum_mass_flow_in_kg_per_hour_per_m2": 40.0
        },
        "seconds_per_timestep": 900,
        "input_names": ["TemperatureOutsideDegC", "DiffuseHorizontalIrradianceWM2",
            "GlobalHorizontalIrradianceWM2", "Azimuth", "ApparentZenith", "TemperatureCollectorInletDegC",
            "WaterMassFlowInput", "TemperatureCollectorInletAtStartOfStepInCelsius", "ControlSignal",
            "RequestedPartLoadRatio"],
        "connected_inputs": [true, true, true, true, true, true, true, true, true, true],
        "output_names": ["ActualPartLoadRatio", "ThermalPowerOutput", "ThermalEnergyOutput",
            "WaterMassFlowOutput", "CollectorSensorTemperatureAtStartOfStepInCelsius", "WaterTemperatureOutput",
            "ElectricityConsumptionOutput", "SolarPowerOnCollector", "CollectorHeatLoss", "SolarPumpHeatLoss"],
        "simulation_parameters": {
            "start_date": "2021-07-05T00:00:00", "end_date": "2021-07-12T00:00:00",
            "seconds_per_timestep": 900, "year": 2021, "timesteps": 672, "country": "DE",
            "weather_year": null, "part_load_above_seconds": 600.0, "surplus_control": true,
            "multiple_buildings": false, "cache_directories": [], "inputs_directory": "/workspace/hisim/inputs"
        },
        "repository": {}, "attributes": {}, "state_paths": [], "state_types": {}
    })
}

/// A hand-over built from the example's shape, changed by `change`.
fn handover_of(change: impl FnOnce(&mut serde_json::Value)) -> Handover {
    let mut json = handover_json();
    change(&mut json);
    Handover::parse(&json.to_string()).expect("a whole hand-over")
}

/// One step's inputs, with only the named inputs set and the others left at 0.
fn inputs_with(handover: &Handover, values: &[(&str, f64)]) -> Vec<f64> {
    let mut inputs = vec![0.0; handover.input_names.len()];
    for (name, value) in values {
        let index = handover.input_names.iter().position(|candidate| candidate == name).expect("declared");
        inputs[index] = *value;
    }
    inputs
}

/// At zero irradiance the efficiency is zero; at the ambient temperature `dT` is zero, so the heat is `eta_0 G`.
#[test]
fn the_curve_heat_is_zero_without_sun_and_eta_0_times_the_sun_at_ambient_temperature() {
    let irradiance = 500.0;
    let request = HeatRequest {
        inlet_temperature_in_celsius: 20.0,
        inlet_to_mean_temperature_difference_in_kelvin: 0.0,
        ambient_temperature_in_celsius: 20.0,
        irradiance_in_watt_per_m2: irradiance,
    };
    assert_eq!(curve().heat_in_watt_per_m2(&request), 0.78 * irradiance);
    let without_sun = HeatRequest { irradiance_in_watt_per_m2: 0.0, ..request };
    assert_eq!(curve().heat_in_watt_per_m2(&without_sun), 0.0);
    let negative_sun = HeatRequest { irradiance_in_watt_per_m2: -1.0, ..request };
    assert_eq!(curve().heat_in_watt_per_m2(&negative_sun), 0.0);
}

/// Stagnation is where absorption and loss balance: `eta_0 G = a_1 excess + a_2 excess²`, so the curve's heat
/// there is zero (its efficiency is not positive).
#[test]
fn the_stagnation_temperature_is_where_the_curve_delivers_no_heat() {
    let ambient = 20.0;
    let irradiance = 200.0;
    let stagnation = curve()
        .stagnation_temperature_in_celsius(&StagnationRequest {
            ambient_temperature_in_celsius: ambient,
            irradiance_in_watt_per_m2: irradiance,
        })
        .expect("a positive absorption");
    let excess = stagnation - ambient;
    let balance = 0.78 * irradiance - 3.2 * excess - 0.015 * excess * excess;
    assert!(balance.abs() <= 1e-9 * irradiance, "the absorption-loss balance {balance}");
    let heat = curve().heat_in_watt_per_m2(&HeatRequest {
        inlet_temperature_in_celsius: stagnation,
        inlet_to_mean_temperature_difference_in_kelvin: 0.0,
        ambient_temperature_in_celsius: ambient,
        irradiance_in_watt_per_m2: irradiance,
    });
    assert!(heat.abs() <= 1e-9 * irradiance, "the curve's heat at stagnation {heat}");
    assert_eq!(
        curve()
            .stagnation_temperature_in_celsius(&StagnationRequest {
                ambient_temperature_in_celsius: ambient,
                irradiance_in_watt_per_m2: 0.0,
            })
            .expect("no sun"),
        ambient
    );
}

/// At the lift solved for a clamped flow, the water carries exactly the curve's heat: `q = m c L`.
#[test]
fn the_solved_lift_makes_the_water_carry_the_curves_heat() {
    let mass_flow_in_kg_per_second_per_m2 = 5.0 / 3600.0;
    let inlet_temperature_in_celsius = 45.0;
    let ambient_temperature_in_celsius = 20.0;
    let irradiance_in_watt_per_m2 = 200.0;
    let request = LiftRequest {
        inlet_temperature_in_celsius,
        ambient_temperature_in_celsius,
        irradiance_in_watt_per_m2,
        mass_flow_in_kg_per_second_per_m2,
    };
    let lift = curve().lift_at_mass_flow_in_kelvin(&request).expect("a positive heat at the inlet");
    let heat_water = mass_flow_in_kg_per_second_per_m2 * WATER_SPECIFIC_HEAT_J_PER_KG_K * lift;
    let heat_curve = curve().heat_in_watt_per_m2(&HeatRequest {
        inlet_temperature_in_celsius,
        inlet_to_mean_temperature_difference_in_kelvin: lift / 2.0,
        ambient_temperature_in_celsius,
        irradiance_in_watt_per_m2,
    });
    assert!(lift > 0.0, "the collector lifts the water");
    assert!((heat_curve - heat_water).abs() <= 1e-9 * heat_water, "curve {heat_curve} against water {heat_water}");
    assert_eq!(
        curve()
            .lift_at_mass_flow_in_kelvin(&LiftRequest { irradiance_in_watt_per_m2: 0.0, ..request })
            .expect("no sun"),
        0.0
    );
}

/// The pump's bounds are the per-m² hourly flows times the field's area over 3600 s, so a field three times as
/// large runs three times the flow at the same target lift.
#[test]
fn the_pump_flows_scale_with_the_collector_area() {
    let small = SolarThermalSystemConstruction::from_config(&config(), &parameters()).expect("a valid pump");
    let mut larger_config = config();
    larger_config.area_m2 = 12.0;
    let larger = SolarThermalSystemConstruction::from_config(&larger_config, &parameters()).expect("a valid pump");
    assert_eq!(small.pump.minimal_mass_flow_in_kg_per_second, 5.0 * 4.0 / 3600.0);
    assert_eq!(larger.pump.minimal_mass_flow_in_kg_per_second, 3.0 * small.pump.minimal_mass_flow_in_kg_per_second);
    assert_eq!(larger.pump.maximal_mass_flow_in_kg_per_second, 3.0 * small.pump.maximal_mass_flow_in_kg_per_second);
    assert_eq!(larger.pump.target_lift_in_kelvin, small.pump.target_lift_in_kelvin);
}

/// A step's energy is its power times the step length over 3600 J/Wh: 2000 W for 900 s give 500 Wh.
#[test]
fn the_energy_is_the_power_times_the_step_length() {
    assert_eq!(thermal_energy_output_wh(2000.0, 900), 500.0);
    assert_eq!(thermal_energy_output_wh(0.0, 900), 0.0);
    assert_eq!(thermal_energy_output_wh(2000.0, 60), 2000.0 * 60.0 / 3600.0);
}

/// A running pump reads its requested ratio and refuses one outside [0, 1]; a standing pump does not read it.
#[test]
fn an_invalid_requested_ratio_is_refused_only_while_the_pump_runs() {
    let handover = handover_of(|_| {});
    let running = inputs_with(&handover, &[("ControlSignal", 1.0), ("RequestedPartLoadRatio", 1.5)]);
    let standing = inputs_with(&handover, &[("ControlSignal", 0.0), ("RequestedPartLoadRatio", 1.5)]);
    let step = Step { timestep: 0, force_convergence: false };
    let mut twin = SolarThermalSystemTwin::from_handover(&handover).expect("builds from its interface");
    let mut outputs = Outputs::new(handover.output_names.len());
    let refusal = twin.simulate(step, &running, &mut outputs).expect_err("an invalid ratio");
    assert_eq!(refusal.class_name, "ValueError");
    assert!(refusal.message.contains("RequestedPartLoadRatio"), "{refusal}");
    twin.simulate(step, &standing, &mut outputs).expect("a standing pump does not read the ratio");
    assert_eq!(outputs.values()[0], Some(0.0), "the actual ratio of a standing pump");
}

/// Both references of the state start with a pump that did not run; saving copies the current one, restoring copies
/// it back, as `dataclasses.replace` does in Python.
#[test]
fn the_state_starts_false_and_saves_and_restores_the_current_pump_run() {
    let handover = handover_of(|_| {});
    let entries = |twin: &SolarThermalSystemTwin| twin.get_state();
    let mut twin = SolarThermalSystemTwin::from_handover(&handover).expect("builds");
    assert_eq!(
        entries(&twin),
        vec![
            ("state.pump_ran".to_string(), StateValue::Bool(false)),
            ("previous_state.pump_ran".to_string(), StateValue::Bool(false)),
        ]
    );
    twin.set_state("state.pump_ran", &StateValue::Bool(true)).expect("a boolean state");
    assert_eq!(entries(&twin)[0].1, StateValue::Bool(true));
    twin.save_state();
    assert_eq!(entries(&twin)[1].1, StateValue::Bool(true));
    twin.set_state("state.pump_ran", &StateValue::Bool(false)).expect("a boolean state");
    twin.restore_state();
    assert_eq!(entries(&twin)[0].1, StateValue::Bool(true));
}
