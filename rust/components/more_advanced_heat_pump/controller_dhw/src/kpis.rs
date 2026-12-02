//! `controller_dhw.py`'s post-processing half (bead 4fhq.37.3): the KPI entries, opex and capex of
//! `MoreAdvancedHeatPumpHPLibControllerDHW`.
//!
//! Python's `get_component_kpi_entries` returns an empty list, and `get_cost_opex` and the static
//! `get_cost_capex` each return their data class's zero default. None of the three methods reads `all_outputs`, the
//! results frame, the component's configuration or the simulation parameters; none loops over a column, uses a
//! reduction, calls `KpiHelperClass` or `CapexComputationHelperFunctions`, prices a device, or writes a figure back
//! into the configuration. Python raises nowhere in these methods, so neither does Rust.
//!
//! `cost_relevance = CostRelevance.FREE_OF_COST` is a declaration for the lifecycle cost engine, not
//! `Component.MODELS_NO_DEVICE`. The class does not set `MODELS_NO_DEVICE`, so the twin answers all three methods
//! itself instead of taking a deviceless component's defaults.

use hisim_component::{Fields, Refusal, SimulationParameters};
use hisim_postprocessing::{CapexCostDataClass, ComponentKpis, ComponentRun, KpiEntry, OpexCostDataClass};

use crate::controller_dhw::HeatPumpControllerDhwTwin;

/// `MoreAdvancedHeatPumpHPLibControllerDHW`'s three post-processing overrides. The class does not declare
/// `MODELS_NO_DEVICE`, so the empty entries and zero costs are the class's own answers.
impl ComponentKpis for HeatPumpControllerDhwTwin {
    /// `get_component_kpi_entries`: the class's own empty list, regardless of its outputs. It reports no entry with
    /// a name, unit, value, tag or description, and reads no result column.
    fn get_component_kpi_entries(&self, _run: &ComponentRun<'_>) -> Result<Vec<KpiEntry>, Refusal> {
        Ok(Vec::new())
    }

    /// `get_cost_opex`: `OpexCostDataClass.get_default_opex_cost_data_class()`. Python does not call
    /// `self.calc_maintenance_cost()` here, so neither does Rust.
    fn get_cost_opex(&self, _run: &ComponentRun<'_>) -> Result<OpexCostDataClass, Refusal> {
        Ok(OpexCostDataClass::get_default_opex_cost_data_class())
    }

    /// `get_cost_capex`: `CapexCostDataClass.get_default_capex_cost_data_class()`. Python neither reads nor
    /// overwrites `config`, so the configuration stays exactly as the hand-over wrote it.
    fn get_cost_capex(_config: &mut Fields, _parameters: &SimulationParameters) -> Result<CapexCostDataClass, Refusal> {
        Ok(CapexCostDataClass::get_default_capex_cost_data_class())
    }
}

#[cfg(test)]
mod tests {
    use std::cell::RefCell;

    use hisim_component::loadtypes::{LoadTypes, Units};
    use hisim_component::{Component, Handover};
    use hisim_postprocessing::{OutputColumn, Results};
    use serde_json::json;

    use super::*;
    use crate::ports::{CHARGES_WITHOUT_RAISE, STATE_DHW, SUPPLY_TEMPERATURE_SET_FOR_DHW_IN_CELSIUS};

    /// The instance name of `tests/handover_example.json`, also the owner of the results' own columns.
    const COMPONENT_NAME: &str = "HeatPumpControllerDHW";
    /// A quarter-hour step: 96 of them make a day.
    const SECONDS_PER_TIMESTEP: i64 = 900;
    const STEPS_PER_DAY: usize = 24 * 4;

    /// One `all_outputs` entry with the load type and unit of a controller output.
    fn output(component_name: &str, field_name: &str, load_type: LoadTypes, unit: Units) -> OutputColumn {
        OutputColumn {
            component_name: component_name.into(),
            building_label: String::new(),
            field_name: field_name.into(),
            load_type: load_type.name().into(),
            unit: unit.name().into(),
            postprocessing_flags: Vec::new(),
        }
    }

    /// A whole day of the controller's three outputs plus another component's constant heating power. The controller
    /// reads none of these columns; the results exist to show that its empty answer is not a missing-output branch.
    fn day_results() -> Results {
        let outputs = vec![
            output(COMPONENT_NAME, STATE_DHW, LoadTypes::Any, Units::Any),
            output(COMPONENT_NAME, SUPPLY_TEMPERATURE_SET_FOR_DHW_IN_CELSIUS, LoadTypes::Temperature, Units::Celsius),
            output(COMPONENT_NAME, CHARGES_WITHOUT_RAISE, LoadTypes::Any, Units::Binary),
            output("SomeOtherComponent", "ThermalPower", LoadTypes::Heating, Units::Watt),
        ];
        let columns = vec![
            vec![2.0; STEPS_PER_DAY],
            vec![60.0; STEPS_PER_DAY],
            vec![1.0; STEPS_PER_DAY],
            vec![1_000.0; STEPS_PER_DAY],
        ];
        Results::new(outputs, columns, SECONDS_PER_TIMESTEP).expect("one column of a day's steps per output")
    }

    /// The run's parameters, of a shape the post-processing never reads.
    fn parameters() -> SimulationParameters {
        serde_json::from_value(json!({
            "start_date": "2021-01-01T00:00:00", "end_date": "2021-01-02T00:00:00", "seconds_per_timestep": 900,
            "year": 2021, "timesteps": 96, "country": "DE", "weather_year": null, "part_load_above_seconds": 0.0,
            "surplus_control": false, "multiple_buildings": false
        }))
        .expect("simulation parameters")
    }

    /// A configuration with a sentinel field: a capex that costs a device or writes its figures back would change it.
    fn config() -> Fields {
        serde_json::from_value(json!({
            "component_id": {"name": COMPONENT_NAME},
            "sentinel": 7.0
        }))
        .expect("a configuration object")
    }

    /// The whole component, built from its interface alone.
    fn twin() -> HeatPumpControllerDhwTwin {
        let handover = Handover::parse(include_str!("../tests/handover_example.json")).expect("the example parses");
        HeatPumpControllerDhwTwin::from_handover(&handover).expect("the example builds")
    }

    /// The controller reports no KPI entries of its own even with a day of its own outputs, and does so without
    /// declaring `MODELS_NO_DEVICE`: the empty list is the class's answer, not a deviceless default.
    #[test]
    fn the_controller_reports_no_entries_but_models_a_device() {
        const { assert!(!<HeatPumpControllerDhwTwin as ComponentKpis>::MODELS_NO_DEVICE) };
        let results = day_results();
        assert_eq!(results.of_component(COMPONENT_NAME).count(), 3);
        assert_eq!(SECONDS_PER_TIMESTEP as usize * STEPS_PER_DAY, 24 * 60 * 60);
        let (config, parameters) = (RefCell::new(config()), parameters());
        let run = ComponentRun::new(COMPONENT_NAME, &config, &parameters, &results);
        let entries = twin().get_component_kpi_entries(&run).expect("the class's own empty list");
        assert!(entries.is_empty());
    }

    /// Both costs are the shared defaults for any run, with no refusal and no write to the configuration; the
    /// zero capex also gives zero maintenance through the shared `calc_maintenance_cost`.
    #[test]
    fn the_costs_are_zero_defaults_and_leave_the_configuration_alone() {
        let (results, parameters) = (day_results(), parameters());
        let config = RefCell::new(config());
        let before: Vec<_> = config.borrow().entries().map(|(key, value)| (key.clone(), value.clone())).collect();
        let run = ComponentRun::new(COMPONENT_NAME, &config, &parameters, &results);

        let opex = twin().get_cost_opex(&run).expect("the class's own default opex");
        assert_eq!(opex, OpexCostDataClass::get_default_opex_cost_data_class());
        let capex = run.capital_cost_data::<HeatPumpControllerDhwTwin>().expect("the class's own default capex");
        assert_eq!(capex, CapexCostDataClass::get_default_capex_cost_data_class());
        assert_eq!(HeatPumpControllerDhwTwin::calc_maintenance_cost(&run).expect("zero capex maintenance"), 0.0);

        let after: Vec<_> = config.borrow().entries().map(|(key, value)| (key.clone(), value.clone())).collect();
        assert_eq!(after, before);
    }

    /// None of the methods reads the run's outputs or configuration fields: an empty results frame and an empty
    /// configuration answer just as a whole day and a realized configuration do.
    #[test]
    fn the_methods_answer_without_any_output_or_configuration_field() {
        let results = Results::new(Vec::new(), Vec::new(), SECONDS_PER_TIMESTEP).expect("empty results");
        let (config, parameters) = (RefCell::new(Fields::default()), parameters());
        let run = ComponentRun::new(COMPONENT_NAME, &config, &parameters, &results);
        let twin = twin();
        assert!(twin.get_component_kpi_entries(&run).expect("no entries without outputs").is_empty());
        assert_eq!(
            twin.get_cost_opex(&run).expect("default opex without outputs"),
            OpexCostDataClass::get_default_opex_cost_data_class()
        );
        let mut bare_config = Fields::default();
        assert_eq!(
            HeatPumpControllerDhwTwin::get_cost_capex(&mut bare_config, &parameters).expect("default capex"),
            CapexCostDataClass::get_default_capex_cost_data_class()
        );
        assert_eq!(bare_config.entries().count(), 0);
    }
}
