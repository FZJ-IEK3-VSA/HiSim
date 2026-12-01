//! bslib 0.7's `load_parameters` and `ACBatMod`, mirrored in plain Rust from the release's own database.
//!
//! This module mirrors `bslib/bslib.py`: `load_parameters` reads `bslib_database.csv` as pandas does (the column
//! names stripped of their units, an empty cell a NaN), `ACBatMod.__init__` derives the model's numbers in bslib's
//! order, and the step's `avoid_overcharging`, `adjust_to_stationary_deviations`, `get_battery_state`,
//! `charge_battery`, `discharge_battery`, `standby_mode`, `change_battery_content` and `simulate` use them. A generic
//! system's capacity, inverter power and minimum powers are scaled by the configuration's two sizes.
//!
//! Every expression keeps Python's operand order: `p_bs * dt / 3600`, `(E_BAT - e_b0) * 3600 / dt`,
//! `e_b0 + p_bat * sqrt(ETA_BAT) * dt / 3600`. Python's `min` and `max` come from [`hisim_component::numbers`], and
//! `max(0, x)`'s integer zero is kept as `+0.0`, never Rust's `-0.0`. `sqrt` is `math.sqrt`'s correctly rounded
//! value, which Rust's `f64::sqrt` gives too.

use hisim_component::numbers::{py_max, py_min};
use hisim_component::Refusal;

/// bslib 0.7's database, byte for byte; the copy fixes the release whose equations and rows this module mirrors.
const DATABASE: &str = include_str!("../data/bslib_database.csv");

/// The unit labels `load_parameters` removes from the header's column names, in bslib's order.
const COLUMN_UNITS: [&str; 5] = ["[W]", "[V]", "[s]", "[kWh]", "[-coupled]"];

/// `Manufacturer (PE)` says whether a system is generic, whose loss curves scale by the inverter power.
const GENERIC_MANUFACTURER: &str = "Generic";

/// The seconds in an hour: bslib's `3600` in `avoid_overcharging` and `change_battery_content`.
const SECONDS_PER_HOUR: f64 = 3600.0;

/// bslib's `1000`: W in a kW, Wh in a kWh, and the divisor of a generic inverter's power in its loss curves.
const WATT_PER_KILOWATT: f64 = 1000.0;

/// bslib's `100`, which turns the database's `eta_BAT` percentage into an efficiency from 0 to 1.
const PERCENT: f64 = 100.0;

/// bslib's `0.1` correction factor that avoids over-discharging the battery.
const CORRECTION_FACTOR: f64 = 0.1;

/// A full battery's state of charge: bslib's `1` in `get_battery_state` and the hysteresis update.
const FULL_STATE_OF_CHARGE: f64 = 1.0;

/// Python's integer `0`, the first argument of `max(0, x)` in `charge_battery` and `standby_mode`.
const PYTHON_INT_ZERO: f64 = 0.0;

/// One row of bslib's database, as `load_parameters` returns it for one system id.
///
/// Fields keep the stripped column names Python's `ACBatMod.__init__` reads; an empty cell is a NaN, as pandas gives.
#[derive(Debug, Clone, PartialEq)]
pub struct SystemRow {
    /// `Manufacturer (PE)`: `Generic` for a system sized by the configuration.
    pub manufacturer: String,
    /// `E_BAT`: mean usable capacity, in kWh.
    pub e_bat: f64,
    /// `P_AC2BAT_in`: nominal AC charging power, in W.
    pub p_ac2bat_in: f64,
    /// `P_BAT2AC_out`: nominal AC discharging power, in W.
    pub p_bat2ac_out: f64,
    /// `eta_BAT`: mean battery efficiency, in percent.
    pub eta_bat: f64,
    /// `AC2BAT_a_in`: the quadratic coefficient of the charging loss curve, in W.
    pub ac2bat_a_in: f64,
    /// `AC2BAT_b_in`: the linear coefficient of the charging loss curve, in W.
    pub ac2bat_b_in: f64,
    /// `AC2BAT_c_in`: the constant of the charging loss curve, in W.
    pub ac2bat_c_in: f64,
    /// `BAT2AC_a_out`: the quadratic coefficient of the discharging loss curve, in W.
    pub bat2ac_a_out: f64,
    /// `BAT2AC_b_out`: the linear coefficient of the discharging loss curve, in W.
    pub bat2ac_b_out: f64,
    /// `BAT2AC_c_out`: the constant of the discharging loss curve, in W.
    pub bat2ac_c_out: f64,
    /// `SOC_h`: the hysteresis threshold for recharging the battery.
    pub soc_h: f64,
    /// `P_AC2BAT_DEV`: mean stationary deviation of the charging power, in W.
    pub p_ac2bat_dev: f64,
    /// `P_BAT2AC_DEV`: mean stationary deviation of the discharging power, in W.
    pub p_bat2ac_dev: f64,
    /// `P_SYS_SOC0_DC`: standby DC consumption in the discharged state, in W.
    pub p_sys_soc0_dc: f64,
    /// `P_SYS_SOC0_AC`: standby AC consumption in the discharged state, in W.
    pub p_sys_soc0_ac: f64,
    /// `P_SYS_SOC1_DC`: standby DC consumption in the charged state, in W.
    pub p_sys_soc1_dc: f64,
    /// `P_SYS_SOC1_AC`: standby AC consumption in the charged state, in W.
    pub p_sys_soc1_ac: f64,
    /// `P_PERI_AC`: AC consumption of other system components, in W.
    pub p_peri_ac: f64,
}

impl SystemRow {
    /// Read the row's cells under the column names `load_parameters` leaves after stripping their units.
    ///
    /// # Errors
    /// A `ValueError` refusal if a column or cell is missing, or a number cell holds anything but a number or an
    /// empty cell.
    fn from_columns(columns: &Columns<'_>) -> Result<Self, Refusal> {
        Ok(Self {
            manufacturer: columns.text("Manufacturer (PE)")?.to_string(),
            e_bat: columns.number("E_BAT")?,
            p_ac2bat_in: columns.number("P_AC2BAT_in")?,
            p_bat2ac_out: columns.number("P_BAT2AC_out")?,
            eta_bat: columns.number("eta_BAT")?,
            ac2bat_a_in: columns.number("AC2BAT_a_in")?,
            ac2bat_b_in: columns.number("AC2BAT_b_in")?,
            ac2bat_c_in: columns.number("AC2BAT_c_in")?,
            bat2ac_a_out: columns.number("BAT2AC_a_out")?,
            bat2ac_b_out: columns.number("BAT2AC_b_out")?,
            bat2ac_c_out: columns.number("BAT2AC_c_out")?,
            soc_h: columns.number("SOC_h")?,
            p_ac2bat_dev: columns.number("P_AC2BAT_DEV")?,
            p_bat2ac_dev: columns.number("P_BAT2AC_DEV")?,
            p_sys_soc0_dc: columns.number("P_SYS_SOC0_DC")?,
            p_sys_soc0_ac: columns.number("P_SYS_SOC0_AC")?,
            p_sys_soc1_dc: columns.number("P_SYS_SOC1_DC")?,
            p_sys_soc1_ac: columns.number("P_SYS_SOC1_AC")?,
            p_peri_ac: columns.number("P_PERI_AC")?,
        })
    }
}

/// The keyword-only custom sizes of `ACBatMod.__init__`, resolved by the configuration's reader.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct CustomSizes {
    /// `p_inv_custom`: the custom PV inverter power, in W.
    pub p_inv_custom: f64,
    /// `e_bat_custom`: the custom battery capacity, in kWh.
    pub e_bat_custom: f64,
}

/// The stripped header's names and one row's cells, with the readers `load_parameters` needs.
struct Columns<'a> {
    /// The column names, in the database's order.
    names: &'a [String],
    /// The row's cells, in the same order.
    cells: &'a [String],
}

impl<'a> Columns<'a> {
    /// The position of a column name after `load_parameters` stripped its unit and whitespace.
    ///
    /// # Errors
    /// A `ValueError` refusal if the database has no such column.
    fn position(&self, name: &str) -> Result<usize, Refusal> {
        self.names
            .iter()
            .position(|column| column == name)
            .ok_or_else(|| Refusal::value_error(format!("bslib's database has no {name} column.")))
    }

    /// The text of one cell; an empty cell is pandas' NaN for a numeric column, read by [`Self::number`].
    ///
    /// # Errors
    /// A `ValueError` refusal if the column is missing or its row has no cell there.
    fn text(&self, name: &str) -> Result<&'a str, Refusal> {
        let index = self.position(name)?;
        self.cells
            .get(index)
            .map(String::as_str)
            .ok_or_else(|| Refusal::value_error(format!("bslib's database row has no {name} cell.")))
    }

    /// A number cell, with an empty cell read as a NaN, as pandas' `read_csv` gives.
    ///
    /// # Errors
    /// A `ValueError` refusal if the cell is missing or is neither a number nor empty.
    fn number(&self, name: &str) -> Result<f64, Refusal> {
        let text = self.text(name)?.trim();
        if text.is_empty() {
            return Ok(f64::NAN);
        }
        text.parse::<f64>().map_err(|_| {
            Refusal::value_error(format!("bslib's database holds {text:?} in {name}, which is not a number."))
        })
    }
}

/// `bslib.load_parameters`: the first row whose `ID` is `system_id`, read as pandas' `read_csv` does.
///
/// # Errors
/// A `ValueError` refusal with bslib's own message if the database holds no such system, or if a needed column or
/// cell is missing.
pub fn load_parameters(system_id: &str) -> Result<SystemRow, Refusal> {
    let mut lines = DATABASE.lines();
    let header = lines.next().ok_or_else(|| Refusal::value_error("bslib's database has no header."))?;
    let names: Vec<String> = csv_cells(header).iter().map(|raw| column_name(raw)).collect();
    let cells =
        lines.map(csv_cells).find(|cells| cells.first().is_some_and(|id| id == system_id)).ok_or_else(|| {
            Refusal::value_error(format!("Parameters for model {system_id} could not be found in database."))
        })?;
    SystemRow::from_columns(&Columns { names: &names, cells: &cells })
}

/// Split one CSV line into its cells, honouring the double quotes around a model name that holds a comma.
fn csv_cells(line: &str) -> Vec<String> {
    let mut cells = Vec::new();
    let mut cell = String::new();
    let mut quoted = false;
    let mut characters = line.chars().peekable();
    while let Some(character) = characters.next() {
        match character {
            '"' if quoted && characters.peek() == Some(&'"') => {
                cell.push('"');
                characters.next();
            }
            '"' => quoted = !quoted,
            ',' if !quoted => cells.push(std::mem::take(&mut cell)),
            _ => cell.push(character),
        }
    }
    cells.push(cell);
    cells
}

/// `database.columns.str.replace(..., regex=True).str.strip()`: remove bslib's unit labels and trim the name.
fn column_name(raw: &str) -> String {
    let mut name = raw.to_string();
    for unit in COLUMN_UNITS {
        name = name.replace(unit, "");
    }
    name.trim().to_string()
}

/// `bslib.BatteryState`: whether one step charges or discharges the cells.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum BatteryState {
    /// `BatteryState.CHARGING`: the AC power is positive and the state of charge below the charging limit.
    Charging,
    /// `BatteryState.DISCHARGING`: the AC power is negative and the state of charge above 0.
    Discharging,
}

/// The numbers `ACBatMod.__init__` leaves in its private attributes, derived from the database's row.
///
/// Rust's field names are the lower-case spelling of bslib's `_E_BAT`, `_P_AC2BAT_IN` and so on. A generic system's
/// custom capacity and inverter power are applied by [`Self::from_row`], in the order bslib applies them.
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
    /// `ACBatMod.__init__`: derive the model's numbers from one database row and the custom sizes.
    ///
    /// The efficiency percentage becomes a fraction, the two minimum powers start as the loss curves' constants,
    /// and a generic system then replaces the capacity, the two rated powers and the two minima with its custom
    /// values. Every multiplication keeps bslib's operand order, in particular `C_IN * (p_inv_custom / 1000)`.
    pub fn from_row(row: &SystemRow, sizes: &CustomSizes, generic: bool) -> Self {
        let mut parameters = Self {
            e_bat: row.e_bat * WATT_PER_KILOWATT,
            p_ac2bat_in: row.p_ac2bat_in,
            p_bat2ac_out: row.p_bat2ac_out,
            eta_bat: row.eta_bat / PERCENT,
            ac2bat_a_in: row.ac2bat_a_in,
            ac2bat_b_in: row.ac2bat_b_in,
            ac2bat_c_in: row.ac2bat_c_in,
            bat2ac_a_out: row.bat2ac_a_out,
            bat2ac_b_out: row.bat2ac_b_out,
            bat2ac_c_out: row.bat2ac_c_out,
            soc_threshold: row.soc_h,
            p_ac2bat_dev: row.p_ac2bat_dev,
            p_bat2ac_dev: row.p_bat2ac_dev,
            p_sys_soc0_dc: row.p_sys_soc0_dc,
            p_sys_soc0_ac: row.p_sys_soc0_ac,
            p_sys_soc1_dc: row.p_sys_soc1_dc,
            p_sys_soc1_ac: row.p_sys_soc1_ac,
            p_peri_ac: row.p_peri_ac,
            p_ac2bat_min: row.ac2bat_c_in,
            p_bat2ac_min: row.bat2ac_c_out,
            corr_factor: CORRECTION_FACTOR,
        };
        if generic {
            parameters.p_ac2bat_in = sizes.p_inv_custom;
            parameters.p_bat2ac_out = sizes.p_inv_custom;
            parameters.e_bat = sizes.e_bat_custom * WATT_PER_KILOWATT;
            parameters.p_ac2bat_min = row.ac2bat_c_in * (sizes.p_inv_custom / WATT_PER_KILOWATT);
            parameters.p_bat2ac_min = row.bat2ac_c_out * (sizes.p_inv_custom / WATT_PER_KILOWATT);
        }
        parameters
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
    /// `ACBatMod.__init__`: load the system's row, derive its parameters and start with the hysteresis unset.
    ///
    /// `load_parameters` runs before bslib looks at the custom sizes. The configuration's reader has resolved both
    /// sizes, so bslib's `TypeError` for a missing custom size of a generic system cannot be reached here; the
    /// component's own size check runs before this constructor. `p_bs_norm` is not created until the first charge
    /// or discharge, as in Python.
    ///
    /// # Errors
    /// A `ValueError` refusal if the system id is not in bslib's database, or the database cannot be read.
    pub fn from_system(system_id: &str, sizes: &CustomSizes) -> Result<Self, Refusal> {
        let row = load_parameters(system_id)?;
        let generic = row.manufacturer == GENERIC_MANUFACTURER;
        let parameters = ACBatModParameters::from_row(&row, sizes, generic);
        Ok(Self::from_parameters(parameters, generic, false))
    }

    /// Build the model from numbers its `__init__` has derived and its hysteresis flag as it stands.
    pub fn from_parameters(parameters: ACBatModParameters, generic: bool, threshold: bool) -> Self {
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

    // The bslib 0.7 database is a fixed external table, shipped as `data/bslib_database.csv`; the harness checks
    // the crate's copy against the installed bslib. Every cell a test uses names its source on its own line.
    const SG1_ETA_BAT: f64 = 95.0; // source: data/bslib_database.csv, row SG1, eta_BAT (percent)
    const SG1_A_IN: f64 = 35.52; // source: data/bslib_database.csv, row SG1, AC2BAT_a_in (W)
    const SG1_B_IN: f64 = -3.09; // source: data/bslib_database.csv, row SG1, AC2BAT_b_in (W)
    const SG1_C_IN: f64 = 18.23; // source: data/bslib_database.csv, row SG1, AC2BAT_c_in (W)
    const SG1_A_OUT: f64 = 37.57; // source: data/bslib_database.csv, row SG1, BAT2AC_a_out (W)
    const SG1_B_OUT: f64 = -3.56; // source: data/bslib_database.csv, row SG1, BAT2AC_b_out (W)
    const SG1_C_OUT: f64 = 19.31; // source: data/bslib_database.csv, row SG1, BAT2AC_c_out (W)
    const SOC_H: f64 = 0.98; // source: data/bslib_database.csv, rows SG1 and S2, SOC_h
    const S2_E_BAT: f64 = 8.99; // source: data/bslib_database.csv, row S2, E_BAT (kWh)
    const S2_P_AC2BAT_IN: f64 = 3572.0; // source: data/bslib_database.csv, row S2, P_AC2BAT_in (W)
    const S2_P_BAT2AC_OUT: f64 = 3507.0; // source: data/bslib_database.csv, row S2, P_BAT2AC_out (W)
    const S2_ETA_BAT: f64 = 96.87; // source: data/bslib_database.csv, row S2, eta_BAT (percent)
    const S2_A_IN: f64 = 107.9; // source: data/bslib_database.csv, row S2, AC2BAT_a_in (W)
    const S2_B_IN: f64 = 34.85; // source: data/bslib_database.csv, row S2, AC2BAT_b_in (W)
    const S2_C_IN: f64 = 35.85; // source: data/bslib_database.csv, row S2, AC2BAT_c_in (W)
    const S2_A_OUT: f64 = 151.06; // source: data/bslib_database.csv, row S2, BAT2AC_a_out (W)
    const S2_B_OUT: f64 = 22.76; // source: data/bslib_database.csv, row S2, BAT2AC_b_out (W)
    const S2_C_OUT: f64 = 37.42; // source: data/bslib_database.csv, row S2, BAT2AC_c_out (W)
    const S2_AC2BAT_DEV: f64 = -1.5; // source: data/bslib_database.csv, row S2, P_AC2BAT_DEV (W)
    const S2_BAT2AC_DEV: f64 = -1.1; // source: data/bslib_database.csv, row S2, P_BAT2AC_DEV (W)
    const S2_SYS_SOC0_AC: f64 = 12.1; // source: data/bslib_database.csv, row S2, P_SYS_SOC0_AC (W)
    const S2_SYS_SOC1_AC: f64 = 14.9; // source: data/bslib_database.csv, row S2, P_SYS_SOC1_AC (W)
    const S2_SYS_SOC1_DC: f64 = 0.1; // source: data/bslib_database.csv, row S2, P_SYS_SOC1_DC (W)
    const S2_P_PERI_AC: f64 = 1.0; // source: data/bslib_database.csv, row S2, P_PERI_AC (W)

    /// bslib's generic `SG1` at 10 kWh and a 5 kW inverter, built from the database as Python builds it.
    fn sg1() -> ACBatMod {
        ACBatMod::from_system("SG1", &CustomSizes { p_inv_custom: 5000.0, e_bat_custom: 10.0 })
            .expect("SG1 is a system")
    }

    /// bslib's other AC-coupled system, `S2`: no loss scaling, stationary deviations and standby consumption.
    fn s2() -> ACBatMod {
        ACBatMod::from_system("S2", &CustomSizes { p_inv_custom: 5000.0, e_bat_custom: 10.0 }).expect("S2 is a system")
    }

    /// A model with round fitted curves, round efficiency and no standby or peripheral draw, so a whole step's
    /// numbers can be worked out by hand: 10 kWh, 2 kW rated, minima of 10 W, `sqrt(ETA_BAT) = 0.5`, and loss
    /// curves `100 n² + 10` W. A generic model scales those losses by its inverter power in kW (2).
    fn round_model(generic: bool) -> ACBatMod {
        let mut p = sg1().parameters;
        p.e_bat = 10000.0;
        p.p_ac2bat_in = 2000.0;
        p.p_bat2ac_out = 2000.0;
        p.eta_bat = 0.25;
        p.ac2bat_a_in = 100.0;
        p.ac2bat_b_in = 0.0;
        p.ac2bat_c_in = 10.0;
        p.bat2ac_a_out = 100.0;
        p.bat2ac_b_out = 0.0;
        p.bat2ac_c_out = 10.0;
        p.soc_threshold = SOC_H;
        p.p_ac2bat_dev = 0.0;
        p.p_bat2ac_dev = 0.0;
        p.p_sys_soc0_dc = 0.0;
        p.p_sys_soc0_ac = 0.0;
        p.p_sys_soc1_dc = 0.0;
        p.p_sys_soc1_ac = 0.0;
        p.p_peri_ac = 0.0;
        p.p_ac2bat_min = 10.0;
        p.p_bat2ac_min = 10.0;
        ACBatMod::from_parameters(p, generic, false)
    }

    /// A generic system built with the wrong custom size, or with the row's own size left in place, would charge
    /// and discharge a battery of the wrong rating. Its 10 kWh become 10 000 Wh, its 5 kW both rated powers, each
    /// minimum is the row's curve constant times the inverter power in kW, and eta_BAT's percent becomes a fraction.
    #[test]
    fn a_generic_system_scales_its_row_by_the_custom_sizes() {
        let battery = sg1();
        assert!(battery.generic);
        assert!(!battery.threshold);
        assert_eq!(battery.p_bs_norm, None);
        assert_eq!(
            battery.parameters,
            ACBatModParameters {
                e_bat: 10.0 * WATT_PER_KILOWATT,
                p_ac2bat_in: 5000.0,
                p_bat2ac_out: 5000.0,
                eta_bat: SG1_ETA_BAT / PERCENT,
                ac2bat_a_in: SG1_A_IN,
                ac2bat_b_in: SG1_B_IN,
                ac2bat_c_in: SG1_C_IN,
                bat2ac_a_out: SG1_A_OUT,
                bat2ac_b_out: SG1_B_OUT,
                bat2ac_c_out: SG1_C_OUT,
                soc_threshold: SOC_H,
                p_ac2bat_dev: 0.0,
                p_bat2ac_dev: 0.0,
                p_sys_soc0_dc: 0.0,
                p_sys_soc0_ac: 0.0,
                p_sys_soc1_dc: 0.0,
                p_sys_soc1_ac: 0.0,
                p_peri_ac: 0.0,
                p_ac2bat_min: SG1_C_IN * (5000.0 / WATT_PER_KILOWATT),
                p_bat2ac_min: SG1_C_OUT * (5000.0 / WATT_PER_KILOWATT),
                corr_factor: CORRECTION_FACTOR,
            }
        );
        // Both minima are linear in the inverter power and the capacity in the configured kWh.
        let doubled = ACBatMod::from_system("SG1", &CustomSizes { p_inv_custom: 10000.0, e_bat_custom: 20.0 })
            .expect("SG1 is a system");
        assert_eq!(doubled.parameters.e_bat, 2.0 * battery.parameters.e_bat);
        assert_eq!(doubled.parameters.p_ac2bat_min, 2.0 * battery.parameters.p_ac2bat_min);
        assert_eq!(doubled.parameters.p_bat2ac_min, 2.0 * battery.parameters.p_bat2ac_min);
    }

    /// A non-generic system that applied the custom sizes, scaled its minima or lost a standby or deviation cell
    /// would run a different battery than its row describes. Every number must come from the row, ignoring the
    /// two sizes a caller supplies: its 8.99 kWh become 8 990 Wh and its minima stay the curves' constants.
    #[test]
    fn a_non_generic_system_takes_every_number_from_its_row() {
        let battery = s2();
        assert!(!battery.generic);
        assert_eq!(
            battery.parameters,
            ACBatModParameters {
                e_bat: S2_E_BAT * WATT_PER_KILOWATT,
                p_ac2bat_in: S2_P_AC2BAT_IN,
                p_bat2ac_out: S2_P_BAT2AC_OUT,
                eta_bat: S2_ETA_BAT / PERCENT,
                ac2bat_a_in: S2_A_IN,
                ac2bat_b_in: S2_B_IN,
                ac2bat_c_in: S2_C_IN,
                bat2ac_a_out: S2_A_OUT,
                bat2ac_b_out: S2_B_OUT,
                bat2ac_c_out: S2_C_OUT,
                soc_threshold: SOC_H,
                p_ac2bat_dev: S2_AC2BAT_DEV,
                p_bat2ac_dev: S2_BAT2AC_DEV,
                p_sys_soc0_dc: 0.0,
                p_sys_soc0_ac: S2_SYS_SOC0_AC,
                p_sys_soc1_dc: S2_SYS_SOC1_DC,
                p_sys_soc1_ac: S2_SYS_SOC1_AC,
                p_peri_ac: S2_P_PERI_AC,
                p_ac2bat_min: S2_C_IN,
                p_bat2ac_min: S2_C_OUT,
                corr_factor: CORRECTION_FACTOR,
            }
        );
        let other =
            ACBatMod::from_system("S2", &CustomSizes { p_inv_custom: 1.0, e_bat_custom: 1.0 }).expect("S2 is a system");
        assert_eq!(other.parameters, battery.parameters);
    }

    /// bslib computes a generic minimum as `C * (p_inv_custom / 1000)`, with the division first. Writing
    /// `C * p_inv_custom / 1000` instead changes the last bits and would break the harness's bit-for-bit check.
    /// With the row's 18.23 W and a round 100 W inverter those two orders give different floats.
    #[test]
    fn the_generic_minimum_powers_keep_bslibs_operand_order() {
        let p_inv_custom = 100.0;
        let battery =
            ACBatMod::from_system("SG1", &CustomSizes { p_inv_custom, e_bat_custom: 10.0 }).expect("a system");
        let charging = SG1_C_IN * (p_inv_custom / WATT_PER_KILOWATT);
        let discharging = SG1_C_OUT * (p_inv_custom / WATT_PER_KILOWATT);
        assert_eq!(battery.parameters.p_ac2bat_min, charging);
        assert_eq!(battery.parameters.p_bat2ac_min, discharging);
        assert_ne!(charging, SG1_C_IN * p_inv_custom / WATT_PER_KILOWATT, "the two orders differ in the last bit");
        assert_ne!(discharging, SG1_C_OUT * p_inv_custom / WATT_PER_KILOWATT);
        // Four times the inverter power gives four times both minima, as the linear scaling law says.
        let bigger =
            ACBatMod::from_system("SG1", &CustomSizes { p_inv_custom: 400.0, e_bat_custom: 10.0 }).expect("a system");
        assert_eq!(bigger.parameters.p_ac2bat_min, 4.0 * charging);
        assert_eq!(bigger.parameters.p_bat2ac_min, 4.0 * discharging);
    }

    /// A column name left with its unit, a quoted comma split into two cells, or an empty cell read as 0 rather
    /// than pandas' NaN would give the constructor another system's numbers (or a refusal at the wrong place).
    #[test]
    fn load_parameters_reads_the_database_as_pandas_does() {
        assert_eq!(column_name("P_AC2BAT_in [W]"), "P_AC2BAT_in");
        assert_eq!(column_name("Type [-coupled]"), "Type");
        let s2_line = DATABASE.lines().nth(2).expect("the S2 row");
        assert_eq!(csv_cells(s2_line)[2], "Junelight Smart Battery 9,9"); // source: data/bslib_database.csv, row S2, Model (PE)
        let s2 = load_parameters("S2").expect("S2 is a system");
        assert_eq!(s2.manufacturer, "Siemens"); // source: data/bslib_database.csv, row S2, Manufacturer (PE)
        assert_eq!(s2.e_bat, S2_E_BAT);
        assert_eq!(s2.ac2bat_c_in, S2_C_IN);
        assert_eq!(s2.soc_h, SOC_H);
        let sg1 = load_parameters("SG1").expect("SG1 is a system");
        assert_eq!(sg1.ac2bat_c_in, SG1_C_IN);
        assert_eq!(sg1.eta_bat, SG1_ETA_BAT);
        // Rows with an empty cell hold pandas' NaN, which the charging bounds then refuse.
        assert!(load_parameters("S3").expect("S3 is a system").p_ac2bat_in.is_nan());
        assert!(load_parameters("INV1").expect("INV1 is a system").e_bat.is_nan());
    }

    /// An unknown system id must fail with bslib's own `ValueError` and message, so a caller sees the id it asked
    /// for rather than a battery built from another row.
    #[test]
    fn an_unknown_system_id_is_refused_with_bslibs_message() {
        let error = load_parameters("NO_SUCH_SYSTEM").expect_err("not a system");
        assert_eq!(error.class_name, "ValueError");
        assert_eq!(error.message, "Parameters for model NO_SUCH_SYSTEM could not be found in database.");
    }

    /// A charge that would overfill the cells, or a draw that would empty them, must be capped to the energy the
    /// cells can take; a NaN must pass through unchanged, and an empty battery's draw must be Python's `-0.0`.
    #[test]
    fn avoid_overcharging_caps_charging_and_discharging() {
        // 10 kWh at SOC 0.5 leaves 5 000 Wh free and holds 5 000 Wh. An infinite or 1e12 W offer would add
        // far more than that in 900 s, so the cap is (10 000 − 5 000) × 3600 / 900 = 20 000 W.
        let battery = sg1();
        let cap = 5000.0 * SECONDS_PER_HOUR / 900.0;
        assert_eq!(battery.avoid_overcharging(f64::INFINITY, 5000.0, 900.0), cap);
        assert_eq!(battery.avoid_overcharging(1e12, 5000.0, 900.0), cap);
        assert_eq!(cap, 20000.0);
        // A draw is capped at 1 − 0.1 = 90 % of the content: −(5 000 × 3600 / 900 × 0.9) = −18 000 W.
        let draw_cap = -(5000.0 * SECONDS_PER_HOUR / 900.0 * (1.0 - CORRECTION_FACTOR));
        assert_eq!(battery.avoid_overcharging(f64::NEG_INFINITY, 5000.0, 900.0), draw_cap);
        assert_eq!(battery.avoid_overcharging(-1e12, 5000.0, 900.0), draw_cap);
        assert_eq!(draw_cap, -18000.0);
        // 1 000 W for 900 s is 250 Wh, within both the free capacity and the cells' content.
        assert_eq!(battery.avoid_overcharging(1000.0, 5000.0, 900.0), 1000.0);
        assert_eq!(battery.avoid_overcharging(-1000.0, 5000.0, 900.0), -1000.0);
        // NaN fails every comparison, so neither cap takes it.
        assert!(battery.avoid_overcharging(f64::NAN, 5000.0, 900.0).is_nan());
        // bslib computes the cap as (E − e0) × 3600 / dt, not (E − e0) / dt × 3600. With 123 Wh free and a
        // 900 s step the former is 492.0 W and the latter a different float, so the bits name the order.
        let free = 123.0;
        let e_b0 = battery.parameters.e_bat - free;
        let order = battery.avoid_overcharging(1e12, e_b0, 900.0);
        assert_eq!(order, free * SECONDS_PER_HOUR / 900.0);
        assert_eq!(order, 492.0);
        assert_ne!(order, free / 900.0 * SECONDS_PER_HOUR);
        // An empty battery's cap is Python's -0.0: bslib negates a +0.0, not an integer zero.
        assert_eq!(battery.avoid_overcharging(f64::NEG_INFINITY, 0.0, 900.0).to_bits(), (-0.0_f64).to_bits());
    }

    /// An offer above the charging minimum gets the deviation added, one below the discharging minimum gets it
    /// subtracted; an offer inside the minima, exactly at a boundary, NaN or `-0.0` must idle at Python's `0.0`.
    #[test]
    fn adjust_to_stationary_deviations_has_three_branches() {
        let sg1 = sg1(); // no stationary deviations, minima 18.23 × 5 = 91.15 W and 19.31 × 5 = 96.55 W
        let charging_min = SG1_C_IN * (5000.0 / WATT_PER_KILOWATT);
        let discharging_min = SG1_C_OUT * (5000.0 / WATT_PER_KILOWATT);
        assert_eq!(sg1.parameters.p_ac2bat_min, charging_min);
        assert_eq!(sg1.parameters.p_bat2ac_min, discharging_min);
        assert_eq!(sg1.adjust_to_stationary_deviations(1000.0), 1000.0);
        assert_eq!(sg1.adjust_to_stationary_deviations(-1000.0), -1000.0);
        assert_eq!(sg1.adjust_to_stationary_deviations(50.0), 0.0);
        assert_eq!(sg1.adjust_to_stationary_deviations(charging_min), 0.0); // Python compares strictly
        assert_eq!(sg1.adjust_to_stationary_deviations(-discharging_min), 0.0);
        assert_eq!(sg1.adjust_to_stationary_deviations(f64::NAN), 0.0);
        assert_eq!(sg1.adjust_to_stationary_deviations(-0.0), 0.0);

        // S2's deviations: +40 W charging becomes 40 − 1.5 = 38.5 W, −40 W discharging becomes
        // −40 − (−1.1) = −38.9 W. Neither 40 W offer reaches the other branch's minimum.
        let s2 = s2();
        assert_eq!(s2.adjust_to_stationary_deviations(40.0), 40.0 + S2_AC2BAT_DEV);
        assert_eq!(s2.adjust_to_stationary_deviations(-40.0), -40.0 - S2_BAT2AC_DEV);
        assert_eq!(s2.adjust_to_stationary_deviations(0.0), 0.0);
        assert_eq!(s2.adjust_to_stationary_deviations(f64::NAN), 0.0);
        // Just above the minimum, Python's `max(minimum, offer + deviation)` keeps the minimum:
        // 36 − 1.5 = 34.5 W is raised to the row's 35.85 W.
        assert_eq!(s2.adjust_to_stationary_deviations(36.0), S2_C_IN);
        assert_eq!(s2.adjust_to_stationary_deviations(-38.0), -S2_C_OUT);
    }

    /// `get_battery_state` must read bslib's own hysteresis flag, whose charging limit is
    /// 1 − flag × (1 − SOC_h): with the flag set the limit falls from 1 to the row's 0.98. A NaN state of charge
    /// fails both comparisons and must never charge or discharge, and `-0.0` is not above 0.
    #[test]
    fn get_battery_state_follows_bslibs_own_threshold_flag() {
        let mut battery = sg1();
        assert_eq!(battery.get_battery_state(1000.0, 0.5), Some(BatteryState::Charging));
        assert_eq!(battery.get_battery_state(-1000.0, 0.5), Some(BatteryState::Discharging));
        assert_eq!(battery.get_battery_state(0.0, 0.5), None);
        assert_eq!(battery.get_battery_state(1000.0, 1.0), None);
        assert_eq!(battery.get_battery_state(-1000.0, 0.0), None);
        assert_eq!(battery.get_battery_state(-1000.0, -0.0), None);
        assert_eq!(battery.get_battery_state(1000.0, f64::NAN), None);
        assert_eq!(battery.get_battery_state(-1000.0, f64::NAN), None);
        battery.threshold = true;
        assert_eq!(battery.get_battery_state(1000.0, 0.5), Some(BatteryState::Charging));
        assert_eq!(battery.get_battery_state(1000.0, 0.979), Some(BatteryState::Charging));
        assert_eq!(battery.get_battery_state(1000.0, SOC_H), None);
        assert_eq!(battery.get_battery_state(1000.0, 0.99), None);
        // The flag does not affect discharging: it is only the recharge hysteresis.
        assert_eq!(battery.get_battery_state(-1000.0, 0.99), Some(BatteryState::Discharging));
    }

    /// A charge whose fitted loss is taken without the generic inverter scaling, or whose negative or NaN result
    /// is published as `-0.0` instead of Python's integer zero, would give the cells the wrong power and energy.
    #[test]
    fn charge_battery_scales_generic_losses_and_keeps_the_integer_zero() {
        let mut generic = round_model(true);
        assert_eq!(generic.p_bs_norm, None);
        // 1 000 W at a 2 000 W rating gives n = 0.5; the curve 100 n² + 10 gives 35 W, scaled by 2 kW / 1 kW
        // = 2 to 70 W: DC = 1 000 − 70 = 930 W, and the normalized power is 0.5.
        assert_eq!(generic.charge_battery(1000.0), 930.0);
        assert_eq!(generic.p_bs_norm, Some(0.5));
        // A non-generic system does not scale the loss: DC = 1 000 − 35 = 965 W.
        let mut fixed = round_model(false);
        assert_eq!(fixed.charge_battery(1000.0), 965.0);
        // Python's `max(0, x)` returns the integer 0 for a negative or NaN result, published as +0.0.
        assert_eq!(generic.charge_battery(-1.0).to_bits(), 0.0_f64.to_bits());
        assert_eq!(generic.charge_battery(f64::NAN).to_bits(), 0.0_f64.to_bits());
    }

    /// A discharge must add the converter's loss to the draw (a negative DC power) with no floor, so a nearly
    /// empty battery can end below 0; its normalized power is `abs(p_bs / P_BAT2AC_OUT)`.
    #[test]
    fn discharge_battery_adds_the_converter_loss_without_a_floor() {
        let mut generic = round_model(true);
        assert_eq!(generic.p_bs_norm, None);
        // n = |−1 000/2 000| = 0.5, the curve's 35 W scales to 70 W: DC = −1 000 − 70 = −1 070 W.
        assert_eq!(generic.discharge_battery(-1000.0), -1070.0);
        assert_eq!(generic.p_bs_norm, Some(0.5));
        // No floor: even a draw smaller than the curve's constant remains negative, whatever its sign.
        assert!(generic.discharge_battery(-1.0) < 0.0);
        assert_eq!(generic.discharge_battery(1000.0), 930.0); // the curve depends on |n| only
        let mut fixed = round_model(false);
        assert_eq!(fixed.discharge_battery(-1000.0), -1035.0);
        assert!(fixed.discharge_battery(f64::NAN).is_nan());
    }

    /// Standby must take the discharged state's AC and DC consumptions at or below SOC 0 and the charged state's
    /// otherwise; a NaN state of charge takes the charged branch, and `-max(0, x)` must publish Python's +0.0
    /// rather than `-0.0` when a consumption is 0 or negative.
    #[test]
    fn standby_mode_has_two_states_and_publishes_the_integer_zero() {
        let mut battery = round_model(true);
        battery.parameters.p_sys_soc0_ac = 12.0;
        battery.parameters.p_sys_soc0_dc = 0.0;
        battery.parameters.p_sys_soc1_ac = 14.0;
        battery.parameters.p_sys_soc1_dc = 0.2;
        assert_eq!(battery.standby_mode(0.0), (12.0, 0.0));
        assert_eq!(battery.standby_mode(0.0).1.to_bits(), 0.0_f64.to_bits());
        assert_eq!(battery.standby_mode(-0.5), (12.0, 0.0));
        assert_eq!(battery.standby_mode(0.5), (14.0, -0.2));
        assert_eq!(battery.standby_mode(f64::NAN), (14.0, -0.2)); // NaN fails `soc <= 0`

        // A negative DC consumption is clamped by `max(0, x)` before the negation.
        battery.parameters.p_sys_soc1_dc = -1.0;
        assert_eq!(battery.standby_mode(0.5).0, 14.0);
        assert_eq!(battery.standby_mode(0.5).1.to_bits(), 0.0_f64.to_bits());
    }

    /// Charging must multiply the DC power by `sqrt(ETA_BAT)` and discharging divide by it, both before the step
    /// length is applied; a zero, `-0.0` or NaN DC power leaves the cells' content alone.
    #[test]
    fn change_battery_content_keeps_the_sqrt_and_the_step_order() {
        // ETA_BAT = 0.25, so its square root is exactly 0.5. 900 W for 900 s adds
        // 900 × 0.5 × 900 / 3600 = 112.5 Wh: 5 000 + 112.5 = 5 112.5 Wh.
        let battery = round_model(true);
        assert_eq!(battery.change_battery_content(900.0, 5000.0, 900.0), 5112.5);
        // Discharging divides: −900 / 0.5 × 900 / 3600 = −450 Wh, so 4 550 Wh.
        assert_eq!(battery.change_battery_content(-900.0, 5000.0, 900.0), 4550.0);
        assert_eq!(battery.change_battery_content(0.0, 5000.0, 900.0), 5000.0);
        assert_eq!(battery.change_battery_content(-0.0, 5000.0, 900.0), 5000.0);
        assert_eq!(battery.change_battery_content(f64::NAN, 5000.0, 900.0), 5000.0);
        // bslib multiplies by dt and divides by 3600 last: with 1 100 W and a 300 s step,
        // 1 100 × 0.5 × 300 / 3600 and 1 100 × 0.5 × (300 / 3600) round to different floats.
        let left_to_right = 1100.0 * 0.5 * 300.0 / SECONDS_PER_HOUR;
        assert_ne!(left_to_right, 1100.0 * 0.5 * (300.0 / SECONDS_PER_HOUR));
        assert_eq!(battery.change_battery_content(1100.0, 5000.0, 300.0), 5000.0 + left_to_right);
    }

    /// A step must be the composition of its parts: the peripheral draw, the caps, the fitted loss curve, the
    /// standby consumption and the cells' efficiency. A step that skipped one of them would break these laws,
    /// all worked out from a model with round numbers; the harness compares every recorded step with Python live.
    #[test]
    fn simulate_composes_the_offer_the_loss_curve_and_the_cells_content() {
        let mut model = round_model(true);
        // 10 kWh at SOC 0.5 is 5 000 Wh. A 1 000 W charge is below the 2 000 W rating, above the 10 W minimum
        // and fits the free 5 000 Wh, so it passes unchanged. The scaled 70 W loss gives 930 W DC, and
        // 930 W × 0.5 × 900 s / 3600 = 116.25 Wh raises the content to 5 116.25 Wh (SOC 0.511625).
        assert_eq!(
            model.simulate(&SimulateRequest { p_load: 1000.0, soc: 0.5, dt: 900.0 }),
            Results { p_bs: 1000.0, p_bat: 930.0, soc: (5000.0 + 930.0 * 0.5 * 900.0 / SECONDS_PER_HOUR) / 10000.0 }
        );
        // A 1 000 W draw gives −1 070 W DC and −1 070 / 0.5 × 900 / 3600 = −535 Wh (SOC 0.4465).
        assert_eq!(
            model.simulate(&SimulateRequest { p_load: -1000.0, soc: 0.5, dt: 900.0 }),
            Results {
                p_bs: -1000.0,
                p_bat: -1070.0,
                soc: (5000.0 + (-1070.0) / 0.5 * 900.0 / SECONDS_PER_HOUR) / 10000.0,
            }
        );
        // With no standby or peripheral consumption, an idle step leaves the cells exactly as they were.
        assert_eq!(
            model.simulate(&SimulateRequest { p_load: 0.0, soc: 0.5, dt: 900.0 }),
            Results { p_bs: 0.0, p_bat: 0.0, soc: 0.5 }
        );
        // The peripheral draw is subtracted from the offer before the caps: 2 001 W − 1 W is the 2 000 W
        // rating, so n = 1, the loss is (100 + 10) × 2 = 220 W and DC = 1 780 W.
        model.parameters.p_peri_ac = 1.0;
        let rated = model.simulate(&SimulateRequest { p_load: 2001.0, soc: 0.5, dt: 900.0 });
        assert_eq!(rated.p_bs, 2000.0);
        assert_eq!(rated.p_bat, 1780.0);
        assert_eq!(model.p_bs_norm, Some(1.0));
        // An idle step still pays the charged state's standby: 14 W AC and −0.2 W DC, which over 900 s
        // removes 0.2 / 0.5 × 900 / 3600 = 0.1 Wh from the cells.
        model.parameters.p_sys_soc1_ac = 14.0;
        model.parameters.p_sys_soc1_dc = 0.2;
        assert_eq!(
            model.simulate(&SimulateRequest { p_load: 0.0, soc: 0.5, dt: 900.0 }),
            Results { p_bs: 14.0, p_bat: -0.2, soc: (5000.0 + (-0.2) / 0.5 * 900.0 / SECONDS_PER_HOUR) / 10000.0 }
        );
    }

    /// An edge that took the wrong branch would publish an infinite, a negative-zero or a NaN power the energy
    /// manager cannot use. A NaN set point fails every comparison and must idle; an infinite one is capped by
    /// `avoid_overcharging` and then by the rated power; a subnormal or `-0.0` offer is below both minima.
    #[test]
    fn simulate_idles_on_nan_and_caps_infinite_set_points() {
        let mut battery = round_model(true);
        let nan = battery.simulate(&SimulateRequest { p_load: f64::NAN, soc: 0.5, dt: 900.0 });
        assert_eq!(nan, Results { p_bs: 0.0, p_bat: 0.0, soc: 0.5 });
        assert_eq!(battery.p_bs_norm, None); // no conversion happened

        // +infinity is capped to the filling power (20 000 W) and then to the 2 000 W rating; n = 1 gives
        // a 220 W scaled loss and 1 780 W DC, which add 1 780 × 0.5 × 900 / 3600 = 222.5 Wh.
        let inf = battery.simulate(&SimulateRequest { p_load: f64::INFINITY, soc: 0.5, dt: 900.0 });
        assert_eq!(inf.p_bs, 2000.0);
        assert_eq!(inf.p_bat, 1780.0);
        assert_eq!(inf.soc, (5000.0 + 1780.0 * 0.5 * 900.0 / SECONDS_PER_HOUR) / 10000.0);
        // −infinity is capped to 90 % of the content (−18 000 W) and then to the −2 000 W rating;
        // DC = −2 000 − 220 = −2 220 W, which removes 2 220 / 0.5 × 900 / 3600 = 1 110 Wh.
        let minus_inf = battery.simulate(&SimulateRequest { p_load: f64::NEG_INFINITY, soc: 0.5, dt: 900.0 });
        assert_eq!(minus_inf.p_bs, -2000.0);
        assert_eq!(minus_inf.p_bat, -2220.0);
        assert_eq!(minus_inf.soc, (5000.0 + (-2220.0) / 0.5 * 900.0 / SECONDS_PER_HOUR) / 10000.0);
        for tiny in [1e-300, -1e-300, -0.0] {
            let idle = battery.simulate(&SimulateRequest { p_load: tiny, soc: 0.5, dt: 900.0 });
            assert_eq!(idle, Results { p_bs: 0.0, p_bat: 0.0, soc: 0.5 }, "{tiny}");
            assert_eq!(idle.p_bs.to_bits(), 0.0_f64.to_bits());
        }
    }

    /// bslib's `_threshold` is set only by a state of charge above 1, then held while the SOC stays above
    /// `SOC_h` and cleared below it. A flag that were saved with the component's state, or cleared too early,
    /// would let the battery recharge before it falls below its threshold.
    #[test]
    fn simulate_updates_bslibs_own_hysteresis_flag() {
        let mut battery = round_model(true);
        battery.parameters.eta_bat = 16.0; // sqrt = 4: a rated charge then quadruples the cells' gain
        let over_full = battery.simulate(&SimulateRequest { p_load: 2000.0, soc: 0.5, dt: 3600.0 });
        assert!(over_full.soc > 1.0);
        assert!(battery.threshold);
        assert_eq!(battery.get_battery_state(1000.0, 0.99), None); // charging limit is now 0.98
        assert_eq!(battery.get_battery_state(1000.0, 0.97), Some(BatteryState::Charging));
        // A step that ends at 0.99 holds the flag: it is above SOC_h = 0.98.
        let held = battery.simulate(&SimulateRequest { p_load: 0.0, soc: 0.99, dt: 900.0 });
        assert_eq!(held.soc, 0.99);
        assert!(battery.threshold);
        // A step that ends at 0.5 clears it: `threshold && soc > SOC_h` is false and soc is not above 1.
        let idle = battery.simulate(&SimulateRequest { p_load: 0.0, soc: 0.5, dt: 900.0 });
        assert_eq!(idle.soc, 0.5);
        assert!(!battery.threshold);
    }
}
