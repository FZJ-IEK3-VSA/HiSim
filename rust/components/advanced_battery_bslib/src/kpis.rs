//! `advanced_battery_bslib.py`'s post-processing half (bead 4fhq.37.3): `Battery`'s KPI entries, its operational
//! costs and its capital costs, and the two module functions its cost methods call.
//!
//! `get_component_kpi_entries` returns an empty list: the battery's three energies are reported by the post-processing
//! of the electricity balance, not by the component. Its `get_cost_opex` loops over `all_outputs` like Python's, reads
//! its own columns with [`ComponentRun::own_outputs`], and prices the storage losses `charged - discharged - stored
//! increase` with the year's electricity factors. Both clipped sums and the stored-energy sum are pandas
//! `Series.sum()`s, which skip NaN: [`nansum`]. Only the loss is rounded, to 0.01 kWh, and the charged energy is
//! written into the configuration rounded to 0.1 kWh.
//!
//! `get_cost_capex` costs the battery through [`CapexComputationHelperFunctions`], then replaces the two prorated
//! figures by the share the run's virtual full charge cycles used up, and writes the result back into its
//! configuration as Python does. `get_battery_aging_information` is the module function that counts those cycles.
//! The size the helper is given is Python's `capacity * 1e-3`, latent unit bug included.
//!
//! `Battery` does not declare `MODELS_NO_DEVICE`, so none of the three methods may fall back to a zero-cost default.

use hisim_component::loadtypes::{ComponentType, InandOutputType, LoadTypes, Units};
use hisim_component::numbers::{py_max, py_min, py_round};
use hisim_component::numpy_reductions::nansum;
use hisim_component::{concrete_f64, Fields, Refusal, SimulationParameters};
use hisim_configuration::EmissionFactorsAndCostsForFuelsConfig;
use hisim_postprocessing::{
    CapexComputationHelperFunctions, CapexCostDataClass, ComponentKpis, ComponentRun, KpiEntry, KpiHelperClass,
    KpiTagEnumClass, OpexCostDataClass,
};
use serde_json::Value;

/// `BatteryConfig`'s capacity field, in kWh: the size the capex helper is given and the divisor of the charge cycles.
const CAPACITY_FIELD: &str = "custom_battery_capacity_generic_in_kilowatt_hour";

/// `BatteryConfig`'s field the OPEX writes the run's charged energy to, rounded to 0.1 kWh.
const CHARGE_FIELD: &str = "charge_in_kwh";

/// `BatteryConfig`'s field the OPEX writes the run's discharged energy to, rounded to 0.1 kWh.
const DISCHARGE_FIELD: &str = "discharge_in_kwh";

/// `BatteryConfig`'s field that gives the lifetime in full charge cycles.
const LIFETIME_IN_CYCLES_FIELD: &str = "lifetime_in_cycles";

/// Python's `config.custom_battery_capacity_generic_in_kilowatt_hour * 1e-3`, the size `get_cost_capex` passes to
/// the shared helper. The factor is the legacy computation's own, not a conversion into another unit.
const SIZE_OF_ENERGY_SYSTEM_FACTOR: f64 = 1e-3;

/// `3.6e6` J per kWh: a power in W over a step length in s, divided by this, is energy in kWh.
const JOULE_PER_KWH: f64 = 3.6e6;

/// Watt hours per kWh, which turns the `StoredEnergyIncreaseInWattHour` column into kWh.
const WATT_HOURS_PER_KWH: f64 = 1e3;

/// `Battery.get_component_kpi_entries`: the class reports no entries of its own. It models a device, so this answer
/// is the class's own empty list, not [`ComponentKpis::MODELS_NO_DEVICE`]'s empty default for a deviceless component.
#[must_use]
pub(crate) fn component_kpi_entries(_run: &ComponentRun<'_>) -> Vec<KpiEntry> {
    Vec::new()
}

/// `Series.clip(lower=0).sum()` and `Series.clip(upper=0).sum()` of one `CHARGE_DISCHARGE` column, as the charged
/// and discharged energy in kWh. `clip` leaves a NaN a NaN, and `Series.sum()` skips it, so [`nansum`] of the clipped
/// column is the sum Python computes; [`py_max`] and [`py_min`] keep a NaN as Python's builtin extremes do.
///
/// Python's order is kept: the sum times the step length, then divided by 3.6e6, and only the discharged energy is
/// negated afterwards, outside the `float(...)` conversion.
#[must_use]
fn charged_and_discharged_energy_in_kilowatt_hour(column: &[f64], seconds_per_timestep: f64) -> (f64, f64) {
    let clipped_lower: Vec<f64> = column.iter().map(|&value| py_max(value, 0.0)).collect();
    let clipped_upper: Vec<f64> = column.iter().map(|&value| py_min(value, 0.0)).collect();
    let charged_energy_in_kwh = nansum(&clipped_lower) * seconds_per_timestep / JOULE_PER_KWH;
    let discharged_energy_in_kwh = -(nansum(&clipped_upper) * seconds_per_timestep / JOULE_PER_KWH);
    (charged_energy_in_kwh, discharged_energy_in_kwh)
}

/// `Battery.get_battery_aging_information`: the virtual full charge cycles of the run and the device's lifetime in
/// cycles. `charge_in_kwh / capacity` is a plain Python float division; a capacity of zero raises as Python's does.
///
/// # Errors
/// Python's `KeyError` of the shared configuration reader for a missing field, `TypeError` for a `None` operand, or
/// `ZeroDivisionError` for a zero capacity.
fn battery_aging_information(config: &Fields) -> Result<(f64, f64), Refusal> {
    let capacity_in_kilowatt_hour = config.f64(CAPACITY_FIELD)?;
    let charge_in_kwh = config
        .optional_f64(CHARGE_FIELD)?
        .ok_or_else(|| Refusal::new("TypeError", "unsupported operand type(s) for /: 'NoneType' and 'float'"))?;
    let lifetime_in_cycles = config
        .optional_f64(LIFETIME_IN_CYCLES_FIELD)?
        .ok_or_else(|| Refusal::new("TypeError", "'>' not supported between instances of 'NoneType' and 'int'"))?;
    if capacity_in_kilowatt_hour == 0.0 {
        return Err(Refusal::new("ZeroDivisionError", "float division by zero"));
    }
    Ok((charge_in_kwh / capacity_in_kilowatt_hour, lifetime_in_cycles))
}

/// `Battery.get_cost_capex`: cost the battery through the shared helper, then replace the two one-time figures'
/// prorated shares by the share the run's charge cycles used up, and write the result back into the configuration.
///
/// Python's warning branch for a lifetime of at most zero cycles returns the helper's class unchanged, *before* the
/// configuration is overwritten; Rust does the same. The two replaced figures are not rounded.
///
/// # Errors
/// The `ValueError` or `KeyError` refusal of the shared helper, or the refusal of [`battery_aging_information`].
pub(crate) fn cost_capex(
    config: &mut Fields,
    parameters: &SimulationParameters,
) -> Result<CapexCostDataClass, Refusal> {
    let size_of_energy_system = concrete_f64(config, CAPACITY_FIELD)? * SIZE_OF_ENERGY_SYSTEM_FACTOR;
    let mut capex_cost_data_class = CapexComputationHelperFunctions::compute_capex_costs_and_emissions(
        parameters,
        ComponentType::Battery,
        Units::Kwh,
        size_of_energy_system,
        config,
        Some(KpiTagEnumClass::Battery),
    )?;
    let (virtual_number_of_full_charge_cycles, lifetime_in_cycles) = battery_aging_information(config)?;
    if lifetime_in_cycles > 0.0 {
        capex_cost_data_class.capex_investment_cost_for_simulated_period_in_euro =
            (capex_cost_data_class.capex_investment_cost_in_euro / lifetime_in_cycles)
                * virtual_number_of_full_charge_cycles;
        capex_cost_data_class.device_co2_footprint_for_simulated_period_in_kg =
            (capex_cost_data_class.device_co2_footprint_in_kg / lifetime_in_cycles)
                * virtual_number_of_full_charge_cycles;
    } else {
        return Ok(capex_cost_data_class);
    }
    CapexComputationHelperFunctions::overwrite_config_values_with_new_capex_values(config, &capex_cost_data_class);
    Ok(capex_cost_data_class)
}

/// The two charge-cycle figures `Battery.get_cost_opex` assigns to its configuration, in kWh.
#[derive(Debug, Clone, Copy, PartialEq)]
struct ChargeCycles {
    /// `config.charge_in_kwh`, rounded to 0.1 kWh.
    charge_in_kwh: f64,
    /// `config.discharge_in_kwh`, rounded to 0.1 kWh.
    discharge_in_kwh: f64,
}

/// `self.battery_config.charge_in_kwh = round(charged, 1)` and its discharge counterpart: the OPEX writes them into
/// the run's configuration, where every later capex of the component reads them.
fn write_charge_cycles_into_config(run: &ComponentRun<'_>, cycles: ChargeCycles) {
    let mut config = run.config_mut();
    config.set(CHARGE_FIELD, Value::from(cycles.charge_in_kwh));
    config.set(DISCHARGE_FIELD, Value::from(cycles.discharge_in_kwh));
}

/// `Battery.get_cost_opex`: the charged, discharged and stored energies of this battery's own outputs, in
/// `all_outputs`' order; their storage losses rounded to 0.01 kWh; and those losses priced with the run year's
/// electricity cost and footprint. `self.calc_maintenance_cost()` is `T::calc_maintenance_cost(run)`.
///
/// A `CHARGE_DISCHARGE` output overwrites the two energies and the configuration's two charge-cycle figures, as
/// Python's loop does; a `STORED_ENERGY_INCREASE` output overwrites the stored increase. Outputs of another
/// component, and outputs without either flag, are read by nobody.
///
/// # Errors
/// Python's `ValueError` for a run with no stored-energy output of this battery, the `KeyError` of the fuel table,
/// the `ValueError` of the storage-loss helper, or the refusal of the capital costs.
pub(crate) fn cost_opex<T: ComponentKpis>(run: &ComponentRun<'_>) -> Result<OpexCostDataClass, Refusal> {
    let seconds_per_timestep = run.simulation_parameters().seconds_per_timestep as f64;
    let mut stored_energy_increase_in_kwh: Option<f64> = None;
    let mut charged_energy_in_kwh = 0.0;
    let mut discharged_energy_in_kwh = 0.0;
    let mut charge_cycles: Option<ChargeCycles> = None;
    for (output, column) in run.own_outputs() {
        if output.has_flag(InandOutputType::StoredEnergyIncrease) {
            stored_energy_increase_in_kwh = Some(nansum(column) / WATT_HOURS_PER_KWH);
        }
        if output.has_flag(InandOutputType::ChargeDischarge) {
            (charged_energy_in_kwh, discharged_energy_in_kwh) =
                charged_and_discharged_energy_in_kilowatt_hour(column, seconds_per_timestep);
            charge_cycles = Some(ChargeCycles {
                charge_in_kwh: py_round(charged_energy_in_kwh, 1),
                discharge_in_kwh: py_round(discharged_energy_in_kwh, 1),
            });
        }
    }
    if let Some(cycles) = charge_cycles {
        write_charge_cycles_into_config(run, cycles);
    }
    let stored_energy_increase_in_kwh = stored_energy_increase_in_kwh.ok_or_else(|| {
        Refusal::value_error(format!(
            "The outputs passed to the OPEX of battery {} hold no output flagged {}, so its losses cannot subtract \
             the change of its stored energy.",
            run.component_name(),
            InandOutputType::StoredEnergyIncrease.name()
        ))
    })?;
    let battery_losses_in_kwh = py_round(
        KpiHelperClass::compute_storage_losses_in_kilowatt_hour(
            charged_energy_in_kwh,
            discharged_energy_in_kwh,
            stored_energy_increase_in_kwh,
        )?,
        2,
    );

    let parameters = run.simulation_parameters();
    let emissions_and_cost_factors =
        EmissionFactorsAndCostsForFuelsConfig::get_values_for_year(parameters.year, &parameters.country)?;
    let co2_per_simulated_period_in_kg =
        battery_losses_in_kwh * emissions_and_cost_factors.electricity_footprint_in_kg_per_kwh;
    let opex_energy_cost_per_simulated_period_in_euro =
        battery_losses_in_kwh * emissions_and_cost_factors.electricity_costs_in_euro_per_kwh;

    Ok(OpexCostDataClass {
        opex_energy_cost_in_euro: opex_energy_cost_per_simulated_period_in_euro,
        opex_maintenance_cost_in_euro: T::calc_maintenance_cost(run)?,
        co2_footprint_in_kg: co2_per_simulated_period_in_kg,
        total_consumption_in_kwh: battery_losses_in_kwh,
        loadtype: LoadTypes::Electricity,
        consumption_for_space_heating_in_kwh: 0.0,
        consumption_for_domestic_hot_water_in_kwh: 0.0,
        kpi_tag: Some(KpiTagEnumClass::Battery),
    })
}

#[cfg(test)]
mod tests {
    use std::cell::RefCell;

    use hisim_postprocessing::{OutputColumn, Results};
    use serde_json::json;

    use super::*;
    use crate::advanced_battery_bslib::BatteryTwin;
    use crate::ports::{AC_BATTERY_POWER_USED, STATE_OF_CHARGE, STORED_ENERGY_INCREASE_IN_WATT_HOUR};

    /// One `all_outputs` column of one component, with the flags Python's constructor gives it.
    fn output(component_name: &str, field_name: &str, flags: &[&str]) -> OutputColumn {
        OutputColumn {
            component_name: component_name.into(),
            building_label: String::new(),
            field_name: field_name.into(),
            load_type: LoadTypes::Electricity.name().into(),
            unit: Units::Watt.name().into(),
            postprocessing_flags: flags.iter().map(|flag| (*flag).to_string()).collect(),
        }
    }

    /// A results frame whose columns are the given (component, field, flags, values) tuples.
    fn results(columns: &[(&str, &str, &[&str], Vec<f64>)], seconds_per_timestep: i64) -> Results {
        let mut outputs = Vec::new();
        let mut values = Vec::new();
        for (component, field, flags, column) in columns {
            outputs.push(output(component, field, flags));
            values.push(column.clone());
        }
        Results::new(outputs, values, seconds_per_timestep).expect("columns of one length")
    }

    /// A one-day run of 96 steps of 900 s in Germany in 2021.
    fn parameters() -> SimulationParameters {
        serde_json::from_value(json!({
            "start_date": "2021-01-01T00:00:00", "end_date": "2021-01-02T00:00:00", "seconds_per_timestep": 900,
            "year": 2021, "timesteps": 96, "country": "DE", "weather_year": null, "part_load_above_seconds": 0.0,
            "surplus_control": false, "multiple_buildings": false
        }))
        .expect("simulation parameters")
    }

    /// A realized battery configuration: a round capacity, a round lifetime in full cycles, no charges yet and all
    /// five capex figures unset, so the shared device table costs the battery. No price or table figure is fixed
    /// here; the expected values of the tests follow from the laws and the shared tables.
    fn config(capacity_in_kilowatt_hour: f64, charge_in_kwh: f64, lifetime_in_cycles: f64) -> Fields {
        serde_json::from_value(json!({
            "custom_battery_capacity_generic_in_kilowatt_hour": capacity_in_kilowatt_hour,
            "charge_in_kwh": charge_in_kwh,
            "discharge_in_kwh": 0.0,
            "lifetime_in_cycles": lifetime_in_cycles,
            "investment_costs_in_euro": null,
            "device_co2_footprint_in_kg": null,
            "lifetime_in_years": null,
            "maintenance_costs_in_euro_per_year": null,
            "subsidy_as_percentage_of_investment_costs": null
        }))
        .expect("a configuration object")
    }

    /// The two flags of the battery's own outputs, as `all_outputs` writes them.
    const STORED_FLAG: &str = "InandOutputType.STORED_ENERGY_INCREASE";
    const CHARGE_DISCHARGE_FLAG: &str = "InandOutputType.CHARGE_DISCHARGE";
    const BATTERY_FLAG: &str = "ComponentType.BATTERY";

    /// A whole day's results for one battery: a constant AC power and a constant stored-energy increase, each with
    /// the flag Python's constructor gives it.
    fn battery_results(ac_power_in_watt: f64, stored_energy_increase_in_watt_hour: f64) -> Results {
        results(
            &[
                ("Battery", AC_BATTERY_POWER_USED, &[CHARGE_DISCHARGE_FLAG, BATTERY_FLAG], vec![ac_power_in_watt; 96]),
                (
                    "Battery",
                    STORED_ENERGY_INCREASE_IN_WATT_HOUR,
                    &[STORED_FLAG, BATTERY_FLAG],
                    vec![stored_energy_increase_in_watt_hour; 96],
                ),
            ],
            900,
        )
    }

    /// `Battery` reports no KPI entries of its own, though it models a device: an empty list of entries is the
    /// class's answer, not the deviceless default that would also zero its costs.
    #[test]
    fn the_battery_reports_no_entries_but_models_a_device() {
        const { assert!(!<BatteryTwin as ComponentKpis>::MODELS_NO_DEVICE) };
        let results = battery_results(1000.0, 0.0);
        let config = RefCell::new(config(24.0, 0.0, 5000.0));
        let parameters = parameters();
        let run = ComponentRun::new("Battery", &config, &parameters, &results);
        assert!(component_kpi_entries(&run).is_empty());
        let capex = cost_capex(&mut config.borrow_mut(), &parameters).expect("a priced battery");
        assert_ne!(capex, CapexCostDataClass::get_default_capex_cost_data_class());
    }

    /// The OPEX reads only the two flagged outputs of its own component: without a stored-energy output it refuses
    /// with Python's `ValueError` and names the flag, and another component's flagged output does not help it.
    #[test]
    fn the_opex_refuses_without_its_own_stored_energy_output() {
        let results = results(
            &[
                ("Battery", AC_BATTERY_POWER_USED, &[CHARGE_DISCHARGE_FLAG], vec![1000.0; 96]),
                ("Battery", STATE_OF_CHARGE, &[], vec![0.5; 96]),
                ("OtherBattery", STORED_ENERGY_INCREASE_IN_WATT_HOUR, &[STORED_FLAG], vec![0.0; 96]),
            ],
            900,
        );
        let (config, parameters) = (RefCell::new(config(24.0, 0.0, 5000.0)), parameters());
        let run = ComponentRun::new("Battery", &config, &parameters, &results);
        let refusal = cost_opex::<BatteryTwin>(&run).expect_err("no own stored-energy output");
        assert_eq!(refusal.class_name, "ValueError");
        assert!(refusal.message.contains("STORED_ENERGY_INCREASE"), "{refusal}");
    }

    /// A constant 1 kW for a day is 24 kWh: the charged energy, the losses when nothing was discharged or stored,
    /// the priced cost and the footprint all follow from that one law, and the OPEX is reported as electricity under
    /// the battery's tag. A constant -1 kW gives the same magnitude discharged and a negative loss.
    #[test]
    fn a_constant_power_over_a_day_is_its_power_times_24_hours() {
        let factors = EmissionFactorsAndCostsForFuelsConfig::get_values_for_year(2021, "DE").expect("Germany in 2021");
        let parameters = parameters();
        for (ac_power_in_watt, expected_losses_in_kwh) in [(1000.0, 24.0), (-1000.0, -24.0)] {
            let results = battery_results(ac_power_in_watt, 0.0);
            let config = RefCell::new(config(24.0, 0.0, 5000.0));
            let run = ComponentRun::new("Battery", &config, &parameters, &results);
            let opex = cost_opex::<BatteryTwin>(&run).expect("the opex");
            let energy = ac_power_in_watt * 96.0 * 900.0 / JOULE_PER_KWH;
            assert_eq!(energy.abs(), 24.0);
            assert_eq!(opex.total_consumption_in_kwh, expected_losses_in_kwh);
            assert_eq!(
                opex.opex_energy_cost_in_euro,
                expected_losses_in_kwh * factors.electricity_costs_in_euro_per_kwh
            );
            assert_eq!(opex.co2_footprint_in_kg, expected_losses_in_kwh * factors.electricity_footprint_in_kg_per_kwh);
            assert_eq!(opex.loadtype, LoadTypes::Electricity);
            assert_eq!(opex.kpi_tag, Some(KpiTagEnumClass::Battery));
            assert_eq!(opex.consumption_for_space_heating_in_kwh, 0.0);
            assert_eq!(opex.consumption_for_domestic_hot_water_in_kwh, 0.0);
            // `self.calc_maintenance_cost()` is the capital costs' maintenance over the period.
            let mut after_opex: Fields = (*config.borrow()).clone();
            let capex = cost_capex(&mut after_opex, &parameters).expect("the capex");
            assert_eq!(opex.opex_maintenance_cost_in_euro, capex.maintenance_cost_per_simulated_period_in_euro);
        }
    }

    /// What went in and came out with a stored increase equal to the charged energy leaves no losses; a NaN in the
    /// power column is skipped by both clipped sums, as pandas' `Series.sum()` skips it.
    #[test]
    fn the_stored_increase_is_subtracted_and_a_nan_is_skipped() {
        let balanced = battery_results(1000.0, 250.0);
        let (config, parameters) = (RefCell::new(config(24.0, 0.0, 5000.0)), parameters());
        let run = ComponentRun::new("Battery", &config, &parameters, &balanced);
        let opex = cost_opex::<BatteryTwin>(&run).expect("the opex");
        // 96 steps at 250 Wh give 24 kWh more stored energy, exactly the 24 kWh charged: no losses.
        assert_eq!(opex.total_consumption_in_kwh, 0.0);

        let mut ac_power = vec![1000.0; 96];
        ac_power[10] = f64::NAN;
        let with_nan = results(
            &[
                ("Battery", AC_BATTERY_POWER_USED, &[CHARGE_DISCHARGE_FLAG], ac_power),
                ("Battery", STORED_ENERGY_INCREASE_IN_WATT_HOUR, &[STORED_FLAG], vec![0.0; 96]),
            ],
            900,
        );
        let run = ComponentRun::new("Battery", &config, &parameters, &with_nan);
        let opex = cost_opex::<BatteryTwin>(&run).expect("the opex");
        assert_eq!(opex.total_consumption_in_kwh, py_round(1000.0 * 95.0 * 900.0 / JOULE_PER_KWH, 2));
    }

    /// The OPEX writes its rounded charge cycles into the configuration, so a following capex of the same component
    /// charges one lifetime-cycle's share for one virtual full cycle: a day at 1 kW in a 24 kWh battery.
    #[test]
    fn the_opex_charge_cycles_reach_the_next_capex() {
        let parameters = parameters();
        let results = battery_results(1000.0, 0.0);
        let config = RefCell::new(config(24.0, 0.0, 5000.0));
        let run = ComponentRun::new("Battery", &config, &parameters, &results);
        cost_opex::<BatteryTwin>(&run).expect("the opex");
        assert_eq!(config.borrow().f64(CHARGE_FIELD).expect("the written charge"), 24.0);
        let capex = cost_capex(&mut config.borrow_mut(), &parameters).expect("the capex");
        let baseline = CapexComputationHelperFunctions::compute_capex_costs_and_emissions(
            &parameters,
            ComponentType::Battery,
            Units::Kwh,
            24.0 * SIZE_OF_ENERGY_SYSTEM_FACTOR,
            &config.borrow(),
            Some(KpiTagEnumClass::Battery),
        )
        .expect("the helper's capex");
        assert_eq!(
            capex.capex_investment_cost_for_simulated_period_in_euro,
            baseline.capex_investment_cost_in_euro / 5000.0
        );
        assert_eq!(capex.device_co2_footprint_for_simulated_period_in_kg, baseline.device_co2_footprint_in_kg / 5000.0);
    }

    /// A battery that has charged nothing falls on no cycles of its life; one whose lifetime in cycles is not above
    /// zero keeps the helper's prorated figures and does not overwrite its configuration.
    #[test]
    fn no_charge_cycles_cost_nothing_and_an_invalid_lifetime_keeps_the_proration() {
        let parameters = parameters();
        let mut never_charged = config(24.0, 0.0, 5000.0);
        let capex = cost_capex(&mut never_charged, &parameters).expect("the capex");
        assert_eq!(capex.capex_investment_cost_for_simulated_period_in_euro, 0.0);
        assert_eq!(capex.device_co2_footprint_for_simulated_period_in_kg, 0.0);
        assert_eq!(capex.kpi_tag, Some(KpiTagEnumClass::Battery));
        // `overwrite_config_values_with_new_capex_values` writes the five capex figures back.
        assert_eq!(
            never_charged.f64("investment_costs_in_euro").expect("overwritten"),
            capex.capex_investment_cost_in_euro
        );

        let mut no_cycles = config(24.0, 10.0, 0.0);
        let helper = CapexComputationHelperFunctions::compute_capex_costs_and_emissions(
            &parameters,
            ComponentType::Battery,
            Units::Kwh,
            24.0 * SIZE_OF_ENERGY_SYSTEM_FACTOR,
            &no_cycles,
            Some(KpiTagEnumClass::Battery),
        )
        .expect("the helper's capex");
        assert_eq!(cost_capex(&mut no_cycles, &parameters).expect("the warning branch"), helper);
        assert!(no_cycles.value("investment_costs_in_euro").expect("the field").is_null());
    }

    /// A zero capacity would divide the charged energy by zero: Python's `ZeroDivisionError`, never a default.
    #[test]
    fn a_zero_capacity_refuses_with_python_s_division_error() {
        let refusal = cost_capex(&mut config(0.0, 0.0, 5000.0), &parameters()).expect_err("a zero capacity");
        assert_eq!(refusal.class_name, "ZeroDivisionError");
    }
}
