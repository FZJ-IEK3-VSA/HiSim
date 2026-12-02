//! `simple_water_storage.py`'s post-processing half (bead 4fhq.37.3): the KPI entries, the operational costs and
//! the capital costs `SimpleHotWaterStorage` reports after a run, and the two `SimpleWaterStorage` functions its KPI
//! method calls.
//!
//! `get_component_kpi_entries` calls `standby_heat_loss_kpi_value_in_kilowatt_hour`, which walks `all_outputs` and
//! keeps this component's two released-heat columns of unit W (`HeatToHeatedZoneInWatt` and `HeatLossInWatt`). It
//! appends the one entry only when both are there; the columns are read with [`ComponentRun::own_outputs`], exactly
//! where Python's dict comprehension over `all_outputs` reads `postprocessing_results.iloc[:, index]`.
//! `standby_heat_loss_in_kilowatt_hour` adds the two series step by step, keeps the positive steps, and calls
//! [`KpiHelperClass::compute_total_energy_from_power_timeseries`] — pandas' `Series.sum()`, the shared crate's
//! `nansum` — before Python's `round(x, 1)`, the shared [`py_round`].
//!
//! `get_cost_opex` reports zero energy costs and `self.calc_maintenance_cost()`, the trait's
//! `T::calc_maintenance_cost(run)` over the component's own capital costs. `get_cost_capex` prices the vessel per
//! litre through [`CapexComputationHelperFunctions`] and writes the result back into the configuration with
//! `overwrite_config_values_with_new_capex_values`, as its Python does. No price, lifetime or tag text lives here:
//! the device cost table, the enums and the helpers all come from the shared crates.

use hisim_component::loadtypes::{ComponentType, LoadTypes, Units};
use hisim_component::numbers::py_round;
use hisim_component::{concrete_f64, Fields, Refusal, SimulationParameters};
use hisim_postprocessing::{
    CapexComputationHelperFunctions, CapexCostDataClass, ComponentKpis, ComponentRun, KpiEntry, KpiHelperClass,
    KpiTagEnumClass, KpiValue, OpexCostDataClass,
};

use crate::ports;
use crate::simple_water_storage::VOLUME_FIELD;

/// `KpiEntry.name` of the buffer's one KPI.
const STANDBY_HEAT_LOSS_KPI: &str = "Standby heat loss of Hot water storage";
/// `KpiEntry.unit` of the buffer's one KPI.
const STANDBY_HEAT_LOSS_UNIT: &str = "kWh";
/// `round(x, n)`'s `n` in `standby_heat_loss_in_kilowatt_hour`.
const STANDBY_HEAT_LOSS_DECIMALS: usize = 1;

/// `SimpleHotWaterStorage.get_component_kpi_entries`: the standby heat loss entry, in Python's order, if the
/// component has both released-heat outputs it reads.
///
/// # Errors
/// None: Python's method only reads the run's own result columns; a missing column reports no entry at all.
pub(crate) fn component_kpi_entries(run: &ComponentRun<'_>) -> Result<Vec<KpiEntry>, Refusal> {
    let Some(heat_loss_in_kilowatt_hour) = standby_heat_loss_kpi_value_in_kilowatt_hour(run) else {
        return Ok(Vec::new());
    };
    Ok(vec![KpiEntry::new(
        STANDBY_HEAT_LOSS_KPI,
        STANDBY_HEAT_LOSS_UNIT,
        Some(KpiValue::Number(heat_loss_in_kilowatt_hour)),
        KpiTagEnumClass::StorageHotWaterSpaceHeating,
        run.component_name(),
    )])
}

/// `SimpleWaterStorage.standby_heat_loss_kpi_value_in_kilowatt_hour`: `None` without both released-heat columns.
///
/// Python's dict comprehension keeps the last column of each of the two field names among this component's outputs
/// of unit W; `len(columns) != 2` reports no value. A foreign component's column of the same name is not read.
#[must_use]
fn standby_heat_loss_kpi_value_in_kilowatt_hour(run: &ComponentRun<'_>) -> Option<f64> {
    let mut heat_to_heated_zone_in_watt: Option<&[f64]> = None;
    let mut heat_loss_in_watt: Option<&[f64]> = None;
    for (output, column) in run.own_outputs() {
        // Python's `output.unit == lt.Units.WATT`: it tests the unit alone, not the load type.
        if output.unit != Units::Watt.name() {
            continue;
        }
        match output.field_name.as_str() {
            ports::HEAT_TO_HEATED_ZONE_IN_WATT => heat_to_heated_zone_in_watt = Some(column),
            ports::HEAT_LOSS_IN_WATT => heat_loss_in_watt = Some(column),
            _ => {}
        }
    }
    let (heat_to_heated_zone_in_watt, heat_loss_in_watt) = heat_to_heated_zone_in_watt.zip(heat_loss_in_watt)?;
    Some(standby_heat_loss_in_kilowatt_hour(
        heat_to_heated_zone_in_watt,
        heat_loss_in_watt,
        run.simulation_parameters().seconds_per_timestep as f64,
    ))
}

/// `SimpleWaterStorage.standby_heat_loss_in_kilowatt_hour`: the energy of the released heat's positive steps, in kWh
/// to one decimal.
///
/// `heat_to_heated_zone_in_watt + heat_loss_in_watt` is pandas' elementwise addition, `.loc[released > 0.0]` keeps
/// the steps in which the buffer lost heat, and `KpiHelperClass`'s `Series.sum()` turns the filtered power series
/// into energy with the run's step length.
#[must_use]
fn standby_heat_loss_in_kilowatt_hour(
    heat_to_heated_zone_in_watt: &[f64],
    heat_loss_in_watt: &[f64],
    seconds_per_timestep: f64,
) -> f64 {
    let released_in_watt: Vec<f64> = heat_to_heated_zone_in_watt
        .iter()
        .zip(heat_loss_in_watt)
        .map(|(&to_heated_zone, &loss)| to_heated_zone + loss)
        .collect();
    let positive_in_watt: Vec<f64> = released_in_watt.into_iter().filter(|&value| value > 0.0).collect();
    py_round(
        KpiHelperClass::compute_total_energy_from_power_timeseries(&positive_in_watt, seconds_per_timestep),
        STANDBY_HEAT_LOSS_DECIMALS,
    )
}

/// `SimpleHotWaterStorage.get_cost_opex`: zero energy costs and zero consumption, the capital costs' maintenance
/// over the simulated period under the space-heating-storage tag.
///
/// # Errors
/// The refusal of the capital costs that `self.calc_maintenance_cost()` reads.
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

/// `SimpleHotWaterStorage.get_cost_capex`: the device costs of a `THERMAL_ENERGY_STORAGE` sized in litres, through
/// the shared capex helper, written back into the configuration as Python's `get_cost_capex` does.
///
/// # Errors
/// Python's `ConfigSizingError` for a volume still awaiting sizing, or the shared capex helper's refusal of the
/// configuration's capex fields or of the device cost table.
pub(crate) fn cost_capex(
    config: &mut Fields,
    parameters: &SimulationParameters,
) -> Result<CapexCostDataClass, Refusal> {
    let size_of_energy_system = concrete_f64(config, VOLUME_FIELD)?;
    let capex_cost_data_class = CapexComputationHelperFunctions::compute_capex_costs_and_emissions(
        parameters,
        ComponentType::ThermalEnergyStorage,
        Units::Liter,
        size_of_energy_system,
        config,
        Some(KpiTagEnumClass::StorageHotWaterSpaceHeating),
    )?;
    CapexComputationHelperFunctions::overwrite_config_values_with_new_capex_values(config, &capex_cost_data_class);
    Ok(capex_cost_data_class)
}

#[cfg(test)]
mod tests {
    use std::cell::RefCell;

    use hisim_postprocessing::{capital_cost_data, OutputColumn, Results};
    use serde_json::{json, Value};

    use super::*;
    use crate::HotWaterStorageTwin;

    /// One run of `timesteps` steps of `seconds` seconds in Germany in 2021.
    fn parameters(timesteps: i64, seconds: i64) -> SimulationParameters {
        serde_json::from_value(json!({
            "start_date": "2021-01-01T00:00:00", "end_date": "2022-01-01T00:00:00",
            "seconds_per_timestep": seconds, "year": 2021, "timesteps": timesteps, "country": "DE",
            "weather_year": null, "part_load_above_seconds": 0.0, "surplus_control": false,
            "multiple_buildings": false
        }))
        .expect("simulation parameters")
    }

    /// A whole year of 900 s steps: the proration's fraction of a year is exactly one.
    fn year_parameters() -> SimulationParameters {
        parameters(365 * 24 * 4, 900)
    }

    /// One result column of a component, with the unit the test names.
    fn output(component: &str, field_name: &str, unit: &str) -> OutputColumn {
        OutputColumn {
            component_name: component.into(),
            building_label: String::new(),
            field_name: field_name.into(),
            load_type: LoadTypes::Heating.name().into(),
            unit: unit.into(),
            postprocessing_flags: Vec::new(),
        }
    }

    /// The results of a run whose columns are `(component, field name, unit, values)` quadruples.
    fn results(columns: &[(&str, &str, &str, Vec<f64>)], seconds: i64) -> Results {
        let outputs = columns.iter().map(|(component, field, unit, _)| output(component, field, unit)).collect();
        let values = columns.iter().map(|(_, _, _, column)| column.clone()).collect();
        Results::new(outputs, values, seconds).expect("one column per output")
    }

    /// The entries of a run with the given columns and step length.
    fn entries_of(columns: &[(&str, &str, &str, Vec<f64>)], seconds: i64) -> Vec<KpiEntry> {
        let results = results(columns, seconds);
        let parameters = parameters(results.timesteps() as i64, seconds);
        let config = RefCell::new(Fields::default());
        let run = ComponentRun::new("Buffer", &config, &parameters, &results);
        component_kpi_entries(&run).expect("the entries")
    }

    /// The number a named entry reports.
    fn value_of(entries: &[KpiEntry], name: &str) -> f64 {
        let found = entries.iter().find(|entry| entry.name == name).unwrap_or_else(|| panic!("no {name} entry"));
        match found.value {
            Some(KpiValue::Number(number)) => number,
            _ => panic!("{name} is not a number"),
        }
    }

    /// A configuration with the vessel's volume and its five capex figures, each `value` as JSON.
    fn config(volume: Value, capex: [Value; 5]) -> Fields {
        let [investment, footprint, lifetime, maintenance, subsidy] = capex;
        serde_json::from_value(json!({
            "volume_heating_water_storage_in_liter": volume,
            "investment_costs_in_euro": investment,
            "device_co2_footprint_in_kg": footprint,
            "lifetime_in_years": lifetime,
            "maintenance_costs_in_euro_per_year": maintenance,
            "subsidy_as_percentage_of_investment_costs": subsidy,
        }))
        .expect("a configuration")
    }

    /// Five absent capex figures, as Python's `None` writes them.
    fn no_capex_figures() -> [Value; 5] {
        std::array::from_fn(|_| Value::Null)
    }

    /// A configuration whose capex figures are all `None`, so the device cost table decides them.
    fn config_without_capex_figures(volume: f64) -> Fields {
        config(json!(volume), no_capex_figures())
    }

    /// A configuration whose own capex figures are round numbers a test can follow by hand.
    fn config_with_capex_figures(volume: f64) -> Fields {
        config(json!(volume), [json!(1000.0), json!(500.0), json!(20.0), json!(10.0), json!(5.0)])
    }

    /// A component that stands for no physical device.
    struct Deviceless;
    impl ComponentKpis for Deviceless {
        const MODELS_NO_DEVICE: bool = true;
    }

    /// An entry exists only when this component itself has both released-heat outputs of unit W; a foreign
    /// component's columns, one missing column or a column of another unit report no entry.
    #[test]
    fn an_entry_exists_only_when_the_buffer_has_both_outputs_it_reads() {
        let watt = Units::Watt.name();
        let day = vec![1000.0; 96];
        let zero = vec![0.0; 96];
        let both = entries_of(
            &[
                ("Buffer", ports::HEAT_TO_HEATED_ZONE_IN_WATT, watt, day.clone()),
                ("Buffer", ports::HEAT_LOSS_IN_WATT, watt, zero.clone()),
            ],
            900,
        );
        assert_eq!(both.len(), 1);
        assert_eq!(both[0].name, STANDBY_HEAT_LOSS_KPI);
        assert_eq!(both[0].unit, STANDBY_HEAT_LOSS_UNIT);
        assert_eq!(both[0].tag, Some(KpiTagEnumClass::StorageHotWaterSpaceHeating));
        assert_eq!(both[0].description.as_deref(), Some("Buffer"));

        let one = entries_of(&[("Buffer", ports::HEAT_TO_HEATED_ZONE_IN_WATT, watt, day.clone())], 900);
        assert!(one.is_empty());
        let foreign = entries_of(
            &[
                ("Other", ports::HEAT_TO_HEATED_ZONE_IN_WATT, watt, day.clone()),
                ("Other", ports::HEAT_LOSS_IN_WATT, watt, zero.clone()),
            ],
            900,
        );
        assert!(foreign.is_empty());
        let another_unit = entries_of(
            &[
                ("Buffer", ports::HEAT_TO_HEATED_ZONE_IN_WATT, Units::WattHour.name(), day.clone()),
                ("Buffer", ports::HEAT_LOSS_IN_WATT, watt, zero.clone()),
            ],
            900,
        );
        assert!(another_unit.is_empty());
        // The dict comprehension keeps the last column of a repeated field name.
        let repeated = entries_of(
            &[
                ("Buffer", ports::HEAT_TO_HEATED_ZONE_IN_WATT, watt, zero.clone()),
                ("Buffer", ports::HEAT_LOSS_IN_WATT, watt, zero.clone()),
                ("Buffer", ports::HEAT_TO_HEATED_ZONE_IN_WATT, watt, day),
            ],
            900,
        );
        assert_eq!(value_of(&repeated, STANDBY_HEAT_LOSS_KPI), 24.0);
    }

    /// A constant power of 1000 W over a day of 900 s steps is 1000 W times 24 h, i.e. 24 kWh, whether it is all on
    /// one output or split between the two; steps in which warmer surroundings heat the tank count nothing.
    #[test]
    fn a_constant_power_over_a_day_is_the_power_times_24_hours() {
        let watt = Units::Watt.name();
        let (power, steps, seconds) = (1000.0, 96, 900);
        let energy = |active_steps: usize| power * active_steps as f64 * seconds as f64 / 3.6e6;
        let on_one_output = entries_of(
            &[
                ("Buffer", ports::HEAT_TO_HEATED_ZONE_IN_WATT, watt, vec![power; steps]),
                ("Buffer", ports::HEAT_LOSS_IN_WATT, watt, vec![0.0; steps]),
            ],
            seconds,
        );
        assert_eq!(value_of(&on_one_output, STANDBY_HEAT_LOSS_KPI), py_round(energy(steps), 1));
        assert_eq!(py_round(energy(steps), 1), 24.0);

        let split = entries_of(
            &[
                ("Buffer", ports::HEAT_TO_HEATED_ZONE_IN_WATT, watt, vec![power / 2.0; steps]),
                ("Buffer", ports::HEAT_LOSS_IN_WATT, watt, vec![power / 2.0; steps]),
            ],
            seconds,
        );
        assert_eq!(value_of(&split, STANDBY_HEAT_LOSS_KPI), py_round(energy(steps), 1));

        let mut signed = vec![power; steps / 2];
        signed.extend(vec![-power; steps / 2]);
        let with_gains = entries_of(
            &[
                ("Buffer", ports::HEAT_TO_HEATED_ZONE_IN_WATT, watt, signed),
                ("Buffer", ports::HEAT_LOSS_IN_WATT, watt, vec![0.0; steps]),
            ],
            seconds,
        );
        assert_eq!(value_of(&with_gains, STANDBY_HEAT_LOSS_KPI), py_round(energy(steps / 2), 1));
    }

    /// The opex is the capex's maintenance over the simulated period, and the capex is written back into the
    /// configuration so a later call reads its own rounded figures. An unresolved volume refuses as Python does.
    #[test]
    fn the_opex_is_the_capex_s_maintenance_and_the_capex_is_written_back() {
        let parameters = year_parameters();
        let mut fields = config_with_capex_figures(500.0);
        let capex = cost_capex(&mut fields, &parameters).expect("the capex");
        assert_eq!(capex.capex_investment_cost_in_euro, 1000.0);
        assert_eq!(capex.maintenance_costs_in_euro_per_year, 10.0);
        assert_eq!(capex.maintenance_cost_per_simulated_period_in_euro, 10.0);
        assert_eq!(capex.kpi_tag, Some(KpiTagEnumClass::StorageHotWaterSpaceHeating));
        assert_eq!(fields.f64("investment_costs_in_euro").expect("written investment"), 1000.0);
        assert_eq!(cost_capex(&mut fields, &parameters).expect("the capex again"), capex);

        let run_config = RefCell::new(fields);
        let results = results(&[("Other", "Any", Units::Any.name(), vec![0.0; 1])], 900);
        let run = ComponentRun::new("Buffer", &run_config, &parameters, &results);
        let opex = cost_opex::<HotWaterStorageTwin>(&run).expect("the opex");
        assert_eq!(opex.opex_maintenance_cost_in_euro, capex.maintenance_cost_per_simulated_period_in_euro);
        assert_eq!(opex.opex_energy_cost_in_euro, 0.0);
        assert_eq!(opex.co2_footprint_in_kg, 0.0);
        assert_eq!(opex.total_consumption_in_kwh, 0.0);
        assert_eq!(opex.loadtype, LoadTypes::Any);
        assert_eq!(opex.kpi_tag, Some(KpiTagEnumClass::StorageHotWaterSpaceHeating));

        let mut unresolved = config(json!("AUTO"), no_capex_figures());
        let refusal = cost_capex(&mut unresolved, &parameters).expect_err("an unresolved volume");
        assert_eq!(refusal.class_name, "ConfigSizingError");
    }

    /// A deviceless component costs nothing, while a buffer whose capex figures are all `None` is priced per litre
    /// from the shared device cost table and has its figures written back into the configuration.
    #[test]
    fn a_deviceless_component_costs_nothing_but_the_buffer_is_priced() {
        let parameters = year_parameters();
        let mut none = Fields::default();
        assert_eq!(
            capital_cost_data::<Deviceless>(&mut none, &parameters).expect("no device, no costs"),
            CapexCostDataClass::get_default_capex_cost_data_class()
        );

        let mut fields = config_without_capex_figures(500.0);
        let capex = capital_cost_data::<HotWaterStorageTwin>(&mut fields, &parameters).expect("the table's capex");
        assert!(capex.capex_investment_cost_in_euro > 0.0);
        assert_eq!(capex.kpi_tag, Some(KpiTagEnumClass::StorageHotWaterSpaceHeating));
        assert_eq!(
            fields.f64("investment_costs_in_euro").expect("written investment"),
            capex.capex_investment_cost_in_euro
        );
    }
}
