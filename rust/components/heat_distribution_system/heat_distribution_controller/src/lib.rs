//! HiSim's `HeatDistributionController` as a whole Rust component, in plain Rust.
//!
//! [`HeatDistributionControllerTwin`] implements [`hisim_component::Component`]; the Python module
//! `hisim_rust_heat_distribution_controller` (`rust/components/heat_distribution_system/heat_distribution_controller/python`) wraps it for
//! mixed mode, and the Rust loop calls it directly. It is built from its interface alone: the realized configuration,
//! the run's simulation parameters and its ports as wired. What Python's `__init__` and `i_prepare_simulation`
//! derive — the initial state, the part-load switch, the actual-ratio input's full name and the emitter circuit's
//! mass flow — the constructor derives. One module per Python module it uses, so a change there points at its mirror:
//!
//! - [`heat_distribution_system`]: `hisim/components/heat_distribution_system.py`, the configuration, the sizing
//!   fact, the valve's mode, the state record, the decision, `State` and the requested ratio, and the three
//!   post-processing methods: no KPI entries and the two zero cost defaults;
//! - `hisim_component::explicit_state_controller`: `hisim/explicit_state_controller.py`, the lifecycle of a controller
//!   whose whole memory is one immutable record held by two references;
//! - [`part_load`]: `hisim/part_load.py`, `PartLoadRule`, `StartOfStepPartLoadRule` and
//!   `StartOfStepPartLoadControl` as far as this controller uses them;
//! - `hisim_component::ComponentInput`: `hisim/component.py`, the full name an input gives itself;
//! - [`configuration`]: `hisim/components/configuration.py`, water's specific heat capacity;
//! - [`declaration`]: `HeatDistributionController.__init__`'s ports and default connections, as a run without
//!   Python reads them from the configuration alone;
//! - [`heating_curve`]: `hisim/components/heating_curve.py`, the emitter type and its design point;
//! - [`ports`]: the six inputs and two outputs, bound by name once, at construction.
//!
//! Python is the master: every expression keeps its operations in Python's order and its comparison spelling, so the
//! same inputs give the same bits. The valve's mode is a Python `str` in the state, `hisim_component::StateValue::Str`.

pub mod configuration;
pub mod declaration;
pub mod heat_distribution_system;
pub mod heating_curve;
pub mod part_load;
pub mod ports;

#[cfg(test)]
mod tests;

pub use heat_distribution_system::HeatDistributionControllerTwin;
