//! HiSim's generic boiler `GenericBoiler` as a whole plain Rust component.
//!
//! [`GenericBoilerTwin`] implements [`hisim_component::Component`]. It derives its efficiency curve, burner band, circulation pump
//! and burner times from the realized configuration and the run's parameters, then steps both water circuits, saves and
//! restores the burner's memory. The hydronic water arithmetic comes from `hisim-hydronics`.
//!
//! One module per Python module the component uses:
//! - [`generic_boiler`]: `hisim/components/generic_boiler.py`, the configuration, the sourced efficiency curves, the
//!   burner, the burner times, the constructor and the step;
//! - [`pumps`]: `hisim/subcomponents/pumps.py`, `ControllerLiftPump` and its water law;
//! - [`part_load`]: `hisim/part_load.py`, `PartLoadCommand` and `PartLoadRule.validated_ratio`;
//! - [`configuration`]: `hisim/components/configuration.py`, the five fuels' `PhysicsConfig` properties;
//! - [`loadtypes`]: `hisim/loadtypes.py`, `LoadTypes` and `CalorificBasis.reported_for`;
//! - [`ports`]: the input and output positions of `GenericBoiler.__init__`.

pub mod configuration;
pub mod generic_boiler;
pub mod loadtypes;
pub mod part_load;
pub mod ports;
pub mod pumps;

#[cfg(test)]
mod tests;

pub use generic_boiler::GenericBoilerTwin;
