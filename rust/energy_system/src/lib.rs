//! HiSim's loop plan computed from a wired system: output slots, input sources, evaluation order and the loop's
//! limits.
//!
//! Python's `tests/rust_references/wired_system.py` writes down what a run without Python has to compute its plan from:
//! the step length and every component in the order added, with its outputs and the wires into its inputs. A built
//! simulator gives the same plan through `LoopPlan.of` and `Simulator.evaluation_order_of`; this crate computes it
//! from the JSON alone, so the Python module `hisim_rust_wiring` and the Rust executable both read one computation.
//!
//! One module per Python module:
//! - [`component`]: the five kind base classes and `SingleTimeStepValues.CONVERGENCE_THRESHOLD`;
//! - [`evaluation_order`]: `EvaluationOrder`, `ConstraintGraph`, `PhysicsOrder` and `L2Order`;
//! - [`simulator`]: `Simulator.evaluation_positions`, `evaluation_order_of` and the loop's limits;
//! - [`component_wrapper`]: `ComponentWrapper.register_component_outputs`, the slots;
//! - [`wired_system`]: the wired system's JSON and `plan_from_wired_system`;
//! - [`reference_loop`]: `LoopPlan` and `ComponentPlan`;
//! - [`wiring`]: the wires an energy-system file plans to, from its constructed system
//!   (`tests/rust_references/constructed_system.py`).
//!
//! The wiring planner adds one module per Python module of the energy-system package it mirrors:
//! - [`constructed_system`] holds the constructed system's JSON, its proxies and `wired_system_from`;
//! - [`channels`] holds `FeedRequest` and `TagDecoder`;
//! - [`config_channels`] holds the channels, the resolved connections and the derived port-name templates;
//! - [`channel_matching`] holds most-specific subset matching and the checks against a channel;
//! - [`feed_resolution`] holds `DynamicConnectionResolver`;
//! - [`dispatch_signals`] and [`aggregator_ports`] hold the checks an aggregator's batch passes;
//! - [`dynamic_component`] grows the aggregators' ports;
//! - [`names`] holds `NameSyntax.port_name_part`.
//!
//! A run without Python starts from a realized record (spec §4.10): [`record`] reads it and its parameters into the
//! components' realized configurations, with the config manifest of `tests/rust_references/config_manifest.py` (bead
//! 4fhq.71). One module per Python module of the reading: [`document`] (the strict YAML reader), [`loader`] (the
//! expanded file), [`entries`] (component entries and input items), [`classes`] (class bindings), [`codec`] (enum
//! values and overrides), [`configure`] (identity and paths), [`path_resolver`] (`${var}` roots) and
//! [`simulation_parameters`] (the run's parameters).
//!
//! The same [`record`] module *writes* a run's realized record (bead 4fhq.36.5): `ConfigBlockWriter`,
//! `SizingSourceWriter`, `RecordRealizer` and `realize`. One module per Python module of the writer: [`emitter`]
//! (the canonical YAML document and its scalar spellings), [`comments`] (`AnnotatedEmitter`, `ProvenanceComments`
//! and `write_record`), [`metadata`] (`RunMetadata`), [`audit_records`] and [`audit`] (`build_audit`), and
//! [`parameters_format`] (`ParameterNormalisation`, `ParameterFileName`, `ParameterFileWriter`). [`executor`] holds
//! `SimulationParametersReader`; `hisim-executor` joins configuring, sizing and writing where both crates are visible.
//!
//! One step earlier, [`configured_system`] reads an *authored* file (bead 4fhq.36.2): an entry names a `preset` and
//! overrides a few fields under `config`. The manifest holds each class's presets and field defaults in the written
//! form a record uses, so [`presets`] (`hisim/config/presets.py`) applies the overrides, [`configure`] realizes the
//! origins and [`record`] writes the block in the class's field order. `configured_system_with_roots` also keeps the
//! model's input items, its bridged `sizing_sources` and the path resolver, so a run without Python can size those
//! blocks and hand the result straight to the planner. `configured_json` is what `resolve_sizing` was handed; the
//! sizing kernel (`rust/config`, beads 4fhq.36.3 and .36.4) fills the `AUTO` fields.
//!
//! The wiring rules of the setup rules judge the plan: [`setup_rules_wiring`] (`hisim/setup_rules/wiring.py`),
//! [`setup_rules_assemblies`] (the three selection rules of `hisim/setup_rules/assemblies.py`),
//! [`setup_rules_rule`] (`hisim/setup_rules/rule.py`), [`setup_rules_registry`] (`hisim/setup_rules/registry.py`),
//! [`energy_system_errors`] (`hisim/energy_system/errors.py`) and [`difflib`] (Python's `difflib`).

use std::collections::BTreeSet;

use hisim_component::Refusal;

pub mod aggregator_ports;
pub mod audit;
pub mod audit_records;
pub mod channel_matching;
pub mod channels;
pub mod classes;
pub mod codec;
pub mod comments;
pub mod component;
pub mod component_wrapper;
pub mod config_channels;
pub mod configure;
pub mod configured_system;
pub mod constructed_system;
pub mod difflib;
pub mod dispatch_signals;
pub mod document;
pub mod dynamic_component;
pub mod emitter;
pub mod energy_system_errors;
pub mod entries;
pub mod evaluation_order;
pub mod executor;
pub mod feed_resolution;
pub mod loader;
pub mod metadata;
pub mod names;
pub mod parameters_format;
pub mod path_resolver;
pub mod presets;
pub mod record;
pub mod reference_loop;
pub mod setup_rules_assemblies;
pub mod setup_rules_registry;
pub mod setup_rules_rule;
pub mod setup_rules_wiring;
pub mod simulation_parameters;
pub mod simulator;
pub mod wired_system;
pub mod wiring;

pub use component::{Kind, CONVERGENCE_THRESHOLD};
pub use configure::realized_config_of_written;
pub use configured_system::{
    configured_system_json, configured_system_with_roots, sizing_sources_json, ConfiguredSystem,
};
pub use constructed_system::ConstructedSystem;
pub use energy_system_errors::{EnergySystemErrorId, WiringRefusal};
pub use evaluation_order::EvaluationOrder;
pub use record::realized_record_json;
pub use reference_loop::{ComponentPlan, LoopPlan};
pub use setup_rules_registry::{Findings, SetupRuleRegistry};
pub use setup_rules_rule::{Fault, RuleStage, SetupKind, Skip};
pub use setup_rules_wiring::wiring_findings_json;
pub use simulator::{FORCED_CONVERGENCE_AFTER_PASSES, MAXIMUM_PASSES_PER_60_S_OF_STEP_LENGTH};
pub use wired_system::{WiredComponent, WiredInput, WiredOutput, WiredSource, WiredSystem};
pub use wiring::{wiring_plan_json, PlannedWire, WiredSystem as PlannedWiredSystem, WiringPlan, WiringPlanner};

/// `wired_system.loop_plan_of`: the loop plan of a wired system's JSON, as JSON.
///
/// # Errors
/// A `ValueError` refusal if the JSON lacks a field or holds one of the wrong type, names a kind the simulator does
/// not evaluate, or names an input source no component of the system has.
pub fn loop_plan_json(wired_system_json: &str) -> Result<String, Refusal> {
    let system = WiredSystem::parse(wired_system_json)?;
    wired_system::plan_from_wired_system(&system)?.to_json()
}

/// `Simulator.evaluation_positions` over kinds given by their base class names and sources by their positions.
///
/// # Errors
/// A `ValueError` refusal if a kind is none of the five, `kinds` and `sources` differ in length, or the ordering
/// constraints cannot be placed.
pub fn evaluation_positions_of_kind_names(
    kinds: &[String],
    sources: &[Vec<usize>],
) -> Result<EvaluationOrder, Refusal> {
    let parsed = wired_system::kinds_of_names(kinds)?;
    let sets: Vec<BTreeSet<usize>> = sources.iter().map(|positions| positions.iter().copied().collect()).collect();
    simulator::evaluation_positions(&parsed, &sets)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The Python module calls the public functions: an empty system has an empty order and no cycles.
    #[test]
    fn an_empty_system_has_an_empty_order() {
        let system = r#"{"seconds_per_timestep": 60, "components": []}"#;
        let plan = loop_plan_json(system).expect("a plan");
        assert!(plan.contains("\"evaluation_order\":[]"), "{plan}");
        assert_eq!(
            evaluation_positions_of_kind_names(&[], &[]),
            Ok(EvaluationOrder { positions: vec![], physics_cycles: vec![], l2_cycles: vec![] })
        );
    }

    /// The generated graphs' kinds and sources reach the public order function, which reports both kinds of cycles.
    #[test]
    fn the_public_order_reports_physics_and_l2_cycles() {
        let kinds = [
            String::from("PhysicsComponent"),
            String::from("PhysicsComponent"),
            String::from("L1ControllerComponent"),
            String::from("L1ControllerComponent"),
        ];
        let sources = [vec![2], vec![3], vec![1], vec![0]];
        assert_eq!(
            evaluation_positions_of_kind_names(&kinds, &sources).expect("an order"),
            EvaluationOrder { positions: vec![2, 3, 0, 1], physics_cycles: vec![vec![0, 1]], l2_cycles: vec![] }
        );
    }

    /// An unknown kind given to the public order function is refused with its name quoted.
    #[test]
    fn the_public_order_refuses_an_unknown_kind() {
        let refusal = evaluation_positions_of_kind_names(&[String::from("Component")], &[vec![]]).expect_err("unknown");
        assert_eq!(refusal.class_name, "ValueError");
        assert!(refusal.message.contains("'Component'"), "{}", refusal.message);
    }
}
