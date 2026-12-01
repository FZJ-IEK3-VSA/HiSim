//! `hisim/rust_engine/rust_loop.py`'s `plan_of`: the loop plan the engine runs, with every component native.
//!
//! Python writes the plan from a connected simulator: `LoopPlan.of` gives the slots, the input sources, the evaluation
//! order and the limits; every component the engine runs natively carries its twin's name and hand-over. The wiring
//! crate computes the same `LoopPlan` from the wired system (`plan_from_wired_system`); [`plan_of`] adds the number of
//! timesteps and the hand-overs, in exactly the keys of `plan_of`, so the engine reads one plan whoever wrote it.

use hisim_component::Refusal;
use hisim_wiring::reference_loop::LoopPlan;
use serde_json::{json, Value};

/// One component's native entry: its twin's name and its hand-over.
#[derive(Debug, Clone, PartialEq)]
pub struct Native {
    /// The twin's registered name.
    pub twin: String,
    /// The whole hand-over (`crate::twins::whole_handover`).
    pub handover: Value,
}

/// `plan_of`: the plan of the wired system with every component native, JSON-ready.
///
/// # Errors
/// A `ValueError` refusal if the plan and the natives disagree in number, or a slot is negative: a skipped dynamic
/// output cannot run natively.
pub fn plan_of(
    plan: &LoopPlan,
    timesteps: i64,
    seconds_per_timestep: i64,
    natives: Vec<Native>,
) -> Result<Value, Refusal> {
    if natives.len() != plan.components.len() {
        return Err(Refusal::value_error(format!(
            "The plan has {} components, the run built {} hand-overs.",
            plan.components.len(),
            natives.len()
        )));
    }
    let mut components = Vec::with_capacity(natives.len());
    for (component, native) in plan.components.iter().zip(natives) {
        if let Some(slot) = component.output_slots.iter().find(|slot| **slot < 0) {
            return Err(Refusal::value_error(format!(
                "{} has an output in slot {slot}, which a native component cannot write.",
                component.name
            )));
        }
        components.push(json!({
            "name": component.name,
            "kind": component.kind,
            "output_slots": component.output_slots,
            "input_sources": component.input_sources,
            "native": {"twin": native.twin, "handover": native.handover},
        }));
    }
    Ok(json!({
        "number_of_values": plan.number_of_values,
        "timesteps": timesteps,
        "seconds_per_timestep": seconds_per_timestep,
        "maximum_passes": plan.maximum_passes,
        "convergence_threshold": plan.convergence_threshold,
        "forced_after_passes": plan.forced_after_passes,
        "evaluation_order": plan.evaluation_order,
        "components": components,
    }))
}
