//! HiSim's `L2GenericEnergyManagementSystem` as a Rust twin of its Python step, in plain Rust.
//!
//! [`EmsTwin`] implements [`hisim_twin::Twin`]; the Python module `hisim_rust_ems`
//! (`rust/python/hisim-rust-ems`) wraps it for mixed mode, and the Rust loop calls it directly. One module per Python
//! module the step uses, so a change there points at its Rust mirror:
//!
//! - [`controller_l2_energy_management_system`]: `hisim/components/controller_l2_energy_management_system.py`, the
//!   step, its three surplus tallies, the raise decision and its state;
//! - [`loadtypes`]: `hisim/loadtypes.py`, the `ComponentType` names the participant branches compare;
//! - [`component`]: `hisim/component.py`, the port full names a wiring refusal prints;
//! - [`ports`]: the two static inputs and the eight static outputs, and the hand-over's named ports.
//!
//! The manager's participants, ranks and channels are grown by the wiring. The twin never derives them: the
//! hand-over carries them by name, already ranked and paired (`hisim.rust_engine.twins.ems_extra`).

pub mod component;
pub mod controller_l2_energy_management_system;
pub mod loadtypes;
pub mod ports;

#[cfg(test)]
mod tests;

pub use controller_l2_energy_management_system::EmsTwin;
