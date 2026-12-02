//! `heat_distribution_system.py`'s post-processing half (bead 4fhq.37.3): `HeatDistribution`'s KPI entries,
//! operational costs and capital costs after a run.
//!
//! `get_component_kpi_entries` walks `all_outputs` in order, keeping this component's columns through
//! [`ComponentRun::own_outputs`]. Its one energy entry is appended inside the loop, only for a `ThermalPowerDelivered`
//! output of `LoadTypes::HEATING` in `Units::WATT`, from the positive steps of that column:
//! [`KpiHelperClass::compute_total_energy_from_power_timeseries`] is pandas' `Series.sum()` (`nansum` in the shared
//! crate), not a builtin `sum`. The loop also keeps the flow and the return temperature columns; after it, Python
//! subtracts the two pandas series and calls [`KpiHelperClass::compute_mean_max_min_values`] on the difference, the
//! flow and the return, in that order. That helper is numpy's `ndarray.mean()`, `.max()` and `.min()`
//! (`numpy_reductions::mean`, `max` and `min`, which propagate NaN), not pandas' NaN-skipping `.mean()`/`.max()`/
//! `.min()`. Nine temperature entries follow, in Python's order of mean/max/min triples.
//!
//! `get_cost_opex` reports no energy costs or consumption and `self.calc_maintenance_cost()`, the trait's
//! `T::calc_maintenance_cost(run)` over the component's own capital costs. `get_cost_capex` picks the emitter's
//! `ComponentType`, prices the conditioned floor area in square metres through
//! [`CapexComputationHelperFunctions`] and writes the result back into the configuration with
//! `overwrite_config_values_with_new_capex_values`, exactly where Python's static method does. No price, lifetime or
//! tag text lives here: the device cost table, the enums and the helpers all come from the shared crates.
//!
//! The shared crates hold no pandas `Series` arithmetic: `temperature_difference_series_in_celsius` ports the one
//! subtraction the Python method writes, with pandas' index alignment, in its own named function.

use hisim_component::loadtypes::{ComponentType, LoadTypes, Units};
use hisim_component::{concrete_f64, Fields, Refusal, SimulationParameters};
use hisim_postprocessing::{
    CapexComputationHelperFunctions, CapexCostDataClass, ComponentKpis, ComponentRun, KpiEntry, KpiHelperClass,
    KpiTagEnumClass, KpiValue, OpexCostDataClass,
};

use crate::heating_curve::HeatDistributionSystemType;
use crate::ports;

/// `KpiEntry.name` of the one energy KPI, appended inside the loop over `all_outputs`.
const THERMAL_OUTPUT_ENERGY_KPI: &str = "Thermal output energy of heat distribution system";
/// `KpiEntry.unit` of the energy KPI.
const ENERGY_UNIT: &str = "kWh";
/// `KpiEntry.unit` of the nine temperature KPIs.
const TEMPERATURE_UNIT: &str = "°C";
/// `KpiEntry.name` of the nine temperature KPIs, in the order Python appends them after the loop.
const TEMPERATURE_KPIS: [&str; 9] = [
    "Mean flow temperature of heat distribution system",
    "Mean return temperature of heat distribution system",
    "Mean temperature difference of heat distribution system",
    "Max flow temperature of heat distribution system",
    "Max return temperature of heat distribution system",
    "Max temperature difference of heat distribution system",
    "Min flow temperature of heat distribution system",
    "Min return temperature of heat distribution system",
    "Min temperature difference of heat distribution system",
];

/// `HeatDistribution.get_component_kpi_entries`: the energy entry of the positive delivered power, then the mean,
/// maximum and minimum of the flow, the return and their difference, in Python's order.
///
/// A `ThermalPowerDelivered` column of another load type or unit, or of another component, reports no energy entry.
/// A missing temperature column leaves Python's `pd.Series([])` in place: numpy's maximum of an empty series refuses,
/// so the whole method refuses instead of reporting a default temperature.
///
/// # Errors
/// Python's `ValueError` of `np.max` for a missing temperature series.
pub(crate) fn component_kpi_entries(run: &ComponentRun<'_>) -> Result<Vec<KpiEntry>, Refusal> {
    let seconds_per_timestep = run.simulation_parameters().seconds_per_timestep as f64;
    let mut entries = Vec::with_capacity(TEMPERATURE_KPIS.len() + 1);
    // Python initializes both series with `pd.Series([])` and overwrites the last column of each field name.
    let mut flow_temperature_list_in_celsius: &[f64] = &[];
    let mut return_temperature_list_in_celsius: &[f64] = &[];
    for (output, column) in run.own_outputs() {
        if output.field_name == ports::THERMAL_POWER_DELIVERED && output.is(LoadTypes::Heating, Units::Watt) {
            // `.loc[postprocessing_results.iloc[:, index] > 0.0]`: NaN fails the comparison, as in pandas.
            let positive_power_values_in_watt: Vec<f64> = column.iter().copied().filter(|value| *value > 0.0).collect();
            let thermal_output_energy_in_kilowatt_hour = KpiHelperClass::compute_total_energy_from_power_timeseries(
                &positive_power_values_in_watt,
                seconds_per_timestep,
            );
            entries.push(KpiEntry::new(
                THERMAL_OUTPUT_ENERGY_KPI,
                ENERGY_UNIT,
                Some(KpiValue::Number(thermal_output_energy_in_kilowatt_hour)),
                KpiTagEnumClass::HeatDistributionSystem,
                run.component_name(),
            ));
        } else if output.field_name == ports::WATER_TEMPERATURE_INLET {
            flow_temperature_list_in_celsius = column;
        } else if output.field_name == ports::WATER_TEMPERATURE_OUTPUT {
            return_temperature_list_in_celsius = column;
        }
    }

    let temperature_diff_flow_and_return_in_celsius =
        temperature_difference_series_in_celsius(flow_temperature_list_in_celsius, return_temperature_list_in_celsius);
    // Python computes the difference first, then the flow and then the return, each with np.mean/np.max/np.min.
    let (mean_difference, max_difference, min_difference) =
        KpiHelperClass::compute_mean_max_min_values(&temperature_diff_flow_and_return_in_celsius)?;
    let (mean_flow, max_flow, min_flow) =
        KpiHelperClass::compute_mean_max_min_values(flow_temperature_list_in_celsius)?;
    let (mean_return, max_return, min_return) =
        KpiHelperClass::compute_mean_max_min_values(return_temperature_list_in_celsius)?;
    for (name, value) in TEMPERATURE_KPIS.into_iter().zip([
        mean_flow,
        mean_return,
        mean_difference,
        max_flow,
        max_return,
        max_difference,
        min_flow,
        min_return,
        min_difference,
    ]) {
        entries.push(temperature_entry(name, value, run.component_name()));
    }
    Ok(entries)
}

/// `flow_temperature_list_in_celsius - return_temperature_list_in_celsius`: pandas' `Series.__sub__`, which aligns
/// the two series by their index and writes NaN where either side has no value. This is the one piece of pandas
/// arithmetic the Python method writes that no shared crate holds; every column of a run's results has the same
/// length, so a missing series (Python's initial `pd.Series([])`) is the only case whose index does not align.
#[must_use]
fn temperature_difference_series_in_celsius(flow: &[f64], return_temperature: &[f64]) -> Vec<f64> {
    (0..flow.len().max(return_temperature.len()))
        .map(|index| match (flow.get(index), return_temperature.get(index)) {
            (Some(&flow_value), Some(&return_value)) => flow_value - return_value,
            _ => f64::NAN,
        })
        .collect()
}

/// One temperature KPI: `°C`, the heat-distribution tag and the component's runtime name as its description.
fn temperature_entry(name: &str, value: f64, component_name: &str) -> KpiEntry {
    KpiEntry::new(
        name,
        TEMPERATURE_UNIT,
        Some(KpiValue::Number(value)),
        KpiTagEnumClass::HeatDistributionSystem,
        component_name,
    )
}

/// `HeatDistribution.get_cost_opex`: zero energy costs and zero consumption, the capital costs' maintenance over the
/// simulated period under `HEAT_DISTRIBUTION_SYSTEM`.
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
        kpi_tag: Some(KpiTagEnumClass::HeatDistributionSystem),
    })
}

/// `HeatDistribution.get_cost_capex`: the emitter's device costs per square metre of conditioned floor area,
/// through the shared capex helper, written back into the configuration as Python's `get_cost_capex` does.
///
/// Python's three `if`s compare `config.heating_system` with the three members of `HeatDistributionSystemType` and
/// refuse a fourth spelling; the shared [`Fields::wire_enum`] reads the wire spelling with the same `ValueError`.
///
/// # Errors
/// Python's `ConfigSizingError` for an unresolved floor area, `ValueError` for an unknown emitter, and the shared
/// capex helper's refusal of the configuration's capex fields or of the device cost table.
pub(crate) fn cost_capex(
    config: &mut Fields,
    parameters: &SimulationParameters,
) -> Result<CapexCostDataClass, Refusal> {
    let component_type = match config.wire_enum::<HeatDistributionSystemType>("heating_system")? {
        HeatDistributionSystemType::Floorheating => ComponentType::HeatDistributionSystemFloorheating,
        HeatDistributionSystemType::Radiator => ComponentType::HeatDistributionSystemRadiator,
        HeatDistributionSystemType::LowTemperatureRadiator => {
            ComponentType::HeatDistributionSystemLowTemperatureRadiator
        }
    };
    let size_of_energy_system = concrete_f64(config, "absolute_conditioned_floor_area_in_m2")?;
    let capex_cost_data_class = CapexComputationHelperFunctions::compute_capex_costs_and_emissions(
        parameters,
        component_type,
        Units::SquareMeter,
        size_of_energy_system,
        config,
        Some(KpiTagEnumClass::HeatDistributionSystem),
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
    use crate::HeatDistributionTwin;

    /// `3.6e6` W s per kWh, the divisor `KpiHelperClass.compute_total_energy_from_power_timeseries` states.
    const WATT_SECONDS_PER_KILOWATT_HOUR: f64 = 3.6e6;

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

    /// One result column of a component, with the load type and unit the test names.
    fn output(component: &str, field: &str, load_type: LoadTypes, unit: Units) -> OutputColumn {
        OutputColumn {
            component_name: component.into(),
            building_label: String::new(),
            field_name: field.into(),
            load_type: load_type.name().into(),
            unit: unit.name().into(),
            postprocessing_flags: Vec::new(),
        }
    }

    /// One column of the results as `(component, field name, load type, unit, values)`.
    type Column<'a> = (&'a str, &'a str, LoadTypes, Units, Vec<f64>);

    /// The entries of a run of 900 s steps with the given columns, under the component's runtime name.
    fn entries_of(columns: &[Column<'_>]) -> Result<Vec<KpiEntry>, Refusal> {
        let outputs = columns
            .iter()
            .map(|(component, field, load_type, unit, _)| output(component, field, *load_type, *unit))
            .collect();
        let values = columns.iter().map(|(_, _, _, _, column)| column.clone()).collect();
        let seconds = 900;
        let results = Results::new(outputs, values, seconds).expect("one column per output");
        let parameters = parameters(results.timesteps() as i64, seconds);
        let config = RefCell::new(Fields::default());
        let run = ComponentRun::new("HeatDistributionSystem", &config, &parameters, &results);
        component_kpi_entries(&run)
    }

    /// The number a named entry reports.
    fn value_of(entries: &[KpiEntry], name: &str) -> f64 {
        let found = entries.iter().find(|entry| entry.name == name).unwrap_or_else(|| panic!("no {name} entry"));
        match found.value {
            Some(KpiValue::Number(number)) => number,
            _ => panic!("{name} is not a number"),
        }
    }

    /// Temperature columns of `steps` constant values, and a delivered-power column of `power` in every step.
    fn temperature_columns(steps: usize, flow: f64, return_temperature: f64, power: Vec<f64>) -> Vec<Column<'static>> {
        vec![
            (
                "HeatDistributionSystem",
                ports::WATER_TEMPERATURE_INLET,
                LoadTypes::Temperature,
                Units::Celsius,
                vec![flow; steps],
            ),
            (
                "HeatDistributionSystem",
                ports::WATER_TEMPERATURE_OUTPUT,
                LoadTypes::Temperature,
                Units::Celsius,
                vec![return_temperature; steps],
            ),
            ("HeatDistributionSystem", ports::THERMAL_POWER_DELIVERED, LoadTypes::Heating, Units::Watt, power),
        ]
    }

    /// The energy entry exists only for this component's own delivered-power column of `HEATING` in `WATT`; the
    /// nine temperature entries are always reported when both temperature columns are there.
    #[test]
    fn an_entry_exists_only_when_the_component_has_the_output_it_reads() {
        let power = vec![1000.0; 4];
        let columns = temperature_columns(4, 30.0, 20.0, power.clone());
        let entries = entries_of(&columns).expect("the entries");
        assert_eq!(entries.len(), TEMPERATURE_KPIS.len() + 1);
        assert_eq!(entries[0].name, THERMAL_OUTPUT_ENERGY_KPI);
        assert_eq!(entries[0].unit, ENERGY_UNIT);
        assert_eq!(entries[0].tag, Some(KpiTagEnumClass::HeatDistributionSystem));
        assert_eq!(entries[0].description.as_deref(), Some("HeatDistributionSystem"));
        assert_eq!(entries.iter().skip(1).map(|entry| entry.name.as_str()).collect::<Vec<_>>(), TEMPERATURE_KPIS);
        for entry in entries.iter().skip(1) {
            assert_eq!(entry.unit, TEMPERATURE_UNIT);
            assert_eq!(entry.description.as_deref(), Some("HeatDistributionSystem"));
        }

        let without_power = entries_of(&columns[..2]).expect("the entries");
        assert_eq!(without_power.len(), TEMPERATURE_KPIS.len());
        let foreign = entries_of(&[
            ("Other", ports::THERMAL_POWER_DELIVERED, LoadTypes::Heating, Units::Watt, power.clone()),
            columns[0].clone(),
            columns[1].clone(),
        ])
        .expect("the entries");
        assert_eq!(foreign.len(), TEMPERATURE_KPIS.len());
        let another_unit = entries_of(&[
            (
                "HeatDistributionSystem",
                ports::THERMAL_POWER_DELIVERED,
                LoadTypes::Heating,
                Units::WattHour,
                power.clone(),
            ),
            columns[0].clone(),
            columns[1].clone(),
        ])
        .expect("the entries");
        assert_eq!(another_unit.len(), TEMPERATURE_KPIS.len());
        let another_load_type = entries_of(&[
            ("HeatDistributionSystem", ports::THERMAL_POWER_DELIVERED, LoadTypes::Electricity, Units::Watt, power),
            columns[0].clone(),
            columns[1].clone(),
        ])
        .expect("the entries");
        assert_eq!(another_load_type.len(), TEMPERATURE_KPIS.len());
    }

    /// A constant positive power of 1000 W over a day of 900 s steps is that power times 24 h; negative steps and
    /// NaN contribute nothing, because Python keeps only the positive steps before summing the series.
    #[test]
    fn a_constant_power_over_a_day_is_the_power_times_24_hours() {
        let (power, steps, seconds) = (1000.0, 96, 900);
        let energy =
            |active_steps: usize| power * active_steps as f64 * seconds as f64 / WATT_SECONDS_PER_KILOWATT_HOUR;
        let all_positive =
            entries_of(&temperature_columns(steps, 30.0, 20.0, vec![power; steps])).expect("the entries");
        assert_eq!(value_of(&all_positive, THERMAL_OUTPUT_ENERGY_KPI), energy(steps));
        assert_eq!(energy(steps), power * 24.0 / 1000.0);

        let mut signed = vec![power; steps / 2];
        signed.extend(vec![-power; steps / 2]);
        let half = entries_of(&temperature_columns(steps, 30.0, 20.0, signed)).expect("the entries");
        assert_eq!(value_of(&half, THERMAL_OUTPUT_ENERGY_KPI), energy(steps / 2));

        let mut with_nan = vec![power; steps - 1];
        with_nan.push(f64::NAN);
        let nan = entries_of(&temperature_columns(steps, 30.0, 20.0, with_nan)).expect("the entries");
        assert_eq!(value_of(&nan, THERMAL_OUTPUT_ENERGY_KPI), energy(steps - 1));
    }

    /// Flow and return temperatures give the mean, maximum and minimum of each series and of their difference;
    /// a missing temperature series refuses with numpy's `ValueError` instead of reporting a default.
    #[test]
    fn temperatures_follow_the_flow_return_and_their_difference() {
        let flow = vec![30.0, 40.0, 50.0, 60.0];
        let columns = vec![
            ("HeatDistributionSystem", ports::WATER_TEMPERATURE_INLET, LoadTypes::Temperature, Units::Celsius, flow),
            (
                "HeatDistributionSystem",
                ports::WATER_TEMPERATURE_OUTPUT,
                LoadTypes::Temperature,
                Units::Celsius,
                vec![20.0; 4],
            ),
        ];
        let entries = entries_of(&columns).expect("the entries");
        assert_eq!(value_of(&entries, TEMPERATURE_KPIS[0]), (30.0 + 40.0 + 50.0 + 60.0) / 4.0);
        assert_eq!(value_of(&entries, TEMPERATURE_KPIS[1]), 20.0);
        assert_eq!(value_of(&entries, TEMPERATURE_KPIS[2]), (30.0 + 40.0 + 50.0 + 60.0) / 4.0 - 20.0);
        assert_eq!(value_of(&entries, TEMPERATURE_KPIS[3]), 60.0);
        assert_eq!(value_of(&entries, TEMPERATURE_KPIS[5]), 60.0 - 20.0);
        assert_eq!(value_of(&entries, TEMPERATURE_KPIS[6]), 30.0);
        assert_eq!(value_of(&entries, TEMPERATURE_KPIS[8]), 30.0 - 20.0);

        let neither = entries_of(&[(
            "HeatDistributionSystem",
            ports::THERMAL_POWER_DELIVERED,
            LoadTypes::Heating,
            Units::Watt,
            vec![1.0; 4],
        )])
        .expect_err("no temperature series");
        assert_eq!(neither.class_name, "ValueError");
        let only_flow = entries_of(&columns[..1]).expect_err("one missing temperature series");
        assert_eq!(only_flow.class_name, "ValueError");
        let only_return = entries_of(&columns[1..]).expect_err("one missing temperature series");
        assert_eq!(only_return.class_name, "ValueError");
    }

    /// `compute_mean_max_min_values` reduces an ndarray, so a NaN in the flow column propagates through its mean,
    /// maximum and minimum and through the aligned difference, while the return column stays as it is. Pandas'
    /// NaN-skipping `Series.mean()`/`.max()`/`.min()` would instead have reported the other two steps.
    #[test]
    fn a_nan_temperature_propagates_through_numpy_s_reductions() {
        let entries = entries_of(&[
            (
                "HeatDistributionSystem",
                ports::WATER_TEMPERATURE_INLET,
                LoadTypes::Temperature,
                Units::Celsius,
                vec![30.0, f64::NAN, 50.0],
            ),
            (
                "HeatDistributionSystem",
                ports::WATER_TEMPERATURE_OUTPUT,
                LoadTypes::Temperature,
                Units::Celsius,
                vec![20.0; 3],
            ),
        ])
        .expect("the entries");
        for index in [0usize, 2, 3, 5, 6, 8] {
            assert!(value_of(&entries, TEMPERATURE_KPIS[index]).is_nan(), "{}", TEMPERATURE_KPIS[index]);
        }
        for index in [1usize, 4, 7] {
            assert_eq!(value_of(&entries, TEMPERATURE_KPIS[index]), 20.0, "{}", TEMPERATURE_KPIS[index]);
        }
    }

    /// A configuration with the emitter, its floor area and its five capex figures, each `value` as JSON.
    fn config(heating_system: Value, area: Value, capex: [Value; 5]) -> Fields {
        let [investment, footprint, lifetime, maintenance, subsidy] = capex;
        serde_json::from_value(json!({
            "heating_system": heating_system,
            "absolute_conditioned_floor_area_in_m2": area,
            "investment_costs_in_euro": investment,
            "device_co2_footprint_in_kg": footprint,
            "lifetime_in_years": lifetime,
            "maintenance_costs_in_euro_per_year": maintenance,
            "subsidy_as_percentage_of_investment_costs": subsidy,
        }))
        .expect("a configuration")
    }

    /// Five absent capex figures, as Python's `None` writes them, so the shared device cost table decides them.
    fn no_capex_figures() -> [Value; 5] {
        std::array::from_fn(|_| Value::Null)
    }

    /// A configuration whose capex figures are round numbers a test can follow by hand.
    fn config_with_capex_figures(area: f64) -> Fields {
        config(json!("RADIATOR"), json!(area), [json!(1000.0), json!(500.0), json!(20.0), json!(10.0), json!(5.0)])
    }

    /// A component that stands for no physical device.
    struct Deviceless;
    impl ComponentKpis for Deviceless {
        const MODELS_NO_DEVICE: bool = true;
    }

    /// A deviceless component costs nothing; the heat distribution system is priced per square metre, so twice the
    /// conditioned floor area costs twice as much, and its rounded figures are written back into its configuration.
    #[test]
    fn a_deviceless_component_costs_nothing_but_the_circuit_is_priced_by_its_area() {
        let parameters = year_parameters();
        let mut none = Fields::default();
        assert_eq!(
            capital_cost_data::<Deviceless>(&mut none, &parameters).expect("no device, no costs"),
            CapexCostDataClass::get_default_capex_cost_data_class()
        );

        let mut one = config(json!("FLOORHEATING"), json!(100.0), no_capex_figures());
        let capex = capital_cost_data::<HeatDistributionTwin>(&mut one, &parameters).expect("the table's capex");
        assert!(capex.capex_investment_cost_in_euro > 0.0);
        assert_eq!(capex.kpi_tag, Some(KpiTagEnumClass::HeatDistributionSystem));
        assert_eq!(
            one.f64("investment_costs_in_euro").expect("written investment"),
            capex.capex_investment_cost_in_euro
        );

        let mut two = config(json!("FLOORHEATING"), json!(200.0), no_capex_figures());
        let doubled = capital_cost_data::<HeatDistributionTwin>(&mut two, &parameters).expect("the table's capex");
        // Each investment is rounded to two decimals, so twice the first differs from the second by at most two cents.
        assert!((doubled.capex_investment_cost_in_euro - 2.0 * capex.capex_investment_cost_in_euro).abs() <= 0.02);
    }

    /// The opex is the capex's maintenance over the simulated period and nothing else; over a whole year the yearly
    /// maintenance is the period's maintenance. A later capex reads the figures the first one wrote back.
    #[test]
    fn the_opex_is_the_capex_s_maintenance_and_the_capex_is_written_back() {
        let parameters = year_parameters();
        let mut fields = config_with_capex_figures(100.0);
        let capex = cost_capex(&mut fields, &parameters).expect("the capex");
        assert_eq!(capex.capex_investment_cost_in_euro, 1000.0);
        assert_eq!(capex.maintenance_costs_in_euro_per_year, 10.0);
        assert_eq!(capex.maintenance_cost_per_simulated_period_in_euro, 10.0);
        assert_eq!(cost_capex(&mut fields, &parameters).expect("the capex again"), capex);

        let run_config = RefCell::new(fields);
        let results = Results::new(vec![], vec![], 900).expect("no columns");
        let run = ComponentRun::new("HeatDistributionSystem", &run_config, &parameters, &results);
        let opex = cost_opex::<HeatDistributionTwin>(&run).expect("the opex");
        assert_eq!(opex.opex_maintenance_cost_in_euro, capex.maintenance_cost_per_simulated_period_in_euro);
        assert_eq!(opex.opex_energy_cost_in_euro, 0.0);
        assert_eq!(opex.co2_footprint_in_kg, 0.0);
        assert_eq!(opex.total_consumption_in_kwh, 0.0);
        assert_eq!(opex.loadtype, LoadTypes::Any);
        assert_eq!(opex.consumption_for_space_heating_in_kwh, 0.0);
        assert_eq!(opex.consumption_for_domestic_hot_water_in_kwh, 0.0);
        assert_eq!(opex.kpi_tag, Some(KpiTagEnumClass::HeatDistributionSystem));
    }

    /// An emitter the Python `if`/`elif` chain does not know and an unresolved floor area refuse with Python's
    /// exception classes, rather than a default component type or size.
    #[test]
    fn an_unknown_emitter_or_an_unresolved_area_refuses() {
        let parameters = year_parameters();
        let mut unknown = config(json!("UNKNOWN"), json!(100.0), no_capex_figures());
        let refusal = cost_capex(&mut unknown, &parameters).expect_err("an unknown emitter");
        assert_eq!(refusal.class_name, "ValueError");
        let mut unresolved = config(json!("RADIATOR"), json!("AUTO"), no_capex_figures());
        let refusal = cost_capex(&mut unresolved, &parameters).expect_err("an unresolved area");
        assert_eq!(refusal.class_name, "ConfigSizingError");
    }
}
