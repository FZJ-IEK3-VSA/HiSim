//! The Carnot-efficiency COP law and the heat pump that applies it over hplib, mirroring `carnot_cop.py`:
//! `HeatSourceType`, `CarnotEfficiencyCop.cop` and `CarnotCopHeatPump`. Every expression keeps Python's order of
//! operations.

use hisim_twin::numbers::{py_max, py_min};
use hisim_twin::{PythonNumber, Refusal};

use crate::hplib::{
    HplibParams, HPLIB_ELECTRICAL_FLOOR_OUTDOOR_TEMPERATURE_IN_CELSIUS, HPLIB_ELECTRICAL_FLOOR_SHARE,
    HPLIB_HEATING_ROD_ALONE_MAXIMAL_COP, MINIMAL_LIFT_IN_KELVIN, ZERO_CELSIUS_IN_KELVIN,
};
use crate::hplib_operation::HplibResult;

/// The share of the Carnot COP the machine reaches, per source type.
pub const CARNOT_EFFICIENCY_AIR: f64 = 0.451;

/// The share of the Carnot COP the machine reaches, per source type.
pub const CARNOT_EFFICIENCY_BRINE: f64 = 0.568;

/// The temperature differences of the condenser and the evaporator added to the lift, in K, for an air source.
pub const TEMPERATURE_OFFSET_AIR: f64 = 4.45;

/// The temperature differences of the condenser and the evaporator added to the lift, in K, for a brine source.
pub const TEMPERATURE_OFFSET_BRINE: f64 = 4.50;

/// The kind of heat source a heat pump draws from, which picks the parameters of its COP law.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SourceType {
    /// Air, for an air/water machine.
    Air,
    /// Brine, for a brine/water (ground-source) machine; a water source takes it too.
    Brine,
}

impl SourceType {
    /// The source type of `HeatSourceType`'s value, as the hand-over spells it (`"air"`, `"brine"`).
    ///
    /// # Errors
    /// A `ValueError` refusal for any other value.
    pub fn of_name(name: &str) -> Result<Self, Refusal> {
        match name {
            "air" => Ok(SourceType::Air),
            "brine" => Ok(SourceType::Brine),
            other => Err(Refusal::value_error(format!("The heat source type should be air or brine, got {other}."))),
        }
    }

    /// The share of the Carnot COP the machine reaches.
    pub fn carnot_efficiency(self) -> f64 {
        match self {
            SourceType::Air => CARNOT_EFFICIENCY_AIR,
            SourceType::Brine => CARNOT_EFFICIENCY_BRINE,
        }
    }

    /// The temperature differences of the condenser and the evaporator added to the lift, in K.
    pub fn temperature_offset_in_kelvin(self) -> f64 {
        match self {
            SourceType::Air => TEMPERATURE_OFFSET_AIR,
            SourceType::Brine => TEMPERATURE_OFFSET_BRINE,
        }
    }
}

/// The Carnot-efficiency law of the COP of heating, dimensionless.
pub fn carnot_cop(
    source_type: SourceType,
    source_temperature_in_celsius: f64,
    outlet_temperature_in_celsius: f64,
) -> f64 {
    let lift_in_kelvin = py_max(outlet_temperature_in_celsius - source_temperature_in_celsius, MINIMAL_LIFT_IN_KELVIN);
    source_type.carnot_efficiency() * (outlet_temperature_in_celsius + ZERO_CELSIUS_IN_KELVIN)
        / (lift_in_kelvin + source_type.temperature_offset_in_kelvin())
}

/// hplib's heat pump with the Carnot-efficiency COP: `CarnotCopHeatPump` over `hplib.HeatPump`.
#[derive(Debug, Clone)]
pub struct HeatPump {
    /// hplib's fitted parameter row.
    pub params: HplibParams,
    /// The kind of heat source, from hplib's group.
    pub source_type: SourceType,
    /// The lift of the water across the machine hplib computes the outlet and the flow with, in K.
    pub delta_t: PythonNumber,
}

impl HeatPump {
    /// hplib's group of the machine, 1 to 6.
    pub fn group_id(&self) -> f64 {
        self.params.group_id
    }

    /// hplib's reference electrical power, in W: the regulated compressor's maximum.
    pub fn p_el_ref(&self) -> f64 {
        self.params.p_el_ref
    }

    /// The compressor's electricity from hplib's fitted plane, with hplib's floor, in W.
    pub fn fitted_electrical_power_in_watt(
        &self,
        source_temperature_in_celsius: f64,
        outlet_temperature_in_celsius: f64,
        ambient_temperature_in_celsius: f64,
    ) -> f64 {
        let group = self.group_as_int();
        let ambient_in_celsius =
            if group == 1 || group == 4 { source_temperature_in_celsius } else { ambient_temperature_in_celsius };
        let plane = |source_in_celsius: f64, outdoor_in_celsius: f64| -> f64 {
            self.params.p_el_ref
                * (self.params.p1_p_el_h * source_in_celsius
                    + self.params.p2_p_el_h * outlet_temperature_in_celsius
                    + self.params.p3_p_el_h
                    + self.params.p4_p_el_h * outdoor_in_celsius)
        };
        let electrical_power_in_watt = plane(source_temperature_in_celsius, ambient_in_celsius);
        if !matches!(group, 1..=3) {
            return electrical_power_in_watt;
        }
        let floor_in_celsius = HPLIB_ELECTRICAL_FLOOR_OUTDOOR_TEMPERATURE_IN_CELSIUS;
        let floor_in_watt = if group == 1 {
            plane(floor_in_celsius, floor_in_celsius)
        } else if group == 2 {
            plane(source_temperature_in_celsius, floor_in_celsius)
        } else {
            plane(source_temperature_in_celsius, ambient_in_celsius)
        };
        py_max(electrical_power_in_watt, HPLIB_ELECTRICAL_FLOOR_SHARE * floor_in_watt)
    }

    /// The highest outlet the compressor reaches at a source temperature, in degC: hplib's COP-1 line.
    pub fn maximal_outlet_temperature_in_celsius(
        &self,
        source_temperature_in_celsius: f64,
        ambient_temperature_in_celsius: f64,
    ) -> f64 {
        let group = self.group_as_int();
        let ambient_in_celsius =
            if group == 1 || group == 4 { source_temperature_in_celsius } else { ambient_temperature_in_celsius };
        let outlet_slope_per_kelvin = self.params.p2_cop;
        if outlet_slope_per_kelvin >= 0.0 {
            return f64::INFINITY;
        }
        (HPLIB_HEATING_ROD_ALONE_MAXIMAL_COP
            - self.params.p1_cop * source_temperature_in_celsius
            - self.params.p3_cop
            - self.params.p4_cop * ambient_in_celsius)
            / outlet_slope_per_kelvin
    }

    /// `CarnotCopHeatPump.simulate`: hplib's thermal power, outlet and flow with the Carnot-efficiency COP.
    pub fn simulate(
        &self,
        t_in_primary: f64,
        t_in_secondary: f64,
        t_amb: f64,
        mode: i32,
        p_th_min: f64,
    ) -> Result<HplibResult, Refusal> {
        let mut results = self.hplib_simulate(t_in_primary, t_in_secondary, t_amb, mode, 0.0)?;
        if mode != 1 {
            return Ok(results);
        }
        let outlet_in_celsius = results.outlet_temperature_in_celsius;
        let hplib_cop = results.cop;
        let compressor_cop;
        let mut thermal_power_in_watt;
        if hplib_cop <= HPLIB_HEATING_ROD_ALONE_MAXIMAL_COP {
            compressor_cop = 1.0;
            thermal_power_in_watt = self.fitted_electrical_power_in_watt(t_in_primary, outlet_in_celsius, t_amb);
        } else {
            compressor_cop = hplib_cop;
            thermal_power_in_watt = results.thermal_power_in_watt;
        }
        if thermal_power_in_watt < p_th_min && self.is_regulated() {
            thermal_power_in_watt = py_min(p_th_min, self.p_el_ref() * compressor_cop);
        }
        let cop = carnot_cop(self.source_type, t_in_primary, outlet_in_celsius);
        results.cop = cop;
        results.thermal_power_in_watt = thermal_power_in_watt;
        results.electrical_power_in_watt = thermal_power_in_watt / cop;
        results.mass_flow_in_kg_per_second = (thermal_power_in_watt / (self.delta_t.value * self.params.cp)).abs();
        Ok(results)
    }
}
