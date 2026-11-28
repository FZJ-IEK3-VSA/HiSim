//! HiSim's space-heating controller `MoreAdvancedHeatPumpHPLibControllerSpaceHeating` as a Rust twin of its Python
//! step, in plain Rust.
//!
//! [`HeatPumpControllerShTwin`] implements [`hisim_twin::Twin`]; the Python module
//! `hisim_rust_heat_pump_controller_sh` (`rust/python/hisim-rust-heat-pump-controller-sh`) wraps it for mixed mode,
//! and the Rust loop calls it directly. One module per Python module the step uses, so a change there points at its
//! Rust mirror:
//!
//! - [`controller_space_heating`]: `hisim/components/more_advanced_heat_pump/controller_space_heating.py`, the
//!   mode, the state record, the two hysteresis laws, the target, the PV-mode ratio and the outputs;
//! - [`explicit_state_controller`]: `hisim/explicit_state_controller.py`, the lifecycle of a controller whose whole
//!   memory is one immutable record held by two references;
//! - [`part_load`]: `hisim/part_load.py`, `PartLoadRule` and `StartOfStepPartLoadRule`/`StartOfStepPartLoadControl`
//!   as far as this controller uses them;
//! - [`ports`]: the ten inputs and four outputs, bound by name once, at construction.
//!
//! Python is the master: every expression keeps its operations in Python's order and its `min`/`max` semantics, so
//! the same inputs give the same bits.

pub mod controller_space_heating;
pub mod explicit_state_controller;
pub mod part_load;
pub mod ports;

#[cfg(test)]
mod tests;

pub use controller_space_heating::HeatPumpControllerShTwin;
