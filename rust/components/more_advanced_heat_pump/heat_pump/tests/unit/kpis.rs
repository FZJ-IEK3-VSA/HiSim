//! The heat pump's KPI entries, operational and capital costs, stated as properties a reader can check.

use std::cell::RefCell;

use hisim_component::numbers::py_round;
use hisim_component::{Component, Handover, SimulationParameters};
use hisim_configuration::EmissionFactorsAndCostsForDevicesConfig;
use hisim_postprocessing::{capital_cost_data, CapexCostDataClass, Results};
use serde_json::json;

use super::*;

/// The runtime name of the recorded example hand-over.
const COMPONENT: &str = "MoreAdvancedHeatPumpHPLib";
/// One day of 900 s steps.
const STEPS_PER_DAY: usize = 96;
/// The step length of the recorded example hand-over, in s.
const SECONDS_PER_TIMESTEP: i64 = 900;

/// A one-day run in Germany in 2021.
fn parameters() -> SimulationParameters {
    serde_json::from_value(json!({
        "start_date": "2021-01-01T00:00:00", "end_date": "2021-01-02T00:00:00",
        "seconds_per_timestep": SECONDS_PER_TIMESTEP, "year": 2021, "timesteps": STEPS_PER_DAY,
        "country": "DE", "weather_year": null, "part_load_above_seconds": 0.0,
        "surplus_control": false, "multiple_buildings": false
    }))
    .expect("the run's parameters parse")
}

/// A configuration whose own capex figures are round numbers the test writes, with a 10 kW set thermal power.
fn fields() -> RefCell<Fields> {
    RefCell::new(
        serde_json::from_value(json!({
            "set_thermal_output_power_in_watt": 10_000.0,
            "investment_costs_in_euro": 1_000.0,
            "device_co2_footprint_in_kg": 100.0,
            "lifetime_in_years": 10.0,
            "maintenance_costs_in_euro_per_year": 50.0,
            "subsidy_as_percentage_of_investment_costs": 0.0
        }))
        .expect("the configuration parses"),
    )
}

/// The twin of the recorded example hand-over. The KPIs read the run, not the step's state.
fn twin() -> HeatPumpTwin {
    let handover = Handover::parse(include_str!("../data/handover_example.json")).expect("the hand-over parses");
    HeatPumpTwin::from_handover(&handover).expect("the twin builds")
}

/// One result column of this component, with its output declaration.
fn column(field: &str, load_type: LoadTypes, unit: Units, values: Vec<f64>) -> (OutputColumn, Vec<f64>) {
    (
        OutputColumn {
            component_name: COMPONENT.into(),
            building_label: String::new(),
            field_name: field.into(),
            load_type: load_type.name().into(),
            unit: unit.name().into(),
            postprocessing_flags: Vec::new(),
        },
        values,
    )
}

/// The run's results from its declared columns.
fn run_results(columns: Vec<(OutputColumn, Vec<f64>)>) -> Results {
    let (outputs, values): (Vec<_>, Vec<_>) = columns.into_iter().unzip();
    Results::new(outputs, values, SECONDS_PER_TIMESTEP).expect("every column holds one value per step")
}

/// The value of the KPI of this name.
fn value_of<'a>(entries: &'a [KpiEntry], name: &str) -> Option<&'a KpiValue> {
    entries.iter().find(|entry| entry.name == name).and_then(|entry| entry.value.as_ref())
}

/// A day of constant power is the power times 24 h, read only from this component's own column; without a DHW
/// column the DHW KPIs carry no value, and without both temperature columns no temperature KPI exists.
#[test]
fn a_day_of_constant_power_is_the_power_times_a_day() {
    let (twin, parameters, config) = (twin(), parameters(), fields());
    let mut foreign = column(THERMAL_OUTPUT_POWER_DHW, LoadTypes::Heating, Units::Watt, vec![9000.0; STEPS_PER_DAY]);
    foreign.0.component_name = "AnotherHeatPump".into();
    let results = run_results(vec![
        column(THERMAL_OUTPUT_POWER_DHW, LoadTypes::Heating, Units::Watt, vec![1000.0; STEPS_PER_DAY]),
        foreign,
    ]);
    let run = ComponentRun::new(COMPONENT, &config, &parameters, &results);
    let entries = twin.get_component_kpi_entries(&run).expect("the KPIs compute");
    let hours = SECONDS_PER_TIMESTEP as f64 * STEPS_PER_DAY as f64 / SECONDS_PER_HOUR;
    assert_eq!(hours, 24.0);
    assert_eq!(
        value_of(&entries, "Heating output energy of DHW heat pump"),
        Some(&KpiValue::Number(1000.0 * hours / 1000.0))
    );
    assert_eq!(entries.len(), 15);
    assert!(entries.iter().all(|entry| entry.unit != "°C"));

    let without_dhw = run_results(vec![column(TIME_OFF, LoadTypes::Time, Units::Seconds, vec![0.0; STEPS_PER_DAY])]);
    let run = ComponentRun::new(COMPONENT, &config, &parameters, &without_dhw);
    let entries = twin.get_component_kpi_entries(&run).expect("the KPIs compute");
    assert_eq!(value_of(&entries, "Heating output energy of DHW heat pump"), None);
    assert_eq!(value_of(&entries, "DHW heat pump total electricity consumption"), None);
}

/// The nine temperature KPIs exist only with both temperature columns; their means and extremes follow the two short
/// series, and Python constructs them without a description.
#[test]
fn temperature_kpis_need_both_columns_and_follow_the_series() {
    let (twin, parameters, config) = (twin(), parameters(), fields());
    let flow = vec![30.0, 40.0, 50.0];
    let back = vec![25.0, 35.0, 45.0];
    let results = run_results(vec![
        column(TEMPERATURE_OUTPUT_SH, LoadTypes::Temperature, Units::Celsius, flow),
        column(TEMPERATURE_INPUT_SH, LoadTypes::Temperature, Units::Celsius, back),
        column(TIME_OFF, LoadTypes::Time, Units::Seconds, vec![0.0; 3]),
    ]);
    let run = ComponentRun::new(COMPONENT, &config, &parameters, &results);
    let entries = twin.get_component_kpi_entries(&run).expect("the KPIs compute");
    assert_eq!(entries.len(), 9 + 15);
    assert_eq!(value_of(&entries, "Mean flow temperature of SH heat pump"), Some(&KpiValue::Number(40.0)));
    assert_eq!(value_of(&entries, "Mean return temperature of SH heat pump"), Some(&KpiValue::Number(35.0)));
    assert_eq!(value_of(&entries, "Mean temperature difference of SH heat pump"), Some(&KpiValue::Number(5.0)));
    assert_eq!(value_of(&entries, "Max flow temperature of SH heat pump"), Some(&KpiValue::Number(50.0)));
    assert_eq!(value_of(&entries, "Min return temperature of SH heat pump"), Some(&KpiValue::Number(25.0)));
    assert!(entries[..9].iter().all(|entry| entry.unit == "°C" && entry.description.is_none()));
    assert!(entries[9..].iter().all(|entry| entry.description.as_deref() == Some(COMPONENT)));

    let one_column = run_results(vec![
        column(TEMPERATURE_OUTPUT_SH, LoadTypes::Temperature, Units::Celsius, vec![40.0; 3]),
        column(TIME_OFF, LoadTypes::Time, Units::Seconds, vec![0.0; 3]),
    ]);
    let run = ComponentRun::new(COMPONENT, &config, &parameters, &one_column);
    let entries = twin.get_component_kpi_entries(&run).expect("the KPIs compute");
    assert_eq!(entries.len(), 15);
}

/// Starts count transitions between steps, and the heating hours count active steps: a running timer's sum is not
/// its on-time. The series 0, 60, 60, 0, 120, 0, 60, 0, 60 holds three starts, and the states 0, 1, 1, 0, 2, 0,
/// 1, 2, 1 hold two space-heating starts.
#[test]
fn starts_and_hours_count_steps_not_timer_totals() {
    let (twin, parameters, config) = (twin(), parameters(), fields());
    let results = run_results(vec![
        column(TIME_OFF, LoadTypes::Time, Units::Seconds, vec![0.0, 60.0, 60.0, 0.0, 120.0, 0.0, 60.0, 0.0, 60.0]),
        column(HEAT_PUMP_ON_OFF_STATE, LoadTypes::Any, Units::Any, vec![0.0, 1.0, 1.0, 0.0, 2.0, 0.0, 1.0, 2.0, 1.0]),
        column(
            TIME_ON_HEATING,
            LoadTypes::Time,
            Units::Seconds,
            vec![0.0, 900.0, 1800.0, 0.0, 0.0, 0.0, 900.0, 0.0, 900.0],
        ),
        column(TIME_ON_COOLING, LoadTypes::Time, Units::Seconds, vec![0.0; 9]),
    ]);
    let run = ComponentRun::new(COMPONENT, &config, &parameters, &results);
    let entries = twin.get_component_kpi_entries(&run).expect("the KPIs compute");
    assert_eq!(value_of(&entries, "Number of heat pump starts"), Some(&KpiValue::Integer(3)));
    assert_eq!(value_of(&entries, "Number of space-heating starts"), Some(&KpiValue::Integer(2)));
    assert_eq!(value_of(&entries, "Heating hours of SH heat pump"), Some(&KpiValue::Number(1.0)));
    assert_eq!(value_of(&entries, "Cooling hours of SH heat pump"), Some(&KpiValue::Number(0.0)));
}

/// The rod's electricity belongs to the circuit it heated: a step in mode 2 heated hot water, every other step the
/// building. Its KPI is the sum of both parts, and the space-heating part joins that mode's electricity.
#[test]
fn the_rod_energy_follows_the_published_mode() {
    let (twin, parameters, config) = (twin(), parameters(), fields());
    let power = vec![9000.0, 3000.0, 0.0, 0.0];
    let mode = vec![1.0, 2.0, 0.0, 1.0];
    let seconds = SECONDS_PER_TIMESTEP as f64;
    let (space, hot_water) =
        heating_rod_energies_in_kilowatt_hour(&power, &mode, seconds).expect("both series have one value per step");
    assert_eq!(space, 9000.0 * seconds / WATT_SECONDS_PER_KILOWATT_HOUR);
    assert_eq!(hot_water, 3000.0 * seconds / WATT_SECONDS_PER_KILOWATT_HOUR);
    let results = run_results(vec![
        column(ELECTRICAL_INPUT_POWER_HEATING_ROD, LoadTypes::Electricity, Units::Watt, power),
        column(HEAT_PUMP_ON_OFF_STATE, LoadTypes::Any, Units::Any, mode),
    ]);
    let run = ComponentRun::new(COMPONENT, &config, &parameters, &results);
    let entries = twin.get_component_kpi_entries(&run).expect("the KPIs compute");
    assert_eq!(
        value_of(&entries, "Electrical input energy of the backup heating rod"),
        Some(&KpiValue::Number(space + hot_water))
    );
    assert_eq!(
        value_of(&entries, "Electrical input energy for heating of SH heat pump"),
        Some(&KpiValue::Number(1.0 + space))
    );
}

/// The opex of a day of constant electricity is its energy times the run's year and country factors; another
/// component's column does not enter, and a missing column refuses instead of reporting a zero consumption.
#[test]
fn opex_prices_a_day_of_constant_electricity_at_the_run_s_factors() {
    let (twin, parameters, config) = (twin(), parameters(), fields());
    let mut foreign = column(
        ELECTRICAL_INPUT_POWER_TOTAL_HEAT_PUMP,
        LoadTypes::Electricity,
        Units::Watt,
        vec![9000.0; STEPS_PER_DAY],
    );
    foreign.0.component_name = "AnotherHeatPump".into();
    let results = run_results(vec![
        column(
            ELECTRICAL_INPUT_POWER_TOTAL_HEAT_PUMP,
            LoadTypes::Electricity,
            Units::Watt,
            vec![1000.0; STEPS_PER_DAY],
        ),
        column(ELECTRICAL_INPUT_POWER_SH, LoadTypes::Electricity, Units::Watt, vec![400.0; STEPS_PER_DAY]),
        column(ELECTRICAL_INPUT_POWER_DHW, LoadTypes::Electricity, Units::Watt, vec![600.0; STEPS_PER_DAY]),
        foreign,
    ]);
    let run = ComponentRun::new(COMPONENT, &config, &parameters, &results);
    let opex = twin.get_cost_opex(&run).expect("the opex computes");
    let factors = EmissionFactorsAndCostsForFuelsConfig::get_values_for_year(parameters.year, &parameters.country)
        .expect("the run's country and year are held");
    assert_eq!(opex.total_consumption_in_kwh, 1000.0 * 24.0 / 1000.0);
    assert_eq!(opex.consumption_for_space_heating_in_kwh, 400.0 * 24.0 / 1000.0);
    assert_eq!(opex.consumption_for_domestic_hot_water_in_kwh, 600.0 * 24.0 / 1000.0);
    assert_eq!(
        opex.opex_energy_cost_in_euro,
        opex.total_consumption_in_kwh * factors.electricity_costs_in_euro_per_kwh
    );
    assert_eq!(opex.co2_footprint_in_kg, opex.total_consumption_in_kwh * factors.electricity_footprint_in_kg_per_kwh);
    assert_eq!(opex.loadtype, LoadTypes::Electricity);
    assert_eq!(opex.kpi_tag, Some(KpiTagEnumClass::HeatpumpSpaceHeatingAndDomesticHotWater));
    let capex = capital_cost_data::<HeatPumpTwin>(&mut config.borrow_mut(), &parameters)
        .expect("the capex of the written-back configuration computes");
    assert_eq!(opex.opex_maintenance_cost_in_euro, capex.maintenance_cost_per_simulated_period_in_euro);

    let only_total = run_results(vec![column(
        ELECTRICAL_INPUT_POWER_TOTAL_HEAT_PUMP,
        LoadTypes::Electricity,
        Units::Watt,
        vec![1000.0; STEPS_PER_DAY],
    )]);
    let run = ComponentRun::new(COMPONENT, &config, &parameters, &only_total);
    let refusal = twin.get_cost_opex(&run).expect_err("a missing column is refused");
    assert_eq!(refusal.class_name, "UnboundLocalError");
}

/// A heat pump models a device: its capex is what its configuration says, written back into the configuration and
/// read from there by a second costing; without its own figures it is costed per kW from the run's device table.
#[test]
fn capex_uses_the_configuration_and_writes_it_back() {
    let parameters = parameters();
    let mut config = fields().into_inner();
    let capex = HeatPumpTwin::get_cost_capex(&mut config, &parameters).expect("the capex computes");
    const { assert!(!HeatPumpTwin::MODELS_NO_DEVICE) };
    assert_ne!(capex, CapexCostDataClass::get_default_capex_cost_data_class());
    assert_eq!(capex.capex_investment_cost_in_euro, 1_000.0);
    assert_eq!(capex.lifetime_in_years, 10.0);
    assert_eq!(capex.maintenance_costs_in_euro_per_year, 50.0);
    assert_eq!(config.f64("investment_costs_in_euro").expect("written"), capex.capex_investment_cost_in_euro);
    assert_eq!(config.f64("lifetime_in_years").expect("written"), capex.lifetime_in_years);
    let again = capital_cost_data::<HeatPumpTwin>(&mut config, &parameters).expect("a second costing computes");
    assert_eq!(again.capex_investment_cost_in_euro, capex.capex_investment_cost_in_euro);
    assert_eq!(
        again.maintenance_cost_per_simulated_period_in_euro,
        capex.maintenance_cost_per_simulated_period_in_euro
    );

    let mut unset: Fields = serde_json::from_value(json!({
        "set_thermal_output_power_in_watt": 10_000.0,
        "investment_costs_in_euro": null, "device_co2_footprint_in_kg": null, "lifetime_in_years": null,
        "maintenance_costs_in_euro_per_year": null, "subsidy_as_percentage_of_investment_costs": null
    }))
    .expect("the configuration parses");
    let table = EmissionFactorsAndCostsForDevicesConfig::get_values_for_year(
        parameters.year,
        ComponentType::HeatPump,
        &parameters.country,
    )
    .expect("the run's country holds a heat pump");
    let from_table = HeatPumpTwin::get_cost_capex(&mut unset, &parameters).expect("the table costs the machine");
    let per_kilowatt = table.investment_costs_in_euro_per_kw.expect("a heat pump is costed per kW");
    assert_eq!(from_table.capex_investment_cost_in_euro, py_round(per_kilowatt * 10_000.0 * KILOWATTS_PER_WATT, 2));
    assert_eq!(from_table.kpi_tag, Some(KpiTagEnumClass::HeatpumpSpaceHeatingAndDomesticHotWater));
}
