//! The hplib library's heat pump (`hplib.HeatPump`): its parameter row from `hplib_database.csv`, the generic
//! model's least-squares fit, its lift `delta_t` and its `simulate`, which `CarnotCopHeatPump`
//! ([`crate::carnot_cop::HeatPump`]) wraps.
//!
//! The crate carries hplib 1.9's database itself with `include_str!` and reads it as `pandas.read_csv` does: the
//! first row of a model that appears more than once is the one `HeatPump.__init__` reads, and an empty cell is a
//! NaN. `get_parameters` mirrors `hplib.get_parameters`, `get_parameters_fit`, `fit_p_th_ref`,
//! `fit_func_p_th_ref` and the module-level `simulate`; the fit calls [`crate::minpack::lmdif`].

use hisim_component::Refusal;

use crate::carnot_cop::HeatPump;
use crate::hplib_operation::HplibResult;
use crate::minpack;

/// hplib 1.9's heat-pump database, copied unchanged from the installed package.
const HPLIB_DATABASE_CSV: &str = include_str!("../data/hplib_database.csv");

/// The model name whose row is a generic fit, not one manufacturer's machine.
const GENERIC_MODEL_NAME: &str = "Generic";

/// hplib's water-side specific heat, `cp`, in J/(kg K).
const WATER_SPECIFIC_HEAT_J_PER_KG_K: f64 = 4200.0;

/// hplib's temperature rise across the secondary side of the machine, in K.
const SECONDARY_TEMPERATURE_RISE_IN_KELVIN: f64 = 5.0;

/// The outlet temperature hplib fits and rates the reference power at, in degC.
const REFERENCE_OUTLET_TEMPERATURE_IN_CELSIUS: f64 = 52.0;

/// The ambient temperature hplib fits and rates the reference power at, in degC.
const REFERENCE_AMBIENT_TEMPERATURE_IN_CELSIUS: f64 = -7.0;

/// The source temperatures of the air/water, brine/water and water/water reference points, in degC.
const REFERENCE_SOURCE_TEMPERATURES_IN_CELSIUS: [f64; 3] = [-7.0, 0.0, 10.0];

/// The outdoor temperature of hplib's cooling reference point, in degC.
const COOLING_REFERENCE_OUTDOOR_TEMPERATURE_IN_CELSIUS: f64 = 35.0;

/// The source temperature of hplib's cooling reference point, in degC.
const COOLING_REFERENCE_SOURCE_TEMPERATURE_IN_CELSIUS: f64 = 7.0;

/// hplib's average share of the heating reference electricity a cooling machine draws.
const COOLING_ELECTRICAL_REFERENCE_SHARE: f64 = 0.6852;

/// `p_th_min` of the module-level `simulate` calls in `fit_func_p_th_ref`, in W.
const NO_MINIMAL_THERMAL_POWER_IN_WATT: f64 = 0.0;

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
    /// `COP_ref`, the reference coefficient of performance.
    pub cop_ref: f64,
    /// `P_th_c_ref [W]`, the generic air/water machine's reference cooling power.
    pub p_th_c_ref: f64,
    /// `EER_ref`, the generic air/water machine's reference energy efficiency ratio.
    pub eer_ref: f64,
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

impl HplibParams {
    /// One of the parameter fields by the column name hplib and the recorded cases use.
    pub fn field(&self, column: &str) -> Option<f64> {
        match column {
            "Group" => Some(self.group_id),
            "p1_P_el_h [1/°C]" => Some(self.p1_p_el_h),
            "p2_P_el_h [1/°C]" => Some(self.p2_p_el_h),
            "p3_P_el_h [-]" => Some(self.p3_p_el_h),
            "p4_P_el_h [1/°C]" => Some(self.p4_p_el_h),
            "p1_COP [-]" => Some(self.p1_cop),
            "p2_COP [-]" => Some(self.p2_cop),
            "p3_COP [-]" => Some(self.p3_cop),
            "p4_COP [-]" => Some(self.p4_cop),
            "P_el_h_ref [W]" => Some(self.p_el_ref),
            "P_th_h_ref [W]" => Some(self.p_th_ref),
            "COP_ref" => Some(self.cop_ref),
            "P_th_c_ref [W]" => Some(self.p_th_c_ref),
            "EER_ref" => Some(self.eer_ref),
            "p1_EER [-]" => Some(self.p1_eer),
            "p2_EER [-]" => Some(self.p2_eer),
            "p3_EER [-]" => Some(self.p3_eer),
            "p4_EER [-]" => Some(self.p4_eer),
            "p1_P_el_c [1/°C]" => Some(self.p1_p_el_c),
            "p2_P_el_c [1/°C]" => Some(self.p2_p_el_c),
            "p3_P_el_c [-]" => Some(self.p3_p_el_c),
            "p4_P_el_c [1/°C]" => Some(self.p4_p_el_c),
            "P_el_c_ref [W]" => Some(self.p_el_col_ref),
            _ => None,
        }
    }
}

/// hplib's database, parsed from its CSV text with the column names as `pandas.read_csv` reads them.
#[derive(Debug)]
struct Database {
    /// The first line's column names.
    headers: Vec<String>,
    /// Every following line's cells, including trailing empty ones.
    rows: Vec<Vec<String>>,
}

impl Database {
    /// `hplib.load_database`: read the CSV the library ships, keeping the first row of repeated model names.
    ///
    /// # Errors
    /// A `ValueError` refusal if the copied database is empty or a row has another number of cells.
    fn load() -> Result<Self, Refusal> {
        let mut lines = HPLIB_DATABASE_CSV.lines();
        let header = lines.next().ok_or_else(|| Refusal::value_error("hplib's database has no header."))?;
        let headers = csv_line(header);
        let mut rows = Vec::new();
        for line in lines.filter(|line| !line.is_empty()) {
            let row = csv_line(line);
            if row.len() != headers.len() {
                return Err(Refusal::value_error(format!(
                    "hplib's database row has {} cells, its header {}.",
                    row.len(),
                    headers.len()
                )));
            }
            rows.push(row);
        }
        Ok(Self { headers, rows })
    }

    /// The index of one named column.
    fn column(&self, name: &str) -> Result<usize, Refusal> {
        self.headers
            .iter()
            .position(|header| header == name)
            .ok_or_else(|| Refusal::value_error(format!("hplib's database has no column {name}.")))
    }

    /// A cell as `pandas.read_csv` reads it: an empty cell is a NaN.
    fn number(&self, row: &[String], name: &str) -> Result<f64, Refusal> {
        let index = self.column(name)?;
        let cell =
            row.get(index).ok_or_else(|| Refusal::value_error(format!("hplib's database row has no cell {name}.")))?;
        if cell.is_empty() {
            return Ok(f64::NAN);
        }
        cell.parse::<f64>()
            .map_err(|error| Refusal::value_error(format!("hplib's database cell {name} is {cell}: {error}.")))
    }

    /// The first row whose `Model` equals `model`, as hplib's `df.loc[df['Model'] == model]` and `.array[0]` give it.
    fn named_row(&self, model: &str) -> Result<HplibParams, Refusal> {
        let model_column = self.column("Model")?;
        let row = self
            .rows
            .iter()
            .find(|row| row.get(model_column).map(String::as_str) == Some(model))
            .ok_or_else(|| Refusal::new("IndexError", "index 0 is out of bounds for axis 0 with size 0"))?;
        self.params_of_row(row)
    }

    /// `parameters.iloc[group_id - 1:group_id]` of the six `Generic` rows, in database order.
    fn generic_row(&self, group_id: i64) -> Result<HplibParams, Refusal> {
        let model_column = self.column("Model")?;
        let rows: Vec<&Vec<String>> = self
            .rows
            .iter()
            .filter(|row| row.get(model_column).map(String::as_str) == Some(GENERIC_MODEL_NAME))
            .collect();
        let index = group_id.checked_sub(1).ok_or_else(Self::empty_row_refusal)?;
        let index = usize::try_from(index).map_err(|_error| Self::empty_row_refusal())?;
        let row = rows.get(index).copied().ok_or_else(Self::empty_row_refusal)?;
        self.params_of_row(row)
    }

    /// The empty `DataFrame`'s `IndexError`, which hplib raises when no named or generic row is selected.
    fn empty_row_refusal() -> Refusal {
        Refusal::new("IndexError", "index 0 is out of bounds for axis 0 with size 0")
    }

    /// The parameter row `hplib.HeatPump.__init__` reads, with the NaNs of empty cells.
    fn params_of_row(&self, row: &[String]) -> Result<HplibParams, Refusal> {
        Ok(HplibParams {
            group_id: self.number(row, "Group")?,
            p1_p_el_h: self.number(row, "p1_P_el_h [1/°C]")?,
            p2_p_el_h: self.number(row, "p2_P_el_h [1/°C]")?,
            p3_p_el_h: self.number(row, "p3_P_el_h [-]")?,
            p4_p_el_h: self.number(row, "p4_P_el_h [1/°C]")?,
            p1_cop: self.number(row, "p1_COP [-]")?,
            p2_cop: self.number(row, "p2_COP [-]")?,
            p3_cop: self.number(row, "p3_COP [-]")?,
            p4_cop: self.number(row, "p4_COP [-]")?,
            p_el_ref: self.number(row, "P_el_h_ref [W]")?,
            p_th_ref: self.number(row, "P_th_h_ref [W]")?,
            cop_ref: self.number(row, "COP_ref")?,
            p_th_c_ref: self.number(row, "P_th_c_ref [W]")?,
            eer_ref: f64::NAN,
            p1_eer: self.number(row, "p1_EER [-]")?,
            p2_eer: self.number(row, "p2_EER [-]")?,
            p3_eer: self.number(row, "p3_EER [-]")?,
            p4_eer: self.number(row, "p4_EER [-]")?,
            p1_p_el_c: self.number(row, "p1_P_el_c [1/°C]")?,
            p2_p_el_c: self.number(row, "p2_P_el_c [1/°C]")?,
            p3_p_el_c: self.number(row, "p3_P_el_c [-]")?,
            p4_p_el_c: self.number(row, "p4_P_el_c [1/°C]")?,
            p_el_col_ref: self.number(row, "P_el_c_ref [W]")?,
            cp: WATER_SPECIFIC_HEAT_J_PER_KG_K,
        })
    }
}

/// One CSV line, with the quoted model names that hold commas but without the quotes themselves.
fn csv_line(line: &str) -> Vec<String> {
    let mut cells = Vec::new();
    let mut cell = String::new();
    let mut in_quotes = false;
    let mut characters = line.chars().peekable();
    while let Some(character) = characters.next() {
        match character {
            '"' if in_quotes && characters.peek() == Some(&'"') => {
                cell.push('"');
                characters.next();
            }
            '"' => in_quotes = !in_quotes,
            ',' if !in_quotes => cells.push(std::mem::take(&mut cell)),
            _ => cell.push(character),
        }
    }
    cells.push(cell);
    cells
}

/// `hplib.get_parameters`' four whole numbers, as `MoreAdvancedHeatPumpHPLib.__init__` passes them.
#[derive(Debug, Clone, Copy)]
pub struct ParametersRequest {
    /// The generic model's hplib group, 1 to 6; ignored for a named model.
    pub group_id: i64,
    /// The primary-side temperature the fit is evaluated at, in degC.
    pub t_in: i64,
    /// The secondary-side flow temperature the fit is evaluated at, in degC.
    pub t_out: i64,
    /// The thermal power the fit is scaled to, in whole W.
    pub p_th: i64,
}

/// One generic fit: its database row, the set point and the reference source temperature of its group.
#[derive(Debug, Clone, Copy)]
struct FitContext {
    /// The generic row whose coefficients the fit evaluates.
    row: HplibParams,
    /// The set point of `fit_func_p_th_ref`.
    request: ParametersRequest,
    /// `t_in_fix` of `get_parameters_fit`, in degC.
    reference_source_temperature_in_celsius: f64,
}

impl FitContext {
    /// `fit_func_p_th_ref`: the difference between hplib's thermal power at `p_th` and the stated set point, in W.
    fn residual(&self, p_th: f64) -> f64 {
        let parameters = get_parameters_fit(self.row, p_th, self.reference_source_temperature_in_celsius);
        let t_amb = if matches!(self.request.group_id, 1 | 4) {
            self.request.t_in as f64
        } else {
            REFERENCE_AMBIENT_TEMPERATURE_IN_CELSIUS
        };
        let p_th_calc = fit_thermal_power(&parameters, &self.request, t_amb);
        p_th_calc - self.request.p_th as f64
    }
}

/// `hplib.get_parameters`: a named model's first database row, or the fitted reference powers of a generic one.
///
/// # Errors
/// A `ValueError` refusal when the generic machine's COP plane is at most one at the set point, an `IndexError`
/// when the model or the generic group has no database row, and a `ValueError` for a malformed copied database.
pub fn get_parameters(model: &str, group_id: i64, t_in: i64, t_out: i64, p_th: i64) -> Result<HplibParams, Refusal> {
    let database = Database::load()?;
    if model != GENERIC_MODEL_NAME {
        return database.named_row(model);
    }
    let row = database.generic_row(group_id)?;
    let request = ParametersRequest { group_id, t_in, t_out, p_th };
    let reference_source_temperature_in_celsius = reference_source_temperature(group_id)?;
    let context = FitContext { row, request, reference_source_temperature_in_celsius };
    let p_th_ref = fit_p_th_ref(&context);
    let cop_at_set_point = row.p1_cop * t_in as f64
        + row.p2_cop * t_out as f64
        + row.p3_cop
        + row.p4_cop * REFERENCE_AMBIENT_TEMPERATURE_IN_CELSIUS;
    if cop_at_set_point <= HPLIB_HEATING_ROD_ALONE_MAXIMAL_COP {
        return Err(Refusal::value_error("COP too low! Increase t_in or decrease t_out."));
    }
    let cop_ref = reference_cop(&row, reference_source_temperature_in_celsius);
    let p_el_ref = p_th_ref / cop_ref;
    let mut parameters = row;
    parameters.p_th_ref = p_th_ref;
    parameters.p_el_ref = p_el_ref;
    parameters.cop_ref = cop_ref;
    if group_id == 1 {
        let eer_ref = cooling_eer_ref(&row);
        parameters.p_th_c_ref = p_el_ref * COOLING_ELECTRICAL_REFERENCE_SHARE * eer_ref;
        parameters.p_el_col_ref = p_el_ref * COOLING_ELECTRICAL_REFERENCE_SHARE;
        parameters.eer_ref = eer_ref;
    }
    Ok(parameters)
}

/// `t_in_hp = [-7, 0, 10]` of `get_parameters` and `get_parameters_fit`, by hplib group.
fn reference_source_temperature(group_id: i64) -> Result<f64, Refusal> {
    let index = match group_id {
        1 | 4 => 0,
        2 | 5 => 1,
        3 | 6 => 2,
        _ => return Err(Refusal::new("UnboundLocalError", "local variable 't_in_fix' referenced before assignment")),
    };
    Ok(REFERENCE_SOURCE_TEMPERATURES_IN_CELSIUS[index])
}

/// `cop_ref` of `get_parameters` and `get_parameters_fit`: hplib's COP plane at the reference point.
fn reference_cop(row: &HplibParams, reference_source_temperature_in_celsius: f64) -> f64 {
    row.p1_cop * reference_source_temperature_in_celsius
        + row.p2_cop * REFERENCE_OUTLET_TEMPERATURE_IN_CELSIUS
        + row.p3_cop
        + row.p4_cop * REFERENCE_AMBIENT_TEMPERATURE_IN_CELSIUS
}

/// `eer_ref` of the generic air/water machine's cooling reference point.
fn cooling_eer_ref(row: &HplibParams) -> f64 {
    row.p1_eer * COOLING_REFERENCE_OUTDOOR_TEMPERATURE_IN_CELSIUS
        + row.p2_eer * COOLING_REFERENCE_SOURCE_TEMPERATURE_IN_CELSIUS
        + row.p3_eer
        + row.p4_eer * COOLING_REFERENCE_OUTDOOR_TEMPERATURE_IN_CELSIUS
}

/// `hplib.get_parameters_fit`: scale the generic row's reference powers to one trial thermal power.
fn get_parameters_fit(row: HplibParams, p_th: f64, reference_source_temperature_in_celsius: f64) -> HplibParams {
    let mut parameters = row;
    parameters.p_th_ref = p_th;
    let cop_ref = reference_cop(&row, reference_source_temperature_in_celsius);
    parameters.p_el_ref = p_th / cop_ref;
    parameters.cop_ref = cop_ref;
    parameters
}

/// `hplib.fit_p_th_ref`: SciPy's least-squares fit of the reference thermal power, in W.
fn fit_p_th_ref(context: &FitContext) -> f64 {
    minpack::lmdif(|p_th| context.residual(p_th))
}

/// The module-level `hplib.simulate`'s `P_th` for the scalar heating calls of `fit_func_p_th_ref`, in W.
fn fit_thermal_power(parameters: &HplibParams, request: &ParametersRequest, t_amb_in: f64) -> f64 {
    let p = parameters;
    let group = p.group_id;
    let t_in_secondary = request.t_out.saturating_sub(5) as f64;
    let t_out = t_in_secondary + SECONDARY_TEMPERATURE_RISE_IN_KELVIN;
    let mut t_in = request.t_in as f64;
    let mut t_amb = t_amb_in;
    if group == 1.0 || group == 4.0 {
        t_amb = t_in;
    }
    if (1.0..=3.0).contains(&group) {
        let cop = p.p1_cop * t_in + p.p2_cop * t_out + p.p3_cop + p.p4_cop * t_amb;
        let mut p_el = p.p_el_ref * (p.p1_p_el_h * t_in + p.p2_p_el_h * t_out + p.p3_p_el_h + p.p4_p_el_h * t_amb);
        if group == 1.0 {
            t_in = -7.0;
            t_amb = t_in;
        } else if group == 2.0 {
            t_amb = -7.0;
        }
        let p_el_25 =
            0.25 * p.p_el_ref * (p.p1_p_el_h * t_in + p.p2_p_el_h * t_out + p.p3_p_el_h + p.p4_p_el_h * t_amb);
        if p_el < p_el_25 {
            p_el = p_el_25;
        }
        let mut p_th = p_el * cop;
        if cop <= 1.0 {
            p_th = p.p_th_ref;
        } else if p_th < NO_MINIMAL_THERMAL_POWER_IN_WATT {
            if p.p_el_ref > NO_MINIMAL_THERMAL_POWER_IN_WATT / cop {
                p_th = NO_MINIMAL_THERMAL_POWER_IN_WATT;
            } else {
                p_th = p.p_el_ref * cop + p.p_th_ref;
            }
        }
        return p_th;
    }
    if (4.0..=6.0).contains(&group) {
        let p_el = (p.p1_p_el_h * t_in + p.p2_p_el_h * t_out + p.p3_p_el_h + p.p4_p_el_h * t_amb) * p.p_el_ref;
        let cop = p.p1_cop * t_in + p.p2_cop * t_out + p.p3_cop + p.p4_cop * t_amb;
        let mut p_th = p_el * cop;
        if cop <= 1.0 {
            p_th = p.p_th_ref;
        } else if p_th < NO_MINIMAL_THERMAL_POWER_IN_WATT {
            p_th += p.p_th_ref;
        }
        return p_th;
    }
    f64::NAN
}

impl HeatPump {
    /// hplib's group as the integer `int(group_id)` Python computes.
    pub(crate) fn group_as_int(&self) -> i64 {
        self.params.group_id as i64
    }

    /// The hplib groups whose compressor modulates (1 air, 2 brine, 3 water).
    pub(crate) fn is_regulated(&self) -> bool {
        matches!(self.group_as_int(), 1..=3)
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
            return Err(Refusal::value_error("Cooling is only possible with heat pumps of group id = 1."));
        }
        let mut t_in = t_in_primary;
        let t_out = if mode == 1 { t_in_secondary + delta_t } else { t_in_secondary - delta_t };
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
                p_el = p.p_el_ref * (p.p1_p_el_h * t_in + p.p2_p_el_h * t_out + p.p3_p_el_h + p.p4_p_el_h * t_amb);
                if group == 1.0 {
                    t_in = -7.0;
                    t_amb = t_in;
                } else if group == 2.0 {
                    t_amb = -7.0;
                }
                let p_el_25 =
                    0.25 * p.p_el_ref * (p.p1_p_el_h * t_in + p.p2_p_el_h * t_out + p.p3_p_el_h + p.p4_p_el_h * t_amb);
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
                p_el = (p.p1_p_el_c * t_in + p.p2_p_el_c * t_out + p.p3_p_el_c + p.p4_p_el_c * t_amb) * p.p_el_col_ref;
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
            p_el = (p.p1_p_el_h * t_in + p.p2_p_el_h * t_out + p.p3_p_el_h + p.p4_p_el_h * t_amb) * p.p_el_ref;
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
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::carnot_cop::{carnot_cop, SourceType};
    use hisim_component::PythonNumber;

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
                cop_ref: 1.4136206588052005,
                p_th_c_ref: 12570.836315315224,
                eer_ref: 3.2781667648165467,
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
            delta_t: PythonNumber::int(5),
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
        assert_eq!(results.electrical_power_in_watt, results.thermal_power_in_watt / cop);
        assert_eq!(results.mass_flow_in_kg_per_second, (results.thermal_power_in_watt / (5.0 * 4200.0)).abs());
    }

    #[test]
    fn maximal_outlet_is_hplibs_cop_one_line() {
        let pump = generic_air();
        let outlet = pump.maximal_outlet_temperature_in_celsius(0.0, 0.0);
        assert!((outlet - 69.04).abs() < 0.01, "{outlet}");
        // At the line hplib's COP plane is exactly 1.
        let cop =
            pump.params.p1_cop * 0.0 + pump.params.p2_cop * outlet + pump.params.p3_cop + pump.params.p4_cop * 0.0;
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
