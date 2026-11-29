//! `hisim/setup_rules/wiring.py`: what the wiring rules find in an energy-system file, from its constructed system.
//!
//! A placeholder until the task `tools/rust_agents/tasks/wiring_rules` writes it: every call refuses.

use hisim_twin::Refusal;

/// `hisim.rust_engine.constructed_system.findings_from_constructed_system`: the findings of the wiring rules in a
/// constructed system, both as JSON text.
///
/// # Errors
/// Always, as a placeholder: a `NotImplementedError` refusal.
pub fn wiring_findings_json(constructed_system_json: &str) -> Result<String, Refusal> {
    let _ = constructed_system_json;
    Err(Refusal::new("NotImplementedError", "The wiring rules are a placeholder."))
}
