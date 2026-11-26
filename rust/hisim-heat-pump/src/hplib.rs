//! hplib's heat pump model, ported operation by operation: `hplib.HeatPump` and the `CarnotCopHeatPump` wrapper.
//!
//! [`HplibParams`] holds the one parameter row hplib's `HeatPump.__init__` reads; [`HeatPump::hplib_simulate`] is
//! `hplib.HeatPump.simulate` (its fitted planes, its electrical floor, its COP-1 switch) and
//! [`HeatPump::simulate`] is `hisim...carnot_cop.CarnotCopHeatPump.simulate`, which keeps hplib's thermal power,
//! outlet and flow and replaces hplib's COP plane by the Carnot-efficiency law. Every expression keeps Python's
//! order of operations.

use hisim_twin::numbers::{py_max, py_min};
use hisim_twin::state::StateField;
use hisim_twin::{Refusal, StateValue};

/// The share of the Carnot COP the machine reaches, per source type.
pub const CARNOT_EFFICIENCY_AIR: f64 = 0.451;
/// The share of the Carnot COP the machine reaches, per source type.
pub const CARNOT_EFFICIENCY_BRINE: f64 = 0.568;
/// The temperature differences of the condenser and the evaporator added to the lift, in K, for an air source.
pub const TEMPERATURE_OFFSET_AIR: f64 = 4.45;
/// The temperature differences of the condenser and the evaporator added to the lift, in K, for a brine source.
pub const TEMPERATURE_OFFSET_BRINE: f64 = 4.50;
/// The smallest lift between outlet and source the Carnot-efficiency law is evaluated at, in K.
pub const MINIMAL_LIFT_IN_KELVIN: f64 = 12.0;
/// The offset between degC and K.
pub const ZERO_CELSIUS_IN_KELVIN: f64 = 273.15;
/// The coefficient of performance of hplib's own COP plane at and below which hplib runs its heating rod alone.
pub const HPLIB_HEATING_ROD_ALONE_MAXIMAL_COP: f64 = 1.0;
/// hplib's floor of the compressor's electricity, as a share of its electricity at the floor's outdoor temperature.
pub const HPLIB_ELECTRICAL_FLOOR_SHARE: f64 = 0.25;
/// The outdoor temperature hplib evaluates that floor at, in degC.
pub const HPLIB_ELECTRICAL_FLOOR_OUTDOOR_TEMPERATURE_IN_CELSIUS: f64 = -7.0;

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
    let lift_in_kelvin = py_max(
        outlet_temperature_in_celsius - source_temperature_in_celsius,
        MINIMAL_LIFT_IN_KELVIN,
    );
    source_type.carnot_efficiency() * (outlet_temperature_in_celsius + ZERO_CELSIUS_IN_KELVIN)
        / (lift_in_kelvin + source_type.temperature_offset_in_kelvin())
}

/// The machine's answer at one operating point, the numbers the heat pump computes with.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct HplibResult {
    /// The water temperature leaving the heat pump's secondary side, in degC (hplib's `T_out`).
    pub outlet_temperature_in_celsius: f64,
    /// The secondary side's mass flow, in kg/s (hplib's `m_dot`).
    pub mass_flow_in_kg_per_second: f64,
    /// The machine's thermal power, in W (hplib's `P_th`).
    pub thermal_power_in_watt: f64,
    /// The machine's electrical power, in W (hplib's `P_el`).
    pub electrical_power_in_watt: f64,
    /// The coefficient of performance, dimensionless (`COP`).
    pub cop: f64,
    /// The energy efficiency ratio of cooling, dimensionless (`EER`).
    pub eer: f64,
}

impl HplibResult {
    /// The linear interpolation between hplib's results at two neighbouring return temperatures.
    pub fn interpolated(lower: &HplibResult, upper: &HplibResult, share_of_upper: f64) -> HplibResult {
        fn between(lower_value: f64, upper_value: f64, share_of_upper: f64) -> f64 {
            lower_value + share_of_upper * (upper_value - lower_value)
        }
        HplibResult {
            outlet_temperature_in_celsius: between(
                lower.outlet_temperature_in_celsius,
                upper.outlet_temperature_in_celsius,
                share_of_upper,
            ),
            mass_flow_in_kg_per_second: between(
                lower.mass_flow_in_kg_per_second,
                upper.mass_flow_in_kg_per_second,
                share_of_upper,
            ),
            thermal_power_in_watt: between(
                lower.thermal_power_in_watt,
                upper.thermal_power_in_watt,
                share_of_upper,
            ),
            electrical_power_in_watt: between(
                lower.electrical_power_in_watt,
                upper.electrical_power_in_watt,
                share_of_upper,
            ),
            cop: between(lower.cop, upper.cop, share_of_upper),
            eer: between(lower.eer, upper.eer, share_of_upper),
        }
    }
}

/// The one parameter row hplib's `HeatPump.__init__` reads, with hplib's names in the comments.
#[derive(Debug, Clone, Copy, Default)]
pub struct HplibParams {
    /// `Group`.
    pub group_id: f64,
    /// `p1_P_el_h`.
    pub p1_p_el_h: f64,
    /// `p2_P_el_h`.
    pub p2_p_el_h: f64,
    /// `p3_P_el_h`.
    pub p3_p_el_h: f64,
    /// `p4_P_el_h`.
    pub p4_p_el_h: f64,
    /// `p1_COP`.
    pub p1_cop: f64,
    /// `p2_COP`.
    pub p2_cop: f64,
    /// `p3_COP`.
    pub p3_cop: f64,
    /// `p4_COP`.
    pub p4_cop: f64,
    /// `P_el_h_ref [W]`.
    pub p_el_ref: f64,
    /// `P_th_h_ref [W]`.
    pub p_th_ref: f64,
    /// `p1_EER`.
    pub p1_eer: f64,
    /// `p2_EER`.
    pub p2_eer: f64,
    /// `p3_EER`.
    pub p3_eer: f64,
    /// `p4_EER`.
    pub p4_eer: f64,
    /// `p1_P_el_c`.
    pub p1_p_el_c: f64,
    /// `p2_P_el_c`.
    pub p2_p_el_c: f64,
    /// `p3_P_el_c`.
    pub p3_p_el_c: f64,
    /// `p4_P_el_c`.
    pub p4_p_el_c: f64,
    /// `P_el_c_ref [W]`.
    pub p_el_col_ref: f64,
    /// The water's specific heat on hplib's secondary side, `cp`.
    pub cp: f64,
}

/// The lift of the water across the machine, kept with Python's int/float identity (the state snapshot shows `5`).
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct DeltaT {
    /// The lift, in K.
    pub value: f64,
    /// Whether Python still holds it as an `int`, as it does until the step first sets a computed lift.
    pub is_int: bool,
}

impl DeltaT {
    /// A lift Python holds as an `int`.
    pub fn int(value: i64) -> Self {
        Self {
            value: value as f64,
            is_int: true,
        }
    }

    /// A lift Python holds as a `float`.
    pub fn float(value: f64) -> Self {
        Self {
            value,
            is_int: false,
        }
    }

    /// The lift as Python holds it in the snapshot.
    pub fn state_value(self) -> StateValue {
        if self.is_int {
            StateValue::Int(self.value as i64)
        } else {
            StateValue::Float(self.value)
        }
    }

    /// The lift a snapshot value sets, keeping its kind.
    ///
    /// # Errors
    /// A `ValueError` refusal, naming the path, for a value that is no number.
    pub fn of_state_value(value: &StateValue, path: &str) -> Result<Self, Refusal> {
        match value {
            StateValue::Int(number) => Ok(Self::int(*number)),
            StateValue::Float(number) => Ok(Self::float(*number)),
            StateValue::Bool(_) => Err(Refusal::value_error(format!("The state value {path} should be a number, got {value:?}."))),
        }
    }

    /// The lift the hand-over's attributes hold, keeping its kind.
    ///
    /// # Errors
    /// A `ValueError` refusal, naming the path, for a value that is no number.
    pub fn of_json(value: &serde_json::Value, path: &str) -> Result<Self, Refusal> {
        match value.as_i64() {
            Some(number) => Ok(Self::int(number)),
            None => f64::from_json(value, path).map(Self::float),
        }
    }
}

/// hplib's heat pump with the Carnot-efficiency COP: `CarnotCopHeatPump` over `hplib.HeatPump`.
#[derive(Debug, Clone)]
pub struct HeatPump {
    /// hplib's fitted parameter row.
    pub params: HplibParams,
    /// The kind of heat source, from hplib's group.
    pub source_type: SourceType,
    /// The lift of the water across the machine hplib computes the outlet and the flow with, in K.
    pub delta_t: DeltaT,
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

    /// hplib's group as the integer `int(group_id)` Python computes.
    fn group_as_int(&self) -> i64 {
        self.params.group_id as i64
    }

    /// The hplib groups whose compressor modulates (1 air, 2 brine, 3 water).
    fn is_regulated(&self) -> bool {
        matches!(self.group_as_int(), 1..=3)
    }

    /// The compressor's electricity from hplib's fitted plane, with hplib's floor, in W.
    pub fn fitted_electrical_power_in_watt(
        &self,
        source_temperature_in_celsius: f64,
        outlet_temperature_in_celsius: f64,
        ambient_temperature_in_celsius: f64,
    ) -> f64 {
        let group = self.group_as_int();
        let ambient_in_celsius = if group == 1 || group == 4 {
            source_temperature_in_celsius
        } else {
            ambient_temperature_in_celsius
        };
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
        py_max(
            electrical_power_in_watt,
            HPLIB_ELECTRICAL_FLOOR_SHARE * floor_in_watt,
        )
    }

    /// The highest outlet the compressor reaches at a source temperature, in degC: hplib's COP-1 line.
    pub fn maximal_outlet_temperature_in_celsius(
        &self,
        source_temperature_in_celsius: f64,
        ambient_temperature_in_celsius: f64,
    ) -> f64 {
        let group = self.group_as_int();
        let ambient_in_celsius = if group == 1 || group == 4 {
            source_temperature_in_celsius
        } else {
            ambient_temperature_in_celsius
        };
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

    /// `hplib.HeatPump.simulate`: hplib's own answer, with its heating rod.
    pub fn hplib_simulate(
        &self,
        t_in_primary: f64,
        t_in_secondary: f64,
        t_amb_in: f64,
        mode: i32,
        p_th_min: f64,
    ) -> Result<HplibResult, Refusal> {
        let p = &self.params;
        let group = p.group_id;
        let delta_t = self.delta_t.value;
        if mode == 2 && group > 1.0 {
            return Err(Refusal::value_error(
                "Cooling is only possible with heat pumps of group id = 1.",
            ));
        }
        let mut t_in = t_in_primary;
        let t_out = if mode == 1 {
            t_in_secondary + delta_t
        } else {
            t_in_secondary - delta_t
        };
        let mut cop = 0.0;
        let mut eer = 0.0;
        let mut t_amb = t_amb_in;
        if group == 1.0 || group == 4.0 {
            t_amb = t_in;
        }
        let mut p_el = 0.0;
        let mut p_th = 0.0;
        if group == 1.0 || group == 2.0 || group == 3.0 {
            if mode == 1 {
                cop = p.p1_cop * t_in + p.p2_cop * t_out + p.p3_cop + p.p4_cop * t_amb;
                p_el = p.p_el_ref
                    * (p.p1_p_el_h * t_in
                        + p.p2_p_el_h * t_out
                        + p.p3_p_el_h
                        + p.p4_p_el_h * t_amb);
                if group == 1.0 {
                    t_in = -7.0;
                    t_amb = t_in;
                } else if group == 2.0 {
                    t_amb = -7.0;
                }
                let p_el_25 = 0.25
                    * p.p_el_ref
                    * (p.p1_p_el_h * t_in
                        + p.p2_p_el_h * t_out
                        + p.p3_p_el_h
                        + p.p4_p_el_h * t_amb);
                if p_el < p_el_25 {
                    p_el = p_el_25;
                }
                p_th = p_el * cop;
                if cop <= 1.0 {
                    cop = 1.0;
                    p_el = p.p_th_ref;
                    p_th = p.p_th_ref;
                } else if p_th < p_th_min {
                    if p.p_el_ref > p_th_min / cop {
                        p_el = p_th_min / cop;
                        p_th = p_th_min;
                    } else {
                        p_el = p.p_el_ref + p.p_th_ref;
                        p_th = p.p_el_ref * cop + p.p_th_ref;
                        cop = p_th / p_el;
                    }
                }
            }
            if mode == 2 {
                eer = p.p1_eer * t_in + p.p2_eer * t_out + p.p3_eer + p.p4_eer * t_amb;
                if t_in < 25.0 {
                    t_in = 25.0;
                }
                t_amb = t_in;
                p_el = (p.p1_p_el_c * t_in
                    + p.p2_p_el_c * t_out
                    + p.p3_p_el_c
                    + p.p4_p_el_c * t_amb)
                    * p.p_el_col_ref;
                if p_el < 0.0 {
                    eer = 0.0;
                    p_el = 0.0;
                }
                p_th = -(eer * p_el);
                if eer < 1.0 {
                    eer = 0.0;
                    p_el = 0.0;
                    p_th = 0.0;
                }
            }
        } else if group == 4.0 || group == 5.0 || group == 6.0 {
            p_el = (p.p1_p_el_h * t_in + p.p2_p_el_h * t_out + p.p3_p_el_h + p.p4_p_el_h * t_amb)
                * p.p_el_ref;
            cop = p.p1_cop * t_in + p.p2_cop * t_out + p.p3_cop + p.p4_cop * t_amb;
            p_th = p_el * cop;
            if cop <= 1.0 {
                cop = 1.0;
                p_el = p.p_th_ref;
                p_th = p.p_th_ref;
            } else if p_th < p_th_min {
                p_th += p.p_th_ref;
                p_el += p.p_th_ref;
                cop = p_th / p_el;
            }
        }
        let m_dot = (p_th / (delta_t * p.cp)).abs();
        Ok(HplibResult {
            outlet_temperature_in_celsius: t_out,
            mass_flow_in_kg_per_second: m_dot,
            thermal_power_in_watt: p_th,
            electrical_power_in_watt: p_el,
            cop,
            eer,
        })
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
            thermal_power_in_watt =
                self.fitted_electrical_power_in_watt(t_in_primary, outlet_in_celsius, t_amb);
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
        results.mass_flow_in_kg_per_second =
            (thermal_power_in_watt / (self.delta_t.value * self.params.cp)).abs();
        Ok(results)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn generic_air() -> HeatPump {
        // The hplib Generic air/water row of the hand-over example.
        HeatPump {
            params: HplibParams {
                group_id: 1.0,
                p1_p_el_h: 65.24998301955087,
                p2_p_el_h: 0.011364929455468386,
                p3_p_el_h: 0.04700671542496862,
                p4_p_el_h: -65.29932853643015,
                p1_cop: 46.37462900126993,
                p2_cop: -0.08756667775339223,
                p3_cop: 7.0454352113504,
                p4_cop: -46.22057938564581,
                p_el_ref: 5596.490543244806,
                p_th_ref: 7911.314648738797,
                p1_eer: -13.20985038032666,
                p2_eer: 0.06483985706924467,
                p3_eer: 11.520049434162914,
                p4_eer: 12.961400046931487,
                p1_p_el_c: 69.60060772006727,
                p2_p_el_c: -0.009207906004160474,
                p3_p_el_c: -1.3686379672287554,
                p4_p_el_c: -69.5327410948954,
                p_el_col_ref: 3834.715320231341,
                cp: 4200.0,
            },
            source_type: SourceType::Air,
            delta_t: DeltaT::int(5),
        }
    }

    #[test]
    fn hplib_heating_at_two_degrees() {
        // hplib.HeatPump.simulate(t_in=2, t_in_secondary=25, t_amb=2) for the Generic air/water row.
        let pump = generic_air();
        let results = pump.hplib_simulate(2.0, 25.0, 2.0, 1, 0.0).unwrap();
        assert_eq!(results.outlet_temperature_in_celsius, 30.0);
        assert_eq!(results.cop, 4.726534109996862);
        assert_eq!(results.thermal_power_in_watt, 7651.60082776859);
        assert_eq!(results.electrical_power_in_watt, 1618.8608078771845);
        assert_eq!(results.mass_flow_in_kg_per_second, 0.36436194417945666);
        assert_eq!(results.eer, 0.0);
    }

    #[test]
    fn wrapper_replaces_the_cop() {
        let pump = generic_air();
        let results = pump.simulate(2.0, 25.0, 2.0, 1, 0.0).unwrap();
        let cop = carnot_cop(SourceType::Air, 2.0, 30.0);
        assert_eq!(results.cop, cop);
        assert_eq!(
            results.electrical_power_in_watt,
            results.thermal_power_in_watt / cop
        );
        assert_eq!(
            results.mass_flow_in_kg_per_second,
            (results.thermal_power_in_watt / (5.0 * 4200.0)).abs()
        );
    }

    #[test]
    fn maximal_outlet_is_hplibs_cop_one_line() {
        let pump = generic_air();
        let outlet = pump.maximal_outlet_temperature_in_celsius(0.0, 0.0);
        assert!((outlet - 69.04).abs() < 0.01, "{outlet}");
        // At the line hplib's COP plane is exactly 1.
        let cop = pump.params.p1_cop * 0.0
            + pump.params.p2_cop * outlet
            + pump.params.p3_cop
            + pump.params.p4_cop * 0.0;
        assert!((cop - 1.0).abs() < 1e-12);
    }

    #[test]
    fn interpolation_is_field_by_field() {
        let lower = HplibResult {
            outlet_temperature_in_celsius: 47.0,
            mass_flow_in_kg_per_second: 0.4,
            thermal_power_in_watt: 8000.0,
            electrical_power_in_watt: 2000.0,
            cop: 4.0,
            eer: 0.0,
        };
        let mut upper = lower;
        upper.outlet_temperature_in_celsius = 47.1;
        let middle = HplibResult::interpolated(&lower, &upper, 0.4);
        assert!((middle.outlet_temperature_in_celsius - 47.04).abs() < 1e-12);
        assert_eq!(middle.thermal_power_in_watt, 8000.0);
    }
}
