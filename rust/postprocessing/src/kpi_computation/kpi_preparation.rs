//! `hisim/postprocessing/kpi_computation/kpi_preparation.py`: the general KPIs of one building, up to the cost tables.
//!
//! `KpiGenerator.create_kpi_collection` calls [`KpiPreparation::create_kpi_collection`] for every building. Its
//! general part filters the run's result columns by `postprocessing_flag` and `building_label`, sums the electricity
//! flows, reports the ratios, self-consumption, injection, self-sufficiency and the two HTW Berlin rates, and stops
//! before `read_opex_and_capex_costs_from_results`. The Python object's `kpi_collection_dict_unsorted[building]` is an
//! insertion-ordered map of `KpiEntry.to_dict()`; [`KpiPreparation`] holds that one building's map as a vector and
//! replaces an existing key without moving it, as Python's `dict.update` does.
//!
//! A frame's row sum (`DataFrame.sum(axis=1)`) and a column's sum (`Series.sum()`) are both NaN-skipping numpy
//! reductions, but over different values: the former over one step's selected columns, the latter over one column's
//! steps. Both use `hisim_component::numpy_reductions::nansum` over the values in their order.

use std::collections::BTreeSet;

use hisim_component::loadtypes::{ComponentType, DistrictNames, InandOutputType, Units};
use hisim_component::numbers::{py_float_repr, py_max, py_min, py_round};
use hisim_component::{numpy_reductions, py_str_repr, Refusal, WireEnum};

use crate::{KpiEntry, KpiHelperClass, KpiTagEnumClass, KpiValue, OutputColumn, Results};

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
}

#[cfg(test)]
mod tests {
    use hisim_component::loadtypes::LoadTypes;

    use super::*;

    /// One second per step would make the numbers awkward; one hour makes W times one step one Wh.
    const SECONDS_PER_TIMESTEP: i64 = 3600;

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
}
