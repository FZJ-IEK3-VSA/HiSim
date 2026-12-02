//! The space-heating controller's KPI entries, operational and capital costs, stated as properties a reader can check.

use std::cell::RefCell;

use hisim_component::loadtypes::{LoadTypes, Units};
use hisim_component::numbers::py_sum;
use hisim_component::{Component, Handover};
use hisim_postprocessing::{capital_cost_data, component_kpi_entries, KpiSource, OutputColumn, Results};
use serde_json::{json, Value};

use super::*;
use crate::ports::{
    OWN_NEED_ELECTRICAL_POWER_IN_WATT, REQUESTED_PART_LOAD_RATIO_SH, STATE_SH, TARGET_TEMPERATURE_SH_IN_CELSIUS,
};

/// The controller's configured and runtime name in the example hand-over.
const KPI_NAME: &str = "MoreAdvancedHeatPumpHPLibControllerSH";
/// The length of a step in the KPI tests' day, in s.
const KPI_SECONDS_PER_TIMESTEP: i64 = 900;
/// The number of seconds in an hour.
const KPI_SECONDS_PER_HOUR: f64 = 3600.0;
/// The number of hours in a day.
const KPI_HOURS_PER_DAY: f64 = 24.0;
/// The number of 900 s steps in a day.
const KPI_STEPS_PER_DAY: usize = (KPI_HOURS_PER_DAY * KPI_SECONDS_PER_HOUR / KPI_SECONDS_PER_TIMESTEP as f64) as usize;
/// A round constant own-need power in the KPI tests' results, in W.
const KPI_CONSTANT_POWER_IN_WATT: f64 = 2000.0;

/// The recorded example hand-over as JSON, also the source of the realized configuration capex might write into.
fn example_value() -> Value {
    serde_json::from_str(include_str!("../handover_example.json")).expect("the example hand-over parses")
}

/// The realized configuration of the example hand-over, which a capex might write figures back into.
fn kpi_config() -> Fields {
    serde_json::from_value(example_value()["config"].clone()).expect("a configuration")
}

/// The configuration's fields, so a test can see whether a capex changed any of them.
fn fields_entries(fields: &Fields) -> Vec<(String, Value)> {
    fields.entries().map(|(key, value)| (key.clone(), value.clone())).collect()
}

/// One day's simulation parameters, as a whole hand-over writes them.
fn kpi_parameters() -> SimulationParameters {
    serde_json::from_value(json!({
        "start_date": "2021-01-04T00:00:00", "end_date": "2021-01-05T00:00:00",
        "seconds_per_timestep": KPI_SECONDS_PER_TIMESTEP, "year": 2021, "timesteps": KPI_STEPS_PER_DAY,
        "country": "DE", "weather_year": null, "part_load_above_seconds": 0.0,
        "surplus_control": false, "multiple_buildings": false
    }))
    .expect("the run's parameters parse")
}

/// The twin of the recorded example hand-over. The KPIs read the run, not the step's state.
fn twin() -> HeatPumpControllerShTwin {
    let handover = Handover::parse(&example_value().to_string()).expect("the hand-over parses");
    HeatPumpControllerShTwin::from_handover(&handover).expect("the twin builds")
}

/// One result column, described as the oracle describes `all_outputs`.
fn kpi_output(component_name: &str, field_name: &str, load_type: LoadTypes, unit: Units) -> OutputColumn {
    OutputColumn {
        component_name: component_name.into(),
        building_label: String::new(),
        field_name: field_name.into(),
        load_type: load_type.name().into(),
        unit: unit.name().into(),
        postprocessing_flags: Vec::new(),
    }
}

/// A constant 2 kW over a day, as one value per 900 s step in W.
fn constant_day_power_in_watt() -> Vec<f64> {
    vec![KPI_CONSTANT_POWER_IN_WATT; KPI_STEPS_PER_DAY]
}

/// A run's results with a foreign heating-energy column and, when asked, the controller's own four outputs.
fn kpi_results(with_own_outputs: bool) -> Results {
    let power = constant_day_power_in_watt();
    let hours_per_step = KPI_SECONDS_PER_TIMESTEP as f64 / KPI_SECONDS_PER_HOUR;
    let energy_per_step: Vec<f64> = power.iter().map(|watts| watts * hours_per_step).collect();
    let mut columns = vec![(
        kpi_output("Building", "TheoreticalThermalBuildingDemand", LoadTypes::Heating, Units::Kwh),
        energy_per_step,
    )];
    if with_own_outputs {
        columns.push((kpi_output(KPI_NAME, STATE_SH, LoadTypes::Any, Units::Any), vec![1.0; power.len()]));
        columns.push((
            kpi_output(KPI_NAME, OWN_NEED_ELECTRICAL_POWER_IN_WATT, LoadTypes::Electricity, Units::Watt),
            power.clone(),
        ));
        columns.push((
            kpi_output(KPI_NAME, REQUESTED_PART_LOAD_RATIO_SH, LoadTypes::Any, Units::Any),
            vec![0.5; power.len()],
        ));
        columns.push((
            kpi_output(KPI_NAME, TARGET_TEMPERATURE_SH_IN_CELSIUS, LoadTypes::Temperature, Units::Celsius),
            vec![40.0; power.len()],
        ));
    }
    let (outputs, values): (Vec<_>, Vec<_>) = columns.into_iter().unzip();
    Results::new(outputs, values, KPI_SECONDS_PER_TIMESTEP).expect("a result set")
}

/// Catches an implementation that reports an entry from the run's columns, or takes the deviceless defaults instead
/// of the controller's own overrides. Python's `get_component_kpi_entries` returns `[]` without walking
/// `all_outputs`, so even a day's constant power in its own outputs gives no entry: the builtin sum of that power is
/// the power times 24 h, which shows the test's results are not accidentally empty. The class does not declare
/// `MODELS_NO_DEVICE`; its opex and capex are the two zero defaults, and so is its maintenance.
#[test]
fn the_controller_reports_nothing_from_a_days_results() {
    const { assert!(!<HeatPumpControllerShTwin as ComponentKpis>::MODELS_NO_DEVICE) };
    let power = constant_day_power_in_watt();
    let hours = KPI_STEPS_PER_DAY as f64 * KPI_SECONDS_PER_TIMESTEP as f64 / KPI_SECONDS_PER_HOUR;
    assert_eq!(hours, KPI_HOURS_PER_DAY, "one day of 900 s steps is 24 hours");
    assert_eq!(
        py_sum(&power) / KPI_STEPS_PER_DAY as f64 * hours / 1000.0,
        KPI_CONSTANT_POWER_IN_WATT / 1000.0 * KPI_HOURS_PER_DAY,
        "a constant power over a day is the power times 24 h"
    );

    let twin = twin();
    let config = RefCell::new(kpi_config());
    let parameters = kpi_parameters();
    let source = KpiSource::for_component(KPI_NAME, KPI_NAME, Vec::new(), None, None, None);
    for results in [kpi_results(true), kpi_results(false)] {
        let run = ComponentRun::new(KPI_NAME, &config, &parameters, &results);
        assert!(component_kpi_entries(&twin, &run, &source).expect("no entries").is_empty());
        assert_eq!(twin.get_cost_opex(&run).expect("zero opex"), OpexCostDataClass::get_default_opex_cost_data_class());
        assert_eq!(
            run.capital_cost_data::<HeatPumpControllerShTwin>().expect("zero capex"),
            CapexCostDataClass::get_default_capex_cost_data_class()
        );
        assert_eq!(HeatPumpControllerShTwin::calc_maintenance_cost(&run).expect("zero maintenance"), 0.0);
    }
}

/// Catches a capex that prices the controller through the device table or writes its figures back into the
/// configuration: Python's static method only returns the zero default. A deviceless component costs nothing too, but
/// by the trait's short-circuit, not by its own capex (which refuses here), so the controller's zeros must come from
/// its own override.
#[test]
fn the_capex_writes_nothing_back_and_a_deviceless_component_costs_nothing() {
    /// A component that models no device, and whose own capex is not implemented.
    struct Deviceless;
    impl ComponentKpis for Deviceless {
        const MODELS_NO_DEVICE: bool = true;

        fn get_cost_capex(_: &mut Fields, _: &SimulationParameters) -> Result<CapexCostDataClass, Refusal> {
            Err(Refusal::new("NotImplementedError", "a deviceless component has no capex"))
        }
    }

    let original = kpi_config();
    let config = RefCell::new(original.clone());
    let parameters = kpi_parameters();
    let results = kpi_results(false);
    let run = ComponentRun::new(KPI_NAME, &config, &parameters, &results);
    let zero_capex = CapexCostDataClass::get_default_capex_cost_data_class();

    let mut direct = original.clone();
    assert_eq!(
        HeatPumpControllerShTwin::get_cost_capex(&mut direct, &parameters).expect("the controller's capex"),
        zero_capex,
        "the controller's own capex answers rather than refusing"
    );
    assert_eq!(fields_entries(&direct), fields_entries(&original), "Python's static method changes no field");
    assert_eq!(run.capital_cost_data::<HeatPumpControllerShTwin>().expect("the controller's capex"), zero_capex);
    assert_eq!(fields_entries(&config.borrow()), fields_entries(&original), "no capex figure was written back");

    assert!(Deviceless.get_component_kpi_entries(&run).expect("no entries").is_empty());
    assert_eq!(
        Deviceless.get_cost_opex(&run).expect("zero opex"),
        OpexCostDataClass::get_default_opex_cost_data_class()
    );
    assert_eq!(
        capital_cost_data::<Deviceless>(&mut original.clone(), &parameters).expect("zero capex"),
        zero_capex,
        "the deviceless short-circuit never calls its refusing capex"
    );
    assert_eq!(
        Deviceless::get_cost_capex(&mut original.clone(), &parameters)
            .expect_err("the deviceless capex refuses")
            .class_name,
        "NotImplementedError"
    );
}
