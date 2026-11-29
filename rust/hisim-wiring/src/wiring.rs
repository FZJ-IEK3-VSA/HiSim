//! `hisim/energy_system/wiring.py`: the wires an energy-system file plans to, from its constructed system.
//!
//! A placeholder until the task `tools/rust_agents/tasks/wiring_planner` writes it: every call refuses.

use hisim_twin::Refusal;

/// `hisim.rust_engine.constructed_system.plan_from_constructed_system`: the plan of a constructed system, both as JSON
/// text.
///
/// # Errors
/// Always, as a placeholder: a `NotImplementedError` refusal.
pub fn wiring_plan_json(constructed_system_json: &str) -> Result<String, Refusal> {
    let _ = constructed_system_json;
    Err(Refusal::new("NotImplementedError", "The wiring planner is a placeholder."))
}
