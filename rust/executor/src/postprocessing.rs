//! `PostProcessor.run`'s four options for a run without Python (bead 4fhq.38).
//!
//! The order is Python's: `COMPUTE_OPEX` asks every component of a building for `get_cost_opex` and writes the opex
//! table; `COMPUTE_CAPEX` asks it for `capital_cost_data` and writes the capex table; `COMPUTE_KPIS` gathers every
//! component's `component_kpi_entries` and builds [`KpiGenerator`], whose general and cost KPIs read the run's
//! `Results` and the two tables that exist; `WRITE_KPIS_TO_JSON` (or `PLOT_SANKEY` with computed KPIs) writes the
//! tag-sorted collection through `write_kpis_to_json_file`. The components are the engine's own, handed back after the
//! run with their last state and with the configuration the cost methods wrote.

use std::collections::BTreeMap;
use std::path::Path;

use hisim_component::{Declaration, Refusal, SimulationParameters};
use hisim_engine::NativeComponent;
use hisim_postprocessing::{
    capex_calculation, opex_calculation, write_kpis_to_json_file, write_kpis_to_json_file_in_result_directory,
    CapexCostDataClass, ComponentKpiEntries, CostTable, CostedComponent, KpiGenerator, KpiGeneratorInputs,
    OpexCostDataClass, Results, TableInputs,
};

use crate::executor::{planned_authored_of, planned_record_of, run_plan_with_components, Machine, PlannedRun};
use crate::postprocessing_options::RunOptions;

/// What `PostProcessor.run` computed of a finished run, in the order it computed it.
#[derive(Debug)]
pub struct PostProcessedRun {
    /// Every component in the simulator's order, with its building label and KPI entries.
    pub components: Vec<ComponentKpiEntries>,
    /// What `opex_calculation` read, when `COMPUTE_OPEX` was set.
    pub opex_inputs: Option<TableInputs<OpexCostDataClass>>,
    /// What `capex_calculation` read, when `COMPUTE_CAPEX` was set.
    pub capex_inputs: Option<TableInputs<CapexCostDataClass>>,
    /// The opex table the KPI generator reads back, when its CSV was written.
    pub opex_table: Option<CostTable>,
    /// The capex table the KPI generator reads back, when its CSV was written.
    pub capex_table: Option<CostTable>,
    /// `ppdt.kpi_collection_dict_sorted`, when `COMPUTE_KPIS` was set.
    pub kpis: Option<KpiGenerator>,
    /// The text of `all_kpis.json`, when the options ask for the file; `None` when Python writes no file.
    pub all_kpis_text: Option<String>,
}

impl PostProcessedRun {
    /// Write the computed text into a result directory, and do nothing when the run wrote no `all_kpis.json`.
    ///
    /// # Errors
    /// An `OSError` refusal if the file cannot be written, or the writer's `ValueError` for a collection that was
    /// never computed.
    pub fn write_all_kpis_to_result_directory(&self, directory: &Path) -> Result<(), Refusal> {
        if self.all_kpis_text.is_none() {
            return Ok(());
        }
        write_kpis_to_json_file_in_result_directory(
            directory,
            self.kpis.as_ref().map(|generator| &generator.kpi_collection_dict_sorted),
        )
    }
}

/// Plan, run and post-process a realized record; answer the text of its `all_kpis.json`.
///
/// Every component declares in Rust: no declaration is handed in. The plan is [`planned_record_of`]'s; the rest is
/// [`all_kpis_of_planned`]'s. A run whose options do not write the file answers an empty text.
///
/// # Errors
/// The planning refusals, or [`all_kpis_of_planned`]'s.
pub fn all_kpis_of_record(
    record_text: &str,
    parameters_text: &str,
    path_roots_json: &str,
    machine: &Machine,
) -> Result<String, Refusal> {
    let declared_elsewhere: BTreeMap<String, Declaration> = BTreeMap::new();
    all_kpis_of_planned(planned_record_of(record_text, parameters_text, path_roots_json, machine, &declared_elsewhere)?)
}

/// The run without Python from the two files a user writes: configure, size, plan, run and post-process an authored
/// energy-system file; answer the text of its `all_kpis.json`.
///
/// The plan is [`planned_authored_of`]'s; the rest is [`all_kpis_of_planned`]'s, shared with the record path.
///
/// # Errors
/// The reader's, configurator's, sizing kernel's or planner's refusal, or [`all_kpis_of_planned`]'s.
pub fn all_kpis_of_authored(
    file_text: &str,
    parameters_text: &str,
    path_roots_json: &str,
    machine: &Machine,
) -> Result<String, Refusal> {
    all_kpis_of_planned(planned_authored_of(file_text, parameters_text, path_roots_json, machine)?)
}

/// `Simulator.run_all_timesteps` and its `PostProcessor` of a planned system: run the plan on the engine, read the
/// results in `all_outputs`' order and post-process them with the run's own components; answer the text of
/// `all_kpis.json`, empty when the run's options do not write the file.
///
/// # Errors
/// The run, results, a component's KPI or cost, a cost table, the `KpiGenerator`, or the file writer's refusal; a
/// `NotImplementedError` for a class whose post-processing is not ported.
pub fn all_kpis_of_planned(planned: PlannedRun) -> Result<String, Refusal> {
    let (output, components) = run_plan_with_components(&planned.plan)?;
    let results = planned.results_of(&output)?;
    let postprocessed = postprocess_finished_run(components, results, &planned.parameters, &planned.options)?;
    Ok(postprocessed.all_kpis_text.unwrap_or_default())
}

/// `PostProcessor.run` over the engine's components and a finished run's `Results`, in the four options' order.
///
/// The opex and capex tables are computed only when their options are set: `KpiGenerator` reads `None` where Python's
/// CSV file would not exist. Component KPI entries come last, so they see the configuration the cost methods wrote,
/// as Python's do in `KpiPreparation.get_all_component_kpis`.
///
/// # Errors
/// A `NotImplementedError` refusal for a class whose post-processing is not ported; a component's, a table's, the
/// generator's or the JSON writer's refusal.
pub fn postprocess_finished_run(
    components: Vec<NativeComponent>,
    results: Results,
    parameters: &SimulationParameters,
    options: &RunOptions,
) -> Result<PostProcessedRun, Refusal> {
    for component in &components {
        component.ensure_postprocessing_is_ported()?;
    }
    let buildings = building_objects_in_district(&components);
    let opex_inputs = if options.compute_opex {
        Some(opex_inputs_of(&components, &results, &buildings, parameters.multiple_buildings)?)
    } else {
        None
    };
    let capex_inputs = if options.compute_capex {
        Some(capex_inputs_of(&components, &buildings, parameters.multiple_buildings)?)
    } else {
        None
    };
    let opex_table = opex_inputs
        .as_ref()
        .map(|inputs| opex_calculation(&inputs.components, inputs.multiple_buildings, &inputs.buildings))
        .transpose()?;
    let capex_table = capex_inputs
        .as_ref()
        .map(|inputs| capex_calculation(&inputs.components, inputs.multiple_buildings, &inputs.buildings))
        .transpose()?;
    let component_entries =
        if options.compute_kpis { component_entries_of(&components, &results)? } else { Vec::new() };
    let kpis = if options.compute_kpis {
        Some(KpiGenerator::new(KpiGeneratorInputs {
            components: component_entries.clone(),
            results,
            building_objects_in_district_list: buildings.clone(),
            multiple_buildings: parameters.multiple_buildings,
            opex_table: opex_table.clone(),
            capex_table: capex_table.clone(),
        })?)
    } else {
        None
    };
    let all_kpis_text = if options.writes_all_kpis() {
        Some(write_kpis_to_json_file(kpis.as_ref().map(|generator| &generator.kpi_collection_dict_sorted))?)
    } else {
        None
    };
    Ok(PostProcessedRun {
        components: component_entries,
        opex_inputs,
        capex_inputs,
        opex_table,
        capex_table,
        kpis,
        all_kpis_text,
    })
}

/// `PostProcessor.get_building_objects_in_district`: every building label of the run's components.
///
/// Python puts the labels through a `set`; one building, the golden case, has one order either way. The Rust path
/// keeps the first-seen order of the simulator's components, so a multi-building run is deterministic.
fn building_objects_in_district(components: &[NativeComponent]) -> Vec<String> {
    let mut buildings = Vec::new();
    for component in components {
        if !buildings.iter().any(|building| building == component.building_label()) {
            buildings.push(component.building_label().to_owned());
        }
    }
    buildings
}

/// `opex_calculation`'s inputs: a component is asked for its opex only when its building is one of the run's.
///
/// # Errors
/// A component's own refusal.
fn opex_inputs_of(
    components: &[NativeComponent],
    results: &Results,
    buildings: &[String],
    multiple_buildings: bool,
) -> Result<TableInputs<OpexCostDataClass>, Refusal> {
    let mut costed = Vec::with_capacity(components.len());
    for component in components {
        let costs = if buildings.iter().any(|building| building == component.building_label()) {
            Some(component.cost_opex(results)?)
        } else {
            None
        };
        costed.push(CostedComponent {
            component_name: component.component_name().to_owned(),
            building_label: component.building_label().to_owned(),
            role: component.cost_role(),
            costs,
        });
    }
    Ok(TableInputs { multiple_buildings, buildings: buildings.to_vec(), components: costed })
}

/// `capex_calculation`'s inputs: a component is asked for its capex only when its building is one of the run's.
///
/// # Errors
/// A component's own refusal; its static method may write rounded capex into the component's configuration.
fn capex_inputs_of(
    components: &[NativeComponent],
    buildings: &[String],
    multiple_buildings: bool,
) -> Result<TableInputs<CapexCostDataClass>, Refusal> {
    let mut costed = Vec::with_capacity(components.len());
    for component in components {
        let costs = if buildings.iter().any(|building| building == component.building_label()) {
            Some(component.capital_cost_data()?)
        } else {
            None
        };
        costed.push(CostedComponent {
            component_name: component.component_name().to_owned(),
            building_label: component.building_label().to_owned(),
            role: component.cost_role(),
            costs,
        });
    }
    Ok(TableInputs { multiple_buildings, buildings: buildings.to_vec(), components: costed })
}

/// `KpiPreparation.get_all_component_kpis`: every component's building label and stamped KPI entries, in order.
///
/// # Errors
/// A component's own refusal.
fn component_entries_of(
    components: &[NativeComponent],
    results: &Results,
) -> Result<Vec<ComponentKpiEntries>, Refusal> {
    let mut collected = Vec::with_capacity(components.len());
    for component in components {
        collected.push(ComponentKpiEntries {
            building_label: component.building_label().to_owned(),
            entries: component.component_kpi_entries(results)?,
        });
    }
    Ok(collected)
}

#[cfg(test)]
mod tests {
    use std::fs;

    use super::*;
    use hisim_component::declaration::{DeclaredOutput, FeedRule, PostprocessingFlag};
    use hisim_component::loadtypes::{InandOutputType, LoadTypes, Units};
    use hisim_engine::LoopOutput;
    use hisim_postprocessing::ALL_KPIS_FILE_NAME;
    use hisim_wiring::constructed_system::{ComponentProxy, OutputPort};
    use hisim_wiring::reference_loop::LoopPlan as WiringLoopPlan;
    use serde_json::{json, Value};

    use crate::twins::SystemComponent;

    /// One record component with a configuration identity and one declared output, plus one grown output.
    fn record_component(name: &str) -> SystemComponent {
        SystemComponent {
            name: name.to_owned(),
            runtime_name: name.to_owned(),
            class_path: format!("Example.{name}"),
            config_class: format!("Example.{name}Config"),
            config: json!({"component_id": {"name": name, "building": null, "unit": null}}),
            items: Vec::new(),
        }
    }

    /// One declaration whose only constructed output carries a postprocessing flag; a grown output has none.
    fn declaration() -> Declaration {
        Declaration {
            class_name: "A".to_owned(),
            full_class_name: "Example.A".to_owned(),
            kind: "PhysicsComponent".to_owned(),
            inputs: Vec::new(),
            outputs: vec![DeclaredOutput::new("Power", LoadTypes::Electricity, Units::Watt).with_postprocessing_flags(
                &[PostprocessingFlag::InandOutputType(InandOutputType::ElectricityProduction)],
            )],
            default_connections: BTreeMap::new(),
            default_feeds: BTreeMap::new(),
            feed_rule: FeedRule::ByClass,
            aggregator: false,
            channels: Vec::new(),
            published_signals: Vec::new(),
            carrier_check: None,
        }
    }

    /// One proxy with a constructed output and a grown one.
    fn proxy(name: &str) -> ComponentProxy {
        let output = |field_name: &str| OutputPort {
            field_name: field_name.to_owned(),
            load_type: LoadTypes::Electricity.name().to_owned(),
            unit: Units::Watt.name().to_owned(),
            unit_value: Units::Watt.value().to_owned(),
            source_component_class: None,
        };
        ComponentProxy {
            file_name: name.to_owned(),
            component_name: name.to_owned(),
            class_name: "A".to_owned(),
            full_class_name: "Example.A".to_owned(),
            kind: "PhysicsComponent".to_owned(),
            inputs: Vec::new(),
            outputs: vec![output("Power"), output("Grown")],
            default_connections: BTreeMap::new(),
            declared_feeds: BTreeMap::new(),
            my_component_outputs: Vec::new(),
            my_component_inputs: Vec::new(),
            channels: Vec::new(),
            carrier_check: None,
        }
    }

    /// The run's parameters, with two steps at the step length the results frame carries.
    fn parameters() -> SimulationParameters {
        serde_json::from_value(json!({
            "start_date": "2021-01-01T00:00:00", "end_date": "2021-01-02T00:00:00",
            "seconds_per_timestep": 900, "year": 2021, "timesteps": 2, "country": "DE",
            "weather_year": null, "part_load_above_seconds": 600.0, "surplus_control": true,
            "multiple_buildings": false
        }))
        .expect("the run's parameters")
    }

    /// A planned record of two components, each with one declared output and one grown output in four slots.
    fn planned_record() -> PlannedRun {
        let loop_plan: WiringLoopPlan = serde_json::from_value(json!({
            "number_of_values": 4,
            "components": [
                {"name": "A", "kind": "PhysicsComponent", "output_slots": [0, 1], "input_sources": []},
                {"name": "B", "kind": "PhysicsComponent", "output_slots": [2, 3], "input_sources": []}
            ],
            "evaluation_order": [0, 1], "physics_cycles": [], "l2_cycles": [],
            "maximum_passes": 10, "convergence_threshold": 0.0001, "forced_after_passes": 5
        }))
        .expect("a wiring loop plan");
        PlannedRun {
            plan: Value::Null,
            components: vec![record_component("A"), record_component("B")],
            declarations: BTreeMap::from([("A".to_owned(), declaration()), ("B".to_owned(), declaration())]),
            proxies: vec![proxy("A"), proxy("B")],
            loop_plan,
            parameters: parameters(),
            options: RunOptions::default(),
        }
    }

    /// Every output reaches `Results` once, in slot order, with its owner, flags and building; each column reads its
    /// slot of every step. A grown output has no declaration's flags.
    #[test]
    fn every_output_reaches_results_once_and_in_slot_order() {
        let planned = planned_record();
        let columns = planned.output_columns().expect("four described outputs");
        assert_eq!(columns.len(), 4);
        let names: Vec<String> =
            columns.iter().map(|column| format!("{}.{}", column.component_name, column.field_name)).collect();
        assert_eq!(names, ["A.Power", "A.Grown", "B.Power", "B.Grown"]);
        assert!(columns.iter().all(|column| column.building_label == "BUI1"));
        assert_eq!(columns[0].postprocessing_flags, ["InandOutputType.ELECTRICITY_PRODUCTION"]);
        assert!(columns[1].postprocessing_flags.is_empty());
        let values: Vec<f64> = vec![10.0, 20.0, 30.0, 40.0, 11.0, 21.0, 31.0, 41.0];
        let output =
            LoopOutput { data: values.iter().flat_map(|value| value.to_ne_bytes()).collect(), pass_counts: vec![1, 1] };
        let results = planned.results_of(&output).expect("the run's results");
        assert_eq!(results.timesteps(), 2);
        for slot in 0..4 {
            assert_eq!(results.column(slot), &[values[slot], values[slot + 4]]);
        }
    }

    /// A plan whose slots repeat or leave a gap cannot silently drop or duplicate an output's series.
    #[test]
    fn repeated_and_gapped_slots_are_refused() {
        let mut planned = planned_record();
        planned.loop_plan.components[1].output_slots = vec![1, 3];
        assert!(planned.output_columns().expect_err("a repeated slot").message.contains("slot 1"));
        planned.loop_plan.components[1].output_slots = vec![3, 4];
        assert!(planned.output_columns().expect_err("a gap").message.contains("skip 2"));
    }

    /// A run without `COMPUTE_KPIS` writes no `all_kpis.json`; `WRITE_KPIS_TO_JSON` without it is Python's refusal.
    #[test]
    fn a_run_without_computed_kpis_writes_no_file() {
        let directory = std::env::temp_dir().join(format!("hisim_executor_no_kpis_{}", std::process::id()));
        let _ = fs::remove_dir_all(&directory);
        fs::create_dir_all(&directory).expect("a result directory");
        let no_options = RunOptions::default();
        let results = Results::new(Vec::new(), Vec::new(), 900).expect("empty results");
        let run = postprocess_finished_run(Vec::new(), results, &parameters(), &no_options)
            .expect("a run without post-processing options");
        assert!(run.all_kpis_text.is_none());
        run.write_all_kpis_to_result_directory(&directory).expect("no file is written");
        assert!(!directory.join(ALL_KPIS_FILE_NAME).exists());

        let write_without_kpis = RunOptions { write_kpis_to_json: true, ..RunOptions::default() };
        let results = Results::new(Vec::new(), Vec::new(), 900).expect("empty results");
        let refusal = postprocess_finished_run(Vec::new(), results, &parameters(), &write_without_kpis)
            .expect_err("Python refuses a file without computed KPIs");
        assert_eq!(refusal.class_name, "ValueError");
        assert!(refusal.message.contains("COMPUTE_KPIS"), "{}", refusal.message);
        fs::remove_dir_all(&directory).expect("the temporary directory is removed");
    }
}
