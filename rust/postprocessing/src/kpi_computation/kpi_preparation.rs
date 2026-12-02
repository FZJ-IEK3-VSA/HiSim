//! `hisim/postprocessing/kpi_computation/kpi_preparation.py`: the general KPIs of one building, up to the cost tables.
//!
//! `KpiGenerator.create_kpi_collection` calls [`KpiPreparation::create_kpi_collection`] for every building. Its
//! general part filters the run's result columns by `postprocessing_flag` and `building_label`, sums the electricity
//! flows, reports the ratios, self-consumption, injection, self-sufficiency and the two HTW Berlin rates, and stops
//! before `read_opex_and_capex_costs_from_results`. [`KpiPreparation::read_opex_and_capex_costs_from_results`] then
//! sums the meters' entries of that building's collection, computes the total energy self-sufficiency, reads the two
//! cost tables back as `pd.read_csv` reads their CSV text and adds the 28 cost and emission entries. The Python
//! object's `kpi_collection_dict_unsorted[building]` is an insertion-ordered map of `KpiEntry.to_dict()`;
//! [`KpiPreparation`] holds that one building's map as a vector and replaces an existing key without moving it, as
//! Python's `dict.update` does.
//!
//! A frame's row sum (`DataFrame.sum(axis=1)`) and a column's sum (`Series.sum()`) are both NaN-skipping numpy
//! reductions, but over different values: the former over one step's selected columns, the latter over one column's
//! steps. Both use `hisim_component::numpy_reductions::nansum` over the values in their order. The cost part's sums
//! are Python's `+` and `+=` in their written order, so [`CostNumber`] keeps an `int` an `int` until a float enters.

use std::collections::BTreeSet;

use hisim_component::loadtypes::{ComponentType, DistrictNames, InandOutputType, Units};
use hisim_component::numbers::{py_float_repr, py_max, py_min, py_round};
use hisim_component::{numpy_reductions, py_str_repr, Refusal, WireEnum};
use serde::Deserialize;

use crate::cost_and_emission_computation::opex_and_capex_cost_calculation::CostTable;
use crate::kpi_computation::kpi_address::KpiAddress;
use crate::{KpiEntry, KpiHelperClass, KpiSource, KpiTagEnumClass, KpiValue, OutputColumn, Results};

/// `kpi_collection_dict_unsorted[building]`: an insertion-ordered map from key to `KpiEntry.to_dict()`.
pub type KpiEntries = Vec<(String, KpiEntry)>;

/// One component of a run as `get_all_component_kpis` reads it: the component's building and the KPI entries
/// `Component.component_kpi_entries` answered, already stamped with the component's source.
#[derive(Debug, Clone, PartialEq, Deserialize)]
pub struct ComponentKpiEntries {
    /// `my_component.component_id.building_label`.
    pub building_label: String,
    /// `my_component_kpi_entry_list`, in the component's own order.
    pub entries: Vec<KpiEntry>,
}

/// One building's entries of `kpi_collection_dict_unsorted`.
#[derive(Debug, Clone, PartialEq)]
pub struct BuildingKpiEntries {
    /// The building object (or district) the entries belong to.
    pub building: String,
    /// The building's keyed entries, in collection order.
    pub entries: KpiEntries,
}

/// `kpi_collection_dict_unsorted`: every building of `building_objects_in_district_list`, in that list's order.
///
/// Python's dict comprehension keys one map per building; a label repeated in the list is one building here, at its
/// first position. The vector keeps that insertion order, which `sort_kpi_collection_according_to_kpi_tags` reads.
#[derive(Debug, Clone, PartialEq, Default)]
pub struct UnsortedKpiCollection {
    /// One building and its entries per key of the Python map.
    pub buildings: Vec<BuildingKpiEntries>,
}

impl UnsortedKpiCollection {
    /// `{building_objects: [] for building_objects in building_objects_in_district_list}`.
    #[must_use]
    pub fn new(building_objects_in_district_list: &[String]) -> Self {
        let mut collection = Self::default();
        for building in building_objects_in_district_list {
            if collection.find(building).is_none() {
                collection.buildings.push(BuildingKpiEntries { building: building.clone(), entries: Vec::new() });
            }
        }
        collection
    }

    /// `kpi_collection_dict_unsorted[building]`, or `None` for a building the collection does not hold.
    #[must_use]
    pub fn find(&self, building: &str) -> Option<&BuildingKpiEntries> {
        self.buildings.iter().find(|entry| entry.building == building)
    }
}

/// `WATT_PER_POWER_UNIT`: the factor from each accepted power unit into W, in Python's mapping order.
const WATT_PER_POWER_UNIT: [(Units, f64); 2] = [(Units::Watt, 1.0), (Units::Kilowatt, 1000.0)];
/// `WATT_HOUR_PER_ENERGY_UNIT`: the factor from each accepted stored-energy unit into Wh, in Python's mapping order.
const WATT_HOUR_PER_ENERGY_UNIT: [(Units, f64); 2] = [(Units::WattHour, 1.0), (Units::Kwh, 1000.0)];
/// The symbol of the unit a selected power column is converted into.
const TARGET_POWER_UNIT: &str = "W";
/// The symbol of the unit a selected stored-energy column is converted into.
const TARGET_ENERGY_UNIT: &str = "Wh";
/// `CONSUMPTION_ROUNDING_IN_KILOWATT_HOUR`: the most a consumption rounded to one decimal can fall short.
const CONSUMPTION_ROUNDING_IN_KILOWATT_HOUR: f64 = 0.05;
/// The number of decimal places Python's `round(..., 1)` leaves an energy total in.
const ENERGY_DECIMALS: usize = 1;
/// Watt-hours in a kilowatt-hour, the divisor of a stored-energy increase in Wh.
const WATT_HOUR_PER_KILOWATT_HOUR: f64 = 1e3;
/// The number of percent in a whole, the factor of every rate this module writes.
const PERCENT_IN_A_WHOLE: f64 = 100.0;
/// The number of decimal places `round(total_energy_self_sufficiency_in_percent, 2)` leaves.
const SELF_SUFFICIENCY_DECIMALS: usize = 2;
/// The key of the HTW Berlin self-sufficiency rate, indexed before the cost tables are read.
const HTW_SUFFICIENCY_KEY: &str = "Self-sufficiency rate according to solar htw berlin";
/// The key of the building's total electricity consumption, indexed beside the rate.
const ELECTRICITY_CONSUMPTION_KEY: &str = "Total electricity consumption";
/// The three total rows of a cost table, which the single-building branch reads with `.loc`.
const TOTAL_ROW: &str = "Total";
const WITHOUT_HEATPUMP_ROW: &str = "Total_without_heatpump";
const ONLY_HEATPUMP_ROW: &str = "Total_only_heatpump";
/// The opex column `read_opex_and_capex_costs_from_results` reads.
const MAINTENANCE_COLUMN: &str = "Maintenance costs for simulated period [EUR]";
/// The four capex columns `read_opex_and_capex_costs_from_results` reads.
const INVESTMENT_PERIOD_COLUMN: &str = "Investment for simulated period [EUR]";
const REST_INVESTMENT_PERIOD_COLUMN: &str = "Rest-Investment for simulated period [EUR]";
const REST_INVESTMENT_UPFRONT_COLUMN: &str = "Rest-Investment [EUR]";
const DEVICE_CO2_PERIOD_COLUMN: &str = "Device CO2-footprint for simulated period [kg]";

/// `KpiPreparation.filter_results_according_to_postprocessing_flags`'s result frame: one series per step.
#[derive(Debug, Clone, PartialEq)]
pub struct FilteredResults {
    /// `total_consumption`, in W per step.
    pub total_consumption: Vec<f64>,
    /// `building_consumption`, in W per step.
    pub building_consumption: Vec<f64>,
    /// `total_production`, in W per step.
    pub total_production: Vec<f64>,
    /// `building_production`, in W per step.
    pub building_production: Vec<f64>,
    /// `pv_production`, in W per step.
    pub pv_production: Vec<f64>,
    /// `windturbine_production`, in W per step.
    pub windturbine_production: Vec<f64>,
    /// `battery_charge`, in W per step.
    pub battery_charge: Vec<f64>,
    /// `battery_discharge`, in W per step.
    pub battery_discharge: Vec<f64>,
    /// `battery_stored_energy_increase_in_watt_hour`, in Wh per step.
    pub battery_stored_energy_increase_in_watt_hour: Vec<f64>,
    /// `self_consumption_in_watt`, assigned by [`KpiPreparation::compute_self_consumption_injection_self_sufficiency`].
    pub self_consumption_in_watt: Vec<f64>,
    /// `grid_injection_in_watt`, assigned by [`KpiPreparation::compute_self_consumption_injection_self_sufficiency`].
    pub grid_injection_in_watt: Vec<f64>,
}

/// `compute_battery_kpis`'s three results, in kWh.
#[derive(Debug, Clone, Copy, Default, PartialEq)]
pub struct BatteryKpis {
    /// The batteries' charged energy, in kWh.
    pub charging_energy_in_kilowatt_hour: f64,
    /// The batteries' discharged energy, in kWh.
    pub discharging_energy_in_kilowatt_hour: f64,
    /// The batteries' losses, in kWh.
    pub losses_in_kilowatt_hour: f64,
}

/// `compute_electricity_consumption_and_production_and_battery_kpis`'s five returned energies, in kWh.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct ElectricityKpis {
    /// Total consumption, with battery losses added after the total is rounded.
    pub total_consumption_in_kilowatt_hour: f64,
    /// Total production.
    pub total_production_in_kilowatt_hour: f64,
    /// PV production.
    pub pv_production_in_kilowatt_hour: f64,
    /// Wind-turbine production.
    pub windturbine_production_in_kilowatt_hour: f64,
    /// Production flagged with `ComponentType.BUILDINGS`.
    pub building_production_in_kilowatt_hour: f64,
}

/// The positions of one building's flagged result columns, in `all_outputs`' order.
#[derive(Debug, Default)]
struct ColumnIds {
    /// `total_consumption_ids`.
    total_consumption: Vec<usize>,
    /// `total_production_ids`.
    total_production: Vec<usize>,
    /// `buildings_production_ids`.
    buildings_production: Vec<usize>,
    /// `pv_production_ids`.
    pv_production: Vec<usize>,
    /// `windturbine_production_ids`.
    windturbine_production: Vec<usize>,
    /// `battery_charge_discharge_ids`.
    battery_charge_discharge: Vec<usize>,
    /// `battery_stored_energy_increase_ids`.
    battery_stored_energy_increase: Vec<usize>,
    /// `buildings_consumption_ids`.
    buildings_consumption: Vec<usize>,
}

impl ColumnIds {
    /// `filter_results_according_to_postprocessing_flags`'s loop over `all_outputs` with its building filter.
    fn read(results: &Results, building: &str) -> Self {
        let mut ids = Self::default();
        for (index, output) in results.outputs().iter().enumerate() {
            if output.building_label != building {
                continue;
            }
            if output.has_flag(InandOutputType::ElectricityProduction) {
                ids.total_production.push(index);
                if output.has_flag(ComponentType::Pv) {
                    ids.pv_production.push(index);
                } else if output.has_flag(ComponentType::Windturbine) {
                    ids.windturbine_production.push(index);
                } else if output.has_flag(ComponentType::Buildings) {
                    ids.buildings_production.push(index);
                }
            }
            if output.has_flag(InandOutputType::ElectricityConsumptionEmsControlled)
                || output.has_flag(InandOutputType::ElectricityConsumptionUncontrolled)
            {
                if output.has_flag(ComponentType::Buildings) {
                    ids.buildings_consumption.push(index);
                } else {
                    ids.total_consumption.push(index);
                }
            }
            if output.has_flag(InandOutputType::StoredEnergyIncrease) && output.has_flag(ComponentType::Battery) {
                ids.battery_stored_energy_increase.push(index);
            }
            if output.has_flag(InandOutputType::ChargeDischarge) {
                if output.has_flag(ComponentType::Battery) {
                    ids.battery_charge_discharge.push(index);
                } else if output.has_flag(ComponentType::CarBattery) {
                    ids.total_consumption.push(index);
                }
            }
        }
        ids
    }
}

/// The four KPI values of `compute_self_consumption_injection_self_sufficiency`.
struct SelfConsumptionValues {
    /// `grid_injection_in_kilowatt_hour`, as `KpiEntry.value` holds it.
    injection: Option<KpiValue>,
    /// `self_consumption_in_kilowatt_hour`, as `KpiEntry.value` holds it.
    self_consumption: Option<KpiValue>,
    /// `self_consumption_rate_in_percent`, as `KpiEntry.value` holds it.
    consumption_rate: Option<KpiValue>,
    /// `self_sufficiency_rate_in_percent`, as `KpiEntry.value` holds it.
    sufficiency_rate: Option<KpiValue>,
}

/// `clip(lower=0)`, `clip(upper=0)` or no clip, applied to a converted column before its row is summed.
#[derive(Debug, Clone, Copy)]
enum Clipping {
    /// `clip(lower=0)`: keep the value when it is above zero, or when it is NaN.
    LowerZero,
    /// `clip(upper=0)`: keep the value when it is below zero, or when it is NaN.
    UpperZero,
    /// An unclipped column, such as a stored-energy increase.
    None,
}

/// `KpiEntry(name=..., unit=..., value=..., tag=...)` as the collection's `dict.update` receives it.
fn entry(name: &str, unit: &str, value: Option<KpiValue>, tag: KpiTagEnumClass) -> (String, KpiEntry) {
    (name.to_string(), KpiEntry::derived(name, unit, value, tag))
}

/// A float KPI value, as Python's `KpiEntry(value=<float>)` writes it.
fn number(value: f64) -> Option<KpiValue> {
    Some(KpiValue::Number(value))
}

/// An optional float KPI value, as Python's `None` or a float writes it.
fn optional_number(value: Option<f64>) -> Option<KpiValue> {
    value.map(KpiValue::Number)
}

/// A KPI entry's number, or `None` for an absent or descriptive value.
fn kpi_number(entry: &KpiEntry) -> Option<f64> {
    match entry.value.as_ref() {
        Some(KpiValue::Number(value)) => Some(*value),
        Some(KpiValue::Integer(value)) => Some(*value as f64),
        _ => None,
    }
}

/// `ComponentOutput.full_name`: `component_name + " # " + field_name`.
fn full_name(output: &OutputColumn) -> String {
    format!("{} # {}", output.component_name, output.field_name)
}

/// An f-string's spelling of a `Units` member (`Units.WATT`), or the raw wire spelling for an unknown unit.
fn python_unit(output: &OutputColumn) -> String {
    Units::from_wire(&output.unit).map_or_else(|| output.unit.clone(), |unit| unit.qualified_name().to_string())
}

/// A Python list of strings, as an f-string writes `sorted(...)` of names or unit symbols.
fn python_list_of_strings<'a>(values: impl IntoIterator<Item = &'a str>) -> String {
    let quoted: Vec<String> = values.into_iter().map(py_str_repr).collect();
    format!("[{}]", quoted.join(", "))
}

/// The ten meter totals of `read_opex_and_capex_costs_from_results`, in Python's declaration order, all starting
/// as the float `0.0`.
#[derive(Debug, Clone, Copy, Default)]
struct MeterTotals {
    /// `electricity_costs_in_euro`.
    electricity_costs_in_euro: f64,
    /// `electricity_co2_in_kg`.
    electricity_co2_in_kg: f64,
    /// `electricity_from_grid_in_kwh`.
    electricity_from_grid_in_kwh: f64,
    /// `gas_costs_in_euro`.
    gas_costs_in_euro: f64,
    /// `gas_co2_in_kg`.
    gas_co2_in_kg: f64,
    /// `gas_from_grid_in_kwh`.
    gas_from_grid_in_kwh: f64,
    /// `total_gas_consumption_in_kwh`.
    total_gas_consumption_in_kwh: f64,
    /// `other_fuel_costs_in_euro`.
    other_fuel_costs_in_euro: f64,
    /// `other_fuel_co2_in_kg`.
    other_fuel_co2_in_kg: f64,
    /// `other_fuel_energy_consumption_kwh`.
    other_fuel_energy_consumption_kwh: f64,
}

/// A number the cost part puts into a `KpiEntry`: the int `0` of a missing table file, or a float read from one (a
/// `numpy.float64` of `df[column].loc[row]`, or the Python `float` of `_read_cost_table_value`).
#[derive(Debug, Clone, Copy, PartialEq)]
enum CostNumber {
    /// Python's `int`, which a KPI entry writes as an integer.
    Integer(i64),
    /// Python's `float`, which a KPI entry writes as a number.
    Float(f64),
}

impl CostNumber {
    /// Python's `int` `0` of a table file that does not exist.
    const MISSING_TABLE_ZERO: Self = Self::Integer(0);

    /// Python's `+`: an `int` stays an `int` only while both operands are `int`s.
    fn add(self, other: Self) -> Result<Self, Refusal> {
        match (self, other) {
            (Self::Integer(left), Self::Integer(right)) => {
                left.checked_add(right).map(Self::Integer).ok_or_else(|| {
                    Refusal::new("OverflowError", "a cost total exceeds the 64-bit integer of a KPI entry".to_owned())
                })
            }
            (left, right) => Ok(Self::Float(left.as_f64() + right.as_f64())),
        }
    }

    /// The number as a float, for an operand Python promotes to a float.
    fn as_f64(self) -> f64 {
        match self {
            Self::Integer(value) => value as f64,
            Self::Float(value) => value,
        }
    }

    /// The number as `KpiEntry.value`, keeping Python's `int` kind.
    fn value(self) -> Option<KpiValue> {
        match self {
            Self::Integer(value) => Some(KpiValue::Integer(value)),
            Self::Float(value) => Some(KpiValue::Number(value)),
        }
    }
}

/// The three maintenance totals of the `Total`, `Total_without_heatpump` and `Total_only_heatpump` rows.
#[derive(Debug, Clone, Copy)]
struct MaintenanceTotals {
    /// `total_maintenance_cost_per_simulated_period`.
    total_maintenance_cost_per_simulated_period: CostNumber,
    /// `total_maintenance_cost_per_simulated_period_without_hp`.
    total_maintenance_cost_per_simulated_period_without_hp: CostNumber,
    /// `total_maintenance_cost_per_simulated_period_only_hp`.
    total_maintenance_cost_per_simulated_period_only_hp: CostNumber,
}

impl MaintenanceTotals {
    /// Python's `else` branch of a missing `operational_costs_co2_footprint.csv`: the int `0` three times.
    fn zero() -> Self {
        Self {
            total_maintenance_cost_per_simulated_period: CostNumber::MISSING_TABLE_ZERO,
            total_maintenance_cost_per_simulated_period_without_hp: CostNumber::MISSING_TABLE_ZERO,
            total_maintenance_cost_per_simulated_period_only_hp: CostNumber::MISSING_TABLE_ZERO,
        }
    }
}

/// The ten investment totals of `read_opex_and_capex_costs_from_results`, in Python's read order.
#[derive(Debug, Clone, Copy)]
struct InvestmentTotals {
    /// `total_investment_cost_per_simulated_period`.
    total_investment_cost_per_simulated_period: CostNumber,
    /// `total_rest_investment_cost_per_simulated_period`.
    total_rest_investment_cost_per_simulated_period: CostNumber,
    /// `total_rest_investment_cost_upfront`.
    total_rest_investment_cost_upfront: CostNumber,
    /// `total_device_co2_footprint_per_simulated_period`.
    total_device_co2_footprint_per_simulated_period: CostNumber,
    /// `total_investment_cost_per_simulated_period_without_hp`.
    total_investment_cost_per_simulated_period_without_hp: CostNumber,
    /// `total_rest_investment_cost_per_simulated_period_without_hp`.
    total_rest_investment_cost_per_simulated_period_without_hp: CostNumber,
    /// `total_device_co2_footprint_per_simulated_period_without_hp`.
    total_device_co2_footprint_per_simulated_period_without_hp: CostNumber,
    /// `total_investment_cost_per_simulated_period_only_hp`.
    total_investment_cost_per_simulated_period_only_hp: CostNumber,
    /// `total_rest_investment_cost_per_simulated_period_only_hp`.
    total_rest_investment_cost_per_simulated_period_only_hp: CostNumber,
    /// `total_device_co2_footprint_per_simulated_period_only_hp`.
    total_device_co2_footprint_per_simulated_period_only_hp: CostNumber,
}

impl InvestmentTotals {
    /// Python's `else` branch of a missing `investment_cost_co2_footprint.csv`: the int `0` ten times.
    fn zero() -> Self {
        Self {
            total_investment_cost_per_simulated_period: CostNumber::MISSING_TABLE_ZERO,
            total_rest_investment_cost_per_simulated_period: CostNumber::MISSING_TABLE_ZERO,
            total_rest_investment_cost_upfront: CostNumber::MISSING_TABLE_ZERO,
            total_device_co2_footprint_per_simulated_period: CostNumber::MISSING_TABLE_ZERO,
            total_investment_cost_per_simulated_period_without_hp: CostNumber::MISSING_TABLE_ZERO,
            total_rest_investment_cost_per_simulated_period_without_hp: CostNumber::MISSING_TABLE_ZERO,
            total_device_co2_footprint_per_simulated_period_without_hp: CostNumber::MISSING_TABLE_ZERO,
            total_investment_cost_per_simulated_period_only_hp: CostNumber::MISSING_TABLE_ZERO,
            total_rest_investment_cost_per_simulated_period_only_hp: CostNumber::MISSING_TABLE_ZERO,
            total_device_co2_footprint_per_simulated_period_only_hp: CostNumber::MISSING_TABLE_ZERO,
        }
    }
}

/// Everything the 28 `KpiEntry` constructions of `read_opex_and_capex_costs_from_results` read.
struct CostEntryInputs {
    /// The meters' ten sums.
    meters: MeterTotals,
    /// The three opex totals.
    maintenance: MaintenanceTotals,
    /// The ten capex totals.
    investment: InvestmentTotals,
    /// `total_energy_self_sufficiency_in_percent`, `None` where Python reports no value.
    total_energy_self_sufficiency_in_percent: Option<f64>,
    /// `KpiTagEnumClass.COSTS`, or `COSTS_DISTRICT_GRID` for a district.
    cost_tag: KpiTagEnumClass,
    /// `KpiTagEnumClass.EMISSIONS`, or `EMISSIONS_DISTRICT_GRID` for a district.
    emissions_tag: KpiTagEnumClass,
    /// `gas_costs_in_euro` as a float, an operand of the three total-cost chains.
    gas_costs: CostNumber,
    /// `electricity_costs_in_euro` as a float, an operand of the same chains.
    electricity_costs: CostNumber,
    /// `other_fuel_costs_in_euro` as a float, an operand of the same chains.
    other_fuel_costs: CostNumber,
    /// `gas_co2_in_kg` as a float, an operand of the total-emission chains.
    gas_co2: CostNumber,
    /// `electricity_co2_in_kg` as a float, an operand of the same chains.
    electricity_co2: CostNumber,
    /// `other_fuel_co2_in_kg` as a float, an operand of the same chains.
    other_fuel_co2: CostNumber,
}

/// `kpi_entry["tag"] == KpiTagEnumClass.<member>.value`.
fn tag_value_is(entry: &KpiEntry, tag: KpiTagEnumClass) -> bool {
    entry.tag.is_some_and(|written| written.value() == tag.value())
}

/// `kpi_entry["value"]` as Python's optional number; a descriptive string is Python's `TypeError`.
fn optional_kpi_number(entry: &KpiEntry) -> Result<Option<f64>, Refusal> {
    match entry.value.as_ref() {
        None => Ok(None),
        Some(KpiValue::Number(value)) => Ok(Some(*value)),
        Some(KpiValue::Integer(value)) => Ok(Some(*value as f64)),
        Some(KpiValue::Text(text)) => {
            Err(Refusal::new("TypeError", format!("a KPI value is the string {}, not a number", py_str_repr(text))))
        }
    }
}

/// `kpi_entry["value"]` as a number Python can add; `None` and a string are Python's `TypeError`.
fn required_kpi_number(entry: &KpiEntry) -> Result<f64, Refusal> {
    optional_kpi_number(entry)?.ok_or_else(|| {
        Refusal::new(
            "TypeError",
            format!("unsupported operand type(s) for +: 'NoneType' and 'float' in {}", entry.name),
        )
    })
}

/// `total += kpi_entry["value"]`, where `total` began as the float `0.0`.
fn add_meter_value(total: &mut f64, entry: &KpiEntry) -> Result<(), Refusal> {
    match entry.value.as_ref() {
        Some(KpiValue::Number(value)) => *total += *value,
        Some(KpiValue::Integer(value)) => *total += *value as f64,
        Some(KpiValue::Text(_)) => {
            return Err(Refusal::new("TypeError", "unsupported operand type(s) for +=: 'float' and 'str'"))
        }
        None => return Err(Refusal::new("TypeError", "unsupported operand type(s) for +=: 'float' and 'NoneType'")),
    }
    Ok(())
}

/// `self.kpi_collection_dict_unsorted[building_object][key]`: a missing key is Python's `KeyError`.
fn keyed_entry<'a>(collection: &'a [(String, KpiEntry)], key: &str) -> Result<&'a KpiEntry, Refusal> {
    collection
        .iter()
        .find(|(known, _)| known == key)
        .map(|(_, entry)| entry)
        .ok_or_else(|| Refusal::new("KeyError", py_str_repr(key)))
}

/// The loop over the collection's values: each meter's named entries are summed in the collection's order.
fn sum_meter_entries(collection: &[(String, KpiEntry)]) -> Result<MeterTotals, Refusal> {
    let mut meters = MeterTotals::default();
    for (_, entry) in collection {
        let add = |total: &mut f64| add_meter_value(total, entry);
        if tag_value_is(entry, KpiTagEnumClass::ElectricityMeter) {
            match entry.name.as_str() {
                "Opex costs of electricity consumption from grid" => add(&mut meters.electricity_costs_in_euro)?,
                "CO2 footprint of electricity consumption from grid" => add(&mut meters.electricity_co2_in_kg)?,
                "Total energy from grid" => add(&mut meters.electricity_from_grid_in_kwh)?,
                _ => {}
            }
        } else if tag_value_is(entry, KpiTagEnumClass::GasMeter) {
            match entry.name.as_str() {
                "Opex costs of gas consumption from grid" => add(&mut meters.gas_costs_in_euro)?,
                "CO2 footprint of gas consumption from grid" => add(&mut meters.gas_co2_in_kg)?,
                "Total gas demand from grid" => add(&mut meters.gas_from_grid_in_kwh)?,
                "Total gas consumption" => add(&mut meters.total_gas_consumption_in_kwh)?,
                _ => {}
            }
        } else if tag_value_is(entry, KpiTagEnumClass::FuelMeter) {
            match entry.name.as_str() {
                "OPEX - Energy costs" => add(&mut meters.other_fuel_costs_in_euro)?,
                "OPEX - CO2 Footprint" => add(&mut meters.other_fuel_co2_in_kg)?,
                "Total energy consumption" => add(&mut meters.other_fuel_energy_consumption_kwh)?,
                _ => {}
            }
        }
    }
    Ok(meters)
}

/// Python's `a + b + c + ...`, left to right from its first operand, keeping an `int` only while every operand is
/// one. A chain starts at its first value, never at a default zero.
fn add_cost_numbers(first: CostNumber, rest: &[CostNumber]) -> Result<CostNumber, Refusal> {
    let mut total = first;
    for value in rest {
        total = total.add(*value)?;
    }
    Ok(total)
}

/// `row_name in cost_series.index`: pandas' `.loc` writes exactly the label as its `KeyError` message.
fn is_missing_row(refusal: &Refusal, row_name: &str) -> bool {
    refusal.class_name == "KeyError" && refusal.message == py_str_repr(row_name)
}

/// `Path(opex_results_path).exists()` branch: the three maintenance totals, or the int `0` for a missing file.
fn read_maintenance_totals(
    opex_table: Option<&CostTable>,
    building_object: &str,
    multiple_buildings: bool,
) -> Result<MaintenanceTotals, Refusal> {
    let Some(cost_df) = opex_table else {
        return Ok(MaintenanceTotals::zero());
    };
    let read = |row: &str| -> Result<CostNumber, Refusal> {
        let value = if multiple_buildings {
            KpiPreparation::_read_cost_table_value(
                cost_df,
                MAINTENANCE_COLUMN,
                &format!("{building_object}_{row}"),
                row,
            )?
        } else {
            cost_df.read_csv_loc_value(MAINTENANCE_COLUMN, row)?
        };
        Ok(CostNumber::Float(value))
    };
    Ok(MaintenanceTotals {
        total_maintenance_cost_per_simulated_period: read(TOTAL_ROW)?,
        total_maintenance_cost_per_simulated_period_without_hp: read(WITHOUT_HEATPUMP_ROW)?,
        total_maintenance_cost_per_simulated_period_only_hp: read(ONLY_HEATPUMP_ROW)?,
    })
}

/// `Path(capex_results_path).exists()` branch: the ten investment totals, in Python's read order, or the int `0`
/// for a missing file.
fn read_investment_totals(
    capex_table: Option<&CostTable>,
    building_object: &str,
    multiple_buildings: bool,
) -> Result<InvestmentTotals, Refusal> {
    let Some(cost_df) = capex_table else {
        return Ok(InvestmentTotals::zero());
    };
    let read = |column: &str, row: &str| -> Result<CostNumber, Refusal> {
        let value = if multiple_buildings {
            KpiPreparation::_read_cost_table_value(cost_df, column, &format!("{building_object}_{row}"), row)?
        } else {
            cost_df.read_csv_loc_value(column, row)?
        };
        Ok(CostNumber::Float(value))
    };
    Ok(InvestmentTotals {
        total_investment_cost_per_simulated_period: read(INVESTMENT_PERIOD_COLUMN, TOTAL_ROW)?,
        total_rest_investment_cost_per_simulated_period: read(REST_INVESTMENT_PERIOD_COLUMN, TOTAL_ROW)?,
        total_rest_investment_cost_upfront: read(REST_INVESTMENT_UPFRONT_COLUMN, TOTAL_ROW)?,
        total_device_co2_footprint_per_simulated_period: read(DEVICE_CO2_PERIOD_COLUMN, TOTAL_ROW)?,
        total_investment_cost_per_simulated_period_without_hp: read(INVESTMENT_PERIOD_COLUMN, WITHOUT_HEATPUMP_ROW)?,
        total_rest_investment_cost_per_simulated_period_without_hp: read(
            REST_INVESTMENT_PERIOD_COLUMN,
            WITHOUT_HEATPUMP_ROW,
        )?,
        total_device_co2_footprint_per_simulated_period_without_hp: read(
            DEVICE_CO2_PERIOD_COLUMN,
            WITHOUT_HEATPUMP_ROW,
        )?,
        total_investment_cost_per_simulated_period_only_hp: read(INVESTMENT_PERIOD_COLUMN, ONLY_HEATPUMP_ROW)?,
        total_rest_investment_cost_per_simulated_period_only_hp: read(
            REST_INVESTMENT_PERIOD_COLUMN,
            ONLY_HEATPUMP_ROW,
        )?,
        total_device_co2_footprint_per_simulated_period_only_hp: read(DEVICE_CO2_PERIOD_COLUMN, ONLY_HEATPUMP_ROW)?,
    })
}

/// The 28 `KpiEntry(name=..., unit=..., value=..., tag=...)` of `read_opex_and_capex_costs_from_results`, in the
/// order its `dict.update` writes them. Python constructs the entries in another order; the update's dict literal
/// decides the collection's order.
fn cost_entries(inputs: &CostEntryInputs) -> Result<Vec<(String, KpiEntry)>, Refusal> {
    let mut entries = cost_entries_of_meters_and_equipment(inputs);
    entries.extend(cost_entries_of_run_totals(inputs)?);
    entries.extend(cost_entries_without_heatpump(inputs)?);
    entries.extend(cost_entries_only_heatpump(inputs)?);
    Ok(entries)
}

/// The first ten entries of the update: the three meters' costs and emissions and the four equipment totals.
fn cost_entries_of_meters_and_equipment(inputs: &CostEntryInputs) -> Vec<(String, KpiEntry)> {
    let meters = inputs.meters;
    let investment = inputs.investment;
    let costs = inputs.cost_tag;
    let emissions = inputs.emissions_tag;
    vec![
        entry("Costs of grid electricity for simulated period", "EUR", number(meters.electricity_costs_in_euro), costs),
        entry(
            "CO2 footprint of grid electricity for simulated period",
            "kg",
            number(meters.electricity_co2_in_kg),
            emissions,
        ),
        entry("Costs of grid gas for simulated period", "EUR", number(meters.gas_costs_in_euro), costs),
        entry("CO2 footprint of grid gas for simulated period", "kg", number(meters.gas_co2_in_kg), emissions),
        entry(
            "Costs of other heating fuels for simulated period",
            "EUR",
            number(meters.other_fuel_costs_in_euro),
            costs,
        ),
        entry(
            "CO2 footprint of other heating fuels for simulated period",
            "kg",
            number(meters.other_fuel_co2_in_kg),
            emissions,
        ),
        entry(
            "Investment costs for equipment per simulated period",
            "EUR",
            investment.total_investment_cost_per_simulated_period.value(),
            costs,
        ),
        entry(
            "Investment costs for equipment per simulated period minus subsidies",
            "EUR",
            investment.total_rest_investment_cost_per_simulated_period.value(),
            costs,
        ),
        entry(
            "Investment costs upfront for equipment period minus subsidies",
            "EUR",
            investment.total_rest_investment_cost_upfront.value(),
            costs,
        ),
        entry(
            "CO2 footprint for equipment per simulated period",
            "kg",
            investment.total_device_co2_footprint_per_simulated_period.value(),
            emissions,
        ),
    ]
}

/// The next six entries: purchased energy, the self-sufficiency rate, maintenance, total costs and total emissions.
fn cost_entries_of_run_totals(inputs: &CostEntryInputs) -> Result<Vec<(String, KpiEntry)>, Refusal> {
    let meters = inputs.meters;
    let maintenance = inputs.maintenance;
    let investment = inputs.investment;
    let costs = inputs.cost_tag;
    let emissions = inputs.emissions_tag;
    let general = KpiTagEnumClass::General;
    Ok(vec![
        entry(
            "Energy grid costs for simulated period",
            "EUR",
            number(meters.gas_costs_in_euro + meters.electricity_costs_in_euro + meters.other_fuel_costs_in_euro),
            costs,
        ),
        entry(
            "Purchased energy consumption for simulated period",
            "kWh",
            number(
                meters.gas_from_grid_in_kwh
                    + meters.electricity_from_grid_in_kwh
                    + meters.other_fuel_energy_consumption_kwh,
            ),
            general,
        ),
        entry(
            "Total energy self-suffiency rate",
            "%",
            optional_number(inputs.total_energy_self_sufficiency_in_percent),
            general,
        ),
        entry(
            "Maintenance costs for simulated period",
            "EUR",
            maintenance.total_maintenance_cost_per_simulated_period.value(),
            costs,
        ),
        entry(
            "Total costs for simulated period",
            "EUR",
            add_cost_numbers(
                maintenance.total_maintenance_cost_per_simulated_period,
                &[
                    investment.total_rest_investment_cost_per_simulated_period,
                    inputs.gas_costs,
                    inputs.electricity_costs,
                    inputs.other_fuel_costs,
                ],
            )?
            .value(),
            costs,
        ),
        entry(
            "Total CO2 emissions for simulated period",
            "kg",
            add_cost_numbers(
                investment.total_device_co2_footprint_per_simulated_period,
                &[inputs.gas_co2, inputs.electricity_co2, inputs.other_fuel_co2],
            )?
            .value(),
            emissions,
        ),
    ])
}

/// The six `without heatpump` entries, whose totals come from `Total_without_heatpump` rows.
fn cost_entries_without_heatpump(inputs: &CostEntryInputs) -> Result<Vec<(String, KpiEntry)>, Refusal> {
    let maintenance = inputs.maintenance;
    let investment = inputs.investment;
    let costs = inputs.cost_tag;
    let emissions = inputs.emissions_tag;
    Ok(vec![
        entry(
            "Investment costs for equipment without heatpump per simulated period",
            "EUR",
            investment.total_investment_cost_per_simulated_period_without_hp.value(),
            costs,
        ),
        entry(
            "Investment costs for equipment without heatpump per simulated period minus subsidies",
            "EUR",
            investment.total_rest_investment_cost_per_simulated_period_without_hp.value(),
            costs,
        ),
        entry(
            "CO2 footprint for equipment without heatpump per simulated period",
            "kg",
            investment.total_device_co2_footprint_per_simulated_period_without_hp.value(),
            emissions,
        ),
        entry(
            "Maintenance costs without heatpump for simulated period",
            "EUR",
            maintenance.total_maintenance_cost_per_simulated_period_without_hp.value(),
            costs,
        ),
        entry(
            "Total costs without heatpump for simulated period",
            "EUR",
            add_cost_numbers(
                maintenance.total_maintenance_cost_per_simulated_period_without_hp,
                &[
                    investment.total_rest_investment_cost_per_simulated_period_without_hp,
                    inputs.gas_costs,
                    inputs.electricity_costs,
                    inputs.other_fuel_costs,
                ],
            )?
            .value(),
            costs,
        ),
        entry(
            "Total CO2 emissions without heatpump for simulated period",
            "kg",
            add_cost_numbers(
                investment.total_device_co2_footprint_per_simulated_period_without_hp,
                &[inputs.gas_co2, inputs.electricity_co2, inputs.other_fuel_co2],
            )?
            .value(),
            emissions,
        ),
    ])
}

/// The last six `only heatpump` entries, whose totals come from `Total_only_heatpump` rows.
fn cost_entries_only_heatpump(inputs: &CostEntryInputs) -> Result<Vec<(String, KpiEntry)>, Refusal> {
    let maintenance = inputs.maintenance;
    let investment = inputs.investment;
    let costs = inputs.cost_tag;
    let emissions = inputs.emissions_tag;
    Ok(vec![
        entry(
            "Investment costs for equipment only heatpump per simulated period",
            "EUR",
            investment.total_investment_cost_per_simulated_period_only_hp.value(),
            costs,
        ),
        entry(
            "Investment costs for equipment only heatpump per simulated period minus subsidies",
            "EUR",
            investment.total_rest_investment_cost_per_simulated_period_only_hp.value(),
            costs,
        ),
        entry(
            "CO2 footprint for equipment only heatpump per simulated period",
            "kg",
            investment.total_device_co2_footprint_per_simulated_period_only_hp.value(),
            emissions,
        ),
        entry(
            "Maintenance costs only heatpump for simulated period",
            "EUR",
            maintenance.total_maintenance_cost_per_simulated_period_only_hp.value(),
            costs,
        ),
        entry(
            "Total costs only heatpump for simulated period",
            "EUR",
            add_cost_numbers(
                maintenance.total_maintenance_cost_per_simulated_period_only_hp,
                &[investment.total_rest_investment_cost_per_simulated_period_only_hp],
            )?
            .value(),
            costs,
        ),
        entry(
            "Total CO2 emissions only heatpump for simulated period",
            "kg",
            investment.total_device_co2_footprint_per_simulated_period_only_hp.value(),
            emissions,
        ),
    ])
}

/// The KPIs of one building's general part, with the ordered collection its methods add to.
#[derive(Debug, Clone)]
pub struct KpiPreparation {
    /// `kpi_collection_dict_unsorted[building]`: an insertion-ordered map from key to `KpiEntry.to_dict()`.
    collection: Vec<(String, KpiEntry)>,
    /// The keys the collection held when this building's turn began; the port answers the other entries.
    prior_keys: BTreeSet<String>,
    /// `simulation_parameters.seconds_per_timestep`.
    seconds_per_timestep: i64,
}

impl KpiPreparation {
    /// `KpiPreparation.__init__` for one building: read the collection as it stood when that building's turn began.
    #[must_use]
    pub fn new(prior: Vec<(String, KpiEntry)>, seconds_per_timestep: i64) -> Self {
        let prior_keys = prior.iter().map(|(key, _)| key.clone()).collect();
        let mut preparation = Self { collection: Vec::new(), prior_keys, seconds_per_timestep };
        preparation.update(prior);
        preparation
    }

    /// `kpi_collection_dict_unsorted[building]`, the whole collection after the general and cost parts.
    #[must_use]
    pub fn collection(&self) -> &KpiEntries {
        &self.collection
    }

    /// The whole collection of this building, consumed once the two parts of its KPIs are computed.
    #[must_use]
    pub fn into_collection(self) -> KpiEntries {
        self.collection
    }

    /// `KpiPreparation.get_all_component_kpis`: collect every component's KPIs, then key each building's entries.
    ///
    /// The building list is passed explicitly because a Rust [`KpiPreparation`] holds one building's collection,
    /// while Python's object holds the whole run's. One building's entries are collected first and keyed together
    /// at the end, as Python does: the key is what tells two components of one class apart.
    ///
    /// # Errors
    /// Every [`Self::keyed_component_entries`] refusal, for an entry of a component of one of the buildings.
    pub fn get_all_component_kpis(
        components: &[ComponentKpiEntries],
        building_objects_in_district_list: &[String],
    ) -> Result<UnsortedKpiCollection, Refusal> {
        let mut entries_per_building: Vec<(String, Vec<KpiEntry>)> = Vec::new();
        for building in building_objects_in_district_list {
            if !entries_per_building.iter().any(|(known, _)| known == building) {
                entries_per_building.push((building.clone(), Vec::new()));
            }
        }
        for component in components {
            if component.entries.is_empty() {
                // Python's `log.debug` of a component without KPIs: nothing is added to a building.
                continue;
            }
            if let Some((_, entries)) =
                entries_per_building.iter_mut().find(|(building, _)| building == &component.building_label)
            {
                entries.extend(component.entries.iter().cloned());
            }
        }
        let mut kpi_collection_dict_unsorted = UnsortedKpiCollection::default();
        for (building, entries) in entries_per_building {
            kpi_collection_dict_unsorted
                .buildings
                .push(BuildingKpiEntries { building, entries: Self::keyed_component_entries(entries)? });
        }
        Ok(kpi_collection_dict_unsorted)
    }

    /// `KpiPreparation.keyed_component_entries`: key one building's component KPIs by name and source.
    ///
    /// Every component entry is keyed `"<name> (<source.name>)"`, whether or not another component of the
    /// building reports the same name. A key is a property of the KPI and never changes when a neighbour is added.
    ///
    /// # Errors
    /// Python's `ValueError` for an entry without a source, without a tag, whose deprecated
    /// `name_of_source_component` differs from `source.name` ([`KpiEntry::require_consistent_source`]), with two
    /// addresses for one source name, or whose key another entry of the building already produced.
    pub fn keyed_component_entries(kpi_entries: Vec<KpiEntry>) -> Result<KpiEntries, Refusal> {
        let mut sources_by_name: Vec<(String, KpiSource)> = Vec::new();
        let mut keyed: KpiEntries = Vec::new();
        for mut entry in kpi_entries {
            let Some(source) = entry.source.clone() else {
                return Err(Refusal::value_error(format!(
                    "The component KPI entry '{}' carries no source. Every component KPI entry has to name the \
                     component it is reported for; collect entries through Component.component_kpi_entries, which \
                     stamps it.",
                    entry.name
                )));
            };
            if entry.tag.is_none() {
                return Err(Refusal::value_error(format!(
                    "The component KPI entry '{}' of the component '{}' carries no tag. Every KPI entry is filed \
                     under a KpiTagEnumClass tag; an untagged one would be filed under the tag 'None'.",
                    entry.name, source.name
                )));
            }
            entry.require_consistent_source("Keying a building's component KPIs")?;
            let known = sources_by_name.iter().find(|(name, _)| name == &source.name).map(|(_, known)| known.clone());
            match known {
                Some(known) if known != source => {
                    return Err(Refusal::value_error(format!(
                        "Two KPI entries of one building name the source '{}' with different addresses: {} and \
                         {}. A component has exactly one source.",
                        source.name,
                        known.python_repr(),
                        source.python_repr()
                    )));
                }
                Some(_) => {}
                None => sources_by_name.push((source.name.clone(), source.clone())),
            }
            let key = KpiAddress::key_for(&entry.name, Some(&source));
            if keyed.iter().any(|(known, _)| known == &key) {
                return Err(Refusal::value_error(format!(
                    "Two KPI entries of one building key as '{key}'. A component must not emit the same KPI name \
                     twice, or every consumer would silently read only the last one."
                )));
            }
            keyed.push((key, entry));
        }
        Ok(keyed)
    }

    /// `KpiGenerator.create_kpi_collection`: every general method, in Python's order, up to the cost tables.
    ///
    /// # Errors
    /// Python's `ValueError` for an unconvertible unit, a battery's missing stored-energy output, or a rate that
    /// exceeds 100 % for a reason other than the rounding of the consumption.
    pub fn create_kpi_collection(&mut self, results: &Results, building: &str) -> Result<(), Refusal> {
        let kpi_tag = if DistrictNames::is_district(Some(building)) {
            KpiTagEnumClass::ElectricityGrid
        } else {
            KpiTagEnumClass::General
        };
        let mut result_dataframe = self.filter_results_according_to_postprocessing_flags(results, building)?;
        let kpis =
            self.compute_electricity_consumption_and_production_and_battery_kpis(&result_dataframe, building, kpi_tag)?;
        self.compute_ratio_between_two_values_and_set_as_kpi(
            kpis.total_production_in_kilowatt_hour,
            kpis.total_consumption_in_kilowatt_hour,
            "Ratio between total production and total consumption",
            building,
            kpi_tag,
        );
        self.compute_ratio_between_two_values_and_set_as_kpi(
            kpis.pv_production_in_kilowatt_hour,
            kpis.total_consumption_in_kilowatt_hour,
            "Ratio between PV production and total consumption",
            building,
            kpi_tag,
        );
        self.compute_ratio_between_two_values_and_set_as_kpi(
            kpis.windturbine_production_in_kilowatt_hour,
            kpis.total_consumption_in_kilowatt_hour,
            "Ratio between Windturbine production and total consumption",
            building,
            kpi_tag,
        );
        self.compute_ratio_between_two_values_and_set_as_kpi(
            kpis.building_production_in_kilowatt_hour,
            kpis.total_consumption_in_kilowatt_hour,
            "Ratio between Building production and total consumption",
            building,
            kpi_tag,
        );
        self.compute_self_consumption_injection_self_sufficiency(
            &mut result_dataframe,
            kpis.total_production_in_kilowatt_hour,
            kpis.total_consumption_in_kilowatt_hour,
            building,
            kpi_tag,
        )?;
        let (from_grid, to_grid) = self.get_electricity_to_and_from_grid_from_electricity_meter(building);
        let relative_demand = self.compute_relative_electricity_demand(
            kpis.total_consumption_in_kilowatt_hour,
            from_grid,
            building,
            kpi_tag,
            "Relative electricity demand from grid",
        )?;
        self.compute_self_consumption_rate_according_to_solar_htw_berlin(
            kpis.total_production_in_kilowatt_hour,
            to_grid,
            building,
            kpi_tag,
            "Self-consumption rate according to solar htw berlin",
        )?;
        self.compute_self_sufficiency_according_to_solar_htw_berlin(
            relative_demand,
            building,
            kpi_tag,
            "Self-sufficiency rate according to solar htw berlin",
        )
    }

    /// The entries the general part added, key and `KpiEntry.to_dict()` in `dict.update`'s order.
    #[must_use]
    pub fn added_entries(&self) -> Vec<(&String, &KpiEntry)> {
        self.collection
            .iter()
            .filter(|(key, _)| !self.prior_keys.contains(key.as_str()))
            .map(|(key, entry)| (key, entry))
            .collect()
    }

    /// `kpi_collection_dict_unsorted[building].update({...})`: replace a known key in place, append a new one.
    fn update(&mut self, entries: Vec<(String, KpiEntry)>) {
        for (key, entry) in entries {
            if let Some((_, known)) = self.collection.iter_mut().find(|(known, _)| known == &key) {
                *known = entry;
            } else {
                self.collection.push((key, entry));
            }
        }
    }

    /// `filter_results_according_to_postprocessing_flags`: the building's clipped, unit-converted row sums.
    ///
    /// # Errors
    /// Python's `ValueError` for an output in a unit with no conversion, or a battery whose charging power and
    /// stored-energy increase do not come from the same components.
    pub fn filter_results_according_to_postprocessing_flags(
        &self,
        results: &Results,
        building: &str,
    ) -> Result<FilteredResults, Refusal> {
        let ids = ColumnIds::read(results, building);
        Self::_refuse_batteries_without_stored_energy_increase(
            results,
            &ids.battery_charge_discharge,
            &ids.battery_stored_energy_increase,
        )?;
        let in_watt = |column_ids: &[usize], clipping: Clipping| {
            self.row_sums_in_unit(results, column_ids, &WATT_PER_POWER_UNIT, TARGET_POWER_UNIT, clipping)
        };
        let total_consumption = in_watt(&ids.total_consumption, Clipping::LowerZero)?;
        let building_consumption = in_watt(&ids.buildings_consumption, Clipping::LowerZero)?;
        let total_production = in_watt(&ids.total_production, Clipping::LowerZero)?;
        let building_production = in_watt(&ids.buildings_production, Clipping::LowerZero)?;
        let pv_production = in_watt(&ids.pv_production, Clipping::LowerZero)?;
        let windturbine_production = in_watt(&ids.windturbine_production, Clipping::LowerZero)?;
        let battery_charge = in_watt(&ids.battery_charge_discharge, Clipping::LowerZero)?;
        let mut battery_discharge = in_watt(&ids.battery_charge_discharge, Clipping::UpperZero)?;
        for value in &mut battery_discharge {
            *value *= -1.0;
        }
        let battery_stored_energy_increase_in_watt_hour = self.row_sums_in_unit(
            results,
            &ids.battery_stored_energy_increase,
            &WATT_HOUR_PER_ENERGY_UNIT,
            TARGET_ENERGY_UNIT,
            Clipping::None,
        )?;
        Ok(FilteredResults {
            total_consumption,
            building_consumption,
            total_production,
            building_production,
            pv_production,
            windturbine_production,
            battery_charge,
            battery_discharge,
            battery_stored_energy_increase_in_watt_hour,
            self_consumption_in_watt: Vec::new(),
            grid_injection_in_watt: Vec::new(),
        })
    }

    /// `_columns_in_unit`: the selected columns, each multiplied by the factor of its declared unit.
    ///
    /// # Errors
    /// Python's `ValueError` for a column whose unit the mapping has no factor for.
    pub fn _columns_in_unit(
        results: &Results,
        column_ids: &[usize],
        factor_per_unit: &[(Units, f64)],
        target_unit_symbol: &str,
    ) -> Result<Vec<Vec<f64>>, Refusal> {
        let mut accepted: Vec<&str> = factor_per_unit.iter().map(|(unit, _)| unit.value()).collect();
        accepted.sort_unstable();
        let accepted = python_list_of_strings(accepted);
        let mut columns = Vec::with_capacity(column_ids.len());
        for &index in column_ids {
            let output = results.outputs().get(index).ok_or_else(|| {
                Refusal::value_error(format!("Column {index} is not a position in the run's outputs."))
            })?;
            let factor = Units::from_wire(&output.unit).and_then(|unit| {
                factor_per_unit.iter().find(|(accepted, _)| *accepted == unit).map(|(_, factor)| *factor)
            });
            let factor = factor.ok_or_else(|| {
                Refusal::value_error(format!(
                    "The output {} counts in the electricity KPIs but is published in {}, which has no conversion to \
                     {target_unit_symbol}; accepted units: {accepted}.",
                    full_name(output),
                    python_unit(output)
                ))
            })?;
            columns.push(results.column(index).iter().map(|&value| value * factor).collect());
        }
        Ok(columns)
    }

    /// A frame's row sums: `nansum` over the selected, converted and clipped columns of one step in their order.
    ///
    /// # Errors
    /// Python's `ValueError` for a column whose unit the mapping has no factor for.
    fn row_sums_in_unit(
        &self,
        results: &Results,
        column_ids: &[usize],
        factor_per_unit: &[(Units, f64)],
        target_unit_symbol: &str,
        clipping: Clipping,
    ) -> Result<Vec<f64>, Refusal> {
        let columns = Self::_columns_in_unit(results, column_ids, factor_per_unit, target_unit_symbol)?;
        let mut sums = Vec::with_capacity(results.timesteps());
        for step in 0..results.timesteps() {
            let row: Vec<f64> = columns
                .iter()
                .map(|column| match clipping {
                    Clipping::LowerZero => py_max(column[step], 0.0),
                    Clipping::UpperZero => py_min(column[step], 0.0),
                    Clipping::None => column[step],
                })
                .collect();
            sums.push(numpy_reductions::nansum(&row));
        }
        Ok(sums)
    }

    /// `_refuse_batteries_without_stored_energy_increase`: the two flag lists must name the same components.
    ///
    /// # Errors
    /// Python's `ValueError` when one side holds a component the other does not.
    pub fn _refuse_batteries_without_stored_energy_increase(
        results: &Results,
        battery_charge_discharge_ids: &[usize],
        battery_stored_energy_increase_ids: &[usize],
    ) -> Result<(), Refusal> {
        let names = |ids: &[usize]| -> BTreeSet<&str> {
            ids.iter()
                .filter_map(|&index| results.outputs().get(index))
                .map(|output| output.component_name.as_str())
                .collect()
        };
        let charging_batteries = names(battery_charge_discharge_ids);
        let storing_batteries = names(battery_stored_energy_increase_ids);
        if charging_batteries == storing_batteries {
            return Ok(());
        }
        let charging_only = python_list_of_strings(charging_batteries.difference(&storing_batteries).copied());
        let storing_only = python_list_of_strings(storing_batteries.difference(&charging_batteries).copied());
        Err(Refusal::value_error(format!(
            "Every battery whose charging power counts in the KPIs (CHARGE_DISCHARGE and BATTERY) must publish the \
             increase of its stored energy (STORED_ENERGY_INCREASE and BATTERY), and the other way round. Charging \
             power only: {charging_only}; stored energy only: {storing_only}."
        )))
    }

    /// `compute_total_energy_from_power_timeseries`: `Series.sum() * seconds_per_timestep / 3.6e6`, NaN skipped.
    pub fn compute_total_energy_from_power_timeseries(&self, power_timeseries_in_watt: &[f64]) -> f64 {
        KpiHelperClass::compute_total_energy_from_power_timeseries(
            power_timeseries_in_watt,
            self.seconds_per_timestep as f64,
        )
    }

    /// `compute_electricity_consumption_and_production_and_battery_kpis`: the six rounded energies and seven entries.
    ///
    /// # Errors
    /// Python's `ValueError` from the battery's loss balance when a charged or discharged energy is negative.
    pub fn compute_electricity_consumption_and_production_and_battery_kpis(
        &mut self,
        result_dataframe: &FilteredResults,
        building_objects_in_district: &str,
        kpi_tag: KpiTagEnumClass,
    ) -> Result<ElectricityKpis, Refusal> {
        let energy =
            |series: &[f64]| py_round(self.compute_total_energy_from_power_timeseries(series), ENERGY_DECIMALS);
        let total_consumption = energy(&result_dataframe.total_consumption);
        let building_consumption = energy(&result_dataframe.building_consumption);
        let total_production = energy(&result_dataframe.total_production);
        let pv_production = energy(&result_dataframe.pv_production);
        let windturbine_production = energy(&result_dataframe.windturbine_production);
        let building_production = energy(&result_dataframe.building_production);
        let battery = self.compute_battery_kpis(result_dataframe)?;
        let total_consumption = total_consumption + battery.losses_in_kilowatt_hour;
        let mut entries = vec![
            entry("Total electricity consumption", "kWh", number(total_consumption), kpi_tag),
            entry("Total electricity production", "kWh", number(total_production), kpi_tag),
            entry("PV production", "kWh", number(pv_production), kpi_tag),
            entry("Windturbine production", "kWh", number(windturbine_production), kpi_tag),
            entry(
                "Battery charging energy",
                "kWh",
                number(battery.charging_energy_in_kilowatt_hour),
                KpiTagEnumClass::Battery,
            ),
            entry(
                "Battery discharging energy",
                "kWh",
                number(battery.discharging_energy_in_kilowatt_hour),
                KpiTagEnumClass::Battery,
            ),
            entry("Battery losses", "kWh", number(battery.losses_in_kilowatt_hour), KpiTagEnumClass::Battery),
        ];
        if DistrictNames::is_district(Some(building_objects_in_district)) {
            entries.push(entry("Building production", "kWh", number(building_production), kpi_tag));
            entries.push(entry("Total building electricity consumption", "kWh", number(building_consumption), kpi_tag));
        }
        self.update(entries);
        Ok(ElectricityKpis {
            total_consumption_in_kilowatt_hour: total_consumption,
            total_production_in_kilowatt_hour: total_production,
            pv_production_in_kilowatt_hour: pv_production,
            windturbine_production_in_kilowatt_hour: windturbine_production,
            building_production_in_kilowatt_hour: building_production,
        })
    }

    /// `compute_ratio_between_two_values_and_set_as_kpi`: `denominator / numerator * 100`, or no value at zero.
    pub fn compute_ratio_between_two_values_and_set_as_kpi(
        &mut self,
        denominator_value: f64,
        numerator_value: f64,
        kpi_name: &str,
        _building_objects_in_district: &str,
        kpi_tag: KpiTagEnumClass,
    ) {
        let ratio_in_percent =
            if numerator_value == 0.0 { None } else { Some(denominator_value / numerator_value * PERCENT_IN_A_WHOLE) };
        self.update(vec![entry(kpi_name, "%", optional_number(ratio_in_percent), kpi_tag)]);
    }

    /// `compute_self_consumption_injection_self_sufficiency`: the per-step minimum, injection and the two rates.
    ///
    /// # Errors
    /// Python's `ValueError` when self-sufficiency exceeds 100 % by more than the consumption's rounding.
    pub fn compute_self_consumption_injection_self_sufficiency(
        &mut self,
        result_dataframe: &mut FilteredResults,
        electricity_production_in_kilowatt_hour: f64,
        electricity_consumption_in_kilowatt_hour: f64,
        _building_objects_in_district: &str,
        kpi_tag: KpiTagEnumClass,
    ) -> Result<(), Refusal> {
        let values = if electricity_production_in_kilowatt_hour > 0.0 {
            self.self_consumption_and_injection(
                result_dataframe,
                electricity_production_in_kilowatt_hour,
                electricity_consumption_in_kilowatt_hour,
            )?
        } else {
            let missing = vec![f64::NAN; result_dataframe.total_consumption.len()];
            result_dataframe.self_consumption_in_watt = missing.clone();
            result_dataframe.grid_injection_in_watt = missing;
            let zero = Some(KpiValue::Integer(0));
            SelfConsumptionValues {
                injection: zero.clone(),
                self_consumption: zero.clone(),
                consumption_rate: zero.clone(),
                sufficiency_rate: zero,
            }
        };
        let entries = vec![
            entry("Grid injection of electricity", "kWh", values.injection, kpi_tag),
            entry("Self-consumption of electricity", "kWh", values.self_consumption, kpi_tag),
            entry("Self-consumption rate of electricity", "%", values.consumption_rate, kpi_tag),
            entry("Self-sufficiency rate of electricity", "%", values.sufficiency_rate, kpi_tag),
        ];
        self.update(entries);
        Ok(())
    }

    /// The production branch of `compute_self_consumption_injection_self_sufficiency`, with its four values.
    ///
    /// # Errors
    /// Python's `ValueError` from [`Self::self_sufficiency_within_rounding`].
    fn self_consumption_and_injection(
        &self,
        result_dataframe: &mut FilteredResults,
        electricity_production_in_kilowatt_hour: f64,
        electricity_consumption_in_kilowatt_hour: f64,
    ) -> Result<SelfConsumptionValues, Refusal> {
        let mut self_consumption_in_watt = Vec::new();
        let mut grid_injection_in_watt = Vec::new();
        let rows = result_dataframe
            .total_production
            .iter()
            .zip(&result_dataframe.battery_discharge)
            .zip(result_dataframe.total_consumption.iter().zip(&result_dataframe.battery_charge));
        for ((&production_power, &discharge), (&consumption_power, &charge)) in rows {
            let production_with_battery = production_power + discharge;
            let consumption_with_battery = consumption_power + charge;
            grid_injection_in_watt.push(production_with_battery - consumption_with_battery);
            // NaN fails both of Python's comparisons, so no value lands in the concat for that step.
            self_consumption_in_watt.push(if production_with_battery.is_nan() || consumption_power.is_nan() {
                f64::NAN
            } else {
                py_min(production_with_battery, consumption_power)
            });
        }
        let positive_injection: Vec<f64> =
            grid_injection_in_watt.iter().copied().filter(|value| *value > 0.0).collect();
        let injection = self.compute_total_energy_from_power_timeseries(&positive_injection);
        let self_consumption = self.compute_total_energy_from_power_timeseries(&self_consumption_in_watt);
        let consumption_rate = PERCENT_IN_A_WHOLE * (self_consumption / electricity_production_in_kilowatt_hour);
        let sufficiency_rate = if electricity_consumption_in_kilowatt_hour > 0.0 {
            PERCENT_IN_A_WHOLE * (self_consumption / electricity_consumption_in_kilowatt_hour)
        } else {
            0.0
        };
        let sufficiency_rate = Self::self_sufficiency_within_rounding(
            sufficiency_rate,
            self_consumption,
            electricity_consumption_in_kilowatt_hour,
        )?;
        result_dataframe.self_consumption_in_watt = self_consumption_in_watt;
        result_dataframe.grid_injection_in_watt = grid_injection_in_watt;
        Ok(SelfConsumptionValues {
            injection: number(injection),
            self_consumption: number(self_consumption),
            consumption_rate: number(consumption_rate),
            sufficiency_rate: number(sufficiency_rate),
        })
    }

    /// `self_sufficiency_within_rounding`: at most 100 %, allowing a consumption rounded down by one decimal.
    ///
    /// # Errors
    /// Python's `ValueError` when the self-consumption exceeds the consumption by more than the rounding.
    pub fn self_sufficiency_within_rounding(
        self_sufficiency_rate_in_percent: f64,
        self_consumption_in_kilowatt_hour: f64,
        electricity_consumption_in_kilowatt_hour: f64,
    ) -> Result<f64, Refusal> {
        if self_sufficiency_rate_in_percent <= PERCENT_IN_A_WHOLE {
            return Ok(self_sufficiency_rate_in_percent);
        }
        if self_consumption_in_kilowatt_hour - electricity_consumption_in_kilowatt_hour
            <= CONSUMPTION_ROUNDING_IN_KILOWATT_HOUR
        {
            return Ok(PERCENT_IN_A_WHOLE);
        }
        Err(Refusal::value_error(
            "The self-sufficiency rate should not be over 100 %. Something is wrong here. Please check your code.",
        ))
    }

    /// `compute_battery_kpis`: charged, discharged and lost energy, in kWh.
    ///
    /// # Errors
    /// Python's `ValueError` from `KpiHelperClass.compute_storage_losses_in_kilowatt_hour`.
    pub fn compute_battery_kpis(&self, result_dataframe: &FilteredResults) -> Result<BatteryKpis, Refusal> {
        if result_dataframe.battery_charge.is_empty() {
            return Ok(BatteryKpis::default());
        }
        let charging = self.compute_total_energy_from_power_timeseries(&result_dataframe.battery_charge);
        let discharging = self.compute_total_energy_from_power_timeseries(&result_dataframe.battery_discharge);
        let stored_energy_increase =
            numpy_reductions::nansum(&result_dataframe.battery_stored_energy_increase_in_watt_hour)
                / WATT_HOUR_PER_KILOWATT_HOUR;
        let losses =
            KpiHelperClass::compute_storage_losses_in_kilowatt_hour(charging, discharging, stored_energy_increase)?;
        Ok(BatteryKpis {
            charging_energy_in_kilowatt_hour: charging,
            discharging_energy_in_kilowatt_hour: discharging,
            losses_in_kilowatt_hour: losses,
        })
    }

    /// `get_electricity_to_and_from_grid_from_electricity_meter`: the meter's two grid energies from the collection.
    pub fn get_electricity_to_and_from_grid_from_electricity_meter(
        &self,
        _building_objects_in_district: &str,
    ) -> (Option<f64>, Option<f64>) {
        let mut from_grid = None;
        let mut to_grid = None;
        for (_, kpi_entry) in &self.collection {
            let is_meter = kpi_entry
                .description
                .as_deref()
                .is_some_and(|description| description.contains(ComponentType::ElectricityMeter.value()));
            if !is_meter {
                continue;
            }
            if kpi_entry.name == "Total energy from grid" && kpi_entry.unit == "kWh" {
                from_grid = kpi_number(kpi_entry);
            } else if kpi_entry.name == "Total energy to grid" && kpi_entry.unit == "kWh" {
                to_grid = kpi_number(kpi_entry);
            }
        }
        (from_grid, to_grid)
    }

    /// `compute_relative_electricity_demand`: rounded grid purchase over rounded consumption, in percent.
    ///
    /// # Errors
    /// Python's `ValueError` when the relative demand exceeds 100 %; a zero divisor of a numpy-scalar numerator
    /// follows IEEE and lets a NaN or an infinity through, as Python does.
    pub fn compute_relative_electricity_demand(
        &mut self,
        total_electricity_consumption_in_kilowatt_hour: f64,
        electricity_from_grid_in_kilowatt_hour: Option<f64>,
        _building_objects_in_district: &str,
        kpi_tag: KpiTagEnumClass,
        name: &str,
    ) -> Result<Option<f64>, Refusal> {
        let relative = match electricity_from_grid_in_kilowatt_hour {
            None => None,
            Some(from_grid)
                if py_round(from_grid, ENERGY_DECIMALS) == 0.0
                    && py_round(total_electricity_consumption_in_kilowatt_hour, ENERGY_DECIMALS) == 0.0 =>
            {
                None
            }
            Some(from_grid) => {
                let rounded_from_grid = py_round(from_grid, ENERGY_DECIMALS);
                let rounded_consumption = py_round(total_electricity_consumption_in_kilowatt_hour, ENERGY_DECIMALS);
                let relative = rounded_from_grid / rounded_consumption * PERCENT_IN_A_WHOLE;
                if relative > PERCENT_IN_A_WHOLE {
                    return Err(Refusal::value_error(format!(
                        "The relative elecricity demand should not be over 100 %. Something is wrong here. Please \
                         check your code.Electricity from grid {} kWh, total electricity consumption {} kWh.",
                        py_float_repr(from_grid),
                        py_float_repr(total_electricity_consumption_in_kilowatt_hour)
                    )));
                }
                Some(relative)
            }
        };
        self.update(vec![entry(name, "%", optional_number(relative), kpi_tag)]);
        Ok(relative)
    }

    /// `compute_self_consumption_rate_according_to_solar_htw_berlin`: production minus grid feed-in, in percent.
    ///
    /// # Errors
    /// Python's `ValueError` when the rate exceeds 100 %.
    pub fn compute_self_consumption_rate_according_to_solar_htw_berlin(
        &mut self,
        total_electricity_production_in_kilowatt_hour: f64,
        electricity_to_grid_in_kilowatt_hour: Option<f64>,
        _building_objects_in_district: &str,
        kpi_tag: KpiTagEnumClass,
        name: &str,
    ) -> Result<(), Refusal> {
        let rate = match electricity_to_grid_in_kilowatt_hour {
            Some(to_grid) if total_electricity_production_in_kilowatt_hour != 0.0 => {
                let rate = (total_electricity_production_in_kilowatt_hour - to_grid)
                    / total_electricity_production_in_kilowatt_hour
                    * PERCENT_IN_A_WHOLE;
                if rate > PERCENT_IN_A_WHOLE {
                    return Err(Refusal::value_error(format!(
                        "The self-consumption rate should not be over 100 %. Something is wrong here. Please check \
                         your code.Electricity to grid {} kWh, total electricity production {} kWh.",
                        py_float_repr(to_grid),
                        py_float_repr(total_electricity_production_in_kilowatt_hour)
                    )));
                }
                Some(rate)
            }
            _ => None,
        };
        self.update(vec![entry(name, "%", optional_number(rate), kpi_tag)]);
        Ok(())
    }

    /// `compute_self_sufficiency_according_to_solar_htw_berlin`: 100 % minus the relative grid demand.
    ///
    /// # Errors
    /// Python's `ValueError` when the rate exceeds 100 %.
    pub fn compute_self_sufficiency_according_to_solar_htw_berlin(
        &mut self,
        relative_electricity_demand_in_percent: Option<f64>,
        _building_objects_in_district: &str,
        kpi_tag: KpiTagEnumClass,
        name: &str,
    ) -> Result<(), Refusal> {
        let rate = relative_electricity_demand_in_percent.map(|relative| PERCENT_IN_A_WHOLE - relative);
        if let Some(relative) = relative_electricity_demand_in_percent {
            let rate = PERCENT_IN_A_WHOLE - relative;
            if rate > PERCENT_IN_A_WHOLE {
                return Err(Refusal::value_error(format!(
                    "The self-sufficiency rate should not be over 100 %. Something is wrong here. Please check your \
                     code. The relative electricity demand is {} %. ",
                    py_float_repr(relative)
                )));
            }
        }
        self.update(vec![entry(name, "%", optional_number(rate), kpi_tag)]);
        Ok(())
    }

    /// `get_total_energy_self_sufficiency`: the electricity, gas and other-fuel weighted self-sufficiency, or no
    /// value when the electricity rate is unknown or the building consumes no energy at all.
    ///
    /// The gas rate is `(1 - gas demand / gas consumption) * 100` and zero when there is no gas consumption; the
    /// other fuels' rate is the int zero. The rate is rounded with Python's `round(x, 2)` at the end.
    pub fn get_total_energy_self_sufficiency(
        &self,
        self_sufficency_rate_for_electricity_in_percent: Option<f64>,
        total_electricity_consumption_in_kwh: f64,
        gas_demand_from_grid_in_kwh: f64,
        total_gas_consumption_in_kwh: f64,
        other_fuel_consumption_in_kwh: f64,
    ) -> Option<f64> {
        let self_sufficency_rate_for_electricity_in_percent = self_sufficency_rate_for_electricity_in_percent?;
        let total_energy_consumption_in_kwh =
            total_electricity_consumption_in_kwh + total_gas_consumption_in_kwh + other_fuel_consumption_in_kwh;
        let self_sufficiency_gas_in_percent = if total_gas_consumption_in_kwh != 0.0 {
            (1.0 - gas_demand_from_grid_in_kwh / total_gas_consumption_in_kwh) * PERCENT_IN_A_WHOLE
        } else {
            0.0
        };
        let self_suffciency_other_fuels_in_percent = 0.0;
        let total_self_sufficient_energy_consumption_in_kwh = self_sufficency_rate_for_electricity_in_percent
            * total_electricity_consumption_in_kwh
            + self_sufficiency_gas_in_percent * total_gas_consumption_in_kwh
            + self_suffciency_other_fuels_in_percent * other_fuel_consumption_in_kwh;
        if total_energy_consumption_in_kwh == 0.0 {
            return None;
        }
        let total_energy_self_sufficiency_in_percent =
            total_self_sufficient_energy_consumption_in_kwh / total_energy_consumption_in_kwh;
        Some(py_round(total_energy_self_sufficiency_in_percent, SELF_SUFFICIENCY_DECIMALS))
    }

    /// `_read_cost_table_value`: the value of the building's own total row, or the run's total row where the
    /// per-building row is missing, or the float `0.0` where both are missing.
    ///
    /// `cost_df[column_name]` is read first, as Python's helper does, so a column the table lacks is a `KeyError`
    /// even when neither row exists. A row written more than once is read at its first occurrence.
    ///
    /// # Errors
    /// Python's `KeyError` for a missing column, and `ValueError` for a cell that is no number.
    pub fn _read_cost_table_value(
        cost_df: &CostTable,
        column_name: &str,
        preferred_row_name: &str,
        fallback_row_name: &str,
    ) -> Result<f64, Refusal> {
        let read_row = |row_name: &str| -> Result<Option<f64>, Refusal> {
            match cost_df.read_csv_loc_value(column_name, row_name) {
                Ok(value) => Ok(Some(value)),
                Err(refusal) if is_missing_row(&refusal, row_name) => Ok(None),
                Err(refusal) => Err(refusal),
            }
        };
        if let Some(value) = read_row(preferred_row_name)? {
            return Ok(value);
        }
        // Python's `log.warning(...)` branch: `return 0.0`, a float, not the int of a missing file.
        Ok(read_row(fallback_row_name)?.unwrap_or(0.0))
    }

    /// `read_opex_and_capex_costs_from_results`: the 28 cost and emission entries of one building.
    ///
    /// The tables are the ones `opex_calculation` and `capex_calculation` wrote; `None` stands for a CSV file that
    /// does not exist, whose branch assigns the int `0` to every total. `multiple_buildings` selects the
    /// per-building rows with their global fallbacks; otherwise the three run totals are indexed with `.loc`.
    ///
    /// # Errors
    /// Python's `TypeError` for a meter entry whose value is not a number, `KeyError` for a missing collection key,
    /// cost-table row or column, and `ValueError` for a cell pandas parses as a string.
    pub fn read_opex_and_capex_costs_from_results(
        &mut self,
        building_object: &str,
        multiple_buildings: bool,
        opex_table: Option<&CostTable>,
        capex_table: Option<&CostTable>,
    ) -> Result<(), Refusal> {
        let meters = sum_meter_entries(&self.collection)?;
        let total_energy_self_sufficiency_in_percent = self.get_total_energy_self_sufficiency(
            optional_kpi_number(keyed_entry(&self.collection, HTW_SUFFICIENCY_KEY)?)?,
            required_kpi_number(keyed_entry(&self.collection, ELECTRICITY_CONSUMPTION_KEY)?)?,
            meters.gas_from_grid_in_kwh,
            meters.total_gas_consumption_in_kwh,
            meters.other_fuel_energy_consumption_kwh,
        );
        let maintenance = read_maintenance_totals(opex_table, building_object, multiple_buildings)?;
        let investment = read_investment_totals(capex_table, building_object, multiple_buildings)?;
        let (cost_tag, emissions_tag) = if DistrictNames::is_district(Some(building_object)) {
            (KpiTagEnumClass::CostsDistrictGrid, KpiTagEnumClass::EmissionsDistrictGrid)
        } else {
            (KpiTagEnumClass::Costs, KpiTagEnumClass::Emissions)
        };
        let entries = cost_entries(&CostEntryInputs {
            meters,
            maintenance,
            investment,
            total_energy_self_sufficiency_in_percent,
            cost_tag,
            emissions_tag,
            gas_costs: CostNumber::Float(meters.gas_costs_in_euro),
            electricity_costs: CostNumber::Float(meters.electricity_costs_in_euro),
            other_fuel_costs: CostNumber::Float(meters.other_fuel_costs_in_euro),
            gas_co2: CostNumber::Float(meters.gas_co2_in_kg),
            electricity_co2: CostNumber::Float(meters.electricity_co2_in_kg),
            other_fuel_co2: CostNumber::Float(meters.other_fuel_co2_in_kg),
        })?;
        self.update(entries);
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use hisim_component::loadtypes::LoadTypes;

    use super::*;
    use crate::cost_and_emission_computation::opex_and_capex_cost_calculation::TableCell;

    /// One second per step would make the numbers awkward; one hour makes W times one step one Wh.
    const SECONDS_PER_TIMESTEP: i64 = 3600;

    /// A building's collection when the cost part begins: the two keys it indexes and any meter entries.
    fn cost_collection(
        meters: Vec<(String, KpiEntry)>,
        electricity_rate: Option<f64>,
        consumption: f64,
    ) -> Vec<(String, KpiEntry)> {
        let mut collection = vec![
            (
                HTW_SUFFICIENCY_KEY.to_owned(),
                KpiEntry::derived(
                    HTW_SUFFICIENCY_KEY,
                    "%",
                    optional_number(electricity_rate),
                    KpiTagEnumClass::General,
                ),
            ),
            (
                ELECTRICITY_CONSUMPTION_KEY.to_owned(),
                KpiEntry::derived(ELECTRICITY_CONSUMPTION_KEY, "kWh", number(consumption), KpiTagEnumClass::General),
            ),
        ];
        collection.extend(meters);
        collection
    }

    /// One meter's named entry, under a key qualified with that meter as a component KPI is.
    fn meter(key: &str, name: &str, tag: KpiTagEnumClass, value: f64) -> (String, KpiEntry) {
        (key.to_owned(), KpiEntry::derived(name, "EUR", number(value), tag))
    }

    /// The value of one added entry, with Python's `int` or `float` kind.
    fn added_value(preparation: &KpiPreparation, name: &str) -> Option<KpiValue> {
        preparation
            .added_entries()
            .into_iter()
            .find(|(key, _)| key.as_str() == name)
            .and_then(|(_, entry)| entry.value.clone())
    }

    /// An opex table with one column and its three run total rows.
    fn one_column_table(column: &str, total: f64, without_hp: f64, only_hp: f64) -> CostTable {
        let headline = vec![TableCell::Text("Component".to_owned()), TableCell::Text(column.to_owned())];
        let row = |name: &str, value: f64| vec![TableCell::Text(name.to_owned()), TableCell::Float(value)];
        CostTable {
            headline,
            rows: vec![row(TOTAL_ROW, total), row(WITHOUT_HEATPUMP_ROW, without_hp), row(ONLY_HEATPUMP_ROW, only_hp)],
        }
    }

    /// A capex table's four read columns; the `Total` row starts at 1, the other two at 10 and 100.
    fn capex_table() -> CostTable {
        let columns = [
            "Component",
            INVESTMENT_PERIOD_COLUMN,
            REST_INVESTMENT_PERIOD_COLUMN,
            REST_INVESTMENT_UPFRONT_COLUMN,
            DEVICE_CO2_PERIOD_COLUMN,
        ];
        let headline = columns.iter().map(|text| TableCell::Text((*text).to_owned())).collect();
        let row = |name: &str, offset: f64| {
            let mut cells = vec![TableCell::Text(name.to_owned())];
            for index in 0..4 {
                cells.push(TableCell::Float(offset + f64::from(index)));
            }
            cells
        };
        CostTable {
            headline,
            rows: vec![row(TOTAL_ROW, 1.0), row(WITHOUT_HEATPUMP_ROW, 10.0), row(ONLY_HEATPUMP_ROW, 100.0)],
        }
    }

    /// A result column with its Python-qualified flags and its building label.
    fn output(component_name: &str, field_name: &str, unit: Units, flags: &[&str], building: &str) -> OutputColumn {
        OutputColumn {
            component_name: component_name.into(),
            building_label: building.into(),
            field_name: field_name.into(),
            load_type: LoadTypes::Electricity.name().into(),
            unit: unit.name().into(),
            postprocessing_flags: flags.iter().map(|flag| (*flag).to_string()).collect(),
        }
    }

    /// The flags of a consumption or production column, with its component type.
    fn flow_flags(flow: InandOutputType, component: ComponentType) -> Vec<&'static str> {
        vec![flow.qualified_name(), component.qualified_name()]
    }

    /// A run of one building's consumption and production columns.
    fn results(consumption: &[f64], production: &[f64]) -> Results {
        let outputs = vec![
            output(
                "Consumers",
                "Consumption",
                Units::Watt,
                &flow_flags(InandOutputType::ElectricityConsumptionUncontrolled, ComponentType::HeatPump),
                "BUI1",
            ),
            output(
                "PV",
                "Production",
                Units::Watt,
                &flow_flags(InandOutputType::ElectricityProduction, ComponentType::Pv),
                "BUI1",
            ),
        ];
        Results::new(outputs, vec![consumption.to_vec(), production.to_vec()], SECONDS_PER_TIMESTEP).unwrap()
    }

    /// The number of one added KPI, or `None` for an entry with no number.
    fn added_number(preparation: &KpiPreparation, name: &str) -> Option<f64> {
        preparation
            .added_entries()
            .into_iter()
            .find(|(key, _)| key.as_str() == name)
            .and_then(|(_, entry)| kpi_number(entry))
    }

    /// The energy of one W series over the test's hour steps, from the shared NaN-skipping reduction.
    fn expected_energy(power: &[f64]) -> f64 {
        KpiHelperClass::compute_total_energy_from_power_timeseries(power, SECONDS_PER_TIMESTEP as f64)
    }

    /// Self-consumption is the per-step minimum, so it cannot exceed production or consumption; what production
    /// does not cover is exactly the injection.
    #[test]
    fn self_consumption_is_bounded_by_production_and_consumption() {
        let consumption = [1000.0, 2000.0, 1500.0];
        let production = [500.0, 3000.0, 1500.0];
        let run = results(&consumption, &production);
        let mut preparation = KpiPreparation::new(Vec::new(), SECONDS_PER_TIMESTEP);
        preparation.create_kpi_collection(&run, "BUI1").unwrap();
        let self_consumption_power: Vec<f64> = production
            .iter()
            .zip(consumption.iter())
            .map(|(&produced, &consumed)| py_min(produced, consumed))
            .collect();
        let self_consumption = expected_energy(&self_consumption_power);
        let injection_power: Vec<f64> = production
            .iter()
            .zip(consumption.iter())
            .map(|(&produced, &consumed)| produced - consumed)
            .filter(|value| *value > 0.0)
            .collect();
        assert_eq!(added_number(&preparation, "Self-consumption of electricity"), Some(self_consumption));
        assert_eq!(
            added_number(&preparation, "Grid injection of electricity"),
            Some(expected_energy(&injection_power))
        );
        assert!(self_consumption <= expected_energy(&production));
        assert!(self_consumption <= expected_energy(&consumption));
    }

    /// A building without production injects nothing, and its four self-consumption KPIs are zero.
    #[test]
    fn a_building_without_production_has_no_injection() {
        let consumption = [1000.0, 0.0, 500.0];
        let empty = [0.0; 3];
        let run = results(&consumption, &empty);
        let mut preparation = KpiPreparation::new(Vec::new(), SECONDS_PER_TIMESTEP);
        preparation.create_kpi_collection(&run, "BUI1").unwrap();
        for name in [
            "Grid injection of electricity",
            "Self-consumption of electricity",
            "Self-consumption rate of electricity",
            "Self-sufficiency rate of electricity",
        ] {
            assert_eq!(added_number(&preparation, name), Some(0.0), "{name}");
        }
    }

    /// A ratio of two equal values states 100 %, and a zero denominator states no measurement at all.
    #[test]
    fn a_ratio_of_equal_values_is_one_hundred_percent() {
        let mut preparation = KpiPreparation::new(Vec::new(), SECONDS_PER_TIMESTEP);
        preparation.compute_ratio_between_two_values_and_set_as_kpi(
            2.0,
            2.0,
            "Equal",
            "BUI1",
            KpiTagEnumClass::General,
        );
        assert_eq!(added_number(&preparation, "Equal"), Some(100.0));
        preparation.compute_ratio_between_two_values_and_set_as_kpi(
            2.0,
            0.0,
            "Undefined",
            "BUI1",
            KpiTagEnumClass::General,
        );
        assert_eq!(added_number(&preparation, "Undefined"), None);
    }

    /// A column labelled for another building is not one of this building's frame rows.
    #[test]
    fn a_column_of_another_building_is_not_summed() {
        let own = [1000.0, 2000.0];
        let other = [1e6, 1e6];
        let outputs = vec![
            output(
                "Own",
                "Consumption",
                Units::Watt,
                &flow_flags(InandOutputType::ElectricityConsumptionUncontrolled, ComponentType::HeatPump),
                "BUI1",
            ),
            output(
                "Other",
                "Consumption",
                Units::Watt,
                &flow_flags(InandOutputType::ElectricityConsumptionUncontrolled, ComponentType::HeatPump),
                "BUI2",
            ),
        ];
        let run = Results::new(outputs, vec![own.to_vec(), other.to_vec()], SECONDS_PER_TIMESTEP).unwrap();
        let preparation = KpiPreparation::new(Vec::new(), SECONDS_PER_TIMESTEP);
        let frame = preparation.filter_results_according_to_postprocessing_flags(&run, "BUI1").unwrap();
        assert_eq!(frame.total_consumption, own);
        assert_eq!(
            preparation.compute_total_energy_from_power_timeseries(&frame.total_consumption),
            expected_energy(&own)
        );
    }

    /// A kW column counts at its true size: power in kW times one hour is the same number of kWh.
    #[test]
    fn a_kilowatt_column_is_converted_before_the_row_sum() {
        let kilowatt = [10.0, 0.0];
        let watt = [1000.0, 0.0];
        let outputs = vec![
            output(
                "Transformer",
                "Consumption",
                Units::Kilowatt,
                &flow_flags(InandOutputType::ElectricityConsumptionUncontrolled, ComponentType::HeatPump),
                "BUI1",
            ),
            output(
                "Device",
                "Consumption",
                Units::Watt,
                &flow_flags(InandOutputType::ElectricityConsumptionUncontrolled, ComponentType::HeatPump),
                "BUI1",
            ),
        ];
        let run = Results::new(outputs, vec![kilowatt.to_vec(), watt.to_vec()], SECONDS_PER_TIMESTEP).unwrap();
        let preparation = KpiPreparation::new(Vec::new(), SECONDS_PER_TIMESTEP);
        let frame = preparation.filter_results_according_to_postprocessing_flags(&run, "BUI1").unwrap();
        let in_watt: Vec<f64> = kilowatt.iter().zip(watt).map(|(&kw, w)| kw * 1000.0 + w).collect();
        assert_eq!(frame.total_consumption, in_watt);
        assert_eq!(
            preparation.compute_total_energy_from_power_timeseries(&frame.total_consumption),
            expected_energy(&in_watt)
        );
        let unsupported = output(
            "Device",
            "Consumption",
            Units::Joule,
            &flow_flags(InandOutputType::ElectricityConsumptionUncontrolled, ComponentType::HeatPump),
            "BUI1",
        );
        let run = Results::new(vec![unsupported], vec![watt.to_vec()], SECONDS_PER_TIMESTEP).unwrap();
        let refusal = preparation.filter_results_according_to_postprocessing_flags(&run, "BUI1").unwrap_err();
        assert_eq!(refusal.class_name, "ValueError");
        assert!(refusal.message.contains("has no conversion to W"), "{}", refusal.message);
    }

    /// A battery that reports charging power but no stored-energy increase is refused with Python's class.
    #[test]
    fn a_battery_without_its_stored_energy_output_is_refused() {
        let outputs = vec![output(
            "Battery",
            "ChargeDischarge",
            Units::Watt,
            &[InandOutputType::ChargeDischarge.qualified_name(), ComponentType::Battery.qualified_name()],
            "BUI1",
        )];
        let run = Results::new(outputs, vec![vec![1000.0]], SECONDS_PER_TIMESTEP).unwrap();
        let preparation = KpiPreparation::new(Vec::new(), SECONDS_PER_TIMESTEP);
        let refusal = preparation.filter_results_according_to_postprocessing_flags(&run, "BUI1").unwrap_err();
        assert_eq!(refusal.class_name, "ValueError");
        assert!(refusal.message.contains("Charging power only: ['Battery']"), "{}", refusal.message);
    }

    /// A NaN meter reading divided by a zero consumption stays NaN, and the HTW self-sufficiency inherits it.
    #[test]
    fn a_nan_meter_reading_passes_through_the_htw_rates() {
        let mut from_grid =
            KpiEntry::derived("Total energy from grid", "kWh", number(f64::NAN), KpiTagEnumClass::ElectricityMeter);
        from_grid.description = Some(ComponentType::ElectricityMeter.value().to_string());
        let mut prior =
            KpiPreparation::new(vec![("Total energy from grid (Meter)".to_string(), from_grid)], SECONDS_PER_TIMESTEP);
        let run = results(&[0.0, 0.0], &[0.0, 0.0]);
        prior.create_kpi_collection(&run, "BUI1").unwrap();
        assert!(added_number(&prior, "Relative electricity demand from grid").is_some_and(f64::is_nan));
        assert!(added_number(&prior, "Self-sufficiency rate according to solar htw berlin").is_some_and(f64::is_nan));
        assert_eq!(added_number(&prior, "Self-consumption rate according to solar htw berlin"), None);
    }

    /// Only a self-sufficiency above 100 % by at most the consumption's rounding is clamped to 100 %.
    #[test]
    fn self_sufficiency_allows_only_the_rounding_of_the_consumption() {
        let within = KpiPreparation::self_sufficiency_within_rounding(100.0000008, 10.04, 10.0).unwrap();
        assert_eq!(within, 100.0);
        let refusal = KpiPreparation::self_sufficiency_within_rounding(101.0, 10.06, 10.0).unwrap_err();
        assert_eq!(refusal.class_name, "ValueError");
    }

    /// Two electricity meters of one building contribute to the same total, in the collection's order; the method
    /// adds 28 entries, with the self-sufficiency rate at the position of the update's dict literal.
    #[test]
    fn two_electricity_meters_costs_are_summed() {
        let first = 20.0;
        let second = 30.0;
        let meters = vec![
            meter(
                "A (Meter1)",
                "Opex costs of electricity consumption from grid",
                KpiTagEnumClass::ElectricityMeter,
                first,
            ),
            meter(
                "B (Meter2)",
                "Opex costs of electricity consumption from grid",
                KpiTagEnumClass::ElectricityMeter,
                second,
            ),
        ];
        let mut preparation = KpiPreparation::new(cost_collection(meters, None, 0.0), SECONDS_PER_TIMESTEP);
        preparation.read_opex_and_capex_costs_from_results("BUI1", false, None, None).unwrap();
        assert_eq!(
            added_value(&preparation, "Costs of grid electricity for simulated period"),
            Some(KpiValue::Number(first + second))
        );
        let added = preparation.added_entries();
        assert_eq!(added.len(), 28);
        assert_eq!(added[12].0, "Total energy self-suffiency rate");
        assert_eq!(added[13].0, "Maintenance costs for simulated period");
    }

    /// The total costs are the maintenance, the rest-investment and the three grid-energy costs, in Python's order.
    #[test]
    fn total_costs_is_maintenance_plus_rest_investment_plus_the_three_energy_costs() {
        let maintenance = 4.0;
        let rest_investment = 2.0; // the `Total` row of `capex_table` starts at 1 and this is its second column
        let electricity = 1.0;
        let gas = 2.0;
        let other = 3.0;
        let meters = vec![
            meter(
                "A (ElectricityMeter)",
                "Opex costs of electricity consumption from grid",
                KpiTagEnumClass::ElectricityMeter,
                electricity,
            ),
            meter("B (GasMeter)", "Opex costs of gas consumption from grid", KpiTagEnumClass::GasMeter, gas),
            meter("C (FuelMeter)", "OPEX - Energy costs", KpiTagEnumClass::FuelMeter, other),
        ];
        let opex = one_column_table(MAINTENANCE_COLUMN, maintenance, 0.5, 0.25);
        let capex = capex_table();
        let mut preparation = KpiPreparation::new(cost_collection(meters, None, 0.0), SECONDS_PER_TIMESTEP);
        preparation.read_opex_and_capex_costs_from_results("BUI1", false, Some(&opex), Some(&capex)).unwrap();
        assert_eq!(
            added_value(&preparation, "Total costs for simulated period"),
            Some(KpiValue::Number(maintenance + rest_investment + gas + electricity + other))
        );
        assert_eq!(
            added_value(&preparation, "Energy grid costs for simulated period"),
            Some(KpiValue::Number(gas + electricity + other))
        );
    }

    /// A file that does not exist gives the int `0`; adding two of them keeps an int, adding the meters' float `0.0`
    /// gives a float, as Python's `0 + 0` and `0 + 0 + 0.0` do.
    #[test]
    fn a_missing_table_gives_integer_zeros() {
        let mut preparation = KpiPreparation::new(cost_collection(Vec::new(), Some(50.0), 10.0), SECONDS_PER_TIMESTEP);
        preparation.read_opex_and_capex_costs_from_results("BUI1", false, None, None).unwrap();
        for name in [
            "Maintenance costs for simulated period",
            "Investment costs for equipment per simulated period",
            "Total CO2 emissions only heatpump for simulated period",
            "Total costs only heatpump for simulated period",
        ] {
            assert_eq!(added_value(&preparation, name), Some(KpiValue::Integer(0)), "{name}");
        }
        assert_eq!(added_value(&preparation, "Total costs for simulated period"), Some(KpiValue::Number(0.0)));
    }

    /// The multi-building branch prefers the building's own total row, falls back to the run's row, and answers the
    /// float `0.0` when neither row exists; a single building's `.loc` refuses a missing row as `KeyError`.
    #[test]
    fn a_missing_per_building_row_falls_back_to_total() {
        let total = 7.0;
        let fallback = one_column_table(MAINTENANCE_COLUMN, total, total, total);
        let capex = capex_table();
        let mut preparation = KpiPreparation::new(cost_collection(Vec::new(), None, 0.0), SECONDS_PER_TIMESTEP);
        preparation.read_opex_and_capex_costs_from_results("BUI1", true, Some(&fallback), Some(&capex)).unwrap();
        assert_eq!(added_value(&preparation, "Maintenance costs for simulated period"), Some(KpiValue::Number(total)));
        // The capex table has no `BUI1_Total` row either, so its global `Total` is read.
        assert_eq!(
            added_value(&preparation, "Investment costs for equipment per simulated period"),
            Some(KpiValue::Number(1.0))
        );

        let preferred = one_column_table(MAINTENANCE_COLUMN, 1.0, 1.0, 1.0);
        let mut named = CostTable { headline: preferred.headline.clone(), rows: preferred.rows.clone() };
        named.rows.push(vec![TableCell::Text("BUI1_Total".to_owned()), TableCell::Float(9.0)]);
        let value =
            KpiPreparation::_read_cost_table_value(&named, MAINTENANCE_COLUMN, "BUI1_Total", TOTAL_ROW).unwrap();
        assert_eq!(value, 9.0);

        let no_opex_rows = CostTable { headline: preferred.headline.clone(), rows: Vec::new() };
        let no_capex_rows = CostTable { headline: capex.headline.clone(), rows: Vec::new() };
        let mut empty = KpiPreparation::new(cost_collection(Vec::new(), None, 0.0), SECONDS_PER_TIMESTEP);
        empty.read_opex_and_capex_costs_from_results("BUI1", true, Some(&no_opex_rows), Some(&no_capex_rows)).unwrap();
        assert_eq!(added_value(&empty, "Maintenance costs for simulated period"), Some(KpiValue::Number(0.0)));

        let short = one_column_table(MAINTENANCE_COLUMN, total, total, total);
        let without_rows = CostTable { headline: short.headline.clone(), rows: vec![short.rows[0].clone()] };
        let refusal = KpiPreparation::new(cost_collection(Vec::new(), None, 0.0), SECONDS_PER_TIMESTEP)
            .read_opex_and_capex_costs_from_results("BUI1", false, Some(&without_rows), None)
            .unwrap_err();
        assert_eq!(refusal.class_name, "KeyError");
        assert_eq!(refusal.message, py_str_repr(WITHOUT_HEATPUMP_ROW));
    }

    /// No electricity meter means no self-sufficiency rate; a building that consumes nothing has no rate either.
    #[test]
    fn a_system_without_an_electricity_rate_has_no_total_self_sufficiency() {
        let mut unknown = KpiPreparation::new(cost_collection(Vec::new(), None, 10.0), SECONDS_PER_TIMESTEP);
        unknown.read_opex_and_capex_costs_from_results("BUI1", false, None, None).unwrap();
        assert_eq!(added_value(&unknown, "Total energy self-suffiency rate"), None);
        let mut idle = KpiPreparation::new(cost_collection(Vec::new(), Some(50.0), 0.0), SECONDS_PER_TIMESTEP);
        idle.read_opex_and_capex_costs_from_results("BUI1", false, None, None).unwrap();
        assert_eq!(added_value(&idle, "Total energy self-suffiency rate"), None);

        // 10 kWh of electricity at 50 % and 10 kWh of gas, half of it from the grid, both give 50 %:
        // (50 * 10 + 50 * 10) / (10 + 10) = 50 %.
        let preparation = KpiPreparation::new(Vec::new(), SECONDS_PER_TIMESTEP);
        assert_eq!(preparation.get_total_energy_self_sufficiency(Some(50.0), 10.0, 5.0, 10.0, 0.0), Some(50.0));
    }

    /// The two keys the method indexes are looked up by key, not by an entry's name, and a missing one is KeyError.
    #[test]
    fn a_missing_indexed_key_refuses_with_python_s_key_error() {
        let only_rate = vec![(
            HTW_SUFFICIENCY_KEY.to_owned(),
            KpiEntry::derived(HTW_SUFFICIENCY_KEY, "%", number(50.0), KpiTagEnumClass::General),
        )];
        let mut preparation = KpiPreparation::new(only_rate, SECONDS_PER_TIMESTEP);
        let refusal = preparation.read_opex_and_capex_costs_from_results("BUI1", false, None, None).unwrap_err();
        assert_eq!(refusal.class_name, "KeyError");
        assert_eq!(refusal.message, py_str_repr(ELECTRICITY_CONSUMPTION_KEY));

        let mut preparation = KpiPreparation::new(Vec::new(), SECONDS_PER_TIMESTEP);
        let refusal = preparation.read_opex_and_capex_costs_from_results("BUI1", false, None, None).unwrap_err();
        assert_eq!(refusal.message, py_str_repr(HTW_SUFFICIENCY_KEY));
    }

    /// A district's cost and emission entries carry the district-grid tags, its two general entries `GENERAL`.
    #[test]
    fn a_district_uses_the_district_grid_tags() {
        let mut preparation = KpiPreparation::new(cost_collection(Vec::new(), None, 0.0), SECONDS_PER_TIMESTEP);
        preparation.read_opex_and_capex_costs_from_results("District", false, None, None).unwrap();
        let tag_of =
            |name: &str| preparation.added_entries().into_iter().find(|(key, _)| key.as_str() == name).unwrap().1.tag;
        assert_eq!(tag_of("Costs of grid electricity for simulated period"), Some(KpiTagEnumClass::CostsDistrictGrid));
        assert_eq!(
            tag_of("CO2 footprint of grid electricity for simulated period"),
            Some(KpiTagEnumClass::EmissionsDistrictGrid)
        );
        assert_eq!(tag_of("Total energy self-suffiency rate"), Some(KpiTagEnumClass::General));
    }

    /// One component KPI entry, with the source `Component.component_kpi_entries` stamps and a tag when asked for.
    fn component_entry(name: &str, source_name: &str, tag: Option<KpiTagEnumClass>) -> KpiEntry {
        let mut entry = KpiEntry::derived(name, "kWh", number(1.0), tag.unwrap_or(KpiTagEnumClass::General));
        entry.tag = tag;
        entry.source = Some(KpiSource::for_component(source_name, source_name, Vec::new(), None, None, None));
        entry
    }

    /// A component KPI's key names its source, and keying fills its deprecated source name from that source.
    #[test]
    fn a_component_entry_s_key_names_its_source() {
        let entry = component_entry("Distance driven", "Car1", Some(KpiTagEnumClass::Car));
        let keyed = KpiPreparation::keyed_component_entries(vec![entry]).unwrap();
        assert_eq!(keyed.len(), 1);
        assert_eq!(keyed[0].0, "Distance driven (Car1)");
        assert_eq!(keyed[0].1.name_of_source_component.as_deref(), Some("Car1"));
    }

    /// Two entries of one component with one name would key identically, so the second is refused.
    #[test]
    fn two_entries_with_one_key_are_refused() {
        let entries = vec![
            component_entry("Distance driven", "Car1", Some(KpiTagEnumClass::Car)),
            component_entry("Distance driven", "Car1", Some(KpiTagEnumClass::Car)),
        ];
        let refusal = KpiPreparation::keyed_component_entries(entries).unwrap_err();
        assert_eq!(refusal.class_name, "ValueError");
        assert!(refusal.message.contains("same KPI name twice"), "{}", refusal.message);
    }

    /// An entry without a tag would be filed under the tag `None`, so keying refuses it by name.
    #[test]
    fn an_entry_without_a_tag_is_refused() {
        let refusal = KpiPreparation::keyed_component_entries(vec![component_entry("Distance driven", "Car1", None)])
            .unwrap_err();
        assert_eq!(refusal.class_name, "ValueError");
        assert!(
            refusal.message.contains("'Distance driven' of the component 'Car1' carries no tag"),
            "{}",
            refusal.message
        );
    }

    /// All three other refusals of the keying: no source, a disagreeing deprecated name, and two addresses of one
    /// source name. Each names the part of the entry the caller has to fix.
    #[test]
    fn keying_refuses_every_inconsistent_source() {
        let mut without_source = component_entry("Distance driven", "Car1", Some(KpiTagEnumClass::Car));
        without_source.source = None;
        let refusal = KpiPreparation::keyed_component_entries(vec![without_source]).unwrap_err();
        assert!(refusal.message.contains("carries no source"), "{}", refusal.message);

        let mut disagreeing = component_entry("Distance driven", "Car1", Some(KpiTagEnumClass::Car));
        disagreeing.name_of_source_component = Some("Car2".to_string());
        let refusal = KpiPreparation::keyed_component_entries(vec![disagreeing]).unwrap_err();
        assert!(refusal.message.contains("names two different sources"), "{}", refusal.message);

        let mut second = component_entry("Thermal energy produced", "Car1", Some(KpiTagEnumClass::Car));
        second.source = Some(KpiSource::for_component("Car1", "Car", Vec::new(), None, Some("Another label"), None));
        let refusal = KpiPreparation::keyed_component_entries(vec![
            component_entry("Distance driven", "Car1", Some(KpiTagEnumClass::Car)),
            second,
        ])
        .unwrap_err();
        assert!(refusal.message.contains("different addresses"), "{}", refusal.message);
        assert!(refusal.message.contains("KpiSource("), "{}", refusal.message);
    }

    /// Component entries are collected per building in the list's order; a component of another building and one
    /// without KPIs contribute nothing, and a repeated building label is one building, as Python's dict is.
    #[test]
    fn component_entries_are_collected_by_building_in_the_list_s_order() {
        let components = vec![
            ComponentKpiEntries {
                building_label: "BUI1".to_string(),
                entries: vec![component_entry("Distance driven", "Car1", Some(KpiTagEnumClass::Car))],
            },
            ComponentKpiEntries { building_label: "BUI2".to_string(), entries: Vec::new() },
            ComponentKpiEntries {
                building_label: "Other".to_string(),
                entries: vec![component_entry("Distance driven", "Car3", Some(KpiTagEnumClass::Car))],
            },
            ComponentKpiEntries {
                building_label: "BUI1".to_string(),
                entries: vec![component_entry("Energy used", "Car2", Some(KpiTagEnumClass::Car))],
            },
        ];
        let buildings = vec!["BUI1".to_string(), "BUI2".to_string(), "BUI1".to_string()];
        let collection = KpiPreparation::get_all_component_kpis(&components, &buildings).unwrap();
        assert_eq!(collection.buildings.len(), 2);
        assert_eq!(collection.buildings[0].building, "BUI1");
        assert_eq!(collection.buildings[0].entries[0].0, "Distance driven (Car1)");
        assert_eq!(collection.buildings[0].entries[1].0, "Energy used (Car2)");
        assert!(collection.buildings[1].entries.is_empty());
    }
}
