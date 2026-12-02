//! `Building`'s post-processing half of `building.py` (bead 4fhq.37.3): the KPI entries, the operational costs and the
//! capital costs the component reports after a run, and the two module functions its KPI method calls.
//!
//! `get_component_kpi_entries` first appends the five building-information entries once, then loops over `all_outputs`
//! and, for every output of this component in that order, appends the output-driven energy entries of
//! `get_building_kpis_from_outputs` and then the six indoor-air entries of
//! `get_building_temperature_deviation_from_set_temperatures`. A column is read with [`ComponentRun::own_outputs`],
//! exactly where Python's loop reads `postprocessing_results.iloc[:, index]`.
//!
//! Every number goes through the shared crates: [`KpiHelperClass`] for a power series' `Series.sum()`,
//! [`py_sum`] for a builtin-style left-to-right loop, [`py_min`]/[`py_max`] for Python's builtin extremes and
//! `clip`, and [`numpy_sum`] for `Series.sum(skipna=False)`, which is numpy's `add.reduce` rather than the
//! NaN-skipping `Series.sum()`. `prorate_to_simulated_period` is the one shared authority on capex proration.
//! `degree_hours_below` and `degree_hours_above` are module functions of `building.py` that no shared crate has, so
//! they are ported here under their Python names.

use hisim_component::loadtypes::LoadTypes;
use hisim_component::numbers::{py_max, py_min, py_sum};
use hisim_component::numpy_reductions::sum as numpy_sum;
use hisim_component::{Fields, Refusal, SimulationParameters};
use hisim_postprocessing::cost_and_emission_computation::capex_computation::prorate_to_simulated_period;
use hisim_postprocessing::{
    CapexCostDataClass, ComponentKpis, ComponentRun, KpiEntry, KpiHelperClass, KpiTagEnumClass, KpiValue,
    OpexCostDataClass,
};

use crate::building::SECONDS_PER_HOUR;
use crate::information::BuildingInformation;
use crate::ports;

/// `Building.OVERHEATING_THRESHOLD_IN_CELSIUS`: DIN 4108-2's summer limit, independent of any cooling setpoint.
const OVERHEATING_THRESHOLD_IN_CELSIUS: f64 = 26.0;
/// `Building.UNDERHEATING_TOLERANCE_IN_KELVIN`: how far below its heating setpoint an hour counts as cold.
const UNDERHEATING_TOLERANCE_IN_KELVIN: f64 = 1.0;
/// `Building.DEGREE_HOURS_UNIT`: the unit of every degree-hour KPI.
const DEGREE_HOURS_UNIT: &str = "°C*h";

/// What `get_building_kpis_from_building_information` reads of `self.my_building_information` and of the two
/// setpoints: four envelope facts and the temperatures the indoor-air KPIs compare against. The twin keeps all of
/// them from its hand-over's derivation, so none is a value the step computed.
#[derive(Debug, Clone, Copy, PartialEq)]
pub(crate) struct BuildingKpiFacts {
    /// `max_thermal_building_demand_in_watt`, in W.
    pub heating_load_in_watt: f64,
    /// `scaled_conditioned_floor_area_in_m2`, in m².
    pub scaled_conditioned_floor_area_in_m2: f64,
    /// `roof_area_in_m2`, in m².
    pub rooftop_area_in_m2: f64,
    /// `tabula_ref_energy_need_for_heating_reference_in_kilowatthour_per_m2_per_year`, in kWh/(m² a).
    pub tabula_ref_energy_need_for_heating_in_kilowatthour_per_m2_per_year: f64,
    /// `set_heating_temperature_in_celsius`, in °C.
    pub set_heating_temperature_in_celsius: f64,
    /// `set_cooling_temperature_in_celsius`, in °C.
    pub set_cooling_temperature_in_celsius: f64,
}

impl BuildingKpiFacts {
    /// The facts a whole building derived from its configuration and its TABULA row.
    #[must_use]
    pub(crate) fn from_information(
        information: &BuildingInformation,
        set_heating_temperature_in_celsius: f64,
        set_cooling_temperature_in_celsius: f64,
    ) -> Self {
        Self {
            heating_load_in_watt: information.max_thermal_building_demand_in_watt,
            scaled_conditioned_floor_area_in_m2: information.scaled_conditioned_floor_area_in_m2,
            rooftop_area_in_m2: information.roof_area_in_m2,
            tabula_ref_energy_need_for_heating_in_kilowatthour_per_m2_per_year: information
                .tabula_ref_energy_need_for_heating_reference_in_kilowatthour_per_m2_per_year,
            set_heating_temperature_in_celsius,
            set_cooling_temperature_in_celsius,
        }
    }
}

/// One `KpiEntry` of the building's report: every one carries `KpiTagEnumClass.BUILDING` and names the component as
/// its description.
fn entry(name: &str, unit: &str, value: f64, component_name: &str) -> KpiEntry {
    KpiEntry::new(name, unit, Some(KpiValue::Number(value)), KpiTagEnumClass::Building, component_name)
}

/// `get_building_kpis_from_building_information`: the five entries that describe the building itself, appended once
/// outside the output loop, in Python's order.
///
/// # Errors
/// Python's `ZeroDivisionError` where a zero conditioned floor area makes the specific heating load a division by
/// zero.
fn building_information_kpi_entries(component_name: &str, facts: &BuildingKpiFacts) -> Result<Vec<KpiEntry>, Refusal> {
    if facts.scaled_conditioned_floor_area_in_m2 == 0.0 {
        return Err(Refusal::new("ZeroDivisionError", "float division by zero"));
    }
    let specific_heating_load_in_watt_per_m2 = facts.heating_load_in_watt / facts.scaled_conditioned_floor_area_in_m2;
    Ok(vec![
        entry("Building heating load", "W", facts.heating_load_in_watt, component_name),
        entry("Conditioned floor area", "m2", facts.scaled_conditioned_floor_area_in_m2, component_name),
        entry("Rooftop area", "m2", facts.rooftop_area_in_m2, component_name),
        entry("Specific heating load", "W/m2", specific_heating_load_in_watt_per_m2, component_name),
        entry(
            "Tabula reference energy need for heating",
            "kWh/m2",
            facts.tabula_ref_energy_need_for_heating_in_kilowatthour_per_m2_per_year,
            component_name,
        ),
    ])
}

/// `get_building_kpis_from_outputs`: the energy entries of one output, if it is one of the three the method answers
/// to. Python's `if`/`elif` chain reads a filtered `Series` for the heating and cooling demands and the whole column
/// for the two gains, then `KpiHelperClass.compute_total_energy_from_power_timeseries` (`Series.sum()`) of each.
fn output_energy_kpi_entries(
    field_name: &str,
    column: &[f64],
    seconds_per_timestep: f64,
    component_name: &str,
    entries: &mut Vec<KpiEntry>,
) {
    let energy =
        |values: &[f64]| KpiHelperClass::compute_total_energy_from_power_timeseries(values, seconds_per_timestep);
    if field_name == ports::THEORETICAL_THERMAL_BUILDING_DEMAND {
        // `thermal_demand_values[thermal_demand_values > 0]`: a NaN compares false and is filtered out.
        let heating: Vec<f64> = column.iter().copied().filter(|&value| value > 0.0).collect();
        let cooling: Vec<f64> = column.iter().copied().filter(|&value| value < 0.0).collect();
        entries.push(entry("Theoretical heating demand", "kWh", energy(&heating), component_name));
        entries.push(entry("Theoretical cooling demand", "kWh", energy(&cooling), component_name));
    } else if field_name == ports::SOLAR_GAIN_THROUGH_WINDOWS {
        entries.push(entry("Solar energy gains", "kWh", energy(column), component_name));
    } else if field_name == ports::INTERNAL_HEAT_GAINS_FROM_OCCUPANCY {
        entries.push(entry("Internal energy gains", "kWh", energy(column), component_name));
    }
}

/// `get_building_temperature_deviation_from_set_temperatures`: the six entries of the indoor-air output, in Python's
/// order. The two setpoint-named sums accumulate the differences a temperature below the heating setpoint or above
/// the cooling setpoint leaves, left to right from zero (`py_sum`); the extremes are builtin `min` and `max`, which
/// keep the first value on a tie and let a leading NaN win; the two fixed-name sums are the module functions below.
///
/// # Errors
/// Python's `ValueError` of builtin `min` (and after it `max`) on an empty column.
fn temperature_deviation_kpi_entries(
    column: &[f64],
    seconds_per_timestep: f64,
    facts: &BuildingKpiFacts,
    component_name: &str,
    entries: &mut Vec<KpiEntry>,
) -> Result<(), Refusal> {
    let mut below_heating_set_temperature = Vec::new();
    let mut above_cooling_set_temperature = Vec::new();
    for &temperature in column {
        if temperature < facts.set_heating_temperature_in_celsius {
            below_heating_set_temperature.push(facts.set_heating_temperature_in_celsius - temperature);
        } else if temperature > facts.set_cooling_temperature_in_celsius {
            above_cooling_set_temperature.push(temperature - facts.set_cooling_temperature_in_celsius);
        }
    }
    let heating_degree_hours = py_sum(&below_heating_set_temperature) * seconds_per_timestep / SECONDS_PER_HOUR;
    let cooling_degree_hours = py_sum(&above_cooling_set_temperature) * seconds_per_timestep / SECONDS_PER_HOUR;
    let minimum = builtin_min(column)?;
    let maximum = builtin_max(column)?;
    let heating_name = format!(
        "Temperature deviation of building indoor air temperature being below set temperature {:.1} Celsius",
        facts.set_heating_temperature_in_celsius
    );
    let cooling_name = format!(
        "Temperature deviation of building indoor air temperature being above set temperature {:.1} Celsius",
        facts.set_cooling_temperature_in_celsius
    );
    entries.push(entry(&heating_name, DEGREE_HOURS_UNIT, heating_degree_hours, component_name));
    entries.push(entry(&cooling_name, DEGREE_HOURS_UNIT, cooling_degree_hours, component_name));
    entries.push(entry("Minimum building indoor air temperature reached", "°C", minimum, component_name));
    entries.push(entry("Maximum building indoor air temperature reached", "°C", maximum, component_name));
    entries.push(entry(
        &underheating_degree_hours_kpi(),
        DEGREE_HOURS_UNIT,
        degree_hours_below(
            column,
            facts.set_heating_temperature_in_celsius - UNDERHEATING_TOLERANCE_IN_KELVIN,
            seconds_per_timestep,
        ),
        component_name,
    ));
    entries.push(entry(
        &overheating_degree_hours_kpi(),
        DEGREE_HOURS_UNIT,
        degree_hours_above(column, OVERHEATING_THRESHOLD_IN_CELSIUS, seconds_per_timestep),
        component_name,
    ));
    Ok(())
}

/// `Building.UNDERHEATING_DEGREE_HOURS_KPI`, spelled from the tolerance to one decimal as Python spells it.
fn underheating_degree_hours_kpi() -> String {
    format!(
        "Degree-hours of building indoor air temperature more than {:.1} K below its heating set temperature",
        UNDERHEATING_TOLERANCE_IN_KELVIN
    )
}

/// `Building.OVERHEATING_DEGREE_HOURS_KPI`, spelled from the threshold to one decimal as Python spells it.
fn overheating_degree_hours_kpi() -> String {
    format!("Degree-hours of building indoor air temperature above {:.1} Celsius", OVERHEATING_THRESHOLD_IN_CELSIUS)
}

/// Builtin `min(values)`: keep the first value on a tie, with no NaN special case.
///
/// # Errors
/// Python's `ValueError` for an empty sequence.
fn builtin_min(values: &[f64]) -> Result<f64, Refusal> {
    let first = values.first().ok_or_else(|| Refusal::new("ValueError", "min() arg is an empty sequence"))?;
    Ok(values[1..].iter().fold(*first, |kept, &next| py_min(kept, next)))
}

/// Builtin `max(values)`: keep the first value on a tie, with no NaN special case.
///
/// # Errors
/// Python's `ValueError` for an empty sequence.
fn builtin_max(values: &[f64]) -> Result<f64, Refusal> {
    let first = values.first().ok_or_else(|| Refusal::new("ValueError", "max() arg is an empty sequence"))?;
    Ok(values[1..].iter().fold(*first, |kept, &next| py_max(kept, next)))
}

/// `building.py`'s `degree_hours_below`: `(threshold - temperatures).clip(lower=0.0)` summed with
/// `Series.sum(skipna=False)` -- numpy's `add.reduce`, not the NaN-skipping `Series.sum()` -- then in hours.
///
/// The shared crates have no counterpart of this module function, so it is ported here. A missing temperature is not
/// skipped: `clip` leaves it NaN and `add.reduce` makes the whole sum NaN, so a gap cannot pass for a comfortable
/// hour.
fn degree_hours_below(temperatures: &[f64], threshold_in_celsius: f64, seconds_per_timestep: f64) -> f64 {
    let shortfall: Vec<f64> =
        temperatures.iter().map(|&temperature| py_max(threshold_in_celsius - temperature, 0.0)).collect();
    numpy_sum(&shortfall) * seconds_per_timestep / SECONDS_PER_HOUR
}

/// `building.py`'s `degree_hours_above`: the mirror of [`degree_hours_below`], with the same sums and NaN treatment.
fn degree_hours_above(temperatures: &[f64], threshold_in_celsius: f64, seconds_per_timestep: f64) -> f64 {
    let excess: Vec<f64> =
        temperatures.iter().map(|&temperature| py_max(temperature - threshold_in_celsius, 0.0)).collect();
    numpy_sum(&excess) * seconds_per_timestep / SECONDS_PER_HOUR
}

/// `get_component_kpi_entries`: the five building-information entries, then the output-driven entries of every own
/// output in `all_outputs`' order.
///
/// # Errors
/// Python's `ZeroDivisionError` of the specific heating load, or the `ValueError` of a builtin extreme over an empty
/// indoor-air column.
pub(crate) fn component_kpi_entries(
    run: &ComponentRun<'_>,
    facts: &BuildingKpiFacts,
) -> Result<Vec<KpiEntry>, Refusal> {
    let component_name = run.component_name();
    let seconds_per_timestep = run.simulation_parameters().seconds_per_timestep as f64;
    let mut entries = building_information_kpi_entries(component_name, facts)?;
    for (output, column) in run.own_outputs() {
        output_energy_kpi_entries(&output.field_name, column, seconds_per_timestep, component_name, &mut entries);
        if output.field_name == ports::TEMPERATURE_INDOOR_AIR {
            temperature_deviation_kpi_entries(column, seconds_per_timestep, facts, component_name, &mut entries)?;
        }
    }
    Ok(entries)
}

/// `get_cost_opex`: a building whose configuration states neither a maintenance rate nor an investment reports the
/// zero default; one that states both reports its maintenance over the simulated period under the BUILDING tag.
/// `self.calc_maintenance_cost()` is the trait's `T::calc_maintenance_cost(run)`, which reads the capital costs.
///
/// # Errors
/// A `ValueError` refusal for a capex field that is neither a number nor `None`, or the refusal of the capital costs.
pub(crate) fn cost_opex<T: ComponentKpis>(run: &ComponentRun<'_>) -> Result<OpexCostDataClass, Refusal> {
    // The immutable borrow ends here: `calc_maintenance_cost` computes capex, which borrows the same configuration
    // mutably (Python's is one mutable object) to call `get_cost_capex`.
    let (maintenance, investment) = {
        let config = run.config();
        (config.optional_f64("maintenance_costs_in_euro_per_year")?, config.optional_f64("investment_costs_in_euro")?)
    };
    if missing_or_zero(maintenance) || missing_or_zero(investment) {
        return Ok(OpexCostDataClass::get_default_opex_cost_data_class());
    }
    Ok(OpexCostDataClass {
        opex_energy_cost_in_euro: 0.0,
        opex_maintenance_cost_in_euro: T::calc_maintenance_cost(run)?,
        co2_footprint_in_kg: 0.0,
        total_consumption_in_kwh: 0.0,
        loadtype: LoadTypes::Any,
        consumption_for_space_heating_in_kwh: 0.0,
        consumption_for_domestic_hot_water_in_kwh: 0.0,
        kpi_tag: Some(KpiTagEnumClass::Building),
    })
}

/// `get_cost_capex`: a building without a lifetime, an investment or a production footprint costs nothing; one with
/// all three prorates the two one-time figures through the shared `prorate_to_simulated_period`, with zero maintenance
/// (no rate is configured for a building), and leaves the remaining fields at their dataclass defaults.
///
/// Python's `Building.get_cost_capex` does not call `overwrite_config_values_with_new_capex_values`, so neither does
/// this: the configuration is read, never rewritten.
///
/// # Errors
/// A `ValueError` refusal for a capex field that is neither a number nor `None`.
pub(crate) fn cost_capex(config: &Fields, parameters: &SimulationParameters) -> Result<CapexCostDataClass, Refusal> {
    let lifetime = config.optional_f64("lifetime_in_years")?;
    let investment = config.optional_f64("investment_costs_in_euro")?;
    let footprint = config.optional_f64("device_co2_footprint_in_kg")?;
    match (lifetime, investment, footprint) {
        (Some(lifetime), Some(investment), Some(footprint))
            if lifetime != 0.0 && investment != 0.0 && footprint != 0.0 =>
        {
            let prorated = prorate_to_simulated_period(investment, footprint, 0.0, lifetime, parameters);
            Ok(CapexCostDataClass {
                capex_investment_cost_in_euro: investment,
                device_co2_footprint_in_kg: footprint,
                lifetime_in_years: lifetime,
                capex_investment_cost_for_simulated_period_in_euro: prorated.investment_for_simulated_period_in_euro,
                device_co2_footprint_for_simulated_period_in_kg: prorated.co2_footprint_for_simulated_period_in_kg,
                maintenance_costs_in_euro_per_year: 0.0,
                maintenance_cost_per_simulated_period_in_euro: 0.0,
                subsidy_as_percentage_of_investment_costs: 0.0,
                kpi_tag: None,
            })
        }
        // `value in [None, 0.0]`: a missing or zero figure gives Python's zeroed default over a one-year lifetime.
        _ => Ok(CapexCostDataClass::get_default_capex_cost_data_class()),
    }
}

/// `value in [None, 0.0]`: Python's test of an optional capex figure.
fn missing_or_zero(value: Option<f64>) -> bool {
    value.is_none_or(|number| number == 0.0)
}

#[cfg(test)]
mod tests {
    use std::cell::RefCell;

    use hisim_component::loadtypes::Units;
    use hisim_postprocessing::{OutputColumn, Results};
    use serde_json::json;

    use super::*;
    use crate::BuildingTwin;

    /// One day of 900 s steps, or `timesteps` steps of `seconds` seconds when a test names them.
    fn parameters(timesteps: i64, seconds: i64) -> SimulationParameters {
        serde_json::from_value(json!({
            "start_date": "2021-01-01T00:00:00", "end_date": "2021-01-02T00:00:00",
            "seconds_per_timestep": seconds, "year": 2021, "timesteps": timesteps, "country": "DE",
            "weather_year": null, "part_load_above_seconds": 0.0, "surplus_control": false,
            "multiple_buildings": false
        }))
        .expect("simulation parameters")
    }

    /// One output of the building, or of another component when `component` names one.
    fn output(component: &str, field_name: &str) -> OutputColumn {
        OutputColumn {
            component_name: component.into(),
            building_label: String::new(),
            field_name: field_name.into(),
            load_type: LoadTypes::Any.name().into(),
            unit: Units::Watt.name().into(),
            postprocessing_flags: Vec::new(),
        }
    }

    /// The results of a run whose outputs are `(component, field name, column)` triples.
    fn results(columns: &[(&str, &str, Vec<f64>)], seconds: i64) -> Results {
        let outputs = columns.iter().map(|(component, field, _)| output(component, field)).collect();
        let values = columns.iter().map(|(_, _, column)| column.clone()).collect();
        Results::new(outputs, values, seconds).expect("one column per output")
    }

    /// Round building facts: a 1000 W heating load over 100 m², a 50 m² roof and the setpoints 20 °C and 25 °C.
    fn facts() -> BuildingKpiFacts {
        BuildingKpiFacts {
            heating_load_in_watt: 1000.0,
            scaled_conditioned_floor_area_in_m2: 100.0,
            rooftop_area_in_m2: 50.0,
            tabula_ref_energy_need_for_heating_in_kilowatthour_per_m2_per_year: 80.0,
            set_heating_temperature_in_celsius: 20.0,
            set_cooling_temperature_in_celsius: 25.0,
        }
    }

    /// The entries of a run with the given columns and step length.
    fn entries_of(columns: &[(&str, &str, Vec<f64>)], seconds: i64) -> Result<Vec<KpiEntry>, Refusal> {
        let results = results(columns, seconds);
        let timesteps = results.timesteps() as i64;
        let parameters = parameters(timesteps, seconds);
        let config = RefCell::new(Fields::default());
        let run = ComponentRun::new("Building", &config, &parameters, &results);
        component_kpi_entries(&run, &facts())
    }

    /// The value of the named entry.
    fn value_of(entries: &[KpiEntry], name: &str) -> f64 {
        let found = entries.iter().find(|entry| entry.name == name).unwrap_or_else(|| panic!("no {name} entry"));
        match found.value {
            Some(KpiValue::Number(number)) => number,
            _ => panic!("{name} is not a number"),
        }
    }

    /// A configuration whose capex fields are all `None`, or hold the three figures a test names.
    fn config(lifetime: Option<f64>, investment: Option<f64>, footprint: Option<f64>) -> Fields {
        serde_json::from_value(json!({
            "lifetime_in_years": lifetime, "investment_costs_in_euro": investment,
            "device_co2_footprint_in_kg": footprint,
            "maintenance_costs_in_euro_per_year": null, "subsidy_as_percentage_of_investment_costs": null
        }))
        .expect("a configuration")
    }

    /// An output-driven entry exists only when the component itself has the output it reads; the five building
    /// information entries are reported once whatever the outputs are.
    #[test]
    fn an_entry_exists_only_when_the_building_has_the_output_it_reads() {
        let day = vec![1000.0; 96];
        let solar = entries_of(&[("Building", ports::SOLAR_GAIN_THROUGH_WINDOWS, day.clone())], 900)
            .expect("the solar entries");
        assert_eq!(solar.len(), 5 + 1);
        assert_eq!(value_of(&solar, "Solar energy gains"), 24.0);
        assert!(!solar.iter().any(|entry| entry.name == "Theoretical heating demand"));
        assert!(!solar.iter().any(|entry| entry.name.contains("Minimum building")));

        let indoor =
            entries_of(&[("Building", ports::TEMPERATURE_INDOOR_AIR, day.clone())], 900).expect("the indoor entries");
        assert_eq!(indoor.len(), 5 + 6);
        assert_eq!(value_of(&indoor, "Minimum building indoor air temperature reached"), 1000.0);

        // A foreign component's output of the same name is not this building's column.
        let foreign = entries_of(&[("Other", ports::SOLAR_GAIN_THROUGH_WINDOWS, day)], 900)
            .expect("only the information entries");
        assert_eq!(foreign.len(), 5);
        assert!(foreign.iter().all(|entry| entry.description.as_deref() == Some("Building")));
    }

    /// A constant power of 1000 W over one day of 900 s steps is 1000 W times 24 h, i.e. 24 kWh; the signed demand
    /// splits into its heating and its cooling part, and the gains series report the whole column.
    #[test]
    fn a_constant_power_over_a_day_is_the_power_times_24_hours() {
        let day = vec![1000.0; 96];
        let cooling_day = vec![-1000.0; 96];
        let entries = entries_of(
            &[
                ("Building", ports::THEORETICAL_THERMAL_BUILDING_DEMAND, day.clone()),
                ("Building", ports::SOLAR_GAIN_THROUGH_WINDOWS, day.clone()),
                ("Building", ports::INTERNAL_HEAT_GAINS_FROM_OCCUPANCY, day),
            ],
            900,
        )
        .expect("the energy entries");
        assert_eq!(value_of(&entries, "Theoretical heating demand"), 24.0);
        assert_eq!(value_of(&entries, "Theoretical cooling demand"), 0.0);
        assert_eq!(value_of(&entries, "Solar energy gains"), 24.0);
        assert_eq!(value_of(&entries, "Internal energy gains"), 24.0);

        let negative = entries_of(&[("Building", ports::THEORETICAL_THERMAL_BUILDING_DEMAND, cooling_day)], 900)
            .expect("the cooling entries");
        assert_eq!(value_of(&negative, "Theoretical heating demand"), 0.0);
        assert_eq!(value_of(&negative, "Theoretical cooling demand"), -24.0);
    }

    /// One kelvin below the heating setpoint's tolerance for a whole day is 24 K*h of underheating, and one kelvin
    /// above the fixed overheating limit is 24 K*h; a gap in the series makes both sums NaN rather than comfortable.
    #[test]
    fn degree_hours_count_only_the_shortfall_and_a_missing_temperature_is_not_comfortable() {
        let at_tolerance = vec![19.0; 96]; // 20 - 1 K tolerance: exactly on the threshold.
        assert_eq!(degree_hours_below(&at_tolerance, 19.0, 900.0), 0.0);
        let cold = vec![18.0; 96];
        assert_eq!(degree_hours_below(&cold, 19.0, 900.0), 24.0);
        assert_eq!(degree_hours_above(&cold, 26.0, 900.0), 0.0);
        // The named KPIs use the setpoint minus the tolerance and the fixed threshold, in hours.
        let entries =
            entries_of(&[("Building", ports::TEMPERATURE_INDOOR_AIR, cold)], 900).expect("the temperature entries");
        assert_eq!(value_of(&entries, &underheating_degree_hours_kpi()), 24.0);
        assert_eq!(value_of(&entries, &overheating_degree_hours_kpi()), 0.0);
        assert_eq!(value_of(&entries, "Minimum building indoor air temperature reached"), 18.0);
        assert_eq!(value_of(&entries, "Maximum building indoor air temperature reached"), 18.0);
        // Two degrees below the heating setpoint for 24 h are 48 °C*h of deviation.
        assert_eq!(
            value_of(
                &entries,
                "Temperature deviation of building indoor air temperature being below set temperature 20.0 Celsius"
            ),
            48.0
        );

        let mut with_gap = vec![18.0; 96];
        with_gap[0] = f64::NAN;
        assert!(degree_hours_below(&with_gap, 19.0, 900.0).is_nan());
        assert!(degree_hours_above(&with_gap, 26.0, 900.0).is_nan());
    }

    /// Python's builtin extremes keep the first value on a tie and let a leading NaN win; an empty column refuses
    /// with its `ValueError`, as does a zero floor area with its `ZeroDivisionError`.
    #[test]
    fn the_extremes_are_builtin_and_the_two_empty_or_zero_edges_refuse() {
        assert_eq!(builtin_min(&[2.0, 1.0, 1.0]).expect("a minimum"), 1.0);
        assert_eq!(builtin_max(&[1.0, 2.0, 2.0]).expect("a maximum"), 2.0);
        assert!(builtin_min(&[f64::NAN, 1.0]).expect("a minimum").is_nan());
        assert_eq!(builtin_min(&[1.0, f64::NAN]).expect("a minimum"), 1.0);
        assert_eq!(builtin_min(&[]).expect_err("no values").class_name, "ValueError");
        assert_eq!(builtin_max(&[]).expect_err("no values").class_name, "ValueError");
        assert_eq!(
            entries_of(&[("Building", ports::TEMPERATURE_INDOOR_AIR, Vec::new())], 900)
                .expect_err("an empty indoor-air column")
                .class_name,
            "ValueError"
        );
        let results = results(&[], 900);
        let parameters = parameters(0, 900);
        let config = RefCell::new(Fields::default());
        let run = ComponentRun::new("Building", &config, &parameters, &results);
        let mut no_area = facts();
        no_area.scaled_conditioned_floor_area_in_m2 = 0.0;
        assert_eq!(
            component_kpi_entries(&run, &no_area).expect_err("a zero floor area").class_name,
            "ZeroDivisionError"
        );
    }

    /// A building with no configured device costs nothing to buy and nothing to run; a priced building prorates its
    /// investment over its lifetime and the simulated fraction of a year, with zero maintenance either way.
    #[test]
    fn a_building_without_device_figures_costs_nothing_and_a_priced_one_prorates() {
        // `Building` models a device, so it does not take the deviceless defaults: the zeros below are the
        // configuration's answer, not the flag's.
        const { assert!(!<BuildingTwin as ComponentKpis>::MODELS_NO_DEVICE) };
        let free = config(None, None, None);
        let year = parameters(35040, 900);
        assert_eq!(
            cost_capex(&free, &year).expect("the zero capex"),
            CapexCostDataClass::get_default_capex_cost_data_class()
        );
        let results = results(&[], 900);
        let config_ref = RefCell::new(free);
        let run = ComponentRun::new("Building", &config_ref, &year, &results);
        assert_eq!(
            cost_opex::<BuildingTwin>(&run).expect("the zero opex"),
            OpexCostDataClass::get_default_opex_cost_data_class()
        );

        let priced = config(Some(10.0), Some(3650.0), Some(1000.0));
        let capex = cost_capex(&priced, &year).expect("the prorated capex");
        assert_eq!(capex.capex_investment_cost_in_euro, 3650.0);
        assert_eq!(capex.lifetime_in_years, 10.0);
        assert_eq!(capex.capex_investment_cost_for_simulated_period_in_euro, 365.0);
        assert_eq!(capex.device_co2_footprint_for_simulated_period_in_kg, 100.0);
        assert_eq!(capex.maintenance_cost_per_simulated_period_in_euro, 0.0);
        assert_eq!(capex.kpi_tag, None);
        // A zero of any one figure is Python's zeroed default too.
        assert_eq!(
            cost_capex(&config(Some(10.0), Some(0.0), Some(1000.0)), &year).expect("a zero investment"),
            CapexCostDataClass::get_default_capex_cost_data_class()
        );
    }

    /// A building whose configuration states both a maintenance rate and an investment reports its opex under the
    /// BUILDING tag; its maintenance is the capital costs' zero maintenance for the simulated period.
    #[test]
    fn a_priced_building_reports_its_maintenance_under_the_building_tag() {
        let mut configuration = config(Some(10.0), Some(3650.0), Some(1000.0));
        configuration.set("maintenance_costs_in_euro_per_year", json!(100.0));
        let parameters = parameters(96, 900);
        let results = results(&[], 900);
        let shared = RefCell::new(configuration);
        let run = ComponentRun::new("Building", &shared, &parameters, &results);
        let opex = cost_opex::<BuildingTwin>(&run).expect("the opex");
        assert_eq!(opex.kpi_tag, Some(KpiTagEnumClass::Building));
        assert_eq!(opex.loadtype, LoadTypes::Any);
        assert_eq!(opex.opex_maintenance_cost_in_euro, 0.0);
        assert_eq!(opex.opex_energy_cost_in_euro, 0.0);
        assert_eq!(opex.total_consumption_in_kwh, 0.0);
    }
}
