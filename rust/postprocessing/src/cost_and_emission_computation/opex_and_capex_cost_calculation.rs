//! `hisim/postprocessing/cost_and_emission_computation/opex_and_capex_cost_calculation.py`: the run's two cost tables
//! (bead 4fhq.37.5).
//!
//! Python's `opex_calculation` and `capex_calculation` walk `building_objects_in_district_list`, ask the components
//! of each building for their `OpexCostDataClass` / `CapexCostDataClass`, round every figure, sum the totals per
//! building and over the run, and return `[headline] + rows` after writing a CSV file. The Rust port is given those
//! per-component answers, so it holds no component, run or simulation state; [`CostTable::to_csv`] gives the text
//! Python's `pd.DataFrame(rows, columns=headline).to_csv(index=False, header=True, sep=";")` writes, and the
//! functions themselves write no file.
//!
//! A component is given its [`ComponentRole`] instead of its Python class: the role is what the two `isinstance`
//! tests of the Python functions decide. A cost data class with no KPI tag stands for Python's
//! `any(v is None for v in asdict(costs).values())`, the numbers never being missing in Rust. The shared crate's
//! `py_round` is Python `float`'s round. An opex answer's four figures go through `np_around` instead: a meter's
//! figures are `numpy.float64` sums of a result column, whose `round` is numpy's, and the two differ where the scaled
//! figure lands on a half (bead o6a.37 makes Python round them one way).

use hisim_component::numbers::{np_around, py_float_repr, py_round};
use hisim_component::{py_str_repr, Refusal};
use serde::ser::{SerializeSeq, Serializer};
use serde::{Deserialize, Serialize};

use crate::{CapexCostDataClass, OpexCostDataClass};

/// `ComponentWrapper.my_component`'s role in the two tables: the two `isinstance` tests of Python's functions.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ComponentRole {
    /// `MoreAdvancedHeatPumpHPLib` or `SimpleHeatSource`: left out of the `without_hp` totals.
    HeatPump,
    /// `ElectricityMeter`, `GasMeter`, `FuelMeter` or `L2GenericEnergyManagementSystem`: in opex its row goes
    /// after the totals and its figures are summed into no group.
    Meter,
    /// Every other class.
    Other,
}

/// One component as the table functions read it, with the cost data class it answered.
#[derive(Debug, Clone, Deserialize)]
pub struct CostedComponent<C> {
    /// `component.component_name`, which names the component's row.
    pub component_name: String,
    /// `component.component_id.building_label`, the building whose group the component belongs to.
    pub building_label: String,
    /// What the component's class means to the tables.
    pub role: ComponentRole,
    /// `dataclasses.asdict` of the answer, or `None` where the function never asked this component (its building
    /// is not one of `building_objects_in_district_list`).
    pub costs: Option<C>,
}

/// What a table function reads of the run, as the oracle's `inputs_json` writes it.
#[derive(Debug, Clone, Deserialize)]
pub struct TableInputs<C> {
    /// `simulation_parameters.multiple_buildings`: whether per-building subtotal rows are written.
    pub multiple_buildings: bool,
    /// `building_objects_in_district_list`, in the order given.
    pub buildings: Vec<String>,
    /// Every component in the simulator's order, in that order.
    pub components: Vec<CostedComponent<C>>,
}

/// One cell of a cost table: a Python `str`, `float`, `int` or `None`.
#[derive(Debug, Clone, PartialEq)]
pub enum TableCell {
    /// A string, written with the CSV writer's quoting.
    Text(String),
    /// A Python float, written as Python's `repr` spells it (`0.0`, `25.0`, `13.57`).
    Float(f64),
    /// A Python int, which keeps its own spelling in an `object` or `int64` column.
    Integer(i64),
    /// Python's `None`, and the `NaN` pandas puts in the cells of a row shorter than the headline.
    Missing,
}

impl Serialize for TableCell {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        match self {
            Self::Text(text) => serializer.serialize_str(text),
            // `serde_json` writes a non-finite float as `null`, as the oracle's `cell` writes it.
            Self::Float(value) => serializer.serialize_f64(*value),
            Self::Integer(value) => serializer.serialize_i64(*value),
            Self::Missing => serializer.serialize_none(),
        }
    }
}

/// `[headline] + rows`, the table a Python function returns, with a writer for the CSV text it writes.
#[derive(Debug, Clone, PartialEq)]
pub struct CostTable {
    /// The headline row, which [`CostTable::to_csv`] writes as the header.
    pub headline: Vec<TableCell>,
    /// The data rows; `[] * len(headline)` is an empty row, a `Vec::new()` here.
    pub rows: Vec<Vec<TableCell>>,
}

impl Serialize for CostTable {
    /// The headline first, then every row, as the oracle's `rows` records the return value.
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        let mut sequence = serializer.serialize_seq(Some(self.rows.len() + 1))?;
        sequence.serialize_element(&self.headline)?;
        for row in &self.rows {
            sequence.serialize_element(row)?;
        }
        sequence.end()
    }
}

/// The dtype `pd.DataFrame(rows, columns=headline)` infers for one column of the data rows.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum ColumnDtype {
    /// `object` / `str`: a column holding a string. A missing cell is `NaN`, a number keeps Python's `str`.
    Object,
    /// `float64`: a numeric column with a float or a missing cell, or a column of only missing cells.
    Float64,
    /// `int64`: a numeric column whose cells are all integers, with no missing cell.
    Int64,
}

/// The cell pandas pads a short row with, as `[... , NaN]` in the frame.
const MISSING_CELL: TableCell = TableCell::Missing;

/// The keys of Python's opex summary dictionaries, in their insertion and `+=` order.
const OPEX_KEYS: [&str; 4] =
    ["consumption_in_kwh", "co2_emissions_in_kg", "energy_cost_in_euro", "maintenance_in_euro"];

/// The keys of Python's capex summary dictionaries, in their insertion and row order.
const CAPEX_KEYS: [&str; 8] = [
    "investment_in_euro",
    "co2_in_kg",
    "subsidy",
    "rest_investment_in_euro",
    "lifetime_in_years",
    "investment_for_simulated_period_in_euro",
    "rest_investment_for_simulated_period_in_euro",
    "co2_for_simulated_period_in_kg",
];

/// The positions of one component's opex figures in `OPEX_KEYS` order.
const CONSUMPTION: usize = 0;
const CO2_EMISSIONS: usize = 1;
const ENERGY_COST: usize = 2;
const MAINTENANCE: usize = 3;

/// The positions of one component's capex figures in `CAPEX_KEYS` order.
const INVESTMENT: usize = 0;
const CO2: usize = 1;
const SUBSIDY: usize = 2;
const REST_INVESTMENT: usize = 3;
const LIFETIME: usize = 4;
const INVESTMENT_FOR_PERIOD: usize = 5;
const REST_INVESTMENT_FOR_PERIOD: usize = 6;
const CO2_FOR_PERIOD: usize = 7;

/// The keys Python's initial capex summary holds as `None` rather than `0.0`.
const CAPEX_NONE_KEYS: [usize; 2] = [SUBSIDY, LIFETIME];

/// The six keys `_accumulate_capex` is called for, in Python's call order; subsidy and lifetime are not summed.
const CAPEX_ACCUMULATED_KEYS: [usize; 6] =
    [INVESTMENT, CO2, REST_INVESTMENT, INVESTMENT_FOR_PERIOD, REST_INVESTMENT_FOR_PERIOD, CO2_FOR_PERIOD];

/// The two groups of totals Python's summary dictionaries hold, in their insertion order.
const ALL_COMPONENTS: usize = 0;
const WITHOUT_HP: usize = 1;

/// Python's opex `total_summary` and `totals_per_building` dictionaries: four floats in `OPEX_KEYS` order.
#[derive(Debug, Clone, Copy)]
struct OpexTotals([f64; OPEX_KEYS.len()]);

impl OpexTotals {
    /// `{"consumption_in_kwh": 0.0, ...}`.
    fn zero() -> Self {
        Self([0.0; OPEX_KEYS.len()])
    }

    /// The four `+=` statements of one component's rounded figures, in the dictionary's key order.
    fn add_figures(&mut self, figures: &[f64; OPEX_KEYS.len()]) {
        for (total, figure) in self.0.iter_mut().zip(figures) {
            *total += *figure;
        }
    }

    /// `value = round(totals_per_building[group][key], 2); total_summary[group][key] += value`.
    fn add_rounded(&mut self, building: &Self) {
        for (total, value) in self.0.iter_mut().zip(building.0) {
            *total += py_round(value, 2);
        }
    }

    /// The opex `only_heatpump_dict` comprehension: `round(all - without_hp.get(k, 0), 2)` per key.
    fn only_heatpump(&self, without_hp: &Self) -> Self {
        let mut only = Self::zero();
        for (value, (all, without)) in only.0.iter_mut().zip(self.0.iter().zip(without_hp.0)) {
            *value = py_round(all - without, 2);
        }
        only
    }

    /// `list(dict_with_values.values())`.
    fn cells(&self) -> impl Iterator<Item = TableCell> + '_ {
        float_cells(&self.0)
    }
}

/// Python's capex `total_summary` and `totals_per_building` dictionaries: eight `Optional[float]`s in
/// `CAPEX_KEYS` order, subsidy and lifetime always `None`.
#[derive(Debug, Clone, Copy)]
struct CapexTotals([Option<f64>; CAPEX_KEYS.len()]);

impl CapexTotals {
    /// The initial summary of each group: `0.0` for the six summed keys, `None` for subsidy and lifetime.
    fn zero() -> Self {
        let mut values = [Some(0.0); CAPEX_KEYS.len()];
        for key in CAPEX_NONE_KEYS {
            values[key] = None;
        }
        Self(values)
    }

    /// `_accumulate_capex`: add `amount` to one key, refusing where Python refuses a `None` total.
    ///
    /// # Errors
    /// `ValueError` for a key whose current total is `None`, which Python's helper names.
    fn accumulate(&mut self, key: usize, amount: f64) -> Result<(), Refusal> {
        match self.0[key] {
            None => Err(Refusal::value_error(format!(
                "Cannot accumulate capex value for key '{}': current total is None.",
                CAPEX_KEYS[key]
            ))),
            Some(current) => {
                self.0[key] = Some(current + amount);
                Ok(())
            }
        }
    }

    /// `list(dict_with_values.values())`, with `None` as a missing cell.
    fn cells(&self) -> impl Iterator<Item = TableCell> + '_ {
        optional_float_cells(&self.0)
    }
}

/// `_capex_only_heatpump`: `round(all - without_hp, 2)` per key, `None` where both are `None`, and Python's
/// `ValueError` for a key where one is `None` and the other a number.
///
/// # Errors
/// `ValueError` naming the key and both values for an inconsistent pair.
fn capex_only_heatpump(all_components: &CapexTotals, without_hp: &CapexTotals) -> Result<CapexTotals, Refusal> {
    let mut only = CapexTotals([None; CAPEX_KEYS.len()]);
    for (key, key_name) in CAPEX_KEYS.iter().enumerate() {
        let all_value = all_components.0[key];
        let without_value = without_hp.0[key];
        only.0[key] = match (all_value, without_value) {
            (None, None) => None,
            (Some(all), Some(without)) => Some(py_round(all - without, 2)),
            _ => {
                return Err(Refusal::value_error(format!(
                    "Inconsistent capex totals for '{key_name}': all_components={}, without_hp={}.",
                    py_optional_repr(all_value),
                    py_optional_repr(without_value)
                )))
            }
        };
    }
    Ok(only)
}

/// Python's `repr` of one capex total in `_capex_only_heatpump`'s message: `None` or the float's repr.
fn py_optional_repr(value: Option<f64>) -> String {
    value.map_or_else(|| "None".to_owned(), py_float_repr)
}

/// `prepare_row_for_writing_to_table`: `[row_name] + list(dict_with_values.values())`.
fn prepare_row_for_writing_to_table(row_name: &str, values: impl IntoIterator<Item = TableCell>) -> Vec<TableCell> {
    let mut row = vec![TableCell::Text(row_name.to_owned())];
    row.extend(values);
    row
}

/// A slice of Python floats as table cells.
fn float_cells(values: &[f64]) -> impl Iterator<Item = TableCell> + '_ {
    values.iter().copied().map(TableCell::Float)
}

/// A slice of `Optional[float]`s as table cells, `None` as a missing cell.
fn optional_float_cells(values: &[Option<f64>]) -> impl Iterator<Item = TableCell> + '_ {
    values.iter().copied().map(|value| value.map_or(TableCell::Missing, TableCell::Float))
}

fn opex_headline() -> Vec<TableCell> {
    [
        "Component",
        "Total energy consumption [kWh]",
        "CO2-emissions of energy consumption [kg]",
        "Costs of energy consumption [EUR]",
        "Maintenance costs for simulated period [EUR]",
    ]
    .iter()
    .map(|text| TableCell::Text((*text).to_owned()))
    .collect()
}

/// The capex headline, as Python's `headline` list declares it.
fn capex_headline() -> Vec<TableCell> {
    [
        "Component",
        "Investment [EUR]",
        "Device CO2-footprint [kg]",
        "Subsidy as percentage of investment [-]",
        "Rest-Investment [EUR]",
        "Lifetime [Years]",
        "Investment for simulated period [EUR]",
        "Rest-Investment for simulated period [EUR]",
        "Device CO2-footprint for simulated period [kg]",
    ]
    .iter()
    .map(|text| TableCell::Text((*text).to_owned()))
    .collect()
}

/// One building's component rows, meter rows and two groups of totals, in the simulator's component order.
fn opex_of_building(
    components: &[CostedComponent<OpexCostDataClass>],
    building_object: &str,
) -> (Vec<Vec<TableCell>>, Vec<Vec<TableCell>>, [OpexTotals; 2]) {
    let mut rows = Vec::new();
    let mut meter_rows = Vec::new();
    let mut totals = [OpexTotals::zero(), OpexTotals::zero()];
    for component in components {
        if component.building_label != building_object {
            continue;
        }
        let Some(opex) = component.costs.as_ref() else {
            continue;
        };
        // Python's `any(v is None for v in asdict(opex).values())`: of Rust's fields only the tag can be missing.
        if opex.kpi_tag.is_none() {
            continue;
        }
        let mut figures = [0.0; OPEX_KEYS.len()];
        figures[CONSUMPTION] = np_around(opex.total_consumption_in_kwh, 2);
        figures[CO2_EMISSIONS] = np_around(opex.co2_footprint_in_kg, 2);
        figures[ENERGY_COST] = np_around(opex.opex_energy_cost_in_euro, 2);
        figures[MAINTENANCE] = np_around(opex.opex_maintenance_cost_in_euro, 2);
        let is_heat_pump = component.role == ComponentRole::HeatPump;
        let is_meter = component.role == ComponentRole::Meter;
        // `for group in ["all_components", "without_hp"]`, with both `continue` rules of the Python loop.
        if !is_meter {
            totals[ALL_COMPONENTS].add_figures(&figures);
            if !is_heat_pump {
                totals[WITHOUT_HP].add_figures(&figures);
            }
        }
        let row = prepare_row_for_writing_to_table(&component.component_name, float_cells(&figures));
        if is_meter {
            meter_rows.push(row);
        } else {
            rows.push(row);
        }
    }
    (rows, meter_rows, totals)
}

/// The `multiple_buildings` branch of `opex_calculation`: the two subtotal rows, an empty row, the building's
/// `Total` row and the building's meter rows, in that order.
fn opex_building_subtotal_rows(
    building_object: &str,
    totals: &[OpexTotals; 2],
    meter_rows: &[Vec<TableCell>],
) -> Vec<Vec<TableCell>> {
    let only_heatpump = totals[ALL_COMPONENTS].only_heatpump(&totals[WITHOUT_HP]);
    let mut rows = vec![
        prepare_row_for_writing_to_table(
            &format!("{building_object}_Total_without_heatpump"),
            totals[WITHOUT_HP].cells(),
        ),
        prepare_row_for_writing_to_table(&format!("{building_object}_Total_only_heatpump"), only_heatpump.cells()),
        Vec::new(),
        prepare_row_for_writing_to_table(&format!("{building_object}_Total"), totals[ALL_COMPONENTS].cells()),
    ];
    rows.extend(meter_rows.iter().cloned());
    rows
}

/// `opex_calculation`: the operational cost table, headline first, from the components' opex answers.
///
/// # Errors
/// `UnboundLocalError` for no buildings at all, where Python's final use of its `meter_rows` has no value.
pub fn opex_calculation(
    components: &[CostedComponent<OpexCostDataClass>],
    multiple_buildings: bool,
    building_objects_in_district_list: &[String],
) -> Result<CostTable, Refusal> {
    let headline = opex_headline();
    let mut opex_rows: Vec<Vec<TableCell>> = Vec::new();
    let mut total_summary = [OpexTotals::zero(), OpexTotals::zero()];
    let mut meter_rows: Vec<Vec<TableCell>> = Vec::new();

    for building_object in building_objects_in_district_list {
        let (building_rows, building_meter_rows, totals_per_building) = opex_of_building(components, building_object);
        opex_rows.extend(building_rows);
        if multiple_buildings {
            opex_rows.extend(opex_building_subtotal_rows(building_object, &totals_per_building, &building_meter_rows));
        }
        // Python's `meter_rows` keeps the last building's rows after the loop.
        meter_rows = building_meter_rows;
        // `for group in total_summary: for key in total_summary[group]: ... += round(value, 2)`.
        total_summary[ALL_COMPONENTS].add_rounded(&totals_per_building[ALL_COMPONENTS]);
        total_summary[WITHOUT_HP].add_rounded(&totals_per_building[WITHOUT_HP]);
    }

    if building_objects_in_district_list.is_empty() {
        return Err(Refusal::new(
            "UnboundLocalError",
            "cannot access local variable 'meter_rows' where it is not associated with a value",
        ));
    }

    // Final total rows.
    let only_heatpump = total_summary[ALL_COMPONENTS].only_heatpump(&total_summary[WITHOUT_HP]);
    opex_rows.extend([
        Vec::new(),
        prepare_row_for_writing_to_table("Total_without_heatpump", total_summary[WITHOUT_HP].cells()),
        prepare_row_for_writing_to_table("Total_only_heatpump", only_heatpump.cells()),
    ]);
    opex_rows.extend([Vec::new(), prepare_row_for_writing_to_table("Total", total_summary[ALL_COMPONENTS].cells())]);
    // The meters go after the totals, once more for the last building (`meter_rows` is Python's leaked variable,
    // bead o6a.38).
    opex_rows.push(Vec::new());
    for meter_row in &meter_rows {
        opex_rows.push(meter_row.clone());
    }
    Ok(CostTable { headline, rows: opex_rows })
}

/// One building's capex component rows and two groups of totals, in the simulator's component order.
///
/// # Errors
/// The `ValueError` of `_accumulate_capex` for a key whose total is unexpectedly `None`.
fn capex_of_building(
    components: &[CostedComponent<CapexCostDataClass>],
    building_object: &str,
) -> Result<(Vec<Vec<TableCell>>, [CapexTotals; 2]), Refusal> {
    let mut rows = Vec::new();
    let mut totals = [CapexTotals::zero(), CapexTotals::zero()];
    for component in components {
        if component.building_label != building_object {
            continue;
        }
        let Some(capex) = component.costs.as_ref() else {
            continue;
        };
        // Python's `any(v is None for v in asdict(capex).values())`: of Rust's fields only the tag can be missing.
        if capex.kpi_tag.is_none() {
            continue;
        }
        if capex.lifetime_in_years <= 0.0 {
            continue;
        }
        let investment_in_euro = py_round(capex.capex_investment_cost_in_euro, 2);
        let co2_in_kg = py_round(capex.device_co2_footprint_in_kg, 2);
        let subsidy_pct = py_round(capex.subsidy_as_percentage_of_investment_costs, 2);
        let rest_investment_in_euro = py_round(investment_in_euro * (1.0 - subsidy_pct), 2);
        let lifetime_in_years = py_round(capex.lifetime_in_years, 2);
        let investment_for_simulated_period_in_euro =
            py_round(capex.capex_investment_cost_for_simulated_period_in_euro, 2);
        let rest_investment_for_simulated_period_in_euro =
            py_round(investment_for_simulated_period_in_euro * (1.0 - subsidy_pct), 2);
        let co2_for_simulated_period_in_kg = py_round(capex.device_co2_footprint_for_simulated_period_in_kg, 2);
        let mut figures = [0.0; CAPEX_KEYS.len()];
        figures[INVESTMENT] = investment_in_euro;
        figures[CO2] = co2_in_kg;
        figures[SUBSIDY] = subsidy_pct;
        figures[REST_INVESTMENT] = rest_investment_in_euro;
        figures[LIFETIME] = lifetime_in_years;
        figures[INVESTMENT_FOR_PERIOD] = investment_for_simulated_period_in_euro;
        figures[REST_INVESTMENT_FOR_PERIOD] = rest_investment_for_simulated_period_in_euro;
        figures[CO2_FOR_PERIOD] = co2_for_simulated_period_in_kg;

        // `for group in ["all_components", "without_hp"]`, with the heat pump skipped for the second one.
        for group in [ALL_COMPONENTS, WITHOUT_HP] {
            if group == WITHOUT_HP && component.role == ComponentRole::HeatPump {
                continue;
            }
            let group_totals = &mut totals[group];
            for &key in &CAPEX_ACCUMULATED_KEYS {
                group_totals.accumulate(key, figures[key])?;
            }
        }
        rows.push(prepare_row_for_writing_to_table(&component.component_name, float_cells(&figures)));
    }
    Ok((rows, totals))
}

/// The `multiple_buildings` branch of `capex_calculation`: an empty row, the two subtotal rows, another empty
/// row and the building's `Total` row, in that order.
///
/// # Errors
/// The `ValueError` of `_capex_only_heatpump` for an inconsistent pair of totals.
fn capex_building_subtotal_rows(
    building_object: &str,
    totals: &[CapexTotals; 2],
) -> Result<Vec<Vec<TableCell>>, Refusal> {
    let only_heatpump = capex_only_heatpump(&totals[ALL_COMPONENTS], &totals[WITHOUT_HP])?;
    Ok(vec![
        Vec::new(),
        prepare_row_for_writing_to_table(
            &format!("{building_object}_Total_without_heatpump"),
            totals[WITHOUT_HP].cells(),
        ),
        prepare_row_for_writing_to_table(&format!("{building_object}_Total_only_heatpump"), only_heatpump.cells()),
        Vec::new(),
        prepare_row_for_writing_to_table(&format!("{building_object}_Total"), totals[ALL_COMPONENTS].cells()),
    ])
}

/// `capex_calculation`: the capital cost table, headline first, from the components' capex answers.
///
/// # Errors
/// The `ValueError` of `_accumulate_capex` or `_capex_only_heatpump` for an inconsistent summary.
pub fn capex_calculation(
    components: &[CostedComponent<CapexCostDataClass>],
    multiple_buildings: bool,
    building_objects_in_district_list: &[String],
) -> Result<CostTable, Refusal> {
    let headline = capex_headline();
    let mut capex_rows: Vec<Vec<TableCell>> = Vec::new();
    let mut total_summary = [CapexTotals::zero(), CapexTotals::zero()];

    for building_object in building_objects_in_district_list {
        let (building_rows, totals_per_building) = capex_of_building(components, building_object)?;
        capex_rows.extend(building_rows);
        if multiple_buildings {
            capex_rows.extend(capex_building_subtotal_rows(building_object, &totals_per_building)?);
        }
        // `for group in total_summary: for key in total_summary[group]`, skipping the keys that are `None`.
        for group in [ALL_COMPONENTS, WITHOUT_HP] {
            for key in 0..CAPEX_KEYS.len() {
                let Some(value) = totals_per_building[group].0[key] else {
                    continue;
                };
                total_summary[group].accumulate(key, py_round(value, 2))?;
            }
        }
    }

    // Final total rows.
    let only_heatpump = capex_only_heatpump(&total_summary[ALL_COMPONENTS], &total_summary[WITHOUT_HP])?;
    capex_rows.extend([
        Vec::new(),
        prepare_row_for_writing_to_table("Total_without_heatpump", total_summary[WITHOUT_HP].cells()),
        prepare_row_for_writing_to_table("Total_only_heatpump", only_heatpump.cells()),
    ]);
    capex_rows.extend([Vec::new(), prepare_row_for_writing_to_table("Total", total_summary[ALL_COMPONENTS].cells())]);
    Ok(CostTable { headline, rows: capex_rows })
}

impl CostTable {
    /// `pd.read_csv(path, index_col=0, sep=";")[column_name].loc[row_name]` of the text [`CostTable::to_csv`]
    /// writes: the value in the column whose headline cell is `column_name`, of the first row whose first cell is
    /// `row_name`.
    ///
    /// pandas reads the first column as the index, so the row's first cell is its index and a headline cell names a
    /// column. A float cell is written as Python's `repr` and reads back as the same `f64`; a whole-number cell
    /// reads back as its number; an empty cell reads back as `NaN`. A row written more than once is read at its
    /// first occurrence, as `value.iloc[0]` of `_read_cost_table_value` gives. A missing row or column is pandas'
    /// `KeyError` (`df[column]` first, then `.loc[row]`); a text cell that is no number is refused as `float(value)`
    /// would be.
    ///
    /// # Errors
    /// `KeyError` for a column the headline does not name or a row that is not in the index, and `ValueError` for a
    /// cell pandas would keep as a string where the KPI reader asks for a number.
    pub fn read_csv_loc_value(&self, column_name: &str, row_name: &str) -> Result<f64, Refusal> {
        let column = self
            .headline
            .iter()
            .position(|cell| matches!(cell, TableCell::Text(text) if text.as_str() == column_name))
            .ok_or_else(|| {
                Refusal::new("KeyError", format!("the cost table has no column {}", py_str_repr(column_name)))
            })?;
        let row = self
            .rows
            .iter()
            .find(|row| matches!(row.first(), Some(TableCell::Text(text)) if text.as_str() == row_name))
            .ok_or_else(|| Refusal::new("KeyError", py_str_repr(row_name)))?;
        match row.get(column).unwrap_or(&MISSING_CELL) {
            TableCell::Float(value) => Ok(*value),
            TableCell::Integer(value) => Ok(*value as f64),
            TableCell::Missing => Ok(f64::NAN),
            TableCell::Text(text) if text.is_empty() => Ok(f64::NAN),
            TableCell::Text(text) => text
                .parse::<f64>()
                .map_err(|_| Refusal::value_error(format!("could not convert string to float: {}", py_str_repr(text)))),
        }
    }

    /// The text of `pd.DataFrame(rows, columns=headline).to_csv(index=False, header=True, sep=";")`, byte for byte.
    ///
    /// pandas infers one dtype per column from the data rows: a column holding a string is `object`/`str`, a
    /// numeric column with a float or a missing cell is `float64`, and a column of integers alone is `int64`.
    /// Every numeric column of these two tables has an empty row's `NaN`, so it is `float64` and its numbers are
    /// written as Python's `repr` of a float. A missing cell and an empty row's cells are written as nothing,
    /// strings are quoted where the CSV writer quotes them, and every line ends in `\n`.
    #[must_use]
    pub fn to_csv(&self) -> String {
        let width = self.headline.len();
        let dtypes: Vec<ColumnDtype> = (0..width).map(|column| column_dtype(&self.rows, column)).collect();
        let mut text = String::new();
        write_csv_line(&mut text, self.headline.iter().map(|cell| csv_cell(cell, ColumnDtype::Object)));
        for row in &self.rows {
            write_csv_line(
                &mut text,
                (0..width).map(|column| csv_cell(row.get(column).unwrap_or(&MISSING_CELL), dtypes[column])),
            );
        }
        text
    }
}

/// The dtype pandas infers for one column: `object` as soon as a cell is a string, `int64` for integers alone,
/// `float64` for any float, any missing cell or an empty column.
fn column_dtype(rows: &[Vec<TableCell>], column: usize) -> ColumnDtype {
    if rows.is_empty() {
        return ColumnDtype::Object;
    }
    let mut only_integers = true;
    for row in rows {
        match row.get(column).unwrap_or(&MISSING_CELL) {
            TableCell::Text(_) => return ColumnDtype::Object,
            TableCell::Integer(_) => {}
            TableCell::Float(_) | TableCell::Missing => only_integers = false,
        }
    }
    if only_integers {
        ColumnDtype::Int64
    } else {
        ColumnDtype::Float64
    }
}

/// One cell as the CSV writer writes it for the column's dtype.
fn csv_cell(cell: &TableCell, dtype: ColumnDtype) -> String {
    match cell {
        TableCell::Missing => String::new(),
        TableCell::Text(text) => csv_text_field(text),
        // pandas' `na_rep` is the empty string, so a NaN of a float column is written as nothing.
        TableCell::Float(value) if value.is_nan() => String::new(),
        TableCell::Float(value) => py_float_repr(*value),
        // pandas converts the ints of a float64 column to floats, which Python writes with a `.0`.
        TableCell::Integer(value) if dtype == ColumnDtype::Float64 => py_float_repr(*value as f64),
        TableCell::Integer(value) => value.to_string(),
    }
}

/// A string field as Python's `csv.writer` with `sep=";"` and `QUOTE_MINIMAL` writes it: quoted when it holds the
/// separator, a quote or a line break, with each quote doubled.
fn csv_text_field(text: &str) -> String {
    if text.chars().any(|character| matches!(character, ';' | '"' | '\n' | '\r')) {
        format!("\"{}\"", text.replace('"', "\"\""))
    } else {
        text.to_owned()
    }
}

/// One line of a CSV: the cells joined by `;`, with a `\n` line end.
fn write_csv_line(text: &mut String, cells: impl IntoIterator<Item = String>) {
    for (index, cell) in cells.into_iter().enumerate() {
        if index > 0 {
            text.push(';');
        }
        text.push_str(&cell);
    }
    text.push('\n');
}

#[cfg(test)]
mod tests {
    use hisim_component::loadtypes::LoadTypes;

    use super::*;
    use crate::KpiTagEnumClass;

    /// One component's opex answer, with the four figures in `OPEX_KEYS` order.
    fn opex_costs(tag: Option<KpiTagEnumClass>, figures: [f64; 4]) -> OpexCostDataClass {
        OpexCostDataClass {
            opex_energy_cost_in_euro: figures[ENERGY_COST],
            opex_maintenance_cost_in_euro: figures[MAINTENANCE],
            co2_footprint_in_kg: figures[CO2_EMISSIONS],
            total_consumption_in_kwh: figures[CONSUMPTION],
            loadtype: LoadTypes::Electricity,
            consumption_for_space_heating_in_kwh: 0.0,
            consumption_for_domestic_hot_water_in_kwh: 0.0,
            kpi_tag: tag,
        }
    }

    /// One component's capex answer, with the figures in `CAPEX_KEYS` order.
    fn capex_costs(tag: Option<KpiTagEnumClass>, figures: [f64; 8]) -> CapexCostDataClass {
        CapexCostDataClass {
            capex_investment_cost_in_euro: figures[INVESTMENT],
            device_co2_footprint_in_kg: figures[CO2],
            lifetime_in_years: figures[LIFETIME],
            capex_investment_cost_for_simulated_period_in_euro: figures[INVESTMENT_FOR_PERIOD],
            device_co2_footprint_for_simulated_period_in_kg: figures[CO2_FOR_PERIOD],
            maintenance_costs_in_euro_per_year: 0.0,
            maintenance_cost_per_simulated_period_in_euro: 0.0,
            subsidy_as_percentage_of_investment_costs: figures[SUBSIDY],
            kpi_tag: tag,
        }
    }

    /// One costed component of one building.
    fn costed<C>(name: &str, building: &str, role: ComponentRole, costs: Option<C>) -> CostedComponent<C> {
        CostedComponent { component_name: name.to_owned(), building_label: building.to_owned(), role, costs }
    }

    /// The text of a row's first cell.
    fn name_of(row: &[TableCell]) -> &str {
        match &row[0] {
            TableCell::Text(text) => text,
            cell => panic!("a row starts with its name, not {cell:?}"),
        }
    }

    /// The numbers of a row, leaving out its name and any missing cell.
    fn numbers(row: &[TableCell]) -> Vec<Option<f64>> {
        row[1..]
            .iter()
            .map(|cell| match cell {
                TableCell::Float(value) => Some(*value),
                TableCell::Integer(value) => Some(*value as f64),
                TableCell::Missing => None,
                TableCell::Text(_) => panic!("a figure cell is a number or missing"),
            })
            .collect()
    }

    /// Row of one name, or `None` where the table has no such row.
    fn row_named<'a>(table: &'a CostTable, name: &str) -> Option<&'a [TableCell]> {
        table.rows.iter().map(Vec::as_slice).find(|row| !row.is_empty() && name_of(row) == name)
    }

    fn buildings() -> Vec<String> {
        vec!["BUI1".to_owned()]
    }

    /// A meter's row comes after the totals, and its figures are in neither of the totals: the meter already
    /// integrates the other components' consumption.
    #[test]
    fn a_meter_row_comes_after_the_totals_and_is_not_in_them() {
        let tagged = Some(KpiTagEnumClass::Battery);
        let components = vec![
            costed("Device", "BUI1", ComponentRole::Other, Some(opex_costs(tagged, [1.0, 2.0, 3.0, 4.0]))),
            costed("Meter", "BUI1", ComponentRole::Meter, Some(opex_costs(tagged, [100.0, 200.0, 300.0, 400.0]))),
        ];
        let table = opex_calculation(&components, false, &buildings()).unwrap();
        let position = |name: &str| table.rows.iter().position(|row| !row.is_empty() && name_of(row) == name).unwrap();
        assert!(position("Meter") > position("Total"), "the meter's row follows the total rows");
        assert!(position("Meter") > position("Total_only_heatpump"));
        assert_eq!(numbers(row_named(&table, "Total").unwrap()), vec![Some(1.0), Some(2.0), Some(3.0), Some(4.0)]);
        assert_eq!(
            numbers(row_named(&table, "Total_without_heatpump").unwrap()),
            numbers(row_named(&table, "Total").unwrap())
        );
        assert_eq!(
            numbers(row_named(&table, "Meter").unwrap()),
            vec![Some(100.0), Some(200.0), Some(300.0), Some(400.0)]
        );
    }

    /// `Total` is `Total_without_heatpump` plus `Total_only_heatpump` in both tables, and a heat pump is the
    /// difference between the two groups.
    #[test]
    fn total_is_without_heatpump_plus_only_heatpump() {
        let tagged = Some(KpiTagEnumClass::Battery);
        let opex_components = vec![
            costed("HeatPump", "BUI1", ComponentRole::HeatPump, Some(opex_costs(tagged, [1.11, 2.22, 3.33, 4.44]))),
            costed("Device", "BUI1", ComponentRole::Other, Some(opex_costs(tagged, [5.55, 6.66, 7.77, 8.88]))),
        ];
        let opex = opex_calculation(&opex_components, false, &buildings()).unwrap();
        check_total_addition(&opex);
        assert_eq!(
            numbers(row_named(&opex, "Total_only_heatpump").unwrap()),
            vec![Some(1.11), Some(2.22), Some(3.33), Some(4.44)]
        );

        let capex_components = vec![
            costed(
                "HeatPump",
                "BUI1",
                ComponentRole::HeatPump,
                Some(capex_costs(tagged, [10.0, 2.0, 0.0, 0.0, 18.0, 3.0, 0.0, 0.4])),
            ),
            costed(
                "Device",
                "BUI1",
                ComponentRole::Other,
                Some(capex_costs(tagged, [20.0, 4.0, 0.0, 0.0, 25.0, 5.0, 0.0, 0.8])),
            ),
        ];
        let capex = capex_calculation(&capex_components, false, &buildings()).unwrap();
        check_total_addition(&capex);
        // Subsidy and lifetime are `None` in every total row and in the difference.
        for name in ["Total", "Total_without_heatpump", "Total_only_heatpump"] {
            let cells = numbers(row_named(&capex, name).unwrap());
            assert_eq!(cells[SUBSIDY], None);
            assert_eq!(cells[LIFETIME], None);
        }
    }

    /// The three total rows of one table add up, key by key, with Python's rounding of the difference.
    fn check_total_addition(table: &CostTable) {
        let all = numbers(row_named(table, "Total").unwrap());
        let without = numbers(row_named(table, "Total_without_heatpump").unwrap());
        let only = numbers(row_named(table, "Total_only_heatpump").unwrap());
        for index in 0..all.len() {
            match (all[index], without[index], only[index]) {
                (Some(all), Some(without), Some(only)) => assert_eq!(all, py_round(without + only, 2)),
                (None, None, None) => {}
                (all, without, only) => panic!("a total and its parts disagree: {all:?}, {without:?}, {only:?}"),
            }
        }
    }

    /// A component answering without a KPI tag is skipped, as a Python data class with a `None` member is, and
    /// so is one the function never asked for its costs.
    #[test]
    fn a_component_without_a_tag_has_no_row() {
        let tagged = Some(KpiTagEnumClass::Battery);
        let opex_components = vec![
            costed("Untagged", "BUI1", ComponentRole::Other, Some(opex_costs(None, [9.0, 9.0, 9.0, 9.0]))),
            costed("Unasked", "ELSEWHERE", ComponentRole::Other, None::<OpexCostDataClass>),
            costed("Tagged", "BUI1", ComponentRole::Other, Some(opex_costs(tagged, [1.0, 2.0, 3.0, 4.0]))),
        ];
        let opex = opex_calculation(&opex_components, false, &buildings()).unwrap();
        assert!(row_named(&opex, "Untagged").is_none());
        assert!(row_named(&opex, "Unasked").is_none());
        assert_eq!(numbers(row_named(&opex, "Total").unwrap()), vec![Some(1.0), Some(2.0), Some(3.0), Some(4.0)]);

        let capex_components = vec![
            costed("Untagged", "BUI1", ComponentRole::Other, Some(capex_costs(None, [9.0; 8]))),
            costed("Tagged", "BUI1", ComponentRole::Other, Some(capex_costs(tagged, [1.0; 8]))),
        ];
        let capex = capex_calculation(&capex_components, false, &buildings()).unwrap();
        assert!(row_named(&capex, "Untagged").is_none());
        assert!(row_named(&capex, "Tagged").is_some());
    }

    /// Every figure is rounded before it is summed, and a building's totals are rounded before they are added to
    /// the run's totals: two values below half a cent add to zero, not to a cent.
    #[test]
    fn figures_and_building_totals_are_rounded_before_they_are_summed() {
        let tagged = Some(KpiTagEnumClass::Battery);
        let names = vec!["BUI1".to_owned(), "BUI2".to_owned()];
        let small = [0.004, 0.0, 0.0, 0.0];
        let components = vec![
            costed("One", "BUI1", ComponentRole::Other, Some(opex_costs(tagged, small))),
            costed("Two", "BUI2", ComponentRole::Other, Some(opex_costs(tagged, small))),
        ];
        let table = opex_calculation(&components, true, &names).unwrap();
        assert_eq!(numbers(row_named(&table, "One").unwrap())[CONSUMPTION], Some(0.0));
        assert_eq!(numbers(row_named(&table, "BUI1_Total").unwrap())[CONSUMPTION], Some(0.0));
        assert_eq!(numbers(row_named(&table, "Total").unwrap())[CONSUMPTION], Some(0.0));
        assert_ne!(py_round(0.004 + 0.004, 2), 0.0, "rounding the raw sum would give a cent");
    }

    /// With no buildings Python's final loop over its `meter_rows` has nothing to iterate: it refuses.
    #[test]
    fn no_buildings_refuse_as_python_s_unbound_meter_rows() {
        let refusal = opex_calculation(&[], false, &[]).unwrap_err();
        assert_eq!(refusal.class_name, "UnboundLocalError");
        assert!(refusal.message.contains("meter_rows"));
    }

    /// A capex answer with a lifetime of zero or less has no row and adds nothing, as Python's warning says.
    #[test]
    fn a_non_positive_lifetime_has_no_row() {
        let tagged = Some(KpiTagEnumClass::Battery);
        let mut figures = [1.0; 8];
        figures[LIFETIME] = 0.0;
        let components = vec![costed("Dead", "BUI1", ComponentRole::Other, Some(capex_costs(tagged, figures)))];
        let table = capex_calculation(&components, false, &buildings()).unwrap();
        assert!(row_named(&table, "Dead").is_none());
        assert_eq!(numbers(row_named(&table, "Total").unwrap()).iter().flatten().sum::<f64>(), 0.0);
    }

    /// The rest-investment is rounded after the subsidy is applied to the *rounded* investment, not to the raw
    /// figure; a figure that would round differently the other way round catches the order.
    #[test]
    fn the_rest_investment_is_rounded_twice() {
        let tagged = Some(KpiTagEnumClass::Battery);
        let mut figures = [0.0; 8];
        figures[INVESTMENT] = 13.5749;
        figures[SUBSIDY] = 0.15;
        figures[LIFETIME] = 10.0;
        figures[INVESTMENT_FOR_PERIOD] = 5.25;
        let components = vec![costed("Device", "BUI1", ComponentRole::Other, Some(capex_costs(tagged, figures)))];
        let table = capex_calculation(&components, false, &buildings()).unwrap();
        let row = numbers(row_named(&table, "Device").unwrap());
        let investment = py_round(13.5749, 2);
        assert_eq!(row[INVESTMENT], Some(investment));
        assert_eq!(row[REST_INVESTMENT], Some(py_round(investment * (1.0 - py_round(0.15, 2)), 2)));
        assert_ne!(row[REST_INVESTMENT], Some(py_round(13.5749 * (1.0 - 0.15), 2)));
        assert_eq!(row[REST_INVESTMENT_FOR_PERIOD], Some(py_round(py_round(5.25, 2) * (1.0 - py_round(0.15, 2)), 2)));
    }

    /// The rows of several buildings carry per-building subtotals, and the run's totals sum those buildings;
    /// capex puts an empty row before its per-building subtotals, opex does not.
    #[test]
    fn several_buildings_write_subtotal_rows_and_sum_them() {
        let tagged = Some(KpiTagEnumClass::Battery);
        let names = vec!["BUI1".to_owned(), "BUI2".to_owned()];
        let opex_components = vec![
            costed("One", "BUI1", ComponentRole::Other, Some(opex_costs(tagged, [1.0, 2.0, 3.0, 4.0]))),
            costed("Two", "BUI2", ComponentRole::HeatPump, Some(opex_costs(tagged, [10.0, 20.0, 30.0, 40.0]))),
        ];
        let opex = opex_calculation(&opex_components, true, &names).unwrap();
        assert!(row_named(&opex, "BUI1_Total_without_heatpump").is_some());
        assert!(row_named(&opex, "BUI2_Total_only_heatpump").is_some());
        assert_eq!(numbers(row_named(&opex, "Total").unwrap()), vec![Some(11.0), Some(22.0), Some(33.0), Some(44.0)]);
        let position = |name: &str| opex.rows.iter().position(|row| !row.is_empty() && name_of(row) == name).unwrap();
        assert!(
            !opex.rows[position("BUI1_Total_without_heatpump") - 1].is_empty(),
            "opex writes no empty row before its per-building subtotals"
        );

        let capex_components = vec![
            costed("One", "BUI1", ComponentRole::Other, Some(capex_costs(tagged, one_capex()))),
            costed("Two", "BUI2", ComponentRole::HeatPump, Some(capex_costs(tagged, one_capex()))),
        ];
        let capex = capex_calculation(&capex_components, true, &names).unwrap();
        let position = |name: &str| capex.rows.iter().position(|row| !row.is_empty() && name_of(row) == name).unwrap();
        assert!(capex.rows[position("BUI1_Total_without_heatpump") - 1].is_empty());
        assert!(row_named(&capex, "BUI2_Total").is_some());
        assert_eq!(numbers(row_named(&capex, "Total").unwrap())[INVESTMENT], Some(2.0));
    }

    /// A capex answer with an investment of one euro and no subsidy.
    fn one_capex() -> [f64; 8] {
        let mut figures = [0.0; 8];
        figures[INVESTMENT] = 1.0;
        figures[LIFETIME] = 10.0;
        figures
    }

    /// `_capex_only_heatpump` refuses a key with one `None` and one number, and keeps two `None`s as `None`.
    #[test]
    fn an_inconsistent_capex_pair_refuses_with_python_s_value_error() {
        let mut all = CapexTotals::zero();
        let mut without = CapexTotals::zero();
        assert_eq!(capex_only_heatpump(&all, &without).unwrap().0[SUBSIDY], None);
        without.0[CO2] = None;
        let refusal = capex_only_heatpump(&all, &without).unwrap_err();
        assert_eq!(refusal.class_name, "ValueError");
        assert!(refusal.message.contains("Inconsistent capex totals for 'co2_in_kg'"));
        assert!(refusal.message.contains("without_hp=None"));
        all.0[INVESTMENT] = None;
        let refusal = all.accumulate(INVESTMENT, 1.0).unwrap_err();
        assert_eq!(refusal.class_name, "ValueError");
        assert!(refusal.message.contains("Cannot accumulate capex value for key 'investment_in_euro'"));
    }

    /// An empty row writes only separators, and a missing cell inside a full row writes nothing at all.
    #[test]
    fn an_empty_row_writes_only_separators() {
        let table = CostTable {
            headline: opex_headline(),
            rows: vec![
                vec![
                    TableCell::Text("A".to_owned()),
                    TableCell::Float(0.0),
                    TableCell::Missing,
                    TableCell::Float(2.0),
                    TableCell::Float(3.0),
                ],
                Vec::new(),
            ],
        };
        let csv = table.to_csv();
        let lines: Vec<&str> = csv.lines().collect();
        assert_eq!(lines.len(), 3);
        assert!(lines[0].starts_with("Component;Total energy consumption"));
        assert_eq!(lines[1], "A;0.0;;2.0;3.0");
        assert_eq!(lines[2], ";;;;");
        assert!(csv.ends_with(";;;;\n"));
    }

    /// A float column writes Python's `repr` (`25.0`), an integer column keeps `25`, and a missing cell turns
    /// an integer column into a float one.
    #[test]
    fn a_column_s_dtype_decides_how_its_numbers_are_written() {
        let headline = vec![TableCell::Text("Name".to_owned()), TableCell::Text("Value".to_owned())];
        let floats = CostTable {
            headline: headline.clone(),
            rows: vec![
                vec![TableCell::Text("A".to_owned()), TableCell::Float(25.0)],
                vec![TableCell::Text("B".to_owned()), TableCell::Missing],
            ],
        };
        assert_eq!(floats.to_csv().lines().nth(1), Some("A;25.0"));
        assert_eq!(floats.to_csv().lines().nth(2), Some("B;"));
        let integers = CostTable {
            headline: headline.clone(),
            rows: vec![vec![TableCell::Text("A".to_owned()), TableCell::Integer(25)]],
        };
        assert_eq!(integers.to_csv().lines().nth(1), Some("A;25"));
        let promoted = CostTable {
            headline,
            rows: vec![
                vec![TableCell::Text("A".to_owned()), TableCell::Integer(25)],
                vec![TableCell::Text("B".to_owned()), TableCell::Missing],
            ],
        };
        assert_eq!(promoted.to_csv().lines().nth(1), Some("A;25.0"));
    }

    /// A name holding the separator or a quote is quoted, with each quote doubled.
    #[test]
    fn a_text_cell_is_quoted_as_the_csv_writer_quotes_it() {
        let table = CostTable {
            headline: vec![TableCell::Text("Name".to_owned()), TableCell::Text("Value".to_owned())],
            rows: vec![vec![TableCell::Text("a;b".to_owned()), TableCell::Text("say \"hi\"".to_owned())]],
        };
        assert_eq!(table.to_csv().lines().nth(1), Some("\"a;b\";\"say \"\"hi\"\"\""));
    }

    /// The table serializes with the headline first, `null` for a missing cell and `[]` for an empty row.
    #[test]
    fn the_rows_json_starts_with_the_headline() {
        let table = CostTable {
            headline: vec![TableCell::Text("Component".to_owned()), TableCell::Text("Value".to_owned())],
            rows: vec![Vec::new(), vec![TableCell::Text("A".to_owned()), TableCell::Float(25.0)]],
        };
        assert_eq!(serde_json::to_string(&table).unwrap(), "[[\"Component\",\"Value\"],[],[\"A\",25.0]]");
    }

    /// `.loc[row]` of a duplicate index gives a Series, whose first value `_read_cost_table_value` takes.
    #[test]
    fn a_duplicate_row_is_read_at_its_first_occurrence() {
        let headline = vec![TableCell::Text("Component".to_owned()), TableCell::Text("Value".to_owned())];
        let table = CostTable {
            headline,
            rows: vec![
                vec![TableCell::Text("Total".to_owned()), TableCell::Float(1.25)],
                vec![TableCell::Text("Total".to_owned()), TableCell::Float(9.75)],
            ],
        };
        assert_eq!(table.read_csv_loc_value("Value", "Total").unwrap(), 1.25);
    }

    /// A float cell is written as Python's `repr`, so reading it back gives the same `f64`; an empty cell is NaN.
    #[test]
    fn a_written_float_cell_reads_back_as_the_same_value() {
        let headline = vec![TableCell::Text("Component".to_owned()), TableCell::Text("Value".to_owned())];
        let value = 13.57;
        let filled = CostTable {
            headline: headline.clone(),
            rows: vec![vec![TableCell::Text("Total".to_owned()), TableCell::Float(value)]],
        };
        assert!(filled.to_csv().lines().nth(1).unwrap().ends_with(&py_float_repr(value)));
        assert_eq!(filled.read_csv_loc_value("Value", "Total").unwrap(), value);
        let empty = CostTable { headline, rows: vec![vec![TableCell::Text("Total".to_owned()), TableCell::Missing]] };
        assert!(empty.read_csv_loc_value("Value", "Total").unwrap().is_nan());
    }

    /// An integer cell of an `int64` column keeps its value, and an empty row's index is not a named row.
    #[test]
    fn an_integer_cell_reads_back_as_its_number() {
        let headline = vec![TableCell::Text("Component".to_owned()), TableCell::Text("Value".to_owned())];
        let table = CostTable {
            headline: headline.clone(),
            rows: vec![vec![TableCell::Text("Total".to_owned()), TableCell::Integer(25)]],
        };
        assert_eq!(table.to_csv().lines().nth(1), Some("Total;25"));
        assert_eq!(table.read_csv_loc_value("Value", "Total").unwrap(), 25.0);
        let with_empty_row = CostTable { headline, rows: vec![Vec::new(), table.rows[0].clone()] };
        assert_eq!(with_empty_row.to_csv().lines().nth(2), Some("Total;25.0"));
        assert_eq!(with_empty_row.read_csv_loc_value("Value", "").unwrap_err().class_name, "KeyError");
    }

    /// `df[column]` and `.loc[row]` raise `KeyError` for a name the table's headline or index does not hold.
    #[test]
    fn a_missing_row_or_column_refuses_as_pandas_key_error() {
        let table = CostTable {
            headline: vec![TableCell::Text("Component".to_owned()), TableCell::Text("Value".to_owned())],
            rows: vec![vec![TableCell::Text("Total".to_owned()), TableCell::Float(1.0)]],
        };
        let row = table.read_csv_loc_value("Value", "Missing").unwrap_err();
        assert_eq!(row.class_name, "KeyError");
        assert_eq!(row.message, py_str_repr("Missing"));
        let column = table.read_csv_loc_value("Missing", "Total").unwrap_err();
        assert_eq!(column.class_name, "KeyError");
        assert!(column.message.contains("no column"), "{}", column.message);
    }

    /// The oracle's inputs decode the role's snake-case spelling and the cost data class's member values.
    #[test]
    fn the_oracle_s_inputs_decode_roles_and_member_values() {
        let json = r#"{"multiple_buildings": false, "buildings": ["BUI1"], "components": [
            {"component_name": "Battery", "building_label": "BUI1", "role": "other",
             "costs": {"opex_energy_cost_in_euro": 1.0, "opex_maintenance_cost_in_euro": 0.0,
                       "co2_footprint_in_kg": 0.0, "total_consumption_in_kwh": 0.0,
                       "loadtype": "Electricity", "consumption_for_space_heating_in_kwh": 0.0,
                       "consumption_for_domestic_hot_water_in_kwh": 0.0, "kpi_tag": "Battery"}},
            {"component_name": "HeatPump", "building_label": "BUI1", "role": "heat_pump", "costs": null},
            {"component_name": "Meter", "building_label": "BUI1", "role": "meter", "costs": null}]}"#;
        let inputs: TableInputs<OpexCostDataClass> = serde_json::from_str(json).unwrap();
        assert_eq!(inputs.buildings, buildings());
        assert!(!inputs.multiple_buildings);
        assert_eq!(inputs.components[0].role, ComponentRole::Other);
        assert_eq!(inputs.components[1].role, ComponentRole::HeatPump);
        assert_eq!(inputs.components[2].role, ComponentRole::Meter);
        let costs = inputs.components[0].costs.as_ref().unwrap();
        assert_eq!(costs.loadtype, LoadTypes::Electricity);
        assert_eq!(costs.kpi_tag, Some(KpiTagEnumClass::Battery));
    }
}
