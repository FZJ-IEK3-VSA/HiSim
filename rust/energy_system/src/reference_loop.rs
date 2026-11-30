//! `hisim/rust_engine/reference_loop.py`: `LoopPlan` and `ComponentPlan`, the plan the Rust loop runs from.
//!
//! The plan is read once, after the setup rules: the number of values a step holds, every component's output slots
//! and the slot each of its inputs reads, the order a pass evaluates the components in and the loop's limits. This
//! crate's plan also holds the physics and L2 cycles, which `wired_system.loop_plan_of` reports.

use hisim_component::Refusal;
use serde::{Deserialize, Serialize};

use crate::component::Kind;

/// `ComponentPlan`: one component as the loop sees it, in the order it was added.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ComponentPlan {
    /// The component's name.
    pub name: String,
    /// Its kind base class's name, such as `PhysicsComponent`.
    pub kind: Kind,
    /// The slots of its outputs, in the order it declares them; -1 for a skipped dynamic output.
    pub output_slots: Vec<i64>,
    /// The slot each input reads, in the order it declares them; `None` for an unconnected input.
    pub input_sources: Vec<Option<i64>>,
}

/// `LoopPlan`: what the loop needs to run a simulation's time steps.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct LoopPlan {
    /// How many values a time step holds: one per output that was registered.
    pub number_of_values: usize,
    /// The components in the order added; `i_save_state` and `i_doublecheck` follow this order.
    pub components: Vec<ComponentPlan>,
    /// The positions in `components` in the order a pass evaluates them.
    pub evaluation_order: Vec<usize>,
    /// Each group of physics positions whose ordering constraints require one another first.
    pub physics_cycles: Vec<Vec<usize>>,
    /// Each group of L2 controller positions that read one another in a cycle.
    pub l2_cycles: Vec<Vec<usize>>,
    /// The most passes a time step may take before the run fails.
    pub maximum_passes: i64,
    /// How far a value may move in a pass for the step to count as converged.
    pub convergence_threshold: f64,
    /// The pass counter above which `force_convergence` is true from the next pass on.
    pub forced_after_passes: i64,
}

impl LoopPlan {
    /// The plan as JSON, with exactly the keys of `wired_system.loop_plan_of`.
    ///
    /// # Errors
    /// A `ValueError` refusal if the plan cannot be serialized.
    pub fn to_json(&self) -> Result<String, Refusal> {
        serde_json::to_string(self)
            .map_err(|error| Refusal::value_error(format!("The loop plan is not writable: {error}.")))
    }
}

#[cfg(test)]
mod tests {
    use std::collections::BTreeSet;

    use super::*;

    /// A plan serializes with the same keys the Python plan compares, including `null` for an unconnected input.
    #[test]
    fn the_plan_json_has_python_s_keys() {
        let plan = LoopPlan {
            number_of_values: 1,
            components: vec![ComponentPlan {
                name: String::from("Source"),
                kind: Kind::DataSourceComponent,
                output_slots: vec![0],
                input_sources: vec![None],
            }],
            evaluation_order: vec![0],
            physics_cycles: vec![],
            l2_cycles: vec![],
            maximum_passes: 1500,
            convergence_threshold: crate::component::CONVERGENCE_THRESHOLD,
            forced_after_passes: crate::simulator::FORCED_CONVERGENCE_AFTER_PASSES,
        };
        let json: serde_json::Value = serde_json::from_str(&plan.to_json().expect("json")).expect("a value");
        let keys: BTreeSet<String> = json.as_object().expect("an object").keys().cloned().collect();
        assert_eq!(
            keys,
            [
                "number_of_values",
                "components",
                "evaluation_order",
                "physics_cycles",
                "l2_cycles",
                "maximum_passes",
                "convergence_threshold",
                "forced_after_passes",
            ]
            .iter()
            .map(|key| String::from(*key))
            .collect()
        );
        assert_eq!(json["components"][0]["input_sources"][0], serde_json::Value::Null);
        assert_eq!(json["components"][0]["kind"], "DataSourceComponent");
    }
}
