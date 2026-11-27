//! HiSim's building `Building` as a Rust twin of its Python step: not written yet.
//!
//! [`BuildingTwin`] refuses every hand-over until the conversion replaces this crate's source, so the workspace and
//! the Python module `hisim_rust_building` build, and a run that asks for the twin fails at construction instead of
//! running a step nobody wrote.

use hisim_twin::{Handover, Outputs, Refusal, StateValue, Step, Twin};

/// The building's twin, before the conversion: it refuses to be built.
#[derive(Debug)]
pub struct BuildingTwin;

impl Twin for BuildingTwin {
    fn from_handover(_handover: &Handover) -> Result<Self, Refusal> {
        Err(Refusal::new("NotImplementedError", "the building's Rust twin is not written yet"))
    }

    fn simulate(&mut self, _step: Step, _inputs: &[f64], _outputs: &mut Outputs) -> Result<(), Refusal> {
        Err(Refusal::new("NotImplementedError", "the building's Rust twin is not written yet"))
    }

    fn save_state(&mut self) {}

    fn restore_state(&mut self) {}

    fn get_state(&self) -> Vec<(String, StateValue)> {
        Vec::new()
    }

    fn set_state(&mut self, _path: &str, _value: &StateValue) -> Result<(), Refusal> {
        Ok(())
    }
}
