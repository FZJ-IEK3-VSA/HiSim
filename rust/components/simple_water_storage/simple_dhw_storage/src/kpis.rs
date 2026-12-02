//! `SimpleDHWStorage`'s post-processing half of `simple_water_storage.py` (bead 4fhq.37.3): the KPI entries, the
//! operational costs and the capital costs the hot-water tank reports after a run.
//!
//! `get_component_kpi_entries` walks `all_outputs` once for the unmet-heat entry of every own
//! `ThermalEnergyUnmetDHWInWattHour` column in `WATT_HOUR`, then appends the standby-loss entry when the tank's two
//! released-heat columns are both there. A column is read with [`ComponentRun::own_outputs`], exactly where Python's
//! loop reads `postprocessing_results.iloc[:, index]`.
//!
//! Both numbers go through the shared crates: [`nansum`] is `Series.sum()` of the unmet column,
//! [`KpiHelperClass::compute_total_energy_from_power_timeseries`] is the `Series.sum()` of the standby loss, and
//! [`py_round`] is each `round(..., 1)`. `WATT_HOURS_PER_KILOWATT_HOUR` is the hydronics crate's unit conversion.
//! `standby_heat_loss_in_kilowatt_hour` and `standby_heat_loss_kpi_value_in_kilowatt_hour` are methods of Python's
//! `SimpleWaterStorage` base class that no shared crate has, so they are ported here under their Python names.

use hisim_component::loadtypes::{ComponentType, LoadTypes, Units};
use hisim_component::numbers::py_round;
use hisim_component::numpy_reductions::nansum;
use hisim_component::{concrete_f64, Fields, Refusal, SimulationParameters};
use hisim_hydronics::engine::WATT_HOURS_PER_KILOWATT_HOUR;
use hisim_postprocessing::{
    CapexComputationHelperFunctions, CapexCostDataClass, ComponentKpis, ComponentRun, KpiEntry, KpiHelperClass,
    KpiTagEnumClass, KpiValue, OpexCostDataClass,
};

use crate::ports::{HEAT_LOSS_IN_WATT, HEAT_TO_HEATED_ZONE_IN_WATT, THERMAL_ENERGY_UNMET_DHW_IN_WATT_HOUR};
use crate::simple_water_storage::VOLUME_FIELD;

/// `KpiEntry.name` of the hot-water heat the tank could not deliver.
const UNMET_DHW_HEAT_DEMAND_KPI: &str = "Unmet DHW heat demand";
/// `KpiEntry.name` of the standby heat loss over the run.
const STANDBY_HEAT_LOSS_KPI: &str = "Standby heat loss of DHW storage";

/// One of the tank's two KPI entries: both are in kWh, under the domestic-hot-water storage tag and describe the
/// component by its runtime name.
fn entry(name: &str, value: f64, component_name: &str) -> KpiEntry {
    KpiEntry::new(
        name,
        Units::Kwh.value(),
        Some(KpiValue::Number(value)),
        KpiTagEnumClass::StorageDomesticHotWater,
        component_name,
    )
}

/// `SimpleWaterStorage.standby_heat_loss_in_kilowatt_hour`: the tank's standby heat loss over the run, in kWh to one
/// decimal, from its two released-heat columns.
///
/// Python adds the two columns step by step (one of them is 0 in every step) and keeps the steps where the tank lost
/// heat: `released_in_watt.loc[released_in_watt > 0.0]`, whose comparison a NaN fails. The energy is the shared
/// `KpiHelperClass` helper's `Series.sum()` of that filtered series, rounded to one decimal.
fn standby_heat_loss_in_kilowatt_hour(
    heat_to_heated_zone_in_watt: &[f64],
    heat_loss_in_watt: &[f64],
    seconds_per_timestep: f64,
) -> f64 {
    let released_in_watt: Vec<f64> = heat_to_heated_zone_in_watt
        .iter()
        .zip(heat_loss_in_watt)
        .map(|(&heat_to_zone, &loss)| heat_to_zone + loss)
        .filter(|&released| released > 0.0)
        .collect();
    py_round(KpiHelperClass::compute_total_energy_from_power_timeseries(&released_in_watt, seconds_per_timestep), 1)
}

/// `SimpleWaterStorage.standby_heat_loss_kpi_value_in_kilowatt_hour`: the standby loss of the tank's two released-heat
/// columns, or `None` when it does not have both.
///
/// Python collects a dict of `{field_name: index}` over the own outputs of the two names in `WATT`; a duplicate name
/// keeps the last column, and both names must be there. Here the last own column of each name is kept the same way;
/// `own_outputs` gives the columns themselves instead of their indices.
fn standby_heat_loss_kpi_value_in_kilowatt_hour(run: &ComponentRun<'_>) -> Option<f64> {
    let mut heat_to_heated_zone_in_watt = None;
    let mut heat_loss_in_watt = None;
    for (output, column) in run.own_outputs() {
        if output.unit != Units::Watt.name() {
            continue;
        }
        if output.field_name == HEAT_TO_HEATED_ZONE_IN_WATT {
            heat_to_heated_zone_in_watt = Some(column);
        } else if output.field_name == HEAT_LOSS_IN_WATT {
            heat_loss_in_watt = Some(column);
        }
    }
    let (heat_to_heated_zone_in_watt, heat_loss_in_watt) = heat_to_heated_zone_in_watt.zip(heat_loss_in_watt)?;
    Some(standby_heat_loss_in_kilowatt_hour(
        heat_to_heated_zone_in_watt,
        heat_loss_in_watt,
        run.simulation_parameters().seconds_per_timestep as f64,
    ))
}

/// `SimpleDHWStorage.get_component_kpi_entries`: one unmet-heat entry per own unmet-energy column in `all_outputs`
/// order, then the standby-loss entry when the two released-heat columns are there.
///
/// Python's `Series.sum()` skips NaN; its `float(...)` is a no-op on a numpy float, and the division by
/// `hydronics.UnitConversion.WATT_HOURS_PER_KILOWATT_HOUR` turns Wh into kWh before `round(..., 1)`.
///
/// # Errors
/// None of Python's reads in this method refuses for a run's own columns; the result is kept for the trait's shape.
pub(crate) fn component_kpi_entries(run: &ComponentRun<'_>) -> Result<Vec<KpiEntry>, Refusal> {
    let component_name = run.component_name();
    let mut entries = Vec::new();
    for (output, column) in run.own_outputs() {
        if output.field_name == THERMAL_ENERGY_UNMET_DHW_IN_WATT_HOUR && output.unit == Units::WattHour.name() {
            let unmet_in_kilowatt_hour = py_round(nansum(column) / WATT_HOURS_PER_KILOWATT_HOUR, 1);
            entries.push(entry(UNMET_DHW_HEAT_DEMAND_KPI, unmet_in_kilowatt_hour, component_name));
        }
    }
    if let Some(heat_loss_in_kilowatt_hour) = standby_heat_loss_kpi_value_in_kilowatt_hour(run) {
        entries.push(entry(STANDBY_HEAT_LOSS_KPI, heat_loss_in_kilowatt_hour, component_name));
    }
    Ok(entries)
}

/// `SimpleDHWStorage.get_cost_opex`: no energy cost, footprint or consumption of its own; maintenance from its CAPEX,
/// under the space-heating/hot-water storage tag. `self.calc_maintenance_cost()` is the trait's
/// `T::calc_maintenance_cost(run)`, which reads the capital costs.
///
/// # Errors
/// The refusal of the capital costs, with Python's exception class.
pub(crate) fn cost_opex<T: ComponentKpis>(run: &ComponentRun<'_>) -> Result<OpexCostDataClass, Refusal> {
    Ok(OpexCostDataClass {
        opex_energy_cost_in_euro: 0.0,
        opex_maintenance_cost_in_euro: T::calc_maintenance_cost(run)?,
        co2_footprint_in_kg: 0.0,
        total_consumption_in_kwh: 0.0,
        loadtype: LoadTypes::Any,
        consumption_for_space_heating_in_kwh: 0.0,
        consumption_for_domestic_hot_water_in_kwh: 0.0,
        kpi_tag: Some(KpiTagEnumClass::StorageHotWaterSpaceHeating),
    })
}

/// `SimpleDHWStorage.get_cost_capex`: the cylinder priced per litre as a `THERMAL_ENERGY_STORAGE`, under the
/// domestic-hot-water storage tag, through the shared CAPEX helper.
///
/// Python's `SimpleDHWStorage.get_cost_capex` returns that helper's result directly: unlike the sibling
/// `SimpleHotWaterStorage` class, it does not call `overwrite_config_values_with_new_capex_values`, so the
/// configuration is read and never rewritten.
///
/// # Errors
/// The `ValueError` or `KeyError` refusal of the shared CAPEX helper, or of an unreadable volume field.
pub(crate) fn cost_capex(
    config: &mut Fields,
    parameters: &SimulationParameters,
) -> Result<CapexCostDataClass, Refusal> {
    let size_of_energy_system = concrete_f64(config, VOLUME_FIELD)?;
    CapexComputationHelperFunctions::compute_capex_costs_and_emissions(
        parameters,
        ComponentType::ThermalEnergyStorage,
        Units::Liter,
        size_of_energy_system,
        &*config,
        Some(KpiTagEnumClass::StorageDomesticHotWater),
    )
}

#[cfg(test)]
mod tests {
    use std::cell::RefCell;

    use hisim_postprocessing::{OutputColumn, Results};
    use serde_json::json;

    use super::*;
    use crate::DhwStorageTwin;

    /// The runtime name the example hand-over's configuration gives the tank.
    const COMPONENT_NAME: &str = "DHWStorage";

    /// A run of `timesteps` steps of `seconds` seconds in Germany in 2021.
    fn parameters(timesteps: i64, seconds: i64) -> SimulationParameters {
        serde_json::from_value(json!({
            "start_date": "2021-01-04T00:00:00", "end_date": "2021-01-11T00:00:00",
            "seconds_per_timestep": seconds, "year": 2021, "timesteps": timesteps, "country": "DE",
            "weather_year": null, "part_load_above_seconds": 600.0, "surplus_control": true,
            "multiple_buildings": false
        }))
        .expect("simulation parameters")
    }

    /// One output column, of this tank or of another component, with the unit its KPI checks.
    fn column(component: &str, field_name: &str, unit: Units, values: Vec<f64>) -> (OutputColumn, Vec<f64>) {
        (
            OutputColumn {
                component_name: component.into(),
                building_label: String::new(),
                field_name: field_name.into(),
                load_type: LoadTypes::Any.name().into(),
                unit: unit.name().into(),
                postprocessing_flags: Vec::new(),
            },
            values,
        )
    }

    /// The results of a run whose outputs are the given columns, in `all_outputs`' order.
    fn results(columns: &[(OutputColumn, Vec<f64>)], seconds: i64) -> Results {
        let (outputs, values): (Vec<_>, Vec<_>) = columns.iter().cloned().unzip();
        Results::new(outputs, values, seconds).expect("one column per output")
    }

    /// The entries of a run with the given columns and step length.
    fn entries_of(columns: &[(OutputColumn, Vec<f64>)], seconds: i64) -> Result<Vec<KpiEntry>, Refusal> {
        let results = results(columns, seconds);
        let parameters = parameters(results.timesteps() as i64, seconds);
        let config = RefCell::new(Fields::default());
        let run = ComponentRun::new(COMPONENT_NAME, &config, &parameters, &results);
        component_kpi_entries(&run)
    }

    /// A realized configuration of a tank of `volume` litres, its five capex fields unset.
    fn config_with_volume(volume: f64) -> Fields {
        serde_json::from_value(json!({
            "volume_heating_water_storage_in_liter": volume,
            "investment_costs_in_euro": null, "device_co2_footprint_in_kg": null,
            "lifetime_in_years": null, "maintenance_costs_in_euro_per_year": null,
            "subsidy_as_percentage_of_investment_costs": null
        }))
        .expect("a configuration")
    }

    /// An entry exists only when this tank has the output it reads: an own unmet-energy column in Wh, and both own
    /// released-heat columns in W. A foreign column, a wrong unit or one missing column gives none. The two entries
    /// come in Python's order and carry the tag, unit, value and description Python writes.
    #[test]
    fn an_entry_exists_only_when_the_tank_has_the_output_it_reads() {
        let day = vec![1000.0; 96];
        let unmet = column(COMPONENT_NAME, THERMAL_ENERGY_UNMET_DHW_IN_WATT_HOUR, Units::WattHour, day.clone());
        let zone = column(COMPONENT_NAME, HEAT_TO_HEATED_ZONE_IN_WATT, Units::Watt, day.clone());
        let loss = column(COMPONENT_NAME, HEAT_LOSS_IN_WATT, Units::Watt, vec![0.0; 96]);
        let entries = entries_of(&[unmet.clone(), zone.clone(), loss.clone()], 900).expect("the two entries");
        assert_eq!(entries.len(), 2);
        // 96 steps of 1000 Wh are 96000 Wh, that is 96 kWh after the Wh-to-kWh division.
        assert_eq!(entries[0].name, UNMET_DHW_HEAT_DEMAND_KPI);
        assert_eq!(entries[0].value, Some(KpiValue::Number(96.0)));
        assert_eq!(entries[1].name, STANDBY_HEAT_LOSS_KPI);
        for entry in &entries {
            assert_eq!(entry.unit, Units::Kwh.value());
            assert_eq!(entry.tag, Some(KpiTagEnumClass::StorageDomesticHotWater));
            assert_eq!(entry.description.as_deref(), Some(COMPONENT_NAME));
        }

        // One unmet column alone gives one entry; one released-heat column alone gives no standby entry.
        let only_unmet = entries_of(std::slice::from_ref(&unmet), 900).expect("the unmet entry");
        assert_eq!(only_unmet.len(), 1);
        assert_eq!(only_unmet[0].name, UNMET_DHW_HEAT_DEMAND_KPI);
        let only_zone = entries_of(std::slice::from_ref(&zone), 900).expect("no standby entry");
        assert!(only_zone.is_empty());

        // Neither a column of another component nor one whose unit is not the declared one is read.
        let foreign = column("Other", THERMAL_ENERGY_UNMET_DHW_IN_WATT_HOUR, Units::WattHour, day.clone());
        let wrong_unit = column(COMPONENT_NAME, THERMAL_ENERGY_UNMET_DHW_IN_WATT_HOUR, Units::Watt, day.clone());
        let wrong_loss_unit = column(COMPONENT_NAME, HEAT_LOSS_IN_WATT, Units::WattHour, vec![0.0; 96]);
        let none = entries_of(&[foreign, wrong_unit, zone, wrong_loss_unit], 900).expect("no entry");
        assert!(none.is_empty());
    }

    /// A constant released power over one day of 900 s steps is that power times 24 h: 2000 W are 48 kWh, whether
    /// the tank stands in the heated zone or elsewhere. A step whose surroundings warmed the tank counts nothing, a
    /// missing value is filtered out by the positive comparison, and the unmet column's `Series.sum()` skips NaN.
    #[test]
    fn a_constant_power_over_a_day_is_the_power_times_24_hours() {
        let day = vec![2000.0; 96];
        let zeros = vec![0.0; 96];
        let hours_per_day = 96.0 * 900.0 / 3600.0;
        let expected = 2000.0 * hours_per_day / WATT_HOURS_PER_KILOWATT_HOUR;
        assert_eq!(standby_heat_loss_in_kilowatt_hour(&day, &zeros, 900.0), expected);
        assert_eq!(standby_heat_loss_in_kilowatt_hour(&zeros, &day, 900.0), expected);
        assert_eq!(standby_heat_loss_in_kilowatt_hour(&zeros, &zeros, 900.0), 0.0);

        // Warmer surroundings heat the tank: those steps are not losses.
        let gain = vec![-1000.0; 96];
        assert_eq!(standby_heat_loss_in_kilowatt_hour(&gain, &zeros, 900.0), 0.0);
        let mut half_day = day.clone();
        for value in half_day.iter_mut().take(48) {
            *value = -1000.0;
        }
        assert_eq!(standby_heat_loss_in_kilowatt_hour(&half_day, &zeros, 900.0), expected / 2.0);

        // A NaN fails `> 0.0`, so the filter leaves it out instead of a NaN reaching the energy.
        let gap = vec![f64::NAN; 96];
        assert_eq!(standby_heat_loss_in_kilowatt_hour(&gap, &zeros, 900.0), 0.0);

        // The unmet-heat column uses `Series.sum()`, which skips a NaN as zero.
        let mut unmet_with_gap = vec![1000.0; 96];
        unmet_with_gap[0] = f64::NAN;
        let entries = entries_of(
            &[column(COMPONENT_NAME, THERMAL_ENERGY_UNMET_DHW_IN_WATT_HOUR, Units::WattHour, unmet_with_gap)],
            900,
        )
        .expect("the unmet entry");
        assert_eq!(entries[0].value, Some(KpiValue::Number(95.0)));
    }

    /// A tank of zero litres costs nothing to buy or maintain; a tank twice the size costs twice as much to buy, and
    /// the opex reports exactly the capex's maintenance for the simulated period under its own tag. The component
    /// models a device, so these are the helper's zeros, not the deviceless defaults.
    #[test]
    fn a_zero_litre_tank_costs_nothing_and_a_priced_one_follows_its_volume() {
        const { assert!(!<DhwStorageTwin as ComponentKpis>::MODELS_NO_DEVICE) };
        let week = parameters(672, 900);
        let capex_of_zero = cost_capex(&mut config_with_volume(0.0), &week).expect("the zero capex");
        assert_eq!(capex_of_zero.capex_investment_cost_in_euro, 0.0);
        assert_eq!(capex_of_zero.device_co2_footprint_in_kg, 0.0);
        assert_eq!(capex_of_zero.maintenance_costs_in_euro_per_year, 0.0);
        assert_eq!(capex_of_zero.maintenance_cost_per_simulated_period_in_euro, 0.0);
        assert_eq!(capex_of_zero.kpi_tag, Some(KpiTagEnumClass::StorageDomesticHotWater));

        let results = results(&[], 900);
        let config = RefCell::new(config_with_volume(0.0));
        let run = ComponentRun::new(COMPONENT_NAME, &config, &week, &results);
        let free_opex = cost_opex::<DhwStorageTwin>(&run).expect("the zero opex");
        assert_eq!(free_opex.opex_maintenance_cost_in_euro, 0.0);
        assert_eq!(free_opex.opex_energy_cost_in_euro, 0.0);
        assert_eq!(free_opex.co2_footprint_in_kg, 0.0);
        assert_eq!(free_opex.total_consumption_in_kwh, 0.0);
        assert_eq!(free_opex.consumption_for_space_heating_in_kwh, 0.0);
        assert_eq!(free_opex.consumption_for_domestic_hot_water_in_kwh, 0.0);
        assert_eq!(free_opex.loadtype, LoadTypes::Any);
        assert_eq!(free_opex.kpi_tag, Some(KpiTagEnumClass::StorageHotWaterSpaceHeating));

        let one = cost_capex(&mut config_with_volume(100.0), &week).expect("the 100 l capex");
        let two = cost_capex(&mut config_with_volume(200.0), &week).expect("the 200 l capex");
        assert_eq!(two.capex_investment_cost_in_euro, 2.0 * one.capex_investment_cost_in_euro);
        assert_eq!(two.device_co2_footprint_in_kg, 2.0 * one.device_co2_footprint_in_kg);
        let config = RefCell::new(config_with_volume(200.0));
        let run = ComponentRun::new(COMPONENT_NAME, &config, &week, &results);
        let opex = cost_opex::<DhwStorageTwin>(&run).expect("the 200 l opex");
        assert_eq!(opex.opex_maintenance_cost_in_euro, two.maintenance_cost_per_simulated_period_in_euro);
    }

    /// Capex fields that are neither all unset nor all numbers refuse with Python's `ValueError`, through capex and
    /// through the opex's maintenance alike; an unresolved volume is not silently priced as a default size.
    #[test]
    fn capex_fields_of_the_wrong_type_refuse_with_pythons_class() {
        let week = parameters(672, 900);
        let mut mixed = config_with_volume(250.0);
        mixed.set("investment_costs_in_euro", json!(1000.0));
        let refusal = cost_capex(&mut mixed.clone(), &week).expect_err("mixed capex fields");
        assert_eq!(refusal.class_name, "ValueError");

        let results = results(&[], 900);
        let config = RefCell::new(mixed);
        let run = ComponentRun::new(COMPONENT_NAME, &config, &week, &results);
        assert_eq!(cost_opex::<DhwStorageTwin>(&run).expect_err("the opex refuses").class_name, "ValueError");

        let mut unresolved = config_with_volume(250.0);
        unresolved.set(VOLUME_FIELD, json!(hisim_component::component::AUTO_WIRE_SPELLING));
        let refusal = cost_capex(&mut unresolved, &week).expect_err("an unresolved volume");
        assert_eq!(refusal.class_name, "ConfigSizingError");
        assert!(refusal.message.contains("AUTO"), "{refusal}");
    }
}
