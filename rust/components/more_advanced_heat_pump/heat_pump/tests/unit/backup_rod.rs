//! The backup rod's circuit law: `Q = m cp ΔT`, zero demand, rating clamps and Python's refusals.

use super::*;

/// A circuit asking for `part_load_ratio` of the heat its flow carries between two temperatures.
fn circuit(part_load_ratio: f64, return_temperature: f64, required_outlet: f64) -> CircuitRequest {
    CircuitRequest {
        part_load_ratio,
        mass_flow_in_kg_per_second: 0.5,
        return_temperature_in_celsius: return_temperature,
        required_outlet_temperature_in_celsius: required_outlet,
    }
}

/// A compressor offering `thermal_capacity` W at COP `cop`, up to `maximal_outlet` degC.
fn compressor(thermal_capacity: f64, maximal_outlet: f64, cop: f64) -> CompressorOffer {
    CompressorOffer {
        thermal_capacity_in_watt: thermal_capacity,
        maximal_outlet_temperature_in_celsius: maximal_outlet,
        cop,
    }
}

/// Catches a circuit that loses `Q = m cp ΔT`, its COP division, full-load flow or its running share.
#[test]
fn a_circuits_heat_is_mass_flow_times_cp_times_lift() {
    let cp = hydronics::WATER_SPECIFIC_HEAT_J_PER_KG_K; // source: `hisim/hydronics.py` water cp = 4180 J/(kg K)
    assert_eq!(cp, 4180.0); // source: `hisim/hydronics.py` `WATER_SPECIFIC_HEAT_J_PER_KG_K`
                            // 0.5 kg/s of water heated from 30 °C to 40 °C carries 0.5 * 4180 * 10 = 20 900 W.
    let heating = backup_heating_rod_heating(&circuit(1.0, 30.0, 40.0), &compressor(30_000.0, 50.0, 4.0), 0.0)
        .expect("a compressor with a positive COP");
    assert_eq!(heating.compressor_thermal_power_in_watt, 20_900.0);
    assert_eq!(heating.compressor_electrical_power_in_watt, 20_900.0 / 4.0);
    assert_eq!(heating.heating_rod_electrical_power_in_watt, 0.0);
    assert_eq!(heating.outlet_temperature_in_celsius, 40.0);
    assert_eq!(heating.mass_flow_in_kg_per_second, 0.5);
    assert_eq!(heating.compressor_running_share, 1.0);
    assert_eq!(heating.thermal_power_in_watt(), 20_900.0);
    assert_eq!(heating.electrical_power_in_watt(), 20_900.0 / 4.0);
    assert_eq!(heating.cop(), 4.0);
}

/// Catches zero part load still booking heat, electricity, flow or an outlet above the return.
#[test]
fn zero_demand_gives_zero_power_and_the_return_temperature() {
    let heating = backup_heating_rod_heating(&circuit(0.0, 30.0, 40.0), &compressor(30_000.0, 50.0, 4.0), 9_000.0)
        .expect("no compressor runs");
    assert_eq!(heating.compressor_thermal_power_in_watt, 0.0);
    assert_eq!(heating.compressor_electrical_power_in_watt, 0.0);
    assert_eq!(heating.heating_rod_electrical_power_in_watt, 0.0);
    assert_eq!(heating.compressor_running_share, 0.0);
    assert_eq!(heating.mass_flow_in_kg_per_second, 0.0);
    assert_eq!(heating.outlet_temperature_in_celsius, 30.0);
    assert_eq!(heating.cop(), 0.0);
}

/// Catches a rod that exceeds its rating or an outlet that crosses the required or return temperature.
#[test]
fn demand_above_the_rod_rating_is_clamped_and_the_outlet_stays_below_the_requirement() {
    // The flow would need 20 900 W for 40 °C, but the compressor is unavailable and the rod is rated at 1000 W.
    let heating = backup_heating_rod_heating(&circuit(1.0, 30.0, 40.0), &compressor(0.0, 50.0, 4.0), 1_000.0)
        .expect("the rod can deliver its rating");
    assert_eq!(heating.heating_rod_electrical_power_in_watt, 1_000.0);
    assert!(heating.compressor_thermal_power_in_watt.abs() < 1e-9);
    assert!(heating.thermal_power_in_watt() <= 1_000.0 + 1e-9);
    assert!(heating.outlet_temperature_in_celsius > 30.0);
    assert!(heating.outlet_temperature_in_celsius < 40.0);
    let carried = 0.5 * hydronics::WATER_SPECIFIC_HEAT_J_PER_KG_K * (heating.outlet_temperature_in_celsius - 30.0);
    assert!((carried - 1_000.0).abs() < 1e-9, "{carried}");

    // A required outlet below the return asks for no heat at all.
    let no_heat = backup_heating_rod_heating(&circuit(1.0, 30.0, 20.0), &compressor(30_000.0, 50.0, 4.0), 9_000.0)
        .expect("no heat is requested");
    assert_eq!(no_heat.outlet_temperature_in_celsius, 30.0);
    assert_eq!(no_heat.thermal_power_in_watt(), 0.0);
}

/// Catches a bad rating or a running compressor with a non-positive or NaN COP not being refused as Python refuses it.
#[test]
fn an_invalid_compressor_cop_or_rating_is_refused_with_python_class_and_message() {
    assert_eq!(backup_heating_rod_rated_power_in_watt(0.0).expect("zero is allowed"), 0.0);
    let subnormal = f64::from_bits(1);
    assert_eq!(backup_heating_rod_rated_power_in_watt(subnormal).expect("finite"), subnormal);
    for rating in [-1.0, f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
        let error = backup_heating_rod_rated_power_in_watt(rating).expect_err("a bad rating");
        assert_eq!(error.class_name, "ValueError", "{rating}");
        assert!(
            error
                .message
                .starts_with("The backup heating rod's rated electrical power must be a finite number of watts"),
            "{rating}: {}",
            error.message
        );
    }
    for cop in [0.0, -1.0, f64::NAN] {
        let error = backup_heating_rod_heating(&circuit(1.0, 30.0, 40.0), &compressor(30_000.0, 50.0, cop), 0.0)
            .expect_err("a running compressor needs a COP");
        assert_eq!(error.class_name, "ValueError", "{cop}");
        assert!(
            error.message.starts_with("A running compressor needs a coefficient of performance above 0"),
            "{cop}: {}",
            error.message
        );
    }
}
