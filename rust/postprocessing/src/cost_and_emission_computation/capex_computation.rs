//! `capex_computation.py`: a component's capital costs and production emissions, from its configuration or from the
//! device cost table, cut down to the simulated period (bead 4fhq.37.7).
//!
//! The proration is straight-line at a zero discount rate over a fixed 365-day year: investment and embodied CO2 are
//! divided by the lifetime and scaled by the simulated fraction of a year, maintenance (already a yearly rate) only
//! scaled. Every figure of the result is rounded to two decimals, as Python's `round(x, 2)`.
//!
//! A component's `get_cost_capex` then writes the rounded figures back into its configuration
//! ([`CapexComputationHelperFunctions::overwrite_config_values_with_new_capex_values`]), so every later capex of the
//! same component reads them from there instead of from the table.

use hisim_component::loadtypes::{ComponentType, Units};
use hisim_component::numbers::py_round;
use hisim_component::{Fields, Refusal, SimulationParameters};
use hisim_configuration::EmissionFactorsAndCostsForDevicesConfig;
use serde_json::Value;

use crate::{CapexCostDataClass, KpiTagEnumClass};

/// A fixed 365-day year, in s, ignoring leap years so that historical outputs stay reproducible.
pub const SECONDS_PER_YEAR: f64 = 365.0 * 24.0 * 60.0 * 60.0;

/// The configuration fields that hold a component's own capex figures, in Python's order; all `None` means the
/// device cost table decides them.
const CONFIG_CAPEX_FIELDS: [&str; 5] = [
    "investment_costs_in_euro",
    "device_co2_footprint_in_kg",
    "lifetime_in_years",
    "maintenance_costs_in_euro_per_year",
    "subsidy_as_percentage_of_investment_costs",
];

/// `ProratedCapexFigures`: the three capex figures of one component, cut down to the simulated period, unrounded.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct ProratedCapexFigures {
    /// The share of the investment that falls on the simulated period, in euro.
    pub investment_for_simulated_period_in_euro: f64,
    /// The share of the embodied CO2 that falls on the simulated period, in kg.
    pub co2_footprint_for_simulated_period_in_kg: f64,
    /// The maintenance over the simulated period, in euro.
    pub maintenance_for_simulated_period_in_euro: f64,
}

/// `prorate_to_simulated_period`: the one-time figures over the lifetime, then times the simulated fraction of a year;
/// the yearly maintenance only times that fraction.
#[must_use]
pub fn prorate_to_simulated_period(
    investment_in_euro: f64,
    co2_footprint_in_kg: f64,
    maintenance_in_euro_per_year: f64,
    lifetime_in_years: f64,
    simulation_parameters: &SimulationParameters,
) -> ProratedCapexFigures {
    let fraction_of_year_simulated = simulation_parameters.duration_in_seconds() / SECONDS_PER_YEAR;
    ProratedCapexFigures {
        investment_for_simulated_period_in_euro: (investment_in_euro / lifetime_in_years) * fraction_of_year_simulated,
        co2_footprint_for_simulated_period_in_kg: (co2_footprint_in_kg / lifetime_in_years)
            * fraction_of_year_simulated,
        maintenance_for_simulated_period_in_euro: maintenance_in_euro_per_year * fraction_of_year_simulated,
    }
}

/// The lifetime figures before proration: from the table or from the configuration.
struct LifetimeFigures {
    investment_in_euro: f64,
    co2_footprint_in_kg: f64,
    lifetime_in_years: f64,
    maintenance_in_euro_per_year: f64,
    subsidy_as_percentage_of_investment_costs: f64,
}

/// `CapexComputationHelperFunctions`.
pub struct CapexComputationHelperFunctions;

impl CapexComputationHelperFunctions {
    /// `compute_capex_costs_and_emissions`: the capex of a component of `size_of_energy_system` in `unit`.
    ///
    /// When the configuration's five capex fields are all `None`, the device cost table of the run's year and country
    /// gives the figures per unit of size; otherwise the configuration's own numbers are used as they are.
    ///
    /// # Errors
    /// Python's `ValueError` for a unit the table has no figures per, a table figure that is `None`, or capex fields
    /// that are neither all `None` nor all numbers; `KeyError` from the table lookup.
    pub fn compute_capex_costs_and_emissions(
        simulation_parameters: &SimulationParameters,
        component_type: ComponentType,
        unit: Units,
        size_of_energy_system: f64,
        config: &Fields,
        kpi_tag: Option<KpiTagEnumClass>,
    ) -> Result<CapexCostDataClass, Refusal> {
        let values = CONFIG_CAPEX_FIELDS.map(|field| config.value(field).cloned());
        let values = values.into_iter().collect::<Result<Vec<Value>, Refusal>>()?;
        let figures = if values.iter().all(Value::is_null) {
            figures_from_table(simulation_parameters, component_type, unit, size_of_energy_system)?
        } else {
            figures_from_config(&values)?
        };
        let prorated = prorate_to_simulated_period(
            figures.investment_in_euro,
            figures.co2_footprint_in_kg,
            figures.maintenance_in_euro_per_year,
            figures.lifetime_in_years,
            simulation_parameters,
        );
        Ok(CapexCostDataClass {
            capex_investment_cost_in_euro: py_round(figures.investment_in_euro, 2),
            device_co2_footprint_in_kg: py_round(figures.co2_footprint_in_kg, 2),
            lifetime_in_years: py_round(figures.lifetime_in_years, 2),
            capex_investment_cost_for_simulated_period_in_euro: py_round(
                prorated.investment_for_simulated_period_in_euro,
                2,
            ),
            device_co2_footprint_for_simulated_period_in_kg: py_round(
                prorated.co2_footprint_for_simulated_period_in_kg,
                2,
            ),
            maintenance_costs_in_euro_per_year: py_round(figures.maintenance_in_euro_per_year, 2),
            maintenance_cost_per_simulated_period_in_euro: py_round(
                prorated.maintenance_for_simulated_period_in_euro,
                2,
            ),
            subsidy_as_percentage_of_investment_costs: py_round(figures.subsidy_as_percentage_of_investment_costs, 2),
            kpi_tag,
        })
    }

    /// `overwrite_config_values_with_new_capex_values`: write the capex figures into the configuration's five capex
    /// fields, as Python assigns them to the component's configuration object.
    pub fn overwrite_config_values_with_new_capex_values(config: &mut Fields, capex: &CapexCostDataClass) {
        let figures = [
            capex.capex_investment_cost_in_euro,
            capex.device_co2_footprint_in_kg,
            capex.lifetime_in_years,
            capex.maintenance_costs_in_euro_per_year,
            capex.subsidy_as_percentage_of_investment_costs,
        ];
        for (field, figure) in CONFIG_CAPEX_FIELDS.into_iter().zip(figures) {
            config.set(field, serde_json::Number::from_f64(figure).map_or(Value::Null, Value::Number));
        }
    }
}

/// The device cost table's figures for the component type, scaled by its size in the unit they are given per.
fn figures_from_table(
    simulation_parameters: &SimulationParameters,
    component_type: ComponentType,
    unit: Units,
    size_of_energy_system: f64,
) -> Result<LifetimeFigures, Refusal> {
    let table = EmissionFactorsAndCostsForDevicesConfig::get_values_for_year(
        simulation_parameters.year,
        component_type,
        &simulation_parameters.country,
    )?;
    let (investment_per_unit, co2_per_unit) = match unit {
        Units::Kilowatt => (table.investment_costs_in_euro_per_kw, table.co2_footprint_in_kg_per_kw),
        Units::Kwh => (table.investment_costs_in_euro_per_kwh, table.co2_footprint_in_kg_per_kwh),
        Units::Liter => (table.investment_costs_in_euro_per_liter, table.co2_footprint_in_kg_per_liter),
        Units::SquareMeter => (table.investment_costs_in_euro_per_m2, table.co2_footprint_in_kg_per_m2),
        Units::Any => (table.investment_costs_in_euro, table.co2_footprint_in_kg),
        other => {
            return Err(Refusal::value_error(format!(
                "Unit {} of the energy system is not valid or not implemented yet.",
                other.qualified_name()
            )))
        }
    };
    let missing = |what: &str| {
        Refusal::value_error(format!(
            "{what}_in_{}_per_size_unit for component {} with unit {} must not be None.",
            if what == "investment_costs" { "euro" } else { "kg" },
            component_type.qualified_name(),
            unit.qualified_name()
        ))
    };
    let investment_in_euro = investment_per_unit.ok_or_else(|| missing("investment_costs"))? * size_of_energy_system;
    let co2_footprint_in_kg = co2_per_unit.ok_or_else(|| missing("co2_footprint"))? * size_of_energy_system;
    Ok(LifetimeFigures {
        investment_in_euro,
        co2_footprint_in_kg,
        lifetime_in_years: table.technical_lifetime_in_years,
        maintenance_in_euro_per_year: investment_in_euro * table.maintenance_costs_as_percentage_of_investment_per_year,
        subsidy_as_percentage_of_investment_costs: table.subsidy_as_percentage_of_investment_costs,
    })
}

/// The configuration's own figures, all numbers, in [`CONFIG_CAPEX_FIELDS`]' order.
fn figures_from_config(values: &[Value]) -> Result<LifetimeFigures, Refusal> {
    let numbers: Option<Vec<f64>> = values.iter().map(Value::as_f64).collect();
    let numbers = numbers.ok_or_else(|| {
        Refusal::value_error(format!(
            "Config values have wrong type: {}; a run without Python reads capex fields that are all None or all \
             numbers.",
            values.iter().map(ToString::to_string).collect::<Vec<_>>().join(", ")
        ))
    })?;
    Ok(LifetimeFigures {
        investment_in_euro: numbers[0],
        co2_footprint_in_kg: numbers[1],
        lifetime_in_years: numbers[2],
        maintenance_in_euro_per_year: numbers[3],
        subsidy_as_percentage_of_investment_costs: numbers[4],
    })
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    /// A run of `timesteps` steps of 900 s in Germany in 2021.
    fn parameters(timesteps: i64) -> SimulationParameters {
        serde_json::from_value(json!({
            "start_date": "2021-01-01T00:00:00", "end_date": "2022-01-01T00:00:00", "seconds_per_timestep": 900,
            "year": 2021, "timesteps": timesteps, "country": "DE", "weather_year": null, "part_load_above_seconds": 0.0,
            "surplus_control": false, "multiple_buildings": false
        }))
        .unwrap()
    }

    /// A configuration whose five capex fields hold the given values.
    fn config(values: [Value; 5]) -> Fields {
        let object: serde_json::Map<String, Value> =
            CONFIG_CAPEX_FIELDS.iter().map(|field| (*field).to_owned()).zip(values).collect();
        serde_json::from_value(Value::Object(object)).unwrap()
    }

    fn unset() -> Fields {
        config([Value::Null, Value::Null, Value::Null, Value::Null, Value::Null])
    }

    /// Without its own figures a heat pump is costed per kW from the table of its country (2021 falls back to the
    /// table's first year), and a 365-day run carries one lifetime-year of the investment and one year of maintenance.
    #[test]
    fn the_table_costs_a_device_per_unit_of_size_and_a_year_carries_one_lifetime_year() {
        let table =
            EmissionFactorsAndCostsForDevicesConfig::get_values_for_year(2021, ComponentType::HeatPump, "DE").unwrap();
        let per_kw = table.investment_costs_in_euro_per_kw.unwrap();
        let capex = CapexComputationHelperFunctions::compute_capex_costs_and_emissions(
            &parameters(35_040),
            ComponentType::HeatPump,
            Units::Kilowatt,
            8.0,
            &unset(),
            Some(KpiTagEnumClass::HeatpumpSpaceHeating),
        )
        .unwrap();
        assert_eq!(capex.capex_investment_cost_in_euro, py_round(per_kw * 8.0, 2));
        let maintenance = per_kw * 8.0 * table.maintenance_costs_as_percentage_of_investment_per_year;
        assert_eq!(capex.maintenance_costs_in_euro_per_year, py_round(maintenance, 2));
        assert_eq!(capex.maintenance_cost_per_simulated_period_in_euro, py_round(maintenance, 2));
        let per_year = per_kw * 8.0 / table.technical_lifetime_in_years;
        assert_eq!(capex.capex_investment_cost_for_simulated_period_in_euro, py_round(per_year, 2));
        assert_eq!(capex.kpi_tag, Some(KpiTagEnumClass::HeatpumpSpaceHeating));
    }

    /// The figures written back into the configuration cost the device again to the same totals, and a shorter run
    /// carries its share of the year.
    #[test]
    fn the_overwritten_configuration_costs_the_same_and_a_week_carries_its_share() {
        let year = parameters(35_040);
        let first = CapexComputationHelperFunctions::compute_capex_costs_and_emissions(
            &year,
            ComponentType::HeatPump,
            Units::Kilowatt,
            8.0,
            &unset(),
            None,
        )
        .unwrap();
        let mut overwritten = unset();
        CapexComputationHelperFunctions::overwrite_config_values_with_new_capex_values(&mut overwritten, &first);
        assert_eq!(overwritten.f64("lifetime_in_years").unwrap(), first.lifetime_in_years);
        let again = |parameters: &SimulationParameters| {
            CapexComputationHelperFunctions::compute_capex_costs_and_emissions(
                parameters,
                ComponentType::Battery,
                Units::Watt,
                0.0,
                &overwritten,
                None,
            )
            .unwrap()
        };
        let second = again(&year);
        assert_eq!(second.capex_investment_cost_in_euro, first.capex_investment_cost_in_euro);
        assert_eq!(second.maintenance_costs_in_euro_per_year, first.maintenance_costs_in_euro_per_year);
        let week = again(&parameters(672));
        let share = 672.0 * 900.0 / SECONDS_PER_YEAR;
        let expected = py_round(first.maintenance_costs_in_euro_per_year * share, 2);
        assert_eq!(week.maintenance_cost_per_simulated_period_in_euro, expected);
    }

    /// Capex fields partly set, and a unit the table has no figures per, are refused as Python refuses them.
    #[test]
    fn mixed_fields_and_a_unit_without_figures_are_refused() {
        let mixed = config([json!(1000.0), Value::Null, json!(20), Value::Null, Value::Null]);
        let refusal = CapexComputationHelperFunctions::compute_capex_costs_and_emissions(
            &parameters(96),
            ComponentType::HeatPump,
            Units::Kilowatt,
            8.0,
            &mixed,
            None,
        );
        assert_eq!(refusal.unwrap_err().class_name, "ValueError");
        let refusal = CapexComputationHelperFunctions::compute_capex_costs_and_emissions(
            &parameters(96),
            ComponentType::HeatPump,
            Units::Watt,
            8.0,
            &unset(),
            None,
        );
        assert!(refusal.unwrap_err().message.contains("is not valid or not implemented yet"));
    }
}
