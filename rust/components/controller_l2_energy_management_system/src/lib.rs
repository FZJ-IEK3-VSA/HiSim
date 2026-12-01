//! HiSim's `L2GenericEnergyManagementSystem` as a whole Rust component, in plain Rust, built from its interface
//! alone.
//!
//! [`EmsTwin`] implements [`hisim_component::Component`]; the Python module `hisim_rust_ems`
//! (`rust/components/controller_l2_energy_management_system/python`) wraps it for mixed mode, and the Rust loop calls it directly. Its constructor
//! reads the realized configuration, the run's simulation parameters and its ports as wired, and does what Python's
//! `__init__` and `i_prepare_simulation` do: hold the configuration and parameters, set both references of the
//! state to `EMSState()`'s decision, bind the declared ports and derive the ranked participants, the three channels
//! and the two pairings from the grown ports. One module per Python module the component uses, so a change there
//! points at its Rust mirror:
//!
//! - [`controller_l2_energy_management_system`]: `hisim/components/controller_l2_energy_management_system.py`, the
//!   configuration fields, the constructor, the first step's wiring derivation, the step, its three surplus tallies,
//!   the raise decision and its state;
//! - [`dynamic_component`]: `hisim/dynamic_component.py`, the grown ports and the three lookups that rank, channel
//!   and dispatch them, with the class's `CHANNELS` declaration;
//! - [`declaration`]: what the constructor declares from the configuration alone, for a run without Python;
//! - [`loadtypes`]: `hisim/loadtypes.py`'s shared `ComponentType` and the participant branches that compare it;
//! - [`component`]: `hisim/component.py`, Python's `repr` of the names and counts a wiring refusal prints;
//! - [`ports`]: the two static inputs and the eight static outputs, and a grown port bound by name once.
//!
//! A wiring the first step refuses is raised at the first step, with the Python exception's class and message; a
//! refusal of the interface is raised at construction. Python's `i_prepare_simulation` is empty.

pub mod component;
pub mod controller_l2_energy_management_system;
pub mod declaration;
pub mod dynamic_component;
pub mod loadtypes;
pub mod ports;

#[cfg(test)]
mod tests;

pub use controller_l2_energy_management_system::EmsTwin;
