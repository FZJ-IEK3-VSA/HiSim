//! `ElectricityMeter`'s post-processing half of `electricity_meter.py` (bead 4fhq.37.3): the KPI entries, the
//! operational costs and the capital costs the meter reports after a run.
//!
//! `get_component_kpi_entries` loops over `all_outputs` once, keeping the four own electricity columns it reads: the
//! two Wh columns are reduced with `Series.sum()` and the two W columns are scaled step by step into kW series.
//! [`KpiHelperClass`] then gives the three `np.mean` / `np.max` / `np.min` figures of each power series, and the last
//! two entries read `get_cost_opex`'s answer. `get_cost_opex` loops over the own Wh outputs again, `round(..., 2)`s
//! each `Series.sum()`, and prices the bought energy and the feed-in revenue with the year's and country's fuel
//! factors. `get_cost_capex` costs one electricity meter of `Units.ANY` size through
//! [`CapexComputationHelperFunctions`] and writes the result back into the configuration as Python does.
//!
//! The shared crates hold every number used here: `Series.sum()` is `numpy_reductions::nansum`, `round` is `py_round`,
//! the fuel table is [`EmissionFactorsAndCostsForFuelsConfig`], the power series' extremes come from
//! [`KpiHelperClass`], and the device's price, lifetime and proration from [`CapexComputationHelperFunctions`].
//! Python's unassigned locals (`UnboundLocalError` when a column is missing) have no shared counterpart, so
//! [`unbound_local_refusal`] spells them here.

use hisim_component::loadtypes::{ComponentType, LoadTypes, Units};
use hisim_component::numbers::py_round;
use hisim_component::numpy_reductions::nansum;
use hisim_component::{Fields, Refusal, SimulationParameters};
use hisim_configuration::EmissionFactorsAndCostsForFuelsConfig;
use hisim_postprocessing::{
    CapexComputationHelperFunctions, CapexCostDataClass, ComponentRun, KpiEntry, KpiHelperClass, KpiTagEnumClass,
    KpiValue, OpexCostDataClass,
};

use crate::ports;

/// `1e-3` of the two methods: Wh to kWh for a summed energy column, W to kW for a power series.
const WATT_TO_KILO: f64 = 1e-3;

/// `size_of_energy_system = 1` of `get_cost_capex`: one meter is priced per device, in `Units.ANY`.
const SIZE_OF_ENERGY_SYSTEM: f64 = 1.0;

/// One `KpiEntry` of the meter's report: every one carries `KpiTagEnumClass.ELECTRICITY_METER` and names the
/// component as its description.
fn entry(name: &str, unit: &str, value: f64, component_name: &str) -> KpiEntry {
    KpiEntry::new(name, unit, Some(KpiValue::Number(value)), KpiTagEnumClass::ElectricityMeter, component_name)
}

/// `UnboundLocalError` of a local Python declares but never assigns because its output is missing from `all_outputs`.
///
/// Python reads each of the four columns through a local annotated without a value; the first use of an unassigned
/// one raises this exception. A missing output is never a zero column.
fn unbound_local_refusal(variable: &str) -> Refusal {
    Refusal::new(
        "UnboundLocalError",
        format!("cannot access local variable '{variable}' where it is not associated with a value"),
    )
}

/// `get_component_kpi_entries`: the two energy entries, the six power entries and the two opex entries, in Python's
/// order. The four columns are found in `all_outputs`' order through [`ComponentRun::own_outputs`], as Python's loop
/// finds them; the last one of each field name wins, as the last assignment to a Python local does.
///
/// # Errors
/// `UnboundLocalError` for a column the run's outputs do not hold, numpy's `ValueError` of `np.max` on an empty
/// power series, or either refusal of [`cost_opex`].
pub(crate) fn component_kpi_entries(run: &ComponentRun<'_>) -> Result<Vec<KpiEntry>, Refusal> {
    let mut total_energy_from_grid_in_kwh = None;
    let mut total_energy_to_grid_in_kwh = None;
    let mut total_power_from_grid_in_kw = None;
    let mut total_power_to_grid_in_kw = None;
    for (output, column) in run.own_outputs() {
        if output.load_type != LoadTypes::Electricity.name() {
            continue;
        }
        if output.field_name == ports::ELECTRICITY_FROM_GRID {
            total_energy_from_grid_in_kwh = Some(nansum(column) * WATT_TO_KILO);
        } else if output.field_name == ports::ELECTRICITY_TO_GRID {
            total_energy_to_grid_in_kwh = Some(nansum(column) * WATT_TO_KILO);
        } else if output.field_name == ports::ELECTRICITY_FROM_GRID_IN_WATT {
            total_power_from_grid_in_kw = Some(column.iter().map(|&value| value * WATT_TO_KILO).collect::<Vec<f64>>());
        } else if output.field_name == ports::ELECTRICITY_TO_GRID_IN_WATT {
            total_power_to_grid_in_kw = Some(column.iter().map(|&value| value * WATT_TO_KILO).collect::<Vec<f64>>());
        }
    }

    // `KpiHelperClass.compute_mean_max_min_values` of each power series, in Python's order: an unassigned local
    // refuses before numpy's reductions, and an empty series refuses inside the helper.
    let power_from_grid_in_kw =
        total_power_from_grid_in_kw.ok_or_else(|| unbound_local_refusal("total_power_from_grid_in_kw"))?;
    let (mean_from, max_from, min_from) = KpiHelperClass::compute_mean_max_min_values(&power_from_grid_in_kw)?;
    let power_to_grid_in_kw =
        total_power_to_grid_in_kw.ok_or_else(|| unbound_local_refusal("total_power_to_grid_in_kw"))?;
    let (mean_to, max_to, min_to) = KpiHelperClass::compute_mean_max_min_values(&power_to_grid_in_kw)?;

    let energy_from_grid_in_kwh =
        total_energy_from_grid_in_kwh.ok_or_else(|| unbound_local_refusal("total_energy_from_grid_in_kwh"))?;
    let energy_to_grid_in_kwh =
        total_energy_to_grid_in_kwh.ok_or_else(|| unbound_local_refusal("total_energy_to_grid_in_kwh"))?;
    let component_name = run.component_name();
    let mut entries = vec![
        entry("Total energy from grid", "kWh", energy_from_grid_in_kwh, component_name),
        entry("Total energy to grid", "kWh", energy_to_grid_in_kwh, component_name),
        entry("Mean power from grid", "kW", mean_from, component_name),
        entry("Max power from grid", "kW", max_from, component_name),
        entry("Min power from grid", "kW", min_from, component_name),
        entry("Mean power to grid", "kW", mean_to, component_name),
        entry("Max power to grid", "kW", max_to, component_name),
        entry("Min power to grid", "kW", min_to, component_name),
    ];

    // The last two entries are `get_cost_opex`'s answer, computed where Python computes it: after the eight above.
    let opex = cost_opex(run)?;
    entries.push(entry(
        "Opex costs of electricity consumption from grid",
        "Euro",
        opex.opex_energy_cost_in_euro,
        component_name,
    ));
    entries.push(entry(
        "CO2 footprint of electricity consumption from grid",
        "kg",
        opex.co2_footprint_in_kg,
        component_name,
    ));
    Ok(entries)
}

/// `get_cost_opex`: the two own Wh columns, each `round(Series.sum() * 1e-3, 2)`, priced with the run's fuel
/// factors. The unit filter is Python's: only `Units.WATT_HOUR` outputs of these two field names are read.
///
/// # Errors
/// Python's `KeyError` for a year or country the fuel table does not hold, or `UnboundLocalError` for a column
/// that is missing.
pub(crate) fn cost_opex(run: &ComponentRun<'_>) -> Result<OpexCostDataClass, Refusal> {
    let mut total_energy_to_grid_in_kwh = None;
    let mut total_energy_from_grid_in_kwh = None;
    for (output, column) in run.own_outputs() {
        if output.field_name == ports::ELECTRICITY_TO_GRID && output.unit == Units::WattHour.name() {
            total_energy_to_grid_in_kwh = Some(py_round(nansum(column) * WATT_TO_KILO, 2));
        } else if output.field_name == ports::ELECTRICITY_FROM_GRID && output.unit == Units::WattHour.name() {
            total_energy_from_grid_in_kwh = Some(py_round(nansum(column) * WATT_TO_KILO, 2));
        }
    }

    let parameters = run.simulation_parameters();
    let emissions_and_cost_factors =
        EmissionFactorsAndCostsForFuelsConfig::get_values_for_year(parameters.year, &parameters.country)?;
    let co2_per_unit = emissions_and_cost_factors.electricity_footprint_in_kg_per_kwh;
    let euro_per_unit = emissions_and_cost_factors.electricity_costs_in_euro_per_kwh;
    let revenue_euro_per_unit = emissions_and_cost_factors.electricity_to_grid_revenue_in_euro_per_kwh;
    let total_energy_from_grid_in_kwh =
        total_energy_from_grid_in_kwh.ok_or_else(|| unbound_local_refusal("total_energy_from_grid_in_kwh"))?;
    let total_energy_to_grid_in_kwh =
        total_energy_to_grid_in_kwh.ok_or_else(|| unbound_local_refusal("total_energy_to_grid_in_kwh"))?;
    let opex_cost_per_simulated_period_in_euro =
        total_energy_from_grid_in_kwh * euro_per_unit - total_energy_to_grid_in_kwh * revenue_euro_per_unit;
    let co2_per_simulated_period_in_kg = total_energy_from_grid_in_kwh * co2_per_unit;
    Ok(OpexCostDataClass {
        opex_energy_cost_in_euro: opex_cost_per_simulated_period_in_euro,
        opex_maintenance_cost_in_euro: 0.0,
        co2_footprint_in_kg: co2_per_simulated_period_in_kg,
        total_consumption_in_kwh: total_energy_from_grid_in_kwh,
        loadtype: LoadTypes::Electricity,
        consumption_for_space_heating_in_kwh: 0.0,
        consumption_for_domestic_hot_water_in_kwh: 0.0,
        kpi_tag: Some(KpiTagEnumClass::ElectricityMeter),
    })
}

/// `get_cost_capex`: one electricity meter of `Units.ANY` size, through the shared device-cost helper, under the
/// ELECTRICITY_METER tag. `overwrite_config_values_with_new_capex_values` then writes the rounded figures into the
/// configuration, as Python's assignment does; every later capex of this meter reads them from there.
///
/// # Errors
/// The shared helper's `ValueError` / `KeyError` for an unreadable configuration or a year, country or device the
/// device cost table does not hold.
pub(crate) fn cost_capex(
    config: &mut Fields,
    parameters: &SimulationParameters,
) -> Result<CapexCostDataClass, Refusal> {
    let capex = CapexComputationHelperFunctions::compute_capex_costs_and_emissions(
        parameters,
        ComponentType::ElectricityMeter,
        Units::Any,
        SIZE_OF_ENERGY_SYSTEM,
        config,
        Some(KpiTagEnumClass::ElectricityMeter),
    )?;
    CapexComputationHelperFunctions::overwrite_config_values_with_new_capex_values(config, &capex);
    Ok(capex)
}

#[cfg(test)]
mod tests {
    use std::cell::RefCell;

    use hisim_postprocessing::{ComponentKpis, OutputColumn, Results};
    use serde_json::json;

    use super::*;
    use crate::ElectricityMeterTwin;

    /// The name the KPI methods use as `self.component_name`.
    const METER: &str = "ElectricityMeter";
    /// The constant import of the day fixture, in W.
    const IMPORT_IN_WATT: f64 = 1000.0;
    /// The constant export of the day fixture, in W.
    const EXPORT_IN_WATT: f64 = 500.0;
    /// One day of 900 s steps: 24 h.
    const TIMESTEPS: usize = 96;
    /// The step length of the day fixture, in s.
    const SECONDS_PER_TIMESTEP: i64 = 900;

    /// One column of a test run: its component, field name, load type, unit and values.
    type Column = (&'static str, &'static str, LoadTypes, Units, Vec<f64>);

    /// One output of the meter, or of another component when `component` names one.
    fn output(component: &str, field_name: &str, load_type: LoadTypes, unit: Units) -> OutputColumn {
        OutputColumn {
            component_name: component.into(),
            building_label: String::new(),
            field_name: field_name.into(),
            load_type: load_type.name().into(),
            unit: unit.name().into(),
            postprocessing_flags: Vec::new(),
        }
    }

    /// The results of a run whose outputs are the given columns, in their order.
    fn results(columns: &[Column]) -> Results {
        let outputs =
            columns.iter().map(|(component, field, load, unit, _)| output(component, field, *load, *unit)).collect();
        let values = columns.iter().map(|(_, _, _, _, column)| column.clone()).collect();
        Results::new(outputs, values, SECONDS_PER_TIMESTEP).expect("one column per output")
    }

    /// A one-day run of 900 s steps in Germany in 2021, or another country a test names.
    fn parameters(timesteps: i64, country: &str) -> SimulationParameters {
        serde_json::from_value(json!({
            "start_date": "2021-01-01T00:00:00", "end_date": "2021-01-02T00:00:00",
            "seconds_per_timestep": SECONDS_PER_TIMESTEP, "year": 2021, "timesteps": timesteps, "country": country,
            "weather_year": null, "part_load_above_seconds": 0.0, "surplus_control": false,
            "multiple_buildings": false
        }))
        .expect("simulation parameters")
    }

    /// A configuration whose five capex fields are all `None`, so the device cost table decides them.
    fn capex_config() -> Fields {
        serde_json::from_value(json!({
            "investment_costs_in_euro": null, "device_co2_footprint_in_kg": null,
            "lifetime_in_years": null, "maintenance_costs_in_euro_per_year": null,
            "subsidy_as_percentage_of_investment_costs": null
        }))
        .expect("a configuration")
    }

    /// The Wh a constant power publishes in one 900 s step: `power * seconds / 3600`.
    fn watt_hour_per_step(power_in_watt: f64) -> f64 {
        power_in_watt * SECONDS_PER_TIMESTEP as f64 / crate::electricity_meter::SECONDS_PER_HOUR
    }

    /// The four electricity columns Python's KPI loop reads, in the order the constructor declares them: a
    /// constant 1000 W of import and 500 W of export over a day, and the same powers as Wh per 900 s step.
    fn day_columns() -> Vec<Column> {
        vec![
            (
                METER,
                ports::ELECTRICITY_TO_GRID_IN_WATT,
                LoadTypes::Electricity,
                Units::Watt,
                vec![EXPORT_IN_WATT; TIMESTEPS],
            ),
            (
                METER,
                ports::ELECTRICITY_FROM_GRID_IN_WATT,
                LoadTypes::Electricity,
                Units::Watt,
                vec![IMPORT_IN_WATT; TIMESTEPS],
            ),
            (
                METER,
                ports::ELECTRICITY_TO_GRID,
                LoadTypes::Electricity,
                Units::WattHour,
                vec![watt_hour_per_step(EXPORT_IN_WATT); TIMESTEPS],
            ),
            (
                METER,
                ports::ELECTRICITY_FROM_GRID,
                LoadTypes::Electricity,
                Units::WattHour,
                vec![watt_hour_per_step(IMPORT_IN_WATT); TIMESTEPS],
            ),
        ]
    }

    /// One fixture holding everything a [`ComponentRun`] borrows.
    struct Fixture {
        results: Results,
        parameters: SimulationParameters,
        config: RefCell<Fields>,
    }

    impl Fixture {
        /// A fixture of the given columns and country.
        fn new(columns: &[Column], country: &str) -> Self {
            let results = results(columns);
            let parameters = parameters(results.timesteps() as i64, country);
            Self { results, parameters, config: RefCell::new(capex_config()) }
        }

        /// The run this fixture describes.
        fn run(&self) -> ComponentRun<'_> {
            ComponentRun::new(METER, &self.config, &self.parameters, &self.results)
        }
    }

    /// The value of the named entry.
    fn value_of(entries: &[KpiEntry], name: &str) -> f64 {
        let found =
            entries.iter().find(|candidate| candidate.name == name).unwrap_or_else(|| panic!("no {name} entry"));
        match found.value {
            Some(KpiValue::Number(number)) => number,
            _ => panic!("{name} is not a number"),
        }
    }

    /// An entry exists only when this component itself has the output it reads, with the load type or unit Python
    /// asks for; a missing output refuses with Python's `UnboundLocalError`, never a zero column.
    #[test]
    fn an_entry_exists_only_when_the_meter_has_the_output_it_reads() {
        const { assert!(!<ElectricityMeterTwin as ComponentKpis>::MODELS_NO_DEVICE) };
        let day = day_columns();
        let fixture = Fixture::new(&day, "DE");
        let entries = component_kpi_entries(&fixture.run()).expect("the ten entries");
        assert_eq!(entries.len(), 10);
        assert!(entries.iter().all(|entry| entry.description.as_deref() == Some(METER)));
        assert!(entries.iter().all(|entry| entry.tag == Some(KpiTagEnumClass::ElectricityMeter)));
        assert_eq!(entries[0].name, "Total energy from grid");
        assert_eq!(entries[9].name, "CO2 footprint of electricity consumption from grid");

        // A missing output, a foreign component's column, an output of another load type and an output of another
        // unit all leave one of Python's locals unassigned.
        for columns in [
            vec![day[0].clone(), day[1].clone(), day[2].clone()],
            vec![(
                "Other",
                ports::ELECTRICITY_FROM_GRID,
                LoadTypes::Electricity,
                Units::WattHour,
                vec![watt_hour_per_step(IMPORT_IN_WATT); TIMESTEPS],
            )],
            vec![(
                METER,
                ports::ELECTRICITY_FROM_GRID,
                LoadTypes::Gas,
                Units::WattHour,
                vec![watt_hour_per_step(IMPORT_IN_WATT); TIMESTEPS],
            )],
            vec![(
                METER,
                ports::ELECTRICITY_FROM_GRID,
                LoadTypes::Electricity,
                Units::Watt,
                vec![IMPORT_IN_WATT; TIMESTEPS],
            )],
        ] {
            let fixture = Fixture::new(&columns, "DE");
            let refusal = component_kpi_entries(&fixture.run()).expect_err("an unassigned local");
            assert_eq!(refusal.class_name, "UnboundLocalError", "{}", refusal.message);
            assert!(refusal.message.contains("cannot access local variable"), "{}", refusal.message);
        }
    }

    /// A constant 1000 W import and 500 W export over one day of 900 s steps are 24 kWh and 12 kWh of energy,
    /// and 1 kW and 0.5 kW of power at the mean, the maximum and the minimum alike.
    #[test]
    fn a_constant_power_over_a_day_is_the_power_times_24_hours() {
        let fixture = Fixture::new(&day_columns(), "DE");
        let entries = component_kpi_entries(&fixture.run()).expect("the entries");
        assert_eq!(value_of(&entries, "Total energy from grid"), 24.0);
        assert_eq!(value_of(&entries, "Total energy to grid"), 12.0);
        for (name, expected) in [
            ("Mean power from grid", 1.0),
            ("Max power from grid", 1.0),
            ("Min power from grid", 1.0),
            ("Mean power to grid", 0.5),
            ("Max power to grid", 0.5),
            ("Min power to grid", 0.5),
        ] {
            assert_eq!(value_of(&entries, name), expected, "{name}");
        }
    }

    /// The opex and its two KPI entries are the bought energy times the year's price and footprint, less the sold
    /// energy times the feed-in revenue; the figures come from the shared table, never from a pasted number.
    #[test]
    fn the_opex_is_energy_times_the_table_prices() {
        let fixture = Fixture::new(&day_columns(), "DE");
        let opex = cost_opex(&fixture.run()).expect("the opex");
        let factors =
            EmissionFactorsAndCostsForFuelsConfig::get_values_for_year(2021, "DE").expect("German 2021 factors");
        assert_eq!(opex.total_consumption_in_kwh, 24.0);
        assert_eq!(opex.loadtype, LoadTypes::Electricity);
        assert_eq!(opex.kpi_tag, Some(KpiTagEnumClass::ElectricityMeter));
        assert_eq!(opex.opex_maintenance_cost_in_euro, 0.0);
        assert_eq!(opex.consumption_for_space_heating_in_kwh, 0.0);
        assert_eq!(opex.consumption_for_domestic_hot_water_in_kwh, 0.0);
        let expected_cost = 24.0 * factors.electricity_costs_in_euro_per_kwh
            - 12.0 * factors.electricity_to_grid_revenue_in_euro_per_kwh;
        let expected_co2 = 24.0 * factors.electricity_footprint_in_kg_per_kwh;
        assert_eq!(opex.opex_energy_cost_in_euro, expected_cost);
        assert_eq!(opex.co2_footprint_in_kg, expected_co2);
        let entries = component_kpi_entries(&fixture.run()).expect("the entries");
        assert_eq!(value_of(&entries, "Opex costs of electricity consumption from grid"), expected_cost);
        assert_eq!(value_of(&entries, "CO2 footprint of electricity consumption from grid"), expected_co2);
    }

    /// `Series.sum()` skips a NaN in an energy column, while `np.mean`/`np.max`/`np.min` of a power series let it
    /// win; a country the table does not hold refuses before the columns are read, with Python's `KeyError`.
    #[test]
    fn a_missing_energy_is_skipped_a_missing_power_is_not_and_an_unknown_country_refuses() {
        let mut day = day_columns();
        day[1].4[0] = f64::NAN;
        day[3].4[0] = f64::NAN;
        let fixture = Fixture::new(&day, "DE");
        let opex = cost_opex(&fixture.run()).expect("the opex");
        let energy_without_one_step = (TIMESTEPS - 1) as f64 * watt_hour_per_step(IMPORT_IN_WATT) * WATT_TO_KILO;
        assert_eq!(opex.total_consumption_in_kwh, py_round(energy_without_one_step, 2));
        let entries = component_kpi_entries(&fixture.run()).expect("the entries");
        assert_eq!(value_of(&entries, "Total energy from grid"), energy_without_one_step);
        assert!(value_of(&entries, "Mean power from grid").is_nan());
        assert!(value_of(&entries, "Max power from grid").is_nan());
        assert!(value_of(&entries, "Min power from grid").is_nan());

        let unknown = Fixture::new(&day_columns(), "XX");
        assert_eq!(cost_opex(&unknown.run()).expect_err("an unknown country").class_name, "KeyError");
        assert_eq!(component_kpi_entries(&unknown.run()).expect_err("an unknown country").class_name, "KeyError");
    }

    /// An empty power column makes `np.max` refuse, rather than reporting a zero mean and zero extremes.
    #[test]
    fn an_empty_power_series_refuses() {
        let columns: Vec<Column> = [
            ports::ELECTRICITY_TO_GRID_IN_WATT,
            ports::ELECTRICITY_FROM_GRID_IN_WATT,
            ports::ELECTRICITY_TO_GRID,
            ports::ELECTRICITY_FROM_GRID,
        ]
        .iter()
        .map(|&field| {
            let unit = if field.ends_with("InWatt") { Units::Watt } else { Units::WattHour };
            (METER, field, LoadTypes::Electricity, unit, Vec::new())
        })
        .collect();
        let fixture = Fixture::new(&columns, "DE");
        let refusal = component_kpi_entries(&fixture.run()).expect_err("an empty power series");
        assert_eq!(refusal.class_name, "ValueError");
    }

    /// The meter's capex is the shared helper's answer for one device, written back into the configuration; costing
    /// it again from those figures gives the same totals. It models a device, so it takes no deviceless defaults.
    #[test]
    fn the_capex_costs_one_device_and_is_written_back_into_the_configuration() {
        let parameters = parameters(96, "DE");
        let mut config = capex_config();
        let expected = CapexComputationHelperFunctions::compute_capex_costs_and_emissions(
            &parameters,
            ComponentType::ElectricityMeter,
            Units::Any,
            SIZE_OF_ENERGY_SYSTEM,
            &config,
            Some(KpiTagEnumClass::ElectricityMeter),
        )
        .expect("the shared capex");
        let capex = <ElectricityMeterTwin as ComponentKpis>::get_cost_capex(&mut config, &parameters)
            .expect("the meter's capex");
        assert_eq!(capex, expected);
        assert_eq!(capex.kpi_tag, Some(KpiTagEnumClass::ElectricityMeter));
        assert_eq!(
            config.f64("investment_costs_in_euro").expect("written investment"),
            capex.capex_investment_cost_in_euro
        );
        assert_eq!(config.f64("lifetime_in_years").expect("written lifetime"), capex.lifetime_in_years);
        let again = <ElectricityMeterTwin as ComponentKpis>::get_cost_capex(&mut config, &parameters)
            .expect("the capex of the overwritten configuration");
        assert_eq!(again, capex);
    }

    /// A partly set capex configuration refuses with Python's `ValueError`, as the shared helper refuses it.
    #[test]
    fn partly_set_capex_figures_refuse() {
        let mut config = capex_config();
        config.set("investment_costs_in_euro", json!(100.0));
        let refusal = <ElectricityMeterTwin as ComponentKpis>::get_cost_capex(&mut config, &parameters(96, "DE"))
            .expect_err("partly set figures");
        assert_eq!(refusal.class_name, "ValueError");
    }
}
