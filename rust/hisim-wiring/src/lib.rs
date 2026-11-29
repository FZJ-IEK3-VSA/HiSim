//! A placeholder: the loop plan computed from a wired system, which the conversion task replaces.
//!
//! The functions keep the signatures the Python module `hisim_rust_wiring` (`rust/python/hisim-rust-wiring`) calls
//! and refuse every call.

use hisim_twin::Refusal;

/// The order a pass evaluates the components in, and the components whose ordering constraints form a cycle.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct EvaluationOrder {
    /// The positions of the components in the order a pass evaluates them.
    pub positions: Vec<usize>,
    /// Each group of physics positions whose ordering constraints require one another first, in the order added.
    pub physics_cycles: Vec<Vec<usize>>,
    /// Each group of L2 controller positions that read one another in a cycle, in the order added.
    pub l2_cycles: Vec<Vec<usize>>,
}

/// The refusal of the placeholder.
fn not_implemented() -> Refusal {
    Refusal::new("NotImplementedError", "The wiring crate is a placeholder.")
}

/// The loop plan of a wired system's JSON, as JSON.
///
/// # Errors
/// Always, as a placeholder.
pub fn loop_plan_json(_wired_system_json: &str) -> Result<String, Refusal> {
    Err(not_implemented())
}

/// `Simulator.evaluation_positions` over kinds given by their class names.
///
/// # Errors
/// Always, as a placeholder.
pub fn evaluation_positions_of_kind_names(
    _kinds: &[String],
    _sources: &[Vec<usize>],
) -> Result<EvaluationOrder, Refusal> {
    Err(not_implemented())
}
