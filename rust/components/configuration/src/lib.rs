//! `hisim/components/configuration.py` in Rust: the fuel price and emission table and the device cost table every
//! component's opex and capex read (bead 4fhq.37.7).
//!
//! The tables themselves are Python dicts; `techno_economic_parameters` is their generated mirror
//! (`python -m tests.rust_references.cost_tables --write`). The lookups refuse as Python's do, with `KeyError`. A
//! country `PlaceholderCountryFactors` registers at run time is not in the mirror: a run without Python costs only the
//! countries the dicts carry.

use hisim_component::loadtypes::ComponentType;
use hisim_component::Refusal;
use serde::Serialize;

mod techno_economic_parameters;

use techno_economic_parameters::{CAPEX_TECHNO_ECONOMIC_PARAMETERS, OPEX_TECHNO_ECONOMIC_PARAMETERS};

/// `EmissionFactorsAndCostsForFuelsConfig`: one country's fuel prices and emission factors in one year.
#[derive(Debug, Clone, Copy, PartialEq, Serialize)]
pub struct EmissionFactorsAndCostsForFuelsConfig {
    /// In EUR/kWh.
    pub electricity_costs_in_euro_per_kwh: f64,
    /// In kgCO2eq/kWh.
    pub electricity_footprint_in_kg_per_kwh: f64,
    /// In EUR/kWh.
    pub electricity_to_grid_revenue_in_euro_per_kwh: f64,
    /// In EUR/kWh.
    pub gas_costs_in_euro_per_kwh: f64,
    /// In kgCO2eq/kWh.
    pub gas_footprint_in_kg_per_kwh: f64,
    /// In EUR/l.
    pub oil_costs_in_euro_per_l: f64,
    /// In kgCO2eq/l.
    pub oil_footprint_in_kg_per_l: f64,
    /// In EUR/l.
    pub diesel_costs_in_euro_per_l: f64,
    /// In kgCO2eq/l.
    pub diesel_footprint_in_kg_per_l: f64,
    /// In EUR/t.
    pub pellet_costs_in_euro_per_t: f64,
    /// In kgCO2eq/kWh.
    pub pellet_footprint_in_kg_per_kwh: f64,
    /// In EUR/t.
    pub wood_chip_costs_in_euro_per_t: f64,
    /// In kgCO2eq/kWh.
    pub wood_chip_footprint_in_kg_per_kwh: f64,
    /// In EUR/kWh.
    pub district_heating_costs_in_euro_per_kwh: f64,
    /// In kgCO2eq/kWh.
    pub district_heating_footprint_in_kg_per_kwh: f64,
    /// In EUR/kWh.
    pub green_hydrogen_gas_costs_in_euro_per_kwh: f64,
    /// In kgCO2eq/kWh.
    pub green_hydrogen_gas_footprint_in_kg_per_kwh: f64,
}

impl EmissionFactorsAndCostsForFuelsConfig {
    /// `get_values_for_year`: the country's factors in the year.
    ///
    /// # Errors
    /// Python's `KeyError` for a country the table does not hold, or a year it does not hold for the country.
    pub fn get_values_for_year(year: i64, country: &str) -> Result<Self, Refusal> {
        if !OPEX_TECHNO_ECONOMIC_PARAMETERS.iter().any(|(held, _, _)| *held == country) {
            return Err(Refusal::new(
                "KeyError",
                format!("No Emission and cost factors implemented yet for the country '{country}'."),
            ));
        }
        OPEX_TECHNO_ECONOMIC_PARAMETERS
            .iter()
            .find(|(held, held_year, _)| *held == country && *held_year == year)
            .map(|(_, _, factors)| *factors)
            .ok_or_else(|| {
                Refusal::new(
                    "KeyError",
                    format!("No Emission and cost factors implemented yet for the year {year} in {country}."),
                )
            })
    }
}

/// `EmissionFactorsAndCostsForDevicesConfig`: one device type's costs and footprints in one country and year, per unit
/// of the size it is costed by.
#[derive(Debug, Clone, Copy, PartialEq, Serialize)]
pub struct EmissionFactorsAndCostsForDevicesConfig {
    /// The device's technical lifetime, in years.
    pub technical_lifetime_in_years: f64,
    /// Its yearly maintenance, as a share of the investment.
    pub maintenance_costs_as_percentage_of_investment_per_year: f64,
    /// The subsidy, as a percentage of the investment.
    pub subsidy_as_percentage_of_investment_costs: f64,
    /// The investment per kW of size, in EUR/kW.
    pub investment_costs_in_euro_per_kw: Option<f64>,
    /// The investment per kWh of size, in EUR/kWh.
    pub investment_costs_in_euro_per_kwh: Option<f64>,
    /// The investment per litre of size, in EUR/l.
    pub investment_costs_in_euro_per_liter: Option<f64>,
    /// The investment per m² of size, in EUR/m².
    pub investment_costs_in_euro_per_m2: Option<f64>,
    /// The investment of a device without a size, in EUR.
    pub investment_costs_in_euro: Option<f64>,
    /// The production's CO2 per kW of size, in kg/kW.
    pub co2_footprint_in_kg_per_kw: Option<f64>,
    /// The production's CO2 per kWh of size, in kg/kWh.
    pub co2_footprint_in_kg_per_kwh: Option<f64>,
    /// The production's CO2 per litre of size, in kg/l.
    pub co2_footprint_in_kg_per_liter: Option<f64>,
    /// The production's CO2 per m² of size, in kg/m².
    pub co2_footprint_in_kg_per_m2: Option<f64>,
    /// The production's CO2 of a device without a size, in kg.
    pub co2_footprint_in_kg: Option<f64>,
}

impl EmissionFactorsAndCostsForDevicesConfig {
    /// `get_values_for_year`: the device type's figures in the country and year, or in the country's first year when
    /// the table does not hold the year (Python logs a warning and falls back the same way).
    ///
    /// # Errors
    /// Python's `KeyError` for a country the table does not hold, or a device type it does not hold in that year.
    pub fn get_values_for_year(year: i64, device: ComponentType, country: &str) -> Result<Self, Refusal> {
        let first_year = CAPEX_TECHNO_ECONOMIC_PARAMETERS
            .iter()
            .find(|(held, _, _, _)| *held == country)
            .map(|(_, held_year, _, _)| *held_year)
            .ok_or_else(|| Refusal::new("KeyError", format!("No data available for country '{country}'.")))?;
        let year = if CAPEX_TECHNO_ECONOMIC_PARAMETERS
            .iter()
            .any(|(held, held_year, _, _)| *held == country && *held_year == year)
        {
            year
        } else {
            first_year
        };
        CAPEX_TECHNO_ECONOMIC_PARAMETERS
            .iter()
            .find(|(held, held_year, held_device, _)| *held == country && *held_year == year && *held_device == device)
            .map(|(_, _, _, figures)| *figures)
            .ok_or_else(|| {
                Refusal::new(
                    "KeyError",
                    format!(
                        "No data available for device '{}' in country '{country}' for year {year}.",
                        device.qualified_name()
                    ),
                )
            })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Every country of the fuel table answers for each of its years, and an unknown country or year is a KeyError.
    #[test]
    fn the_fuel_table_answers_its_own_rows_and_refuses_others() {
        for (country, year, factors) in OPEX_TECHNO_ECONOMIC_PARAMETERS {
            assert_eq!(EmissionFactorsAndCostsForFuelsConfig::get_values_for_year(*year, country).unwrap(), *factors);
        }
        assert_eq!(
            EmissionFactorsAndCostsForFuelsConfig::get_values_for_year(2021, "XX").unwrap_err().class_name,
            "KeyError"
        );
        assert_eq!(
            EmissionFactorsAndCostsForFuelsConfig::get_values_for_year(1900, "DE").unwrap_err().class_name,
            "KeyError"
        );
    }

    /// A device of a held year answers its row; a year the country lacks falls back to the country's first year; an
    /// unknown country is a KeyError.
    #[test]
    fn the_device_table_falls_back_to_the_country_s_first_year() {
        for (country, year, device, figures) in CAPEX_TECHNO_ECONOMIC_PARAMETERS {
            let found = EmissionFactorsAndCostsForDevicesConfig::get_values_for_year(*year, *device, country).unwrap();
            assert_eq!(found, *figures);
            let first_year = CAPEX_TECHNO_ECONOMIC_PARAMETERS.iter().find(|row| row.0 == *country).unwrap().1;
            if *year == first_year {
                assert_eq!(
                    EmissionFactorsAndCostsForDevicesConfig::get_values_for_year(1900, *device, country).unwrap(),
                    *figures
                );
            }
        }
        let refusal = EmissionFactorsAndCostsForDevicesConfig::get_values_for_year(2021, ComponentType::HeatPump, "XX");
        assert_eq!(refusal.unwrap_err().class_name, "KeyError");
    }
}
