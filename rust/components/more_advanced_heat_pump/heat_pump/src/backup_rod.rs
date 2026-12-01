//! The backup heating rod beside the compressor, mirroring `backup_rod.py`: `RodAssistedHeating` and
//! `BackupHeatingRod.heating`.

use hisim_component::numbers::{py_float_repr, py_max, py_min};
use hisim_component::Refusal;
use hisim_hydronics::engine as hydronics;

/// `BackupHeatingRod.__post_init__`: check its rated electrical power, in W.
///
/// # Errors
/// A `ValueError` refusal for a rating that is negative, infinite or not a number.
pub fn backup_heating_rod_rated_power_in_watt(rated_electrical_power_in_watt: f64) -> Result<f64, Refusal> {
    if !rated_electrical_power_in_watt.is_finite() || rated_electrical_power_in_watt < 0.0 {
        return Err(Refusal::value_error(format!(
            "The backup heating rod's rated electrical power must be a finite number of watts, 0 or more, got {}.",
            py_float_repr(rated_electrical_power_in_watt)
        )));
    }
    Ok(rated_electrical_power_in_watt)
}

/// One heating circuit's step shared between the compressor and the backup heating rod.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct RodAssistedHeating {
    /// The heat the compressor delivers, in W.
    pub compressor_thermal_power_in_watt: f64,
    /// The electricity the compressor draws for it, in W.
    pub compressor_electrical_power_in_watt: f64,
    /// The electricity the backup heating rod draws, in W; it is also the rod's heat.
    pub heating_rod_electrical_power_in_watt: f64,
    /// The fraction of the step the compressor runs at its full output, from 0 to 1.
    pub compressor_running_share: f64,
    /// The circuit's averaged mass flow, in kg/s.
    pub mass_flow_in_kg_per_second: f64,
    /// The circuit's outlet temperature, in degC.
    pub outlet_temperature_in_celsius: f64,
}

impl RodAssistedHeating {
    /// The heat the circuit's water carries, the compressor's and the rod's, in W.
    pub fn thermal_power_in_watt(&self) -> f64 {
        self.compressor_thermal_power_in_watt + self.heating_rod_electrical_power_in_watt
    }

    /// The electricity of the compressor and the rod, in W.
    pub fn electrical_power_in_watt(&self) -> f64 {
        self.compressor_electrical_power_in_watt + self.heating_rod_electrical_power_in_watt
    }

    /// The circuit's coefficient of performance with the rod, heat over electricity; 0 without electricity.
    pub fn cop(&self) -> f64 {
        let electrical_power_in_watt = self.electrical_power_in_watt();
        if electrical_power_in_watt <= 0.0 {
            return 0.0;
        }
        self.thermal_power_in_watt() / electrical_power_in_watt
    }
}

/// What a heating circuit asks of the compressor and the rod in one step: `BackupHeatingRod.heating`'s keyword-only
/// arguments that describe the circuit.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct CircuitRequest {
    /// The share of the step the circuit asks for, 0 to 1.
    pub part_load_ratio: f64,
    /// The circuit's flow while it runs, in kg/s.
    pub mass_flow_in_kg_per_second: f64,
    /// The circuit's return temperature, in degC.
    pub return_temperature_in_celsius: f64,
    /// The outlet temperature the circuit requires, in degC.
    pub required_outlet_temperature_in_celsius: f64,
}

/// What the compressor offers the circuit in one step: `BackupHeatingRod.heating`'s keyword-only arguments that
/// describe the compressor.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct CompressorOffer {
    /// The compressor's thermal capacity at the step's temperatures, in W.
    pub thermal_capacity_in_watt: f64,
    /// The highest outlet temperature the compressor reaches, in degC.
    pub maximal_outlet_temperature_in_celsius: f64,
    /// The compressor's COP at the outlet it delivers.
    pub cop: f64,
}

/// One heating circuit's step shared between the compressor and the rod: the compressor's most and the rod's rest.
pub fn backup_heating_rod_heating(
    circuit: &CircuitRequest,
    compressor: &CompressorOffer,
    rated_electrical_power_in_watt: f64,
) -> Result<RodAssistedHeating, Refusal> {
    let CircuitRequest {
        part_load_ratio,
        mass_flow_in_kg_per_second,
        return_temperature_in_celsius,
        required_outlet_temperature_in_celsius,
    } = *circuit;
    let CompressorOffer {
        thermal_capacity_in_watt: compressor_thermal_capacity_in_watt,
        maximal_outlet_temperature_in_celsius: compressor_maximal_outlet_temperature_in_celsius,
        cop: compressor_cop,
    } = *compressor;
    let heat_per_kelvin_in_watt_per_kelvin = mass_flow_in_kg_per_second * hydronics::WATER_SPECIFIC_HEAT_J_PER_KG_K;
    let full_load_heat_in_watt = heat_per_kelvin_in_watt_per_kelvin
        * py_max(required_outlet_temperature_in_celsius - return_temperature_in_celsius, 0.0);
    let requested_heat_in_watt = part_load_ratio * full_load_heat_in_watt;
    let mass_flow_averaged_in_kg_per_second = part_load_ratio * mass_flow_in_kg_per_second;
    if requested_heat_in_watt <= 0.0 {
        return Ok(RodAssistedHeating {
            compressor_thermal_power_in_watt: 0.0,
            compressor_electrical_power_in_watt: 0.0,
            heating_rod_electrical_power_in_watt: 0.0,
            compressor_running_share: 0.0,
            mass_flow_in_kg_per_second: mass_flow_averaged_in_kg_per_second,
            outlet_temperature_in_celsius: return_temperature_in_celsius,
        });
    }
    let compressor_maximal_heat_in_watt = py_max(
        py_min(
            compressor_thermal_capacity_in_watt,
            heat_per_kelvin_in_watt_per_kelvin
                * (py_min(compressor_maximal_outlet_temperature_in_celsius, required_outlet_temperature_in_celsius)
                    - return_temperature_in_celsius),
        ),
        0.0,
    );
    let compressor_heat_in_watt = py_min(requested_heat_in_watt, compressor_maximal_heat_in_watt);
    let rod_heat_in_watt = py_min(requested_heat_in_watt - compressor_heat_in_watt, rated_electrical_power_in_watt);
    let outlet_in_celsius = if compressor_heat_in_watt + rod_heat_in_watt < requested_heat_in_watt {
        return_temperature_in_celsius
            + (compressor_heat_in_watt + rod_heat_in_watt)
                / (mass_flow_averaged_in_kg_per_second * hydronics::WATER_SPECIFIC_HEAT_J_PER_KG_K)
    } else {
        required_outlet_temperature_in_celsius
    };
    let carried_heat_in_watt = hydronics::circuit_power_w(
        mass_flow_averaged_in_kg_per_second,
        outlet_in_celsius,
        return_temperature_in_celsius,
    )?;
    let compressor_heat_in_watt = py_max(carried_heat_in_watt - rod_heat_in_watt, 0.0);
    if compressor_heat_in_watt > 0.0 && (compressor_cop.is_nan() || compressor_cop <= 0.0) {
        return Err(Refusal::value_error(format!(
            "A running compressor needs a coefficient of performance above 0 to book its electricity, got {} for \
             {} W of heat.",
            py_float_repr(compressor_cop),
            py_float_repr(compressor_heat_in_watt)
        )));
    }
    Ok(RodAssistedHeating {
        compressor_thermal_power_in_watt: compressor_heat_in_watt,
        compressor_electrical_power_in_watt: if compressor_heat_in_watt != 0.0 {
            compressor_heat_in_watt / compressor_cop
        } else {
            0.0
        },
        heating_rod_electrical_power_in_watt: rod_heat_in_watt,
        compressor_running_share: if compressor_maximal_heat_in_watt > 0.0 {
            py_min(compressor_heat_in_watt / compressor_maximal_heat_in_watt, 1.0)
        } else {
            0.0
        },
        mass_flow_in_kg_per_second: mass_flow_averaged_in_kg_per_second,
        outlet_temperature_in_celsius: outlet_in_celsius,
    })
}

#[cfg(test)]
#[path = "../tests/unit/backup_rod.rs"]
mod tests;
