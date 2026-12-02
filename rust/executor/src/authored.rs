//! `hisim/energy_system/executor.py`: `build_energy_system` from the two files an author writes.
//!
//! `RawDocument.read` and `EnergySystemReader.build` are `hisim_wiring::loader::load_authored`;
//! `EnergySystemExecutor.expand` is a no-op for the flat version-3 files this path accepts, and the loader refuses
//! the groups, variants and imports that would need it. `validate_classes` and `configure_energy_system` are shared
//! with the configuring bead, `resolve_sizing` is the sizing kernel's bridge, and `wire_energy_system`'s later steps
//! are [`crate::executor::plan_of_reading`], shared with `plan_of_record`. What this module gives the planner is
//! exactly what `hisim_wiring::realized_record_json` reads from a realized record of the same system: every
//! component's name, runtime name, classes, sized hand-over configuration and input items.

use hisim_component::Refusal;
use hisim_config::sizing_bridge::{resolve_sizing, sized_handover, SizingOutcome};
use hisim_config::RunPaths;
use hisim_engine::TwinRegistry;
use hisim_wiring::configured_system::configured_json;
use hisim_wiring::simulation_parameters;
use hisim_wiring::{configured_system_with_roots, sizing_sources_json, ConfiguredSystem};

use crate::executor::SystemReading;
use crate::twins::SystemComponent;

/// `build_energy_system`: read, expand, configure and size an authored file, then give the planner its components.
///
/// The parameters are read once, as `SimulationParametersReader.read` does, and the two machine-dependent entries
/// are added by the shared planner from the [`crate::executor::Machine`] the caller hands it. Sizing uses the same
/// `TwinRegistry` whose declarations the planner asks for, so an unported contribution or class stops the run before
/// any component is declared. A kernel failure is returned as the refusal it recorded, rather than yielding an
/// empty system.
///
/// # Errors
/// The reader's, class binder's or configurator's refusal; a `ValueError` for unreadable path roots or an incomplete
/// sized system; a sizing kernel failure or an unported law or contribution; a `NotImplementedError` for a class with
/// no Rust twin or declaration; the shared planner's refusals.
pub fn build_energy_system(
    file_text: &str,
    parameters_text: &str,
    path_roots_json: &str,
) -> Result<SystemReading, Refusal> {
    let configured = configured_system_with_roots(file_text, path_roots_json)?;
    let outcome = size_configured_system(&configured, path_roots_json)?;
    let entries = &configured.model.components;
    if outcome.configs.len() != entries.len() || configured.bindings.len() != entries.len() {
        return Err(Refusal::value_error(format!(
            "sizing gave {} configurations and the file holds {} entries with {} bindings.",
            outcome.configs.len(),
            entries.len(),
            configured.bindings.len()
        )));
    }
    let mut components = Vec::with_capacity(entries.len());
    for ((entry, binding), sized) in entries.iter().zip(&configured.bindings).zip(&outcome.configs) {
        if sized.name != entry.name {
            return Err(Refusal::value_error(format!(
                "sizing gave '{}' where the file holds '{}'.",
                sized.name, entry.name
            )));
        }
        components.push(SystemComponent {
            name: entry.name.clone(),
            runtime_name: hisim_wiring::configure::runtime_name(&entry.name),
            class_path: binding.class_path.clone(),
            config_class: binding.config_class.clone(),
            config: sized_handover(sized, &configured.resolver)?,
            items: entry.items.clone(),
        });
    }
    Ok(SystemReading {
        name: configured.model.name,
        setup_kind: configured.model.setup_kind,
        parameters: simulation_parameters::read(parameters_text)?,
        components,
    })
}

/// `resolve_sizing` of a configured system: every configuration after sizing and the report of the facts read.
///
/// The sizing kernel is handed the configured blocks and the file's `sizing_sources`, with the run's roots and the
/// standard `TwinRegistry` for the function laws and contributions. A kernel failure is returned as the refusal it
/// recorded. Shared by the plan of an authored file and the writer of its realized record.
///
/// # Errors
/// Unreadable path roots; the kernel's failure; an unported law or contribution.
pub fn size_configured_system(configured: &ConfiguredSystem, path_roots_json: &str) -> Result<SizingOutcome, Refusal> {
    let configured_json = configured_json(&configured.entries)?;
    let sources_json = sizing_sources_json(&configured.model)?;
    let paths = RunPaths::from_roots_json(path_roots_json)?;
    let outcome = resolve_sizing(&configured_json, &sources_json, &paths, &TwinRegistry::standard())?;
    match outcome.failure {
        Some(failure) => Err(failure),
        None => Ok(outcome),
    }
}

#[cfg(test)]
mod tests {
    use std::collections::BTreeMap;

    use hisim_component::declaration::MONITORED_ONLY_WEIGHT;
    use serde_json::{json, Value};

    use super::*;
    use crate::executor::{plan_of_authored, plan_of_record, Machine};

    /// One day of whole steps; a value derived from the parameters, not from Python's plan.
    const PARAMETERS: &str =
        "start_date: \"2021-01-01T00:00:00\"\nend_date: \"2021-01-02T00:00:00\"\nseconds_per_timestep: 900\n";
    /// The four roots a run is given; the meter's configuration holds no path field.
    const ROOTS: &str = r#"{"inputs":"/inputs","utsp_results":"/results","cache":"/inputs/cache","cwd":"/work"}"#;
    /// The canonical class of a component whose Rust type declares itself and needs no repository entry.
    const METER_CLASS: &str = "hisim.components.electricity_meter.ElectricityMeter";
    /// The complete `config` block a realized record writes for that class's `standard` preset.
    const METER_CONFIG: &str = "    config:\n      device_co2_footprint_in_kg: null\n      investment_costs_in_euro: null\n      lifetime_in_years: null\n      maintenance_costs_in_euro_per_year: null\n      subsidy_as_percentage_of_investment_costs: null\n";
    /// A monitored-only feed, written as both the authored file and its realized record write it.
    fn inputs_text() -> String {
        format!(
            "    inputs:\n      - from: Source.ElectricityProductionInWatt\n        tags: [ELECTRICITY_PRODUCTION]\n        weight: {MONITORED_ONLY_WEIGHT}\n"
        )
    }

    /// Two meters, one feeding the other, configured by their preset in the authored file.
    fn authored_text() -> String {
        format!(
            "schema_version: 3\nname: Example\nsetup_kind: demo\ncomponents:\n  Consumer:\n    class: {METER_CLASS}\n    preset: standard\n{}  Source:\n    class: {METER_CLASS}\n    preset: standard\n",
            inputs_text()
        )
    }

    /// The realized record Python would write for the same two entries: complete blocks and the same input items.
    fn record_text() -> String {
        format!(
            "schema_version: 3\nname: Example\nsetup_kind: demo\ncomponents:\n  Consumer:\n    class: {METER_CLASS}\n{METER_CONFIG}{}  Source:\n    class: {METER_CLASS}\n{METER_CONFIG}",
            inputs_text()
        )
    }

    /// The machine's two entries, neither of which this configuration reads.
    fn machine() -> Machine {
        Machine { cache_directories: Vec::new(), inputs_directory: String::from("/inputs") }
    }

    /// The authored path hands the planner the sized configuration and every input item of a file's entry.
    #[test]
    fn the_authored_path_hands_the_planner_sized_components_and_input_items() {
        let reading = build_energy_system(&authored_text(), PARAMETERS, ROOTS).expect("a configured and sized system");
        assert_eq!(reading.name, "Example");
        assert_eq!(reading.setup_kind, "demo");
        assert_eq!(reading.components.len(), 2);
        let consumer = &reading.components[0];
        assert_eq!(consumer.class_path, METER_CLASS);
        assert_eq!(consumer.config_class, "hisim.components.electricity_meter.ElectricityMeterConfig");
        assert_eq!(consumer.config["component_id"]["name"], json!("Consumer"));
        assert_eq!(consumer.config["component_id"]["building"], Value::Null);
        assert_eq!(consumer.items[0]["source"], json!("Source"));
        assert_eq!(consumer.items[0]["output"], json!("ElectricityProductionInWatt"));
    }

    /// An authored file's feed reaches the plan's wires, and both paths give the same plan hand-over by hand-over.
    #[test]
    fn the_authored_plan_equals_the_record_plan_and_wires_the_input_items() {
        let given = plan_of_authored(&authored_text(), PARAMETERS, ROOTS, &machine()).expect("an authored plan");
        let record =
            plan_of_record(&record_text(), PARAMETERS, ROOTS, &machine(), &BTreeMap::new()).expect("a record plan");
        assert_eq!(given, record);
        let consumer = &given["components"][0];
        let handover = &consumer["native"]["handover"];
        let dynamic_inputs = handover["dynamic_inputs"].as_array().expect("grown inputs");
        assert_eq!(dynamic_inputs.len(), 1);
        assert_eq!(dynamic_inputs[0]["source_object_name"], json!("Source"));
        assert_eq!(handover["input_sources"][0]["source_field_name"], json!("ElectricityProductionInWatt"));
        assert!(!consumer["input_sources"].as_array().expect("input sources").is_empty());
    }
}
