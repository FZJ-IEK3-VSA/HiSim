//! bslib 0.7's `ACBatMod`, mirrored in plain Rust: the AC-coupled battery's conversion and state-of-charge step.
//!
//! This module mirrors `bslib/bslib.py`'s `ACBatMod`, method for method: `avoid_overcharging`,
//! `adjust_to_stationary_deviations`, `get_battery_state`, `charge_battery`, `discharge_battery`, `standby_mode`,
//! `change_battery_content` and `simulate`. `__init__` is not mirrored: the hand-over's `bslib_parameters` carry the
//! numbers it computes, with a generic system's custom capacity and inverter power already applied.
//!
//! Every expression keeps Python's operand order: `p_bs * dt / 3600`, `(E_BAT - e_b0) * 3600 / dt`,
//! `e_b0 + p_bat * sqrt(ETA_BAT) * dt / 3600`. Python's `min` and `max` come from [`hisim_twin::numbers`], and
//! `max(0, x)`'s integer zero is kept as `+0.0`, never Rust's `-0.0`. `sqrt` is `math.sqrt`'s correctly rounded
//! value, which Rust's `f64::sqrt` gives too.

use hisim_twin::numbers::{py_max, py_min};
use hisim_twin::{Fields, Refusal};

/// The bslib release whose equations and parameters this twin mirrors; any other release's hand-over is refused.
pub const MIRRORED_BSLIB_VERSION: &str = "0.7";

/// The seconds in an hour: bslib's `3600` in `avoid_overcharging` and `change_battery_content`.
const SECONDS_PER_HOUR: f64 = 3600.0;

/// The watts in a kilowatt: bslib's `1000` in a generic system's scaled conversion losses.
const WATT_PER_KILOWATT: f64 = 1000.0;

/// A full battery's state of charge: bslib's `1` in `get_battery_state` and the hysteresis update.
const FULL_STATE_OF_CHARGE: f64 = 1.0;

/// Python's integer `0`, the first argument of `max(0, x)` in `charge_battery` and `standby_mode`.
const PYTHON_INT_ZERO: f64 = 0.0;

/// `bslib.BatteryState`: whether one step charges or discharges the cells.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum BatteryState {
    /// `BatteryState.CHARGING`: the AC power is positive and the state of charge below the charging limit.
    Charging,
    /// `BatteryState.DISCHARGING`: the AC power is negative and the state of charge above 0.
    Discharging,
}

/// The numbers `ACBatMod.__init__` leaves in its private attributes, by the hand-over's `bslib_parameters` keys.
///
/// Rust's field names are the lower-case spelling of bslib's `_E_BAT`, `_P_AC2BAT_IN` and so on; the hand-over
/// gives them as it reads them, so a generic system's custom capacity and inverter power are already applied.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct ACBatModParameters {
    /// `_E_BAT`: mean usable battery capacity, in Wh.
    pub e_bat: f64,
    /// `_P_AC2BAT_IN`: nominal AC charging power, in W.
    pub p_ac2bat_in: f64,
    /// `_P_BAT2AC_OUT`: nominal AC discharging power, in W.
    pub p_bat2ac_out: f64,
    /// `_ETA_BAT`: mean battery efficiency, from 0 to 1.
    pub eta_bat: f64,
    /// `_AC2BAT_A_IN`: the quadratic coefficient of the charging loss curve, in W.
    pub ac2bat_a_in: f64,
    /// `_AC2BAT_B_IN`: the linear coefficient of the charging loss curve, in W.
    pub ac2bat_b_in: f64,
    /// `_AC2BAT_C_IN`: the constant of the charging loss curve, in W.
    pub ac2bat_c_in: f64,
    /// `_BAT2AC_A_OUT`: the quadratic coefficient of the discharging loss curve, in W.
    pub bat2ac_a_out: f64,
    /// `_BAT2AC_B_OUT`: the linear coefficient of the discharging loss curve, in W.
    pub bat2ac_b_out: f64,
    /// `_BAT2AC_C_OUT`: the constant of the discharging loss curve, in W.
    pub bat2ac_c_out: f64,
    /// `_SOC_THRESHOLD`: the hysteresis threshold for recharging the battery.
    pub soc_threshold: f64,
    /// `_P_AC2BAT_DEV`: mean stationary deviation of the charging power, in W.
    pub p_ac2bat_dev: f64,
    /// `_P_BAT2AC_DEV`: mean stationary deviation of the discharging power, in W.
    pub p_bat2ac_dev: f64,
    /// `_P_SYS_SOC0_DC`: standby DC consumption in the discharged state, in W.
    pub p_sys_soc0_dc: f64,
    /// `_P_SYS_SOC0_AC`: standby AC consumption in the discharged state, in W.
    pub p_sys_soc0_ac: f64,
    /// `_P_SYS_SOC1_DC`: standby DC consumption in the charged state, in W.
    pub p_sys_soc1_dc: f64,
    /// `_P_SYS_SOC1_AC`: standby AC consumption in the charged state, in W.
    pub p_sys_soc1_ac: f64,
    /// `_P_PERI_AC`: AC consumption of other system components, in W.
    pub p_peri_ac: f64,
    /// `_P_AC2BAT_MIN`: minimum AC charging power, in W.
    pub p_ac2bat_min: f64,
    /// `_P_BAT2AC_MIN`: minimum AC discharging power, in W.
    pub p_bat2ac_min: f64,
    /// `_CORR_FACTOR`: correction factor that avoids over-discharging the battery.
    pub corr_factor: f64,
}

impl ACBatModParameters {
    /// Read bslib's parameters from the hand-over's `bslib_parameters` object, as its `__init__` left them.
    ///
    /// A `null` stands for a NaN, strict JSON's spelling of it; a missing key or a value of another type fails
    /// with its name instead of becoming a default.
    ///
    /// # Errors
    /// A `ValueError` refusal for the first parameter the hand-over lacks or mistypes.
    pub fn from_fields(fields: &Fields) -> Result<Self, Refusal> {
        Ok(Self {
            e_bat: fields.f64_or_nan("E_BAT")?,
            p_ac2bat_in: fields.f64_or_nan("P_AC2BAT_IN")?,
            p_bat2ac_out: fields.f64_or_nan("P_BAT2AC_OUT")?,
            eta_bat: fields.f64_or_nan("ETA_BAT")?,
            ac2bat_a_in: fields.f64_or_nan("AC2BAT_A_IN")?,
            ac2bat_b_in: fields.f64_or_nan("AC2BAT_B_IN")?,
            ac2bat_c_in: fields.f64_or_nan("AC2BAT_C_IN")?,
            bat2ac_a_out: fields.f64_or_nan("BAT2AC_A_OUT")?,
            bat2ac_b_out: fields.f64_or_nan("BAT2AC_B_OUT")?,
            bat2ac_c_out: fields.f64_or_nan("BAT2AC_C_OUT")?,
            soc_threshold: fields.f64_or_nan("SOC_THRESHOLD")?,
            p_ac2bat_dev: fields.f64_or_nan("P_AC2BAT_DEV")?,
            p_bat2ac_dev: fields.f64_or_nan("P_BAT2AC_DEV")?,
            p_sys_soc0_dc: fields.f64_or_nan("P_SYS_SOC0_DC")?,
            p_sys_soc0_ac: fields.f64_or_nan("P_SYS_SOC0_AC")?,
            p_sys_soc1_dc: fields.f64_or_nan("P_SYS_SOC1_DC")?,
            p_sys_soc1_ac: fields.f64_or_nan("P_SYS_SOC1_AC")?,
            p_peri_ac: fields.f64_or_nan("P_PERI_AC")?,
            p_ac2bat_min: fields.f64_or_nan("P_AC2BAT_MIN")?,
            p_bat2ac_min: fields.f64_or_nan("P_BAT2AC_MIN")?,
            corr_factor: fields.f64_or_nan("CORR_FACTOR")?,
        })
    }
}

/// `ACBatMod._Results`: the AC power, the DC power and the state of charge of one bslib step.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Results {
    /// `p_bs`: the AC power of the battery system, in W; positive while it charges.
    pub p_bs: f64,
    /// `p_bat`: the DC power at the cells, in W; positive while they charge.
    pub p_bat: f64,
    /// `soc`: the state of charge at the end of the step; bslib can take it slightly below 0.
    pub soc: f64,
}

/// The keyword-only arguments of `ACBatMod.simulate`.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct SimulateRequest {
    /// `p_load`: the set point on the AC side, in W; positive to charge, negative to discharge.
    pub p_load: f64,
    /// `soc`: the state of charge at the start of the step.
    pub soc: f64,
    /// `dt`: the step length in s, an `int` in Python.
    pub dt: f64,
}

/// `bslib.ACBatMod`: the battery system's parameters and its own, unsaved recharge-hysteresis flag.
#[derive(Debug, Clone, PartialEq)]
pub struct ACBatMod {
    /// The numbers bslib's `__init__` computes with.
    pub parameters: ACBatModParameters,
    /// Whether `Manufacturer (PE) == 'Generic'`, which scales the conversion losses by the inverter power in kW.
    pub generic: bool,
    /// `_threshold`: bslib's recharge hysteresis, set after every `simulate`. It lives in the bslib object, not in
    /// the component's state, so `i_restore_state` does not reset it.
    pub threshold: bool,
    /// `p_bs_norm`: the normalised AC power of the last conversion. bslib creates this public attribute on the
    /// first charge or discharge, so the component's snapshot holds it only from then on.
    pub p_bs_norm: Option<f64>,
}

impl ACBatMod {
    /// Build the bslib object the step computes with, from the hand-over's parameters and flags.
    pub fn new(parameters: ACBatModParameters, generic: bool, threshold: bool) -> Self {
        Self { parameters, generic, threshold, p_bs_norm: None }
    }

    /// `ACBatMod.avoid_overcharging`: cap the AC power at what fills the cells, or at 90 % of their content, in W.
    ///
    /// The estimated energy `p_bs * dt / 3600` decides both caps. A NaN set point fails every comparison and is
    /// returned unchanged; an infinite one is capped, which is why it reaches the rated-power limit as a finite
    /// power.
    pub fn avoid_overcharging(&self, p_bs: f64, e_b0: f64, dt: f64) -> f64 {
        let e_bs_est = p_bs * dt / SECONDS_PER_HOUR;
        if e_bs_est > 0.0 && e_bs_est > (self.parameters.e_bat - e_b0) {
            (self.parameters.e_bat - e_b0) * SECONDS_PER_HOUR / dt
        } else if e_bs_est < 0.0 && e_bs_est.abs() > e_b0 {
            -((e_b0 * SECONDS_PER_HOUR / dt) * (1.0 - self.parameters.corr_factor))
        } else {
            p_bs
        }
    }

    /// `ACBatMod.adjust_to_stationary_deviations`: apply the deviation and the minimum charging or discharging
    /// power, in W. An offer inside the two minima, or a NaN one, becomes idle at `0.0`.
    pub fn adjust_to_stationary_deviations(&self, p_bs: f64) -> f64 {
        if p_bs > self.parameters.p_ac2bat_min {
            py_max(self.parameters.p_ac2bat_min, p_bs + self.parameters.p_ac2bat_dev)
        } else if p_bs < -self.parameters.p_bat2ac_min {
            py_min(-self.parameters.p_bat2ac_min, p_bs - self.parameters.p_bat2ac_dev)
        } else {
            0.0
        }
    }

    /// `ACBatMod.get_battery_state`: charging, discharging, or neither (`None` in Python).
    ///
    /// bslib's own `_threshold` flag lowers the charging limit from 1 to `SOC_THRESHOLD`; the component's state
    /// field of the same name is a copy and does not decide this branch.
    pub fn get_battery_state(&self, p_bs: f64, soc: f64) -> Option<BatteryState> {
        let threshold_as_number = if self.threshold { 1.0 } else { 0.0 };
        let charging_limit =
            FULL_STATE_OF_CHARGE - threshold_as_number * (FULL_STATE_OF_CHARGE - self.parameters.soc_threshold);
        if p_bs > 0.0 && soc < charging_limit {
            Some(BatteryState::Charging)
        } else if p_bs < 0.0 && soc > 0.0 {
            Some(BatteryState::Discharging)
        } else {
            None
        }
    }

    /// `ACBatMod.charge_battery`: the DC power after the quadratic AC2BAT conversion losses, in W.
    ///
    /// A generic system scales the loss curve by its inverter power in kW. `max(0, x)` is Python's integer zero
    /// when x is not above 0, published as `+0.0` and never as `-0.0`.
    pub fn charge_battery(&mut self, p_bs: f64) -> f64 {
        let p_bs_norm = p_bs / self.parameters.p_ac2bat_in;
        self.p_bs_norm = Some(p_bs_norm);
        let n = p_bs_norm;
        let p = self.parameters;
        let loss = p.ac2bat_a_in * n * n + p.ac2bat_b_in * n + p.ac2bat_c_in;
        if self.generic {
            py_max(PYTHON_INT_ZERO, p_bs - loss * (p.p_ac2bat_in / WATT_PER_KILOWATT))
        } else {
            py_max(PYTHON_INT_ZERO, p_bs - loss)
        }
    }

    /// `ACBatMod.discharge_battery`: the DC power after the quadratic BAT2AC conversion losses, in W.
    ///
    /// Unlike charging, bslib puts no floor under the result: a nearly empty battery can end a step below a state
    /// of charge of 0.
    pub fn discharge_battery(&mut self, p_bs: f64) -> f64 {
        let p_bs_norm = (p_bs / self.parameters.p_bat2ac_out).abs();
        self.p_bs_norm = Some(p_bs_norm);
        let n = p_bs_norm;
        let p = self.parameters;
        let loss = p.bat2ac_a_out * n * n + p.bat2ac_b_out * n + p.bat2ac_c_out;
        if self.generic {
            p_bs - loss * (p.p_bat2ac_out / WATT_PER_KILOWATT)
        } else {
            p_bs - loss
        }
    }

    /// `ACBatMod.standby_mode`: the AC and DC consumptions of the discharged or the charged state, in W.
    ///
    /// The DC consumption enters as `-max(0, P_SYS_SOC*_DC)`: Python's integer zero is `+0.0`, so a standby
    /// power of zero is published as `0.0`, never `-0.0`. A NaN state of charge takes the charged state's values.
    pub fn standby_mode(&self, soc: f64) -> (f64, f64) {
        let (ac, dc) = if soc <= 0.0 {
            (self.parameters.p_sys_soc0_ac, self.parameters.p_sys_soc0_dc)
        } else {
            (self.parameters.p_sys_soc1_ac, self.parameters.p_sys_soc1_dc)
        };
        (ac, negative_of_int_zero_max(dc))
    }

    /// `ACBatMod.change_battery_content`: the cells' energy after one step, in Wh.
    ///
    /// Charging multiplies by `sqrt(ETA_BAT)`, discharging divides by it, both before the step length is applied.
    pub fn change_battery_content(&self, p_bat: f64, e_b0: f64, dt: f64) -> f64 {
        if p_bat > 0.0 {
            e_b0 + p_bat * self.parameters.eta_bat.sqrt() * dt / SECONDS_PER_HOUR
        } else if p_bat < 0.0 {
            e_b0 + p_bat / self.parameters.eta_bat.sqrt() * dt / SECONDS_PER_HOUR
        } else {
            e_b0
        }
    }

    /// `ACBatMod.simulate`: one battery step, in bslib's order, returning the AC and DC power and the new SOC.
    ///
    /// The hysteresis flag is set here from the state of charge the step ends with. It is not part of the
    /// component's state, so every pass of a timestep sees the flag the previous pass left behind, as in Python.
    pub fn simulate(&mut self, request: &SimulateRequest) -> Results {
        let p = self.parameters;
        let mut p_bs = request.p_load - p.p_peri_ac;
        let e_b0 = request.soc * p.e_bat;
        p_bs = self.avoid_overcharging(p_bs, e_b0, request.dt);
        p_bs = self.adjust_to_stationary_deviations(p_bs);
        p_bs = py_max(-p.p_bat2ac_out, py_min(p.p_ac2bat_in, p_bs));
        let battery_state = self.get_battery_state(p_bs, request.soc);
        let p_bat = match battery_state {
            Some(BatteryState::Charging) => self.charge_battery(p_bs),
            Some(BatteryState::Discharging) => self.discharge_battery(p_bs),
            None => 0.0,
        };
        let (p_bs, p_bat) = if p_bat == 0.0 { self.standby_mode(request.soc) } else { (p_bs, p_bat) };
        let e_b = self.change_battery_content(p_bat, e_b0, request.dt);
        let soc = e_b / p.e_bat;
        self.threshold = (self.threshold && soc > p.soc_threshold) || soc > FULL_STATE_OF_CHARGE;
        Results { p_bs, p_bat, soc }
    }
}

/// Python's `-max(0, x)`, where `max` returns the integer `0` for an x not above zero.
///
/// Negating Rust's `0.0` would give `-0.0`, whose bit pattern differs from the `0.0` Python publishes.
fn negative_of_int_zero_max(consumption_in_watt: f64) -> f64 {
    let consumption = py_max(PYTHON_INT_ZERO, consumption_in_watt);
    if consumption == PYTHON_INT_ZERO {
        PYTHON_INT_ZERO
    } else {
        -consumption
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// bslib's generic `SG1` at 10 kWh and a 5 kW inverter, recorded from `ACBatMod.__init__`.
    fn sg1() -> ACBatMod {
        ACBatMod::new(
            ACBatModParameters {
                e_bat: 10000.0,
                p_ac2bat_in: 5000.0,
                p_bat2ac_out: 5000.0,
                eta_bat: 0.95,
                ac2bat_a_in: 35.52,
                ac2bat_b_in: -3.09,
                ac2bat_c_in: 18.23,
                bat2ac_a_out: 37.57,
                bat2ac_b_out: -3.56,
                bat2ac_c_out: 19.31,
                soc_threshold: 0.98,
                p_ac2bat_dev: 0.0,
                p_bat2ac_dev: 0.0,
                p_sys_soc0_dc: 0.0,
                p_sys_soc0_ac: 0.0,
                p_sys_soc1_dc: 0.0,
                p_sys_soc1_ac: 0.0,
                p_peri_ac: 0.0,
                p_ac2bat_min: 91.15,
                p_bat2ac_min: 96.55,
                corr_factor: 0.1,
            },
            true,
            false,
        )
    }

    /// bslib's other AC-coupled system, `S2`: no loss scaling, stationary deviations and standby consumption.
    fn s2() -> ACBatMod {
        ACBatMod::new(
            ACBatModParameters {
                e_bat: 8990.0,
                p_ac2bat_in: 3572.0,
                p_bat2ac_out: 3507.0,
                eta_bat: 0.9687,
                ac2bat_a_in: 107.9,
                ac2bat_b_in: 34.85,
                ac2bat_c_in: 35.85,
                bat2ac_a_out: 151.06,
                bat2ac_b_out: 22.76,
                bat2ac_c_out: 37.42,
                soc_threshold: 0.98,
                p_ac2bat_dev: -1.5,
                p_bat2ac_dev: -1.1,
                p_sys_soc0_dc: 0.0,
                p_sys_soc0_ac: 12.1,
                p_sys_soc1_dc: 0.1,
                p_sys_soc1_ac: 14.9,
                p_peri_ac: 1.0,
                p_ac2bat_min: 35.85,
                p_bat2ac_min: 37.42,
                corr_factor: 0.1,
            },
            false,
            false,
        )
    }

    /// Both caps of `avoid_overcharging` keep bslib's operation order; a wrong order moves the last bits.
    #[test]
    fn avoid_overcharging_caps_charging_and_discharging() {
        let battery = sg1();
        // 10 kWh at 0.5 leaves 5000 Wh; 1e12 W would add 2.5e11 Wh in 900 s, so the cap is 20000 W.
        assert_eq!(battery.avoid_overcharging(1e12, 5000.0, 900.0), 20000.0);
        // A draw of 1e12 W would take 2.5e11 Wh; 5000 Wh * 3600 / 900 * 0.9 gives the -18000 W cap.
        assert_eq!(battery.avoid_overcharging(-1e12, 5000.0, 900.0), -18000.0);
        // An offer that fits leaves the power alone, and a NaN fails both comparisons.
        assert_eq!(battery.avoid_overcharging(1000.0, 5000.0, 900.0), 1000.0);
        assert!(battery.avoid_overcharging(f64::NAN, 5000.0, 900.0).is_nan());
        // An empty battery's discharge cap is Python's -0.0, not an integer zero.
        assert_eq!(battery.avoid_overcharging(-1e12, 0.0, 900.0).to_bits(), (-0.0_f64).to_bits());
    }

    /// The three branches, their strict boundaries and a NaN offer in `adjust_to_stationary_deviations`.
    #[test]
    fn adjust_to_stationary_deviations_has_three_branches() {
        let sg1 = sg1();
        assert_eq!(sg1.adjust_to_stationary_deviations(1000.0), 1000.0);
        assert_eq!(sg1.adjust_to_stationary_deviations(-1000.0), -1000.0);
        assert_eq!(sg1.adjust_to_stationary_deviations(50.0), 0.0);
        // Python compares strictly: at the minimum the charge branch is not taken.
        assert_eq!(sg1.adjust_to_stationary_deviations(91.15), 0.0);
        assert_eq!(sg1.adjust_to_stationary_deviations(-96.55), 0.0);
        assert_eq!(sg1.adjust_to_stationary_deviations(f64::NAN), 0.0);

        let s2 = s2();
        assert_eq!(s2.adjust_to_stationary_deviations(40.0), 38.5);
        assert_eq!(s2.adjust_to_stationary_deviations(-40.0), -38.9);
        assert_eq!(s2.adjust_to_stationary_deviations(0.0), 0.0);
        assert_eq!(s2.adjust_to_stationary_deviations(f64::NAN), 0.0);
    }

    /// `get_battery_state` reads bslib's own hysteresis flag, and bslib's exact charging-limit arithmetic.
    #[test]
    fn get_battery_state_follows_bslibs_own_threshold_flag() {
        let mut battery = sg1();
        assert_eq!(battery.get_battery_state(1000.0, 0.5), Some(BatteryState::Charging));
        assert_eq!(battery.get_battery_state(-1000.0, 0.5), Some(BatteryState::Discharging));
        assert_eq!(battery.get_battery_state(0.0, 0.5), None);
        assert_eq!(battery.get_battery_state(1000.0, 1.0), None);
        assert_eq!(battery.get_battery_state(-1000.0, 0.0), None);
        battery.threshold = true;
        assert_eq!(battery.get_battery_state(1000.0, 0.979), Some(BatteryState::Charging));
        assert_eq!(battery.get_battery_state(1000.0, 0.99), None);
    }

    /// The generic loss scaling, the non-generic curve and Python's integer zero in `charge_battery`.
    #[test]
    fn charge_battery_scales_generic_losses_and_keeps_the_integer_zero() {
        assert_eq!(sg1().charge_battery(1000.0), 904.836);
        assert_eq!(s2().charge_battery(1000.0), 945.9369073758949);
        assert_eq!(sg1().charge_battery(-1.0).to_bits(), 0.0_f64.to_bits());
        assert_eq!(sg1().charge_battery(f64::NAN).to_bits(), 0.0_f64.to_bits());
    }

    /// The discharging curve has no floor, and its normalised power is `abs(p_bs / P_BAT2AC_OUT)`.
    #[test]
    fn discharge_battery_adds_the_converter_loss_without_a_floor() {
        let mut sg1 = sg1();
        assert_eq!(sg1.p_bs_norm, None);
        assert_eq!(sg1.discharge_battery(-1000.0), -1100.504);
        assert_eq!(sg1.p_bs_norm, Some(0.2));
        let mut s2 = s2();
        assert_eq!(s2.discharge_battery(-1000.0), -1056.1921278287452);
    }

    /// Both standby states use their own consumptions; the discharged state's `-max(0, 0)` is `+0.0`.
    #[test]
    fn standby_mode_has_two_states_and_publishes_the_integer_zero() {
        let s2 = s2();
        let (p_bs, p_bat) = s2.standby_mode(0.0);
        assert_eq!(p_bs, 12.1);
        assert_eq!(p_bat.to_bits(), 0.0_f64.to_bits());
        let (p_bs, p_bat) = s2.standby_mode(-0.5);
        assert_eq!(p_bs, 12.1);
        assert_eq!(p_bat.to_bits(), 0.0_f64.to_bits());
        assert_eq!(s2.standby_mode(0.5), (14.9, -0.1));
        assert_eq!(s2.standby_mode(f64::NAN), (14.9, -0.1));
    }

    /// The cells' content multiplies by `sqrt(ETA_BAT)` charging and divides by it discharging, in that order.
    #[test]
    fn change_battery_content_keeps_the_sqrt_and_the_step_order() {
        let battery = sg1();
        assert_eq!(battery.change_battery_content(900.0, 5000.0, 900.0), 5219.302872758201);
        assert_eq!(battery.change_battery_content(-900.0, 5000.0, 900.0), 4769.154870780841);
        assert_eq!(battery.change_battery_content(0.0, 5000.0, 900.0), 5000.0);
        assert_eq!(battery.change_battery_content(f64::NAN, 5000.0, 900.0), 5000.0);
    }

    /// `simulate` follows bslib's order: charging, discharging, idle, standby consumption and non-finite offers.
    #[test]
    fn simulate_reproduces_recorded_bslib_steps() {
        let charging = sg1().simulate(&SimulateRequest { p_load: 1000.0, soc: 0.5, dt: 900.0 });
        assert_eq!(charging, Results { p_bs: 1000.0, p_bat: 904.836, soc: 0.5220481260194488 });
        let discharging = sg1().simulate(&SimulateRequest { p_load: -1000.0, soc: 0.5, dt: 900.0 });
        assert_eq!(discharging, Results { p_bs: -1000.0, p_bat: -1100.504, soc: 0.471772667990422 });
        let idle = sg1().simulate(&SimulateRequest { p_load: 0.0, soc: 0.5, dt: 900.0 });
        assert_eq!(idle, Results { p_bs: 0.0, p_bat: 0.0, soc: 0.5 });
        let standby = s2().simulate(&SimulateRequest { p_load: 0.0, soc: 0.5, dt: 900.0 });
        assert_eq!(standby, Results { p_bs: 14.9, p_bat: -0.1, soc: 0.4999971745627464 });
        let peripheral = s2().simulate(&SimulateRequest { p_load: -1000.0, soc: 0.5, dt: 900.0 });
        assert_eq!(peripheral, Results { p_bs: -999.9, p_bat: -1056.0890225137407, soc: 0.4701608673266283 });
    }

    /// A NaN set point fails every comparison and idles; an infinite one is capped by `avoid_overcharging`.
    #[test]
    fn simulate_idles_on_nan_and_caps_infinite_set_points() {
        let mut battery = sg1();
        let nan = battery.simulate(&SimulateRequest { p_load: f64::NAN, soc: 0.5, dt: 900.0 });
        assert_eq!(nan, Results { p_bs: 0.0, p_bat: 0.0, soc: 0.5 });
        let inf = battery.simulate(&SimulateRequest { p_load: f64::INFINITY, soc: 0.5, dt: 900.0 });
        assert_eq!(inf, Results { p_bs: 5000.0, p_bat: 4746.7, soc: 0.6156627717912617 });
        let minus_inf = battery.simulate(&SimulateRequest { p_load: f64::NEG_INFINITY, soc: 0.5, dt: 900.0 });
        assert_eq!(minus_inf, Results { p_bs: -5000.0, p_bat: -5266.6, soc: 0.36491456027270813 });
    }

    /// bslib's `_threshold` is set only by a state of charge above 1, then held above `SOC_THRESHOLD`.
    #[test]
    fn simulate_updates_bslibs_own_hysteresis_flag() {
        let mut battery = sg1();
        battery.parameters.eta_bat = 4.0; // a charge then doubles the cells' content, to pass a SOC of 1
        let over_full = battery.simulate(&SimulateRequest { p_load: 5000.0, soc: 0.5, dt: 3600.0 });
        assert!(over_full.soc > 1.0);
        assert!(battery.threshold);
        assert_eq!(battery.get_battery_state(1000.0, 0.99), None);
        let idle = battery.simulate(&SimulateRequest { p_load: 0.0, soc: 0.5, dt: 900.0 });
        assert_eq!(idle.soc, 0.5);
        assert!(!battery.threshold);
    }
}
