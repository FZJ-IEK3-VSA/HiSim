//! HiSim's `HeatDistributionController` as a Rust twin of its Python step, in plain Rust.
//!
//! [`HeatDistributionControllerTwin`] implements [`hisim_twin::Twin`]; the Python module
//! `hisim_rust_heat_distribution_controller` (`rust/python/hisim-rust-heat-distribution-controller`) wraps it for
//! mixed mode, and the Rust loop calls it directly. One module per Python module the step uses, so a change there
//! points at its Rust mirror:
//!
//! - [`heat_distribution_system`]: `hisim/components/heat_distribution_system.py`, the valve's mode, the state
//!   record, the decision, `State` and the requested ratio;
//! - [`explicit_state_controller`]: `hisim/explicit_state_controller.py`, the lifecycle of a controller whose whole
//!   memory is one immutable record held by two references;
//! - [`part_load`]: `hisim/part_load.py`, `PartLoadRule`, `StartOfStepPartLoadRule` and
//!   `StartOfStepPartLoadControl` as far as this controller uses them;
//! - [`ports`]: the six inputs and two outputs, bound by name once, at construction.
//!
//! Python is the master: every expression keeps its operations in Python's order and its comparison spelling, so the
//! same inputs give the same bits. The valve's mode is a Python `str` in the state, `hisim_twin::StateValue::Str`.

pub mod explicit_state_controller;
pub mod heat_distribution_system;
pub mod part_load;
pub mod ports;

#[cfg(test)]
mod tests;

pub use heat_distribution_system::HeatDistributionControllerTwin;
